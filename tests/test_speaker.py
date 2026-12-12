"""The speaker logic against a fake bluetoothctl/wpctl (#25). The real thing is checked on the Pi."""

import asyncio
from collections.abc import Sequence

import pytest

from pi_cinema.player import speaker as speaker_module
from pi_cinema.player.speaker import Speaker

MAC = "28:FA:19:A6:D1:09"
NODE = "bluez_output.28_FA_19_A6_D1_09.1"


class FakeHost:
    def __init__(self, *, on: bool, connected: bool, volume: str, sink_follows: bool = True):
        self.on, self.connected, self.volume, self.sink_follows = (
            on,
            connected,
            volume,
            sink_follows,
        )
        self.calls: list[tuple[str, ...]] = []

    async def run(self, argv: Sequence[str], timeout_s: float) -> str:
        cmd = tuple(argv)
        self.calls.append(cmd)
        if cmd[:2] == ("bluetoothctl", "connect"):
            self.connected = self.on
            return ""
        if cmd[:2] == ("bluetoothctl", "info"):
            return f"Device {MAC}\n\tConnected: {'yes' if self.connected else 'no'}\n"
        if cmd[:2] == ("wpctl", "inspect"):
            on_speaker = self.connected and self.sink_follows
            return f'  * node.name = "{NODE if on_speaker else "alsa_output.hdmi"}"\n'
        if cmd[:2] == ("wpctl", "get-volume"):
            return f"Volume: {self.volume}\n"
        if cmd[:2] == ("wpctl", "set-volume"):
            self.volume = cmd[3]
        if cmd[:2] == ("wpctl", "set-mute"):
            self.volume = self.volume.replace(" [MUTED]", "")
        return ""

    def setters(self) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c[1] in ("set-volume", "set-mute", "connect")]


def prepare(host: FakeHost, address: str = MAC) -> str:
    return asyncio.run(Speaker(address, 0.55, host.run).prepare())


def test_no_speaker_configured() -> None:
    host = FakeHost(on=True, connected=True, volume="0.00")
    assert prepare(host, "") == "" and host.calls == []


def test_connected_and_audible_changes_nothing() -> None:
    host = FakeHost(on=True, connected=True, volume="0.40")
    assert prepare(host) == "sound on the speaker"
    assert host.setters() == []


def test_reconnected_at_volume_zero_is_fixed() -> None:
    # What the JBL did on the Pi: back on, connected, sink volume 0.00.
    host = FakeHost(on=True, connected=False, volume="0.00")
    assert prepare(host) == "sound on the speaker (its volume was 0, set to 55%)"
    assert host.volume == "0.55"
    assert ("bluetoothctl", "connect", MAC) in host.calls


def test_muted_is_unmuted_without_touching_the_level() -> None:
    host = FakeHost(on=True, connected=True, volume="0.40 [MUTED]")
    assert prepare(host) == "sound on the speaker (it was muted, unmuted it)"
    assert host.volume == "0.40"


def test_speaker_off_falls_back_to_the_projector() -> None:
    host = FakeHost(on=False, connected=False, volume="0.00")
    assert prepare(host) == "sound on the projector: the speaker isn't on"
    assert not [c for c in host.calls if c[0] == "wpctl"]


def test_sink_that_never_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speaker_module, "SINK_SWITCH_S", 0.1)
    host = FakeHost(on=True, connected=True, volume="0.40", sink_follows=False)
    assert prepare(host) == "the speaker is connected but the sound is still on the projector"


def test_a_missing_command_is_not_an_error() -> None:
    out = asyncio.run(speaker_module.run_command(["/nonexistent/bluetoothctl", "info"], 1.0))
    assert out == ""
