from __future__ import annotations

import asyncio
import time
from html import escape

from telegram import InlineKeyboardMarkup

from music_links_bot.core.config import is_owner
from music_links_bot.core.human_time import human_date, human_datetime
from music_links_bot.core.i18n import get_text
from music_links_bot.editor.bot_builder import active_card_label
from music_links_bot.publishing.publish_queue import QueueStorageError, load_jobs
from music_links_bot.state.bot_history import load_history_items
from music_links_bot.state.bot_runtime import encode_callback
from music_links_bot.tg.telegram_buttons import (
    button as InlineKeyboardButton,
    disabled_button,
)

PAGE_SIZE = 6
EXPIRY_WARNING_SECONDS = 2 * 86400
STATUS_ICONS = {
    "draft_editable": "📝",
    "draft_scheduled": "🕒",
    "draft_sending": "⏳",
    "draft_uncertain": "⚠️",
    "draft_queue_unknown": "🕒",
    "draft_published": "✅",
}


def _page(items: list, page: int):
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    return items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE], page, pages


def _navigation(rows: list, *, lang: str, action: str, page: int, pages: int) -> None:
    navigation = []
    for target, key in ((page - 1, "queue_previous"), (page + 1, "queue_next")):
        if 0 <= target < pages:
            navigation.append(
                InlineKeyboardButton(
                    get_text(lang, key),
                    callback_data=encode_callback("menu", action, str(target)),
                )
            )
    if navigation:
        rows.append(navigation)
    rows.append([_home_button(lang)])


async def render_drafts_view(
    context,
    *,
    user_id: int,
    lang: str,
    draft_ids: list[str],
    load_draft,
    page: int = 0,
    filter_by: str = "all",
    search: str = "",
    load_many=None,
) -> tuple[str, InlineKeyboardMarkup]:
    from music_links_bot.state.bot_storage import valid_state_id

    ids = list(
        dict.fromkeys(value for value in draft_ids[:60] if valid_state_id(value))
    )
    values = (
        await load_many(context, ids)
        if load_many
        else await asyncio.gather(*(load_draft(context, draft_id) for draft_id in ids))
    )
    drafts = [
        (key, draft)
        for key, draft in zip(ids, values, strict=True)
        if isinstance(draft, dict)
        and isinstance(draft.get("item"), dict)
        and not draft.get("deleted_at")
        and draft.get("chat_id") == user_id
    ]
    queued = {}
    queue_available = True
    if is_owner(context, user_id):
        try:
            queued = {
                str(job.get("draft", {}).get("editor_draft_id")): job
                for job in await load_jobs(context)
                if isinstance(job.get("draft"), dict)
                and job["draft"].get("chat_id") == user_id
            }
        except QueueStorageError:
            queue_available = False

    def status(key, draft):
        job = queued.get(key)
        if job:
            return {
                "processing": "draft_sending",
                "delivering": "draft_sending",
                "uncertain": "draft_uncertain",
            }.get(job.get("status"), "draft_scheduled")
        if draft.get("scheduled_at") and not queue_available:
            return "draft_queue_unknown"
        return "draft_published" if draft.get("published_at") else "draft_editable"

    def matches(key, draft):
        state = status(key, draft)
        category = (
            "draft"
            if state == "draft_editable"
            else "published"
            if state == "draft_published"
            else "scheduled"
        )
        return (
            filter_by == "all"
            or category == filter_by
            or (filter_by == "saved" and draft.get("saved_at"))
        ) and search.casefold() in (
            str(draft["item"].get("artist", ""))
            + " "
            + str(draft["item"].get("title", ""))
        ).casefold()

    drafts = [(key, draft) for key, draft in drafts if matches(key, draft)]
    drafts.sort(
        key=lambda pair: (
            bool(pair[1].get("saved_at")),
            int(pair[1].get("saved_at") or pair[1].get("created_at") or 0),
        ),
        reverse=True,
    )
    visible, page, pages = _page(drafts, page)
    heading = get_text(lang, "drafts_title")
    if pages > 1:
        heading += f" · {page + 1}/{pages}"
    lines = [heading]
    if search:
        lines.append("🔎 " + escape(search))
    lines.append(
        "<i>" + get_text(lang, "posts_hint" if visible else "posts_no_match") + "</i>"
        if visible or filter_by != "all" or search
        else get_text(lang, "drafts_empty")
    )
    rows = [
        [
            disabled_button("✓ " + get_text(lang, "posts_" + key))
            if key == filter_by
            else InlineKeyboardButton(
                get_text(lang, "posts_" + key),
                callback_data=encode_callback("menu", "postfilter", key),
            )
            for key in ("all", "draft", "scheduled", "published", "saved")
        ]
    ]
    zone = str(context.application.bot_data.get("timezone_name") or "Europe/Moscow")
    now = time.time()
    for draft_id, draft in visible:
        state = status(draft_id, draft)
        moment = (
            queued.get(draft_id, {}).get("publish_at")
            if state == "draft_scheduled"
            else draft.get("published_at") or draft.get("created_at")
        )
        when = (
            human_date(moment, timezone_name=zone, lang=lang)
            if isinstance(moment, (int, float))
            else ""
        )
        if state == "draft_scheduled" and isinstance(moment, (int, float)):
            when = human_datetime(moment, timezone_name=zone, lang=lang)
        expires_at = draft.get("expires_at")
        if (
            not draft.get("saved_at")
            and isinstance(expires_at, (int, float))
            and 0 < expires_at - now < EXPIRY_WARNING_SECONDS
        ):
            when = "⏳ " + get_text(lang, "posts_expiring")
        icon = "🔖" if draft.get("saved_at") else STATUS_ICONS.get(state, "📝")
        label = f"{icon} " + active_card_label(
            draft, get_text(lang, "drafts_open"), max_length=32
        )
        if when:
            label += f" · {when}"
        rows.append(
            [
                InlineKeyboardButton(
                    label, callback_data=encode_callback("editor", "b", draft_id)
                )
            ]
        )
    if not visible:
        rows.append(
            [
                InlineKeyboardButton(
                    get_text(lang, "home_create"),
                    callback_data=encode_callback("menu", "create"),
                    style="primary",
                )
            ]
        )
    search_row = [
        InlineKeyboardButton(
            get_text(lang, "posts_search"),
            callback_data=encode_callback("menu", "postsearch"),
        )
    ]
    if search:
        search_row.append(
            InlineKeyboardButton(
                get_text(lang, "posts_search_clear"),
                callback_data=encode_callback("menu", "postsearch_clear"),
            )
        )
    rows.append(search_row)
    _navigation(rows, lang=lang, action="drafts", page=page, pages=pages)
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def render_search_view(
    context, *, user_id: int, lang: str
) -> tuple[str, InlineKeyboardMarkup]:
    """Search screen: type a query, or reopen one of the latest releases."""
    history = (await load_history_items(context, user_id))[:5]
    lines = [get_text(lang, "posts_search_title")]
    rows = []
    if history:
        lines.extend(["", get_text(lang, "posts_recent_title")])
        rows.extend(
            [
                InlineKeyboardButton(
                    "🔁 " + active_card_label({"item": item}, "—", max_length=40),
                    switch_inline_query_current_chat=str(item.get("source_url") or "")[
                        :256
                    ],
                )
            ]
            for item in history
            if item.get("source_url")
        )
    rows.append(
        [
            InlineKeyboardButton(
                get_text(lang, "library_back"),
                callback_data=encode_callback("menu", "drafts"),
            )
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _home_button(lang: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        get_text(lang, "home_back"), callback_data=encode_callback("menu", "start")
    )
