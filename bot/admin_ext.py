"""Admin features: admin-only menu, Force-Join settings, users, ban/unban, bot lock,
premium add/remove + purchase requests, limits, sub-admin permissions, broadcast, logs.

Wired into app.py with:  admin_ext.setup(dp=dp, bot=bot, ...)
"""
import asyncio
import html
import time
import types as _t
from datetime import datetime, timedelta

from aiogram import BaseMiddleware, F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

import store
import reply_mode
from reply_mode import reply_params
from ui import DANGER, PRIMARY, SUCCESS, InlineKeyboardButton, KeyboardButton

router = Router()
C = _t.SimpleNamespace()          # shared objects injected by app.py (bot, admin_ids, ...)

# Reply-keyboard (the normal keyboard area) button labels
BTN_ADMIN = "🛠 Admin Panel"
BTN_USERS, BTN_BAN, BTN_PREM = "👥 Users", "🚫 Ban / Unban", "💎 Manage Premium"
BTN_LIMITS, BTN_FJ = "📏 Limits", "🔗 Force Join"
BTN_LOCK, BTN_UNLOCK = "🔒 Lock Bot", "🔓 Unlock Bot"
BTN_ADMINS, BTN_BC, BTN_LOGS, BTN_BACK = "👑 Admins", "📢 Broadcast", "📝 Logs", "⬅️ Back"
BTN_TICKETS, BTN_DOCS, BTN_LINKS = "🎫 Tickets", "📖 Documentation", "🔗 Links"
MENU_TEXTS = {BTN_ADMIN, BTN_USERS, BTN_BAN, BTN_PREM, BTN_LIMITS, BTN_FJ, BTN_LOCK, BTN_UNLOCK,
              BTN_ADMINS, BTN_BC, BTN_LOGS, BTN_BACK, "📤 Upload", "📁 My Files", "📊 Dashboard",
              "💎 Premium", "🆘 Help", BTN_TICKETS, BTN_DOCS, BTN_LINKS, "🛟 Support Hub", "⚡ Bot Speed"}

LOCKED_TEXT = ("🔒 <b>The bot is currently locked.</b>\n\n"
               "It has been temporarily closed by the admin. Please try again later.")
BANNED_TEXT = "🚫 <b>You are banned from using this bot.</b>\n\nContact the admin if you think this is a mistake."

_member_cache = {}      # (chat, user_id) -> (is_member, expires)
_paused = {}            # chat -> until_ts   (bot lacks rights in that channel)
_req_cooldown = {}      # user_id -> last premium request ts


# ════════════════════════════════════════════════════════════════════
#  setup / small helpers
# ════════════════════════════════════════════════════════════════════
def setup(**kw):
    C.__dict__.update(kw)
    store.init(C.DATABASE_PATH)
    store.import_legacy_ids(list(C.active_users))
    if store.get("admins_reset_v1") != "done":     # one-time: owner stays, every other old admin is removed
        store.reset_admins(C.OWNER_ID)
        C.admin_ids.intersection_update({C.OWNER_ID})
        store.put("admins_reset_v1", "done")
    chat = "@" + C.UPDATE_CHANNEL.rstrip("/").split("/")[-1]
    store.seed_channel_once(chat, C.UPDATE_CHANNEL)
    C.dp.message.outer_middleware(GateMiddleware())
    C.dp.callback_query.outer_middleware(GateMiddleware())
    C.dp.include_router(router)


def esc(x):
    return html.escape(str(x)) if x not in (None, "") else "—"


def is_owner(uid):
    return uid == C.OWNER_ID


def has_perm(uid, perm):
    if uid not in C.admin_ids:
        return False
    if is_owner(uid):
        return True
    if uid == C.ADMIN_ID:            # main admin: everything except owner-only features
        return perm not in ("admins", "links")
    return perm in store.get_perms(uid)


def user_line(u):
    uname = f"@{u['username']}" if u.get("username") else "—"
    return f"🆔 <code>{u['user_id']}</code> | 👤 {esc(store.display_name(u))} | 🔗 {esc(uname)}"


def tg_user_dict(tg):
    return {"user_id": tg.id, "first_name": tg.first_name, "last_name": tg.last_name, "username": tg.username}


async def notify_admins(text, perm=None, markup=None):
    for aid in list(C.admin_ids):
        if perm and not has_perm(aid, perm):
            continue
        try:
            await C.bot.send_message(aid, text, parse_mode="HTML", reply_markup=markup)
        except Exception as e:
            C.logger.warning(f"notify admin {aid} failed: {e}")


async def edit_or_send(cb, text, kb=None):
    try:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            await cb.message.answer(text, reply_markup=kb, parse_mode="HTML")


def _ensure_active(uid):
    if uid not in C.active_users:
        C.active_users.add(uid)
        try:
            import sqlite3
            with sqlite3.connect(C.DATABASE_PATH) as c:
                c.execute("INSERT OR IGNORE INTO active_users (user_id, join_date, last_active) VALUES (?,?,?)",
                          (uid, store.now(), store.now()))
        except Exception as e:
            C.logger.warning(f"active_users insert failed: {e}")


def back_row(cb_data, text="🔙 Back"):
    return [InlineKeyboardButton(text=text, callback_data=cb_data, style=None)]


# ════════════════════════════════════════════════════════════════════
#  GATE: register user → ban → lock → force-join   (runs before every handler)
# ════════════════════════════════════════════════════════════════════
async def _is_member(ch, user_id):
    chat, now = ch["chat"], time.time()
    if _paused.get(chat, 0) > now:
        return True
    # no cache: Telegram is asked every single time, so leaving the channel is noticed immediately
    try:
        m = await asyncio.wait_for(C.bot.get_chat_member(chat_id=chat, user_id=user_id), timeout=8)
        ok = m.status not in ("left", "kicked")
        if m.status == "restricted" and getattr(m, "is_member", True) is False:
            ok = False
        return ok
    except Exception as e:
        msg = str(e).lower()
        if any(k in msg for k in ("member list is inaccessible", "chat not found", "not enough rights", "forbidden")):
            first = _paused.get(chat, 0) < now
            _paused[chat] = now + 600
            C.logger.warning(f"Force-join paused 10 min for {chat}: bot must be ADMIN there ({e})")
            if first:
                await notify_admins(f"⚠️ <b>Force Join paused</b> for <code>{esc(chat)}</code>\n"
                                    f"Make the bot an <b>admin</b> of that channel.\n<i>{esc(e)}</i>", perm="forcejoin")
        else:
            C.logger.warning(f"Subscription check failed for {chat}: {e}")
        return True       # fail-open: never lock users out because the check itself failed


async def missing_channels(user_id, fresh=False):
    if not store.get_flag("fs_enabled"):
        return []
    chans = store.list_channels()
    results = await asyncio.gather(*[_is_member(ch, user_id) for ch in chans])   # all channels at once
    return [ch for ch, ok in zip(chans, results) if not ok]


