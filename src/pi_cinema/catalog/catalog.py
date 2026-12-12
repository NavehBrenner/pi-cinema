"""Catalog ops for the control socket (SPEC §5, §6): search, episodes, streams.

Everything returned is cut down to the fields listed in SPEC §5 and cleaned, because addon
text reaches the model. Stream URLs go into the choice table and never leave cinemad.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from urllib.parse import quote, urlencode

from pi_cinema.catalog.addons import Addon, AddonError, Fetcher, as_list
from pi_cinema.catalog.rank import rank
from pi_cinema.daemon.config import CatalogConfig
from pi_cinema.protocol import (
    JSON,
    MAX_LABEL_CHARS,
    MAX_TITLE_CHARS,
    Refused,
    Response,
    clean,
)
from pi_cinema.state import Choice, ChoiceTable

log = logging.getLogger(__name__)

MAX_SEARCH_RESULTS = 8
MAX_QUERY_CHARS = 100
MAX_EPISODES = 100
# `streams` waits up to stream_timeout_s (config) for all addons together. Subtitles get
# their own short bound, because `play` waits on them and the agent waits on `play`.
SUBTITLES_TIMEOUT_S = 10.0
# An addon's display name comes from its (normally cached) manifest; past this, use the host.
NAME_LOOKUP_S = 1.0
KINDS = ("movie", "series")
_TITLE_ID = re.compile(r"tt\d{1,10}")
_YEAR = re.compile(r"\d{4}")


def _text(args: Mapping[str, object], key: str, default: str | None = None) -> str:
    value = args.get(key, default)
    if not isinstance(value, str):
        raise Refused(f"'{key}' must be a string")
    return value


def _number(args: Mapping[str, object], key: str) -> int | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 9999:
        raise Refused(f"'{key}' must be a whole number from 0 to 9999")
    return value


def _title_id(args: Mapping[str, object]) -> str:
    title_id = _text(args, "title_id")
    if not _TITLE_ID.fullmatch(title_id):
        raise Refused("'title_id' must be an IMDb id like tt15239678, as search returns")
    return title_id


def _stream_url(stream: Mapping[str, object]) -> str | None:
    """Direct HTTP(S) only: torrent (infoHash), magnet, YouTube and external links drop out."""
    url = stream.get("url")
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return url
    return None


class Catalog:
    def __init__(
        self, config: CatalogConfig, choices: ChoiceTable, audio_langs: Sequence[str] = ()
    ) -> None:
        self._audio_langs = audio_langs
        self._timeout_s = config.stream_timeout_s
        # A request still running when `streams` stops waiting keeps going and is cached,
        # as long as the request bound is the longer one (#26).
        self._keeps_searching = config.request_timeout_s > config.stream_timeout_s
        fetcher = Fetcher(config.request_timeout_s)
        self._meta = Addon(config.search_addon, fetcher)
        self._addons = [Addon(url, fetcher) for url in config.addons]
        self._max_streams = config.max_streams
        self._choices = choices

    async def search(self, args: Mapping[str, object]) -> Response:
        query = " ".join(_text(args, "query").split())[:MAX_QUERY_CHARS]
        kind = _text(args, "kind", "movie")
        if not query or kind not in KINDS:
            raise Refused("'query' must be non-empty and 'kind' movie or series")
        try:
            manifest = await self._meta.manifest()
        except (AddonError, TimeoutError) as e:
            raise Refused(f"search is unavailable: {e}") from None
        catalog_id = next(
            (
                c.get("id")
                for c in as_list(manifest.get("catalogs"))
                if isinstance(c, dict)
                and c.get("type") == kind
                and any(
                    isinstance(e, dict) and e.get("name") == "search"
                    for e in as_list(c.get("extra"))
                )
            ),
            None,
        )
        if not isinstance(catalog_id, str):
            raise Refused(f"the search addon can't search {kind}")
        path = ["catalog", kind, quote(catalog_id, safe=""), f"search={quote(query, safe='')}"]
        try:
            metas = as_list((await self._meta.get(path)).get("metas"))
        except (AddonError, TimeoutError) as e:
            raise Refused(f"search failed: {e}") from None

        results: list[JSON] = []
        for meta in metas:
            if not isinstance(meta, dict):
                continue
            title_id = meta.get("id")
            if not isinstance(title_id, str) or not _TITLE_ID.fullmatch(title_id):
                continue
            year = _YEAR.search(str(meta.get("releaseInfo") or meta.get("year") or ""))
            results.append(
                {
                    "title_id": title_id,
                    "name": clean(meta.get("name", ""), MAX_TITLE_CHARS),
                    "year": int(year.group()) if year else None,
                    "kind": kind,
                }
            )
            if len(results) == MAX_SEARCH_RESULTS:
                break
        return Response(True, f"{len(results)} result(s) for '{query}'", {"results": results})

    async def episodes(self, args: Mapping[str, object]) -> Response:
        title_id, season = _title_id(args), _number(args, "season")
        if season is None:
            raise Refused("'season' is required")
        try:
            found_meta = await self._meta.resource("meta", "series", title_id)
        except (AddonError, TimeoutError) as e:
            raise Refused(f"no episode list: {e}") from None
        meta = found_meta.get("meta") if found_meta else None
        videos = meta.get("videos") if isinstance(meta, dict) else None
        found: dict[int, str] = {}
        for video in as_list(videos):
            if not isinstance(video, dict) or video.get("season") != season:
                continue
            episode = video.get("episode") or video.get("number")
            if isinstance(episode, int) and episode not in found:
                found[episode] = clean(
                    video.get("name") or video.get("title") or "", MAX_TITLE_CHARS
                )
        listed: list[JSON] = []
        for number in sorted(found)[:MAX_EPISODES]:
            listed.append({"episode": number, "name": found[number]})
        return Response(True, f"{len(listed)} episode(s) in season {season}", {"episodes": listed})

    async def streams(self, args: Mapping[str, object]) -> Response:
        title_id = _title_id(args)
        season, episode = _number(args, "season"), _number(args, "episode")
        if (season is None) != (episode is None):
            raise Refused("give both 'season' and 'episode', or neither for a film")
        kind = "movie" if season is None else "series"
        item_id = title_id if season is None else f"{title_id}:{season}:{episode}"

        tasks = [asyncio.create_task(a.resource("stream", kind, item_id)) for a in self._addons]
        meta_task = asyncio.create_task(self._meta.resource("meta", kind, title_id))
        await asyncio.wait([*tasks, meta_task], timeout=self._timeout_s)
        film_name = title_id
        if meta_task.done() and not meta_task.exception() and (found_meta := meta_task.result()):
            meta = found_meta.get("meta")
            if isinstance(meta, dict) and meta.get("name"):
                film_name = clean(meta.get("name"), MAX_TITLE_CHARS)
        else:
            meta_task.cancel()
        title = film_name if season is None else f"{film_name} S{season:02d}E{episode:02d}"
        # Addons start labels with the film's name (and year). The reply carries the title
        # already, so drop it and spend the label's 80 characters on the release details.
        leading_name = re.compile(rf"^{re.escape(film_name)}(\s*\(?\d{{4}}\)?)?\s*", re.I)

        found: list[tuple[str, Mapping[str, object]]] = []
        failed: list[JSON] = []
        searching: list[JSON] = []
        for addon, task in zip(self._addons, tasks, strict=True):
            pending = not task.done()
            if pending:
                task.cancel()  # the request itself carries on in the fetcher
                error: BaseException | None = TimeoutError("no answer in time")
            else:
                error = task.exception()
            try:
                name = clean(
                    (await asyncio.wait_for(addon.manifest(), NAME_LOOKUP_S)).get(
                        "name", addon.host
                    ),
                    MAX_LABEL_CHARS,
                )
            except (AddonError, TimeoutError):
                name = addon.host
            if pending and self._keeps_searching:
                log.info("streams from %s: still searching in the background", addon.host)
                searching.append(name)
                continue
            if error is not None:
                log.warning("streams from %s failed: %s", addon.host, error)
                failed.append(name)
                continue
            result = task.result() or {}
            for stream in as_list(result.get("streams")):
                if isinstance(stream, dict) and _stream_url(stream):
                    found.append((name, stream))

        streams: list[JSON] = []
        ranked = rank(found, film=season is None, audio_langs=self._audio_langs, title=film_name)
        for r in ranked[: self._max_streams]:
            text = clean(f"{r.stream.get('name', '')} {r.stream.get('title', '')}", 1000)
            label = leading_name.sub("", text)[:MAX_LABEL_CHARS]
            url = _stream_url(r.stream) or ""
            hints = r.stream.get("behaviorHints")
            extra = ""
            if isinstance(hints, dict):
                extra = urlencode(
                    {k: hints[k] for k in ("videoHash", "videoSize", "filename") if k in hints},
                    quote_via=quote,
                )
            choice_id = self._choices.add(
                Choice(url, title, label, r.addon, kind=kind, item_id=item_id, extra=extra)
            )
            streams.append(
                {
                    "choice_id": choice_id,
                    "label": label,
                    "quality": r.quality,
                    "size_gb": r.size_gb,
                    "addon": r.addon,
                }
            )

        message = f"{len(streams)} stream(s) for {title}"
        if not self._addons:
            message += "; no stream addons are configured"
        if failed:
            message += f"; no answer from {', '.join(str(f) for f in failed)}"
        if searching:
            message += (
                f"; {', '.join(str(s) for s in searching)} is still searching, "
                "ask again in a couple of minutes"
            )
        return Response(
            True,
            message,
            {"title": title, "streams": streams, "failed": failed, "searching": searching},
        )

    async def subtitles(self, choice: Choice) -> list[tuple[str, str]]:
        """``(lang, url)`` from every addon serving subtitles for this release, in addon
        order and then each addon's own order (best match first). Failures are skipped."""
        tasks = [
            asyncio.create_task(a.resource("subtitles", choice.kind, choice.item_id, choice.extra))
            for a in self._addons
        ]
        if not tasks:
            return []
        await asyncio.wait(tasks, timeout=SUBTITLES_TIMEOUT_S)
        found: list[tuple[str, str]] = []
        for addon, task in zip(self._addons, tasks, strict=True):
            if not task.done():
                task.cancel()
                log.warning("subtitles from %s: no answer in time", addon.host)
                continue
            if error := task.exception():
                log.warning("subtitles from %s failed: %s", addon.host, error)
                continue
            for sub in as_list((task.result() or {}).get("subtitles")):
                if not isinstance(sub, dict):
                    continue
                url, lang = sub.get("url"), sub.get("lang")
                if isinstance(url, str) and url.startswith(("https://", "http://")) and lang:
                    found.append((str(lang).lower(), url))
        return found
