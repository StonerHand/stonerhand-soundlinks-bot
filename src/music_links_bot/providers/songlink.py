from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, fields

import httpx

from music_links_bot.core.cache import TTLCache
from music_links_bot.core.constants import HTTP_HEADERS, PLATFORM_ALIASES
from music_links_bot.core.metadata_cleaning import (
    infer_release_format,
    positive_track_count,
)
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.single_flight import cancel_all, shared
from music_links_bot.core.url_utils import (
    apple_podcasts_url_type,
    cache_key_for_url,
    is_platform_destination_url,
)
from music_links_bot.providers.deezer import (
    DeezerClient,
    DeezerLookupError,
    is_deezer_release_url,
)
from music_links_bot.providers.public_release import (
    PublicReleaseClient,
    PublicReleaseError,
    release_identity,
)
from music_links_bot.providers.release_hubs import canonical_release_hub_url
from music_links_bot.providers.spotify import SpotifyClient, SpotifyLookupError
from music_links_bot.state.kvstore import KVStore

KV_TTL_SECONDS = 7 * 24 * 3600
FALLBACK_TTL_SECONDS = 15 * 60
MIN_COMPLETE_PLATFORM_COUNT = 4
DEFAULT_LOOKUP_COUNTRIES = ("US", "GB", "DE")
_TRACK_FIELDS = {field.name for field in fields(TrackMatch)}


class SonglinkError(RuntimeError):
    """Base error for Song.link client failures."""


class SonglinkLookupError(SonglinkError):
    """Raised when a URL cannot be resolved to a track."""


