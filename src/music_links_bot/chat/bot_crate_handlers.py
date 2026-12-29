from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from music_links_bot.artwork.collection_collage import prepare_preview
from music_links_bot.cards.sharing import (
    add_share_button,
    crate_urls,
    prepare_share_query,
)
from music_links_bot.chat.bot_menu import runtime_for, safe_edit, update_lang
from music_links_bot.chat.crate_view import render_crate
from music_links_bot.core.config import is_owner as is_publisher
from music_links_bot.core.constants import channel_target
from music_links_bot.core.i18n import get_text, resolve_lang
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.release_preferences import release_preference_key
from music_links_bot.lookup.input_routing import input_prompt_markup
from music_links_bot.state.bot_crate import (
    clear_with_undo,
    crate_revision,
    crate_undo,
    item_index,
    load_crate_record,
    load_crate_snapshot,
    move_crate_item,
    remove_with_undo,
    undo_crate_edit,
)
from music_links_bot.state.bot_runtime import CallbackAction, encode_callback
from music_links_bot.tg.telegram_buttons import button as InlineKeyboardButton


async def crate_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    user_id = update.effective_user.id if update.effective_user else message.chat_id
    text, keyboard = await load_crate_view(context, user_id, lang=update_lang(update))
    await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def crate_view(
    context, user_id: int, items: list, *, lang: str, title, intro="", **options
):
    """The collection screen with this user's share and publish buttons."""
    return render_crate(
        items,
        intro=intro,
        lang=lang,
        title=title,
        target=channel_target(context.application.bot_data),
        share_query=await prepare_share_query(
            context.application.bot_data.get("kv_store"), crate_urls(items) or []
        ),
        can_publish=is_publisher(context, user_id),
        **options,
    )


async def load_crate_view(context, user_id: int, *, lang: str, items=None):
    record, title = await load_crate_snapshot(context.application.bot_data, user_id)
    return await crate_view(
        context,
        user_id,
        record["items"] if items is None else items,
        lang=lang,
        title=title,
        intro=record.get("intro", ""),
        can_undo=crate_undo(record) is not None,
    )


@dataclass(slots=True)
class _CrateTap:
    """One button press on the collection screen and what it acts on."""

    query: Any
    context: Any
    action: CallbackAction
    lang: str
    user_id: int
    title: str
    items: list[dict]
    intro: str
    can_undo: bool

    @property
    def bot_data(self) -> dict:
        return self.context.application.bot_data

    @property
    def reference(self) -> str:
        return self.action.payload


@dataclass(slots=True)
class _CrateChange:
    items: list[dict]
    selected: int | None = None
    notice: str | None = None
    can_undo: bool = False


async def dispatch_crate_action(query, context, action: CallbackAction) -> None:
    if query.from_user is None:
        await query.answer()
        return
    user_id = query.from_user.id
    bot_data = context.application.bot_data
    record, title = await load_crate_snapshot(bot_data, user_id)
    tap = _CrateTap(
        query=query,
        context=context,
        action=action,
        lang=resolve_lang(query.from_user.language_code),
        user_id=user_id,
        title=title,
        items=record["items"],
        intro=record.get("intro", ""),
        can_undo=crate_undo(record) is not None,
    )
    if (
        action.action in {"up", "down", "remove", "select"}
        and tap.reference.isdigit()
        and len(tap.reference) < 3
    ):
        # Old positional controls cannot safely identify an item after reordering.
        await query.answer(get_text(tap.lang, "state_conflict"), show_alert=True)
        await _show_list(tap, _CrateChange(tap.items, can_undo=tap.can_undo))
        return
    screen = _CRATE_SCREENS.get(action.action)
    if screen is not None:
        await screen(tap)
        return
    change = _CRATE_CHANGES.get(action.action)
    if change is None:
        await query.answer()
        return
    result = await change(tap)
    await query.answer(result.notice)
    await _show_list(tap, result)


async def _show_list(tap: _CrateTap, change: _CrateChange) -> None:
    text, keyboard = await crate_view(
        tap.context,
        tap.user_id,
        change.items,
        lang=tap.lang,
        title=tap.title,
        intro=tap.intro,
        selected_index=change.selected,
        can_undo=change.can_undo,
    )
    await safe_edit(tap.query, text, keyboard)


async def _set_pending(tap: _CrateTap, pending: dict) -> None:
    runtime = runtime_for(tap.context)
    session = await runtime.get_session(tap.user_id, lang=tap.lang)
    session.pending_input = pending
    await runtime.save_session(session)


# Screens: actions that answer with a screen of their own.


