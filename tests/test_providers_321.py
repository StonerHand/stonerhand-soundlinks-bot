import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from music_links_bot.core.models import TrackMatch
from music_links_bot.lookup.bot_lookup import _lookup_artists
from music_links_bot.providers.artist import ArtistClient, ArtistLookupError
from music_links_bot.providers.musicbrainz import (
    MusicBrainzClient,
    MusicBrainzLookupError,
)
from music_links_bot.providers.public_release import (
    PublicReleaseError,
    parse_public_release,
)
from music_links_bot.providers.search import SearchCandidate, SearchClient
from music_links_bot.providers.songlink import SonglinkClient

SHOW = "https://podcasts.apple.com/us/podcast/apple-events/id1473854035"
EPISODE = SHOW + "?i=1000479125753"
ARTIST = "https://open.spotify.com/artist/4Z8W4fKeB5YxbusRsdQVPb"


def test_exact_podcast_episode():
    data = {
        "@type": "PodcastEpisode",
        "name": "Keynote",
        "url": EPISODE,
        "productionCompany": "Apple",
        "datePublished": "2020-06-22",
        "duration": "PT1H48M51S",
    }
    html = f'<meta property="og:url" content="{EPISODE}"><script type="application/ld+json">{json.dumps(data)}</script>'
    result = parse_public_release(EPISODE, html)
    assert (result.title, result.artist, result.release_year, result.duration_ms) == (
        "Keynote",
        "Apple",
        "2020",
        6531000,
    )
    assert result.hub_unavailable and result.links["applePodcasts"] == EPISODE
    for other in (SHOW, EPISODE + "2"):
        with pytest.raises(PublicReleaseError):
            parse_public_release(other, html)


class ProviderChecks(unittest.IsolatedAsyncioTestCase):
    async def test_show_uses_author_from_matching_apple_record(self):
        client = SonglinkClient(user_countries=("US",))
        self.addAsyncCleanup(client.aclose)
        data = {"@type": "CreativeWorkSeries", "name": "Apple Events", "url": SHOW}
        html = f'<meta property="og:url" content="{SHOW}"><script type="application/ld+json">{json.dumps(data)}</script>'

        def handler(req):
            if req.url.host == "itunes.apple.com":
                return httpx.Response(
                    200,
                    json={
                        "results": [{"collectionId": 1473854035, "artistName": "Apple"}]
                    },
                )
            return httpx.Response(200, text=html)

        public = client._public_release_client
        await public._client.aclose()
        public._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        track = await client.lookup_track(SHOW)
        self.assertEqual(
            (track.title, track.artist, track.release_format),
            ("Apple Events", "Apple", "show"),
        )

    async def test_songlink_denied_skips_regions_and_next_request(self):
        client = SonglinkClient(user_countries=("US", "GB"), api_key="test")
        self.addAsyncCleanup(client.aclose)
        response = httpx.Response(
            401, request=httpx.Request("GET", "https://api.song.link")
        )
        with (
            patch.object(
                client._client, "get", AsyncMock(return_value=response)
            ) as get,
            patch.object(
                client,
                "_lookup_provider_release",
                AsyncMock(return_value=TrackMatch("A", "B", {"spotify": ARTIST})),
            ),
        ):
            for i in (1, 2):
                await client.lookup_track(f"https://open.spotify.com/track/{i}")
            get.assert_awaited_once()

    async def test_artist_page_recovery_and_errors(self):
        for status in (200, 404, 503):
            client = ArtistClient()
            self.addAsyncCleanup(client.aclose)
            await client._client.aclose()

            def handler(request, status=status):
                if request.url.path == "/oembed":
                    return httpx.Response(200, json={"title": "Spotify artist"})
                return httpx.Response(
                    status,
                    text=f'<meta property="og:title" content="Radiohead"><meta property="og:url" content="{ARTIST}">',
                )

            client._client = httpx.AsyncClient(
                base_url="https://open.spotify.com",
                transport=httpx.MockTransport(handler),
            )
            if status == 503:
                with self.assertRaises(ArtistLookupError):
                    await _lookup_artists(client, [ARTIST])
            else:
                artists = await _lookup_artists(client, [ARTIST])
                self.assertEqual(
                    [x.title for x in artists], ["Radiohead"] if status == 200 else []
                )

    async def test_artist_outage_preserves_other_sources(self):
        from music_links_bot.core.models import ArtistMatch
        from music_links_bot.lookup.bot_lookup import _resolve_sources_uncached
        from music_links_bot.providers.artist import ArtistNotFound

        client = AsyncMock()
        client.lookup_artist.side_effect = [
            ArtistMatch("Radiohead", "Spotify", ARTIST),
            ArtistNotFound(),
            ArtistLookupError(),
        ]
        urls = [ARTIST, ARTIST + "1", ARTIST + "2"]
        bundle = await _resolve_sources_uncached({"artist_client": client}, urls)
        self.assertEqual(
            [x.state for x in bundle.statuses], ["success", "not_found", "unavailable"]
        )
        self.assertEqual([x.retryable for x in bundle.statuses], [False, False, True])

    async def test_deezer_and_apple_survive_musicbrainz_outage(self):
        mb = MusicBrainzClient()
        self.addAsyncCleanup(mb.aclose)
        search = SearchClient(musicbrainz_client=mb)
        self.addAsyncCleanup(search.aclose)
        url = "https://music.apple.com/us/album/rickets/1?i=2"
        search._candidate_cache.set(url, SearchCandidate(url, "Rickets", "Deftones"))
        response = httpx.Response(
            200,
            request=httpx.Request("GET", "https://api.deezer.com"),
            json={
                "data": [
                    {
                        "title": "Rickets",
                        "artist": {"name": "Deftones"},
                        "id": 778484,
                        "isrc": "USMV29700146",
                    }
                ]
            },
        )
        with (
            patch.object(mb._deezer_client, "get", AsyncMock(return_value=response)),
            patch.object(
                mb, "_get_json", AsyncMock(side_effect=MusicBrainzLookupError())
            ) as fetch,
        ):
            for _ in range(2):
                track = await search.lookup_release_fallback(url)
                self.assertEqual(
                    track.links,
                    {
                        "appleMusic": url,
                        "deezer": "https://www.deezer.com/track/778484",
                    },
                )
            fetch.assert_awaited_once()
