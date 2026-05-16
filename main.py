import time
import logging
import re
from typing import List

import requests
from pytimeparse.timeparse import timeparse
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

# Enable logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

# Configuration
BOT_TOKEN = "8938550679:AAHrgV48rs1MzWWztjhRBV3n0lTQoSkmk3s"
CHAT_ID = "1153232341"

# Target category endpoints
URL_MACBOOKS = (
    "https://ksp.co.il/m_action/api/category/245..271..442..1215..1798..4517..41070"
)
URL_GPUS = "https://ksp.co.il/m_action/api/category/35..1215"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "he-IL,he;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://ksp.co.il/web/",
    "Origin": "https://ksp.co.il",
}

# --- COOLDOWN TRACKER ---
SEEN_ITEMS_CACHE = {}
COOLDOWN_PERIOD_SECS = 24 * 60 * 60  # Default: 24 hours


def is_item_on_cooldown(uin: str) -> bool:
    """Checks if the item was seen in the configured cache window."""
    now = time.time()
    expired_keys = [
        k
        for k, timestamp in SEEN_ITEMS_CACHE.items()
        if now - timestamp >= COOLDOWN_PERIOD_SECS
    ]
    for k in expired_keys:
        del SEEN_ITEMS_CACHE[k]
    return uin in SEEN_ITEMS_CACHE


def mark_item_seen(uin: str) -> None:
    """Records the exact time an item was notified."""
    if uin:
        SEEN_ITEMS_CACHE[uin] = time.time()


def format_seconds(seconds: int) -> str:
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60

    result = []
    if hours:
        result.append(f"{hours}h")
    if minutes:
        result.append(f"{minutes}m")
    if secs or not result:
        result.append(f"{secs}s")
    return "".join(result)


def format_price(amount: float) -> str:
    if not amount:
        return "N/A"
    return f"₪{int(amount):,}"


async def send_formatted_item(
    context: ContextTypes.DEFAULT_TYPE, item: dict, chat_id: str, category_type: str
) -> None:
    """Formats and sends a single item with image first depending on category type."""
    uin = item.get("uin", "")
    img_url = item.get("img", "")
    brand = item.get("brandName", "Generic").upper()
    tags = item.get("tags", {})

    # 1. Category Specific Header Generation
    if category_type == "gpu":
        # Extract model or use structural fallback name strings
        model_name = tags.get("דגם מאיץ גרפי", item.get("name", ""))
        vram = tags.get("נפח זכרון מאיץ גרפי", "VRAM")

        # Clean up brand naming issues if duplicate
        if brand in model_name.upper():
            title = f"📟 *{model_name} {vram}*"
        else:
            title = f"📟 *{brand} {model_name} {vram}*"
    else:
        # Default Macbook Logic
        name_raw = item.get("name", "")
        model_type = (
            "Pro" if "Pro" in name_raw else "Air" if "Air" in name_raw else "MacBook"
        )
        cpu = tags.get("מעבד", "CPU")
        ram = tags.get("גודל זכרון", "RAM")
        storage = tags.get("נפח אחסון", "Storage")
        screen = tags.get("גודל מסך", "Screen")
        title = f"💻 *{model_type} {cpu} {ram} {storage} {screen}*"

    # 2. Build bulleted specs (Max 6 lines, 1 sentence each)
    specs = []
    price = item.get("price")
    min_price = item.get("min_price")

    specs.append(f"• The standard price is {format_price(price)}.")

    if min_price and min_price < price:
        specs.append(
            f"• A special club price is available for {format_price(min_price)}."
        )

    warranty = tags.get("משך אחריות")
    if warranty:
        specs.append(f"• This device comes with a {warranty} warranty.")

    labels = [label.get("msg") for label in item.get("labels", []) if label.get("msg")]
    if labels:
        specs.append(f"• Additional perks include: {', '.join(labels)[:80]}.")

    specs.append(f"• Product brand identifier listed under {brand}.")

    url = f"https://ksp.co.il/web/item/{uin}" if uin else "https://ksp.co.il"
    specs.append(f"• [Click here to view the product on KSP]({url}).")

    specs_text = "\n".join(specs[:6])
    caption = f"{title}\n\n{specs_text}"

    try:
        if img_url:
            await context.bot.send_photo(
                chat_id=chat_id, photo=img_url, caption=caption, parse_mode="Markdown"
            )
        else:
            await context.bot.send_message(
                chat_id=chat_id, text=caption, parse_mode="Markdown"
            )
    except Exception as e:
        logging.error(f"Error sending message for {uin}: {e}")
        if img_url:
            await context.bot.send_photo(
                chat_id=chat_id, photo=img_url, caption=caption, parse_mode=None
            )


def fetch_ksp_items(url: str) -> List[dict]:
    try:
        response = requests.get(url, headers=HEADERS)
        response.raise_for_status()
        data = response.json()
        result_node = data.get("result", {})
        return result_node.get("items", [])
    except Exception as e:
        print(f"Error fetching KSP data from {url}: {e}")
        return []


# --- HTTP ENDPOINT CACHE ---
_ksp_cache = {}
HTTP_CACHE_DURATION_SECS = 60


