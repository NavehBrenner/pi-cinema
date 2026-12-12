"""cinemad's control socket: one JSON request per line in, one JSON response per line out."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from pathlib import Path

from pi_cinema.protocol import Refused, Response

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, object]], Awaitable[Response]]

SOCKET_MODE = 0o660

# Scheme and host survive; userinfo, path, query and fragment don't. Addon URLs carry
# their keys in the path (SPEC §6.4).
_URL = re.compile(r"\b(https?://)(?:[^\s/@]*@)?([^\s/?#]+)[^\s\"'<>)]*")


class AlreadyServing(Exception):
    """Another cinemad is live on the control socket."""


class RedactingFormatter(logging.Formatter):
    """Applied to the whole formatted record, so tracebacks are redacted too."""

    def format(self, record: logging.LogRecord) -> str:
        return _URL.sub(r"\1\2/…", super().format(record))


async def dispatch(handlers: Mapping[str, Handler], line: bytes) -> Response:
    try:
        raw: object = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Response(False, "bad request: not JSON")
    if not isinstance(raw, dict):
        return Response(False, "bad request: not a JSON object")
    op, args = raw.get("op"), raw.get("args", {})
    if not isinstance(op, str) or not isinstance(args, dict):
        return Response(False, "bad request: needs a string 'op' and an object 'args'")
    handler = handlers.get(op)
    if handler is None:
        return Response(False, f"unknown op '{op[:40]}'")
    try:
        return await handler(args)
    except Refused as e:
        return Response(False, str(e))
    except Exception:
        log.exception("handler for %s failed", op)
        return Response(False, f"internal error in '{op}'")


async def serve(
    path: Path, handlers: Mapping[str, Handler], *, group: str | None = None
) -> asyncio.Server:
    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                response = await dispatch(handlers, line)
                writer.write(json.dumps(asdict(response), ensure_ascii=False).encode() + b"\n")
                await writer.drain()
        except (ValueError, ConnectionError) as e:  # ValueError: line over the reader limit
            log.warning("dropping client: %s", e)
        finally:
            writer.close()

    # A stale socket from a crashed run is replaced, but a live one is never taken over:
    # that left two cinemads running, with `stop` reaching the wrong one (#11).
    try:
        _, writer = await asyncio.open_unix_connection(path)
    except OSError:
        path.unlink(missing_ok=True)
    else:
        writer.close()
        raise AlreadyServing(f"another cinemad is serving {path}")
    server = await asyncio.start_unix_server(client, path)
    os.chmod(path, SOCKET_MODE)
    if group is not None:
        shutil.chown(path, group=group)
    return server
