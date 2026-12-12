import asyncio
import json
import logging
import stat
import sys
from pathlib import Path

import pytest

from pi_cinema.daemon.__main__ import main
from pi_cinema.daemon.server import Handler, RedactingFormatter, dispatch, serve
from pi_cinema.protocol import Response


async def echo(args: dict[str, object]) -> Response:
    return Response(True, "שלום", {"args": str(args)})


async def boom(args: dict[str, object]) -> Response:
    raise RuntimeError("https://addon.example/SECRET")


HANDLERS: dict[str, Handler] = {"echo": echo, "boom": boom}


def fmt(msg: str, *args: object, exc: bool = False) -> str:
    info = sys.exc_info() if exc else None
    record = logging.LogRecord("x", logging.ERROR, "", 0, msg, args, info)
    return RedactingFormatter().format(record)


def test_redacts_urls_to_host() -> None:
    url = "https://user:pw@addon.example:8443/KEY/stream/movie/tt1.json?x=1"
    assert fmt("GET %s failed", url) == "GET https://addon.example:8443/… failed"
    assert fmt("no url here") == "no url here"


def test_redacts_tracebacks() -> None:
    try:
        raise ValueError("http://h/SECRET")
    except ValueError:
        out = fmt("boom", exc=True)
    assert "SECRET" not in out and "http://h/…" in out


@pytest.mark.parametrize(
    ("line", "error"),
    [
        (b"garbage", "not JSON"),
        (b"\xff", "not JSON"),
        (b"[1]", "not a JSON object"),
        (b'{"op": 1}', "needs a string"),
        (b'{"op": "echo", "args": []}', "needs a string"),
        (b'{"op": "nope"}', "unknown op"),
        (b'{"op": "boom"}', "internal error"),
    ],
)
def test_errors_are_values(line: bytes, error: str) -> None:
    response = asyncio.run(dispatch(HANDLERS, line))
    assert not response.ok and error in response.message
    assert "SECRET" not in response.message


def test_socket_round_trip(tmp_path: Path) -> None:
    sock = tmp_path / "c.sock"
    sock.write_text("stale")

    async def go() -> list[object]:
        server = await serve(sock, HANDLERS)
        async with server:
            reader, writer = await asyncio.open_unix_connection(sock)
            out = []
            for line in [b'{"op": "echo", "args": {"n": 1}}\n', b"{oops\n"]:
                writer.write(line)
                out.append(json.loads(await reader.readline()))
            writer.close()
            return out

    assert asyncio.run(go()) == [
        {"ok": True, "message": "שלום", "data": {"args": "{'n': 1}"}},
        {"ok": False, "message": "bad request: not JSON", "data": {}},
    ]
    assert stat.S_IMODE(sock.stat().st_mode) == 0o660


def test_main_refuses_bad_config(tmp_path: Path) -> None:
    assert main(["--config-dir", str(tmp_path), "--socket", str(tmp_path / "s")]) == 2
