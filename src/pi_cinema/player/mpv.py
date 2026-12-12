"""One long-lived ``mpv --idle`` process and a client for its JSON IPC.

cinemad owns exactly one mpv. If it dies, it is restarted (idle) with a capped backoff.
Commands sent while mpv is down wait briefly, then fail with MpvError.
https://mpv.io/manual/stable/#json-ipc
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from collections.abc import Sequence
from pathlib import Path

from pi_cinema.daemon.config import PlayerConfig
from pi_cinema.protocol import Refused

log = logging.getLogger(__name__)

RESTART_MIN_S = 0.5
RESTART_MAX_S = 30.0
# An mpv that stayed up this long was healthy: the next crash restarts fast again.
HEALTHY_RUN_S = 60.0
STARTUP_TIMEOUT_S = 10.0
READY_WAIT_S = 3.0
COMMAND_TIMEOUT_S = 5.0

# mpv's --slang/--alang match the track's tag literally, and files tag languages as
# ISO 639-1 or 639-2. ponytail: only the languages the family uses are mapped; add a row
# for a new language, or swap in a real ISO table if the list grows.
LANG_ALIASES: dict[str, tuple[str, ...]] = {"he": ("heb", "iw"), "en": ("eng",)}


def expand_langs(langs: Sequence[str]) -> list[str]:
    return [alias for lang in langs for alias in (lang, *LANG_ALIASES.get(lang, ()))]


class MpvError(Refused):
    """mpv is down, or rejected a command."""


class Mpv:
    def __init__(self, config: PlayerConfig, ipc: Path, command: Sequence[str] = ("mpv",)) -> None:
        self.argv = [
            *command,
            "--idle=yes",
            f"--input-ipc-server={ipc}",
            "--no-terminal",
            f"--hwdec={config.hwdec}",
            f"--slang={','.join(expand_langs(config.subtitle_langs))}",
            f"--alang={','.join(expand_langs(config.audio_langs))}",
            *(["--fs"] if config.fullscreen else []),
        ]
        self.pid: int | None = None
        self._ipc = ipc
        self._ready = asyncio.Event()
        self._writer: asyncio.StreamWriter | None = None
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._ids = itertools.count()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _supervise(self) -> None:
        loop = asyncio.get_running_loop()
        delay = RESTART_MIN_S
        while True:
            started = loop.time()
            try:
                await self._run_once()
                log.warning("mpv exited")
            except (OSError, TimeoutError) as e:
                # A startup timeout has an empty message; say what it means. Seen twice at
                # boot on the Pi, where the third try worked (SPEC §2.1).
                log.error("mpv failed: %s", str(e) or f"no IPC socket within {STARTUP_TIMEOUT_S}s")
            if loop.time() - started > HEALTHY_RUN_S:
                delay = RESTART_MIN_S
            log.info("restarting mpv in %.1fs", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RESTART_MAX_S)

    async def _run_once(self) -> None:
        self._ipc.unlink(missing_ok=True)
        proc = await asyncio.create_subprocess_exec(*self.argv, stdin=asyncio.subprocess.DEVNULL)
        self.pid = proc.pid
        try:
            reader = None
            async with asyncio.timeout(STARTUP_TIMEOUT_S):
                while reader is None:
                    if proc.returncode is not None:
                        raise OSError(f"mpv exited during startup ({proc.returncode})")
                    try:
                        reader, self._writer = await asyncio.open_unix_connection(self._ipc)
                    except (FileNotFoundError, ConnectionRefusedError):
                        await asyncio.sleep(0.05)
            self._ready.set()
            async for line in reader:
                reply: object = json.loads(line)
                # Events (no request_id) are ignored: status reads properties instead.
                if isinstance(reply, dict) and (
                    f := self._pending.get(reply.get("request_id", -1))
                ):
                    f.set_result(reply)
            await proc.wait()
        finally:
            self._ready.clear()
            self._writer = None
            for f in self._pending.values():
                if not f.done():
                    f.set_exception(MpvError("the player restarted, try again"))
            self._pending.clear()
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def command(self, *args: object) -> object:
        """Run an mpv command and return its ``data``. Raises MpvError."""
        try:
            await asyncio.wait_for(self._ready.wait(), READY_WAIT_S)
        except TimeoutError:
            raise MpvError("the player is not running") from None
        assert self._writer is not None
        rid = next(self._ids)
        future = self._pending[rid] = asyncio.get_running_loop().create_future()
        self._writer.write(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
        try:
            reply = await asyncio.wait_for(future, COMMAND_TIMEOUT_S)
        except TimeoutError:
            raise MpvError("the player did not answer") from None
        finally:
            self._pending.pop(rid, None)
        if reply.get("error") != "success":
            raise MpvError(f"mpv: {reply.get('error')}")
        return reply.get("data")

    async def get(self, name: str) -> object:
        """A property's value, or None while it is unavailable (e.g. duration when idle)."""
        try:
            return await self.command("get_property", name)
        except MpvError as e:
            if "property unavailable" in str(e):
                return None
            raise
