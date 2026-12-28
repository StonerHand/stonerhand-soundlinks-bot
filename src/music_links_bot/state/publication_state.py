from __future__ import annotations


def _message_url(target: int | str | None, message_id: object) -> str | None:
    if not isinstance(message_id, int) or message_id <= 0 or target is None:
        return None
    username = str(target).lstrip("@")
    if username.startswith("-100") and username[4:].isdigit():
        return f"https://t.me/c/{username[4:]}/{message_id}"
    if username and not username.lstrip("-").isdigit():
        return f"https://t.me/{username}/{message_id}"
    return None
