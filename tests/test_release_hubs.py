from __future__ import annotations

import unittest

from music_links_bot.providers.release_hubs import (
    canonical_release_hub_url,
    is_universal_release_url,
    resolve_release_hub_url,
)


class ReleaseHubTests(unittest.TestCase):
    def test_spotify_track_maps_to_songlink(self) -> None:
        self.assertEqual(
            canonical_release_hub_url(
                "https://open.spotify.com/track/0SOUQwfAlpvurIBdPurgrd?si=tracking"
            ),
            "https://song.link/s/0SOUQwfAlpvurIBdPurgrd",
        )

    def test_spotify_album_maps_to_albumlink(self) -> None:
        self.assertEqual(
            canonical_release_hub_url(
                "https://open.spotify.com/album/4m2880jivSbbyEGAKfITCa",
                release_kind="album",
            ),
            "https://album.link/s/4m2880jivSbbyEGAKfITCa",
        )

    def test_spotify_podcast_maps_to_podslink(self) -> None:
        self.assertEqual(
            canonical_release_hub_url("https://open.spotify.com/show/abc?si=tracking"),
            "https://pods.link/s/abc",
        )

    def test_apple_track_maps_to_songlink(self) -> None:
        self.assertEqual(
            canonical_release_hub_url(
                "https://music.apple.com/us/album/example/123?i=456"
            ),
            "https://song.link/i/456",
        )

    def test_existing_odesli_page_is_preserved(self) -> None:
        self.assertTrue(is_universal_release_url("https://song.link/s/track"))
        self.assertEqual(
            resolve_release_hub_url(
                "https://song.link/s/track?utm_source=telegram",
                {"spotify": "https://open.spotify.com/track/track"},
            ),
            "https://song.link/s/track",
        )

    def test_stale_spotify_page_url_is_repaired_from_links(self) -> None:
        self.assertEqual(
            resolve_release_hub_url(
                "https://open.spotify.com/track/track?si=old",
                {"spotify": "https://open.spotify.com/track/track?si=new"},
            ),
            "https://song.link/s/track",
        )

    def test_apple_track_without_spotify(self):
        expected = "https://song.link/i/1870259246"
        for path in (
            "us/song/title/1870259246",
            "ru/song/1870259246",
            "us/album/title/123?i=1870259246",
        ):
            for page in (None, expected):
                self.assertEqual(
                    resolve_release_hub_url(
                        page, {"appleMusic": "https://music.apple.com/" + path}
                    ),
                    expected,
                )
        self.assertIsNone(
            resolve_release_hub_url(
                None, {"appleMusic": "https://music.apple.com/us/album/title/123"}
            )
        )

    def test_existing_apple_hub_survives_spotify_enrichment(self) -> None:
        self.assertEqual(
            resolve_release_hub_url(
                None,
                {
                    "appleMusic": (
                        "https://music.apple.com/us/album/example/123?i=456"
                    ),
                    "spotify": "https://open.spotify.com/track/spotify-id",
                },
            ),
            "https://song.link/s/spotify-id",
        )
        self.assertEqual(
            resolve_release_hub_url(
                "https://song.link/i/456",
                {
                    "appleMusic": (
                        "https://music.apple.com/us/album/example/123?i=456"
                    ),
                    "spotify": "https://open.spotify.com/track/spotify-id",
                },
            ),
            "https://song.link/i/456",
        )

    def test_mismatched_spotify_type_cannot_create_release_hub(self) -> None:
        self.assertIsNone(
            resolve_release_hub_url(
                None,
                {"spotify": "https://open.spotify.com/track/not-an-album"},
                release_kind="album",
            )
        )

    def test_unsupported_source_does_not_create_broken_nested_url(self) -> None:
        self.assertIsNone(
            canonical_release_hub_url("https://soundcloud.com/artist/track")
        )


def test_every_youtube_link_form_gets_its_song_link_page():
    for url in (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ?si=share",
        "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=x",
        "https://youtube.com/shorts/dQw4w9WgXcQ",
    ):
        assert canonical_release_hub_url(url) == "https://song.link/y/dQw4w9WgXcQ"
    assert canonical_release_hub_url("https://www.youtube.com/watch?v=bad") is None


def test_apple_album_without_spotify_has_one_listen_button():
    from music_links_bot.cards.keyboards import _build_link_keyboard

    album = "https://music.apple.com/us/album/лето/1400943582?uo=4"
    hub = "https://album.link/i/1400943582"
    for page in (None, album, hub):
        keyboard = _build_link_keyboard(
            {"appleMusic": album}, release_kind="album", release_page_url=page
        )
        ((button,),) = keyboard.inline_keyboard
        assert button.text == "💿 Слушать альбом"
        assert button.url == hub
