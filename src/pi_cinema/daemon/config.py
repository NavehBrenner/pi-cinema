"""cinemad configuration (SPEC §10).

Three files in one directory (``/etc/pi-cinema`` on the Pi):

- ``config.toml``: non-secret settings. Every key is optional and has the default below.
- ``addons.toml``: ``addons = ["https://…", …]``. Required. A credential (SPEC §6.4).
- ``projector.toml``: ``password = "…"``, the projector's Web Control password. Optional:
  only read when it exists and the backend is ``epson`` (#30).

The dataclass defaults are the only place these values are written down. Anything
missing, mistyped, unknown or out of range raises ConfigError, and cinemad refuses to start.
"""

from __future__ import annotations

import re
import stat
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeVar, cast

T = TypeVar("T")
_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
# A bare host name or IPv4 address, optionally with a port: never a URL or a path.
_HOST = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
# An ESC/VP21 source code: 30 is HDMI1, A0 is HDMI2 on the EB-FH52 (SPEC §7.1).
_SOURCE = re.compile(r"[0-9A-F]{2}")
# epson: Epson Web Control over the network (SPEC §7.1). The EB-FH52 has no CEC and no
# PJLink (found 2026-12-18, #7, #8), so those backends were dropped before being built.
Backend = Literal["epson", "null"]
BACKENDS: tuple[Backend, ...] = ("epson", "null")


class ConfigError(Exception):
    """The configuration is missing or invalid."""


@dataclass(frozen=True)
class PlayerConfig:
    subtitle_langs: tuple[str, ...] = ("he", "en")
    audio_langs: tuple[str, ...] = ("en", "he")
    hwdec: str = "auto"
    fullscreen: bool = True
    # An already-paired Bluetooth speaker (SPEC §2.1). "" = sound always on HDMI.
    speaker: str = ""
    speaker_volume: float = 0.55


@dataclass(frozen=True)
class ProjectorConfig:
    backend: Backend = "null"
    host: str = ""
    pi_input: str = "30"
    auto_off_min: int = 15
    paused_max_min: int = 120
    password: str = field(default="", repr=False)


