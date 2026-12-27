from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import zlib
from contextlib import ExitStack
from urllib.parse import urlencode, urlparse

from music_links_bot.artwork.cover_style import (
    apply_cover_signature,
    brand_label_override,
    photo_branding_enabled,
    signature_cache_key,
)
from music_links_bot.core.constants import MAX_LINKS_PER_MESSAGE
from music_links_bot.core.models import TrackMatch
from music_links_bot.tg.telegram_gateway import feature_enabled
from music_links_bot.tg.webhook_secret import secrets_match

COLLAGE_VERSION = "v2"
MIN_COLLAGE_ITEMS = 2
MAX_COLLAGE_ITEMS = MAX_LINKS_PER_MESSAGE
MAX_ARTWORK_BYTES = 3 * 1024 * 1024
MAX_TOTAL_ARTWORK_BYTES = MAX_COLLAGE_ITEMS * MAX_ARTWORK_BYTES
MAX_ARTWORK_PIXELS = 12_000_000
MAX_COLLAGE_SIZE = 1_200
MAX_SOURCE_URL_LENGTH = 2_048
MAX_PAYLOAD_LENGTH = 12_000
MAX_DECODED_PAYLOAD_BYTES = 10_000
MAX_PREVIEW_URL_LENGTH = 2_048
_COMPRESSED_PAYLOAD_PREFIX = b"z"
_ARTWORK_HOST_SUFFIXES = (
    "dzcdn.net",
    "mzstatic.com",
    "ntslive.co.uk",
    "scdn.co",
    "sndcdn.com",
    "spotifycdn.com",
    "ytimg.com",
    "resources.tidal.com",
    "bcbits.com",
    "music.yandex.net",
    "avatars.yandex.net",
    # Film and series stills: Netflix, Disney+ (Apple TV+ is on mzstatic).
    "nflxso.net",
    "images.edge.bamgrid.com",
)


