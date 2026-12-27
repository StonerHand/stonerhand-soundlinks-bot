from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class ActionKind(str, Enum):
    NAVIGATION = "navigation"
    SETTING = "setting"
    INPUT = "input"
    DELIVERY = "delivery"
    DESTRUCTIVE = "destructive"


@dataclass(frozen=True, slots=True)
class ActionSpec:
    scope: str
    code: str
    name: str
    kind: ActionKind

    @property
    def mutating(self) -> bool:
        return self.kind is not ActionKind.NAVIGATION


# One semantic registry for callbacks rendered by the current UI. Dynamic
# actions (platform index, onboarding step and crate item index) are validated
# by the patterns below instead of being scattered through handlers.
ACTION_SPECS = tuple(
    ActionSpec(scope, code, name, kind)
    for scope, code, name, kind in (
        ("prefs", "reset", "reset_preferences", ActionKind.SETTING),
        ("prefs", "post_style", "post_style", ActionKind.SETTING),
        ("prefs", "inline_style", "inline_style", ActionKind.SETTING),
        ("prefs", "listen_mode", "listen_mode", ActionKind.SETTING),
        ("prefs", "collection_style", "collection_style", ActionKind.SETTING),
        ("prefs", "layout", "collection_layout", ActionKind.SETTING),
        ("prefs", "grouping", "collection_grouping", ActionKind.SETTING),
        ("prefs", "artwork", "artwork", ActionKind.SETTING),
        ("editor", "retry_review", "review_delivery", ActionKind.NAVIGATION),
        ("editor", "retry_self", "retry_self", ActionKind.DELIVERY),
        ("editor", "retry_channel", "retry_channel", ActionKind.DELIVERY),
        ("editor", "sv", "save_draft", ActionKind.SETTING),
        ("editor", "reset", "reset_confirmation", ActionKind.NAVIGATION),
        ("editor", "reset_yes", "reset_original", ActionKind.SETTING),
        ("menu", "postfilter", "library_filter", ActionKind.SETTING),
        ("menu", "postsearch", "library_search", ActionKind.INPUT),
        ("menu", "postsearch_clear", "clear_library_search", ActionKind.SETTING),
        ("editor", "why_tags", "tag_sources", ActionKind.NAVIGATION),
        ("editor", "hp", "pin_release_tags", ActionKind.SETTING),
        ("editor", "hr", "reset_release_tags", ActionKind.SETTING),
        ("editor", "ca", "clean_artwork", ActionKind.SETTING),
        ("editor", "cn", "native_artwork", ActionKind.SETTING),
        ("crate", "note", "release_note", ActionKind.INPUT),
        ("crate", "section", "release_section", ActionKind.INPUT),
        ("prefs", "defaults", "post_defaults", ActionKind.NAVIGATION),
        ("prefs", "collection", "collection_defaults", ActionKind.NAVIGATION),
        ("prefs", "open", "preferences", ActionKind.NAVIGATION),
        ("prefs", "language", "language", ActionKind.SETTING),
        ("prefs", "appearance", "appearance", ActionKind.SETTING),
        ("prefs", "tags", "tags", ActionKind.SETTING),
        ("editor", "ap", "appearance", ActionKind.NAVIGATION),
        ("editor", "tx", "text", ActionKind.NAVIGATION),
        ("editor", "tools", "tools", ActionKind.NAVIGATION),
        ("editor", "qt", "schedule_exact", ActionKind.DELIVERY),
        ("menu", "start", "home", ActionKind.NAVIGATION),
        ("menu", "create", "create", ActionKind.NAVIGATION),
        ("menu", "drafts", "drafts", ActionKind.NAVIGATION),
        ("menu", "library", "library", ActionKind.NAVIGATION),
        ("menu", "recent", "history", ActionKind.NAVIGATION),
        ("menu", "help", "help", ActionKind.NAVIGATION),
        ("menu", "guide", "guide", ActionKind.NAVIGATION),
        ("menu", "platforms", "services", ActionKind.NAVIGATION),
        ("menu", "demo", "demo", ActionKind.NAVIGATION),
        ("menu", "more", "more", ActionKind.NAVIGATION),
        ("menu", "privacy", "privacy", ActionKind.NAVIGATION),
        ("menu", "stats", "stats", ActionKind.NAVIGATION),
        ("editor", "b", "card", ActionKind.NAVIGATION),
        ("editor", "m", "settings", ActionKind.NAVIGATION),
        ("editor", "zs", "style", ActionKind.NAVIGATION),
        ("editor", "ls", "platforms", ActionKind.NAVIGATION),
        ("editor", "ts", "intro", ActionKind.NAVIGATION),
        ("editor", "hs", "hashtags", ActionKind.NAVIGATION),
        ("editor", "ht", "tag_options", ActionKind.NAVIGATION),
        ("editor", "pv", "preview", ActionKind.NAVIGATION),
        ("editor", "o", "actions", ActionKind.NAVIGATION),
        ("editor", "qs", "schedule", ActionKind.NAVIGATION),
        ("editor", "rs", "telegram_format", ActionKind.NAVIGATION),
        ("editor", "tp", "templates", ActionKind.NAVIGATION),
        ("editor", "f", "finish_settings", ActionKind.NAVIGATION),
        ("editor", "a", "another_release", ActionKind.NAVIGATION),
        ("editor", "z0", "minimal_style", ActionKind.SETTING),
        ("editor", "z1", "cover_style", ActionKind.SETTING),
        ("editor", "z2", "longread_style", ActionKind.SETTING),
        ("editor", "la", "all_platforms", ActionKind.SETTING),
        ("editor", "ha", "auto_hashtags", ActionKind.SETTING),
        ("editor", "hn", "no_hashtags", ActionKind.SETTING),
        ("editor", "t0", "remove_intro", ActionKind.SETTING),
        ("editor", "u", "undo_setting", ActionKind.SETTING),
        ("editor", "lp", "last_template", ActionKind.SETTING),
        ("editor", "ra", "telegram_format_auto", ActionKind.SETTING),
        ("editor", "rc", "telegram_format_classic", ActionKind.SETTING),
        ("editor", "ci", "custom_cover", ActionKind.INPUT),
        ("editor", "tn", "save_template", ActionKind.INPUT),
        ("editor", "cr", "reset_cover", ActionKind.SETTING),
        ("editor", "h", "toggle_hashtags_legacy", ActionKind.SETTING),
        ("editor", "q", "toggle_quote_legacy", ActionKind.SETTING),
        ("editor", "t", "toggle_text_legacy", ActionKind.SETTING),
        ("editor", "v", "toggle_preview_legacy", ActionKind.SETTING),
        ("editor", "l", "toggle_platforms_legacy", ActionKind.SETTING),
        ("editor", "z", "cycle_style_legacy", ActionKind.SETTING),
        ("editor", "ti", "write_intro", ActionKind.INPUT),
        ("editor", "hi", "write_hashtags", ActionKind.INPUT),
        ("editor", "qi", "custom_schedule", ActionKind.INPUT),
        ("editor", "q1", "schedule_hour", ActionKind.DELIVERY),
        ("editor", "q3", "schedule_three_hours_legacy", ActionKind.DELIVERY),
        ("editor", "qe", "schedule_evening", ActionKind.DELIVERY),
        ("editor", "qd", "schedule_tomorrow", ActionKind.DELIVERY),
        ("editor", "p", "publish_confirmation", ActionKind.NAVIGATION),
        ("editor", "pc", "publish", ActionKind.DELIVERY),
        ("editor", "un", "unpublish", ActionKind.DESTRUCTIVE),
        ("editor", "r", "repeat_publish", ActionKind.DELIVERY),
        ("editor", "x", "replace_publish", ActionKind.DELIVERY),
        ("editor", "s", "send_self", ActionKind.DELIVERY),
        ("editor", "c", "add_to_crate", ActionKind.SETTING),
        ("editor", "d", "delete_confirmation", ActionKind.NAVIGATION),
        ("editor", "dc", "delete", ActionKind.DESTRUCTIVE),
        ("editor", "du", "restore", ActionKind.SETTING),
        ("input", "new", "new_post", ActionKind.DELIVERY),
        ("input", "add", "add_links", ActionKind.DELIVERY),
        ("input", "back", "continue_input", ActionKind.NAVIGATION),
        ("input", "cancel", "cancel_input", ActionKind.NAVIGATION),
        ("crate", "add", "add_links", ActionKind.INPUT),
        ("crate", "replace", "replace_item", ActionKind.INPUT),
        ("crate", "open", "open_crate", ActionKind.NAVIGATION),
        ("crate", "preview", "crate_preview", ActionKind.NAVIGATION),
        ("crate", "style", "crate_style", ActionKind.NAVIGATION),
        ("crate", "more", "crate_more", ActionKind.NAVIGATION),
        ("crate", "publish", "publish_crate", ActionKind.DELIVERY),
        ("crate", "select", "select_item", ActionKind.NAVIGATION),
        ("crate", "rename", "rename_crate", ActionKind.INPUT),
        ("crate", "up", "move_up", ActionKind.SETTING),
        ("crate", "down", "move_down", ActionKind.SETTING),
        ("crate", "remove", "remove_item", ActionKind.DESTRUCTIVE),
        ("crate", "undo", "undo_crate", ActionKind.SETTING),
        ("crate", "clear", "clear_confirmation", ActionKind.NAVIGATION),
        ("crate", "clear_confirm", "clear", ActionKind.DESTRUCTIVE),
        ("crate", "clear_cancel", "cancel_clear", ActionKind.NAVIGATION),
        ("retry", "last", "retry", ActionKind.DELIVERY),
        ("retry", "failed", "retry_failed", ActionKind.DELIVERY),
        ("retry", "replace", "replace_failed_source", ActionKind.INPUT),
        ("select", "pick", "pick_search_result", ActionKind.NAVIGATION),
        ("noop", "busy", "busy", ActionKind.NAVIGATION),
        ("progress", "cancel", "cancel_search", ActionKind.DESTRUCTIVE),
        ("privacy", "confirm", "confirm_delete_data", ActionKind.NAVIGATION),
        ("privacy", "delete", "delete_data", ActionKind.DESTRUCTIVE),
        ("queue", "open", "open_queue", ActionKind.NAVIGATION),
        ("queue", "cancel", "cancel_queued_post", ActionKind.DESTRUCTIVE),
        ("queue", "retry", "review_queued_post", ActionKind.NAVIGATION),
        ("queue", "retry_confirm", "retry_queued_post", ActionKind.DELIVERY),
        ("queue", "cancel_confirm", "cancel_queued_post", ActionKind.DESTRUCTIVE),
        ("playlist", "import", "import_playlist", ActionKind.DELIVERY),
    )
)

ACTION_REGISTRY = {(spec.scope, spec.code): spec for spec in ACTION_SPECS}
_DYNAMIC_ACTIONS = (
    re.compile(r"^menu:onboard(?:[123]|done)$"),
    re.compile(r"^editor:l\d+$"),
    re.compile(r"^editor:hg[0-9a-f]{8}$"),
    re.compile(r"^editor:t[ad]\d+$"),
)


def action_spec(scope: str, code: str) -> ActionSpec | None:
    spec = ACTION_REGISTRY.get((scope, code))
    if spec is not None:
        return spec
    value = f"{scope}:{code}"
    if any(pattern.fullmatch(value) for pattern in _DYNAMIC_ACTIONS):
        kind = ActionKind.SETTING if scope == "editor" else ActionKind.NAVIGATION
        return ActionSpec(scope, code, value, kind)
    return None
