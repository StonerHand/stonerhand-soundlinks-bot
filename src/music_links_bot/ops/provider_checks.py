"""Read-only live lookup-to-card checks. Never sends a Telegram message."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from music_links_bot.cards.publication_contract import require_valid_publication
from music_links_bot.chat.bot_inline import _build_inline_result
from music_links_bot.core.constants import HTTP_HEADERS
from music_links_bot.core.draft_model import new_track_draft
from music_links_bot.lookup.bot_lookup import resolve_sources
from music_links_bot.providers.apple_radio import AppleRadioClient
from music_links_bot.providers.artist import ArtistClient
from music_links_bot.providers.hub_choice import Destinations
from music_links_bot.providers.musicbrainz import MusicBrainzClient
from music_links_bot.providers.nts import NTSClient
from music_links_bot.providers.playlist import PlaylistClient
from music_links_bot.providers.public_release import PublicReleaseRegionUnavailable
from music_links_bot.providers.search import SearchClient
from music_links_bot.providers.songlink import SonglinkClient
from music_links_bot.providers.soundcloud import SoundCloudClient
from music_links_bot.providers.titles import TitleClient
from music_links_bot.providers.youtube import YouTubeClient
from music_links_bot.publishing.publication_view import (
    build_publication_view,
    publication_contract_from_view,
)

CASES = {
    "Spotify artist": (
        "https://open.spotify.com/artist/4Z8W4fKeB5YxbusRsdQVPb",
        "Radiohead",
    ),
    "Spotify playlist": (
        "https://open.spotify.com/playlist/37i9dQZF1DX51TD2wakW3K",
        "Women of Punk",
    ),
    "Apple Podcasts show": (
        "https://podcasts.apple.com/us/podcast/apple-events/id1473854035",
        "Apple Events",
    ),
    "Apple Podcasts episode": (
        "https://podcasts.apple.com/us/podcast/apple-events/id1473854035?i=1000479125753",
        "WWDC20 Keynote",
    ),
    "Spotify track": (
        "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        "Never Gonna Give You Up",
    ),
    "Spotify album": (
        "https://open.spotify.com/album/5Z9iiGl2FcIfa3BMiv6OIw",
        "Whenever You Need Somebody",
    ),
    "Apple TR Deluxe": (
        "https://music.apple.com/tr/album/my-love-is-cool-deluxe-edition/1079485448",
        "My Love Is Cool",
    ),
    "Apple Witness": (
        "https://music.apple.com/tr/album/witness/1703729138?i=1703729139",
        "Witness",
    ),
    "Apple Shut Me Up": (
        "https://music.apple.com/tr/album/shut-me-up/411940499?i=411940619",
        "Shut Me Up",
    ),
    "Apple What Do They Know": (
        "https://music.apple.com/tr/album/what-do-they-know/411940499?i=411940907",
        "What Do They Know?",
    ),
    "Deezer short link": (
        "https://link.deezer.com/s/34owmSLTeGPHKvokPhNcA",
        "Calm Down",
    ),
    "Deezer album": ("https://www.deezer.com/album/347960617", "Calm Down"),
    "Tidal track": ("https://tidal.com/track/94560983", "Sounds Good To Me"),
    "Tidal album": ("https://tidal.com/album/94560982", "Sounds Good To Me"),
    "Yandex Music track": ("https://music.yandex.ru/track/21940", "Blue Eyes"),
    "Yandex Music album": ("https://music.yandex.ru/album/2512328", "Музыка Фитнеса"),
    "Bandcamp": ("https://sleep.bandcamp.com/album/dopesmoker", "Dopesmoker"),
    "SoundCloud": (
        "https://soundcloud.com/stoner-hand/ethan-kath-dj-set-park-live-moscow-30062013",
        "Ethan Kath",
    ),
    "YouTube": (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "Never Gonna Give You Up",
    ),
    "YouTube Music": (
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
        "Never Gonna Give You Up",
    ),
    "NTS": ("https://www.nts.live/shows/guests", "Guest"),
    "Apple Radio": (
        "https://music.apple.com/tr/curator/the-alligator-hour/993270307",
        "The Alligator Hour",
    ),
    "Netflix series": (
        "https://www.netflix.com/title/81054853",
        "Cyberpunk: Edgerunners",
    ),
    "Apple TV+ series": (
        "https://tv.apple.com/us/show/severance/umc.cmc.1srk2goyh2q2zdxcx605w8vtx",
        "Severance",
    ),
    "Disney+ film": (
        "https://www.disneyplus.com/browse/entity-e8896bfa-1052-41f7-ae2e-00255d77cf05",
        "Moana",
    ),
}


EXTRA = ["MusicBrainz", "Song.link", "Album.link", "Apple playlist", "Кино text search"]
NAMES = [*CASES, *EXTRA]
BATCHES = [NAMES[i : i + 5] for i in range(0, len(NAMES), 5)]


async def probe(names: list[str]) -> dict[str, str]:
    clients = {
        "songlink_client": SonglinkClient(user_countries=("US",)),
        "search_client": SearchClient(),
        "soundcloud_client": SoundCloudClient(),
        "youtube_client": YouTubeClient(),
        "playlist_client": PlaylistClient(),
        "artist_client": ArtistClient(),
        "nts_client": NTSClient(),
        "apple_radio_client": AppleRadioClient(),
        "title_client": TitleClient(),
    }
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data=dict(clients)),
        bot=SimpleNamespace(id=1, username="StonerHandBot"),
    )
    results = {}

    async def check(name, source, expected):
        try:
            if name.startswith("Yandex Music"):
                # Distinguish an explicit regional refusal from a broken parser.
                await clients["songlink_client"]._public_release_client.lookup_release(
                    source
                )
            bundle = await resolve_sources(context.application.bot_data, [source])
            if not bundle.is_complete_for([source]):
                return "incomplete " + ",".join(
                    status.reason or status.state for status in bundle.statuses
                )
            for track in bundle.tracks:
                if name.startswith("Yandex Music") and (
                    track.links.get("yandexMusic") != source or not track.thumbnail_url
                ):
                    return "missing Yandex link or cover"
                # The same publication gate that rejected real editor posts.
                if name.startswith("Apple Podcasts") and (
                    not track.thumbnail_url
                    or track.artist == "Apple Podcasts"
                    or track.release_format != name.split()[-1]
                ):
                    raise AssertionError("podcast metadata incomplete")
                if name == "Apple Podcasts episode" and (
                    not track.duration_ms or track.release_year != "2020"
                ):
                    raise AssertionError("missing episode date or duration")
                view = build_publication_view(
                    dict(new_track_draft(track, chat_id=1, lang="ru")),
                    track,
                    context=context,
                    include_channel_button=False,
                )
                require_valid_publication(publication_contract_from_view(view, track))
                if not view.text:
                    raise AssertionError("empty publication")
            inline = await _build_inline_result(source, context)
            if inline is None or expected.casefold() not in inline.title.casefold():
                raise AssertionError("inline title is missing or incorrect")
            return "OK"
        except PublicReleaseRegionUnavailable:
            return "REGION"

    async def run(name):
        if name in CASES:
            return await check(name, *CASES[name])
        if name == "MusicBrainz":
            client = MusicBrainzClient(timeout=10)
            try:
                url = await client.lookup_spotify_release("Deftones", "Rickets")
                return (
                    "OK"
                    if url == "https://open.spotify.com/track/7Ca5yTC81P0AtRnNKHKzwJ"
                    else "no exact match"
                )
            finally:
                await client.aclose()
        if name in {"Song.link", "Album.link"}:
            page = (
                "https://song.link/s/4cOdK2wGLETKBW3PvgPWqT"
                if name == "Song.link"
                else "https://album.link/i/1400943582"
            )
            async with httpx.AsyncClient(headers=HTTP_HEADERS, timeout=10) as http:
                response = await http.get(page)
                response.raise_for_status()
                destinations = Destinations()
                destinations.feed(response.text)
                return "OK" if destinations.services else "no destinations"
        if name == "Apple playlist":
            playlist = await clients["playlist_client"].lookup_playlist(
                "https://music.apple.com/tr/playlist/anya-taylor-joy-my-lucky-playlist/pl.e245dcff90464785a675ec40e8c52abb"
            )
            return (
                "OK"
                if playlist.platform == "Apple Music" and playlist.track_urls
                else "missing playlist"
            )
        candidates = await clients["search_client"].search_release_candidates(
            "кино - пачка сигарет"
        )
        kino = next(
            (
                c
                for c in candidates
                if c.artist.casefold() in {"kino", "кино"}
                and c.title == "Пачка сигарет"
            ),
            None,
        )
        if kino is None:
            return "exact result missing"
        return await check(name, kino.url, "Пачка сигарет")

    async def collect(name):
        try:
            results[name] = await asyncio.wait_for(run(name), 18)
        except Exception as exc:  # noqa: BLE001
            cause = exc.__cause__ or exc
            results[name] = (
                f"HTTP {cause.response.status_code}"
                if isinstance(cause, httpx.HTTPStatusError)
                else type(cause).__name__
            )

    try:
        await asyncio.gather(*(collect(name) for name in names))
    finally:
        await asyncio.gather(*(client.aclose() for client in clients.values()))
    return results


async def verify(*, allow_region_unavailable: bool = False) -> list[str]:
    failures = []
    for batch in BATCHES:
        for name, status in (await probe(batch)).items():
            print(f"{name}: {status}", flush=True)
            if status != "OK" and not (allow_region_unavailable and status == "REGION"):
                failures.append(name)
    return failures