class SonglinkClient:
    def __init__(
        self,
        *,
        user_countries: tuple[str, ...],
        api_key: str | None = None,
        timeout: float = 8.0,
        kv: KVStore | None = None,
        spotify_client: SpotifyClient | None = None,
        on_identified: Callable[[TrackMatch], None] | None = None,
    ) -> None:
        self._user_countries = user_countries
        self._api_key = api_key
        self._kv = kv
        self._spotify_client = spotify_client or SpotifyClient(
            timeout=timeout, on_identified=on_identified
        )
        self._owns_spotify_client = spotify_client is None
        self._deezer_client = DeezerClient(timeout=timeout)
        self._public_release_client = PublicReleaseClient(timeout=timeout)
        self._client = httpx.AsyncClient(
            base_url="https://api.song.link/v1-alpha.1",
            headers=HTTP_HEADERS,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            timeout=httpx.Timeout(timeout, connect=3.0),
        )
        from music_links_bot.providers.hub_choice import HubChoice

        self.hubs = HubChoice(self._client)
        self._cache: TTLCache[TrackMatch] = TTLCache()
        self._fallback_cache: TTLCache[TrackMatch] = TTLCache(
            ttl_seconds=FALLBACK_TTL_SECONDS
        )
        self._inflight: dict[str, asyncio.Task[TrackMatch]] = {}

    async def aclose(self) -> None:
        await cancel_all(self.hubs.pending)
        await cancel_all(self._inflight)
        await self._client.aclose()
        await self._deezer_client.aclose()
        await self._public_release_client.aclose()
        if self._owns_spotify_client:
            await self._spotify_client.aclose()

    async def lookup_track(self, source_url: str) -> TrackMatch:
        cache_key = cache_key_for_url(source_url)
        cached_match = self._cache.get(cache_key)
        if cached_match is not None:
            return cached_match
        fallback_match = self._fallback_cache.get(cache_key)
        if fallback_match is not None:
            return fallback_match

        return await shared(
            self._inflight,
            cache_key,
            lambda: self._lookup_and_cache(source_url, cache_key),
        )

    async def lookup_release_metadata(self, source_url: str) -> TrackMatch:
        return await self._spotify_client.lookup_release(source_url)

    async def _lookup_provider_release(self, source_url: str) -> TrackMatch:
        if is_deezer_release_url(source_url):
            return await self._deezer_client.lookup_release(source_url)
        if release_identity(source_url):
            return await self._public_release_client.lookup_release(source_url)
        return await self._spotify_client.lookup_release(source_url)

    async def _lookup_and_cache(self, source_url: str, cache_key: str) -> TrackMatch:
        shared = await self._get_shared_cache(cache_key)
        if shared is not None:
            shared_match, is_fallback = shared
            cache = self._fallback_cache if is_fallback else self._cache
            cache.set(cache_key, shared_match)
            return shared_match

        # The anonymous v1-alpha.1 API now rejects requests. Without an
        # explicitly configured legacy key, avoid four guaranteed 401s and go
        # directly to the verified Spotify/provider-specific fallback chain.
        identity = release_identity(source_url)
        yandex = identity is not None and identity[0] == "yandexMusic"
        if yandex or not self._api_key or apple_podcasts_url_type(source_url):
            try:
                match = await self._lookup_provider_release(source_url)
            except (SpotifyLookupError, DeezerLookupError, PublicReleaseError) as exc:
                raise SonglinkLookupError(
                    "Song.link legacy API is not configured for this URL."
                ) from exc
            if yandex:
                self._cache.set(cache_key, match)
                await self._set_shared_cache(cache_key, match)
                return match
            self._fallback_cache.set(cache_key, match)
            await self._set_shared_cache(cache_key, match, fallback=True)
            return match

        countries = self._user_countries or ("US",)
        primary_result = await asyncio.gather(
            self._lookup_track_for_country(source_url, countries[0]),
            return_exceptions=True,
        )
        results: list[TrackMatch | BaseException] = list(primary_result)

        primary_match = primary_result[0]
        if isinstance(primary_match, SonglinkLookupError):
            secondary_countries = tuple(
                country
                for country in dict.fromkeys(
                    (*countries[1:], *DEFAULT_LOOKUP_COUNTRIES)
                )
                if country != countries[0]
            )
        elif (
            isinstance(primary_match, TrackMatch)
            and len(primary_match.links) < MIN_COMPLETE_PLATFORM_COUNT
        ):
            secondary_countries = countries[1:]
        else:
            # A 429/5xx is service-wide, not regional. Fan-out would multiply
            # rate-limit pressure and delay the independent Spotify fallback.
            secondary_countries = ()

        if secondary_countries:
            # Most Song.link responses already contain every major platform.
            # Only fan out to extra regions when the primary response is sparse
            # or failed; this avoids multiplying upstream calls on cache misses.
            results.extend(
                await asyncio.gather(
                    *(
                        self._lookup_track_for_country(source_url, country)
                        for country in secondary_countries
                    ),
                    return_exceptions=True,
                )
            )
        matches = [result for result in results if isinstance(result, TrackMatch)]

        if not matches:
            service_error = next(
                (
                    result
                    for result in results
                    if isinstance(result, SonglinkError)
                    and not isinstance(result, SonglinkLookupError)
                ),
                None,
            )
            lookup_error = next(
                (
                    result
                    for result in results
                    if isinstance(result, SonglinkLookupError)
                ),
                None,
            )
            try:
                match = await self._lookup_provider_release(source_url)
            except (SpotifyLookupError, DeezerLookupError, PublicReleaseError) as exc:
                raise (
                    service_error
                    or lookup_error
                    or SonglinkLookupError("Song.link could not resolve the URL.")
                ) from exc
            self._fallback_cache.set(cache_key, match)
            await self._set_shared_cache(cache_key, match, fallback=True)
            return match

        match = self._merge_matches(matches)
        self._cache.set(cache_key, match)
        await self._set_shared_cache(cache_key, match)
        return match

    async def _get_shared_cache(self, cache_key: str) -> tuple[TrackMatch, bool] | None:
        if self._kv is None:
            return None

        payload = await self._kv.get_json(f"sl:{cache_key}")
        if not isinstance(payload, dict):
            return None

        is_fallback = payload.get("_fallback") is True
        known_fields = {
            key: value for key, value in payload.items() if key in _TRACK_FIELDS
        }
        try:
            match = TrackMatch(**known_fields)
        except TypeError:
            return None

        if not match.title or not isinstance(match.links, dict):
            return None

        return match, is_fallback

    async def _set_shared_cache(
        self,
        cache_key: str,
        match: TrackMatch,
        *,
        fallback: bool = False,
    ) -> None:
        if self._kv is None:
            return

        payload = asdict(match)
        if fallback:
            payload["_fallback"] = True
        await self._kv.set_json(
            f"sl:{cache_key}",
            payload,
            ttl_seconds=FALLBACK_TTL_SECONDS if fallback else KV_TTL_SECONDS,
        )

    async def _lookup_track_for_country(
        self, source_url: str, user_country: str
    ) -> TrackMatch:
        params = {
            "url": source_url,
            "userCountry": user_country,
        }
        if self._api_key:
            params["key"] = self._api_key

        try:
            response = await self._client.get("/links", params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                self._api_key = None
                raise SonglinkError("Song.link API access denied.") from exc
            if _is_transient_status(exc.response.status_code):
                raise SonglinkError("Song.link is unavailable right now.") from exc

            raise SonglinkLookupError("Song.link rejected the URL.") from exc
        except httpx.HTTPError as exc:
            raise SonglinkError("Song.link is unavailable right now.") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise SonglinkLookupError(
                "Song.link returned an invalid response."
            ) from exc

        entity_id = payload.get("entityUniqueId")
        entities = payload.get("entitiesByUniqueId")
        links = payload.get("linksByPlatform")

        if (
            not entity_id
            or not isinstance(entities, Mapping)
            or not isinstance(links, Mapping)
        ):
            raise SonglinkLookupError("Song.link returned an unexpected response.")

        entity = entities.get(entity_id)
        if not isinstance(entity, Mapping):
            raise SonglinkLookupError(
                "Track metadata is missing in Song.link response."
            )

        entity_type = self._normalize_entity_type(entity.get("type"))
        if entity_type not in {"song", "album", "podcast"}:
            raise SonglinkLookupError(
                "The provided link does not point to a track, album or podcast."
            )

        title = str(entity.get("title", "")).strip()
        artist = str(
            entity.get("artistName")
            or entity.get("curatorName")
            or entity.get("ownerName")
            or ""
        ).strip()

        if not title or not artist:
            raise SonglinkLookupError(
                "Track title or artist is missing in Song.link response."
            )

        resolved_links = self._extract_links(links)
        page_url = str(payload.get("pageUrl", "")).strip() or canonical_release_hub_url(
            source_url,
            release_kind=entity_type,
        )
        release_year = self._extract_release_year(
            entity
        ) or self._extract_release_year_from_entities(
            entities,
            entity_type,
        )
        release_format = self._extract_release_format(entity)
        thumbnail_url = self._extract_thumbnail_url(entity, entities, entity_type)
        return TrackMatch(
            title=title,
            artist=artist,
            links=resolved_links,
            isrc=str(entity.get("isrc") or "") or None,
            upc=str(entity.get("upc") or "") or None,
            page_url=page_url,
            release_year=release_year,
            kind=entity_type,
            release_format=release_format,
            thumbnail_url=thumbnail_url,
            album_title=str(entity.get("albumName") or "") or None,
            track_count=positive_track_count(
                entity.get("trackCount") or entity.get("totalTracks")
            ),
            album_url=entity.get("albumUrl"),
            artist_url=entity.get("artistUrl"),
            duration_ms=entity.get("durationMs"),
        )

    def _merge_matches(self, matches: list[TrackMatch]) -> TrackMatch:
        primary = matches[0]
        identifier = "upc" if primary.kind == "album" else "isrc"

        def same_release(other):
            a, b = getattr(primary, identifier), getattr(other, identifier)
            if primary.kind != other.kind:
                return False
            if a and b:
                return a.upper().lstrip("0") == b.upper().lstrip("0")
            return (
                primary.artist.casefold() == other.artist.casefold()
                and primary.title.casefold() == other.title.casefold()
                and not (
                    primary.release_year
                    and other.release_year
                    and primary.release_year != other.release_year
                )
                and not (
                    primary.track_count
                    and other.track_count
                    and primary.track_count != other.track_count
                )
            )

        matches = [m for m in matches if same_release(m)]
        merged_links: dict[str, str] = {}

        for match in matches:
            merged_links.update(match.links)

        return TrackMatch(
            isrc=primary.isrc,
            upc=primary.upc,
            album_url=primary.album_url,
            artist_url=primary.artist_url,
            duration_ms=primary.duration_ms,
            album_title=next(
                (match.album_title for match in matches if match.album_title), None
            ),
            track_count=next(
                (match.track_count for match in matches if match.track_count), None
            ),
            title=primary.title,
            artist=primary.artist,
            links=merged_links,
            page_url=primary.page_url
            or next(
                (match.page_url for match in matches if match.page_url),
                None,
            ),
            release_year=primary.release_year
            or next(
                (match.release_year for match in matches if match.release_year),
                None,
            ),
            kind=primary.kind,
            release_format=primary.release_format
            or next(
                (match.release_format for match in matches if match.release_format),
                None,
            ),
            thumbnail_url=primary.thumbnail_url
            or next(
                (match.thumbnail_url for match in matches if match.thumbnail_url),
                None,
            ),
        )

    def _extract_links(self, links_by_platform: Mapping[str, object]) -> dict[str, str]:
        resolved: dict[str, str] = {}

        for output_key, aliases in PLATFORM_ALIASES.items():
            for alias in aliases:
                raw_entry = links_by_platform.get(alias)
                if not isinstance(raw_entry, Mapping):
                    continue

                url = raw_entry.get("url")
                if isinstance(url, str) and is_platform_destination_url(
                    output_key, url
                ):
                    resolved[output_key] = url.strip()
                    break

        return resolved

    def _normalize_entity_type(self, value: object) -> str:
        raw_type = str(value or "song").strip().lower()
        if raw_type in {"song", "track"}:
            return "song"

        if raw_type == "album":
            return "album"

        if raw_type in {"podcast", "podcastepisode", "episode"}:
            return "podcast"

        return raw_type

    def _extract_release_year(self, entity: Mapping[str, object]) -> str | None:
        for field in ("releaseYear", "releaseDate", "datePublished"):
            value = entity.get(field)
            if value is None:
                continue

            match = re.search(r"\b(19|20)\d{2}\b", str(value))
            if match:
                return match.group(0)

        return None

    def _extract_release_year_from_entities(
        self,
        entities: Mapping[str, object],
        entity_type: str,
    ) -> str | None:
        for entity in entities.values():
            if not isinstance(entity, Mapping):
                continue

            current_type = self._normalize_entity_type(entity.get("type"))
            if current_type and current_type != entity_type:
                continue

            release_year = self._extract_release_year(entity)
            if release_year:
                return release_year

        return None

    def _extract_thumbnail_url(
        self,
        entity: Mapping[str, object],
        entities: Mapping[str, object],
        entity_type: str,
    ) -> str | None:
        thumbnail = str(entity.get("thumbnailUrl") or "").strip()
        if thumbnail.startswith("http"):
            return thumbnail

        for candidate in entities.values():
            if not isinstance(candidate, Mapping):
                continue

            candidate_type = self._normalize_entity_type(candidate.get("type"))
            if candidate_type and candidate_type != entity_type:
                continue

            thumbnail = str(candidate.get("thumbnailUrl") or "").strip()
            if thumbnail.startswith("http"):
                return thumbnail

        return None

    def _extract_release_format(self, entity: Mapping[str, object]) -> str | None:
        return infer_release_format(
            str(entity.get("title") or ""),
            *(
                entity.get(key)
                for key in ("albumType", "releaseType", "productType", "kind")
            ),
        )


def _is_transient_status(status_code: int) -> bool:
    return status_code in {408, 429} or status_code >= 500
