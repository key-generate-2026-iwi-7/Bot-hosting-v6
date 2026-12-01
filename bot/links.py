"""Owner-editable link buttons.

Every button that opens a web link (Contact Admin, Updates Channel, Community, YouTube) is defined here.
The owner edits them from  🛠 Admin Panel -> 🔗 Links :
    - change the link, change the button text, hide / show the button, reset to default.
Values are stored in the settings table (keys link_<name>_url / _label / _on); empty = default.
Force-Join channel buttons have their own editor (🔗 Force Join).
"""
import html
import re

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup

import admin_ext as A
import store
from ui import DANGER, PRIMARY, SUCCESS, InlineKeyboardButton

router = Router()

ORDER = ["contact", "channel", "community", "youtube"]
TITLES = {"contact": "Contact Admin", "channel": "Updates Channel", "community": "Community", "youtube": "YouTube"}
WHERE = {"contact": "main menu + Support Hub", "channel": "main menu + Support Hub + welcome text",
         "community": "main menu + Support Hub", "youtube": "Support Hub + welcome text"}
_DEFAULTS = {}


def configure(username, update_channel, youtube_url):
    uname = (username or "").strip().lstrip("@")
    _DEFAULTS.update({
        "contact": ("💬 Contact Admin", f"https://t.me/{uname}" if uname else ""),
        "channel": ("📢 Updates Channel", update_channel or ""),
        "community": ("👥 Community", ""),
        "youtube": ("🎥 YouTube", youtube_url or ""),
    })


def label(key):
    return store.get(f"link_{key}_label", "") or _DEFAULTS[key][0]


def url(key):
    return store.get(f"link_{key}_url", "") or _DEFAULTS[key][1]


def enabled(key):
    return store.get(f"link_{key}_on", "") != "0" and bool(url(key))


def button(key):
    return InlineKeyboardButton(text=label(key)[:60], url=url(key)) if enabled(key) else None


def rows(*keys):
    """One row per visible link button (hidden / empty links are skipped)."""
    return [[b] for b in (button(k) for k in keys) if b]


def pair_rows(*keys):
    """Visible link buttons, two per row."""
    bs = [b for b in (button(k) for k in keys) if b]
    return [bs[i:i + 2] for i in range(0, len(bs), 2)]


def welcome_lines():
    out = []
    if enabled("channel"):
        out.append(f"📢 <b>Updates:</b> {html.escape(url('channel'))}")
    if enabled("youtube"):
        out.append(f"🎥 <b>YouTube:</b> {html.escape(url('youtube'))}")
    return "\n".join(out) or "📢 <b>Updates:</b> —"


def normalize_url(text):
    t = (text or "").strip()
    if not t or len(t) > 300 or re.search(r"\s", t):
        return None
    if t.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{4,32}", t):
        return "https://t.me/" + t[1:]
    if re.match(r"^(t\.me|telegram\.me)/", t, re.I):
        t = "https://" + t
    if re.match(r"^(https?|tg)://\S+", t, re.I):
        return t
    if re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/\S*)?", t):
        return "https://" + t
    return None


# ════════════════════════════════════════════════════════════════════
#  OWNER UI
# ════════════════════════════════════════════════════════════════════
class LinkFlow(StatesGroup):
    url = State()
    label = State()


def kb(rows_):
    return InlineKeyboardMarkup(inline_keyboard=rows_)


def btn(text, data, style="auto"):
    return InlineKeyboardButton(text=text, callback_data=data, style=style)


def list_view():
    rows_ = [[btn(f"{label(k)} — {'✅ shown' if enabled(k) else '🚫 hidden'}", f"lk:v:{k}", PRIMARY)] for k in ORDER]
    text = ("🔗 <b>Link buttons</b>\n\nThese are all the buttons that open a link. "
            "Tap one to change its link or text, hide it, or reset it.\n"
            "<i>Force-Join channel buttons are edited in 🔗 Force Join.</i>")
    return text, kb(rows_)


def detail_view(key):
    on = enabled(key)
    shown_url = url(key)
    status = "✅ Shown to users" if on else ("🚫 Hidden" if shown_url else "🚫 Hidden (no link set)")
    text = (f"🔗 <b>{TITLES[key]}</b>\n\n"
            f"🏷 Button text: <b>{html.escape(label(key))}</b>\n"
            f"🌐 Link: {html.escape(shown_url) if shown_url else '—'}\n"
            f"📍 Appears in: {WHERE[key]}\n"
            f"📌 Status: {status}")
    toggle = btn("🚫 Hide button" if on else "✅ Show button", f"lk:x:{key}", DANGER if on else SUCCESS)
    return text, kb([[btn("✏️ Edit Link", f"lk:e:{key}", SUCCESS), btn("🏷 Edit Button Text", f"lk:t:{key}", PRIMARY)],
                     [toggle, btn("↩️ Reset to default", f"lk:r:{key}", DANGER)],
                     [btn("◀️ Back", "lk:list", PRIMARY)]])


