"""Reply mode: every bot answer to a USER message is sent as a Telegram reply
(the quoted "Reply to Message" bubble), for text, files, photos and so on.

How it works (one place, no handler needs to change):
    aiogram's Message.answer / answer_document / answer_photo ... are wrapped so that,
    when the message was written by a real user, the answer is sent with reply_parameters
    pointing at that user message.

Rules:
    * Messages written by the bot itself (button presses: callback.message) are NOT quoted,
      so button menus still look clean.
    * If the user already deleted their message, the answer is still delivered
      (allow_sending_without_reply=True).
    * Set REPLY_MODE=off in .env to switch this off.
"""
import os

from aiogram.types import Message, ReplyParameters

REPLY_MODE_ON = os.getenv("REPLY_MODE", "on").strip().lower() not in ("off", "0", "false", "no")

_METHODS = ("answer", "answer_photo", "answer_document", "answer_video", "answer_audio",
            "answer_animation", "answer_voice", "answer_video_note", "answer_sticker",
            "answer_media_group", "answer_location", "answer_contact", "answer_poll")
_installed = False


def reply_params(message_id):
    return ReplyParameters(message_id=message_id, allow_sending_without_reply=True)


def _wrap(orig):
    async def wrapper(self, *args, **kwargs):
        user = getattr(self, "from_user", None)
        if (user is not None and not user.is_bot
                and kwargs.get("reply_parameters") is None
                and kwargs.get("reply_to_message_id") is None):
            kwargs["reply_parameters"] = reply_params(self.message_id)
        return await orig(self, *args, **kwargs)

    wrapper.__name__ = getattr(orig, "__name__", "answer")
    wrapper._reply_mode = True
    return wrapper


def install():
    global _installed
    if _installed or not REPLY_MODE_ON:
        return
    for name in _METHODS:
        orig = getattr(Message, name, None)
        if orig is None or getattr(orig, "_reply_mode", False):
            continue
        setattr(Message, name, _wrap(orig))
    _installed = True


install()
