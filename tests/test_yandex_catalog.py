import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from music_links_bot.providers.hub_choice import HubChoice
from music_links_bot.providers.public_release import (
    PublicReleaseError,
    parse_yandex_catalog,
)
from music_links_bot.providers.search import SearchCandidate
from music_links_bot.providers.songlink import SonglinkClient

URL = "https://music.yandex.ru/album/42/track/1"
ROW = {
    "id": "1",
    "title": "Test",
    "artists": [{"name": "Artist"}],
    "albums": [{"id": 42, "year": 2024}],
    "durationMs": 120000,
    "coverUri": "avatars.yandex.net/get-music-content/123/abc/%%",
}


@pytest.mark.parametrize(
    "changes", [{"id": "2"}, {"artists": []}, {"albums": [{"id": 43}]}]
)
def test_wrong_release(changes):
    with pytest.raises(PublicReleaseError):
        parse_yandex_catalog(URL, "track", "1", {"result": [ROW | changes]})


def test_verified_release_shared_for_one_week():
    async def run():
        kv = AsyncMock()
        kv.get_json.return_value = None
        client = SonglinkClient(user_countries=("US",), kv=kv)
        get = AsyncMock(
            return_value=httpx.Response(
                200, request=httpx.Request("GET", URL), json={"result": [ROW]}
            )
        )
        client._public_release_client._client.get = get
        try:
            track = await client.lookup_track(URL)
            get.assert_awaited_once_with(
                "https://api.music.yandex.net/tracks/1", timeout=2.0
            )
            assert track.links == {"yandexMusic": URL}
            assert track.thumbnail_url.endswith("/600x600")
            assert kv.set_json.await_args.kwargs["ttl_seconds"] == 604800
            kv.get_json.return_value = kv.set_json.await_args.args[1]
            client._cache.discard(URL)
            assert await client.lookup_track(URL) == track
            get.assert_awaited_once()
        finally:
            await client.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("seconds", [120, 150])
def test_verified_destinations(seconds):
    async def run():
        track = parse_yandex_catalog(URL, "track", "1", {"result": [ROW]})
        search = AsyncMock()
        apple = "https://music.apple.com/us/album/test/42?i=1"
        search.search_release_candidates.return_value = [
            SearchCandidate(
                url=apple,
                title="Test",
                artist="Artist",
                kind="track",
                year="2024",
                duration_ms=seconds * 1000,
            )
        ]
        row = {
            "id": 123,
            "type": "track",
            "title": "Test",
            "artist": {"name": "Artist"},
            "duration": seconds,
            "release_date": "2024-01-01",
        }

        def respond(request):
            return httpx.Response(
                200, json={"data": [row]} if "search" in request.url.path else row
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hubs = HubChoice(http)
            hubs.read = AsyncMock(return_value=None)
            await hubs.choose(track, search)
            assert track.links["yandexMusic"] == URL
            assert ("appleMusic" in track.links) == (seconds == 120)
            assert ("deezer" in track.links) == (seconds == 120)
            assert track.hub_unavailable

    asyncio.run(run())
