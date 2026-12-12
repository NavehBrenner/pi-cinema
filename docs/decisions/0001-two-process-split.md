# 0001 — Two processes: cinema-mcp and cinemad

**Status:** accepted, 2026-12-12. See SPEC §3.

## Context

The family agent runs in hearth's OpenClaw gateway on the Pi. OpenClaw starts MCP servers as
stdio children of the gateway unit. The film has to play on the projector over HDMI.

## Decision

Split the tool into two processes:

```
OpenClaw gateway ──stdio──▶ cinema-mcp ──JSON lines──▶ cinemad ──▶ mpv / projector / addons
  (uid openclaw)            (stateless)   unix socket   (uid cinema, systemd)
                                          /run/pi-cinema/control.sock
```

- **cinema-mcp** is a thin MCP server. It holds no state and no secrets. It translates tool
  calls into socket requests and formats the replies.
- **cinemad** is a systemd service. It owns the mpv process, the projector backend, the addon
  client, the choice table and the resume points.

## Why

1. **The gateway unit cannot drive a display.** It runs with `ProtectSystem=full` and no
   device access (hearth NVB-99 to NVB-101), and an MCP child inherits that. mpv needs
   `/dev/dri`, the audio devices and `/dev/cec0`. Loosening the gateway's hardening is not
   an option.
2. **Playback must outlive an agent turn.** An MCP server lives only as long as the gateway
   keeps it. The film must keep playing across idle timeouts, session resets and gateway
   restarts.
3. **Credentials stay out of the gateway.** Addon URLs embed API keys. Only cinemad reads
   them, so they never enter OpenClaw's config or auth store (in the spirit of hearth
   ADR 0013).
4. **The agent never handles an identifier** (hearth ADR 0009). cinemad hands out short-lived
   choice ids and resolves them itself, so the agent can neither play an arbitrary URL nor
   leak a keyed one.

## Consequences

- There are two units to deploy and a socket whose permissions must be right (`0660`, group
  `cinema`, with `openclaw` in that group). Check it from inside the gateway unit, not from a
  login shell (the NVB-101 lesson).
- `protocol.py` is the contract between the two processes, and both import it.
- If hearth is down, the film keeps playing. Control comes back with the gateway.
