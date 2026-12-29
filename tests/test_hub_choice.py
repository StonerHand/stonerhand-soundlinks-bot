import asyncio

import httpx
import pytest

from music_links_bot.core.models import TrackMatch
from music_links_bot.providers.hub_choice import HubChoice
from music_links_bot.providers.songlink import SonglinkClient


def test_real_anchors_outweigh_placeholders_and_requests_are_shared():
    calls = []

    def respond(request):
        calls.append(request.url.path)
        body = '<a href="https://music.yandex.ru/album/11">Yandex</a>'
        if request.url.path == "/i/12":
            body += '<a href="https://geo.music.apple.com/us/album/title/12">Apple</a>'
        else:
            body += '<span>Spotify</span><a href="https://open.spotify.com/search/title">Spotify</a>'
        return httpx.Response(200, text=body)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hubs = HubChoice(http)
            album = TrackMatch(
                "X",
                "Y",
                {
                    "spotify": "https://open.spotify.com/album/abc",
                    "appleMusic": "https://music.apple.com/us/album/title/12",
                },
                kind="album",
            )
            await asyncio.gather(hubs.choose(album, None), hubs.choose(album, None))
            await hubs.choose(album, None)
            assert album.page_url == "https://album.link/i/12"

    asyncio.run(run())
    assert sorted(calls) == ["/i/12", "/s/abc"]


def test_regional_merge_rejects_another_edition():
    for kind, key in [("song", "isrc"), ("album", "upc")]:
        first = TrackMatch("X", "Y", {"spotify": "a"}, kind=kind, **{key: "123"})
        other = TrackMatch("X", "Y", {"deezer": "b"}, kind=kind, **{key: "456"})
        assert SonglinkClient._merge_matches(None, [first, other]).links == first.links


@pytest.mark.parametrize("status", [404, 410, 451])
def test_missing_hub_uses_a_direct_destination(status):
    from music_links_bot.cards.keyboards import _build_link_keyboard

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(status))
        ) as client:
            song = TrackMatch("X", "Y", {"spotify": "https://open.spotify.com/track/1"})
            await HubChoice(client).choose(song, None)
            rows = _build_link_keyboard(
                song.links,
                release_page_url=song.page_url,
                hub_unavailable=song.hub_unavailable,
            ).inline_keyboard
            assert len(rows) == 1 and rows[0][0].url == song.links["spotify"]

    asyncio.run(run())


def test_tidal_slug_preserves_album_identity():
    from music_links_bot.providers.public_release import release_identity
    from music_links_bot.providers.release_hubs import canonical_release_hub_url

    url = "https://tidal.com/album/sounds-good-to-me/94560982"
    assert release_identity(url) == ("tidal", "album", "94560982")
    assert canonical_release_hub_url(url) == "https://album.link/t/94560982"
