"""Explicit owner-only Telegram DM read of retained replies.

Original delivery remains unknown/stale. Reading is a separate disclosure,
not a retry or confirmation of the original message. Never invoke a model,
change grants, mutate delivery state or send unsolicited notifications.
"""
import logging
import re
import sqlite3

from telegram_inbox import MESSAGE_FIELDS, positive
from telegram_outbox import Outbox

LOG = logging.getLogger("agentrelay")


def is_saved_command(message, bot_username):
    raw = message.get("text")
    words = raw.strip().split(maxsplit=1) if type(raw) is str else []
    return bool(words and words[0].lower() in
                ("/saved", "/saved@" + bot_username.lower()))


def _permitted(host, message, store):
    if (getattr(host.config, "telegram_private_saved_replies_enabled", False) is not True
            or getattr(host.config, "telegram_durable_outbox_enabled", False) is not True
            or getattr(host.config, "telegram_independent_polling_enabled", False) is not True
            or vars(host).get("_gateway_cwa_blocked") is not True
            or host._shutdown.is_set()
            or type(store) is not Outbox
            or vars(host).get("telegram_outbox") is not store
            or vars(host).get("telegram_inbox") is not store.inbox
            or host.events is not store.inbox.journal
            or store.inbox.bot_id != host.bot_id
            or host.events.agent_id != "bot-" + str(host.bot_id)
            or store.inbox.chat_id != host.config.chat_id
            or type(message) is not dict or not set(message) <= MESSAGE_FIELDS):
        return False
    sender, chat = message.get("from"), message.get("chat")
    if type(sender) is not dict or type(chat) is not dict:
        return False
    owner = sender.get("id")
    return (positive(owner) and type(chat.get("id")) is int and chat["id"] == owner
            and chat.get("type") == "private" and sender.get("is_bot") is False
            and positive(message.get("message_id")) and positive(message.get("date"))
            and owner in host.config.allowed_user_ids
            and owner in host.config.mission_allowed_user_ids
            and owner in store.inbox.owners)


def handle_saved_reply(host, message):
    store = vars(host).get("telegram_outbox")
    if not _permitted(host, message, store):
        return
    owner = message["from"]["id"]
    generation = host.control.generation()
    words = message["text"].strip().split()
    try:
        if len(words) == 1:
            rows = store.saved_replies(owner=owner)
            if rows:
                lines = ["Сохранённые ответы с неподтверждённой или просроченной доставкой.",
                         "Последние 5 (или меньше). Чтение не повторяет исходную отправку."]
                for row in rows:
                    state = ("доставка не подтверждена" if row["state"] == "unknown"
                             else "доставка просрочена")
                    lines.append("/saved " + str(row["update_id"]) + " — " + state)
                reply = "\n".join(lines)
            else:
                reply = "Нет доступных сохранённых ответов с неподтверждённой или просроченной доставкой."
        elif len(words) == 2 and re.fullmatch(r"[1-9][0-9]{0,18}", words[1]) and positive(int(words[1])):
            row = store.saved_reply(int(words[1]), owner=owner)
            reply = row["text"] if row else "Сохранённый ответ недоступен."
        else:
            reply = "Используйте /saved или /saved ID."
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, OverflowError, RecursionError):
        reply = "Сохранённый ответ недоступен. Повторите /saved позже."
    if generation != host.control.generation() or not _permitted(host, message, store):
        return
    try:
        host.api.call("sendMessage", {"chat_id": owner, "text": reply,
            "protect_content": True, "link_preview_options": {"is_disabled": True}},
            timeout=15)
    except Exception as exc:
        # No exception text, message contents or token. Only a fresh owner
        # command can request a new private read.
        LOG.warning("Saved reply private delivery uncertain (%s); no replay",
                    type(exc).__name__)
