"""Playback ops for the control socket (SPEC §5): status, pause, seek, tracks, volume, stop.

Each op takes the request's ``args`` and returns a Response. Bad arguments and "nothing is
playing" raise Refused, which the server turns into ``ok: false``. No op takes a URL:
``play`` takes a choice id from ``streams`` and resolves it in the choice table.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TypeVar

from pi_cinema.player.auto_off import AutoOff
from pi_cinema.player.mpv import LANG_ALIASES, Mpv, MpvError
from pi_cinema.player.speaker import Speaker
from pi_cinema.projector.epson import ProjectorError
from pi_cinema.projector.projector import ATTEMPTS, Projector
from pi_cinema.protocol import (
    JSON,
    MAX_LABEL_CHARS,
    MAX_TITLE_CHARS,
    JSONObject,
    Refused,
    Response,
    clean,
)
from pi_cinema.state import Choice, ChoiceTable

T = TypeVar("T")
log = logging.getLogger(__name__)

MAX_SUB_DELAY_MS = 10_000
MAX_VOLUME = 100


def _arg(args: Mapping[str, object], key: str, kind: type[T], default: T | None = None) -> T:
    value = args.get(key, default)
    if value is None:
        raise Refused(f"'{key}' is required")
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise Refused(f"'{key}' must be {kind.__name__}")
    return value


def _number(value: object) -> float | None:
    """mpv sends doubles, but JSON doesn't promise a float type survives the round trip."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    return None


FindSubtitles = Callable[[Choice], Awaitable[list[tuple[str, str]]]]

# How long play waits for mpv to open a stream before answering "still loading".
LOAD_TIMEOUT_S = 30.0
LOAD_POLL_S = 0.25
# Fitting the window to the screen: how long a size must hold before it counts, the most
# time labwc gets to settle, how many toggles before giving up, and the `fullscreen` op's
# own bound for the window to exist.
FIT_STABLE_S = 1.0
FIT_SETTLE_S = 3.0
FIT_ATTEMPTS = 2
FIT_TIMEOUT_S = 10.0
NOT_FITTED = "the picture may not fill the screen; `fullscreen` can fix it"
WARMING = "the projector is warming up; the film starts by itself when it's on, in about a minute"
PROJECTOR_ACTIONS = ("on", "off", "status")


def _size(value: object) -> tuple[int, int] | None:
    """``osd-dimensions`` as (w, h), or None while mpv has no window."""
    if not isinstance(value, dict):
        return None
    w, h = _number(value.get("w")), _number(value.get("h"))
    return None if w is None or h is None or w <= 0 else (round(w), round(h))