def get_cached_ksp_items(url: str) -> List[dict]:
    now = time.time()
    if url in _ksp_cache:
        cache_data = _ksp_cache[url]
        if (
            now - cache_data["timestamp"] < HTTP_CACHE_DURATION_SECS
            and cache_data["items"]
        ):
            return cache_data["items"]

    items = fetch_ksp_items(url)
    if items:
        # Fixed: changed '=' to ':' for valid dictionary assignment
        _ksp_cache[url] = {"timestamp": now, "items": items}
    return items


# --- BACKGROUND MONITOR JOB ---
async def monitor_ksp_prices(context: ContextTypes.DEFAULT_TYPE) -> None:
    logging.info("Running periodic 5-minute background check for Macbooks & GPUs...")

    # Process both target APIs inside the monitoring loop
    targets = [
        {"url": URL_MACBOOKS, "type": "macbook"},
        {"url": URL_GPUS, "type": "gpu"},
    ]

    for target in targets:
        items = fetch_ksp_items(target["url"])
        filtered_items = [
            item
            for item in items
            if item.get("price") and float(item.get("price")) < 6000.0
        ]

        for item in filtered_items:
            uin = item.get("uin")
            if not uin or is_item_on_cooldown(uin):
                continue

            await send_formatted_item(context, item, CHAT_ID, target["type"])
            mark_item_seen(uin)


# --- TELEGRAM USER COMMANDS ---


async def cache_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global COOLDOWN_PERIOD_SECS
    if not context.args:
        current_readable = format_seconds(COOLDOWN_PERIOD_SECS)
        await update.message.reply_text(
            f"Current cache window: *{current_readable}*", parse_mode="Markdown"
        )
        return

    input_str = context.args[0].strip()
    total_seconds = timeparse(input_str)

    if total_seconds is None or total_seconds <= 0:
        await update.message.reply_text(
            "❌ Invalid format. Could not parse time window string."
        )
        return

    COOLDOWN_PERIOD_SECS = int(total_seconds)
    readable_time = format_seconds(COOLDOWN_PERIOD_SECS)
    await update.message.reply_text(
        f"✅ Notification cooldown window has been updated to: *{readable_time}*"
    )


async def macbooks_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    keyboard = [[InlineKeyboardButton("Mac Books", callback_data="menu_macbooks")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "לחץ על הכפתור לפתיחת תפריט הסינון של MacBook:", reply_markup=reply_markup
    )


async def gpus_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Triggered by /gpus."""
    keyboard = [[InlineKeyboardButton("Graphic Cards", callback_data="menu_gpus")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "לחץ על הכפתור לפתיחת תפריט הסינון של כרטיסי מסך:", reply_markup=reply_markup
    )


async def handle_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    # Menu Triggers
    if query.data == "menu_macbooks" or query.data == "menu_gpus":
        prefix = "macbook" if query.data == "menu_macbooks" else "gpu"
        keyboard = [
            [InlineKeyboardButton("מתחת ל-2000 ₪", callback_data=f"{prefix}_2000")],
            [InlineKeyboardButton("מתחת ל-3000 ₪", callback_data=f"{prefix}_3000")],
            [InlineKeyboardButton("מתחת ל-4000 ₪", callback_data=f"{prefix}_4000")],
            [InlineKeyboardButton("מתחת ל-5000 ₪", callback_data=f"{prefix}_5000")],
            [InlineKeyboardButton("מתחת ל-6000 ₪", callback_data=f"{prefix}_6000")],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(
            "בחר טווח מחירים לסינון:", reply_markup=reply_markup
        )

    # Price Trigger Handlers
    elif "_" in query.data:
        category_type, target_price_str = query.data.split("_")
        target_price = float(target_price_str)
        target_url = URL_MACBOOKS if category_type == "macbook" else URL_GPUS

        await query.edit_message_text(
            f"מבצע בדיקה עבור פריטים מתחת ל-{int(target_price)} ₪..."
        )

        items = get_cached_ksp_items(target_url)
        filtered_items = [
            item
            for item in items
            if item.get("price") and float(item.get("price")) < target_price
        ]

        if not filtered_items:
            await query.message.reply_text(
                "לא נמצאו פריטים זמינים התואמים את סינון המחיר הזה."
            )
            return

        for item in filtered_items:
            mark_item_seen(item.get("uin"))
            await send_formatted_item(
                context, item, query.message.chat_id, category_type
            )


def main():
    application = Application.builder().token(BOT_TOKEN).build()

    # Handlers Registration
    application.add_handler(CommandHandler("macbooks", macbooks_command))
    application.add_handler(CommandHandler("gpus", gpus_command))
    application.add_handler(CommandHandler("cache", cache_command))
    application.add_handler(CallbackQueryHandler(handle_buttons))

    # Single background scheduler tracking both loops concurrently every 5 minutes
    application.job_queue.run_repeating(monitor_ksp_prices, interval=300, first=5)

    print(
        "Bot is up running. Dual-stream MacBook and GPU monitoring engine operational..."
    )
    application.run_polling()


if __name__ == "__main__":
    main()