async def _ask_for_links(tap: _CrateTap) -> None:
    replacing = tap.action.action == "replace"
    if replacing and item_index(tap.items, tap.reference) < 0:
        await tap.query.answer(get_text(tap.lang, "ed_expired"), show_alert=True)
        return
    if tap.query.message is None:
        await tap.query.answer()
        return
    await _set_pending(
        tap,
        {
            "kind": "collection_replace" if replacing else "collection_links",
            "release_key": tap.reference,
            "created_at": int(time.time()),
        },
    )
    await tap.query.answer()
    back = InlineKeyboardButton(
        get_text(tap.lang, "cancel"), callback_data=encode_callback("crate", "open")
    )
    await safe_edit(
        tap.query,
        get_text(
            tap.lang, "crate_replace_prompt" if replacing else "crate_links_prompt"
        ),
        InlineKeyboardMarkup([[back]]),
    )


async def _ask_for_annotation(tap: _CrateTap) -> None:
    message = tap.query.message
    if message is None or not any(
        release_preference_key(TrackMatch(**{"links": {}, **entry["item"]}))
        == tap.reference
        for entry in tap.items
        if isinstance(entry.get("item"), dict)
    ):
        await tap.query.answer(get_text(tap.lang, "ed_expired"), show_alert=True)
        return
    prompt = await message.reply_text(
        get_text(tap.lang, f"crate_{tap.action.action}_prompt"),
        reply_markup=input_prompt_markup(tap.lang),
    )
    await _set_pending(
        tap,
        {
            "kind": f"crate_{tap.action.action}",
            "release_key": tap.reference,
            "editor_chat_id": message.chat_id,
            "editor_message_id": message.message_id,
            "prompt_message_id": prompt.message_id,
            "created_at": int(time.time()),
        },
    )
    await tap.query.answer()


async def _rename(tap: _CrateTap) -> None:
    await _start_rename(
        tap.query,
        tap.context,
        user_id=tap.user_id,
        lang=tap.lang,
        comment=tap.action.action == "comment",
        revision=crate_revision(tap.items),
    )


async def _preview(tap: _CrateTap) -> None:
    await _show_preview(
        tap.query,
        tap.context,
        user_id=tap.user_id,
        lang=tap.lang,
        title=tap.title,
        items=tap.items,
        intro=tap.intro,
    )


async def _side_screen(tap: _CrateTap) -> None:
    await tap.query.answer()
    text, keyboard = render_crate(
        tap.items, lang=tap.lang, title=tap.title, screen=tap.action.action
    )
    await safe_edit(tap.query, text, keyboard)


async def _confirm_clear(tap: _CrateTap) -> None:
    await tap.query.answer()
    text, keyboard = render_crate(
        tap.items, lang=tap.lang, confirm_clear=True, title=tap.title
    )
    await safe_edit(tap.query, text, keyboard)


async def _publish(tap: _CrateTap) -> None:
    await _publish_crate(
        tap.query,
        tap.context,
        user_id=tap.user_id,
        lang=tap.lang,
        title=tap.title,
        revision=tap.reference,
        items=tap.items,
        intro=tap.intro,
        retry=tap.action.action == "retry_publish",
    )


# Changes: actions that edit the collection and redraw the list.


async def _move(tap: _CrateTap) -> _CrateChange:
    step = -1 if tap.action.action == "up" else 1
    items = await move_crate_item(tap.bot_data, tap.user_id, tap.reference, step)
    return _CrateChange(
        items,
        selected=item_index(items, tap.reference) if items else None,
        notice=get_text(tap.lang, "crate_order_updated"),
        can_undo=tap.can_undo,
    )


async def _select(tap: _CrateTap) -> _CrateChange:
    return _CrateChange(
        tap.items, selected=item_index(tap.items, tap.reference), can_undo=tap.can_undo
    )


async def _remove(tap: _CrateTap) -> _CrateChange:
    items, index = await remove_with_undo(tap.bot_data, tap.user_id, tap.reference)
    return _CrateChange(
        items,
        selected=min(index, len(items) - 1) if items and index >= 0 else None,
        notice=get_text(tap.lang, "crate_removed") if index >= 0 else None,
        can_undo=index >= 0 or tap.can_undo,
    )


async def _undo(tap: _CrateTap) -> _CrateChange:
    items, index = await undo_crate_edit(tap.bot_data, tap.user_id)
    return _CrateChange(
        items,
        selected=index,
        can_undo=index is None and tap.can_undo,
        notice=get_text(tap.lang, "crate_restored") if index is not None else None,
    )


async def _clear(tap: _CrateTap) -> _CrateChange:
    items, _ = await clear_with_undo(tap.bot_data, tap.user_id, tap.reference)
    return _CrateChange(
        items, notice=get_text(tap.lang, "crate_cleared"), can_undo=True
    )


