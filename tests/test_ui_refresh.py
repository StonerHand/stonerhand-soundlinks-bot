from __future__ import annotations

import asyncio
import copy
import unittest
from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import Chat, Message, Update, User
from telegram.ext import Application

from music_links_bot.chat.bot_preferences import (
    LocalizedApplication,
    dispatch_preferences,
    preferences_view,
)
from music_links_bot.chat.bot_recent import render_drafts_view
from music_links_bot.core.draft_model import new_track_draft
from music_links_bot.core.i18n import (
    get_text,
    language_context,
    preferred_language,
    resolve_lang,
)
from music_links_bot.core.models import TrackMatch
from music_links_bot.editor.bot_editor_state import remember_draft
from music_links_bot.state.bot_runtime import (
    BotRuntime,
    CallbackAction,
    UserSession,
)
from music_links_bot.state.bot_storage import load_draft, store_draft


def draft_for(user_id=7):
    return new_track_draft(
        TrackMatch(
            artist="Sleep",
            title="Dragonaut",
            links={"spotify": "https://open.spotify.com/track/a"},
        ),
        chat_id=user_id,
        lang="ru",
        can_publish=True,
    )


def context_for(**data):
    return SimpleNamespace(
        application=SimpleNamespace(
            bot_data={"admin_chat_id": 7, "runtime": BotRuntime(), **data}
        ),
        bot=SimpleNamespace(),
    )


def query_for(user_id=7):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id, language_code="ru"),
        message=SimpleNamespace(chat_id=user_id),
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )


class MemoryKV:
    def __init__(self):
        self.values = {}

    async def get_json(self, key):
        return copy.deepcopy(self.values.get(key))

    async def set_json(self, key, value, **kwargs):
        self.values[key] = copy.deepcopy(value)
        return True


class PreferencesTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_settings_callbacks_do_not_change_preferences(self):
        context = context_for()
        with language_context(None):
            await dispatch_preferences(
                query_for(), context, CallbackAction("prefs", "language", "de")
            )
        self.assertEqual(
            (
                await context.application.bot_data["runtime"].get_session(7)
            ).preferred_lang,
            "",
        )
        session = UserSession.from_dict(
            {
                "user_id": 7,
                "preferred_lang": [],
                "default_preset": "bogus",
                "default_hashtags": False,
            }
        )
        self.assertEqual(
            (session.preferred_lang, session.default_preset, session.default_hashtags),
            ("", "", ""),
        )

    async def test_language_is_scoped_to_concurrent_updates_and_reset_on_error(self):
        app = (
            Application.builder()
            .application_class(LocalizedApplication)
            .token("123:TEST")
            .build()
        )
        runtime = BotRuntime()
        (await runtime.get_session(7)).preferred_lang = "en"
        (await runtime.get_session(8)).preferred_lang = "ru"
        app.bot_data["runtime"] = runtime
        values = {}

        async def capture(_app, update):
            await asyncio.sleep(0)
            values[update.effective_user.id] = (
                resolve_lang("ru"),
                get_text("ru", "home_create"),
            )
            if update.effective_user.id == 7:
                raise ValueError("handler failed")

        def update_for(user_id):
            return Update(
                user_id,
                message=Message(
                    user_id,
                    datetime.now(timezone.utc),
                    Chat(user_id, "private"),
                    from_user=User(user_id, "Listener", False, language_code="ru"),
                ),
            )

        with (
            language_context(None),
            patch.object(Application, "process_update", capture),
        ):
            results = await asyncio.gather(
                *(app.process_update(update_for(user_id)) for user_id in (7, 8)),
                return_exceptions=True,
            )
            self.assertIsInstance(results[0], ValueError)
            self.assertEqual(
                values, {7: ("ru", "➕ Новый пост"), 8: ("ru", "➕ Новый пост")}
            )
            self.assertIsNone(preferred_language.get())

    def test_default_choices_do_not_rewrite_existing_draft(self):
        existing = draft_for()
        session = UserSession(user_id=7, default_preset="minimal")
        preferences_view(session, lang="ru")
        self.assertTrue(existing["large_preview"])
        self.assertEqual(existing["preset"], "cover")


class DraftLibraryTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_draft_gets_its_storage_id_after_restart(self):
        kv = MemoryKV()
        kv.values["draft:card"] = draft_for()
        draft = await load_draft(context_for(kv_store=kv), "card")
        self.assertEqual(draft["editor_draft_id"], "card")

    async def test_pagination_filters_deleted_expired_and_other_users_and_survives_restart(
        self,
    ):
        context = context_for()
        session = UserSession(user_id=7)
        for number in range(13):
            draft = draft_for(8 if number == 12 else 7)
            draft["item"]["title"] = f"Release {number}"
            draft["deleted_at"] = 1 if number == 11 else 0
            await store_draft(context, f"draft{number}", draft)
            remember_draft(session, f"draft{number}")
        restored = UserSession.from_dict(asdict(session))
        self.assertEqual(len(restored.recent_draft_ids), 13)
        text, keyboard = await render_drafts_view(
            context,
            user_id=7,
            lang="ru",
            draft_ids=restored.recent_draft_ids,
            load_draft=load_draft,
            page=1,
        )
        self.assertIn("Последние посты", text)
        labels = [
            b.text
            for row in keyboard.inline_keyboard
            for b in row
            if (b.callback_data or "").startswith("v2|editor|")
        ]
        self.assertEqual(len(labels), 8)
        self.assertFalse(any("Release 11" in label for label in labels))
        self.assertFalse(any("Release 12" in label for label in labels))
        self.assertIn("Release 10", labels[0])


class OwnerDesignTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_design_fields_do_not_mask_real_conflicts(self):
        from music_links_bot.state.state_mutations import StateConflictError

        kv = MemoryKV()
        runtime = BotRuntime(kv)
        kv.values[runtime.session_key(7)] = {
            "session": {"user_id": 7, "future_field": "keep"}
        }
        first = await runtime.get_session(7)
        other = await BotRuntime(kv).get_session(7)
        first.inline_style = "vinyl"
        first.design_overrides["inline_style"] = True
        await runtime.save_session(first)
        other.inline_style = "editorial"
        with self.assertRaises(StateConflictError):
            await runtime.save_session(other)
        assert kv.values[runtime.session_key(7)]["session"]["future_field"] == "keep"
