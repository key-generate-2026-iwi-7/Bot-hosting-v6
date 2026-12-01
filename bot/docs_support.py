"""Documentation + Support tickets.

User side
    "📖 Documentation" (reply keyboard)  ->  topic menu  ->  topic page (edited in place, Back button)
    "Support & Tickets" -> Create Support Ticket (subject -> description) / My Tickets / add a reply
Admin side
    new ticket / user reply -> notification with Reply + Close buttons
    "🎫 Tickets" button in the Admin Panel (permission key: tickets) -> open tickets list
    admin reply is delivered to the user's chat; Close tells the user the ticket is closed

Everything is stored in the same SQLite DB (tables: tickets, ticket_msgs).
"""
import html
from datetime import datetime

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup

import admin_ext as A
import links
import store
from ui import DANGER, PRIMARY, SUCCESS, InlineKeyboardButton

router = Router()

MAX_OPEN_TICKETS = 3
SUBJECT_MAX, BODY_MAX, REPLY_MAX = 80, 2000, 2000


def esc(x):
    return html.escape(str(x))


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text, data, style="auto"):
    return InlineKeyboardButton(text=text, callback_data=data, style=style)


def cancel_row():
    return [btn("✖️ Cancel", "ax:cancel", DANGER)]


# ════════════════════════════════════════════════════════════════════
#  DOCUMENTATION
# ════════════════════════════════════════════════════════════════════
TOPICS = [
    ("rules", "📁 Hosting Rules & Limits"),
    ("env", "🔐 Environment Variables"),
    ("deploy", "🚀 Deployment Lifecycle"),
    ("support", "🛠 Support & Tickets"),
]


def menu_text():
    return "📖 <b>Documentation</b>\nSelect a topic:"


def menu_kb():
    return kb([[btn(label, f"doc:{key}", PRIMARY if key != "support" else SUCCESS)] for key, label in TOPICS])


def _limits_for(uid):
    q = A.C.quota_value
    if A.C.is_premium(uid):
        own = store.get_premium_limits(uid) or {}
        return ("PREMIUM",
                own.get("files") or q("premium_files"),
                own.get("upload_mb") or q("premium_upload_mb"),
                own.get("running") or q("premium_running"))
    return "FREE", q("free_files"), q("free_upload_mb"), q("free_running")


def topic_page(key, uid):
    """Returns (html_text, keyboard) for one topic."""
    back = btn("◀️ Back", "doc:menu", DANGER)
    if key == "rules":
        plan, files, mb, running = _limits_for(uid)
        body = (f"📦 Maximum upload: <b>{mb} MB per file</b>\n"
                f"🗂 Files you can keep: <b>{files}</b>\n"
                f"▶️ Scripts running at the same time: <b>{running}</b>\n"
                "🧩 Supported files: <code>.py</code>, <code>.js</code>, <code>.zip</code>\n"
                "📦 A ZIP is extracted and its .py / .js files appear in My Files\n"
                "🔁 Uploading the same file name again saves it as <code>name_2.py</code>\n"
                f"💎 Your plan: <b>{plan}</b> (see Premium for bigger limits)")
        return f"📁 <b>Hosting Rules &amp; Limits</b>\n<blockquote>{body}</blockquote>", kb([[back]])
    if key == "env":
        body = ("Hosted scripts do not receive this bot's own keys, so put your own keys in a "
                "<code>.env</code> file next to your script (inside your ZIP) and never in public code or chat.\n"
                "Read them in Python with <code>python-dotenv</code> (installed automatically):")
        code = ('<pre><code class="language-python">import os\n'
                'from dotenv import load_dotenv\n'
                'load_dotenv()\n'
                'BOT_TOKEN = os.getenv("BOT_TOKEN")</code></pre>')
        return (f"🔐 <b>Environment Variables</b>\n<blockquote>{body}</blockquote>\n{code}"
                "<i>Never commit secrets to GitHub.</i>"), kb([[back]])
    if key == "deploy":
        body = ("1️⃣ Tap 📤 Upload and send your <code>.py</code>, <code>.js</code> or <code>.zip</code> file.\n"
                "2️⃣ For a ZIP, tap Extract ZIP so its files are registered in 📁 My Files.\n"
                "3️⃣ List dependencies in <code>requirements.txt</code>, one package per line "
                "(missing imports are also installed automatically before start).\n"
                "4️⃣ Open 📁 My Files, tap ▶️ Run. Use the log button to see output, Stop to halt, Delete to remove.")
        return f"🚀 <b>Deployment Lifecycle</b>\n<blockquote>{body}</blockquote>", kb([[back]])
    if key == "support":
        body = ("Tap <b>Create Support Ticket</b>.\n"
                "Send a short subject, then describe the issue and include relevant log details.\n"
                "Support replies right here in this chat. Use <b>My Tickets</b> to see the answers.\n"
                "Please never include passwords, tokens, or secret keys.")
        return (f"🛠 <b>Support &amp; Tickets</b>\n<blockquote>{body}</blockquote>",
                kb([[back, btn("➕ Create Support Ticket", "tku:new", SUCCESS)],
                    [btn("📨 My Tickets", "tku:my", PRIMARY)]]))
    return menu_text(), menu_kb()