def collection_collage_preview_url(
    tracks: list[TrackMatch],
    *,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Build a signed public image URL for a 2–12-cover classic preview."""
    if not feature_enabled("COLLECTION_COLLAGE_ENABLED", default=True):
        return None
    if len(tracks) < MIN_COLLAGE_ITEMS:
        return None

    artwork_urls: list[str] = []
    for track in tracks:
        thumbnail = str(track.thumbnail_url or "").strip()
        if thumbnail and _safe_source_url(thumbnail) and thumbnail not in artwork_urls:
            artwork_urls.append(thumbnail)
            if len(artwork_urls) == MAX_COLLAGE_ITEMS:
                break
    if len(artwork_urls) < MIN_COLLAGE_ITEMS:
        return None
    return _artwork_preview_url(
        artwork_urls, base_url=base_url, signing_secret=signing_secret
    )


VIDEO_MODE = "v"  # every tile is a video frame
MIX_MODE = "m"  # the first tile is the release cover, the rest are frames
FRAME_MODE = "w"  # one wide still (a film, a series), kept 16:9
COLLAGE_MODES = {VIDEO_MODE, MIX_MODE, FRAME_MODE}


def video_collage_preview_url(
    videos: list,
    *,
    track: TrackMatch | None = None,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Signed collage of clip frames (with the release cover first, if any)."""
    if not feature_enabled("COLLECTION_COLLAGE_ENABLED", default=True):
        return None
    urls: list[str] = []
    cover = str(getattr(track, "thumbnail_url", "") or "").strip()
    if track is not None:
        if not cover or not _safe_source_url(cover):
            return None
        urls.append(cover)
    for video in videos:
        frame = str(getattr(video, "thumbnail_url", "") or "").strip()
        if frame and _safe_source_url(frame) and frame not in urls:
            urls.append(frame)
        if len(urls) == MAX_COLLAGE_ITEMS:
            break
    if len(urls) < MIN_COLLAGE_ITEMS:
        return None
    return _artwork_preview_url(
        urls,
        base_url=base_url,
        signing_secret=signing_secret,
        mode=MIX_MODE if track is not None else VIDEO_MODE,
    )


_FLAGS_MODE = re.compile(rf"b[01]{{2,{MAX_COLLAGE_ITEMS}}}")


def media_collage_preview_url(
    tracks: list[TrackMatch],
    videos: list,
    *,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Signed collage for a mixed post: release covers first, then clip frames.

    Each tile's ▶ flag travels signed as a bit string ("b0011"), so any mix of
    songs and videos keeps the right badges.
    """
    if not feature_enabled("COLLECTION_COLLAGE_ENABLED", default=True):
        return None

    def images(items) -> list[str]:
        found: list[str] = []
        for item in items:
            image = str(getattr(item, "thumbnail_url", "") or "").strip()
            if image and _safe_source_url(image) and image not in found:
                found.append(image)
        return found

    covers, frames = images(tracks), images(videos)
    frames = [frame for frame in frames if frame not in covers]
    # Clips keep a place even when six songs come first: covers take what is
    # left after up to two frames, then any unused slots go back to either.
    clip_slots = min(len(frames), 2)
    chosen_covers = covers[: MAX_COLLAGE_ITEMS - clip_slots]
    chosen_frames = frames[: MAX_COLLAGE_ITEMS - len(chosen_covers)]
    urls = [*chosen_covers, *chosen_frames]
    flags = [False] * len(chosen_covers) + [True] * len(chosen_frames)
    if len(urls) < MIN_COLLAGE_ITEMS:
        return None
    return _artwork_preview_url(
        urls,
        base_url=base_url,
        signing_secret=signing_secret,
        # Without any clip frame this is a plain cover collage.
        mode="b" + "".join("1" if flag else "0" for flag in flags)
        if any(flags)
        else None,
    )


def valid_collage_mode(mode: str | None) -> bool:
    return mode is None or mode in COLLAGE_MODES or bool(_FLAGS_MODE.fullmatch(mode))


def collage_play_flags(mode: str | None, count: int) -> list[bool]:
    if mode == VIDEO_MODE:
        return [True] * count
    if mode == MIX_MODE:
        return [False] + [True] * max(0, count - 1)
    if mode and _FLAGS_MODE.fullmatch(mode):
        bits = [bit == "1" for bit in mode[1:]][:count]
        return bits + [False] * (count - len(bits))
    return [False] * count


def branded_artwork_preview_url(
    artwork_url: str | None,
    *,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Signed single-cover image for Telegram link previews and inline posts."""
    if (
        not photo_branding_enabled()
        or not artwork_url
        or not _safe_source_url(artwork_url)
    ):
        return None
    return _artwork_preview_url(
        [artwork_url], base_url=base_url, signing_secret=signing_secret
    )


def branded_frame_preview_url(
    image_url: str | None,
    *,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Signed wide still with the cover signature (film and series cards)."""
    if not photo_branding_enabled() or not image_url or not _safe_source_url(image_url):
        return None
    return _artwork_preview_url(
        [image_url],
        base_url=base_url,
        signing_secret=signing_secret,
        mode=FRAME_MODE,
    )


def branded_video_frame_url(
    still_url: str | None,
    *,
    base_url: str | None = None,
    signing_secret: str | None = None,
) -> str | None:
    """Signed 16:9 video frame with ▶ and the signature (one-video cards)."""
    if not photo_branding_enabled() or not still_url or not _safe_source_url(still_url):
        return None
    return _artwork_preview_url(
        [still_url],
        base_url=base_url,
        signing_secret=signing_secret,
        mode=VIDEO_MODE,
    )


def signed_cover_url(artwork_url: str | None) -> str | None:
    """The artwork with the cover signature when branding can serve it, else as is."""
    return branded_artwork_preview_url(artwork_url) or artwork_url


def _artwork_preview_url(
    artwork_urls: list[str],
    *,
    base_url: str | None,
    signing_secret: str | None,
    mode: str | None = None,
) -> str | None:
    public_origin = _public_origin(base_url)
    secret = str(signing_secret or os.getenv("BOT_TOKEN") or "").strip()
    if not public_origin or not secret:
        return None

    payload = _encode_payload(artwork_urls)
    label = brand_label_override()
    signature = _signature(payload, secret, label=label, mode=mode)
    params = {"p": payload, "s": signature, "v": signature_cache_key()}
    if label:
        # The image function has no Redis: the owner's label travels signed.
        params["l"] = label
    if mode:
        params["m"] = mode
    query = urlencode(params)
    preview_url = f"{public_origin}/api/collage?{query}"
    return preview_url if len(preview_url) <= MAX_PREVIEW_URL_LENGTH else None


def is_generated_artwork_url(url: str | None) -> bool:
    """Identify our signed image URLs, not arbitrary provider pages."""
    if not url:
        return False
    parsed = urlparse(url)
    origin = _public_origin(None)
    if not origin or parsed.netloc != urlparse(origin).netloc:
        return False
    from urllib.parse import parse_qs

    query = parse_qs(parsed.query)
    return parsed.path == "/api/collage" and bool(query.get("p") and query.get("s"))


def decode_collage_payload(
    payload: str,
    signature: str,
    *,
    signing_secret: str,
    allow_single: bool = False,
    label: str | None = None,
    mode: str | None = None,
) -> list[str] | None:
    """Verify a collage request and return only safe HTTPS artwork URLs."""
    if (
        not signing_secret
        or not isinstance(payload, str)
        or not payload
        or not payload.isascii()
        or len(payload) > MAX_PAYLOAD_LENGTH
    ):
        return None
    if not valid_collage_mode(mode):
        return None
    if not secrets_match(
        signature, _signature(payload, signing_secret, label=label, mode=mode)
    ):
        return None

    try:
        padding = "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(payload + padding)
        if decoded.startswith(_COMPRESSED_PAYLOAD_PREFIX):
            decompressor = zlib.decompressobj()
            decoded = decompressor.decompress(
                decoded[len(_COMPRESSED_PAYLOAD_PREFIX) :],
                MAX_DECODED_PAYLOAD_BYTES + 1,
            )
            if (
                len(decoded) > MAX_DECODED_PAYLOAD_BYTES
                or decompressor.unconsumed_tail
                or decompressor.unused_data
                or not decompressor.eof
            ):
                return None
        elif len(decoded) > MAX_DECODED_PAYLOAD_BYTES:
            return None
        value = json.loads(decoded)
    except (ValueError, TypeError, json.JSONDecodeError, zlib.error):
        return None

    if not isinstance(value, list):
        return None
    urls = [str(url).strip() for url in value]
    minimum = 1 if allow_single else MIN_COLLAGE_ITEMS
    if not minimum <= len(urls) <= MAX_COLLAGE_ITEMS:
        return None
    if len(set(urls)) < minimum:
        return None
    return urls if all(_safe_source_url(url) for url in urls) else None


def compose_collection_collage(
    artwork_images: list[bytes],
    *,
    size: int = 1_200,
    gap: int = 10,
    label: str | None = None,
    play: list[bool] | None = None,
) -> bytes | None:
    """Compose downloaded artwork into a deterministic square JPEG.

    ``play`` marks video frames: they lose YouTube's letterbox bars and get a
    ▶ badge, so a post with clips reads as "watchable" at a glance.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None

    if not 32 <= size <= MAX_COLLAGE_SIZE or not 0 <= gap <= size // 12:
        return None
    sources = artwork_images[:MAX_COLLAGE_ITEMS]
    if sum(len(raw) for raw in sources) > MAX_TOTAL_ARTWORK_BYTES:
        return None

    flags = list(play or [])[: len(sources)]
    flags += [False] * (len(sources) - len(flags))
    with ExitStack() as resources:
        images = []
        image_flags: list[bool] = []
        for raw, is_video in zip(sources, flags, strict=True):
            if len(raw) > MAX_ARTWORK_BYTES:
                continue
            try:
                with Image.open(io.BytesIO(raw)) as source:
                    if source.width * source.height > MAX_ARTWORK_PIXELS:
                        continue
                    # Keep only reduced images across iterations, not twelve
                    # full-resolution decoded originals at once.
                    source.thumbnail((size, size), Image.Resampling.LANCZOS)
                    image = resources.enter_context(ImageOps.exif_transpose(source))
                    if is_video:
                        image = resources.enter_context(_trim_letterbox(image))
                    images.append(image)
                    image_flags.append(is_video)
            except (OSError, TypeError, ValueError, Image.DecompressionBombError):
                continue
        if len(images) < MIN_COLLAGE_ITEMS:
            return None

        try:
            canvas = resources.enter_context(
                Image.new("RGB", (size, size), (18, 18, 20))
            )
            for image, is_video, box in zip(
                images,
                image_flags,
                _layout_boxes(len(images), size, gap),
                strict=True,
            ):
                left, top, right, bottom = box
                target_size = (right - left, bottom - top)
                with (
                    image.convert("RGBA") as rgba,
                    ImageOps.fit(
                        rgba, target_size, method=Image.Resampling.LANCZOS
                    ) as fitted,
                    Image.new("RGB", target_size, (18, 18, 20)) as tile,
                    fitted.getchannel("A") as mask,
                ):
                    tile.paste(fitted, mask=mask)
                    if is_video:
                        _draw_play_badge(tile)
                    canvas.paste(tile, (left, top))

            if label is not None:
                canvas = resources.enter_context(
                    apply_cover_signature(canvas, label=label)
                )

            output = io.BytesIO()
            canvas.save(output, "JPEG", quality=88, optimize=True)
            return output.getvalue()
        except (OSError, TypeError, ValueError):
            return None


FRAME_SIZE = (1_200, 675)


def compose_frame(
    artwork: bytes,
    *,
    label: str | None = None,
    play: bool = False,
) -> bytes | None:
    """One wide still (a film's hero shot, a clip's frame) as a 16:9 JPEG.

    ``play`` marks a video frame: YouTube's letterbox bars go and a ▶ badge
    says the card is a video.

    A square crop would cut the cast out of a film still, so a frame keeps the
    screen's shape and gets the same signature footer as a cover.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None

    if len(artwork) > MAX_ARTWORK_BYTES:
        return None
    try:
        with ExitStack() as resources:
            source = resources.enter_context(Image.open(io.BytesIO(artwork)))
            if source.width * source.height > MAX_ARTWORK_PIXELS:
                return None
            source.thumbnail((FRAME_SIZE[0], FRAME_SIZE[0]), Image.Resampling.LANCZOS)
            image = resources.enter_context(ImageOps.exif_transpose(source))
            rgb = resources.enter_context(image.convert("RGB"))
            if play:
                rgb = resources.enter_context(_trim_letterbox(rgb))
            frame = resources.enter_context(
                ImageOps.fit(rgb, FRAME_SIZE, method=Image.Resampling.LANCZOS)
            )
            if play:
                _draw_play_badge(frame)
            if label is not None:
                frame = resources.enter_context(
                    apply_cover_signature(frame, label=label)
                )
            output = io.BytesIO()
            frame.save(output, "JPEG", quality=88, optimize=True)
            return output.getvalue()
    except (OSError, TypeError, ValueError, Image.DecompressionBombError):
        return None


def _trim_letterbox(image):
    """YouTube's 4:3 thumbnails carry black bars around a 16:9 frame."""
    width, height = image.size
    if not width or not height or abs(width / height - 4 / 3) > 0.02:
        return image.copy()
    frame_height = round(width * 9 / 16)
    top = (height - frame_height) // 2
    return image.crop((0, top, width, top + frame_height))


def _draw_play_badge(tile) -> None:
    """A soft dark circle with a white triangle in the middle of the tile."""
    from PIL import Image, ImageDraw

    width, height = tile.size
    radius = max(8, int(min(width, height) * 0.13))
    cx, cy = width // 2, height // 2
    with Image.new("RGBA", tile.size, (0, 0, 0, 0)) as overlay:
        draw = ImageDraw.Draw(overlay)
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius), fill=(0, 0, 0, 150)
        )
        side = radius * 0.9
        draw.polygon(
            [
                (cx - side * 0.38, cy - side * 0.55),
                (cx - side * 0.38, cy + side * 0.55),
                (cx + side * 0.62, cy),
            ],
            fill=(255, 255, 255, 235),
        )
        with (
            tile.convert("RGBA") as rgba,
            Image.alpha_composite(rgba, overlay) as composed,
            composed.convert("RGB") as result,
        ):
            tile.paste(result)


def _layout_boxes(count: int, size: int, gap: int) -> list[tuple[int, int, int, int]]:
    if count >= 7:
        columns, extra = divmod(count, 3)
        return [
            box
            for row in range(3)
            for box in _grid_row_boxes(
                columns=columns + int(row < extra),
                top=row * (size + gap) // 3,
                bottom=(row + 1) * (size + gap) // 3 - gap,
                size=size,
                gap=gap,
            )
        ]
    middle = size // 2
    if count == 2:
        return [(0, 0, middle - gap // 2, size), (middle + gap // 2, 0, size, size)]
    if count == 3:
        return [
            (0, 0, middle - gap // 2, size),
            (middle + gap // 2, 0, size, middle - gap // 2),
            (middle + gap // 2, middle + gap // 2, size, size),
        ]
    if count == 5:
        return [
            *_grid_row_boxes(
                columns=3,
                top=0,
                bottom=middle - gap // 2,
                size=size,
                gap=gap,
            ),
            *_grid_row_boxes(
                columns=2,
                top=middle + gap // 2,
                bottom=size,
                size=size,
                gap=gap,
            ),
        ]
    if count == 6:
        return [
            *_grid_row_boxes(
                columns=3,
                top=0,
                bottom=middle - gap // 2,
                size=size,
                gap=gap,
            ),
            *_grid_row_boxes(
                columns=3,
                top=middle + gap // 2,
                bottom=size,
                size=size,
                gap=gap,
            ),
        ]
    return [
        (0, 0, middle - gap // 2, middle - gap // 2),
        (middle + gap // 2, 0, size, middle - gap // 2),
        (0, middle + gap // 2, middle - gap // 2, size),
        (middle + gap // 2, middle + gap // 2, size, size),
    ]


def _grid_row_boxes(
    *,
    columns: int,
    top: int,
    bottom: int,
    size: int,
    gap: int,
) -> list[tuple[int, int, int, int]]:
    available = size - gap * (columns - 1)
    return [
        (
            (available * index) // columns + gap * index,
            top,
            (available * (index + 1)) // columns + gap * index,
            bottom,
        )
        for index in range(columns)
    ]


def _encode_payload(urls: list[str]) -> str:
    raw = json.dumps(urls, ensure_ascii=True, separators=(",", ":")).encode()
    compressed = _COMPRESSED_PAYLOAD_PREFIX + zlib.compress(raw, level=9)
    encoded = compressed if len(compressed) < len(raw) else raw
    return base64.urlsafe_b64encode(encoded).decode().rstrip("=")


def _signature(
    payload: str,
    secret: str,
    *,
    label: str | None = None,
    mode: str | None = None,
) -> str:
    message = f"{COLLAGE_VERSION}:{payload}".encode()
    if label:
        message += b"\x00" + label.encode()
    if mode:
        message += b"\x01" + mode.encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()[:32]


def _public_origin(explicit: str | None) -> str | None:
    raw = (
        (explicit or "").strip()
        or os.getenv("WEBHOOK_BASE_URL", "").strip()
        or os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
        or os.getenv("VERCEL_URL", "").strip()
    )
    if not raw:
        return None
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port not in {None, 443}
    ):
        return None
    return f"https://{parsed.hostname}"


def _safe_source_url(value: str) -> bool:
    if not value or len(value) > MAX_SOURCE_URL_LENGTH:
        return False
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return False
    hostname = (parsed.hostname or "").casefold().rstrip(".")
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username
        or parsed.password
        or port not in {None, 443}
        or hostname == "localhost"
        or hostname.endswith((".local", ".internal"))
        or not any(
            hostname == suffix or hostname.endswith(f".{suffix}")
            for suffix in _ARTWORK_HOST_SUFFIXES
        )
    ):
        return False
    try:
        return ipaddress.ip_address(hostname).is_global
    except ValueError:
        return True
