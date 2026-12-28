import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from music_links_bot.chat.bot_ui import _crate_button
from music_links_bot.core.models import TrackMatch
from music_links_bot.lookup import track_lookup
from music_links_bot.publishing import publish_queue as queue
from music_links_bot.state import bot_storage
from music_links_bot.state.kvstore import KVUnavailableError
from tests.test_publish_queue import make_context, make_draft

APPLE = "https://music.apple.com/tr/album/my-love-is-cool-deluxe-edition/1079485448"


def test_full_crate_count():
    assert _crate_button("ru", 12).text.endswith("12")


def test_queue_edits_and_unknown_status():
    async def run():
        ctx = make_context()
        draft = dict(make_draft(), editor_draft_id="abc", prefix="first")
        job = await queue.add_job(ctx, draft, 100)
        changed = await queue.add_job(ctx, dict(draft, prefix="second"), 100)
        assert changed["id"] == job["id"]
        assert [j["draft"]["prefix"] for j in await queue.load_jobs(ctx)] == ["second"]
        await queue.save_jobs(ctx, [dict(changed, status="new_status")])
        assert not await queue._claim_due_jobs(ctx, now=200, owner="worker")
        with pytest.raises(queue.QueueBusyError):
            await queue.add_job(ctx, draft, 100)
        assert (
            queue._normalize_job({"id": "legacy", "publish_at": 100})["status"]
            == queue.JOB_PENDING
        )

    asyncio.run(run())


def test_queue_skips_empty_writes():
    async def run():
        ctx = make_context()
        kv = NS(
            set_required=AsyncMock(return_value=True),
            get_json_required=AsyncMock(return_value=[]),
            set_json_required=AsyncMock(),
            delete_if_value=AsyncMock(),
        )
        ctx.application.bot_data["kv_store"] = kv
        await queue._recover_uncertain_jobs(ctx, now=50)
        await queue._claim_due_jobs(ctx, now=50, owner="worker")
        kv.set_json_required.assert_not_awaited()

    asyncio.run(run())


def test_failed_storage_does_not_issue_buttons():
    async def run():
        ctx = make_context()
        ctx.application.bot_data["kv_store"] = NS(
            index_expiring_key_required=AsyncMock(),
            set_json=AsyncMock(return_value=False),
        )
        for store, extra in [
            (bot_storage.store_retry_sources, {}),
            (bot_storage.store_search_selection, {"query": "Wolf Alice"}),
        ]:
            with pytest.raises(KVUnavailableError):
                await store(ctx, user_id=7, urls=[APPLE], **extra)

    asyncio.run(run())


def test_apple_timeout_uses_fallback():
    async def run():
        track = TrackMatch(
            "Wolf Alice",
            "My Love Is Cool",
            {"appleMusic": APPLE},
            kind="album",
            genre="rock",
            duration_ms=45000,
            track_count=31,
        )
        lookup = AsyncMock(return_value=track)
        tracks, failed = await track_lookup._lookup_tracks(
            NS(lookup_track=AsyncMock(side_effect=TimeoutError)),
            [APPLE],
            search_client=NS(lookup_release_fallback=lookup),
        )
        assert tracks == [track] and not failed
        lookup.assert_awaited_once_with(APPLE)

    asyncio.run(run())


def test_long_collage_round_trip(monkeypatch):
    import io
    import random
    import string
    from unittest.mock import Mock

    from PIL import Image

    from api.collage import handler
    from music_links_bot.artwork.collection_collage import (
        collection_collage_preview_url,
        prepare_preview,
    )

    rng = random.Random(12)
    monkeypatch.setenv("WEBHOOK_BASE_URL", "https://bot.example")
    monkeypatch.setenv("BOT_TOKEN", "test")
    tracks = [
        TrackMatch(
            str(i),
            "Test",
            {},
            thumbnail_url="https://i.scdn.co/image/"
            + "".join(rng.choices(string.ascii_letters, k=300)),
        )
        for i in range(12)
    ]
    url = collection_collage_preview_url(tracks)
    assert len(url) > 2048
    kv = NS(set=AsyncMock(return_value=True), get=AsyncMock(), aclose=AsyncMock())
    short = asyncio.run(prepare_preview(url, kv))
    assert len(short) < 2048 and "p=ref" in short
    assert asyncio.run(prepare_preview(url, None, fallback="fallback")) == "fallback"
    key, payload = kv.set.await_args.args
    kv.get.return_value = payload
    monkeypatch.setattr("music_links_bot.state.kvstore.KVStore.from_env", lambda: kv)
    source = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(source, "PNG")
    fetch = Mock(return_value=source.getvalue())
    monkeypatch.setattr("api.collage._fetch_sharpest", fetch)
    request = Mock(path=short, headers={}, wfile=io.BytesIO())
    handler.do_GET(request)
    request.send_response.assert_called_once_with(200)
    kv.get.assert_awaited_once_with(key)
    assert fetch.call_count == 12
    kv.get.return_value = payload + "x"
    handler.do_GET(request)
    request.send_error.assert_called_once_with(403)
    assert fetch.call_count == 12


