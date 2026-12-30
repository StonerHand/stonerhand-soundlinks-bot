from __future__ import annotations

import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))
import asyncio
import os
from urllib.parse import urlsplit

from music_links_bot.core.http_json import send_json
from music_links_bot.ops.provider_checks import BATCHES, probe
from music_links_bot.tg.webhook_secret import secrets_match


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        secret = os.getenv("CRON_SECRET", "").strip()
        if not secret or not secrets_match(
            self.headers.get("authorization"), "Bearer " + secret
        ):
            send_json(self, {}, HTTPStatus.FORBIDDEN)
            return
        query = urlsplit(self.path).query
        for index, names in enumerate(BATCHES):
            if query == f"batch={index}":
                send_json(
                    self,
                    {
                        "commit": os.getenv("VERCEL_GIT_COMMIT_SHA"),
                        "environment": os.getenv("VERCEL_ENV"),
                        "region": os.getenv("VERCEL_REGION"),
                        "total": len(BATCHES),
                        "results": asyncio.run(probe(names)),
                    },
                )
                return
        send_json(self, {}, HTTPStatus.BAD_REQUEST)