def join_kb(channels):
    jt, vt = store.get("fs_join_text"), store.get("fs_verify_text")
    js, vs = store.get("fs_join_style") or None, store.get("fs_verify_style") or None
    rows = []
    for ch in channels:
        label = jt if len(channels) == 1 else f"{jt} • {ch.get('title') or ch['chat']}"
        rows.append([InlineKeyboardButton(text=label[:60], url=ch["url"], style=js)])
    rows.append([InlineKeyboardButton(text=vt, callback_data="check_join", style=vs)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_join_screen(chat_id, channels, reply_to=None):
    """Optional image first, text below it, then the Join / Verify buttons."""
    text, img, kb = store.get("fs_text"), store.get("fs_image"), join_kb(channels)
    rp = {"reply_parameters": reply_params(reply_to)} if (reply_to and reply_mode.REPLY_MODE_ON) else {}
    if img:
        try:
            if len(text) <= 1000:
                await C.bot.send_photo(chat_id, img, caption=text, parse_mode="HTML", reply_markup=kb, **rp)
                return
            await C.bot.send_photo(chat_id, img, **rp)
        except Exception as e:
            C.logger.warning(f"join image failed: {e}")
    await C.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb, **rp)


class GateMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if not user or user.is_bot:
            return await handler(event, data)

        is_new = store.upsert_user(user)          # real Telegram data only
        _ensure_active(user.id)

        state = data.get("state")
        if state and isinstance(event, types.Message) and (
                (event.text or "") in MENU_TEXTS or (event.text or "").startswith("/")):
            await state.clear()                   # a menu button or a /command cancels any pending input

        status = None
        blocked = None
        if user.id not in C.admin_ids:
            if user.id in C.banned_users:
                status, blocked = "🚫 banned user", BANNED_TEXT
            elif store.is_locked():
                status, blocked = "🔒 bot is locked", LOCKED_TEXT
            elif not (isinstance(event, types.CallbackQuery) and (event.data or "").startswith(
                    ("check_join", "stop_file:", "stop_script:", "cancel_load:"))):
                missing = await missing_channels(user.id)
                if missing:
                    status = "⏳ must join channel first"
                    if is_new:
                        asyncio.create_task(self._new_user(user, status))
                    if isinstance(event, types.CallbackQuery):
                        await event.answer("🔒 Please join the channel first!", show_alert=True)
                    else:
                        await send_join_screen(event.chat.id, missing, reply_to=event.message_id)
                    return
        if is_new and user.id not in C.admin_ids:      # admins/owner never trigger a "new user" alert
            asyncio.create_task(self._new_user(user, status or "✅ allowed"))
        if blocked:
            if isinstance(event, types.CallbackQuery):
                await event.answer(("🔒 Bot is locked. Try again later." if "locked" in blocked else "🚫 You are banned."),
                                   show_alert=True)
            else:
                await event.answer(blocked, parse_mode="HTML")
            return
        return await handler(event, data)

    @staticmethod
    async def _new_user(user, status):
        total = store.count_users()
        store.log_event(f"New user {user.id} {store.display_name(tg_user_dict(user))}")
        await notify_admins(
            "🆕 <b>New user joined the bot</b>\n\n"
            f"{user_line(tg_user_dict(user))}\n"
            f"📊 Total users: <b>{total}</b>\n"
            f"🕒 {datetime.now().strftime('%d %b %Y, %I:%M %p')}\n"
            f"📌 Status: {status}", perm="users")


@router.callback_query(F.data == "check_join")
async def cb_check_join(cb: types.CallbackQuery):
    missing = await missing_channels(cb.from_user.id, fresh=True)
    if missing:
        names = ", ".join(m.get("title") or m["chat"] for m in missing)
        await cb.answer(f"❌ You have not joined yet: {names}", show_alert=True)
        return
    await cb.answer("✅ Verified! Welcome 🎉", show_alert=True)
    try:
        await cb.message.delete()
    except Exception:
        pass
    text, kb = C.welcome(cb.from_user)
    await C.bot.send_message(cb.from_user.id, text, reply_markup=kb, parse_mode="HTML")
    await C.bot.send_message(cb.from_user.id, "👇 Use the menu buttons below", reply_markup=C.reply_kb(cb.from_user.id))


# ════════════════════════════════════════════════════════════════════
#  USER SIDE: Premium plans + purchase request
# ════════════════════════════════════════════════════════════════════
def premium_info(uid):
    plans = store.get_plans()
    q = C.quota_value
    lines = ["💎 <b>PREMIUM PLANS</b>\n",
             f"<b>FREE</b>: {q('free_files')} files • {q('free_upload_mb')} MB upload • {q('free_running')} running scripts",
             f"<b>PREMIUM</b>: {q('premium_files')} files • {q('premium_upload_mb')} MB upload • {q('premium_running')} running scripts\n",
             "<b>💰 Prices</b>"]
    for p in plans:
        lines.append(f"• {esc(p['label'])} — <b>{esc(p['price'])}</b> ({p['days']} days)")
    if C.is_premium(uid):
        exp = C.user_subscriptions.get(uid, {}).get("expiry")
        lines.append(f"\n✅ <b>You are Premium</b>" + (f" until {exp.strftime('%d %b %Y')}" if exp else ""))
    lines.append("\nTap a plan below — the admin will be notified and will contact you.")
    rows = [[InlineKeyboardButton(text=f"💎 {p['label']} — {p['price']}", callback_data=f"buy:{i}", style=SUCCESS)]
            for i, p in enumerate(plans)]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == "💎 Premium")
@router.message(Command("premium"))
async def msg_premium(m: types.Message):
    text, kb = premium_info(m.from_user.id)
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "get_premium")
async def cb_get_premium(cb: types.CallbackQuery):
    text, kb = premium_info(cb.from_user.id)
    await edit_or_send(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cb: types.CallbackQuery):
    plans = store.get_plans()
    try:
        plan = plans[int(cb.data.split(":")[1])]
    except Exception:
        return await cb.answer("Plan not found, open Premium again.", show_alert=True)
    uid, now = cb.from_user.id, time.time()
    if now - _req_cooldown.get(uid, 0) < 600:
        return await cb.answer("✅ Your request was already sent. The admin will contact you shortly.", show_alert=True)
    _req_cooldown[uid] = now
    u = tg_user_dict(cb.from_user)
    idx = plans.index(plan)
    contact = (InlineKeyboardButton(text="💬 Contact User", url=f"https://t.me/{u['username']}", style=None)
               if u["username"] else InlineKeyboardButton(text="💬 Contact User", url=f"tg://user?id={uid}", style=None))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Approve & Add Premium", callback_data=f"ax:ap:{uid}:{idx}", style=SUCCESS)],
        [contact]])
    store.log_event(f"Premium request {uid} → {plan['label']}")
    await notify_admins("💎 <b>New Premium request</b>\n\n"
                        f"{user_line(u)}\n"
                        f"📦 Plan: <b>{esc(plan['label'])}</b> — {esc(plan['price'])} ({plan['days']} days)\n"
                        f"🕒 {datetime.now().strftime('%d %b %Y, %I:%M %p')}", perm="premium", markup=kb)
    await cb.answer()
    await cb.message.answer("✅ <b>Request sent to the admin.</b>\n\nThe admin will contact you shortly.", parse_mode="HTML")


