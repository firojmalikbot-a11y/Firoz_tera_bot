import os
import re
import logging
import asyncio
from datetime import datetime, timezone
from urllib.parse import urlparse

from pymongo import MongoClient, ASCENDING
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ==============================
# LOGGING
# ==============================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ==============================
# ENVIRONMENT VARIABLES
# ==============================

TOKEN = os.getenv("BOT_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")

try:
    DB_CHANNEL_ID = int(os.getenv("DB_CHANNEL_ID", "0"))
    PORT = int(os.getenv("PORT", "10000"))
except ValueError:
    raise ValueError("DB_CHANNEL_ID or PORT must be numeric!")

ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

BASE_URL = os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")

# ==============================
# ENVIRONMENT VALIDATION
# ==============================

missing = []

if not TOKEN:
    missing.append("BOT_TOKEN")
if not MONGO_URI:
    missing.append("MONGO_URI")
if not DB_CHANNEL_ID:
    missing.append("DB_CHANNEL_ID")
if not ADMIN_IDS:
    missing.append("ADMIN_IDS")
if not BASE_URL:
    missing.append("RENDER_EXTERNAL_URL")
if not WEBHOOK_PATH:
    missing.append("WEBHOOK_PATH")
if not WEBHOOK_SECRET:
    missing.append("WEBHOOK_SECRET")

if missing:
    raise ValueError("Missing variables: " + ", ".join(missing))

if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", WEBHOOK_PATH):
    raise ValueError("Invalid WEBHOOK_PATH!")

if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", WEBHOOK_SECRET):
    raise ValueError("WEBHOOK_SECRET must be 32-256 valid characters!")

# ==============================
# MONGODB CONNECTION
# ==============================

client = MongoClient(
    MONGO_URI,
    serverSelectionTimeoutMS=10000,
)

client.admin.command("ping")

db = client["terabox_bot"]

users_col = db["users"]
activities_col = db["activities"]

users_col.create_index(
    [("telegram_id", ASCENDING)],
    unique=True,
)

activities_col.create_index(
    [("created_at", ASCENDING)]
)

logger.info("MongoDB connected successfully!")

# ==============================
# HELPER FUNCTIONS
# ==============================

def current_time():
    return datetime.now(timezone.utc)


def get_user_data(user):
    return {
        "telegram_id": user.id,
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "username": user.username or "",
        "last_seen": current_time(),
    }


def valid_link(text):
    match = re.search(r"https?://[^\s]+", text)

    if not match:
        return None

    url = match.group(0).rstrip(".,!?)]}")

    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()

        allowed_domains = {
            "terabox.com",
            "1024tera.com",
            "1024terabox.com",
            "teraboxapp.com",
            "dubox.com",
            "www.1024terabox.com",
        }

        if parsed.scheme not in ("http", "https"):
            return None

        if host not in allowed_domains:
            return None

        return url

    except Exception:
        return None


def clean_link(url):
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


async def db_call(function, *args, **kwargs):
    return await asyncio.to_thread(
        lambda: function(*args, **kwargs)
    )


# ==============================
# DATABASE REPORT
# ==============================

async def report(context, message):
    try:
        await context.bot.send_message(
            chat_id=DB_CHANNEL_ID,
            text=message,
        )
    except Exception:
        logger.exception("Database channel report failed!")


# ==============================
# START COMMAND
# ==============================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user = update.effective_user
    now = current_time()

    result = await db_call(
        users_col.update_one,
        {"telegram_id": user.id},
        {
            "$set": get_user_data(user),
            "$setOnInsert": {
                "joined_at": now,
                "link_requests": 0,
            },
        },
        upsert=True,
    )

    if result.upserted_id:
        await report(
            context,
            "🆕 NEW USER\n\n"
            f"ID: {user.id}\n"
            f"Name: {user.full_name}\n"
            f"Username: @{user.username or 'None'}\n"
            f"Date: {now.strftime('%d-%m-%Y %H:%M UTC')}"
        )

    await db_call(
        activities_col.insert_one,
        {
            "telegram_id": user.id,
            "action": "start",
            "created_at": now,
        },
    )

    await update.message.reply_text(
        "🎬 Welcome to TeraBox Bot!\n\n"
        "Send a valid TeraBox link to submit a request.\n\n"
        "Use /privacy to read our privacy information."
    )


