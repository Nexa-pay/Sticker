# -*- coding: utf-8 -*-
import asyncio
import html
import logging
import os
import random
import re
import shutil
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F, types
from aiogram.enums import ChatMemberStatus, StickerFormat
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramRetryAfter,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramServerError,
)
import aiohttp
from urllib.parse import quote_plus
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultGif,
    InputSticker,
    LinkPreviewOptions,
)
from motor.motor_asyncio import AsyncIOMotorClient

import gzip
import json
import textwrap
import zipfile
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

try:
    import psutil
except ImportError:
    psutil = None

# ====================================================================
# CONFIGURATION
# ====================================================================
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
DB_NAME = (os.getenv("DB_NAME") or os.getenv("MONGO_DB") or "sticker_bot").strip()

ADMIN_USERNAMES = {"irtzaakash", "itzaakash"}

# ---- Public mode & branding ----------------------------------------
PUBLIC_MODE = os.getenv("PUBLIC_MODE", "true").strip().lower() in {"1", "true", "yes", "on"}
BRAND_TAG = os.getenv("BRAND_TAG", "@stickerclubs").strip() or "@stickerclubs"
TITLE_SUFFIX = f" : {BRAND_TAG}"
MAX_USER_TITLE = 64 - len(TITLE_SUFFIX)
DEFAULT_EMOJI = "😊"

