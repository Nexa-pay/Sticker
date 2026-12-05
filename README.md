# Elite Sticker & Custom Emoji Bot (Upgraded)

Upgraded Telegram Sticker & Custom Emoji creator bot tailored for VPS hosting (**6 GB RAM / 1.5 CPU cores / 10 GB Disk**).

## What's Upgraded

1. **Clean Channel Auto-Posts (`@stickerclubs`)**
   - **Standard Sticker Packs**: Picks **1 random sticker** from the pack (not just the first) and posts it cleanly with **no button**.
   - **Custom Emoji Packs**: Picks **3 random custom emojis** (`EMOJI_POST_COUNT`) and posts them directly using `<tg-emoji>` with **no link, no preview box, and no button**.
2. **Multi-Item Pack Builder & Add More to Same Pack**
   - Queue multiple photos, videos, GIFs, TGS, or custom emojis into one new pack before creating it.
   - Tap **➕ Add More to This Pack** right after creation, or manage any pack anytime in **📦 My Packs** (add more items or delete a sticker).
3. **Fixed Video Sticker / Emoji Conversion & High-Quality Emojis**
   - Enforces strict `2.95s` duration (`-t 2.95`) so Telegram never rejects with `STICKER_VIDEO_LONG` (which previously caused 1-frame fallbacks).
   - Smoothly speed-fits `3–6s` clips into `2.90s`; for longer clips (`>6s`), takes a clean `2.95s` clip or starts from a custom timestamp you put in the caption (e.g., `4` or `0:04`).
   - High-clarity `100×100` custom emojis: Lanczos + subtle unsharp mask, lossless/high-Q WebP for static, and `crf=18` VP9 adaptive ladder for video emojis.
4. **Force Join (`https://t.me/stickerclubs`)**
   - Enforced across commands and menus with a **Join** + **I Joined — Check** flow (can be toggled or changed live in Owner Panel).
5. **Full Owner Panel (`/panel`)**
   - Live stats + VPS CPU/RAM/Disk monitor, Broadcast (skips banned users), Ban/Unban/Banlist/User Lookup, Give/Revoke VIP Admin & Private Access, Live Settings toggles (Public Mode, Force Join, Auto-Post, Collection, Maintenance Mode), and Temp Disk Cleaner.
   - All existing button colors (`style`) and custom emoji icons (`EMOJI_*`) are preserved intact.
6. **Extra Features**
   - **✍️ Text to Sticker / Custom Emoji**: 5 styles (Gradient Pill, Neon Glow, Bold Meme, Dark Glass, Gold Luxury), rendered at 2× supersampling.
   - **🎨 Photo Effects Sticker**: Circle + Ring, Rounded Square, or White Sticker Outline.
   - **📞 Owner Contact** (`https://t.me/advikprakash`) wired into user menu and support/ban/access screens.

## VPS Setup (Ubuntu / Debian)

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg fonts-dejavu-core

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
nano .env   # Fill in BOT_TOKEN, MONGO_URI, OWNER_ID
python3 bot.py
```

Make sure the bot is an **Admin** in `@stickerclubs` with **Post Messages** enabled (needed for both Force Join verification and clean auto-posting).
