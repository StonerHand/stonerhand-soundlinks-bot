import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from music_links_bot.publishing import publish_queue


class BotStub:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=1)


def channel_posts(bot) -> list[dict]:
    return [sent for sent in bot.sent if sent.get("chat_id") == "@stonerhand"]


def make_context() -> SimpleNamespace:
    application = SimpleNamespace(bot_data={}, bot=BotStub())
    return SimpleNamespace(application=application, bot=application.bot)


def make_draft() -> dict:
    return {
        "v": 1,
        "type": "track",
        "item": {
            "artist": "Sleep",
            "title": "Dragonaut",
            "links": {"spotify": "https://open.spotify.com/track/x"},
            "page_url": "https://song.link/x",
        },
        "prefix": "",
        "hashtags": True,
        "quote": False,
        "large_preview": True,
        "chat_id": 1,
        "lang": "ru",
        "can_publish": True,
    }


def test_archive_keeps_corrupt_dates_inert():
    for date in (None, "bad", 0, -1):
        assert (
            publish_queue._normalize_job({"id": "legacy", "publish_at": date})["status"]
            == "uncertain"
        )
    assert not hasattr(publish_queue, "process_due_jobs")
