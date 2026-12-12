# Changelog

Every PR that changes behaviour adds a line here, including findings from the hardware.

## Unreleased

- cinema-mcp, first cut (#10): a stdio MCP server (`cinema-mcp --socket PATH`, default
  `/run/pi-cinema/control.sock`) with five tools: `search`, `streams`, `play`, `seek`,
  `subtitles`. Each call is one request on a fresh socket connection, with a 120 s
  timeout and no retries. The result is cinemad's `data` flattened, plus `ok` and
  `message`. A missing service, a timeout or a bad reply each become a fixed message,
  with details on stderr only. Argument bounds are in the tool schemas, so bad args are
  rejected before anything is sent. Client half in `protocol.call`. Still to confirm on
  the Pi: the sign of mpv's `sub-delay` (the `subtitles` description assumes positive
  means later) and OpenClaw's own tool-call timeout.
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