# ════════════════════════════════════════════════════════════════════
#  ADMIN MENU (reply keyboard = the normal keyboard area)
# ════════════════════════════════════════════════════════════════════
def admin_menu_kb(uid):
    locked = store.is_locked()
    items = []

    def add(text, perm, style):
        if has_perm(uid, perm):
            items.append(KeyboardButton(text=text, style=style))
    add(BTN_USERS, "users", PRIMARY)
    add(BTN_BAN, "ban", DANGER)
    add(BTN_PREM, "premium", SUCCESS)
    add(BTN_LIMITS, "limits", PRIMARY)
    add(BTN_FJ, "forcejoin", PRIMARY)
    add(BTN_UNLOCK if locked else BTN_LOCK, "lock", SUCCESS if locked else DANGER)
    add(BTN_ADMINS, "admins", PRIMARY)
    add(BTN_BC, "broadcast", PRIMARY)
    add(BTN_TICKETS, "tickets", PRIMARY)
    add(BTN_LINKS, "links", PRIMARY)
    add(BTN_LOGS, "logs", None)
    rows = [items[i:i + 2] for i in range(0, len(items), 2)]
    rows.append([KeyboardButton(text=BTN_BACK, style=None)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, persistent=True)


async def guard_msg(m, perm):
    if not has_perm(m.from_user.id, perm):
        await m.answer("❌ You don't have permission for this feature.")
        return False
    return True


async def guard_cb(cb, perm):
    if not has_perm(cb.from_user.id, perm):
        await cb.answer("❌ You don't have permission for this feature.", show_alert=True)
        return False
    return True


@router.message(F.text == BTN_ADMIN)
async def open_admin(m: types.Message, state: FSMContext):
    if m.from_user.id not in C.admin_ids:
        return await m.answer("❌ Admin only.")
    await state.clear()
    state_txt = "🔒 LOCKED" if store.is_locked() else "🔓 Open"
    await m.answer(f"🛠 <b>Admin Features</b>\n\nBot status: <b>{state_txt}</b>\nTotal users: <b>{store.count_users()}</b>\n\n"
                   "Choose a feature from the keyboard below 👇",
                   reply_markup=admin_menu_kb(m.from_user.id), parse_mode="HTML")


@router.callback_query(F.data == "admin_panel")      # old inline "Admin Panel" button → new menu
async def cb_old_admin_panel(cb: types.CallbackQuery):
    if cb.from_user.id not in C.admin_ids:
        return await cb.answer("❌ Admin access required!", show_alert=True)
    await cb.answer()
    await cb.message.answer("🛠 <b>Admin Features</b>\n\nChoose a feature from the keyboard below 👇",
                            reply_markup=admin_menu_kb(cb.from_user.id), parse_mode="HTML")


@router.message(F.text == BTN_BACK)
async def back_to_main(m: types.Message, state: FSMContext):
    await state.clear()
    await m.answer("🏠 Main menu", reply_markup=C.reply_kb(m.from_user.id))


@router.message(Command("cancel"))
async def cmd_cancel(m: types.Message, state: FSMContext):
    await state.clear()
    kb = admin_menu_kb(m.from_user.id) if m.from_user.id in C.admin_ids else C.reply_kb(m.from_user.id)
    await m.answer("✖️ Cancelled.", reply_markup=kb)


@router.callback_query(F.data == "ax:cancel")
async def cb_cancel(cb: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await edit_or_send(cb, "✖️ Cancelled.")
    await cb.answer()


def cancel_row():
    return [InlineKeyboardButton(text="✖️ Cancel", callback_data="ax:cancel", style=None)]


# ════════════════════════════════════════════════════════════════════
#  BOT LOCK / UNLOCK
# ════════════════════════════════════════════════════════════════════
@router.message(F.text.in_({BTN_LOCK, BTN_UNLOCK}))
async def lock_toggle(m: types.Message):
    if not await guard_msg(m, "lock"):
        return
    want_lock = m.text == BTN_LOCK
    who = m.from_user.full_name
    if want_lock == store.is_locked():
        return await m.answer("ℹ️ Already " + ("locked." if want_lock else "unlocked."), reply_markup=admin_menu_kb(m.from_user.id))
    store.set_flag("bot_locked", want_lock)
    store.log_event(f"Bot {'LOCKED' if want_lock else 'UNLOCKED'} by {m.from_user.id}")
    txt = ("🔒 <b>Bot is now LOCKED.</b>\nUsers who press Start will see: “The bot is currently locked.”\n"
           "Tap <b>🔓 Unlock Bot</b> to open it again." if want_lock else
           "🔓 <b>Bot is now UNLOCKED.</b>\nEveryone can use it again.")
    await m.answer(txt, reply_markup=admin_menu_kb(m.from_user.id), parse_mode="HTML")
    await notify_admins(f"{'🔒 Bot LOCKED' if want_lock else '🔓 Bot UNLOCKED'} by {esc(who)} (<code>{m.from_user.id}</code>)", perm="lock")


# ════════════════════════════════════════════════════════════════════
#  USERS
# ════════════════════════════════════════════════════════════════════
PAGE = 8


async def _backfill(users):
    """Old users saved only as an ID: ask Telegram for the real name once, then store it."""
    async def one(u):
        try:
            ch = await asyncio.wait_for(C.bot.get_chat(u["user_id"]), 5)
            store.fill_profile(u["user_id"], ch.first_name, ch.last_name, ch.username)
            u.update(first_name=ch.first_name, last_name=ch.last_name, username=ch.username)
        except Exception:
            pass
    await asyncio.gather(*(one(u) for u in users if not u.get("first_name") and not u.get("username")))


async def render_users(page):
    total = store.count_users()
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = min(max(page, 0), pages - 1)
    users = store.list_users(page * PAGE, PAGE)
    await _backfill(users)
    rows = []
    for u in users:
        mark = "🚫" if u["user_id"] in C.banned_users else ("💎" if C.is_premium(u["user_id"]) else "👤")
        label = f"{mark} {u['user_id']} • {store.display_name(u)}"[:58]
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ax:u:{u['user_id']}:{page}", style=None)])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀ Prev", callback_data=f"ax:up:{page - 1}", style=None))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="ax:noop", style=None))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="Next ▶", callback_data=f"ax:up:{page + 1}", style=None))
        rows.append(nav)
    text = (f"👥 <b>Users</b> — total <b>{total}</b>\n🚫 banned: {len(C.banned_users)} • 💎 premium: "
            f"{sum(1 for k in list(C.user_subscriptions) if C.is_premium(k))}\n\nTap a user to manage 👇")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_USERS)
async def users_menu(m: types.Message):
    if not await guard_msg(m, "users"):
        return
    text, kb = await render_users(0)
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "ax:noop")
async def cb_noop(cb: types.CallbackQuery):
    await cb.answer()


@router.callback_query(F.data.startswith("ax:up:"))
async def cb_users_page(cb: types.CallbackQuery):
    if not await guard_cb(cb, "users"):
        return
    text, kb = await render_users(int(cb.data.split(":")[2]))
    await edit_or_send(cb, text, kb)
    await cb.answer()


async def render_user_detail(uid, page, viewer):
    u = store.get_user(uid) or {"user_id": uid}
    await _backfill([u])
    sub = C.user_subscriptions.get(uid, {}).get("expiry") if C.is_premium(uid) else None
    lim = store.get_premium_limits(uid) if sub else None
    lines = ["👤 <b>User details</b>\n", user_line(u),
             f"📅 First seen: {esc((u.get('first_seen') or '')[:16].replace('T', ' '))}",
             f"🕒 Last seen: {esc((u.get('last_seen') or '')[:16].replace('T', ' '))}",
             f"📁 Files: {len(C.user_files.get(uid, []))}"]
    lines.append(f"💎 Premium until {sub.strftime('%d %b %Y %H:%M')}" if sub else "💳 Plan: FREE")
    if lim:
        lines.append(f"   ↳ files {lim['files'] or 'default'} • upload {lim['upload_mb'] or 'default'} MB • running {lim['running'] or 'default'}")
    if uid in C.banned_users:
        lines.append("🚫 <b>BANNED</b>")
    rows = []
    if has_perm(viewer, "ban") and uid not in C.admin_ids:
        rows.append([InlineKeyboardButton(text="✅ Unban User", callback_data=f"ax:xu:{uid}:{page}", style=SUCCESS)]
                    if uid in C.banned_users else
                    [InlineKeyboardButton(text="🚫 Ban User", callback_data=f"ax:xb:{uid}:{page}", style=DANGER)])
    if has_perm(viewer, "premium"):
        rows.append([InlineKeyboardButton(text="💎 Add Premium", callback_data=f"ax:xp:{uid}:{page}", style=SUCCESS)]
                    + ([InlineKeyboardButton(text="➖ Remove Premium", callback_data=f"ax:xr:{uid}:{page}", style=DANGER)] if sub else []))
    rows.append(back_row(f"ax:up:{page}", "🔙 Back to Users"))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.regexp(r"^ax:u:-?\d+:\d+$"))
async def cb_user_detail(cb: types.CallbackQuery):
    if not await guard_cb(cb, "users"):
        return
    _, _, uid, page = cb.data.split(":")
    text, kb = await render_user_detail(int(uid), int(page), cb.from_user.id)
    await edit_or_send(cb, text, kb)
    await cb.answer()


# ════════════════════════════════════════════════════════════════════
#  BAN / UNBAN
# ════════════════════════════════════════════════════════════════════
def _sql(query, args=()):
    import sqlite3
    with sqlite3.connect(C.DATABASE_PATH) as c:
        c.execute(query, args)