# Showcase pack & Channel auto-post defaults
COLLECTION_ENABLED = os.getenv("COLLECTION_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
COLLECTION_TITLE = os.getenv("COLLECTION_TITLE", "All Packs").strip() or "All Packs"
POST_CHANNEL = os.getenv("POST_CHANNEL", BRAND_TAG).strip()
EMOJI_POST_COUNT = max(1, min(10, int(os.getenv("EMOJI_POST_COUNT", "3"))))

# Force Join defaults
FORCE_JOIN_ENABLED = os.getenv("FORCE_JOIN_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
FORCE_JOIN_CHANNEL = os.getenv("FORCE_JOIN_CHANNEL", "@stickerclubs").strip() or "@stickerclubs"
FORCE_JOIN_LINK = os.getenv("FORCE_JOIN_LINK", "https://t.me/stickerclubs").strip() or "https://t.me/stickerclubs"

# Owner contact
OWNER_CONTACT = os.getenv("OWNER_CONTACT", "https://t.me/advikprakash").strip() or "https://t.me/advikprakash"

# Auto-Watermark defaults (Style 3 = top_left compact tag)
WATERMARK_ENABLED = os.getenv("WATERMARK_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
WATERMARK_TEXT = os.getenv("WATERMARK_TEXT", BRAND_TAG).strip() or BRAND_TAG
WATERMARK_STYLE = os.getenv("WATERMARK_STYLE", "top_left").strip() or "top_left"

# GIF / Meme Search API keys (Tenor v1 public demo key works out of the box; set your own for higher quota)
TENOR_API_KEY = os.getenv("TENOR_API_KEY", "").strip()
GIPHY_API_KEY = os.getenv("GIPHY_API_KEY", "").strip()
PINTEREST_COOKIES_PATH = os.getenv("PINTEREST_COOKIES_PATH", "pinterest_cookies.json").strip() or "pinterest_cookies.json"
DEFAULT_PINTEREST_BOARD = os.getenv("PINTEREST_BOARD_URL", "https://pin.it/7G3h2CxjA").strip()

# NSFW Shield defaults (local AI via NudeNet + keyword filter + auto-ban on 3 strikes)
NSFW_GUARD_ENABLED = os.getenv("NSFW_GUARD_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
NSFW_THRESHOLD = float(os.getenv("NSFW_THRESHOLD", "0.55"))
NSFW_AUTO_BAN_STRIKES = int(os.getenv("NSFW_AUTO_BAN_STRIKES", "3"))

try:
    from nudenet import NudeDetector as _NudeDetector
except ImportError:
    _NudeDetector = None

try:
    from rembg import new_session as _rembg_new_session, remove as _rembg_remove
except ImportError:
    _rembg_new_session = None
    _rembg_remove = None

try:
    from pinterest_dl import PinterestDL as _PinterestDL
except ImportError:
    _PinterestDL = None

try:
    from ddgs import DDGS as _DDGS
except ImportError:
    _DDGS = None

# Optional Telegram custom emoji IDs for button icons (preserved intact)
BUTTON_STYLES_ENABLED = True
EMOJI_PREMIUM = os.getenv("EMOJI_PREMIUM", "").strip()
EMOJI_STATS = os.getenv("EMOJI_STATS", "").strip()
EMOJI_BROADCAST = os.getenv("EMOJI_BROADCAST", "").strip()
EMOJI_ADMIN = os.getenv("EMOJI_ADMIN", "").strip()
EMOJI_REMOVE = os.getenv("EMOJI_REMOVE", "").strip()
EMOJI_STICKER = os.getenv("EMOJI_STICKER", "").strip()
EMOJI_CUSTOM = os.getenv("EMOJI_CUSTOM", "").strip()

STYLE_PRIMARY = "primary"
STYLE_SUCCESS = "success"
STYLE_DANGER = "danger"

# Upload & Pack limits
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_REGULAR_PACK_ITEMS = 120
MAX_CUSTOM_EMOJI_PACK_ITEMS = 200

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("elite_creator")

# ====================================================================
# HIGH-QUALITY MEDIA ENGINE (IMAGES, TGS, SMART VP9 VIDEO, ZIP)
# ====================================================================

# Telegram limits
STATIC_STICKER_SIZE = 512
CUSTOM_EMOJI_SIZE = 100
MAX_STATIC_STICKER_BYTES = 512 * 1024
MAX_VIDEO_STICKER_BYTES = 256 * 1024
MAX_TGS_BYTES = 64 * 1024
MAX_VIDEO_DURATION = 2.95  # Strictly under Telegram's 3.0s hard cap

# ZIP limits
MAX_ZIP_FILES = 200
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024

VIDEO_EXTS = {".webm", ".mp4", ".mov", ".mkv", ".gif", ".avi", ".m4v", ".mpeg", ".mpg"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

# Cap concurrent FFmpeg jobs for 1.5 CPU / 6 GB RAM VPS
VIDEO_SEMAPHORE = asyncio.Semaphore(4)
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(8)
UPLOAD_SEMAPHORE = asyncio.Semaphore(6)
ADD_CONCURRENCY = 6
CREATE_BATCH_SIZE = 20



# ====================================================================
# VIRAL CREATOR ENGINES: AI BG REMOVER, EMOJI GRID, ANIMATED TEXT, QUOTE
# ====================================================================
import colorsys
import math

_REMBG_SESSION = None


def _get_rembg_session():
    global _REMBG_SESSION
    if _rembg_new_session is None:
        return None
    if _REMBG_SESSION is None:
        logger.info("Loading local rembg (u2netp) AI model for background removal...")
        _REMBG_SESSION = _rembg_new_session("u2netp")
        logger.info("rembg AI background remover ready.")
    return _REMBG_SESSION


def remove_bg_and_style(
    input_path: str,
    output_dir: str,
    outline: str = "white",
    custom_emoji: bool = False,
) -> str:
    """Remove background locally via rembg and optionally add a crisp white or neon sticker outline."""
    if _rembg_remove is None:
        raise ValueError("AI Background Remover is not installed yet. Run: pip install rembg onnxruntime")
    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    hi = max(target * 2, 512)

    with Image.open(input_path) as src_img:
        img = ImageOps.exif_transpose(src_img).convert("RGBA")

    session = _get_rembg_session()
    cutout = _rembg_remove(img, session=session).convert("RGBA")

    # Trim transparent bounding box so the subject fills the sticker nicely
    bbox = cutout.getbbox()
    if bbox:
        cutout = cutout.crop(bbox)

    pad = int(hi * 0.08) if outline != "none" else int(hi * 0.03)
    cutout.thumbnail((hi - pad * 2, hi - pad * 2), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    ox = (hi - cutout.width) // 2
    oy = (hi - cutout.height) // 2

    if outline in {"white", "neon"}:
        alpha = cutout.getchannel("A")
        ksize = max(11, (hi // 30) | 1)
        dilated = alpha.filter(ImageFilter.MaxFilter(size=ksize))
        if outline == "neon":
            glow = dilated.filter(ImageFilter.GaussianBlur(radius=max(6, hi // 45)))
            neon_layer = Image.new("RGBA", cutout.size, (0, 245, 255, 255))
            canvas.paste(neon_layer, (ox, oy), glow)
            inner = Image.new("RGBA", cutout.size, (255, 255, 255, 255))
            canvas.paste(inner, (ox, oy), dilated)
        else:
            white = Image.new("RGBA", cutout.size, (255, 255, 255, 255))
            canvas.paste(white, (ox, oy), dilated)

    canvas.alpha_composite(cutout, (ox, oy))
    final_img = _progressive_downscale(canvas, target)
    if custom_emoji:
        final_img = final_img.filter(ImageFilter.UnsharpMask(radius=0.9, percent=120, threshold=2))

    out_path = os.path.join(output_dir, f"bgcut_{time.time_ns()}.webp")
    if custom_emoji:
        final_img.save(out_path, "WEBP", lossless=True, exact=True, quality=100, method=6)
    else:
        final_img.save(out_path, "WEBP", quality=96, method=6)
    return out_path


def slice_image_to_emoji_grid(input_path: str, output_dir: str, grid_n: int = 3) -> list[str]:
    """Slice 1 photo into grid_n x grid_n ultra-crisp 100x100 custom emoji WebP tiles."""
    os.makedirs(output_dir, exist_ok=True)
    full_size = grid_n * CUSTOM_EMOJI_SIZE
    with Image.open(input_path) as src_img:
        img = ImageOps.exif_transpose(src_img).convert("RGBA")
        # Boost vibrance slightly for small tiles
        alpha = img.getchannel("A")
        rgb = ImageEnhance.Color(img.convert("RGB")).enhance(1.18)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.10)
        img = rgb.convert("RGBA")
        img.putalpha(alpha)
        img = ImageOps.fit(img, (full_size, full_size), Image.Resampling.LANCZOS)

    paths = []
    for row in range(grid_n):
        for col in range(grid_n):
            x0, y0 = col * CUSTOM_EMOJI_SIZE, row * CUSTOM_EMOJI_SIZE
            tile = img.crop((x0, y0, x0 + CUSTOM_EMOJI_SIZE, y0 + CUSTOM_EMOJI_SIZE))
            tile = tile.filter(ImageFilter.UnsharpMask(radius=0.8, percent=110, threshold=2))
            p = os.path.join(output_dir, f"grid_{row}_{col}_{time.time_ns()}.webp")
            tile.save(p, "WEBP", lossless=True, exact=True, quality=100, method=6)
            paths.append(p)
    return paths


async def slice_video_to_emoji_grid(input_path: str, output_dir: str, grid_n: int = 2) -> list[str]:
    """Slice 1 video/GIF into grid_n x grid_n synchronized 100x100 VP9 custom emoji WebM tiles."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise ValueError("FFmpeg not installed.")
    os.makedirs(output_dir, exist_ok=True)
    full_sz = grid_n * CUSTOM_EMOJI_SIZE
    dur = await probe_duration(input_path)
    pts_filter = ""
    if 3.0 < dur <= 6.0:
        pts_filter = f"setpts=PTS/{dur / 2.90:.4f},"

    async def _encode_tile(row: int, col: int) -> str:
        x0, y0 = col * CUSTOM_EMOJI_SIZE, row * CUSTOM_EMOJI_SIZE
        out_p = os.path.join(output_dir, f"vgrid_{row}_{col}_{time.time_ns()}.webm")
        vf = (
            f"{pts_filter}"
            f"scale={full_sz}:{full_sz}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={full_sz}:{full_sz},"
            f"crop={CUSTOM_EMOJI_SIZE}:{CUSTOM_EMOJI_SIZE}:{x0}:{y0},"
            f"setsar=1,fps=24,format=yuva420p"
        )
        async with VIDEO_SEMAPHORE:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", input_path, "-t", "2.90", "-an", "-sn", "-dn",
                "-vf", vf,
                "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                "-b:v", "260K", "-maxrate", "320K", "-bufsize", "320K",
                "-crf", "26", "-deadline", "realtime", "-cpu-used", "5",
                "-row-mt", "1", "-threads", "2", "-auto-alt-ref", "0",
                "-metadata:s:v:0", "alpha_mode=1", "-f", "webm", out_p,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
            if proc.returncode != 0 or not os.path.isfile(out_p):
                raise ValueError("Grid video tile failed: " + stderr.decode(errors="replace")[-300:])
        return out_p

    tasks = [_encode_tile(r, c) for r in range(grid_n) for c in range(grid_n)]
    return await asyncio.gather(*tasks)


async def render_animated_text_sticker(
    text: str,
    output_dir: str,
    anim_style: str = "rainbow",
    custom_emoji: bool = False,
) -> str:
    """Render a smooth 24fps looping VP9 animated text sticker or 100x100 custom emoji."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise ValueError("FFmpeg not installed.")
    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    fps = 24
    total_frames = 48  # 2.0s clean loop
    frames_dir = os.path.join(output_dir, f"anim_frames_{time.time_ns()}")
    os.makedirs(frames_dir, exist_ok=True)

    hi = max(target * 2, 512)
    wrapped, font, stroke_w = _wrap_and_fit(
        text,
        max_width=int(hi * 0.78),
        max_height=int(hi * 0.72),
        start_size=int(hi * 0.25),
        min_size=int(hi * 0.06),
    )
    spacing = max(8, getattr(font, "size", 32) // 6)

    def _gen_frames():
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        bbox = probe.multiline_textbbox((0, 0), wrapped, font=font, spacing=spacing, align="center", stroke_width=stroke_w)
        tw, th = int(round(bbox[2] - bbox[0])), int(round(bbox[3] - bbox[1]))
        for f_idx in range(total_frames):
            t = f_idx / total_frames  # 0..1 loop
            frame = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
            hue = t
            r, g, b = [int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.85, 1.0)]
            r2, g2, b2 = [int(c * 255) for c in colorsys.hsv_to_rgb((hue + 0.25) % 1.0, 0.85, 0.95)]

            bounce_y = int(math.sin(t * 2 * math.pi) * (hi * 0.035)) if anim_style == "bounce" else 0
            pulse = 1.0 + 0.05 * math.sin(t * 2 * math.pi) if anim_style == "neon_pulse" else 1.0

            bw = int(min(hi * 0.92, (tw + hi * 0.14) * pulse))
            bh = int(min(hi * 0.90, (th + hi * 0.12) * pulse))
            bx0 = (hi - bw) // 2
            by0 = (hi - bh) // 2 + bounce_y
            radius = min(bw, bh) // 4

            if anim_style == "neon_pulse":
                glow = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
                ImageDraw.Draw(glow).rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=radius, fill=(r, g, b, 190))
                glow = glow.filter(ImageFilter.GaussianBlur(radius=int(hi * 0.03)))
                frame = Image.alpha_composite(frame, glow)
                ImageDraw.Draw(frame).rounded_rectangle(
                    [bx0, by0, bx0 + bw, by0 + bh], radius=radius, fill=(14, 18, 34, 240), outline=(r, g, b, 255), width=max(5, hi // 90)
                )
                txt_fill = (r, g, b, 255)
            else:
                grad = _create_gradient((bw, bh), (r, g, b), (r2, g2, b2))
                mask = Image.new("L", (bw, bh), 0)
                ImageDraw.Draw(mask).rounded_rectangle([0, 0, bw - 1, bh - 1], radius=radius, fill=255)
                pill = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
                pill.paste(grad, (bx0, by0), mask)
                frame = Image.alpha_composite(frame, pill)
                txt_fill = (255, 255, 255, 255)

            tx = (hi - tw) // 2 - bbox[0]
            ty = (hi - th) // 2 - bbox[1] + bounce_y
            ImageDraw.Draw(frame).multiline_text(
                (tx, ty), wrapped, font=font, fill=txt_fill, spacing=spacing,
                align="center", stroke_width=max(3, stroke_w), stroke_fill=(15, 10, 30, 220),
            )
            small = frame.resize((target, target), Image.Resampling.LANCZOS)
            small.save(os.path.join(frames_dir, f"f_{f_idx:03d}.png"), "PNG")

    await asyncio.to_thread(_gen_frames)
    out_webm = os.path.join(output_dir, f"anim_txt_{time.time_ns()}.webm")
    async with VIDEO_SEMAPHORE:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-framerate", str(fps),
            "-i", os.path.join(frames_dir, "f_%03d.png"),
            "-t", "2.90",
            "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
            "-b:v", "380K", "-maxrate", "460K", "-bufsize", "460K",
            "-crf", "26", "-deadline", "realtime", "-cpu-used", "5",
            "-row-mt", "1", "-threads", "2", "-auto-alt-ref", "0",
            "-metadata:s:v:0", "alpha_mode=1", "-f", "webm", out_webm,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
        if proc.returncode != 0 or not os.path.isfile(out_webm):
            raise ValueError("Animated text render failed: " + stderr.decode(errors="replace")[-300:])
    shutil.rmtree(frames_dir, ignore_errors=True)
    return out_webm


def render_quote_sticker(
    author_name: str,
    quote_text: str,
    output_dir: str,
    avatar_path: str | None = None,
) -> str:
    """Render a sleek Telegram dark-mode chat quote bubble sticker (512x512 WebP)."""
    os.makedirs(output_dir, exist_ok=True)
    hi = 1024
    canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))

    name = (author_name or "User").strip()[:28]
    body = (quote_text or "").strip()[:240]
    if not body:
        body = "Hello!"

    av_size = 136
    av_x = 36
    bubble_x = av_x + av_size + 24
    max_bub_w = hi - bubble_x - 36

    name_font = _load_font(42)
    body_font = _load_font(44)
    wrapped_body = "\n".join(textwrap.fill(line, width=22) for line in body.splitlines() if line.strip()) or body

    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    nb = probe.textbbox((0, 0), name, font=name_font)
    bb = probe.multiline_textbbox((0, 0), wrapped_body, font=body_font, spacing=14)
    nw, nh = int(nb[2] - nb[0]), int(nb[3] - nb[1])
    bw_txt, bh_txt = int(bb[2] - bb[0]), int(bb[3] - bb[1])

    pad_x, pad_y = 42, 34
    bub_w = min(max_bub_w, max(nw, bw_txt) + pad_x * 2 + 20)
    bub_h = min(hi - 80, nh + 22 + bh_txt + pad_y * 2)
    bub_y = (hi - bub_h) // 2

    # Soft shadow
    shadow = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [bubble_x, bub_y + 10, bubble_x + bub_w, bub_y + bub_h + 10], radius=46, fill=(0, 0, 0, 120)
    )
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(radius=18)))

    # Dark Telegram bubble
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle(
        [bubble_x, bub_y, bubble_x + bub_w, bub_y + bub_h],
        radius=46,
        fill=(24, 34, 48, 248),
        outline=(75, 110, 155, 120),
        width=4,
    )

    # Avatar circle aligned with bottom of bubble
    av_y = bub_y + bub_h - av_size
    av_img = None
    if avatar_path and os.path.isfile(avatar_path):
        try:
            with Image.open(avatar_path) as im:
                av_img = ImageOps.fit(im.convert("RGBA"), (av_size, av_size), Image.Resampling.LANCZOS)
        except Exception:
            av_img = None

    av_mask = Image.new("L", (av_size, av_size), 0)
    ImageDraw.Draw(av_mask).ellipse([0, 0, av_size - 1, av_size - 1], fill=255)
    if av_img is None:
        av_img = _create_gradient((av_size, av_size), (88, 101, 242), (235, 69, 158))
        init_ch = (name[0].upper() if name else "U")
        ifont = _load_font(64)
        ib = ImageDraw.Draw(av_img).textbbox((0, 0), init_ch, font=ifont)
        ImageDraw.Draw(av_img).text(
            ((av_size - (ib[2] - ib[0])) // 2 - ib[0], (av_size - (ib[3] - ib[1])) // 2 - ib[1]),
            init_ch, font=ifont, fill=(255, 255, 255, 255),
        )
    canvas.paste(av_img, (av_x, av_y), av_mask)

    # Author name (vibrant cyan) + quote text
    d.text((bubble_x + pad_x - nb[0], bub_y + pad_y - nb[1]), name, font=name_font, fill=(96, 195, 255, 255))
    d.multiline_text(
        (bubble_x + pad_x - bb[0], bub_y + pad_y + nh + 22 - bb[1]),
        wrapped_body, font=body_font, fill=(245, 248, 255, 255), spacing=14,
    )

    final_img = canvas.resize((STATIC_STICKER_SIZE, STATIC_STICKER_SIZE), Image.Resampling.LANCZOS)
    out_path = os.path.join(output_dir, f"quote_{time.time_ns()}.webp")
    final_img.save(out_path, "WEBP", quality=95, method=6)
    return out_path


# ====================================================================
# NSFW SHIELD (LOCAL AI NUDENET + KEYWORD FILTER + AUTO-STRIKE)
# ====================================================================
_NUDE_DETECTOR_INSTANCE = None
_NSFW_EXPLICIT_CLASSES = {
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "BUTTOCKS_EXPOSED",
}

_NSFW_WORD_RE = re.compile(
    r"\b("
    # Explicit / NSFW
    r"nsfw|porn|porno|xxx|hentai|nude|nudes|naked|boobs|tits|pussy|dick|cock|penis|vagina|"
    r"cum|jizz|blowjob|handjob|milf|bdsm|fetish|ecchi|r18|18\+|onlyfans|sex|sexy\s*nude|"
    r"fuck|fucking|anal|orgasm|erotic|lewd|ahegao|rule34|r34|yiff|futa|chut|lund|randi|chudai|"
    # Abuse, slurs, harassment, violence, gore, self-harm
    r"madarchod|bhenchod|bhosdike|chutiya|harami|kamina|gandu|mc|bc|bitch|whore|slut|bastard|"
    r"suicide|selfharm|self\s*harm|kill\s*yourself|kys|murder|gore|bloody|behead|torture|"
    r"rape|molest|abuse|terrorist|isis|nazi|hitler|cocaine|heroin|meth|drugs"
    r")\b",
    re.IGNORECASE,
)


def _get_nude_detector():
    global _NUDE_DETECTOR_INSTANCE
    if _NudeDetector is None:
        return None
    if _NUDE_DETECTOR_INSTANCE is None:
        logger.info("Loading local NudeNet ONNX model for NSFW Shield...")
        _NUDE_DETECTOR_INSTANCE = _NudeDetector()
        logger.info("NudeNet NSFW Shield ready.")
    return _NUDE_DETECTOR_INSTANCE


def has_nsfw_keywords(text: str | None) -> str | None:
    if not text:
        return None
    m = _NSFW_WORD_RE.search(text)
    return m.group(0) if m else None


def _scan_image_file_sync(image_path: str, threshold: float = NSFW_THRESHOLD) -> tuple[bool, str]:
    """Run local NudeNet ONNX detection on a single image file."""
    detector = _get_nude_detector()
    if detector is None or not os.path.isfile(image_path):
        return False, ""
    scan_path = image_path
    tmp_jpg = None
    try:
        # Convert WebP/RGBA to temporary RGB JPEG for fastest, cleanest NudeNet inference
        if not image_path.lower().endswith((".jpg", ".jpeg")):
            with Image.open(image_path) as im:
                rgb = Image.new("RGB", im.size, (255, 255, 255))
                im_rgba = im.convert("RGBA")
                rgb.paste(im_rgba, mask=im_rgba.split()[3])
                tmp_jpg = image_path + ".nsfw_scan.jpg"
                rgb.save(tmp_jpg, "JPEG", quality=85)
                scan_path = tmp_jpg
        detections = detector.detect(scan_path) or []
        for det in detections:
            cls = det.get("class", "")
            score = float(det.get("score", 0.0))
            if cls in _NSFW_EXPLICIT_CLASSES and score >= threshold:
                return True, f"{cls} ({score:.0%})"
        return False, ""
    except Exception as exc:
        logger.warning("NSFW image scan skipped for %s: %s", image_path, exc)
        return False, ""
    finally:
        if tmp_jpg and os.path.isfile(tmp_jpg):
            try:
                os.unlink(tmp_jpg)
            except OSError:
                pass


async def is_media_nsfw(path: str, temp_dir: str) -> tuple[bool, str]:
    """Scan an image or video/GIF file (extracting up to 3 frames for video) for NSFW content."""
    if _NudeDetector is None or not os.path.isfile(path):
        return False, ""
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTS:
        return await asyncio.to_thread(_scan_image_file_sync, path, NSFW_THRESHOLD)
    if ext in VIDEO_EXTS:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return False, ""
        dur = await probe_duration(path)
        timestamps = [0.2] if dur <= 1.0 else [0.2, dur * 0.5, max(dur - 0.3, 0.3)]
        for idx, ts in enumerate(timestamps):
            frame = os.path.join(temp_dir, f"nsfw_f_{idx}_{time.time_ns()}.jpg")
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{ts:.2f}", "-i", path, "-frames:v", "1", frame,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=20)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                continue
            if os.path.isfile(frame) and os.path.getsize(frame) > 0:
                flagged, reason = await asyncio.to_thread(_scan_image_file_sync, frame, NSFW_THRESHOLD)
                try:
                    os.unlink(frame)
                except OSError:
                    pass
                if flagged:
                    return True, reason
    return False, ""


async def record_nsfw_strike(user: types.User, detail: str) -> tuple[int, bool]:
    """Increment user's NSFW strike count, auto-ban at threshold, and alert Owner."""
    if user.id == OWNER_ID:
        return 0, False
    res = await users_col.find_one_and_update(
        {"user_id": user.id},
        {"$inc": {"nsfw_strikes": 1}},
        upsert=True,
        return_document=True,
    )
    strikes = int((res or {}).get("nsfw_strikes", 1))
    auto_banned = False
    if strikes >= NSFW_AUTO_BAN_STRIKES:
        auto_banned = True
        await users_col.update_one(
            {"user_id": user.id},
            {"$set": {"banned": True, "ban_reason": f"Auto-banned: NSFW content ({strikes} strikes)"}},
        )
    # Alert owner with 1-tap Ban button
    try:
        uname = f"@{user.username}" if user.username else "no username"
        status_note = "🚫 AUTO-BANNED" if auto_banned else f"⚠️ Strike {strikes}/{NSFW_AUTO_BAN_STRIKES}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            make_button(f"🚫 Ban {user.id}", f"quick_ban:{user.id}", STYLE_DANGER)
        ]]) if not auto_banned else None
        await bot.send_message(
            OWNER_ID,
            f"🛡 <b>NSFW Shield Blocked Attempt</b>\n\n"
            f"👤 User: <code>{user.id}</code> ({html.escape(uname)})\n"
            f"🔎 Trigger: <code>{html.escape(detail)}</code>\n"
            f"⚖️ Action: <b>{status_note}</b>",
            parse_mode="HTML",
            reply_markup=kb,
        )
    except Exception:
        pass
    return strikes, auto_banned


# ====================================================================
# AUTO-WATERMARK ENGINE (STATIC + VIDEO STICKERS)
# ====================================================================
WATERMARK_STYLES = {
    "top_left": "3. Compact Top-Left Tag",
    "top_right_pill": "1. Top-Right Glass Pill",
    "bottom_left": "2. Bottom-Left Outline",
    "ghost": "4. Subtle Ghost Diagonal",
}


def build_watermark_overlay(
    text: str,
    style: str = "top_left",
    size: int = STATIC_STICKER_SIZE,
) -> Image.Image:
    """Create a transparent RGBA watermark overlay of size x size."""
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    tag = (text or BRAND_TAG).strip()
    if not tag:
        return overlay

    if style == "top_right_pill":
        font = _load_font(max(14, int(size * 0.041)))
        bbox = d.textbbox((0, 0), tag, font=font)
        tw, th = int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])
        px, py = 14, 7
        bw, bh = tw + px * 2, th + py * 2
        x0, y0 = size - bw - 14, 14
        d.rounded_rectangle(
            [x0, y0, x0 + bw, y0 + bh],
            radius=bh // 2,
            fill=(15, 18, 28, 175),
            outline=(255, 255, 255, 120),
            width=2,
        )
        d.text((x0 + px - bbox[0], y0 + py - bbox[1]), tag, font=font, fill=(255, 255, 255, 240))
    elif style == "bottom_left":
        font = _load_font(max(14, int(size * 0.041)))
        bbox = d.textbbox((0, 0), tag, font=font, stroke_width=3)
        th = int(bbox[3] - bbox[1])
        d.text(
            (16 - bbox[0], size - th - 16 - bbox[1]),
            tag,
            font=font,
            fill=(255, 255, 255, 225),
            stroke_width=3,
            stroke_fill=(0, 0, 0, 200),
        )
    elif style == "ghost":
        font = _load_font(max(18, int(size * 0.055)))
        bbox = d.textbbox((0, 0), tag, font=font, stroke_width=2)
        tw, th = int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])
        d.text(
            ((size - tw) // 2 - bbox[0], (size - th) // 2 - bbox[1]),
            tag,
            font=font,
            fill=(255, 255, 255, 95),
            stroke_width=2,
            stroke_fill=(0, 0, 0, 75),
        )
        overlay = overlay.rotate(24, resample=Image.Resampling.BICUBIC)
    else:  # default: "top_left" (Style 3 - Compact Top-Left Tag)
        font = _load_font(max(13, int(size * 0.036)))
        bbox = d.textbbox((0, 0), tag, font=font, stroke_width=3)
        d.text(
            (16 - bbox[0], 14 - bbox[1]),
            tag,
            font=font,
            fill=(255, 255, 255, 232),
            stroke_width=3,
            stroke_fill=(0, 0, 0, 210),
        )
    return overlay


# ====================================================================
# STATIC IMAGE CONVERSION (HIGH QUALITY FOR STICKERS & CUSTOM EMOJIS)
# ====================================================================
def _progressive_downscale(image: Image.Image, target: int) -> Image.Image:
    """Step-down Lanczos resizing (halving gradually) to preserve micro-detail and prevent muddy edges."""
    img = image
    while max(img.width, img.height) > target * 2:
        new_w = max(target, img.width // 2)
        new_h = max(target, img.height // 2)
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    img.thumbnail((target, target), Image.Resampling.LANCZOS)
    return img


def convert_image(
    input_path: str,
    output_dir: str,
    custom_emoji: bool = False,
    wm_text: str | None = None,
    wm_style: str = "top_left",
) -> str:
    """Convert an image into an ultra-crisp Telegram WebP sticker or 100x100 custom emoji.

    For 100x100 custom emojis:
    - Progressive multi-step Lanczos downscaling avoids detail mushing
    - Color vibrance (+20%), contrast (+12%), and crisp UnsharpMask keep neon/dark art vivid
    - Lossless exact=True WebP eliminates 4:2:0 chroma blur on small text & bright edges
    """
    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    output_path = os.path.join(output_dir, f"converted_{time.time_ns()}.webp")

    try:
        with Image.open(input_path) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")

            if custom_emoji:
                # Preserve alpha channel while boosting RGB vibrance & contrast
                alpha = image.getchannel("A")
                rgb = image.convert("RGB")
                rgb = ImageEnhance.Color(rgb).enhance(1.22)
                rgb = ImageEnhance.Contrast(rgb).enhance(1.12)
                image = rgb.convert("RGBA")
                image.putalpha(alpha)

                # Progressive downscale to 100x100 + crisp detail sharpening
                image = _progressive_downscale(image, target)
                alpha_s = image.getchannel("A")
                rgb_s = image.convert("RGB")
                rgb_s = rgb_s.filter(ImageFilter.UnsharpMask(radius=1.0, percent=135, threshold=2))
                rgb_s = ImageEnhance.Sharpness(rgb_s).enhance(1.20)
                image = rgb_s.convert("RGBA")
                image.putalpha(alpha_s)
            else:
                image = _progressive_downscale(image, target)

            canvas = Image.new("RGBA", (target, target), (0, 0, 0, 0))
            offset = ((target - image.width) // 2, (target - image.height) // 2)
            canvas.alpha_composite(image, offset)
            if wm_text and not custom_emoji:
                canvas = Image.alpha_composite(canvas, build_watermark_overlay(wm_text, wm_style, target))

            out = tempfile.NamedTemporaryFile(suffix=".webp", dir=output_dir, delete=False)
            temp_output = out.name
            out.close()

            try:
                if custom_emoji:
                    # Exact lossless WebP = zero chroma subsampling blur
                    canvas.save(temp_output, "WEBP", lossless=True, exact=True, quality=100, method=6)
                    if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                        canvas.save(temp_output, "WEBP", quality=98, method=6)
                else:
                    canvas.save(temp_output, "WEBP", quality=96, method=6)

                if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                    canvas.save(temp_output, "WEBP", quality=84, method=5)
                if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                    canvas.save(temp_output, "WEBP", quality=70, method=4)
                if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                    raise ValueError("Converted WebP exceeds Telegram's 512 KB static sticker limit.")

                os.replace(temp_output, output_path)
            except Exception:
                if os.path.exists(temp_output):
                    os.unlink(temp_output)
                raise
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Could not read this image: {exc}") from exc

    return output_path


# ====================================================================
# TGS VALIDATION & SCALING
# ====================================================================
def validate_tgs(path: str, custom_emoji: bool = False) -> None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as file:
            data = json.load(file)
    except Exception as exc:
        raise ValueError(f"Invalid TGS animation: {exc}") from exc

    width, height = data.get("w"), data.get("h")
    if not isinstance(width, (int, float)) or not isinstance(height, (int, float)):
        raise ValueError("TGS animation has no valid width/height.")
    expected = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    if width != expected or height != expected:
        raise ValueError(
            f"TGS canvas is {width}x{height}; this pack type requires {expected}x{expected}."
        )
    if os.path.getsize(path) > MAX_TGS_BYTES:
        raise ValueError("TGS file exceeds Telegram's 64 KB animation limit.")


def scale_tgs(path: str, output_dir: str, target: int) -> str:
    """Resize a Lottie/TGS canvas by wrapping it in a scaled pre-composition."""
    with gzip.open(path, "rt", encoding="utf-8") as file:
        data = json.load(file)
    w, h = data.get("w"), data.get("h")
    if not w or not h:
        raise ValueError("TGS has no canvas size.")
    scale = target / max(w, h) * 100
    asset_id = f"scaled_{time.time_ns()}"
    layer = {
        "ddd": 0, "ind": 1, "ty": 0, "refId": asset_id, "sr": 1, "ao": 0, "bm": 0,
        "w": w, "h": h, "ip": data.get("ip", 0), "op": data.get("op", 60), "st": 0,
        "ks": {
            "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
            "p": {"a": 0, "k": [target / 2, target / 2, 0]},
            "a": {"a": 0, "k": [w / 2, h / 2, 0]},
            "s": {"a": 0, "k": [scale, scale, 100]},
        },
    }
    assets = list(data.get("assets", []))
    assets.append({"id": asset_id, "layers": data.get("layers", [])})
    data.update({"w": target, "h": target, "layers": [layer], "assets": assets})
    out = os.path.join(output_dir, f"scaled_{time.time_ns()}.tgs")
    with gzip.open(out, "wt", encoding="utf-8", compresslevel=9) as file:
        json.dump(data, file, separators=(",", ":"))
    if os.path.getsize(out) > MAX_TGS_BYTES:
        raise ValueError("Scaled TGS exceeds 64 KB.")
    return out


# ====================================================================
# VIDEO PROBING & SMART VP9 CONVERSION
# ====================================================================
async def probe_duration(input_path: str) -> float:
    """Return video duration in seconds using ffprobe (0.0 if unavailable)."""
    probe_bin = shutil.which("ffprobe")
    if not probe_bin:
        return 0.0
    try:
        proc = await asyncio.create_subprocess_exec(
            probe_bin,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            input_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        val = stdout.decode(errors="replace").strip()
        return float(val) if val and val != "N/A" else 0.0
    except Exception:
        return 0.0


async def convert_video(
    input_path: str,
    output_dir: str,
    custom_emoji: bool = False,
    start_sec: Optional[float] = None,
    speed_fit: bool = True,
    wm_text: Optional[str] = None,
    wm_style: str = "top_left",
    square_crop: bool = False,
) -> str:
    """Convert any video or GIF into a crisp Telegram VP9 WebM sticker or 100x100 custom emoji.

    Fixes:
    - Uses strict -t 2.95 so Telegram never rejects with STICKER_VIDEO_LONG (which previously
      caused a fallback to 1 static frame).
    - Smoothly speed-fits 3.0s-6.0s clips into 2.95s so the full action plays naturally.
    - For longer clips (>6s), takes a clean 2.95s clip (from start_sec if given, else 0s).
    - Uses high-quality CRF/bitrate ladders tuned separately for 100x100 emojis and 512x512 stickers.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise ValueError("FFmpeg is not installed. Run: sudo apt-get install -y ffmpeg")

    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    output_path = os.path.join(output_dir, f"video_{time.time_ns()}.webm")

    duration = await probe_duration(input_path)
    seek_args: list[str] = []
    pts_filter = ""

    if start_sec is not None and start_sec > 0:
        if duration <= 0 or start_sec < max(duration - 0.3, 0):
            seek_args = ["-ss", f"{start_sec:.2f}"]
    elif speed_fit and 3.0 < duration <= 6.0:
        # Smoothly fit 3-6s clip into 2.90s (max ~2.06x speed, looks natural)
        factor = duration / 2.90
        pts_filter = f"setpts=PTS/{factor:.4f},"

    sharpen_filter = "unsharp=3:3:0.5:3:3:0.0," if custom_emoji else ""

    def build_vf(fps: int) -> str:
        if square_crop:
            return (
                f"{pts_filter}"
                f"scale={target}:{target}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={target}:{target},"
                f"{sharpen_filter}"
                f"setsar=1,fps={fps},format=yuva420p"
            )
        return (
            f"{pts_filter}"
            f"scale={target}:{target}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"{sharpen_filter}"
            f"pad={target}:{target}:(ow-iw)/2:(oh-ih)/2:color=black@0,"
            f"setsar=1,fps={fps},format=yuva420p"
        )

    # Quality tiers: (fps, crf, bitrate, maxrate, deadline, cpu_used)
    if custom_emoji:
        tiers = [
            (30, 20, "520K", "620K", "good", 4),
            (30, 28, "380K", "460K", "realtime", 5),
            (24, 35, "260K", "320K", "realtime", 6),
            (20, 42, "180K", "220K", "realtime", 8),
        ]
    else:
        tiers = [
            (30, 30, "540K", "620K", "realtime", 5),
            (24, 36, "400K", "460K", "realtime", 6),
            (20, 42, "290K", "350K", "realtime", 7),
            (15, 48, "200K", "240K", "realtime", 8),
        ]

    wm_png_path = None
    if wm_text and not custom_emoji:
        wm_png_path = os.path.join(output_dir, f"wm_{time.time_ns()}.png")
        build_watermark_overlay(wm_text, wm_style, target).save(wm_png_path, "PNG")

    async def encode_tier(fps: int, crf: int, bitrate: str, maxrate: str, deadline: str, cpu_used: int):
        if wm_png_path:
            fc = f"[0:v]{build_vf(fps)}[base];[base][1:v]overlay=0:0:eof_action=repeat:format=auto,format=yuva420p[v]"
            cmd = [
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                *seek_args,
                "-i", input_path,
                "-i", wm_png_path,
                "-t", f"{MAX_VIDEO_DURATION:.2f}",
                "-an", "-sn", "-dn",
                "-filter_complex", fc,
                "-map", "[v]",
                "-c:v", "libvpx-vp9",
            ]
        else:
            cmd = [
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                *seek_args,
                "-i", input_path,
                "-t", f"{MAX_VIDEO_DURATION:.2f}",
                "-an", "-sn", "-dn",
                "-vf", build_vf(fps),
                "-c:v", "libvpx-vp9",
            ]
        cmd.extend([
            "-pix_fmt", "yuva420p",
            "-b:v", bitrate,
            "-maxrate", maxrate,
            "-bufsize", maxrate,
            "-crf", str(crf),
            "-deadline", deadline,
            "-cpu-used", str(cpu_used),
            "-row-mt", "1",
            "-threads", "2",
            "-auto-alt-ref", "0",
            "-map_metadata", "-1",
            "-map_chapters", "-1",
            "-metadata:s:v:0", "alpha_mode=1",
            "-f", "webm", output_path,
        ])
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=120)
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise ValueError("Video conversion timed out. Try a shorter clip.")
        if process.returncode != 0:
            raise ValueError("FFmpeg conversion failed: " + stderr.decode(errors="replace")[-600:])

    async with VIDEO_SEMAPHORE:
        last_err = None
        for fps, crf, bitrate, maxrate, deadline, cpu_used in tiers:
            try:
                await encode_tier(fps, crf, bitrate, maxrate, deadline, cpu_used)
                if os.path.isfile(output_path) and 0 < os.path.getsize(output_path) <= MAX_VIDEO_STICKER_BYTES:
                    with open(output_path, "rb") as _vf:
                        hdr = _vf.read(4)
                    if hdr == b"\x1a\x45\xdf\xa3":
                        out_dur = await probe_duration(output_path)
                        if out_dur <= 3.0:
                            return output_path
            except Exception as exc:
                last_err = exc
                logger.warning("Video encode tier (fps=%s crf=%s) failed: %s", fps, crf, exc)

    if last_err:
        raise last_err
    raise ValueError(
        "Converted WebM is still larger than Telegram's 256 KB limit. "
        "Try trimming the video or using a simpler clip."
    )


async def video_to_static(path: str, output_dir: str, custom_emoji: bool) -> str:
    """Last-resort fallback: grab a mid-clip frame of a video as a static sticker."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise ValueError("FFmpeg missing for static fallback.")
    frame = os.path.join(output_dir, f"frame_{time.time_ns()}.png")
    for extra in (["-c:v", "libvpx-vp9"], []):
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            *extra, "-i", path, "-frames:v", "1", frame,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=60)
        if os.path.isfile(frame) and os.path.getsize(frame) > 0:
            break
    if not os.path.isfile(frame):
        raise ValueError("Could not extract a frame.")
    return convert_image(frame, output_dir, custom_emoji=custom_emoji)


# ====================================================================
# ZIP & TEMP CLEANUP HELPERS
# ====================================================================
def safe_extract_zip(zip_path: str, destination: str) -> None:
    with zipfile.ZipFile(zip_path, "r") as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_FILES:
            raise ValueError(f"ZIP contains too many entries. Maximum: {MAX_ZIP_FILES}.")
        total_size = sum(item.file_size for item in entries)
        if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise ValueError("ZIP is too large after extraction.")
        root = os.path.realpath(destination)
        for item in entries:
            target = os.path.realpath(os.path.join(destination, item.filename))
            if not target.startswith(root + os.sep) and target != root:
                raise ValueError("ZIP contains an unsafe file path.")
        archive.extractall(destination)


def find_media_files(directory: str) -> list[str]:
    supported = IMAGE_EXTS | VIDEO_EXTS | {".tgs"}
    result = []
    for root, _, files in os.walk(directory):
        for filename in files:
            if filename.lower() == "stickers.zip":
                continue
            if Path(filename).suffix.lower() in supported:
                result.append(os.path.join(root, filename))
    return sorted(result)


def cleanup_stale_temp_dirs(max_age_seconds: int = 1800) -> tuple[int, int]:
    """Remove stale temp folders created by the bot to protect 10 GB VPS disk."""
    tmp_root = tempfile.gettempdir()
    now = time.time()
    removed = 0
    reclaimed_bytes = 0
    try:
        for entry in os.scandir(tmp_root):
            if not entry.is_dir():
                continue
            if not entry.name.startswith(("elite_creator_", "txt_sticker_")):
                continue
            try:
                age = now - entry.stat().st_mtime
                if age >= max_age_seconds:
                    for root, _, files in os.walk(entry.path):
                        for f in files:
                            try:
                                reclaimed_bytes += os.path.getsize(os.path.join(root, f))
                            except OSError:
                                pass
                    shutil.rmtree(entry.path, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
    except OSError:
        pass
    return removed, reclaimed_bytes

# ====================================================================
# TEXT-TO-STICKER / EMOJI & PHOTO EFFECTS ENGINE
# ====================================================================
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


if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing from .env")
if OWNER_ID <= 0:
    raise RuntimeError("Set your numeric OWNER_ID in .env")

# ====================================================================
# BOT AND DATABASE
# ====================================================================
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
mongo_client = AsyncIOMotorClient(MONGO_URI, serverSelectionTimeoutMS=5000)
db = mongo_client[DB_NAME]
users_col = db["users"]
settings_col = db["settings"]
packs_col = db["packs"]
autopilot_seen_col = db["autopilot_seen"]
autopilot_boards_col = db["autopilot_boards"]

# Runtime bot settings cache (backed by MongoDB)
_BOT_CONFIG_CACHE: dict | None = None


async def get_bot_config() -> dict:
    global _BOT_CONFIG_CACHE
    if _BOT_CONFIG_CACHE is not None:
        return _BOT_CONFIG_CACHE
    doc = await settings_col.find_one({"_id": "bot_config"}) or {}
    cfg = {
        "public_mode": doc.get("public_mode", PUBLIC_MODE),
        "force_join": doc.get("force_join", FORCE_JOIN_ENABLED),
        "force_join_channel": doc.get("force_join_channel", FORCE_JOIN_CHANNEL),
        "force_join_link": doc.get("force_join_link", FORCE_JOIN_LINK),
        "auto_post": doc.get("auto_post", POST_CHANNEL.lower() not in {"off", "false", "0", "none", ""}),
        "collection_enabled": doc.get("collection_enabled", COLLECTION_ENABLED),
        "maintenance": doc.get("maintenance", False),
        "watermark_enabled": doc.get("watermark_enabled", WATERMARK_ENABLED),
        "watermark_text": doc.get("watermark_text", WATERMARK_TEXT),
        "watermark_style": doc.get("watermark_style", WATERMARK_STYLE),
        "nsfw_guard": doc.get("nsfw_guard", NSFW_GUARD_ENABLED),
        "autopilot_enabled": doc.get("autopilot_enabled", True),
        "autopilot_hours": int(doc.get("autopilot_hours", 6)),
        "autopilot_pack_size": int(doc.get("autopilot_pack_size", 40)),
        "pinterest_board_url": doc.get("pinterest_board_url", DEFAULT_PINTEREST_BOARD),
    }
    _BOT_CONFIG_CACHE = cfg
    return cfg


async def update_bot_config(**updates) -> dict:
    global _BOT_CONFIG_CACHE
    cfg = await get_bot_config()
    cfg.update(updates)
    await settings_col.update_one({"_id": "bot_config"}, {"$set": cfg}, upsert=True)
    _BOT_CONFIG_CACHE = cfg
    return cfg


# ====================================================================
# FSM STATES
# ====================================================================
class CloneStates(StatesGroup):
    waiting_for_sticker = State()
    waiting_for_more_media = State()
    waiting_for_pack_type = State()
    waiting_for_title = State()


class AppendStates(StatesGroup):
    waiting_for_append_media = State()
    waiting_for_delete_sticker = State()


class TextStickerStates(StatesGroup):
    waiting_for_text = State()
    waiting_for_style = State()
    waiting_for_target_type = State()
    ready_to_save = State()


class PhotoFXStates(StatesGroup):
    waiting_for_photo = State()
    waiting_for_effect = State()
    waiting_for_target_type = State()


class AdminStates(StatesGroup):
    waiting_for_new_admin = State()
    waiting_for_remove_admin = State()
    waiting_for_grant_access = State()
    waiting_for_revoke_access = State()
    waiting_for_ban_user = State()
    waiting_for_unban_user = State()
    waiting_for_lookup_user = State()
    waiting_for_fsub_channel = State()
    waiting_for_wm_text = State()
    waiting_for_ap_theme = State()
    waiting_for_pin_cookies = State()
    waiting_for_pin_board = State()
    waiting_for_broadcast = State()


class EmojiIDStates(StatesGroup):
    waiting_for_emoji_message = State()


class GifSearchStates(StatesGroup):
    waiting_for_query = State()


class BgRemoveStates(StatesGroup):
    waiting_for_photo = State()
    waiting_for_outline = State()
    waiting_for_target = State()


class EmojiGridStates(StatesGroup):
    waiting_for_media = State()
    waiting_for_grid_size = State()
    waiting_for_title = State()


class QuoteStates(StatesGroup):
    waiting_for_message = State()


# ====================================================================
# GENERAL HELPERS
# ====================================================================
def clean_name(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", value or "")


def progress_bar(current: int, total: int, length: int = 15) -> str:
    percent = min(current / total, 1.0) if total else 0.0
    filled = int(length * percent)
    return f"[{'█' * filled}{'░' * (length - filled)}] {percent:.0%}"


def parse_start_seconds(caption: str | None) -> float | None:
    """Parse an optional start timestamp from caption, e.g. '4', '4.5', 'start=5', '0:06'."""
    if not caption:
        return None
    text = caption.strip()
    m = re.search(r"(?:start\s*=\s*)?(\d+):(\d{1,2}(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        return int(m.group(1)) * 60 + float(m.group(2))
    m = re.search(r"(?:start\s*=\s*|^)(\d+(?:\.\d+)?)\s*s?$", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


async def init_user(user_id: int, username: str | None, full_name: str | None = None):
    now = int(time.time())
    user = await users_col.find_one({"user_id": user_id})
    if not user:
        await users_col.insert_one({
            "user_id": user_id,
            "username": username,
            "full_name": full_name,
            "role": "owner" if user_id == OWNER_ID else "user",
            "banned": False,
            "ban_reason": None,
            "has_access": False,
            "created_at": now,
            "last_seen": now,
        })
        return
    updates = {"username": username, "last_seen": now}
    if full_name:
        updates["full_name"] = full_name
    if user_id == OWNER_ID:
        updates["role"] = "owner"
        updates["banned"] = False
    await users_col.update_one({"user_id": user_id}, {"$set": updates})


async def get_user_doc(user_id: int) -> dict | None:
    return await users_col.find_one({"user_id": user_id})


async def get_role(user_id: int, username: str | None = None) -> str:
    if user_id == OWNER_ID:
        return "owner"
    if username and username.lower() in ADMIN_USERNAMES:
        return "admin"
    user = await users_col.find_one({"user_id": user_id})
    return user.get("role", "user") if user else "user"


async def is_staff(user_id: int, username: str | None = None) -> bool:
    return await get_role(user_id, username) in {"owner", "admin"}


async def is_banned(user_id: int) -> tuple[bool, str]:
    if user_id == OWNER_ID:
        return False, ""
    user = await users_col.find_one({"user_id": user_id}, {"banned": 1, "ban_reason": 1})
    if user and user.get("banned"):
        return True, user.get("ban_reason") or "Violation of bot rules."
    return False, ""


async def can_create(user_id: int, username: str | None = None) -> bool:
    if await is_staff(user_id, username):
        return True
    banned, _ = await is_banned(user_id)
    if banned:
        return False
    cfg = await get_bot_config()
    if cfg.get("maintenance"):
        return False
    if cfg.get("public_mode", True):
        return True
    user = await users_col.find_one({"user_id": user_id}, {"has_access": 1})
    return bool(user and user.get("has_access"))


async def ensure_user(obj: types.Message | types.CallbackQuery):
    u = obj.from_user
    if u:
        await init_user(u.id, u.username, u.full_name)


def media_kind_from_sticker(sticker) -> str:
    if getattr(sticker, "is_video", False):
        return "video"
    if getattr(sticker, "is_animated", False):
        return "animated"
    return "static"


def normalize_channel_id(raw: str):
    value = (raw or "").strip()
    m = re.search(r"t\.me/([A-Za-z0-9_]+)", value)
    if m:
        value = "@" + m.group(1)
    if value.lstrip("-").isdigit():
        return int(value)
    return value if value.startswith("@") else "@" + value


async def check_force_join(user_id: int, username: str | None = None) -> tuple[bool, str, str]:
    """Return (is_joined, channel_display, join_url)."""
    if await is_staff(user_id, username):
        return True, "", ""
    cfg = await get_bot_config()
    if not cfg.get("force_join", True):
        return True, "", ""

    channel = cfg.get("force_join_channel") or FORCE_JOIN_CHANNEL
    link = cfg.get("force_join_link") or FORCE_JOIN_LINK
    chat_id = normalize_channel_id(channel)
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        if member.status in {
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
            ChatMemberStatus.RESTRICTED,
        }:
            return True, channel, link
        return False, channel, link
    except Exception as exc:
        logger.warning("Force join check failed for %s on %s: %s", user_id, channel, exc)
        # Don't lock out users if bot isn't admin of force-join channel yet
        return True, channel, link


async def guard_access(target: types.Message | types.CallbackQuery) -> bool:
    """Enforce ban check, maintenance mode, private mode, and force join.
    Returns True if the user may proceed; otherwise sends an informative prompt and returns False.
    """
    await ensure_user(target)
    u = target.from_user
    if not u:
        return False

    send_fn = target.message.answer if isinstance(target, types.CallbackQuery) else target.answer

    # 1. Ban check
    banned, reason = await is_banned(u.id)
    if banned:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📞 Contact Owner", url=OWNER_CONTACT, style=STYLE_PRIMARY)]
        ])
        text = (
            "🚫 <b>You are banned from using this bot.</b>\n\n"
            f"📝 Reason: <i>{html.escape(reason)}</i>\n\n"
            "If you think this is a mistake, contact the owner below."
        )
        if isinstance(target, types.CallbackQuery):
            await target.answer("You are banned.", show_alert=True)
        await send_fn(text, parse_mode="HTML", reply_markup=kb)
        return False

    # 2. Maintenance check
    cfg = await get_bot_config()
    if cfg.get("maintenance") and not await is_staff(u.id, u.username):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📞 Contact Owner", url=OWNER_CONTACT, style=STYLE_PRIMARY)]
        ])
        if isinstance(target, types.CallbackQuery):
            await target.answer("Bot is under maintenance.", show_alert=True)
        await send_fn(
            "🔧 <b>Maintenance Mode</b>\n\n"
            "The bot is currently being upgraded. Please check back shortly!",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return False

    # 3. Private mode check
    if not await can_create(u.id, u.username):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📞 Request Access", url=OWNER_CONTACT, style=STYLE_PRIMARY)]
        ])
        if isinstance(target, types.CallbackQuery):
            await target.answer("Private bot — access required.", show_alert=True)
        await send_fn(
            "🔒 <b>Private Mode Enabled</b>\n\n"
            "You need access permission from the owner to use this bot.",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return False

    # 4. Force join check
    joined, channel, link = await check_force_join(u.id, u.username)
    if not joined:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button(f"📢 Join {channel}", url=link, style=STYLE_PRIMARY)],
            [make_button("✅ I Joined — Check", "check_fsub", STYLE_SUCCESS)],
        ])
        if isinstance(target, types.CallbackQuery):
            await target.answer(f"Please join {channel} first!", show_alert=True)
        await send_fn(
            "🔒 <b>Channel Membership Required</b>\n\n"
            f"To use this bot, please join <b>{html.escape(channel)}</b> first, "
            "then tap <b>✅ I Joined — Check</b> below.",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return False

    return True


async def resolve_target_user(raw: str) -> tuple[int | None, str | None]:
    """Resolve a numeric user ID or @username from MongoDB."""
    val = (raw or "").strip()
    if not val:
        return None, None
    if val.lstrip("-").isdigit():
        uid = int(val)
        doc = await users_col.find_one({"user_id": uid})
        return uid, (doc.get("username") if doc else None)
    uname = val.lstrip("@")
    doc = await users_col.find_one({"username": {"$regex": f"^{re.escape(uname)}$", "$options": "i"}})
    if doc:
        return doc["user_id"], doc.get("username")
    return None, None


# ====================================================================
# INLINE BUTTON HELPERS (BUTTON COLORS & CUSTOM EMOJI ICONS PRESERVED)
# ====================================================================
def make_button(
    text: str,
    callback_data: str | None = None,
    style: str | None = None,
    emoji_id: str | None = None,
    url: str | None = None,
) -> InlineKeyboardButton:
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if BUTTON_STYLES_ENABLED and style:
        kwargs["style"] = style
    if emoji_id and emoji_id.isdigit():
        kwargs["icon_custom_emoji_id"] = emoji_id
    try:
        return InlineKeyboardButton(**kwargs)
    except (TypeError, ValueError):
        kwargs.pop("style", None)
        kwargs.pop("icon_custom_emoji_id", None)
        return InlineKeyboardButton(**kwargs)


def user_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(" Create / Clone Sticker Pack", "menu_create", STYLE_SUCCESS, EMOJI_STICKER or None)],
        [
            make_button("✂️ AI BG Remove", "menu_bg_remove", STYLE_PRIMARY),
            make_button("🧩 Emoji Grid 3×3", "menu_emoji_grid", STYLE_PRIMARY),
        ],
        [
            make_button("✍️ Text / Anim Sticker", "menu_text_sticker", STYLE_PRIMARY),
            make_button("💬 Quote Sticker", "menu_quote_sticker", STYLE_PRIMARY),
        ],
        [
            make_button("🔎 Search GIFs / Memes", "menu_gif_search", STYLE_PRIMARY),
            make_button("🎨 Photo Effects", "menu_photo_fx", STYLE_PRIMARY),
        ],
        [
            make_button("📦 My Packs", "menu_my_packs", STYLE_SUCCESS),
            make_button(" Get Emoji ID", "menu_emoji_id", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None),
        ],
        [
            make_button("🎁 Invite & Leaderboard", "menu_referrals", STYLE_SUCCESS),
            make_button("📞 Owner", url=OWNER_CONTACT, style=STYLE_PRIMARY),
        ],
    ])