class Player:
    def __init__(
        self,
        mpv: Mpv,
        choices: ChoiceTable,
        subtitle_langs: Sequence[str],
        find_subtitles: FindSubtitles,
        speaker: Speaker | None = None,
        projector: Projector | None = None,
        auto_off: AutoOff | None = None,
    ) -> None:
        self._mpv = mpv
        self._choices = choices
        self._subtitle_langs = subtitle_langs
        self._find_subtitles = find_subtitles
        self._speaker = speaker or Speaker("", 0.0)
        self._projector = projector or Projector(None, "")
        self._auto_off = auto_off
        # Turning the projector on for `play` (SPEC §7.2), and why it failed, if it did.
        self._bring_up: asyncio.Future[None] | None = None
        self._projector_problem = ""

    def _touch(self) -> None:
        """Something changed on screen: the projector's idle count starts over (SPEC §7.3)."""
        if self._auto_off is not None:
            self._auto_off.touch()

    async def play(self, args: Mapping[str, object]) -> Response:
        # ponytail: `resume` is accepted and ignored until resume points land (M6, #14).
        _arg(args, "resume", bool, True)
        choice = self._choices.get(_arg(args, "choice_id", str))
        if choice is None:
            raise Refused("that choice has expired or doesn't exist; ask for streams again")
        self._touch()
        projector = await self._start_projector()
        subtitles = asyncio.ensure_future(self._find_subtitles(choice))
        # In parallel with opening the stream: a speaker that's off doesn't hold up the film.
        sound = asyncio.ensure_future(self._speaker.prepare())
        await self._mpv.command("set_property", "force-media-title", choice.title)
        await self._mpv.command("loadfile", choice.url, "replace")
        playing = f"playing {choice.title} ({choice.label}, from {choice.addon})"
        data: JSONObject = {"title": choice.title, "label": choice.label, "addon": choice.addon}

        loop = asyncio.get_running_loop()
        deadline = loop.time() + LOAD_TIMEOUT_S
        while _number(await self._mpv.get("duration")) is None:
            if await self._mpv.get("idle-active") is not False:
                subtitles.cancel()
                raise Refused("that stream wouldn't open; try another choice")
            if loop.time() > deadline:
                # ponytail: subtitles aren't applied to a stream that opens this late; the
                # agent can still set them with `subtitles`.
                subtitles.cancel()
                return Response(True, f"{playing}; still loading", data)
            await asyncio.sleep(LOAD_POLL_S)
        if projector:
            playing += f"; {projector}"
        if clause := await sound:
            playing += f"; {clause}"
        if await self._mpv.get("fullscreen") is True:
            screen = await self._fit_screen(deadline)
            if screen.get("fits") is False:
                playing += f"; {NOT_FITTED}"

        # SPEC §5: the first preferred language that exists wins. An addon subtitle matched
        # to the release beats an embedded track in the same language.
        found = await subtitles
        embedded = await self._tracks("sub")
        for lang in self._subtitle_langs:
            names = {lang, *LANG_ALIASES.get(lang, ())}
            url = next((u for code, u in found if code in names), None)
            if url is not None:
                await self._mpv.command("sub-add", url, "select", f"{lang} (addon)", lang)
                data["subtitle"] = {"lang": lang, "external": True}
                return Response(True, f"{playing}, {lang} subtitles", data)
            track = next((t for t in embedded if str(t.get("lang", "")).lower() in names), None)
            if track is not None:
                await self._mpv.command("set_property", "sid", track.get("id"))
                data["subtitle"] = self._describe(track)
                return Response(True, f"{playing}, {lang} subtitles", data)
        await self._mpv.command("set_property", "sid", "no")
        data["subtitle"] = None
        return Response(True, f"{playing}, no subtitles in {', '.join(self._subtitle_langs)}", data)

    def _cancel_bring_up(self) -> None:
        if self._bring_up is not None and not self._bring_up.done():
            self._bring_up.cancel()
        self._bring_up = None

    async def _start_projector(self) -> str:
        """Start turning the projector on for `play`. Returns a clause for its message.

        Warm-up takes ~73 s, longer than the agent should wait for an answer, so it runs in
        the background: the film loads paused and starts once the Pi is on screen.
        """
        self._cancel_bring_up()
        if not self._projector.present:
            return ""
        self._projector_problem = ""
        try:
            state = await self._projector.state(ATTEMPTS)
        except ProjectorError as e:
            return f"{e}; turn it on by hand"
        hold = state != "on"
        await self._mpv.command("set_property", "pause", hold)
        self._bring_up = asyncio.ensure_future(self._bring_up_projector(hold))
        return WARMING if hold else ""

    async def _bring_up_projector(self, hold: bool) -> None:
        try:
            await self._projector.power_on()
            self._touch()
            if hold:
                await self._mpv.command("set_property", "pause", False)
        except (ProjectorError, MpvError) as e:
            log.warning("projector: %s", e)
            self._projector_problem = f"{e}; the film is paused" if hold else str(e)

    async def _projector_state(self) -> str:
        try:
            return await self._projector.state()
        except ProjectorError:
            return "unreachable"

    async def projector(self, args: Mapping[str, object]) -> Response:
        """`projector on|off|status` (SPEC §7.2, §7.3)."""
        action = _arg(args, "action", str)
        if action not in PROJECTOR_ACTIONS:
            raise Refused(f"'action' must be one of {', '.join(PROJECTOR_ACTIONS)}")
        if not self._projector.present:
            raise Refused("no projector is set up for the Pi to control")
        pi = self._projector.pi_input
        try:
            if action == "status":
                state = await self._projector.state()
                data: JSONObject = {"state": state}
                message = f"the projector is {state}"
                if state == "on":
                    data["input"] = source = await self._projector.source()
                    message += (
                        f", showing {source}"
                        if source == pi
                        else f", showing {source}, not the Pi ({pi})"
                    )
                return Response(True, message, data)
            if action == "on":
                if self._bring_up is not None and not self._bring_up.done():
                    # `play` is already turning it on; this waits for the same thing.
                    await asyncio.shield(self._bring_up)
                    if self._projector_problem:
                        raise Refused(self._projector_problem)
                    return Response(
                        True, f"the projector is on, showing the Pi ({pi}); the film has started"
                    )
                started = await self._projector.power_on()
                self._touch()
                self._projector_problem = ""
                already = "" if started else "already "
                return Response(True, f"the projector is {already}on, showing the Pi ({pi})")
            self._cancel_bring_up()
            playing = await self._mpv.get("idle-active") is False
            if playing:
                # ponytail: no resume point yet (M6, #14).
                await self._mpv.command("stop")
            turned_off = await self._projector.power_off()
            message = "turned the projector off" if turned_off else "the projector was already off"
            return Response(True, f"stopped the film and {message}" if playing else message)
        except ProjectorError as e:
            raise Refused(str(e)) from None

    async def _screen(self) -> JSONObject:
        """The window's size against the screen's. ``fits`` is None when either is unknown."""
        window = _size(await self._mpv.get("osd-dimensions"))
        dw, dh = (
            _number(await self._mpv.get("display-width")),
            _number(await self._mpv.get("display-height")),
        )
        screen = None if dw is None or dh is None else (round(dw), round(dh))
        out: JSONObject = {"fits": None if window is None or screen is None else window == screen}
        if window is not None:
            out["window"] = f"{window[0]}x{window[1]}"
        if screen is not None:
            out["screen"] = f"{screen[0]}x{screen[1]}"
        return out

    async def _fit_screen(self, deadline: float) -> JSONObject:
        """Make mpv's window fill the screen, and say whether it does.

        labwc doesn't reliably honour --fs on the window mpv opens out of --idle (found on
        the Pi). Timeline from 2026-12-13: the window appears at 1920x1080 once
        vo-configured is true, and 0.25 s later labwc shrinks it to the film's own size
        (1920x816). A check in that gap saw a fit that didn't last, and a toggle in it was
        lost. So the size is only judged once it has held for FIT_STABLE_S. If it already
        fills the screen nothing is toggled. Otherwise fullscreen is toggled off and on, and
        the settled result is checked again, up to FIT_ATTEMPTS times. Without a screen size
        (an mpv lacking display-width) it is toggled once, unchecked.
        ponytail: a labwc windowRule for mpv might make all of this unnecessary.
        """
        loop = asyncio.get_running_loop()
        while await self._mpv.get("vo-configured") is not True and loop.time() < deadline:
            await asyncio.sleep(LOAD_POLL_S)
        screen = await self._settled_screen()
        for _ in range(FIT_ATTEMPTS):
            if screen["fits"] is True:
                break
            await self._mpv.command("set_property", "fullscreen", False)
            await self._mpv.command("set_property", "fullscreen", True)
            screen = await self._settled_screen()
            if screen["fits"] is None:
                break  # no screen size to check against: re-applied once, as before
        return screen

    async def _settled_screen(self) -> JSONObject:
        """`_screen` once it has stayed the same for FIT_STABLE_S, or after FIT_SETTLE_S."""
        loop = asyncio.get_running_loop()
        until = loop.time() + FIT_SETTLE_S
        screen = await self._screen()
        since = loop.time()
        while loop.time() < until and loop.time() - since < FIT_STABLE_S:
            await asyncio.sleep(LOAD_POLL_S)
            latest = await self._screen()
            if latest != screen:
                screen, since = latest, loop.time()
        return screen

    async def fullscreen(self, args: Mapping[str, object]) -> Response:
        """Re-fit the picture to the screen, for when `play` left it small or off-centre."""
        await self._require_media()
        deadline = asyncio.get_running_loop().time() + FIT_TIMEOUT_S
        self._touch()
        screen = await self._fit_screen(deadline)
        if screen["fits"] is True:
            return Response(True, f"full screen ({screen['screen']})", screen)
        if screen["fits"] is False:
            message = f"still not full screen: the picture is {screen['window']} on a {screen['screen']} screen"
            return Response(False, message, screen)
        return Response(True, "full screen re-applied; couldn't check the screen size", screen)

    async def _require_media(self) -> float:
        duration = _number(await self._mpv.get("duration"))
        if await self._mpv.get("idle-active") is not False or duration is None:
            raise Refused("nothing is playing")
        return duration

    async def _tracks(self, kind: str) -> list[dict[str, object]]:
        tracks = await self._mpv.get("track-list")
        if not isinstance(tracks, list):
            return []
        return [t for t in tracks if isinstance(t, dict) and t.get("type") == kind]

    @staticmethod
    def _describe(track: Mapping[str, object]) -> JSONObject:
        tid = track.get("id")
        out: JSONObject = {"track_id": tid if isinstance(tid, int) else None}
        for key in ("lang", "title"):
            if key in track:
                out[key] = clean(track[key], MAX_LABEL_CHARS)
        out["external"] = track.get("external") is True
        out["selected"] = track.get("selected") is True
        return out

    async def _select(self, kind: str, prop: str, args: Mapping[str, object]) -> Response:
        tracks = await self._tracks(kind)
        if "track_id" in args:
            wanted = _arg(args, "track_id", int)
            match = [t for t in tracks if t.get("id") == wanted]
        else:
            lang = _arg(args, "lang", str).lower()
            names = {lang, *LANG_ALIASES.get(lang, ())}
            match = [t for t in tracks if str(t.get("lang", "")).lower() in names]
        if not match:
            raise Refused(f"no such {kind} track")
        await self._mpv.command("set_property", prop, match[0].get("id"))
        return Response(True, f"{kind} track set", self._describe(match[0]))

    async def _sleep_clause(self, projector: JSONObject) -> str:
        """When the projector will turn itself off, or that it did. Adds ``auto_off_in_min``."""
        if self._auto_off is None:
            return ""
        if self._auto_off.note:
            return f"; {self._auto_off.note}"
        state = projector.get("projector")
        try:
            remaining = await self._auto_off.remaining_s(state if isinstance(state, str) else "")
        except ProjectorError:
            return ""
        if remaining is None:
            return ""
        minutes = math.ceil(remaining / 60)
        projector["auto_off_in_min"] = minutes
        return f"; the projector turns itself off in {minutes} min unless something happens"

    async def status(self, args: Mapping[str, object]) -> Response:
        projector: JSONObject = {}
        if self._projector.present:
            projector["projector"] = await self._projector_state()
        if await self._mpv.get("idle-active") is not False:
            sleep = await self._sleep_clause(projector)
            return Response(True, f"nothing is playing{sleep}", {"state": "idle", **projector})
        data: JSONObject = dict(projector)
        duration = _number(await self._mpv.get("duration"))
        if duration is None:
            data["state"] = "loading"
        else:
            data["state"] = "paused" if await self._mpv.get("pause") is True else "playing"
            data["duration_s"] = round(duration)
        position = _number(await self._mpv.get("time-pos"))
        if position is not None:
            data["position_s"] = round(position)
        volume = _number(await self._mpv.get("volume"))
        if volume is not None:
            data["volume"] = round(volume)
        data["title"] = clean(await self._mpv.get("media-title"), MAX_TITLE_CHARS)
        for kind, key in (("sub", "subtitle"), ("audio", "audio")):
            selected: JSON = None
            for track in await self._tracks(kind):
                if track.get("selected") is True:
                    selected = self._describe(track)
            data[key] = selected
        problem = f"; {self._projector_problem}" if self._projector_problem else ""
        problem += await self._sleep_clause(projector)
        data.update(projector)
        return Response(True, f"{data['state']}: {data['title']}{problem}", data)

    async def pause(self, args: Mapping[str, object]) -> Response:
        await self._require_media()
        self._touch()
        await self._mpv.command("set_property", "pause", True)
        return Response(True, "paused")

    async def resume(self, args: Mapping[str, object]) -> Response:
        """Continue the film. If auto-off turned the projector off, turn it back on first."""
        await self._require_media()
        self._touch()
        projector = await self._start_projector()
        if projector == WARMING:
            return Response(True, WARMING)
        await self._mpv.command("set_property", "pause", False)
        return Response(True, f"playing; {projector}" if projector else "playing")

    async def stop(self, args: Mapping[str, object]) -> Response:
        # ponytail: no resume point yet; state.py gets that in M6 (#14).
        self._touch()
        self._cancel_bring_up()
        await self._mpv.command("stop")
        return Response(True, "stopped")

    async def seek(self, args: Mapping[str, object]) -> Response:
        seconds = _arg(args, "seconds", int)
        mode = _arg(args, "mode", str, "relative")
        if mode not in ("relative", "absolute"):
            raise Refused("'mode' must be relative or absolute")
        duration = await self._require_media()
        self._touch()
        position = _number(await self._mpv.get("time-pos"))
        base = position if mode == "relative" and position is not None else 0.0
        target = min(max(base + seconds, 0.0), duration)
        await self._mpv.command("seek", target, "absolute")
        return Response(True, f"at {round(target)}s", {"position_s": round(target)})

    async def subtitles(self, args: Mapping[str, object]) -> Response:
        action = _arg(args, "action", str)
        await self._require_media()
        self._touch()
        if action == "list":
            tracks: list[JSON] = [self._describe(t) for t in await self._tracks("sub")]
            return Response(True, f"{len(tracks)} subtitle track(s)", {"tracks": tracks})
        if action == "set":
            return await self._select("sub", "sid", args)
        if action == "off":
            await self._mpv.command("set_property", "sid", "no")
            return Response(True, "subtitles off")
        if action == "delay":
            ms = _arg(args, "delay_ms", int)
            ms = min(max(ms, -MAX_SUB_DELAY_MS), MAX_SUB_DELAY_MS)
            await self._mpv.command("set_property", "sub-delay", ms / 1000)
            return Response(True, f"subtitle delay {ms} ms", {"delay_ms": ms})
        raise Refused("'action' must be list, set, off or delay")

    async def audio_track(self, args: Mapping[str, object]) -> Response:
        action = _arg(args, "action", str)
        await self._require_media()
        self._touch()
        if action == "list":
            tracks: list[JSON] = [self._describe(t) for t in await self._tracks("audio")]
            return Response(True, f"{len(tracks)} audio track(s)", {"tracks": tracks})
        if action == "set":
            return await self._select("audio", "aid", args)
        raise Refused("'action' must be list or set")

    async def volume(self, args: Mapping[str, object]) -> Response:
        level = min(max(_arg(args, "level", int), 0), MAX_VOLUME)
        self._touch()
        await self._mpv.command("set_property", "volume", level)
        return Response(True, f"volume {level}", {"volume": level})
