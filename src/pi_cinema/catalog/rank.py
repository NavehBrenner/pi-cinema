"""Stream ranking (SPEC §6.3): a pure function, and the part most likely to need tuning.

Order: a stream whose label names only languages outside ``audio_langs`` (a Hindi-only
dub) goes last. Then ≤1080p before 2160p (the projector is 1080p; 4K wastes bandwidth and
CPU), then HEVC over H.264 at the same resolution (the Pi 5 decodes HEVC in hardware),
then a reasonable size, then addon order in config, then the addon's own order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# A film outside this range is probably a cam rip (small) or a remux (huge).
MIN_FILM_GB = 1.0
MAX_FILM_GB = 15.0

# Best first. Unknown resolution sits between known HD and 4K: most unlabeled direct
# streams are 720p/1080p web releases.
_RESOLUTION_ORDER: tuple[int | None, ...] = (1080, 720, 480, None, 2160)
_RESOLUTION = re.compile(r"(?<![a-z0-9])(2160p|4k|uhd|1080p|720p|480p)(?![a-z0-9])", re.I)
_HEVC = re.compile(r"(?<![a-z0-9])(hevc|[xh]\.?265)(?![a-z0-9])", re.I)
_H264 = re.compile(r"(?<![a-z0-9])(avc|[xh]\.?264)(?![a-z0-9])", re.I)
_WORD = re.compile(r"[a-z]+")
# Audio-language names as addons write them in labels. ponytail: names only, no 3-letter
# tags (ENG/HIN) or flag emoji; add a row when a label in the wild slips through.
_LANGUAGES = {
    "english": "en", "hebrew": "he", "hindi": "hi", "tamil": "ta", "telugu": "te",
    "malayalam": "ml", "kannada": "kn", "bengali": "bn", "punjabi": "pa", "marathi": "mr",
    "urdu": "ur", "arabic": "ar", "turkish": "tr", "persian": "fa", "russian": "ru",
    "ukrainian": "uk", "polish": "pl", "french": "fr", "german": "de", "italian": "it",
    "spanish": "es", "latino": "es", "portuguese": "pt", "japanese": "ja", "korean": "ko",
    "chinese": "zh", "mandarin": "zh", "cantonese": "zh", "thai": "th", "indonesian": "id",
}  # fmt: skip
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(gb|gib|mb|mib)(?![a-z])", re.I)


@dataclass(frozen=True)
class Ranked:
    stream: Mapping[str, object]
    addon: str
    resolution: int | None
    codec: str | None
    size_gb: float | None
    langs: frozenset[str]

    @property
    def quality(self) -> str:
        parts = [f"{self.resolution}p" if self.resolution else "unknown"]
        if self.codec:
            parts.append(self.codec)
        return " ".join(parts)


def _describe(addon: str, stream: Mapping[str, object], title_words: set[str]) -> Ranked:
    hints = stream.get("behaviorHints")
    hints = hints if isinstance(hints, dict) else {}
    # `description` is read for parsing only; it is never returned (SPEC §3).
    text = " ".join(
        str(v)
        for v in (
            stream.get("name"),
            stream.get("title"),
            stream.get("description"),
            hints.get("filename"),
        )
        if isinstance(v, str)
    )

    resolution: int | None = None
    if found := _RESOLUTION.search(text):
        tag = found.group(1).lower()
        resolution = 2160 if tag in ("2160p", "4k", "uhd") else int(tag[:-1])
    codec = "HEVC" if _HEVC.search(text) else "H.264" if _H264.search(text) else None

    size_gb: float | None = None
    video_size = hints.get("videoSize")
    if isinstance(video_size, int) and not isinstance(video_size, bool) and video_size > 0:
        size_gb = video_size / 1e9
    elif found := _SIZE.search(text):
        value = float(found.group(1).replace(",", "."))
        size_gb = value / 1000 if found.group(2).lower().startswith("m") else value
    # Words of the film's own title don't count: "The French Dispatch" isn't a French dub.
    langs = frozenset(
        _LANGUAGES[w]
        for w in _WORD.findall(text.lower())
        if w in _LANGUAGES and w not in title_words
    )
    rounded = round(size_gb, 1) if size_gb else None
    return Ranked(stream, addon, resolution, codec, rounded, langs)


def rank(
    found: Sequence[tuple[str, Mapping[str, object]]],
    *,
    film: bool,
    audio_langs: Sequence[str],
    title: str,
) -> list[Ranked]:
    """``found`` is ``(addon name, stream)`` in config order; returns best first.

    ponytail: the 1–15 GB preference is for films only. Episodes skip the size criterion
    until there's real data to pick a range from.
    """

    wanted = set(audio_langs)
    title_words = set(_WORD.findall(title.lower()))

    def key(item: tuple[int, Ranked]) -> tuple[int, int, int, int, int]:
        position, r = item
        foreign = 1 if r.langs and not r.langs & wanted else 0
        codec = {"HEVC": 0, "H.264": 1}.get(r.codec or "", 2)
        if not film or r.size_gb is None:
            size = 1
        else:
            size = 0 if MIN_FILM_GB <= r.size_gb <= MAX_FILM_GB else 2
        return (foreign, _RESOLUTION_ORDER.index(r.resolution), codec, size, position)

    # Position in `found` is addon order in config, then the addon's own order.
    described = [
        (i, _describe(addon, stream, title_words)) for i, (addon, stream) in enumerate(found)
    ]
    return [r for _, r in sorted(described, key=key)]