# ════════════════════════════════════════════════════════════════════
#  SUPPORT HUB  (reply keyboard "🛟 Support Hub")
# ════════════════════════════════════════════════════════════════════
def hub_view():
    rows = [[btn("📥 Active Ticket Inbox", "tku:my", PRIMARY)]]
    faq_row = [btn("❓ FAQ", "doc:menu", PRIMARY)]
    ch = links.button("channel")
    rows.append(faq_row + ([ch] if ch else []))
    rows.append([btn("🛠 Support & Tickets", "doc:support", PRIMARY)])
    rows += links.pair_rows("community", "youtube")
    rows += links.rows("contact")
    return "🛠 <b>Support Hub</b>\nOpen a ticket to chat with support.", kb(rows)


@router.message(F.text == "🛟 Support Hub")
@router.message(Command("support"))
async def msg_hub(m: types.Message, state: FSMContext):
    await state.clear()
    text, markup = hub_view()
    await m.answer(text, reply_markup=markup, parse_mode="HTML")


@router.message(F.text == "📖 Documentation")
@router.message(Command("docs"))
async def msg_docs(m: types.Message, state: FSMContext):
    await state.clear()
    await m.answer(menu_text(), reply_markup=menu_kb(), parse_mode="HTML")


@router.callback_query(F.data == "doc:menu")
async def cb_doc_menu(cb: types.CallbackQuery):
    await A.edit_or_send(cb, menu_text(), menu_kb())
    await cb.answer()


@router.callback_query(F.data.startswith("doc:"))
async def cb_doc_topic(cb: types.CallbackQuery):
    text, markup = topic_page(cb.data.split(":", 1)[1], cb.from_user.id)
    await A.edit_or_send(cb, text, markup)
    await cb.answer()


# ════════════════════════════════════════════════════════════════════
#  TICKET HELPERS
# ════════════════════════════════════════════════════════════════════
STATUS_LABEL = {"open": "🟡 Open", "answered": "🟢 Answered", "closed": "⚫ Closed"}


def _stamp(ts):
    try:
        return datetime.fromisoformat(ts).strftime("%d %b %H:%M")
    except Exception:
        return ts or ""


def conversation(t, limit_chars=3200):
    parts = []
    for msg in t["msgs"]:
        who = "🧑 You" if msg["sender"] == "user" else "🛠 Support"
        parts.append(f"<b>{who}</b> <i>{_stamp(msg['ts'])}</i>\n{esc(msg['text'])}")
    text = "\n\n".join(parts)
    return text if len(text) <= limit_chars else "…" + text[-limit_chars:]


def user_ticket_text(t):
    return (f"🎫 <b>Ticket #{t['id']}</b> — {STATUS_LABEL.get(t['status'], t['status'])}\n"
            f"📝 <b>{esc(t['subject'])}</b>\n\n{conversation(t)}")


def admin_ticket_text(t):
    u = store.get_user(t["user_id"]) or {"user_id": t["user_id"]}
    return (f"🎫 <b>Ticket #{t['id']}</b> — {STATUS_LABEL.get(t['status'], t['status'])}\n"
            f"{A.user_line(u)}\n📝 <b>{esc(t['subject'])}</b>\n\n"
            + conversation(t).replace("🧑 You", "🧑 User"))


def admin_ticket_kb(t):
    rows = []
    if t["status"] != "closed":
        rows.append([btn("💬 Reply", f"tka:r:{t['id']}", SUCCESS), btn("✅ Close Ticket", f"tka:c:{t['id']}", DANGER)])
    rows.append([btn("📋 Open Tickets", "tka:list", PRIMARY)])
    return kb(rows)


async def notify_admins_ticket(tid, headline):
    t = store.ticket_get(tid)
    await A.notify_admins(f"{headline}\n\n{admin_ticket_text(t)}", perm="tickets", markup=admin_ticket_kb(t))


# ════════════════════════════════════════════════════════════════════
#  USER: create ticket
# ════════════════════════════════════════════════════════════════════
class TicketFlow(StatesGroup):
    subject = State()
    body = State()


