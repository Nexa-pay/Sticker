# -*- coding: utf-8 -*-
"""Text-to-Sticker / Text-to-Emoji generator & Photo Sticker Effects.

Renders at 2x supersampling and downscales with Lanczos (+ subtle unsharp for 100x100 emojis)
so both 512x512 stickers and 100x100 custom emojis look crisp and vibrant.
"""

import os
import textwrap
import time
from typing import Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from media_engine import CUSTOM_EMOJI_SIZE, MAX_STATIC_STICKER_BYTES, STATIC_STICKER_SIZE

# Candidate system bold fonts on Debian/Ubuntu/Alpine VPS
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]

TEXT_STYLES = {
    "gradient": {
        "label": "🌈 Gradient Pill",
        "bg_start": (106, 17, 203),
        "bg_end": (255, 65, 108),
        "text": (255, 255, 255, 255),
        "stroke": (25, 10, 45, 200),
        "border": (255, 255, 255, 110),
        "pill": True,
    },
    "neon": {
        "label": "⚡ Neon Glow",
        "bg_start": (12, 16, 36),
        "bg_end": (22, 28, 58),
        "text": (0, 245, 255, 255),
        "stroke": (255, 0, 170, 230),
        "border": (0, 245, 255, 235),
        "pill": True,
        "glow": (0, 245, 255, 180),
    },
    "meme": {
        "label": "🔥 Bold Meme",
        "bg_start": None,
        "bg_end": None,
        "text": (255, 255, 255, 255),
        "stroke": (0, 0, 0, 255),
        "border": None,
        "pill": False,
    },
    "glass": {
        "label": "💎 Dark Glass",
        "bg_start": (28, 32, 44),
        "bg_end": (18, 20, 30),
        "text": (245, 248, 255, 255),
        "stroke": (0, 0, 0, 140),
        "border": (255, 255, 255, 130),
        "pill": True,
    },
    "gold": {
        "label": "👑 Gold Luxury",
        "bg_start": (32, 24, 12),
        "bg_end": (64, 46, 18),
        "text": (255, 215, 95, 255),
        "stroke": (20, 12, 4, 240),
        "border": (255, 205, 75, 220),
        "pill": True,
    },
}


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _create_gradient(size: Tuple[int, int], c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> Image.Image:
    w, h = size
    base = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(base)
    for y in range(h):
        t = y / max(h - 1, 1)
        r = int(c1[0] + (c2[0] - c1[0]) * t)
        g = int(c1[1] + (c2[1] - c1[1]) * t)
        b = int(c1[2] + (c2[2] - c1[2]) * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b, 245))
    return base


