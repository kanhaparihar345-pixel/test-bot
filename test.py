"""Standalone private test bot.

This intentionally has no channel membership gates, force-join flow, web
verification, MongoDB/Firebase/Mango TV integration, or alert-channel sends.
All captured test data is stored in a local SQLite file on the VPS.
"""

from __future__ import annotations

import html
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from telegram import Update
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
LOGGER = logging.getLogger("test-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
DATA_DIR = Path(os.getenv("TEST_BOT_DATA_DIR", ".")).expanduser()
DB_PATH = Path(os.getenv("TEST_BOT_DB", str(DATA_DIR / "test_bot.sqlite3"))).expanduser()

# Supports common Indian numbers written with spaces or hyphens.
PHONE_RE = re.compile(r"(?<!\d)(?:\d[\s-]?){10}(?!\d)")
OTP_LABEL_RE = re.compile(
    r"(?:otp|o\.t\.p\.|one[- ]time password|verification code|security code|login code)"
    r"[^\d]{0,30}(\d{4,8})",
    re.IGNORECASE,
)
DIGIT_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")


def db_connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            user_id INTEGER,
            chat_id INTEGER,
            chat_type TEXT,
            sender TEXT,
            body TEXT NOT NULL,
            phones TEXT NOT NULL,
            otps TEXT NOT NULL
        )
        """
    )
    connection.commit()
    return connection


def unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def extract_phones(text: str) -> list[str]:
    return unique(re.sub(r"\D", "", match.group()) for match in PHONE_RE.finditer(text))


def extract_otps(text: str, phones: list[str]) -> list[str]:
    phone_digits = set(phones)
    labelled = [match.group(1) for match in OTP_LABEL_RE.finditer(text)]
    candidates = labelled or [match.group(1) for match in DIGIT_RE.finditer(text)]
    return unique(value for value in candidates if value not in phone_digits)


def sender_label(update: Update) -> str:
    user = update.effective_user
    if not user:
        return "unknown"
    if user.username:
        return f"@{user.username}"
    return " ".join(part for part in (user.first_name, user.last_name) if part) or str(user.id)


def is_private(update: Update) -> bool:
    chat = update.effective_chat
    return bool(chat and chat.type == ChatType.PRIVATE)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    await update.effective_message.reply_text(
        "✅ Test bot ready.\n\n"
        "Private test message bhejo; bot phone number/OTP detect karke local VPS SQLite mein save karega.\n"
        "Commands: /ping, /stats, /last"
    )


async def ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text("pong")


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    with db_connect() as connection:
        total = connection.execute("SELECT COUNT(*) AS count FROM messages").fetchone()["count"]
        phones = connection.execute(
            "SELECT COUNT(*) AS count FROM messages WHERE phones <> ''"
        ).fetchone()["count"]
        otps = connection.execute(
            "SELECT COUNT(*) AS count FROM messages WHERE otps <> ''"
        ).fetchone()["count"]
    await update.effective_message.reply_text(
        f"Local test data\nMessages: {total}\nMessages with phone: {phones}\nMessages with OTP: {otps}\nDB: {DB_PATH}"
    )


async def last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    with db_connect() as connection:
        rows = connection.execute(
            "SELECT created_at, sender, phones, otps, body FROM messages "
            "ORDER BY id DESC LIMIT 5"
        ).fetchall()
    if not rows:
        await update.effective_message.reply_text("No local test messages yet.")
        return
    lines = ["Last local test messages:"]
    for row in rows:
        body = row["body"].replace("\n", " ")[:120]
        lines.append(
            f"\n{row['created_at']} | {row['sender']}\n"
            f"phone={row['phones'] or '-'} otp={row['otps'] or '-'}\n{body}"
        )
    await update.effective_message.reply_text("\n".join(lines))


async def clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not OWNER_ID or update.effective_user.id != OWNER_ID:
        return
    with db_connect() as connection:
        connection.execute("DELETE FROM messages")
        connection.commit()
    await update.effective_message.reply_text("✅ Local test database cleared.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.text:
        return
    body = message.text.strip()
    phones = extract_phones(body)
    otps = extract_otps(body, phones)
    chat = update.effective_chat
    with db_connect() as connection:
        connection.execute(
            "INSERT INTO messages "
            "(created_at, user_id, chat_id, chat_type, sender, body, phones, otps) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                update.effective_user.id if update.effective_user else None,
                chat.id if chat else None,
                chat.type if chat else "unknown",
                sender_label(update),
                body,
                ",".join(phones),
                ",".join(otps),
            ),
        )
        connection.commit()

    lines = ["✅ Saved locally on VPS."]
    lines.append(f"Phone: {', '.join(phones) if phones else 'not found'}")
    lines.append(f"OTP: {', '.join(otps) if otps else 'not found'}")
    await message.reply_text("\n".join(lines))


def build_app() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ping", ping))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("last", last))
    app.add_handler(CommandHandler("clear", clear))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    return app


def main() -> None:
    db_connect().close()
    LOGGER.info("Starting standalone test bot; local DB: %s", DB_PATH)
    build_app().run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
