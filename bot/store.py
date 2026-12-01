"""Persistent storage for the admin features (SQLite, same DB file as app.py).

Only REAL data is ever stored: if Telegram did not give us a name/username it is
stored as NULL and shown as "—", never invented.
"""
import json
import sqlite3
from datetime import datetime

_DB = None

PERMISSIONS = {
    "users": "Users list & details",
    "ban": "Ban / Unban users",
    "premium": "Add / remove Premium",
    "limits": "Free & Premium limits",
    "forcejoin": "Force Join settings",
    "lock": "Bot Lock / Unlock",
    "broadcast": "Broadcast",
    "logs": "Activity logs",
    "tickets": "Support tickets",
}

DEFAULT_PLANS = [
    {"days": 30, "price": "$5", "label": "1 Month"},
    {"days": 90, "price": "$12", "label": "3 Months"},
    {"days": 365, "price": "$40", "label": "1 Year"},
]

DEFAULT_SETTINGS = {
    "bot_locked": "0",
    "fs_enabled": "1",
    "fs_text": ("🔒 <b>ACCESS LOCKED</b>\n\nPlease join our channel(s) first to use this bot 👇\n"
                "After joining, tap the Verify button."),
    "fs_image": "",
    "fs_join_text": "📢 Join Channel",
    "fs_verify_text": "✅ I've Joined",
    "fs_join_style": "success",
    "fs_verify_style": "primary",
}


def now():
    return datetime.now().isoformat(timespec="seconds")


def init(db_path):
    global _DB
    _DB = str(db_path)
    with _c() as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS users (
                        user_id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT, username TEXT,
                        first_seen TEXT, last_seen TEXT, notified INTEGER DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS fs_channels (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT UNIQUE NOT NULL,
                        url TEXT NOT NULL, title TEXT)""")
        c.execute("CREATE TABLE IF NOT EXISTS admin_perms (user_id INTEGER PRIMARY KEY, perms TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS premium_limits (
                        user_id INTEGER PRIMARY KEY, files INTEGER, upload_mb INTEGER, running INTEGER,
                        plan_note TEXT, granted_by INTEGER, granted_at TEXT)""")
        c.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, text TEXT)")
        c.execute("""CREATE TABLE IF NOT EXISTS tickets (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, subject TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'open', created TEXT, updated TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS ticket_msgs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL,
                        sender TEXT NOT NULL, text TEXT NOT NULL, ts TEXT)""")
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('plans',?)", (json.dumps(DEFAULT_PLANS),))


def _c():
    c = sqlite3.connect(_DB, timeout=15)
    c.row_factory = sqlite3.Row
    return c


# ── settings ────────────────────────────────────────────────────────
def get(key, default=""):
    with _c() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else DEFAULT_SETTINGS.get(key, default)


def put(key, value):
    with _c() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(value)))


def get_flag(key):
    return get(key) == "1"


def set_flag(key, on):
    put(key, "1" if on else "0")


def is_locked():
    return get_flag("bot_locked")


def toggle_lock():
    new = not is_locked()
    set_flag("bot_locked", new)
    return new


# ── plans ───────────────────────────────────────────────────────────
def get_plans():
    try:
        plans = json.loads(get("plans", "[]"))
        return [p for p in plans if int(p["days"]) > 0] or DEFAULT_PLANS
    except Exception:
        return DEFAULT_PLANS


def parse_plans(text):
    """One plan per line: days|price|label   e.g.  30|$5|1 Month"""
    plans = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            raise ValueError(f"Bad line: {line!r}")
        days = int(parts[0])
        if not 1 <= days <= 3650:
            raise ValueError("Days must be 1-3650")
        plans.append({"days": days, "price": parts[1], "label": parts[2] if len(parts) > 2 else f"{days} days"})
    if not plans or len(plans) > 8:
        raise ValueError("Send 1 to 8 plans")
    return plans


def save_plans(plans):
    put("plans", json.dumps(plans))


