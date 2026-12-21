"""Shodan in Telegram: collects messages into batches, runs the agent, shows buttons."""
import asyncio
import json
import logging
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaDocument, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import agent
import documents
import llm
from config import (AGENT_RUNTIME, ALLOWED_USER_IDS, ASSISTANT_NAME, DATA_DIR, OWNER_NAME,
                    PERSONAL_CHAT_ID, TELEGRAM_TOKEN)
from google_api import TZ, Calendar, Contacts, Drive, Gmail, extract_text
from transcription import transcribe_audio

logging.basicConfig(format="%(asctime)s | %(name)s | %(levelname)s | %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)
logging.getLogger("weasyprint").setLevel(logging.WARNING)
logging.getLogger("fontTools").setLevel(logging.WARNING)
logger = logging.getLogger("assistant")

VERSION = "1.0"
TG_LIMIT = 4096

services = None  # (Calendar, Gmail, Contacts), set in main()
drive: Drive = None


# ---------------------------------------------------------------------------
# Day history: everything said today; resets at 04:00, survives restarts
# ---------------------------------------------------------------------------

HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
DAY_RESET_HOUR = 4
MSG_MAX = 6000      # one message in history
DAY_MAX = 80000     # the whole day; the oldest messages drop out above this


def _day() -> str:
    return (datetime.now(TZ) - timedelta(hours=DAY_RESET_HOUR)).date().isoformat()


def _load_history() -> dict:
    try:
        with open(HISTORY_FILE) as f:
            data = json.load(f)
        return data if data.get("day") == _day() else {"day": _day(), "messages": []}
    except Exception:
        return {"day": _day(), "messages": []}


_history = _load_history()


def history() -> list:
    global _history
    if _history.get("day") != _day():
        _history = {"day": _day(), "messages": []}
    return _history["messages"]


def remember(who: str, text: str) -> None:
    msgs = history()
    text = text if len(text) <= MSG_MAX else text[:MSG_MAX] + "…[обрезано]"
    msgs.append({"who": who, "time": datetime.now(TZ).strftime("%H:%M"), "text": text})
    while len(msgs) > 2 and sum(len(m["text"]) for m in msgs) > DAY_MAX:
        msgs.pop(0)
    tmp = HISTORY_FILE + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(_history, f, ensure_ascii=False)
        os.replace(tmp, HISTORY_FILE)
    except Exception:
        logger.exception("Could not save history")


def forget_day() -> None:
    history().clear()
    remember("система", f"{OWNER_NAME} начал разговор с чистого листа.")


def build_prompt(new_text: str) -> str:
    lines = [f"[{m['time']}] {m['who']}: {m['text']}" for m in history()]
    past = "\n\n".join(lines) if lines else "(сегодня ещё не общались)"
    return f"Переписка за сегодня:\n\n{past}\n\n---\nНовое сообщение владельца ({OWNER_NAME}):\n{new_text}"


# ---------------------------------------------------------------------------
# Batching: messages that arrive in a row (forwards, comment, album) = one request
# ---------------------------------------------------------------------------

BATCH_WAIT = 8.0  # pause before answering: people often send 2-3 messages in a row
_batch: dict = {"items": [], "timer": None, "chat_id": None}
_lock = asyncio.Lock()


def _allowed(update: Update) -> bool:
    user = update.effective_user
    if not user or user.id not in ALLOWED_USER_IDS:  # empty list = nobody gets in
        logger.warning("Unauthorized user_id=%s", user.id if user else "?")
        return False
    return True


def _origin(msg) -> str:
    o = getattr(msg, "forward_origin", None)
    if not o:
        return ""
    for attr in ("sender_user", "chat", "sender_chat"):
        x = getattr(o, attr, None)
        if x:
            return getattr(x, "full_name", None) or getattr(x, "title", None) or "?"
    return getattr(o, "sender_user_name", None) or "?"


def enqueue(context: ContextTypes.DEFAULT_TYPE, chat_id: int, item: str) -> None:
    _batch["items"].append(item)
    _batch["chat_id"] = chat_id
    if _batch["timer"]:
        _batch["timer"].cancel()
    _batch["timer"] = context.application.create_task(_flush(context))


async def _flush(context: ContextTypes.DEFAULT_TYPE) -> None:
    await asyncio.sleep(BATCH_WAIT)
    items, chat_id = _batch["items"], _batch["chat_id"]
    _batch.update(items=[], timer=None)
    async with _lock:
        await handle_request(context, chat_id, "\n\n".join(items))


async def _keep_typing(context, chat_id: int) -> None:
    while True:
        try:
            await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            pass
        await asyncio.sleep(4)


def _plain(html_text: str) -> str:
    """Fallback when Telegram rejects the HTML: keep link targets, drop tags."""
    text = re.sub(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", html_text, flags=re.S)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


async def send_html(context, chat_id: int, text: str, **kwargs) -> None:
    """Agent text is Telegram HTML; if Telegram cannot parse it, send it as plain text."""
    try:
        await send_long(context, chat_id, text, parse_mode=ParseMode.HTML, **kwargs)
    except BadRequest as e:
        logger.warning("HTML rejected (%s), sending plain", e)
        await send_long(context, chat_id, _plain(text), **kwargs)


async def send_long(context, chat_id: int, text: str, **kwargs) -> None:
    while text:
        cut = len(text) if len(text) <= TG_LIMIT else (text.rfind("\n", 0, TG_LIMIT) if text.rfind("\n", 0, TG_LIMIT) > 0 else TG_LIMIT)
        await context.bot.send_message(chat_id, text[:cut], disable_web_page_preview=True, **kwargs)
        text = text[cut:].lstrip("\n")


async def handle_request(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str) -> None:
    user_texts = text + "\n" + "\n".join(m["text"] for m in history() if m["who"] == OWNER_NAME)
    turn = agent.Turn(services, user_texts, drive, request_text=text)
    typing = asyncio.create_task(_keep_typing(context, chat_id))
    try:
        reply = await agent.run(build_prompt(text), turn)
    except Exception as e:
        logger.exception("Agent failed")
        error_text = str(e)
        if "out of credits" in error_text or "usageLimitExceeded" in error_text or "usage limit" in error_text.lower():
            reply = "Не смог выполнить запрос: подписка сообщила о лимите. Сообщение сохранено в истории, повторять действия сам не буду, чтобы не создать дубликаты."
        else:
            reply = f"❌ Не получилось: {e}"
    finally:
        typing.cancel()

    reply = (reply or "Готово.").replace("**", "")
    if not turn.documents:  # a contract speaks for itself: only the documents for the client
        await send_html(context, chat_id, reply)
    for card in turn.personal:
        await send_html(context, PERSONAL_CHAT_ID or chat_id, card)
    for action in turn.pending:
        await _ask_button(context, chat_id, action)
    for entry in turn.documents:
        await send_documents(context, chat_id, entry)
    logger.info("Reply sent (%d chars, actions: %s)", len(reply), "; ".join(turn.log) or "-")

    remember(OWNER_NAME, text)
    done = f"\n[сделано: {'; '.join(turn.log)}]" if turn.log else ""
    remember(ASSISTANT_NAME, reply + done)


async def send_documents(context, chat_id: int, entry: dict) -> None:
    """Contract and invoice (or an act) as one album; the caption is for the client, the owner forwards it."""
    media = []
    for i, path in enumerate(entry["files"]):
        last = i == len(entry["files"]) - 1
        with open(path, "rb") as f:
            media.append(InputMediaDocument(
                f.read(), filename=os.path.basename(path),
                caption=documents.caption(entry) if last else None,
                parse_mode=ParseMode.HTML if last else None))
    try:
        await context.bot.send_media_group(chat_id, media)
    except Exception as e:
        logger.exception("Sending documents failed")
        await context.bot.send_message(chat_id, f"❌ Документы № {entry['number']} не отправились: {e}")
    if entry.get("drive_error"):
        await context.bot.send_message(chat_id, f"⚠️ В Google Drive не легли: {entry['drive_error']}")


# ---------------------------------------------------------------------------
# Buttons: e-mail and risky deletes wait for the owner
# ---------------------------------------------------------------------------

_pending: dict = {}


async def _ask_button(context, chat_id: int, action: dict) -> None:
    key = uuid.uuid4().hex[:10]
    _pending[key] = action
    if action["kind"] == "send_email":
        to = action["to"] or "отправителю письма (ответ в ту же ветку)"
        subject = action["subject"] or "(тема из исходного письма)"
        text = f"✉️ Черновик\nКому: {to}\nТема: {subject}\n\n{action['body']}"
        yes = "✅ Отправить"
    else:
        text = f"🗑 {action['label']}"
        yes = "✅ Удалить"
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(yes, callback_data=f"act:{key}:yes"),
        InlineKeyboardButton("✖️ Отмена", callback_data=f"act:{key}:no"),
    ]])
    await send_long(context, chat_id, text, reply_markup=keyboard)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not _allowed(update):
        return
    _, key, answer = q.data.split(":")
    action = _pending.pop(key, None)
    await q.answer()
    if not action:
        await q.edit_message_reply_markup(None)
        await q.message.reply_text("Кнопка устарела. Попроси ещё раз.")
        return
    if answer != "yes":
        await q.edit_message_reply_markup(None)
        await q.message.reply_text("Отменил.")
        remember(ASSISTANT_NAME, "Владелец отменил действие: " + (action.get("label") or f"письмо {action.get('to')}"))
        return
    try:
        if action["kind"] == "send_email":
            to = await asyncio.to_thread(services[1].send, action["to"], action["subject"],
                                         action["body"], action["reply_to"])
            done = f"✅ Письмо отправлено: {to}"
        else:
            event = await agent.delete_event(services[0], action["event_id"])
            done = f"🗑 Удалено: «{event['title']}» {event['start']}"
    except Exception as e:
        logger.exception("Button action failed")
        done = f"❌ Не получилось: {e}"
    await q.edit_message_reply_markup(None)
    await q.message.reply_text(done)
    remember(ASSISTANT_NAME, done)


