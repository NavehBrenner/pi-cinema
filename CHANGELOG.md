# Changelog

Every PR that changes behaviour adds a line here, including findings from the hardware.

## Unreleased

- Speakers from chat (#33): four new ops and cinema-mcp tools, 18 in all. `speakers`
  lists paired speakers or scans for nearby ones (10 s), handing out `s1`-style ids instead
  of Bluetooth addresses. `speaker_use` switches the sound to a paired speaker,
  `speaker_pair` pairs a new one (Just Works only, audio sinks only) and switches to it,
  `speaker_forget` unpairs. The choice is saved in the new `--state-dir`
  (`~/.local/state/pi-cinema` in the user unit) and beats config's `speaker`. SPEC §2.1 no
  longer rules out pairing from chat; hearth should require the owner's approval for
  `speaker_pair` and `speaker_forget` (§5).
- Checked on the Pi (2026-12-19, #33, silent checks only): `bluetoothctl --timeout 10
  scan bredr` works non-interactively as the desktop user and takes 10.0 s; its output
  wraps colours in readline `\x01`/`\x02` markers, now stripped. A speaker that isn't in
  pairing mode (a nearby EDIFIER) shows up over LE only, with no audio class or Audio Sink
  service, so it is correctly not listed; the scan is classic-only (`bredr`) to skip LE
  noise (phones, tags). systemd 252 maps a user unit's `%S`/`StateDirectory=` to
  `~/.config`, so the unit names `~/.local/state/pi-cinema` itself.
- Auto-off (#9): the projector sleeps like a laptop's screen. After 15 minutes
  (`auto_off_min`) with nothing happening on screen, cinemad turns it off. A playing film,
  keyboard or mouse use on the Pi, an app holding an idle inhibitor (YouTube in Chromium),
  a control op that changes the screen, or the projector coming on all start the count
  again. It never turns off a projector showing another input. A paused film stays loaded,
  and `resume` turns the projector back on. `status` gives `auto_off_in_min`.
  `paused_max_min` is gone from the config.
- Checked on the Pi (2026-12-18, #9), with `auto_off_min = 2`: with nothing playing the
  projector turned itself off 2 min after cinemad started. Dune: Part Two, played with the
  projector off, warmed up and started; paused at 62 s, the projector slept 2.5 min later
  (the timer looks every 30 s) with the film still loaded; `resume` turned it back on and the
  film carried on from 62 s about 75 s later. A paused mpv holds no idle inhibitor, so the
  desktop went idle. YouTube in Chromium (151, Wayland) kept the projector on 4.5 min
  against the 2 min timeout; 2 min after Chromium closed, it turned itself off.
- Projector control over the network (#7): a new `epson` backend drives the EB-FH52
  through Epson Web Control. `play` turns the projector on and switches it to the Pi; if it
  was off, the film loads paused and starts by itself once the projector is on. New op and
  cinema-mcp tool `projector` (`on`, `off`, `status`), 14 tools in all. `status` reports the
  projector. Config: `backend = "epson"`, `pi_input` is now an ESC/VP21 source code (`A0`),
  `projector.toml` is optional. The `pjlink` and `cec` backends are gone from the config
  before they were built.
- Hardware findings (2026-12-18, #7, #8): the EB-FH52 has no HDMI-CEC and no PJLink, and
  its ESC/VP.net port refuses the handshake. Web Control works with the default login, also
  in standby. `PWR OFF` to standby in ~2.5 s; `PWR ON` to on in ~73 s, answering errors
  for the first ~40 s. The Pi is on HDMI2 (`SOURCE A0`). Turning the Pi's output back on
  with `wlr-randr --mode 1920x1080` picked 23.976 Hz; `@60.000000` restores 60 Hz.
- Hardware finding (2026-12-18, #7): the projector's web server drops the odd request
  around power changes. One timed out ~8 s after `PWR OFF`, and `projector on` failed
  although the projector had taken the command. Commands now get 3 tries, and a dropped poll
  during warm-up counts as "not yet". Checked on the Pi afterwards, through cinema-mcp with
  the projector off: `play` (Dune: Part Two) answered in 3.7 s, paused; the projector
  warmed up, switched to HDMI2 and the film started by itself 73 s later. `projector off`
  stopped the film, `projector on` took 76 s, `status` reported both. The Pi's output stayed
  connected at 1920x1080 60 Hz throughout.
- cinema-mcp gets the rest of its tools (#24): `episodes`, `status`, `pause`, `resume`,
  `volume`, `audio_track` and `fullscreen`, 13 in all. Each is one cinemad op.
- New cinemad op `fullscreen`, and `play` now checks the picture (#24). Hardware finding
  (2026-12-12): even with the toggle after `vo-configured`, the film sometimes came up
  off-centre. Both now compare mpv's window (`osd-dimensions`) with the screen
  (`display-width`/`display-height`) and toggle once more if they differ. When it still
  doesn't fit, `play` says so and the `fullscreen` op returns `ok: false` with both sizes.
- Hardware finding (2026-12-13, #24): with that first version, 2 of 3 plays still ended at
  1920x816. A timeline of mpv's window showed why: the window appears at 1920x1080 and
  labwc shrinks it 0.25 s later, so the check passed in the gap. Now the size must hold for
  `FIT_STABLE_S` (1 s) before it counts, and a window that already fills the screen isn't
  toggled. After the change: 4 of 4 plays ended at 1920x1080, `play` took 8-10 s, and in the
  traced run the window came up full screen with no toggle at all. The Pi's mpv 0.35.1 has
  `display-width`/`display-height`. The `fullscreen` tool restored a window broken by hand
  (1920x816 to 1920x1080), and the other new tools all worked against a real film.

- Hardware finding (reboot test): cinemad came back by itself as a user service, but mpv
  missed its 10 s startup window twice during boot before starting. The log now says "no
  IPC socket within 10.0s" instead of an empty "mpv failed:".
- Bluetooth speaker on `play` (#25, **untested on the Pi**: merged before the owner's
  speaker test; `speaker` isn't set in the Pi's config yet): `[player] speaker` (an already-paired address) and
  `speaker_volume`. In parallel with opening the stream, `play` connects the speaker if it
  isn't connected, waits for PipeWire to make it the output, and fixes a sink at volume 0
  or muted (found on the Pi: the JBL reconnected at 0). The message says where the sound
  is: "sound on the speaker", or "sound on the projector: the speaker isn't on". It never
  pairs.
- cinemad survives a reboot (#11, first slice): `deploy/systemd/pi-cinema.service`, a
  systemd user service for the desktop user, running from `/opt/pi-cinema` with
  `NoNewPrivileges=yes`; install notes in `deploy/README.md`. cinemad now stops mpv on
  SIGTERM/Ctrl-C, and refuses to start while another cinemad is live on the control
  socket (a stale one is still replaced). Both were found on the Pi: two cinemads ran at
  once and the family's `stop` reached the wrong one.
- cinema-mcp `stop` tool (cinemad's `stop` op), so the family can end a film. The rest of
  #24 (pause, resume, status, volume, episodes, audio_track) is still to come.
- Slow addons (#26, option 0): `request_timeout_s` (config, 240 s on the Pi) bounds each
  addon request separately from the `streams` wait. A request still running when
  `streams` returns finishes in the background and is cached. `streams` reports that addon
  under `searching` with "ask again in a couple of minutes", and the tool description tells
  the agent to relay that. Concurrent requests for the same URL share one fetch. Hardware
  finding: the owner's addon took 14 s, 25 s, 132 s and 180 s for the same title in one
  evening.
- cinema-mcp, first cut (#10): a stdio MCP server (`cinema-mcp --socket PATH`, default
  `/run/pi-cinema/control.sock`) with five tools: `search`, `streams`, `play`, `seek`,
  `subtitles`. Each call is one request on a fresh socket connection, with a 120 s
  timeout and no retries. The result is cinemad's `data` flattened, plus `ok` and
  `message`. A missing service, a timeout or a bad reply each become a fixed message,
  with details on stderr only. Argument bounds are in the tool schemas, so bad args are
  rejected before anything is sent. Client half in `protocol.call`. Still to confirm on
  the Pi: the sign of mpv's `sub-delay` (the `subtitles` description assumes positive
  means later) and OpenClaw's own tool-call timeout.
- First run on the Pi (2026-12-12), with cinema-mcp over stdio: search → streams → play →
  seek → subtitles all work. Findings:
  - `streams` now waits up to `stream_timeout_s` for all addons together (it was a fixed
    12 s). The Pi uses 90 s: the owner's addon takes about a minute on a title's first
    request and 15–25 s once warm. Subtitle addons get their own 10 s bound, so `play`
    stays well under cinema-mcp's 120 s.
  - `play` re-applies fullscreen once mpv's window exists (`vo-configured`). labwc ignored
    `--fs` on the window mpv opens out of `--idle` (it was 1916×820, off-centre). Toggling
    as soon as `duration` was known was too early; verified on the Pi after the change.
  - cinemad takes `--mpv-socket`. mpv's IPC socket can run programs, so it must not sit in
    the control socket's group-shared directory (SPEC §3).
  - mpv's `sub-delay` sign confirmed: positive = later. The first film needed +1200 ms.
  - Audio over a Bluetooth speaker (JBL Clip 4, paired by hand) works through the desktop's
    PipeWire. The panel's Bluetooth applet showed a "Connection successful" dialog over
    the film (SPEC §2.1).
- qualety's `python/no-unnecessary-def` is off for now (it can't see `[project.scripts]`
  entry points, qualety#152). #23 turns it back on.
- Addon subtitles on `play` (#5): subtitle addons are asked for the release (by
  `videoHash`/`videoSize`/`filename` when the stream gives them), in parallel with mpv
  opening the stream. The first preferred language wins: an addon subtitle beats an
  embedded track in the same language, and with neither the subtitles are turned off.
  `play` now waits for the stream to open (up to 30 s), and refuses if it won't open.
- Stream ranking (#6): `streams` now ranks ≤1080p before 2160p, HEVC before H.264, films
  of 1–15 GB first, then addon order. Each stream reports `quality` (e.g. `1080p HEVC`) and
  `size_gb`, parsed from labels and `behaviorHints`. Episodes skip the size preference
  for now.
- Hardware finding (owner's addons): many releases are Hindi dubs. A stream whose label
  names only languages outside `audio_langs` now ranks last (SPEC §6.3, v0.4), and labels
  drop the leading film name so the release details fit in 80 characters.
- Catalog (#5): `search` (Cinemeta), `episodes` and `streams` socket ops. Stream addons
  are queried in parallel (per-addon timeout from config, 12 s overall). Routing follows
  each manifest's `resources`/`types`/`idPrefixes`. Responses are cached for 10 min,
  partial results are fine, and addons that fail are named in the reply. Only direct
  HTTP(S) streams are kept (no torrent, magnet or YouTube). Addon responses are capped at 4 MB.
- `play` op (#5): takes a choice id from `streams` (`c1`…, valid 30 min, see
  `state.ChoiceTable`) and loads it in mpv with the film's title. Stream URLs never leave
  cinemad.
- Third-party text is cleaned the same way everywhere (`protocol.clean`): control
  characters and markup stripped, titles cut to 120 and labels to 80 characters, and
  `description` is never returned. Player track titles now use it too.
- Player (#4): cinemad owns one long-lived `mpv --idle` and talks to it over JSON IPC.
  If mpv dies it is restarted (idle) with a backoff from 0.5 s up to 30 s.
- Socket ops (#4): `status`, `pause`, `resume`, `seek` (clamped to `[0, duration]`),
  `subtitles` (list/set by language or id/off/delay clamped to ±10 000 ms), `audio_track`
  (list/set), `volume` (clamped 0–100), `stop`. Errors come back as `ok: false`.
- Language preferences (#4) go to mpv as `--slang`/`--alang`, with `he`/`en` expanded to
  `heb`/`iw`/`eng` because files tag languages either way. Track titles from media files
  are stripped of control characters and cut to 80 characters before they reach the agent.
- `cinemad` skeleton (#3): asyncio server on a unix socket (mode `0660`, group `cinema`),
  one JSON request per line, and every response carries `ok` + `message` (errors are values).
  Only `ping` so far.
- Config loading (#3): `config.toml` with SPEC §10 defaults, plus `addons.toml` and
  `projector.toml` (pjlink only) as secrets. cinemad refuses to start on a missing file,
  a bad type, an unknown key, a non-https addon or a secrets file readable by others.
- Logs redact every URL down to scheme and host, tracebacks included (#3).
- Repo scaffolding: uv + Python 3.11, mypy strict (hearth's flags), ruff, qualety 0.4.1
  structural rules, pytest, `poe check` and CI running the same steps (#2).
- ADR 0001: the two-process split, cinema-mcp → cinemad (#2).
