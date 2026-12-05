# -*- coding: utf-8 -*-
"""High-quality media conversion engine for Telegram Stickers & Custom Emojis.

Optimized for VPS deployments (6 GB RAM / 1.5 CPU cores / 10 GB disk):
- Concurrency-limited FFmpeg encoding via asyncio.Semaphore
- Strict <= 2.95s duration enforcement to prevent Telegram STICKER_VIDEO_LONG
- Smart duration handling (smooth speed-fit for 3-6s clips, clean 2.95s trim for longer clips,
  plus optional custom start timestamp)
- Multi-tier adaptive VP9 bitrate/CRF ladder so videos never unnecessarily fall back to 1 frame
- High-clarity 100x100 Custom Emoji pipeline (Lanczos + subtle unsharp mask + lossless/high-Q WebP)
"""

import asyncio
import gzip
import json
import logging
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional

from PIL import Image, ImageFilter, ImageOps

logger = logging.getLogger("elite_creator.media")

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
VIDEO_SEMAPHORE = asyncio.Semaphore(2)


# ====================================================================
# STATIC IMAGE CONVERSION (HIGH QUALITY FOR STICKERS & CUSTOM EMOJIS)
# ====================================================================
def convert_image(input_path: str, output_dir: str, custom_emoji: bool = False) -> str:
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
            (30, 18, "550K", "650K", "good", 2),
            (30, 25, "420K", "500K", "good", 3),
            (24, 32, "280K", "340K", "good", 4),
            (20, 40, "180K", "220K", "realtime", 6),
        ]
    else:
        tiers = [
            (30, 28, "560K", "640K", "good", 3),
            (24, 34, "420K", "480K", "good", 4),
            (20, 40, "300K", "360K", "good", 5),
            (15, 46, "200K", "240K", "realtime", 7),
        ]

    async def encode_tier(fps: int, crf: int, bitrate: str, maxrate: str, deadline: str, cpu_used: int):
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            *seek_args,
            "-i", input_path,
            "-t", f"{MAX_VIDEO_DURATION:.2f}",
            "-an", "-sn", "-dn",
            "-vf", build_vf(fps),
            "-c:v", "libvpx-vp9",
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
        ]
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
