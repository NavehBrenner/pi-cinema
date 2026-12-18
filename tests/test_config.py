from pathlib import Path

import pytest

from pi_cinema.daemon.config import (
    CatalogConfig,
    Config,
    ConfigError,
    PlayerConfig,
    ProjectorConfig,
    load_config,
)

FULL = """
[player]
subtitle_langs = ["he", "en"]
hwdec = "auto"
fullscreen = false
speaker = "28:FA:19:A6:D1:09"
speaker_volume = 0.4

[projector]
backend = "epson"
host = "192.0.2.50"
pi_input = "A0"
auto_off_min = 20

[catalog]
stream_timeout_s = 5
request_timeout_s = 240
max_streams = 4
"""


def write(d: Path, name: str, text: str, mode: int = 0o640) -> None:
    (d / name).write_text(text)
    (d / name).chmod(mode)


def setup(d: Path, config: str = "", addons: str = "addons = []") -> Path:
    write(d, "config.toml", config, 0o644)
    write(d, "addons.toml", addons)
    return d


def test_empty_config_is_all_defaults(tmp_path: Path) -> None:
    assert load_config(setup(tmp_path)) == Config()


def test_full_config(tmp_path: Path) -> None:
    setup(tmp_path, FULL, 'addons = ["https://addon.example/KEY/"]')
    write(tmp_path, "projector.toml", 'password = "pw"')
    c = load_config(tmp_path)
    assert c.player == PlayerConfig(
        fullscreen=False, speaker="28:FA:19:A6:D1:09", speaker_volume=0.4
    )
    assert c.projector == ProjectorConfig(
        backend="epson", host="192.0.2.50", pi_input="A0", auto_off_min=20, password="pw"
    )
    assert c.catalog == CatalogConfig(
        stream_timeout_s=5.0,
        request_timeout_s=240.0,
        max_streams=4,
        addons=("https://addon.example/KEY",),
    )
    assert "pw" not in repr(c) and "KEY" not in repr(c)


@pytest.mark.parametrize(
    ("config", "addons", "error"),
    [
        ("[player]\nfullscreen = 1", "addons = []", "true or false"),
        ("[player]\nsubtitle_lang = []", "addons = []", "unknown key"),
        ("[cinema]", "addons = []", "unknown section"),
        ("player = 3", "addons = []", "must be a table"),
        ('[projector]\nbackend = "hdmi"', "addons = []", "one of"),
        ("[projector]\nauto_off_min = 0", "addons = []", "positive integer"),
        ("[catalog]\nstream_timeout_s = true", "addons = []", "positive number"),
        ('[player]\nspeaker = "JBL"', "addons = []", "Bluetooth address"),
        ("[player]\nspeaker_volume = 2", "addons = []", "from 0 to 1"),
        ('[catalog]\nsearch_addon = "http://x"', "addons = []", "https://"),
        ('[projector]\nbackend = "epson"', "addons = []", "needs 'host'"),
        ('[projector]\nbackend = "pjlink"', "addons = []", "one of"),
        ('[projector]\nhost = "http://h/x"', "addons = []", "host name or IP"),
        ('[projector]\npi_input = "HDMI2"', "addons = []", "source code"),
        ("not toml [", "addons = []", "config.toml"),
        ("", 'addons = ["http://plain/SECRET"]', "https://"),
        ("", "addons = [1]", "non-empty strings"),
    ],
)
def test_invalid_config_refuses(tmp_path: Path, config: str, addons: str, error: str) -> None:
    setup(tmp_path, config, addons)
    with pytest.raises(ConfigError, match=error) as e:
        load_config(tmp_path)
    assert "SECRET" not in str(e.value)


def test_missing_files_refuse(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="config.toml: missing"):
        load_config(tmp_path)
    write(tmp_path, "config.toml", '[projector]\nbackend = "epson"\nhost = "h"')
    with pytest.raises(ConfigError, match="addons.toml: missing"):
        load_config(tmp_path)


def test_projector_password_file_is_optional(tmp_path: Path) -> None:
    # The EB-FH52 has no Web Control password yet (#30): no projector.toml is fine.
    setup(tmp_path, '[projector]\nbackend = "epson"\nhost = "10.0.0.9"')
    assert load_config(tmp_path).projector.password == ""
    write(tmp_path, "projector.toml", 'password = "pw"', 0o644)
    with pytest.raises(ConfigError, match="0640"):
        load_config(tmp_path)


def test_world_readable_secret_refuses(tmp_path: Path) -> None:
    setup(tmp_path)
    (tmp_path / "addons.toml").chmod(0o644)
    with pytest.raises(ConfigError, match="0640"):
        load_config(tmp_path)
