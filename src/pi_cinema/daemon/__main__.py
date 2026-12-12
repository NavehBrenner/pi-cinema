"""``cinemad``: the long-lived service that owns playback (ADR 0001)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pi_cinema.catalog.catalog import Catalog
from pi_cinema.daemon.config import ConfigError, load_config
from pi_cinema.daemon.server import Handler, RedactingFormatter, serve
from pi_cinema.player.mpv import Mpv
from pi_cinema.player.player import Player
from pi_cinema.protocol import Response
from pi_cinema.state import ChoiceTable

log = logging.getLogger("cinemad")


async def _ping(_args: dict[str, object]) -> Response:
    return Response(True, "cinemad is running")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cinemad")
    parser.add_argument("--config-dir", type=Path, default=Path("/etc/pi-cinema"))
    parser.add_argument("--socket", type=Path, default=Path("/run/pi-cinema/control.sock"))
    # mpv's IPC socket is a full command interface (it can run programs), so it must not
    # sit in a directory shared with the control socket's group (SPEC §2).
    parser.add_argument("--mpv-socket", type=Path, help="default: next to --socket")
    parser.add_argument(
        "--socket-group", default="cinema", help="group owning the socket; '' to leave it"
    )
    args = parser.parse_args(argv)

    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

    try:
        config = load_config(args.config_dir)
    except ConfigError as e:
        log.error("refusing to start: %s", e)
        return 2
    mpv = Mpv(config.player, args.mpv_socket or args.socket.parent / "mpv.sock")
    choices = ChoiceTable()
    catalog = Catalog(config.catalog, choices, config.player.audio_langs)
    player = Player(mpv, choices, config.player.subtitle_langs, catalog.subtitles)
    handlers: dict[str, Handler] = {
        "ping": _ping,
        "search": catalog.search,
        "episodes": catalog.episodes,
        "streams": catalog.streams,
        "play": player.play,
        "status": player.status,
        "pause": player.pause,
        "resume": player.resume,
        "seek": player.seek,
        "subtitles": player.subtitles,
        "audio_track": player.audio_track,
        "volume": player.volume,
        "stop": player.stop,
    }
    with asyncio.Runner() as runner:
        runner.run(mpv.start())
        server = runner.run(serve(args.socket, handlers, group=args.socket_group or None))
        log.info("listening on %s", args.socket)
        runner.run(server.serve_forever())
    return 0


if __name__ == "__main__":
    sys.exit(main())