async def do_ban(uid, by, reason="Banned by admin"):
    if uid in C.admin_ids:
        return "❌ You cannot ban an admin."
    C.banned_users.add(uid)
    _sql("INSERT OR REPLACE INTO banned_users (user_id, banned_date, reason) VALUES (?,?,?)", (uid, store.now(), reason))
    store.log_event(f"BAN {uid} by {by}")
    try:
        await C.bot.send_message(uid, BANNED_TEXT, parse_mode="HTML")
    except Exception:
        pass
    return None


async def do_unban(uid, by):
    C.banned_users.discard(uid)
    _sql("DELETE FROM banned_users WHERE user_id=?", (uid,))
    store.log_event(f"UNBAN {uid} by {by}")
    try:
        await C.bot.send_message(uid, "✅ <b>You have been unbanned.</b> You can use the bot again. Send /start", parse_mode="HTML")
    except Exception:
        pass


@router.callback_query(F.data.regexp(r"^ax:x[bu]:-?\d+:\d+$"))
async def cb_ban_from_detail(cb: types.CallbackQuery):
    if not await guard_cb(cb, "ban"):
        return
    _, act, uid, page = cb.data.split(":")
    uid = int(uid)
    err = await do_ban(uid, cb.from_user.id) if act == "xb" else await do_unban(uid, cb.from_user.id)
    if err:
        return await cb.answer(err, show_alert=True)
    await cb.answer("🚫 Banned" if act == "xb" else "✅ Unbanned")
    text, kb = await render_user_detail(uid, int(page), cb.from_user.id)
    await edit_or_send(cb, text, kb)


async def render_ban_panel():
    ids = sorted(C.banned_users)
    rows, lines = [], [f"🚫 <b>Banned users</b> — {len(ids)}\n"]
    for uid in ids[:20]:
        u = store.get_user(uid) or {"user_id": uid}
        lines.append(user_line(u))
        rows.append([InlineKeyboardButton(text=f"✅ Unban {uid} • {store.display_name(u)}"[:58],
                                          callback_data=f"ax:ub:{uid}", style=SUCCESS)])
    if not ids:
        lines.append("No banned users.")
    rows.append([InlineKeyboardButton(text="🚫 Ban a User", callback_data="ax:bn", style=DANGER)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_BAN)
async def ban_menu(m: types.Message):
    if not await guard_msg(m, "ban"):
        return
    text, kb = await render_ban_panel()
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("ax:ub:"))
async def cb_unban_list(cb: types.CallbackQuery):
    if not await guard_cb(cb, "ban"):
        return
    await do_unban(int(cb.data.split(":")[2]), cb.from_user.id)
    await cb.answer("✅ Unbanned")
    text, kb = await render_ban_panel()
    await edit_or_send(cb, text, kb)


class BanFlow(StatesGroup):
    user = State()


@router.callback_query(F.data == "ax:bn")
async def cb_ban_ask(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "ban"):
        return
    await state.set_state(BanFlow.user)
    await cb.message.answer("🚫 Send the <b>user ID</b> (or @username of a user who used the bot) to ban:",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(BanFlow.user)
async def ban_user_input(m: types.Message, state: FSMContext):
    if not await guard_msg(m, "ban"):
        return
    u = store.find_user(m.text or "")
    if not u:
        return await m.answer("❌ I don't know that @username. Send the numeric user ID instead.")
    err = await do_ban(u["user_id"], m.from_user.id)
    await state.clear()
    await m.answer(err or f"🚫 Banned:\n{user_line(u)}", parse_mode="HTML")


# ════════════════════════════════════════════════════════════════════
#  PREMIUM MANAGER  (add / remove / edit plans)
# ════════════════════════════════════════════════════════════════════
class PremFlow(StatesGroup):
    user = State()
    days = State()
    files = State()
    upload = State()
    running = State()


class PlanEdit(StatesGroup):
    text = State()


LIMIT_STEPS = [("files", "max <b>files</b>", PremFlow.files, "premium_files"),
               ("upload_mb", "max <b>upload size (MB)</b>", PremFlow.upload, "premium_upload_mb"),
               ("running", "max <b>running scripts</b>", PremFlow.running, "premium_running")]


def effective_limits(uid):
    """(files, upload_mb, running) this premium user really gets."""
    lim = store.get_premium_limits(uid) or {}
    return (lim.get("files") or C.quota_value("premium_files"),
            lim.get("upload_mb") or C.quota_value("premium_upload_mb"),
            lim.get("running") or C.quota_value("premium_running"))


async def grant_premium(uid, days, files, upload_mb, running, label, by):
    """Give premium (extends if already active), save per-user limits, DM the user. Returns (expiry, dm_ok)."""
    cur = C.user_subscriptions.get(uid, {}).get("expiry") if C.is_premium(uid) else None
    base = cur if cur and cur > datetime.now() else datetime.now()
    expiry = base + timedelta(days=days)
    C.user_subscriptions[uid] = {"expiry": expiry}
    _sql("INSERT OR REPLACE INTO subscriptions (user_id, expiry) VALUES (?,?)", (uid, expiry.isoformat()))
    store.set_premium_limits(uid, files, upload_mb, running, label, by)
    store.log_event(f"PREMIUM +{days}d → {uid} by {by}")
    f, up, run = effective_limits(uid)
    dm_ok = True
    try:
        await C.bot.send_message(
            uid, "🎉 <b>Premium activated!</b>\n\n"
                 f"📦 Plan: <b>{esc(label)}</b>\n⏳ Duration: <b>{days} days</b>\n"
                 f"📅 Expires: <b>{expiry.strftime('%d %b %Y, %I:%M %p')}</b>\n\n"
                 f"📁 Max files: <b>{f}</b>\n⬆️ Max upload size: <b>{up} MB</b>\n▶️ Max running scripts: <b>{run}</b>\n\n"
                 "Thank you for choosing Premium! 💎", parse_mode="HTML")
    except Exception:
        dm_ok = False
    return expiry, dm_ok


async def revoke_premium(uid, by):
    C.user_subscriptions.pop(uid, None)
    _sql("DELETE FROM subscriptions WHERE user_id=?", (uid,))
    store.drop_premium_limits(uid)
    store.log_event(f"PREMIUM removed {uid} by {by}")
    try:
        await C.bot.send_message(uid, "ℹ️ Your Premium plan has been removed. You are now on the FREE plan.")
    except Exception:
        pass


async def render_premium_panel():
    ids = [k for k in list(C.user_subscriptions) if C.is_premium(k)]
    lines = [f"💎 <b>Premium users</b> — {len(ids)}\n"]
    rows = []
    for uid in ids[:15]:
        u = store.get_user(uid) or {"user_id": uid}
        f, up, run = effective_limits(uid)
        exp = C.user_subscriptions[uid]["expiry"].strftime("%d %b %Y")
        lines.append(f"{user_line(u)}\n   ⏳ until {exp} • {f} files • {up} MB • {run} run")
        rows.append([InlineKeyboardButton(text=f"➖ Remove {uid} • {store.display_name(u)}"[:58],
                                          callback_data=f"ax:pr:{uid}", style=DANGER)])
    if not ids:
        lines.append("No premium users yet.")
    rows.insert(0, [InlineKeyboardButton(text="➕ Add Premium", callback_data="ax:pa", style=SUCCESS)])
    rows.insert(1, [InlineKeyboardButton(text="✏️ Edit Plans & Prices", callback_data="ax:pe", style=PRIMARY)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_PREM)
async def premium_menu(m: types.Message):
    if not await guard_msg(m, "premium"):
        return
    text, kb = await render_premium_panel()
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("ax:pr:"))
async def cb_premium_remove(cb: types.CallbackQuery):
    if not await guard_cb(cb, "premium"):
        return
    await revoke_premium(int(cb.data.split(":")[2]), cb.from_user.id)
    await cb.answer("➖ Premium removed")
    text, kb = await render_premium_panel()
    await edit_or_send(cb, text, kb)


@router.callback_query(F.data.regexp(r"^ax:xr:-?\d+:\d+$"))
async def cb_premium_remove_detail(cb: types.CallbackQuery):
    if not await guard_cb(cb, "premium"):
        return
    _, _, uid, page = cb.data.split(":")
    await revoke_premium(int(uid), cb.from_user.id)
    await cb.answer("➖ Premium removed")
    text, kb = await render_user_detail(int(uid), int(page), cb.from_user.id)
    await edit_or_send(cb, text, kb)


# ── add-premium wizard:  user → plan/days → files → upload MB → running → confirm ──
async def ask_days(send):
    plans = store.get_plans()
    rows = [[InlineKeyboardButton(text=f"{p['label']} — {p['days']} days ({p['price']})", callback_data=f"ax:pdy:{i}", style=PRIMARY)]
            for i, p in enumerate(plans)]
    rows.append([InlineKeyboardButton(text="✏️ Custom days", callback_data="ax:pdc", style=None)])
    rows.append(cancel_row())
    await send("📅 Choose the <b>plan / duration</b>:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")


async def ask_limit(send, state, i):
    key, label, st, gkey = LIMIT_STEPS[i]
    await state.set_state(st)
    d = C.quota_value(gkey)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"Use default ({d})", callback_data=f"ax:pl:{i}:d", style=PRIMARY)], cancel_row()])
    await send(f"⚙️ Send the {label} for this user (a number), or use the default <b>{d}</b>:",
               reply_markup=kb, parse_mode="HTML")


