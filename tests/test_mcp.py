"""cinema-mcp against the real cinemad socket server with stub handlers (spec §9)."""

import asyncio
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from mcp import Client
from mcp.types import TextContent

from pi_cinema.daemon.server import Handler, serve
from pi_cinema.mcp import __main__ as cinema_mcp
from pi_cinema.protocol import BAD_REPLY, NOT_RUNNING, TIMED_OUT, Response

Sent = list[tuple[str, dict[str, object]]]
# Tool name = cinemad op name, for every tool. True = read-only.
TOOLS = {
    "search": True,
    "episodes": True,
    "streams": True,
    "play": False,
    "status": True,
    "pause": False,
    "resume": False,
    "seek": False,
    "subtitles": False,
    "audio_track": False,
    "volume": False,
    "fullscreen": False,
    "projector": False,
    "stop": False,
    "speakers": True,
    "speaker_use": False,
    "speaker_pair": False,
    "speaker_forget": False,
}
TOOL_NAMES = tuple(TOOLS)


def stubs(sent: Sent, response: Response) -> dict[str, Handler]:
    def handler(op: str) -> Handler:
        async def h(args: dict[str, object]) -> Response:
            sent.append((op, args))
            return response

        return h

    return {op: handler(op) for op in TOOL_NAMES}


async def call_tool(
    sock: Path, handlers: Mapping[str, Handler] | None, tool: str, args: dict[str, object]
) -> tuple[bool, str]:
    server = await serve(sock, handlers) if handlers is not None else None
    try:
        async with Client(cinema_mcp.server) as client:
            result = await client.call_tool(tool, args)
    finally:
        if server is not None:
            server.close()
    return result.is_error, "".join(c.text for c in result.content if isinstance(c, TextContent))


