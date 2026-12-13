import asyncio
import json
import logging
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pi_cinema.daemon.__main__ import main
from pi_cinema.daemon.server import AlreadyServing, Handler, RedactingFormatter, dispatch, serve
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


def test_a_second_server_refuses_a_live_socket(tmp_path: Path) -> None:
    sock = tmp_path / "c.sock"

    async def go() -> None:
        async with await serve(sock, HANDLERS):
            with pytest.raises(AlreadyServing):
                await serve(sock, HANDLERS)
            assert sock.exists()  # the live one is untouched

    asyncio.run(go())


def test_sigterm_takes_mpv_down(tmp_path: Path) -> None:
    """Found on the Pi (#11): a stopped cinemad used to leave its mpv playing."""
    bin_dir, conf = tmp_path / "bin", tmp_path / "conf"
    bin_dir.mkdir()
    conf.mkdir()
    fake = Path(__file__).parent / "fakes" / "fake_mpv.py"
    (bin_dir / "mpv").write_text(f'#!/bin/sh\nexec {sys.executable} {fake} "$@"\n')
    (bin_dir / "mpv").chmod(0o755)
    (conf / "config.toml").write_text("")
    (conf / "addons.toml").write_text("addons = []\n")
    (conf / "addons.toml").chmod(0o600)
    sock, mpv_sock = tmp_path / "c.sock", tmp_path / "mpv.sock"
    argv = ["--config-dir", str(conf), "--socket", str(sock), "--socket-group", ""]
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    daemon = subprocess.Popen(
        [sys.executable, "-m", "pi_cinema.daemon", *argv, "--mpv-socket", str(mpv_sock)],
        env=env,
    )
    try:
        deadline = time.monotonic() + 10
        while not (sock.exists() and mpv_sock.exists()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sock.exists() and mpv_sock.exists()
        mpv_pids = subprocess.run(
            ["pgrep", "-P", str(daemon.pid)], capture_output=True, text=True
        ).stdout.split()
        assert len(mpv_pids) == 1
        daemon.send_signal(signal.SIGTERM)
        assert daemon.wait(10) == 0
        time.sleep(0.2)
        assert subprocess.run(["kill", "-0", mpv_pids[0]], capture_output=True).returncode != 0
    finally:
        daemon.kill()
