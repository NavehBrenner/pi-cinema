"""In-memory state that outlives one request: the choice table (SPEC §3, §6.3).

``streams`` hands the agent short-lived handles (``c1``, ``c2``…) instead of stream URLs;
``play`` resolves them here. The agent can't play an arbitrary URL or leak a keyed one.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

CHOICE_TTL_S = 30 * 60


@dataclass(frozen=True)
class Choice:
    url: str
    title: str
    label: str
    addon: str
    # Where to ask subtitle addons: Stremio type and id (``tt1``/``tt1:2:3``), plus the
    # release's ``videoHash=…&videoSize=…&filename=…`` extra so they can match it.
    kind: str = "movie"
    item_id: str = ""
    extra: str = ""


class ChoiceTable:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._next = 1
        self._items: dict[str, tuple[float, Choice]] = {}

    def add(self, choice: Choice) -> str:
        now = self._clock()
        # ponytail: an O(n) sweep per add; n is a few dozen per evening.
        self._items = {k: v for k, v in self._items.items() if v[0] > now}
        choice_id = f"c{self._next}"
        self._next += 1
        self._items[choice_id] = (now + CHOICE_TTL_S, choice)
        return choice_id

    def get(self, choice_id: str) -> Choice | None:
        item = self._items.get(choice_id)
        return item[1] if item and item[0] > self._clock() else None
