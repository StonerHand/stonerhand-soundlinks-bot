"""Shared cover signature for single releases and collection previews."""

from __future__ import annotations

import hashlib
import os
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar

_TRUE = {"1", "true", "yes", "on"}


def photo_branding_enabled() -> bool:
    return os.getenv("BRAND_PHOTO_FRAME", "1").strip().casefold() in _TRUE


# Set by the bot from Redis (owner edits it in Settings); wins over BRAND_LABEL.
_LABEL_OVERRIDE: str | None = None
_REQUEST_LABEL: ContextVar[tuple[str | None] | None] = ContextVar(
    "cover_label", default=None
)
MAX_BRAND_LABEL_LENGTH = 40


def set_brand_label_override(value: str | None) -> None:
    global _LABEL_OVERRIDE
    cleaned = " ".join(str(value or "").split())[:MAX_BRAND_LABEL_LENGTH]
    if _REQUEST_LABEL.get() is not None:
        _REQUEST_LABEL.set((cleaned or None,))
    else:
        _LABEL_OVERRIDE = cleaned or None


def brand_label_override() -> str | None:
    scoped = _REQUEST_LABEL.get()
    return scoped[0] if scoped is not None else _LABEL_OVERRIDE


def brand_label(default: str = "@stonerhand") -> str:
    return brand_label_override() or os.getenv("BRAND_LABEL", "").strip() or default


@contextmanager
def cover_label_context(label: str | None):
    token = _REQUEST_LABEL.set((label,))
    try:
        yield
    finally:
        _REQUEST_LABEL.reset(token)


def signature_cache_key() -> str:
    value = f"signature-v5:{photo_branding_enabled()}:{brand_label()}"
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def _font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 — no scalable default
        return ImageFont.load_default()


def apply_cover_signature(image, *, label: str):
    """Return a new RGB image; preserve the source dimensions and pixels above the footer."""
    from PIL import Image, ImageDraw

    with ExitStack() as resources:
        width, height = image.size
        overlay = resources.enter_context(
            Image.new("RGBA", (width, height), (0, 0, 0, 0))
        )
        draw = ImageDraw.Draw(overlay)
        bar_height = int(height * 0.18)
        for row in range(bar_height):
            alpha = int(95 * (row / bar_height))
            draw.line(
                [
                    (0, height - bar_height + row),
                    (width, height - bar_height + row),
                ],
                fill=(0, 0, 0, alpha),
            )
        if label:
            draw.text(
                (int(width * 0.05), height - int(bar_height * 0.60)),
                label[:160],
                font=_font(max(1, round(height * 0.0375))),
                fill=(255, 255, 255, 235),
            )
        rgba = resources.enter_context(image.convert("RGBA"))
        composite = resources.enter_context(Image.alpha_composite(rgba, overlay))
        return composite.convert("RGB")
