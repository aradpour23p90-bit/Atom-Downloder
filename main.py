import asyncio
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
from contextlib import asynccontextmanager

import yt_dlp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatType
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, FSInputFile, Update
)
from fastapi import FastAPI, Request, HTTPException

TOKEN = os.getenv("BOT_TOKEN", "").strip()
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "/tmp/atom_downloader.sqlite3")
MAX_BYTES = 49 * 1024 * 1024

PLATFORMS = {
    "instagram": ("Instagram", {"instagram.com", "www.instagram.com"}),
    "youtube": ("YouTube", {"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"}),
    "twitter": ("Twitter / X", {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "t.co"}),
    "pinterest": ("Pinterest", {"pinterest.com", "www.pinterest.com", "pin.it"}),
    "tiktok": ("TikTok", {"tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}),
    "soundcloud": ("SoundCloud", {"soundcloud.com", "www.soundcloud.com", "on.soundcloud.com"}),
}
PERSIAN = {
    "start": "سلام! به Atom Downloder خوش اومدی.\nلینک یکی از پلتفرم‌های پشتیبانی‌شده رو بفرست.",
    "help": "لینک عمومی و قابل‌دسترسی از Instagram، YouTube، Twitter/X، Pinterest، TikTok یا SoundCloud بفرست.\nبعد از دریافت هر فایل، برای درخواست بعدی ۵ ثانیه صبر کن.",
    "connecting": "درحال اتصال به سرور ...",
    "cooldown": "درخواست قبلی هنوز در حال انجام است یا باید ۵ ثانیه صبر کنی.",
    "unsupported": "این لینک از پلتفرم‌های پشتیبانی‌شده نیست یا قابل‌شناسایی نیست.",
    "failed": "دانلود انجام نشد. ممکن است لینک خصوصی، حذف‌شده یا توسط منبع محدود شده باشد.",
    "too_large": "حجم فایل از محدودیت ارسال ربات بیشتر است.",
    "creator": "جهت ارتباط با سازنده روی دکمه زیر بزنید",
    "cancelled": "عملیات لغو شد.",
}
ENGLISH = {
    "start": "Welcome to Atom Downloder!\nSend a supported public link.",
    "help": "Send an accessible link from Instagram, YouTube, Twitter/X, Pinterest, TikTok or SoundCloud. Wait 5 seconds after each delivered file.",
    "connecting": "Connecting to server ...",
    "cooldown": "Your previous request is still running or the 5-second cooldown is active.",
    "unsupported": "This link is not supported or could not be recognized.",
    "failed": "Download failed. The link may be private, removed or restricted.",
    "too_large": "The file exceeds the bot upload limit.",
    "creator": "Tap the button below to contact the creator.",
    "cancelled": "Operation cancelled.",
}

router = Router()
dp = Dispatcher()
dp.include_router(router)
bot = None
active_tasks = {}
last_done = {}
user_lang = {}
admin_input = {}

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
            joined INTEGER, blocked INTEGER DEFAULT 0, downloads INTEGER DEFAULT 0)""")
        c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS downloads(id INTEGER PRIMARY KEY, user_id INTEGER, platform TEXT, created INTEGER, ok INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS platforms(key TEXT PRIMARY KEY, enabled INTEGER DEFAULT 1)")
        for key in PLATFORMS:
            c.execute("INSERT OR IGNORE INTO platforms(key,enabled) VALUES(?,1)", (key,))

def setting(key, default=""):
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

def set_setting(key, value):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

def is_admin(uid):
    return uid in ADMIN_IDS

def tr(uid, key):
    return (ENGLISH if user_lang.get(uid, "fa") == "en" else PERSIAN).get(key, key)

def add_user(user):
    if not user:
        return
    with db() as c:
        c.execute("""INSERT INTO users(user_id,username,first_name,joined) VALUES(?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name""",
        (user.id, user.username or "", user.first_name or "", int(time.time())))

def main_keyboard(uid):
    rows = [
        [KeyboardButton(text="⬇️ شروع دانلود"), KeyboardButton(text="✖️ لغو عملیات")],
        [KeyboardButton(text="📸 Instagram"), KeyboardButton(text="▶️ YouTube")],
        [KeyboardButton(text="🎵 TikTok"), KeyboardButton(text="𝕏 Twitter / X")],
        [KeyboardButton(text="📌 Pinterest"), KeyboardButton(text="🎧 SoundCloud")],
        [KeyboardButton(text="📚 راهنمای استفاده"), KeyboardButton(text="🌐 انتخاب زبان")],
        [KeyboardButton(text="👨‍💻 سازنده")],
    ]
    if is_admin(uid):
        rows.append([KeyboardButton(text="⚙️ پنل مدیریت")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)

def home_inline():
    rows = [[InlineKeyboardButton(text=f"📥 {name}", callback_data=f"platform:{key}")]
            for key, (name, _) in PLATFORMS.items()]
    rows.append([InlineKeyboardButton(text="👨‍💻 سازنده", callback_data="creator")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def back_kb(target="home"):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data=f"back:{target}")]])

def cancel_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✖️ لغو عملیات", callback_data="cancel")]])

def admin_kb():
    rows = [
        [InlineKeyboardButton(text="👥 مدیریت کاربران", callback_data="admin:users")],
        [InlineKeyboardButton(text="📢 پیام همگانی", callback_data="admin:broadcast")],
        [InlineKeyboardButton(text="🔐 جوین اجباری", callback_data="admin:join")],
        [InlineKeyboardButton(text="🧩 مدیریت دانلودرها", callback_data="admin:platforms")],
        [InlineKeyboardButton(text="📊 آمار ربات", callback_data="admin:stats")],
        [InlineKeyboardButton(text="⚙️ تنظیمات اصلی", callback_data="admin:settings")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:home")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def platform_admin_kb():
    with db() as c:
        states = {r["key"]: r["enabled"] for r in c.execute("SELECT * FROM platforms")}
    rows = [[InlineKeyboardButton(
        text=f"{name}: {'روشن ✅' if states.get(key, 1) else 'خاموش ❌'}",
        callback_data=f"toggle:{key}"
    )] for key, (name, _) in PLATFORMS.items()]
    rows.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def extract_url(text):
    if not text:
        return None
    m = re.search(r"https?://[^\s<>]+", text)
    return m.group(0).rstrip(").,!?]") if m else None

def supported_platform(url):
    try:
        host = (urlparse(url).hostname or "").lower()
        for key, (_, domains) in PLATFORMS.items():
            if host in domains:
                return key
    except Exception:
        pass
    return None

async def check_join(uid):
    channel = setting("force_join", "").strip()
    if not channel:
        return True
    try:
        member = await bot.get_chat_member(channel, uid)
        return member.status not in ("left", "kicked")
    except Exception:
        return False

async def send_join_prompt(message):
    channel = setting("force_join", "").strip()
    username = channel.lstrip("@")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="عضویت در کانال", url=f"https://t.me/{username}")],
        [InlineKeyboardButton(text="بررسی عضویت", callback_data="check_join")]
    ])
    await message.answer("برای استفاده از ربات ابتدا در کانال مشخص‌شده عضو شو.", reply_markup=kb)

async def start_download(message, url, key):
    uid = message.from_user.id
    if uid in active_tasks or (uid in last_done and time.monotonic() - last_done[uid] < 5):
        await message.reply(tr(uid, "cooldown"))
        return
    with db() as c:
        state = c.execute("SELECT enabled FROM platforms WHERE key=?", (key,)).fetchone()
        user = c.execute("SELECT blocked FROM users WHERE user_id=?", (uid,)).fetchone()
    if user and user["blocked"]:
        return
    if state and not state["enabled"]:
        await message.reply("این دانلودر موقتاً توسط مدیریت غیرفعال شده است.")
        return
    if not await check_join(uid):
        await send_join_prompt(message)
        return

    status = await message.reply(tr(uid, "connecting"), reply_markup=cancel_kb())
    active_tasks[uid] = asyncio.current_task()
    tmpdir = tempfile.mkdtemp(prefix="atom_")
    try:
        def download_sync():
            opts = {
                "outtmpl": str(Path(tmpdir) / "%(title).100s.%(ext)s"),
                "format": "bestaudio/best" if key == "soundcloud" else "bestvideo*+bestaudio/best",
                "merge_output_format": "mp4",
                "noplaylist": True, "quiet": True, "no_warnings": True,
                "restrictfilenames": True, "max_filesize": MAX_BYTES,
                "socket_timeout": 20, "retries": 1,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return info
        await asyncio.to_thread(download_sync)
        files = [p for p in Path(tmpdir).glob("*") if p.is_file()]
        if not files:
            raise RuntimeError("download produced no file")
        path = max(files, key=lambda p: p.stat().st_size)
        if path.stat().st_size > MAX_BYTES:
            await status.delete()
            await message.answer(tr(uid, "too_large"))
            return
        await status.delete()
        caption = "@AtomDownloder"
        if path.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac"):
            await message.answer_audio(FSInputFile(path), caption=caption)
        elif path.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"):
            await message.answer_video(FSInputFile(path), caption=caption, supports_streaming=True)
        else:
            await message.answer_document(FSInputFile(path), caption=caption)
        last_done[uid] = time.monotonic()
        with db() as c:
            c.execute("UPDATE users SET downloads=downloads+1 WHERE user_id=?", (uid,))
            c.execute("INSERT INTO downloads(user_id,platform,created,ok) VALUES(?,?,?,1)", (uid,key,int(time.time())))
    except asyncio.CancelledError:
        try: await status.delete()
        except Exception: pass
        await message.answer(tr(uid, "cancelled"))
        raise
    except Exception:
        try: await status.delete()
        except Exception: pass
        await message.answer(tr(uid, "failed"))
        with db() as c:
            c.execute("INSERT INTO downloads(user_id,platform,created,ok) VALUES(?,?,?,0)", (uid,key,int(time.time())))
    finally:
        active_tasks.pop(uid, None)
        for f in Path(tmpdir).glob("*"):
            try: f.unlink()
            except Exception: pass
        try: Path(tmpdir).rmdir()
        except Exception: pass

@router.message(F.new_chat_members)
async def group_welcome(message: Message):
    if bot and any(member.id == bot.id for member in message.new_chat_members):
        await message.answer("سلام\nممنون ک من رو اد کردی به گروهت!\n\nلینکتو بفرست تا برات دانلود کنم😁")

@router.message(CommandStart())
async def start_cmd(message: Message):
    add_user(message.from_user)
    await message.answer(tr(message.from_user.id, "start"), reply_markup=main_keyboard(message.from_user.id))
    await message.answer("پلتفرم موردنظر را انتخاب کن یا لینک را مستقیم بفرست:", reply_markup=home_inline())

@router.message(Command("admin"))
async def admin_cmd(message: Message):
    if message.chat.type != ChatType.PRIVATE or not is_admin(message.from_user.id):
        return
    await message.answer("⚙️ پنل مدیریت Atom Downloder", reply_markup=admin_kb())

@router.message(Command("cancel"))
async def cancel_cmd(message: Message):
    uid = message.from_user.id
    admin_input.pop(uid, None)
    task = active_tasks.get(uid)
    if task and task is not asyncio.current_task():
        task.cancel()
    await message.answer(tr(uid, "cancelled"), reply_markup=main_keyboard(uid))

@router.message(F.text)
async def text_handler(message: Message):
    uid = message.from_user.id
    add_user(message.from_user)
    text = message.text.strip()
    if text == "✖️ لغو عملیات":
        admin_input.pop(uid, None)
        task = active_tasks.get(uid)
        if task and task is not asyncio.current_task():
            task.cancel()
        await message.answer(tr(uid, "cancelled"), reply_markup=main_keyboard(uid)); return
    if is_admin(uid) and message.chat.type == ChatType.PRIVATE and uid in admin_input:
        mode = admin_input.pop(uid)
        if mode == "join":
            set_setting("force_join", "" if text.lower() == "off" else text)
            await message.answer("تنظیم جوین اجباری ذخیره شد.", reply_markup=admin_kb())
            return
        if mode == "broadcast":
            with db() as c:
                ids = [r["user_id"] for r in c.execute("SELECT user_id FROM users WHERE blocked=0")]
            sent = 0
            for target in ids:
                try:
                    await bot.send_message(target, message.text)
                    sent += 1
                    await asyncio.sleep(0.04)
                except Exception:
                    pass
            await message.answer(f"پیام همگانی برای {sent} نفر ارسال شد.", reply_markup=admin_kb())
            return
    if text == "⚙️ پنل مدیریت" and is_admin(uid) and message.chat.type == ChatType.PRIVATE:
        await message.answer("⚙️ پنل مدیریت Atom Downloder", reply_markup=admin_kb()); return
    if text == "✖️ لغو عملیات":
        admin_input.pop(uid, None)
        task = active_tasks.get(uid)
        if task and task is not asyncio.current_task():
            task.cancel()
        await message.answer(tr(uid, "cancelled"), reply_markup=main_keyboard(uid)); return
    platform_buttons = {
        "📸 Instagram": "instagram", "▶️ YouTube": "youtube",
        "🎵 TikTok": "tiktok", "𝕏 Twitter / X": "twitter",
        "📌 Pinterest": "pinterest", "🎧 SoundCloud": "soundcloud",
    }
    if text in platform_buttons:
        await message.answer(f"لینک {PLATFORMS[platform_buttons[text]][0]} را ارسال کن.", reply_markup=back_kb()); return
    if text in ("📚 راهنمای استفاده", "/help"):
        await message.answer(tr(uid, "help"), reply_markup=home_inline()); return
    if text == "⬇️ شروع دانلود":
        await message.answer("یکی از پلتفرم‌ها را انتخاب کن:", reply_markup=home_inline()); return
    if text == "🌐 انتخاب زبان":
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="فارسی 🇮🇷", callback_data="lang:fa"), InlineKeyboardButton(text="English 🇬🇧", callback_data="lang:en")],
            [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:home")]
        ])
        await message.answer("زبان ربات / Bot language", reply_markup=kb); return
    if text == "👨‍💻 سازنده":
        await message.answer(tr(uid, "creator"), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👨‍💻 ارتباط با سازنده", url="https://t.me/AT_MG_CL")],
            [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:home")]
        ])); return
    url = extract_url(text)
    if not url:
        return
    key = supported_platform(url)
    if not key:
        await message.reply(tr(uid, "unsupported")); return
    await start_download(message, url, key)

@router.callback_query(F.data == "creator")
async def creator_cb(cq: CallbackQuery):
    await cq.message.answer(tr(cq.from_user.id, "creator"), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👨‍💻 ارتباط با سازنده", url="https://t.me/AT_MG_CL")],
        [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:home")]
    ]))
    await cq.answer()

@router.callback_query(F.data.startswith("platform:"))
async def platform_cb(cq: CallbackQuery):
    key = cq.data.split(":",1)[1]
    await cq.message.answer(f"لینک {PLATFORMS[key][0]} را ارسال کن.", reply_markup=back_kb())
    await cq.answer()

@router.callback_query(F.data.startswith("lang:"))
async def lang_cb(cq: CallbackQuery):
    user_lang[cq.from_user.id] = cq.data.split(":")[1]
    await cq.message.answer(tr(cq.from_user.id, "start"), reply_markup=main_keyboard(cq.from_user.id))
    await cq.answer("Language updated")

@router.callback_query(F.data == "cancel")
async def cancel_cb(cq: CallbackQuery):
    task = active_tasks.get(cq.from_user.id)
    if task and task is not asyncio.current_task():
        task.cancel()
    await cq.answer("درخواست لغو شد.")

@router.callback_query(F.data == "check_join")
async def check_join_cb(cq: CallbackQuery):
    if await check_join(cq.from_user.id):
        await cq.message.answer("عضویت تأیید شد. حالا لینک را ارسال کن.")
        await cq.answer()
    else:
        await cq.answer("هنوز عضویت تأیید نشده است.", show_alert=True)

@router.callback_query(F.data.startswith("back:"))
async def back_cb(cq: CallbackQuery):
    if cq.data.split(":",1)[1] == "admin" and is_admin(cq.from_user.id) and cq.message.chat.type == ChatType.PRIVATE:
        await cq.message.answer("پنل مدیریت", reply_markup=admin_kb())
    else:
        await cq.message.answer("منوی اصلی:", reply_markup=main_keyboard(cq.from_user.id))
        await cq.message.answer("پلتفرم را انتخاب کن:", reply_markup=home_inline())
    await cq.answer()

@router.callback_query(F.data.startswith("admin:"))
async def admin_cb(cq: CallbackQuery):
    if cq.message.chat.type != ChatType.PRIVATE or not is_admin(cq.from_user.id):
        await cq.answer("دسترسی مجاز نیست.", show_alert=True); return
    action = cq.data.split(":",1)[1]
    if action == "home":
        await cq.message.answer("پنل مدیریت", reply_markup=admin_kb())
    elif action == "users":
        with db() as c:
            rows = c.execute("SELECT user_id,username,first_name,blocked FROM users ORDER BY joined DESC LIMIT 12").fetchall()
            total = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        lines = [f"👥 کاربران ثبت‌شده: {total}", "۱۲ کاربر آخر:"]
        buttons = []
        for r in rows:
            label = ("@" + r["username"]) if r["username"] else (r["first_name"] or str(r["user_id"]))
            lines.append(f"• {label} — {r['user_id']} — {'مسدود' if r['blocked'] else 'فعال'}")
            buttons.append([InlineKeyboardButton(text=f"{'رفع مسدودی' if r['blocked'] else 'مسدود کردن'}: {label[:22]}", callback_data=f"userblock:{r['user_id']}:{0 if r['blocked'] else 1}")])
        buttons.append([InlineKeyboardButton(text="⬅️ بازگشت", callback_data="back:admin")])
        await cq.message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    elif action == "broadcast":
        admin_input[cq.from_user.id] = "broadcast"
        await cq.message.answer("متن پیام همگانی را بفرست. برای لغو /cancel را ارسال کن.", reply_markup=back_kb("admin"))
    elif action == "join":
        admin_input[cq.from_user.id] = "join"
        await cq.message.answer(f"کانال فعلی: {setting('force_join','غیرفعال') or 'غیرفعال'}\nشناسه یا @آیدی کانال را بفرست؛ برای خاموش‌کردن off را بفرست.", reply_markup=back_kb("admin"))
    elif action == "platforms":
        await cq.message.answer("وضعیت دانلودرها:", reply_markup=platform_admin_kb())
    elif action == "stats":
        with db() as c:
            users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            total = c.execute("SELECT COUNT(*) n FROM downloads").fetchone()["n"]
            ok = c.execute("SELECT COUNT(*) n FROM downloads WHERE ok=1").fetchone()["n"]
        await cq.message.answer(f"📊 کاربران: {users}\nکل درخواست‌ها: {total}\nموفق: {ok}\nناموفق: {total-ok}", reply_markup=back_kb("admin"))
    elif action == "settings":
        await cq.message.answer("تنظیمات اصلی از متغیرهای محیطی Render و پایگاه داده مدیریت می‌شوند. ADMIN_IDS ادمین‌ها را تعیین می‌کند.", reply_markup=back_kb("admin"))
    await cq.answer()

@router.callback_query(F.data.startswith("userblock:"))
async def user_block_cb(cq: CallbackQuery):
    if cq.message.chat.type != ChatType.PRIVATE or not is_admin(cq.from_user.id):
        await cq.answer("دسترسی مجاز نیست.", show_alert=True); return
    _, target, blocked = cq.data.split(":")
    with db() as c:
        c.execute("UPDATE users SET blocked=? WHERE user_id=?", (int(blocked), int(target)))
    await cq.answer("وضعیت کاربر تغییر کرد.")
    await cq.message.answer("تغییر ذخیره شد.", reply_markup=admin_kb())

@router.callback_query(F.data.startswith("toggle:"))
async def toggle_platform(cq: CallbackQuery):
    if cq.message.chat.type != ChatType.PRIVATE or not is_admin(cq.from_user.id):
        await cq.answer("دسترسی مجاز نیست.", show_alert=True); return
    key = cq.data.split(":",1)[1]
    if key not in PLATFORMS:
        await cq.answer(); return
    with db() as c:
        row = c.execute("SELECT enabled FROM platforms WHERE key=?", (key,)).fetchone()
        if row:
            c.execute("UPDATE platforms SET enabled=? WHERE key=?", (0 if row["enabled"] else 1, key))
    await cq.message.edit_reply_markup(reply_markup=platform_admin_kb())
    await cq.answer("وضعیت تغییر کرد.")

@asynccontextmanager
async def lifespan(app: FastAPI):
    global bot
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required")
    init_db()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    if PUBLIC_URL:
        await bot.set_webhook(f"{PUBLIC_URL}/telegram/webhook", secret_token=WEBHOOK_SECRET or None, allowed_updates=dp.resolve_used_update_types())
    yield
    await bot.session.close()

app = FastAPI(lifespan=lifespan)

@app.get("/")
async def root():
    return {"service": "Atom Downloder", "status": "ok"}

@app.get("/healthz")
async def healthz():
    return {"status": "healthy"}

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    if WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="forbidden")
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return {"ok": True}
