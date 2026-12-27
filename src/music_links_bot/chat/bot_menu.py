from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html import escape
from importlib.resources import files
from typing import Any

from telegram import InlineKeyboardMarkup, Message, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import ContextTypes

from music_links_bot.chat.bot_admin import stats_text
from music_links_bot.chat.bot_preferences import preferences_view
from music_links_bot.chat.bot_recent import render_drafts_view, render_search_view
from music_links_bot.chat.bot_ui import (
    build_create_keyboard,
    build_home_text,
    build_onboarding_keyboard,
    build_privacy_keyboard,
    build_section_keyboard,
    build_start_keyboard,
)
from music_links_bot.chat.privacy import delete_user_data
from music_links_bot.core.constants import channel_target
from music_links_bot.core.i18n import get_text, resolve_lang
from music_links_bot.editor.bot_builder import active_card_label
from music_links_bot.lookup.input_routing import input_prompt_markup
from music_links_bot.state.bot_crate import load_crate
from music_links_bot.state.bot_runtime import (
    BotRuntime,
    CallbackAction,
    UserSession,
    encode_callback,
)
from music_links_bot.state.bot_storage import load_draft
from music_links_bot.tg.telegram_buttons import button as InlineKeyboardButton

LOGGER = logging.getLogger(__name__)

MENU_START = "menu:start"
MENU_HELP = "menu:help"
MENU_GUIDE = "menu:guide"
MENU_PLATFORMS = "menu:platforms"
MENU_DEMO = "menu:demo"
MENU_MORE = "menu:more"
MENU_DRAFTS = "menu:drafts"
MENU_RECENT = "menu:recent"
MENU_PRIVACY = "menu:privacy"
MENU_KEYS = frozenset(
    {
        MENU_START,
        MENU_HELP,
        MENU_GUIDE,
        MENU_PLATFORMS,
        MENU_DEMO,
        MENU_MORE,
        MENU_DRAFTS,
        MENU_RECENT,
        MENU_PRIVACY,
    }
)


def update_lang(update: Update) -> str:
    user = update.effective_user
    return resolve_lang(user.language_code if user else None)


def runtime_for(context: ContextTypes.DEFAULT_TYPE) -> BotRuntime:
    runtime = context.application.bot_data.get("runtime")
    if not isinstance(runtime, BotRuntime):
        runtime = BotRuntime(context.application.bot_data.get("kv_store"))
        context.application.bot_data["runtime"] = runtime
    return runtime


