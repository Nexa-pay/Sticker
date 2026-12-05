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
)
from motor.motor_asyncio import AsyncIOMotorClient

import gzip
import json
import textwrap
import zipfile
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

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

# NSFW Shield defaults (local AI via NudeNet + keyword filter + auto-ban on 3 strikes)
NSFW_GUARD_ENABLED = os.getenv("NSFW_GUARD_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
NSFW_THRESHOLD = float(os.getenv("NSFW_THRESHOLD", "0.55"))
NSFW_AUTO_BAN_STRIKES = int(os.getenv("NSFW_AUTO_BAN_STRIKES", "3"))

try:
    from nudenet import NudeDetector as _NudeDetector
except ImportError:
    _NudeDetector = None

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
VIDEO_SEMAPHORE = asyncio.Semaphore(3)
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(8)
UPLOAD_SEMAPHORE = asyncio.Semaphore(6)
ADD_CONCURRENCY = 6
CREATE_BATCH_SIZE = 20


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
    r"nsfw|porn|porno|xxx|hentai|nude|nudes|naked|boobs|tits|pussy|dick|cock|penis|vagina|"
    r"cum|jizz|blowjob|handjob|milf|bdsm|fetish|ecchi|r18|18\+|onlyfans|sex|sexy\s*nude|"
    r"fuck|fucking|anal|orgasm|erotic|lewd|ahegao|rule34|r34|yiff|futa|chut|lund|randi|chudai"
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
def convert_image(input_path: str, output_dir: str, custom_emoji: bool = False, wm_text: str | None = None, wm_style: str = 'top_left') -> str:
    """Convert an image into a crisp Telegram-compliant WebP sticker or 100x100 custom emoji."""
    os.makedirs(output_dir, exist_ok=True)
    target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
    output_path = os.path.join(output_dir, f"converted_{time.time_ns()}.webp")

    try:
        with Image.open(input_path) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")

            if custom_emoji:
                # High-quality Lanczos resize for 100x100 custom emoji
                image.thumbnail((target, target), Image.Resampling.LANCZOS)
                # Subtle unsharp mask preserves fine detail at 100x100
                image = image.filter(ImageFilter.UnsharpMask(radius=0.8, percent=85, threshold=2))
            else:
                image.thumbnail((target, target), Image.Resampling.LANCZOS)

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
                    # Try lossless WebP first for razor-sharp 100x100 custom emojis
                    canvas.save(temp_output, "WEBP", lossless=True, quality=100, method=6)
                    if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                        canvas.save(temp_output, "WEBP", quality=96, method=6)
                else:
                    canvas.save(temp_output, "WEBP", quality=95, method=6)

                if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                    canvas.save(temp_output, "WEBP", quality=82, method=5)
                if os.path.getsize(temp_output) > MAX_STATIC_STICKER_BYTES:
                    canvas.save(temp_output, "WEBP", quality=68, method=4)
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
            fc = f"[0:v]{build_vf(fps)}[base];[base][1:v]overlay=0:0:format=auto,format=yuva420p[v]"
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
    waiting_for_broadcast = State()


class EmojiIDStates(StatesGroup):
    waiting_for_emoji_message = State()


class GifSearchStates(StatesGroup):
    waiting_for_query = State()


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
            make_button("🔎 Search GIFs / Memes", "menu_gif_search", STYLE_PRIMARY),
        ],
        [
            make_button("✍️ Text Sticker", "menu_text_sticker", STYLE_PRIMARY),
            make_button("🎨 Photo Effects", "menu_photo_fx", STYLE_PRIMARY),
        ],
        [
            make_button("📦 My Packs", "menu_my_packs", STYLE_SUCCESS),
            make_button(" Get Emoji ID", "menu_emoji_id", STYLE_PRIMARY, EMOJI_CUSTOM or EMOJI_PREMIUM or None),
        ],
        [
            make_button("📢 Channel", url=FORCE_JOIN_LINK, style=STYLE_PRIMARY),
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
            make_button("✍️ Text Sticker", "menu_text_sticker", STYLE_PRIMARY),
            make_button("🎨 Photo Effects", "menu_photo_fx", STYLE_PRIMARY),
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
            # Pick random custom emojis that have a custom_emoji_id
            valid = [s for s in all_stickers if getattr(s, "custom_emoji_id", None)]
            if not valid:
                return
            sample_size = min(EMOJI_POST_COUNT, len(valid))
            chosen = random.sample(valid, sample_size)
            emoji_line = " ".join(
                f'<tg-emoji emoji-id="{s.custom_emoji_id}">{html.escape(sticker_emoji(s))}</tg-emoji>'
                for s in chosen
            )
            await tg_call(lambda: bot.send_message(
                chat_id=chat_id,
                text=emoji_line,
                parse_mode="HTML",
                disable_web_page_preview=True,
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
            link = re.search(r"t\.me/(?:addstickers|addemoji)/([A-Za-z0-9_]+)", message.text or message.caption)
            if link:
                set_name = link.group(1)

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
        out_path = render_text_sticker(txt, temp_dir, style_key=style_key, custom_emoji=(target_type == "custom_emoji"))
        await state.update_data(txt_temp_dir=temp_dir, txt_out_path=out_path, txt_target_type=target_type)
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
        input_sticker = InputSticker(
            sticker=FSInputFile(out_path),
            format=StickerFormat.STATIC,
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
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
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
    else:
        logger.warning("nudenet not installed — visual NSFW scanning disabled (keyword filter active). Run: pip install nudenet")
    cleaner_task = asyncio.create_task(periodic_temp_cleaner())
    try:
        await dp.start_polling(bot)
    finally:
        cleaner_task.cancel()
        await bot.session.close()
        mongo_client.close()


if __name__ == "__main__":
    asyncio.run(main())
