from __future__ import annotations

import re
from enum import Enum

from music_links_bot.core.constants import PLATFORM_LABELS
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.release_presentation import PRESET_ORDER, apply_preset
from music_links_bot.core.text_utils import normalize_hashtag
from music_links_bot.core.url_utils import is_platform_destination_url
from music_links_bot.tg.telegram_text import (
    MAX_INTRO_LENGTH,
)

MAX_CRATE_TITLE_LENGTH = 72
MAX_CUSTOM_TAGS = 5
MAX_SELECTED_PLATFORMS = 6
PENDING_INPUT_TTL_SECONDS = 15 * 60


class BuilderScreen(str, Enum):
    MAIN = "main"
    APPEARANCE = "appearance"
    TEXT = "text"
    PLATFORMS = "platforms"
    INTRO = "intro"
    HASHTAGS = "hashtags"
    PREVIEW = "preview"
    ACTIONS = "actions"


SCREEN_ACTIONS = {
    "m": BuilderScreen.MAIN,
    "ap": BuilderScreen.APPEARANCE,
    "tx": BuilderScreen.TEXT,
    # Style, format and artwork all live on the single "Вид" screen now; the
    # old callbacks stay valid for keyboards already sent.
    "zs": BuilderScreen.APPEARANCE,
    "ls": BuilderScreen.PLATFORMS,
    "ts": BuilderScreen.INTRO,
    "hs": BuilderScreen.HASHTAGS,
    "ht": BuilderScreen.HASHTAGS,
    "pv": BuilderScreen.PREVIEW,
    "o": BuilderScreen.ACTIONS,
    "rs": BuilderScreen.APPEARANCE,
}


def builder_screen(action: str) -> BuilderScreen | None:
    return SCREEN_ACTIONS.get(action)


def active_card_label(draft: dict, fallback: str, *, max_length: int = 42) -> str:
    item = draft.get("item") if isinstance(draft, dict) else None
    if not isinstance(item, dict):
        return fallback
    artist = str(item.get("artist") or "").strip()
    title = str(item.get("title") or "").strip()
    value = " — ".join(part for part in (artist, title) if part) or fallback
    if len(value) <= max_length:
        return value
    return value[: max(1, max_length - 1)].rstrip() + "…"


def available_platforms(track: TrackMatch, platform_order: list[str]) -> list[str]:
    return [
        key
        for key in platform_order
        if key in PLATFORM_LABELS
        and is_platform_destination_url(key, track.links.get(key))
    ][:MAX_SELECTED_PLATFORMS]


def selected_platforms(
    draft: dict, track: TrackMatch, platform_order: list[str]
) -> list[str]:
    available = available_platforms(track, platform_order)
    stored = draft.get("platforms")
    if not isinstance(stored, list):
        from music_links_bot.providers.release_hubs import resolve_release_hub_url

        return (
            []
            if resolve_release_hub_url(
                track.page_url, track.links, release_kind=track.kind
            )
            else available
        )
    return [key for key in stored if key in available]


def toggle_platform(
    draft: dict, track: TrackMatch, platform_order: list[str], index: int
) -> list[str]:
    available = available_platforms(track, platform_order)
    if not 0 <= index < len(available):
        return selected_platforms(draft, track, platform_order)
    current = selected_platforms(draft, track, platform_order)
    key = available[index]
    if key in current:
        current.remove(key)
    else:
        current.append(key)
        current.sort(key=available.index)
    draft["platforms"] = current
    return current


def select_all_platforms(
    draft: dict, track: TrackMatch, platform_order: list[str]
) -> list[str]:
    selection = available_platforms(track, platform_order)
    draft["platforms"] = selection
    return selection


def select_preset(draft: dict, index: int) -> str:
    if not 0 <= index < len(PRESET_ORDER):
        index = 1
    return apply_preset(draft, PRESET_ORDER[index])


def apply_intro_html(
    draft: dict,
    value: str,
    *,
    visible_length: int,
    max_length: int,
    truncated: bool = False,
) -> str:
    clean = str(value or "").strip()
    draft["prefix"] = f"<blockquote>{clean}</blockquote>\n\n" if clean else ""
    draft["quote"] = bool(clean)
    draft["intro_length"] = max(0, int(visible_length))
    draft["intro_limit"] = max(0, min(MAX_INTRO_LENGTH, int(max_length)))
    draft["intro_truncated"] = bool(truncated)
    return clean


def remove_intro(draft: dict) -> None:
    draft["prefix"] = ""
    draft["quote"] = False
    draft["intro_length"] = 0
    draft["intro_truncated"] = False


def parse_custom_tags(value: str) -> list[str]:
    tags: list[str] = []
    for token in re.split(r"[\s,;]+", str(value or "")):
        tag = normalize_hashtag(token)
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= MAX_CUSTOM_TAGS:
            break
    return tags


def use_auto_tags(draft: dict) -> None:
    draft.pop("custom_tags", None)
    draft["hashtags"] = True


def remove_tags(draft: dict) -> None:
    draft["custom_tags"] = []
    draft["hashtags"] = False


def normalize_crate_title(value: str) -> str:
    return " ".join(str(value or "").split())[:MAX_CRATE_TITLE_LENGTH].strip()