def _wrap_and_fit(
    text: str,
    max_width: int,
    max_height: int,
    start_size: int,
    min_size: int,
) -> tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont, int]:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        cleaned = "Hello!"

    # Preserve explicit newlines if user typed multiple lines
    raw_lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if len(raw_lines) > 1:
        candidate_widths = [18]
    else:
        n = len(cleaned)
        if n <= 8:
            candidate_widths = [10]
        elif n <= 20:
            candidate_widths = [12, 10]
        elif n <= 45:
            candidate_widths = [15, 13]
        else:
            candidate_widths = [18, 16]

    probe = Image.new("RGBA", (10, 10))
    draw = ImageDraw.Draw(probe)

    for size in range(start_size, min_size - 1, -4):
        font = _load_font(size)
        stroke_w = max(2, size // 16)
        for wrap_w in candidate_widths:
            if len(raw_lines) > 1:
                wrapped = "\n".join(textwrap.fill(line, width=wrap_w) for line in raw_lines)
            else:
                wrapped = textwrap.fill(cleaned, width=wrap_w)
            bbox = draw.multiline_textbbox(
                (0, 0), wrapped, font=font, spacing=max(8, size // 6),
                align="center", stroke_width=stroke_w
            )
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            if tw <= max_width and th <= max_height:
                return wrapped, font, stroke_w

    font = _load_font(min_size)
    wrapped = textwrap.fill(cleaned, width=18)
    return wrapped, font, max(2, min_size // 16)


def render_text_sticker(
    text: str,
    output_dir: str,
    style_key: str = "gradient",
    custom_emoji: bool = False,
) -> str:
    """Render styled text into a Telegram-ready 512x512 sticker or 100x100 custom emoji WebP."""
    os.makedirs(output_dir, exist_ok=True)
    style = TEXT_STYLES.get(style_key, TEXT_STYLES["gradient"])

    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    # 2x supersampling (min 512 internal canvas for clean typography)
    hi = max(target * 2, 512)
    canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))

    pad = int(hi * 0.11)
    max_text_w = hi - pad * 2 - (int(hi * 0.10) if style["pill"] else 0)
    max_text_h = hi - pad * 2 - (int(hi * 0.10) if style["pill"] else 0)

    wrapped, font, stroke_w = _wrap_and_fit(
        text,
        max_width=max_text_w,
        max_height=max_text_h,
        start_size=int(hi * 0.28),
        min_size=int(hi * 0.06),
    )

    draw = ImageDraw.Draw(canvas)
    spacing = max(8, getattr(font, "size", 32) // 6)
    bbox = draw.multiline_textbbox(
        (0, 0), wrapped, font=font, spacing=spacing, align="center", stroke_width=stroke_w
    )
    tw = int(round(bbox[2] - bbox[0]))
    th = int(round(bbox[3] - bbox[1]))

    if style["pill"] and style["bg_start"] and style["bg_end"]:
        box_pad_x = int(hi * 0.08)
        box_pad_y = int(hi * 0.07)
        bw = int(min(hi - int(hi * 0.08), tw + box_pad_x * 2))
        bh = int(min(hi - int(hi * 0.08), th + box_pad_y * 2))
        bx0 = (hi - bw) // 2
        by0 = (hi - bh) // 2
        bx1 = bx0 + bw
        by1 = by0 + bh
        radius = min(bw, bh) // 4

        # Subtle drop shadow or neon glow
        shadow = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        glow_col = style.get("glow") or (0, 0, 0, 125)
        offset_y = 0 if style.get("glow") else int(hi * 0.015)
        sdraw.rounded_rectangle(
            [bx0, by0 + offset_y, bx1, by1 + offset_y], radius=radius, fill=glow_col
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=int(hi * 0.025)))
        canvas = Image.alpha_composite(canvas, shadow)

        # Gradient rounded rectangle
        grad = _create_gradient((bw, bh), style["bg_start"], style["bg_end"])
        mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, bw - 1, bh - 1], radius=radius, fill=255)
        pill_layer = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        pill_layer.paste(grad, (bx0, by0), mask)
        canvas = Image.alpha_composite(canvas, pill_layer)

        if style["border"]:
            bdraw = ImageDraw.Draw(canvas)
            bdraw.rounded_rectangle(
                [bx0, by0, bx1, by1],
                radius=radius,
                outline=style["border"],
                width=max(4, hi // 110),
            )

    # Center text accurately using bbox offsets
    tx = (hi - tw) // 2 - bbox[0]
    ty = (hi - th) // 2 - bbox[1]

    tdraw = ImageDraw.Draw(canvas)
    if style_key == "meme":
        stroke_w = max(stroke_w, int(hi * 0.018))
    tdraw.multiline_text(
        (tx, ty),
        wrapped,
        font=font,
        fill=style["text"],
        spacing=spacing,
        align="center",
        stroke_width=stroke_w,
        stroke_fill=style["stroke"],
    )

    final_img = canvas.resize((target, target), Image.Resampling.LANCZOS)
    if custom_emoji:
        final_img = final_img.filter(ImageFilter.UnsharpMask(radius=0.7, percent=80, threshold=2))

    out_path = os.path.join(output_dir, f"text_sticker_{time.time_ns()}.webp")
    if custom_emoji:
        final_img.save(out_path, "WEBP", lossless=True, quality=100, method=6)
        if os.path.getsize(out_path) > MAX_STATIC_STICKER_BYTES:
            final_img.save(out_path, "WEBP", quality=95, method=6)
    else:
        final_img.save(out_path, "WEBP", quality=95, method=6)
        if os.path.getsize(out_path) > MAX_STATIC_STICKER_BYTES:
            final_img.save(out_path, "WEBP", quality=80, method=5)
    return out_path


# ====================================================================
# PHOTO STICKER EFFECTS (CIRCLE / ROUNDED / WHITE OUTLINE BORDER)
# ====================================================================
def apply_photo_effect(
    input_path: str,
    output_dir: str,
    effect: str = "rounded",
    custom_emoji: bool = False,
) -> str:
    """Apply a clean sticker effect (circle, rounded, border) to a photo."""
    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    hi = max(target * 2, 512)

    with Image.open(input_path) as src:
        img = ImageOps.exif_transpose(src).convert("RGBA")

    if effect == "circle":
        img = ImageOps.fit(img, (hi - 24, hi - 24), Image.Resampling.LANCZOS)
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).ellipse([0, 0, img.size[0] - 1, img.size[1] - 1], fill=255)
        canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        # Subtle white ring
        ImageDraw.Draw(canvas).ellipse([4, 4, hi - 5, hi - 5], fill=(255, 255, 255, 245))
        canvas.paste(img, (12, 12), mask)
    elif effect == "border":
        pad = int(hi * 0.06)
        img.thumbnail((hi - pad * 2, hi - pad * 2), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        ox = (hi - img.width) // 2
        oy = (hi - img.height) // 2
        # Build white border around alpha silhouette
        alpha = img.getchannel("A")
        outline_mask = alpha.filter(ImageFilter.MaxFilter(size=max(9, (hi // 36) | 1)))
        white = Image.new("RGBA", img.size, (255, 255, 255, 255))
        canvas.paste(white, (ox, oy), outline_mask)
        canvas.alpha_composite(img, (ox, oy))
    else:  # rounded
        img = ImageOps.fit(img, (hi - 20, hi - 20), Image.Resampling.LANCZOS)
        radius = hi // 6
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, img.size[0] - 1, img.size[1] - 1], radius=radius, fill=255
        )
        canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        canvas.paste(img, (10, 10), mask)

    final_img = canvas.resize((target, target), Image.Resampling.LANCZOS)
    if custom_emoji:
        final_img = final_img.filter(ImageFilter.UnsharpMask(radius=0.7, percent=80, threshold=2))

    out_path = os.path.join(output_dir, f"fx_{effect}_{time.time_ns()}.webp")
    final_img.save(out_path, "WEBP", quality=95, method=6)
    return out_path