class UserReply(StatesGroup):
    text = State()


@router.callback_query(F.data == "tku:new")
async def cb_new(cb: types.CallbackQuery, state: FSMContext):
    if store.count_unclosed_for_user(cb.from_user.id) >= MAX_OPEN_TICKETS:
        return await cb.answer(f"You already have {MAX_OPEN_TICKETS} unresolved tickets. "
                               "Wait for a reply or add a message to an existing ticket.", show_alert=True)
    await state.set_state(TicketFlow.subject)
    await cb.message.answer("🎫 <b>Send a short subject for your support ticket:</b>",
                            reply_markup=kb([cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(TicketFlow.subject)
async def got_subject(m: types.Message, state: FSMContext):
    subject = (m.text or "").strip()
    if not subject:
        return await m.answer("❌ Please send the subject as text.")
    if len(subject) > SUBJECT_MAX:
        return await m.answer(f"❌ Too long. Keep the subject under {SUBJECT_MAX} characters.")
    await state.update_data(subject=subject)
    await state.set_state(TicketFlow.body)
    await m.answer("✍️ <b>Now describe the issue</b> and include relevant log details.\n"
                   "Never include passwords, tokens, or secret keys.",
                   reply_markup=kb([cancel_row()]), parse_mode="HTML")


@router.message(TicketFlow.body)
async def got_body(m: types.Message, state: FSMContext):
    body = (m.text or "").strip()
    if not body:
        return await m.answer("❌ Please describe the issue as text.")
    if len(body) > BODY_MAX:
        return await m.answer(f"❌ Too long. Keep it under {BODY_MAX} characters.")
    subject = (await state.get_data()).get("subject", "Support request")
    await state.clear()
    tid = store.ticket_create(m.from_user.id, subject, body)
    store.log_event(f"Ticket #{tid} opened by {m.from_user.id}")
    await m.answer(f"✅ <b>Ticket #{tid} created.</b>\n\nSupport will reply here in this chat. "
                   "You can follow it in Documentation → Support &amp; Tickets → My Tickets.",
                   parse_mode="HTML",
                   reply_markup=kb([[btn("📨 My Tickets", "tku:my", PRIMARY)]]))
    await notify_admins_ticket(tid, "🆕 <b>New support ticket</b>")


# ════════════════════════════════════════════════════════════════════
#  USER: my tickets / view / add message
# ════════════════════════════════════════════════════════════════════
@router.callback_query(F.data == "tku:my")
async def cb_my(cb: types.CallbackQuery):
    items = store.tickets_for_user(cb.from_user.id)
    rows = [[btn(f"#{t['id']} • {t['subject'][:30]} • {STATUS_LABEL[t['status']].split()[1]}",
                 f"tku:v:{t['id']}", PRIMARY)] for t in items]
    rows.append([btn("◀️ Back", "doc:support", DANGER)])
    text = "📨 <b>My Tickets</b>\n" + ("Tap a ticket to open it:" if items else "You have no tickets yet.")
    await A.edit_or_send(cb, text, kb(rows))
    await cb.answer()


def _own(cb, tid):
    t = store.ticket_get(tid)
    return t if t and t["user_id"] == cb.from_user.id else None


@router.callback_query(F.data.startswith("tku:v:"))
async def cb_view(cb: types.CallbackQuery):
    t = _own(cb, int(cb.data.split(":")[2]))
    if not t:
        return await cb.answer("Ticket not found.", show_alert=True)
    rows = []
    if t["status"] != "closed":
        rows.append([btn("✍️ Add Message", f"tku:r:{t['id']}", SUCCESS)])
    rows.append([btn("◀️ Back", "tku:my", DANGER)])
    await A.edit_or_send(cb, user_ticket_text(t), kb(rows))
    await cb.answer()


@router.callback_query(F.data.startswith("tku:r:"))
async def cb_user_reply(cb: types.CallbackQuery, state: FSMContext):
    tid = int(cb.data.split(":")[2])
    t = _own(cb, tid)
    if not t or t["status"] == "closed":
        return await cb.answer("This ticket is closed. Create a new ticket.", show_alert=True)
    await state.set_state(UserReply.text)
    await state.update_data(tid=tid)
    await cb.message.answer(f"✍️ <b>Send your message for ticket #{tid}:</b>",
                            reply_markup=kb([cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(UserReply.text)
async def got_user_reply(m: types.Message, state: FSMContext):
    text = (m.text or "").strip()
    if not text or len(text) > REPLY_MAX:
        return await m.answer(f"❌ Send text up to {REPLY_MAX} characters.")
    tid = (await state.get_data()).get("tid")
    t = store.ticket_get(tid) if tid else None
    await state.clear()
    if not t or t["user_id"] != m.from_user.id or t["status"] == "closed":
        return await m.answer("❌ This ticket is not available any more.")
    store.ticket_add_msg(tid, "user", text, status="open")
    await m.answer(f"✅ Message added to ticket #{tid}. Support will reply here.")
    await notify_admins_ticket(tid, f"💬 <b>New message on ticket #{tid}</b>")


# ════════════════════════════════════════════════════════════════════
#  ADMIN: list / view / reply / close
# ════════════════════════════════════════════════════════════════════
class AdminReply(StatesGroup):
    text = State()


def _open_list():
    items = store.tickets_by_status(["open"])
    rows = [[btn(f"#{t['id']} • {t['subject'][:34]}", f"tka:v:{t['id']}", PRIMARY)] for t in items]
    text = (f"🎫 <b>Open tickets</b> ({len(items)})\nTap one to read and reply:" if items
            else "🎫 <b>No open tickets</b> 🎉")
    return text, kb(rows) if rows else None


@router.message(F.text == A.BTN_TICKETS)
async def admin_tickets(m: types.Message):
    if not await A.guard_msg(m, "tickets"):
        return
    text, markup = _open_list()
    await m.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data == "tka:list")
async def cb_admin_list(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "tickets"):
        return
    text, markup = _open_list()
    await A.edit_or_send(cb, text, markup)
    await cb.answer()


@router.callback_query(F.data.startswith("tka:v:"))
async def cb_admin_view(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "tickets"):
        return
    t = store.ticket_get(int(cb.data.split(":")[2]))
    if not t:
        return await cb.answer("Ticket not found.", show_alert=True)
    await A.edit_or_send(cb, admin_ticket_text(t), admin_ticket_kb(t))
    await cb.answer()


@router.callback_query(F.data.startswith("tka:r:"))
async def cb_admin_reply(cb: types.CallbackQuery, state: FSMContext):
    if not await A.guard_cb(cb, "tickets"):
        return
    tid = int(cb.data.split(":")[2])
    t = store.ticket_get(tid)
    if not t or t["status"] == "closed":
        return await cb.answer("Ticket is closed or missing.", show_alert=True)
    await state.set_state(AdminReply.text)
    await state.update_data(tid=tid)
    await cb.message.answer(f"✍️ <b>Send your reply for ticket #{tid}</b> (it goes straight to the user):",
                            reply_markup=kb([cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(AdminReply.text)
async def got_admin_reply(m: types.Message, state: FSMContext):
    if not await A.guard_msg(m, "tickets"):
        return
    text = (m.text or "").strip()
    if not text or len(text) > REPLY_MAX:
        return await m.answer(f"❌ Send text up to {REPLY_MAX} characters.")
    tid = (await state.get_data()).get("tid")
    t = store.ticket_get(tid) if tid else None
    await state.clear()
    if not t or t["status"] == "closed":
        return await m.answer("❌ Ticket is closed or missing.")
    store.ticket_add_msg(tid, "admin", text, status="answered")
    store.log_event(f"Ticket #{tid} answered by {m.from_user.id}")
    try:
        await A.C.bot.send_message(
            t["user_id"], f"💬 <b>Support replied to ticket #{tid}</b>\n📝 {esc(t['subject'])}\n\n{esc(text)}",
            parse_mode="HTML", reply_markup=kb([[btn("📨 My Tickets", f"tku:v:{tid}", PRIMARY)]]))
        await m.answer(f"✅ Reply sent to the user (ticket #{tid}).")
    except Exception as e:
        await m.answer(f"⚠️ Saved, but the user could not be messaged: {esc(e)}", parse_mode="HTML")


@router.callback_query(F.data.startswith("tka:c:"))
async def cb_admin_close(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "tickets"):
        return
    tid = int(cb.data.split(":")[2])
    t = store.ticket_get(tid)
    if not t:
        return await cb.answer("Ticket not found.", show_alert=True)
    store.ticket_set_status(tid, "closed")
    store.log_event(f"Ticket #{tid} closed by {cb.from_user.id}")
    try:
        await A.C.bot.send_message(t["user_id"], f"✅ <b>Your ticket #{tid} was closed.</b>\n"
                                   "If you still need help, create a new ticket from Documentation.", parse_mode="HTML")
    except Exception:
        pass
    t = store.ticket_get(tid)
    await A.edit_or_send(cb, admin_ticket_text(t), admin_ticket_kb(t))
    await cb.answer("Ticket closed.")


def setup(dp):
    dp.include_router(router)
