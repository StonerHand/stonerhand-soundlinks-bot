"""Regressions confirmed in the 3.1.0 audit."""

import asyncio
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import pytest
from telegram.error import TimedOut
from test_redis_round_trips import CountingRedis
from test_ui_refresh import context_for, draft_for, query_for
from test_ux_flows import FakeQuery, _crate_items

from music_links_bot.artwork.cover_style import (
    brand_label,
    cover_label_context,
    set_brand_label_override,
    signature_cache_key,
)
from music_links_bot.chat.bot import bot_callback
from music_links_bot.chat.bot_crate_handlers import _publish_crate
from music_links_bot.chat.crate_view import publication_revision
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.release_preferences import (
    PresentationPreferences,
    presentation_context,
    release_preference_key,
)
from music_links_bot.editor.bot_editor import _handle_editor_action
from music_links_bot.editor.editor_view import render_track_draft
from music_links_bot.providers.search import SearchClient
from music_links_bot.publishing.delivery_receipts import (
    DeliveryBlockedError,
    begin_delivery,
    receipt_key,
)
from music_links_bot.state.bot_crate import (
    add_many_to_crate,
    crate_item_key,
    load_crate_record,
    load_crate_snapshot,
    remove_with_undo,
    undo_crate_edit,
)
from music_links_bot.state.bot_runtime import (
    BotRuntime,
    decode_callback,
    encode_callback,
)
from music_links_bot.state.bot_storage import store_draft
from music_links_bot.tg.update_execution import UpdateExecution, current_execution
from tests.crate_fixtures import save_crate


class AuditDeliveryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.kv = CountingRedis()
        self.addAsyncCleanup(self.kv.aclose)
        self.ctx = context_for(kv_store=self.kv, runtime=BotRuntime(self.kv))
        self.items = _crate_items()

    async def test_crate_preview_reads_snapshot_once(self):
        from music_links_bot.chat.bot_crate_handlers import dispatch_crate_action

        await save_crate(self.ctx.application.bot_data, 7, self.items)
        self.kv.commands.clear()
        with patch(
            "music_links_bot.chat.bot_crate_handlers.prepare_preview",
            AsyncMock(return_value=None),
        ):
            await dispatch_crate_action(
                query_for(),
                self.ctx,
                decode_callback(encode_callback("crate", "preview")),
            )
        self.assertEqual([cmd[0] for cmd in self.kv.commands], ["MGET"])

    async def test_lookup_intro_survives_without_overwriting_editor_comment(self):
        data = self.ctx.application.bot_data
        entries = [(str(i), entry["item"]) for i, entry in enumerate(self.items)]
        await add_many_to_crate(
            data, 7, entries=entries, intro="<blockquote>first</blockquote>"
        )
        await add_many_to_crate(
            data, 7, entries=entries, intro="<blockquote>later</blockquote>"
        )
        record = await load_crate_record(data, 7)
        self.assertEqual(record["intro"], "<blockquote>first</blockquote>")

    async def test_crate_undo_is_atomic_across_workers(self):
        data = self.ctx.application.bot_data
        other = {"kv_store": self.kv}
        await save_crate(data, 7, self.items)
        await remove_with_undo(data, 7, crate_item_key(self.items[0]))
        self.assertEqual(len((await load_crate_record(other, 7))["items"]), 1)
        results = await asyncio.gather(
            undo_crate_edit(other, 7), undo_crate_edit(data, 7)
        )
        self.assertEqual(sum(index is not None for _, index in results), 1)
        record, _ = await load_crate_snapshot(other, 7)
        self.assertEqual(record["items"], self.items)

    async def test_legacy_username_guards_numeric_channel_across_workers(self):
        draft = {"chat_id": 7, "editor_draft_id": "draft"}
        channel = NS(id=-100123456789, type="channel", username="stonerhand")
        self.ctx.bot.get_chat = AsyncMock(return_value=channel)
        other = context_for(kv_store=self.kv)
        other.bot.get_chat = AsyncMock(return_value=channel)
        named_key = receipt_key("draft", "@stonerhand")
        await self.kv.set_json(
            named_key,
            {"status": "sent", "attempt": 1, "target": "@stonerhand"},
            ttl_seconds=3600,
        )
        with self.assertRaises(DeliveryBlockedError):
            await begin_delivery(self.ctx, draft, str(channel.id))
        await self.kv.delete_required(named_key)
        results = await asyncio.gather(
            begin_delivery(self.ctx, draft.copy(), "@stonerhand"),
            begin_delivery(other, draft.copy(), str(channel.id)),
            return_exceptions=True,
        )
        self.assertEqual(
            sum(isinstance(result, DeliveryBlockedError) for result in results), 1
        )
        self.assertEqual(
            (await self.kv.get_json_required(receipt_key("draft", channel.id)))[
                "target"
            ],
            channel.id,
        )

    async def test_parallel_crate_publish_sends_once_and_later_tap_skips_preview(self):
        other = context_for(kv_store=self.kv)
        send = AsyncMock(return_value=NS(message_id=7))
        for context in (self.ctx, other):
            context.bot.send_message = send
            context.bot.set_message_reaction = AsyncMock()

        # Both fresh taps pass the fast check before either claims delivery.
        both_ready = asyncio.Event()
        previews = 0

        async def preview(*args, **kwargs):
            nonlocal previews
            previews += 1
            if previews == 2:
                both_ready.set()
            await asyncio.wait_for(both_ready.wait(), timeout=2)

        async def tap(context):
            await _publish_crate(
                FakeQuery(),
                context,
                user_id=7,
                lang="ru",
                title="",
                revision=publication_revision(
                    self.items, "", "", target="@stonerhand", lang="ru"
                ),
                items=self.items,
            )

        with (
            patch("music_links_bot.chat.bot_crate_handlers.prepare_preview", preview),
            patch("music_links_bot.chat.bot_crate_handlers.safe_edit", AsyncMock()),
        ):
            await asyncio.gather(tap(self.ctx), tap(other))
            await tap(other)

        send.assert_awaited_once()
        self.assertEqual(previews, 2)

    async def test_crate_retry_requires_current_receipt_and_matching_button(self):
        context = self.ctx
        context.bot.send_message = AsyncMock(side_effect=[TimedOut(), NS(message_id=7)])
        context.bot.set_message_reaction = AsyncMock()
        items = self.items
        title = "Выбор"
        target = "@stonerhand"
        revision = publication_revision(items, title, "", target=target, lang="ru")
        with (
            patch(
                "music_links_bot.chat.bot_crate_handlers.prepare_preview",
                AsyncMock(return_value=None),
            ),
            patch(
                "music_links_bot.chat.bot_crate_handlers.safe_edit", AsyncMock()
            ) as screen,
        ):
            await _publish_crate(
                FakeQuery(),
                context,
                user_id=7,
                lang="ru",
                title=title,
                revision=revision,
                items=items,
            )
            button = screen.call_args.args[2].inline_keyboard[0][0]
            callback = decode_callback(button.callback_data)
            self.assertEqual(callback.action, "retry_publish")
            await _publish_crate(
                FakeQuery(),
                context,
                user_id=7,
                lang="ru",
                title=title,
                revision=revision + "~2",
                retry=True,
                items=items,
            )
            self.assertEqual(context.bot.send_message.await_count, 1)
            for _ in range(2):
                await _publish_crate(
                    FakeQuery(),
                    context,
                    user_id=7,
                    lang="ru",
                    title=title,
                    revision=callback.payload,
                    retry=True,
                    items=items,
                )
            self.assertEqual(context.bot.send_message.await_count, 2)

    async def test_editor_button_for_old_channel_refreshes_without_sending(self):
        context = self.ctx
        context.bot.send_photo = AsyncMock()
        draft = draft_for()
        await store_draft(context, "draft", draft)
        with presentation_context(PresentationPreferences(channel="-100111111111")):
            _, keyboard = render_track_draft(draft, context, draft_id="draft")
        original = decode_callback(keyboard.inline_keyboard[0][0].callback_data)
        query = query_for()
        with presentation_context(PresentationPreferences(channel="-100222222222")):
            await _handle_editor_action(
                query, context, original.action, original.payload
            )
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])
        query.edit_message_text.assert_awaited_once()
        context.bot.send_photo.assert_not_awaited()


