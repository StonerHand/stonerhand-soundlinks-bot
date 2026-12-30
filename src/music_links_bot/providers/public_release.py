"""Exact public metadata for providers without an anonymous resolver API."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from music_links_bot.core.cache import TTLCache
from music_links_bot.core.constants import HTTP_HEADERS
from music_links_bot.core.metadata_cleaning import positive_track_count
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.release_metadata import duration_ms
from music_links_bot.core.url_utils import (
    cache_key_for_url,
    is_direct_platform_url,
    normalize_host,
)


class PublicReleaseError(RuntimeError):
    """The public page does not identify the requested release."""


class PublicReleaseRegionUnavailable(PublicReleaseError):
    """The provider explicitly denies catalog access in this region."""


def release_identity(url: str) -> tuple[str, str, str] | None:
    if not is_direct_platform_url(url):
        return None
    parsed = urlparse(url)
    host = normalize_host(parsed.hostname)
    path = parsed.path.rstrip("/")
    if parsed.netloc == "podcasts.apple.com":
        show = re.fullmatch(r"/(?:[a-z]{2}/)?podcast/(?:[^/]+/)?id([0-9]+)", path)
        episodes = parse_qs(parsed.query, keep_blank_values=True).get("i", [])
        if not show or (
            episodes and (len(episodes) != 1 or not episodes[0].isdecimal())
        ):
            return None
        if episodes:
            return ("applePodcasts", "episode", show[1] + ":" + episodes[0])
        return ("applePodcasts", "show", show[1])
    if host in {"tidal.com", "listen.tidal.com"}:
        match = re.fullmatch(
            r"/(?:browse/)?(track|album)/(?:[A-Za-z0-9_-]+/)?(\d+)", path
        )
        return ("tidal", match[1], match[2]) if match else None
    if host in {"music.yandex.ru", "music.yandex.com"}:
        match = re.fullmatch(r"/(?:album/\d+/)?(track|album)/(\d+)", path)
        return ("yandexMusic", match[1], match[2]) if match else None
    if host.endswith(".bandcamp.com"):
        match = re.fullmatch(r"/(track|album)/([A-Za-z0-9_-]+)", path)
        return ("bandcamp", match[1], host + "/" + match[2]) if match else None
    return None


class _MetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.visible: list[str] = []
        self.structured: list[dict] = []
        self._json_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "meta":
            key = attributes.get("property") or attributes.get("name")
            if key and attributes.get("content"):
                self.meta.setdefault(key, attributes["content"] or "")
        if tag == "script" and attributes.get("type") == "application/ld+json":
            self._json_parts = []

    def handle_data(self, data: str) -> None:
        if self._json_parts is not None:
            self._json_parts.append(data)
        else:
            self.visible.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "script" or self._json_parts is None:
            return
        try:
            value = json.loads("".join(self._json_parts))
        except ValueError:
            value = None
        self._json_parts = None
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, dict):
                self.structured.append(item)
                graph = item.get("@graph")
                if isinstance(graph, list):
                    self.structured.extend(x for x in graph if isinstance(x, dict))


class PublicReleaseClient:
    def __init__(self, *, timeout: float = 6.0) -> None:
        self._client = httpx.AsyncClient(
            headers=HTTP_HEADERS,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout, connect=3.0),
        )
        self._backup: TTLCache[TrackMatch] = TTLCache(ttl_seconds=7 * 86400)
        self._cache: TTLCache[TrackMatch] = TTLCache(ttl_seconds=6 * 3600)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def lookup_release(self, source_url: str) -> TrackMatch:
        expected = release_identity(source_url)
        if not expected or urlparse(source_url).scheme != "https":
            raise PublicReleaseError("Unsupported public release URL")
        key = cache_key_for_url(source_url)
        if cached := self._cache.get(key):
            return cached
        if expected[0] == "yandexMusic":
            _, kind, item_id = expected
            try:
                response = await self._client.get(
                    f"https://api.music.yandex.net/{kind}s/{item_id}", timeout=2.0
                )
                response.raise_for_status()
                match = parse_yandex_catalog(key, kind, item_id, response.json())
            except (httpx.HTTPError, ValueError, PublicReleaseError):
                pass  # The public HTML page is an independent fallback.
            else:
                self._cache.set(key, match)
                return match
        try:
            url = source_url
            for _ in range(4):
                if release_identity(url) != expected or urlparse(url).scheme != "https":
                    raise PublicReleaseError("Redirect changed the requested release")
                response = await self._client.get(url)
                if not response.is_redirect:
                    response.raise_for_status()
                    break
                url = urljoin(url, response.headers.get("location", ""))
            else:
                raise PublicReleaseError("Too many public release redirects")
            match = parse_public_release(url, response.text)
            if (
                expected[:2] == ("applePodcasts", "show")
                and match.artist == "Apple Podcasts"
            ):
                await self._podcast_author(match, expected[2], url)
        except httpx.HTTPError as exc:
            if expected[0] == "bandcamp":
                status = (
                    exc.response.status_code
                    if isinstance(exc, httpx.HTTPStatusError)
                    else 0
                )
                if status in {404, 410}:
                    self._backup.discard(key)
                if (
                    isinstance(exc, httpx.TransportError)
                    or status in {408, 429}
                    or status >= 500
                ):
                    if previous := self._backup.get(key):
                        return previous
            raise PublicReleaseError("Public release metadata is unavailable") from exc
        if expected[0] == "bandcamp":
            self._backup.set(key, match)
        self._cache.set(key, match)
        return match

    async def _podcast_author(self, match: TrackMatch, show_id: str, url: str) -> None:
        country = urlparse(url).path.split("/")[1]
        try:
            response = await self._client.get(
                "https://itunes.apple.com/lookup",
                params={
                    "id": show_id,
                    "country": country if len(country) == 2 else "us",
                },
                timeout=1.5,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return
        rows = payload.get("results") if isinstance(payload, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and str(row.get("collectionId")) == show_id:
                    author = row.get("artistName")
                    if isinstance(author, str) and author.strip():
                        match.artist = author.strip()
                        return


def parse_public_release(source_url: str, html: str) -> TrackMatch:
    identity = release_identity(source_url)
    if not identity:
        raise PublicReleaseError("Unsupported release")
    platform, kind, _ = identity
    parser = _MetadataParser()
    parser.feed(html)
    canonical = parser.meta.get("og:url", "")
    if (
        platform == "yandexMusic"
        and not canonical
        and any(
            notice in " ".join(" ".join(parser.visible).split())
            for notice in (
                "Яндекс Музыка недоступна в вашем регионе",
                "Yandex Music is not available in your region",
            )
        )
    ):
        raise PublicReleaseRegionUnavailable(
            "Yandex Music is unavailable in the server region"
        )
    if release_identity(urljoin(source_url, canonical)) != identity or not canonical:
        raise PublicReleaseError("Page does not identify this release")
    expected_type = {
        "album": "MusicAlbum",
        "show": "CreativeWorkSeries",
        "episode": "PodcastEpisode",
    }.get(kind, "MusicRecording")
    schema = next(
        (
            x
            for x in parser.structured
            if x.get("@type") == expected_type
            and release_identity(
                urljoin(source_url, str(x.get("url") or x.get("@id") or ""))
            )
            == identity
        ),
        {},
    )
    title = schema.get("name") or parser.meta.get("og:title", "")
    by_artist = schema.get("byArtist") or {}
    artists = by_artist if isinstance(by_artist, list) else [by_artist]
    artist = ", ".join(
        dict.fromkeys(
            entry["name"].strip()
            for entry in artists
            if isinstance(entry, dict)
            and isinstance(entry.get("name"), str)
            and entry["name"].strip()
        )
    )
    if platform == "applePodcasts":
        if not schema:
            raise PublicReleaseError("Missing podcast metadata")
        series = schema.get("partOfSeries")
        author = schema.get("productionCompany") or schema.get("author")
        if isinstance(author, dict):
            author = author.get("name")
        artist = author or (series.get("name") if isinstance(series, dict) else None)
        artist = artist or "Apple Podcasts"
        year = str(schema.get("datePublished") or "")[:4]
    elif platform == "yandexMusic":
        description = parser.meta.get("og:description", "").split(" • ")
        expected_labels = {"Альбом", "Album"} if kind == "album" else {"Трек", "Track"}
        if len(description) < 2 or description[1] not in expected_labels:
            raise PublicReleaseError("Yandex page lacks release metadata")
        artist = description[0]
        year = description[2] if len(description) > 2 else ""
    else:
        if platform == "bandcamp" and not parser.structured and ", by " in title:
            title, _, artist = title.rpartition(", by ")
        elif not schema:
            raise PublicReleaseError("Missing exact structured release metadata")
        year = str(
            schema.get("datePublished") or parser.meta.get("music:release_date", "")
        )[:4]
    if (
        not isinstance(title, str)
        or not title.strip()
        or not isinstance(artist, str)
        or not artist.strip()
    ):
        raise PublicReleaseError("Incomplete release title or artist")
    album = schema.get("inAlbum") or {}
    cover = parser.meta.get("og:image")
    if (
        not cover
        or not is_direct_platform_url(cover)
        or not cover.startswith("https://")
    ):
        cover = None
    duration = re.fullmatch(
        r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?",
        str(schema.get("duration", "")),
    )
    milliseconds = (
        int(
            sum(
                float(v or 0) * unit
                for v, unit in zip(duration.groups(), (3600, 60, 1), strict=True)
            )
            * 1000
        )
        if duration
        else None
    )
    return TrackMatch(
        title=title.strip(),
        artist=artist.strip(),
        links={platform: cache_key_for_url(source_url)},
        kind="podcast"
        if platform == "applePodcasts"
        else "album"
        if kind == "album"
        else "song",
        release_format=kind if platform == "applePodcasts" else None,
        hub_unavailable=kind == "episode",
        thumbnail_url=cover,
        release_year=year if len(year) == 4 and year.isdigit() else None,
        album_title=album.get("name")
        if isinstance(album, dict) and isinstance(album.get("name"), str)
        else None,
        duration_ms=duration_ms(milliseconds),
    )


def parse_yandex_catalog(
    url: str, kind: str, item_id: str, payload: object
) -> TrackMatch:
    row = payload.get("result") if isinstance(payload, dict) else None
    if kind == "track":
        row = row[0] if isinstance(row, list) and len(row) == 1 else None
    if not isinstance(row, dict) or str(row.get("id")) != item_id:
        raise PublicReleaseError("Unexpected Yandex release")
    artists = row.get("artists")
    title = row.get("title")
    if (
        not isinstance(title, str)
        or not title.strip()
        or not isinstance(artists, list)
        or not artists
    ):
        raise PublicReleaseError("Missing Yandex title or artist")
    names = []
    for artist in artists:
        name = artist.get("name") if isinstance(artist, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise PublicReleaseError("Invalid Yandex artist")
        names.append(name.strip())
    albums = row.get("albums")
    albums = (
        [a for a in albums if isinstance(a, dict)] if isinstance(albums, list) else []
    )
    parent = re.search(r"/album/(\d+)/track/", urlparse(url).path)
    if parent:
        albums = [a for a in albums if str(a.get("id")) == parent[1]]
        if not albums:
            raise PublicReleaseError("Mismatched Yandex album")
    album = albums[0] if albums else {}
    year = str(row.get("year") or album.get("year"))
    cover = row.get("coverUri") or album.get("coverUri")
    image = None
    if isinstance(cover, str) and re.fullmatch(
        r"avatars[.]yandex[.]net/[A-Za-z0-9_./-]+/%%", cover
    ):
        image = "https://" + cover.replace("%%", "600x600")
    version = row.get("version")
    if isinstance(version, str) and version.strip():
        title = f"{title.strip()} ({version.strip()})"
    return TrackMatch(
        title=title.strip(),
        artist=", ".join(names),
        links={"yandexMusic": url},
        kind="album" if kind == "album" else "song",
        thumbnail_url=image,
        release_year=year if re.fullmatch(r"[0-9]{4}", year) else None,
        album_title=album.get("title") if isinstance(album.get("title"), str) else None,
        duration_ms=duration_ms(row.get("durationMs")),
        track_count=positive_track_count(row.get("trackCount")),
    )
