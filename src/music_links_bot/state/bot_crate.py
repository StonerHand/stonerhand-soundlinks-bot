from __future__ import annotations

import hashlib
import json
import time
from copy import deepcopy
from typing import Any

from music_links_bot.core.constants import MAX_LINKS_PER_MESSAGE
from music_links_bot.state.bot_storage import remember_bounded
from music_links_bot.state.durable_state import (
    delete_value,
    read_json,
    read_text,
    write_json,
    write_text,
)
from music_links_bot.state.kvstore import KVStore, KVUnavailableError
from music_links_bot.state.state_mutations import StateConflictError, mutate_json

CRATE_TTL_SECONDS = 14 * 24 * 3600
MAX_CRATE_ITEMS = MAX_LINKS_PER_MESSAGE
MAX_MEMORY_CRATES = 500
CRATE_SCHEMA_VERSION = 2
CRATE_TITLE_TTL_SECONDS = CRATE_TTL_SECONDS
CRATE_UNDO_SECONDS = 15


def _memory_crates(bot_data: dict) -> dict[int, list[dict[str, Any]]]:
    return bot_data.setdefault("bot_crates", {})


def _memory_titles(bot_data: dict) -> dict[int, str]:
    return bot_data.setdefault("bot_crate_titles", {})


async def load_crate_title(bot_data: dict, user_id: int) -> str:
    memory = _memory_titles(bot_data)
    kv: KVStore | None = bot_data.get("kv_store")
    if kv is None and user_id in memory:
        return memory[user_id]
    value = await read_text(kv, f"bot-crate-title:v1:{user_id}") if kv else None
    title = str(value or "")[:72]
    remember_bounded(memory, user_id, title, max_size=MAX_MEMORY_CRATES)
    return title


async def save_crate_title(bot_data: dict, user_id: int, title: str) -> None:
    value = str(title or "")[:72]
    kv: KVStore | None = bot_data.get("kv_store")
    if kv is not None:
        if value:
            await write_text(
                kv,
                f"bot-crate-title:v1:{user_id}",
                value,
                ttl_seconds=CRATE_TITLE_TTL_SECONDS,
            )
        else:
            await delete_value(kv, f"bot-crate-title:v1:{user_id}")

    remember_bounded(
        _memory_titles(bot_data), user_id, value, max_size=MAX_MEMORY_CRATES
    )


def _crate_record(payload) -> dict:
    record = dict(payload) if isinstance(payload, dict) else {}
    items = record.get("items", payload)
    record["items"] = (
        [item for item in items if isinstance(item, dict)][:MAX_CRATE_ITEMS]
        if isinstance(items, list)
        else []
    )
    return record


async def load_crate_record(bot_data: dict, user_id: int) -> dict:
    kv = bot_data.get("kv_store")
    if kv is not None:
        return _crate_record(await read_json(kv, f"bot-crate:v2:{user_id}"))
    return deepcopy(
        {
            **bot_data.get("bot_crate_metadata", {}).get(user_id, {}),
            "items": _memory_crates(bot_data).get(user_id, []),
        }
    )


async def load_crate_snapshot(bot_data: dict, user_id: int) -> tuple[dict, str]:
    batch = getattr(bot_data.get("kv_store"), "mget_required", None)
    if batch is not None:
        raw, title = await batch(
            [f"bot-crate:v2:{user_id}", f"bot-crate-title:v1:{user_id}"]
        )
        try:
            return _crate_record(json.loads(raw) if raw is not None else None), (
                title or ""
            )[:72]
        except ValueError as exc:
            raise KVUnavailableError("Invalid collection state") from exc
    return await load_crate_record(bot_data, user_id), await load_crate_title(
        bot_data, user_id
    )


async def load_crate(bot_data: dict, user_id: int) -> list[dict[str, Any]]:
    return (await load_crate_record(bot_data, user_id))["items"]


def crate_undo(record: dict) -> dict | None:
    undo = record.get("undo")
    if (
        isinstance(undo, dict)
        and isinstance(undo.get("until"), (int, float))
        and undo["until"] > time.time()
    ):
        return undo
    return None


