"""The Bluetooth speaker (SPEC §2.1, #25): make an already-paired speaker the sound for `play`.

Never pairs or trusts anything: the owner pairs once by hand. This only connects the
configured address, and fixes the sink volume, which came back at 0 after the JBL
reconnected (found on the Pi).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence

log = logging.getLogger(__name__)

SPEAKER_CONNECT_S = 8.0
SINK_SWITCH_S = 3.0
COMMAND_S = 5.0
_VOLUME = re.compile(r"Volume:\s*([0-9.]+)")

Run = Callable[[Sequence[str], float], Awaitable[str]]


async def run_command(argv: Sequence[str], timeout_s: float) -> str:
    """stdout of a command, or "" if it fails or takes too long. Never raises."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError as e:
        log.warning("%s: %s", argv[0], e)
        return ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("%s %s: no answer in %ss", argv[0], argv[1], timeout_s)
        return ""
    return out.decode(errors="replace")


class Speaker:
    def __init__(self, address: str, volume: float, run: Run = run_command) -> None:
        self._volume = volume
        self._run = run
        self.use(address)

    @property
    def address(self) -> str:
        return self._address

    def use(self, address: str) -> None:
        """Make `prepare` bring up this speaker from now on ("" = sound always on HDMI)."""
        self._address = address
        self._node = "bluez_output." + address.replace(":", "_")

    async def _connected(self) -> bool:
        info = await self._run(("bluetoothctl", "info", self._address), COMMAND_S)
        return "Connected: yes" in info

    async def prepare(self) -> str:
        """Connect the speaker and unmute its sink if needed. Returns a clause for `play`."""
        if not self._address:
            return ""
        if not await self._connected():
            await self._run(("bluetoothctl", "connect", self._address), SPEAKER_CONNECT_S)
            if not await self._connected():
                return "sound on the projector: the speaker isn't on"
        # PipeWire makes a newly connected speaker the default sink by itself, shortly after.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SINK_SWITCH_S
        sink = "@DEFAULT_AUDIO_SINK@"
        while self._node not in await self._run(("wpctl", "inspect", sink), COMMAND_S):
            if loop.time() > deadline:
                return "the speaker is connected but the sound is still on the projector"
            await asyncio.sleep(0.25)
        state = await self._run(("wpctl", "get-volume", sink), COMMAND_S)
        level = _VOLUME.search(state)
        silent = level is not None and float(level.group(1)) == 0
        if not silent and "[MUTED]" not in state:
            return "sound on the speaker"
        await self._run(("wpctl", "set-mute", sink, "0"), COMMAND_S)
        if not silent:
            return "sound on the speaker (it was muted, unmuted it)"
        await self._run(("wpctl", "set-volume", sink, f"{self._volume:.2f}"), COMMAND_S)
        return f"sound on the speaker (its volume was 0, set to {round(self._volume * 100)}%)"
