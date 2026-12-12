"""Messages between cinema-mcp and cinemad (ADR 0001).

On the wire: one JSON object per line over a unix socket. A request is ``{"op", "args"}``
and a response is ``{"ok", "message", "data"}``. Errors are values: ``ok`` is false and
``message`` says why, phrased so the agent can relay it.

cinemad parses requests in ``pi_cinema.daemon.server.dispatch``; cinema-mcp sends them
with ``call``.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeAlias

JSON: TypeAlias = "str | int | float | bool | None | list[JSON] | dict[str, JSON]"
JSONObject: TypeAlias = "dict[str, JSON]"


# Third-party text (addon titles, stream labels, track names) reaches the model, so it is
# cut short and stripped of control characters and markup first (SPEC §3).
MAX_TITLE_CHARS = 120
MAX_LABEL_CHARS = 80
_MARKUP = re.compile(r"<[^>]*>|[<>`*_|#~\[\]{}]")


def clean(text: object, limit: int) -> str:
    printable = "".join(c if c.isprintable() else " " for c in str(text))
    return " ".join(_MARKUP.sub(" ", printable).split())[:limit]


class Refused(Exception):
    """Raised by a handler to answer ``ok: false`` with this message (bad args, nothing playing)."""


@dataclass(frozen=True)
class Response:
    ok: bool
    message: str
    data: JSONObject = field(default_factory=dict)


# The client half, used by cinema-mcp. Transport failures become fixed messages; the
# details (socket path, exception text) go to stderr, never into a model-visible result.
NOT_RUNNING = "the cinema service isn't running"
TIMED_OUT = "the cinema service didn't answer in time"
BAD_REPLY = "the cinema service sent a bad reply"
MAX_REPLY_BYTES = 1024 * 1024


async def call(path: Path, op: str, args: JSONObject, timeout: float) -> dict[str, object]:
    """One request on a fresh connection; returns ``data`` flattened with ``ok``/``message``.

    ``None`` args are left out, so cinemad applies its own defaults.
    """
    request = {"op": op, "args": {k: v for k, v in args.items() if v is not None}}
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_unix_connection(path, limit=MAX_REPLY_BYTES)
            try:
                writer.write(json.dumps(request, ensure_ascii=False).encode() + b"\n")
                await writer.drain()
                line = await reader.readline()
            finally:
                writer.close()
    except TimeoutError:
        print(f"cinema-mcp: {op}: no reply from {path} in {timeout}s", file=sys.stderr)
        return {"ok": False, "message": TIMED_OUT}
    except (OSError, ValueError) as e:  # ValueError: reply over the reader limit
        print(f"cinema-mcp: {op}: {path}: {e!r}", file=sys.stderr)
        return {"ok": False, "message": BAD_REPLY if isinstance(e, ValueError) else NOT_RUNNING}
    try:
        reply: JSON = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        reply = None
    if not isinstance(reply, dict):
        print(f"cinema-mcp: {op}: bad reply {line[:200]!r}", file=sys.stderr)
        return {"ok": False, "message": BAD_REPLY}
    ok, message, data = reply.get("ok"), reply.get("message"), reply.get("data", {})
    if not isinstance(ok, bool) or not isinstance(message, str) or not isinstance(data, dict):
        print(f"cinema-mcp: {op}: bad reply {line[:200]!r}", file=sys.stderr)
        return {"ok": False, "message": BAD_REPLY}
    return {"ok": ok, "message": message, **data}
