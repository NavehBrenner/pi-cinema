"""Projector power logic against a fake ESC/VP21 projector, and Web Control over local HTTP.

The timings and replies the fake follows were measured on the EB-FH52 (#7).
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import Awaitable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pytest

from pi_cinema.daemon.config import PlayerConfig
from pi_cinema.player.mpv import Mpv
from pi_cinema.player.player import WARMING, Player
from pi_cinema.projector import projector as projector_module
from pi_cinema.projector.epson import ERR, ProjectorError, WebControl
from pi_cinema.projector.projector import Projector
from pi_cinema.protocol import JSONObject, Refused, Response
from pi_cinema.state import Choice, ChoiceTable


class FakeEpson:
    """Power state over PWR? polls. After PWR ON: ``err_polls`` × ERR, then 02, then 01."""

    def __init__(self, power: str = "04", source: str = "30", err_polls: int = 2) -> None:
        self.power, self.source, self.err_polls = power, source, err_polls
        self.sent: list[str] = []
        self.reachable = True
        self.stuck = False  # never finishes warming up
        self.held = False  # stays warming up until a test sets this back to False
        self._script: list[str] = []

    async def send(self, command: str) -> str:
        if not self.reachable:
            raise ProjectorError("the projector isn't reachable on the network")
        self.sent.append(command)
        if command == "PWR?":
            if self.held and self._script:
                self.power = "02"
                return "02"
            if self._script:
                self.power = self._script.pop(0)
                return self.power if self.power != "x" else ERR
            if self.power == "03":
                self.power = "04"
                return "03"
            return self.power
        if command == "PWR ON":
            if self.power in ("00", "04"):
                self._script = ["x"] * self.err_polls + ["02"] + ([] if self.stuck else ["01"])
                if self.stuck:
                    self._script += ["02"] * 1000
            return "SUCCESS"
        if command == "PWR OFF":
            self.power = "04"
            return "SUCCESS"
        if command == "SOURCE?":
            return self.source if self.power == "01" else ERR
        if command.startswith("SOURCE "):
            self.source = command.split()[1]
            return "SUCCESS"
        return ERR

    def commands(self) -> list[str]:
        return [c for c in self.sent if not c.endswith("?")]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(projector_module, "POLL_S", 0.01)
    monkeypatch.setattr(projector_module, "WARM_UP_S", 0.5)


def test_power_on_from_standby_waits_and_switches_to_the_pi() -> None:
    fake = FakeEpson()
    started = asyncio.run(Projector(fake.send, "A0").power_on())
    assert started and fake.power == "01" and fake.source == "A0"
    assert fake.commands() == ["PWR ON", "SOURCE A0"]


def test_power_on_when_already_on_only_fixes_the_input() -> None:
    fake = FakeEpson(power="01", source="A0")
    assert asyncio.run(Projector(fake.send, "A0").power_on()) is False
    assert fake.commands() == []
    fake.source = "30"
    asyncio.run(Projector(fake.send, "A0").power_on())
    assert fake.commands() == ["SOURCE A0"]


def test_power_on_while_cooling_waits_for_standby_first() -> None:
    fake = FakeEpson(power="03")
    asyncio.run(Projector(fake.send, "A0").power_on())
    assert fake.sent[:2] == ["PWR?", "PWR?"] and fake.commands() == ["PWR ON", "SOURCE A0"]


def test_power_on_that_never_finishes_raises() -> None:
    fake = FakeEpson()
    fake.stuck = True
    with pytest.raises(ProjectorError, match="didn't come on"):
        asyncio.run(Projector(fake.send, "A0").power_on())


def test_power_off_and_state() -> None:
    fake = FakeEpson(power="01")
    p = Projector(fake.send, "A0")
    assert asyncio.run(p.state()) == "on"
    assert asyncio.run(p.power_off()) is True
    assert asyncio.run(p.state()) == "off"
    assert asyncio.run(p.power_off()) is False
    assert fake.commands() == ["PWR OFF"]


def test_dropped_requests_are_retried() -> None:
    fake = FakeEpson()
    real = fake.send
    drops = iter([True, False, True, True, False] + [False] * 100)

    async def flaky(command: str) -> str:
        if next(drops):
            raise ProjectorError("the projector isn't reachable on the network")
        return await real(command)

    assert asyncio.run(Projector(flaky, "A0").power_on()) is True
    assert fake.power == "01" and fake.source == "A0"


def test_null_backend() -> None:
    p = Projector(None, "30")
    assert not p.present and asyncio.run(p.state()) == "unknown"
    with pytest.raises(ProjectorError):
        asyncio.run(p.power_on())


class _Epson(BaseHTTPRequestHandler):
    replies: dict[str, object] = {}
    seen: list[tuple[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        command = unquote(self.path.partition("jsoncallback=")[2])
        type(self).seen.append((command, self.headers.get("Referer", "")))
        reply = type(self).replies.get(command)
        if reply == 401:
            self.send_response(401)
            self.end_headers()
            return
        body = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def epson() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Epson)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Epson.seen = []
    try:
        yield f"127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def feature(reply: str, error: bool = False) -> dict[str, object]:
    return {"projector": {"feature": {"name": "esc/vp21", "reply": reply, "error": error}}}


def test_web_control_replies(epson: str) -> None:
    _Epson.replies = {
        "PWR?": feature("01"),
        "SOURCE A0": feature("SUCCESS"),
        "LAMP?": feature("ERR", error=True),
        "SNO?": b"<html>not json</html>",
        "ERR?": 401,
    }
    web = WebControl(epson, "", timeout_s=2)
    assert asyncio.run(web.send("PWR?")) == "01"
    assert asyncio.run(web.send("SOURCE A0")) == "SUCCESS"
    assert asyncio.run(web.send("LAMP?")) == ERR
    with pytest.raises(ProjectorError, match="isn't Web Control JSON"):
        asyncio.run(web.send("SNO?"))
    with pytest.raises(ProjectorError, match="password"):
        asyncio.run(web.send("ERR?"))
    # The projector answers 401 to requests that don't come from its own page.
    assert all(ref == f"http://{epson}/cgi-bin/webconf" for _, ref in _Epson.seen)
    assert ("SOURCE A0", f"http://{epson}/cgi-bin/webconf") in _Epson.seen


def test_web_control_unreachable() -> None:
    # Port 9 on localhost: nothing listens, the connection is refused at once.
    with pytest.raises(ProjectorError, match="isn't reachable"):
        asyncio.run(WebControl("127.0.0.1:9", "", timeout_s=1).send("PWR?"))


# --- The player with a projector: play, status, stop and the  op (SPEC §7.2) ---

FAKE_MPV = [sys.executable, str(Path(__file__).parent / "fakes" / "fake_mpv.py")]
URL = "https://media.example/films/night.mkv"


async def no_subtitles(choice: Choice) -> list[tuple[str, str]]:
    return []


Scenario = Callable[[Player, ChoiceTable], Awaitable[None]]


def with_player(tmp_path: Path, fake: FakeEpson | None, scenario: Scenario) -> None:
    async def go() -> None:
        mpv = Mpv(PlayerConfig(), tmp_path / "mpv.sock", FAKE_MPV)
        await mpv.start()
        choices = ChoiceTable()
        projector = Projector(fake.send if fake else None, "A0")
        try:
            await scenario(Player(mpv, choices, ("en",), no_subtitles, None, projector), choices)
        finally:
            await mpv.close()

    asyncio.run(go())


async def play(p: Player, choices: ChoiceTable) -> Response:
    return await p.play({"choice_id": choices.add(Choice(URL, "Reservoir Dogs", "1080p", "X"))})


async def settled(p: Player) -> JSONObject:
    """Status once the background power-on has finished."""
    for _ in range(200):
        status = (await p.status({})).data
        if status.get("projector") in ("on", "unreachable") and status.get("state") != "paused":
            return status
        await asyncio.sleep(0.02)
    return (await p.status({})).data


def test_play_holds_the_film_until_the_projector_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(projector_module, "WARM_UP_S", 10.0)
    fake = FakeEpson()
    fake.held = True

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        played = await play(p, choices)
        assert played.ok and WARMING in played.message
        status = (await p.status({})).data
        assert status["state"] == "paused" and status["projector"] == "warming"
        fake.held = False
        status = await settled(p)
        assert status["state"] == "playing" and status["projector"] == "on"
        assert fake.source == "A0" and fake.commands() == ["PWR ON", "SOURCE A0"]

    with_player(tmp_path, fake, scenario)


def test_play_with_the_projector_on_doesnt_wait(tmp_path: Path) -> None:
    fake = FakeEpson(power="01", source="30")

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        played = await play(p, choices)
        assert "projector" not in played.message
        status = await settled(p)
        assert status["state"] == "playing" and fake.commands() == ["SOURCE A0"]

    with_player(tmp_path, fake, scenario)


def test_play_with_the_projector_unreachable_still_plays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeEpson()
    fake.reachable = False
    monkeypatch.setattr(projector_module, "POLL_S", 0.01)

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        played = await play(p, choices)
        assert "isn't reachable on the network; turn it on by hand" in played.message
        status = (await p.status({})).data
        assert status["state"] == "playing" and status["projector"] == "unreachable"

    with_player(tmp_path, fake, scenario)


def test_a_projector_that_never_comes_on_leaves_the_film_paused(tmp_path: Path) -> None:
    fake = FakeEpson()
    fake.stuck = True

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        await play(p, choices)
        await asyncio.sleep(0.8)  # past WARM_UP_S
        status = await p.status({})
        assert status.data["state"] == "paused"
        assert status.message.endswith("didn't come on in 0 s; the film is paused")

    with_player(tmp_path, fake, scenario)


def test_stop_during_warm_up_cancels_the_start(tmp_path: Path) -> None:
    fake = FakeEpson()
    fake.held = True

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        await play(p, choices)
        await p.stop({})
        polls = len(fake.sent)
        await asyncio.sleep(0.1)
        assert len(fake.sent) == polls and "SOURCE A0" not in fake.sent

    with_player(tmp_path, fake, scenario)


def test_projector_op(tmp_path: Path) -> None:
    fake = FakeEpson(source="30")

    async def scenario(p: Player, choices: ChoiceTable) -> None:
        with pytest.raises(Refused, match="must be one of"):
            await p.projector({"action": "reboot"})
        assert (await p.projector({"action": "status"})).message == "the projector is off"
        on = await p.projector({"action": "on"})
        assert on.message == "the projector is on, showing the Pi (HDMI2)"
        again = await p.projector({"action": "on"})
        assert again.message == "the projector is already on, showing the Pi (HDMI2)"
        fake.source = "30"
        status = await p.projector({"action": "status"})
        assert status.message == "the projector is on, showing HDMI1, not the Pi (HDMI2)"
        assert status.data == {"state": "on", "input": "HDMI1"}
        await play(p, choices)
        off = await p.projector({"action": "off"})
        assert off.message == "stopped the film and turned the projector off"
        assert (await p.status({})).data["state"] == "idle"
        assert (await p.projector({"action": "off"})).message == "the projector was already off"

    with_player(tmp_path, fake, scenario)


def test_projector_op_without_a_projector(tmp_path: Path) -> None:
    async def scenario(p: Player, choices: ChoiceTable) -> None:
        with pytest.raises(Refused, match="no projector"):
            await p.projector({"action": "on"})
        assert "projector" not in (await p.status({})).data

    with_player(tmp_path, None, scenario)