async def home_state(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> tuple[int, bool]:
    items = await load_crate(context.application.bot_data, user_id)
    admin_chat_id = context.application.bot_data.get("admin_chat_id")
    return len(items), admin_chat_id is not None and user_id == admin_chat_id


async def _active_home_card(
    context: ContextTypes.DEFAULT_TYPE,
    runtime: BotRuntime,
    session: UserSession,
    *,
    lang: str,
) -> tuple[str | None, str | None]:
    draft_id = session.active_draft_id
    if not draft_id:
        return None, None
    draft = await load_draft(context, draft_id)
    if draft is None or draft.get("deleted_at"):
        session.active_draft_id = ""
        await runtime.save_session(session)
        return None, None
    return draft_id, active_card_label(draft, get_text(lang, "home_continue"))


async def remember_fresh_home_message(
    context: ContextTypes.DEFAULT_TYPE,
    runtime: BotRuntime,
    session: UserSession,
    *,
    chat_id: int,
    sent: Message,
) -> None:
    """Remember the newest menu. Older menus stay in the chat and keep
    working: deleting them made messages vanish under the user."""
    del context
    message_id = getattr(sent, "message_id", None)
    if not isinstance(message_id, int) or message_id <= 0:
        return
    session.home_chat_id = chat_id
    session.home_message_id = message_id
    await runtime.save_session(session)


async def home_view(query, context, *, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    user = query.from_user
    user_id = user.id if user else 0
    runtime = runtime_for(context)
    (crate_count, is_admin), session = await asyncio.gather(
        home_state(context, user_id),
        runtime.get_session(user_id, lang=lang),
    )
    active_draft_id, active_draft_label = await _active_home_card(
        context, runtime, session, lang=lang
    )
    pending = await queue_count(context, is_admin)
    summary = (
        await owner_summary(context, session, queued=pending, lang=lang)
        if is_admin
        else ""
    )
    return (
        build_home_text(
            lang=lang,
            first_name=user.first_name if user else "",
            crate_count=crate_count,
            is_admin=is_admin,
            first_visit=not session.onboarding_seen and not active_draft_id,
            summary=summary,
        ),
        build_start_keyboard(
            context.bot.username,
            lang=lang,
            crate_count=crate_count,
            is_admin=is_admin,
            show_example=not session.onboarding_seen and not active_draft_id,
            active_draft_id=active_draft_id,
            active_draft_label=active_draft_label,
            queue_count=pending,
            first_visit=not session.onboarding_seen and not active_draft_id,
        ),
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from music_links_bot.chat.release_panel import start_release_panel, start_soundtrack

    if await start_release_panel(update, context) or await start_soundtrack(
        update, context
    ):
        return
    message = update.message
    if message is None:
        return
    lang = update_lang(update)
    user_id = update.effective_user.id if update.effective_user else message.chat_id
    runtime = runtime_for(context)
    if not await runtime.claim_intent(user_id, kind="command", value="start"):
        return
    session, (crate_count, is_admin) = await asyncio.gather(
        runtime.get_session(user_id, lang=lang),
        home_state(context, user_id),
    )
    active_draft_id, active_draft_label = await _active_home_card(
        context, runtime, session, lang=lang
    )
    first_visit = message.chat.type == "private" and not session.welcome_seen
    pending = await queue_count(context, is_admin)
    summary = (
        await owner_summary(context, session, queued=pending, lang=lang)
        if is_admin and session.onboarding_seen
        else ""
    )
    if first_visit:
        session.welcome_seen = await _send_first_visit_demo(message, lang=lang)
    sent = await message.reply_text(
        build_home_text(
            lang=lang,
            first_name=update.effective_user.first_name
            if update.effective_user
            else "",
            crate_count=crate_count,
            is_admin=is_admin,
            first_visit=not session.onboarding_seen and not session.active_draft_id,
            summary=summary,
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=build_start_keyboard(
            context.bot.username,
            lang=lang,
            crate_count=crate_count,
            is_admin=is_admin,
            show_tour=not session.onboarding_seen,
            show_example=not session.onboarding_seen and not session.active_draft_id,
            active_draft_id=active_draft_id,
            active_draft_label=active_draft_label,
            queue_count=pending,
            first_visit=not session.onboarding_seen and not session.active_draft_id,
        ),
    )
    if message.chat.type == "private":
        await remember_fresh_home_message(
            context, runtime, session, chat_id=message.chat_id, sent=sent
        )


async def _send_first_visit_demo(message: Message, *, lang: str) -> bool:
    """A single branded introduction; the interactive menu still works on failure."""
    try:
        resource = files("music_links_bot").joinpath("assets/brandmark.png")
        from music_links_bot.tg.message_effects import send_with_effect

        with resource.open("rb") as photo:
            payload = photo.read()
        await send_with_effect(
            message.reply_photo,
            photo=payload,
            caption=get_text(lang, "welcome_demo_caption"),
        )
        return True
    except (AttributeError, OSError, TelegramError, TypeError):
        LOGGER.debug("Could not send welcome artwork")
        return False


async def _reply_only_to_sender(message: Message, context, text: str) -> bool:
    """In a group, answer a command so only its sender sees it (Bot API 10.2).

    The answer carries a link to the private chat instead of menu buttons:
    menu callbacks edit their message, which an ephemeral message does not
    allow. Returns False to fall back to a regular reply.
    """
    from music_links_bot.tg.ephemeral import (
        ephemeral_group_replies_enabled,
        send_ephemeral_message,
    )

    if (
        message.chat.type not in {"group", "supergroup"}
        or message.from_user is None
        or not ephemeral_group_replies_enabled()
    ):
        return False
    lang = resolve_lang(message.from_user.language_code)
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    get_text(lang, "group_open_bot"),
                    url=f"https://t.me/{context.bot.username}",
                )
            ]
        ]
    )
    return await send_ephemeral_message(
        context.bot.token,
        message.chat_id,
        message.from_user.id,
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    lang = update_lang(update)
    if await _reply_only_to_sender(
        update.message, context, menu_text(MENU_HELP, lang=lang)
    ):
        return
    await reply_with_menu(update.message, context, MENU_HELP, lang=lang)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    lang = update_lang(update)
    runtime = runtime_for(context)
    session = await runtime.get_session(user.id, lang=lang)
    pending = dict(session.pending_input)
    if not pending:
        cancelled = await runtime.cancel_request_durable(user.id)
        await message.reply_text(
            get_text(lang, "request_cancelled" if cancelled else "input_nothing")
        )
        return
    session.pending_input = {}
    await runtime.save_session(session)
    # Only the "send me the text" prompt goes; the card being edited stays.
    message_id = pending.get("prompt_message_id")
    if isinstance(message_id, int) and message_id > 0:
        try:
            await context.bot.delete_message(
                chat_id=int(pending.get("editor_chat_id") or message.chat_id),
                message_id=message_id,
            )
        except TelegramError:
            LOGGER.debug("Could not clean up cancelled native input", exc_info=True)
    await message.reply_text(get_text(lang, "input_cancelled"))


async def guide_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    lang = update_lang(update)
    if message.chat.type == "private":
        await reply_with_menu(message, context, MENU_GUIDE, lang=lang)
        return
    user_id = update.effective_user.id if update.effective_user else message.chat_id
    crate_count, _is_admin = await home_state(context, user_id)
    sent = await message.reply_text(
        menu_text(MENU_GUIDE, lang=lang),
        parse_mode=ParseMode.HTML,
        reply_markup=build_section_keyboard(
            context.bot.username,
            lang=lang,
            crate_count=crate_count,
            active="guide",
        ),
    )
    if message.chat.type in {"group", "supergroup", "channel"}:
        try:
            await sent.pin(disable_notification=True)
        except (BadRequest, Forbidden):
            LOGGER.info("Could not pin guide in chat %s", message.chat_id)


async def platforms_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is not None:
        await reply_with_menu(
            update.message,
            context,
            MENU_PLATFORMS,
            lang=update_lang(update),
        )


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    session = await runtime_for(context).get_session(user.id, lang=update_lang(update))
    text, keyboard = preferences_view(
        session,
        lang=update_lang(update),
        is_admin=_is_owner(
            context, update.effective_user.id if update.effective_user else 0
        ),
    )
    await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def privacy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    lang = update_lang(update)
    await message.reply_text(
        get_text(lang, "privacy_title"),
        parse_mode=ParseMode.HTML,
        reply_markup=build_privacy_keyboard(lang=lang),
    )


async def dispatch_privacy_action(query, context, action: CallbackAction) -> None:
    user = query.from_user
    if user is None:
        await query.answer()
        return
    lang = resolve_lang(user.language_code)
    if action.action == "confirm":
        await query.answer()
        await safe_edit(
            query,
            get_text(lang, "privacy_confirm"),
            build_privacy_keyboard(lang=lang, confirm=True),
        )
        return

    await query.answer()
    result = await delete_user_data(context, user.id)
    text = get_text(lang, "privacy_deleted").format(
        drafts=result.drafts,
        scheduled=result.scheduled_posts,
    )
    if not result.queue_available:
        text += get_text(lang, "privacy_deleted_queue_warning")
    await safe_edit(
        query,
        text,
        build_section_keyboard(
            context.bot.username,
            lang=lang,
            crate_count=0,
            active=None,
        ),
    )


async def channel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Check, in plain words, what the bot may do in a channel or group."""
    message = update.message
    if message is None:
        return
    lang = update_lang(update)
    user_id = update.effective_user.id if update.effective_user else 0
    if message.chat.type != "private":
        target: int | str | None = message.chat_id
    elif _is_owner(context, user_id):
        target = channel_target(context.application.bot_data)
    else:
        target = None
    rows = [
        [
            InlineKeyboardButton(
                get_text(lang, "tab_guide"),
                callback_data=encode_callback("menu", "guide"),
            )
        ]
    ]
    if target is None:
        await message.reply_text(
            get_text(lang, "channel_check_howto"),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return
    from music_links_bot.publishing.chat_access import check_publish_access

    # Always a fresh answer: the owner just changed the rights and asks again.
    context.application.bot_data.setdefault("publish_access_cache", {}).pop(
        str(target), None
    )
    access = await check_publish_access(context, target)
    lines = [get_text(lang, "channel_check_title").format(target=escape(str(target)))]
    if not access.checked:
        lines.append(get_text(lang, "channel_check_unknown"))
    else:
        lines.append(
            get_text(
                lang,
                "channel_check_post_ok" if access.allowed else "channel_check_post_no",
            )
        )
        lines.append(
            get_text(
                lang,
                "channel_check_delete_ok"
                if access.can_delete
                else "channel_check_delete_no",
            )
        )
        lines.append("")
        lines.append(
            get_text(
                lang,
                "channel_check_ready"
                if access.allowed and access.can_delete
                else "channel_check_fix",
            )
        )
    if await _reply_only_to_sender(message, context, "\n".join(lines)):
        return
    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def recent_view(
    query, context: ContextTypes.DEFAULT_TYPE, *, lang: str, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    """Search history now lives on the library search screen."""
    del page
    user_id = query.from_user.id if query.from_user else 0
    return await render_search_view(context, user_id=user_id, lang=lang)


def _is_owner(context, user_id: int) -> bool:
    admin_chat_id = context.application.bot_data.get("admin_chat_id")
    return admin_chat_id is not None and admin_chat_id == user_id


async def owner_summary(context, session, *, queued: int, lang: str) -> str:
    """One line for the owner: what went out this week and what is waiting."""
    import time as _time

    from music_links_bot.state.bot_storage import load_drafts

    ids = list(dict.fromkeys([*session.saved_draft_ids, *session.recent_draft_ids]))
    try:
        drafts = [draft for draft in await load_drafts(context, ids) if draft]
    except Exception:  # noqa: BLE001 — the summary is optional decoration
        return ""
    week_ago = _time.time() - 7 * 86400
    published = sum(
        1
        for draft in drafts
        if isinstance(draft.get("published_at"), (int, float))
        and draft["published_at"] >= week_ago
    )
    editable = sum(
        1
        for draft in drafts
        if not draft.get("published_at")
        and not draft.get("scheduled_at")
        and not draft.get("deleted_at")
    )
    from music_links_bot.editor.bot_editor_state import plural

    return get_text(lang, "home_owner_summary").format(
        published=plural(
            published, lang=lang, ru=("пост", "поста", "постов"), en=("post", "posts")
        ),
        queued=queued,
        drafts=plural(
            editable,
            lang=lang,
            ru=("черновик", "черновика", "черновиков"),
            en=("draft", "drafts"),
        ),
    )


async def queue_count(context: ContextTypes.DEFAULT_TYPE, is_admin: bool) -> int:
    """Pending channel posts, shown on the home screen only when there are some."""
    if not is_admin:
        return 0
    from music_links_bot.publishing.publish_queue import QueueStorageError, load_jobs

    try:
        return len(await load_jobs(context))
    except QueueStorageError:
        return 0


async def drafts_view(
    query, context: ContextTypes.DEFAULT_TYPE, *, lang: str, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    user_id = query.from_user.id if query.from_user else 0
    session = await runtime_for(context).get_session(user_id, lang=lang)
    from music_links_bot.state.bot_storage import load_drafts

    return await render_drafts_view(
        context,
        user_id=user_id,
        lang=lang,
        draft_ids=list(
            dict.fromkeys([*session.saved_draft_ids, *session.recent_draft_ids])
        ),
        filter_by=session.draft_filter,
        search=session.draft_query,
        load_many=load_drafts,
        page=page,
        load_draft=load_draft,
    )


async def safe_edit(
    query,
    text: str,
    keyboard: InlineKeyboardMarkup | None,
    *,
    preview_url: str | None = None,
) -> None:
    from music_links_bot.cards.keyboards import _build_link_preview_options

    try:
        await query.edit_message_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            **(
                {
                    "link_preview_options": _build_link_preview_options(
                        preview_url, prefer_large_media=True
                    )
                }
                if preview_url
                else {}
            ),
        )
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            raise


@dataclass(frozen=True, slots=True)
class _MenuTap:
    query: Any
    context: Any
    action: CallbackAction
    lang: str

    @property
    def user_id(self) -> int:
        return self.query.from_user.id if self.query.from_user else 0

    @property
    def page(self) -> int:
        try:
            return max(0, int(self.action.payload or 0))
        except ValueError:
            return 0

    async def session(self):
        return await runtime_for(self.context).get_session(self.user_id, lang=self.lang)


Screen = tuple[str, InlineKeyboardMarkup]


async def dispatch_menu_action(query, context, action: CallbackAction) -> None:
    """Every menu button is one screen builder; a builder that answered the
    tap itself (an owner-only alert) returns None."""
    tap = _MenuTap(
        query,
        context,
        action,
        resolve_lang(query.from_user.language_code if query.from_user else None),
    )
    build: Callable[[_MenuTap], Awaitable[Screen | None]] = (
        _onboarding_screen
        if action.action.startswith("onboard")
        else _MENU_SCREENS.get(action.action, _section_screen)
    )
    screen = await build(tap)
    if screen is None:
        return
    await query.answer()
    await safe_edit(query, *screen)


async def legacy_menu_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Buttons from before versioned callbacks ("menu:help") open the same screens."""
    query = update.callback_query
    if query is None:
        return
    menu_key = query.data if query.data in MENU_KEYS else MENU_START
    await dispatch_menu_action(
        query, context, CallbackAction("menu", menu_key.removeprefix("menu:"))
    )


async def _onboarding_screen(tap: _MenuTap) -> Screen:
    step = tap.action.action.removeprefix("onboard") or "1"
    if step == "done":
        session = await tap.session()
        session.onboarding_seen = True
        await runtime_for(tap.context).save_session(session)
        return await home_view(tap.query, tap.context, lang=tap.lang)
    step_number = max(1, min(3, int(step)))
    return (
        get_text(tap.lang, f"onboarding_{step_number}"),
        build_onboarding_keyboard(step_number, tap.lang),
    )


async def _stats_screen(tap: _MenuTap) -> Screen | None:
    crate_count, is_admin = await home_state(tap.context, tap.user_id)
    if not is_admin:
        await tap.query.answer(get_text(tap.lang, "ed_admin_only"), show_alert=True)
        return None
    return (
        escape(await stats_text(tap.context, include_private=True)),
        build_section_keyboard(
            tap.context.bot.username,
            lang=tap.lang,
            crate_count=crate_count,
            active=None,
        ),
    )


async def _library_screen(tap: _MenuTap) -> Screen:
    """The post library, its filter and its search."""
    session = await tap.session()
    action, message = tap.action, tap.query.message
    if action.action == "postsearch" and message is not None:
        prompt = await message.reply_text(
            get_text(tap.lang, "posts_search_prompt"),
            reply_markup=input_prompt_markup(tap.lang),
        )
        session.pending_input = {
            "kind": "library_search",
            "created_at": int(time.time()),
            "prompt_message_id": prompt.message_id,
        }
        await runtime_for(tap.context).save_session(session)
        return await render_search_view(tap.context, user_id=tap.user_id, lang=tap.lang)
    if action.action == "postfilter" and action.payload in _POST_FILTERS:
        session.draft_filter = action.payload
    elif action.action == "postsearch_clear":
        session.draft_query = ""
    await runtime_for(tap.context).save_session(session)
    return await drafts_view(tap.query, tap.context, lang=tap.lang)


async def _create_screen(tap: _MenuTap) -> Screen:
    session = await tap.session()
    session.pending_input = {}
    await runtime_for(tap.context).save_session(session)
    return get_text(tap.lang, "create_prompt"), build_create_keyboard(lang=tap.lang)


async def _more_screen(tap: _MenuTap) -> Screen:
    return preferences_view(
        await tap.session(),
        lang=tap.lang,
        is_admin=_is_owner(tap.context, tap.user_id),
    )


async def _privacy_screen(tap: _MenuTap) -> Screen:
    return get_text(tap.lang, "privacy_title"), build_privacy_keyboard(lang=tap.lang)


async def _section_screen(tap: _MenuTap) -> Screen:
    """Help, guide, platforms, demo; anything unknown opens the start text."""
    menu_key = _SECTION_KEYS.get(tap.action.action, MENU_START)
    crate_count, _is_admin = await home_state(tap.context, tap.user_id)
    return (
        menu_text(menu_key, lang=tap.lang),
        build_section_keyboard(
            tap.context.bot.username,
            lang=tap.lang,
            crate_count=crate_count,
            active=tap.action.action,
        ),
    )


_POST_FILTERS = frozenset({"all", "draft", "scheduled", "published", "saved"})
_SECTION_KEYS = {
    "help": MENU_HELP,
    "guide": MENU_GUIDE,
    "platforms": MENU_PLATFORMS,
    "demo": MENU_DEMO,
}
_MENU_SCREENS: dict[str, Callable[[_MenuTap], Awaitable[Screen | None]]] = {
    "start": lambda tap: home_view(tap.query, tap.context, lang=tap.lang),
    "stats": _stats_screen,
    "library": _library_screen,
    "postfilter": _library_screen,
    "postsearch": _library_screen,
    "postsearch_clear": _library_screen,
    "drafts": lambda tap: drafts_view(
        tap.query, tap.context, lang=tap.lang, page=tap.page
    ),
    "recent": lambda tap: recent_view(
        tap.query, tap.context, lang=tap.lang, page=tap.page
    ),
    "create": _create_screen,
    "more": _more_screen,
    "privacy": _privacy_screen,
}


async def reply_with_menu(
    message: Message,
    context: ContextTypes.DEFAULT_TYPE,
    menu_key: str,
    *,
    lang: str = "ru",
) -> None:
    runtime = runtime_for(context)
    subject_id = message.from_user.id if message.from_user else message.chat_id
    crate_count, _is_admin = await home_state(context, subject_id)
    session = (
        await runtime.get_session(subject_id, lang=lang)
        if message.chat.type == "private"
        else None
    )
    sent = await message.reply_text(
        menu_text(menu_key, lang=lang),
        parse_mode=ParseMode.HTML,
        reply_markup=build_section_keyboard(
            context.bot.username,
            lang=lang,
            crate_count=crate_count,
            active=menu_key.removeprefix("menu:"),
        ),
    )
    if session is not None:
        await remember_fresh_home_message(
            context,
            runtime,
            session,
            chat_id=message.chat_id,
            sent=sent,
        )


def menu_text(menu_key: str, *, lang: str = "ru") -> str:
    return get_text(
        lang,
        {
            MENU_HELP: "menu_help",
            MENU_DEMO: "menu_demo",
            MENU_GUIDE: "menu_guide",
            MENU_PLATFORMS: "menu_platforms",
            MENU_MORE: "menu_more",
            MENU_PRIVACY: "privacy_title",
        }.get(menu_key, "menu_start"),
    )
