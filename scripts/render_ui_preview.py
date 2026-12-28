"""Render a local, offline review from the actual Telegram text and keyboards."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace

from telegram import InlineKeyboardMarkup

from music_links_bot.cards.formatter import (
    format_collection_message,
    format_track_message,
    format_video_message,
)
from music_links_bot.cards.keyboards import (
    _build_collection_keyboard,
    _build_link_keyboard,
    _build_youtube_keyboard,
)
from music_links_bot.chat.bot_preferences import preferences_view
from music_links_bot.chat.bot_recent import render_drafts_view
from music_links_bot.chat.bot_ui import (
    build_create_keyboard,
    build_error_keyboard,
    build_home_text,
    build_start_keyboard,
    editor_hashtag_rows,
)
from music_links_bot.chat.crate_view import render_crate
from music_links_bot.core.draft_model import new_track_draft
from music_links_bot.core.i18n import get_text
from music_links_bot.core.models import TrackMatch, VideoMatch
from music_links_bot.editor.bot_workspace import tag_explanation
from music_links_bot.editor.editor_view import render_track_draft
from music_links_bot.state.bot_runtime import UserSession

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/ui-preview"


def action(b):
    if b.callback_data:
        return b.callback_data
    if b.api_kwargs.get("disabled") is not None:
        return "disabled"
    if b.switch_inline_query_current_chat is not None:
        return "sample"
    return "external"


def screen(text, keyboard, *, art=False):
    return {
        "text": text,
        "art": art,
        "rows": [
            [
                {
                    "label": b.text,
                    "action": action(b),
                    "style": b.style or "neutral",
                }
                for b in row
            ]
            for row in keyboard.inline_keyboard
        ],
    }


async def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    track = TrackMatch(
        artist="Sleep",
        title="Dopesmoker",
        links={
            "spotify": "https://open.spotify.com/track/example",
            "appleMusic": "https://music.apple.com/us/album/example/1",
        },
        page_url="https://song.link/example",
        thumbnail_url="https://example.com/artwork.png",
    )
    context = SimpleNamespace(
        application=SimpleNamespace(
            bot_data={"admin_chat_id": 7, "timezone_name": "Europe/Moscow"}
        )
    )
    draft = new_track_draft(track, chat_id=7, lang="ru", can_publish=True)
    draft["prefix"] = "<blockquote>Медленно, тяжело, на повторе.</blockquote>\n\n"
    draft["quote"] = True
    draft["revision"] = 1
    screens = {
        "welcome": screen(
            build_home_text(lang="ru", first_visit=True),
            build_start_keyboard(None, lang="ru", show_example=True),
            art=True,
        ),
        "home": screen(
            build_home_text(lang="ru", first_name="Артём"),
            build_start_keyboard(
                None,
                lang="ru",
                crate_count=3,
                is_admin=True,
                active_draft_id="demo",
                active_draft_label="Sleep — Dopesmoker",
            ),
        ),
        "intro_input": screen(
            get_text("ru", "ed_intro_prompt").format(limit=3000),
            InlineKeyboardMarkup([]),
        ),
        "create": screen(
            get_text("ru", "create_prompt"), build_create_keyboard(lang="ru")
        ),
        "card": screen(*render_track_draft(draft, context, draft_id="demo")),
        "editor": screen(
            *render_track_draft(draft, context, draft_id="demo", settings=True)
        ),
        "settings": screen(
            *preferences_view(UserSession(user_id=7), lang="ru", is_admin=True)
        ),
        "error": screen(
            "<b>Релиз пока не найден</b>\n\nЗапрос: Sleep — Dopesmoker\nПопробуй уточнить название или пришли ссылку.",
            build_error_keyboard(
                None, lang="ru", recovery="change", search_query="Sleep — Dopesmoker"
            ),
        ),
    }
    screens["tags"] = screen(
        get_text("ru", "ed_hashtags_title"),
        InlineKeyboardMarkup(editor_hashtag_rows("demo", draft)),
    )
    screens["preview"] = screen(*render_track_draft(draft, context))
    demo_drafts = {}
    for index in range(8):
        item = new_track_draft(track, chat_id=7, lang="ru")
        item["item"]["title"] = (
            "Dopesmoker"
            if index == 0
            else f"Live session {index} — A Very Long Release Title for a Narrow Screen"
        )
        item["expires_at"] = int(item["created_at"]) + 7 * 86400
        if index == 0:
            item["saved_at"] = item["created_at"]
            item["expires_at"] += 83 * 86400
        if index == 1:
            item["published_at"] = item["created_at"]
        demo_drafts[str(index)] = item
    context.application.bot_data["bot_history"] = {
        7: [
            {**item["item"], "source_url": "https://song.link/example"}
            for item in demo_drafts.values()
        ]
    }

    async def load(_context, draft_id):
        return demo_drafts.get(draft_id)

    for page in (0, 1):
        screens[f"drafts{page}"] = screen(
            *await render_drafts_view(
                context,
                user_id=7,
                lang="ru",
                draft_ids=list(demo_drafts),
                load_draft=load,
                page=page,
            )
        )
    screens["library"] = screens["drafts0"]
    screens["tag_explanation"] = screen(
        tag_explanation(draft, track, "ru"),
        InlineKeyboardMarkup(editor_hashtag_rows("demo", draft)),
    )
    items = [
        {
            "item": {
                "artist": artist,
                "title": title,
                "links": {"spotify": f"https://open.spotify.com/track/{index}"},
                "thumbnail_url": f"https://example.com/artwork-{index}.png",
            }
        }
        for index, (artist, title) in enumerate(
            (
                ("Sleep", "Dopesmoker"),
                ("Kyuss", "Green Machine"),
                ("Deftones", "Rickets"),
            ),
            start=1,
        )
    ]
    screens["collection"] = screen(
        *render_crate(items, lang="ru", title="Тяжёлый вечер")
    )
    screens["collection_item"] = screen(
        *render_crate(items, lang="ru", title="Тяжёлый вечер", selected_index=1)
    )
    soundtrack = TrackMatch(
        title="Scott Pilgrim vs. the World (Original Motion Picture Soundtrack)",
        artist="Various Artists",
        kind="album",
        release_format="soundtrack",
        release_year="2010",
        track_count=19,
        links={"spotify": "https://open.spotify.com/album/example"},
        page_url="https://album.link/s/example",
    )
    screens["soundtrack"] = screen(
        format_track_message(soundtrack),
        _build_link_keyboard(
            soundtrack.links, release_page_url=soundtrack.page_url, release_kind="album"
        ),
    )
    ten = [
        TrackMatch(
            artist="Mindless Self Indulgence" if index < 7 else "Другой артист",
            title=name,
            kind="album" if index > 6 else "song",
            links={"spotify": f"https://open.spotify.com/track/{index}"},
            page_url=f"https://song.link/s/{index}",
        )
        for index, name in enumerate(
            (
                "Pay For It",
                "1989",
                "Lights Out",
                "Tom Sawyer",
                "Seven Minutes in Heaven",
                "Witness",
                "Первый альбом",
                "Второй альбом",
                "Live Sessions",
                "Remastered Collection",
            ),
            start=1,
        )
    ]
    screens["ten_items"] = screen(
        format_collection_message(ten), _build_collection_keyboard(ten)
    )
    video = VideoMatch(
        title="Deadушки — Коллекционер (Maxidrom 2001)",
        author="Aleksandr Doronin",
        url="https://www.youtube.com/watch?v=example",
    )
    screens["video"] = screen(
        format_video_message(video), _build_youtube_keyboard(video.url)
    )
    source = (ROOT / "scripts/ui_preview.html").read_text()
    source = source.replace(
        "__SCREEN_DATA__", json.dumps(screens, ensure_ascii=False).replace("</", "<\\/")
    )
    source = source.replace(
        "__BRAND_IMAGE__",
        base64.b64encode(
            (ROOT / "src/music_links_bot/assets/brandmark.png").read_bytes()
        ).decode(),
    )
    (OUTPUT / "index.html").write_text(source)
    print(OUTPUT / "index.html")


if __name__ == "__main__":
    asyncio.run(main())