@router.message(F.text == A.BTN_LINKS)
async def links_menu(m: types.Message):
    if not await A.guard_msg(m, "links"):
        return
    text, markup = list_view()
    await m.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data == "lk:list")
async def cb_list(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "links"):
        return
    text, markup = list_view()
    await A.edit_or_send(cb, text, markup)
    await cb.answer()


def _key(cb):
    k = cb.data.split(":")[2]
    return k if k in ORDER else None


@router.callback_query(F.data.startswith("lk:v:"))
async def cb_view(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "links") or not _key(cb):
        return
    text, markup = detail_view(_key(cb))
    await A.edit_or_send(cb, text, markup)
    await cb.answer()


@router.callback_query(F.data.startswith("lk:e:"))
async def cb_edit_url(cb: types.CallbackQuery, state: FSMContext):
    if not await A.guard_cb(cb, "links") or not _key(cb):
        return
    await state.set_state(LinkFlow.url)
    await state.update_data(key=_key(cb))
    await cb.message.answer(f"✏️ <b>Send the new link for {TITLES[_key(cb)]}</b>\n\n"
                            "Examples:\n<code>https://t.me/yourchannel</code>\n<code>@yourusername</code>\n"
                            "<code>https://example.com</code>",
                            reply_markup=kb([A.cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(LinkFlow.url)
async def got_url(m: types.Message, state: FSMContext):
    if not await A.guard_msg(m, "links"):
        return
    new = normalize_url(m.text)
    if not new:
        return await m.answer("❌ That is not a valid link. Send something like https://t.me/name or @username.")
    key = (await state.get_data()).get("key")
    await state.clear()
    if key not in ORDER:
        return
    store.put(f"link_{key}_url", new)
    store.put(f"link_{key}_on", "1")
    store.log_event(f"Link '{key}' changed by {m.from_user.id}")
    text, markup = detail_view(key)
    await m.answer("✅ Link saved.\n\n" + text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("lk:t:"))
async def cb_edit_label(cb: types.CallbackQuery, state: FSMContext):
    if not await A.guard_cb(cb, "links") or not _key(cb):
        return
    await state.set_state(LinkFlow.label)
    await state.update_data(key=_key(cb))
    await cb.message.answer(f"🏷 <b>Send the new button text for {TITLES[_key(cb)]}</b> (max 30 characters, emoji allowed):",
                            reply_markup=kb([A.cancel_row()]), parse_mode="HTML")
    await cb.answer()


@router.message(LinkFlow.label)
async def got_label(m: types.Message, state: FSMContext):
    if not await A.guard_msg(m, "links"):
        return
    text_in = (m.text or "").strip()
    if not text_in or len(text_in) > 30:
        return await m.answer("❌ Send text up to 30 characters.")
    key = (await state.get_data()).get("key")
    await state.clear()
    if key not in ORDER:
        return
    store.put(f"link_{key}_label", text_in)
    store.log_event(f"Link '{key}' text changed by {m.from_user.id}")
    text, markup = detail_view(key)
    await m.answer("✅ Button text saved.\n\n" + text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("lk:x:"))
async def cb_toggle(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "links") or not _key(cb):
        return
    key = _key(cb)
    if not url(key):
        return await cb.answer("Set a link first (Edit Link).", show_alert=True)
    store.put(f"link_{key}_on", "0" if enabled(key) else "1")
    text, markup = detail_view(key)
    await A.edit_or_send(cb, text, markup)
    await cb.answer("Saved")


@router.callback_query(F.data.startswith("lk:r:"))
async def cb_reset(cb: types.CallbackQuery):
    if not await A.guard_cb(cb, "links") or not _key(cb):
        return
    key = _key(cb)
    for suffix in ("url", "label", "on"):
        store.put(f"link_{key}_{suffix}", "")
    store.log_event(f"Link '{key}' reset by {cb.from_user.id}")
    text, markup = detail_view(key)
    await A.edit_or_send(cb, text, markup)
    await cb.answer("Reset to default")


def setup(dp):
    dp.include_router(router)
