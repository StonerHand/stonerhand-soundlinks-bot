"""Human dates for publication timestamps."""

from __future__ import annotations

import time
from datetime import datetime, tzinfo
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_WEEKDAYS = {
    "ru": ("пн", "вт", "ср", "чт", "пт", "сб", "вс"),
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
}
_DAY_WORDS = {
    "ru": ("сегодня", "завтра", "вчера"),
    "en": ("today", "tomorrow", "yesterday"),
}


def zone(name: str | None) -> tzinfo:
    try:
        return ZoneInfo(name or "Europe/Moscow")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Europe/Moscow")


def local_time_html(
    timestamp: float,
    *,
    timezone_name: str | None = None,
    lang: str = "ru",
) -> str:
    """The moment in each reader's own time zone (Bot API 9.5 date_time).

    Telegram formats it as "weekday, date, time" for the viewer; older clients
    fall back to the human label in the bot's time zone.
    """
    label = human_datetime(timestamp, timezone_name=timezone_name, lang=lang)
    return f'<tg-time unix="{int(timestamp)}" format="wdt">{escape(label)}</tg-time>'


_ZONE_NAMES = {"Europe/Moscow": ("Москва", "Moscow")}


def human_zone(timezone_name: str | None, *, lang: str = "ru") -> str:
    """ "Москва, UTC+3" instead of the technical "Europe/Moscow"."""
    name = timezone_name or "Europe/Moscow"
    tz = zone(name)
    offset = datetime.now(tz).utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if minutes >= 0 else "−"
    hours, rest = divmod(abs(minutes), 60)
    utc = f"UTC{sign}{hours}" + (f":{rest:02}" if rest else "")
    city = _ZONE_NAMES.get(name, (None, None))[0 if lang != "en" else 1]
    city = city or name.rsplit("/", 1)[-1].replace("_", " ")
    return f"{city}, {utc}"


def human_datetime(
    timestamp: float,
    *,
    timezone_name: str | None = None,
    lang: str = "ru",
    now: float | None = None,
) -> str:
    """ "сегодня 20:00", "завтра 12:00", "пт 21:00" (this week) or "08.09 15:00"."""
    lang = "en" if lang == "en" else "ru"
    tz = zone(timezone_name)
    moment = datetime.fromtimestamp(timestamp, tz)
    today = datetime.fromtimestamp(time.time() if now is None else now, tz).date()
    clock = moment.strftime("%H:%M")
    delta = (moment.date() - today).days
    if delta in (0, 1, -1):
        word = _DAY_WORDS[lang][{0: 0, 1: 1, -1: 2}[delta]]
        return f"{word} {clock}"
    if 1 < delta < 7:
        return f"{_WEEKDAYS[lang][moment.weekday()]} {clock}"
    if moment.year == today.year:
        return f"{moment:%d.%m} {clock}"
    return f"{moment:%d.%m.%Y} {clock}"


def human_date(
    timestamp: float,
    *,
    timezone_name: str | None = None,
    lang: str = "ru",
    now: float | None = None,
) -> str:
    """Compact list date: "07:17" today, then "вчера", "пт" or "08.09"."""
    text = human_datetime(timestamp, timezone_name=timezone_name, lang=lang, now=now)
    word, _, clock = text.partition(" ")
    if word in _DAY_WORDS["ru"][:1] + _DAY_WORDS["en"][:1]:
        return clock
    return word