def _positive(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and v > 0


@dataclass(frozen=True)
class CatalogConfig:
    search_addon: str = "https://v3-cinemeta.strem.io"
    stream_timeout_s: float = 8.0
    # Per HTTP request. Longer than stream_timeout_s lets a slow addon finish in the
    # background and be cached for the next `streams` (#26).
    request_timeout_s: float = 8.0
    max_streams: int = 6
    addons: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class Config:
    player: PlayerConfig = PlayerConfig()
    projector: ProjectorConfig = ProjectorConfig()
    catalog: CatalogConfig = CatalogConfig()


def _read(path: Path, *, secret: bool) -> dict[str, object]:
    try:
        mode = path.stat().st_mode
        doc: dict[str, object] = tomllib.loads(path.read_text())
    except FileNotFoundError as e:
        raise ConfigError(f"{path}: missing") from e
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    if secret and mode & stat.S_IRWXO:
        raise ConfigError(f"{path}: holds credentials, must not be accessible to others (0640)")
    return doc


class _Table:
    """Typed reads from one TOML table. Every key must be read; leftovers are typos."""

    def __init__(self, doc: dict[str, object], name: str, where: str) -> None:
        raw = doc.get(name, {}) if name else doc
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: [{name}] must be a table")
        self._raw = cast(dict[str, object], raw)
        self._where = f"{where} [{name}]" if name else where
        self._seen: set[str] = set()

    def get(self, key: str, default: T, check: Callable[[object], bool], kind: str) -> T:
        self._seen.add(key)
        if key not in self._raw:
            return default
        value = self._raw[key]
        if not check(value):
            raise ConfigError(f"{self._where}: '{key}' must be {kind}, got {value!r}")
        return cast(T, value)

    def text(self, key: str, default: str, *, choices: tuple[str, ...] = ()) -> str:
        value = self.get(key, default, lambda v: isinstance(v, str), "a string")
        if choices and value not in choices:
            raise ConfigError(f"{self._where}: '{key}' must be one of {', '.join(choices)}")
        return value

    def count(self, key: str, default: int) -> int:
        return self.get(key, default, lambda v: type(v) is int and v > 0, "a positive integer")

    def texts(self, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            self.get(
                key,
                list(default),
                lambda v: isinstance(v, list) and all(isinstance(s, str) and s for s in v),
                "a list of non-empty strings",
            )
        )

    def done(self) -> None:
        unknown = self._raw.keys() - self._seen
        if unknown:
            raise ConfigError(f"{self._where}: unknown key(s) {', '.join(sorted(unknown))}")


def _https(url: str, where: str) -> str:
    if not url.startswith("https://"):
        # Don't echo the URL: addon URLs embed keys.
        raise ConfigError(f"{where}: addon URLs must start with https://")
    return url.rstrip("/")


def load_config(directory: Path) -> Config:
    path = directory / "config.toml"
    doc = _read(path, secret=False)
    unknown = doc.keys() - {"player", "projector", "catalog"}
    if unknown:
        raise ConfigError(f"{path}: unknown section(s) {', '.join(sorted(unknown))}")

    p, d = _Table(doc, "player", str(path)), PlayerConfig()
    player = PlayerConfig(
        subtitle_langs=p.texts("subtitle_langs", d.subtitle_langs),
        audio_langs=p.texts("audio_langs", d.audio_langs),
        hwdec=p.text("hwdec", d.hwdec),
        fullscreen=p.get(
            "fullscreen", d.fullscreen, lambda v: isinstance(v, bool), "true or false"
        ),
        speaker=p.get(
            "speaker",
            d.speaker,
            lambda v: isinstance(v, str) and _MAC.fullmatch(v) is not None,
            "a Bluetooth address like 28:FA:19:A6:D1:09",
        ),
        speaker_volume=float(
            p.get(
                "speaker_volume",
                d.speaker_volume,
                lambda v: _positive(v) and float(str(v)) <= 1,
                "a number from 0 to 1",
            )
        ),
    )
    p.done()

    j, e = _Table(doc, "projector", str(path)), ProjectorConfig()
    backend = cast(Backend, j.text("backend", e.backend, choices=BACKENDS))
    host = j.get(
        "host",
        e.host,
        lambda v: isinstance(v, str) and bool(_HOST.fullmatch(v)),
        "a host name or IP",
    )
    pi_input = j.get(
        "pi_input",
        e.pi_input,
        lambda v: isinstance(v, str) and bool(_SOURCE.fullmatch(v)),
        "an ESC/VP21 source code like 30 or A0",
    )
    auto_off_min = j.count("auto_off_min", e.auto_off_min)
    paused_max_min = j.count("paused_max_min", e.paused_max_min)
    j.done()
    password = e.password
    if backend == "epson":
        if not host:
            raise ConfigError(f"{path} [projector]: backend epson needs 'host'")
        secret_path = directory / "projector.toml"
        if secret_path.exists():
            s = _Table(_read(secret_path, secret=True), "", str(secret_path))
            password = s.text("password", e.password)
            s.done()
    projector = ProjectorConfig(
        backend, host, pi_input, auto_off_min, paused_max_min, password=password
    )

    c, f = _Table(doc, "catalog", str(path)), CatalogConfig()
    search_addon = _https(c.text("search_addon", f.search_addon), f"{path} [catalog]")
    stream_timeout_s = float(
        c.get(
            "stream_timeout_s",
            f.stream_timeout_s,
            _positive,
            "a positive number",
        )
    )
    request_timeout_s = float(
        c.get(
            "request_timeout_s",
            f.request_timeout_s,
            _positive,
            "a positive number",
        )
    )
    max_streams = c.count("max_streams", f.max_streams)
    c.done()
    addons_path = directory / "addons.toml"
    a = _Table(_read(addons_path, secret=True), "", str(addons_path))
    addons = tuple(_https(u, str(addons_path)) for u in a.texts("addons", f.addons))
    a.done()
    catalog = CatalogConfig(
        search_addon, stream_timeout_s, request_timeout_s, max_streams, addons=addons
    )

    return Config(player, projector, catalog)
