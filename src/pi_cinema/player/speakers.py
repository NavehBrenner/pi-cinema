"""Finding, pairing and choosing Bluetooth speakers from chat (SPEC §2.1, §5, #33).

What keeps a chat message from bonding just anything nearby to the Pi:

- The agent never handles a Bluetooth address. ``speakers`` hands out short-lived handles
  (``s1``, ``s2``…), like the choice ids of ``streams``, and the other ops resolve them here.
- Only audio sinks are listed or paired, and pairing is Just Works only
  (``--agent NoInputNoOutput``): a device that wants a PIN or a passkey is refused.
- Device names are third-party text (anyone nearby can name a device anything), so they
  are cleaned and cut short like stream labels.
- ``speaker_pair`` and ``speaker_forget`` are separate ops so that hearth can ask the owner
  to approve each call (its approvals are per tool). Someone also has to put the speaker in
  pairing mode by hand.

The speaker chosen with ``speaker_use`` or ``speaker_pair`` is saved, so ``play`` keeps
using it after a restart. Without a saved choice, config's ``speaker`` is used.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pi_cinema.player.speaker import COMMAND_S, Run, Speaker, run_command
from pi_cinema.protocol import MAX_LABEL_CHARS, JSONObject, Refused, Response, clean

log = logging.getLogger(__name__)

SPEAKER_SCAN_S = 10
SPEAKER_PAIR_S = 30.0
SPEAKER_HANDLE_TTL_S = 30 * 60
MAX_SPEAKERS = 8

# Colours, plus the \x01/\x02 readline markers bluetoothctl wraps them in (seen on the Pi).
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|[\x01\x02]")
_ADDRESS = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"
_DEVICE = re.compile(rf"\bDevice ({_ADDRESS})\b")
_HANDLE = re.compile(r"s[0-9]{1,9}")
# Advertised services: A2DP's Audio Sink. BlueZ's icon covers a speaker that hasn't sent
# its service list yet (the Class of Device says audio).
_AUDIO_SINK_UUID = "0000110b-"
_AUDIO_ICON = re.compile(r"^\s*Icon: audio-", re.MULTILINE)
UNNAMED = "a speaker with no name"
PAIRING_MODE = "put it in pairing mode (usually by holding its Bluetooth button)"


@dataclass(frozen=True)
class Device:
    address: str
    name: str
    paired: bool
    connected: bool
    audio: bool


def _field(text: str, key: str) -> str:
    m = re.search(rf"^\s*{key}: (.*)$", text, re.MULTILINE)
    return m.group(1).strip() if m else ""


def parse_info(address: str, text: str) -> Device | None:
    """``bluetoothctl info`` output, or None when BlueZ doesn't know the device (any more)."""
    text = _ANSI.sub("", text)
    # An unknown device reads "Device … not available": no fields at all.
    if not _field(text, "Paired"):
        return None
    return Device(
        address=address,
        name=clean(_field(text, "Name") or _field(text, "Alias"), MAX_LABEL_CHARS) or UNNAMED,
        paired=_field(text, "Paired") == "yes",
        connected=_field(text, "Connected") == "yes",
        audio=_AUDIO_SINK_UUID in text.lower() or _AUDIO_ICON.search(text) is not None,
    )


def addresses(text: str) -> list[str]:
    """Every device address mentioned in bluetoothctl output, first mention first."""
    found = (m.group(1).upper() for m in _DEVICE.finditer(_ANSI.sub("", text)))
    return list(dict.fromkeys(found))