async def save_crate_intro(bot_data, user_id, *, intro, expected):
    def save(record):
        if not expected or crate_revision(record["items"]) != expected:
            raise StateConflictError("Collection changed while editing the comment")
        record["intro"] = intro

    await _edit_record(bot_data, user_id, save)


async def save_crate(bot_data: dict, user_id: int, items: list[dict[str, Any]]) -> None:
    normalized = items[:MAX_CRATE_ITEMS]
    kv: KVStore | None = bot_data.get("kv_store")
    if kv is not None:
        await write_json(
            kv,
            f"bot-crate:v2:{user_id}",
            {"v": CRATE_SCHEMA_VERSION, "items": normalized},
            ttl_seconds=CRATE_TTL_SECONDS,
        )

    remember_bounded(
        _memory_crates(bot_data),
        user_id,
        normalized,
        max_size=MAX_MEMORY_CRATES,
    )


async def clear_crate(bot_data: dict, user_id: int) -> None:
    _memory_crates(bot_data).pop(user_id, None)
    _memory_titles(bot_data).pop(user_id, None)
    bot_data.get("bot_crate_metadata", {}).pop(user_id, None)
    kv: KVStore | None = bot_data.get("kv_store")
    if kv is not None:
        await delete_value(kv, f"bot-crate:v2:{user_id}")
        await delete_value(kv, f"bot-crate:v1:{user_id}")
        await delete_value(kv, f"bot-crate-title:v1:{user_id}")


async def add_to_crate(
    bot_data: dict, user_id: int, *, draft_id: str, item: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool]:
    items, added_count = await add_many_to_crate(
        bot_data,
        user_id,
        entries=[(draft_id, item)],
    )
    return items, added_count == 1


def crate_contains_item(items: list[dict[str, Any]], item: dict[str, Any]) -> bool:
    fingerprint = _fingerprint(item)
    return any(
        _fingerprint(existing.get("item") or {}) == fingerprint for existing in items
    )


def crate_item_key(entry: dict) -> str:
    return hashlib.sha256(_fingerprint(entry.get("item") or {}).encode()).hexdigest()[
        :16
    ]


