# Spec — `cinema-mcp`, first cut (play, seek, subtitles)

**Issue:** [#10](https://github.com/NavehBrenner/pi-cinema/issues/10) (first part) · **Status:**
ready to build · **Written:** 2026-12-12 · **Parent:** [SPEC.md](../../SPEC.md) §3, §5, §8

The stdio MCP server the `cinema` agent talks to. It is a thin translator: each MCP tool call
becomes one JSON line on cinemad's control socket, and cinemad's reply goes back to the model.
It holds no state and no secrets ([ADR 0001](../decisions/0001-two-process-split.md)).
Everything it calls is already built and tested in cinemad.

## 1. Scope

**In this cut: five tools.**

| Tool | Why it's in |
|---|---|
| `search` | `play` needs a choice id, `streams` needs a title id, and only `search` produces one |
| `streams` | turns a title id into choice ids |
| `play` | the point |
| `seek` | requested |
| `subtitles` | requested |

`search` and `streams` are plumbing for `play`. Without them the agent can't get a `choice_id`,
and taking a free-text title in `play` would break SPEC §3's rule that the agent only handles
choice ids.

**Later, in follow-ups to #10:** `episodes`, `status`, `pause`, `resume`, `audio_track`,
`volume` and `stop`. Each one is already a cinemad op, so each is about ten lines here.
`projector` waits for #7–#9.

**Out of scope here:** deploying (`install.sh`, systemd, `/usr/local/bin/cinema-mcp`; that's
#11), hearth config (#12), and the projector.

## 2. Shape

```
OpenClaw gateway ──stdio (MCP)──▶ cinema-mcp ──1 JSON line per call──▶ cinemad
  uid openclaw                    src/pi_cinema/mcp/                 /run/pi-cinema/control.sock
```

- **One connection per tool call:** connect, write one request line, read one reply line,
  close. There's no pooling, because the gateway may spawn the server per turn anyway, and
  cinemad serves many clients.
- **No retries.** A failed call returns an `ok: false` value and the agent decides what to do.
- **Socket path:** default `/run/pi-cinema/control.sock`, overridable with `--socket PATH` for
  tests and local runs. No env vars, so nothing secret can end up in OpenClaw's config.

## 3. Wire format (already implemented in cinemad)

Request, one line of UTF-8 JSON:

```json
{"op": "seek", "args": {"seconds": -30, "mode": "relative"}}
```

Reply, one line:

```json
{"ok": true, "message": "at 4170s", "data": {"position_s": 4170}}
```

- `ok: false` is a normal answer (bad args, nothing playing, expired choice). `message` says
  why, in words the agent can relay.
- cinemad already cleans and truncates every piece of third-party text in `message` and
  `data`, and no stream URL is ever in a reply. cinema-mcp passes them through unchanged.

**`protocol.py` gains its client half here.** `Request` and the line codec were left out of
#3 deliberately, because qualety's `no-unnecessary-def`/`-class` rejects code with no second
user in `src/`. This server is that second user. As built, that's one `call()` helper in
`protocol.py`, with no `Request` class (nothing else would use it), and
cinemad's `dispatch` keeps its own parsing.

## 4. Tools

Every tool returns **one JSON object**: cinemad's `data` flattened, plus `ok` and `message` at
the top level:

```json
{"ok": true, "message": "6 stream(s) for Dune: Part Two", "title": "Dune: Part Two", "streams": [ ... ], "failed": []}
```

Errors are values (SPEC §5). A tool never raises to the SDK, and an exception in the server is
a bug. Transport failures map to fixed messages (§5).

Argument schemas are enforced twice: once by the SDK from the Python signature, and again by
cinemad. Bounds go in the signature (`Literal`, `Annotated[int, Field(ge=…, le=…)]`), so the
model sees them in the schema.

### 4.1 `search`

| Arg | Type | Rules |
|---|---|---|
| `query` | `str` | 1–100 chars |
| `kind` | `"movie" \| "series"` | default `"movie"` |

Returns `results: [{title_id, name, year, kind}]`, up to 8.

**Description for the model:**
> Find a film or series by name. Returns up to 8 matches with a `title_id` (an IMDb id like
> tt15239678), name, year and kind. Use `kind: "series"` for TV shows. Pass the best match's
> `title_id` to `streams`. If several results could be what the user meant (same name,
> different years), ask which one; otherwise take the first without asking.

### 4.2 `streams`

| Arg | Type | Rules |
|---|---|---|
| `title_id` | `str` | pattern `^tt\d{1,10}$` |
| `season` | `int \| None` | 0–9999. Give both season and episode, or neither |
| `episode` | `int \| None` | 0–9999 |

Returns `title`, `streams: [{choice_id, label, quality, size_gb, addon}]` (up to 6, best first,
ranked per SPEC §6.3), `failed: [addon names]` and `searching: [addon names]` (still running
in the background, SPEC §6.2).

**Description:**
> List playable versions of a title, best first. For a series, give `season` and `episode`.
> Each stream has a `choice_id` to pass to `play`. Choice ids expire after 30 minutes. If
> they expire, call `streams` again. The list is already ranked for this projector (1080p,
> efficient codec, sensible size, the household's audio languages), so play the first one
> unless the user asked for something specific. If the list is empty, tell the user nothing
> playable was found. Don't retry with other spellings unless they ask. Some addons are
> slow: if `searching` names one, it is still looking in the background. Tell the user it's
> slow and to ask again in a couple of minutes; when they do, call `streams` again and the
> result will be ready.

### 4.3 `play`

| Arg | Type | Rules |
|---|---|---|
| `choice_id` | `str` | pattern `^c\d{1,9}$` |
| `resume` | `bool` | default `true`. Accepted now, has no effect until resume points (#14) |

Returns `title`, `label`, `addon`, `subtitle` (`{lang, external}`, an embedded track, or
`null`). The message names what was picked and which subtitles were applied.

It can take up to about 40 s: up to 30 s for the stream to open plus the subtitle lookup. Later
the projector warm-up adds up to 60 s (§6).

**Description:**
> Play a stream on the projector, full screen. `choice_id` comes from `streams`. Subtitles
> are applied automatically in the household's preferred languages (Hebrew, then English),
> so don't ask about them. Tell the user which version and which subtitles you picked, using
> the returned message. If the stream won't open, offer the next stream from the list.

### 4.4 `seek`

| Arg | Type | Rules |
|---|---|---|
| `seconds` | `int` | −36000 … 36000 |
| `mode` | `"relative" \| "absolute"` | default `"relative"` |

Returns `position_s`. cinemad clamps the result to `[0, duration]`.

**Description:**
> Jump in the playing title. `relative` moves from the current position: "back 30 seconds"
> is `seconds: -30`, "forward 10 minutes" is `600`. `absolute` goes to a time from the start:
> "go to 1:15:00" is `seconds: 4500`, "start over" is `0`. Returns the new position in
> seconds.

### 4.5 `subtitles`

| Arg | Type | Rules |
|---|---|---|
| `action` | `"list" \| "set" \| "off" \| "delay"` | required |
| `lang` | `str \| None` | for `set`: an ISO 639-1 code like `he`, `en` (639-2 such as `heb` also works) |
| `track_id` | `int \| None` | for `set`: an id from `list`. Takes precedence over `lang` |
| `delay_ms` | `int \| None` | for `delay`: −10000 … 10000, the absolute offset (not cumulative) |

Returns: for `list`, `tracks: [{track_id, lang, title, external, selected}]`; for `set`, the
chosen track; for `delay`, `delay_ms`.

**Description:**
> Control subtitles on the playing title. `list` shows available tracks. `set` picks one by
> language code (`he`, `en`, …) or by `track_id` from `list`. `off` hides them. `delay` shifts
> them in milliseconds when they're out of sync: positive shows them later, negative
> earlier. The value is the total offset, so to fix "subtitles are 2 seconds early" use
> `delay_ms: 2000`, and to undo it use `0`.

> ✅ **Sign checked on the Pi (2026-12-12):** positive `delay_ms` shows subtitles later. The
> first film needed +1200 ms with an addon subtitle.

### 4.6 `stop` (added after the first cut, for the family-room test)

No arguments. `read_only_hint=False, destructive_hint=False`. Stops mpv and clears the screen.
No resume point yet (#14).

**Description:**
> Stop the film that's playing and clear the screen. Use it when the user says stop, turn it
> off, or we're done. To pick up later they'll need to ask for the film again.

### 4.7 The rest of the tool set (#24)

Each is one cinemad op with the same name. Arguments and bounds are in the signatures, as for
the first cut.

| Tool | Args | Annotation | Returns |
|---|---|---|---|
| `episodes` | `title_id` (`^tt\d{1,10}$`), `season` 0–9999 | read-only | `episodes: [{episode, name}]` |
| `status` | — | read-only | `state`, `title`, `position_s`, `duration_s`, `volume`, `subtitle`, `audio` |
| `pause` | — | acts | — |
| `resume` | — | acts | — |
| `volume` | `level` 0–`MAX_VOLUME` (100) | acts | `volume` |
| `audio_track` | `action: "list" \| "set"`, `lang?`, `track_id?` | acts | `tracks`, or the chosen track |
| `fullscreen` | — | acts | `fits` (true/false/null), `window`, `screen` (e.g. `"1920x1080"`) |

**Descriptions for the model** (the docstrings in `src/pi_cinema/mcp/__main__.py` are the
source; these are copies):

- `episodes`: List the episodes of one season of a series, as `{episode, name}`. `title_id`
  comes from `search` with `kind: "series"`. You don't need this to play a numbered episode
  ("season 2 episode 3" goes straight to `streams`); use it when the user names an episode
  by its title, or asks what's in a season.
- `status`: What the projector is doing now: `state` (idle, loading, playing or paused), the
  title, `position_s` and `duration_s`, `volume`, and the selected `subtitle` and `audio`
  tracks. Use it for "what's playing?" or "how long is left?", and before acting when you're
  unsure whether anything is playing. When nothing is playing, `auto_off_in_min` says when
  the projector turns itself off; the message says if it already did.
- `pause`: Pause the film that's playing. `resume` continues it from the same spot.
- `resume`: Continue a paused film from where it stopped. If the projector turned itself
  off while the film was paused, this turns it back on and the film continues by itself
  once the picture is up, in about a minute. This is not for starting a film again after
  `stop`; that needs `streams` and `play`.
- `volume`: Set the film's volume, 0–100 (100 is the normal level, and where every film
  starts). The value is absolute: for "a bit louder" or "quieter", read the current `volume`
  from `status` and change it by about 10.
- `audio_track`: Choose the spoken language on releases that have several. `list` shows the
  audio tracks. `set` picks one by language code (`en`, `he`, …) or by `track_id` from
  `list`. Use it when the film is playing in the wrong language (some releases default to a
  dub).
- `fullscreen`: Make the picture fill the projector screen again. `play` already does this,
  but sometimes the film comes up small or off-centre. Use this when the user says so, or
  when `play`'s message says the picture may not fill the screen. If it still doesn't fit,
  say so; don't call it in a loop.

**`fullscreen` and `play` share one routine** (`Player._fit_screen`). labwc doesn't
reliably honour `--fs` on the window mpv opens out of `--idle`. Once the window exists
(`vo-configured`), the routine compares mpv's `osd-dimensions` with
`display-width`×`display-height`, but only once the size has held for `FIT_STABLE_S` (1 s,
bounded by `FIT_SETTLE_S`, 3 s). On 2026-12-13 the window appeared at 1920×1080 and labwc
shrank it to 1920×816 0.25 s later, so an instant check passed in the gap. If the settled
window already fits, nothing is toggled. Otherwise it toggles fullscreen off and on and
checks the settled result again, up to `FIT_ATTEMPTS` (2) times. If the window still doesn't fit, `play` still succeeds,
and its message adds "the picture may not fill the screen; `fullscreen` can fix it". The
`fullscreen` op returns `ok: false` with both sizes. If mpv lacks `display-width`, `fits` is
`null`: the toggle is done but nothing is checked.

✅ **Checked on the Pi (2026-12-13):** mpv 0.35.1 has `display-width`/`display-height`. 4 of 4
plays ended at 1920×1080. The `fullscreen` tool restored a window broken by hand. A labwc
`windowRule` for mpv might still remove the need for any of this.

### 4.8 `projector` (#7)

| Tool | Args | Annotation | Returns |
|---|---|---|---|
| `projector` | `action: "on" \| "off" \| "status"` | acts | `state` (off, warming, on, cooling, unknown) and `input` (e.g. `"HDMI2"`) for `status` |

- `projector`: Turn the projector on or off, or check it. `play` already turns it on and
  switches it to the Pi, so use `on` only when the user asks for the projector by itself.
  `off` also stops whatever is playing: use it when the user is done watching ("turn it all
  off"). `status` says whether it's on and which input it shows. Turning on takes about a
  minute and a half; tell the user that.

`status` also gains a `projector` field (its power state, or `unreachable`) when a
projector is configured. The power logic is SPEC §7.2.

### 4.9 Speakers (#33)

| Tool | Args | Annotation | Returns |
|---|---|---|---|
| `speakers` | `action: "list" \| "scan" = "list"` | reads | `speakers`: up to 8 `{speaker_id, name, paired, connected, in_use}` |
| `speaker_use` | `speaker_id: ^s\d{1,9}$` | acts | `name` |
| `speaker_pair` | `speaker_id` | acts | `name` |
| `speaker_forget` | `speaker_id` | acts, destructive | — |

The descriptions are the docstrings in `mcp/__main__.py`. Pairing and forgetting are tools
of their own because hearth's approvals are per tool: the owner approves each call of those
two (SPEC §5). The agent never sees a Bluetooth address, and the `speaker_id` pattern keeps
one from being passed in. Device names are third-party text; `speakers` says so.

### 4.10 Server instructions

The `MCPServer(instructions=…)` string, which OpenClaw shows the agent:

> Controls the family's cinema: a Raspberry Pi playing films and series on the projector.
> To play something: `search` → `streams` → `play` the first stream. Ask the user only when
> search has no clear match or streams comes back empty. Replies should be short; the
> `message` field of each result is written to be relayed almost as-is. You can't open URLs
> or files, and you don't need to.

## 5. Failure mapping

| What happened | Tool returns |
|---|---|
| cinemad replied | its `ok`, `message` and `data`, unchanged |
| socket missing / connection refused | `{"ok": false, "message": "the cinema service isn't running"}` |
| no reply within the timeout (§6) | `{"ok": false, "message": "the cinema service didn't answer in time"}` |
| reply isn't a valid response line | `{"ok": false, "message": "the cinema service sent a bad reply"}` |

Details (paths, exception text) go to **stderr only**, never into a tool result. That's
hearth's rule: the journal is for humans, and the tool result is model-visible. stderr may
show the socket path, but never a URL (and there are none here to show).

## 6. Timeouts

- **One client-side read timeout: 120 s.** It has to cover `play` today (≤ ~40 s) and after
  #9 (+60 s projector warm-up). `streams` answers within `stream_timeout_s` (90 s on the
  Pi, SPEC §6.2), which is under 120 s.
- ✅ **OpenClaw's MCP request timeout** on 2026.12.10 defaults to 60 s
  (`DEFAULT_REQUEST_TIMEOUT_MS`, found by hearth). It's settable per server, so hearth sets
  `mcp.servers.cinema.requestTimeoutMs: 150000`. That keeps the order streams 90 s <
  cinema-mcp 120 s < gateway 150 s, so the innermost layer always answers first.

## 7. Code layout

```
src/pi_cinema/protocol.py        + Request, client codec (§3)
src/pi_cinema/mcp/__main__.py    the server: MCPServer, five tool functions, TOOLS, main()
tests/test_mcp.py                tests (§9)
pyproject.toml                   + dependency, + script
```

- **SDK:** `mcp>=2.3,<3` (2.3.0 is current; hearth runs 2.0.0 on the Pi with the same API).
- ⚠️ **The class is `MCPServer` (`from mcp.server.mcpserver import MCPServer`), not
  `FastMCP`.** `mcp.server.fastmcp` was removed in 2.0. Most examples and most model memory
  still say FastMCP.
- **Registration (as built):** not hearth's `@server.tool(…)` decorator, because qualety
  counts a decorated function as unused (see §8). The tools are plain module-level
  functions whose docstrings are their descriptions. `main()` registers each one from a
  `TOOLS` table with `server.add_tool(fn, description=…, annotations=…)`, after collapsing
  the docstring's whitespace (the SDK passes docstrings through raw).
- **Return type (as built):** `dict[str, object]`. pydantic can't build an output schema
  from the recursive `JSON` alias, and a `Mapping` return gets wrapped in `{"result": …}`.
  A `dict` return keeps the structured result flat.
- **Annotations:** `search` and `streams` are `read_only_hint=True`. `play`, `seek` and
  `subtitles` are `read_only_hint=False, destructive_hint=False`.
- **Entry point:** `[project.scripts] cinema-mcp = "pi_cinema.mcp.__main__:main"`, with
  `--socket`.
- **Version string:** set `MCPServer(version=…)` to the pyproject version. `openclaw mcp
  probe` prints it, and that's how you tell two deploys apart.
- **Tool names:** the key `cinema` plus a tool `seek` is *expected* to show up as
  `cinema__seek`. Read the real names back from `openclaw mcp probe cinema --json` before
  pinning them in hearth's allowlist (hearth ADR 0013).
- **Package name clash:** our package is `pi_cinema.mcp` and the SDK is `mcp`. Absolute
  imports keep them apart (`from mcp.server.mcpserver import …` inside `pi_cinema/mcp/`
  resolves to the SDK). Don't add a bare `import mcp` from a script run inside that
  directory.

## 8. Rules this code must pass (`uv run poe check`)

- **mypy strict with hearth's flags.** `disallow_any_explicit` means no `Any`; use the
  `JSON` alias from `protocol.py` for arguments and `object` for values. `Callable[..., …]`
  counts as an explicit `Any`, so the `TOOLS` table is a tuple of pairs, not a typed dict.
- **qualety.** Tests don't count as uses, and there are no inline ignores. A helper needs
  two callers in `src/`, unless it's over 10 lines or has nested control flow. The five
  tools call `protocol.call()` directly. **Correction:** decorated functions do *not*
  count as used. Being passed as a value (the `TOOLS` table) does. `main()` is still
  flagged because qualety doesn't read `[project.scripts]`, so the rule is off repo-wide
  until [qualety#152](https://github.com/NavehBrenner/qualety/issues/152) ships. #23
  tracks turning it back on.
- **The `single-source-threshold` rule** fires on a second definition of the same constant.
  Don't redeclare the 30-minute TTL, the 10 000 ms delay bound or similar. The `Field`
  bounds in signatures are schema for the model, so give them their own names (e.g.
  `MAX_SEEK_S`), or import cinemad's constants where they exist (`MAX_SUB_DELAY_MS` in
  `pi_cinema.player.player`).
- **Ruff,** and a **CHANGELOG** entry.

## 9. Tests (no Pi, no network)

- **Fake cinemad = the real server with stub handlers.** Start
  `pi_cinema.daemon.server.serve(tmp_path / "c.sock", handlers)` with a handler per op that
  records `args` and returns a canned `Response`. That tests the real wire format with no
  fake protocol to maintain.
- Per tool: the right `op` and `args` are sent, including defaults (`mode: "relative"`,
  `kind: "movie"`, `resume: true`). Omitted optional args are left out, not sent as `null`.
  The result is the flattened object.
- `ok: false` from cinemad passes through as a value.
- Socket missing, a handler that never answers (shorten the timeout in the test), and a
  garbage reply each give the fixed §5 messages. Nothing of the socket path or the
  exception text appears in the result.
- Schema: out-of-range or wrongly typed args are rejected before anything is sent (e.g. a
  `title_id` of `../x`, `seconds: 99999`, `delay_ms: 20000`, `choice_id: "http://…"`). If
  the SDK validates in-process, test through it; otherwise assert on the generated input
  schema.
- One smoke test that the server lists exactly the tools (thirteen since #24) with their names. ⚠️ *Guess:*
  whether SDK 2.x has an in-memory client for this. If not, list them from the server
  object.

## 10. Done when

- [ ] `uv run poe check` is green, with the tests above.
- [ ] `uv run cinema-mcp --socket …` against a locally running cinemad (your
      `~/.config/pi-cinema`) can search → streams → play → seek → subtitles from an MCP client
      such as the MCP inspector. `play` fails at mpv on WSL unless mpv is installed. That's
      expected.
- [ ] CHANGELOG updated. #10 stays open for the remaining tools.
- [ ] On the Pi (with #11): `openclaw mcp probe cinema` from **inside** the gateway unit lists
      the tools (the NVB-101 lesson: not from a login shell).

## 11. Decisions already made, don't relitigate

- No tool takes a URL, path or free-text title to play. Choice ids only (SPEC §3).
- The server is stateless: no caching, no session memory. Ask cinemad.
- One JSON line per call, no retries, errors as values.
- Subtitle language preference is cinemad's config (`subtitle_langs`). The agent doesn't ask.
