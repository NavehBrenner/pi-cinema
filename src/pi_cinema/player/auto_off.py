"""Auto-off (SPEC §7.3): the projector sleeps like a laptop's screen.

The projector is the Pi's screen. The Pi itself never sleeps (it also runs the family
agent), so after ``auto_off_min`` minutes with nothing happening on screen the projector
is turned off, the way a laptop blanks its display. Something is happening when:

- a film is playing in mpv (cinemad knows this itself);
- someone uses the Pi's keyboard or mouse, or an app holds an idle inhibitor. Chromium
  playing YouTube and mpv playing a film both do. The Pi's desktop (labwc) reports this
  through ext-idle-notify, read here with ``swayidle`` (:class:`Desktop`);
- a control op that changes the screen: play, pause, resume, seek, subtitles, audio,
  volume, fullscreen, stop, ``projector on`` (:meth:`AutoOff.touch`). ``status`` isn't;
- the projector has just come on: the count starts from when it was first seen on.

It only turns off a projector that is on and showing the Pi, never one showing something
else (a phone cast to HDMI1). A paused film stays loaded where it was: there are no resume
points yet (#14), so stopping it would lose the place. ``resume`` or ``play`` turns the
projector back on.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Sequence

from pi_cinema.player.mpv import Mpv, MpvError
from pi_cinema.projector.epson import ProjectorError
from pi_cinema.projector.projector import ATTEMPTS, Projector

log = logging.getLogger(__name__)

Clock = Callable[[], float]

# How often the timer looks. The projector's state is read on each look that isn't during
# a film, so a projector turned on by its own remote gets a full count from then.
TICK_S = 30.0
# swayidle reports "idle" once there has been no input for this long. Short, so the count
# stays close to the last input; the rest of the wait is AutoOff's.
NOTICE_S = 60
RETRY_S = 30.0


def swayidle(notice_s: int = NOTICE_S) -> list[str]:
    return ["swayidle", "-w", "timeout", str(notice_s), "echo idle", "resume", "echo active"]


class Desktop:
    """Whether anyone is using the Pi's desktop, from swayidle's ``idle``/``active`` lines.

    labwc treats an idle inhibitor (a video playing in Chromium or mpv) as activity and
    never reports idle while one is held. Without swayidle (or without Wayland) the desktop
    simply never counts as active, and only cinemad's own signals keep the projector on.
    """

    def __init__(
        self,
        argv: Sequence[str] | None = None,
        notice_s: int = NOTICE_S,
        clock: Clock = time.monotonic,
    ) -> None:
        self._argv = list(argv) if argv is not None else swayidle(notice_s)
        self._notice_s = notice_s
        self._clock = clock
        self._idle_since: float | None = None
        self._running = False

    def active_at(self) -> float:
        """The last moment the desktop was in use: now while it is, -inf if unknown."""
        if not self._running:
            return -math.inf
        return self._clock() if self._idle_since is None else self._idle_since

    async def run(self) -> None:
        while True:
            try:
                process = await asyncio.create_subprocess_exec(
                    *self._argv, stdout=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL
                )
            except OSError as e:
                log.warning("desktop idle unknown, only playback keeps the projector on: %s", e)
                return
            assert process.stdout is not None
            self._running, self._idle_since = True, None
            try:
                async for raw in process.stdout:
                    line = raw.decode(errors="replace").strip()
                    if line == "idle":
                        self._idle_since = self._clock() - self._notice_s
                    elif line == "active":
                        self._idle_since = None
                await process.wait()
            finally:
                self._running = False
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            log.warning("swayidle exited (%s); restarting in %.0f s", process.returncode, RETRY_S)
            await asyncio.sleep(RETRY_S)


class AutoOff:
    def __init__(
        self,
        mpv: Mpv,
        projector: Projector,
        minutes: int,
        desktop: Desktop | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._mpv = mpv
        self._projector = projector
        self._minutes = minutes
        self._desktop = desktop
        self._clock = clock
        self._last = clock()
        self._on_since: float | None = None
        # Said by `status` after the timer turned the projector off; cleared by any touch.
        self.note = ""

    def touch(self) -> None:
        """Something changed on screen because of a control op."""
        self._last = self._clock()
        self.note = ""

    async def _playing(self) -> bool:
        return await self._mpv.get("idle-active") is False and await self._mpv.get("pause") is False

    def _idle_s(self) -> float:
        desktop = self._desktop.active_at() if self._desktop else -math.inf
        since = max(
            self._last, desktop, self._on_since if self._on_since is not None else -math.inf
        )
        return self._clock() - since

    def _seen(self, state: str) -> None:
        if state != "on":
            self._on_since = None
        elif self._on_since is None:
            self._on_since = self._clock()

    async def remaining_s(self, state: str) -> float | None:
        """Seconds until the projector turns itself off, or None if it won't.

        ``state`` is the projector's, already read by the caller.
        """
        if not self._projector.present or state != "on" or await self._playing():
            return None
        if await self._projector.source() != self._projector.pi_input:
            return None
        self._seen(state)
        return max(0.0, self._minutes * 60 - self._idle_s())

    async def check(self) -> None:
        """One look: turn the projector off if the screen has been idle long enough."""
        if not self._projector.present:
            return
        if await self._playing():
            self._last = self._clock()
            return
        try:
            state = await self._projector.state(ATTEMPTS)
            self._seen(state)
            if state != "on" or self._idle_s() < self._minutes * 60:
                return
            if await self._projector.source() != self._projector.pi_input:
                return
            if await self._playing():
                return
            await self._projector.power_off()
        except ProjectorError as e:
            log.info("auto-off: %s", e)
            return
        self._on_since = None
        self.note = (
            f"the projector turned itself off after {self._minutes} min with nothing on screen"
        )
        log.info("auto-off: %s", self.note)

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except MpvError as e:
                log.warning("auto-off: %s", e)
            await asyncio.sleep(TICK_S)
