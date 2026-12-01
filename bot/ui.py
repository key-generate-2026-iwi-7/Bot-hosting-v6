"""Coloured Telegram buttons (official Bot API `style` field).

Telegram Bot API 9.4 added `style` to InlineKeyboardButton and KeyboardButton:
    "primary" = blue, "success" = green, "danger" = red, no style = default grey.

Colour rules used everywhere in this bot (one place, so it stays consistent):
    GREEN  (success) : positive / "go" actions  -> Upload, Run, Add, Join, Verify, Approve, Unlock, Premium
    RED    (danger)  : destructive / blocking   -> Delete, Stop, Ban, Remove, Lock, Clear
    BLUE   (primary) : main navigation          -> My Files, Dashboard, Stats, Users, Admin, Settings
    BLUE   (primary) : neutral / secondary      -> Back, Main Menu, Home, Help, Contact, Refresh, page arrows, links
    RED    (danger)  : Cancel / Close / Skip
    Every button always gets a colour (unknown labels get a stable colour picked from the text).

If your Telegram client / library ever rejects the field, set BUTTON_COLORS=off in .env
and every button silently falls back to the normal grey style.\nStyle "none" on a single button keeps just that one grey.
"""
import os
import zlib

from aiogram.types import (
    InlineKeyboardButton as _InlineKeyboardButton,
    KeyboardButton as _KeyboardButton,
)

COLORS_ON = os.getenv("BUTTON_COLORS", "on").strip().lower() not in ("off", "0", "false", "no")

PRIMARY, SUCCESS, DANGER = "primary", "success", "danger"

# Checked in this order: neutral first so "Back to Admin" never turns red/blue by accident.
_NEUTRAL = ("back", "main menu", "home", "help", "contact", "refresh", "cancel", "close", "prev", "next",
            "updates", "skip", "preview", "test again", "speed", "search", "info", "◀", "▶ page", "⬅", "➡")
_CANCEL = ("cancel", "close", "skip")
_UNDO = ("unban", "unlock", "🔓")   # contain "ban"/"lock" but are the positive (green) action
_DANGER = ("delete", "stop", "ban", "remove", "lock bot", "🔒", "clear", "revoke", "reject", "decline", "restart", "disable", "turn off", "turn_off")
_SUCCESS = ("upload", "run", "add", "join", "verify", "joined", "approve", "unlock", "🔓", "premium", "confirm",
            "save", "send", "enable", "turn on", "grant", "extract", "yes", "buy")
_PRIMARY = ("files", "dashboard", "stats", "users", "admin", "settings", "limits", "plans", "force", "broadcast",
            "logs", "favorites", "uptime", "status", "analytics", "edit", "view", "manage", "panel", "features")


def auto_style(text, callback_data=None, url=None):
    """Pick a colour for EVERY button (never returns None): label rules first, then a stable fallback."""
    t = (text or "").lower()
    if any(k in t for k in _CANCEL):
        return DANGER
    if any(k in t for k in _NEUTRAL):
        return PRIMARY
    if any(k in t for k in _UNDO):
        return SUCCESS
    if any(k in t for k in _DANGER):
        return DANGER
    if any(k in t for k in _SUCCESS):
        return SUCCESS
    if any(k in t for k in _PRIMARY):
        return PRIMARY
    # Unknown label (file names, user names, page counters...): stable colour from the text,
    # so the same button always keeps the same colour.
    return (PRIMARY, SUCCESS, DANGER)[zlib.crc32(t.encode("utf-8")) % 3]


def _resolve(text, style, kwargs):
    # "auto" and None both mean: choose automatically, so no button is left grey.
    # Only an explicit "none" / "off" keeps a button uncoloured.
    if style in ("auto", None, ""):
        style = auto_style(text, kwargs.get("callback_data"), kwargs.get("url"))
    if not COLORS_ON or style in ("none", "off"):
        return None
    return style


def InlineKeyboardButton(text, style="auto", **kwargs):  # noqa: N802  (drop-in for aiogram's class)
    style = _resolve(text, style, kwargs)
    return _InlineKeyboardButton(text=text, style=style, **kwargs) if style else _InlineKeyboardButton(text=text, **kwargs)


def KeyboardButton(text, style="auto", **kwargs):  # noqa: N802
    style = _resolve(text, style, kwargs)
    return _KeyboardButton(text=text, style=style, **kwargs) if style else _KeyboardButton(text=text, **kwargs)
