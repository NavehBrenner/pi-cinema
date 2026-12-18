"""``cinemad``: the long-lived service that owns playback (ADR 0001)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Coroutine, Mapping, Sequence
from pathlib import Path

from pi_cinema.catalog.catalog import Catalog
from pi_cinema.daemon.config import ConfigError, load_config
from pi_cinema.daemon.server import AlreadyServing, Handler, RedactingFormatter, serve
from pi_cinema.player.auto_off import AutoOff, Desktop
from pi_cinema.player.mpv import Mpv
from pi_cinema.player.player import Player
from pi_cinema.player.speaker import Speaker
from pi_cinema.player.speakers import Speakers
from pi_cinema.projector.epson import WebControl
from pi_cinema.projector.projector import Projector
from pi_cinema.protocol import Response
from pi_cinema.state import ChoiceTable

log = logging.getLogger("cinemad")


async def _ping(_args: dict[str, object]) -> Response:
    return Response(True, "cinemad is running")


async def _run(
    mpv: Mpv,
    socket: Path,
    handlers: Mapping[str, Handler],
    group: str | None,
    background: Sequence[Coroutine[object, object, None]] = (),
) -> None:
    """Serve until SIGTERM (systemd stop) or Ctrl-C, and take mpv down too.

    Without this a stopped cinemad left its mpv playing, unreachable (found on the Pi, #11).
    ``background`` runs alongside (the auto-off timer) and is cancelled on the way out.
    """
    task = asyncio.current_task()
    assert task is not None
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    await mpv.start()
    tasks = [asyncio.ensure_future(c) for c in background]
    try:
        server = await serve(socket, handlers, group=group)
        log.info("listening on %s", socket)
        await server.serve_forever()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await mpv.close()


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
    parser.add_argument(
        "--state-dir", type=Path, default=Path("/var/lib/pi-cinema"), help="the chosen speaker"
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
    speaker = Speaker(config.player.speaker, config.player.speaker_volume)
    speakers = Speakers(speaker, config.player.speaker, args.state_dir / "speaker")
    p = config.projector
    send = WebControl(p.host, p.password).send if p.backend == "epson" else None
    projector = Projector(send, p.pi_input)
    desktop = Desktop()
    auto_off = AutoOff(mpv, projector, p.auto_off_min, desktop) if projector.present else None
    player = Player(
        mpv, choices, config.player.subtitle_langs, catalog.subtitles, speaker, projector, auto_off
    )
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
        "fullscreen": player.fullscreen,
        "projector": player.projector,
        "stop": player.stop,
        "speakers": speakers.speakers,
        "speaker_use": speakers.speaker_use,
        "speaker_pair": speakers.speaker_pair,
        "speaker_forget": speakers.speaker_forget,
    }
    try:
        background = [desktop.run(), auto_off.run()] if auto_off else []
        asyncio.run(_run(mpv, args.socket, handlers, args.socket_group or None, background))
    except AlreadyServing as e:
        log.error("refusing to start: %s", e)
        return 2
    except (asyncio.CancelledError, KeyboardInterrupt):
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
