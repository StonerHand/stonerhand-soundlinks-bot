"""Durable manual-send intents: uncertain deliveries are never blindly retried."""

from __future__ import annotations

import hashlib
import time

from telegram.error import TelegramError

from music_links_bot.core.constants import CHANNEL_USERNAME
from music_links_bot.state.durable_state import read_json
from music_links_bot.state.kvstore import KVUnavailableError
from music_links_bot.state.state_mutations import mutate_json

RECEIPT_TTL_SECONDS = 90 * 24 * 3600


class DeliveryBlockedError(RuntimeError):
    def __init__(self, receipt):
        super().__init__("Manual delivery already attempted")
        self.receipt = receipt


def receipt_key(draft_id, target):
    digest = hashlib.sha256(str(target).casefold().encode()).hexdigest()[:16]
    return f"manual-delivery:v1:{draft_id}:{digest}"


async def _resolve_destination(context, target):
    """Use a stable channel ID and consult receipts from before ID normalization."""
    name = str(target)
    data = context.application.bot_data
    fallback = data.get("publish_chat_id") or f"@{CHANNEL_USERNAME}"
    get_chat = getattr(getattr(context, "bot", None), "get_chat", None)
    if get_chat is None or not (name.startswith("@") or name.startswith("-100")):
        return target, []
    # Numeric destinations are already canonical. Resolve once per worker to
    # discover legacy aliases, including the default public channel.
    from music_links_bot.state.bot_storage import remember_bounded

    cache = data.setdefault("receipt_channels", {})
    cached = cache.get(name.casefold())
    if not cached or cached[0] <= time.monotonic():
        try:
            chat = await get_chat(int(name) if name.startswith("-100") else name)
        except TelegramError as exc:
            raise KVUnavailableError(
                "Could not verify publication destination"
            ) from exc
        if (
            not isinstance(chat.id, int)
            or chat.type != "channel"
            or (name.startswith("-100") and str(chat.id) != name)
        ):
            raise KVUnavailableError("Publication destination is not a channel")
        aliases = {name.casefold()}
        if chat.username:
            aliases.add(f"@{chat.username.casefold()}")
        if str(fallback).casefold() not in aliases | {str(chat.id)} and str(
            fallback
        ).startswith("@"):
            try:
                legacy = await get_chat(fallback)
            except TelegramError:
                legacy = None
            if legacy is not None and legacy.id == chat.id:
                aliases.add(str(fallback).casefold())
        cached = (time.monotonic() + 300, chat.id, aliases)
        remember_bounded(cache, name.casefold(), cached, max_size=32)
    _, canonical, aliases = cached
    return canonical, sorted(aliases)


