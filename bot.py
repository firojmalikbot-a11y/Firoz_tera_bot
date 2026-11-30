import os
import logging
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 Welcome to TeraBox Video Downloader!\n\n"
        "Apna authorized TeraBox video link bhejo."
    )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    link = update.message.text.strip()

    if "terabox" not in link.lower():
        await update.message.reply_text("❌ Valid TeraBox link bhejo.")
        return

    await update.message.reply_text(
        "✅ TeraBox link received!\n\n"
        "Downloader service abhi configure nahi hui hai."
    )


def main():
    if not TOKEN:
        raise ValueError("BOT_TOKEN environment variable missing!")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link)
    )

    app.run_polling()


if __name__ == "__main__":
    main()
