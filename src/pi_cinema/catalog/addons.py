"""Stremio addon client: plain HTTPS + JSON (SPEC §6.1).

https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/protocol.md
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from urllib.parse import urlsplit

CACHE_TTL_S = 10 * 60
# Addon JSON is third-party input: a response bigger than this is refused, not parsed.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class AddonError(Exception):
    """The addon didn't answer usefully. The message never contains the URL's path."""


def _fetch(url: str, timeout_s: float) -> object:
    host = urlsplit(url).netloc.rsplit("@", 1)[-1]
    request = urllib.request.Request(url, headers={"User-Agent": "pi-cinema"})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise AddonError(f"{host} answered {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise AddonError(f"{host} unreachable: {type(reason).__name__}") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise AddonError(f"{host} sent more than {MAX_RESPONSE_BYTES} bytes")
    try:
        data: object = json.loads(body)
    except ValueError:
        raise AddonError(f"{host} sent something that isn't JSON") from None
    return data


class Fetcher:
    """GET JSON with a per-request timeout and a 10-minute in-memory cache (SPEC §6.2).

    A request outlives a caller that stops waiting: `streams` gives up on a slow addon, the
    request finishes in the background, and the next `streams` is answered from the cache
    (#26). One request per URL is in flight at a time; later callers join it.
    """

    def __init__(self, timeout_s: float) -> None:
        self._timeout_s = timeout_s
        self._cache: dict[str, tuple[float, object]] = {}
        self._inflight: dict[str, asyncio.Task[object]] = {}

    async def get(self, url: str) -> object:
        hit = self._cache.get(url)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        task = self._inflight.get(url)
        if task is None:
            task = self._inflight[url] = asyncio.create_task(self._load(url))
            task.add_done_callback(lambda t: self._inflight.pop(url, None))
            # Retrieve the exception, so an abandoned failure isn't logged as never retrieved.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    async def _load(self, url: str) -> object:
        # ponytail: urllib in a worker thread, so no HTTP dependency. A thread can't be
        # cancelled; the socket timeout bounds how long an abandoned one lingers.
        data = await asyncio.wait_for(
            asyncio.to_thread(_fetch, url, self._timeout_s), self._timeout_s
        )
        now = time.monotonic()
        self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
        self._cache[url] = (now + CACHE_TTL_S, data)
        return data


def as_list(value: object) -> list[object]:
    """Addon JSON is untrusted: anything that should be a list but isn't counts as empty."""
    return value if isinstance(value, list) else []


def _strs(value: object) -> list[str] | None:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return None


class Addon:
    """One configured addon. Its manifest is fetched on first use and cached like any GET."""

    def __init__(self, url: str, fetcher: Fetcher) -> None:
        # Owners paste the manifest URL; every route hangs off its directory.
        self.base = url.removesuffix("/manifest.json").rstrip("/")
        self.host = urlsplit(self.base).netloc.rsplit("@", 1)[-1]
        self._fetcher = fetcher

    async def manifest(self) -> dict[str, object]:
        data = await self._fetcher.get(f"{self.base}/manifest.json")
        if not isinstance(data, dict):
            raise AddonError(f"{self.host}: manifest is not an object")
        return data

    async def resource(
        self, resource: str, kind: str, item_id: str, extra: str = ""
    ) -> dict[str, object] | None:
        """GET ``{base}/{resource}/{kind}/{item_id}[/{extra}].json``, or None if the
        manifest's ``resources``/``types``/``idPrefixes`` don't cover it (SPEC §6.1)."""
        manifest = await self.manifest()
        types, prefixes = _strs(manifest.get("types")) or [], _strs(manifest.get("idPrefixes"))
        for entry in as_list(manifest.get("resources")):
            if entry == resource:
                break
            if isinstance(entry, dict) and entry.get("name") == resource:
                types = _strs(entry.get("types")) or types
                prefixes = _strs(entry.get("idPrefixes")) or prefixes
                break
        else:
            return None
        if kind not in types or (prefixes is not None and not item_id.startswith(tuple(prefixes))):
            return None
        return await self.get([resource, kind, item_id, *([extra] if extra else [])])

    async def get(self, path: Sequence[str]) -> dict[str, object]:
        """GET ``{base}/{path…}.json``. Callers validate every segment first."""
        data = await self._fetcher.get(f"{self.base}/{'/'.join(path)}.json")
        if not isinstance(data, dict):
            raise AddonError(f"{self.host}: response is not an object")
        return data
