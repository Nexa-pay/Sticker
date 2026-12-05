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
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputSticker,
)
from motor.motor_asyncio import AsyncIOMotorClient

from media_engine import (
    CUSTOM_EMOJI_SIZE,
    FFMPEG,
    IMAGE_EXTS,
    STATIC_STICKER_SIZE,
    VIDEO_EXTS,
    cleanup_stale_temp_dirs,
    convert_image,
    convert_video,
    find_media_files,
    safe_extract_zip,
    scale_tgs,
    validate_tgs,
    video_to_static,
)
from text_sticker import TEXT_STYLES, apply_photo_effect, render_text_sticker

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
    waiting_for_broadcast = State()


class EmojiIDStates(StatesGroup):
    waiting_for_emoji_message = State()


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
            make_button("✍️ Text Sticker", "menu_text_sticker", STYLE_PRIMARY),
            make_button("📦 My Packs", "menu_my_packs", STYLE_PRIMARY),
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
    return InlineKeyboardMarkup(inline_keyboard=[
        [make_button(f"Public Mode: {pub}", "cfg_toggle_public", STYLE_SUCCESS if cfg["public_mode"] else STYLE_DANGER)],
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


async def tg_call(factory, attempts: int = 6):
    delay = 2
    for attempt in range(1, attempts + 1):
        try:
            return await factory()
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
        except (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError):
            if attempt == attempts:
                raise
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
    raise RuntimeError("Telegram did not respond after retries.")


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
def build_attempts(item, index: int, source_type: str, sticker_type: str, temp_dir: str):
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

        if same_type:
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
                    sticker=FSInputFile(convert_image(src, temp_dir, custom_emoji)),
                    format=StickerFormat.STATIC,
                    emoji_list=[emoji_value],
                )
            if kind == "video":
                return InputSticker(
                    sticker=FSInputFile(await convert_video(src, temp_dir, custom_emoji)),
                    format=StickerFormat.VIDEO,
                    emoji_list=[emoji_value],
                )
            target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
            try:
                validate_tgs(src, custom_emoji=custom_emoji)
                path = src
            except ValueError:
                path = scale_tgs(src, temp_dir, target)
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
                sticker=FSInputFile(convert_image(path, temp_dir, custom_emoji)),
                format=StickerFormat.STATIC,
                emoji_list=[use_emoji],
            )
        if ext == ".tgs":
            target = CUSTOM_EMOJI_SIZE if custom_emoji else STATIC_STICKER_SIZE
            try:
                validate_tgs(path, custom_emoji=custom_emoji)
                p = path
            except ValueError:
                p = scale_tgs(path, temp_dir, target)
            return InputSticker(
                sticker=FSInputFile(p),
                format=StickerFormat.ANIMATED,
                emoji_list=[use_emoji],
            )
        if ext in VIDEO_EXTS:
            out_webm = await convert_video(
                path, temp_dir, custom_emoji=custom_emoji, start_sec=start_sec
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
# CLONE / CREATE ENGINE
# ====================================================================
async def run_clone(message: types.Message, state: FSMContext):
    data = await state.get_data()
    items = data.get("original_stickers", [])
    sticker_type = data.get("sticker_type") or "regular"
    base_title = data.get("new_title") or "Stickers"
    source_type = data.get("source_type") or "batch"
    temp_dir = data.get("temp_dir")
    needs_repainting = data.get("needs_repainting")
    user_id = message.from_user.id

    status = await message.answer("🚀 Building your pack...")
    started_at = time.time()

    try:
        if not temp_dir or not os.path.isdir(temp_dir):
            temp_dir = tempfile.mkdtemp(prefix="elite_creator_")
        if not items:
            raise ValueError("Nothing to add. Send a sticker or media again.")

        bot_info = await tg_call(bot.get_me)
        max_items = MAX_CUSTOM_EMOJI_PACK_ITEMS if sticker_type == "custom_emoji" else MAX_REGULAR_PACK_ITEMS
        total = len(items)

        packs = []
        current = None
        added = 0
        failures = []
        reused = 0
        last_update = 0.0

        async def open_new_pack(input_sticker):
            part = len(packs) + 1
            title = brand_title(base_title, part)
            for _ in range(5):
                name = make_short_name(base_title, bot_info.username)
                try:
                    kwargs = dict(
                        user_id=user_id, name=name, title=title,
                        stickers=[input_sticker], sticker_type=sticker_type,
                    )
                    if sticker_type == "custom_emoji":
                        kwargs["needs_repainting"] = bool(needs_repainting)
                    await tg_call(lambda: bot.create_new_sticker_set(**kwargs))
                    pack = {"name": name, "title": title, "count": 1}
                    packs.append(pack)
                    return pack
                except TelegramBadRequest as exc:
                    if "SHORT_NAME_OCCUPIED" in str(exc).upper() or "NAME_INVALID" in str(exc).upper():
                        await asyncio.sleep(0.3)
                        continue
                    raise
            raise ValueError("Could not get a free pack link name.")

        for index, item in enumerate(items, start=1):
            done = False
            reason = "unknown"
            for label, build in build_attempts(item, index, source_type, sticker_type, temp_dir):
                try:
                    input_sticker = await build()
                except Exception as exc:
                    reason = f"{label}: {str(exc)[:120]}"
                    continue
                try:
                    if current is None or current["count"] >= max_items:
                        current = await open_new_pack(input_sticker)
                    else:
                        try:
                            await tg_call(lambda: bot.add_sticker_to_set(
                                user_id=user_id, name=current["name"], sticker=input_sticker
                            ))
                            current["count"] += 1
                        except TelegramBadRequest as exc:
                            if any(code in str(exc).upper() for code in PACK_FULL_ERRORS):
                                current = await open_new_pack(input_sticker)
                            else:
                                raise
                    added += 1
                    reused += label == "reuse"
                    done = True
                    break
                except TelegramBadRequest as exc:
                    text = str(exc)
                    if any(code.upper() in text.upper() for code in FATAL_ERRORS):
                        raise ValueError(
                            "Telegram can't create packs for your account yet. "
                            "Open the bot in private chat, press Start, then try again."
                        ) from exc
                    reason = f"{label}: {text[:120]}"
                    logger.info("Sticker %s attempt %s rejected: %s", index, label, text)
                    continue
            if not done:
                failures.append((index, reason))
                logger.warning("Sticker %s skipped after all attempts: %s", index, reason)

            if time.time() - last_update >= 2 or index == total:
                last_update = time.time()
                try:
                    await status.edit_text(
                        "⚡ CREATING PACK\n\n"
                        f"{progress_bar(index, total)}\n\n"
                        f"📊 Processed: {index}/{total}\n"
                        f"✅ Added: {added}\n"
                        f"❌ Skipped: {len(failures)}"
                    )
                except TelegramBadRequest:
                    pass
            await asyncio.sleep(0.08)

        if not packs:
            first = failures[0][1] if failures else "no stickers"
            raise ValueError(f"Telegram rejected every sticker.\nFirst error: {first}")

        # Verify against Telegram and collect all created stickers for random showcase/channel post
        verified = 0
        all_real_stickers = []
        now = int(time.time())
        for pack in packs:
            try:
                real = await tg_call(lambda: bot.get_sticker_set(name=pack["name"]))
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

        # Pick a random sticker for collection & clean channel post
        showcase_sticker = random.choice(all_real_stickers) if all_real_stickers else None
        await add_to_collection(showcase_sticker, sticker_type)
        await post_to_channel(all_real_stickers, packs[0]["name"], packs[0]["title"], sticker_type)

        elapsed = int(time.time() - started_at)
        first_url = pack_url_for(packs[0]["name"], sticker_type)
        await users_col.update_one(
            {"user_id": user_id},
            {
                "$set": {"last_pack_url": first_url, "last_pack_name": packs[0]["name"]},
                "$push": {"packs": {"$each": [p["name"] for p in packs]}},
            },
        )

        # Action buttons INCLUDING "Add More to This Pack"!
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
                    start_sec = parse_start_seconds(message.caption) if kind == "video" else None
                    items_to_add.append({"path": path, "start_sec": start_sec})

        added_now = 0
        last_err = ""
        for idx, entry in enumerate(items_to_add, 1):
            for label, build in build_attempts(entry, idx, "batch", stype, temp_dir):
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

    cleaner_task = asyncio.create_task(periodic_temp_cleaner())
    try:
        await dp.start_polling(bot)
    finally:
        cleaner_task.cancel()
        await bot.session.close()
        mongo_client.close()


if __name__ == "__main__":
    asyncio.run(main())
