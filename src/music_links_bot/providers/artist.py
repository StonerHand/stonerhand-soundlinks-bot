from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlparse

import httpx

from music_links_bot.core.cache import TTLCache
from music_links_bot.core.constants import HTTP_HEADERS
from music_links_bot.core.metadata_cleaning import clean_spotify_metadata_title
from music_links_bot.core.models import ArtistMatch
from music_links_bot.core.url_utils import cache_key_for_url, is_spotify_artist_url
from music_links_bot.providers.public_release import _MetadataParser


class ArtistLookupError(RuntimeError):
    """Raised when artist metadata cannot be fetched."""


class ArtistNotFound(ArtistLookupError):
    """The public artist page no longer exists."""


class ArtistClient:
    def __init__(self, *, timeout: float = 5.0) -> None:
        self._client = httpx.AsyncClient(
            base_url="https://open.spotify.com",
            follow_redirects=True,
            headers=HTTP_HEADERS,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            timeout=httpx.Timeout(timeout, connect=3.0),
        )
        self._cache: TTLCache[ArtistMatch] = TTLCache()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def lookup_artist(self, source_url: str) -> ArtistMatch:
        if not is_spotify_artist_url(source_url):
            raise ArtistLookupError("Unsupported artist URL.")

        cache_key = cache_key_for_url(source_url)
        cached_artist = self._cache.get(cache_key)
        if cached_artist is not None:
            return cached_artist

        artist_id = urlparse(source_url).path.rstrip("/").split("/")[-1]
        if not re.fullmatch("[a-zA-Z0-9]+", artist_id):
            raise ArtistNotFound("Invalid Spotify artist ID.")
        title = None
        try:
            response = await self._client.get("/oembed", params={"url": source_url})
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, Mapping):
                title = clean_spotify_metadata_title(payload.get("title"))
        except (httpx.HTTPError, ValueError):
            pass
        if not title or title.casefold() in {"spotify", "spotify artist", "artist"}:
            url = f"https://open.spotify.com/artist/{artist_id}"
            try:
                response = await self._client.get(url, follow_redirects=False)
                if response.status_code in {404, 410}:
                    raise ArtistNotFound("Spotify artist not found.")
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise ArtistLookupError("Artist page unavailable.") from exc
            page = _MetadataParser()
            page.feed(response.text)
            title = clean_spotify_metadata_title(page.meta.get("og:title"))
            if (
                page.meta.get("og:url") != url
                or not title
                or title.casefold() in {"spotify", "spotify artist", "artist"}
            ):
                raise ArtistLookupError("Missing artist metadata.")
        artist = ArtistMatch(
            title=title,
            platform="Spotify",
            url=source_url,
        )
        self._cache.set(cache_key, artist)
        return artist