async def show_confirm(send, state):
    d = await state.get_data()
    f, up, run = d.get("files"), d.get("upload_mb"), d.get("running")
    dflt = lambda v, k: f"default ({C.quota_value(k)})" if v is None else str(v)
    u = store.get_user(d["uid"]) or {"user_id": d["uid"]}
    await state.set_state(None)
    await send("🧾 <b>Confirm Premium</b>\n\n" + user_line(u) + "\n"
               f"📦 Plan: <b>{esc(d['label'])}</b> — {d['days']} days\n"
               f"📁 Files: <b>{dflt(f, 'premium_files')}</b>\n"
               f"⬆️ Upload: <b>{dflt(up, 'premium_upload_mb')}</b> MB\n"
               f"▶️ Running: <b>{dflt(run, 'premium_running')}</b>",
               reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                   [InlineKeyboardButton(text="✅ Confirm & Add", callback_data="ax:pok", style=SUCCESS)], cancel_row()]),
               parse_mode="HTML")


@router.callback_query(F.data == "ax:pa")
async def cb_prem_add(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "premium"):
        return
    await state.clear()
    await state.set_state(PremFlow.user)
    await cb.message.answer("➕ <b>Add Premium</b>\n\nSend the user's <b>Telegram ID</b> (or @username if they used the bot):",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^ax:xp:-?\d+:\d+$"))      # from a user's detail page
async def cb_prem_add_for(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "premium"):
        return
    await state.clear()
    await state.update_data(uid=int(cb.data.split(":")[2]))
    await ask_days(cb.message.answer)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^ax:ap:-?\d+:\d+$"))      # from a user's purchase request
async def cb_prem_approve(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "premium"):
        return
    _, _, uid, idx = cb.data.split(":")
    plans = store.get_plans()
    if int(idx) >= len(plans):
        return await cb.answer("Plan no longer exists.", show_alert=True)
    p = plans[int(idx)]
    await state.clear()
    await state.update_data(uid=int(uid), days=p["days"], label=p["label"])
    await cb.answer()
    await cb.message.answer(f"✅ Approving <b>{esc(p['label'])}</b> ({p['days']} days). Now set the limits:", parse_mode="HTML")
    await ask_limit(cb.message.answer, state, 0)


@router.message(PremFlow.user)
async def prem_user_input(m: types.Message, state: FSMContext):
    u = store.find_user(m.text or "")
    if not u:
        return await m.answer("❌ I don't know that @username. Send the numeric user ID instead.")
    await state.update_data(uid=u["user_id"])
    await state.set_state(None)
    await ask_days(m.answer)


@router.callback_query(F.data.startswith("ax:pdy:"))
async def cb_prem_days(cb: types.CallbackQuery, state: FSMContext):
    plans = store.get_plans()
    p = plans[int(cb.data.split(":")[2])]
    await state.update_data(days=p["days"], label=p["label"])
    await cb.answer()
    await ask_limit(cb.message.answer, state, 0)


@router.callback_query(F.data == "ax:pdc")
async def cb_prem_custom_days(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(PremFlow.days)
    await cb.message.answer("✏️ Send the number of <b>days</b> (1–3650):", parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.message(PremFlow.days)
async def prem_days_input(m: types.Message, state: FSMContext):
    try:
        days = int((m.text or "").strip())
        assert 1 <= days <= 3650
    except Exception:
        return await m.answer("❌ Send a whole number between 1 and 3650.")
    await state.update_data(days=days, label=f"{days} days")
    await ask_limit(m.answer, state, 0)


async def _limit_done(send, state, i, value):
    await state.update_data(**{LIMIT_STEPS[i][0]: value})
    if i + 1 < len(LIMIT_STEPS):
        await ask_limit(send, state, i + 1)
    else:
        await show_confirm(send, state)


@router.callback_query(F.data.regexp(r"^ax:pl:\d:d$"))
async def cb_limit_default(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await _limit_done(cb.message.answer, state, int(cb.data.split(":")[2]), None)


async def _limit_text(m, state, i):
    try:
        v = int((m.text or "").strip())
        assert 1 <= v <= 1000000
    except Exception:
        return await m.answer("❌ Send a whole number (1 or more).")
    await _limit_done(m.answer, state, i, v)


@router.message(PremFlow.files)
async def prem_files_input(m: types.Message, state: FSMContext):
    await _limit_text(m, state, 0)


@router.message(PremFlow.upload)
async def prem_upload_input(m: types.Message, state: FSMContext):
    await _limit_text(m, state, 1)


@router.message(PremFlow.running)
async def prem_running_input(m: types.Message, state: FSMContext):
    await _limit_text(m, state, 2)


@router.callback_query(F.data == "ax:pok")
async def cb_prem_confirm(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "premium"):
        return
    d = await state.get_data()
    if "uid" not in d or "days" not in d:
        return await cb.answer("Session expired, start again.", show_alert=True)
    await state.clear()
    expiry, dm_ok = await grant_premium(d["uid"], d["days"], d.get("files"), d.get("upload_mb"), d.get("running"),
                                        d["label"], cb.from_user.id)
    f, up, run = effective_limits(d["uid"])
    await cb.answer("✅ Premium added")
    await edit_or_send(cb, "✅ <b>Premium added</b>\n\n" f"🆔 <code>{d['uid']}</code>\n📦 {esc(d['label'])} — {d['days']} days\n"
                           f"📅 Expires {expiry.strftime('%d %b %Y %H:%M')}\n📁 {f} files • ⬆️ {up} MB • ▶️ {run} running\n"
                           + ("📨 The user was notified." if dm_ok else "⚠️ Could not message the user (they must press Start first)."))


@router.callback_query(F.data == "ax:pe")
async def cb_plans_edit(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "premium"):
        return
    cur = "\n".join(f"{p['days']}|{p['price']}|{p['label']}" for p in store.get_plans())
    await state.set_state(PlanEdit.text)
    await cb.message.answer("✏️ <b>Edit plans</b>\nSend ALL plans, one per line:\n<code>days|price|label</code>\n\n"
                            f"Current:\n<code>{html.escape(cur)}</code>", parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.message(PlanEdit.text)
async def plans_input(m: types.Message, state: FSMContext):
    try:
        plans = store.parse_plans(m.text or "")
    except Exception as e:
        return await m.answer(f"❌ {esc(e)}\nFormat: <code>30|$5|1 Month</code>", parse_mode="HTML")
    store.save_plans(plans)
    store.log_event(f"Plans edited by {m.from_user.id}")
    await state.clear()
    await m.answer("✅ Plans saved:\n" + "\n".join(f"• {esc(p['label'])} — {esc(p['price'])} ({p['days']} d)" for p in plans),
                   parse_mode="HTML")


# old /addpremium and /removepremium commands now use the same code (user gets the full-details DM too)
@router.message(Command("addpremium"))
async def cmd_addpremium(m: types.Message):
    if not await guard_msg(m, "premium"):
        return
    a = (m.text or "").split()
    try:
        uid, days = int(a[1]), int(a[2])
        assert days > 0
    except Exception:
        return await m.answer("Usage: /addpremium USER_ID DAYS   (or use 💎 Manage Premium for limits)")
    expiry, dm_ok = await grant_premium(uid, days, None, None, None, f"{days} days", m.from_user.id)
    await m.answer(f"✅ Premium added to <code>{uid}</code> until {expiry.strftime('%Y-%m-%d %H:%M')}"
                   + ("" if dm_ok else "\n⚠️ Could not message the user."), parse_mode="HTML")


@router.message(Command("removepremium"))
async def cmd_removepremium(m: types.Message):
    if not await guard_msg(m, "premium"):
        return
    try:
        uid = int((m.text or "").split()[1])
    except Exception:
        return await m.answer("Usage: /removepremium USER_ID")
    await revoke_premium(uid, m.from_user.id)
    await m.answer(f"Premium removed for {uid}.")


# ════════════════════════════════════════════════════════════════════
#  LIMITS  (free + premium defaults)
# ════════════════════════════════════════════════════════════════════
class LimitFlow(StatesGroup):
    value = State()


LIMIT_KEYS = [("free_files", "Free • files"), ("free_upload_mb", "Free • upload MB"), ("free_running", "Free • running"),
              ("premium_files", "Premium • files"), ("premium_upload_mb", "Premium • upload MB"), ("premium_running", "Premium • running")]


def render_limits():
    q = C.quota_value
    text = ("📏 <b>Limits</b>\n\n"
            f"<b>FREE users</b>: {q('free_files')} files • {q('free_upload_mb')} MB • {q('free_running')} running\n"
            f"<b>PREMIUM users</b>: {q('premium_files')} files • {q('premium_upload_mb')} MB • {q('premium_running')} running\n\n"
            "Tap a value to change it. (Per-user premium limits are set when you add Premium.)")
    rows = [[InlineKeyboardButton(text=f"✏️ {label}: {q(k)}", callback_data=f"ax:lm:{k}", style=PRIMARY)] for k, label in LIMIT_KEYS]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_LIMITS)
async def limits_menu(m: types.Message):
    if not await guard_msg(m, "limits"):
        return
    text, kb = render_limits()
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("ax:lm:"))
async def cb_limit_pick(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "limits"):
        return
    key = cb.data[len("ax:lm:"):]
    if key not in dict(LIMIT_KEYS):
        return await cb.answer()
    await state.set_state(LimitFlow.value)
    await state.update_data(key=key)
    await cb.message.answer(f"✏️ Send the new value for <b>{dict(LIMIT_KEYS)[key]}</b> (current {C.quota_value(key)}):",
                            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.message(LimitFlow.value)
async def limit_value_input(m: types.Message, state: FSMContext):
    key = (await state.get_data()).get("key")
    try:
        v = int((m.text or "").strip())
        assert 1 <= v <= 100000
        C.save_quota(key, v)
    except Exception:
        return await m.answer("❌ Send a whole number between 1 and 100000.")
    store.log_event(f"Limit {key}={v} by {m.from_user.id}")
    await state.clear()
    text, kb = render_limits()
    await m.answer("✅ Saved.\n\n" + text, reply_markup=kb, parse_mode="HTML")


# ════════════════════════════════════════════════════════════════════
#  FORCE JOIN settings
# ════════════════════════════════════════════════════════════════════
class FJ(StatesGroup):
    channel = State()
    link = State()
    text = State()
    image = State()
    join_text = State()
    verify_text = State()


STYLE_NAMES = {"primary": "🔵 Blue", "success": "🟢 Green", "danger": "🔴 Red", "": "⚪ Default"}


def render_fj():
    on = store.get_flag("fs_enabled")
    chs = store.list_channels()
    lines = [f"🔗 <b>Force Join</b> — {'🟢 ON' if on else '🔴 OFF'}\n"]
    lines += [f"{i}. {esc(c.get('title') or c['chat'])} — <code>{esc(c['chat'])}</code>" for i, c in enumerate(chs, 1)] or ["No channels added."]
    lines += ["", f"🖼 Image: {'set' if store.get('fs_image') else 'none'}",
              f"🔘 Join button: “{esc(store.get('fs_join_text'))}” — {STYLE_NAMES.get(store.get('fs_join_style'), '⚪ Default')}",
              f"🔘 Verify button: “{esc(store.get('fs_verify_text'))}” — {STYLE_NAMES.get(store.get('fs_verify_style'), '⚪ Default')}"]
    rows = [
        [InlineKeyboardButton(text="🔴 Turn OFF" if on else "🟢 Turn ON", callback_data="ax:ft", style=DANGER if on else SUCCESS)],
        [InlineKeyboardButton(text="➕ Add Channel", callback_data="ax:fa", style=SUCCESS),
         InlineKeyboardButton(text="➖ Remove Channel", callback_data="ax:fr", style=DANGER)],
        [InlineKeyboardButton(text="✏️ Edit Text", callback_data="ax:fx", style=PRIMARY),
         InlineKeyboardButton(text="🖼 Set Image", callback_data="ax:fi", style=PRIMARY)],
        [InlineKeyboardButton(text="🗑 Remove Image", callback_data="ax:fid", style=DANGER)] if store.get("fs_image") else [],
        [InlineKeyboardButton(text="✏️ Join Button Text", callback_data="ax:fjt", style=PRIMARY),
         InlineKeyboardButton(text="✏️ Verify Button Text", callback_data="ax:fvt", style=PRIMARY)],
        [InlineKeyboardButton(text="🎨 Join Color", callback_data="ax:fc:j", style=None),
         InlineKeyboardButton(text="🎨 Verify Color", callback_data="ax:fc:v", style=None)],
        [InlineKeyboardButton(text="👁 Preview", callback_data="ax:fp", style=None)],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


@router.message(F.text == BTN_FJ)
async def fj_menu(m: types.Message):
    if not await guard_msg(m, "forcejoin"):
        return
    text, kb = render_fj()
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


async def fj_refresh(cb):
    text, kb = render_fj()
    await edit_or_send(cb, text, kb)


@router.callback_query(F.data == "ax:fj")
async def cb_fj_home(cb: types.CallbackQuery):
    if await guard_cb(cb, "forcejoin"):
        await fj_refresh(cb)
        await cb.answer()


@router.callback_query(F.data == "ax:ft")
async def cb_fj_toggle(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    store.set_flag("fs_enabled", not store.get_flag("fs_enabled"))
    store.log_event(f"Force-join {'ON' if store.get_flag('fs_enabled') else 'OFF'} by {cb.from_user.id}")
    await fj_refresh(cb)
    await cb.answer()


# channels
def _parse_chat(s):
    s = (s or "").strip()
    if "t.me/" in s:
        tail = s.split("t.me/", 1)[1].split("?")[0].strip("/")
        if tail.startswith(("+", "joinchat")):
            return None
        return "@" + tail.split("/")[0]
    if s.startswith("@") and len(s) > 1:
        return s
    if s.lstrip("-").isdigit():
        return s
    return None


@router.callback_query(F.data == "ax:fa")
async def cb_fj_add(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "forcejoin"):
        return
    await state.set_state(FJ.channel)
    await cb.message.answer("➕ Send the channel <b>@username</b>, its t.me link, or its numeric ID (<code>-100…</code>).\n"
                            "⚠️ Add this bot as <b>admin</b> in that channel first.", parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.message(FJ.channel)
async def fj_channel_input(m: types.Message, state: FSMContext):
    chat = _parse_chat(m.text)
    if not chat:
        return await m.answer("❌ Send @username, https://t.me/username or the numeric ID (-100…). "
                              "A private invite link alone can't be checked — send the numeric ID.")
    try:
        info = await C.bot.get_chat(chat)
    except Exception as e:
        return await m.answer(f"❌ Telegram can't find that channel: {esc(e)}", parse_mode="HTML")
    warn = ""
    try:
        me = await C.bot.get_chat_member(info.id, (await C.bot.me()).id)
        if me.status not in ("administrator", "creator"):
            warn = "\n⚠️ The bot is NOT an admin there — membership can't be checked until you make it admin."
    except Exception:
        warn = "\n⚠️ The bot can't read the member list there — make it admin."
    ident = f"@{info.username}" if info.username else str(info.id)
    url = f"https://t.me/{info.username}" if info.username else (info.invite_link or None)
    if not url:
        await state.set_state(FJ.link)
        await state.update_data(ident=ident, title=info.title or ident, warn=warn)
        return await m.answer("🔗 This channel is private. Send its <b>invite link</b> (https://t.me/+…) for the Join button:",
                              parse_mode="HTML")
    store.add_channel(ident, url, info.title or ident)
    store.log_event(f"Force-join channel added {ident} by {m.from_user.id}")
    await state.clear()
    text, kb = render_fj()
    await m.answer(f"✅ Added <b>{esc(info.title)}</b>.{warn}\n\n{text}", reply_markup=kb, parse_mode="HTML")


@router.message(FJ.link)
async def fj_link_input(m: types.Message, state: FSMContext):
    link = (m.text or "").strip()
    if not link.startswith("https://t.me/"):
        return await m.answer("❌ Send a link starting with https://t.me/")
    d = await state.get_data()
    store.add_channel(d["ident"], link, d["title"])
    store.log_event(f"Force-join channel added {d['ident']} by {m.from_user.id}")
    await state.clear()
    text, kb = render_fj()
    await m.answer(f"✅ Added <b>{esc(d['title'])}</b>.{d.get('warn', '')}\n\n{text}", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "ax:fr")
async def cb_fj_remove_list(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    chs = store.list_channels()
    rows = [[InlineKeyboardButton(text=f"➖ {c.get('title') or c['chat']}"[:58], callback_data=f"ax:frm:{c['id']}", style=DANGER)] for c in chs]
    rows.append(back_row("ax:fj"))
    await edit_or_send(cb, "➖ Tap a channel to remove it:" if chs else "No channels to remove.", InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()


@router.callback_query(F.data.startswith("ax:frm:"))
async def cb_fj_remove(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    store.remove_channel(int(cb.data.split(":")[2]))
    store.log_event(f"Force-join channel removed by {cb.from_user.id}")
    await fj_refresh(cb)
    await cb.answer("Removed")


# text / image / button labels
async def _ask(cb, state, st, prompt):
    await state.set_state(st)
    await cb.message.answer(prompt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.callback_query(F.data == "ax:fx")
async def cb_fj_text(cb: types.CallbackQuery, state: FSMContext):
    if await guard_cb(cb, "forcejoin"):
        await _ask(cb, state, FJ.text, "✏️ Send the new Force-Join message (bold/italic/links allowed).\n"
                                       f"Current:\n\n{store.get('fs_text')}")


@router.callback_query(F.data == "ax:fi")
async def cb_fj_image(cb: types.CallbackQuery, state: FSMContext):
    if await guard_cb(cb, "forcejoin"):
        await _ask(cb, state, FJ.image, "🖼 Send ONE photo. It will appear first, with the text below it.")


@router.callback_query(F.data == "ax:fid")
async def cb_fj_image_del(cb: types.CallbackQuery):
    if await guard_cb(cb, "forcejoin"):
        store.put("fs_image", "")
        await fj_refresh(cb)
        await cb.answer("Image removed")


@router.callback_query(F.data == "ax:fjt")
async def cb_fj_jt(cb: types.CallbackQuery, state: FSMContext):
    if await guard_cb(cb, "forcejoin"):
        await _ask(cb, state, FJ.join_text, f"✏️ Send the new <b>Join button</b> text (current: {esc(store.get('fs_join_text'))}):")


@router.callback_query(F.data == "ax:fvt")
async def cb_fj_vt(cb: types.CallbackQuery, state: FSMContext):
    if await guard_cb(cb, "forcejoin"):
        await _ask(cb, state, FJ.verify_text, f"✏️ Send the new <b>Verify button</b> text (current: {esc(store.get('fs_verify_text'))}):")


async def _fj_saved(m, state, what):
    await state.clear()
    store.log_event(f"Force-join {what} changed by {m.from_user.id}")
    text, kb = render_fj()
    await m.answer(f"✅ {what} saved.\n\n{text}", reply_markup=kb, parse_mode="HTML")


@router.message(FJ.text)
async def fj_text_input(m: types.Message, state: FSMContext):
    if not m.text:
        return await m.answer("❌ Send text.")
    store.put("fs_text", m.html_text)
    await _fj_saved(m, state, "Message text")


@router.message(FJ.image, F.photo)
async def fj_image_input(m: types.Message, state: FSMContext):
    store.put("fs_image", m.photo[-1].file_id)
    await _fj_saved(m, state, "Image")


@router.message(FJ.image)
async def fj_image_bad(m: types.Message):
    await m.answer("❌ Please send a photo (not a file).")


@router.message(FJ.join_text)
async def fj_jt_input(m: types.Message, state: FSMContext):
    if not m.text or len(m.text) > 50:
        return await m.answer("❌ Send text up to 50 characters.")
    store.put("fs_join_text", m.text.strip())
    await _fj_saved(m, state, "Join button text")


@router.message(FJ.verify_text)
async def fj_vt_input(m: types.Message, state: FSMContext):
    if not m.text or len(m.text) > 50:
        return await m.answer("❌ Send text up to 50 characters.")
    store.put("fs_verify_text", m.text.strip())
    await _fj_saved(m, state, "Verify button text")


# colours
@router.callback_query(F.data.regexp(r"^ax:fc:[jv]$"))
async def cb_fj_color(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    which = cb.data.split(":")[2]
    rows = [[InlineKeyboardButton(text=label, callback_data=f"ax:fcs:{which}:{key or 'none'}", style=key or None)]
            for key, label in STYLE_NAMES.items()]
    rows.append(back_row("ax:fj"))
    await edit_or_send(cb, f"🎨 Choose the colour of the <b>{'Join' if which == 'j' else 'Verify'}</b> button:", InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()


@router.callback_query(F.data.startswith("ax:fcs:"))
async def cb_fj_color_set(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    _, _, which, key = cb.data.split(":")
    key = "" if key == "none" else key
    if key not in STYLE_NAMES:
        return await cb.answer()
    store.put("fs_join_style" if which == "j" else "fs_verify_style", key)
    await fj_refresh(cb)
    await cb.answer("Saved")


@router.callback_query(F.data == "ax:fp")
async def cb_fj_preview(cb: types.CallbackQuery):
    if not await guard_cb(cb, "forcejoin"):
        return
    chs = store.list_channels() or [{"chat": "@sample", "url": C.UPDATE_CHANNEL, "title": "Sample channel"}]
    await send_join_screen(cb.from_user.id, chs)
    await cb.answer("Preview sent")


# ════════════════════════════════════════════════════════════════════
#  ADMINS + per-admin permissions  (owner only)
# ════════════════════════════════════════════════════════════════════
class AdminFlow(StatesGroup):
    user = State()


def render_admins():
    lines = ["👑 <b>Admins</b>\n"]
    rows = []
    for aid in sorted(C.admin_ids):
        u = store.get_user(aid) or {"user_id": aid}
        tag = "👑 Owner" if is_owner(aid) else ("🔧 Main admin (.env)" if aid == C.ADMIN_ID else f"{len(store.get_perms(aid))}/{len(store.PERMISSIONS)} features")
        lines.append(f"{user_line(u)}\n   {tag}")
        if not is_owner(aid) and aid != C.ADMIN_ID:
            rows.append([InlineKeyboardButton(text=f"⚙️ {aid} • {store.display_name(u)}"[:58], callback_data=f"ax:ad:{aid}", style=PRIMARY)])
    rows.insert(0, [InlineKeyboardButton(text="➕ Add Admin", callback_data="ax:aa", style=SUCCESS)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_perms(aid):
    perms = store.get_perms(aid)
    u = store.get_user(aid) or {"user_id": aid}
    rows = [[InlineKeyboardButton(text=f"{'✅' if k in perms else '❌'} {label}", callback_data=f"ax:pt:{aid}:{k}",
                                  style=SUCCESS if k in perms else DANGER)] for k, label in store.PERMISSIONS.items()]
    rows.append([InlineKeyboardButton(text="✅ Grant all", callback_data=f"ax:pga:{aid}", style=SUCCESS),
                 InlineKeyboardButton(text="🚫 Revoke all", callback_data=f"ax:pra:{aid}", style=DANGER)])
    rows.append([InlineKeyboardButton(text="➖ Remove Admin", callback_data=f"ax:arm:{aid}", style=DANGER)])
    rows.append(back_row("ax:al", "🔙 Back to Admins"))
    return (f"⚙️ <b>Features this admin can control</b>\n{user_line(u)}\n\nTap to switch each feature ✅ / ❌ :"), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == BTN_ADMINS)
async def admins_menu(m: types.Message):
    if not is_owner(m.from_user.id):
        return await m.answer("❌ Only the owner can manage admins.")
    text, kb = render_admins()
    await m.answer(text, reply_markup=kb, parse_mode="HTML")


def _owner_only(cb):
    return is_owner(cb.from_user.id)


@router.callback_query(F.data == "ax:al")
async def cb_admins_list(cb: types.CallbackQuery):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    text, kb = render_admins()
    await edit_or_send(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "ax:aa")
async def cb_admin_add(cb: types.CallbackQuery, state: FSMContext):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    await state.set_state(AdminFlow.user)
    await cb.message.answer("➕ Send the new admin's <b>Telegram ID</b> (or @username if they used the bot):", parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[cancel_row()]))
    await cb.answer()


@router.message(AdminFlow.user)
async def admin_user_input(m: types.Message, state: FSMContext):
    if not is_owner(m.from_user.id):
        return
    u = store.find_user(m.text or "")
    if not u:
        return await m.answer("❌ I don't know that @username. Send the numeric user ID instead.")
    aid = u["user_id"]
    C.admin_ids.add(aid)
    _sql("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (aid,))
    if not store.get_perms(aid):
        store.set_perms(aid, [])
    store.log_event(f"Admin added {aid} by {m.from_user.id}")
    await state.clear()
    try:
        await C.bot.send_message(aid, "👑 You have been made an <b>admin</b> of this bot. Send /start to see the 🛠 Admin Panel.", parse_mode="HTML")
    except Exception:
        pass
    text, kb = render_perms(aid)
    await m.answer("✅ Admin added. Now choose what this admin may control:\n\n" + text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^ax:ad:-?\d+$"))
async def cb_admin_detail(cb: types.CallbackQuery):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    text, kb = render_perms(int(cb.data.split(":")[2]))
    await edit_or_send(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^ax:pt:-?\d+:\w+$"))
async def cb_perm_toggle(cb: types.CallbackQuery):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    _, _, aid, perm = cb.data.split(":")
    if perm not in store.PERMISSIONS:
        return await cb.answer()
    store.toggle_perm(int(aid), perm)
    text, kb = render_perms(int(aid))
    await edit_or_send(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^ax:p[gr]a:-?\d+$"))
async def cb_perm_all(cb: types.CallbackQuery):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    _, kind, aid = cb.data.split(":")
    store.set_perms(int(aid), list(store.PERMISSIONS) if kind == "pga" else [])
    text, kb = render_perms(int(aid))
    await edit_or_send(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^ax:arm:-?\d+$"))
async def cb_admin_remove(cb: types.CallbackQuery):
    if not _owner_only(cb):
        return await cb.answer("❌ Owner only.", show_alert=True)
    aid = int(cb.data.split(":")[2])
    if is_owner(aid) or aid == C.ADMIN_ID:
        return await cb.answer("❌ The owner / main admin can't be removed.", show_alert=True)
    C.admin_ids.discard(aid)
    _sql("DELETE FROM admins WHERE user_id=?", (aid,))
    store.drop_perms(aid)
    store.log_event(f"Admin removed {aid} by {cb.from_user.id}")
    try:
        await C.bot.send_message(aid, "ℹ️ You are no longer an admin of this bot.")
    except Exception:
        pass
    text, kb = render_admins()
    await edit_or_send(cb, text, kb)
    await cb.answer("Admin removed")


# ════════════════════════════════════════════════════════════════════
#  BROADCAST
# ════════════════════════════════════════════════════════════════════
class BC(StatesGroup):
    msg = State()


@router.message(F.text == BTN_BC)
async def bc_menu(m: types.Message, state: FSMContext):
    if not await guard_msg(m, "broadcast"):
        return
    await state.set_state(BC.msg)
    await m.answer(f"📢 <b>Broadcast</b> to <b>{store.count_users()}</b> users.\n\nSend the message now (text, photo, anything). /cancel to abort.",
                   parse_mode="HTML")


@router.message(BC.msg)
async def bc_input(m: types.Message, state: FSMContext):
    await state.update_data(chat_id=m.chat.id, msg_id=m.message_id)
    await state.set_state(None)
    await m.answer("👆 This is what users will receive. Send it to everyone?",
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                       [InlineKeyboardButton(text="✅ Send to all", callback_data="ax:bcok", style=SUCCESS)], cancel_row()]))


@router.callback_query(F.data == "ax:bcok")
async def cb_bc_send(cb: types.CallbackQuery, state: FSMContext):
    if not await guard_cb(cb, "broadcast"):
        return
    d = await state.get_data()
    await state.clear()
    if "msg_id" not in d:
        return await cb.answer("Session expired.", show_alert=True)
    await cb.answer()
    ids = [u for u in store.all_user_ids() if u not in C.banned_users and u != cb.from_user.id]
    status = await cb.message.answer(f"📢 Sending to {len(ids)} users…")
    ok = fail = 0
    for uid in ids:
        try:
            await C.bot.copy_message(uid, d["chat_id"], d["msg_id"])
            ok += 1
        except Exception as e:
            fail += 1
            ra = getattr(e, "retry_after", None)
            if ra:
                await asyncio.sleep(ra)
        await asyncio.sleep(0.05)
    store.log_event(f"Broadcast by {cb.from_user.id}: {ok} ok / {fail} failed")
    await status.edit_text(f"✅ <b>Broadcast complete</b>\n\n✅ Sent: {ok}\n❌ Failed: {fail}", parse_mode="HTML")


# ════════════════════════════════════════════════════════════════════
#  LOGS
# ════════════════════════════════════════════════════════════════════
@router.message(F.text == BTN_LOGS)
async def logs_menu(m: types.Message):
    if not await guard_msg(m, "logs"):
        return
    ev = store.recent_events(25)
    body = "\n".join(f"<code>{e['ts'][5:16].replace('T', ' ')}</code> {esc(e['text'])}" for e in ev) or "No activity yet."
    await m.answer(f"📝 <b>Activity log</b> (latest 25)\n\n{body}", parse_mode="HTML")
