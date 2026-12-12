# pi-cinema

Streaming tools for a family agent on a Raspberry Pi. You ask on Signal, and the Pi turns on
the projector, finds the title through Stremio addons, and plays it with mpv. Subtitles,
seeking and power-off are all commands too.

It plugs into [hearth](https://github.com/NavehBrenner/hearth) as an
MCP server for a dedicated OpenClaw agent.

**Status:** scaffolding. Start with [SPEC.md](SPEC.md), then [AGENTS.md](AGENTS.md). `uv sync && uv run poe check` is the gate.
