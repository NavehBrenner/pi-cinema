"""Scanning, pairing and choosing speakers against a fake bluetoothctl (#33).

The `info` text is the Pi's own (BlueZ 5.66, the JBL Clip 4). The real scan and pairing are
checked on the Pi.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pi_cinema.player.speaker import Speaker
from pi_cinema.player.speakers import Handles, Speakers, addresses, parse_info
from pi_cinema.protocol import Refused, Response

JBL = "28:FA:19:A6:D1:09"
KITCHEN = "AA:BB:CC:DD:EE:01"
PHONE = "AA:BB:CC:DD:EE:02"
PIN_ONLY = "AA:BB:CC:DD:EE:03"

AUDIO_UUIDS = """\
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
\tUUID: A/V Remote Control Target (0000110c-0000-1000-8000-00805f9b34fb)
"""


def info_text(address: str, name: str, *, paired: bool, connected: bool, audio: bool) -> str:
    yes = {True: "yes", False: "no"}
    return (
        f"Device {address} (public)\n\tName: {name}\n\tAlias: {name}\n"
        f"\tClass: 0x00240414\n\tIcon: {'audio-card' if audio else 'phone'}\n"
        f"\tPaired: {yes[paired]}\n\tBonded: {yes[paired]}\n\tTrusted: {yes[paired]}\n"
        f"\tBlocked: no\n\tConnected: {yes[connected]}\n\tLegacyPairing: no\n"
        + (AUDIO_UUIDS if audio else "")
    )


@dataclass
class Dev:
    name: str
    audio: bool = True
    paired: bool = False
    connected: bool = False
    pairable: bool = True  # False: wants a PIN, so Just Works fails


@dataclass
class FakeBluez:
    devices: dict[str, Dev]
    in_range: set[str] = field(default_factory=set)
    calls: list[tuple[str, ...]] = field(default_factory=list)

    async def run(self, argv: Sequence[str], timeout_s: float) -> str:
        cmd = tuple(argv)
        self.calls.append(cmd)
        if cmd[0] == "wpctl":
            return ""
        if cmd[1:] == ("devices", "Paired"):
            return "".join(f"Device {a} {d.name}\n" for a, d in self.devices.items() if d.paired)
        if cmd[1:] == ("devices",):
            return "".join(f"Device {a} {d.name}\n" for a, d in self.devices.items())
        if "scan" in cmd:
            # Colours and all, as bluetoothctl prints it.
            return "".join(
                f"\x1b[0;93m[CHG]\x1b[0m Device {a} RSSI: -60\n"
                if self.devices[a].paired
                else f"[\x1b[0;92mNEW\x1b[0m] Device {a} {self.devices[a].name}\n"
                for a in sorted(self.in_range)
            )
        address = cmd[-1]
        dev = self.devices.get(address)
        if cmd[1] == "info":
            if dev is None:
                return f"Device {address} not available\n"
            return info_text(
                address, dev.name, paired=dev.paired, connected=dev.connected, audio=dev.audio
            )
        if dev is None:
            return ""
        if cmd[-2] == "pair" and dev.pairable and address in self.in_range:
            dev.paired = True
        if cmd[1] == "connect" and dev.paired and address in self.in_range:
            dev.connected = True
        if cmd[1] == "remove":
            del self.devices[address]
        return ""


def bluez() -> FakeBluez:
    return FakeBluez(
        {
            JBL: Dev("JBL Clip 4", paired=True),
            KITCHEN: Dev("Kitchen <b>Speaker</b>"),
            PHONE: Dev("Someone's phone", audio=False),
            PIN_ONLY: Dev("Old speaker", pairable=False),
        },
        in_range={KITCHEN, PHONE, PIN_ONLY},
    )


def make(
    fake: FakeBluez, default: str = JBL, state: Path | None = None
) -> tuple[Speakers, Speaker]:
    speaker = Speaker(default, 0.55, fake.run)
    return Speakers(speaker, default, state, fake.run), speaker


def go(handler: object, **args: object) -> Response:
    assert callable(handler)
    result = asyncio.run(handler(args))
    assert isinstance(result, Response)
    return result


def ids(r: Response) -> dict[str, str]:
    entries = r.data["speakers"]
    assert isinstance(entries, list)
    return {str(e["name"]): str(e["speaker_id"]) for e in entries if isinstance(e, dict)}


def test_parse_info_reads_the_pi_s_jbl() -> None:
    d = parse_info(JBL, info_text(JBL, "JBL Clip 4", paired=True, connected=True, audio=True))
    assert d is not None
    assert (d.name, d.paired, d.connected, d.audio) == ("JBL Clip 4", True, True, True)
    assert parse_info(JBL, f"Device {JBL} not available\n") is None


def test_addresses_strips_colours_and_dedupes() -> None:
    # As the Pi prints it: colours wrapped in readline's \x01/\x02 markers.
    out = f"[\x01\x1b[0;92m\x02NEW\x01\x1b[0m\x02] Device {KITCHEN} K\n[CHG] Device {KITCHEN} RSSI: -40\n"
    assert addresses(out) == [KITCHEN]


def test_list_shows_paired_speakers_and_the_one_in_use() -> None:
    fake = bluez()
    speakers, _ = make(fake)
    r = go(speakers.speakers)
    assert r.ok and r.message == "paired speakers: JBL Clip 4; using JBL Clip 4"
    assert list(ids(r)) == ["JBL Clip 4"]
    assert not [c for c in fake.calls if "scan" in c]


def test_scan_lists_only_speakers_with_clean_names_and_no_addresses() -> None:
    fake = bluez()
    speakers, _ = make(fake)
    r = go(speakers.speakers, action="scan")
    assert r.ok
    assert sorted(ids(r)) == ["Kitchen Speaker", "Old speaker"]
    assert JBL not in str(r) and KITCHEN not in str(r)
    assert ("bluetoothctl", "--timeout", "10", "scan", "bredr") in fake.calls


def test_scan_with_nothing_around_says_how_to_make_one_show_up() -> None:
    fake = bluez()
    fake.in_range = set()
    fake.devices = {JBL: fake.devices[JBL]}
    speakers, _ = make(fake)
    r = go(speakers.speakers, action="scan")
    assert r.ok and r.data["speakers"] == [] and "pairing mode" in r.message


def test_pair_pairs_trusts_and_switches_the_sound(tmp_path: Path) -> None:
    fake = bluez()
    state = tmp_path / "new" / "speaker"  # dir made on first save
    speakers, speaker = make(fake, state=state)
    kitchen = ids(go(speakers.speakers, action="scan"))["Kitchen Speaker"]
    r = go(speakers.speaker_pair, speaker_id=kitchen)
    assert r.ok and r.message.startswith("paired with Kitchen Speaker; ")
    assert ("bluetoothctl", "--agent", "NoInputNoOutput", "pair", KITCHEN) in fake.calls
    assert ("bluetoothctl", "trust", KITCHEN) in fake.calls
    assert speaker.address == KITCHEN and state.read_text() == KITCHEN + "\n"


def test_a_speaker_that_wants_a_pin_is_not_paired() -> None:
    fake = bluez()
    speakers, speaker = make(fake)
    old = ids(go(speakers.speakers, action="scan"))["Old speaker"]
    r = go(speakers.speaker_pair, speaker_id=old)
    assert not r.ok and "PIN" in r.message
    assert speaker.address == JBL and ("bluetoothctl", "trust", PIN_ONLY) not in fake.calls


def test_only_speakers_get_handles_so_a_phone_cannot_be_paired() -> None:
    speakers, _ = make(bluez())
    go(speakers.speakers, action="scan")
    handed_out = [speakers._handles.address(f"s{n}") for n in range(1, 10)]
    assert PHONE not in handed_out


@pytest.mark.parametrize("speaker_id", ["s99", "c1", JBL, None])
def test_unknown_or_expired_ids_are_refused(speaker_id: object) -> None:
    speakers, _ = make(bluez())
    with pytest.raises(Refused):
        go(speakers.speaker_pair, speaker_id=speaker_id)


def test_handles_expire_and_stay_stable_while_live() -> None:
    now = [0.0]
    handles = Handles(lambda: now[0])
    first = handles.handle(KITCHEN)
    assert handles.handle(KITCHEN) == first and handles.handle(JBL) != first
    now[0] += 31 * 60
    assert handles.address(first) is None


def test_use_needs_a_paired_speaker() -> None:
    speakers, speaker = make(bluez())
    kitchen = ids(go(speakers.speakers, action="scan"))["Kitchen Speaker"]
    with pytest.raises(Refused, match="speaker_pair"):
        go(speakers.speaker_use, speaker_id=kitchen)
    assert speaker.address == JBL


def test_use_switches_between_paired_speakers(tmp_path: Path) -> None:
    fake = bluez()
    fake.devices[KITCHEN].paired = True
    speakers, speaker = make(fake, state=tmp_path / "speaker")
    kitchen = ids(go(speakers.speakers))["Kitchen Speaker"]
    r = go(speakers.speaker_use, speaker_id=kitchen)
    assert r.ok and r.message.startswith("switched to Kitchen Speaker; ")
    assert speaker.address == KITCHEN


def test_the_choice_survives_a_restart_and_beats_config(tmp_path: Path) -> None:
    state = tmp_path / "speaker"
    state.write_text(KITCHEN + "\n")
    _, speaker = make(bluez(), state=state)
    assert speaker.address == KITCHEN


def test_a_bad_saved_file_falls_back_to_config(tmp_path: Path) -> None:
    state = tmp_path / "speaker"
    state.write_text("rm -rf /\n")
    _, speaker = make(bluez(), state=state)
    assert speaker.address == JBL


def test_forgetting_the_speaker_in_use_falls_back(tmp_path: Path) -> None:
    fake = bluez()
    state = tmp_path / "speaker"
    speakers, speaker = make(fake, state=state)
    jbl = ids(go(speakers.speakers))["JBL Clip 4"]
    r = go(speakers.speaker_forget, speaker_id=jbl)
    assert r.ok and r.message == "forgot JBL Clip 4; sound goes to the projector"
    assert JBL not in fake.devices and speaker.address == ""
    # The empty choice is saved too, so config's (now unpaired) speaker isn't retried.
    assert state.read_text() == "\n"
    _, restarted = make(fake, state=state)
    assert restarted.address == ""