def admin_keyboard(role: str):
    rows = [
        [make_button(" Premium Stats & VPS", "admin_stats", STYLE_PRIMARY, EMOJI_STATS or None)],
        [make_button(" Broadcast Message", "admin_broadcast", STYLE_SUCCESS, EMOJI_BROADCAST or None)],
        [
            make_button("👥 User Mgmt (Ban/Unban)", "admin_users_menu", STYLE_DANGER),
            make_button("👑 Access Control", "admin_access_menu", STYLE_SUCCESS, EMOJI_ADMIN or None),
        ],
    ]
    if role == "owner":
        rows.append([
            make_button("⚙️ Bot Settings & Management", "admin_settings_menu", STYLE_PRIMARY),
        ])
    rows.extend([
        [make_button(" Create Sticker/Emoji Pack", "menu_create", STYLE_SUCCESS, EMOJI_STICKER or None)],
        [
            make_button("🔎 Search GIFs / Memes", "menu_gif_search", STYLE_PRIMARY),
            make_button("📦 My Packs", "menu_my_packs", STYLE_PRIMARY),
        ],
        [
            make_button("✂️ AI BG Remove", "menu_bg_remove", STYLE_PRIMARY),
            make_button("🧩 Emoji Grid 3×3", "menu_emoji_grid", STYLE_PRIMARY),
        ],
        [
            make_button("✍️ Text / Anim Sticker", "menu_text_sticker", STYLE_PRIMARY),
            make_button("💬 Quote Sticker", "menu_quote_sticker", STYLE_PRIMARY),
        ],
        [make_button(" Get Custom Emoji ID", "menu_emoji_id", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None)],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_mgmt_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            make_button("🚫 Ban User", "admin_ban", STYLE_DANGER),
            make_button("✅ Unban User", "admin_unban", STYLE_SUCCESS),
        ],
        [
            make_button("📋 Banned List", "admin_banlist", STYLE_PRIMARY),
            make_button("🔍 Lookup User", "admin_lookup", STYLE_PRIMARY),
        ],
        [make_button("⬅️ Back to Panel", "back_panel", STYLE_PRIMARY)],
    ])


def access_mgmt_keyboard(role: str):
    rows = [
        [
            make_button(" Grant Private Access", "admin_grant_access", STYLE_SUCCESS, EMOJI_ADMIN or None),
            make_button(" Revoke Access", "admin_revoke_access", STYLE_DANGER, EMOJI_REMOVE or None),
        ],
    ]
    if role == "owner":
        rows.append([
            make_button(" Add VIP Admin", "admin_add", STYLE_SUCCESS, EMOJI_ADMIN or None),
            make_button(" Revoke VIP", "admin_remove", STYLE_DANGER, EMOJI_REMOVE or None),
        ])
    rows.append([make_button("📜 List Admins & VIPs", "admin_list_roles", STYLE_PRIMARY)])
    rows.append([make_button("⬅️ Back to Panel", "back_panel", STYLE_PRIMARY)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def settings_keyboard():
    cfg = await get_bot_config()
    pub = "ON 🌐" if cfg["public_mode"] else "OFF 🔒"
    fsub = "ON ✅" if cfg["force_join"] else "OFF ❌"
    post = "ON 📡" if cfg["auto_post"] else "OFF ❌"
    coll = "ON 🗂" if cfg["collection_enabled"] else "OFF ❌"
    maint = "ON 🔧" if cfg["maintenance"] else "OFF ✅"
    wm_on = cfg.get("watermark_enabled", True)
    wm_lbl = f"ON 🏷 ({cfg.get('watermark_style', 'top_left')})" if wm_on else "OFF ❌"
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(f"Public Mode: {pub}", "cfg_toggle_public", STYLE_SUCCESS if cfg["public_mode"] else STYLE_DANGER)],
        [make_button(f"NSFW Shield: {'ON 🛡' if cfg.get('nsfw_guard', True) else 'OFF ❌'}", "cfg_toggle_nsfw", STYLE_SUCCESS if cfg.get('nsfw_guard', True) else STYLE_DANGER)],
        [make_button(f"Auto-Watermark: {wm_lbl}", "cfg_toggle_wm", STYLE_SUCCESS if wm_on else STYLE_DANGER)],
        [
            make_button("🎨 Watermark Style", "cfg_wm_style", STYLE_PRIMARY),
            make_button("✏️ Watermark Text", "cfg_wm_text", STYLE_PRIMARY),
        ],
        [make_button(f"Force Join ({cfg['force_join_channel']}): {fsub}", "cfg_toggle_fsub", STYLE_SUCCESS if cfg["force_join"] else STYLE_DANGER)],
        [make_button("📢 Change Force Join Channel", "cfg_set_fsub", STYLE_PRIMARY)],
        [make_button(f"Channel Auto-Post: {post}", "cfg_toggle_autopost", STYLE_SUCCESS if cfg["auto_post"] else STYLE_DANGER)],
        [make_button(f"Showcase Collection: {coll}", "cfg_toggle_collection", STYLE_SUCCESS if cfg["collection_enabled"] else STYLE_DANGER)],
        [make_button(f"Maintenance Mode: {maint}", "cfg_toggle_maint", STYLE_DANGER if cfg["maintenance"] else STYLE_SUCCESS)],
        [
            make_button(f"🤖 Autopilot Cute Packs: {'ON ✅' if cfg.get('autopilot_enabled', True) else 'OFF ❌'} ({cfg.get('autopilot_hours', 6)}h)", "cfg_autopilot_menu", STYLE_SUCCESS if cfg.get('autopilot_enabled', True) else STYLE_DANGER),
        ],
        [
            make_button("🧹 Clean Temp Disk", "cfg_clean_tmp", STYLE_PRIMARY),
            make_button("📡 Test Channel", "cfg_test_channel", STYLE_PRIMARY),
        ],
        [make_button("⬅️ Back to Panel", "back_panel", STYLE_PRIMARY)],
    ])


def pack_type_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(" Standard Sticker Pack", "type_regular", STYLE_SUCCESS, EMOJI_STICKER or None)],
        [make_button(" Custom Emoji Pack", "type_custom_emoji", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None)],
        [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
    ])


def batch_queue_keyboard(count: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(f"✅ Done & Create Pack ({count} item{'s' if count != 1 else ''})", "batch_done", STYLE_SUCCESS)],
        [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
    ])


def append_keyboard(pack_name: str, pack_url: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button("💎 Open Pack", url=pack_url, style=STYLE_PRIMARY)],
        [make_button("✅ Done Adding", "append_done", STYLE_SUCCESS)],
    ])


def cancel_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)]
    ])


def home_keyboard(role: str):
    return admin_keyboard(role) if role in {"owner", "admin"} else user_keyboard()


# ====================================================================
# DOWNLOAD / SOURCE HELPERS
# ====================================================================
async def download_telegram_file(file_id: str, destination: str) -> str:
    async with DOWNLOAD_SEMAPHORE:
        info = await bot.get_file(file_id)
        if info.file_size and info.file_size > MAX_UPLOAD_BYTES:
            raise ValueError("Telegram source file is larger than 20 MB.")
        await bot.download_file(info.file_path, destination=destination)
        return destination


async def save_message_media(message: types.Message, temp_dir: str) -> tuple[str, str]:
    if message.photo:
        path = os.path.join(temp_dir, f"direct_{time.time_ns()}.jpg")
        await download_telegram_file(message.photo[-1].file_id, path)
        return path, "static"

    if message.video:
        name = message.video.file_name or "upload.mp4"
        ext = Path(name).suffix.lower() or ".mp4"
        if ext not in VIDEO_EXTS:
            ext = ".mp4"
        path = os.path.join(temp_dir, f"direct_{time.time_ns()}{ext}")
        await download_telegram_file(message.video.file_id, path)
        return path, "video"

    if message.animation:
        name = message.animation.file_name or "upload.gif"
        ext = Path(name).suffix.lower() or ".gif"
        if ext not in {".gif", ".mp4", ".webm"}:
            ext = ".gif"
        path = os.path.join(temp_dir, f"direct_{time.time_ns()}{ext}")
        await download_telegram_file(message.animation.file_id, path)
        return path, "video"

    if message.document:
        name = message.document.file_name or "upload.bin"
        ext = Path(name).suffix.lower()
        mime = (message.document.mime_type or "").lower()
        if ext == ".zip" or mime in {"application/zip", "application/x-zip-compressed"}:
            path = os.path.join(temp_dir, f"upload_{time.time_ns()}.zip")
            await download_telegram_file(message.document.file_id, path)
            return path, "zip"
        if ext == ".tgs":
            path = os.path.join(temp_dir, f"direct_{time.time_ns()}.tgs")
            await download_telegram_file(message.document.file_id, path)
            return path, "animated"
        if ext in IMAGE_EXTS or mime.startswith("image/"):
            safe_ext = ext if ext in IMAGE_EXTS else ".png"
            path = os.path.join(temp_dir, f"direct_{time.time_ns()}{safe_ext}")
            await download_telegram_file(message.document.file_id, path)
            return path, "static"
        if ext in VIDEO_EXTS or mime.startswith("video/"):
            safe_ext = ext if ext in VIDEO_EXTS else ".mp4"
            path = os.path.join(temp_dir, f"direct_{time.time_ns()}{safe_ext}")
            await download_telegram_file(message.document.file_id, path)
            return path, "video"

    raise ValueError(
        "Send a sticker, pack link, custom emoji message, ZIP file, image, TGS animation, video, or GIF."
    )


def extract_custom_emoji_ids(message: types.Message) -> list[str]:
    entities = list(message.entities or []) + list(message.caption_entities or [])
    ids = [
        entity.custom_emoji_id
        for entity in entities
        if entity.type == "custom_emoji" and getattr(entity, "custom_emoji_id", None)
    ]
    return list(dict.fromkeys(ids))


# ====================================================================
# BRANDING + PACK NAME HELPERS
# ====================================================================
def strip_brand(text: str) -> str:
    value = (text or "").strip()
    value = re.sub(rf"\s*[:|\-–]\s*{re.escape(BRAND_TAG)}\s*$", "", value, flags=re.IGNORECASE)
    return value.strip(" :|-–")


def brand_title(base: str, part: int = 1) -> str:
    base = strip_brand(base) or "Stickers"
    label = f"{base} ({part})" if part > 1 else base
    room = 64 - len(TITLE_SUFFIX)
    return f"{label[:room].rstrip()}{TITLE_SUFFIX}"


def make_short_name(title: str, bot_username: str) -> str:
    slug = clean_name(title).lower() or "pack"
    if not slug[0].isalpha():
        slug = "p" + slug
    brand = clean_name(BRAND_TAG).lower()
    rand = format(time.time_ns() % (36 ** 5), "x")[-5:]
    suffix = f"_{brand}_{rand}_by_{bot_username}"
    if len(suffix) + 1 > 64:
        suffix = f"_{rand}_by_{bot_username}"
    return f"{slug[:64 - len(suffix)]}{suffix}"


def pack_url_for(name: str, sticker_type: str) -> str:
    kind = "addemoji" if sticker_type == "custom_emoji" else "addstickers"
    return f"https://t.me/{kind}/{name}"


# ====================================================================
# RESILIENT TELEGRAM CALLS
# ====================================================================
FATAL_ERRORS = ("PEER_ID_INVALID", "USER_IS_BOT", "BOT_BLOCKED", "user not found")
PACK_FULL_ERRORS = ("STICKERS_TOO_MUCH", "STICKERSET_FULL")


async def tg_call(factory, attempts: int = 8):
    """Run a Telegram request; flood waits never exhaust network retries."""
    delay = 2
    net_tries = 0
    flood_tries = 0
    while True:
        try:
            return await factory()
        except TelegramRetryAfter as exc:
            flood_tries += 1
            if flood_tries > 15:
                raise
            wait_s = min(max(int(exc.retry_after), 1), 60) + 1
            logger.info("Flood wait %ss (attempt %s)", wait_s, flood_tries)
            await asyncio.sleep(wait_s)
        except (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError) as exc:
            net_tries += 1
            if net_tries >= attempts:
                raise RuntimeError(f"Telegram network/server timeout after {net_tries} tries: {exc}") from exc
            await asyncio.sleep(delay)
            delay = min(delay * 2, 20)


def sticker_emoji(item) -> str:
    emoji = getattr(item, "emoji", None)
    return emoji if emoji else DEFAULT_EMOJI


def sticker_format_enum(kind: str):
    return {
        "static": StickerFormat.STATIC,
        "video": StickerFormat.VIDEO,
        "animated": StickerFormat.ANIMATED,
    }[kind]


# ====================================================================
# PER-ITEM ATTEMPT LADDER (SUPPORTS MIXED BATCHES + START TIMESTAMPS)
# ====================================================================
def build_attempts(item, index: int, source_type: str, sticker_type: str, temp_dir: str, wm_text: str | None = None, wm_style: str = 'top_left'):
    """Build ordered conversion attempts for one queue entry.

    Queue entries may be:
    - Telegram Sticker object (from pack clone or custom emoji)
    - Local file path string (from ZIP or direct upload)
    - Dict {"path": str, "start_sec": float | None, "emoji": str | None}
    - Dict {"sticker": Sticker}
    """
    custom_emoji = sticker_type == "custom_emoji"
    attempts = []

    # Unwrap unified batch dicts
    start_sec = None
    explicit_emoji = None
    if isinstance(item, dict):
        if "sticker" in item:
            item = item["sticker"]
            source_type = "pack"
        else:
            start_sec = item.get("start_sec")
            explicit_emoji = item.get("emoji")
            item = item["path"]
            source_type = "files"

    if source_type in {"pack", "custom_emoji"} and not isinstance(item, str):
        kind = media_kind_from_sticker(item)
        emoji = explicit_emoji or sticker_emoji(item)
        same_type = getattr(item, "type", "regular") == sticker_type

        if same_type and not (wm_text and not custom_emoji):
            async def via_file_id():
                return InputSticker(
                    sticker=item.file_id,
                    format=sticker_format_enum(kind),
                    emoji_list=[emoji],
                )
            attempts.append(("reuse", via_file_id))

        cache = {}

        async def download():
            if "src" not in cache:
                ext = {"static": ".webp", "video": ".webm", "animated": ".tgs"}[kind]
                cache["src"] = await tg_call(lambda: download_telegram_file(
                    item.file_id, os.path.join(temp_dir, f"source_{index}_{time.time_ns()}{ext}")
                ))
            return cache["src"]

        async def converted(emoji_value=emoji):
            src = await download()
            if kind == "static":
                return InputSticker(
                    sticker=FSInputFile(await asyncio.to_thread(convert_image, src, temp_dir, custom_emoji, wm_text, wm_style)),
                    format=StickerFormat.STATIC,
                    emoji_list=[emoji_value],
                )
            if kind == "video":
                return InputSticker(
                    sticker=FSInputFile(await convert_video(src, temp_dir, custom_emoji, wm_text=wm_text, wm_style=wm_style)),
                    format=StickerFormat.VIDEO,
                    emoji_list=[emoji_value],
                )
            target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
            try:
                validate_tgs(src, custom_emoji=custom_emoji)
                path = src
            except ValueError:
                path = await asyncio.to_thread(scale_tgs, src, temp_dir, target)
            return InputSticker(
                sticker=FSInputFile(path),
                format=StickerFormat.ANIMATED,
                emoji_list=[emoji_value],
            )

        attempts.append(("convert", converted))
        if emoji != DEFAULT_EMOJI:
            attempts.append(("convert+emoji", lambda: converted(DEFAULT_EMOJI)))
        if kind == "video":
            async def as_static():
                return InputSticker(
                    sticker=FSInputFile(await video_to_static(await download(), temp_dir, custom_emoji)),
                    format=StickerFormat.STATIC,
                    emoji_list=[DEFAULT_EMOJI],
                )
            attempts.append(("static-fallback", as_static))
        return attempts

    # Local file path
    path = item
    ext = Path(path).suffix.lower()
    use_emoji = explicit_emoji or DEFAULT_EMOJI

    async def from_file():
        if ext in IMAGE_EXTS:
            return InputSticker(
                sticker=FSInputFile(await asyncio.to_thread(convert_image, path, temp_dir, custom_emoji, wm_text, wm_style)),
                format=StickerFormat.STATIC,
                emoji_list=[use_emoji],
            )
        if ext == ".tgs":
            target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
            try:
                validate_tgs(path, custom_emoji=custom_emoji)
                p = path
            except ValueError:
                p = await asyncio.to_thread(scale_tgs, path, temp_dir, target)
            return InputSticker(
                sticker=FSInputFile(p),
                format=StickerFormat.ANIMATED,
                emoji_list=[use_emoji],
            )
        if ext in VIDEO_EXTS:
            out_webm = await convert_video(
                path, temp_dir, custom_emoji=custom_emoji, start_sec=start_sec, wm_text=wm_text, wm_style=wm_style
            )
            return InputSticker(
                sticker=FSInputFile(out_webm),
                format=StickerFormat.VIDEO,
                emoji_list=[use_emoji],
            )
        raise ValueError(f"Unsupported file type {ext}")

    attempts.append(("convert", from_file))
    if ext in VIDEO_EXTS:
        async def as_static():
            return InputSticker(
                sticker=FSInputFile(await video_to_static(path, temp_dir, custom_emoji)),
                format=StickerFormat.STATIC,
                emoji_list=[use_emoji],
            )
        attempts.append(("static-fallback", as_static))
    return attempts


# ====================================================================
# SHOWCASE COLLECTION & CLEAN CHANNEL AUTO-POST
# ====================================================================
async def add_to_collection(sticker, sticker_type: str):
    cfg = await get_bot_config()
    if not cfg.get("collection_enabled", True) or sticker is None:
        return
    try:
        key = f"collection_{sticker_type}"
        max_items = MAX_CUSTOM_EMOJI_PACK_ITEMS if sticker_type == "custom_emoji" else MAX_REGULAR_PACK_ITEMS
        doc = await settings_col.find_one({"_id": key}) or {}
        input_sticker = InputSticker(
            sticker=sticker.file_id,
            format=sticker_format_enum(media_kind_from_sticker(sticker)),
            emoji_list=[sticker_emoji(sticker)],
        )

        if doc.get("name") and doc.get("count", 0) < max_items:
            try:
                await tg_call(lambda: bot.add_sticker_to_set(
                    user_id=OWNER_ID, name=doc["name"], sticker=input_sticker
                ))
                await settings_col.update_one({"_id": key}, {"$inc": {"count": 1}})
                return
            except TelegramBadRequest as exc:
                text = str(exc).upper()
                if not any(c in text for c in PACK_FULL_ERRORS + ("STICKERSET_INVALID",)):
                    logger.warning("Collection add rejected: %s", exc)
                    return

        part = doc.get("part", 0) + 1
        bot_info = await tg_call(bot.get_me)
        title = brand_title(COLLECTION_TITLE, part)
        for _ in range(5):
            name = make_short_name(COLLECTION_TITLE, bot_info.username)
            try:
                kwargs = dict(
                    user_id=OWNER_ID, name=name, title=title,
                    stickers=[input_sticker], sticker_type=sticker_type,
                )
                if sticker_type == "custom_emoji":
                    kwargs["needs_repainting"] = False
                await tg_call(lambda: bot.create_new_sticker_set(**kwargs))
                break
            except TelegramBadRequest as exc:
                if "SHORT_NAME_OCCUPIED" in str(exc).upper():
                    continue
                logger.warning("Collection create rejected: %s", exc)
                return
        else:
            return
        await settings_col.update_one(
            {"_id": key},
            {"$set": {"name": name, "count": 1, "part": part}, "$push": {"all_names": name}},
            upsert=True,
        )
    except Exception:
        logger.exception("Collection update failed")


async def post_to_channel(all_stickers: list, pack_name: str, pack_title: str, sticker_type: str):
    """Clean channel auto-post:
    - Standard Sticker Pack: sends 1 RANDOM sticker with NO button (clean like a pure sticker post).
    - Custom Emoji Pack: sends random custom emojis directly via <tg-emoji> with NO link and NO button.
    """
    cfg = await get_bot_config()
    if not cfg.get("auto_post", True):
        return
    if not POST_CHANNEL or POST_CHANNEL.lower() in {"off", "false", "0", "none"}:
        return
    if not all_stickers:
        return

    chat_id = normalize_channel_id(POST_CHANNEL)
    try:
        if sticker_type == "custom_emoji":
            # Clean native Telegram "VIEW EMOJI" preview card ONLY — no visible link, no extra text, no button
            url = pack_url_for(pack_name, sticker_type)
            try:
                await tg_call(lambda: bot.send_message(
                    chat_id=chat_id,
                    text=f'<a href="{url}">&#8288;</a>',
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(url=url, is_disabled=False),
                ))
            except TelegramBadRequest:
                await tg_call(lambda: bot.send_message(
                    chat_id=chat_id,
                    text=f'<a href="{url}">✨</a>',
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(url=url, is_disabled=False),
                ))
            return

        # Standard sticker pack: send 1 random sticker, NO button!
        chosen_sticker = random.choice(all_stickers)
        await tg_call(lambda: bot.send_sticker(
            chat_id=chat_id,
            sticker=chosen_sticker.file_id,
        ))
    except Exception as exc:
        logger.exception("Channel post failed for %s", POST_CHANNEL)
        try:
            await bot.send_message(
                OWNER_ID,
                f"⚠️ Could not post to channel {POST_CHANNEL}\n\n"
                f"Error: {str(exc)[:500]}\n\n"
                "Check: bot is admin with 'Post messages'. Run /channeltest to verify.",
            )
        except Exception:
            pass


# ====================================================================
# START & FORCE JOIN VERIFY
# ====================================================================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    role = await get_role(message.from_user.id, message.from_user.username)
    await state.clear()
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1 and parts[1].startswith("ref_"):
        try:
            ref_id = int(parts[1].removeprefix("ref_"))
            if ref_id != message.from_user.id:
                u_doc = await users_col.find_one({"user_id": message.from_user.id}, {"referred_by": 1})
                if u_doc and not u_doc.get("referred_by"):
                    await users_col.update_one({"user_id": message.from_user.id}, {"$set": {"referred_by": ref_id}})
                    await users_col.update_one({"user_id": ref_id}, {"$inc": {"referrals": 1}})
        except Exception:
            pass
    if len(parts) > 1 and parts[1].startswith("gif_"):
        gid = parts[1].removeprefix("gif_")
        item = _GIF_CACHE.get(gid)
        if item:
            await message.answer_animation(
                animation=item["gif_url"],
                caption="🎬 Convert this GIF directly into a Sticker or Custom Emoji pack:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [make_button("📦 Make New Sticker Pack", f"gif_pack:regular:{gid}", STYLE_SUCCESS)],
                    [make_button("💎 Make Custom Emoji Pack", f"gif_pack:custom_emoji:{gid}", STYLE_PRIMARY)],
                    [make_button("➕ Add to My Last Pack", f"gif_addlast:{gid}", STYLE_SUCCESS)],
                ]),
            )
            return
    await message.answer(
        "✨ <b>ELITE STICKER &amp; EMOJI CREATOR</b>\n\n"
        "Create your own Sticker or Custom Emoji packs, clone existing packs, "
        "generate styled Text Stickers, or add Photo Effects!\n"
        f"Every pack is branded as: <b>name{html.escape(TITLE_SUFFIX)}</b>\n\n"
        "📦 <b>Supported Sources:</b>\n"
        "• Send multiple photos, videos, GIFs, or TGS to build a custom pack\n"
        "• Send any sticker or <code>t.me/addstickers/...</code> link to clone\n"
        "• Send a ZIP archive or Telegram custom emojis\n"
        "• Create Text Stickers &amp; Photo Effect Stickers\n\n"
        "Choose an option below:",
        parse_mode="HTML",
        reply_markup=home_keyboard(role),
    )


@dp.callback_query(F.data == "check_fsub")
async def cb_check_fsub(callback: types.CallbackQuery, state: FSMContext):
    await ensure_user(callback)
    joined, channel, _ = await check_force_join(callback.from_user.id, callback.from_user.username)
    if not joined:
        await callback.answer(f"❌ You haven't joined {channel} yet!", show_alert=True)
        return
    await callback.answer("✅ Membership verified! Welcome!")
    role = await get_role(callback.from_user.id, callback.from_user.username)
    await state.clear()
    await callback.message.answer(
        "✅ <b>Verified! Welcome to Elite Sticker Creator.</b>\n\nChoose an action below:",
        parse_mode="HTML",
        reply_markup=home_keyboard(role),
    )


# ====================================================================
# CANCEL
# ====================================================================
async def _cleanup_state_temp(state: FSMContext):
    data = await state.get_data()
    for key in ("temp_dir", "txt_temp_dir", "fx_temp_dir"):
        path = data.get(key)
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    await state.clear()


@dp.message(Command("cancel"))
async def cancel_command(message: types.Message, state: FSMContext):
    await _cleanup_state_temp(state)
    role = await get_role(message.from_user.id, message.from_user.username)
    await message.answer("❌ Operation cancelled.", reply_markup=home_keyboard(role))


@dp.callback_query(F.data == "cancel_operation")
async def cancel_callback(callback: types.CallbackQuery, state: FSMContext):
    await _cleanup_state_temp(state)
    await callback.answer("Cancelled.")
    await callback.message.answer("❌ Operation cancelled.")


# ====================================================================
# OWNER / ADMIN PANEL & MANAGEMENT
# ====================================================================
@dp.message(Command("panel", "admin"))
async def cmd_panel(message: types.Message):
    await ensure_user(message)
    role = await get_role(message.from_user.id, message.from_user.username)
    if role not in {"owner", "admin"}:
        await message.answer("🚫 Access denied.")
        return
    await message.answer("💎 <b>ELITE OWNER &amp; ADMIN PANEL</b>", parse_mode="HTML", reply_markup=admin_keyboard(role))


@dp.callback_query(F.data == "back_panel")
async def back_panel(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    role = await get_role(callback.from_user.id, callback.from_user.username)
    title = "💎 <b>ELITE OWNER &amp; ADMIN PANEL</b>" if role in {"owner", "admin"} else "✨ <b>ELITE CREATOR</b>"
    await callback.message.answer(title, parse_mode="HTML", reply_markup=home_keyboard(role))
    await callback.answer()


def _vps_health_summary() -> str:
    try:
        disk = shutil.disk_usage("/")
        disk_used_gb = disk.used / (1024 ** 3)
        disk_total_gb = disk.total / (1024 ** 3)
        disk_pct = (disk.used / disk.total) * 100
        if psutil:
            ram = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=0.1)
            return (
                f"🖥 <b>VPS Health</b>\n"
                f"• CPU: {cpu:.1f}%\n"
                f"• RAM: {ram.used / (1024**3):.2f} / {ram.total / (1024**3):.2f} GB ({ram.percent:.0f}%)\n"
                f"• Disk: {disk_used_gb:.2f} / {disk_total_gb:.2f} GB ({disk_pct:.0f}%)"
            )
        return f"🖥 <b>VPS Disk</b>: {disk_used_gb:.2f} / {disk_total_gb:.2f} GB ({disk_pct:.0f}%)"
    except Exception:
        return ""


