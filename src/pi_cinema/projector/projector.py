"""Projector power and input (SPEC §7.2), over any ESC/VP21 transport.

Measured on the EB-FH52 (#7): PWR OFF reaches standby in ~2.5 s. PWR ON is on
after ~73 s; for the first ~40 s every query answers ERR, then 02 (warming).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from pi_cinema.projector.epson import ERR, ProjectorError

State = Literal["off", "warming", "on", "cooling", "unknown"]
Send = Callable[[str], Awaitable[str]]

# ESC/VP21 PWR? replies. 04 is standby with the network on; 05 (abnormal standby) and
# ERR are "unknown".
_STATES: dict[str, State] = {"00": "off", "04": "off", "01": "on", "02": "warming", "03": "cooling"}
POLL_S = 2.0
# Warm-up measured 73 s. Below cinema-mcp's 120 s call timeout, so `projector on` answers.
WARM_UP_S = 100.0
COOL_DOWN_S = 15.0
# Its web server drops the odd request around power changes (seen 2026-12-18: one request
# timed out ~8 s after PWR OFF, another during warm-up). A command is tried this many times.
ATTEMPTS = 3
INPUTS = {"30": "HDMI1", "A0": "HDMI2"}


class Projector:
    """``send=None`` is the null backend: nothing to control, state always unknown."""

    def __init__(self, send: Send | None, pi_input: str) -> None:
        self._send = send
        self._pi_input = pi_input

    @property
    def present(self) -> bool:
        return self._send is not None

    @property
    def pi_input(self) -> str:
        return INPUTS.get(self._pi_input, self._pi_input)

    async def _command(self, command: str, attempts: int = ATTEMPTS) -> str:
        if self._send is None:
            raise ProjectorError("no projector is configured")
        for _ in range(attempts - 1):
            try:
                return await self._send(command)
            except ProjectorError:
                await asyncio.sleep(POLL_S)
        return await self._send(command)

    async def state(self, attempts: int = 1) -> State:
        """One try by default, for a quick `status`; the power sequences retry."""
        if self._send is None:
            return "unknown"
        return _STATES.get(await self._command("PWR?", attempts), "unknown")

    async def source(self) -> str:
        """The input on screen, by name (HDMI2), or "" while the projector can't say."""
        reply = await self._command("SOURCE?")
        return "" if reply == ERR else INPUTS.get(reply, reply)

    async def _wait(self, want: State, limit_s: float) -> State:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit_s
        state = await self.state(ATTEMPTS)
        while state != want and loop.time() < deadline:
            await asyncio.sleep(POLL_S)
            try:
                state = await self.state()
            except ProjectorError:
                state = "unknown"  # a dropped poll; the deadline still holds
        return state

    async def power_on(self) -> bool:
        """Turn on (waiting out a cool-down) and switch to the Pi. True if it had to start up.

        Raises ProjectorError if it can't be reached or doesn't come on.
        """
        state = await self.state(ATTEMPTS)
        if state == "cooling":
            state = await self._wait("off", COOL_DOWN_S)
        started = state != "on"
        if started:
            if state != "warming":
                await self._command("PWR ON")
            if await self._wait("on", WARM_UP_S) != "on":
                raise ProjectorError(f"the projector didn't come on in {round(WARM_UP_S)} s")
        if await self._command("SOURCE?") != self._pi_input:
            await self._command(f"SOURCE {self._pi_input}")
        return started

    async def power_off(self) -> bool:
        """Standby. False if it was already off or cooling down."""
        if await self.state(ATTEMPTS) in ("off", "cooling"):
            return False
        await self._command("PWR OFF")
        return True