async def _open(tap: _CrateTap) -> _CrateChange:
    if tap.action.action == "open":
        await _set_pending(tap, {})
    return _CrateChange(tap.items, can_undo=tap.can_undo)


_CRATE_SCREENS = {
    "add": _ask_for_links,
    "replace": _ask_for_links,
    "note": _ask_for_annotation,
    "section": _ask_for_annotation,
    "rename": _rename,
    "comment": _rename,
    "preview": _preview,
    "style": _side_screen,
    "more": _side_screen,
    "clear": _confirm_clear,
    "publish": _publish,
    "retry_publish": _publish,
}
_CRATE_CHANGES = {
    "up": _move,
    "down": _move,
    "select": _select,
    "remove": _remove,
    "undo": _undo,
    "clear_confirm": _clear,
    "clear_cancel": _open,
    "open": _open,
}


async def _publish_crate(
    query,
    context,
    *,
    user_id: int,
    lang: str,
    title: str,
    revision: str,
    items=None,
    intro="",
    retry=False,
) -> None:
    """Post the whole collection to the channel in one tap (owner only)."""
    from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

    from music_links_bot.cards.collection_plan import (
        build_collection_plan,
        collection_issues,
    )
    from music_links_bot.cards.keyboards import _build_link_preview_options
    from music_links_bot.cards.publication_contract import (
        RenderedPublication,
        require_valid_publication,
    )
    from music_links_bot.cards.sharing import make_channel_safe_keyboard
    from music_links_bot.chat.crate_view import (
        collection_delivery_id,
        publication_revision,
    )

    if not is_publisher(context, user_id):
        await query.answer(get_text(lang, "ed_admin_only"), show_alert=True)
        return
    if items is None:
        record = await load_crate_record(context.application.bot_data, user_id)
        items, intro = record["items"], record.get("intro", "")
    target = channel_target(context.application.bot_data)
    revision, _, attempt = revision.partition("~")
    if not items or revision != publication_revision(
        items, title, intro, target=target, lang=lang
    ):
        await query.answer(get_text(lang, "state_conflict"), show_alert=True)
        text, keyboard = await load_crate_view(context, user_id, lang=lang)
        await safe_edit(query, text, keyboard)
        return
    if any(issue.blocking for issue in collection_issues(items)):
        await query.answer(get_text(lang, "crate_fix_first"), show_alert=True)
        return
    from music_links_bot.publishing.delivery_receipts import (
        DeliveryBlockedError,
        begin_delivery,
        finish_delivery,
        load_delivery,
    )

    draft_id = f"crate-{user_id}-{collection_delivery_id(items, title, intro)}"
    if retry and (not attempt.isascii() or not attempt.isdigit() or len(attempt) > 8):
        await query.answer(get_text(lang, "state_conflict"), show_alert=True)
        return
    if not retry:
        receipt = await load_delivery(context, draft_id, target)
        if receipt and receipt.get("status") in {"sending", "uncertain", "sent"}:
            await _show_crate_delivery(query, lang, revision, receipt)
            return
    tracks = [
        TrackMatch(**{"links": {}, **entry["item"]})
        for entry in items
        if isinstance(entry.get("item"), dict)
    ]
    plan = build_collection_plan(
        tracks,
        context=context,
        title=title or get_text(lang, "crate_preview_title"),
        intro_html=intro,
        include_channel_button=False,
    )
    preview = await prepare_preview(
        plan.preview_url,
        context.application.bot_data.get("kv_store"),
        fallback=tracks[0].thumbnail_url,
    )
    keyboard = make_channel_safe_keyboard(plan.keyboard)
    require_valid_publication(
        RenderedPublication(
            text=plan.text,
            keyboard=keyboard,
            preview_url=preview,
            source_urls=plan.source_urls,
            found_count=len(tracks),
            requested_count=len(tracks),
        )
    )
    try:
        intent = await begin_delivery(
            context,
            {"editor_draft_id": draft_id, "chat_id": user_id},
            target,
            reviewed_attempt=int(attempt) if retry else None,
        )
    except DeliveryBlockedError as exc:
        await _show_crate_delivery(query, lang, revision, exc.receipt)
        return
    try:
        sent = await context.bot.send_message(
            chat_id=intent[1]["target"] if intent is not None else target,
            text=plan.text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            link_preview_options=_build_link_preview_options(
                preview, prefer_large_media=True
            ),
        )
    except TelegramError as exc:
        rejected = isinstance(exc, (BadRequest, Forbidden, RetryAfter))
        receipt = await finish_delivery(
            context, intent, sent=None, confirmed_not_sent=rejected
        )
        if rejected:
            await query.answer(get_text(lang, "ed_publish_failed"), show_alert=True)
        elif receipt is None:
            await query.answer(get_text(lang, "crate_uncertain"), show_alert=True)
        else:
            await _show_crate_delivery(query, lang, revision, receipt)
        return
    await finish_delivery(context, intent, sent=sent, confirmed_not_sent=False)
    await query.answer(get_text(lang, "ed_published_toast"))
    from music_links_bot.state.publication_state import _message_url

    url = getattr(sent, "link", None) or _message_url(
        target, getattr(sent, "message_id", None)
    )
    rows = []
    if url:
        rows.append(
            [InlineKeyboardButton(get_text(lang, "ed_open_publication"), url=url)]
        )
    rows.append(
        [
            InlineKeyboardButton(
                get_text(lang, "crate_back"),
                callback_data=encode_callback("crate", "open"),
            )
        ]
    )
    from music_links_bot.tg.message_effects import celebrate

    text = get_text(lang, "crate_published").format(count=len(tracks))
    keyboard = InlineKeyboardMarkup(rows)
    await celebrate(context.bot, query, edit=lambda: safe_edit(query, text, keyboard))