# ── users registry ──────────────────────────────────────────────────
def upsert_user(tg_user):
    """Save/refresh a user from a real Telegram User object. Returns True if this user is NEW."""
    with _c() as c:
        row = c.execute("SELECT user_id FROM users WHERE user_id=?", (tg_user.id,)).fetchone()
        ts = now()
        if row:
            c.execute("""UPDATE users SET first_name=?, last_name=?, username=?, last_seen=? WHERE user_id=?""",
                      (tg_user.first_name, tg_user.last_name, tg_user.username, ts, tg_user.id))
            return False
        c.execute("""INSERT INTO users(user_id,first_name,last_name,username,first_seen,last_seen,notified)
                     VALUES(?,?,?,?,?,?,0)""",
                  (tg_user.id, tg_user.first_name, tg_user.last_name, tg_user.username, ts, ts))
        return True


def import_legacy_ids(ids):
    """Old users that only exist as IDs in active_users: keep them, name stays empty until they talk again."""
    with _c() as c:
        for uid in ids:
            c.execute("INSERT OR IGNORE INTO users(user_id,first_seen,last_seen,notified) VALUES(?,?,?,1)",
                      (uid, now(), now()))


def fill_profile(user_id, first_name, last_name, username):
    with _c() as c:
        c.execute("UPDATE users SET first_name=COALESCE(?,first_name), last_name=COALESCE(?,last_name), "
                  "username=COALESCE(?,username) WHERE user_id=?", (first_name, last_name, username, user_id))


def get_user(user_id):
    with _c() as c:
        r = c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def find_user(query):
    """Find by numeric id or @username (only users we really know)."""
    q = query.strip()
    if q.lstrip("-").isdigit():
        return get_user(int(q)) or {"user_id": int(q), "first_name": None, "last_name": None, "username": None}
    with _c() as c:
        r = c.execute("SELECT * FROM users WHERE lower(username)=?", (q.lstrip("@").lower(),)).fetchone()
    return dict(r) if r else None


def count_users():
    with _c() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def list_users(offset=0, limit=8):
    with _c() as c:
        rows = c.execute("SELECT * FROM users ORDER BY first_seen DESC, user_id DESC LIMIT ? OFFSET ?",
                         (limit, offset)).fetchall()
    return [dict(r) for r in rows]


def all_user_ids():
    with _c() as c:
        return [r[0] for r in c.execute("SELECT user_id FROM users").fetchall()]


def display_name(u):
    """Real name if known; else @username; else '—'. Never fabricated."""
    name = " ".join(p for p in (u.get("first_name"), u.get("last_name")) if p).strip()
    if name:
        return name
    if u.get("username"):
        return "@" + u["username"]
    return "—"


# ── force-join channels ─────────────────────────────────────────────
def list_channels():
    with _c() as c:
        return [dict(r) for r in c.execute("SELECT * FROM fs_channels ORDER BY id").fetchall()]


def add_channel(chat, url, title):
    with _c() as c:
        c.execute("INSERT OR REPLACE INTO fs_channels(chat,url,title) VALUES(?,?,?)", (chat, url, title))


def remove_channel(ch_id):
    with _c() as c:
        c.execute("DELETE FROM fs_channels WHERE id=?", (ch_id,))


def seed_channel_once(chat, url):
    """First run only: keep the old single UPDATE_CHANNEL as the first force-join channel."""
    if get("fs_seeded") == "1":
        return
    if chat and url and "YourChannel" not in url:
        add_channel(chat, url, chat)
    put("fs_seeded", "1")


# ── admin permissions ───────────────────────────────────────────────
def get_perms(user_id):
    with _c() as c:
        r = c.execute("SELECT perms FROM admin_perms WHERE user_id=?", (user_id,)).fetchone()
    if not r:
        return set()
    try:
        return set(json.loads(r["perms"])) & set(PERMISSIONS)
    except Exception:
        return set()


def set_perms(user_id, perms):
    with _c() as c:
        c.execute("INSERT OR REPLACE INTO admin_perms(user_id,perms) VALUES(?,?)",
                  (user_id, json.dumps(sorted(set(perms) & set(PERMISSIONS)))))


