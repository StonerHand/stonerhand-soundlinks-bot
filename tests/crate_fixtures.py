"""Seed collection snapshots through the same atomic update as edits."""

from music_links_bot.state.bot_crate import _edit_record


async def save_crate(bot_data, user_id, items):
    await _edit_record(bot_data, user_id, lambda record: record.update(items=items))