# ---------------------------------------------------------------------------
# Incoming messages
# ---------------------------------------------------------------------------


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    msg = update.message
    origin = _origin(msg)
    item = f"[Переслано от {origin}]\n{msg.text}" if origin else msg.text
    enqueue(context, msg.chat_id, item)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    msg = update.message
    media = msg.voice or msg.audio
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "voice.ogg")
        await (await context.bot.get_file(media.file_id)).download_to_drive(path)
        try:
            text = await transcribe_audio(path)
        except Exception as e:
            logger.exception("Transcription failed")
            await msg.reply_text(f"❌ Не смог расшифровать голосовое: {e}")
            return
    origin = _origin(msg)
    enqueue(context, msg.chat_id, f"[Голосовое{' переслано от ' + origin if origin else ''}]\n{text}")


async def on_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    msg = update.message
    if msg.photo:
        file_id, name, kind = msg.photo[-1].file_id, f"photo_{datetime.now(TZ):%Y%m%d_%H%M%S}.jpg", "Фото"
        mime = "image/jpeg"
    else:
        doc = msg.document
        file_id, name, kind, mime = doc.file_id, doc.file_name or "file", "Файл", doc.mime_type or ""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, name)
        await (await context.bot.get_file(file_id)).download_to_drive(path)
        with open(path, "rb") as f:
            text = await asyncio.to_thread(extract_text, f.read(), name, mime, 6000)
        if not text:
            try:
                text = await asyncio.to_thread(drive.office_text, path, name, 6000)
            except Exception as e:
                logger.warning("Drive conversion failed for %s: %s", name, e)
        try:
            link = await asyncio.to_thread(drive.upload, path, name)
        except Exception as e:
            logger.exception("Drive upload failed")
            link = f"(не загрузился в Drive: {e})"
    origin = _origin(msg)
    head = f"[{kind} «{name}»{' переслано от ' + origin if origin else ''}, ссылка в Drive: {link}]"
    parts = [head]
    if msg.caption:
        parts.append(msg.caption)
    parts.append(f"Текст из файла:\n{text}" if text else "(текст из файла не извлёкся)")
    enqueue(context, msg.chat_id, "\n".join(parts))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    await update.message.reply_text(
        f"Я {ASSISTANT_NAME}, твой ассистент. Пиши или говори как человеку: звонки, встречи, почта, "
        + ("договоры и счета, " if documents.enabled() else "")
        + "пересылай сообщения и файлы, задавай любые вопросы.\n\n"
        "/new начать день с чистого листа\n/version версия и мозг"
    )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    forget_day()
    await update.message.reply_text("🧹 Начинаем с чистого листа.")


async def cmd_version(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return
    await update.message.reply_text(f"🔖 {VERSION} · {AGENT_RUNTIME} {llm.MODEL or '(модель по умолчанию)'}")


def main() -> None:
    global services, drive
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN не задан в .env")
    services = (Calendar(), Gmail(), Contacts())
    drive = Drive()
    logger.info("Google services ready, brain=%s model=%s", AGENT_RUNTIME, llm.MODEL or "default")
    if not ALLOWED_USER_IDS:
        logger.error("ALLOWED_USER_IDS is empty: the bot answers nobody")
    if documents.enabled() and documents.seller_problem():
        logger.warning("Contracts: %s", documents.seller_problem())

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    async def on_error(update, context) -> None:
        logger.error("Unhandled: %s", context.error, exc_info=context.error)

    app.add_error_handler(on_error)
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler(["new", "clear"], cmd_new))
    app.add_handler(CommandHandler("version", cmd_version))
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^act:"))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, on_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    logger.info("%s %s running", ASSISTANT_NAME, VERSION)
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