def crate_revision(items: list[dict]) -> str:
    return hashlib.sha256(
        json.dumps(items, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


def item_index(items, reference):
    if isinstance(reference, int):
        return reference
    return next(
        (i for i, entry in enumerate(items) if crate_item_key(entry) == reference), -1
    )


async def _edit_record(bot_data, user_id, transform):
    outcome = None

    def update(payload):
        nonlocal outcome
        record = _crate_record(payload)
        if crate_undo(record) is None:
            record.pop("undo", None)
        outcome = transform(record)
        record["items"] = record["items"][:MAX_CRATE_ITEMS]
        record["v"] = CRATE_SCHEMA_VERSION
        return record

    kv = bot_data.get("kv_store")
    if kv is None:
        stored = update(await load_crate_record(bot_data, user_id))
        remember_bounded(
            bot_data.setdefault("bot_crate_metadata", {}),
            user_id,
            {key: value for key, value in stored.items() if key != "items"},
            max_size=MAX_MEMORY_CRATES,
        )
        remember_bounded(
            _memory_crates(bot_data),
            user_id,
            deepcopy(stored["items"]),
            max_size=MAX_MEMORY_CRATES,
        )
    else:
        stored = await mutate_json(
            kv, f"bot-crate:v2:{user_id}", update, ttl_seconds=CRATE_TTL_SECONDS
        )
    return stored["items"], outcome


async def edit_crate(bot_data, user_id, transform):
    """Apply a pure list edit atomically, resolving a moved item by identity."""
    return await _edit_record(
        bot_data, user_id, lambda record: transform(record["items"])
    )


async def remove_with_undo(bot_data, user_id, reference):
    def remove(record):
        items = record["items"]
        index = item_index(items, reference)
        if index < 0:
            return -1
        record["undo"] = {
            "entries": [items.pop(index)],
            "index": index,
            "until": time.time() + CRATE_UNDO_SECONDS,
        }
        return index

    return await _edit_record(bot_data, user_id, remove)


async def clear_with_undo(bot_data, user_id, expected):
    def clear(record):
        items = record["items"]
        if not expected or crate_revision(items) != expected:
            raise StateConflictError("Collection changed after confirmation was shown")
        record["undo"] = {
            "entries": items[:],
            "index": 0,
            "until": time.time() + CRATE_UNDO_SECONDS,
        }
        items.clear()

    return await _edit_record(bot_data, user_id, clear)


async def undo_crate_edit(bot_data, user_id):
    def undo(record):
        saved = crate_undo(record)
        if saved is None:
            return None
        items = record["items"]
        entries = [
            e for e in saved["entries"] if not crate_contains_item(items, e["item"])
        ]
        if not entries or len(entries) + len(items) > MAX_CRATE_ITEMS:
            return None
        index = min(saved["index"], len(items))
        items[index:index] = entries
        record.pop("undo")
        return index

    return await _edit_record(bot_data, user_id, undo)


async def add_many_to_crate(bot_data, user_id, *, entries, intro=""):
    def add(record):
        items = record["items"]
        fingerprints = {_fingerprint(entry.get("item") or {}) for entry in items}
        added = 0
        for draft_id, item in entries:
            fingerprint = _fingerprint(item)
            if len(items) < MAX_CRATE_ITEMS and fingerprint not in fingerprints:
                items.append({"draft_id": draft_id, "item": deepcopy(item)})
                fingerprints.add(fingerprint)
                added += 1
        # A lookup into a populated crate must not replace its editorial comment.
        if (
            intro
            and "intro" not in record
            and [_fingerprint(entry["item"]) for entry in items]
            == [_fingerprint(item) for _, item in entries]
        ):
            record["intro"] = intro
        return added

    return await _edit_record(bot_data, user_id, add)


async def move_crate_item(bot_data, user_id, index, direction):
    def move(items):
        source = item_index(items, index)
        target = source + direction
        if 0 <= source < len(items) and 0 <= target < len(items):
            items[source], items[target] = items[target], items[source]

    return (await edit_crate(bot_data, user_id, move))[0]


async def pop_crate_item(bot_data, user_id, reference):
    def remove(items):
        index = item_index(items, reference)
        return (index, items.pop(index)) if 0 <= index < len(items) else (-1, None)

    return await edit_crate(bot_data, user_id, remove)


async def restore_crate_item(bot_data, user_id, *, index, entry):
    def restore(items):
        item = entry.get("item") if isinstance(entry, dict) else None
        if (
            not isinstance(item, dict)
            or len(items) >= MAX_CRATE_ITEMS
            or crate_contains_item(items, item)
        ):
            return False
        items.insert(max(0, min(index, len(items))), deepcopy(entry))
        return True

    return await edit_crate(bot_data, user_id, restore)


async def clear_crate_items(bot_data, user_id, expected):
    def clear(items):
        if not expected or crate_revision(items) != expected:
            raise StateConflictError("Collection changed after confirmation was shown")
        previous = list(items)
        items.clear()
        return previous

    return await edit_crate(bot_data, user_id, clear)


async def restore_crate_items(bot_data, user_id, entries):
    def restore(items):
        additions = [
            e for e in entries if not crate_contains_item(items, e.get("item") or {})
        ]
        if len(items) + len(additions) > MAX_CRATE_ITEMS:
            return False
        items[:0] = deepcopy(additions)
        return bool(additions)

    return await edit_crate(bot_data, user_id, restore)


def _fingerprint(item: dict[str, Any]) -> str:
    links = item.get("links")
    first_url = next(iter(links.values()), "") if isinstance(links, dict) else ""
    return "|".join(
        str(value).casefold().strip()
        for value in (
            item.get("artist"),
            item.get("title"),
            item.get("kind", "song"),
            item.get("release_format"),
            first_url,
        )
    )


async def replace_crate_item(bot_data, user_id, reference, item):
    def replace(items):
        index = item_index(items, reference)
        if index < 0:
            raise StateConflictError("The collection item was removed")
        if any(
            i != index and _fingerprint(entry.get("item") or {}) == _fingerprint(item)
            for i, entry in enumerate(items)
        ):
            raise StateConflictError("The replacement already exists in the collection")
        items[index] = {"draft_id": "", "item": deepcopy(item)}

    return (await edit_crate(bot_data, user_id, replace))[0]
