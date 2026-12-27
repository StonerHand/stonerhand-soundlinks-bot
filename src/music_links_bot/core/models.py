from __future__ import annotations

from dataclasses import dataclass, field

from music_links_bot.core.metadata_cleaning import (
    clean_spotify_metadata_title,
    infer_release_format,
    positive_track_count,
)


def album_titles(values: object, count: int | None) -> list[str]:
    if (
        not isinstance(values, list)
        or not count
        or len(values) != count
        or count > 100
        or not all(isinstance(v, str) and v.strip() and len(v) <= 512 for v in values)
    ):
        return []
    return [" ".join(v.split()) for v in values]


@dataclass(slots=True)
class TrackMatch:
    title: str
    artist: str
    links: dict[str, str]
    page_url: str | None = None
    release_year: str | None = None
    kind: str = "song"
    release_format: str | None = None
    thumbnail_url: str | None = None
    genre: str | None = None
    album_title: str | None = None
    track_count: int | None = None
    album_url: str | None = None
    artist_url: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    upc: str | None = None
    hub_unavailable: bool = False
    track_titles: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Spotify's public metadata sometimes returns an SEO page title such
        # as "Release - Album by Artist | Spotify". Keep that provider copy
        # out of every downstream surface, including restored legacy drafts.
        if self.kind == "album":
            self.release_format = (
                infer_release_format(self.title, self.release_format)
                or self.release_format
            )
        self.track_count = positive_track_count(self.track_count)
        self.track_titles = (
            album_titles(self.track_titles, self.track_count)
            if self.kind == "album"
            else []
        )
        from music_links_bot.core.release_metadata import duration_ms, metadata_url

        self.album_url = metadata_url(self.album_url, "album")
        self.artist_url = metadata_url(self.artist_url, "artist")
        self.duration_ms = duration_ms(self.duration_ms)
        self.title = clean_spotify_metadata_title(
            self.title,
            artist=self.artist,
            spotify_source=bool(self.links.get("spotify")),
        )


@dataclass(slots=True)
class VideoMatch:
    title: str
    author: str
    url: str
    thumbnail_url: str | None = None


@dataclass(slots=True)
class TitleMatch:
    """A film or series page on a streaming service, shown as its own card."""

    title: str
    url: str
    watch_url: str
    kind: str = "series"
    year: int | None = None
    seasons: int | None = None
    genre: str = ""
    rating: str = ""
    image_url: str | None = None
    trailer_url: str | None = None
    soundtrack_url: str | None = None
    service: str = "Netflix"


@dataclass(slots=True)
class RadioMatch:
    title: str
    station: str
    url: str


@dataclass(slots=True)
class PlaylistMatch:
    title: str
    platform: str
    url: str
    track_urls: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ArtistMatch:
    title: str
    platform: str
    url: str
