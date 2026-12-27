from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, TypedDict, cast

from music_links_bot.core.constants import PLATFORM_LABELS
from music_links_bot.core.metadata_cleaning import clean_spotify_metadata_title
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.release_presentation import normalize_preset
from music_links_bot.core.url_utils import (
    canonical_platform_key,
    is_direct_platform_url,
    is_platform_destination_url,
)

CURRENT_DRAFT_VERSION = 5
MAX_TRACK_FIELD_LENGTH = 512
MAX_TRACK_URL_LENGTH = 2_048
MAX_TRACK_LINKS = 16


def _safe_int(value: object, *, default: int = 0) -> int:
    try:
        return int(cast(Any, value))
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    clean = value.strip()[:MAX_TRACK_URL_LENGTH]
    if not is_direct_platform_url(clean):
        return None
    return clean


def _normalize_track_item(value: dict) -> DraftTrackItem:
    """Keep durable drafts compatible with the strict TrackMatch constructor."""
    links: dict[str, str] = {}
    raw_links = value.get("links")
    if isinstance(raw_links, dict):
        for raw_key, raw_url in raw_links.items():
            key = canonical_platform_key(raw_key)
            url = _safe_http_url(raw_url)
            if not key or url is None or not is_platform_destination_url(key, url):
                continue
            links[key] = url
            if len(links) >= MAX_TRACK_LINKS:
                break

    item: dict[str, Any] = {
        "title": clean_spotify_metadata_title(value.get("title"))[
            :MAX_TRACK_FIELD_LENGTH
        ],
        "artist": str(value.get("artist") or "").strip()[:MAX_TRACK_FIELD_LENGTH],
        "links": links,
        "kind": str(value.get("kind") or "song").strip()[:32] or "song",
    }
    for key in ("page_url", "thumbnail_url"):
        url = _safe_http_url(value.get(key))
        if url is not None:
            item[key] = url
    for key, limit in (
        ("release_year", 16),
        ("release_format", 64),
        ("genre", 128),
        ("album_title", 512),
    ):
        raw = value.get(key)
        if raw is None:
            continue
        clean = str(raw).strip()[:limit]
        if clean:
            item[key] = clean
    from music_links_bot.core.metadata_cleaning import positive_track_count

    if count := positive_track_count(value.get("track_count")):
        item["track_count"] = count
        from music_links_bot.core.models import album_titles

        if item["kind"] == "album" and (
            titles := album_titles(value.get("track_titles"), count)
        ):
            item["track_titles"] = titles
    from music_links_bot.core.release_metadata import duration_ms, metadata_url

    for key, kind in (("album_url", "album"), ("artist_url", "artist")):
        if url := metadata_url(value.get(key), kind):
            item[key] = url
    if duration := duration_ms(value.get("duration_ms")):
        item["duration_ms"] = duration
    return cast(DraftTrackItem, item)


class DraftTrackItem(TypedDict, total=False):
    title: str
    artist: str
    links: dict[str, str]
    page_url: str | None
    kind: str
    release_format: str | None
    release_year: str | None
    thumbnail_url: str | None
    album_title: str | None
    track_titles: list[str]
    track_count: int | None
    album_url: str | None
    artist_url: str | None
    duration_ms: int | None
    genre: str | None


class DraftUndoState(TypedDict, total=False):
    expires_at: int
    values: dict[str, Any]


class TrackDraft(TypedDict, total=False):
    """Durable editor state shared by callbacks, queue and publications."""

    revision: int
    expires_at: int
    saved_at: int
    sent_at: int
    original_state: dict[str, Any]
    collection_items: list[DraftTrackItem]
    v: int
    type: str
    item: DraftTrackItem
    prefix: str
    hashtags: bool
    custom_tags: list[str]
    quote: bool
    large_preview: bool
    as_photo: bool
    chat_id: int
    lang: str
    search_query: str
    can_publish: bool
    preset: str
    publication_mode: str
    post_style: str
    listen_mode: str
    delivery_mode: str
    custom_cover_file_id: str
    custom_cover_unique_id: str
    source_audio_file_id: str
    source_audio_unique_id: str
    source_audio_duration: int
    platforms: list[str]
    channel_template_applied: bool
    in_crate: bool
    crate_count: int
    deleted_at: int
    duplicate_record: dict[str, Any]
    undo_state: DraftUndoState
    undo_stack: list[DraftUndoState]
    created_at: int
    editor_draft_id: str
    scheduled_at: int
    published_at: int
    intro_length: int
    intro_limit: int
    intro_truncated: bool
    last_template_available: bool
    last_template_applied: bool
    last_template: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PreparedPublicationDraft:
    """Validated snapshot used after the mutable editor boundary."""

    data: TrackDraft
    track: TrackMatch


