from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from test_audit_reliability import RedisREST
from test_ui_refresh import context_for, query_for

from api.queue_worker import handler
from music_links_bot.chat.bot_preferences import (
    DESIGN_KEY,
    apply_shared_design,
    dispatch_preferences,
    preferences_view,
)
from music_links_bot.core.constants import channel_target
from music_links_bot.core.i18n import language_context
from music_links_bot.core.release_preferences import (
    current_presentation,
    presentation_context,
)
from music_links_bot.editor.bot_pending import _consume_channel
from music_links_bot.state.bot_runtime import BotRuntime, CallbackAction, UserSession
from music_links_bot.state.kvstore import KVUnavailableError


class PublicationSettingsTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.kv = RedisREST()
        self.addAsyncCleanup(self.kv.aclose)
        self.runtime = BotRuntime(self.kv)
        self.ctx = context_for(kv_store=self.kv, runtime=self.runtime)
        self.enterContext(language_context(None))
        self.enterContext(presentation_context())

    async def test_owner_defaults_override_legacy_styles_and_reset_only_on_confirm(
        self,
    ):
        for k, v in (("tags", "off"), ("tracklist", "off"), ("language", "en")):
            await dispatch_preferences(
                query_for(), self.ctx, CallbackAction("prefs", k, v)
            )
        defaults = await self.kv.get_json_required(DESIGN_KEY)
        self.assertEqual(defaults, dict(tags="off", tracklist="off", language="en"))
        session = UserSession(user_id=8, inline_style="vinyl")
        apply_shared_design(session, defaults)
        self.assertEqual(session.inline_style, "classic")
        self.assertEqual(session.preferred_lang, "en")
        self.assertFalse(current_presentation.get().tracklist)
        self.assertFalse(current_presentation.get().hashtags)

        def marks():
            _, kb = preferences_view(session, lang="en", is_admin=True)
            return [row[0].text[0] for row in kb.inline_keyboard[1:3]]

        self.assertEqual(marks(), ["○", "○"])
        for user, payload in [(8, "confirm"), (7, "")]:
            await dispatch_preferences(
                query_for(user), self.ctx, CallbackAction("prefs", "reset", payload)
            )
            self.assertEqual(await self.kv.get_json_required(DESIGN_KEY), defaults)
        await dispatch_preferences(
            query_for(), self.ctx, CallbackAction("prefs", "reset", "confirm")
        )
        self.assertEqual(marks(), ["✓", "✓"])
        self.assertEqual(
            (await self.kv.get_json_required(DESIGN_KEY))["language"], "ru"
        )

    async def test_only_writable_channel_becomes_destination(self):
        q = query_for()
        q.message.message_id = 33
        q.message.reply_text = AsyncMock(return_value=NS(message_id=55))
        await dispatch_preferences(q, self.ctx, CallbackAction("prefs", "channel"))
        session = await self.runtime.get_session(7, lang="ru")
        self.assertEqual(session.pending_input["kind"], "channel_target")
        typed = NS(
            user_id=7,
            value="invalid",
            message=NS(reply_text=AsyncMock()),
            context=self.ctx,
            runtime=self.runtime,
            session=session,
            lang="ru",
            pending={},
        )
        bot = self.ctx.bot
        bot.id = 42
        bot.get_chat = AsyncMock(return_value=NS(type="channel", id=-100123456789))
        bot.get_chat_member = AsyncMock(return_value=NS(can_post_messages=False))
        await _consume_channel(typed)
        bot.get_chat.assert_not_awaited()
        typed.value = "@mychannel"
        await _consume_channel(typed)
        self.assertIsNone(await self.kv.get_json_required(DESIGN_KEY))
        typed.value = "-100987654321"
        bot.get_chat.return_value.id = int(typed.value)
        bot.get_chat_member.return_value.can_post_messages = True
        await _consume_channel(typed)
        bot.get_chat.assert_awaited_with(int(typed.value))
        self.assertEqual(channel_target(self.ctx.application.bot_data), typed.value)
        self.assertEqual(
            (await self.kv.get_json_required(DESIGN_KEY))["channel"], typed.value
        )

    def test_corrupt_destination_never_silently_redirects(self):
        for data in (
            [],
            {"channel": None},
            {"channel": "@unverified"},
            {"channel": "123"},
        ):
            with self.assertRaises(KVUnavailableError):
                apply_shared_design(UserSession(user_id=7), data)

    def test_retired_scheduler(self):
        for method in (handler.do_GET, handler.do_POST):
            response = Mock()
            method(response)
            response.send_response.assert_called_once_with(410)
