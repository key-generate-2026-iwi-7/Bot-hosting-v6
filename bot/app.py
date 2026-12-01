import asyncio
import signal
import math
import threading
import time
import os
import sys
import logging
import subprocess
import psutil
import sqlite3
import hashlib
import json
import zipfile
import shutil
import html
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, FSInputFile, ReplyKeyboardMarkup
from ui import InlineKeyboardButton, KeyboardButton, PRIMARY, SUCCESS   # coloured buttons (Telegram `style` field)
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiohttp import web
import aiohttp
from pathlib import Path
from dotenv import load_dotenv
import b2_storage
import sandbox
import store
import admin_ext
import links        # owner-editable link buttons (Contact, Channel, Community, YouTube)
import docs_support  # Documentation + Support tickets
import reply_mode   # every answer to a user message is sent as a quoted reply

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOKEN = os.getenv('BOT_TOKEN')
YOUR_USERNAME = os.getenv('YOUR_USERNAME')
UPDATE_CHANNEL = os.getenv('UPDATE_CHANNEL')

if not TOKEN:
    logger.error("BOT_TOKEN not found in environment variables!")
    raise ValueError("BOT_TOKEN is required. Please set it in .env file or environment variables.")

# The one and only owner. Other admins are added later from the 🛠 Admin Panel -> 👑 Admins.
OWNER_ID = 8546199829
ADMIN_ID = OWNER_ID

YOUR_USERNAME = YOUR_USERNAME or '@animefreeking'
UPDATE_CHANNEL = UPDATE_CHANNEL or 'https://t.me/python_hosting_py'
YOUTUBE_CHANNEL = 'https://www.youtube.com/@py_bot_hosting_update'
CHANNEL_USERNAME = '@' + UPDATE_CHANNEL.rstrip('/').split('/')[-1]
links.configure(YOUR_USERNAME, UPDATE_CHANNEL, YOUTUBE_CHANNEL)   # owner-editable link buttons

BASE_DIR = Path(__file__).parent.absolute()
UPLOAD_BOTS_DIR = BASE_DIR / 'upload_bots'
IROTECH_DIR = BASE_DIR / 'inf'
DATABASE_PATH = IROTECH_DIR / 'bot_data.db'

FREE_USER_LIMIT = 20
SUBSCRIBED_USER_LIMIT = 50
ADMIN_LIMIT = 999
OWNER_LIMIT = float('inf')

UPLOAD_BOTS_DIR.mkdir(exist_ok=True)
IROTECH_DIR.mkdir(exist_ok=True)

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())
BOT_START_TIME = datetime.now()

bot_scripts = {}
_loading_jobs = {}   # script_key -> {'cancel': Event, 'proc': pip Popen} while packages install
user_subscriptions = {}
user_files = {}
user_favorites = {}
banned_users = set()
active_users = set()
admin_ids = {OWNER_ID}