def toggle_perm(user_id, perm):
    p = get_perms(user_id)
    p.symmetric_difference_update({perm})
    set_perms(user_id, p)
    return perm in p


def drop_perms(user_id):
    with _c() as c:
        c.execute("DELETE FROM admin_perms WHERE user_id=?", (user_id,))


# ── per-user premium limits ─────────────────────────────────────────
def set_premium_limits(user_id, files, upload_mb, running, note, granted_by):
    with _c() as c:
        c.execute("INSERT OR REPLACE INTO premium_limits VALUES(?,?,?,?,?,?,?)",
                  (user_id, files, upload_mb, running, note, granted_by, now()))


def get_premium_limits(user_id):
    with _c() as c:
        r = c.execute("SELECT * FROM premium_limits WHERE user_id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def drop_premium_limits(user_id):
    with _c() as c:
        c.execute("DELETE FROM premium_limits WHERE user_id=?", (user_id,))


# ── activity log ────────────────────────────────────────────────────
def log_event(text):
    with _c() as c:
        c.execute("INSERT INTO events(ts,text) VALUES(?,?)", (now(), text))
        c.execute("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - 500")


def recent_events(limit=20):
    with _c() as c:
        return [dict(r) for r in c.execute("SELECT ts,text FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


# ── support tickets ─────────────────────────────────────────────────
# status: "open" = waiting for support, "answered" = support replied, "closed"
def ticket_create(user_id, subject, body):
    with _c() as c:
        cur = c.execute("INSERT INTO tickets(user_id,subject,status,created,updated) VALUES(?,?,?,?,?)",
                        (user_id, subject, "open", now(), now()))
        tid = cur.lastrowid
        c.execute("INSERT INTO ticket_msgs(ticket_id,sender,text,ts) VALUES(?,?,?,?)", (tid, "user", body, now()))
    return tid


def ticket_get(tid):
    with _c() as c:
        row = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not row:
            return None
        t = dict(row)
        t["msgs"] = [dict(r) for r in c.execute(
            "SELECT sender,text,ts FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,)).fetchall()]
        return t


def ticket_add_msg(tid, sender, text, status=None):
    with _c() as c:
        c.execute("INSERT INTO ticket_msgs(ticket_id,sender,text,ts) VALUES(?,?,?,?)", (tid, sender, text, now()))
        if status:
            c.execute("UPDATE tickets SET status=?, updated=? WHERE id=?", (status, now(), tid))
        else:
            c.execute("UPDATE tickets SET updated=? WHERE id=?", (now(), tid))


def ticket_set_status(tid, status):
    with _c() as c:
        c.execute("UPDATE tickets SET status=?, updated=? WHERE id=?", (status, now(), tid))


def tickets_for_user(user_id, limit=10):
    with _c() as c:
        return [dict(r) for r in c.execute(
            "SELECT id,subject,status,updated FROM tickets WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit)).fetchall()]


def tickets_by_status(statuses, limit=15):
    marks = ",".join("?" for _ in statuses)
    with _c() as c:
        return [dict(r) for r in c.execute(
            f"SELECT id,user_id,subject,status,updated FROM tickets WHERE status IN ({marks}) ORDER BY updated DESC LIMIT ?",
            (*statuses, limit)).fetchall()]


def count_unclosed_for_user(user_id):
    with _c() as c:
        return c.execute("SELECT COUNT(*) FROM tickets WHERE user_id=? AND status!='closed'", (user_id,)).fetchone()[0]


# ── admin reset (one-time) ──────────────────────────────────────────
def reset_admins(owner_id):
    """Remove every admin except the owner (rows in admins + permissions). Returns removed ids."""
    with _c() as c:
        try:
            removed = [r[0] for r in c.execute("SELECT user_id FROM admins WHERE user_id != ?", (owner_id,)).fetchall()]
            c.execute("DELETE FROM admins WHERE user_id != ?", (owner_id,))
        except sqlite3.OperationalError:
            removed = []
        c.execute("DELETE FROM admin_perms WHERE user_id != ?", (owner_id,))
    return removed