def test_crate_publish_button_includes_annotations_and_channel():
    items = _crate_items()
    key = release_preference_key(TrackMatch(**items[0]["item"]))
    with presentation_context(
        PresentationPreferences(annotations={key: {"note": "один"}})
    ):
        before = publication_revision(items, "", "", target="@stonerhand", lang="ru")
        assert before != publication_revision(
            items, "", "", target="-100123456789", lang="ru"
        )
    with presentation_context(
        PresentationPreferences(annotations={key: {"note": "два"}})
    ):
        assert before != publication_revision(
            items, "", "", target="@stonerhand", lang="ru"
        )


class AuditUpdateTests(IsolatedAsyncioTestCase):
    async def test_webhook_callback_can_replay_before_any_delivery(self):
        query = query_for()
        query.id = "same-telegram-callback"
        query.data = encode_callback("prefs", "tags", "off")
        context = context_for()
        mutate = AsyncMock(side_effect=[RuntimeError("transient"), None])
        token = current_execution.set(UpdateExecution())
        try:
            with patch("music_links_bot.chat.bot.dispatch_preferences", mutate):
                with pytest.raises(RuntimeError, match="transient"):
                    await bot_callback(NS(callback_query=query), context)
                await bot_callback(NS(callback_query=query), context)
        finally:
            current_execution.reset(token)
        assert mutate.await_count == 2

    async def test_cover_label_and_cache_key_are_scoped_to_update(self):
        first_started = asyncio.Event()
        other_finished = asyncio.Event()

        async def first():
            with cover_label_context("@first"):
                key = signature_cache_key()
                first_started.set()
                await other_finished.wait()
                assert brand_label() == "@first"
                assert signature_cache_key() == key

        async def other():
            await first_started.wait()
            with cover_label_context("@other"):
                set_brand_label_override("@new")
                assert brand_label() == "@new"
            other_finished.set()

        await asyncio.gather(first(), other())

    async def test_apple_cold_fallback_preserves_album_without_optional_details(self):
        from music_links_bot.providers.search import SearchCandidate

        client = SearchClient()
        self.addAsyncCleanup(client.aclose)
        url = (
            "https://music.apple.com/tr/album/my-love-is-cool-deluxe-edition/1079485448"
        )
        album = SearchCandidate(
            url=url, kind="album", title="My Love Is Cool", artist="Wolf Alice"
        )
        with (
            patch.object(
                client, "_lookup_apple_candidate", AsyncMock(return_value=album)
            ) as lookup,
            patch.object(
                client, "lookup_release_metadata", AsyncMock(return_value=None)
            ),
            patch.object(
                client._musicbrainz_client,
                "lookup_spotify_release",
                AsyncMock(return_value=None),
            ),
        ):
            result = await client.lookup_release_fallback(url)
        lookup.assert_awaited_once_with(url)
        self.assertEqual(result.title, album.title)
        self.assertEqual(result.links["appleMusic"], url)

    async def test_apple_continues_after_an_album_without_tracks(self):
        client = SearchClient()
        empty = NS(kind="album", track_titles=[])
        full = NS(kind="album", track_titles=["Intro"])
        lookup = AsyncMock(side_effect=[empty, full, empty, empty])
        try:
            with patch.object(client, "_apple_store_lookup", lookup):
                result = await client.lookup_release_metadata(
                    "https://music.apple.com/fr/album/example/1079485448"
                )
            assert result is full
            assert lookup.await_args_list[0].args[1] == "FR"
        finally:
            await client.aclose()
