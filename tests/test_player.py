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
from pi_cinema.player.mpv import Mpv, MpvError, expand_langs
from pi_cinema.player.player import Player
from pi_cinema.protocol import Refused
from pi_cinema.state import Choice, ChoiceTable

FAKE = [sys.executable, str(Path(__file__).parent / "fakes" / "fake_mpv.py")]
URL = "https://media.example/films/night.mkv"

Scenario = Callable[[Mpv, Player], Awaitable[None]]


def run(tmp_path: Path, scenario: Scenario, config: PlayerConfig | None = None) -> None:
    async def go() -> None:
        mpv = Mpv(config or PlayerConfig(), tmp_path / "mpv.sock", FAKE)
        await mpv.start()
        try:
            await scenario(mpv, Player(mpv, ChoiceTable()))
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
            await scenario(mpv, Player(mpv, ChoiceTable()))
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
            p = Player(mpv, choices)
            played = await p.play({"choice_id": choice_id})
            assert played.message == "playing Night of the Living Dead (Archive 480p, from Archive)"
            status = (await p.status({})).data
            assert status["state"] == "playing" and status["title"] == "Night of the Living Dead"
            for bad in ({"choice_id": "c99"}, {}, {"choice_id": choice_id, "resume": "yes"}):
                with pytest.raises(Refused):
                    await p.play(bad)
        finally:
            await mpv.close()

    asyncio.run(go())