# ==============================
# PRIVACY COMMAND
# ==============================

async def privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.message.reply_text(
        "🔐 PRIVACY INFORMATION\n\n"
        "This bot stores:\n"
        "• Telegram user ID\n"
        "• First and last name\n"
        "• Username\n"
        "• Join and last seen time\n"
        "• Link request activity\n\n"
        "Submitted links are recorded without their query "
        "parameters in the activity database and channel reports.\n\n"
        "We do not request your phone number or location.\n\n"
        "Use this bot only for content you are authorized to access."
    )


# ==============================
# HANDLE TERABOX LINKS
# ==============================

async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user = update.effective_user
    text = update.message.text or ""

    url = valid_link(text)

    if not url:
        await update.message.reply_text(
            "❌ Please send a valid TeraBox link."
        )
        return

    now = current_time()
    safe_url = clean_link(url)

    await db_call(
        users_col.update_one,
        {"telegram_id": user.id},
        {
            "$set": get_user_data(user),
            "$setOnInsert": {
                "joined_at": now,
                "link_requests": 0,
            },
            "$inc": {
                "link_requests": 1,
            },
        },
        upsert=True,
    )

    await db_call(
        activities_col.insert_one,
        {
            "telegram_id": user.id,
            "action": "link_request",
            "url": safe_url,
            "status": "received",
            "created_at": now,
        },
    )

    await report(
        context,
        "🔗 NEW LINK REQUEST\n\n"
        f"User ID: {user.id}\n"
        f"Name: {user.full_name}\n"
        f"Username: @{user.username or 'None'}\n"
        f"Link: {safe_url}\n"
        f"Date: {now.strftime('%d-%m-%Y %H:%M UTC')}"
    )

    await update.message.reply_text(
        "✅ Your link request has been received!\n\n"
        "⚠️ The video extraction/download service is not connected yet."
    )


# ==============================
# ADMIN CHECK
# ==============================

def is_admin(user_id):
    return user_id in ADMIN_IDS


# ==============================
# STATS COMMAND
# ==============================

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only command.")
        return

    total_users = await db_call(users_col.count_documents, {})
    total_requests = await db_call(
        activities_col.count_documents,
        {"action": "link_request"},
    )

    await update.message.reply_text(
        "📊 BOT STATISTICS\n\n"
        f"👥 Total Users: {total_users}\n"
        f"🔗 Total Link Requests: {total_requests}"
    )


# ==============================
# USERS COMMAND
# ==============================

async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only command.")
        return

    total = await db_call(users_col.count_documents, {})

    latest_users = await db_call(
        lambda: list(
            users_col.find().sort("joined_at", -1).limit(10)
        )
    )

    message = f"👥 TOTAL USERS: {total}\n\n"

    for user in latest_users:
        message += (
            f"ID: {user.get('telegram_id')}\n"
            f"Name: {user.get('first_name', '')}\n"
            f"Username: @{user.get('username') or 'None'}\n\n"
        )

    await update.message.reply_text(message)


# ==============================
# ERROR HANDLER
# ==============================

async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE,
):
    logger.error(
        "An error occurred:",
        exc_info=context.error,
    )


# ==============================
# MAIN FUNCTION
# ==============================

def main():

    app = (
        Application.builder()
        .token(TOKEN)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("privacy", privacy))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("users", users_command))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_link,
        )
    )

    app.add_error_handler(error_handler)

    webhook_url = (
        f"{BASE_URL.rstrip('/')}/{WEBHOOK_PATH}"
    )

    logger.info("Starting Telegram webhook...")

    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
  
