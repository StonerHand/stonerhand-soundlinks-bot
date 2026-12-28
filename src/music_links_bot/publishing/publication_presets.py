from __future__ import annotations

import hashlib

from music_links_bot.state.durable_state import delete_value
from music_links_bot.state.kvstore import KVStore


def _key(user_id: int) -> str:
    digest = hashlib.sha256(str(user_id).encode()).hexdigest()[:20]
    return f"publication:presets:v1:{digest}"


async def clear_presets(context, user_id: int) -> None:
    key = _key(user_id)
    context.application.bot_data.setdefault("publication_presets", {}).pop(key, None)
    kv: KVStore | None = context.application.bot_data.get("kv_store")
    if kv is not None:
        await delete_value(kv, key)