@dp.callback_query(F.data.startswith("admin_"))
async def admin_callbacks(callback: types.CallbackQuery, state: FSMContext):
    role = await get_role(callback.from_user.id, callback.from_user.username)
    if role not in {"owner", "admin"}:
        await callback.answer("Access denied.", show_alert=True)
        return

    action = callback.data.removeprefix("admin_")
    if action == "stats":
        now = int(time.time())
        total = await users_col.count_documents({})
        active_24h = await users_col.count_documents({"last_seen": {"$gte": now - 86400}})
        admins = await users_col.count_documents({"role": "admin"})
        banned_cnt = await users_col.count_documents({"banned": True})
        total_packs = await packs_col.count_documents({})
        health = _vps_health_summary()
        await callback.message.answer(
            "💎 <b>PREMIUM STATISTICS</b>\n\n"
            f"👥 Total users: <b>{total}</b>\n"
            f"🟢 Active (24h): <b>{active_24h}</b>\n"
            f"👑 VIP admins: <b>{admins}</b>\n"
            f"🚫 Banned users: <b>{banned_cnt}</b>\n"
            f"📦 Packs created: <b>{total_packs}</b>\n\n"
            f"{health}",
            parse_mode="HTML",
            reply_markup=admin_keyboard(role),
        )
    elif action == "broadcast":
        await state.set_state(AdminStates.waiting_for_broadcast)
        await callback.message.answer(
            "📢 <b>Broadcast Message</b>\n\n"
            "Send any message (text, photo, video, sticker, etc.) to broadcast to all non-banned users.\n"
            "Use /cancel to stop.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "users_menu":
        await callback.message.answer("👥 <b>User Management</b>", parse_mode="HTML", reply_markup=user_mgmt_keyboard())
    elif action == "access_menu":
        await callback.message.answer("👑 <b>Access &amp; Roles Management</b>", parse_mode="HTML", reply_markup=access_mgmt_keyboard(role))
    elif action == "settings_menu" and role == "owner":
        await callback.message.answer("⚙️ <b>Bot Management &amp; Live Settings</b>", parse_mode="HTML", reply_markup=await settings_keyboard())
    elif action == "ban":
        await state.set_state(AdminStates.waiting_for_ban_user)
        await callback.message.answer(
            "🚫 Send the user ID or <code>@username</code> to ban.\n"
            "Optional reason after a space, e.g.:\n<code>123456789 Spamming packs</code>",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "unban":
        await state.set_state(AdminStates.waiting_for_unban_user)
        await callback.message.answer(
            "✅ Send the user ID or <code>@username</code> to unban.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "banlist":
        docs = await users_col.find({"banned": True}).limit(40).to_list(length=40)
        if not docs:
            await callback.message.answer("✅ No banned users.", reply_markup=user_mgmt_keyboard())
        else:
            lines = ["🚫 <b>Banned Users</b>\n"]
            for d in docs:
                uname = f"@{d['username']}" if d.get("username") else "no username"
                reason = d.get("ban_reason") or "—"
                lines.append(f"• <code>{d['user_id']}</code> ({html.escape(uname)}) — {html.escape(reason)}")
            await callback.message.answer("\n".join(lines), parse_mode="HTML", reply_markup=user_mgmt_keyboard())
    elif action == "lookup":
        await state.set_state(AdminStates.waiting_for_lookup_user)
        await callback.message.answer(
            "🔍 Send a user ID or <code>@username</code> to inspect.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "grant_access":
        await state.set_state(AdminStates.waiting_for_grant_access)
        await callback.message.answer(
            "🎟 Send the user ID or <code>@username</code> to grant private-mode access.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "revoke_access":
        await state.set_state(AdminStates.waiting_for_revoke_access)
        await callback.message.answer(
            "🚫 Send the user ID or <code>@username</code> to revoke private-mode access.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
    elif action == "add" and role == "owner":
        await state.set_state(AdminStates.waiting_for_new_admin)
        await callback.message.answer("👑 Send the numeric Telegram user ID to promote to VIP Admin.", reply_markup=cancel_keyboard())
    elif action == "remove" and role == "owner":
        await state.set_state(AdminStates.waiting_for_remove_admin)
        await callback.message.answer("❌ Send the numeric Telegram user ID to demote from VIP Admin.", reply_markup=cancel_keyboard())
    elif action == "list_roles":
        admins = await users_col.find({"role": "admin"}).to_list(length=50)
        access_users = await users_col.find({"has_access": True}).to_list(length=50)
        lines = [f"👑 <b>Owner:</b> <code>{OWNER_ID}</code>", "", "🛡 <b>VIP Admins:</b>"]
        if admins:
            for a in admins:
                uname = f"@{a['username']}" if a.get("username") else ""
                lines.append(f"• <code>{a['user_id']}</code> {html.escape(uname)}")
        else:
            lines.append("• None")
        lines.append("\n🎟 <b>Private Access Users:</b>")
        if access_users:
            for u in access_users:
                uname = f"@{u['username']}" if u.get("username") else ""
                lines.append(f"• <code>{u['user_id']}</code> {html.escape(uname)}")
        else:
            lines.append("• None")
        await callback.message.answer("\n".join(lines), parse_mode="HTML", reply_markup=access_mgmt_keyboard(role))
    await callback.answer()


@dp.callback_query(F.data.startswith("quick_ban:"))
async def cb_quick_ban(callback: types.CallbackQuery):
    if not await is_staff(callback.from_user.id, callback.from_user.username):
        await callback.answer("Access denied.", show_alert=True)
        return
    uid = int(callback.data.split(":", 1)[1])
    if uid == OWNER_ID:
        await callback.answer("Cannot ban owner.", show_alert=True)
        return
    await users_col.update_one(
        {"user_id": uid},
        {"$set": {"banned": True, "ban_reason": "NSFW violation (Owner quick-ban)"}},
        upsert=True,
    )
    await callback.answer(f"🚫 Banned {uid}!", show_alert=True)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@dp.callback_query(F.data.startswith("cfg_"))
async def settings_callbacks(callback: types.CallbackQuery, state: FSMContext):
    role = await get_role(callback.from_user.id, callback.from_user.username)
    if role != "owner":
        await callback.answer("Owner access required.", show_alert=True)
        return
    cfg = await get_bot_config()
    action = callback.data.removeprefix("cfg_")

    if action == "toggle_public":
        await update_bot_config(public_mode=not cfg["public_mode"])
    elif action == "toggle_fsub":
        await update_bot_config(force_join=not cfg["force_join"])
    elif action == "toggle_autopost":
        await update_bot_config(auto_post=not cfg["auto_post"])
    elif action == "toggle_collection":
        await update_bot_config(collection_enabled=not cfg["collection_enabled"])
    elif action == "toggle_maint":
        await update_bot_config(maintenance=not cfg["maintenance"])
    elif action == "toggle_nsfw":
        await update_bot_config(nsfw_guard=not cfg.get("nsfw_guard", True))
    elif action == "toggle_wm":
        await update_bot_config(watermark_enabled=not cfg.get("watermark_enabled", True))
    elif action == "wm_style":
        styles = list(WATERMARK_STYLES.keys())
        cur = cfg.get("watermark_style", "top_left")
        nxt = styles[(styles.index(cur) + 1) % len(styles)] if cur in styles else "top_left"
        await update_bot_config(watermark_style=nxt)
    elif action == "wm_text":
        await state.set_state(AdminStates.waiting_for_wm_text)
        await callback.message.answer(
            f"✏️ Current watermark text: <code>{html.escape(cfg.get('watermark_text', BRAND_TAG))}</code>\n\n"
            "Send the new watermark text (max 24 chars):",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
        await callback.answer()
        return
    elif action == "set_fsub":
        await state.set_state(AdminStates.waiting_for_fsub_channel)
        await callback.message.answer(
            "📢 Send the new Force Join channel username (e.g. <code>@stickerclubs</code>) "
            "or <code>-100... https://t.me/+invite</code>.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
        await callback.answer()
        return
    elif action == "clean_tmp":
        removed, reclaimed = cleanup_stale_temp_dirs(max_age_seconds=0)
        mb = reclaimed / (1024 * 1024)
        await callback.answer(f"🧹 Cleaned {removed} temp folders ({mb:.2f} MB freed).", show_alert=True)
        return
    elif action == "autopilot_menu":
        await callback.answer()
        await _send_autopilot_menu(callback.message)
        return
    elif action == "test_channel":
        await callback.answer("Running channel check...")
        await _run_channel_test(callback.message)
        return

    try:
        await callback.message.edit_reply_markup(reply_markup=await settings_keyboard())
    except TelegramBadRequest:
        pass
    await callback.answer("✅ Setting updated!")


# ---- Admin FSM Handlers --------------------------------------------
@dp.message(AdminStates.waiting_for_ban_user, F.text)
async def handle_ban_user(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    parts = message.text.strip().split(maxsplit=1)
    target_id, uname = await resolve_target_user(parts[0])
    reason = parts[1].strip() if len(parts) > 1 else "Banned by administrator."
    await state.clear()
    if not target_id:
        await message.answer("❌ User not found. Use numeric Telegram ID or a known @username.")
        return
    if target_id == OWNER_ID:
        await message.answer("❌ The owner cannot be banned.")
        return
    await users_col.update_one(
        {"user_id": target_id},
        {
            "$set": {"banned": True, "ban_reason": reason},
            "$setOnInsert": {"username": uname, "role": "user", "created_at": int(time.time())},
        },
        upsert=True,
    )
    await message.answer(f"🚫 Banned user <code>{target_id}</code>.\nReason: {html.escape(reason)}", parse_mode="HTML")


@dp.message(AdminStates.waiting_for_unban_user, F.text)
async def handle_unban_user(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    target_id, _ = await resolve_target_user(message.text.strip().split()[0])
    await state.clear()
    if not target_id:
        await message.answer("❌ User not found.")
        return
    await users_col.update_one({"user_id": target_id}, {"$set": {"banned": False, "ban_reason": None}})
    await message.answer(f"✅ User <code>{target_id}</code> has been unbanned.", parse_mode="HTML")


@dp.message(AdminStates.waiting_for_lookup_user, F.text)
async def handle_lookup_user(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    target_id, _ = await resolve_target_user(message.text.strip().split()[0])
    await state.clear()
    if not target_id:
        await message.answer("❌ User not found in database.")
        return
    doc = await users_col.find_one({"user_id": target_id})
    if not doc:
        await message.answer("❌ User record not found.")
        return
    pack_count = await packs_col.count_documents({"user_id": target_id})
    uname = f"@{doc['username']}" if doc.get("username") else "None"
    await message.answer(
        "🔍 <b>User Info</b>\n\n"
        f"• ID: <code>{target_id}</code>\n"
        f"• Username: {html.escape(uname)}\n"
        f"• Role: <b>{doc.get('role', 'user')}</b>\n"
        f"• Private Access: {'✅ Yes' if doc.get('has_access') else '❌ No'}\n"
        f"• Banned: {'🚫 Yes' if doc.get('banned') else '✅ No'}\n"
        f"• Packs Created: <b>{pack_count}</b>",
        parse_mode="HTML",
    )


@dp.message(AdminStates.waiting_for_grant_access, F.text)
async def handle_grant_access(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    target_id, uname = await resolve_target_user(message.text.strip().split()[0])
    await state.clear()
    if not target_id:
        await message.answer("❌ Enter a valid user ID or known @username.")
        return
    await users_col.update_one(
        {"user_id": target_id},
        {"$set": {"has_access": True}, "$setOnInsert": {"username": uname, "role": "user", "created_at": int(time.time())}},
        upsert=True,
    )
    await message.answer(f"🎟 Granted private access to <code>{target_id}</code>.", parse_mode="HTML")


@dp.message(AdminStates.waiting_for_revoke_access, F.text)
async def handle_revoke_access(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    target_id, _ = await resolve_target_user(message.text.strip().split()[0])
    await state.clear()
    if not target_id:
        await message.answer("❌ User not found.")
        return
    await users_col.update_one({"user_id": target_id}, {"$set": {"has_access": False}})
    await message.answer(f"🚫 Revoked private access from <code>{target_id}</code>.", parse_mode="HTML")


@dp.message(AdminStates.waiting_for_new_admin, F.text)
async def add_admin(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    try:
        target_id = int(message.text.strip())
        if target_id <= 0:
            raise ValueError
        await users_col.update_one(
            {"user_id": target_id},
            {"$set": {"role": "admin"}, "$setOnInsert": {"username": None, "created_at": int(time.time())}},
            upsert=True,
        )
        await message.answer(f"👑 User <code>{target_id}</code> is now a VIP admin.", parse_mode="HTML")
    except ValueError:
        await message.answer("❌ Enter a valid numeric Telegram user ID.")
    await state.clear()


@dp.message(AdminStates.waiting_for_remove_admin, F.text)
async def remove_admin(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    try:
        target_id = int(message.text.strip())
        if target_id == OWNER_ID:
            await message.answer("❌ The owner cannot be demoted.")
        else:
            await users_col.update_one({"user_id": target_id}, {"$set": {"role": "user"}})
            await message.answer(f"❌ User <code>{target_id}</code> has been demoted.", parse_mode="HTML")
    except ValueError:
        await message.answer("❌ Invalid user ID.")
    await state.clear()


@dp.message(AdminStates.waiting_for_fsub_channel, F.text)
async def handle_set_fsub(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    parts = message.text.strip().split(maxsplit=1)
    chan = parts[0]
    if len(parts) > 1:
        link = parts[1]
    elif chan.startswith("@"):
        link = f"https://t.me/{chan.lstrip('@')}"
    elif "t.me/" in chan:
        link = chan if chan.startswith("http") else f"https://{chan}"
        m = re.search(r"t\.me/([A-Za-z0-9_]+)", chan)
        chan = "@" + m.group(1) if m else chan
    else:
        link = FORCE_JOIN_LINK
    await update_bot_config(force_join_channel=chan, force_join_link=link)
    await state.clear()
    await message.answer(
        f"✅ Force Join channel updated to <b>{html.escape(chan)}</b>\nLink: {html.escape(link)}",
        parse_mode="HTML",
        reply_markup=await settings_keyboard(),
    )


@dp.message(AdminStates.waiting_for_wm_text, F.text)
async def handle_set_wm_text(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    txt = message.text.strip()[:24]
    if not txt:
        await message.answer("❌ Send a non-empty watermark text.")
        return
    await update_bot_config(watermark_text=txt)
    await state.clear()
    await message.answer(
        f"✅ Watermark text updated to <code>{html.escape(txt)}</code>",
        parse_mode="HTML",
        reply_markup=await settings_keyboard(),
    )


@dp.message(AdminStates.waiting_for_broadcast)
async def broadcast_message(message: types.Message, state: FSMContext):
    if not await is_staff(message.from_user.id, message.from_user.username):
        await state.clear()
        return
    await state.clear()
    users = await users_col.find({"banned": {"$ne": True}}, {"user_id": 1}).to_list(length=None)
    total = len(users)
    status = await message.answer(f"📢 Broadcasting to {total} users...")
    success = failed = 0
    last_edit = time.time()

    for idx, user in enumerate(users, 1):
        uid = user.get("user_id")
        if not uid:
            continue
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            success += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
                success += 1
            except Exception:
                failed += 1
        except (TelegramForbiddenError, TelegramAPIError):
            failed += 1

        if time.time() - last_edit >= 3:
            last_edit = time.time()
            try:
                await status.edit_text(
                    f"📢 Broadcasting...\n{progress_bar(idx, total)}\n✅ Sent: {success} | ❌ Failed: {failed}"
                )
            except TelegramBadRequest:
                pass
        await asyncio.sleep(0.05)

    await status.edit_text(f"📢 <b>BROADCAST COMPLETE</b>\n\n✅ Sent: {success}\n❌ Failed: {failed}", parse_mode="HTML")


# ====================================================================
# CUSTOM EMOJI ID BUTTON + COMMAND
# ====================================================================
@dp.callback_query(F.data == "menu_emoji_id")
async def menu_emoji_id(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await state.set_state(EmojiIDStates.waiting_for_emoji_message)
    await callback.message.answer(
        "💎 <b>Get Telegram Custom Emoji ID</b>\n\n"
        "Send a message containing the actual Telegram Premium custom emoji(s).\n"
        "Regular Unicode emoji like 😊 or 🔥 do not have custom emoji IDs.\n\n"
        "You can also reply to any message with /emojiid.",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(EmojiIDStates.waiting_for_emoji_message)
async def receive_emoji_for_id(message: types.Message, state: FSMContext):
    ids = extract_custom_emoji_ids(message)
    await state.clear()
    role = await get_role(message.from_user.id, message.from_user.username)
    if not ids:
        await message.answer(
            "❌ No Telegram custom emoji ID found.\nSend an actual Telegram Premium custom emoji.",
            reply_markup=home_keyboard(role),
        )
        return
    result = "\n".join(f"{i}. <code>{eid}</code>" for i, eid in enumerate(ids, 1))
    await message.answer(f"💎 <b>Custom Emoji ID(s)</b>\n\n{result}", parse_mode="HTML", reply_markup=home_keyboard(role))


@dp.message(Command("emojiid"))
async def cmd_emojiid(message: types.Message):
    if not await guard_access(message):
        return
    target = message.reply_to_message
    if target is None:
        await message.answer("Reply to a message containing Telegram custom emoji(s) with /emojiid.")
        return
    ids = extract_custom_emoji_ids(target)
    if not ids:
        await message.answer("❌ The replied-to message contains no custom emoji entities.")
        return
    result = "\n".join(f"{i}. <code>{eid}</code>" for i, eid in enumerate(ids, 1))
    await message.answer(f"💎 <b>Custom Emoji ID(s)</b>\n\n{result}", parse_mode="HTML")


# ====================================================================
# CREATE / CLONE PACK FLOW (WITH MULTI-ITEM BATCH QUEUE!)
# ====================================================================
@dp.callback_query(F.data == "menu_create")
async def menu_create(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(CloneStates.waiting_for_sticker)
    await callback.message.answer(
        "📦 <b>Create or Clone a Pack</b>\n\n"
        "Send any of these:\n"
        "• <b>1 or more</b> photos, videos, GIFs, or TGS files (you can send multiple!)\n"
        "• A sticker from an existing pack (clones the WHOLE pack)\n"
        "• A pack link: <code>t.me/addstickers/NAME</code> or <code>t.me/addemoji/NAME</code>\n"
        "• A message containing custom emoji(s)\n"
        "• A ZIP file with sticker media\n\n"
        "💡 <i>Video tip: for videos longer than 3s, put a start second in the caption (e.g. <code>4</code> to start at 0:04).</i>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(CloneStates.waiting_for_sticker)
async def process_first_source(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return

    status = await message.answer("🔍 Inspecting source...")
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    try:
        # 1. Full pack clone (sticker or t.me link)
        set_name = None
        if message.sticker:
            set_name = message.sticker.set_name
            if not set_name:
                raise ValueError("This sticker does not belong to a sticker set.")
        elif message.text or message.caption:
            txt_in = message.text or message.caption or ""
            link = re.search(r"t\.me/(?:addstickers|addemoji)/([A-Za-z0-9_]+)", txt_in)
            if link:
                set_name = link.group(1)
            else:
                pin_m = re.search(r"https?://(?:[a-z0-9-]+\.)?(?:pinterest\.[a-z.]+|pin\.it)/\S+", txt_in, re.IGNORECASE)
                if pin_m:
                    pin_url = pin_m.group(0).strip()
                    await status.edit_text("📌 Scraping Pinterest board / pin (images & videos)...")
                    pin_items = await asyncio.to_thread(_pinterest_dl_scrape_url_sync, pin_url, 50)
                    if not pin_items:
                        raise ValueError(
                            "Could not fetch items from that Pinterest link. "
                            "Upload Pinterest cookies in Owner Panel → Autopilot → 🍪 Pinterest Cookies and try again."
                        )
                    downloaded = []
                    dl_sem = asyncio.Semaphore(6)

                    async def _dl_pin(i: int, pitem: dict):
                        ext = ".mp4" if pitem["kind"] == "video" else ".jpg"
                        dest = os.path.join(temp_dir, f"pin_{i}_{time.time_ns()}{ext}")
                        async with dl_sem:
                            try:
                                await _download_url_to_file(pitem["url"], dest)
                                if os.path.getsize(dest) > 2048:
                                    downloaded.append({"path": dest})
                            except Exception:
                                pass

                    await asyncio.gather(*(_dl_pin(i, it) for i, it in enumerate(pin_items)))
                    if not downloaded:
                        raise ValueError("Pinterest items could not be downloaded.")
                    await state.update_data(
                        original_stickers=downloaded,
                        source_type="files",
                        sticker_format="mixed",
                        temp_dir=temp_dir,
                    )
                    await status.edit_text(
                        f"📌 <b>PINTEREST READY</b>\n\n📊 Items downloaded: <b>{len(downloaded)}</b>\n\nChoose destination pack type:",
                        parse_mode="HTML",
                        reply_markup=pack_type_keyboard(),
                    )
                    await state.set_state(CloneStates.waiting_for_pack_type)
                    return

        if set_name:
            try:
                sticker_set = await tg_call(lambda: bot.get_sticker_set(name=set_name))
            except TelegramBadRequest as exc:
                raise ValueError(f"Pack not found: {set_name}") from exc
            stickers = sticker_set.stickers
            if not stickers:
                raise ValueError("The sticker set is empty.")
            cfg = await get_bot_config()
            if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
                bad_kw = has_nsfw_keywords(f"{sticker_set.title} {set_name}")
                if bad_kw:
                    strikes, banned_now = await record_nsfw_strike(message.from_user, f"pack name/title: {bad_kw}")
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    await status.edit_text(
                        "🚫 <b>Blocked: NSFW pack detected.</b>\n"
                        + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                        parse_mode="HTML",
                    )
                    return
                # Visual scan of up to 4 sampled stickers from the pack
                sample_idxs = sorted(set([0, len(stickers) // 3, (2 * len(stickers)) // 3, len(stickers) - 1]))
                for si in sample_idxs:
                    st = stickers[si]
                    kind_s = media_kind_from_sticker(st)
                    if kind_s == "animated":
                        continue
                    ext_s = ".webm" if kind_s == "video" else ".webp"
                    probe_p = os.path.join(temp_dir, f"probe_{si}{ext_s}")
                    try:
                        await download_telegram_file(st.file_id, probe_p)
                        flagged, reason = await is_media_nsfw(probe_p, temp_dir)
                        if flagged:
                            strikes, banned_now = await record_nsfw_strike(message.from_user, f"pack visual: {reason}")
                            shutil.rmtree(temp_dir, ignore_errors=True)
                            await status.edit_text(
                                "🚫 <b>Blocked: NSFW visual content detected in this pack.</b>\n"
                                + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                                parse_mode="HTML",
                            )
                            return
                    except Exception:
                        pass
            await state.update_data(
                original_stickers=stickers,
                source_type="pack",
                sticker_format="mixed",
                temp_dir=temp_dir,
                source_set_type=getattr(sticker_set, "sticker_type", None),
                source_set_title=sticker_set.title,
                needs_repainting=any(getattr(s, "needs_repainting", False) for s in stickers),
            )
            nice = "Custom Emoji" if getattr(sticker_set, "sticker_type", None) == "custom_emoji" else "Standard Sticker"
            await status.edit_text(
                "📦 <b>SOURCE READY</b>\n\n"
                f"📁 Source: {html.escape(sticker_set.title)} ({nice})\n"
                f"📊 Items: <b>{len(stickers)}</b>\n\n"
                "Choose the destination pack type:",
                parse_mode="HTML",
                reply_markup=pack_type_keyboard(),
            )
            await state.set_state(CloneStates.waiting_for_pack_type)
            return

        # 2. ZIP archive
        if message.document and (
            (message.document.file_name or "").lower().endswith(".zip")
            or (message.document.mime_type or "").lower() in {"application/zip", "application/x-zip-compressed"}
        ):
            zip_path = os.path.join(temp_dir, "stickers.zip")
            await download_telegram_file(message.document.file_id, zip_path)
            safe_extract_zip(zip_path, temp_dir)
            paths = find_media_files(temp_dir)
            if not paths:
                raise ValueError("ZIP contains no supported sticker files.")
            await state.update_data(
                original_stickers=[{"path": p} for p in paths],
                source_type="files",
                sticker_format="mixed",
                temp_dir=temp_dir,
            )
            await status.edit_text(
                f"📦 <b>ZIP READY</b>\n\n📊 Items found: <b>{len(paths)}</b>\n\nChoose the destination pack type:",
                parse_mode="HTML",
                reply_markup=pack_type_keyboard(),
            )
            await state.set_state(CloneStates.waiting_for_pack_type)
            return

        # 3. Custom emoji message -> queue into batch collector
        custom_ids = extract_custom_emoji_ids(message)
        if custom_ids:
            stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=custom_ids)
            if not stickers:
                raise ValueError("Telegram returned no custom emoji stickers.")
            queue = [{"sticker": s} for s in stickers]
            await state.update_data(
                original_stickers=queue,
                source_type="batch",
                sticker_format="mixed",
                temp_dir=temp_dir,
            )
            await state.set_state(CloneStates.waiting_for_more_media)
            await status.edit_text(
                f"✅ Added <b>{len(queue)}</b> custom emoji(s) to your new pack queue!\n\n"
                "Send more photos, videos, GIFs, custom emojis, or TGS — or tap <b>Done &amp; Create Pack</b>.",
                parse_mode="HTML",
                reply_markup=batch_queue_keyboard(len(queue)),
            )
            return

        # 4. Direct photo / video / GIF / TGS -> queue into multi-item batch collector!
        path, media_kind = await save_message_media(message, temp_dir)
        cfg = await get_bot_config()
        if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
            flagged, reason = await is_media_nsfw(path, temp_dir)
            if flagged:
                strikes, banned_now = await record_nsfw_strike(message.from_user, f"upload: {reason}")
                shutil.rmtree(temp_dir, ignore_errors=True)
                await status.edit_text(
                    "🚫 <b>Blocked: NSFW content is not allowed.</b>\n"
                    + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                    parse_mode="HTML",
                )
                return
        start_sec = parse_start_seconds(message.caption) if media_kind == "video" else None
        queue = [{"path": path, "start_sec": start_sec}]
        await state.update_data(
            original_stickers=queue,
            source_type="batch",
            sticker_format="mixed",
            temp_dir=temp_dir,
        )
        await state.set_state(CloneStates.waiting_for_more_media)
        trim_note = f" (clip from {start_sec:.1f}s)" if start_sec else ""
        await status.edit_text(
            f"✅ <b>Item #1 added ({media_kind.title()}{trim_note})</b>\n\n"
            "Send more photos, videos, GIFs, stickers, or TGS to add to the same pack —\n"
            "or tap <b>✅ Done &amp; Create Pack</b> below!",
            parse_mode="HTML",
            reply_markup=batch_queue_keyboard(1),
        )
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        logger.exception("Source preparation failed")
        await status.edit_text(f"❌ Source error:\n{str(exc)[:1000]}")


@dp.message(CloneStates.waiting_for_more_media)
async def process_additional_batch_media(message: types.Message, state: FSMContext):
    """Collect additional photos, videos, GIFs, stickers, or custom emojis into the same new pack."""
    if not await guard_access(message):
        return
    data = await state.get_data()
    temp_dir = data.get("temp_dir") or tempfile.mkdtemp(prefix="elite_creator_")
    os.makedirs(temp_dir, exist_ok=True)
    queue = list(data.get("original_stickers", []))

    try:
        if message.sticker:
            queue.append({"sticker": message.sticker})
            added_label = "Sticker"
        else:
            custom_ids = extract_custom_emoji_ids(message)
            if custom_ids:
                stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=custom_ids)
                for s in stickers:
                    queue.append({"sticker": s})
                added_label = f"{len(stickers)} Custom Emoji(s)"
            else:
                path, media_kind = await save_message_media(message, temp_dir)
                if media_kind == "zip":
                    safe_extract_zip(path, temp_dir)
                    paths = find_media_files(temp_dir)
                    for p in paths:
                        queue.append({"path": p})
                    added_label = f"{len(paths)} ZIP item(s)"
                else:
                    cfg = await get_bot_config()
                    if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
                        flagged, reason = await is_media_nsfw(path, temp_dir)
                        if flagged:
                            strikes, banned_now = await record_nsfw_strike(message.from_user, f"batch upload: {reason}")
                            await message.answer(
                                "🚫 <b>Blocked: NSFW item rejected.</b>\n"
                                + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                                parse_mode="HTML",
                            )
                            return
                    start_sec = parse_start_seconds(message.caption) if media_kind == "video" else None
                    queue.append({"path": path, "start_sec": start_sec})
                    added_label = media_kind.title()

        await state.update_data(original_stickers=queue, temp_dir=temp_dir)
        await message.answer(
            f"✅ Added <b>{added_label}</b>! Total queued: <b>{len(queue)}</b>\n"
            "Send more media or tap <b>✅ Done &amp; Create Pack</b>.",
            parse_mode="HTML",
            reply_markup=batch_queue_keyboard(len(queue)),
        )
    except Exception as exc:
        await message.answer(f"❌ Could not add item: {str(exc)[:400]}", reply_markup=batch_queue_keyboard(len(queue)))


@dp.callback_query(CloneStates.waiting_for_more_media, F.data == "batch_done")
async def batch_done_callback(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    count = len(data.get("original_stickers", []))
    if count == 0:
        await callback.answer("No items queued yet!", show_alert=True)
        return
    await state.set_state(CloneStates.waiting_for_pack_type)
    await callback.message.answer(
        f"📦 <b>QUEUE READY ({count} item{'s' if count != 1 else ''})</b>\n\n"
        "Choose the destination pack type:",
        parse_mode="HTML",
        reply_markup=pack_type_keyboard(),
    )
    await callback.answer()


@dp.callback_query(CloneStates.waiting_for_pack_type, F.data.startswith("type_"))
async def select_pack_type(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    sticker_type = "custom_emoji" if callback.data == "type_custom_emoji" else "regular"
    await state.update_data(sticker_type=sticker_type)
    await state.set_state(CloneStates.waiting_for_title)
    await callback.message.answer(
        "📝 Send a name for your pack, e.g. <b>happy</b>\n\n"
        f"It will be saved as: <b>happy{html.escape(TITLE_SUFFIX)}</b>\n"
        "The pack link is created automatically.",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(CloneStates.waiting_for_title, F.text)
async def process_title(message: types.Message, state: FSMContext):
    raw = strip_brand(message.text)
    cfg = await get_bot_config()
    if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
        bad_kw = has_nsfw_keywords(raw)
        if bad_kw:
            strikes, banned_now = await record_nsfw_strike(message.from_user, f"pack title: {bad_kw}")
            await _cleanup_state_temp(state)
            await message.answer(
                "🚫 <b>NSFW content is strictly prohibited.</b>\n"
                + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                parse_mode="HTML",
            )
            return
    if not raw:
        await message.answer("❌ Send a name for your pack, e.g. happy")
        return
    if len(raw) > MAX_USER_TITLE:
        await message.answer(
            f"❌ Keep the name under {MAX_USER_TITLE} characters "
            f"(\"{TITLE_SUFFIX.strip()}\" is added automatically)."
        )
        return
    await state.update_data(new_title=raw)
    await run_clone(message, state)


# ====================================================================
# CLONE / CREATE ENGINE (HIGH-SPEED PARALLEL + 50-ITEM BATCH CREATE)
# ====================================================================
async def _prepare_input_sticker(
    item,
    index: int,
    source_type: str,
    sticker_type: str,
    temp_dir: str,
    user_id: int,
    wm_text: str | None = None,
    wm_style: str = "top_left",
):
    """Prepare one item (parallel download/convert/upload) returning (index, InputSticker | None, reused, error)."""
    last_reason = "unknown"
    for label, build in build_attempts(item, index, source_type, sticker_type, temp_dir, wm_text=wm_text, wm_style=wm_style):
        try:
            inp = await build()
            if isinstance(inp.sticker, FSInputFile):
                async with UPLOAD_SEMAPHORE:
                    uploaded = await tg_call(
                        lambda s=inp.sticker, fmt=inp.format: bot.upload_sticker_file(
                            user_id=user_id,
                            sticker=s,
                            sticker_format=fmt,
                        )
                    )
                inp = InputSticker(
                    sticker=uploaded.file_id,
                    format=inp.format,
                    emoji_list=inp.emoji_list,
                )
            return index, inp, (label == "reuse"), None
        except TelegramBadRequest as exc:
            text = str(exc)
            if any(code.upper() in text.upper() for code in FATAL_ERRORS):
                raise ValueError(
                    "Telegram can't create packs for your account yet. "
                    "Open the bot in private chat, press Start, then try again."
                ) from exc
            last_reason = f"{label}: {text[:120]}"
            continue
        except Exception as exc:
            last_reason = f"{label}: {str(exc)[:120]}"
            continue
    return index, None, False, last_reason


async def run_clone(message: types.Message, state: FSMContext):
    data = await state.get_data()
    items = data.get("original_stickers", [])
    sticker_type = data.get("sticker_type") or "regular"
    base_title = data.get("new_title") or "Stickers"
    source_type = data.get("source_type") or "batch"
    temp_dir = data.get("temp_dir")
    needs_repainting = data.get("needs_repainting")
    user_id = message.from_user.id

    status = await message.answer("⚡ Fast-cloning your pack...")
    started_at = time.time()

    try:
        if not temp_dir or not os.path.isdir(temp_dir):
            temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
        if not items:
            raise ValueError("Nothing to add. Send a sticker or media again.")

        bot_info = await tg_call(bot.get_me)
        max_items = MAX_CUSTOM_EMOJI_PACK_ITEMS if sticker_type == "custom_emoji" else MAX_REGULAR_PACK_ITEMS
        total = len(items)

        # ---- PHASE 1: Parallel download, conversion & file pre-upload ----
        cfg = await get_bot_config()
        use_wm_text = cfg.get("watermark_text", WATERMARK_TEXT) if (cfg.get("watermark_enabled", True) and sticker_type == "regular") else None
        use_wm_style = cfg.get("watermark_style", WATERMARK_STYLE)
        prep_sem = asyncio.Semaphore(6)
        prepared_count = 0
        last_update = 0.0

        async def _worker(idx: int, raw_item):
            nonlocal prepared_count, last_update
            async with prep_sem:
                res = await _prepare_input_sticker(
                    raw_item, idx, source_type, sticker_type, temp_dir, user_id,
                    wm_text=use_wm_text, wm_style=use_wm_style,
                )
            prepared_count += 1
            now_t = time.time()
            if total > 3 and (now_t - last_update >= 1.8 or prepared_count == total):
                last_update = now_t
                try:
                    await status.edit_text(
                        "⚡ PREPARING STICKERS (PARALLEL)\n\n"
                        f"{progress_bar(prepared_count, total)}\n\n"
                        f"📊 Prepared: {prepared_count}/{total}"
                    )
                except TelegramBadRequest:
                    pass
            return res

        results = await asyncio.gather(
            *(_worker(i, it) for i, it in enumerate(items, start=1))
        )
        results.sort(key=lambda r: r[0])

        ready: list[tuple[int, InputSticker]] = []
        failures: list[tuple[int, str]] = []
        reused = 0
        for idx, inp, is_reused, err in results:
            if inp is not None:
                ready.append((idx, inp))
                if is_reused:
                    reused += 1
            else:
                failures.append((idx, err or "prepare failed"))

        if not ready:
            first = failures[0][1] if failures else "no stickers"
            raise ValueError(f"Could not prepare any stickers.\nFirst error: {first}")

        # ---- PHASE 2: Batch-create packs (up to 50 stickers per API call!) ----
        packs = []
        added = 0
        last_update = 0.0

        async def create_pack_batch(batch: list[tuple[int, InputSticker]]):
            """Create a new pack with up to 50 stickers in ONE Telegram request."""
            part = len(packs) + 1
            title = brand_title(base_title, part)
            stickers_payload = [inp for _, inp in batch]
            for _ in range(5):
                name = make_short_name(base_title, bot_info.username)
                try:
                    kwargs = dict(
                        user_id=user_id,
                        name=name,
                        title=title,
                        stickers=stickers_payload,
                        sticker_type=sticker_type,
                    )
                    if sticker_type == "custom_emoji":
                        kwargs["needs_repainting"] = bool(needs_repainting)
                    await tg_call(lambda: bot.create_new_sticker_set(**kwargs))
                    pack = {"name": name, "title": title, "count": len(batch)}
                    packs.append(pack)
                    return pack, len(batch), []
                except TelegramBadRequest as exc:
                    upper = str(exc).upper()
                    if "SHORT_NAME_OCCUPIED" in upper or "NAME_INVALID" in upper:
                        await asyncio.sleep(0.2)
                        continue
                    if any(code.upper() in upper for code in FATAL_ERRORS):
                        raise ValueError(
                            "Telegram can't create packs for your account yet. "
                            "Open the bot in private chat, press Start, then try again."
                        ) from exc
                    logger.info("Batch create rejected (%s), falling back to item-by-item", exc)
                    break
                except Exception as exc:
                    logger.warning("Batch create hit %s, falling back to item-by-item", exc)
                    break

            pack = None
            batch_added = 0
            batch_failed = []
            for idx, inp in batch:
                try:
                    if pack is None:
                        for _ in range(5):
                            name = make_short_name(base_title, bot_info.username)
                            try:
                                kwargs = dict(
                                    user_id=user_id,
                                    name=name,
                                    title=title,
                                    stickers=[inp],
                                    sticker_type=sticker_type,
                                )
                                if sticker_type == "custom_emoji":
                                    kwargs["needs_repainting"] = bool(needs_repainting)
                                await tg_call(lambda: bot.create_new_sticker_set(**kwargs))
                                pack = {"name": name, "title": title, "count": 1}
                                packs.append(pack)
                                batch_added += 1
                                break
                            except TelegramBadRequest as e2:
                                if "SHORT_NAME_OCCUPIED" in str(e2).upper():
                                    continue
                                raise
                    else:
                        await tg_call(lambda s=inp: bot.add_sticker_to_set(
                            user_id=user_id, name=pack["name"], sticker=s
                        ))
                        pack["count"] += 1
                        batch_added += 1
                except Exception as exc:
                    batch_failed.append((idx, str(exc)[:120]))
            return pack, batch_added, batch_failed

        for chunk_start in range(0, len(ready), max_items):
            chunk = ready[chunk_start:chunk_start + max_items]
            first_batch = chunk[:CREATE_BATCH_SIZE]
            rest = chunk[CREATE_BATCH_SIZE:]

            pack, batch_added, batch_failed = await create_pack_batch(first_batch)
            added += batch_added
            failures.extend(batch_failed)
            if pack is None:
                continue

            if rest:
                add_sem = asyncio.Semaphore(ADD_CONCURRENCY)

                async def _add_one(idx: int, inp: InputSticker):
                    nonlocal added, last_update
                    async with add_sem:
                        try:
                            await tg_call(lambda s=inp: bot.add_sticker_to_set(
                                user_id=user_id, name=pack["name"], sticker=s
                            ))
                            pack["count"] += 1
                            added += 1
                        except Exception as exc:
                            failures.append((idx, str(exc)[:120]))
                    now_t = time.time()
                    if now_t - last_update >= 1.8 or (added + len(failures)) >= total:
                        last_update = now_t
                        try:
                            await status.edit_text(
                                "🚀 BUILDING PACK\n\n"
                                f"{progress_bar(added + len(failures), total)}\n\n"
                                f"✅ Added: {added}/{total}\n"
                                f"❌ Skipped: {len(failures)}"
                            )
                        except TelegramBadRequest:
                            pass

                await asyncio.gather(*(_add_one(idx, inp) for idx, inp in rest))

        if not packs:
            first = failures[0][1] if failures else "no stickers"
            raise ValueError(f"Telegram rejected every sticker.\nFirst error: {first}")

        verified = 0
        all_real_stickers = []
        now = int(time.time())
        for pack in packs:
            try:
                real = await tg_call(lambda p=pack: bot.get_sticker_set(name=p["name"]))
                pack["count"] = len(real.stickers)
                all_real_stickers.extend(real.stickers)
            except TelegramAPIError:
                pass
            verified += pack["count"]
            await packs_col.update_one(
                {"name": pack["name"]},
                {
                    "$set": {
                        "name": pack["name"],
                        "title": pack["title"],
                        "user_id": user_id,
                        "sticker_type": sticker_type,
                        "count": pack["count"],
                        "updated_at": now,
                    },
                    "$setOnInsert": {"created_at": now},
                },
                upsert=True,
            )

        showcase_sticker = random.choice(all_real_stickers) if all_real_stickers else None
        asyncio.create_task(add_to_collection(showcase_sticker, sticker_type))
        asyncio.create_task(post_to_channel(all_real_stickers, packs[0]["name"], packs[0]["title"], sticker_type))

        elapsed = max(1, int(time.time() - started_at))
        first_url = pack_url_for(packs[0]["name"], sticker_type)
        await users_col.update_one(
            {"user_id": user_id},
            {
                "$set": {"last_pack_url": first_url, "last_pack_name": packs[0]["name"]},
                "$push": {"packs": {"$each": [p["name"] for p in packs]}},
            },
        )

        buttons = [
            [make_button(f"💎 Open {p['title'][:38]}", url=pack_url_for(p["name"], sticker_type), style=STYLE_SUCCESS)]
            for p in packs
        ]
        buttons.append([
            make_button("➕ Add More to This Pack", f"pack_add:{packs[-1]['name']}", STYLE_PRIMARY)
        ])
        share_txt = quote_plus(f"Check out my new sticker pack! Create yours free with @{bot_info.username}")
        share_url = f"https://t.me/share/url?url={quote_plus(first_url)}&text={share_txt}"
        buttons.append([
            make_button("📤 Share Pack with Friends", url=share_url, style=STYLE_SUCCESS),
        ])
        buttons.append([
            make_button("📦 My Packs", "menu_my_packs", STYLE_PRIMARY),
            make_button("🏠 Menu", "back_panel", STYLE_PRIMARY),
        ])

        lines = [
            "🎉 PACK READY!" if not failures else "🎉 PACK READY (some items skipped)",
            "",
            f"📦 Title: {packs[0]['title']}",
            f"🧩 Type: {sticker_type}",
            f"📊 Source items: {total}",
            f"✅ In pack: {verified} (⚡ {reused} copied instantly)",
            f"❌ Skipped: {len(failures)}",
            f"⏱ Time: {elapsed}s",
        ]
        if len(packs) > 1:
            lines.append(f"🗂 Split into {len(packs)} packs (Telegram limit {max_items} per pack)")
        if failures:
            lines.append("")
            lines.append("Skipped items: " + ", ".join(f"#{i}" for i, _ in failures[:20])
                         + (" …" if len(failures) > 20 else ""))
        lines.append("")
        lines.extend(f"🔗 {pack_url_for(p['name'], sticker_type)}" for p in packs)
        await status.edit_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            disable_web_page_preview=True,
        )

    except Exception as exc:
        logger.exception("Pack creation failed")
        await status.edit_text(f"❌ PACK CREATION FAILED\n\n{str(exc)[:1500]}")
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
        await state.clear()

# ====================================================================
# MY PACKS + ADD MORE TO EXISTING PACK + DELETE STICKER
# ====================================================================
@dp.callback_query(F.data == "menu_my_packs")
async def menu_my_packs(callback: types.CallbackQuery):
    if not await guard_access(callback):
        return
    docs = await packs_col.find({"user_id": callback.from_user.id}).sort("updated_at", -1).limit(15).to_list(length=15)
    if not docs:
        await callback.message.answer(
            "📦 You haven't created any packs yet!\nTap <b>Create / Clone Sticker Pack</b> to get started.",
            parse_mode="HTML",
            reply_markup=home_keyboard(await get_role(callback.from_user.id, callback.from_user.username)),
        )
        await callback.answer()
        return

    rows = []
    for d in docs:
        icon = "💎" if d.get("sticker_type") == "custom_emoji" else "🎨"
        label = f"{icon} {d.get('title', d['name'])[:32]} ({d.get('count', '?')})"
        rows.append([make_button(label, f"pack_manage:{d['name']}", STYLE_PRIMARY)])
    rows.append([make_button("🏠 Menu", "back_panel", STYLE_SUCCESS)])
    await callback.message.answer(
        "📦 <b>Your Created Packs</b>\n\nTap any pack to add more stickers/emojis or manage it:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pack_manage:"))
async def pack_manage(callback: types.CallbackQuery):
    if not await guard_access(callback):
        return
    pack_name = callback.data.split(":", 1)[1]
    doc = await packs_col.find_one({"name": pack_name})
    if not doc or (doc.get("user_id") != callback.from_user.id and not await is_staff(callback.from_user.id, callback.from_user.username)):
        await callback.answer("Pack not found or not owned by you.", show_alert=True)
        return
    stype = doc.get("sticker_type", "regular")
    url = pack_url_for(pack_name, stype)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_button("➕ Add More Stickers / Emojis", f"pack_add:{pack_name}", STYLE_SUCCESS)],
        [make_button("🗑 Delete a Sticker from Pack", f"pack_del:{pack_name}", STYLE_DANGER)],
        [make_button("💎 Open Pack", url=url, style=STYLE_PRIMARY)],
        [make_button("⬅️ Back to My Packs", "menu_my_packs", STYLE_PRIMARY)],
    ])
    await callback.message.answer(
        f"📦 <b>{html.escape(doc.get('title', pack_name))}</b>\n"
        f"🧩 Type: <code>{stype}</code>\n"
        f"📊 Items: <b>{doc.get('count', '?')}</b>\n"
        f"🔗 {url}",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=kb,
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("pack_add:"))
async def pack_add_start(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    pack_name = callback.data.split(":", 1)[1]
    doc = await packs_col.find_one({"name": pack_name})
    if not doc:
        await callback.answer("Pack not found.", show_alert=True)
        return
    if doc.get("user_id") != callback.from_user.id and not await is_staff(callback.from_user.id, callback.from_user.username):
        await callback.answer("You can only edit your own packs.", show_alert=True)
        return

    stype = doc.get("sticker_type", "regular")
    url = pack_url_for(pack_name, stype)
    await state.set_state(AppendStates.waiting_for_append_media)
    await state.update_data(append_pack_name=pack_name, append_pack_title=doc.get("title", pack_name), append_sticker_type=stype)
    await callback.message.answer(
        f"➕ <b>Adding to: {html.escape(doc.get('title', pack_name))}</b>\n\n"
        "Send as many photos, videos, GIFs, stickers, custom emojis, or TGS files as you want!\n"
        "Each one will be converted in high quality and added right into this pack.\n\n"
        "Tap <b>✅ Done Adding</b> when finished.",
        parse_mode="HTML",
        reply_markup=append_keyboard(pack_name, url),
    )
    await callback.answer()


@dp.message(AppendStates.waiting_for_append_media)
async def pack_add_receive_media(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    data = await state.get_data()
    pack_name = data.get("append_pack_name")
    pack_title = data.get("append_pack_title", pack_name)
    stype = data.get("append_sticker_type", "regular")
    url = pack_url_for(pack_name, stype)
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    status = await message.answer("⚡ Converting & adding to pack...")

    try:
        items_to_add = []
        if message.sticker:
            items_to_add.append({"sticker": message.sticker})
        else:
            custom_ids = extract_custom_emoji_ids(message)
            if custom_ids:
                stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=custom_ids)
                items_to_add.extend({"sticker": s} for s in stickers)
            else:
                path, kind = await save_message_media(message, temp_dir)
                if kind == "zip":
                    safe_extract_zip(path, temp_dir)
                    items_to_add.extend({"path": p} for p in find_media_files(temp_dir))
                else:
                    cfg_n = await get_bot_config()
                    if cfg_n.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
                        flagged, reason = await is_media_nsfw(path, temp_dir)
                        if flagged:
                            strikes, banned_now = await record_nsfw_strike(message.from_user, f"append upload: {reason}")
                            await status.edit_text(
                                "🚫 <b>Blocked: NSFW content is not allowed.</b>\n"
                                + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                                parse_mode="HTML",
                            )
                            return
                    start_sec = parse_start_seconds(message.caption) if kind == "video" else None
                    items_to_add.append({"path": path, "start_sec": start_sec})

        added_now = 0
        last_err = ""
        for idx, entry in enumerate(items_to_add, 1):
            cfg = await get_bot_config()
            wm_t = cfg.get("watermark_text", WATERMARK_TEXT) if (cfg.get("watermark_enabled", True) and stype == "regular") else None
            wm_s = cfg.get("watermark_style", WATERMARK_STYLE)
            for label, build in build_attempts(entry, idx, "batch", stype, temp_dir, wm_text=wm_t, wm_style=wm_s):
                try:
                    input_sticker = await build()
                    await tg_call(lambda: bot.add_sticker_to_set(
                        user_id=message.from_user.id, name=pack_name, sticker=input_sticker
                    ))
                    added_now += 1
                    break
                except Exception as exc:
                    last_err = f"{label}: {str(exc)[:150]}"
                    continue

        if added_now == 0:
            await status.edit_text(
                f"❌ Could not add item: {html.escape(last_err)}",
                parse_mode="HTML",
                reply_markup=append_keyboard(pack_name, url),
            )
            return

        real = await tg_call(lambda: bot.get_sticker_set(name=pack_name))
        total_now = len(real.stickers)
        max_items = MAX_CUSTOM_EMOJI_PACK_ITEMS if stype == "custom_emoji" else MAX_REGULAR_PACK_ITEMS
        await packs_col.update_one(
            {"name": pack_name},
            {"$set": {"count": total_now, "updated_at": int(time.time())}},
        )
        await status.edit_text(
            f"✅ Added <b>{added_now}</b> item(s) to <b>{html.escape(pack_title)}</b>!\n"
            f"📊 Pack size: <b>{total_now}/{max_items}</b>\n\n"
            "Send another photo/video/sticker or tap <b>✅ Done Adding</b>.",
            parse_mode="HTML",
            reply_markup=append_keyboard(pack_name, url),
        )
    except Exception as exc:
        await status.edit_text(
            f"❌ Error: {html.escape(str(exc)[:500])}",
            parse_mode="HTML",
            reply_markup=append_keyboard(pack_name, url),
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@dp.callback_query(AppendStates.waiting_for_append_media, F.data == "append_done")
async def pack_add_done(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    pack_name = data.get("append_pack_name", "")
    stype = data.get("append_sticker_type", "regular")
    url = pack_url_for(pack_name, stype) if pack_name else ""
    await state.clear()
    role = await get_role(callback.from_user.id, callback.from_user.username)
    await callback.message.answer(
        f"✅ <b>Finished updating your pack!</b>\n🔗 {url}",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=home_keyboard(role),
    )
    await callback.answer("Done!")


@dp.callback_query(F.data.startswith("pack_del:"))
async def pack_del_start(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    pack_name = callback.data.split(":", 1)[1]
    await state.set_state(AppendStates.waiting_for_delete_sticker)
    await state.update_data(del_pack_name=pack_name)
    await callback.message.answer(
        "🗑 Send the exact sticker from that pack that you want to delete.\nUse /cancel to stop.",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(AppendStates.waiting_for_delete_sticker, F.sticker)
async def pack_del_receive(message: types.Message, state: FSMContext):
    data = await state.get_data()
    pack_name = data.get("del_pack_name")
    await state.clear()
    if message.sticker.set_name != pack_name:
        await message.answer("❌ That sticker does not belong to the selected pack.")
        return
    try:
        await tg_call(lambda: bot.delete_sticker_from_set(sticker=message.sticker.file_id))
        real = await tg_call(lambda: bot.get_sticker_set(name=pack_name))
        await packs_col.update_one({"name": pack_name}, {"$set": {"count": len(real.stickers)}})
        await message.answer(f"🗑 Sticker deleted! Remaining items: <b>{len(real.stickers)}</b>", parse_mode="HTML")
    except Exception as exc:
        await message.answer(f"❌ Could not delete sticker: {str(exc)[:300]}")


# ====================================================================
# EXTRA FEATURE 1: TEXT TO STICKER / CUSTOM EMOJI GENERATOR
# ====================================================================
@dp.callback_query(F.data == "menu_text_sticker")
async def menu_text_sticker(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(TextStickerStates.waiting_for_text)
    await callback.message.answer(
        "✍️ <b>Text to Sticker / Custom Emoji</b>\n\n"
        "Send the text you want to turn into a sticker or custom emoji (supports multiple lines!).\n"
        "Example: <code>Good Vibes Only</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(TextStickerStates.waiting_for_text, F.text)
async def text_sticker_receive_text(message: types.Message, state: FSMContext):
    txt = message.text.strip()
    cfg = await get_bot_config()
    if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
        bad_kw = has_nsfw_keywords(txt)
        if bad_kw:
            strikes, banned_now = await record_nsfw_strike(message.from_user, f"text sticker: {bad_kw}")
            await state.clear()
            await message.answer(
                "🚫 <b>Blocked: NSFW text is not allowed.</b>\n"
                + ("You have been auto-banned." if banned_now else f"Warning {strikes}/{NSFW_AUTO_BAN_STRIKES}."),
                parse_mode="HTML",
            )
            return
    if not txt or len(txt) > 120:
        await message.answer("❌ Keep text between 1 and 120 characters.")
        return
    await state.update_data(txt_content=txt)
    await state.set_state(TextStickerStates.waiting_for_style)
    rows = [
        [make_button(meta["label"], f"txt_style:{key}", STYLE_PRIMARY)]
        for key, meta in TEXT_STYLES.items()
    ]
    rows.append([make_button("✨ Animated: Rainbow Wave (Video)", "txt_style:anim_rainbow", STYLE_SUCCESS)])
    rows.append([make_button("⚡ Animated: Neon Pulse (Video)", "txt_style:anim_neon_pulse", STYLE_SUCCESS)])
    rows.append([make_button("🎈 Animated: Bounce Loop (Video)", "txt_style:anim_bounce", STYLE_SUCCESS)])
    rows.append([make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)])
    await message.answer(
        "🎨 Choose a visual style for your text sticker:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@dp.callback_query(TextStickerStates.waiting_for_style, F.data.startswith("txt_style:"))
async def text_sticker_choose_style(callback: types.CallbackQuery, state: FSMContext):
    style_key = callback.data.split(":", 1)[1]
    await state.update_data(txt_style=style_key)
    await state.set_state(TextStickerStates.waiting_for_target_type)
    await callback.message.answer(
        "🧩 Generate as Standard Sticker (512×512) or Custom Emoji (100×100)?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [make_button(" Standard Sticker (512×512)", "txt_target:regular", STYLE_SUCCESS, EMOJI_STICKER or None)],
            [make_button(" Custom Emoji (100×100)", "txt_target:custom_emoji", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None)],
            [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
        ]),
    )
    await callback.answer()


@dp.callback_query(TextStickerStates.waiting_for_target_type, F.data.startswith("txt_target:"))
async def text_sticker_generate(callback: types.CallbackQuery, state: FSMContext):
    target_type = callback.data.split(":", 1)[1]
    data = await state.get_data()
    txt = data.get("txt_content", "Hello!")
    style_key = data.get("txt_style", "gradient")
    temp_dir = data.get("txt_temp_dir") or tempfile.mkdtemp(prefix="txt_sticker_")

    try:
        if style_key.startswith("anim_"):
            anim_mode = style_key.removeprefix("anim_")
            wait_m = await callback.message.answer("🎬 Rendering 24fps animated text sticker...")
            out_path = await render_animated_text_sticker(txt, temp_dir, anim_style=anim_mode, custom_emoji=(target_type == "custom_emoji"))
            await wait_m.delete()
            await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type=target_type, txt_is_video=True)
            await state.set_state(TextStickerStates.ready_to_save)
            await callback.message.answer_sticker(FSInputFile(out_path))
        else:
            out_path = render_text_sticker(txt, temp_dir, style_key=style_key, custom_emoji=(target_type == "custom_emoji"))
            await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type=target_type, txt_is_video=False)
            await state.set_state(TextStickerStates.ready_to_save)
            await callback.message.answer_sticker(FSInputFile(out_path))
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📦 Save to New Pack", "txt_save_new", STYLE_SUCCESS)],
            [make_button("➕ Add to My Last Pack", "txt_save_last", STYLE_PRIMARY)],
            [make_button("🔄 Try Another Style", "txt_restyle", STYLE_PRIMARY)],
            [make_button("🏠 Menu", "back_panel", STYLE_DANGER)],
        ])
        await callback.message.answer("✨ Here is your generated text sticker! What next?", reply_markup=kb)
    except Exception as exc:
        logger.exception("Text sticker generation failed")
        await callback.message.answer(f"❌ Generation error: {str(exc)[:300]}")
    await callback.answer()


@dp.callback_query(TextStickerStates.ready_to_save, F.data == "txt_restyle")
async def text_sticker_restyle(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(TextStickerStates.waiting_for_style)
    rows = [[make_button(meta["label"], f"txt_style:{key}", STYLE_PRIMARY)] for key, meta in TEXT_STYLES.items()]
    await callback.message.answer("🎨 Pick another style:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@dp.callback_query(TextStickerStates.ready_to_save, F.data == "txt_save_new")
async def text_sticker_save_new(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    out_path = data.get("txt_out_path")
    target_type = data.get("txt_target_type", "regular")
    temp_dir = data.get("txt_temp_dir")
    if not out_path or not os.path.isfile(out_path):
        await callback.answer("Preview expired, generate again.", show_alert=True)
        return
    await state.set_state(CloneStates.waiting_for_title)
    await state.update_data(
        original_stickers=[{"path": out_path}],
        source_type="batch",
        sticker_type=target_type,
        temp_dir=temp_dir,
    )
    await callback.message.answer(
        f"📝 Send a name for your new pack (saved as <b>name{html.escape(TITLE_SUFFIX)}</b>):",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.callback_query(TextStickerStates.ready_to_save, F.data == "txt_save_last")
async def text_sticker_save_last(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    out_path = data.get("txt_out_path")
    target_type = data.get("txt_target_type", "regular")
    doc = await packs_col.find_one({"user_id": callback.from_user.id, "sticker_type": target_type}, sort=[("updated_at", -1)])
    if not doc:
        await callback.answer("No matching pack found — tap 'Save to New Pack'!", show_alert=True)
        return
    try:
        fmt = StickerFormat.VIDEO if str(out_path).endswith(".webm") else StickerFormat.STATIC
        input_sticker = InputSticker(
            sticker=FSInputFile(out_path),
            format=fmt,
            emoji_list=[DEFAULT_EMOJI],
        )
        await tg_call(lambda: bot.add_sticker_to_set(
            user_id=callback.from_user.id, name=doc["name"], sticker=input_sticker
        ))
        real = await tg_call(lambda: bot.get_sticker_set(name=doc["name"]))
        await packs_col.update_one({"name": doc["name"]}, {"$set": {"count": len(real.stickers), "updated_at": int(time.time())}})
        url = pack_url_for(doc["name"], target_type)
        await _cleanup_state_temp(state)
        await callback.message.answer(
            f"✅ Added to <b>{html.escape(doc['title'])}</b> ({len(real.stickers)} items)!\n🔗 {url}",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=home_keyboard(await get_role(callback.from_user.id, callback.from_user.username)),
        )
    except Exception as exc:
        await callback.message.answer(f"❌ Could not add to pack: {str(exc)[:300]}")
    await callback.answer()


# ====================================================================
# EXTRA FEATURE 2: PHOTO EFFECTS STICKER (CIRCLE / ROUNDED / BORDER)
# ====================================================================
@dp.callback_query(F.data == "menu_photo_fx")
async def menu_photo_fx(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(PhotoFXStates.waiting_for_photo)
    await callback.message.answer(
        "🎨 <b>Photo Effects Sticker Maker</b>\n\n"
        "Send a photo to apply a clean Circle, Rounded Card, or White Sticker Border effect!",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(PhotoFXStates.waiting_for_photo, F.photo | F.document)
async def photo_fx_receive(message: types.Message, state: FSMContext):
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    try:
        path, kind = await save_message_media(message, temp_dir)
        if kind != "static":
            raise ValueError("Please send an image/photo.")
        await state.update_data(fx_src=path, fx_temp_dir=temp_dir)
        await state.set_state(PhotoFXStates.waiting_for_effect)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("⭕ Circle + White Ring", "fx_pick:circle", STYLE_PRIMARY)],
            [make_button("⬜ Rounded Square", "fx_pick:rounded", STYLE_PRIMARY)],
            [make_button("✨ White Sticker Outline", "fx_pick:border", STYLE_SUCCESS)],
            [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
        ])
        await message.answer("✨ Choose an effect:", reply_markup=kb)
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        await message.answer(f"❌ {str(exc)[:300]}")


@dp.callback_query(PhotoFXStates.waiting_for_effect, F.data.startswith("fx_pick:"))
async def photo_fx_pick(callback: types.CallbackQuery, state: FSMContext):
    effect = callback.data.split(":", 1)[1]
    await state.update_data(fx_effect=effect)
    await state.set_state(PhotoFXStates.waiting_for_target_type)
    await callback.message.answer(
        "🧩 Choose output type:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [make_button(" Standard Sticker (512×512)", "fx_target:regular", STYLE_SUCCESS, EMOJI_STICKER or None)],
            [make_button(" Custom Emoji (100×100)", "fx_target:custom_emoji", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None)],
        ]),
    )
    await callback.answer()


@dp.callback_query(PhotoFXStates.waiting_for_target_type, F.data.startswith("fx_target:"))
async def photo_fx_render(callback: types.CallbackQuery, state: FSMContext):
    target_type = callback.data.split(":", 1)[1]
    data = await state.get_data()
    src = data.get("fx_src")
    temp_dir = data.get("fx_temp_dir")
    effect = data.get("fx_effect", "rounded")
    try:
        out_path = apply_photo_effect(src, temp_dir, effect=effect, custom_emoji=(target_type == "custom_emoji"))
        await callback.message.answer_sticker(FSInputFile(out_path))
        await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type=target_type)
        await state.set_state(TextStickerStates.ready_to_save)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📦 Save to New Pack", "txt_save_new", STYLE_SUCCESS)],
            [make_button("➕ Add to My Last Pack", "txt_save_last", STYLE_PRIMARY)],
            [make_button("🏠 Menu", "back_panel", STYLE_PRIMARY)],
        ])
        await callback.message.answer("🎨 Photo effect ready! Save it to a pack?", reply_markup=kb)
    except Exception as exc:
        await callback.message.answer(f"❌ Effect failed: {str(exc)[:300]}")
    await callback.answer()



# ====================================================================
# EXTRA FEATURE 3: GIF / MEME SEARCH (IN-CHAT + INLINE) & DIRECT-TO-PACK
# ====================================================================
_GIF_CACHE: dict[str, dict] = {}


_NEKOS_CATEGORIES = {
    "kiss", "hug", "pat", "cry", "smile", "blush", "wink", "wave", "dance",
    "happy", "laugh", "cuddle", "slap", "poke", "bite", "baka", "bored",
    "facepalm", "highfive", "kick", "nod", "pout", "punch", "shrug", "sleep",
    "smug", "stare", "think", "thumbsup", "tickle", "yeet",
}


async def search_gifs_api(query: str, limit: int = 12) -> list[dict]:
    """Multi-provider GIF search:
    1) Giphy API v1 (if GIPHY_API_KEY set)
    2) Tenor API v2 (if TENOR_API_KEY set)
    3) Zero-key Tenor public web search fallback
    4) Zero-key Nekos.best anime reaction fallback
    """
    q = (query or "").strip()
    results: list[dict] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        # 1. Giphy API v1
        if GIPHY_API_KEY:
            try:
                endpoint = "search" if q else "trending"
                url = f"https://api.giphy.com/v1/gifs/{endpoint}?api_key={GIPHY_API_KEY}&limit={limit}&rating=pg-13"
                if q:
                    url += f"&q={quote_plus(q)}"
                async with session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for item in data.get("data", []):
                            imgs = item.get("images", {})
                            gif_url = (imgs.get("downsized") or imgs.get("original") or {}).get("url")
                            mp4_url = (imgs.get("original_mp4") or imgs.get("downsized_small") or {}).get("mp4") or gif_url
                            thumb = (imgs.get("fixed_width_small_still") or imgs.get("fixed_width_still") or {}).get("url") or gif_url
                            if gif_url:
                                results.append({
                                    "id": str(item.get("id", time.time_ns())),
                                    "title": item.get("title") or q or "GIF",
                                    "gif_url": gif_url,
                                    "media_url": mp4_url or gif_url,
                                    "thumb_url": thumb,
                                })
                        if results:
                            return results
            except Exception as exc:
                logger.warning("Giphy search failed: %s", exc)

        # 2. Tenor API v2 (https://tenor.googleapis.com/v2)
        if TENOR_API_KEY and TENOR_API_KEY != "LIVDSRZULELA":
            try:
                endpoint = "search" if q else "featured"
                url = (
                    f"https://tenor.googleapis.com/v2/{endpoint}"
                    f"?key={TENOR_API_KEY}&limit={limit}&contentfilter=medium&media_filter=gif,tinygif,mp4"
                )
                if q:
                    url += f"&q={quote_plus(q)}"
                async with session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for item in data.get("results", []):
                            mf = item.get("media_formats") or {}
                            gif_url = (mf.get("tinygif") or mf.get("gif") or {}).get("url")
                            mp4_url = (mf.get("mp4") or mf.get("gif") or {}).get("url") or gif_url
                            if gif_url:
                                results.append({
                                    "id": str(item.get("id", time.time_ns())),
                                    "title": item.get("content_description") or q or "GIF",
                                    "gif_url": gif_url,
                                    "media_url": mp4_url,
                                    "thumb_url": gif_url,
                                })
                        if results:
                            return results
            except Exception as exc:
                logger.warning("Tenor v2 search failed: %s", exc)

        # 3. Zero-key Tenor public web search fallback
        try:
            if q:
                slug = re.sub(r"[^a-zA-Z0-9]+", "-", q.lower()).strip("-") or "funny"
                web_url = f"https://tenor.com/search/{slug}-gifs"
            else:
                web_url = "https://tenor.com/search/trending-gifs"
            async with session.get(web_url) as resp:
                if resp.status == 200:
                    page_html = await resp.text()
                    # Extract unique media.tenor.com GIF URLs
                    found = re.findall(r'https://media\.tenor\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\.gif', page_html)
                    seen = set()
                    for gurl in found:
                        if gurl in seen:
                            continue
                        seen.add(gurl)
                        gid = re.sub(r"[^A-Za-z0-9]", "", gurl[-28:])[:24] or str(time.time_ns())
                        results.append({
                            "id": gid,
                            "title": q or "Trending GIF",
                            "gif_url": gurl,
                            "media_url": gurl,
                            "thumb_url": gurl,
                        })
                        if len(results) >= limit:
                            break
                    if results:
                        return results
        except Exception as exc:
            logger.warning("Tenor web fallback failed: %s", exc)

        # 4. Zero-key Nekos.best anime reaction fallback
        try:
            words = [w.lower() for w in re.findall(r"[a-zA-Z]+", q or "")]
            cat = next((w for w in words if w in _NEKOS_CATEGORIES), "smile" if not q else None)
            if cat:
                nurl = f"https://nekos.best/api/v2/{cat}?amount={min(limit, 10)}"
                async with session.get(nurl) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for idx, item in enumerate(data.get("results", [])):
                            gurl = item.get("url")
                            if gurl:
                                results.append({
                                    "id": f"nk_{cat}_{idx}_{int(time.time())}",
                                    "title": item.get("anime_name") or cat,
                                    "gif_url": gurl,
                                    "media_url": gurl,
                                    "thumb_url": gurl,
                                })
                        if results:
                            return results
        except Exception as exc:
            logger.warning("Nekos.best fallback failed: %s", exc)

    return results


async def _download_url_to_file(url: str, dest: str) -> str:
    """Download direct media URL or grab the first 3.5s of an HLS (.m3u8) video stream via FFmpeg/yt-dlp."""
    if ".m3u8" in url.lower():
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "-i", url,
                "-t", "3.5",
                "-c:v", "libx264", "-preset", "ultrafast", "-an",
                "-movflags", "+faststart",
                dest,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=45)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
            if os.path.isfile(dest) and os.path.getsize(dest) > 2048:
                return dest
        ytdlp_bin = shutil.which("yt-dlp")
        if ytdlp_bin:
            proc = await asyncio.create_subprocess_exec(
                ytdlp_bin, "-q", "--no-warnings",
                "-f", "best[ext=mp4]/best",
                "-o", dest, url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=45)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
            if os.path.isfile(dest) and os.path.getsize(dest) > 2048:
                return dest
        raise ValueError("Could not fetch HLS (.m3u8) video stream.")

    timeout = aiohttp.ClientTimeout(total=30)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise ValueError(f"Download failed (HTTP {resp.status})")
            with open(dest, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    f.write(chunk)
    return dest


def _gif_browser_kb(items: list[dict], idx: int, query: str) -> InlineKeyboardMarkup:
    item = items[idx]
    gid = item["id"]
    _GIF_CACHE[gid] = item
    if len(_GIF_CACHE) > 200:
        _GIF_CACHE.pop(next(iter(_GIF_CACHE)))
    nav = []
    if idx > 0:
        nav.append(make_button("⬅️ Prev", f"gif_nav:{idx - 1}", STYLE_PRIMARY))
    nav.append(make_button(f"{idx + 1}/{len(items)}", "gif_noop", STYLE_PRIMARY))
    if idx < len(items) - 1:
        nav.append(make_button("Next ➡️", f"gif_nav:{idx + 1}", STYLE_PRIMARY))
    return InlineKeyboardMarkup(inline_keyboard=[
        nav,
        [make_button("📦 Make New Sticker Pack", f"gif_pack:regular:{gid}", STYLE_SUCCESS)],
        [make_button("💎 Make Custom Emoji Pack", f"gif_pack:custom_emoji:{gid}", STYLE_PRIMARY)],
        [make_button("➕ Add to My Last Pack", f"gif_addlast:{gid}", STYLE_SUCCESS)],
        [
            make_button("🔎 New Search", "menu_gif_search", STYLE_PRIMARY),
            make_button("🏠 Menu", "back_panel", STYLE_DANGER),
        ],
    ])


@dp.callback_query(F.data == "menu_gif_search")
async def menu_gif_search(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(GifSearchStates.waiting_for_query)
    bot_info = await tg_call(bot.get_me)
    await callback.message.answer(
        "🔎 <b>GIF &amp; Meme Search → Direct-to-Pack</b>\n\n"
        "Send any keyword (e.g. <code>cat</code>, <code>anime kiss</code>, <code>crying</code>) "
        "or send <code>trending</code>!\n\n"
        f"💡 <i>Inline tip: type <code>@{bot_info.username} cat</code> in any chat to search GIFs anywhere.</i>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(GifSearchStates.waiting_for_query, F.text)
async def gif_search_run(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    q = "" if message.text.strip().lower() == "trending" else message.text.strip()
    cfg = await get_bot_config()
    if q and cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
        bad_kw = has_nsfw_keywords(q)
        if bad_kw:
            await record_nsfw_strike(message.from_user, f"gif search: {bad_kw}")
            await message.answer("🚫 NSFW searches are blocked.")
            return
    wait_msg = await message.answer("🔎 Searching GIFs...")
    items = await search_gifs_api(q, limit=12)
    if not items:
        await wait_msg.edit_text("❌ No GIFs found. Try another keyword!", reply_markup=cancel_keyboard())
        return
    await state.update_data(gif_results=items, gif_query=q or "trending")
    await wait_msg.delete()
    first = items[0]
    await message.answer_animation(
        animation=first["gif_url"],
        caption=f"🔎 <b>{html.escape(q or 'Trending')}</b> — 1/{len(items)}\nTap below to convert directly into a Sticker or Custom Emoji!",
        parse_mode="HTML",
        reply_markup=_gif_browser_kb(items, 0, q),
    )


@dp.callback_query(F.data == "gif_noop")
async def gif_noop(callback: types.CallbackQuery):
    await callback.answer()


@dp.callback_query(F.data.startswith("gif_nav:"))
async def gif_nav(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    items = data.get("gif_results") or []
    query = data.get("gif_query") or "GIF"
    idx = int(callback.data.split(":", 1)[1])
    if not items or idx < 0 or idx >= len(items):
        await callback.answer("Search expired, tap New Search.", show_alert=True)
        return
    cur = items[idx]
    try:
        await callback.message.answer_animation(
            animation=cur["gif_url"],
            caption=f"🔎 <b>{html.escape(query)}</b> — {idx + 1}/{len(items)}",
            parse_mode="HTML",
            reply_markup=_gif_browser_kb(items, idx, query),
        )
        try:
            await callback.message.delete()
        except Exception:
            pass
    except Exception as exc:
        await callback.answer(f"Preview error: {str(exc)[:80]}", show_alert=True)
        return
    await callback.answer()


@dp.callback_query(F.data.startswith("gif_pack:"))
async def gif_to_new_pack(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    _, stype, gid = callback.data.split(":", 2)
    item = _GIF_CACHE.get(gid)
    if not item:
        await callback.answer("GIF expired — please search again.", show_alert=True)
        return
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    ext = ".mp4" if ".mp4" in item["media_url"].lower() else ".gif"
    dest = os.path.join(temp_dir, f"gif_{time.time_ns()}{ext}")
    await callback.answer("Downloading GIF...")
    try:
        await _download_url_to_file(item["media_url"], dest)
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        await callback.message.answer(f"❌ Download failed: {str(exc)[:200]}")
        return

    await state.set_state(CloneStates.waiting_for_title)
    await state.update_data(
        original_stickers=[{"path": dest}],
        source_type="batch",
        sticker_type=stype,
        temp_dir=temp_dir,
    )
    await callback.message.answer(
        f"📝 Send a name for your new pack (saved as <b>name{html.escape(TITLE_SUFFIX)}</b>):",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )


@dp.callback_query(F.data.startswith("gif_addlast:"))
async def gif_add_to_last_pack(callback: types.CallbackQuery):
    if not await guard_access(callback):
        return
    gid = callback.data.split(":", 1)[1]
    item = _GIF_CACHE.get(gid)
    if not item:
        await callback.answer("GIF expired — please search again.", show_alert=True)
        return
    doc = await packs_col.find_one({"user_id": callback.from_user.id}, sort=[("updated_at", -1)])
    if not doc:
        await callback.answer("You have no pack yet — tap Make New Sticker Pack!", show_alert=True)
        return
    await callback.answer("Converting & adding...")
    status = await callback.message.answer(f"⚡ Converting GIF & adding to <b>{html.escape(doc['title'])}</b>...", parse_mode="HTML")
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    try:
        ext = ".mp4" if ".mp4" in item["media_url"].lower() else ".gif"
        dest = os.path.join(temp_dir, f"gif_{time.time_ns()}{ext}")
        await _download_url_to_file(item["media_url"], dest)
        stype = doc.get("sticker_type", "regular")
        cfg = await get_bot_config()
        wm_t = cfg.get("watermark_text", WATERMARK_TEXT) if (cfg.get("watermark_enabled", True) and stype == "regular") else None
        wm_s = cfg.get("watermark_style", WATERMARK_STYLE)
        webm_path = await convert_video(dest, temp_dir, custom_emoji=(stype == "custom_emoji"), wm_text=wm_t, wm_style=wm_s)
        inp = InputSticker(sticker=FSInputFile(webm_path), format=StickerFormat.VIDEO, emoji_list=[DEFAULT_EMOJI])
        await tg_call(lambda: bot.add_sticker_to_set(user_id=callback.from_user.id, name=doc["name"], sticker=inp))
        real = await tg_call(lambda: bot.get_sticker_set(name=doc["name"]))
        await packs_col.update_one({"name": doc["name"]}, {"$set": {"count": len(real.stickers), "updated_at": int(time.time())}})
        url = pack_url_for(doc["name"], stype)
        await status.edit_text(
            f"✅ Added GIF to <b>{html.escape(doc['title'])}</b> ({len(real.stickers)} items)!\n🔗 {url}",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        await status.edit_text(f"❌ Failed to add GIF: {str(exc)[:300]}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@dp.inline_query()
async def inline_gif_search(inline_query: InlineQuery):
    """Inline mode: type @BotUsername <query> in any chat to search & send GIFs."""
    q = (inline_query.query or "").strip()
    if q and has_nsfw_keywords(q):
        await inline_query.answer([], cache_time=10)
        return
    items = await search_gifs_api(q, limit=15)
    bot_info = await tg_call(bot.get_me)
    results = []
    for item in items:
        gid = item["id"]
        _GIF_CACHE[gid] = item
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            make_button("➕ Make Sticker Pack", url=f"https://t.me/{bot_info.username}?start=gif_{gid}", style=STYLE_SUCCESS)
        ]])
        results.append(
            InlineQueryResultGif(
                id=gid[:64],
                gif_url=item["gif_url"],
                thumbnail_url=item["thumb_url"],
                title=item["title"][:64],
                reply_markup=kb,
            )
        )
    await inline_query.answer(results, cache_time=60, is_personal=False)



# ====================================================================
# EXTRA FEATURE 4: LOCAL AI BACKGROUND REMOVER (rembg)
# ====================================================================
@dp.callback_query(F.data == "menu_bg_remove")
async def menu_bg_remove(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(BgRemoveStates.waiting_for_photo)
    await callback.message.answer(
        "✂️ <b>AI Background Remover → Sticker / Custom Emoji</b>\n\n"
        "Send any photo, selfie, anime pic, or meme — I'll cut out the background locally with AI "
        "and turn it into a clean transparent sticker or emoji!",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(BgRemoveStates.waiting_for_photo, F.photo | F.document)
async def bg_remove_receive(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    try:
        path, kind = await save_message_media(message, temp_dir)
        if kind != "static":
            raise ValueError("Please send a photo/image.")
        cfg = await get_bot_config()
        if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
            flagged, reason = await is_media_nsfw(path, temp_dir)
            if flagged:
                await record_nsfw_strike(message.from_user, f"bg_remove: {reason}")
                shutil.rmtree(temp_dir, ignore_errors=True)
                await message.answer("🚫 Blocked: NSFW content is not allowed.")
                await state.clear()
                return
        await state.update_data(bg_src=path, fx_temp_dir=temp_dir)
        await state.set_state(BgRemoveStates.waiting_for_outline)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("✨ White Sticker Outline (Best)", "bg_out:white", STYLE_SUCCESS)],
            [make_button("⚡ Cyan Neon Glow Outline", "bg_out:neon", STYLE_PRIMARY)],
            [make_button("🧼 Clean Transparent Cutout", "bg_out:none", STYLE_PRIMARY)],
            [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
        ])
        await message.answer("🎨 Choose cutout border style:", reply_markup=kb)
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        await message.answer(f"❌ {str(exc)[:300]}")


@dp.callback_query(BgRemoveStates.waiting_for_outline, F.data.startswith("bg_out:"))
async def bg_remove_outline(callback: types.CallbackQuery, state: FSMContext):
    outline = callback.data.split(":", 1)[1]
    await state.update_data(bg_outline=outline)
    await state.set_state(BgRemoveStates.waiting_for_target)
    await callback.message.answer(
        "🧩 Choose output format:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [make_button(" Standard Sticker (512×512)", "bg_target:regular", STYLE_SUCCESS, EMOJI_STICKER or None)],
            [make_button(" Custom Emoji (100×100)", "bg_target:custom_emoji", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None)],
        ]),
    )
    await callback.answer()


@dp.callback_query(BgRemoveStates.waiting_for_target, F.data.startswith("bg_target:"))
async def bg_remove_run(callback: types.CallbackQuery, state: FSMContext):
    target_type = callback.data.split(":", 1)[1]
    data = await state.get_data()
    src_p = data.get("bg_src")
    temp_dir = data.get("fx_temp_dir")
    outline = data.get("bg_outline", "white")
    wait_m = await callback.message.answer("✂️ Removing background with local AI...")
    await callback.answer()
    try:
        out_path = await asyncio.to_thread(
            remove_bg_and_style, src_p, temp_dir, outline=outline, custom_emoji=(target_type == "custom_emoji")
        )
        await wait_m.delete()
        await callback.message.answer_sticker(FSInputFile(out_path))
        await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type=target_type)
        await state.set_state(TextStickerStates.ready_to_save)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📦 Save to New Pack", "txt_save_new", STYLE_SUCCESS)],
            [make_button("➕ Add to My Last Pack", "txt_save_last", STYLE_PRIMARY)],
            [make_button("🏠 Menu", "back_panel", STYLE_PRIMARY)],
        ])
        await callback.message.answer("✨ AI Cutout ready! Save it to a pack?", reply_markup=kb)
    except Exception as exc:
        await wait_m.edit_text(f"❌ AI Background Removal failed:\n{str(exc)[:400]}")


# ====================================================================
# EXTRA FEATURE 5: EMOJI GRID MOSAIC (2x2 & 3x3 GIANT EMOJI ART)
# ====================================================================
@dp.callback_query(F.data == "menu_emoji_grid")
async def menu_emoji_grid(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(EmojiGridStates.waiting_for_media)
    await callback.message.answer(
        "🧩 <b>HD Emoji Grid Mosaic (2×2 or 3×3)</b>\n\n"
        "Send <b>1 photo or short video/GIF</b> — I'll slice it into a synchronized <b>2×2 (4 emojis)</b> "
        "or <b>3×3 (9 emojis)</b> HD Custom Emoji pack so detailed artwork looks razor-sharp in Telegram chats!",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(EmojiGridStates.waiting_for_media, F.photo | F.video | F.animation | F.document)
async def emoji_grid_receive(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    try:
        path, kind = await save_message_media(message, temp_dir)
        if kind not in {"static", "video"}:
            raise ValueError("Send a photo, video, or GIF.")
        cfg = await get_bot_config()
        if cfg.get("nsfw_guard", True) and not await is_staff(message.from_user.id, message.from_user.username):
            flagged, reason = await is_media_nsfw(path, temp_dir)
            if flagged:
                await record_nsfw_strike(message.from_user, f"emoji_grid: {reason}")
                shutil.rmtree(temp_dir, ignore_errors=True)
                await message.answer("🚫 Blocked: NSFW content is not allowed.")
                await state.clear()
                return
        await state.update_data(grid_src=path, grid_kind=kind, temp_dir=temp_dir)
        await state.set_state(EmojiGridStates.waiting_for_grid_size)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("🔲 2×2 Grid (4 Emojis — 200×200 HD)", "grid_sz:2", STYLE_PRIMARY)],
            [make_button("🔳 3×3 Grid (9 Emojis — 300×300 Ultra HD)", "grid_sz:3", STYLE_SUCCESS)],
            [make_button("❌ Cancel", "cancel_operation", STYLE_DANGER)],
        ])
        await message.answer("📐 Choose your Emoji Mosaic grid size:", reply_markup=kb)
    except Exception as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        await message.answer(f"❌ {str(exc)[:300]}")


@dp.callback_query(EmojiGridStates.waiting_for_grid_size, F.data.startswith("grid_sz:"))
async def emoji_grid_size(callback: types.CallbackQuery, state: FSMContext):
    grid_n = int(callback.data.split(":", 1)[1])
    await state.update_data(grid_n=grid_n)
    await state.set_state(EmojiGridStates.waiting_for_title)
    await callback.message.answer(
        f"📝 Send a name for your <b>{grid_n}×{grid_n} Emoji Mosaic</b> pack (saved as <b>name{html.escape(TITLE_SUFFIX)}</b>):",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(EmojiGridStates.waiting_for_title, F.text)
async def emoji_grid_build(message: types.Message, state: FSMContext):
    raw = strip_brand(message.text)
    if not raw or len(raw) > MAX_USER_TITLE:
        await message.answer(f"❌ Keep the pack name between 1 and {MAX_USER_TITLE} characters.")
        return
    data = await state.get_data()
    src_p = data.get("grid_src")
    kind = data.get("grid_kind", "static")
    grid_n = int(data.get("grid_n", 3))
    temp_dir = data.get("temp_dir") or tempfile.mkdtemp(prefix="elite_creator_")
    status = await message.answer(f"🧩 Slicing into {grid_n}×{grid_n} ({grid_n * grid_n} HD emojis)...")

    try:
        if kind == "video":
            tile_paths = await slice_video_to_emoji_grid(src_p, temp_dir, grid_n=grid_n)
            fmt = StickerFormat.VIDEO
        else:
            tile_paths = await asyncio.to_thread(slice_image_to_emoji_grid, src_p, temp_dir, grid_n)
            fmt = StickerFormat.STATIC

        inputs = [
            InputSticker(sticker=FSInputFile(p), format=fmt, emoji_list=[DEFAULT_EMOJI])
            for p in tile_paths
        ]
        bot_info = await tg_call(bot.get_me)
        title = brand_title(raw)
        pack_name = None
        for _ in range(5):
            candidate = make_short_name(raw, bot_info.username)
            try:
                await tg_call(lambda n=candidate: bot.create_new_sticker_set(
                    user_id=message.from_user.id,
                    name=n,
                    title=title,
                    stickers=inputs,
                    sticker_type="custom_emoji",
                    needs_repainting=False,
                ))
                pack_name = candidate
                break
            except TelegramBadRequest as exc:
                if "SHORT_NAME_OCCUPIED" in str(exc).upper():
                    continue
                raise
        if not pack_name:
            raise ValueError("Could not allocate a pack link name.")

        real = await tg_call(lambda: bot.get_sticker_set(name=pack_name))
        now = int(time.time())
        await packs_col.update_one(
            {"name": pack_name},
            {"$set": {"name": pack_name, "title": title, "user_id": message.from_user.id, "sticker_type": "custom_emoji", "count": len(real.stickers), "updated_at": now}, "$setOnInsert": {"created_at": now}},
            upsert=True,
        )
        asyncio.create_task(post_to_channel(real.stickers, pack_name, title, "custom_emoji"))

        url = pack_url_for(pack_name, "custom_emoji")
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button(f"💎 Open {grid_n}×{grid_n} Mosaic Pack", url=url, style=STYLE_SUCCESS)],
            [make_button("🏠 Menu", "back_panel", STYLE_PRIMARY)],
        ])
        await status.edit_text(
            f"🎉 <b>{grid_n}×{grid_n} HD EMOJI MOSAIC READY!</b>\n\n"
            f"📦 Title: <b>{html.escape(title)}</b>\n"
            f"🧩 Tiles: <b>{len(real.stickers)}</b> ({grid_n} per row)\n"
            f"🔗 {url}\n\n"
            f"💡 <i>Add the pack, then send {grid_n} emojis per line to display the giant HD art in any chat!</i>",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=kb,
        )
    except Exception as exc:
        logger.exception("Emoji grid build failed")
        await status.edit_text(f"❌ Mosaic failed:\n{str(exc)[:500]}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        await state.clear()


# ====================================================================
# EXTRA FEATURE 6: CHAT QUOTE STICKER MAKER (/q + MENU)
# ====================================================================
async def _make_quote_for_message(target_msg: types.Message, reply_to: types.Message, state: FSMContext):
    text = (target_msg.text or target_msg.caption or "").strip()
    if not text:
        await reply_to.answer("❌ That message has no text to quote.")
        return
    cfg = await get_bot_config()
    if cfg.get("nsfw_guard", True) and not await is_staff(reply_to.from_user.id, reply_to.from_user.username):
        bad = has_nsfw_keywords(text)
        if bad:
            await record_nsfw_strike(reply_to.from_user, f"quote: {bad}")
            await reply_to.answer("🚫 Blocked: NSFW quote text is not allowed.")
            return

    sender = target_msg.forward_from or target_msg.from_user
    author_name = (
        target_msg.forward_sender_name
        or (sender.full_name if sender else "Anonymous")
    )
    temp_dir = tempfile.mkdtemp(prefix="txt_sticker_")
    avatar_path = None
    if sender:
        try:
            photos = await bot.get_user_profile_photos(sender.id, limit=1)
            if photos.total_count > 0 and photos.photos:
                fid = photos.photos[0][-1].file_id
                avatar_path = os.path.join(temp_dir, "avatar.jpg")
                await download_telegram_file(fid, avatar_path)
        except Exception:
            avatar_path = None

    out_path = await asyncio.to_thread(render_quote_sticker, author_name, text, temp_dir, avatar_path)
    await reply_to.answer_sticker(FSInputFile(out_path))
    await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type="regular")
    await state.set_state(TextStickerStates.ready_to_save)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_button("📦 Save to New Pack", "txt_save_new", STYLE_SUCCESS)],
        [make_button("➕ Add to My Last Pack", "txt_save_last", STYLE_PRIMARY)],
        [make_button("🏠 Menu", "back_panel", STYLE_PRIMARY)],
    ])
    await reply_to.answer("💬 Quote sticker ready! Save it to a pack?", reply_markup=kb)


@dp.callback_query(F.data == "menu_quote_sticker")
async def menu_quote_sticker(callback: types.CallbackQuery, state: FSMContext):
    if not await guard_access(callback):
        return
    await _cleanup_state_temp(state)
    await state.set_state(QuoteStates.waiting_for_message)
    await callback.message.answer(
        "💬 <b>Chat Quote Sticker Maker</b>\n\n"
        "Forward any message from a friend (or type a quote) and I'll turn it into a sleek Telegram quote sticker!\n"
        "💡 <i>You can also reply <code>/q</code> to any message directly.</i>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(QuoteStates.waiting_for_message)
async def quote_receive_msg(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    await _make_quote_for_message(message, message, state)


@dp.message(Command("q", "quote"))
async def cmd_quote(message: types.Message, state: FSMContext):
    if not await guard_access(message):
        return
    target = message.reply_to_message or message
    if target == message:
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await message.answer("Reply to any message with <code>/q</code>, or send <code>/q your text</code>.", parse_mode="HTML")
            return
        # Temporarily clone text cleanly
        temp_dir = tempfile.mkdtemp(prefix="txt_sticker_")
        out_path = await asyncio.to_thread(render_quote_sticker, message.from_user.full_name, parts[1], temp_dir, None)
        await message.answer_sticker(FSInputFile(out_path))
        await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type="regular")
        await state.set_state(TextStickerStates.ready_to_save)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [make_button("📦 Save to New Pack", "txt_save_new", STYLE_SUCCESS)],
            [make_button("➕ Add to My Last Pack", "txt_save_last", STYLE_PRIMARY)],
        ])
        await message.answer("💬 Quote sticker ready!", reply_markup=kb)
        return
    await _make_quote_for_message(target, message, state)


# ====================================================================
# EXTRA FEATURE 7: VIRAL REFERRAL LINK & TOP CREATORS LEADERBOARD
# ====================================================================
async def _send_referral_dashboard(target: types.Message | types.CallbackQuery):
    u = target.from_user
    send_fn = target.message.answer if isinstance(target, types.CallbackQuery) else target.answer
    bot_info = await tg_call(bot.get_me)
    doc = await users_col.find_one({"user_id": u.id}) or {}
    my_refs = int(doc.get("referrals", 0))
    my_packs = await packs_col.count_documents({"user_id": u.id})
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{u.id}"
    share_msg = quote_plus("Make HD Telegram Stickers, Custom Emojis, AI Cutouts, 3x3 Emoji Grids & Quote Stickers for FREE! 👇")
    share_url = f"https://t.me/share/url?url={quote_plus(ref_link)}&text={share_msg}"

    # Top creators leaderboard
    pipeline = [
        {"$group": {"_id": "$user_id", "packs": {"$sum": 1}}},
        {"$sort": {"packs": -1}},
        {"$limit": 5},
    ]
    top_rows = await packs_col.aggregate(pipeline).to_list(length=5)
    lb_lines = []
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    for i, row in enumerate(top_rows):
        uinfo = await users_col.find_one({"user_id": row["_id"]}, {"username": 1, "full_name": 1}) or {}
        label = f"@{uinfo['username']}" if uinfo.get("username") else (uinfo.get("full_name") or f"User {row['_id']}")
        lb_lines.append(f"{medals[i]} <b>{html.escape(label)}</b> — {row['packs']} packs")
    lb_text = "\n".join(lb_lines) if lb_lines else "• Be the first on the leaderboard!"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_button("📤 Share Bot with Friends", url=share_url, style=STYLE_SUCCESS)],
        [make_button("📢 Join Channel", url=FORCE_JOIN_LINK, style=STYLE_PRIMARY)],
        [make_button("🏠 Menu", "back_panel", STYLE_PRIMARY)],
    ])
    await send_fn(
        "🎁 <b>Invite Friends &amp; Top Creators</b>\n\n"
        f"📦 Your packs created: <b>{my_packs}</b>\n"
        f"👥 Friends invited: <b>{my_refs}</b>\n\n"
        f"🔗 <b>Your Invite Link:</b>\n<code>{ref_link}</code>\n\n"
        f"🏆 <b>Top Pack Creators:</b>\n{lb_text}",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=kb,
    )


@dp.callback_query(F.data == "menu_referrals")
async def cb_menu_referrals(callback: types.CallbackQuery):
    if not await guard_access(callback):
        return
    await _send_referral_dashboard(callback)
    await callback.answer()


@dp.message(Command("top", "invite"))
async def cmd_top(message: types.Message):
    if not await guard_access(message):
        return
    await _send_referral_dashboard(message)



# ====================================================================
# AUTOPILOT PINTEREST + REDDIT + GIF AUTO-STICKER ENGINE (24/7)
# ====================================================================
# Each theme: (Pack Base Title, Source Mode: "pinterest"|"reddit"|"gif", Query/Subreddit, Emoji)
AUTOPILOT_THEMES = [
    ("Cute Baby Reactions", "mixed", "cute baby reaction", "👶"),
    ("Cute Korean Babies", "mixed", "cute korean baby", "🍼"),
    ("Mahabharat Memes", "pinterest", "mahabharat ramayan funny hindi meme", "🙏"),
    ("Desi Hindi Memes", "pinterest", "funny hindi reaction meme sticker", "😂"),
    ("Cute Couple Aesthetic", "mixed", "cute couple romantic hug", "💖"),
    ("Bike & Travel Couple", "mixed", "couple bike sunset aesthetic", "🏍️"),
    ("Shinchan & Cartoons", "mixed", "shinchan cute aesthetic", "✨"),
    ("Ghibli Cozy Art", "pinterest", "studio ghibli cozy aesthetic art", "🌿"),
    ("Anime Couple Love", "mixed", "anime cute couple romantic", "💕"),
    ("Desi Cat Memes", "mixed", "funny cute cat meme", "🐱"),
    ("Cute Cats & Kittens", "mixed", "cute cat kitten", "🐾"),
    ("Cute Puppies & Pets", "mixed", "cute puppy dog", "🐶"),
    ("Aesthetic Quotes", "pinterest", "aesthetic life quote wallpaper", "🌸"),
    ("Wedding & Traditional", "pinterest", "indian wedding couple aesthetic art", "💍"),
    ("Aesthetic Vibes", "pinterest", "aesthetic cozy sunset vibe", "🌷"),
    ("Cricket Attitude", "mixed", "cricket celebration attitude", "🏏"),
    ("Wholesome Love", "mixed", "cute heart love hug", "❤️"),
    ("Anime Hugs & Smiles", "mixed", "anime hug smile", "🤗"),
    ("Desi Meme Templates", "reddit", "DesiMemeTemplates", "🤣"),
    ("Wholesome Memes", "reddit", "wholesomememes", "🥹"),
    ("Couple Romantic Vid", "mixed", "cute couple romantic kiss hug", "💑"),
    ("Girls Dance Aesthetic", "mixed", "cute girl dancing aesthetic", "💃"),
    ("Boys Aesthetic Vid", "mixed", "aesthetic boy cool vibe", "🕺"),
    ("K-Pop Dance Cute", "mixed", "kpop girl cute dance", "🎶"),
    ("Girls Aesthetic PFP", "pinterest", "cute girl aesthetic portrait pfp", "🎀"),
    ("Boys Aesthetic PFP", "pinterest", "aesthetic boy portrait moody pfp", "🖤"),
]

async def get_all_autopilot_themes() -> list[tuple[str, str, str, str]]:
    doc = await settings_col.find_one({"_id": "autopilot_custom_themes"}) or {}
    custom = [tuple(x) for x in doc.get("themes", []) if len(x) == 4]
    return list(AUTOPILOT_THEMES) + custom


_AUTOPILOT_RUNNING = False


_JUNK_IMAGE_WORDS = (
    "youtube", "ytimg", "top-10", "top10", "top-9", "streaming", "watch-online",
    "download-site", "tier-list", "gogoanime", "crunchyroll", "vrv", "netflix",
    "banner", "logo", "favicon", "website", "screenshot", "chart", "ranking",
    "seasonal-guide", "list-of", "best-anime", "sites-to-watch", "tiktok.com", "fbsbx.com",
)


def _is_junk_image_url(url: str) -> bool:
    low = (url or "").lower()
    if any(bad in low for bad in (".svg", ".ico", "base64")):
        return True
    return any(w in low for w in _JUNK_IMAGE_WORDS)


async def fetch_bing_safe_images(query: str, limit: int = 60, prefer_pinterest: bool = True) -> list[dict]:
    """Fetch high-res SFW Pinterest pins via Bing Images Async (adlt=strict), blocking blog/streaming junk."""
    pin_results: list[dict] = []
    other_results: list[dict] = []
    seen: set[str] = set()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    q_full = f"site:pinterest.com {query}" if prefer_pinterest else query
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            for offset in (0, 35, 70):
                if len(pin_results) >= limit:
                    break
                url = (
                    f"https://www.bing.com/images/async?q={quote_plus(q_full)}"
                    f"&first={offset}&count=45&adlt=strict&qft=+filterui:imagesize-medium"
                )
                async with session.get(url) as resp:
                    if resp.status != 200:
                        continue
                    raw = await resp.text()
                    murls = re.findall(r'murl&quot;:&quot;(https?://[^&"]+?)&quot;', raw)
                    if not murls:
                        murls = re.findall(r'"murl":"(https?://[^"]+?)"', raw)
                    for img_url in murls:
                        img_url = img_url.replace("\\/", "/")
                        if img_url in seen or _is_junk_image_url(img_url):
                            continue
                        seen.add(img_url)
                        entry = {"url": img_url, "title": query, "kind": "static"}
                        if "pinimg.com" in img_url.lower():
                            pin_results.append(entry)
                        else:
                            other_results.append(entry)
    except Exception as exc:
        logger.warning("Bing SafeSearch fetch failed for %r: %s", query, exc)
    # Strongly prioritize genuine Pinterest pins (i.pinimg.com) first!
    combined = pin_results + other_results
    return combined[:limit]


async def fetch_ddg_safe_images(query: str, limit: int = 50) -> list[dict]:
    """Fetch SFW images via DuckDuckGo Images (SafeSearch p=1) as secondary source."""
    results: list[dict] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://duckduckgo.com/",
    }
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(f"https://duckduckgo.com/?q={quote_plus(query)}&iax=images&ia=images") as r1:
                txt = await r1.text()
            m = re.search(r'vqd=([\d-]+)&', txt) or re.search(r'vqd="([^"]+)"', txt) or re.search(r"vqd='([^']+)'", txt)
            if not m:
                return []
            vqd = m.group(1)
            api = f"https://duckduckgo.com/i.js?l=us-en&o=json&q={quote_plus(query)}&vqd={quote_plus(vqd)}&f=,,,&p=1"
            async with session.get(api) as r2:
                if r2.status != 200:
                    return []
                data = await r2.json(content_type=None)
                for item in data.get("results", []):
                    u = item.get("image")
                    if u and not any(bad in u.lower() for bad in (".svg", ".ico")):
                        results.append({"url": u, "title": item.get("title") or query, "kind": "static"})
                        if len(results) >= limit:
                            break
    except Exception as exc:
        logger.warning("DDG SafeSearch fetch failed for %r: %s", query, exc)
    return results


def _load_pinterest_cookies() -> list[dict]:
    """Load Pinterest cookies from pinterest_cookies.json (supports Cookie-Editor JSON or Netscape cookies.txt)."""
    if not os.path.isfile(PINTEREST_COOKIES_PATH):
        return []
    try:
        with open(PINTEREST_COOKIES_PATH, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read().strip()
        if not raw:
            return []
        if raw.startswith("[") or raw.startswith("{"):
            data = json.loads(raw)
            if isinstance(data, dict) and "cookies" in data:
                data = data["cookies"]
            if isinstance(data, list):
                return [c for c in data if isinstance(c, dict) and c.get("name") and c.get("value")]
            return []
        # Parse Netscape cookies.txt
        cookies = []
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                cookies.append({
                    "domain": parts[0],
                    "path": parts[2],
                    "secure": parts[3].upper() == "TRUE",
                    "name": parts[5],
                    "value": parts[6],
                })
        return cookies
    except Exception as exc:
        logger.warning("Failed to parse %s: %s", PINTEREST_COOKIES_PATH, exc)
        return []


def _make_pinterest_client():
    """Build a pinterest-dl API client authenticated with pinterest_cookies.json if present."""
    if _PinterestDL is None:
        return None
    client = _PinterestDL.with_api()
    cookies = _load_pinterest_cookies()
    if cookies:
        if hasattr(client, "with_cookies"):
            client = client.with_cookies(cookies)
        elif hasattr(client, "with_cookies_path"):
            client = client.with_cookies_path(PINTEREST_COOKIES_PATH)
    return client


def _find_video_url_in_obj(obj) -> str | None:
    """Recursively inspect a PinterestMedia object / dict for any .m3u8 or .mp4 video stream URL."""
    if obj is None:
        return None
    if isinstance(obj, str):
        low = obj.lower()
        if any(k in low for k in (".m3u8", ".mp4", "/videos/")):
            return obj
        return None
    if isinstance(obj, dict):
        # Prefer mp4 over m3u8 if both exist
        mp4_cand = None
        m3u8_cand = None
        for k, v in obj.items():
            found = _find_video_url_in_obj(v)
            if found:
                if ".mp4" in found.lower():
                    mp4_cand = mp4_cand or found
                else:
                    m3u8_cand = m3u8_cand or found
        return mp4_cand or m3u8_cand
    if isinstance(obj, (list, tuple)):
        for v in obj:
            found = _find_video_url_in_obj(v)
            if found:
                return found
        return None
    # Object attributes (PinterestMedia, MediaStream, etc.)
    for attr in ("video_url", "media_stream", "video", "url", "streams"):
        if hasattr(obj, attr):
            found = _find_video_url_in_obj(getattr(obj, attr))
            if found:
                return found
    if hasattr(obj, "to_dict"):
        try:
            return _find_video_url_in_obj(obj.to_dict())
        except Exception:
            pass
    return None


def _extract_pdl_items(items, fallback_title: str) -> list[dict]:
    out: list[dict] = []
    for it in items or []:
        vurl = _find_video_url_in_obj(it)
        if vurl:
            u = str(vurl)
            kind = "video"
        else:
            u = getattr(it, "src", None) or (it.get("src") if isinstance(it, dict) else None)
            kind = "static"
        if not u or _is_junk_image_url(str(u)):
            continue
        title = getattr(it, "alt", None) or (it.get("alt") if isinstance(it, dict) else None) or fallback_title
        pin_id = getattr(it, "id", None) or (it.get("id") if isinstance(it, dict) else None)
        origin = getattr(it, "origin", None) or (f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else "")
        out.append({"url": str(u), "title": str(title), "kind": kind, "origin": str(origin)})
    return out


def _pinterest_dl_search_sync(query: str, limit: int = 60) -> list[dict]:
    """Fetch genuine Pinterest pins (images & videos) via pinterest-dl API (with cookies if uploaded)."""
    client = _make_pinterest_client()
    if client is None:
        return []
    try:
        import inspect
        sig = inspect.signature(client.search)
        kw = {"query": query, "num": limit}
        if "download_streams" in sig.parameters:
            kw["download_streams"] = True
        items = client.search(**kw)
        out = _extract_pdl_items(items, query)
        v_cnt = sum(1 for x in out if x["kind"] == "video")
        logger.info("pinterest-dl search %r -> %d items (%d video, cookies=%s)", query, len(out), v_cnt, bool(_load_pinterest_cookies()))
        return out
    except Exception as exc:
        logger.warning("pinterest-dl search failed for %r: %s", query, exc)
        return []


def _resolve_short_url_sync(url: str) -> str:
    """Resolve pin.it short links to their full pinterest.com board/pin URL."""
    if "pin.it/" not in (url or "").lower():
        return url
    try:
        import urllib.request
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            return resp.geturl() or url
    except Exception:
        return url


def _pinterest_dl_scrape_url_sync(url: str, limit: int = 80) -> list[dict]:
    """Scrape a Pinterest board or pin URL (BOTH static images AND HLS/MP4 videos!) via pinterest-dl."""
    client = _make_pinterest_client()
    if client is None:
        return []
    resolved = _resolve_short_url_sync(url)
    try:
        import inspect
        sig = inspect.signature(client.scrape)
        kw = {"url": resolved, "num": limit}
        if "download_streams" in sig.parameters:
            kw["download_streams"] = True
        items = client.scrape(**kw)
        out = _extract_pdl_items(items, "My Pinterest")
        v_cnt = sum(1 for x in out if x["kind"] == "video")
        logger.info("pinterest-dl scrape %s -> %d items (%d video)", resolved[:70], len(out), v_cnt)
        return out
    except Exception as exc:
        logger.warning("pinterest-dl scrape failed for %s: %s", resolved[:70], exc)
        return []


def _ddgs_images_sync(query: str, limit: int = 60) -> list[dict]:
    """Fetch SFW images via ddgs (Bing + DuckDuckGo with VPS-friendly TLS)."""
    if _DDGS is None:
        return []
    out: list[dict] = []
    try:
        rows = _DDGS().images(query, safesearch="on", max_results=limit)
        for r in rows or []:
            u = r.get("image")
            if not u or _is_junk_image_url(u):
                continue
            out.append({"url": u, "title": r.get("title") or query, "kind": "static"})
    except Exception as exc:
        logger.warning("ddgs image search failed for %r: %s", query, exc)
    return out


async def fetch_pinterest_images(query: str, limit: int = 65) -> list[dict]:
    """3-tier high-yield Pinterest & SFW image fetcher:
    1) pinterest-dl API (pure Pinterest pins, zero blog junk)
    2) ddgs (Bing + DuckDuckGo SafeSearch, works from datacenter VPS IPs)
    3) Direct Bing Async SafeSearch fallback
    """
    combined: list[dict] = []
    seen: set[str] = set()

    def _extend(batch: list[dict]):
        for item in batch:
            u = item.get("url")
            if u and u not in seen and not _is_junk_image_url(u):
                seen.add(u)
                combined.append(item)
                if len(combined) >= limit:
                    return True
        return False

    # Tier 1: Real Pinterest API via pinterest-dl
    if _PinterestDL is not None:
        if _extend(await asyncio.to_thread(_pinterest_dl_search_sync, query, limit)):
            return combined

    # Tier 2: ddgs SafeSearch (preferring Pinterest pins first, then broad query)
    if _DDGS is not None and len(combined) < limit:
        _extend(await asyncio.to_thread(_ddgs_images_sync, f"{query} pinterest", limit))
        if len(combined) < 40:
            _extend(await asyncio.to_thread(_ddgs_images_sync, query, limit))

    # Tier 3: Direct Bing Async fallback (site:pinterest.com -> broad query)
    if len(combined) < 40:
        _extend(await fetch_bing_safe_images(query, limit=limit, prefer_pinterest=True))
    if len(combined) < 40:
        _extend(await fetch_bing_safe_images(query, limit=limit, prefer_pinterest=False))

    # Sort pure Pinterest pins (pinimg.com) to the top so packs look clean & aesthetic!
    combined.sort(key=lambda x: 0 if "pinimg.com" in x["url"].lower() else 1)
    return combined[:limit]


async def fetch_reddit_sfw_images(subreddit: str, limit: int = 60) -> list[dict]:
    """Fetch safe (over_18=False) meme/cute images from a public Reddit JSON feed."""
    results: list[dict] = []
    headers = {"User-Agent": "EliteStickerCreatorBot/2.0 (Telegram SFW Bot)"}
    url = f"https://www.reddit.com/r/{subreddit}/hot.json?limit=80"
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
                for child in (data.get("data") or {}).get("children", []):
                    post = child.get("data") or {}
                    if post.get("over_18") or post.get("stickied"):
                        continue
                    img_url = post.get("url_overridden_by_dest") or post.get("url") or ""
                    if not re.search(r"\.(?:jpg|jpeg|png|webp)$", img_url, re.IGNORECASE):
                        continue
                    results.append({
                        "url": img_url,
                        "title": post.get("title") or subreddit,
                        "kind": "static",
                    })
                    if len(results) >= limit:
                        break
    except Exception as exc:
        logger.warning("Reddit fetch failed for r/%s: %s", subreddit, exc)
    return results


async def autopilot_keyboard():
    cfg = await get_bot_config()
    on = cfg.get("autopilot_enabled", True)
    hrs = int(cfg.get("autopilot_hours", 6))
    psz = int(cfg.get("autopilot_pack_size", 40))
    bcount = await autopilot_boards_col.count_documents({})
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(f"🤖 Autopilot: {'ON ✅' if on else 'OFF ❌'}", "ap_toggle", STYLE_SUCCESS if on else STYLE_DANGER)],
        [
            make_button(f"⏱ Every {hrs}h", "ap_interval", STYLE_PRIMARY),
            make_button(f"📦 Size: {psz} stickers", "ap_packsize", STYLE_PRIMARY),
        ],
        [
            make_button(f"📌 My Boards ({bcount})", "ap_boards_list", STYLE_SUCCESS),
            make_button("➕ Add Board", "ap_set_board", STYLE_SUCCESS),
        ],
        [make_button("⚡ Run Next Saved Board / Category", "ap_run_now", STYLE_PRIMARY)],
        [
            make_button("🗂 Built-in Categories", "ap_pick_cat", STYLE_PRIMARY),
            make_button("➕ Add Search Cat", "ap_add_cat", STYLE_PRIMARY),
        ],
        [make_button(f"🍪 Pinterest Cookies: {'Loaded ✅' if _load_pinterest_cookies() else 'Not Set ❌'}", "ap_cookies", STYLE_SUCCESS if _load_pinterest_cookies() else STYLE_DANGER)],
        [make_button("⬅️ Back to Settings", "admin_settings_menu", STYLE_PRIMARY)],
    ])


async def _send_autopilot_menu(message: types.Message):
    cfg = await get_bot_config()
    meta = await settings_col.find_one({"_id": "autopilot_meta"}) or {}
    packs_made = int(meta.get("packs_created", 0))
    last_title = meta.get("last_title", "None yet")
    all_themes = await get_all_autopilot_themes()
    theme_idx = int(meta.get("theme_idx", 0)) % len(all_themes)
    next_theme, next_src, _, _ = all_themes[theme_idx]
    seen_cnt = await autopilot_seen_col.count_documents({})
    await message.answer(
        "🤖 <b>Autopilot Pinterest + Meme + Cute Pack Engine</b>\n\n"
        f"• Status: <b>{'Running ✅' if cfg.get('autopilot_enabled', True) else 'Paused ❌'}</b>\n"
        f"• Schedule: Every <b>{cfg.get('autopilot_hours', 6)} hour(s)</b>\n"
        f"• Pack size: <b>{cfg.get('autopilot_pack_size', 12)} stickers/pack</b>\n"
        f"• Sources: <b>Pinterest + Reddit SFW + Tenor/Giphy</b>\n"
        f"• Safety: <b>NSFW + Abuse + Harm Filter ON 🛡</b>\n"
        f"• Watermark: <b>Universal ({html.escape(cfg.get('watermark_text', BRAND_TAG))})</b>\n"
        f"• Auto-packs created: <b>{packs_made}</b>\n"
        f"• Unique items indexed: <b>{seen_cnt}</b>\n"
        f"• Last pack: <i>{html.escape(last_title)}</i>\n"
        f"• Next theme: <b>{html.escape(next_theme)}</b> ({next_src})",
        parse_mode="HTML",
        reply_markup=await autopilot_keyboard(),
    )


async def run_autopilot_once(
    manual_trigger: bool = False,
    forced_index: int | None = None,
    status_msg: types.Message | None = None,
    board_url: str | None = None,
    board_title: str | None = None,
) -> tuple[bool, str]:
    """Fetch fresh Pinterest/Board/Reddit/GIF items with LIVE progress bar, verify safety,
    stamp universal watermark, and build a crisp 30-50 sticker pack."""
    global _AUTOPILOT_RUNNING
    if _AUTOPILOT_RUNNING:
        return False, "Autopilot is already building a pack right now."
    _AUTOPILOT_RUNNING = True
    temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
    started_at = time.time()
    last_edit = 0.0

    async def _update_status(text: str, force: bool = False):
        nonlocal last_edit
        if status_msg is None:
            return
        now_t = time.time()
        if not force and (now_t - last_edit) < 2.0:
            return
        last_edit = now_t
        try:
            await status_msg.edit_text(text, parse_mode="HTML")
        except TelegramBadRequest:
            pass

    try:
        cfg = await get_bot_config()
        target_count = max(30, min(60, int(cfg.get("autopilot_pack_size", 35))))
        meta = await settings_col.find_one({"_id": "autopilot_meta"}) or {}
        all_themes = await get_all_autopilot_themes()
        pack_num = int(meta.get("packs_created", 0)) + 1

        saved_boards = await autopilot_boards_col.find({}).sort("created_at", 1).to_list(length=100)
        used_saved_board = False
        if board_url:
            theme_name = (board_title or "My Pinterest Picks").strip()
            mode = "board"
            query = board_url
            emoji_char = "✨"
            theme_idx = int(meta.get("theme_idx", 0)) % len(all_themes)
        elif forced_index is None and saved_boards:
            # Automatically rotate ONLY through your curated Pinterest boards!
            b_idx = int(meta.get("board_idx", 0)) % len(saved_boards)
            b_doc = saved_boards[b_idx]
            theme_name = b_doc.get("name") or "My Pinterest"
            mode = "board"
            query = b_doc["url"]
            emoji_char = b_doc.get("emoji") or "✨"
            theme_idx = int(meta.get("theme_idx", 0)) % len(all_themes)
            used_saved_board = True
        else:
            theme_idx = (forced_index if forced_index is not None else int(meta.get("theme_idx", 0))) % len(all_themes)
            theme_name, mode, query, emoji_char = all_themes[theme_idx]

        await _update_status(
            f"🔎 <b>Fetching {html.escape(theme_name)}</b> ({mode})...\n"
            f"Target: <b>{target_count}</b> stickers",
            force=True,
        )

        candidates: list[dict] = []
        if mode == "board":
            candidates = await asyncio.to_thread(_pinterest_dl_scrape_url_sync, query, max(220, target_count * 4))
        elif mode == "mixed":
            gifs, pins = await asyncio.gather(
                search_gifs_api(query, limit=target_count),
                fetch_pinterest_images(query, limit=target_count + 20),
            )
            vid_list = [{"url": g["media_url"], "title": g["title"], "kind": "video"} for g in gifs]
            max_len = max(len(vid_list), len(pins))
            for i in range(max_len):
                if i < len(vid_list):
                    candidates.append(vid_list[i])
                if i < len(pins):
                    candidates.append(pins[i])
        elif mode == "pinterest":
            candidates = await fetch_pinterest_images(query, limit=target_count * 2 + 20)
        elif mode == "reddit":
            candidates = await fetch_reddit_sfw_images(query, limit=target_count * 2 + 10)
            if len(candidates) < target_count:
                candidates.extend(await fetch_pinterest_images(theme_name, limit=target_count + 15))
        else:
            gifs = await search_gifs_api(query, limit=45)
            candidates = [{"url": g["media_url"], "title": g["title"], "kind": "video"} for g in gifs]
            if len(candidates) < target_count:
                candidates.extend(await fetch_pinterest_images(query, limit=target_count + 15))

        if not candidates:
            return False, f"No media returned for '{theme_name}' ({mode}). Check Pinterest cookies or try another category."

        fresh_candidates: list[dict] = []
        seen_local: set[str] = set()
        for item in candidates:
            murl = item.get("url")
            if not murl or murl in seen_local:
                continue
            if has_nsfw_keywords(f"{item.get('title', '')} {murl}"):
                continue
            if await autopilot_seen_col.find_one({"url": murl}):
                continue
            seen_local.add(murl)
            fresh_candidates.append(item)

        if not fresh_candidates:
            return False, f"All {len(candidates)} pins from '{theme_name}' were already used in earlier packs!"

        wm_text = cfg.get("watermark_text", WATERMARK_TEXT) if cfg.get("watermark_enabled", True) else None
        wm_style = cfg.get("watermark_style", WATERMARK_STYLE)

        prepared_stickers: list[InputSticker] = []
        used_urls: list[str] = []
        vid_ready = 0
        img_ready = 0
        skipped = 0
        ap_sem = asyncio.Semaphore(8)

        async def _report_prep(force: bool = False):
            elapsed = int(time.time() - started_at)
            await _update_status(
                f"🤖 <b>BUILDING: {html.escape(theme_name)}</b>\n\n"
                f"{progress_bar(len(prepared_stickers), target_count)}\n\n"
                f"✅ Ready: <b>{len(prepared_stickers)}/{target_count}</b> (🖼 {img_ready} | 🎬 {vid_ready})\n"
                f"🔎 Fresh pool: {len(fresh_candidates)} | ⏭ Skipped: {skipped}\n"
                f"⏱ Elapsed: {elapsed}s",
                force=force,
            )

        await _report_prep(force=True)

        async def _process_candidate(idx: int, item: dict):
            nonlocal vid_ready, img_ready, skipped
            if len(prepared_stickers) >= target_count:
                return
            murl = item["url"]
            kind = item.get("kind", "static")
            ext = (".mp4" if (".mp4" in murl.lower() or ".m3u8" in murl.lower()) else ".gif") if kind == "video" else (".png" if ".png" in murl.lower() else ".jpg")
            local_p = os.path.join(temp_dir, f"ap_{idx}_{time.time_ns()}{ext}")
            async with ap_sem:
                if len(prepared_stickers) >= target_count:
                    return
                try:
                    await _download_url_to_file(murl, local_p)
                    if os.path.getsize(local_p) < 2048:
                        skipped += 1
                        return
                    if cfg.get("nsfw_guard", True):
                        flagged, reason = await is_media_nsfw(local_p, temp_dir)
                        if flagged:
                            skipped += 1
                            await autopilot_seen_col.update_one(
                                {"url": murl}, {"$set": {"url": murl, "blocked": True, "ts": int(time.time())}}, upsert=True
                            )
                            return
                    if kind == "video":
                        out_p = await convert_video(
                            local_p, temp_dir, custom_emoji=False, wm_text=wm_text, wm_style=wm_style, square_crop=True
                        )
                        fmt = StickerFormat.VIDEO
                    else:
                        with Image.open(local_p) as _chk:
                            cw, ch = _chk.size
                        if min(cw, ch) < 220 or (cw / max(ch, 1)) > 1.85:
                            skipped += 1
                            return
                        rounded_p = await asyncio.to_thread(apply_photo_effect, local_p, temp_dir, "rounded", False)
                        out_p = await asyncio.to_thread(convert_image, rounded_p, temp_dir, False, wm_text, wm_style)
                        fmt = StickerFormat.STATIC

                    if len(prepared_stickers) >= target_count:
                        return
                    async with UPLOAD_SEMAPHORE:
                        uploaded = await tg_call(lambda p=out_p, f=fmt: bot.upload_sticker_file(
                            user_id=OWNER_ID, sticker=FSInputFile(p), sticker_format=f
                        ))
                    if len(prepared_stickers) < target_count:
                        prepared_stickers.append(
                            InputSticker(sticker=uploaded.file_id, format=fmt, emoji_list=[emoji_char])
                        )
                        used_urls.append(murl)
                        if kind == "video":
                            vid_ready += 1
                        else:
                            img_ready += 1
                        await _report_prep()
                except Exception as exc:
                    skipped += 1
                    logger.debug("Autopilot item skipped (%s): %s", murl[:40], exc)

        for w_start in range(0, len(fresh_candidates), 24):
            if len(prepared_stickers) >= target_count:
                break
            wave = fresh_candidates[w_start:w_start + 24]
            await asyncio.gather(*(_process_candidate(w_start + i, it) for i, it in enumerate(wave)))

        if len(prepared_stickers) < 5:
            return False, f"Only {len(prepared_stickers)} safe fresh items found for '{theme_name}'. Try another category or upload fresh cookies."

        await _update_status(
            f"🚀 <b>PUBLISHING PACK: {html.escape(theme_name)}</b>\n\n"
            f"Uploading {len(prepared_stickers)} stickers to Telegram...",
            force=True,
        )

        bot_info = await tg_call(bot.get_me)
        base_title = f"{theme_name} #{pack_num}"
        full_title = brand_title(base_title)
        first_batch = prepared_stickers[:CREATE_BATCH_SIZE]
        rest_batch = prepared_stickers[CREATE_BATCH_SIZE:]

        pack_name = None
        batch_ok = False
        for _ in range(5):
            cand = make_short_name(base_title, bot_info.username)
            try:
                await tg_call(lambda n=cand: bot.create_new_sticker_set(
                    user_id=OWNER_ID,
                    name=n,
                    title=full_title,
                    stickers=first_batch,
                    sticker_type="regular",
                ))
                pack_name = cand
                batch_ok = True
                break
            except TelegramBadRequest as exc:
                if "SHORT_NAME_OCCUPIED" in str(exc).upper():
                    continue
                logger.warning("Autopilot batch create rejected (%s), falling back to item-by-item", exc)
                break
            except Exception as exc:
                logger.warning("Autopilot batch create error (%s), falling back to item-by-item", exc)
                break

        if not batch_ok:
            # Item-by-item fallback so 1 bad video/image never aborts the entire pack!
            for idx_fb, inp_fb in enumerate(first_batch):
                try:
                    if pack_name is None:
                        for _ in range(5):
                            cand = make_short_name(base_title, bot_info.username)
                            try:
                                await tg_call(lambda n=cand, s=inp_fb: bot.create_new_sticker_set(
                                    user_id=OWNER_ID,
                                    name=n,
                                    title=full_title,
                                    stickers=[s],
                                    sticker_type="regular",
                                ))
                                pack_name = cand
                                break
                            except TelegramBadRequest as e2:
                                if "SHORT_NAME_OCCUPIED" in str(e2).upper():
                                    continue
                                raise
                    else:
                        await tg_call(lambda s=inp_fb: bot.add_sticker_to_set(
                            user_id=OWNER_ID, name=pack_name, sticker=s
                        ))
                except Exception as exc_fb:
                    logger.warning("Autopilot skipped bad sticker #%d: %s", idx_fb + 1, exc_fb)

        if not pack_name:
            return False, "Telegram rejected all prepared items in this batch. Try again."

        added_tg = len(first_batch)
        if rest_batch:
            add_sem = asyncio.Semaphore(ADD_CONCURRENCY)

            async def _ap_add(inp: InputSticker):
                nonlocal added_tg
                async with add_sem:
                    try:
                        await tg_call(lambda s=inp: bot.add_sticker_to_set(
                            user_id=OWNER_ID, name=pack_name, sticker=s
                        ))
                        added_tg += 1
                        await _update_status(
                            f"🚀 <b>PUBLISHING PACK: {html.escape(theme_name)}</b>\n\n"
                            f"{progress_bar(added_tg, len(prepared_stickers))}\n\n"
                            f"✅ Added to Telegram: <b>{added_tg}/{len(prepared_stickers)}</b>"
                        )
                    except Exception as exc:
                        logger.warning("Autopilot add_sticker failed: %s", exc)

            await asyncio.gather(*(_ap_add(s) for s in rest_batch))

        now = int(time.time())
        for u in used_urls:
            await autopilot_seen_col.update_one({"url": u}, {"$set": {"url": u, "pack": pack_name, "ts": now}}, upsert=True)

        real = await tg_call(lambda: bot.get_sticker_set(name=pack_name))
        await packs_col.update_one(
            {"name": pack_name},
            {"$set": {"name": pack_name, "title": full_title, "user_id": OWNER_ID, "sticker_type": "regular", "count": len(real.stickers), "autopilot": True, "updated_at": now}, "$setOnInsert": {"created_at": now}},
            upsert=True,
        )
        next_idx = theme_idx if (board_url or used_saved_board) else (theme_idx + 1) % len(all_themes)
        next_b_idx = (int(meta.get("board_idx", 0)) + 1) % max(len(saved_boards), 1) if used_saved_board else int(meta.get("board_idx", 0))
        await settings_col.update_one(
            {"_id": "autopilot_meta"},
            {"$set": {"theme_idx": next_idx, "board_idx": next_b_idx, "packs_created": pack_num, "last_title": full_title, "last_run": now}},
            upsert=True,
        )

        if real.stickers:
            asyncio.create_task(add_to_collection(random.choice(real.stickers), "regular"))
            asyncio.create_task(post_to_channel(real.stickers, pack_name, full_title, "regular"))

        elapsed = max(1, int(time.time() - started_at))
        url = pack_url_for(pack_name, "regular")
        if not manual_trigger:
            try:
                await bot.send_message(
                    OWNER_ID,
                    f"🤖 <b>Autopilot Created a Pack!</b>\n\n"
                    f"📦 <b>{html.escape(full_title)}</b> ({mode})\n"
                    f"📊 Stickers: <b>{len(real.stickers)}</b> (🖼 {img_ready} | 🎬 {vid_ready}) in {elapsed}s\n"
                    f"🔗 {url}",
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
        return True, (
            f"🎉 Created <b>{html.escape(full_title)}</b>!\n"
            f"📊 Stickers: <b>{len(real.stickers)}</b> (🖼 {img_ready} | 🎬 {vid_ready}) | ⏱ {elapsed}s\n"
            f"🔗 {url}"
        )
    except Exception as exc:
        logger.exception("Autopilot run failed")
        return False, f"Autopilot error: {str(exc)[:300]}"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        _AUTOPILOT_RUNNING = False


@dp.callback_query(F.data.startswith("ap_"))
async def autopilot_callbacks(callback: types.CallbackQuery, state: FSMContext):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("Owner access required.", show_alert=True)
        return
    cfg = await get_bot_config()
    action = callback.data.removeprefix("ap_")
    if action == "toggle":
        await update_bot_config(autopilot_enabled=not cfg.get("autopilot_enabled", True))
        try:
            await callback.message.edit_reply_markup(reply_markup=await autopilot_keyboard())
        except TelegramBadRequest:
            pass
        await callback.answer("✅ Autopilot updated!")
    elif action == "interval":
        options = [3, 6, 12, 24]
        cur = int(cfg.get("autopilot_hours", 6))
        nxt = options[(options.index(cur) + 1) % len(options)] if cur in options else 6
        await update_bot_config(autopilot_hours=nxt)
        try:
            await callback.message.edit_reply_markup(reply_markup=await autopilot_keyboard())
        except TelegramBadRequest:
            pass
        await callback.answer(f"⏱ Interval set to every {nxt} hours!")
    elif action == "packsize":
        sizes = [30, 40, 50]
        cur = int(cfg.get("autopilot_pack_size", 35))
        nxt = sizes[(sizes.index(cur) + 1) % len(sizes)] if cur in sizes else 35
        await update_bot_config(autopilot_pack_size=nxt)
        try:
            await callback.message.edit_reply_markup(reply_markup=await autopilot_keyboard())
        except TelegramBadRequest:
            pass
        await callback.answer(f"📦 Autopilot pack size set to {nxt} stickers!")
    elif action == "run_board":
        burl = cfg.get("pinterest_board_url") or DEFAULT_PINTEREST_BOARD
        await callback.answer("📌 Syncing your Pinterest board...")
        wait_m = await callback.message.answer(f"📌 Syncing your Pinterest board ({html.escape(burl)})...", parse_mode="HTML")
        ok, msg = await run_autopilot_once(manual_trigger=True, status_msg=wait_m, board_url=burl)
        await wait_m.edit_text(msg, parse_mode="HTML", disable_web_page_preview=True)
    elif action == "boards_list":
        boards = await autopilot_boards_col.find({}).sort("created_at", 1).to_list(length=50)
        if not boards:
            await callback.message.answer(
                "📌 <b>No Pinterest Boards Added Yet</b>\n\n"
                "Tap <b>➕ Add Board</b> and send:\n"
                "<code>Category Name | https://pin.it/...</code>\n\n"
                "Once you add boards, Autopilot will pull <b>40 fresh unique stickers</b> strictly from your boards with zero duplicates!",
                parse_mode="HTML",
                reply_markup=await autopilot_keyboard(),
            )
            await callback.answer()
            return
        rows = []
        for b in boards:
            bid = str(b["_id"])
            rows.append([
                make_button(f"⚡ {b['name'][:22]}", f"ap_bbuild:{bid}", STYLE_SUCCESS),
                make_button("🗑", f"ap_bdel:{bid}", STYLE_DANGER),
            ])
        rows.append([make_button("➕ Add Another Board", "ap_set_board", STYLE_PRIMARY)])
        rows.append([make_button("⬅️ Back", "cfg_autopilot_menu", STYLE_PRIMARY)])
        await callback.message.answer(
            f"📌 <b>Your Curated Pinterest Boards ({len(boards)})</b>\n\n"
            "Tap any board to build a <b>40-sticker pack</b> right now (never repeats the same image twice):",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await callback.answer()
    elif action.startswith("bbuild:"):
        from bson import ObjectId
        bid = action.split(":", 1)[1]
        bdoc = await autopilot_boards_col.find_one({"_id": ObjectId(bid)})
        if not bdoc:
            await callback.answer("Board not found.", show_alert=True)
            return
        await callback.answer(f"📌 Building {bdoc['name']}...")
        wait_m = await callback.message.answer(
            f"📌 Building <b>{html.escape(bdoc['name'])}</b> from your Pinterest board...", parse_mode="HTML"
        )
        ok, msg = await run_autopilot_once(
            manual_trigger=True, status_msg=wait_m, board_url=bdoc["url"], board_title=bdoc["name"]
        )
        await wait_m.edit_text(msg, parse_mode="HTML", disable_web_page_preview=True)
    elif action.startswith("bdel:"):
        from bson import ObjectId
        bid = action.split(":", 1)[1]
        await autopilot_boards_col.delete_one({"_id": ObjectId(bid)})
        await callback.answer("🗑 Board removed!", show_alert=True)
        await _send_autopilot_menu(callback.message)
    elif action == "set_board":
        await state.set_state(AdminStates.waiting_for_pin_board)
        await callback.message.answer(
            "➕ <b>Add a Curated Pinterest Board</b>\n\n"
            "Send in this format:\n"
            "<code>Category Name | https://pin.it/...</code>\n\n"
            "Example:\n"
            "<code>Cute Babies | https://pin.it/7G3h2CxjA</code>\n\n"
            "You can add as many boards as you want—Autopilot will take <b>40 fresh unique images</b> per pack and never pack the same image twice!",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
        await callback.answer()
    elif action == "run_now":
        await callback.answer("🚀 Starting Autopilot pack...")
        wait_m = await callback.message.answer("🤖 Autopilot is fetching from Pinterest/Reddit/GIFs, safety-scanning, watermarking & building your pack...")
        ok, msg = await run_autopilot_once(manual_trigger=True, status_msg=wait_m)
        await wait_m.edit_text(msg, parse_mode="HTML", disable_web_page_preview=True)
    elif action == "pick_cat":
        all_themes = await get_all_autopilot_themes()
        rows = []
        row = []
        for idx, (tname, _, _, emo) in enumerate(all_themes):
            row.append(make_button(f"{emo} {tname[:18]}", f"ap_cat:{idx}", STYLE_PRIMARY))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([make_button("⬅️ Back", "cfg_autopilot_menu", STYLE_DANGER)])
        await callback.message.answer(
            f"🗂 <b>Choose Any Category ({len(all_themes)} Available)</b>\nTap a category to build &amp; post its watermarked pack now:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await callback.answer()
    elif action.startswith("cat:"):
        cat_idx = int(action.split(":", 1)[1])
        all_themes = await get_all_autopilot_themes()
        tname = all_themes[cat_idx % len(all_themes)][0]
        await callback.answer(f"🚀 Building {tname}...")
        wait_m = await callback.message.answer(f"🤖 Building <b>{html.escape(tname)}</b> pack (safety-scanned + watermarked)...", parse_mode="HTML")
        ok, msg = await run_autopilot_once(manual_trigger=True, forced_index=cat_idx, status_msg=wait_m)
        await wait_m.edit_text(msg, parse_mode="HTML", disable_web_page_preview=True)
    elif action == "cookies":
        await state.set_state(AdminStates.waiting_for_pin_cookies)
        await callback.message.answer(
            "🍪 <b>Upload Pinterest Cookies (No API Needed!)</b>\n\n"
            "1. Open <b>pinterest.com</b> logged into your account (Chrome / Kiwi / Mises browser)\n"
            "2. Export cookies using <b>Cookie-Editor</b> (Export → JSON) or <b>Get cookies.txt</b>\n"
            "3. Send that <code>cookies.json</code> / <code>cookies.txt</code> file right here!\n\n"
            "Once uploaded, Autopilot &amp; Pinterest URL cloning will pull 100% genuine Pinterest images &amp; videos directly.",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
        await callback.answer()
    elif action == "add_cat":
        await state.set_state(AdminStates.waiting_for_ap_theme)
        await callback.message.answer(
            "➕ <b>Add a Custom Autopilot Category</b>\n\n"
            "Send in this format:\n<code>Pack Title | search keywords</code>\n\n"
            "Example:\n<code>Doraemon Cute | doraemon cute aesthetic wallpaper</code>",
            parse_mode="HTML",
            reply_markup=cancel_keyboard(),
        )
        await callback.answer()


@dp.message(AdminStates.waiting_for_ap_theme, F.text)
async def handle_add_ap_theme(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    if "|" not in message.text:
        await message.answer("❌ Use format: <code>Pack Title | search keywords</code>", parse_mode="HTML")
        return
    tname, query = [p.strip() for p in message.text.split("|", 1)]
    if not tname or not query:
        await message.answer("❌ Both title and search keywords are required.")
        return
    if has_nsfw_keywords(f"{tname} {query}"):
        await message.answer("🚫 Unsafe/NSFW category blocked.")
        await state.clear()
        return
    await settings_col.update_one(
        {"_id": "autopilot_custom_themes"},
        {"$push": {"themes": [tname[:30], "mixed", query[:80], "✨"]}},
        upsert=True,
    )
    await state.clear()
    await message.answer(
        f"✅ Added custom category <b>{html.escape(tname)}</b> (query: <code>{html.escape(query)}</code>)!",
        parse_mode="HTML",
        reply_markup=await autopilot_keyboard(),
    )


@dp.message(AdminStates.waiting_for_pin_cookies)
async def handle_upload_pin_cookies(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    try:
        if message.document:
            await download_telegram_file(message.document.file_id, PINTEREST_COOKIES_PATH)
        elif message.text:
            with open(PINTEREST_COOKIES_PATH, "w", encoding="utf-8") as f:
                f.write(message.text.strip())
        else:
            await message.answer("❌ Send a cookies.json / cookies.txt file or paste the JSON text.")
            return
        parsed = _load_pinterest_cookies()
        if not parsed:
            await message.answer("❌ Could not find valid cookies in that file. Export as JSON from Cookie-Editor and try again.")
            return
        await state.clear()
        await message.answer(
            f"✅ <b>Saved {len(parsed)} Pinterest cookies!</b>\n"
            "Autopilot and Pinterest link cloning will now use your authenticated Pinterest session.",
            parse_mode="HTML",
            reply_markup=await autopilot_keyboard(),
        )
    except Exception as exc:
        await message.answer(f"❌ Failed to save cookies: {str(exc)[:300]}")


@dp.message(AdminStates.waiting_for_pin_board, F.text)
async def handle_set_pin_board(message: types.Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        await state.clear()
        return
    raw_txt = message.text.strip()
    if "|" in raw_txt:
        bname, burl = [p.strip() for p in raw_txt.split("|", 1)]
    else:
        bname, burl = "My Pinterest", raw_txt
    m = re.search(r"https?://(?:[a-z0-9-]+\.)?(?:pinterest\.[a-z.]+|pin\.it)/\S+", burl, re.IGNORECASE)
    if not m:
        await message.answer(
            "❌ Send in format: <code>Category Name | https://pin.it/...</code>",
            parse_mode="HTML",
        )
        return
    clean_url = m.group(0).strip()
    bname = strip_brand(bname)[:32] or "My Pinterest"
    await autopilot_boards_col.insert_one({
        "name": bname,
        "url": clean_url,
        "emoji": "✨",
        "created_at": int(time.time()),
    })
    await update_bot_config(pinterest_board_url=clean_url)
    await state.clear()
    total_b = await autopilot_boards_col.count_documents({})
    await message.answer(
        f"✅ Added board <b>{html.escape(bname)}</b>!\n"
        f"🔗 <code>{html.escape(clean_url)}</code>\n"
        f"📌 Total saved boards: <b>{total_b}</b>",
        parse_mode="HTML",
        reply_markup=await autopilot_keyboard(),
    )


async def autopilot_background_loop():
    """Periodically creates fresh Pinterest/meme/cute watermarked sticker packs in the background."""
    await asyncio.sleep(60)
    while True:
        try:
            cfg = await get_bot_config()
            if cfg.get("autopilot_enabled", True):
                hours = max(1, int(cfg.get("autopilot_hours", 6)))
                meta = await settings_col.find_one({"_id": "autopilot_meta"}) or {}
                last_run = int(meta.get("last_run", 0))
                if time.time() - last_run >= hours * 3600:
                    ok, msg = await run_autopilot_once(manual_trigger=False)
                    logger.info("Autopilot cycle finished (ok=%s): %s", ok, msg)
        except Exception:
            logger.exception("Autopilot loop error")
        await asyncio.sleep(300)

# ====================================================================
# UTILITY COMMANDS (/channeltest, /collection)
# ====================================================================
async def _run_channel_test(message: types.Message):
    chat_id = normalize_channel_id(POST_CHANNEL)
    lines = [f"📡 POST_CHANNEL = {POST_CHANNEL!r}  →  {chat_id}"]
    try:
        chat = await bot.get_chat(chat_id)
        lines.append(f"✅ Found channel: {chat.title} (id {chat.id})")
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        can_post = getattr(member, "can_post_messages", None)
        lines.append(f"👤 Bot status: {member.status}, can post: {can_post}")
        await bot.send_message(chat.id, "✅ Test post from the sticker bot (you can delete this).")
        lines.append("✅ Test message posted. Channel posting works.")
    except Exception as exc:
        lines.append(f"❌ {str(exc)[:500]}")
    await message.answer("\n".join(lines))


@dp.message(Command("channeltest"))
async def cmd_channeltest(message: types.Message):
    if not await is_staff(message.from_user.id, message.from_user.username):
        return
    await _run_channel_test(message)


@dp.message(Command("collection"))
async def cmd_collection(message: types.Message):
    if not await guard_access(message):
        return
    lines = []
    for sticker_type in ("regular", "custom_emoji"):
        doc = await settings_col.find_one({"_id": f"collection_{sticker_type}"})
        for name in (doc or {}).get("all_names", []):
            lines.append(f"🔗 {pack_url_for(name, sticker_type)}")
    if not lines:
        await message.answer("No collection pack yet. It starts with the first pack someone creates.")
        return
    await message.answer(f"🗂 {COLLECTION_TITLE}{TITLE_SUFFIX}\n\n" + "\n".join(lines), disable_web_page_preview=True)


@dp.message(Command("ping"))
async def cmd_ping(message: types.Message):
    started = time.perf_counter()
    sent = await message.answer("🏓 <b>Pong!</b>\n⚡ Checking response...", parse_mode="HTML")
    elapsed = (time.perf_counter() - started) * 1000
    await sent.edit_text(f"🏓 <b>Pong!</b>\n⚡ Response time: <b>{elapsed:.0f} ms</b>", parse_mode="HTML")


# ====================================================================
# FALLBACK SHORTCUT
# ====================================================================
@dp.message()
async def fallback(message: types.Message, state: FSMContext):
    if not message.from_user:
        return
    if not await guard_access(message):
        return
    if message.sticker or re.search(r"t\.me/(?:addstickers|addemoji)/", message.text or ""):
        await state.clear()
        await state.set_state(CloneStates.waiting_for_sticker)
        await process_first_source(message, state)
        return
    role = await get_role(message.from_user.id, message.from_user.username)
    await message.answer(
        "✨ Use /start to open the menu.\n"
        "• Send any sticker or pack link to clone immediately\n"
        "• Use /panel for Owner/Admin management\n"
        "• Use /emojiid as a reply to extract Custom Emoji IDs\n"
        "• Use /collection to view All Packs",
        reply_markup=home_keyboard(role),
    )


# ====================================================================
# BACKGROUND TEMP CLEANER & MAIN ENTRYPOINT
# ====================================================================
async def periodic_temp_cleaner():
    while True:
        await asyncio.sleep(1800)
        removed, reclaimed = cleanup_stale_temp_dirs(max_age_seconds=1800)
        if removed:
            logger.info("Auto-cleaned %d temp dirs (%.2f MB)", removed, reclaimed / (1024 * 1024))


async def main():
    logger.info("Starting Elite Sticker & Emoji Creator...")
    try:
        await mongo_client.admin.command("ping")
        logger.info("MongoDB connected (%s).", DB_NAME)
    except Exception:
        logger.exception("MongoDB connection failed.")
        raise

    if not FFMPEG:
        logger.warning("FFmpeg not found! Install via: sudo apt-get install -y ffmpeg")

    if _NudeDetector is not None:
        asyncio.create_task(asyncio.to_thread(_get_nude_detector))
    if _rembg_new_session is not None:
        asyncio.create_task(asyncio.to_thread(_get_rembg_session))
    else:
        logger.warning("nudenet not installed — visual NSFW scanning disabled (keyword filter active). Run: pip install nudenet")
    cleaner_task = asyncio.create_task(periodic_temp_cleaner())
    autopilot_task = asyncio.create_task(autopilot_background_loop())
    try:
        await dp.start_polling(bot)
    finally:
        cleaner_task.cancel()
        autopilot_task.cancel()
        await bot.session.close()
        mongo_client.close()


if __name__ == "__main__":
    asyncio.run(main())
