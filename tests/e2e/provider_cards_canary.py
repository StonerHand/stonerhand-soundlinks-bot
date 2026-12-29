"""Read-only live lookup-to-card checks. Never sends a Telegram message."""

from __future__ import annotations

import argparse
import asyncio
from types import SimpleNamespace

from music_links_bot.cards.publication_contract import require_valid_publication
from music_links_bot.chat.bot_inline import _build_inline_result
from music_links_bot.core.draft_model import new_track_draft
from music_links_bot.lookup.bot_lookup import resolve_sources
from music_links_bot.providers.apple_radio import AppleRadioClient
from music_links_bot.providers.artist import ArtistClient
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


async def verify(*, allow_region_unavailable: bool = False) -> list[str]:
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
    failures = []

    async def check(name, source, expected):
        try:
            if name.startswith("Yandex Music"):
                # Distinguish an explicit regional refusal from a broken parser.
                await clients["songlink_client"]._public_release_client.lookup_release(
                    source
                )
            bundle = await resolve_sources(context.application.bot_data, [source])
            if not bundle.is_complete_for([source]):
                raise AssertionError("lookup is incomplete")
            for track in bundle.tracks:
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
            print(f"OK {name}: lookup, card, inline", flush=True)
        except PublicReleaseRegionUnavailable as exc:
            print(f"UNAVAILABLE {name}: {exc}", flush=True)
            if not allow_region_unavailable:
                failures.append(f"{name}: {exc}")
        except Exception as exc:  # noqa: BLE001 — collect every provider failure.
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            print(f"FAIL {failures[-1]}", flush=True)

    try:
        for name, (source, expected) in CASES.items():
            await check(name, source, expected)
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
            failures.append("Кино text search: exact result missing")
        else:
            await check("Кино text search", kino.url, "Пачка сигарет")
    finally:
        await asyncio.gather(*(client.aclose() for client in clients.values()))
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-region-unavailable",
        action="store_true",
        help="Report explicit regional provider refusals separately from regressions",
    )
    args = parser.parse_args()
    raise SystemExit(
        bool(
            asyncio.run(verify(allow_region_unavailable=args.allow_region_unavailable))
        )
    )