class Handles:
    """``s1``, ``s2``… for addresses. A device keeps its handle while the handle is live."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._next = 1
        self._items: dict[str, tuple[float, str]] = {}

    def handle(self, address: str) -> str:
        now = self._clock()
        self._items = {k: v for k, v in self._items.items() if v[0] > now}
        found = [k for k, v in self._items.items() if v[1] == address]
        speaker_id = found[0] if found else f"s{self._next}"
        if not found:
            self._next += 1
        self._items[speaker_id] = (now + SPEAKER_HANDLE_TTL_S, address)
        return speaker_id

    def address(self, speaker_id: str) -> str | None:
        item = self._items.get(speaker_id)
        return item[1] if item and item[0] > self._clock() else None


def _names(devices: list[Device]) -> str:
    return ", ".join(d.name for d in devices)


class Speakers:
    def __init__(
        self,
        speaker: Speaker,
        default: str,
        state_file: Path | None = None,
        run: Run = run_command,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._speaker = speaker
        self._default = default
        self._state_file = state_file
        self._run = run
        self._handles = Handles(clock)
        # bluetoothctl sessions that overlap (a scan and a pair) confuse each other.
        self._lock = asyncio.Lock()
        saved = self._load()
        if saved is not None:
            speaker.use(saved)

    # The saved choice: an address, or "" for "no speaker". No file: config decides.
    def _load(self) -> str | None:
        if self._state_file is None:
            return None
        try:
            text = self._state_file.read_text().strip()
        except FileNotFoundError:
            return None
        except OSError as e:
            log.warning("can't read the saved speaker: %s", e)
            return None
        if text and not re.fullmatch(_ADDRESS, text):
            log.warning("ignoring a bad saved speaker in %s", self._state_file)
            return None
        return text.upper()

    def _save(self, address: str) -> None:
        if self._state_file is None:
            return
        try:
            self._state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(address + "\n")
            tmp.replace(self._state_file)
        except OSError as e:
            # Still used until cinemad restarts; after that, config's speaker again.
            log.warning("can't save the chosen speaker: %s", e)

    async def _device(self, address: str) -> Device | None:
        return parse_info(address, await self._run(("bluetoothctl", "info", address), COMMAND_S))

    async def _speakers(self, found: list[str]) -> list[Device]:
        devices = await asyncio.gather(*(self._device(a) for a in found))
        return [d for d in devices if d is not None and d.audio][:MAX_SPEAKERS]

    def _entry(self, d: Device) -> JSONObject:
        return {
            "speaker_id": self._handles.handle(d.address),
            "name": d.name,
            "paired": d.paired,
            "connected": d.connected,
            "in_use": d.address == self._speaker.address,
        }

    def _resolve(self, args: dict[str, object]) -> str:
        speaker_id = args.get("speaker_id")
        if not isinstance(speaker_id, str) or not _HANDLE.fullmatch(speaker_id):
            raise Refused("needs a speaker_id like s1, from `speakers`")
        address = self._handles.address(speaker_id)
        if address is None:
            raise Refused(f"{speaker_id} has expired or never existed: call `speakers` again")
        return address

    async def speakers(self, args: dict[str, object]) -> Response:
        action = args.get("action", "list")
        if action not in ("list", "scan"):
            raise Refused("action must be 'list' or 'scan'")
        async with self._lock:
            paired = addresses(await self._run(("bluetoothctl", "devices", "Paired"), COMMAND_S))
            if action == "list":
                devices = await self._speakers(paired)
                message = (
                    f"paired speakers: {_names(devices)}" if devices else "no speakers are paired"
                )
                in_use = [d.name for d in devices if d.address == self._speaker.address]
                message += f"; using {in_use[0]}" if in_use else "; sound on the projector"
                return Response(True, message, {"speakers": [self._entry(d) for d in devices]})
            argv = ("bluetoothctl", "--timeout", str(SPEAKER_SCAN_S), "scan", "bredr")
            seen = addresses(await self._run(argv, SPEAKER_SCAN_S + COMMAND_S))
            # BlueZ keeps what discovery found for a while: unpaired devices it lists now
            # were in range just now, even when the scan's own output missed them.
            known = addresses(await self._run(("bluetoothctl", "devices"), COMMAND_S))
            recent = [a for a in known if a not in paired]
            devices = await self._speakers(list(dict.fromkeys(seen + recent)))
        if not devices:
            return Response(
                True,
                "no speakers found nearby. A speaker that's connected to a phone may not show "
                f"up: {PAIRING_MODE} and scan again",
                {"speakers": []},
            )
        return Response(
            True,
            f"speakers nearby: {_names(devices)}",
            {"speakers": [self._entry(d) for d in devices]},
        )

    async def _switch(self, device: Device, lead: str) -> Response:
        self._speaker.use(device.address)
        self._save(device.address)
        sound = await self._speaker.prepare()
        return Response(True, f"{lead}; {sound}", {"name": device.name})

    async def speaker_pair(self, args: dict[str, object]) -> Response:
        address = self._resolve(args)
        async with self._lock:
            device = await self._device(address)
            if device is None:
                raise Refused(f"that speaker is no longer in range: {PAIRING_MODE} and scan again")
            if not device.audio:
                raise Refused(f"{device.name} isn't a speaker")
            if not device.paired:
                argv = ("bluetoothctl", "--agent", "NoInputNoOutput", "pair", address)
                await self._run(argv, SPEAKER_PAIR_S)
                after = await self._device(address)
                if after is None or not after.paired:
                    return Response(
                        False,
                        f"couldn't pair with {device.name}: {PAIRING_MODE} and try again. "
                        "A speaker that asks for a PIN can't be paired from here",
                    )
            await self._run(("bluetoothctl", "trust", address), COMMAND_S)
            return await self._switch(device, f"paired with {device.name}")

    async def speaker_use(self, args: dict[str, object]) -> Response:
        address = self._resolve(args)
        async with self._lock:
            device = await self._device(address)
            if device is None or not device.paired:
                name = device.name if device else "that speaker"
                raise Refused(f"{name} isn't paired: that needs `speaker_pair` first")
            return await self._switch(device, f"switched to {device.name}")

    async def speaker_forget(self, args: dict[str, object]) -> Response:
        address = self._resolve(args)
        async with self._lock:
            device = await self._device(address)
            name = device.name if device else "that speaker"
            await self._run(("bluetoothctl", "remove", address), COMMAND_S)
            if await self._device(address) is not None:
                return Response(False, f"couldn't forget {name}")
            if self._speaker.address != address:
                return Response(True, f"forgot {name}")
            # Back to config's speaker, unless that's the one just forgotten.
            fallback = "" if self._default.upper() == address else self._default
            self._speaker.use(fallback)
            self._save(fallback)
        after = "sound goes to the projector" if not fallback else "back to the usual speaker"
        return Response(True, f"forgot {name}; {after}")
