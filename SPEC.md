# pi-cinema — specification

**Status:** draft v0.5, 2026-12-12 (v0.5: first run on the Pi: Bluetooth speaker, display and socket layout, streams timeout, §2.1, §3, §6.2; v0.4: audio language in stream ranking, §6.3; v0.3: qualety as the conformance gate, §4.1; v0.2: the agent repo is now hearth). Nothing is built yet. The first milestone (M0) is a
manual hardware check, and parts of this spec stay provisional until it passes.

## 1. What this is

A streaming tool for a family agent. A message on Signal such as *"play Dune Part Two
with Hebrew subtitles"* or *"skip back 30 seconds"* makes the Raspberry Pi:

1. switch on the projector and set it to the Pi's input,
2. find the title through Stremio addons,
3. play it full screen with mpv,
4. load subtitles, and
5. accept commands while it plays: pause, seek, subtitles, volume, stop and power off.

pi-cinema provides the **tools**. The agent, the Signal channel, approvals and sessions all
belong to the existing project
[`NavehBrenner/hearth`](https://github.com/NavehBrenner/hearth) (formerly
`whatsapp-pi-agent`; its internal names still use the `wpa` prefix). hearth runs OpenClaw
on the same Pi with signal-cli as the channel. The only change pi-cinema needs there is
config: one new agent and one MCP server entry (§8). hearth tracks that side as
[NVB-110](https://linear.app/naveh-brenner/issue/NVB-110), with its own spec in
[`docs/specs/cinema-agent.md`](https://github.com/NavehBrenner/hearth/blob/main/docs/specs/cinema-agent.md).

### Goals

- The family can start and control a film from Signal without touching a remote.
- The agent gets a **small, fixed set of verbs**. It never gets a shell, arbitrary URLs or
  raw stream identifiers.
- The projector is turned off safely. pi-cinema never cuts its power, because the
  EB-FH52 has a lamp that needs its cooldown.
- It still works when the agent misbehaves. Every tool validates its inputs, and the
  player keeps running if the agent session ends.

### Non-goals (v1)

- Torrent playback. Only streams with a direct HTTP(S) `url` are played, and torrent-only
  results are dropped. Torrent support could come later as a separate engine (§12).
- Running Nuvio itself, Kodi, or any on-screen interface beyond mpv's own OSD.
- Bundling, naming or recommending specific stream addons. The owner configures the addon
  URLs, and the repo ships none (§6.4).
- DRM services (Netflix and similar).
- More than one screen, or more than one film playing at a time.

## 2. Hardware and environment

| Item | Value | Notes |
|---|---|---|
| Host | Raspberry Pi 5, 8 GB, 64-bit Pi OS | The same Pi that runs hearth (OpenClaw gateway, signal-cli, Waydroid) |
| Kernel | `kernel8.img` (4 KB pages) | Already required by hearth's Waydroid setup |
| Projector | **Epson EB-FH52**, 1080p, lamp, 16 W built-in speaker | Built-in wireless LAN and Miracast. No wired LAN, no PJLink, no HDMI-CEC (checked 2026-12-18, §7) |
| Video link | HDMI cable from the Pi to the projector's HDMI2 input (Pi side: HDMI-A-2) | The Microsoft wireless display dongle on HDMI1 is not used by pi-cinema |
| Audio | A paired Bluetooth speaker (JBL Clip 4) when it's on, otherwise HDMI audio to the projector's speaker | Bluetooth adds roughly 150–250 ms of audio lag (SBC). §2.1 |
| Control link | Projector on the home Wi-Fi, controlled through Epson Web Control | §7. Its standby is Communication On, so it can be woken over the network |

### 2.1 Found on the first run (2026-12-12)

- **Display.** The Pi runs a labwc desktop session for uid 1000, and mpv draws on it as a
  Wayland client. labwc ignores `--fs` on the window mpv opens when leaving `--idle`, so
  `play` re-applies fullscreen once the video is up.
- **Popups.** Desktop components (the panel's Bluetooth applet, for one) can put dialogs over
  the film. The cinema display must run no panel or notification source: a kiosk-style
  session. The agent is never expected to close dialogs.
- **Audio.** Audio goes through the desktop session's PipeWire. On `play`, in parallel with
  opening the stream, cinemad connects the chosen speaker if it isn't already (it also
  reconnects by itself when switched on), waits for PipeWire to switch to it, and unmutes
  it or sets `speaker_volume` when its sink is at 0 (the JBL came back at 0). The `play`
  message says where the sound is; a speaker that's off means HDMI. The chosen speaker is
  the one last picked from chat (saved in the state dir), else config's `speaker`.
- **Pairing from chat (#33).** The agent can scan for speakers and pair one
  (`speakers`, `speaker_pair`, §5). This used to be ruled out so a chat message couldn't
  bond something nearby to the Pi. What holds that line now: the agent only sees handles
  (`s1`), never addresses; only audio sinks are listed or paired; pairing is Just Works
  only (`bluetoothctl --agent NoInputNoOutput`), so a device that wants a PIN is refused;
  device names are cleaned like stream labels (anyone nearby can name a device anything);
  `speaker_pair` and `speaker_forget` are tools of their own so hearth can ask the owner to
  approve each call (§5, Approvals); and someone has to put the speaker in pairing mode.
  The scan is classic Bluetooth only (`scan bredr`, 10 s): A2DP speakers are classic, and
  a speaker that isn't in pairing mode is seen only over LE, with no audio class, so it
  isn't listed (found on the Pi, 2026-12-19). Pairing itself, and whether the desktop's
  Bluetooth applet shows a dialog over the film while it runs, is still to be checked.
- **Subtitle delay.** mpv's `sub-delay` sign is confirmed: positive shows subtitles later.
  The right value depends on the release and the subtitle file (+1200 ms on the first film),
  so it stays a tool and not config.
- **Service (test deploy).** cinemad runs as a systemd *user* service of the desktop user
  (`deploy/systemd/pi-cinema.service`), from the root-owned `/opt/pi-cinema`, with
  `NoNewPrivileges=yes` because that user has sudo. A user service gets the Wayland
  display and PipeWire for free. The separate `cinema` user of §3 waits on Q7.
- **mpv at boot.** Right after a reboot mpv missed its 10 s startup window twice and came
  up on the third try, about 25 s after cinemad. cinemad's restart loop covers it. If it
  gets worse, raise `STARTUP_TIMEOUT_S` rather than ordering the unit after the desktop
  (labwc isn't a systemd unit here).
- **Addons can be very slow.** The owner's main addon takes about a minute on a title's
  first request and 15–25 s once warm (§6.2).

The Pi 5 decodes HEVC in hardware and H.264 in software. Software H.264 is fine at 1080p,
which matches the projector, so stream ranking prefers ≤1080p and HEVC where it can (§6.3).

## 3. Architecture

```
 family ── Signal ──▶ OpenClaw gateway (hearth)            uid openclaw, hardened unit
                         │  agent "cinema"
                         │  tools.alsoAllow = cinema__*
                         ▼
                   cinema-mcp (stdio MCP server)        spawned by the gateway; thin
                         │  JSON over unix socket
                         ▼  /run/pi-cinema/control.sock
                   cinemad (systemd service)            uid cinema; groups video, render, audio
                    ├─ catalog: Stremio addon client    HTTPS to configured addons
                    ├─ player: owns one mpv process     mpv --idle --input-ipc-server (--mpv-socket)
                    ├─ projector: Epson Web Control     HTTP to the projector (ESC/VP21)
                    └─ state: choices, resume points    /var/lib/pi-cinema
```

### Why two processes

- **The gateway unit cannot drive a display.** hearth's gateway runs with
  `ProtectSystem=full` and no device access (see hearth CHANGELOG, NVB-99 to NVB-101), and an
  MCP child inherits that. mpv needs `/dev/dri`, the audio devices and `/dev/cec0`.
  Changing the gateway's hardening is not an option. The same rule is behind hearth's
  `systemd-run` fix in NVB-101.
- **Playback has to outlive an agent turn.** An MCP server lives only as long as the
  gateway keeps it. The film must keep playing across idle timeouts, session resets and
  gateway restarts.
- **Credentials stay out of the gateway.** Addon URLs often embed API keys (§6.4). Only
  `cinemad` reads them, so they never enter OpenClaw's config or auth store. This keeps the
  spirit of hearth ADR 0013.

`cinema-mcp` holds no state and no secrets. It translates MCP tool calls into socket
requests and formats the replies.

### Two sockets, two directories

The control socket's directory is shared with the gateway through a group. mpv's own IPC
socket is a full command interface: `loadfile` takes any URL or path, and `run` executes
programs as cinemad's user. So it lives where only cinemad's user can reach it
(`--mpv-socket`), **never** next to the control socket. A file mode on mpv's socket is not
enough on its own: one umask or ACL change would hand the gateway a shell.

### The agent never handles an identifier

This follows hearth ADR 0009. `streams()` returns **choice ids** such as `c3`, which are
short-lived handles `cinemad` keeps in memory, and never the stream URL. `play(choice_id)`
resolves the handle inside `cinemad`. So the agent cannot be talked into playing an
arbitrary URL, and it cannot leak a URL that embeds a key.

### Untrusted input

Addon responses (titles, descriptions, stream labels) are third-party text, and they reach
the model. A stream title could carry a prompt injection. `cinemad`:

- returns only the fields listed in §5, each truncated (titles to 120 characters, labels
  to 80),
- strips control characters and anything that looks like markup,
- never returns raw `description` fields.

The agent's tool set is the main defence. Even an injected agent can only play, pause,
seek or power off.

## 4. Repository layout and conventions

Same conventions as hearth, so the same habits and CI apply:

- **Python 3.11** (the Pi's version), **uv** with a committed `uv.lock`, CI runs `--locked`
- **mypy strict** with hearth's extra flags, plus `pytest`. CI runs both on 3.11
- **ruff** for lint and format, and **[qualety](https://github.com/NavehBrenner/qualety)** for
  structural conformance (§4.1). Wired as `poe` tasks the same way as in `kevin`: `poe check`
  = lint → typecheck → structure → test, and CI runs the same steps
- Pins are bounded. `ruff` and `qualety` are pre-1.0 and gate CI, so their ceiling is the
  **minor** (`qualety>=0.4,<0.5`), as in kevin's AGENTS.md
- `CHANGELOG.md` updated in every PR that changes behaviour, including findings from the
  hardware
- `AGENTS.md` with the same rules: plan before change, `.local/` for machine-local
  coordinates, no secrets in the repo
- `.gitattributes` with `eol=lf`. The canonical checkout lives on WSL

```
pi-cinema/
├── SPEC.md                    this file
├── README.md
├── AGENTS.md
├── CHANGELOG.md
├── pyproject.toml / uv.lock / .python-version
├── qualety.config.json        structural rules (§4.1)
├── src/pi_cinema/
│   ├── daemon/                cinemad: socket server, wiring
│   ├── catalog/               Stremio addon client, ranking, sanitising
│   ├── player/                mpv process + JSON IPC client
│   ├── projector/             epson.py (Web Control transport), projector.py (power, input)
│   ├── state.py               resume points, choice table
│   ├── protocol.py            socket request/response types (shared)
│   └── mcp/                   cinema-mcp server
├── deploy/
│   ├── install.sh             idempotent; creates user, dirs, units
│   ├── cinema-mcp.sh          launcher (hearth's PYTHONPATH lesson, §8)
│   └── systemd/pi-cinema.service
├── config/example.config.toml
├── docs/
│   ├── OPEN-QUESTIONS.md
│   ├── decisions/             ADRs, starting with 0001 (two-process split)
│   └── runbooks/01-hardware-check.md   (M0)
└── tests/
    ├── fixtures/addons/       recorded addon JSON. CI never calls a live addon
    └── fakes/                 fake mpv IPC server (the fake projector is in test_projector.py)
```

### 4.1 Conformance with qualety

`poe structure` runs `python -m qualety check` (the venv-safe entry point kevin uses). It is
part of `poe check`, gates every PR in CI, and is the conformance bar for any agent writing
code in this repo. Passing it is part of "done" for every issue.

Starting config:

```json
{
  "plugins": ["@qualety/python"],
  "ruff": false,
  "rules": {
    "python/single-source-threshold": ["error", {
      "names": ["*_TTL*", "*_MINUTES", "*_MIN", "MAX_*", "*_GB"],
      "arms": { "exact": true, "normalized": true, "embedNames": false }
    }]
  }
}
```

- **`@qualety/python` recommended set, all on.** This is a new repo with no legacy, so it
  starts strict: `no-unnecessary-def`/`-class`, `public-exports-tested`, `require-typed-public`,
  `no-public-any`, `no-mutable-default`, `no-bare-except`, `no-silent-except`,
  `no-open-without-with`, `no-sys-path-hack`. The `self._attr.method()` false positive that
  made kevin turn the first two off is fixed upstream (qualety #132, before 0.4.0).
- **`"ruff": false`.** Ruff already gates through `poe lint` with this repo's own settings, so
  qualety's bundled ruff phase would be a second source of truth (kevin found 120 false
  findings that way).
- **`single-source-threshold` on (name and token arms, no embeddings).** pi-cinema is full of
  outcome-deciding numbers: addon timeouts, the 1080p ranking cap, size bounds, choice-id TTL,
  auto-off minutes. Each must live in exactly one place (config or one constants module), not
  be redeclared in the player and the ranker. Exact names always match. The normalized arm is
  gated by qualety's keyword list (`timeout`, `cap`, `limit`, `threshold`, …) plus the `names`
  globs above for pi-cinema's TTLs, minutes and size bounds. The embedding arm is off, so this
  needs no `@qualety/dry` and no model.
- **Turning a rule off needs a written reason.** Same rule as kevin: an `"off"` entry gets a row
  in AGENTS.md saying why, with an upstream issue link if it's a false positive. Re-check the
  list whenever qualety is bumped.
- **Not in v1:** `@qualety/dry` (needs the `dupehound` binary, and MiniLM weights for semantic
  DRY). Revisit once the codebase is big enough for duplication to be a real risk.

## 5. Agent tools (MCP surface)

The server is named `cinema`, so OpenClaw exposes the tools as `cinema__<name>`. Every
tool returns a short JSON object with an `ok` flag, plus a `message` the agent can relay
almost word for word. Errors are values, not exceptions.

| Tool | Arguments | Returns / effect |
|---|---|---|
| `search` | `query: str`, `kind: "movie" \| "series" = "movie"` | Up to 8 `{title_id, name, year, kind}`. `title_id` is the IMDb id from Cinemeta |
| `episodes` | `title_id`, `season: int` | `{episode, name}` list for that season |
| `streams` | `title_id`, `season?`, `episode?` | Up to 6 ranked `{choice_id, label, quality, size_gb?, addon}`. Direct-HTTP streams only |
| `play` | `choice_id`, `resume: bool = true` | Starts mpv full screen and applies the default subtitle preference. If the projector is off, the film loads paused and starts by itself once the projector is on and showing the Pi (§7.2). Resumes from the saved position if one exists |
| `status` | — | `{state: idle\|loading\|playing\|paused, title?, position_s?, duration_s?, subtitle?, audio?, volume?, projector: off\|warming\|on\|cooling\|unknown}` |
| `pause` / `resume` | — | Toggle playback. `resume` turns the projector back on if auto-off turned it off (§7.3) |
| `seek` | `seconds: int`, `mode: "relative" \| "absolute" = "relative"` | Clamped to `[0, duration]`. Returns the new position |
| `subtitles` | `action: "list" \| "set" \| "off" \| "delay"`, `lang?`, `track_id?`, `delay_ms?` | `list` merges embedded tracks with addon subtitles (from subtitle addons). `set` picks one by language or id. `delay` adjusts sync (±10 000 ms) |
| `audio_track` | `action: "list" \| "set"`, `track_id?` | For multi-language releases |
| `volume` | `level: int` (0–100) | mpv volume. Projector volume stays where it is |
| `fullscreen` | — | Re-fits mpv's window to the screen (labwc sometimes leaves it small and off-centre, §2.1). Reports the window and screen sizes. `play` does the same check itself |
| `stop` | — | Stops playback and saves the resume point. The projector's idle count (§7.3) starts again |
| `projector` | `action: "on" \| "off" \| "status"` | Direct power control. `on` waits for warm-up and switches to the Pi's input. `off` stops playback first. `status` gives the power state and the input on screen |
| `speakers` | `action: "list" \| "scan" = "list"` | Up to 8 `{speaker_id, name, paired, connected, in_use}`, audio sinks only. `list`: paired speakers. `scan`: a 10 s discovery. `speaker_id`s (`s1`…) last 30 minutes (§2.1) |
| `speaker_use` | `speaker_id` | Sends the sound to a paired speaker, now and for later films (saved across restarts) |
| `speaker_pair` | `speaker_id` | Pairs (Just Works only), trusts, then as `speaker_use`. **Owner approval** |
| `speaker_forget` | `speaker_id` | Unpairs. If it was in use, sound goes back to config's speaker, or HDMI if that was it. **Owner approval** |

The tools **cannot** open a URL, a path, a shell, or change config, and they cannot see
the addon list beyond each addon's display name, or a Bluetooth address.

### Defaults the agent does not have to ask about

- Subtitle preference: `["he", "en"]` (config). `play` applies the first language that is
  available. It prefers addon subtitles matched to the release, and falls back to embedded
  tracks.
- If several streams rank close, `play` picks the top one and tells the user it did. The
  agent asks only when `streams` comes back empty or when search finds no clear match.

### Approvals (configured in hearth, not here)

`projector off` and `stop` are cheap to undo except for the lamp cooldown. Suggested
OpenClaw setting: no approval for any `cinema__*` tool, except `cinema__speaker_pair` and
`cinema__speaker_forget`, which the owner approves on every call: pairing bonds a device to
the Pi, and anyone in the room (or an injected stream label) can ask for it. Revisit if the
family finds that anyone in the group can switch off someone else's film too easily.

## 6. Catalog: the Stremio addon client

### 6.1 Protocol

Stremio addons are plain HTTPS + JSON. The client implements only these routes:

```
GET {base}/manifest.json
GET {base}/catalog/{type}/{catalogId}/search={query}.json      (Cinemeta, for search)
GET {base}/meta/{type}/{id}.json                                (episode lists)
GET {base}/stream/{type}/{id}.json          id = tt123 | tt123:1:2 (series)
GET {base}/subtitles/{type}/{id}.json
```

At startup the daemon reads each addon's manifest and routes requests only to addons
whose `resources` and `types` cover the request.

### 6.2 Requests

- Query stream addons in parallel. `streams` gives up after `stream_timeout_s` (default
  8 s, 90 s on the Pi) and returns whatever arrived.
- Each HTTP request has its own bound, `request_timeout_s` (default 8 s, **240 s on the
  Pi**, where the owner's addon takes 15 s to 3 min). When it's longer than
  `stream_timeout_s`, a request that's still running when `streams` returns carries on in
  the background and lands in the cache. `streams` names that addon in `searching`, and
  the agent tells the family to ask again in a couple of minutes. One request per URL is in
  flight at a time. A push notification when it lands is a possible follow-up (needs
  OpenClaw hooks ingress; #26 has the research).
- Subtitle addons get their own 10 s bound, because `play` waits on them.
- Cache each response for 10 minutes (in memory), so asking again doesn't refetch.
- One slow or failing addon never fails the call. It is dropped and named in the reply.

### 6.3 Filtering and ranking

1. Drop streams that have no `url`, or an `infoHash` only (torrent).
2. Parse quality from `name`/`title`/`behaviorHints` (2160p/1080p/720p/480p), and codec
   (HEVC/x265/H.264) and size where they're present.
3. Rank by: first, a stream whose label names audio languages, none of them in
   `audio_langs` (a Hindi-only dub), goes after every other stream. Words of the title itself
   don't count as languages. Then ≤1080p before 2160p (the projector is 1080p, and 4K wastes
   bandwidth and CPU), then HEVC over H.264 at the same resolution, then a reasonable size
   (1–15 GB for a film), then addon order in config.
4. Return the top 6 with choice ids. The choice table keeps them for 30 minutes. Labels drop
   a leading film name and year, since the reply carries the title already.

The ranking is a pure function with fixture tests. It's the part most likely to need
tuning.

### 6.4 Addon config is a secret

Addon URLs are configured as a list. Many embed tokens such as debrid keys, so the whole
list counts as a credential:

- It lives in `/etc/pi-cinema/addons.toml`, root-owned, `0640`, group `cinema`. It's
  never in the repo and never in OpenClaw's config.
- Logs redact everything after the host name.
- The tools show only each addon's `manifest.name`.

The repo's example config contains **only Cinemeta** (metadata) and placeholders.

## 7. Projector control

### 7.1 Backend

The EB-FH52 has no PJLink and no HDMI-CEC, and its ESC/VP.net port (TCP 3629) refuses the
handshake. Checked on 2026-12-18: Epson's EB-FH52 guide lists neither, the projector's
PJLink port is closed, and it acknowledged no CEC message on `/dev/cec1` (#7, #8). It
does take ESC/VP21 commands through **Epson Web Control**, its built-in web interface:

```
GET http://<host>/cgi-bin/json_query?jsoncallback=PWR?
    digest auth, user EPSONWEB (password: Web Control Password, none by default)
    Referer: http://<host>/cgi-bin/webconf          (401 without it)
→ {"projector": {"feature": {"reply": "01", "error": false}}}
```

| Backend | How | State readable? | Input select? |
|---|---|---|---|
| `epson` | Web Control as above: `PWR ON`/`PWR OFF`/`PWR?`, `SOURCE A0`/`SOURCE?` | Yes: `PWR?` 00/04 off (04 = standby, network on), 01 on, 02 warming, 03 cooling | Yes: 30 = HDMI1, A0 = HDMI2 |
| `null` | Does nothing, reports `unknown` | No | No |

`projector/epson.py` is the transport (one command at a time). `projector/projector.py` has
the power and input logic over any ESC/VP21 transport, so another Epson transport (serial,
ESC/VP.net) would only replace the first.

**Measured on the EB-FH52 (2026-12-18):** `PWR OFF` reaches standby (`04`) in ~2.5 s, and
Web Control keeps answering in standby. `PWR ON` is on after ~73 s; for the first ~40 s
every query answers an error, then `02` (warming). After power on it returns to the last
input. The Pi is HDMI2 (`A0`): switching the Pi's output off dropped the signal on A0 only.

### 7.2 Power-on sequence (`play`, or `projector on`)

1. Read the state. If `cooling`, wait for `off` (up to `COOL_DOWN_S`, 15 s).
2. If not on, send `PWR ON` and poll `PWR?` every 2 s until `on`, up to `WARM_UP_S` (100 s;
   under cinema-mcp's 120 s call timeout). An error reply during warm-up counts as not on
   yet.
3. If `SOURCE?` isn't `pi_input`, switch to it.

`projector on` runs this and answers when it's done. `play` doesn't wait: warm-up is longer
than an agent should wait for an answer. If the projector isn't on, `play` sets mpv to
paused, opens the film, answers ("the projector is warming up; the film starts by itself
when it's on, in about a minute"), and runs the sequence in the background, unpausing when
it's done. If that fails, the film stays paused and `status` says why. If the projector
can't be reached at all, `play` plays anyway and says to turn it on by hand. `stop`,
`projector off` and a new `play` cancel a power-on still in progress.

ponytail: SPEC used to wait for the Pi's HDMI connector to report `connected` before
starting mpv. The Pi's output stayed enabled at 1920×1080 through a projector power cycle
(2026-12-18), and the film is paused until the projector is on, so that wait isn't built.

✅ **Checked on the Pi (2026-12-18):** from standby, `play` answered in 3.7 s and the film
started by itself 73 s later on HDMI2; `projector on` took 76 s. The projector's web server
drops the odd request around power changes, so every command gets `ATTEMPTS` (3) tries and
a dropped poll during warm-up counts as "not yet".

### 7.3 Power-off and auto-off

- `projector off` stops playback, saves the resume point and sends power off. **pi-cinema
  never cuts mains power, and the docs never suggest a smart plug.**
- Auto-off (#9): the projector is the Pi's screen and sleeps like a laptop's. The Pi itself
  never sleeps (it also runs the family agent). After `auto_off_min` (15) minutes with
  nothing happening on screen, cinemad turns the projector off. Something is happening when:
  - a film is playing in mpv;
  - someone uses the Pi's keyboard or mouse, or an app holds an idle inhibitor (Chromium
    playing YouTube, mpv playing). labwc reports this through ext-idle-notify; cinemad
    reads it with `swayidle`. Without swayidle only cinemad's own signals count;
  - a control op that changes the screen: `play`, `pause`, `resume`, `seek`, `subtitles`,
    `audio_track`, `volume`, `fullscreen`, `stop`, `projector on`. Not `status`;
  - the projector has just come on, by cinemad or its own remote: the count starts then.
- It never turns off a projector showing another input (a phone cast to HDMI1), nor one
  warming up. It looks every 30 s.
- A paused film stays loaded where it was, because there are no resume points yet (#14).
  `resume` (or `play`) turns the projector back on; the film continues once it is on.
- `status` gives `auto_off_in_min` while the count runs, and says when the projector turned
  itself off.

### 7.4 Projector settings this depends on

- Network: projector joined to the home Wi-Fi (Network > Wireless LAN > Connection Mode
  **Advanced**, not its built-in access point), DHCP on. A DHCP reservation in the router
  is a later improvement (#30).
- ECO > Standby Mode **Communication On**, so Web Control answers in standby. Without it the
  projector can be turned off over the network but never on.
- Network > Network Configuration > Basic > **Web Control Password**: none set yet (#30).
  When set, it goes in `/etc/pi-cinema/projector.toml`.

## 8. Integration with hearth (OpenClaw)

Changes in **hearth**, as one PR there after M4 **and after hearth upgrades OpenClaw** (NVB-109). The config below is written against `agents.entries`, which replaces the `agents.list` hearth uses today:

1. **New agent `cinema`**: `tools.profile: "minimal"`, `tools.alsoAllow` = exactly the
   `cinema__*` tools, no `exec`, no file tools, no web search. Its own workspace and
   `agentDir`, according to hearth's rules (ADR 0010/0012).
2. **MCP server entry `cinema`**: `command: /usr/local/bin/cinema-mcp`, no `env` secrets.
   The launcher sets the interpreter and path itself, because OpenClaw strips `PYTHONPATH`
   from stdio servers (hearth `deploy/mcp-server.sh`).
3. **Routing**: a dedicated Signal group ("Cinema") with family members on
   `groupAllowFrom`, bound to agent `cinema`. Optionally, the owner's DM can also reach it.
   Session scope stays `per-sender`, as in hearth today.
4. **Socket access**: `cinema-mcp` runs as uid `openclaw`, so add `openclaw` to group
   `cinema` (socket mode `0660`). Check that the gateway unit's sandboxing doesn't hide
   `/run/pi-cinema` (the NVB-101 lesson: verify from inside the unit, not from a login shell).
5. **Context clearing**: see §9.

`cinemad` is started by systemd from this repo, not by hearth. If hearth is down, the film keeps
playing.

## 9. Sessions and context clearing

OpenClaw handles session resets itself. hearth doesn't build anything for it.

- hearth's config sets no `session.reset`. On the pinned OpenClaw (`2026.7.1-2`) that means
  the default **daily reset at 04:00**. Newer releases changed the default to `none`
  (compaction only). hearth's upgrade spec (NVB-109) sets it explicitly, and also checks the
  shipped code for a per-agent reset (Q3).
- An **idle reset** exists (`mode: "idle"`, `idleMinutes`). It can be set globally, per
  chat type (`resetByType.direct/group/thread`) or per channel (`resetByChannel`).
- The docs found so far show **no per-agent reset**. An idle rule for groups would also
  apply to every other group room. → **Q3**.

Wanted behaviour for `cinema`: a new session after **60 minutes idle**, and also daily.
The tools hold no conversation state. Everything that must survive (resume points, what's
playing) lives in `cinemad`, so a reset never loses anything that matters. The agent
calls `status` when it needs to know what's playing.

## 10. Configuration

```toml
# /etc/pi-cinema/config.toml  (non-secret; example in config/example.config.toml)
[player]
subtitle_langs = ["he", "en"]
audio_langs    = ["en", "he"]
hwdec          = "auto"          # M0 confirms
fullscreen     = true
speaker        = "28:FA:19:A6:D1:09"  # optional: an already-paired Bluetooth speaker
speaker_volume = 0.55            # set when its sink comes back at 0 (§2.1)

[projector]
backend        = "epson"         # epson | null (§7.1)
host           = "192.168.1.50"  # host name or IP, no scheme or path
pi_input       = "A0"            # ESC/VP21 source code: 30 = HDMI1, A0 = HDMI2
auto_off_min   = 15              # idle minutes before the projector sleeps (§7.3)

[catalog]
search_addon   = "https://v3-cinemeta.strem.io"
stream_timeout_s = 8             # the Pi uses 90 (§6.2)
request_timeout_s = 8            # the Pi uses 240 (§6.2)
max_streams    = 6
```

Secrets live in separate files (`addons.toml`, `projector.toml`), `0640 root:cinema`.
`projector.toml` (`password = "…"`, the Web Control password) is optional: without it
cinemad uses no password, which is the projector's default (#30).

## 11. Milestones

Each milestone ends with something checked on the Pi itself and written in the CHANGELOG.

**M0 — Hardware check (manual, runbook 01). Blocks M3 and the defaults in §7.**
1. Connect the Pi to the projector's HDMI input. Play a local test file with
   `mpv --vo=gpu --hwdec=auto` from a console. Check picture, HDMI audio from the projector
   speaker, and 1080p mode.
2. Check that this works alongside hearth's Waydroid. Does mpv get the display (DRM master)
   while Waydroid's compositor runs? → **Q1**.
3. Join the projector to the home Wi-Fi, enable PJLink with a password, set standby to
   Communication On. Then, from the Pi with the projector in standby:
   `printf '%%1POWR ?\r' | nc <ip> 4352`. Record whether it answers, and whether
   `POWR 1` wakes it.
4. Record the `INPT` code for the Pi's HDMI port.
5. CEC: `cec-ctl -d /dev/cec0 --playback -S`. Does the Epson appear, and do
   `--image-view-on` and `--standby` work?
6. Measure warm-up and cooldown times.
7. Write the results into `docs/OPEN-QUESTIONS.md` and pick the backend.

**M1 — Player.** `cinemad` skeleton, socket protocol, mpv lifecycle (one long-lived
`--idle` process, restarted if it dies), play from a URL given *internally* (test only),
pause, seek, status, subtitles (`sub-add`, `sid`, `sub-delay`), audio tracks, volume.
Tests against a fake mpv IPC server. Check on the Pi with a public-domain stream.

**M2 — Catalog.** Manifest loading, Cinemeta search, episodes, streams with filter and
ranking, subtitles, sanitising, redaction, choice table. Fixture tests only.

**M3 — Projector.** Epson Web Control backend, power-on sequence, auto-off. Tests against
a fake projector. Check on hardware. (Planned as PJLink and CEC; the EB-FH52 has neither,
§7.1.)

**M4 — MCP server.** `cinema-mcp` with the §5 tools, launcher script, install script,
systemd unit. Check with `openclaw mcp probe` from inside the gateway unit.

**M5 — hearth integration.** The §8 PR in hearth (NVB-110). End-to-end test from Signal: "play
<public-domain film>", then seek, Hebrew subtitles, stop, projector off.

**M6 — Polish.** Resume points, "continue what we were watching", a replies style that
works for family members writing in Hebrew, stats in `status`.

## 12. Open questions

| # | Question | Settled by |
|---|---|---|
| Q1 | Can mpv take the HDMI output (DRM/KMS) while Waydroid's Wayland compositor runs on the same Pi? If not: run mpv under a minimal compositor (cage), or have Waydroid run headless | M0 step 2 |
| Q2 | Does the EB-FH52 keep Wi-Fi up in standby with Communication On, so PJLink can wake it? Does it have a wired LAN port as a fallback? | ✅ 2026-12-18: yes, it answers in standby and wakes on `PWR ON`, but through Epson Web Control, since it has no PJLink. No wired LAN (§7.1) |
| Q3 | Can OpenClaw reset sessions per agent? If not: give `cinema` its own channel account, or accept a global group idle rule, or a timer calling the OpenClaw sessions CLI for that agent | Read the shipped `dist/` of the pinned version, as in hearth ADR 0012 |
| Q4 | Does HDMI Link (CEC) work on this model, and on which input? | ✅ 2026-12-18: no. The EB-FH52 has no HDMI Link; nothing acknowledged on `/dev/cec1` (#8) |
| Q5 | Torrent-only results: add an engine later (Stremio streaming server or similar), or stay direct-HTTP only? | After a month of use. How often is `streams` empty? |
| Q6 | Should anyone in the family group be able to power off, or only the owner? (`toolsBySender` in hearth can express either) | Family use |
| Q7 | Audio and Bluetooth go through uid 1000's PipeWire session. Can cinemad run as a separate `cinema` user (§3) and still play through it, and how (a PipeWire socket shared through a group, or running as the session user)? | On the Pi, in #11. Until then: a user unit for uid 1000 with `NoNewPrivileges` (§2.1) |