def test_rejected_cached_file_is_replaced():
    from telegram.error import BadRequest

    from music_links_bot.artwork.telegram_media_cache import get_cached_file_id
    from music_links_bot.publishing.publication_service import PublicationService

    async def run():
        ctx = make_context()
        kv = NS(
            get=AsyncMock(return_value="old"),
            delete_if_value=AsyncMock(),
            set=AsyncMock(),
        )
        ctx.application.bot_data["kv_store"] = kv
        ctx.bot.send_photo = AsyncMock(
            side_effect=[
                BadRequest("Wrong file identifier/HTTP URL specified"),
                NS(photo=[NS(file_id="fresh")]),
            ]
        )
        service = PublicationService(
            ctx,
            channel_username="stonerhand",
            branding_hooks=(lambda: False, None, None, None),
        )
        url = "https://i.scdn.co/image/abc"
        await service._send_photo(
            {}, NS(thumbnail_url=url), target=1, cover=url, text="Card", keyboard=None
        )
        assert [c.kwargs["photo"] for c in ctx.bot.send_photo.await_args_list] == [
            "old",
            url,
        ]
        assert await get_cached_file_id(ctx, url) == "fresh"
        kv.delete_if_value.assert_awaited_once()

    asyncio.run(run())


def test_early_fallback_survives_slow_sibling(monkeypatch):
    from music_links_bot.providers.songlink import SonglinkError

    async def run():
        monkeypatch.setattr(track_lookup, "_BATCH_LOOKUP_START_INTERVAL_SECONDS", 0)
        monkeypatch.setattr(track_lookup, "_BATCH_PROVIDER_WORK_SECONDS", 0.15)
        monkeypatch.setattr(track_lookup, "_BATCH_RETRY_DELAY_SECONDS", 0)

        async def lookup(url):
            if url != APPLE:
                await asyncio.sleep(10)
            raise SonglinkError()

        track = TrackMatch("Wolf Alice", "Album", {"appleMusic": APPLE}, genre="rock")
        tracks, failed = await track_lookup._lookup_tracks(
            NS(lookup_track=lookup),
            [APPLE, "slow"],
            search_client=NS(lookup_release_fallback=AsyncMock(return_value=track)),
        )
        assert tracks == [track] and failed == ["slow"]

    asyncio.run(run())


def test_storefront_does_not_wait_for_slow_neighbor():
    from music_links_bot.providers.search import SearchCandidate, SearchClient

    async def run():
        client = SearchClient()
        result = SearchCandidate(APPLE, "Album", "Wolf Alice")

        async def lookup(item_id, country, include_tracks):
            if country == "US":
                await asyncio.sleep(10)
            return result if country == "GB" else None

        client._apple_store_lookup = lookup
        try:
            assert (
                await asyncio.wait_for(client._lookup_apple_candidate(APPLE), 0.4)
                is result
            )
        finally:
            await client.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    "reason,word",
    [
        ("timeout", "долго"),
        ("region_unavailable", "регионах"),
        ("release_not_found", "найдено"),
        ("internal", "карточку"),
    ],
)
def test_inline_reasons(reason, word):
    from music_links_bot.chat.bot_inline import _failure_hint

    assert word in _failure_hint("ru", reason)


def test_reject_overflow_before_lookup(monkeypatch):
    from music_links_bot.lookup import bot_lookup_flow as flow

    async def run():
        message = NS(reply_text=AsyncMock())
        monkeypatch.setattr(
            flow, "_handle_lookup_input_mode", AsyncMock(return_value=False)
        )
        monkeypatch.setattr(
            flow,
            "_build_lookup_request",
            lambda *a: NS(source_urls=list(range(13)), lang="ru"),
        )
        await flow._track_lookup_message_impl(NS(effective_message=message), None)
        assert "12" in message.reply_text.await_args.args[0]

    asyncio.run(run())


def test_skip_alternate_hubs_when_priority_services_present():
    from music_links_bot.providers.hub_choice import HubChoice

    hubs = HubChoice(None)
    hubs.read = AsyncMock(return_value=(4, 6))
    track = TrackMatch(
        "Wolf Alice",
        "Album",
        {"appleMusic": APPLE, "spotify": "https://open.spotify.com/album/abc"},
        kind="album",
    )
    asyncio.run(hubs.choose(track, None))
    assert hubs.read.await_count == 1


def test_worker_stops_claiming_after_budget(monkeypatch):
    async def run():
        ctx = make_context()
        await queue.add_job(ctx, make_draft(), 10)
        monkeypatch.setattr(queue, "time", NS(monotonic=iter([0, 13]).__next__))
        assert await queue.process_due_jobs(ctx, now=100) == 0
        assert (await queue.load_jobs(ctx))[0]["status"] == queue.JOB_PENDING

    asyncio.run(run())


@pytest.mark.parametrize("count", range(1, 14))
def test_visible_count_and_limit(count):
    from music_links_bot.core.constants import MAX_LINKS_PER_MESSAGE

    assert _crate_button("ru", count).text.endswith(
        str(min(count, MAX_LINKS_PER_MESSAGE))
    )
