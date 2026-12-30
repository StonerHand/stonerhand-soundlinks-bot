import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from api import providers
from music_links_bot.providers.hub_choice import HubChoice
from music_links_bot.providers.musicbrainz import (
    MusicBrainzClient,
    MusicBrainzLookupError,
)
from music_links_bot.providers.public_release import (
    PublicReleaseClient,
    PublicReleaseError,
)


def test_long_retry_after_and_hub_pause():
    async def run():
        mb = MusicBrainzClient()
        try:
            request = httpx.Request("GET", "https://musicbrainz.org")
            get = AsyncMock(
                return_value=httpx.Response(
                    503, headers={"Retry-After": "60"}, request=request
                )
            )
            mb._client.get = get
            for _ in range(2):
                with pytest.raises(MusicBrainzLookupError):
                    await mb._get_json("/isrc/test", params={})
            get.assert_awaited_once()
        finally:
            await mb.aclose()
        calls = Mock(return_value=httpx.Response(503))
        async with httpx.AsyncClient(transport=httpx.MockTransport(calls)) as http:
            hubs = HubChoice(http)
            for _ in range(2):
                assert await hubs.read("https://song.link/s/abc") is None
            calls.assert_called_once()

    asyncio.run(run())


def test_bandcamp_backup_expires_on_gone():
    async def run():
        url = "https://sleep.bandcamp.com/album/dopesmoker"
        client = PublicReleaseClient()
        client._client.get = AsyncMock(
            side_effect=[
                httpx.Response(
                    code,
                    request=httpx.Request("GET", url),
                    text=f'<meta property="og:url" content="{url}"><meta property="og:title" content="Dopesmoker, by Sleep">',
                )
                for code in (200, 503, 410, 503)
            ]
        )
        try:
            track = await client.lookup_release(url)
            assert (track.title, track.artist) == ("Dopesmoker", "Sleep")
            client._cache.discard(url)
            assert await client.lookup_release(url) == track
            for code in [410, 503]:
                with pytest.raises(PublicReleaseError) as err:
                    await client.lookup_release(url)
                assert err.value.__cause__.response.status_code == code
        finally:
            await client.aclose()

    asyncio.run(run())


def test_probes_require_secret_and_only_allow_fixed_batches(monkeypatch):
    send = Mock()
    probe = AsyncMock(return_value={"test": "OK"})
    monkeypatch.setattr(providers, "send_json", send)
    monkeypatch.setattr(providers, "probe", probe)
    monkeypatch.setenv("CRON_SECRET", "example")
    request = SimpleNamespace(path="/api/providers?batch=0", headers={})
    providers.handler.do_GET(request)
    send.assert_called_with(request, {}, 403)
    request.headers["authorization"] = "Bearer example"
    providers.handler.do_GET(request)
    probe.assert_awaited_once_with(providers.BATCHES[0])
    request.path += "&url=example"
    providers.handler.do_GET(request)
    send.assert_called_with(request, {}, 400)
