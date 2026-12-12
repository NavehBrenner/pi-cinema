# Changelog

Every PR that changes behaviour adds a line here, including findings from the hardware.

## Unreleased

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
