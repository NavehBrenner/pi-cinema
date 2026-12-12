# Changelog

Every PR that changes behaviour adds a line here, including findings from the hardware.

## Unreleased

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
