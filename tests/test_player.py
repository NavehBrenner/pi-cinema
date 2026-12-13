"""Player and mpv supervisor, against tests/fakes/fake_mpv.py."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from pi_cinema.daemon.config import PlayerConfig
from pi_cinema.player import player as player_module
from pi_cinema.player.mpv import Mpv, MpvError, expand_langs
from pi_cinema.player.player import NOT_FITTED, Player
from pi_cinema.player.speaker import Speaker
from pi_cinema.protocol import JSONObject, Refused, Response
from pi_cinema.state import Choice, ChoiceTable

FAKE = [sys.executable, str(Path(__file__).parent / "fakes" / "fake_mpv.py")]
URL = "https://media.example/films/night.mkv"

Scenario = Callable[[Mpv, Player], Awaitable[None]]
LANGS = ("he", "en")


async def no_subtitles(choice: Choice) -> list[tuple[str, str]]:
    return []


def run(tmp_path: Path, scenario: Scenario, config: PlayerConfig | None = None) -> None:
    async def go() -> None:
        mpv = Mpv(config or PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            await scenario(mpv, Player(mpv, ChoiceTable(), LANGS, no_subtitles))
        finally:
            await mpv.close()

    asyncio.run(go())


async def load(mpv: Mpv, title: str = "Night of the Living Dead") -> None:
    await mpv.command("set_property", "force-media-title", title)
    await mpv.command("loadfile", URL, "replace")


def test_expand_langs() -> None:
    assert expand_langs(["he", "en", "fr"]) == ["he", "heb", "iw", "en", "eng", "fr"]


def test_argv_carries_preferences(tmp_path: Path) -> None:
    mpv = Mpv(PlayerConfig(fullscreen=False, hwdec="drm"), tmp_path / "s", ["mpv"])
    assert mpv.argv[0] == "mpv"
    assert "--idle=yes" in mpv.argv and "--hwdec=drm" in mpv.argv
    assert "--slang=he,heb,iw,en,eng" in mpv.argv and "--alang=en,eng,he,heb,iw" in mpv.argv
    assert "--fs" not in mpv.argv
    assert "--fs" in Mpv(PlayerConfig(), tmp_path / "s").argv


def test_idle_status_and_refusals(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        assert (await p.status({})).data == {"state": "idle"}
        for op in (p.pause, p.resume):
            with pytest.raises(Refused, match="nothing is playing"):
                await op({})
        with pytest.raises(Refused, match="nothing is playing"):
            await p.seek({"seconds": 10})

    run(tmp_path, scenario)


def test_load_applies_language_preferences(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        status = (await p.status({})).data
        assert status["state"] == "playing"
        assert status["title"] == "Night of the Living Dead"
        assert status["duration_s"] == 5400 and status["position_s"] == 0
        # No Hebrew subtitle in the file, so the second preference (en) wins; the
        # control sequence in the track title is stripped.
        assert status["subtitle"] == {
            "track_id": 1,
            "lang": "eng",
            "title": "English 31m",
            "external": False,
            "selected": True,
        }
        audio = status["audio"]
        assert isinstance(audio, dict) and audio["lang"] == "eng"

    run(tmp_path, scenario)


def test_hebrew_first_when_present(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        audio = (await p.status({})).data["audio"]
        assert isinstance(audio, dict) and audio["lang"] == "heb"

    run(tmp_path, scenario, PlayerConfig(audio_langs=("he", "en")))


def test_pause_resume_stop(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        await p.pause({})
        assert (await p.status({})).data["state"] == "paused"
        await p.resume({})
        assert (await p.status({})).data["state"] == "playing"
        await p.stop({})
        assert (await p.status({})).data["state"] == "idle"

    run(tmp_path, scenario)


def test_seek_is_clamped(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        assert (await p.seek({"seconds": 600})).data == {"position_s": 600}
        assert (await p.seek({"seconds": -30})).data == {"position_s": 570}
        assert (await p.seek({"seconds": -9999})).data == {"position_s": 0}
        assert (await p.seek({"seconds": 99999, "mode": "absolute"})).data == {"position_s": 5400}
        for bad in ({}, {"seconds": "10"}, {"seconds": True}, {"seconds": 1, "mode": "x"}):
            with pytest.raises(Refused):
                await p.seek(bad)

    run(tmp_path, scenario)


def test_subtitles(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        await mpv.command("sub-add", "https://subs.example/he.srt", "auto", "Hebrew", "he")
        listed = (await p.subtitles({"action": "list"})).data["tracks"]
        assert isinstance(listed, list) and len(listed) == 3
        assert listed[2] == {
            "track_id": 3,
            "lang": "he",
            "title": "Hebrew",
            "external": True,
            "selected": False,
        }

        chosen = (await p.subtitles({"action": "set", "lang": "he"})).data
        assert chosen["track_id"] == 3
        chosen = (await p.subtitles({"action": "set", "lang": "fr", "track_id": 2})).data
        assert chosen["lang"] == "fre"
        with pytest.raises(Refused, match="no such sub track"):
            await p.subtitles({"action": "set", "lang": "de"})

        await p.subtitles({"action": "off"})
        assert (await p.status({})).data["subtitle"] is None

        delay = await p.subtitles({"action": "delay", "delay_ms": -25_000})
        assert delay.data == {"delay_ms": -10_000}
        assert await mpv.get("sub-delay") == -10.0
        with pytest.raises(Refused, match="'action' must be"):
            await p.subtitles({"action": "burn"})

    run(tmp_path, scenario)


def test_audio_tracks_and_volume(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        listed = (await p.audio_track({"action": "list"})).data["tracks"]
        assert isinstance(listed, list) and len(listed) == 2
        await p.audio_track({"action": "set", "track_id": 2})
        audio = (await p.status({})).data["audio"]
        assert isinstance(audio, dict) and audio["track_id"] == 2
        with pytest.raises(Refused, match="no such audio track"):
            await p.audio_track({"action": "set", "track_id": 9})

        assert (await p.volume({"level": 150})).data == {"volume": 100}
        assert (await p.volume({"level": -5})).data == {"volume": 0}
        await p.volume({"level": 40})
        assert (await p.status({})).data["volume"] == 40

    run(tmp_path, scenario)


def test_mpv_errors_are_refusals(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        with pytest.raises(MpvError, match="invalid parameter"):
            await mpv.command("no-such-command")
        with pytest.raises(MpvError, match="property not found"):
            await mpv.get("no-such-property")

    run(tmp_path, scenario)


def test_restarts_after_crash(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        await load(mpv)
        first = mpv.pid
        assert first is not None
        os.kill(first, signal.SIGKILL)
        await asyncio.sleep(0.1)
        # Back idle on a fresh process (READY_WAIT_S covers the restart delay).
        assert (await p.status({})).data == {"state": "idle"}
        assert mpv.pid not in (None, first)

    run(tmp_path, scenario)


def test_not_running(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        with pytest.raises(MpvError, match="not running"):
            await p.status({})

    async def go() -> None:
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", [str(tmp_path / "no-mpv")])
        await mpv.start()
        try:
            await scenario(mpv, Player(mpv, ChoiceTable(), LANGS, no_subtitles))
        finally:
            await mpv.close()

    asyncio.run(go())


def test_play_resolves_a_choice(tmp_path: Path) -> None:
    choices = ChoiceTable()
    choice_id = choices.add(Choice(URL, "Night of the Living Dead", "Archive 480p", "Archive"))

    async def go() -> None:
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            p = Player(mpv, choices, LANGS, no_subtitles)
            played = await p.play({"choice_id": choice_id})
            assert played.message == (
                "playing Night of the Living Dead (Archive 480p, from Archive), en subtitles"
            )
            status = (await p.status({})).data
            assert status["state"] == "playing" and status["title"] == "Night of the Living Dead"
            for bad in ({"choice_id": "c99"}, {}, {"choice_id": choice_id, "resume": "yes"}):
                with pytest.raises(Refused):
                    await p.play(bad)
        finally:
            await mpv.close()

    asyncio.run(go())


def test_play_reapplies_fullscreen(tmp_path: Path) -> None:
    # labwc ignores --fs on the window mpv opens out of --idle (found on the Pi).
    async def sets(fullscreen: bool) -> object:
        choices = ChoiceTable()
        choice_id = choices.add(Choice(URL, "Reservoir Dogs", "1080p", "Example"))
        mpv = Mpv(PlayerConfig(fullscreen=fullscreen), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            await Player(mpv, choices, LANGS, no_subtitles).play({"choice_id": choice_id})
            assert await mpv.get("fullscreen") is fullscreen
            return await mpv.get("fullscreen-sets")
        finally:
            await mpv.close()

    assert asyncio.run(sets(True)) == 2
    assert asyncio.run(sets(False)) == 0


@pytest.fixture(autouse=True)
def quick_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Above the fake's 0.2 s late shrink, so a fit that doesn't last is still caught.
    monkeypatch.setattr(player_module, "FIT_STABLE_S", 0.3)
    monkeypatch.setattr(player_module, "FIT_SETTLE_S", 1.0)


@pytest.mark.parametrize(
    ("ignored", "late_shrink", "toggles", "fits"),
    [
        (0, 0, 2, True),  # opens small (2026-12-12): one toggle fixes it
        (1, 0, 4, True),  # the first toggle is lost: a second one fixes it
        (99, 0, 4, False),  # never fits: play says so
        (0, 0.2, 2, True),  # opens full screen, then shrinks 0.2 s later (2026-12-13)
        (0, 60, 0, True),  # opens full screen and stays: nothing to toggle
    ],
)
def test_play_checks_the_picture_fills_the_screen(
    tmp_path: Path, ignored: int, late_shrink: float, toggles: int, fits: bool
) -> None:

    async def go() -> None:
        choices = ChoiceTable()
        choice_id = choices.add(Choice(URL, "Reservoir Dogs", "1080p", "Example"))
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            await mpv.command("set_property", "ignore-fullscreen", ignored)
            await mpv.command("set_property", "late-shrink", late_shrink)
            reply = await Player(mpv, choices, LANGS, no_subtitles).play({"choice_id": choice_id})
            assert reply.ok
            assert await mpv.get("fullscreen-sets") == toggles
            assert (NOT_FITTED in reply.message) is not fits
            size = await mpv.get("osd-dimensions")
            assert size == ({"w": 1920, "h": 1080} if fits else {"w": 1916, "h": 820})
        finally:
            await mpv.close()

    asyncio.run(go())


def test_fullscreen_op(tmp_path: Path) -> None:
    async def scenario(mpv: Mpv, p: Player) -> None:
        with pytest.raises(Refused, match="nothing is playing"):
            await p.fullscreen({})
        await load(mpv)  # labwc left the window at 1916x820
        assert await p.fullscreen({}) == Response(
            True,
            "full screen (1920x1080)",
            {"fits": True, "window": "1920x1080", "screen": "1920x1080"},
        )

        await mpv.command("set_property", "ignore-fullscreen", 99)
        await mpv.command("set_property", "fullscreen", False)
        stuck = await p.fullscreen({})
        assert not stuck.ok
        assert (
            stuck.message == "still not full screen: the picture is 1916x820 on a 1920x1080 screen"
        )

        # An mpv without display-width/height (older builds): re-applied, not checked.
        await mpv.command("set_property", "ignore-fullscreen", 0)
        await mpv.command("set_property", "display-width", None)
        sets = await mpv.get("fullscreen-sets")
        unknown = await p.fullscreen({})
        assert unknown.ok and "couldn't check" in unknown.message
        assert unknown.data == {"fits": None, "window": "1920x1080"}
        assert await mpv.get("fullscreen-sets") == int(str(sets)) + 2  # toggled once anyway

    run(tmp_path, scenario)


def test_play_reports_the_speaker(tmp_path: Path) -> None:
    class Ready(Speaker):
        async def prepare(self) -> str:
            return "sound on the speaker"

    choices = ChoiceTable()
    choice_id = choices.add(Choice(URL, "Reservoir Dogs", "1080p", "Example"))

    async def go() -> Response:
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            p = Player(mpv, choices, LANGS, no_subtitles, Ready("", 0.0))
            return await p.play({"choice_id": choice_id})
        finally:
            await mpv.close()

    played = asyncio.run(go())
    assert played.message.startswith(
        "playing Reservoir Dogs (1080p, from Example); sound on the speaker"
    )


def play_with(
    tmp_path: Path, subs: list[tuple[str, str]], langs: tuple[str, ...], url: str = URL
) -> tuple[Response, JSONObject]:
    choices = ChoiceTable()
    choice_id = choices.add(Choice(url, "Dune: Part Two", "1080p", "Example"))

    async def find(choice: Choice) -> list[tuple[str, str]]:
        return subs

    async def go() -> tuple[Response, JSONObject]:
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            p = Player(mpv, choices, langs, find)
            played = await p.play({"choice_id": choice_id})
            return played, (await p.status({})).data
        finally:
            await mpv.close()

    return asyncio.run(go())


HE = ("heb", "https://subs.example.org/101.srt")
EN = ("eng", "https://subs.example.org/102.srt")


def test_play_prefers_addon_subtitle_in_first_language(tmp_path: Path) -> None:
    played, status = play_with(tmp_path, [EN, HE], ("he", "en"))
    assert played.message.endswith(", he subtitles")
    assert status["subtitle"] == {
        "track_id": 3,
        "lang": "he",
        "title": "he (addon)",
        "external": True,
        "selected": True,
    }


def test_play_falls_back_to_embedded(tmp_path: Path) -> None:
    # No Hebrew anywhere; English exists both ways, and the addon's copy wins.
    played, status = play_with(tmp_path, [EN], ("he", "en"))
    subtitle = status["subtitle"]
    assert isinstance(subtitle, dict) and subtitle["external"] is True

    # No addon subtitles at all: the embedded English track.
    played, status = play_with(tmp_path, [], ("he", "en"))
    subtitle = status["subtitle"]
    assert isinstance(subtitle, dict) and subtitle["external"] is False
    assert subtitle["lang"] == "eng" and played.message.endswith(", en subtitles")


def test_play_without_a_matching_language(tmp_path: Path) -> None:
    played, status = play_with(tmp_path, [HE, EN], ("de",))
    assert played.message.endswith("no subtitles in de")
    assert status["subtitle"] is None


def test_play_stream_that_wont_open(tmp_path: Path) -> None:
    with pytest.raises(Refused, match="wouldn't open"):
        play_with(tmp_path, [], ("he",), url="https://media.example/unopenable.mkv")