async def begin_delivery(context, draft, target, *, reviewed_attempt=None):
    draft_id = draft.get("editor_draft_id")
    if not draft_id:
        return None
    canonical, aliases = await _resolve_destination(context, target)
    key = receipt_key(draft_id, canonical)
    legacy = await _legacy_receipt(
        context,
        [
            receipt_key(draft_id, alias)
            for alias in aliases
            if receipt_key(draft_id, alias) != key
        ],
    )
    retry = draft.pop("repeat_delivery", False)

    def begin(previous):
        previous = previous or legacy
        if reviewed_attempt is not None:
            if (
                previous is None
                or previous.get("attempt") != reviewed_attempt
                or previous.get("status") not in {"sending", "uncertain"}
            ):
                raise DeliveryBlockedError(previous or {"status": "failed"})
        if (
            previous
            and previous.get("status") in {"sending", "uncertain", "sent"}
            and not retry
            and reviewed_attempt is None
        ):
            raise DeliveryBlockedError(previous)
        if retry == "reviewed" and previous and previous.get("status") == "sent":
            raise DeliveryBlockedError(previous)
        # A retry confirmed by the owner can never interrupt an active send.
        if (
            previous
            and previous.get("status") == "sending"
            and previous.get("started_at", 0) + 60 > time.time()
        ):
            raise DeliveryBlockedError(previous)
        return {
            "status": "sending",
            "started_at": int(time.time()),
            "target": canonical,
            "attempt": int((previous or {}).get("attempt") or 0) + 1,
        }

    kv = context.application.bot_data.get("kv_store")
    owner = draft.get("chat_id")
    if isinstance(owner, int) and owner > 0:

        def index(payload):
            now = int(time.time())
            values = (
                payload
                if isinstance(payload, dict)
                else {
                    value: now + RECEIPT_TTL_SECONDS
                    for value in payload
                    if isinstance(value, str)
                }
                if isinstance(payload, list)
                else {}
            )
            return {
                **{
                    name: expiry
                    for name, expiry in values.items()
                    if isinstance(expiry, (int, float)) and expiry > now
                },
                key: now + RECEIPT_TTL_SECONDS,
            }

        if kv:
            await mutate_json(
                kv, f"receipt-index:v1:{owner}", index, ttl_seconds=RECEIPT_TTL_SECONDS
            )
        else:
            context.application.bot_data.setdefault("receipt_indexes", {})[owner] = (
                index(
                    context.application.bot_data.get("receipt_indexes", {}).get(owner)
                )
            )
    if kv:
        receipt = await mutate_json(kv, key, begin, ttl_seconds=RECEIPT_TTL_SECONDS)
    else:
        receipts = context.application.bot_data.setdefault("delivery_receipts", {})
        receipt = begin(receipts.get(key))
        from music_links_bot.state.bot_storage import remember_bounded

        remember_bounded(receipts, key, receipt, max_size=600)
    return key, receipt


async def finish_delivery(context, intent, *, sent, confirmed_not_sent):
    if intent is None:
        return
    key, expected = intent

    def finish(current):
        if current is None or current.get("attempt") != expected["attempt"]:
            return current
        return {
            **current,
            "status": "sent"
            if sent
            else "failed"
            if confirmed_not_sent
            else "uncertain",
            "message_id": getattr(sent, "message_id", None),
            "finished_at": int(time.time()),
        }

    kv = context.application.bot_data.get("kv_store")
    if kv:
        return await mutate_json(kv, key, finish, ttl_seconds=RECEIPT_TTL_SECONDS)
    receipts = context.application.bot_data.setdefault("delivery_receipts", {})
    receipts[key] = finish(receipts.get(key))
    return receipts[key]


async def forget_delivery(context, draft_id, target, *, legacy_alias=None):
    """Allow a new delivery after the previous one was deliberately removed."""
    canonical, aliases = await _resolve_destination(context, target)
    data = context.application.bot_data
    kv = data.get("kv_store")
    for candidate in {
        receipt_key(draft_id, destination)
        for destination in [canonical, *aliases, legacy_alias]
        if destination is not None
    }:
        if kv:
            from music_links_bot.state.durable_state import delete_value

            await delete_value(kv, candidate)
        else:
            data.get("delivery_receipts", {}).pop(candidate, None)


async def _legacy_receipt(context, aliases):
    data = context.application.bot_data
    kv = data.get("kv_store")
    for key in aliases:
        receipt = (
            await read_json(kv, key)
            if kv
            else data.get("delivery_receipts", {}).get(key)
        )
        if isinstance(receipt, dict) and receipt.get("status") in {
            "sent",
            "sending",
            "uncertain",
        }:
            return receipt
    return None


async def load_delivery(context, draft_id, target):
    canonical, aliases = await _resolve_destination(context, target)
    key = receipt_key(draft_id, canonical)
    data = context.application.bot_data
    kv = data.get("kv_store")
    current = (
        await read_json(kv, key) if kv else data.get("delivery_receipts", {}).get(key)
    )
    return current or await _legacy_receipt(
        context,
        [
            receipt_key(draft_id, alias)
            for alias in aliases
            if receipt_key(draft_id, alias) != key
        ],
    )
