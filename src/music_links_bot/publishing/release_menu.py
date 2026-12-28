"""Public release metadata only; personal editor state never enters shared panels."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from time import time

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from music_links_bot.core.i18n import get_text
from music_links_bot.core.url_utils import direct_platform_links
from music_links_bot.state.bot_storage import remember_bounded

PANEL_TTL = 180 * 24 * 3600


async def add_release_panel(
    keyboard, context, track, *, personal=False, inline=False, lang="ru"
):
    if not track.links or track.kind not in {"song", "album", "podcast"}:
        return keyboard
    payload = asdict(track)
    payload["links"] = direct_platform_links(track.links)
    token = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[
        :32
    ]
    bot_data = context.application.bot_data
    cache = bot_data.setdefault("release_panels", {})
    cached = cache.get(token)
    if cached is None or cached[0] <= time():
        kv = bot_data.get("kv_store")
        if kv is not None and not await kv.set_json(
            "release-panel:v1:" + token, payload, ttl_seconds=PANEL_TTL
        ):
            return keyboard
        remember_bounded(cache, token, (time() + PANEL_TTL, payload), max_size=500)
    label = get_text(lang, "release_panel_open")
    if personal:
        from music_links_bot.cards.keyboards import (
            CHANNEL_URL,
            _release_hub_button_label,
        )

        action = InlineKeyboardButton(
            _release_hub_button_label(track.kind, track.release_format),
            callback_data="release:open:" + token,
        )
        rest = [
            [b for b in row if not b.url or b.url == CHANNEL_URL]
            for row in keyboard.inline_keyboard
        ]
        # A permanent URL keeps archived posts playable after the menu expires.
        link = next(
            (
                b.url
                for row in keyboard.inline_keyboard
                for b in row
                if b.url and b.url != CHANNEL_URL
            ),
            None,
        )
        actions = [action]
        if link:
            from music_links_bot.core.i18n import resolve_lang

            actions.append(
                InlineKeyboardButton(
                    "Open link" if resolve_lang(None) == "en" else "По ссылке", url=link
                )
            )
        return InlineKeyboardMarkup([actions, *[row for row in rest if row]])
    if inline:
        username = getattr(context.bot, "username", None)
        if not username:
            return keyboard
        button = InlineKeyboardButton(
            label, url=f"https://t.me/{username}?start=release_{token}"
        )
    else:
        button = InlineKeyboardButton(label, callback_data="release:open:" + token)
    rows = [list(row) for row in keyboard.inline_keyboard]
    if rows and len(rows[-1]) == 1 and rows[-1][0].switch_inline_query is not None:
        rows[-1].append(button)
    else:
        rows.append([button])
    return InlineKeyboardMarkup(rows)
