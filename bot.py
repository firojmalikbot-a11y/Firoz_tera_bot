
import os
import re
import asyncio
import logging
import secrets
from datetime import datetime, timezone
from urllib.parse import urlparse

from pymongo import MongoClient
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

TOKEN = os.getenv("BOT_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
DB_CHANNEL_ID = int(os.getenv("DB_CHANNEL_ID", "0"))
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

PORT = int(os.getenv("PORT", "10000"))
BASE_URL = os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")

if not all([
    TOKEN, MONGO_URI, DB_CHANNEL_ID,
    BASE_URL, WEBHOOK_PATH, WEBHOOK_SECRET
]):
    raise ValueError("Required Render environment variables missing!")

if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", WEBHOOK_PATH):
    raise ValueError("Invalid WEBHOOK_PATH")

if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", WEBHOOK_SECRET):
    raise ValueError("WEBHOOK_SECRET must be 32-256 safe characters")

# MongoDB
mongo = MongoClient(
    MONGO_URI,
    serverSelectionTimeoutMS=10000,
    connectTimeoutMS=10000,
)
mongo.admin.command("ping")

db = mongo["terabox_bot"]
users = db["users"]
activities = db["activities"]

users.create_index("telegram_id", unique=True)
activities.create_index([("telegram_id", 1), ("created_at", -1)])

DOMAINS = {
    "terabox.com",
    "www.terabox.com",
    "1024tera.com",
    "www.1024tera.com",
    "teraboxapp.com",
    "www.teraboxapp.com",
    "dubox.com",
    "www.dubox.com",
}


def valid_link(value):
    try:
        parsed = urlparse(value.strip())
        host = (parsed.hostname or "").lower()

        return (
            parsed.scheme in ("http", "https")
            and host in DOMAINS
            and not parsed.username
            and not parsed.password
        )
    except ValueError:
        return False


def clean_link(value):
    parsed = urlparse(value)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


async def db_call(function, *args, **kwargs):
    return await asyncio.to_thread(function, *args, **kwargs)


async def report(context, message):
    try:
        await context.bot.send_message(
            chat_id=DB_CHANNEL_ID,
            text=message,
        )
    except Exception:
        logging.exception("Database channel report failed")


async def record_activity(user_id, activity, extra=None):
    data = {
        "telegram_id": user_id,
        "activity": activity,
        "created_at": datetime.now(timezone.utc),
    }

    if extra:
        data.update(extra)

    await db_call(activities.insert_one, data)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return

    now = datetime.now(timezone.utc)

    profile = {
        "telegram_id": user.id,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "username": user.username,
        "last_seen": now,
    }

    result = await db_call(
        users.update_one,
        {"telegram_id": user.id},
        {
            "$set": profile,
            "$setOnInsert": {
                "joined_at": now,
                "link_requests": 0,
            },
        },
        upsert=True,
    )

    is_new = result.upserted_id is not None

    await record_activity(user.id, "start")

    if is_new:
        await report(
            context,
            "🆕 NEW USER\n\n"
            f"Name: {user.first_name}\n"
            f"Username: @{user.username or 'Not set'}\n"
            f"Telegram ID: {user.id}\n"
            f"Joined: {now.isoformat()}"
        )

    await update.message.reply_text(
        "🎬 Welcome to TeraBox Downloader!\n\n"
        "Send an authorized TeraBox video link.\n\n"
        "🔐 Your Telegram profile details and bot activity "
        "are stored for administration. Use /privacy for details."
    )


async def privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔐 PRIVACY POLICY\n\n"
        "We store your Telegram ID, public profile name, "
        "username, first-seen date and bot activity.\n\n"
        "Submitted link requests are recorded for administration. "
        "Channel reports omit URL query parameters.\n\n"
        "We do not collect phone numbers or location."
    )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message

    if not user or not message or not message.text:
        return

    link = message.text.strip()

    if not valid_link(link):
        await message.reply_text("❌ Please send a valid TeraBox URL.")
        return

    now = datetime.now(timezone.utc)
    safe_url = clean_link(link)

    await db_call(
        users.update_one,
        {"telegram_id": user.id},
        {
            "$set": {
                "first_name": user.first_name,
                "username": user.username,
                "last_seen": now,
            },
            "$setOnInsert": {
                "joined_at": now,
            },
            "$inc": {
                "link_requests": 1,
            },
        },
        upsert=True,
    )

    await record_activity(
        user.id,
        "video_request",
        {"link": safe_url, "status": "received"},
    )

    await report(
        context,
        "📥 NEW VIDEO REQUEST\n\n"
        f"Name: {user.first_name}\n"
        f"Username: @{user.username or 'Not set'}\n"
        f"Telegram ID: {user.id}\n"
        f"Link: {safe_url}\n"
        "Status: Received"
    )

    await message.reply_text(
        "✅ TeraBox link received!\n\n"
        "📥 Your request has been recorded.\n"
        "⚙️ Video downloading service is not connected yet."
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if not user or user.id not in ADMIN_IDS:
        await update.effective_message.reply_text("⛔ Admin only.")
        return

    total_users = await db_call(users.count_documents, {})
    total_requests = await db_call(
        activities.count_documents,
        {"activity": "video_request"},
    )

    await update.effective_message.reply_text(
        "📊 BOT STATISTICS\n\n"
        f"👥 Total Users: {total_users}\n"
        f"📥 Video Requests: {total_requests}"
    )


async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if not user or user.id not in ADMIN_IDS:
        await update.effective_message.reply_text("⛔ Admin only.")
        return

    total = await db_call(users.count_documents, {})

    recent = await db_call(
        lambda: list(
            users.find(
                {},
                {"_id": 0, "telegram_id": 1, "first_name": 1}
            ).sort("joined_at", -1).limit(10)
        )
    )

    lines = [f"👥 Total Users: {total}", "", "Recent users:"]

    for item in recent:
        lines.append(
            f"• {item.get('first_name', 'Unknown')} "
            f"({item['telegram_id']})"
        )

    await update.effective_message.reply_text("\n".join(lines))


async def error_handler(update, context):
    logging.error("Telegram handler error", exc_info=context.error)


def main():
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("privacy", privacy))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("users", users_command))

    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link)
    )

    app.add_error_handler(error_handler)

    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=f"{BASE_URL.rstrip('/')}/{WEBHOOK_PATH}",
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
                
