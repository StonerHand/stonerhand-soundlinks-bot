from __future__ import annotations

import asyncio
import hashlib
import logging

from telegram import (
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InlineQueryResultCachedPhoto,
    InlineQueryResultPhoto,
    InlineQueryResultsButton,
    InputTextMessageContent,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from music_links_bot.artwork.collection_collage import prepare_preview
from music_links_bot.cards.formatter import (
    format_artist_message,
    format_playlist_message,
    format_radio_message,
    format_title_message,
    format_track_message,
    format_video_message,
)
from music_links_bot.cards.keyboards import (
    _build_artist_keyboard,
    _build_link_keyboard,
    _build_link_preview_options,
    _build_nts_keyboard,
    _build_playlist_keyboard,
    _build_title_keyboard,
    _build_youtube_keyboard,
    _select_preview_url,
)
from music_links_bot.cards.publication_contract import (
    RenderedPublication,
    require_valid_publication,
)
from music_links_bot.cards.sharing import (
    add_share_button,
    build_share_query,
    make_channel_safe_keyboard,
    prepare_share_query,
    render_inline_share_card,
    resolve_share_query,
    track_share_url,
)
from music_links_bot.chat.inline_feedback import remember_results
from music_links_bot.core.background import run_behind
from music_links_bot.core.constants import (
    DRAFT_SHARE_PREFIX,
    INLINE_EXAMPLE_QUERY,
    MAX_LINKS_PER_MESSAGE,
)
from music_links_bot.core.i18n import get_text, resolve_lang
from music_links_bot.core.models import TrackMatch
from music_links_bot.core.url_utils import (
    cache_key_for_url,
    extract_supported_urls,
    is_apple_music_radio_url,
    is_direct_platform_url,
    is_nts_url,
    is_playlist_url,
    is_spotify_artist_url,
    is_youtube_video_url,
    streaming_title,
)
from music_links_bot.lookup import bot_lookup, track_lookup
from music_links_bot.lookup.lookup_models import LookupBundle, SourceStatus
from music_links_bot.providers.search import (
    SearchClient,
    SearchLookupError,
    find_release_candidates,
    normalize_search_query,
)
from music_links_bot.publishing.rich_publications import (
    RICH_MESSAGE_CAPABILITY,
    rich_api_unavailable,
    rich_messages_enabled,
)
from music_links_bot.state.bot_crate import load_crate
from music_links_bot.state.inline_storage import (
    load_cached_search,
    load_inline_history,
    remember_inline_urls,
    store_cached_search,
)
from music_links_bot.tg.telegram_gateway import (
    feature_enabled,
    record_capability_failure,
    record_capability_success,
)

LOGGER = logging.getLogger(__name__)
INLINE_COLLECTION_RESULT_VERSION = "v6"
INLINE_TRUNCATION_GUARD_LENGTH = 240


async def _inline_sources_without_link(
    context, inline_query, query_text: str, *, user_id: int, lang: str
) -> tuple[list[str], bool]:
    """A text search, or with an empty query the user's recent posts (else one
    live example). The flag tells the result builder it shows history."""
    search_query = normalize_search_query(query_text)
    if search_query is not None:
        return (
            await _search_source_urls(context, inline_query, search_query, lang=lang),
            False,
        )
    recent = await load_inline_history(context.application.bot_data, user_id)
    if recent:
        return recent[:3], True
    example = await _search_source_urls(
        context, inline_query, INLINE_EXAMPLE_QUERY, lang=lang
    )
    return example[:1], True


async def _page_results(
    page_urls: list[str],
    context,
    *,
    lang: str,
    channel_safe: bool,
    history: bool,
    force_classic: bool = False,
) -> list[InlineQueryResultArticle | InlineQueryResultPhoto]:
    outcomes = await asyncio.gather(
        *(
            _build_inline_result(
                source_url,
                context,
                lang=lang,
                channel_safe=channel_safe,
                history=history,
                force_classic=force_classic,
            )
            for source_url in page_urls
        ),
        return_exceptions=True,
    )
    results: list[InlineQueryResultArticle | InlineQueryResultPhoto] = []
    for source_url, outcome in zip(page_urls, outcomes, strict=True):
        if isinstance(outcome, (InlineQueryResultArticle, InlineQueryResultPhoto)):
            results.append(outcome)
        elif isinstance(outcome, Exception) and not isinstance(
            outcome, track_lookup.LookupFailure
        ):
            LOGGER.error(
                "Inline lookup failed source=%s",
                hashlib.sha256(source_url.encode()).hexdigest()[:12],
                exc_info=(type(outcome), outcome, outcome.__traceback__),
            )
    if not results:
        for outcome in outcomes:
            if isinstance(outcome, track_lookup.LookupFailure):
                raise outcome
        if any(isinstance(o, Exception) for o in outcomes):
            raise track_lookup.LookupFailure("internal")
    return results


def _failure_hint(lang, reason):
    return get_text(
        lang,
        {
            "timeout": "inline_hint_timeout",
            "region_unavailable": "inline_hint_region",
            "release_not_found": "inline_hint_not_found",
        }.get(reason, "inline_hint_error"),
    )


def _cover_key(url: str) -> str:
    from music_links_bot.artwork.branding import (
        brand_label,
        brand_logo_url,
        branded_cover_key,
    )

    return branded_cover_key(url, label=brand_label(), logo_url=brand_logo_url())


async def _discard_invalid_covers(context, results, exc):
    from telegram.error import BadRequest

    from music_links_bot.artwork.telegram_media_cache import forget_photo_file_id

    if not isinstance(exc, BadRequest) or not any(
        marker in str(exc).casefold()
        for marker in (
            "wrong file identifier",
            "file_reference_expired",
            "file_id_invalid",
        )
    ):
        return
    for result in results:
        if not _result_uses_rich(result) or not result.thumbnail_url:
            continue
        for item in result.input_message_content["rich_message"].get("media", []):
            file_id = item.get("media", {}).get("media")
            if file_id:
                await forget_photo_file_id(
                    context, _cover_key(result.thumbnail_url), file_id
                )


async def inline_query_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    inline_query = update.inline_query
    if inline_query is None:
        return

    lang = resolve_lang(
        inline_query.from_user.language_code if inline_query.from_user else None
    )
    query_text = inline_query.query or ""
    empty_query = not query_text.strip()
    user_id = inline_query.from_user.id if inline_query.from_user else 0
    channel_safe = getattr(inline_query, "chat_type", None) == "channel"
    if query_text.startswith(DRAFT_SHARE_PREFIX):
        await _answer_inline_draft(
            inline_query,
            context,
            query_text[len(DRAFT_SHARE_PREFIX) :].strip(),
            user_id=user_id,
            lang=lang,
            channel_safe=channel_safe,
        )
        return
    shared_urls = await resolve_share_query(
        context.application.bot_data.get("kv_store"), query_text
    )
    if shared_urls == [] and query_text.startswith("sh6|"):
        await _answer_inline_hint(inline_query, get_text(lang, "inline_hint_not_found"))
        return
    source_urls = extract_supported_urls(query_text)
    if (
        len(shared_urls if shared_urls is not None else source_urls)
        > MAX_LINKS_PER_MESSAGE
    ):
        await _answer_inline_hint(inline_query, get_text(lang, "inline_hint_limit"))
        return
    recovered_collection = False
    if (
        shared_urls is None
        and len(query_text) >= INLINE_TRUNCATION_GUARD_LENGTH
        and len(source_urls) > 1
    ):
        recovered_urls = await _recover_recent_collection_urls(
            context,
            user_id=user_id,
            visible_urls=source_urls,
            lang=lang,
        )
        if recovered_urls:
            source_urls = recovered_urls
            recovered_collection = True
    if (
        shared_urls is None
        and not recovered_collection
        and len(query_text) >= INLINE_TRUNCATION_GUARD_LENGTH
        and len(source_urls) > 1
    ):
        await _answer_inline_hint(
            inline_query,
            get_text(lang, "inline_hint_collection_truncated"),
        )
        return
    is_direct_collection = shared_urls is None and len(source_urls) > 1
    collection_urls = (
        shared_urls
        if shared_urls is not None
        else source_urls
        if is_direct_collection
        else None
    )
    if collection_urls is not None:
        await _answer_inline_collection(
            inline_query,
            context,
            collection_urls,
            lang=lang,
            channel_safe=channel_safe,
            user_id=user_id,
        )
        return

    history_mode = False
    if source_urls:
        source_urls = source_urls[:1]
    else:
        source_urls, history_mode = await _inline_sources_without_link(
            context, inline_query, query_text, user_id=user_id, lang=lang
        )
        if not source_urls:
            return

    await remember_inline_urls(
        context.application.bot_data,
        user_id,
        source_urls,
    )
    try:
        offset = max(0, int(getattr(inline_query, "offset", "") or 0))
    except (TypeError, ValueError):
        offset = 0
    page_urls = source_urls[offset : offset + 6]
    next_offset = str(offset + 6) if offset + 6 < len(source_urls) else ""

    try:
        results = await _page_results(
            page_urls,
            context,
            lang=lang,
            channel_safe=channel_safe,
            history=history_mode,
        )
    except track_lookup.LookupFailure as exc:
        await _answer_inline_hint(inline_query, _failure_hint(lang, str(exc)))
        return

    if not results:
        await _answer_inline_hint(
            inline_query,
            get_text(lang, "inline_hint_not_found"),
        )
        return

    run_behind(
        context.application.bot_data,
        remember_results(context.application.bot_data, results),
        what="Inline statistics",
    )
    try:
        answer_kwargs = {
            "cache_time": 0,
            "is_personal": True,
            "next_offset": next_offset,
        }
        if empty_query:
            answer_kwargs["button"] = InlineQueryResultsButton(
                text=get_text(lang, "inline_find_music"),
                start_parameter="inline",
            )
        await inline_query.answer(
            results,
            **answer_kwargs,
        )
        if any(_result_uses_rich(result) for result in results):
            record_capability_success(RICH_MESSAGE_CAPABILITY)
    except TelegramError as exc:
        if any(_result_uses_rich(result) for result in results):
            record_capability_failure(
                RICH_MESSAGE_CAPABILITY,
                exc,
                unsupported=rich_api_unavailable(exc),
            )
            await _discard_invalid_covers(context, results, exc)
            try:
                classic_results = await _page_results(
                    page_urls,
                    context,
                    force_classic=True,
                    lang=lang,
                    channel_safe=channel_safe,
                    history=history_mode,
                )
            except track_lookup.LookupFailure as exc:
                await _answer_inline_hint(inline_query, _failure_hint(lang, str(exc)))
                return
            if classic_results:
                run_behind(
                    context.application.bot_data,
                    remember_results(context.application.bot_data, classic_results),
                    what="Inline statistics",
                )
                try:
                    await inline_query.answer(
                        classic_results,
                        **answer_kwargs,
                    )
                    return
                except TelegramError:
                    pass
        LOGGER.debug("Could not answer inline query", exc_info=True)


async def _recover_recent_collection_urls(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int,
    visible_urls: list[str],
    lang: str,
) -> list[str]:
    """Restore a Telegram-truncated inline list from the user's last lookup.

    Official clients can keep more text in the composer than the Bot API's
    256-character InlineQuery field carries. A private lookup already stores
    the original input in the owner's durable session, so an exact ordered
    prefix can be expanded without guessing or mixing in another collection.
    """
    if user_id <= 0 or len(visible_urls) < 2:
        return []
    runtime = context.application.bot_data.get("runtime")
    get_session = getattr(runtime, "get_session", None)
    if not callable(get_session):
        return []
    try:
        durable_urls: list[str] = []
        get_collection = getattr(runtime, "get_collection", None)
        if callable(get_collection):
            durable_urls = await get_collection(user_id, lang=lang)
        session = await get_session(user_id, lang=lang)
    except Exception:
        LOGGER.debug("Could not load the inline owner's recent lookup", exc_info=True)
        return []

    candidates: list[list[str]] = []
    if durable_urls:
        candidates.append(durable_urls[:MAX_LINKS_PER_MESSAGE])
    session_urls = getattr(session, "last_collection_urls", None)
    if isinstance(session_urls, list) and session_urls != durable_urls:
        candidates.append(session_urls[:MAX_LINKS_PER_MESSAGE])
    last_action = getattr(session, "last_action", None)
    if isinstance(last_action, dict) and last_action.get("kind") == "resolve":
        candidates.append(
            extract_supported_urls(str(last_action.get("value") or ""))[
                :MAX_LINKS_PER_MESSAGE
            ]
        )

    for remembered_urls in candidates:
        if _is_truncated_collection_prefix(visible_urls, remembered_urls):
            return remembered_urls
    return []


def _is_truncated_collection_prefix(
    visible_urls: list[str],
    remembered_urls: list[str],
) -> bool:
    if len(remembered_urls) <= len(visible_urls):
        return False
    for index, visible_url in enumerate(visible_urls):
        if index >= len(remembered_urls):
            return False
        visible_key = cache_key_for_url(visible_url)
        remembered_key = cache_key_for_url(remembered_urls[index])
        if visible_key == remembered_key:
            continue
        # Telegram commonly cuts the final URL in the middle of its provider
        # identifier. Only the final visible item may use a strict prefix.
        if index == len(visible_urls) - 1 and remembered_key.startswith(visible_key):
            continue
        return False
    return True


async def _answer_inline_collection(
    inline_query,
    context: ContextTypes.DEFAULT_TYPE,
    source_urls: list[str],
    *,
    lang: str,
    channel_safe: bool,
    user_id: int,
) -> None:
    if not source_urls:
        await _answer_inline_hint(
            inline_query,
            get_text(lang, "inline_hint_not_found"),
        )
        return

    try:
        result = await _build_inline_collection_result(
            source_urls,
            context,
            lang=lang,
            channel_safe=channel_safe,
            user_id=user_id,
        )
    except track_lookup.LookupFailure as exc:
        await _answer_inline_hint(inline_query, _failure_hint(lang, str(exc)))
        return
    except Exception:
        LOGGER.exception("Inline collection lookup failed")
        await _answer_inline_hint(inline_query, get_text(lang, "inline_hint_error"))
        return

    if result is None:
        await _answer_inline_hint(
            inline_query,
            get_text(lang, "inline_hint_not_found"),
        )
        return

    partial = result.title.startswith("⚠️")
    if partial:
        await _answer_inline_hint(
            inline_query,
            get_text(lang, "inline_hint_collection_incomplete"),
        )
        return
    run_behind(
        context.application.bot_data,
        remember_results(context.application.bot_data, [result]),
        what="Inline statistics",
    )
    try:
        await inline_query.answer(
            [result],
            cache_time=0,
            is_personal=True,
        )
        if _result_uses_rich(result):
            record_capability_success(RICH_MESSAGE_CAPABILITY)
    except TelegramError as exc:
        if _result_uses_rich(result):
            record_capability_failure(
                RICH_MESSAGE_CAPABILITY,
                exc,
                unsupported=rich_api_unavailable(exc),
            )
            await _discard_invalid_covers(context, [result], exc)
            classic_result = await _build_inline_collection_result(
                source_urls,
                context,
                lang=lang,
                channel_safe=channel_safe,
                force_classic=True,
                user_id=user_id,
            )
            if classic_result is not None:
                run_behind(
                    context.application.bot_data,
                    remember_results(context.application.bot_data, [classic_result]),
                    what="Inline statistics",
                )
                try:
                    await inline_query.answer(
                        [classic_result],
                        cache_time=0,
                        is_personal=True,
                    )
                    return
                except TelegramError:
                    pass
        LOGGER.debug("Could not answer inline collection query", exc_info=True)


async def _search_source_urls(
    context: ContextTypes.DEFAULT_TYPE,
    inline_query,
    search_query: str,
    *,
    lang: str,
) -> list[str]:
    bot_data = context.application.bot_data
    cached = await load_cached_search(bot_data, search_query)
    if cached is not None:
        return cached

    search_client: SearchClient = context.application.bot_data["search_client"]
    try:
        candidates = await find_release_candidates(search_client, search_query)
    except SearchLookupError as exc:
        from music_links_bot.providers.provider_errors import provider_failure_reason

        await _answer_inline_hint(
            inline_query,
            _failure_hint(
                lang,
                provider_failure_reason(exc) if exc.__cause__ else "release_not_found",
            ),
        )
        return []

    urls = [candidate.url for candidate in candidates[:3]]
    await store_cached_search(bot_data, search_query, urls)
    return urls


async def _answer_inline_draft(
    inline_query,
    context: ContextTypes.DEFAULT_TYPE,
    draft_id: str,
    *,
    user_id: int,
    lang: str,
    channel_safe: bool,
) -> None:
    """Share the exact edited post (text, tags, buttons, cover) from the card."""
    from music_links_bot.artwork.collection_collage import branded_artwork_preview_url
    from music_links_bot.editor.bot_editor_state import draft_owned_by
    from music_links_bot.publishing.publication_view import build_publication_view
    from music_links_bot.state.bot_storage import load_draft

    draft = await load_draft(context, draft_id)
    if not draft or not draft_owned_by(draft, user_id) or draft.get("deleted_at"):
        await _answer_inline_hint(inline_query, get_text(lang, "ed_expired"))
        return
    track = TrackMatch(**draft["item"])
    view = build_publication_view(
        draft, track, context=context, include_channel_button=False
    )
    keyboard = (
        make_channel_safe_keyboard(view.keyboard) if channel_safe else view.keyboard
    )
    title = f"{track.artist} — {track.title}" if track.artist else track.title
    description = get_text(lang, "inline_my_post")
    result_id = hashlib.sha256(
        f"draft:{draft_id}:{draft.get('revision')}".encode()
    ).hexdigest()[:32]
    custom_cover = draft.get("custom_cover_file_id")
    from music_links_bot.cards.publication_budget import visible_length
    from music_links_bot.tg.telegram_text import PHOTO_CAPTION_LIMIT

    if isinstance(custom_cover, str) and visible_length(view.text) <= (
        PHOTO_CAPTION_LIMIT
    ):
        result = InlineQueryResultCachedPhoto(
            id=result_id,
            photo_file_id=custom_cover,
            title=title,
            description=description,
            caption=view.text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    else:
        result = InlineQueryResultArticle(
            id=result_id,
            title=title,
            description=description,
            thumbnail_url=track.thumbnail_url,
            input_message_content=InputTextMessageContent(
                message_text=view.text,
                parse_mode=ParseMode.HTML,
                link_preview_options=_build_link_preview_options(
                    branded_artwork_preview_url(track.thumbnail_url)
                    or view.preview_url,
                    prefer_large_media=True,
                ),
            ),
            reply_markup=keyboard,
        )
    try:
        # Personal: never cache one user's draft for somebody else.
        await inline_query.answer([result], cache_time=0, is_personal=True)
    except TelegramError:
        LOGGER.debug("Could not answer inline draft share", exc_info=True)


async def _answer_inline_hint(inline_query, button_text: str) -> None:
    try:
        await inline_query.answer(
            [],
            cache_time=0,
            is_personal=True,
            button=InlineQueryResultsButton(
                text=button_text,
                start_parameter="inline",
            ),
        )
    except TelegramError:
        LOGGER.debug("Could not answer inline query with hint", exc_info=True)


async def _build_inline_result(
    source_url: str,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    lang: str = "ru",
    channel_safe: bool = False,
    history: bool = False,
    force_classic: bool = False,
) -> InlineQueryResultArticle | InlineQueryResultPhoto | None:
    """Use a signed preview until the branded Telegram photo is cached."""
    bot_data = context.application.bot_data
    share_query = build_share_query([source_url])
    share_label = get_text(lang, "share_post")

    if is_spotify_artist_url(source_url):
        artists = await bot_lookup._lookup_artists(
            bot_data["artist_client"],
            [source_url],
        )
        artist = artists[0]
        return _inline_article(
            source_url,
            title=artist.title,
            description=_inline_description(
                (
                    f"Artist card · {artist.platform}"
                    if lang == "en"
                    else f"Карточка артиста · {artist.platform}"
                ),
                lang=lang,
                history=history,
            ),
            text=format_artist_message(artist, include_hashtags=True),
            keyboard=add_share_button(
                _build_artist_keyboard(artist.url),
                share_query=share_query,
                label=share_label,
            ),
            preview_url=artist.url,
            channel_safe=channel_safe,
        )

    if is_playlist_url(source_url):
        playlists = await bot_lookup._lookup_playlists(
            bot_data["playlist_client"],
            [source_url],
        )
        playlist = playlists[0]
        return _inline_article(
            source_url,
            title=playlist.title,
            description=_inline_description(
                (
                    f"Playlist · {playlist.platform}"
                    if lang == "en"
                    else f"Плейлист · {playlist.platform}"
                ),
                lang=lang,
                history=history,
            ),
            text=format_playlist_message(playlist, include_hashtags=True),
            keyboard=add_share_button(
                _build_playlist_keyboard(playlist.url),
                share_query=share_query,
                label=share_label,
            ),
            preview_url=playlist.url,
            channel_safe=channel_safe,
        )

    if is_youtube_video_url(source_url):
        from music_links_bot.providers.youtube import video_preview_url, video_still_url

        videos = await bot_lookup._lookup_youtube_videos(
            bot_data["youtube_client"],
            [source_url],
        )
        video = videos[0]
        return _inline_article(
            source_url,
            title=video.title,
            description=_inline_description(
                (
                    f"Video · {video.author}"
                    if lang == "en"
                    else f"Видео · {video.author}"
                ),
                lang=lang,
                history=history,
            ),
            text=format_video_message(video, include_hashtags=True),
            keyboard=add_share_button(
                _build_youtube_keyboard(video.url),
                share_query=share_query,
                label=share_label,
            ),
            preview_url=video_preview_url(video),
            thumbnail_url=video_still_url(video),
            channel_safe=channel_safe,
        )

    found = streaming_title(source_url)
    if found:
        from music_links_bot.artwork.collection_collage import branded_frame_preview_url

        titles = await bot_lookup._lookup_titles(
            bot_data["title_client"], [source_url], provider=found[0]
        )
        if not titles:
            return None
        card = titles[0]
        kind = (
            ("Film" if lang == "en" else "Фильм")
            if card.kind == "film"
            else ("Series" if lang == "en" else "Сериал")
        )
        return _inline_article(
            source_url,
            title=card.title,
            description=_inline_description(
                f"{kind} · {card.service}", lang=lang, history=history
            ),
            text=format_title_message(card, include_hashtags=True),
            keyboard=add_share_button(
                _build_title_keyboard(
                    card, bot_username=getattr(context.bot, "username", None)
                ),
                share_query=share_query,
                label=share_label,
            ),
            preview_url=branded_frame_preview_url(card.image_url)
            or card.image_url
            or card.watch_url,
            # The still also marks the result in the inline list.
            thumbnail_url=card.image_url,
            channel_safe=channel_safe,
        )

    if is_nts_url(source_url) or is_apple_music_radio_url(source_url):
        radios = await bot_lookup._lookup_nts_radios(
            bot_data[
                "apple_radio_client"
                if is_apple_music_radio_url(source_url)
                else "nts_client"
            ],
            [source_url],
        )
        if not radios:
            return None

        radio = radios[0]
        return _inline_article(
            source_url,
            title=radio.title,
            description=_inline_description(
                (
                    f"Radio show · {radio.station}"
                    if lang == "en"
                    else f"Эфир · {radio.station}"
                ),
                lang=lang,
                history=history,
            ),
            text=format_radio_message(radio, include_hashtags=True),
            keyboard=add_share_button(
                _build_nts_keyboard(radio.url),
                share_query=share_query,
                label=share_label,
            ),
            preview_url=radio.url,
            channel_safe=channel_safe,
        )

    tracks, _unavailable = await track_lookup._lookup_tracks(
        bot_data["songlink_client"],
        [source_url],
        soundcloud_client=bot_data["soundcloud_client"],
        search_client=bot_data.get("search_client"),
        report_failure=True,
    )
    tracks = [track for track in tracks if track.links]
    if not tracks:
        return None

    track = tracks[0]
    from music_links_bot.artwork.collection_collage import branded_artwork_preview_url

    branded_preview = branded_artwork_preview_url(track.thumbnail_url)
    keyboard = add_share_button(
        _build_link_keyboard(
            track.links,
            context=context,
            release_page_url=track.page_url,
            hub_unavailable=track.hub_unavailable,
            release_kind=track.kind,
            release_format=track.release_format,
        ),
        share_query=share_query,
        label=share_label,
    )
    from music_links_bot.core.release_preferences import (
        card_style,
        current_presentation,
        use_clean_artwork,
    )
    from music_links_bot.publishing.release_menu import add_release_panel

    prefs = current_presentation.get()
    rich_html = None
    rich_media: list[dict[str, object]] | None = None
    if (
        card_style(prefs.inline_style) != "classic"
        and not force_classic
        and track.thumbnail_url
        and rich_messages_enabled()
    ):
        from music_links_bot.artwork.telegram_media_cache import get_cached_file_id
        from music_links_bot.cards.formatter import build_auto_hashtags
        from music_links_bot.publishing.rich_rendering import (
            build_rich_inline_card_html,
        )

        key = _cover_key(track.thumbnail_url)
        if cached := await get_cached_file_id(context, key):
            rich_html = build_rich_inline_card_html(
                track,
                hashtags=build_auto_hashtags(track),
                reply_markup=None,
                media_id="cover",
                style=prefs.inline_style,
            )
            rich_media = [{"id": "cover", "media": {"type": "photo", "media": cached}}]
    if prefs.listen_mode == "menu":
        keyboard = await add_release_panel(keyboard, context, track, personal=True)
    from music_links_bot.cards.keyboards import arrange_card_buttons

    keyboard = arrange_card_buttons(keyboard, prefs.inline_style)
    return _inline_article(
        source_url,
        title=f"{track.artist} — {track.title}",
        description=_inline_description(
            (
                "Post with a listening link"
                if lang == "en"
                else "Пост с кнопкой прослушивания"
            ),
            lang=lang,
            history=history,
        ),
        text=format_track_message(
            track, style=prefs.inline_style, include_hashtags=True
        ),
        keyboard=keyboard,
        source_urls=tuple(track.links.values()),
        preview_url=branded_preview
        or (
            track.thumbnail_url
            if use_clean_artwork(track)
            else _select_preview_url(track.links, context) or track.thumbnail_url
        ),
        thumbnail_url=track.thumbnail_url,
        channel_safe=channel_safe,
        rich_html=rich_html,
        rich_media=rich_media,
        force_classic=not rich_html,
    )


def _inline_description(description: str, *, lang: str, history: bool) -> str:
    if not history:
        return description
    prefix = "Recent" if lang == "en" else "Недавнее"
    return f"{prefix} · {description}"


async def _build_inline_collection_result(
    source_urls: list[str],
    context: ContextTypes.DEFAULT_TYPE,
    *,
    lang: str,
    channel_safe: bool = False,
    force_classic: bool = False,
    user_id: int = 0,
) -> InlineQueryResultArticle | InlineQueryResultPhoto | None:
    if len(source_urls) == 1:
        return await _build_inline_result(
            source_urls[0],
            context,
            force_classic=force_classic,
            lang=lang,
            channel_safe=channel_safe,
        )

    bundle = await bot_lookup.resolve_sources(
        context.application.bot_data,
        source_urls,
    )
    if user_id > 0 and not bundle.is_complete_for(source_urls):
        bundle = await _recover_collection_from_crate(
            bundle,
            source_urls,
            bot_data=context.application.bot_data,
            user_id=user_id,
        )
    if bundle.item_count == 0:
        if bundle.statuses:
            raise track_lookup.LookupFailure(bundle.statuses[0].reason)
        return None

    share_query = await prepare_share_query(
        context.application.bot_data.get("kv_store"), source_urls
    )
    intro_html = ""
    collection_name = None
    crate_intro = None
    if user_id > 0:
        from music_links_bot.state.bot_crate import load_crate_snapshot

        record, title = await load_crate_snapshot(context.application.bot_data, user_id)
        entries = record["items"]
        crate_sources: list[str | None] = []
        for entry in entries:
            try:
                item = TrackMatch(**{"links": {}, **entry["item"]})
            except (KeyError, TypeError, ValueError):
                crate_sources = []
                break
            crate_sources.append(track_share_url(item))
        if (
            crate_sources
            and all(crate_sources)
            and [cache_key_for_url(url or "") for url in crate_sources]
            == [cache_key_for_url(url) for url in source_urls]
        ):
            collection_name = title
            crate_intro = record.get("intro", "")
    runtime = context.application.bot_data.get("runtime")
    get_collection_intro = getattr(runtime, "get_collection_intro", None)
    if crate_intro is not None:
        intro_html = crate_intro
    elif user_id > 0 and callable(get_collection_intro):
        intro_html = await get_collection_intro(
            user_id,
            urls=source_urls,
            lang=lang,
        )
    card = render_inline_share_card(
        bundle,
        context=context,
        lang=lang,
        share_query=share_query,
        share_label=get_text(lang, "share_post"),
        requested_count=len(source_urls),
        intro_html=intro_html,
        collection_name=collection_name,
    )
    return _inline_article(
        INLINE_COLLECTION_RESULT_VERSION + "|" + "|".join(source_urls),
        title=card.title,
        description=card.description,
        text=card.text,
        keyboard=card.keyboard,
        preview_url=await prepare_preview(
            card.preview_url,
            context.application.bot_data.get("kv_store"),
            fallback=bundle.tracks[0].thumbnail_url if bundle.tracks else None,
        ),
        thumbnail_url=next(
            (track.thumbnail_url for track in bundle.tracks if track.thumbnail_url),
            None,
        ),
        force_classic=force_classic,
        channel_safe=channel_safe,
        found_count=card.publication.found_count,
        requested_count=card.publication.requested_count,
        source_urls=card.publication.source_urls,
    )


async def _recover_collection_from_crate(
    bundle: LookupBundle,
    source_urls: list[str],
    *,
    bot_data: dict,
    user_id: int,
) -> LookupBundle:
    """Recover transiently missing tracks from the owner's durable collection."""
    items = await load_crate(bot_data, user_id)
    crate_tracks: list[TrackMatch] = []
    for entry in items:
        item = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(item, dict):
            continue
        try:
            crate_tracks.append(TrackMatch(**item))
        except (TypeError, ValueError):
            continue

    tracks_by_source: dict[str, TrackMatch] = {}
    for track in [*bundle.tracks, *crate_tracks]:
        source_url = track_share_url(track)
        if source_url:
            tracks_by_source.setdefault(cache_key_for_url(source_url), track)

    source_keys = [cache_key_for_url(url) for url in source_urls]
    ordered_tracks = [
        tracks_by_source[key] for key in source_keys if key in tracks_by_source
    ]
    if len(ordered_tracks) <= len(bundle.tracks):
        return bundle

    statuses_by_source = {
        cache_key_for_url(status.source_url): status for status in bundle.statuses
    }
    bundle.tracks = ordered_tracks
    bundle.statuses = [
        SourceStatus(
            source_url=source_url,
            provider=(
                statuses_by_source[key].provider
                if key in statuses_by_source
                else "collection"
            ),
            state="success",
            label=(
                f"{tracks_by_source[key].artist} — {tracks_by_source[key].title}"
                if key in tracks_by_source
                else ""
            ),
        )
        if key in tracks_by_source
        else statuses_by_source[key]
        for source_url, key in zip(source_urls, source_keys, strict=True)
    ]
    bundle.unavailable_urls = [
        status.source_url for status in bundle.statuses if status.state == "unavailable"
    ]
    return bundle


def _inline_article(
    source_url: str,
    *,
    title: str,
    description: str,
    text: str,
    keyboard: InlineKeyboardMarkup,
    preview_url: str | None,
    thumbnail_url: str | None = None,
    channel_safe: bool = False,
    rich_html: str | None = None,
    rich_media: list[dict[str, object]] | None = None,
    force_classic: bool = False,
    found_count: int = 1,
    requested_count: int = 1,
    source_urls: tuple[str, ...] = (),
) -> InlineQueryResultArticle | InlineQueryResultPhoto:
    if channel_safe:
        keyboard = make_channel_safe_keyboard(keyboard)
    effective_source_urls = source_urls
    if not effective_source_urls and is_direct_platform_url(source_url):
        effective_source_urls = (source_url,)
    require_valid_publication(
        RenderedPublication(
            text=text,
            keyboard=keyboard,
            preview_url=preview_url,
            cover_url=thumbnail_url,
            source_urls=effective_source_urls,
            found_count=found_count,
            requested_count=requested_count,
            mode="inline",
            content_kind="collection" if requested_count > 1 else "track",
            cover_expected=bool(thumbnail_url),
        )
    )
    use_rich = (
        bool(rich_html)
        and bool(rich_media)
        and rich_messages_enabled()
        and feature_enabled("INLINE_RICH_MEDIA_ENABLED", default=True)
        and not force_classic
    )
    from music_links_bot.artwork.collection_collage import is_generated_artwork_url
    from music_links_bot.cards.publication_budget import visible_length
    from music_links_bot.tg.telegram_text import PHOTO_CAPTION_LIMIT

    generated_preview = is_generated_artwork_url(preview_url)
    branded_inline_photo = feature_enabled(
        "INLINE_BRANDED_PHOTO_ENABLED", default=False
    )
    if (
        not use_rich
        and not force_classic
        and branded_inline_photo
        and generated_preview
        and visible_length(text) <= PHOTO_CAPTION_LIMIT
    ):
        return InlineQueryResultPhoto(
            id=hashlib.sha256(
                (
                    source_url + text + keyboard.to_json() + str(preview_url) + "photo"
                ).encode()
            ).hexdigest()[:32],
            photo_url=preview_url,
            thumbnail_url=thumbnail_url or preview_url,
            title=title,
            description=description,
            caption=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    # Only an inline *photo* must be fetched before the result can be sent (see
    # above). A text post's link preview is fetched afterwards: if the signed
    # cover is ever unreachable the post still sends, just without an image.
    # INLINE_SIGNED_PREVIEW_ENABLED=0 restores the plain provider artwork.
    if generated_preview and not feature_enabled(
        "INLINE_SIGNED_PREVIEW_ENABLED", default=True
    ):
        preview_url = thumbnail_url
    rich_message: dict[str, object] = {"html": rich_html or ""}
    if rich_media:
        rich_message["media"] = rich_media
    input_message_content = (
        {"rich_message": rich_message}
        if use_rich
        else InputTextMessageContent(
            message_text=text,
            parse_mode=ParseMode.HTML,
            link_preview_options=_build_link_preview_options(
                preview_url,
                prefer_large_media=True,
            ),
        )
    )
    return InlineQueryResultArticle(
        id=hashlib.sha256(
            (
                source_url + text + keyboard.to_json() + str(input_message_content)
            ).encode("utf-8")
        ).hexdigest()[:32],
        title=title,
        description=description,
        thumbnail_url=thumbnail_url,
        input_message_content=input_message_content,
        reply_markup=keyboard,
    )


def _result_uses_rich(
    result: InlineQueryResultArticle | InlineQueryResultPhoto,
) -> bool:
    content = getattr(result, "input_message_content", None)
    return isinstance(content, dict) and isinstance(content.get("rich_message"), dict)
