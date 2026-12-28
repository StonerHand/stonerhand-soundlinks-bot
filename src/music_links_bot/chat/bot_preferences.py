from __future__ import annotations

import json
import re

from telegram import InlineKeyboardMarkup, Update
from telegram.ext import Application

from music_links_bot.artwork.cover_style import brand_label, cover_label_context
from music_links_bot.core.config import is_owner
from music_links_bot.core.constants import channel_target
from music_links_bot.core.i18n import (
    get_text,
    language_context,
    preferred_language,
    resolve_lang,
)
from music_links_bot.core.release_preferences import (
    PresentationPreferences,
    current_presentation,
    normalize_annotations,
    presentation_context,
)
from music_links_bot.core.release_presentation import apply_preset
from music_links_bot.lookup.input_routing import input_prompt_markup
from music_links_bot.state.bot_runtime import BotRuntime, UserSession, encode_callback
from music_links_bot.state.durable_state import state_scope
from music_links_bot.state.kvstore import KVUnavailableError
from music_links_bot.tg.telegram_buttons import button

DESIGN_KEY = "settings:publication:v3"


def apply_shared_design(session: UserSession, defaults: object) -> None:
    if not isinstance(defaults, dict):
        raise KVUnavailableError("Invalid publication settings")
    data = defaults
    channel = data.get("channel", "")
    if not isinstance(channel, str) or (
        channel and not re.fullmatch(r"-100[0-9]{5,16}", channel)
    ):
        raise KVUnavailableError("Invalid publication channel")
    session.default_hashtags = "off" if data.get("tags") == "off" else "auto"
    session.preferred_lang = "en" if data.get("language") == "en" else "ru"
    preferred_language.set(session.preferred_lang)
    current_presentation.set(
        PresentationPreferences(
            layout="column",
            hashtags=session.default_hashtags == "auto",
            tracklist=data.get("tracklist") != "off",
            channel=channel,
            annotations=normalize_annotations(session.collection_annotations),
        )
    )


class LocalizedApplication(Application):
    """Scope a saved language to one update, including concurrent webhooks."""

    __slots__ = ()

    async def process_update(self, update: object) -> None:
        from music_links_bot.state.user_state import generation_key, user_state_scope

        with (
            state_scope(),
            language_context(None),
            presentation_context(),
            cover_label_context(self.bot_data.get("local_brand_label")),
        ):
            runtime = self.bot_data.get("runtime")
            user = update.effective_user if isinstance(update, Update) else None
            kv = self.bot_data.get("kv_store")
            try:
                defaults = self.bot_data.get("design_defaults", {})
                scope_kwargs: dict = {}
                session_kwargs: dict = {}
                batch = getattr(kv, "mget_required", None)
                if (
                    callable(batch)
                    and isinstance(runtime, BotRuntime)
                    and runtime.kv is kv
                ):
                    # The privacy fence, the session and the owner's cover
                    # label are read in one round trip at the start of an update.
                    from music_links_bot.artwork.brand_settings import (
                        BRAND_LABEL_KEY,
                        apply_stored_label,
                    )

                    if not user or user.id <= 0:
                        label, design_raw = await batch([BRAND_LABEL_KEY, DESIGN_KEY])
                        generation = session_raw = None
                    else:
                        generation, session_raw, label, design_raw = await batch(
                            [
                                generation_key(user.id),
                                runtime.session_key(user.id),
                                BRAND_LABEL_KEY,
                                DESIGN_KEY,
                            ]
                        )
                    apply_stored_label(label)
                    try:
                        defaults = (
                            json.loads(design_raw) if design_raw is not None else {}
                        )
                    except (TypeError, ValueError) as exc:
                        raise KVUnavailableError("Invalid design settings") from exc
                    scope_kwargs["generation"] = generation
                    session_kwargs["prefetched_raw"] = session_raw
                async with user_state_scope(kv, user.id if user else 0, **scope_kwargs):
                    if user is not None and isinstance(runtime, BotRuntime):
                        session = await runtime.get_session(
                            user.id,
                            lang=resolve_lang(user.language_code),
                            **session_kwargs,
                        )
                        apply_shared_design(session, defaults)
                    else:
                        apply_shared_design(UserSession(user_id=0), defaults)
                    await super().process_update(update)
            except KVUnavailableError as exc:
                await self.process_error(update, error=exc)

    async def process_error(self, update, error, job=None, coroutine=None):
        from music_links_bot.state.state_mutations import StateConflictError
        from music_links_bot.tg.update_execution import current_execution

        execution = current_execution.get()
        if execution is not None and not isinstance(error, StateConflictError):
            execution.error = error
        return await super().process_error(
            update, error=error, job=job, coroutine=coroutine
        )