async def _show_crate_delivery(query, lang, revision, receipt):
    from music_links_bot.state.publication_state import _message_url

    status = receipt.get("status")
    if status == "sending" and receipt.get("started_at", 0) + 60 > time.time():
        await query.answer(get_text(lang, "action_busy"), show_alert=True)
        return
    rows = []
    if status == "sent":
        key = "delivery_already_sent"
        if url := _message_url(receipt.get("target"), receipt.get("message_id")):
            rows.append(
                [InlineKeyboardButton(get_text(lang, "ed_open_publication"), url=url)]
            )
    elif status in {"sending", "uncertain"}:
        key = "delivery_retry_question"
        rows.append(
            [
                InlineKeyboardButton(
                    get_text(lang, "delivery_retry_confirm"),
                    callback_data=encode_callback(
                        "crate", "retry_publish", f"{revision}~{receipt['attempt']}"
                    ),
                    style="danger",
                )
            ]
        )
    else:
        key = "ed_publish_failed"
    rows.append(
        [
            InlineKeyboardButton(
                get_text(lang, "crate_back"),
                callback_data=encode_callback("crate", "open"),
            )
        ]
    )
    await query.answer()
    await safe_edit(query, get_text(lang, key), InlineKeyboardMarkup(rows))


async def _start_rename(
    query, context, *, user_id: int, lang: str, comment=False, revision=""
) -> None:
    if query.message is None:
        await query.answer()
        return
    prompt = await query.message.reply_text(
        get_text(lang, "collection_comment_prompt" if comment else "crate_name_prompt"),
        reply_markup=input_prompt_markup(lang),
    )
    runtime = runtime_for(context)
    session = await runtime.get_session(user_id, lang=lang)
    session.pending_input = {
        "kind": "crate_comment" if comment else "crate_title",
        "crate_revision": revision,
        "editor_chat_id": query.message.chat_id,
        "editor_message_id": query.message.message_id,
        "prompt_message_id": prompt.message_id,
        "created_at": int(time.time()),
    }
    await runtime.save_session(session)
    await query.answer()


async def _show_preview(
    query, context, *, user_id: int, lang: str, title: str, items, intro
) -> None:
    from music_links_bot.cards.collection_plan import (
        build_collection_plan,
        collection_issues,
    )

    if any(issue.blocking for issue in collection_issues(items)):
        await query.answer()
        text, keyboard = render_crate(items, lang=lang, title=title)
        await safe_edit(query, text, keyboard)
        return
    tracks = [
        TrackMatch(**{"links": {}, **entry["item"]})
        for entry in items
        if isinstance(entry.get("item"), dict)
    ]
    if not tracks:
        await query.answer()
        text, keyboard = render_crate([], lang=lang, title=title)
        await safe_edit(query, text, keyboard)
        return
    plan = build_collection_plan(
        tracks,
        context=context,
        title=title or get_text(lang, "crate_preview_title"),
        intro_html=intro,
        include_channel_button=False,
    )
    preview_keyboard = plan.keyboard
    preview_keyboard = add_share_button(
        preview_keyboard,
        share_query=await prepare_share_query(
            context.application.bot_data.get("kv_store"), crate_urls(items) or []
        ),
        label=get_text(lang, "share_post"),
    )
    keyboard = InlineKeyboardMarkup(
        [
            *[list(row) for row in preview_keyboard.inline_keyboard],
            [
                InlineKeyboardButton(
                    get_text(lang, "crate_back"),
                    callback_data=encode_callback("crate", "open"),
                )
            ],
        ]
    )
    await query.answer()
    preview = await prepare_preview(
        plan.preview_url,
        context.application.bot_data.get("kv_store"),
        fallback=tracks[0].thumbnail_url,
    )
    await safe_edit(query, plan.text, keyboard, preview_url=preview)
