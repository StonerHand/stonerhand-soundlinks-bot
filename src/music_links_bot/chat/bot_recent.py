from __future__ import annotations

import asyncio

from telegram import InlineKeyboardMarkup

from music_links_bot.core.i18n import get_text
from music_links_bot.editor.bot_builder import active_card_label
from music_links_bot.state.bot_history import load_history_items
from music_links_bot.state.bot_runtime import encode_callback
from music_links_bot.tg.telegram_buttons import (
    button as InlineKeyboardButton,
)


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
        dict.fromkeys(value for value in draft_ids[:10] if valid_state_id(value))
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
    rows = [
        [
            InlineKeyboardButton(
                active_card_label(draft, get_text(lang, "drafts_open"), max_length=56),
                callback_data=encode_callback("editor", "b", key),
            )
        ]
        for key, draft in drafts[:10]
    ]
    text = get_text(lang, "simple_last")
    if not rows:
        text += "\n" + get_text(lang, "drafts_empty")
        rows.append(
            [
                InlineKeyboardButton(
                    get_text(lang, "home_create"),
                    callback_data=encode_callback("menu", "create"),
                    style="primary",
                )
            ]
        )
    rows.append([_home_button(lang)])
    return text, InlineKeyboardMarkup(rows)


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
