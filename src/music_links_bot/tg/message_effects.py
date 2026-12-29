"""Mark successful publication with a Telegram reaction."""

from __future__ import annotations

import logging

from telegram.error import TelegramError

LOGGER = logging.getLogger(__name__)
PUBLISHED_REACTION = "🎉"


async def celebrate(bot, query, *, edit) -> bool:
    """Turn the card into its success screen in place and mark it with 🎉.

    The card stays where it is: nothing in the chat disappears and comes
    back as a new message. Telegram's confetti exists only on new messages,
    so the reaction is the celebration. Returns whether it was added.
    """
    await edit()
    message = getattr(query, "message", None)
    message_id = getattr(message, "message_id", None)
    if message is None or not isinstance(message_id, int):
        return False
    from telegram import ReactionTypeEmoji

    try:
        await bot.set_message_reaction(
            chat_id=message.chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(PUBLISHED_REACTION)],
        )
    except TelegramError:
        LOGGER.debug("Could not mark the published card", exc_info=True)
        return False
    return True
