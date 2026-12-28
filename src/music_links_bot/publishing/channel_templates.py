from __future__ import annotations

import hashlib

from music_links_bot.state.durable_state import (
    delete_value,
)
from music_links_bot.state.kvstore import KVStore

TEMPLATE_SCHEMA_VERSION = 2


def _template_key(target: int | str, *, version: int = TEMPLATE_SCHEMA_VERSION) -> str:
    digest = hashlib.sha256(str(target).casefold().encode()).hexdigest()[:20]
    return f"channel:template:v{version}:{digest}"


async def clear_channel_template(context, target: int | str) -> None:
    key = _template_key(target)
    context.application.bot_data.setdefault("channel_templates", {}).pop(key, None)
    kv: KVStore | None = context.application.bot_data.get("kv_store")
    if kv is not None:
        await delete_value(kv, key)
        await delete_value(kv, _template_key(target, version=1))