def apply_preferences(draft: dict, session: UserSession) -> None:
    if session.preferred_lang:
        draft["lang"] = session.preferred_lang
    if draft.get("item", {}).get("kind", "song") in {"song", "album"}:
        apply_preset(draft, "cover")
        draft.update(
            delivery_mode="auto",
            post_style="classic",
            listen_mode="link",
            as_photo=bool(draft["item"].get("thumbnail_url")),
        )
    draft.pop("platforms", None)
    draft.pop("custom_tags", None)
    draft["hashtags"] = current_presentation.get().hashtags
    draft["quote"] = bool(draft.get("prefix"))


def preferences_view(
    session, *, lang, section="open", origin="", is_admin=False, data=None
):
    def cb(label, action, value=""):
        return button(label, callback_data=encode_callback("prefs", action, value))

    def t(key):
        return get_text(lang, key)

    back = button(t("home_back"), callback_data=encode_callback("menu", "start"))
    if not is_admin:
        return t("simple_owner"), InlineKeyboardMarkup([[back]])
    if section == "reset":
        return t("simple_prompt"), InlineKeyboardMarkup(
            [[cb(t("simple_yes"), "reset", "confirm")], [cb(t("cancel"), "open")]]
        )
    prefs = current_presentation.get()

    def toggle(key, action, on):
        return [cb(("✓ " if on else "○ ") + t(key), action, "off" if on else "on")]

    rows = [
        [cb(t("pref_brand_label").format(value=brand_label()), "label")],
        toggle("simple_tags", "tags", prefs.hashtags),
        toggle("simple_list", "tracklist", prefs.tracklist),
        [cb(f"{t('simple_channel')} · {channel_target(data or {})}", "channel")],
        [
            cb(
                t("simple_lang") + (" · English" if lang == "en" else " · Русский"),
                "language",
                "ru" if lang == "en" else "en",
            )
        ],
        [cb(t("simple_reset"), "reset")],
        [back],
    ]
    return t("home_more"), InlineKeyboardMarkup(rows)


async def save_globals(data, session, patch):
    from music_links_bot.state.state_mutations import mutate_json

    kv = data.get("kv_store")

    def update(current):
        value = {**(current or {}), **patch}
        return value

    if kv is None:
        value = data.setdefault("design_defaults", {})
        value.update(patch)
    else:
        value = await mutate_json(kv, DESIGN_KEY, update, ttl_seconds=10 * 365 * 86400)
    apply_shared_design(session, value)


async def dispatch_preferences(query, context, action):
    from music_links_bot.chat.bot_menu import runtime_for, safe_edit

    user = query.from_user
    lang = resolve_lang(user.language_code if user else None)
    if (
        not user
        or not is_owner(context, user.id)
        or not query.message
        or query.message.chat_id != user.id
    ):
        await query.answer(get_text(lang, "simple_owner"), show_alert=True)
        return
    runtime = runtime_for(context)
    data = context.application.bot_data
    session = await runtime.get_session(user.id, lang=lang)
    section = action.action
    if section in {"label", "channel"}:
        await _start_brand_label_input(
            query, context, runtime, session, channel=section == "channel"
        )
        return
    patch = {}
    if section == "reset" and action.payload == "confirm":
        patch = {"language": "ru", "channel": "", "tags": "on", "tracklist": "on"}
    elif action.payload in {
        "tags": {"off", "on"},
        "tracklist": {"off", "on"},
        "language": {"ru", "en"},
    }.get(section, set()):
        patch = {section: action.payload}
    if patch:
        if section == "reset":
            from music_links_bot.artwork.brand_settings import (
                BRAND_LABEL_KEY,
                apply_stored_label,
            )

            if runtime.kv is not None:
                await runtime.kv.reset_publication_settings(
                    DESIGN_KEY, BRAND_LABEL_KEY, patch
                )
            else:
                data["design_defaults"] = patch
            apply_shared_design(session, patch)
            apply_stored_label(None)
            data.pop("local_brand_label", None)
        else:
            await save_globals(data, session, patch)
        section = "open"
        lang = resolve_lang(None)
    text, keyboard = preferences_view(
        session, lang=lang, section=section, is_admin=True, data=data
    )
    await query.answer(get_text(lang, "settings_saved") if patch else None)
    await safe_edit(query, text, keyboard)


async def _start_brand_label_input(
    query, context, runtime, session, *, channel=False
) -> None:
    """Ask the owner for the cover signature text with a native reply prompt."""
    import time

    lang = resolve_lang(query.from_user.language_code)
    if query.message is None:
        await query.answer()
        return
    prompt = await query.message.reply_text(
        get_text(lang, "simple_target" if channel else "pref_brand_label_prompt"),
        parse_mode="HTML",
        reply_markup=input_prompt_markup(lang),
    )
    session.pending_input = {
        "kind": "channel_target" if channel else "brand_label",
        "created_at": int(time.time()),
        "prompt_message_id": prompt.message_id,
        "editor_chat_id": query.message.chat_id,
        "editor_message_id": query.message.message_id,
    }
    await runtime.save_session(session)
    await query.answer()
