from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv


@dataclass(slots=True)
class Settings:
    bot_token: str
    songlink_api_key: str | None
    songlink_user_countries: tuple[str, ...]
    log_level: str
    admin_chat_id: int | None
    primary_platform: str | None
    ui_mode: str
    publish_chat_id: str | None = None
    timezone_name: str = "Europe/Moscow"

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise RuntimeError("BOT_TOKEN is not set. Add it to environment variables.")

        songlink_api_key = os.getenv("SONGLINK_API_KEY", "").strip() or None
        songlink_user_countries = _parse_user_countries()
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
        admin_chat_id = _parse_optional_int("ADMIN_CHAT_ID")

        return cls(
            bot_token=bot_token,
            songlink_api_key=songlink_api_key,
            songlink_user_countries=songlink_user_countries,
            log_level=log_level,
            admin_chat_id=admin_chat_id,
            primary_platform=_parse_primary_platform(),
            ui_mode=_parse_ui_mode(),
            publish_chat_id=os.getenv("PUBLISH_CHAT_ID", "").strip() or None,
            timezone_name=_parse_timezone(),
        )


def _parse_user_countries() -> tuple[str, ...]:
    raw_value = os.getenv("SONGLINK_USER_COUNTRIES", "").strip()
    if not raw_value:
        raw_value = os.getenv("SONGLINK_USER_COUNTRY", "US").strip()

    countries = tuple(
        dict.fromkeys(
            country
            for raw_country in raw_value.split(",")
            if len(country := raw_country.strip().upper()) == 2
            and country.isascii()
            and country.isalpha()
        )
    )[:4]

    return countries or ("US",)


def is_owner(context, user_id: int) -> bool:
    return bool(
        user_id and context.application.bot_data.get("admin_chat_id") == user_id
    )


def _parse_optional_int(env_name: str) -> int | None:
    raw_value = os.getenv(env_name, "").strip()
    if not raw_value:
        return None

    try:
        return int(raw_value)
    except ValueError:
        return None


def _parse_primary_platform() -> str | None:
    raw_value = os.getenv("PRIMARY_PLATFORM", "").strip()
    return raw_value or None


def _parse_ui_mode() -> str:
    raw_value = os.getenv("BOT_UI_MODE", "stonerhand").strip().casefold()
    return (
        raw_value
        if raw_value in {"stonerhand", "minimal", "editorial"}
        else "stonerhand"
    )


def _parse_timezone() -> str:
    value = os.getenv("BOT_TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return "Europe/Moscow"
    return value


def resolve_webhook_url(request_host: str | None) -> str:
    from urllib.parse import urlparse

    raw_base_url = (
        os.getenv("WEBHOOK_BASE_URL", "").strip()
        or os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
        or os.getenv("VERCEL_URL", "").strip()
        or (request_host or "").strip()
    )
    if not raw_base_url:
        raise ValueError("Webhook host is not configured")

    if "://" not in raw_base_url:
        raw_base_url = f"https://{raw_base_url}"

    parsed = urlparse(raw_base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username:
        raise ValueError("Webhook base URL must be a public HTTPS URL")

    return f"{parsed.scheme}://{parsed.netloc}/api/telegram"