def prepare_publication_draft(value: object) -> PreparedPublicationDraft | None:
    """Normalize current and legacy queue payloads before Telegram delivery."""
    if not isinstance(value, dict):
        return None
    candidate = dict(value)
    candidate.setdefault("type", "track")
    candidate.setdefault("v", CURRENT_DRAFT_VERSION)
    normalized = normalize_track_draft(candidate)
    if normalized is None:
        return None
    # Older cover drafts used a provider link preview. Use the same photo
    # delivery for saved drafts and scheduled posts as for new cover cards.
    if (
        candidate.get("preset") == "cover"
        and normalized.get("publication_mode") != "longread"
        and not normalized.get("collection_items")
        and normalized["item"].get("kind", "song") in {"song", "album"}
        and (
            normalized.get("custom_cover_file_id")
            or normalized["item"].get("thumbnail_url")
        )
    ):
        normalized["as_photo"] = True
    try:
        track = TrackMatch(**normalized["item"])
    except (KeyError, TypeError, ValueError):
        return None
    return PreparedPublicationDraft(data=normalized, track=track)


def new_track_draft(
    track: TrackMatch,
    *,
    chat_id: int,
    lang: str,
    prefix: str = "",
    can_publish: bool = False,
    search_query: str = "",
) -> TrackDraft:
    from music_links_bot.core.release_preferences import use_clean_artwork

    return {
        "v": CURRENT_DRAFT_VERSION,
        "type": "track",
        "item": _normalize_track_item(asdict(track)),
        "prefix": prefix,
        "hashtags": True,
        "quote": bool(prefix),
        "large_preview": True,
        "as_photo": use_clean_artwork(track),
        "chat_id": int(chat_id),
        "lang": "en" if lang == "en" else "ru",
        "search_query": search_query.strip()[:120],
        "can_publish": bool(can_publish),
        "preset": "cover",
        "publication_mode": "card",
        "delivery_mode": "auto",
        "intro_length": 0,
        "intro_limit": 0,
        "intro_truncated": False,
        "created_at": int(time.time()),
    }


def normalize_track_draft(value: object) -> TrackDraft | None:
    """Upgrade a stored draft without discarding newer optional fields."""
    if not isinstance(value, dict) or value.get("type") != "track":
        return None
    item = value.get("item")
    if not isinstance(item, dict):
        return None
    required = ("title", "artist", "links")
    if any(key not in item for key in required) or not isinstance(
        item.get("links"), dict
    ):
        return None

    draft: dict[str, Any] = dict(value)
    draft["v"] = CURRENT_DRAFT_VERSION
    draft["type"] = "track"
    draft["item"] = _normalize_track_item(item)
    draft["prefix"] = str(value.get("prefix") or "")[:3500]
    draft["hashtags"] = bool(value.get("hashtags", True))
    draft["quote"] = bool(value.get("quote", bool(draft["prefix"])))
    draft["large_preview"] = bool(value.get("large_preview", True))
    draft["as_photo"] = bool(value.get("as_photo", False))
    draft["lang"] = "en" if value.get("lang") == "en" else "ru"
    draft["search_query"] = str(value.get("search_query") or "")[:120]
    draft["can_publish"] = bool(value.get("can_publish", False))
    draft["preset"] = normalize_preset(value.get("preset"), value)
    draft["publication_mode"] = (
        "longread" if value.get("publication_mode") == "longread" else "card"
    )
    draft["delivery_mode"] = (
        "classic" if value.get("delivery_mode") == "classic" else "auto"
    )
    for field in (
        "custom_cover_file_id",
        "custom_cover_unique_id",
        "source_audio_file_id",
        "source_audio_unique_id",
    ):
        stored_value = value.get(field)
        if isinstance(stored_value, str) and stored_value:
            draft[field] = stored_value[:512]
        else:
            draft.pop(field, None)
    draft["source_audio_duration"] = max(
        0, _safe_int(value.get("source_audio_duration"))
    )
    draft["created_at"] = _safe_int(
        value.get("created_at"),
        default=int(time.time()),
    )
    draft["intro_length"] = max(0, _safe_int(value.get("intro_length")))
    draft["intro_limit"] = max(0, _safe_int(value.get("intro_limit")))
    draft["intro_truncated"] = bool(value.get("intro_truncated", False))
    draft["last_template_available"] = bool(value.get("last_template_available", False))
    draft["last_template_applied"] = bool(value.get("last_template_applied", False))
    last_template = value.get("last_template")
    if isinstance(last_template, dict):
        draft["last_template"] = dict(last_template)
    else:
        draft.pop("last_template", None)
    platforms = value.get("platforms")
    if isinstance(platforms, list):
        selected = [
            key
            for key in platforms[:6]
            if isinstance(key, str) and key in PLATFORM_LABELS
        ]
        draft["platforms"] = selected
    undo_state = value.get("undo_state")
    if isinstance(undo_state, dict):
        draft["undo_state"] = dict(undo_state)
    else:
        draft.pop("undo_state", None)
    undo_stack = value.get("undo_stack")
    if isinstance(undo_stack, list):
        draft["undo_stack"] = [
            dict(state) for state in undo_stack[-5:] if isinstance(state, dict)
        ]
    else:
        draft.pop("undo_stack", None)
    return cast(TrackDraft, draft)


EDITABLE_FIELDS = (
    "prefix",
    "quote",
    "hashtags",
    "custom_tags",
    "tag_options",
    "platforms",
    "preset",
    "large_preview",
    "as_photo",
    "publication_mode",
    "delivery_mode",
    "custom_cover_file_id",
    "custom_cover_unique_id",
)


def setting_snapshot(draft: dict) -> dict:
    return {key: deepcopy(draft.get(key)) for key in EDITABLE_FIELDS}
