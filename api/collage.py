from __future__ import annotations

import asyncio
import io
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from music_links_bot.artwork.branding import compose_cover
from music_links_bot.artwork.collection_collage import (
    FRAME_MODE,
    MAX_ARTWORK_BYTES,
    MAX_COLLAGE_ITEMS,
    VIDEO_MODE,
    collage_play_flags,
    compose_collection_collage,
    compose_frame,
    decode_collage_payload,
)
from music_links_bot.artwork.cover_style import (
    MAX_BRAND_LABEL_LENGTH,
    brand_label,
    photo_branding_enabled,
    signature_cache_key,
)
from music_links_bot.core.constants import HTTP_USER_AGENT
from music_links_bot.core.http_json import send_json

FETCH_TIMEOUT_SECONDS = 6
_HTTP_CLIENT = httpx.Client(
    headers={"User-Agent": HTTP_USER_AGENT},
    timeout=FETCH_TIMEOUT_SECONDS,
    follow_redirects=False,
    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
)


async def _stored_payload(signature: str) -> str | None:
    from music_links_bot.state.kvstore import KVStore

    kv = KVStore.from_env()
    if kv is None:
        return None
    try:
        return await kv.get("collage:v1:" + signature)
    finally:
        await kv.aclose()


class handler(BaseHTTPRequestHandler):
    """GET /api/collage — signed, cached artwork for classic Telegram cards."""

    def do_GET(self) -> None:
        query = parse_qs(urlparse(self.path).query)
        if query.get("health") == ["1"]:
            self._send_health()
            return

        signature = query.get("s", [""])[0]
        label_override = query.get("l", [""])[0][:MAX_BRAND_LABEL_LENGTH] or None
        mode = query.get("m", [""])[0][: MAX_COLLAGE_ITEMS + 1] or None
        payload = query.get("p", [""])[0]
        if payload == "ref":
            if not re.fullmatch("[0-9a-f]{32}", signature):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            payload = asyncio.run(_stored_payload(signature)) or ""
            if not payload:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                return
        urls = decode_collage_payload(
            payload,
            signature,
            signing_secret=os.getenv("BOT_TOKEN", "").strip(),
            allow_single=True,
            label=label_override,
            mode=mode,
        )
        if urls is None:
            self.send_error(HTTPStatus.FORBIDDEN)
            return

        etag = f'"collage-{signature}-{signature_cache_key()}"'
        if self.headers.get("if-none-match") == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("etag", etag)
            self.send_header("cache-control", "public, max-age=2592000, immutable")
            self.end_headers()
            return

        # Match the HTTP connection pool even for a full collection.
        with ThreadPoolExecutor(max_workers=min(8, len(urls))) as executor:
            fetched = list(executor.map(_fetch_sharpest, urls))
        # Keep the ▶ flags attached to their own frame if one download fails.
        flags = collage_play_flags(mode, len(fetched))
        pairs = [
            (image, flag) for image, flag in zip(fetched, flags, strict=True) if image
        ]
        images = [image for image, _flag in pairs]
        label = label_override or brand_label()
        if images and len(urls) == 1 and mode in {FRAME_MODE, VIDEO_MODE}:
            # A film still or a video frame keeps the screen's 16:9 shape; a
            # video also gets its ▶ badge.
            collage = compose_frame(
                images[0],
                label=label if photo_branding_enabled() else None,
                play=mode == VIDEO_MODE,
            )
        elif len(images) == 1 and photo_branding_enabled():
            collage = compose_cover(images[0], label=label, size=1200)
        elif len(images) >= 2:
            collage = compose_collection_collage(
                images,
                label=label if photo_branding_enabled() else None,
                play=[flag for _image, flag in pairs],
            )
        else:
            collage = None
        if collage is None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("location", urls[0])
            self.send_header("cache-control", "public, max-age=300")
            self.end_headers()
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("content-type", "image/jpeg")
        self.send_header("content-length", str(len(collage)))
        if len(images) != len(urls):
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(collage)
            return
        self.send_header("cache-control", "public, max-age=2592000, immutable")
        # Signed URLs never change content: let Vercel's CDN answer repeat
        # fetches (Telegram previews, inline reuse) without a cold function.
        self.send_header("vercel-cdn-cache-control", "max-age=2592000")
        self.send_header("etag", etag)
        self.send_header("x-content-type-options", "nosniff")
        self.end_headers()
        self.wfile.write(collage)

    def _send_health(self) -> None:
        payload = _collage_health_payload()
        send_json(
            self,
            payload,
            HTTPStatus.OK if payload["ok"] else HTTPStatus.SERVICE_UNAVAILABLE,
        )


def _collage_health_payload() -> dict[str, object]:
    """Exercise the deployed Pillow decoder, layout and JPEG encoder."""
    try:
        from PIL import Image

        source = io.BytesIO()
        Image.new("RGB", (4, 4), (18, 18, 20)).save(source, "PNG")
        sample = source.getvalue()
        rendered = compose_collection_collage(
            [sample] * MAX_COLLAGE_ITEMS, size=32, gap=2
        )
        renderer = f"Pillow {Image.__version__}"
    except (ImportError, OSError, TypeError, ValueError):
        rendered = None
        renderer = "unavailable"
    return {
        "ok": rendered is not None,
        "service": "collection-collage",
        "layouts": list(range(2, MAX_COLLAGE_ITEMS + 1)),
        "renderer": renderer,
        "max_artwork_bytes": MAX_ARTWORK_BYTES,
    }


_YOUTUBE_HQ_FRAME = re.compile(
    r"https://i\.ytimg\.com/vi/([A-Za-z0-9_-]{11})/hqdefault\.jpg"
)


def _fetch_sharpest(url: str) -> bytes | None:
    """YouTube's 480×360 thumbnail has a 1280×720 sibling for most videos."""
    match = _YOUTUBE_HQ_FRAME.fullmatch(url)
    if match:
        sharper = _fetch_artwork(
            f"https://i.ytimg.com/vi/{match.group(1)}/maxresdefault.jpg"
        )
        if sharper:
            return sharper
    return _fetch_artwork(url)


def _fetch_artwork(url: str) -> bytes | None:
    try:
        # Redirects stay disabled so a signed public provider URL cannot pivot
        # the server-side fetch to a different destination.
        with _HTTP_CLIENT.stream(
            "GET",
            url,
        ) as response:
            if response.status_code != HTTPStatus.OK:
                return None
            content_type = str(response.headers.get("content-type") or "")
            if not content_type.casefold().startswith("image/"):
                return None
            content_length = int(response.headers.get("content-length") or 0)
            if content_length > MAX_ARTWORK_BYTES:
                return None
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65_536):
                if len(body) + len(chunk) > MAX_ARTWORK_BYTES:
                    return None
                body.extend(chunk)
    except (httpx.HTTPError, TypeError, ValueError):
        return None
    return bytes(body)
