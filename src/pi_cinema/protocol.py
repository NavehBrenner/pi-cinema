"""Messages between cinema-mcp and cinemad (ADR 0001).

On the wire: one JSON object per line over a unix socket. A request is ``{"op", "args"}``
and a response is ``{"ok", "message", "data"}``. Errors are values: ``ok`` is false and
``message`` says why, phrased so the agent can relay it.

cinemad parses requests in ``pi_cinema.daemon.server.dispatch``. The typed client side
arrives with cinema-mcp (#10), which is the second user of this wire format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeAlias

JSON: TypeAlias = "str | int | float | bool | None | list[JSON] | dict[str, JSON]"
JSONObject: TypeAlias = "dict[str, JSON]"


class Refused(Exception):
    """Raised by a handler to answer ``ok: false`` with this message (bad args, nothing playing)."""


@dataclass(frozen=True)
class Response:
    ok: bool
    message: str
    data: JSONObject = field(default_factory=dict)
