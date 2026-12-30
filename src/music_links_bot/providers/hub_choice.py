"""Compare public Odesli pages without relying on a particular storefront."""

import asyncio
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from music_links_bot.core.cache import TTLCache
from music_links_bot.core.single_flight import shared
from music_links_bot.core.url_utils import is_platform_destination_url
from music_links_bot.providers.deezer import DeezerLookupError, parse_deezer_release
from music_links_bot.providers.release_hubs import (
    canonical_release_hub_url,
    resolve_release_hub_url,
)
from music_links_bot.providers.search import SearchLookupError

PRIORITY = {"appleMusic", "spotify", "youtubeMusic", "yandexMusic"}
SERVICES = PRIORITY | {
    "tidal",
    "deezer",
    "soundcloud",
    "youtube",
    "amazonMusic",
    "pandora",
    "boomplay",
    "anghami",
}
EXTRA = {
    "music.amazon.com": "amazonMusic",
    "www.pandora.com": "pandora",
    "www.boomplay.com": "boomplay",
    "play.anghami.com": "anghami",
    "geo.music.apple.com": "appleMusic",
}


class Destinations(HTMLParser):
    def __init__(self):
        super().__init__()
        self.services = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        parsed = urlparse(href)
        if (
            parsed.scheme != "https"
            or not parsed.path.strip("/")
            or "search" in parsed.path.lower()
        ):
            return
        if parsed.hostname in EXTRA:
            self.services.add(EXTRA[parsed.hostname])
            return
        for key in sorted(SERVICES, key=lambda k: k != "youtubeMusic"):
            if is_platform_destination_url(key, href):
                self.services.add(key)
                break


def matches(track, item):
    return (
        track.kind == ("song" if item.kind == "track" else item.kind)
        and track.title.casefold() == item.title.casefold()
        and track.artist.casefold() == item.artist.casefold()
        and bool(track.release_year and str(track.release_year) == str(item.year))
        and (
            track.kind != "album"
            or not track.track_count
            or not item.track_count
            or track.track_count == item.track_count
        )
        and (
            not track.duration_ms
            or not item.duration_ms
            or abs(track.duration_ms - item.duration_ms) <= 3000
        )
        and is_platform_destination_url("appleMusic", item.url)
    )


class HubChoice:
    def __init__(self, http):
        self.http = http
        self.limit = asyncio.Semaphore(4)
        self.pause = TTLCache(ttl_seconds=30)
        self.pages = TTLCache(ttl_seconds=1800)
        self.pending = {}

    async def read(self, url):
        cached = self.pages.get(url)
        if cached is not None:
            return cached
        if self.pause.get(url):
            return None

        async def fetch():
            async with self.limit:
                async with self.http.stream(
                    "GET",
                    url,
                    follow_redirects=False,
                    timeout=1.0,
                    headers={"Accept": "text/html"},
                ) as response:
                    if response.status_code in {404, 410, 451}:
                        return (0, 0)
                    if response.status_code != 200:
                        return None
                    page = Destinations()
                    size = 0
                    async for chunk in response.aiter_text():
                        size += len(chunk)
                        if size > 512000:
                            return None
                        page.feed(chunk)
                    page.close()
                    if not page.services:
                        return None
                    score = (len(page.services & PRIORITY), len(page.services))
                    self.pages.set(url, score)
                    return score

        try:
            result = await asyncio.wait_for(
                shared(self.pending, url, lambda: asyncio.wait_for(fetch(), 1.15)), 0.65
            )
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, AssertionError):
            result = None
        if result is None:
            self.pause.set(url, True)
        return result

    async def choose(self, track, search):
        if track.kind not in {"song", "album"}:
            return
        domain = "album.link" if track.kind == "album" else "song.link"
        current = resolve_release_hub_url(
            track.page_url, track.links, release_kind=track.kind
        )
        scores = {}

        async def compare(url):
            if (
                not url
                or urlparse(url).scheme != "https"
                or urlparse(url).netloc != domain
                or url in scores
            ):
                return
            scores[url] = None
            score = await self.read(url)
            scores[url] = score
            if score and score[1]:
                best = max(scores, key=lambda u: scores[u] or (0, 0))
                track.page_url = best
                track.hub_unavailable = False

        async def apple():
            if (
                "appleMusic" in track.links
                or not track.release_year
                or not hasattr(search, "search_release_candidates")
            ):
                return
            try:
                items = await asyncio.wait_for(
                    search.search_release_candidates(f"{track.artist} {track.title}"),
                    0.65,
                )
            except (SearchLookupError, asyncio.TimeoutError, httpx.HTTPError):
                return
            urls = {
                item.url
                for item in items
                if matches(track, item)
                and (
                    "yandexMusic" not in track.links
                    or (
                        bool(track.track_count and item.track_count)
                        if track.kind == "album"
                        else bool(track.duration_ms and item.duration_ms)
                    )
                )
            }
            if len(urls) == 1:
                url = urls.pop()
                if "yandexMusic" in track.links and not current:
                    track.links["appleMusic"] = url
                await compare(canonical_release_hub_url(url, release_kind=track.kind))

        urls = dict.fromkeys(
            [
                current,
                *(
                    canonical_release_hub_url(v, release_kind=track.kind)
                    for v in track.links.values()
                ),
            ]
        )
        if not current:
            if "yandexMusic" in track.links and track.release_year:
                track.hub_unavailable = True
                await asyncio.gather(apple(), self._deezer(track, compare))
            return
        await compare(current)
        if scores.get(current) and scores[current][0] == len(PRIORITY):
            return
        if scores.get(current) == (0, 0):
            track.page_url = next(
                (
                    v
                    for k, v in track.links.items()
                    if is_platform_destination_url(k, v)
                ),
                track.page_url,
            )
            track.hub_unavailable = True
        await asyncio.gather(
            *(compare(u) for u in list(filter(None, urls))[:3] if u != current), apple()
        )

    async def _deezer(self, track, compare):
        kind = "album" if track.kind == "album" else "track"
        try:
            async with asyncio.timeout(0.9):
                response = await self.http.get(
                    f"https://api.deezer.com/search/{kind}",
                    params={"q": f"{track.artist} {track.title}", "limit": 5},
                )
                response.raise_for_status()
                rows = response.json().get("data", [])
                ids = {
                    row["id"]
                    for row in rows
                    if isinstance(row, dict)
                    and type(row.get("id")) is int
                    and str(row.get("title", "")).casefold() == track.title.casefold()
                    and isinstance(row.get("artist"), dict)
                    and str(row["artist"].get("name", "")).casefold()
                    == track.artist.casefold()
                }
                if len(ids) != 1:
                    return
                item_id = ids.pop()
                url = f"https://www.deezer.com/{kind}/{item_id}"
                response = await self.http.get(
                    f"https://api.deezer.com/{kind}/{item_id}"
                )
                response.raise_for_status()
                item = parse_deezer_release(url, response.json())
        except (
            TimeoutError,
            httpx.HTTPError,
            ValueError,
            TypeError,
            AttributeError,
            DeezerLookupError,
        ):
            return
        if (
            item.release_year != track.release_year
            or item.artist.casefold() != track.artist.casefold()
            or item.title.casefold() != track.title.casefold()
        ):
            return
        if track.kind == "album":
            if not track.track_count or track.track_count != item.track_count:
                return
        elif (
            not track.duration_ms
            or not item.duration_ms
            or abs(track.duration_ms - item.duration_ms) > 3000
        ):
            return
        track.links["deezer"] = url
        await compare(item.page_url)
