"""Messages between cinema-mcp and cinemad (ADR 0001).

On the wire: one JSON object per line over a unix socket. A request is ``{"op", "args"}``
and a response is ``{"ok", "message", "data"}``. Errors are values: ``ok`` is false and
``message`` says why, phrased so the agent can relay it.

cinemad parses requests in ``pi_cinema.daemon.server.dispatch``. The typed client side
arrives with cinema-mcp (#10), which is the second user of this wire format.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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
