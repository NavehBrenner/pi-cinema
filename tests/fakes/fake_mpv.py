"""A stand-in for ``mpv --idle --input-ipc-server=PATH``, run as a subprocess by the tests.

Speaks mpv's JSON IPC over the unix socket with an in-memory property model. It plays
nothing. It does follow ``--slang``/``--alang`` on load, the way mpv picks tracks, so
the language-preference wiring is tested end to end.
"""

from __future__ import annotations

import asyncio
import json
import sys

DURATION = 5400.0
EMBEDDED: list[dict[str, object]] = [
    {"id": 1, "type": "video"},
    {"id": 1, "type": "audio", "lang": "eng", "title": "English 5.1"},
    {"id": 2, "type": "audio", "lang": "heb"},
    {"id": 1, "type": "sub", "lang": "eng", "title": "English\x1b[31m"},
    {"id": 2, "type": "sub", "lang": "fre"},
]
IDLE: dict[str, object] = {
    "idle-active": True,
    "duration": None,
    "time-pos": None,
    "media-title": None,
    "sid": False,
    "aid": False,
    "vo-configured": False,
    "osd-dimensions": None,
}
# labwc gives the window mpv opens out of --idle this size, ignoring --fs (found on the Pi).
WINDOW = {"w": 1916, "h": 820}
SCREEN = {"w": 1920, "h": 1080}


class Fake:
    def __init__(self, argv: list[str]) -> None:
        opts = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
        self.ipc = opts["input-ipc-server"]
        self.prefs = {
            "sub": opts.get("slang", "").split(","),
            "audio": opts.get("alang", "").split(","),
        }
        self.props: dict[str, object] = {
            **IDLE,
            "pause": False,
            "volume": 100.0,
            "sub-delay": 0.0,
            "force-media-title": "",
            "fullscreen": "--fs" in argv,
            "fullscreen-sets": 0,  # fake-only: how often fullscreen was set (labwc fix)
            "ignore-fullscreen": 0,  # fake-only: labwc ignores this many fullscreen=true sets
            # fake-only: the window opens full screen, then labwc shrinks it this many seconds
            # later (the Pi on 2026-12-13); 0 opens it at WINDOW straight away
            "late-shrink": 0,
            "display-width": SCREEN["w"],
            "display-height": SCREEN["h"],
        }
        self.tracks: list[dict[str, object]] = []

    def resize(self, fullscreen: bool) -> None:
        if self.props["osd-dimensions"] is None:
            return  # no window yet
        ignore = int(str(self.props["ignore-fullscreen"]))
        if fullscreen and ignore:
            self.props["ignore-fullscreen"] = ignore - 1
            return
        self.props["osd-dimensions"] = dict(SCREEN if fullscreen else WINDOW)

    def shrink(self) -> None:
        if self.props["osd-dimensions"] is not None:
            self.props["osd-dimensions"] = dict(WINDOW)

    def track_list(self) -> list[dict[str, object]]:
        sel = {"sub": self.props["sid"], "audio": self.props["aid"]}
        return [{**t, "selected": sel.get(str(t["type"])) == t["id"]} for t in self.tracks]

    def pick(self, kind: str) -> object:
        for lang in self.prefs[kind]:
            for t in self.tracks:
                if t["type"] == kind and t.get("lang") == lang:
                    return t["id"]
        return False

    def run(self, cmd: list[object]) -> tuple[str, object]:
        name, args = cmd[0], cmd[1:]
        if name == "get_property":
            key = str(args[0])
            if key == "track-list":
                return "success", self.track_list()
            if key not in self.props:
                return "property not found", None
            value = self.props[key]
            return ("property unavailable", None) if value is None else ("success", value)
        if name == "set_property":
            key, value = str(args[0]), args[1]
            if key in ("sid", "aid") and value == "no":
                value = False
            if key == "fullscreen":
                self.props["fullscreen-sets"] = int(str(self.props["fullscreen-sets"])) + 1
                self.resize(value is True)
            self.props[key] = value
            return "success", None
        if name == "loadfile" and "unopenable" in str(args[0]):
            return "success", None  # mpv accepts the command, then fails to open: stays idle
        if name == "loadfile":
            self.tracks = [dict(t) for t in EMBEDDED]
            title = self.props["force-media-title"] or str(args[0]).rsplit("/", 1)[-1]
            self.props.update(
                {
                    "idle-active": False,
                    "duration": DURATION,
                    "time-pos": 0.0,
                    "media-title": title,
                    "vo-configured": True,
                    "osd-dimensions": dict(WINDOW),
                }
            )
            shrink = float(str(self.props["late-shrink"]))
            if shrink:
                self.props["osd-dimensions"] = dict(SCREEN)
                asyncio.get_running_loop().call_later(shrink, self.shrink)
            self.props.update(sid=self.pick("sub"), aid=self.pick("audio"))
            return "success", None
        if name == "seek" and args[1:] == ["absolute"]:
            self.props["time-pos"] = float(str(args[0]))
            return "success", None
        if name == "sub-add":
            new = 1 + max((int(str(t["id"])) for t in self.tracks if t["type"] == "sub"), default=0)
            track: dict[str, object] = {"id": new, "type": "sub", "external": True}
            if len(args) > 2:
                track["title"] = args[2]
            if len(args) > 3:
                track["lang"] = args[3]
            self.tracks.append(track)
            if len(args) > 1 and args[1] == "select":
                self.props["sid"] = new
            return "success", None
        if name == "stop":
            self.props.update(IDLE)
            self.tracks = []
            return "success", None
        return "invalid parameter", None

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async for line in reader:
            msg = json.loads(line)
            error, data = self.run(msg["command"])
            reply = {"error": error, "data": data, "request_id": msg["request_id"]}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()

    async def main(self) -> None:
        server = await asyncio.start_unix_server(self.client, self.ipc)
        async with server:
            await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(Fake(sys.argv[1:]).main())
