"""Ranking, table-driven on label shapes real Stremio addons produce (SPEC §6.3)."""

from __future__ import annotations

import pytest

from pi_cinema.catalog.rank import rank

EN_HE = ("en", "he")


def s(name: str, title: str = "", **hints: object) -> dict[str, object]:
    stream: dict[str, object] = {"name": name, "title": title, "url": "https://x.example/v"}
    if hints:
        stream["behaviorHints"] = hints
    return stream


@pytest.mark.parametrize(
    ("stream", "quality", "size_gb"),
    [
        (
            s("[RD+] Example\n4k HDR", "Dune.Part.Two.2024.2160p.UHD.BluRay.x265\n💾 25.3 GB"),
            "2160p HEVC",
            25.3,
        ),
        (
            s("Example\n1080p", "Dune Part Two 2024 1080p WEB-DL DDP5.1 H.264\n💾 6,1 GB"),
            "1080p H.264",
            6.1,
        ),
        (s("Example 720p", "Movie.720p.HDTV.x264 950 MB"), "720p H.264", 0.9),
        (s("Example", "Film (2019) [1080p] [HEVC 10bit]"), "1080p HEVC", None),
        (
            s(
                "Example",
                "film.mkv",
                filename="Film.2019.480p.DVDRip.XviD.mkv",
                videoSize=734003200,
            ),
            "480p",
            0.7,
        ),
        (s("Example UHD", "Remux AVC 58.2 GiB"), "2160p H.264", 58.2),
        (s("Example", "Some Film"), "unknown", None),
        # "x2650" is not a codec tag, and "1080i" is not 1080p.
        (s("Example", "Mx2650 1080i"), "unknown", None),
    ],
)
def test_parse(stream: dict[str, object], quality: str, size_gb: float | None) -> None:
    (ranked,) = rank([("A", stream)], film=True, audio_langs=EN_HE, title="")
    assert (ranked.quality, ranked.size_gb) == (quality, size_gb)


def test_order() -> None:
    found = [
        ("First", s("4k", "2160p HEVC 20 GB")),
        ("First", s("720p", "720p x264 2 GB")),
        ("First", s("1080p", "1080p x264 4 GB")),
        ("Second", s("1080p", "1080p x265 4 GB")),
        ("Second", s("1080p", "1080p x265 40 GB")),
        ("Second", s("1080p", "1080p x265")),
        ("First", s("1080p cam", "1080p x265 0.6 GB")),
        ("Third", s("??", "no tags")),
        ("Second", s("480p", "480p")),
    ]
    names = [
        (r.addon, r.stream["name"]) for r in rank(found, film=True, audio_langs=EN_HE, title="")
    ]
    assert names == [
        ("Second", "1080p"),  # HEVC, size in range (beats First's in-range H.264 1080p)
        ("Second", "1080p"),  # HEVC, size unknown
        ("Second", "1080p"),  # HEVC, 40 GB: out of range, ties with the cam on position
        ("First", "1080p cam"),  # HEVC, 0.6 GB: out of range
        ("First", "1080p"),  # H.264
        ("First", "720p"),
        ("Second", "480p"),
        ("Third", "??"),  # unknown resolution
        ("First", "4k"),  # 2160p always last
    ]
    sizes = [r.size_gb for r in rank(found, film=True, audio_langs=EN_HE, title="")][:4]
    assert sizes == [4.0, None, 40.0, 0.6]


def test_episodes_ignore_film_size() -> None:
    found = [
        ("A", s("1080p", "S01E01 1080p x265 0.4 GB")),
        ("A", s("1080p", "S01E01 1080p x265 3 GB")),
    ]
    assert [r.size_gb for r in rank(found, film=False, audio_langs=EN_HE, title="")] == [0.4, 3.0]
    assert [r.size_gb for r in rank(found, film=True, audio_langs=EN_HE, title="")] == [3.0, 0.4]


def test_ties_keep_addon_order() -> None:
    found = [("A", s("1080p x265 2 GB")), ("B", s("1080p x265 3 GB")), ("A", s("1080p x265 4 GB"))]
    assert [r.size_gb for r in rank(found, film=True, audio_langs=EN_HE, title="")] == [
        2.0,
        3.0,
        4.0,
    ]


def test_foreign_only_dubs_go_last() -> None:
    found = [
        ("A", s("Example 1080p", "Show S01E01 1080p x265 · Hindi")),
        ("A", s("Example 1080p", "Show S01E01 1080p x265 · Hindi, English")),
        ("A", s("Example 720p", "Show S01E01 720p x264")),
        ("A", s("Example 480p", "Show S01E01 480p · Tamil Telugu")),
        ("A", s("Example 2160p", "Show S01E01 2160p · English")),
    ]
    ranked = rank(found, film=False, audio_langs=EN_HE, title="Show")
    assert [(r.stream["name"], sorted(r.langs)) for r in ranked] == [
        ("Example 1080p", ["en", "hi"]),  # dual audio is fine
        ("Example 720p", []),  # no language named: not penalised
        ("Example 2160p", ["en"]),
        ("Example 1080p", ["hi"]),  # Hindi only, after everything usable
        ("Example 480p", ["ta", "te"]),
    ]
    # With Hindi wanted, the Hindi-only release is ordinary again.
    hindi = rank(found, film=False, audio_langs=("hi",), title="Show")
    assert hindi[0].langs == {"hi"}


def test_title_words_are_not_languages() -> None:
    found = [("A", s("Example", "The French Dispatch 2021 1080p x265"))]
    (r,) = rank(found, film=True, audio_langs=EN_HE, title="The French Dispatch")
    assert r.langs == frozenset()