@pytest.fixture
def sock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Runs the real main() (args, tool registration) with the stdio loop stubbed out."""
    path = tmp_path / "c.sock"
    monkeypatch.setattr(sys, "argv", ["cinema-mcp", "--socket", str(path)])
    monkeypatch.setattr(cinema_mcp.server, "run", lambda transport: None)
    cinema_mcp.main()
    assert path == cinema_mcp.SOCKET
    return path


def run(sock: Path, tool: str, args: dict[str, object], response: Response) -> tuple[Sent, str]:
    sent: Sent = []
    is_error, text = asyncio.run(call_tool(sock, stubs(sent, response), tool, args))
    assert not is_error, text
    return sent, text


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("search", {"query": "dune"}, {"query": "dune", "kind": "movie"}),
        ("streams", {"title_id": "tt1"}, {"title_id": "tt1"}),
        (
            "streams",
            {"title_id": "tt1", "season": 1, "episode": 2},
            {"title_id": "tt1", "season": 1, "episode": 2},
        ),
        ("play", {"choice_id": "c3"}, {"choice_id": "c3", "resume": True}),
        ("seek", {"seconds": -30}, {"seconds": -30, "mode": "relative"}),
        ("seek", {"seconds": 0, "mode": "absolute"}, {"seconds": 0, "mode": "absolute"}),
        ("subtitles", {"action": "list"}, {"action": "list"}),
        ("subtitles", {"action": "set", "lang": "he"}, {"action": "set", "lang": "he"}),
        ("subtitles", {"action": "delay", "delay_ms": -500}, {"action": "delay", "delay_ms": -500}),
        ("stop", {}, {}),
        ("episodes", {"title_id": "tt2", "season": 2}, {"title_id": "tt2", "season": 2}),
        ("status", {}, {}),
        ("pause", {}, {}),
        ("resume", {}, {}),
        ("volume", {"level": 0}, {"level": 0}),
        ("volume", {"level": 100}, {"level": 100}),
        ("audio_track", {"action": "list"}, {"action": "list"}),
        ("audio_track", {"action": "set", "lang": "en"}, {"action": "set", "lang": "en"}),
        ("audio_track", {"action": "set", "track_id": 2}, {"action": "set", "track_id": 2}),
        ("fullscreen", {}, {}),
        ("projector", {"action": "on"}, {"action": "on"}),
        ("projector", {"action": "status"}, {"action": "status"}),
        ("speakers", {}, {"action": "list"}),
        ("speakers", {"action": "scan"}, {"action": "scan"}),
        ("speaker_use", {"speaker_id": "s1"}, {"speaker_id": "s1"}),
        ("speaker_pair", {"speaker_id": "s2"}, {"speaker_id": "s2"}),
        ("speaker_forget", {"speaker_id": "s3"}, {"speaker_id": "s3"}),
    ],
)
def test_sends_op_and_args_with_defaults(
    sock: Path, tool: str, args: dict[str, object], expected: dict[str, object]
) -> None:
    sent, _ = run(sock, tool, args, Response(True, "fine"))
    assert sent == [(tool, expected)]


def test_result_is_data_flattened(sock: Path) -> None:
    response = Response(True, "at 4170s", {"position_s": 4170})
    _, text = run(sock, "seek", {"seconds": 10}, response)
    assert '"position_s": 4170' in text and '"ok": true' in text and "at 4170s" in text
    assert '"data"' not in text


def test_refusal_passes_through_as_a_value(sock: Path) -> None:
    _, text = run(sock, "seek", {"seconds": 10}, Response(False, "nothing is playing"))
    assert '"ok": false' in text and "nothing is playing" in text


async def hang(args: dict[str, object]) -> Response:
    await asyncio.Event().wait()
    raise AssertionError


async def garbage_server(path: Path) -> asyncio.Server:
    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(b"[1, 2]\n")
        await writer.drain()
        writer.close()

    return await asyncio.start_unix_server(client, path)


def test_socket_missing(sock: Path) -> None:
    is_error, text = asyncio.run(call_tool(sock, None, "seek", {"seconds": 1}))
    assert not is_error and NOT_RUNNING in text
    assert str(sock) not in text and "Errno" not in text


def test_no_answer_in_time(sock: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cinema_mcp, "CALL_TIMEOUT_S", 0.2)
    _, text = asyncio.run(call_tool(sock, {"seek": hang}, "seek", {"seconds": 1}))
    assert TIMED_OUT in text and str(sock) not in text


def test_bad_reply(sock: Path) -> None:
    async def go() -> tuple[bool, str]:
        server = await garbage_server(sock)
        try:
            return await call_tool(sock, None, "seek", {"seconds": 1})
        finally:
            server.close()

    _, text = asyncio.run(go())
    assert BAD_REPLY in text and str(sock) not in text


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("streams", {"title_id": "../x"}),
        ("streams", {"title_id": "tt1", "season": 10_000}),
        ("seek", {"seconds": 99_999}),
        ("seek", {"seconds": 1, "mode": "sideways"}),
        ("subtitles", {"action": "delay", "delay_ms": 20_000}),
        ("subtitles", {"action": "set", "lang": "he; rm"}),
        ("play", {"choice_id": "http://evil.example/x"}),
        ("search", {"query": ""}),
        ("projector", {"action": "reboot"}),
        ("projector", {}),
        ("search", {"query": "x" * 101}),
        ("search", {"query": "dune", "kind": "anime"}),
        ("episodes", {"title_id": "tt1"}),
        ("episodes", {"title_id": "x", "season": 1}),
        ("volume", {"level": 101}),
        ("volume", {"level": -1}),
        ("volume", {}),
        ("audio_track", {"action": "delay"}),
        ("audio_track", {"action": "set", "lang": "en; rm"}),
        ("audio_track", {"action": "set", "track_id": -1}),
        ("speakers", {"action": "pair"}),
        ("speaker_pair", {"speaker_id": "28:FA:19:A6:D1:09"}),
        ("speaker_use", {"speaker_id": "c1"}),
        ("speaker_forget", {}),
    ],
)
def test_bad_args_are_rejected_before_sending(
    sock: Path, tool: str, args: dict[str, object]
) -> None:
    sent: Sent = []
    is_error, _ = asyncio.run(call_tool(sock, stubs(sent, Response(True, "")), tool, args))
    assert is_error and sent == []


def test_lists_exactly_the_tools(sock: Path) -> None:
    async def go() -> dict[str, bool | None]:
        async with Client(cinema_mcp.server) as client:
            tools = (await client.list_tools()).tools
        assert all(t.description and "\n" not in t.description for t in tools)
        return {t.name: t.annotations.read_only_hint if t.annotations else None for t in tools}

    assert asyncio.run(go()) == TOOLS