class LiveStatus:
    """Premium animated "server loading" message.
    Edits itself every few seconds (spinner + smooth progress bar + elapsed time) while a slow
    task runs. new=True sends a fresh message, new=False animates an existing one.
    delete_on_exit=True removes the message when the task finishes.
    cancel_data="cancel_load:<key>" adds a red Cancel button under the message."""
    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    STEPS = ["Connecting to server", "Preparing environment", "Installing packages",
             "Still working, please wait", "Almost there"]

    def __init__(self, target, title, details="", new=True, delete_on_exit=True, interval=2.0, cancel_data=None, steps=None):
        self.target, self.title, self.details = target, title, details
        self.new, self.delete_on_exit, self.interval = new, delete_on_exit, interval
        self.cancel_data = cancel_data
        self.steps = steps or self.STEPS
        self.msg = None
        self._task = None
        self._start = 0.0

    def _kb(self):
        if not self.cancel_data:
            return None
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data=self.cancel_data)]])

    def _render(self, tick):
        elapsed = int(asyncio.get_event_loop().time() - self._start)
        frame = self.FRAMES[tick % len(self.FRAMES)]
        pct = int(96 * (1 - math.exp(-elapsed / 20.0)))        # eases towards 96%, never claims "done" early
        filled = pct // 10
        bar = "▰" * filled + "▱" * (10 - filled)
        step = self.steps[min(elapsed // 6, len(self.steps) - 1)]
        text = f"{frame} <b>{self.title.upper()}</b>\n<i>Please wait a moment…</i>\n\n"
        if self.details:
            text += f"{self.details}\n\n"
        text += f"<blockquote>{bar}  <b>{pct}%</b>\n⏱ {elapsed}s  •  {step}</blockquote>"
        return text

    async def _loop(self):
        tick = 0
        while True:
            await asyncio.sleep(self.interval)
            tick += 1
            try:
                await self.msg.edit_text(self._render(tick), parse_mode="HTML", reply_markup=self._kb())
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except (TelegramBadRequest, Exception):
                pass

    async def __aenter__(self):
        self._start = asyncio.get_event_loop().time()
        try:
            if self.new:
                self.msg = await self.target.answer(self._render(0), parse_mode="HTML", reply_markup=self._kb())
            else:
                self.msg = self.target
                await self.msg.edit_text(self._render(0), parse_mode="HTML", reply_markup=self._kb())
        except Exception as e:
            logger.warning(f"LiveStatus start failed: {e}")
            self.msg = self.msg or self.target
        self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self.delete_on_exit and self.new and self.msg:
            try:
                await self.msg.delete()
            except Exception:
                pass
        return False
_bg_tasks = set()

class _AutoRunCtx:
    """Lets the normal Run handler be used right after an upload (no button press needed)."""
    def __init__(self, message, file_name):
        self.from_user = message.from_user
        self.message = message
        self.data = f"run_script:{file_name}"
    async def answer(self, text="", show_alert=False, **kw):
        if text and show_alert:                          # popups become normal chat messages
            try:
                await self.message.answer(text)
            except Exception:
                pass

async def _auto_run_after_upload(message, file_name):
    try:
        await callback_run_script(_AutoRunCtx(message, file_name))
    except Exception as e:
        logger.error(f"Auto-run after upload failed: {e}")

def premium_bar(pct):
    filled = max(0, min(10, pct // 10))
    return "▰" * filled + "▱" * (10 - filled)

def premium_card(icon, title, file_name, size_kb, pct, step, note=""):
    """Same premium look as LiveStatus, used for the fixed upload stages."""
    text = f"{icon} <b>{title.upper()}</b>\n<i>Please wait a moment…</i>\n\n"
    text += f"📄 <code>{file_name}</code>\n💾 {size_kb:.2f} KB\n"
    if note:
        text += f"{note}\n"
    text += f"\n<blockquote>{premium_bar(pct)}  <b>{pct}%</b>\n{step}</blockquote>"
    return text

bot_stats = {'total_uploads': 0, 'total_downloads': 0, 'total_runs': 0}

def migrate_db():
    logger.info("Running database migrations...")
    try:
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        
        c.execute("PRAGMA table_info(user_files)")
        columns = [row[1] for row in c.fetchall()]
        if 'upload_date' not in columns:
            logger.info("Adding upload_date column to user_files table...")
            c.execute('ALTER TABLE user_files ADD COLUMN upload_date TEXT')
            logger.info("upload_date column added successfully.")
        
        c.execute("PRAGMA table_info(active_users)")
        columns = [row[1] for row in c.fetchall()]
        if 'join_date' not in columns:
            logger.info("Adding join_date column to active_users table...")
            c.execute('ALTER TABLE active_users ADD COLUMN join_date TEXT')
            logger.info("join_date column added successfully.")
        if 'last_active' not in columns:
            logger.info("Adding last_active column to active_users table...")
            c.execute('ALTER TABLE active_users ADD COLUMN last_active TEXT')
            logger.info("last_active column added successfully.")
        
        conn.commit()
        conn.close()
        logger.info("Database migrations completed successfully.")
    except Exception as e:
        logger.error(f"Database migration error: {e}", exc_info=True)


# Persistent admin-configurable quotas
DEFAULT_QUOTAS = {"free_upload_mb":10,"premium_upload_mb":50,"free_files":3,"premium_files":30,"free_running":1,"premium_running":3}
def quota_value(key):
    try:
        with sqlite3.connect(DATABASE_PATH) as c:
            row=c.execute("SELECT value FROM quota_settings WHERE key=?",(key,)).fetchone()
        return int(row[0]) if row else DEFAULT_QUOTAS[key]
    except Exception:
        return DEFAULT_QUOTAS[key]
def save_quota(key,value):
    if key not in DEFAULT_QUOTAS or int(value)<1: raise ValueError("Invalid quota")
    with sqlite3.connect(DATABASE_PATH) as c:
        c.execute("CREATE TABLE IF NOT EXISTS quota_settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        c.execute("INSERT OR REPLACE INTO quota_settings(key,value) VALUES(?,?)",(key,str(int(value))))
        c.commit()

def init_db():
    logger.info(f"Initializing database at: {DATABASE_PATH}")
    try:
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('CREATE TABLE IF NOT EXISTS quota_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        c.execute('''CREATE TABLE IF NOT EXISTS subscriptions
                     (user_id INTEGER PRIMARY KEY, expiry TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS user_files
                     (user_id INTEGER, file_name TEXT, file_type TEXT, upload_date TEXT,
                      PRIMARY KEY (user_id, file_name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS active_users
                     (user_id INTEGER PRIMARY KEY, join_date TEXT, last_active TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS admins
                     (user_id INTEGER PRIMARY KEY)''')
        c.execute('''CREATE TABLE IF NOT EXISTS banned_users
                     (user_id INTEGER PRIMARY KEY, banned_date TEXT, reason TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS favorites
                     (user_id INTEGER, file_name TEXT, PRIMARY KEY (user_id, file_name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS bot_stats
                     (stat_name TEXT PRIMARY KEY, stat_value INTEGER)''')
        
        c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (OWNER_ID,))
        if ADMIN_ID != OWNER_ID:
            c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (ADMIN_ID,))
        
        for stat in ['total_uploads', 'total_downloads', 'total_runs']:
            c.execute('INSERT OR IGNORE INTO bot_stats (stat_name, stat_value) VALUES (?, 0)', (stat,))
        
        conn.commit()
        conn.close()
        logger.info("Database initialized successfully.")
    except Exception as e:
        logger.error(f"Database initialization error: {e}", exc_info=True)

def load_data():
    logger.info("Loading data from database...")
    try:
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        
        c.execute('SELECT user_id, expiry FROM subscriptions')
        for user_id, expiry in c.fetchall():
            try:
                user_subscriptions[user_id] = {'expiry': datetime.fromisoformat(expiry)}
            except ValueError:
                logger.warning(f"Invalid expiry date for user {user_id}")
        
        c.execute('SELECT user_id, file_name, file_type FROM user_files')
        for user_id, file_name, file_type in c.fetchall():
            if user_id not in user_files:
                user_files[user_id] = []
            user_files[user_id].append((file_name, file_type))
        
        c.execute('SELECT user_id FROM active_users')
        active_users.update(user_id for (user_id,) in c.fetchall())
        
        c.execute('SELECT user_id FROM admins')
        admin_ids.update(user_id for (user_id,) in c.fetchall())
        
        c.execute('SELECT user_id FROM banned_users')
        banned_users.update(user_id for (user_id,) in c.fetchall())
        
        c.execute('SELECT user_id, file_name FROM favorites')
        for user_id, file_name in c.fetchall():
            if user_id not in user_favorites:
                user_favorites[user_id] = []
            user_favorites[user_id].append(file_name)
        
        c.execute('SELECT stat_name, stat_value FROM bot_stats')
        for stat_name, stat_value in c.fetchall():
            bot_stats[stat_name] = stat_value
        
        conn.close()
        logger.info(f"Data loaded: {len(active_users)} users, {len(banned_users)} banned, {len(admin_ids)} admins.")
    except Exception as e:
        logger.error(f"Error loading data: {e}", exc_info=True)

init_db()
migrate_db()
load_data()

# Upgrade v3: tier-based limits (admin/owner retain privileged limits).
FREE_FILE_LIMIT = int(os.getenv("FREE_FILE_LIMIT", "3"))
PREMIUM_FILE_LIMIT = int(os.getenv("PREMIUM_FILE_LIMIT", "30"))
FREE_UPLOAD_MB = int(os.getenv("FREE_UPLOAD_MB", "10"))
PREMIUM_UPLOAD_MB = int(os.getenv("PREMIUM_UPLOAD_MB", "50"))
FREE_RUNNING_LIMIT = int(os.getenv("FREE_RUNNING_LIMIT", "1"))
PREMIUM_RUNNING_LIMIT = int(os.getenv("PREMIUM_RUNNING_LIMIT", "3"))


def is_premium(user_id):
    sub = user_subscriptions.get(user_id)
    if not sub: return False
    expiry = sub.get("expiry")
    if not expiry: return False
    if expiry <= datetime.now():
        user_subscriptions.pop(user_id, None)
        try:
            conn = sqlite3.connect(DATABASE_PATH)
            conn.execute("DELETE FROM subscriptions WHERE user_id=?", (user_id,))
            conn.commit(); conn.close()
        except Exception: pass
        return False
    return True

def _premium_limit(user_id, field, key):
    lim = store.get_premium_limits(user_id) or {}
    return lim.get(field) or quota_value(key)   # per-user value set by admin, else the global premium default

def get_user_file_limit(user_id):
    if user_id in admin_ids: return ADMIN_LIMIT
    return _premium_limit(user_id, "files", "premium_files") if is_premium(user_id) else quota_value("free_files")

def get_user_upload_limit_mb(user_id):
    if user_id in admin_ids: return 100
    return _premium_limit(user_id, "upload_mb", "premium_upload_mb") if is_premium(user_id) else quota_value("free_upload_mb")

def get_user_running_limit(user_id):
    if user_id in admin_ids: return ADMIN_LIMIT
    return _premium_limit(user_id, "running", "premium_running") if is_premium(user_id) else quota_value("free_running")

def running_count(user_id):
    _reap_dead_scripts()
    return sum(1 for k, v in bot_scripts.items() if v.get("script_owner_id") == user_id and v.get("process") and v["process"].poll() is None)

def format_limit(limit):
    return "Unlimited ♾️" if limit == float('inf') else f"{limit} files"

def get_reply_keyboard(user_id):
    """Normal keyboard: tidy 2-column grid, same size buttons, blue (Premium green)."""
    def b(text, style=PRIMARY):
        return KeyboardButton(text=text, style=style)
    rows = [[b("📤 Upload"), b("📁 My Files")],
            [b("📊 Dashboard"), b("💎 Premium", SUCCESS)],
            [b("📖 Documentation"), b("🛟 Support Hub")],
            [b("🆘 Help"), b("⚡ Bot Speed")]]
    if user_id in admin_ids:
        rows.append([b(admin_ext.BTN_ADMIN)])   # only admins ever see this button
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, persistent=True)

def get_main_keyboard(user_id):
    top = links.rows("channel")
    bottom = links.rows("contact", "community")
    core = [[InlineKeyboardButton(text="📤 Upload File", callback_data="upload_file"),
             InlineKeyboardButton(text="📁 My Files", callback_data="check_files")],
            [InlineKeyboardButton(text="🔍 Search Files", callback_data="search_files"),
             InlineKeyboardButton(text="⚡ Bot Speed", callback_data="bot_speed")]]
    if user_id in admin_ids:
        core.append([InlineKeyboardButton(text="📊 My Stats", callback_data="statistics"),
                     InlineKeyboardButton(text="👑 Admin Panel", callback_data="admin_panel")])
    else:
        core.append([InlineKeyboardButton(text="📊 My Stats", callback_data="statistics")])
    return InlineKeyboardMarkup(inline_keyboard=top + core + bottom)

def get_admin_panel_keyboard():
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏱️ Bot Uptime", callback_data="admin_bot_uptime")],
        [InlineKeyboardButton(text="👥 Total Users", callback_data="admin_total_users_simple")],
        [InlineKeyboardButton(text="📝 Logs", callback_data="admin_view_logs")],
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    return keyboard

def build_welcome_text(user_id: int, full_name: str) -> str:
    return f"""╔═══════════════════════╗
    🚀 <b>THE BOT HOSTER</b> 🚀
    ⚡ <i>Script Runner Bot</i>
╚═══════════════════════╝

👋 <b>Welcome, {full_name}!</b>

🆔 <b>Your ID:</b> <code>{user_id}</code>
📦 <b>Upload Limit:</b> {get_user_file_limit(user_id)} files
💳 <b>Plan:</b> {"PREMIUM" if is_premium(user_id) else "FREE"}

━━━━━━━━━━━━━━━━━━━━
<b>🔥 AVAILABLE FEATURES</b>

📤 <b>Upload Files</b> — Python, JS, ZIP
📁 <b>Manage Files</b> — View, delete, organize
🔍 <b>Search Files</b> — Find by name/type
▶️ <b>Run Scripts</b> — Execute Python/Node.js
🛑 <b>Stop Scripts</b> — Force stop running
📊 <b>View Stats</b> — Usage & storage
⚡ <b>Speed Test</b> — Bot response time
💾 <b>File Info</b> — Size, type, date
ℹ️ <b>Help &amp; Support</b> — Get assistance

━━━━━━━━━━━━━━━━━━━━
{links.welcome_lines()}

⚡ <b>Developed by</b> ANIMESH FRIEND
🔒 <b>Version:</b> 3.0"""

def welcome(tg_user):
    """(text, inline keyboard) of the welcome message - also used by the Force-Join 'verify' button."""
    return build_welcome_text(tg_user.id, html.escape(tg_user.full_name)), get_main_keyboard(tg_user.id)

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    # banned / locked / force-join are handled (and the new user is saved + reported to admins) in admin_ext.GateMiddleware
    user_id = message.from_user.id
    active_users.add(user_id)
    try:
        conn = sqlite3.connect(DATABASE_PATH)
        now = datetime.now().isoformat()
        conn.execute('INSERT OR IGNORE INTO active_users (user_id, join_date, last_active) VALUES (?, ?, ?)', (user_id, now, now))
        conn.execute('UPDATE active_users SET last_active=? WHERE user_id=?', (now, user_id))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error saving active user: {e}")

    text, inline_kb = welcome(message.from_user)
    await message.answer(text, reply_markup=inline_kb, parse_mode="HTML")
    await message.answer("👇 Use the menu buttons below", reply_markup=get_reply_keyboard(user_id))

@dp.callback_query(F.data == "back_to_main")
async def callback_back_to_main(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    
    welcome_text = f"""
╔═══════════════════════╗
    🏠 <b>MAIN MENU</b> 🏠
╚═══════════════════════╝

👤 <b>User:</b> {html.escape(callback.from_user.full_name)}
🆔 <b>ID:</b> <code>{user_id}</code>
📦 <b>Files:</b> {len(user_files.get(user_id, []))} (Unlimited ♾️)

Use buttons below to navigate 👇
"""
    await callback.message.edit_text(welcome_text, reply_markup=get_main_keyboard(user_id), parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "upload_file")
async def callback_upload_file(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    
    if store.is_locked() and user_id not in admin_ids:
        await callback.answer("🔒 Bot is locked for maintenance!", show_alert=True)
        return
    
    current_files = len(user_files.get(user_id, []))
    limit = get_user_file_limit(user_id)
    upload_text = f"""
╔═══════════════════════╗
    📤 <b>UPLOAD FILES</b> 📤
╚═══════════════════════╝

📊 <b>Current Usage:</b> {current_files}/{limit} files • max {get_user_upload_limit_mb(user_id)} MB per file

📝 <b>Supported Formats:</b>
🐍 Python (.py)
🟨 JavaScript (.js)
📦 ZIP Archives (.zip)

━━━━━━━━━━━━━━━━━━━━
<b>💡 How to Upload:</b>

1️⃣ Send your file to the bot
2️⃣ Wait for upload confirmation
3️⃣ File will be saved automatically

⚡ <b>Upload limit:</b> {limit} files
🔥 <b>Quick & Easy!</b>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(upload_text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "check_files")
async def callback_check_files(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    files = user_files.get(user_id, [])
    _reap_dead_scripts()
    
    if not files:
        text = """
╔═══════════════════════╗
    📁 <b>MY FILES</b> 📁
╚═══════════════════════╝

📭 <b>No files found!</b>

Upload your first file to get started! 🚀
"""
        back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📤 Upload File", callback_data="upload_file")],
            [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
        ])
    else:
        text = f"""
╔═══════════════════════╗
    📁 <b>MY FILES ({len(files)})</b> 📁
╚═══════════════════════╝

"""
        buttons = []
        for i, (file_name, file_type) in enumerate(files, 1):
            icon = "🐍" if file_type == "py" else "🟨" if file_type == "js" else "📦"
            is_running = f"{user_id}_{file_name}" in bot_scripts
            text += f"{i}. {icon} <code>{file_name}</code>{'  🟢 <b>Running</b>' if is_running else ''}\n"
            
            is_favorite = file_name in user_favorites.get(user_id, [])
            star = "⭐" if is_favorite else "☆"
            
            if is_running:
                buttons.append([
                    InlineKeyboardButton(text=f"🛑 Stop {file_name[:15]}", callback_data=f"stop_file:{file_name}"),
                    InlineKeyboardButton(text=f"{star}", callback_data=f"toggle_fav:{file_name}")
                ])
            else:
                buttons.append([
                    InlineKeyboardButton(text=f"▶️ Run {file_name[:15]}", callback_data=f"run_script:{file_name}"),
                    InlineKeyboardButton(text=f"{star}", callback_data=f"toggle_fav:{file_name}")
                ])
            buttons.append([
                InlineKeyboardButton(text=f"ℹ️ Info {file_name[:15]}", callback_data=f"file_info:{file_name}"),
                InlineKeyboardButton(text=f"🗑️ Delete", callback_data=f"delete_file:{file_name}")
            ])
        
        buttons.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")])
        back_keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "my_favorites")
async def callback_my_favorites(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    favorites = user_favorites.get(user_id, [])
    
    if not favorites:
        text = """
╔═══════════════════════╗
    ⭐ <b>FAVORITES</b> ⭐
╚═══════════════════════╝

💭 No favorite files yet!

Add files to favorites for quick access! 🚀
"""
        buttons = [[InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]]
    else:
        text = f"""
╔═══════════════════════╗
    ⭐ <b>FAVORITES ({len(favorites)})</b> ⭐
╚═══════════════════════╝

"""
        buttons = []
        for i, file_name in enumerate(favorites, 1):
            text += f"{i}. ⭐ <code>{file_name}</code>\n"
            buttons.append([
                InlineKeyboardButton(text=f"▶️ {file_name[:20]}", callback_data=f"run_script:{file_name}"),
                InlineKeyboardButton(text=f"❌", callback_data=f"toggle_fav:{file_name}")
            ])
        
        buttons.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")])
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "search_files")
async def callback_search_files(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    files = user_files.get(user_id, [])
    
    text = f"""
╔═══════════════════════╗
    🔍 <b>SEARCH FILES</b> 🔍
╚═══════════════════════╝

📊 <b>Total Files:</b> {len(files)}

<b>File Types:</b>
🐍 Python: {sum(1 for f in files if f[1] == 'py')}
🟨 JavaScript: {sum(1 for f in files if f[1] == 'js')}
📦 ZIP: {sum(1 for f in files if f[1] == 'zip')}

━━━━━━━━━━━━━━━━━━━━
To search, use:
<code>/search filename</code>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📁 View All Files", callback_data="check_files")],
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "bot_speed")
async def callback_bot_speed(callback: types.CallbackQuery):
    start_time = datetime.now()
    await callback.answer("⚡ Testing...")
    end_time = datetime.now()
    speed = (end_time - start_time).total_seconds() * 1000
    
    if speed < 100:
        status = "🟢 Excellent"
        emoji = "🚀"
    elif speed < 300:
        status = "🟡 Good"
        emoji = "⚡"
    else:
        status = "🔴 Slow"
        emoji = "🐌"
    
    text = f"""
╔═══════════════════════╗
    ⚡ <b>SPEED TEST</b> ⚡
╚═══════════════════════╝

{emoji} <b>Response Time:</b> {speed:.2f}ms
📊 <b>Status:</b> {status}

🖥️ <b>Server Info:</b>
• CPU: {psutil.cpu_percent()}%
• Memory: {psutil.virtual_memory().percent}%
• Uptime: Online ✅

✨ Bot is running smoothly!
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Test Again", callback_data="bot_speed"),
         InlineKeyboardButton(text="🏠 Home", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")

@dp.callback_query(F.data == "statistics")
async def callback_statistics(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    
    user_file_count = len(user_files.get(user_id, []))
    user_fav_count = len(user_favorites.get(user_id, []))
    limit = get_user_file_limit(user_id)
    is_premium = user_id in user_subscriptions
    
    text = f"""
╔═══════════════════════╗
    📊 <b>YOUR STATISTICS</b> 📊
╚═══════════════════════╝

👤 <b>User:</b> {html.escape(callback.from_user.full_name)}
🆔 <b>ID:</b> <code>{user_id}</code>

━━━━━━━━━━━━━━━━━━━━
📦 <b>FILE STATISTICS:</b>

📁 Total Files: {user_file_count} (Unlimited ♾️)
⭐ Favorites: {user_fav_count}
💎 Account: Free 🆓 (Unlimited ♾️)
🚀 Running: {sum(1 for k in bot_scripts if k.startswith(f"{user_id}_"))}

━━━━━━━━━━━━━━━━━━━━
📈 <b>USAGE:</b>

📤 Uploads: {bot_stats.get('total_uploads', 0)}
📥 Downloads: {bot_stats.get('total_downloads', 0)}
▶️ Script Runs: {bot_stats.get('total_runs', 0)}

{'✅ Bot Status: Active' if not store.is_locked() else '🔒 Bot: Maintenance'}
"""
    
    if user_id in admin_ids:
        text += f"\n━━━━━━━━━━━━━━━━━━━━\n👑 <b>ADMIN STATS:</b>\n"
        text += f"👥 Total Users: {len(active_users)}\n"
        text += f"📁 Total Files: {sum(len(files) for files in user_files.values())}\n"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "help_info")
async def callback_help_info(callback: types.CallbackQuery):
    text = """
╔═══════════════════════╗
    ℹ️ <b>HELP & INFO</b> ℹ️
╚═══════════════════════╝

<b>🎯 HOW TO USE:</b>

1️⃣ <b>Upload Files:</b>
   • Click 'Upload File'
   • Send your .py, .js, or .zip file
   • File will be saved automatically

2️⃣ <b>Run Scripts:</b>
   • Go to 'My Files'
   • Click 'Run' on any file
   • Monitor script execution

3️⃣ <b>Manage Files:</b>
   • View all files in 'My Files'
   • Add to favorites with ⭐
   • Delete unwanted files

4️⃣ <b>Search:</b>
   • Use /search [filename]
   • Quick file lookup

━━━━━━━━━━━━━━━━━━━━
<b>💡 COMMANDS:</b>

/start - Start the bot
/help - Show this help
/search - Search files
/stats - Your statistics
/premium - Premium info

<b>Need help? Contact owner! 💬</b>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎯 Features", callback_data="all_features")],
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "all_features")
async def callback_all_features(callback: types.CallbackQuery):
    text = """
╔═══════════════════════╗
    🎯 <b>ALL FEATURES</b> 🎯
╚═══════════════════════╝

<b>✨ FREE USER FEATURES (12+):</b>

1. 📤 Upload Files (Python, JS, ZIP)
2. 📁 View & Manage Files
3. ⭐ Add to Favorites
4. 🔍 Search Files by Name
5. ▶️ Run Python Scripts
6. ▶️ Run JavaScript Scripts
7. 🛑 Stop Running Scripts
8. 📊 View Your Statistics
9. ⚡ Bot Speed Test
10. 📥 Download Your Files
11. 💾 View File Information
12. ℹ️ Help & Support
13. 🎯 Feature Discovery

━━━━━━━━━━━━━━━━━━━━
<b>💎 PREMIUM FEATURES:</b>

• 50 file upload limit (vs 20)
• Priority support
• Advanced analytics
• Faster processing
• Premium badge

━━━━━━━━━━━━━━━━━━━━
<b>🔥 Upgrade to Premium!</b>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Get Premium", callback_data="get_premium")],
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_bot_uptime")
async def callback_admin_bot_uptime(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if user_id not in admin_ids:
        await callback.answer("❌ Admin access required!", show_alert=True)
        return

    delta = datetime.now() - BOT_START_TIME
    days = delta.days
    hours, rem = divmod(delta.seconds, 3600)
    minutes, seconds = divmod(rem, 60)

    text = f"""╔═══════════════════════╗
    ⏱️ <b>BOT UPTIME</b> ⏱️
╚═══════════════════════╝

🟢 <b>Status:</b> Running
📅 <b>Started:</b> {BOT_START_TIME.strftime('%d %b %Y, %I:%M %p')}
⏳ <b>Uptime:</b> {days}d {hours}h {minutes}m {seconds}s"""

    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Back", callback_data="admin_panel")]
    ])
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_total_users_simple")
async def callback_admin_total_users_simple(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    if user_id not in admin_ids:
        await callback.answer("❌ Admin access required!", show_alert=True)
        return

    total_users = len(active_users)
    total_active_scripts = len(bot_scripts)

    text = f"""╔═══════════════════════╗
    👥 <b>TOTAL USERS</b> 👥
╚═══════════════════════╝

👤 <b>Total Users:</b> {total_users}
▶️ <b>Currently Running Scripts:</b> {total_active_scripts}"""

    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Back", callback_data="admin_panel")]
    ])
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data.startswith("toggle_fav:"))
async def callback_toggle_favorite(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    
    if user_id not in user_favorites:
        user_favorites[user_id] = []
    
    try:
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        
        if file_name in user_favorites[user_id]:
            user_favorites[user_id].remove(file_name)
            c.execute('DELETE FROM favorites WHERE user_id = ? AND file_name = ?', (user_id, file_name))
            await callback.answer("❌ Removed from favorites!", show_alert=True)
        else:
            user_favorites[user_id].append(file_name)
            c.execute('INSERT OR IGNORE INTO favorites (user_id, file_name) VALUES (?, ?)', (user_id, file_name))
            await callback.answer("⭐ Added to favorites!", show_alert=True)
        
        conn.commit()
        conn.close()
        
        await callback_check_files(callback)
        
    except Exception as e:
        logger.error(f"Error toggling favorite: {e}")
        await callback.answer(f"❌ Error: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("file_info:"))
async def callback_file_info(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    if not sandbox.valid_filename(file_name):
        await callback.answer("❌ Invalid file name!", show_alert=True)
        return
    
    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    file_path = user_folder / file_name
    
    if not file_path.exists() and b2_storage.enabled():
        try:
            await asyncio.to_thread(b2_storage.download_file, user_id, file_name, file_path)
        except Exception:
            logger.exception("B2 restore failed")
    if not file_path.exists():
        await callback.answer("❌ File not found locally or in B2!", show_alert=True)
        return
    
    file_size = file_path.stat().st_size
    file_size_mb = file_size / (1024 * 1024)
    file_ext = file_path.suffix
    modified_time = datetime.fromtimestamp(file_path.stat().st_mtime)
    
    is_favorite = file_name in user_favorites.get(user_id, [])
    
    text = f"""
╔═══════════════════════╗
    ℹ️ <b>FILE INFO</b> ℹ️
╚═══════════════════════╝

📄 <b>Name:</b> <code>{file_name}</code>

📦 <b>Type:</b> {file_ext.upper()} File
💾 <b>Size:</b> {file_size_mb:.2f} MB ({file_size} bytes)
📅 <b>Modified:</b> {modified_time.strftime('%Y-%m-%d %H:%M')}
⭐ <b>Favorite:</b> {'Yes ✨' if is_favorite else 'No'}

🔐 <b>MD5:</b> <code>{hashlib.md5(file_path.read_bytes()).hexdigest()[:16]}...</code>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Run", callback_data=f"run_script:{file_name}"),
         InlineKeyboardButton(text="🗑️ Delete", callback_data=f"delete_file:{file_name}")],
        [InlineKeyboardButton(text="📁 My Files", callback_data="check_files"),
         InlineKeyboardButton(text="🏠 Home", callback_data="back_to_main")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.message(F.document)
async def handle_document(message: types.Message):
    user_id = message.from_user.id
    
    if user_id in banned_users:
        await message.answer("🚫 You are banned from using this bot!")
        return
    
    if store.is_locked() and user_id not in admin_ids:
        await message.answer("🔒 Bot is currently locked!")
        return
    
    document = message.document
    import re as _re
    file_name = _re.sub(r"[^A-Za-z0-9._\- ]", "_", Path(document.file_name or "upload.bin").name).strip(" .")[:100] or "upload.bin"
    # Reject path components/control characters; Telegram filenames are untrusted input.
    if file_name != os.path.basename(file_name) or any(ord(ch) < 32 for ch in file_name) or file_name in (".", ".."):
        await message.answer("❌ Invalid filename.")
        return
    file_ext = os.path.splitext(file_name)[1].lower()
    
    if file_ext not in ['.py', '.js', '.zip']:
        await message.answer("❌ Only .py, .js, and .zip files are supported!")
        return
    
    current_files = len(user_files.get(user_id, []))
    limit = get_user_file_limit(user_id)
    upload_cap = get_user_upload_limit_mb(user_id) * 1024 * 1024
    if document.file_size and document.file_size > upload_cap:
        await message.answer(f'❌ File exceeds your plan limit ({get_user_upload_limit_mb(user_id)} MB). Use /premium for plan details.')
        return
    
    if current_files >= limit:
        await message.answer(f"❌ Upload limit reached! ({current_files}/{limit})\n\n💎 Upgrade to premium for more space!")
        return
    
    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    user_folder.mkdir(exist_ok=True)
    
    # Same file name uploaded again (e.g. every bot called bot.py)?
    # Keep the old one running and save the new one under a fresh name: bot_2.py, bot_3.py ...
    original_name = file_name
    existing = {n for n, _ in user_files.get(user_id, [])}
    if (user_folder / file_name).exists() or file_name in existing:
        stem, ext = os.path.splitext(original_name)
        n = 2
        while (user_folder / f"{stem}_{n}{ext}").exists() or f"{stem}_{n}{ext}" in existing:
            n += 1
        file_name = f"{stem}_{n}{ext}"

    file_path = user_folder / file_name
    
    try:
        file_size_kb = document.file_size / 1024
        
        same_name_note = f"ℹ️ Same name already exists, saved as <code>{file_name}</code>" if file_name != original_name else ""
        status_msg = await message.answer(
            premium_card("📤", "Preparing upload", file_name, file_size_kb, 0, "Getting ready", same_name_note),
            parse_mode="HTML"
        )
        
        await asyncio.sleep(0.3)
        await status_msg.edit_text(
            premium_card("📥", "Downloading your file", file_name, file_size_kb, 30, "Downloading from Telegram", same_name_note),
            parse_mode="HTML"
        )
        
        async with LiveStatus(status_msg, "Downloading your file", 
                              f"📄 <code>{file_name}</code>\n💾 {file_size_kb:.2f} KB",
                              new=False, delete_on_exit=False,
                              steps=["Downloading from Telegram", "Still downloading", "Almost there"]):
            await bot.download(document, destination=file_path)

        # Optional remote durable copy in Backblaze B2.
        if b2_storage.enabled():
            try:
                await asyncio.to_thread(b2_storage.upload_file, user_id, file_name, file_path)
            except Exception as r2_error:
                logger.exception("B2 upload failed")
                await message.answer("⚠️ File was saved locally, but Backblaze B2 backup failed. Check B2 settings.")
        
        await status_msg.edit_text(
            premium_card("💾", "Saving your file", file_name, file_size_kb, 70, "Saving to database"),
            parse_mode="HTML"
        )
        
        if user_id not in user_files:
            user_files[user_id] = []
        
        user_files[user_id].append((file_name, file_ext[1:]))
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        now = datetime.now().isoformat()
        c.execute('INSERT OR REPLACE INTO user_files (user_id, file_name, file_type, upload_date) VALUES (?, ?, ?, ?)',
                  (user_id, file_name, file_ext[1:], now))
        c.execute('UPDATE bot_stats SET stat_value = stat_value + 1 WHERE stat_name = ?', ('total_uploads',))
        conn.commit()
        conn.close()
        
        bot_stats['total_uploads'] = bot_stats.get('total_uploads', 0) + 1
        
        await status_msg.edit_text(
            premium_card("✅", "Finalizing", file_name, file_size_kb, 100, "Done"),
            parse_mode="HTML"
        )
        
        await asyncio.sleep(0.5)
        
        if file_ext == '.zip':
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📦 Extract ZIP", callback_data=f"extract_zip:{file_name}"),
                 InlineKeyboardButton(text="⭐ Add Favorite", callback_data=f"toggle_fav:{file_name}")],
                [InlineKeyboardButton(text="ℹ️ File Info", callback_data=f"file_info:{file_name}"),
                 InlineKeyboardButton(text="🗑️ Delete", callback_data=f"delete_file:{file_name}")],
                [InlineKeyboardButton(text="📁 My Files", callback_data="check_files"),
                 InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
            ])
        else:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🛑 Stop", callback_data=f"stop_file:{file_name}"),
                 InlineKeyboardButton(text="⭐ Add Favorite", callback_data=f"toggle_fav:{file_name}")],
                [InlineKeyboardButton(text="ℹ️ File Info", callback_data=f"file_info:{file_name}"),
                 InlineKeyboardButton(text="🗑️ Delete", callback_data=f"delete_file:{file_name}")],
                [InlineKeyboardButton(text="📁 My Files", callback_data="check_files"),
                 InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
            ])
        
        await status_msg.edit_text(
            f"""
╔═══════════════════════╗
    ✅ <b>UPLOAD SUCCESS!</b> ✅
╚═══════════════════════╝

📄 <b>File:</b> <code>{file_name}</code>
📦 <b>Type:</b> {file_ext[1:].upper()}
💾 <b>Size:</b> {document.file_size / 1024:.2f} KB
📊 <b>Usage:</b> {current_files + 1}/{limit} files

🎉 File uploaded successfully!{'' if file_ext == '.zip' else chr(10) + '🚀 Starting automatically...'}
""",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        if file_ext in ('.py', '.js'):
            t = asyncio.create_task(_auto_run_after_upload(message, file_name))
            _bg_tasks.add(t)
            t.add_done_callback(_bg_tasks.discard)
    except Exception as e:
        logger.error(f"Error uploading file: {e}")
        await message.answer(f"❌ Upload failed: {str(e)}")

import ast
import importlib.util

# import name -> pip package name (when they differ)
IMPORT_TO_PIP = {
    "telebot": "pyTelegramBotAPI", "PIL": "pillow", "bs4": "beautifulsoup4",
    "cv2": "opencv-python-headless", "yaml": "pyyaml", "dotenv": "python-dotenv",
    "telegram": "python-telegram-bot", "sklearn": "scikit-learn", "Crypto": "pycryptodome",
    "dateutil": "python-dateutil", "serial": "pyserial", "jwt": "pyjwt", "fitz": "pymupdf",
    "google": "google-api-python-client", "discord": "discord.py", "pyrogram": "pyrogram tgcrypto",
    "telethon": "telethon", "flask_cors": "flask-cors", "socks": "pysocks", "lxml": "lxml",
    "firebase_admin": "firebase-admin", "yt_dlp": "yt-dlp", "speech_recognition": "SpeechRecognition",
}

def _find_missing_packages(file_path: Path, folder: Path):
    """Read the script's imports and return pip packages that are not installed yet."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module.split(".")[0])
    local = {x.stem for x in folder.glob("*.py")} | {x.name for x in folder.iterdir() if x.is_dir()}
    missing = []
    for m in sorted(mods):
        if m in sys.stdlib_module_names or m in local:
            continue
        try:
            found = importlib.util.find_spec(m) is not None
        except Exception:
            found = False
        if not found:
            missing.extend(IMPORT_TO_PIP.get(m, m).split())
    return missing

def _run_pip(cmd, log_file, job, timeout=600):
    """Run pip so that the Cancel button (or the timeout) can really kill it."""
    p = subprocess.Popen(cmd, stdout=log_file, stderr=log_file, start_new_session=True)
    if job is not None:
        job["proc"] = p
    t0 = time.time()
    while p.poll() is None:
        if (job is not None and job["cancel"].is_set()) or time.time() - t0 > timeout:
            _kill_tree(p.pid, grace=1.0)
            return False
        time.sleep(0.4)
    return True

def _install_dependencies(file_path: Path, folder: Path, log_file, job=None):
    """Blocking: install requirements.txt + auto-detected missing packages. Run in a thread."""
    importlib.invalidate_caches()
    base = [sys.executable, "-m", "pip", "install", "--no-input", "--disable-pip-version-check"]
    req = folder / "requirements.txt"
    try:
        if req.exists():
            log_file.write("[HOST] Installing requirements.txt ...\n"); log_file.flush()
            _run_pip(base + ["-r", str(req)], log_file, job)
        if job is not None and job["cancel"].is_set():
            return
        missing = _find_missing_packages(file_path, folder)
        if missing:
            log_file.write(f"[HOST] Installing missing packages: {' '.join(missing)}\n"); log_file.flush()
            _run_pip(base + missing, log_file, job)
        importlib.invalidate_caches()
    except Exception as e:
        log_file.write(f"[HOST] Dependency install problem: {e}\n"); log_file.flush()

def _clean_child_env():
    """Hosted scripts must NOT inherit the host bot's secrets (token clash / leak)."""
    env = os.environ.copy()
    for k in ("BOT_TOKEN", "OWNER_ID", "ADMIN_ID", "UPDATE_CHANNEL", "YOUR_USERNAME"):
        env.pop(k, None)
    for k in list(env):
        if k.startswith(("B2_", "R2_", "AWS_")):
            env.pop(k, None)
    env["PYTHONUNBUFFERED"] = "1"
    return env

def _kill_tree(pid, grace=0):
    """INSTANT hard stop: SIGKILL the process, all its children and its whole process group.
    No waiting period - the script does not get a chance to keep running."""
    try:
        me = psutil.Process(pid)
        procs = me.children(recursive=True) + [me]
    except Exception:
        procs = []
    try:                                   # whole group at once (hosted scripts run in their own session)
        pgid = os.getpgid(pid)
        if pgid != os.getpgid(0):
            os.killpg(pgid, signal.SIGKILL)
    except Exception:
        pass
    for p in procs:                        # children that left the group (daemonised) are caught here
        try:
            p.kill()
        except Exception:
            pass

def _kill_by_path(file_path, tag=None):
    """Kill EVERY leftover process of this hosted file: same file path on the command line,
    or carrying this script's MKHOST_TAG (inherited by everything the script starts, even
    daemonised children). Also catches duplicates started by double-clicks."""
    target = str(file_path)
    me = os.getpid()
    for p in psutil.process_iter(['pid', 'cmdline']):
        try:
            if p.info['pid'] == me:
                continue
            hit = target in (p.info.get('cmdline') or [])
            if not hit and tag:
                hit = p.environ().get("MKHOST_TAG") == tag
            if hit:
                _kill_tree(p.info['pid'])
        except Exception:
            pass

def _kill_everything_under(folder):
    """Startup sweep: kill orphan hosted scripts left over from a previous bot run."""
    root = str(folder)
    me = os.getpid()
    for p in psutil.process_iter(['pid', 'cmdline']):
        try:
            if p.info['pid'] == me:
                continue
            hit = any(root in a for a in (p.info.get('cmdline') or []))
            if not hit:
                hit = "MKHOST_TAG" in p.environ()
            if hit:
                _kill_tree(p.info['pid'])
        except Exception:
            pass

def _stop_script_hard(script_key):
    """Stop a hosted script for real (docker container, process tree, orphans) and forget it."""
    info = bot_scripts.pop(script_key, None)
    if not info:
        return False
    lf = info.get('log_file')
    try:
        if lf and not lf.closed:
            lf.close()
    except Exception:
        pass
    _kill_tree(info['process'].pid)                      # instant
    if sandbox.MODE == "docker":
        try:
            sandbox.stop(info['script_owner_id'], info['file_name'])
        except Exception:
            pass
    _kill_by_path(Path(info['user_folder']) / info['file_name'], tag=script_key)
    try:
        info['process'].wait(timeout=1)                  # reap, SIGKILL cannot be ignored
    except Exception:
        pass
    return True

def _reap_dead_scripts():
    """Remove finished/crashed scripts so they can be started again."""
    for key in list(bot_scripts.keys()):
        info = bot_scripts[key]
        if info['process'].poll() is not None:
            lf = info.get('log_file')
            try:
                if lf and not lf.closed:
                    lf.close()
            except Exception:
                pass
            del bot_scripts[key]

@dp.callback_query(F.data.startswith("run_script:"))
async def callback_run_script(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]

    if not sandbox.valid_filename(file_name):
        await callback.answer("❌ Invalid file name!", show_alert=True)
        return

    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    file_path = user_folder / file_name

    if not file_path.exists():
        await callback.answer("❌ File not found!", show_alert=True)
        return

    use_docker = sandbox.MODE == "docker"
    if use_docker and not await asyncio.to_thread(sandbox.available):
        await callback.answer("❌ SANDBOX_MODE=docker but Docker is not available on this server.", show_alert=True)
        return

    _reap_dead_scripts()
    script_key = f"{user_id}_{file_name}"

    if script_key in bot_scripts:
        await callback.answer("⚠️ Script is already running!", show_alert=True)
        return
    if script_key in _loading_jobs:
        await callback.answer("⏳ Already loading, please wait or press Cancel.", show_alert=True)
        return

    file_ext = file_path.suffix.lower()
    if file_ext not in ('.py', '.js'):
        await callback.answer("❌ Cannot run this file type!", show_alert=True)
        return

    if running_count(user_id) >= get_user_running_limit(user_id):
        await callback.answer(f"Plan limit: {get_user_running_limit(user_id)} running script(s). Upgrade for more slots.", show_alert=True)
        return

    await callback.answer("⏳ Starting in your private sandbox... (packages install inside it, wait a bit)")

    try:
        log_file_path = user_folder / f"{file_path.stem}.log"
        log_file = open(log_file_path, 'w', encoding='utf-8', errors='replace')

        if use_docker:
            await asyncio.to_thread(sandbox.prepare_folder, user_id, user_folder)
            cmd = sandbox.build_command(user_id, file_name, user_folder, file_ext,
                                        premium=is_premium(user_id), admin=user_id in admin_ids)
            await asyncio.to_thread(sandbox.stop, user_id, file_name)
            popen_kw = dict(cwd=str(UPLOAD_BOTS_DIR),
                            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp"})
        else:
            if file_ext == '.py':
                job = {"cancel": threading.Event(), "proc": None}
                _loading_jobs[script_key] = job
                try:
                    async with LiveStatus(callback.message, "Server loading",
                                          f"📄 <code>{file_name}</code>\n📦 Installing required packages",
                                          cancel_data=f"cancel_load:{script_key}"):
                        await asyncio.to_thread(_install_dependencies, file_path, user_folder, log_file, job)
                finally:
                    _loading_jobs.pop(script_key, None)
                if job["cancel"].is_set():
                    try:
                        log_file.close()
                    except Exception:
                        pass
                    await callback.message.answer(f"🛑 <b>Cancelled.</b>\n📄 <code>{file_name}</code> was not started.", parse_mode="HTML")
                    return
                cmd = [sys.executable, "-u", str(file_path)]
            else:
                cmd = ['node', str(file_path)]
            _env = _clean_child_env()
            _env["MKHOST_TAG"] = script_key          # lets Stop find every process this script started
            popen_kw = dict(cwd=str(user_folder), env=_env)

        try:
            process = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True, **popen_kw)
        except FileNotFoundError:
            log_file.close()
            await callback.message.answer("❌ Required runtime (Node.js/Docker) is not installed on this server.")
            return

        bot_scripts[script_key] = {
            'process': process,
            'file_name': file_name,
            'script_owner_id': user_id,
            'start_time': datetime.now(),
            'user_folder': str(user_folder),
            'type': file_ext[1:],
            'log_file': log_file
        }

        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('UPDATE bot_stats SET stat_value = stat_value + 1 WHERE stat_name = ?', ('total_runs',))
        conn.commit()
        conn.close()
        bot_stats['total_runs'] = bot_stats.get('total_runs', 0) + 1

        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🛑 Stop Script", callback_data=f"stop_file:{file_name}")],
            [InlineKeyboardButton(text="📋 View Output", callback_data=f"view_log:{file_name}")],
            [InlineKeyboardButton(text="📁 My Files", callback_data="check_files"),
             InlineKeyboardButton(text="🏠 Home", callback_data="back_to_main")]
        ])

        started_text = (f"✅ <b>Script started!</b> (PID: {process.pid})\n📄 <code>{file_name}</code>\n\n"
                        f"Check <b>View Output</b> after a few seconds to see if it is running or crashed.")
        try:
            await callback.message.answer(started_text, reply_markup=keyboard, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"Started-message keyboard failed: {e}")
            await callback.message.answer(started_text + "\n\nOpen 📁 My Files to Stop it.", parse_mode="HTML")

        # crash check after 5 seconds -> tell the user immediately
        await asyncio.sleep(5)
        if process.poll() is not None:
            _reap_dead_scripts()
            try:
                tail = log_file_path.read_text(errors='replace').strip()[-1500:] or "(no output)"
            except Exception:
                tail = "(log unreadable)"
            await callback.message.answer(
                f"❌ <b>Script stopped (exit code {process.returncode})</b>\n\n<pre>{html.escape(tail)}</pre>",
                parse_mode="HTML"
            )

    except Exception as e:
        logger.error(f"Error running script: {e}")
        await callback.message.answer(f"❌ Error: {str(e)}")

@dp.callback_query(F.data.startswith("view_log:"))
async def callback_view_log(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    if not sandbox.valid_filename(file_name):
        await callback.answer("❌ Invalid file name!", show_alert=True)
        return
    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    file_stem = Path(file_name).stem
    log_path = user_folder / f"{file_stem}.log"

    if not log_path.exists():
        await callback.answer("❌ Koi log nahi mila. Pehle script run karo.", show_alert=True)
        return

    try:
        content = log_path.read_text(errors='replace').strip()
        script_key = f"{user_id}_{file_name}"
        _reap_dead_scripts()
        running_note = "🟢 Status: Running" if script_key in bot_scripts else "🔴 Status: Stopped/Exited"

        if not content:
            content = "(Abhi tak koi output nahi — script chup-chaap chal rahi hai)"
        elif len(content) > 3500:
            content = "...(truncated)...\n" + content[-3500:]

        text = f"""╔═══════════════════════╗
    📋 <b>SCRIPT OUTPUT</b> 📋
╚═══════════════════════╝

📄 <b>File:</b> <code>{file_name}</code>
{running_note}

<pre>{html.escape(content)}</pre>"""

        back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Refresh", callback_data=f"view_log:{file_name}")],
            [InlineKeyboardButton(text="📁 My Files", callback_data="check_files")]
        ])
        await callback.message.answer(text, reply_markup=back_keyboard, parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        await callback.answer(f"❌ Log read error: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("cancel_load:"))
async def callback_cancel_load(callback: types.CallbackQuery):
    key = callback.data.split(":", 1)[1]
    job = _loading_jobs.get(key)
    if not job:
        await callback.answer("Nothing to cancel.", show_alert=True)
        return
    if str(callback.from_user.id) != key.split("_", 1)[0] and callback.from_user.id not in admin_ids:
        await callback.answer("❌ This is not your script!", show_alert=True)
        return
    job["cancel"].set()
    proc = job.get("proc")
    if proc is not None:
        await asyncio.to_thread(_kill_tree, proc.pid, 1.0)
    await callback.answer("🛑 Cancelled")

@dp.callback_query(F.data.startswith("stop_file:"))
async def callback_stop_file(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    key = f"{user_id}_{file_name}"
    job = _loading_jobs.get(key)
    if job:                                              # still installing packages -> cancel that too
        job["cancel"].set()
        if job.get("proc") is not None:
            _kill_tree(job["proc"].pid)
    info = bot_scripts.get(key)
    if info:                                             # 1) SIGKILL right now, no thread hop, no waiting
        _kill_tree(info['process'].pid)
    try:                                                 # 2) answer immediately so the button stops spinning
        await callback.answer("🛑 Stopped!" if (info or job) else "Already stopped.")
    except Exception:
        pass
    # 3) cleanup in the background: log file, bookkeeping, leftover/duplicate processes
    await asyncio.to_thread(_stop_script_hard, key)
    if sandbox.valid_filename(file_name):
        await asyncio.to_thread(_kill_by_path, UPLOAD_BOTS_DIR / str(user_id) / file_name, key)
    try:
        await callback_check_files(callback)
    except Exception:
        pass

@dp.callback_query(F.data.startswith("stop_script:"))
async def callback_stop_script(callback: types.CallbackQuery):
    script_key = callback.data.split(":", 1)[1]

    if script_key not in bot_scripts:
        await callback.answer("❌ Script not found or already stopped!", show_alert=True)
        return

    script_info = bot_scripts[script_key]
    if callback.from_user.id != script_info['script_owner_id'] and callback.from_user.id not in admin_ids:
        await callback.answer("❌ This is not your script!", show_alert=True)
        return

    try:
        await asyncio.to_thread(_stop_script_hard, script_key)

        await callback.answer("✅ Script stopped successfully!", show_alert=True)

        if callback.from_user.id in admin_ids:
            await callback.message.edit_text("🛑 Script stopped!", parse_mode="HTML")
        else:
            await callback_back_to_main(callback)

    except Exception as e:
        logger.error(f"Error stopping script: {e}")
        await callback.answer(f"❌ Error: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("extract_zip:"))
async def callback_extract_zip(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    
    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    zip_path = user_folder / file_name
    
    if not zip_path.exists():
        await callback.answer("❌ ZIP file not found!", show_alert=True)
        return
    
    if not zipfile.is_zipfile(zip_path):
        await callback.answer("❌ Invalid ZIP file!", show_alert=True)
        return
    
    try:
        status_text = f"""
╔═══════════════════════╗
    📦 <b>EXTRACTING ZIP</b> 📦
╚═══════════════════════╝

📄 File: <code>{file_name}</code>
⏳ Status: <b>Extracting...</b>

Please wait...
"""
        await callback.message.edit_text(status_text, parse_mode="HTML")
        
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            all_files = [n for n in zip_ref.namelist() if not n.startswith('__MACOSX')]
            # strip a single common top-level folder so files land directly in user_folder
            tops = {n.split('/')[0] for n in all_files if n.strip('/')}
            strip = (len(tops) == 1 and all(('/' in n) for n in all_files if n.strip('/') and not n.endswith('/'))
                     and not any(t.lower().endswith(('.py', '.js')) for t in tops))
            members = zip_ref.infolist()
            if len(members) > 500:
                raise ValueError("ZIP contains too many entries (limit: 500).")
            declared_total = sum(m.file_size for m in members if not m.is_dir())
            if declared_total > get_user_upload_limit_mb(user_id) * 1024 * 1024:
                raise ValueError("ZIP uncompressed contents exceed your upload quota.")
            base_dir = user_folder.resolve()
            for member in members:
                if member.filename.startswith('__MACOSX') or member.is_dir():
                    continue
                rel = member.filename.split('/', 1)[1] if strip else member.filename
                if not rel:
                    continue
                dest = (base_dir / rel).resolve()
                # Path containment check (avoid prefix-based sibling bypasses).
                if dest != base_dir and base_dir not in dest.parents:
                    raise ValueError("Unsafe ZIP path detected.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zip_ref.open(member) as src, open(dest, 'wb') as out:
                    copied = 0
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk: break
                        copied += len(chunk)
                        if copied > member.file_size or copied > get_user_upload_limit_mb(user_id) * 1024 * 1024:
                            raise ValueError("ZIP member exceeded allowed size.")
                        out.write(chunk)
            if strip:
                all_files = [n.split('/', 1)[1] for n in all_files if '/' in n.strip('/') and not n.endswith('/')]
        
        registered_files = []
        initial_registered_count = len(user_files.get(user_id, []))
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        now = datetime.now().isoformat()
        
        for extracted_file in all_files:
            if extracted_file.endswith('/'):
                continue
            if initial_registered_count + len(registered_files) >= get_user_file_limit(user_id):
                break
            
            file_path = Path(extracted_file)
            file_ext = file_path.suffix.lower()
            
            if file_ext in ['.py', '.js']:
                just_name = file_path.name
                
                # Agar file kisi subfolder mein extract hui hai, use root user_folder mein move karo
                # taaki baad mein run karte waqt file mil jaye (registration sirf naam track karta hai)
                extracted_full_path = user_folder / extracted_file
                target_path = user_folder / just_name
                if extracted_full_path.exists() and extracted_full_path != target_path:
                    if not target_path.exists():
                        shutil.copy2(extracted_full_path, target_path)
                        just_name = target_path.name
                    else:
                        # Naam already exist karta hai to unique bana do (overwrite se bachne ke liye)
                        stem, suf = target_path.stem, target_path.suffix
                        counter = 1
                        new_target = user_folder / f"{stem}_{counter}{suf}"
                        while new_target.exists():
                            counter += 1
                            new_target = user_folder / f"{stem}_{counter}{suf}"
                        shutil.copy2(extracted_full_path, new_target)
                        just_name = new_target.name
                
                if user_id not in user_files:
                    user_files[user_id] = []
                
                user_files[user_id].append((just_name, file_ext[1:]))
                
                c.execute('INSERT OR REPLACE INTO user_files (user_id, file_name, file_type, upload_date) VALUES (?, ?, ?, ?)',
                          (user_id, just_name, file_ext[1:], now))
                
                registered_files.append(just_name)
        
        if user_id in user_files:
            user_files[user_id] = [f for f in user_files[user_id] if f[0] != file_name]
        
        c.execute('DELETE FROM user_files WHERE user_id = ? AND file_name = ?', (user_id, file_name))
        c.execute('DELETE FROM favorites WHERE user_id = ? AND file_name = ?', (user_id, file_name))
        conn.commit()
        conn.close()
        
        if zip_path.exists():
            zip_path.unlink()
        
        registered_text = "\n".join([f"  • <code>{f}</code>" for f in registered_files[:10]])
        if len(registered_files) > 10:
            registered_text += f"\n  ... and {len(registered_files) - 10} more files"
        elif len(registered_files) == 0:
            registered_text = "  <i>No .py or .js files found</i>"
        
        current_count = len(user_files.get(user_id, []))
        limit = get_user_file_limit(user_id)
        
        success_text = f"""
╔═══════════════════════╗
    ✅ <b>EXTRACTION SUCCESS!</b> ✅
╚═══════════════════════╝

📄 <b>ZIP File:</b> <code>{file_name}</code>
📊 <b>Total Extracted:</b> {len(all_files)} files
✅ <b>Registered:</b> {len(registered_files)} files (.py, .js)
🗑️ <b>ZIP Deleted:</b> Automatically

<b>📋 Registered Files:</b>
{registered_text}

📦 <b>Your Files:</b> {current_count} (Unlimited ♾️)

✨ Extraction completed successfully!
"""
        
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📁 My Files", callback_data="check_files"),
             InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
        ])
        
        await callback.message.edit_text(success_text, reply_markup=keyboard, parse_mode="HTML")
        await callback.answer("✅ ZIP extracted & registered!")
        
    except zipfile.BadZipFile:
        await callback.answer("❌ Corrupted ZIP file!", show_alert=True)
    except Exception as e:
        logger.error(f"Error extracting ZIP: {e}")
        await callback.answer(f"❌ Extraction failed: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("delete_file:"))
async def callback_delete_file(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    file_name = callback.data.split(":", 1)[1]
    if not sandbox.valid_filename(file_name):
        await callback.answer("❌ Invalid file name!", show_alert=True)
        return
    
    user_folder = UPLOAD_BOTS_DIR / str(user_id)
    file_path = user_folder / file_name
    
    try:
        # stop it first (really kill it), then remove the file and its log
        await asyncio.to_thread(_stop_script_hard, f"{user_id}_{file_name}")
        await asyncio.to_thread(_kill_by_path, file_path, f"{user_id}_{file_name}")
        if file_path.exists():
            file_path.unlink()
        for extra in (user_folder / f"{file_path.stem}.log",):
            try:
                if extra.exists():
                    extra.unlink()
            except Exception:
                pass
        shutil.rmtree(user_folder / "__pycache__", ignore_errors=True)
        if b2_storage.enabled():
            try:
                await asyncio.to_thread(b2_storage.delete_file, user_id, file_name)
            except Exception:
                logger.exception("B2 delete failed")
        
        if user_id in user_files:
            user_files[user_id] = [f for f in user_files[user_id] if f[0] != file_name]
        
        if file_name in user_favorites.get(user_id, []):
            user_favorites[user_id].remove(file_name)
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('DELETE FROM user_files WHERE user_id = ? AND file_name = ?', (user_id, file_name))
        c.execute('DELETE FROM favorites WHERE user_id = ? AND file_name = ?', (user_id, file_name))
        conn.commit()
        conn.close()
        
        await callback.answer("✅ File deleted successfully!", show_alert=True)
        await callback_check_files(callback)
        
    except Exception as e:
        logger.error(f"Error deleting file: {e}")
        await callback.answer(f"❌ Error: {str(e)}", show_alert=True)

@dp.callback_query(F.data == "admin_total_users")
async def callback_admin_total_users(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    user_list = "\n".join([f"• <code>{uid}</code>" for uid in list(active_users)[:15]])
    text = f"""
╔═══════════════════════╗
    👥 <b>USER STATISTICS</b> 👥
╚═══════════════════════╝

📊 <b>Total Users:</b> {len(active_users)}
🚫 <b>Banned:</b> {len(banned_users)}
✅ <b>Active:</b> {len(active_users) - len(banned_users)}

<b>📝 Recent Users (15):</b>
{user_list}

{'...' if len(active_users) > 15 else ''}
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_total_files")
async def callback_admin_total_files(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    total_files = sum(len(files) for files in user_files.values())
    py_files = sum(1 for files in user_files.values() for f in files if f[1] == 'py')
    js_files = sum(1 for files in user_files.values() for f in files if f[1] == 'js')
    zip_files = sum(1 for files in user_files.values() for f in files if f[1] == 'zip')
    
    text = f"""
╔═══════════════════════╗
    📁 <b>FILE STATISTICS</b> 📁
╚═══════════════════════╝

📊 <b>Total Files:</b> {total_files}

<b>📦 By Type:</b>
🐍 Python: {py_files}
🟨 JavaScript: {js_files}
📦 ZIP: {zip_files}

<b>📈 Top Users:</b>
"""
    
    top_users = sorted(user_files.items(), key=lambda x: len(x[1]), reverse=True)[:5]
    for user_id, files in top_users:
        text += f"• User <code>{user_id}</code>: {len(files)} files\n"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_running_scripts")
async def callback_admin_running_scripts(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    if not bot_scripts:
        text = """
╔═══════════════════════╗
    🚀 <b>RUNNING SCRIPTS</b> 🚀
╚═══════════════════════╝

💤 No scripts running currently
"""
        buttons = []
    else:
        text = f"""
╔═══════════════════════╗
    🚀 <b>RUNNING ({len(bot_scripts)})</b> 🚀
╚═══════════════════════╝

"""
        buttons = []
        for script_key, info in bot_scripts.items():
            runtime = (datetime.now() - info['start_time']).total_seconds()
            text += f"🔸 <code>{info['file_name']}</code>\n"
            text += f"   PID: {info['process'].pid} | User: {info['script_owner_id']}\n"
            text += f"   Runtime: {int(runtime)}s\n\n"
            buttons.append([InlineKeyboardButton(
                text=f"🛑 Stop {info['file_name'][:15]}", 
                callback_data=f"stop_script:{script_key}"
            )])
    
    buttons.append([InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")])
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_premium_users")
async def callback_admin_premium_users(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    premium_users = [(u, data) for u, data in user_subscriptions.items() if data['expiry'] > datetime.now()]
    
    if not premium_users:
        text = """
╔═══════════════════════╗
    💎 <b>PREMIUM USERS</b> 💎
╚═══════════════════════╝

No active premium subscriptions.
"""
    else:
        text = f"""
╔═══════════════════════╗
    💎 <b>PREMIUM ({len(premium_users)})</b> 💎
╚═══════════════════════╝

"""
        for user_id, data in premium_users:
            expiry_date = data['expiry'].strftime('%Y-%m-%d')
            text += f"💎 User <code>{user_id}</code>\n   Expires: {expiry_date}\n\n"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Add Premium", callback_data="add_premium")],
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_analytics")
async def callback_admin_analytics(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = f"""
╔═══════════════════════╗
    📊 <b>BOT ANALYTICS</b> 📊
╚═══════════════════════╝

<b>📈 GLOBAL STATS:</b>

📤 Total Uploads: {bot_stats.get('total_uploads', 0)}
📥 Total Downloads: {bot_stats.get('total_downloads', 0)}
▶️ Script Runs: {bot_stats.get('total_runs', 0)}
👥 Total Users: {len(active_users)}
📁 Total Files: {sum(len(files) for files in user_files.values())}
🚀 Running Now: {len(bot_scripts)}
⭐ Total Favorites: {sum(len(favs) for favs in user_favorites.values())}

<b>💎 PREMIUM:</b>
Active: {len([u for u in user_subscriptions if user_subscriptions[u]['expiry'] > datetime.now()])}
Expired: {len([u for u in user_subscriptions if user_subscriptions[u]['expiry'] <= datetime.now()])}

<b>🛡️ SECURITY:</b>
Banned Users: {len(banned_users)}
Admins: {len(admin_ids)}
Bot Status: {'🔒 Locked' if store.is_locked() else '✅ Active'}
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_system_status")
async def callback_admin_system_status(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    cpu = psutil.cpu_percent(interval=1)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage('/')
    
    text = f"""
╔═══════════════════════╗
    ⚙️ <b>SYSTEM STATUS</b> ⚙️
╚═══════════════════════╝

<b>💻 CPU:</b>
Usage: {cpu}%
{'🟢 Normal' if cpu < 70 else '🟡 High' if cpu < 90 else '🔴 Critical'}

<b>🧠 MEMORY:</b>
Used: {memory.percent}%
Free: {memory.available / (1024**3):.1f} GB
Total: {memory.total / (1024**3):.1f} GB

<b>💾 DISK:</b>
Used: {disk.percent}%
Free: {disk.free / (1024**3):.1f} GB
Total: {disk.total / (1024**3):.1f} GB

<b>🤖 BOT STATUS:</b>
Status: {'🔒 Locked' if store.is_locked() else '✅ Running'}
Scripts: {len(bot_scripts)} active
Uptime: ✅ Online
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Refresh", callback_data="admin_system_status")],
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_add_admin")
async def callback_admin_add_admin(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = """
╔═══════════════════════╗
    ➕ <b>ADD ADMIN</b> ➕
╚═══════════════════════╝

To add a new admin, use:
<code>/addadmin USER_ID</code>

<b>Example:</b>
<code>/addadmin 123456789</code>

The user will get full admin privileges!
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_remove_admin")
async def callback_admin_remove_admin(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = f"""
╔═══════════════════════╗
    ➖ <b>REMOVE ADMIN</b> ➖
╚═══════════════════════╝

<b>Current Admins ({len(admin_ids)}):</b>

"""
    
    for admin_id in admin_ids:
        text += f"👑 <code>{admin_id}</code>\n"
    
    text += "\n<b>To remove:</b>\n<code>/removeadmin USER_ID</code>"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_ban_user")
async def callback_admin_ban_user(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = f"""
╔═══════════════════════╗
    🚫 <b>BAN USER</b> 🚫
╚═══════════════════════╝

<b>Currently Banned:</b> {len(banned_users)} users

To ban a user, use:
<code>/ban USER_ID REASON</code>

<b>Example:</b>
<code>/ban 123456789 Spam</code>

Banned users cannot use the bot!
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_unban_user")
async def callback_admin_unban_user(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = f"""
╔═══════════════════════╗
    ✅ <b>UNBAN USER</b> ✅
╚═══════════════════════╝

<b>Banned Users:</b> {len(banned_users)}

"""
    
    if banned_users:
        text += "<b>List:</b>\n"
        for ban_id in list(banned_users)[:10]:
            text += f"🚫 <code>{ban_id}</code>\n"
    
    text += "\n<b>To unban:</b>\n<code>/unban USER_ID</code>"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "broadcast")
async def callback_broadcast(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = f"""
╔═══════════════════════╗
    📢 <b>BROADCAST</b> 📢
╚═══════════════════════╝

Send a message to all users!

<b>Total Recipients:</b> {len(active_users)}

<b>Command:</b>
<code>/broadcast Your message here</code>

⚠️ Use this feature responsibly!
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "add_premium")
async def callback_add_premium(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = """
╔═══════════════════════╗
    💎 <b>ADD PREMIUM</b> 💎
╚═══════════════════════╝

Give premium access to users!

<b>Command:</b>
<code>/addpremium USER_ID DAYS</code>

<b>Examples:</b>
<code>/addpremium 123456789 30</code> (30 days)
<code>/addpremium 987654321 7</code> (7 days)

Premium benefits:
• 50 file limit (vs 20)
• Priority support
• Premium badge
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_clean_files")
async def callback_admin_clean_files(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = """
╔═══════════════════════╗
    🗑️ <b>CLEAN FILES</b> 🗑️
╚═══════════════════════╝

Clean old or unused files from the system.

<b>Options:</b>
• Delete files older than 30 days
• Remove files from banned users
• Clean temp/log files

<b>Command:</b>
<code>/clean OPTION</code>

⚠️ This action cannot be undone!
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_backup_db")
async def callback_admin_backup_db(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    try:
        backup_path = IROTECH_DIR / f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        
        conn = sqlite3.connect(DATABASE_PATH)
        backup_conn = sqlite3.connect(backup_path)
        conn.backup(backup_conn)
        backup_conn.close()
        conn.close()
        
        await callback.answer("✅ Database backed up!", show_alert=True)
        
        await callback.message.answer_document(
            FSInputFile(backup_path),
            caption="💾 <b>Database Backup</b>\n\nCreated: " + datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            parse_mode="HTML"
        )
        
        backup_path.unlink()
        
    except Exception as e:
        logger.error(f"Backup error: {e}")
        await callback.answer(f"❌ Backup failed: {str(e)}", show_alert=True)

@dp.callback_query(F.data == "admin_view_logs")
async def callback_admin_view_logs(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    
    text = """
╔═══════════════════════╗
    📝 <b>SYSTEM LOGS</b> 📝
╚═══════════════════════╝

View bot logs and activity.

<b>Available Logs:</b>
• Error logs
• User activity
• Script executions
• Admin actions

Logs are stored in the system directory.
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_restart_bot")
async def callback_admin_restart_bot(callback: types.CallbackQuery):
    if callback.from_user.id != OWNER_ID:
        await callback.answer("❌ Owner only!", show_alert=True)
        return
    
    text = """
╔═══════════════════════╗
    🔄 <b>RESTART BOT</b> 🔄
╚═══════════════════════╝

⚠️ <b>WARNING:</b>
This will restart the entire bot!

All running scripts will be stopped.
Users may experience brief downtime.

<b>Only use if necessary!</b>

Use <code>/restart</code> to confirm.
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Admin Panel", callback_data="admin_panel")]
    ])
    
    await callback.message.edit_text(text, reply_markup=back_keyboard, parse_mode="HTML")
    await callback.answer()

@dp.message(Command("addadmin"))
async def cmd_add_admin(message: types.Message):
    if message.from_user.id != OWNER_ID:
        await message.answer("❌ Only the owner can add admins! Use 🛠 Admin Panel → 👑 Admins.")
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.answer("Usage: /addadmin USER_ID")
            return
        
        new_admin_id = int(args[1])
        
        if new_admin_id in admin_ids:
            await message.answer(f"✅ User {new_admin_id} is already an admin!")
            return
        
        admin_ids.add(new_admin_id)
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (new_admin_id,))
        conn.commit()
        conn.close()
        
        await message.answer(f"✅ User <code>{new_admin_id}</code> added as admin!", parse_mode="HTML")
        
    except ValueError:
        await message.answer("❌ Invalid USER_ID!")
    except Exception as e:
        logger.error(f"Error adding admin: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("removeadmin"))
async def cmd_remove_admin(message: types.Message):
    if message.from_user.id != OWNER_ID:
        await message.answer("❌ Only owner can remove admins!")
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.answer("Usage: /removeadmin USER_ID")
            return
        
        remove_admin_id = int(args[1])
        
        if remove_admin_id == OWNER_ID:
            await message.answer("❌ Cannot remove owner!")
            return
        
        if remove_admin_id not in admin_ids:
            await message.answer(f"❌ User {remove_admin_id} is not an admin!")
            return
        
        admin_ids.remove(remove_admin_id)
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('DELETE FROM admins WHERE user_id = ?', (remove_admin_id,))
        conn.commit()
        conn.close()
        
        await message.answer(f"✅ User <code>{remove_admin_id}</code> removed from admins!", parse_mode="HTML")
        
    except ValueError:
        await message.answer("❌ Invalid USER_ID!")
    except Exception as e:
        logger.error(f"Error removing admin: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("ban"))
async def cmd_ban_user(message: types.Message):
    if message.from_user.id not in admin_ids:
        await message.answer("❌ Permission denied!")
        return
    
    try:
        args = message.text.split(maxsplit=2)
        if len(args) < 2:
            await message.answer("Usage: /ban USER_ID [REASON]")
            return
        
        ban_user_id = int(args[1])
        reason = args[2] if len(args) > 2 else "No reason provided"
        
        if ban_user_id in admin_ids:
            await message.answer("❌ Cannot ban an admin!")
            return
        
        banned_users.add(ban_user_id)
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('INSERT OR REPLACE INTO banned_users (user_id, banned_date, reason) VALUES (?, ?, ?)',
                  (ban_user_id, datetime.now().isoformat(), reason))
        conn.commit()
        conn.close()
        
        await message.answer(f"🚫 User <code>{ban_user_id}</code> has been banned!\n\nReason: {reason}", parse_mode="HTML")
        
    except ValueError:
        await message.answer("❌ Invalid USER_ID!")
    except Exception as e:
        logger.error(f"Error banning user: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("unban"))
async def cmd_unban_user(message: types.Message):
    if message.from_user.id not in admin_ids:
        await message.answer("❌ Permission denied!")
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.answer("Usage: /unban USER_ID")
            return
        
        unban_user_id = int(args[1])
        
        if unban_user_id not in banned_users:
            await message.answer(f"❌ User {unban_user_id} is not banned!")
            return
        
        banned_users.remove(unban_user_id)
        
        conn = sqlite3.connect(DATABASE_PATH)
        c = conn.cursor()
        c.execute('DELETE FROM banned_users WHERE user_id = ?', (unban_user_id,))
        conn.commit()
        conn.close()
        
        await message.answer(f"✅ User <code>{unban_user_id}</code> has been unbanned!", parse_mode="HTML")
        
    except ValueError:
        await message.answer("❌ Invalid USER_ID!")
    except Exception as e:
        logger.error(f"Error unbanning user: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("broadcast"))
async def cmd_broadcast(message: types.Message):
    if message.from_user.id not in admin_ids:
        await message.answer("❌ Permission denied!")
        return
    
    try:
        broadcast_text = message.text.replace("/broadcast", "", 1).strip()
        
        if not broadcast_text:
            await message.answer("Usage: /broadcast Your message here")
            return
        
        sent_count = 0
        failed_count = 0
        
        status_msg = await message.answer(f"📢 Broadcasting to {len(active_users)} users...")
        
        for user_id in active_users:
            if user_id in banned_users:
                continue
            
            try:
                await bot.send_message(user_id, f"📢 <b>Announcement:</b>\n\n{broadcast_text}", parse_mode="HTML")
                sent_count += 1
                await asyncio.sleep(0.05)
            except Exception as e:
                logger.error(f"Failed to send to {user_id}: {e}")
                failed_count += 1
        
        await status_msg.edit_text(
            f"✅ <b>Broadcast Complete!</b>\n\n"
            f"✅ Sent: {sent_count}\n"
            f"❌ Failed: {failed_count}",
            parse_mode="HTML"
        )
        
    except Exception as e:
        logger.error(f"Error broadcasting: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("search"))
async def cmd_search_files(message: types.Message):
    user_id = message.from_user.id
    
    try:
        args = message.text.split(maxsplit=1)
        if len(args) < 2:
            await message.answer("Usage: /search filename")
            return
        
        search_term = args[1].lower()
        user_file_list = user_files.get(user_id, [])
        
        matches = [f for f in user_file_list if search_term in f[0].lower()]
        
        if not matches:
            await message.answer(f"🔍 No files found matching '<code>{search_term}</code>'", parse_mode="HTML")
            return
        
        text = f"🔍 <b>Search Results ({len(matches)}):</b>\n\n"
        
        for file_name, file_type in matches:
            icon = "🐍" if file_type == "py" else "🟨" if file_type == "js" else "📦"
            text += f"{icon} <code>{file_name}</code>\n"
        
        await message.answer(text, parse_mode="HTML")
        
    except Exception as e:
        logger.error(f"Search error: {e}")
        await message.answer(f"❌ Error: {str(e)}")

@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    text = """
╔═══════════════════════╗
    ℹ️ <b>HELP & INFO</b> ℹ️
╚═══════════════════════╝

<b>🎯 HOW TO USE:</b>

1️⃣ <b>Upload Files:</b>
   • Click 'Upload File'
   • Send your .py, .js, or .zip file
   • File will be saved automatically

2️⃣ <b>Run Scripts:</b>
   • Go to 'My Files'
   • Click 'Run' on any file
   • Monitor script execution

3️⃣ <b>Manage Files:</b>
   • View all files in 'My Files'
   • Add to favorites with ⭐
   • Delete unwanted files

4️⃣ <b>Search:</b>
   • Use /search [filename]
   • Quick file lookup

━━━━━━━━━━━━━━━━━━━━
<b>💡 COMMANDS:</b>

/start - Start the bot
/help - Show this help
/search - Search files
/stats - Your statistics
/premium - Premium info

<b>Need help? Contact owner! 💬</b>
"""
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎯 Features", callback_data="all_features")],
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await message.answer(text, reply_markup=back_keyboard, parse_mode="HTML")

@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    user_id = message.from_user.id
    user_file_count = len(user_files.get(user_id, []))
    user_fav_count = len(user_favorites.get(user_id, []))
    is_premium = user_id in user_subscriptions and user_subscriptions[user_id]['expiry'] > datetime.now()
    
    text = f"""
╔═══════════════════════╗
    📊 <b>YOUR STATISTICS</b> 📊
╚═══════════════════════╝

<b>👤 USER INFO:</b>

🆔 User ID: <code>{user_id}</code>
👤 Name: {html.escape(message.from_user.full_name)}
📦 Files Uploaded: {user_file_count} (Unlimited ♾️)
⭐ Favorites: {user_fav_count}
💎 Account: Free 🆓 (Unlimited ♾️)
🚀 Running: {sum(1 for k in bot_scripts if k.startswith(f"{user_id}_"))}

━━━━━━━━━━━━━━━━━━━━
📈 <b>USAGE:</b>

📤 Uploads: {bot_stats.get('total_uploads', 0)}
📥 Downloads: {bot_stats.get('total_downloads', 0)}
▶️ Script Runs: {bot_stats.get('total_runs', 0)}

{'✅ Bot Status: Active' if not store.is_locked() else '🔒 Bot: Maintenance'}
"""
    
    if user_id in admin_ids:
        text += f"\n━━━━━━━━━━━━━━━━━━━━\n👑 <b>ADMIN STATS:</b>\n"
        text += f"👥 Total Users: {len(active_users)}\n"
        text += f"📁 Total Files: {sum(len(files) for files in user_files.values())}\n"
    
    back_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]
    ])
    
    await message.answer(text, reply_markup=back_keyboard, parse_mode="HTML")


# Tier dashboard and persistent reply keyboard navigation
class _MsgAsCallback:
    """Lets the inline-button handlers also answer reply-keyboard buttons (edit_text -> new message)."""
    def __init__(self, message):
        self.from_user = message.from_user
        self.data = ""
        outer = message
        class _M:
            async def edit_text(_s, *a, **k):
                return await outer.answer(*a, **k)
            def __getattr__(_s, name):
                return getattr(outer, name)
        self.message = _M()
    async def answer(self, *a, **k):
        return None

@dp.message(F.text == "📤 Upload")
async def reply_upload(message: types.Message):
    await callback_upload_file(_MsgAsCallback(message))

@dp.message(F.text == "📁 My Files")
async def reply_files(message: types.Message):
    await callback_check_files(_MsgAsCallback(message))

@dp.message(F.text == "📊 Dashboard")
async def reply_dashboard(message: types.Message):
    uid=message.from_user.id
    plan="PREMIUM 💎" if is_premium(uid) else "FREE"
    expiry=user_subscriptions.get(uid,{}).get("expiry")
    files=len(user_files.get(uid,[]))
    text=(f"<b>HOSTING DASHBOARD</b>\n\nPlan: {plan}\nFiles: {files}/{get_user_file_limit(uid)}\n"
          f"Upload limit: {get_user_upload_limit_mb(uid)} MB\nRunning scripts: {running_count(uid)}/{get_user_running_limit(uid)}")
    if expiry and is_premium(uid): text += f"\nExpires: {expiry.strftime('%Y-%m-%d %H:%M')}"
    await message.answer(text,parse_mode="HTML",reply_markup=get_main_keyboard(uid))

@dp.message(F.text == "⚡ Bot Speed")
async def reply_speed(message: types.Message):
    await callback_bot_speed(_MsgAsCallback(message))

@dp.message(F.text == "🆘 Help")
async def reply_help(message: types.Message):
    await callback_help_info(_MsgAsCallback(message))

@dp.message(Command("setlimit"))
async def admin_set_limit(message: types.Message):
    if message.from_user.id not in admin_ids:
        return await message.answer("Admin only.")
    parts=(message.text or "").split()
    if len(parts)!=4:
        return await message.answer("Usage: /setlimit free|premium upload_mb|files|running VALUE\nExample: /setlimit premium upload_mb 2048")
    tier,kind,raw=parts[1].lower(),parts[2].lower(),parts[3]
    if tier not in ("free","premium") or kind not in ("upload_mb","files","running"):
        return await message.answer("Invalid tier or quota type.")
    try: value=int(raw)
    except ValueError: return await message.answer("Enter a whole number.")
    if not 1<=value<=100000: return await message.answer("Value must be 1–100000.")
    save_quota(tier+"_"+kind,value)
    unit="MB" if kind=="upload_mb" else ("files" if kind=="files" else "running scripts")
    await message.answer(f"Saved: {tier.title()} {unit} = {value}")

@dp.message(Command("limits"))
async def admin_show_limits(message: types.Message):
    if message.from_user.id not in admin_ids:
        return await message.answer("Admin only.")
    lines=["Current limits:"]
    for tier in ("free","premium"):
        lines.append(f"{tier.title()}: {quota_value(tier+'_upload_mb')} MB, {quota_value(tier+'_files')} files, {quota_value(tier+'_running')} running")
    lines.append("Example: /setlimit premium upload_mb 2048")
    await message.answer("\n".join(lines))

@dp.message(Command("plan"))
async def cmd_plan(message: types.Message):
    await reply_dashboard(message)


admin_ext.setup(
    dp=dp, bot=bot, logger=logger, DATABASE_PATH=DATABASE_PATH, OWNER_ID=OWNER_ID, ADMIN_ID=ADMIN_ID,
    UPDATE_CHANNEL=UPDATE_CHANNEL, YOUR_USERNAME=YOUR_USERNAME, admin_ids=admin_ids, banned_users=banned_users, active_users=active_users,
    user_subscriptions=user_subscriptions, user_files=user_files, is_premium=is_premium,
    quota_value=quota_value, save_quota=save_quota, welcome=welcome, reply_kb=get_reply_keyboard,
)
links.setup(dp)
docs_support.setup(dp)


async def web_server():
    app = web.Application()
    
    async def handle(request):
        return web.Response(text="🚀 Advanced File Host Bot - Powered by Aiogram & Aiohttp!")
    
    app.router.add_get('/', handle)
    
    runner = web.AppRunner(app)
    await runner.setup()
    PORT = int(os.getenv('SERVER_PORT') or os.getenv('PORT') or 5000)
    site = web.TCPSite(runner, '0.0.0.0', PORT)
    await site.start()
    logger.info(f"🌐 Web server started on port {PORT}")

async def main():
    logger.info("🚀 Starting Advanced File Host Bot...")
    sandbox.harden_host(BASE_DIR)
    await asyncio.to_thread(_kill_everything_under, UPLOAD_BOTS_DIR)
    if sandbox.MODE == "docker":
        if await asyncio.to_thread(sandbox.available):
            await asyncio.to_thread(sandbox.cleanup_all)
            asyncio.create_task(asyncio.to_thread(sandbox.ensure_images))
        else:
            logger.error("SANDBOX_MODE=docker but Docker is unavailable: scripts will be refused.")
    
    asyncio.create_task(web_server())
    
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
