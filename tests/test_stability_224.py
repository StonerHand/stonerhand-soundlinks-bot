from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest
from test_audit_reliability import RedisREST
from test_publish_queue import make_context, make_draft
from test_release_card import sample
from test_ui_refresh import context_for, query_for

from music_links_bot.artwork.telegram_media_cache import (
    get_cached_file_id,
    remember_photo_file_id,
)
from music_links_bot.cards.sharing import prepare_share_query, resolve_share_query
from music_links_bot.chat.bot_inline import (
    _build_inline_result,
    _cover_key,
    _discard_invalid_covers,
)
from music_links_bot.chat.bot_preferences import (
    DESIGN_KEY,
    apply_preferences,
    apply_shared_design,
    dispatch_preferences,
)
from music_links_bot.core.release_preferences import (
    preferences_from_session,
    presentation_context,
)
from music_links_bot.lookup.track_lookup import _fill_release_metadata
from music_links_bot.publishing import publish_queue as queue
from music_links_bot.publishing.rich_rendering import build_rich_inline_card_html
from music_links_bot.state.bot_history import load_history_items, record_history
from music_links_bot.state.bot_runtime import BotRuntime, CallbackAction
from music_links_bot.state.user_state import user_state_scope


class StabilityTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.kv = RedisREST()
        self.addAsyncCleanup(self.kv.aclose)

    async def test_owner_restart_and_reset(self):
        kv = self.kv
        ctx = context_for(
            runtime=BotRuntime(kv),
            kv_store=kv,
            songlink_client=None,
            soundcloud_client=None,
        )
        with presentation_context():
            async with user_state_scope(kv, 7):
                for key in ("post_style", "inline_style", "listen_mode"):
                    await dispatch_preferences(
                        query_for(),
                        ctx,
                        CallbackAction(
                            "prefs", key, "menu" if key == "listen_mode" else "vinyl"
                        ),
                    )
            defaults = await kv.get_json_required(DESIGN_KEY)
            assert defaults == {
                "post_style": "vinyl",
                "inline_style": "vinyl",
                "listen_mode": "menu",
            }
            session = await BotRuntime(kv).get_session(8)
            apply_shared_design(session, defaults)
            with (
                presentation_context(preferences_from_session(session)),
                patch(
                    "music_links_bot.lookup.track_lookup._lookup_tracks",
                    AsyncMock(return_value=([sample()], [])),
                ),
            ):
                result = await _build_inline_result(
                    sample().links["spotify"], ctx, force_classic=True
                )
                assert "◉" in result.input_message_content.message_text
                assert result.reply_markup.inline_keyboard[0][1].url
            draft = make_draft()
            apply_preferences(draft, session)
            assert draft["post_style"] == "vinyl"
            await dispatch_preferences(
                query_for(), ctx, CallbackAction("prefs", "reset", "shared")
            )
            draft.update(
                publication_mode="longread", hashtags=False, platforms=["spotify"]
            )
            apply_preferences(draft, await BotRuntime(kv).get_session(7))
            assert (
                draft["hashtags"]
                and draft["publication_mode"] == "card"
                and "platforms" not in draft
            )
            assert (await kv.get_json_required(DESIGN_KEY))["inline_style"] == "classic"

    async def test_failed_compare_does_not_change_defaults(self):
        assert not await self.kv.compare_set_required(
            "s",
            "old",
            "new",
            ttl_seconds=60,
            shared_patch=(DESIGN_KEY, {"post_style": "vinyl"}),
        )
        assert await self.kv.get_required(DESIGN_KEY) is None

    async def test_large_shares(self):
        for count in (11, 12):
            urls = [f"https://open.spotify.com/album/{i:022d}" for i in range(count)]
            token = await prepare_share_query(self.kv, urls)
            assert (
                len(token) < 256 and await resolve_share_query(self.kv, token) == urls
            )
        assert await resolve_share_query(self.kv, "sh6|missing") == []

    async def test_invalid_schedule_isolated(self):
        ctx = make_context()
        ctx.application.bot_data[queue.QUEUE_MEMORY_KEY] = [
            {"id": "bad", "publish_at": "invalid"},
            {"id": "missing"},
        ]
        await queue.add_job(ctx, make_draft(), 100)
        assert len(await queue._recover_uncertain_jobs(ctx, now=101)) == 2
        assert not await queue._recover_uncertain_jobs(ctx, now=102)
        jobs = await queue._claim_due_jobs(ctx, now=102, owner="worker")
        assert len(jobs) == 1 and jobs[0]["publish_at"] == 100

    async def test_album_titles_and_footer(self):
        track = sample(
            kind="album",
            track_count=100,
            duration_ms=600000,
            artist_url="https://open.spotify.com/artist/123",
        )
        details = sample(
            kind="album", track_count=100, track_titles=["A & B" * 70] * 100
        )
        provider = NS(lookup_release_metadata=AsyncMock(return_value=details))
        await _fill_release_metadata(provider, provider, [track])
        html = build_rich_inline_card_html(
            track, style="minimal", hashtags="#test", reply_markup=None
        )
        assert (
            "01 · A &amp; B" in html
            and "</details>" in html
            and "#test" in html
            and len(html) <= 30000
        )

    async def test_same_title_history(self):
        ctx = make_context()
        for kind in ("album", "song"):
            await record_history(
                ctx, 7, sample(kind=kind), f"https://open.spotify.com/{kind}/foo"
            )
        assert len(await load_history_items(ctx, 7)) == 2

    async def test_inline_rejected_file(self):
        ctx = context_for(kv_store=self.kv)
        key = _cover_key(sample().thumbnail_url)
        await remember_photo_file_id(ctx, key, NS(photo=[NS(file_id="file")]))
        result = NS(
            thumbnail_url=sample().thumbnail_url,
            input_message_content={
                "rich_message": {"media": [{"media": {"media": "file"}}]}
            },
        )
        await _discard_invalid_covers(
            ctx, [result], BadRequest("wrong file identifier")
        )
        assert await get_cached_file_id(ctx, key) is None
