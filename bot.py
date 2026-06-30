"""
Telegram Premium Membership Bot
─────────────────────────────────
Payment:  FamPay QR (manual UTR verify by admin) + Crypto via NOWPayments (auto)
Plans:    Monthly / Quarterly / Yearly / Lifetime
Behavior: Auto-add member on approval/crypto-confirm, auto-remove on expiry
Hosting:  Designed for Kuberns free tier (24/7, no sleep, polling mode)
          Also works on Pella, Railway, Wispbyte, or any host that keeps
          a persistent Python process alive.

This bot runs in POLLING mode — it does NOT need a public URL to function.
The only thing that needs a public URL is the optional crypto webhook
(NOWPayments). If you skip crypto, you can ignore that entirely.
"""

import os
import logging
import asyncio
from datetime import datetime, timedelta

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes, MessageHandler, filters
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import db
import payments

load_dotenv()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN  = os.getenv("BOT_TOKEN")
ADMIN_ID   = int(os.getenv("ADMIN_TELEGRAM_ID", "0"))
FAMPAY_UPI = os.getenv("FAMPAY_UPI_ID", "")
FAMPAY_QR  = os.getenv("FAMPAY_QR_PATH", "qr.jpg")

ENABLE_CRYPTO = os.getenv("ENABLE_CRYPTO", "false").lower() == "true"

PREMIUM_CHATS = [
    int(x.strip())
    for x in os.getenv("PREMIUM_CHAT_IDS", "").split(",")
    if x.strip()
]

# plan_key -> (display label, days, price INR, price USDT)
PLANS = {
    "monthly":   ("Monthly",   30,  299,  4.0),
    "quarterly": ("Quarterly", 90,  799,  10.0),
    "yearly":    ("Yearly",    365, 2499, 32.0),
    "lifetime":  ("Lifetime",  0,   4999, 65.0),  # days=0 means never expires
}

# In-memory: which plan a user currently has selected (awaiting payment proof)
pending_plan: dict[int, str] = {}


# ─────────────────────────────────────────────
#  Keyboards
# ─────────────────────────────────────────────
def _plan_keyboard():
    buttons = []
    for key, (label, days, inr, usdt) in PLANS.items():
        dur = f"{days} days" if days else "Forever"
        buttons.append([InlineKeyboardButton(
            f"{label} — ₹{inr}" + (f" / ${usdt} USDT" if ENABLE_CRYPTO else "") + f"  ({dur})",
            callback_data=f"plan:{key}"
        )])
    return InlineKeyboardMarkup(buttons)


def _payment_keyboard(plan_key):
    _, _, inr, usdt = PLANS[plan_key]
    rows = [[InlineKeyboardButton(
        f"📲 Pay ₹{inr} via FamPay / UPI",
        callback_data=f"pay:fampay:{plan_key}"
    )]]
    if ENABLE_CRYPTO:
        rows.append([InlineKeyboardButton(
            f"🔐 Pay ${usdt} USDT (Crypto)",
            callback_data=f"pay:crypto:{plan_key}"
        )])
    rows.append([InlineKeyboardButton("← Back to plans", callback_data="back:plans")])
    return InlineKeyboardMarkup(rows)


# ─────────────────────────────────────────────
#  /start
# ─────────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.upsert_user(user.id, user.full_name, user.username)

    member = db.get_member(user.id)
    if member:
        expiry = member["expiry"]
        if expiry is None or datetime.fromisoformat(expiry) > datetime.now():
            exp_str = expiry[:10] if expiry else "Lifetime ♾️"
            await update.message.reply_text(
                f"✅ *Welcome back, {user.first_name}!*\n"
                f"Premium active till: *{exp_str}*\n\n"
                "Use /status to check details.",
                parse_mode="Markdown"
            )
            return

    await update.message.reply_text(
        f"👋 *Welcome, {user.first_name}!*\n\n"
        "🔐 *Premium Membership Plans*\n\n"
        "Choose a plan to get instant access to all premium groups, channels & topics.",
        reply_markup=_plan_keyboard(),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Plan selected
# ─────────────────────────────────────────────
async def plan_selected(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    plan_key = query.data.split(":")[1]
    label, days, inr, usdt = PLANS[plan_key]
    dur = "Lifetime" if not days else f"{days} days"

    price_line = f"Price: ₹{inr} INR" + (f"  /  ${usdt} USDT" if ENABLE_CRYPTO else "")

    await query.edit_message_text(
        f"📦 *{label} Plan*\n"
        f"{price_line}\n"
        f"Duration: {dur}\n\n"
        "Choose your payment method:",
        reply_markup=_payment_keyboard(plan_key),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Payment method chosen
# ─────────────────────────────────────────────
async def pay_selected(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    _, method, plan_key = query.data.split(":")
    user = query.from_user
    label, days, inr, usdt = PLANS[plan_key]

    if method == "fampay":
        pending_plan[user.id] = plan_key

        caption = (
            f"📲 *FamPay / UPI Payment*\n\n"
            f"Plan: *{label}*\n"
            f"Amount: *₹{inr}*\n"
            f"UPI ID: `{FAMPAY_UPI}`\n\n"
            "Steps:\n"
            "1️⃣ Scan the QR or pay to the UPI ID above\n"
            "2️⃣ After payment, *send your UTR / Transaction ID here*\n\n"
            "📌 UTR is the 12-digit reference number shown in your UPI app after the payment succeeds."
        )

        await query.delete_message()

        try:
            with open(FAMPAY_QR, "rb") as qr_file:
                await ctx.bot.send_photo(
                    chat_id=user.id,
                    photo=qr_file,
                    caption=caption,
                    parse_mode="Markdown"
                )
        except FileNotFoundError:
            await ctx.bot.send_message(chat_id=user.id, text=caption, parse_mode="Markdown")

    elif method == "crypto":
        if not ENABLE_CRYPTO:
            await query.edit_message_text("Crypto payment is currently unavailable.")
            return

        await query.edit_message_text("⏳ Generating your crypto invoice...", parse_mode="Markdown")
        try:
            invoice = payments.create_crypto_invoice(
                amount_usdt=usdt,
                user_id=user.id,
                plan_key=plan_key
            )
            await query.edit_message_text(
                f"🔐 *Crypto Payment*\n\n"
                f"Plan: *{label}*\n"
                f"Amount: *${usdt} USDT*\n\n"
                f"👉 [Click here to pay]({invoice['invoice_url']})\n\n"
                "Accepts USDT (TRC20/ERC20), BTC, ETH and more.\n"
                "You'll be *automatically added* after blockchain confirmation.",
                parse_mode="Markdown",
                disable_web_page_preview=True
            )
        except Exception as e:
            logger.error(f"Crypto invoice error: {e}")
            await query.edit_message_text(
                "❌ Could not generate crypto invoice. Please try again or contact admin."
            )


async def back_to_plans(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "🔐 *Premium Membership Plans*\n\nChoose a plan:",
        reply_markup=_plan_keyboard(),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  User sends UTR number (plain text message)
# ─────────────────────────────────────────────
async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()

    if user.id not in pending_plan:
        return  # not currently in a payment flow — ignore

    plan_key = pending_plan[user.id]
    label, days, inr, _ = PLANS[plan_key]

    # Basic UTR validation (8-22 alphanumeric chars)
    if not (8 <= len(text) <= 22 and text.replace("-", "").isalnum()):
        await update.message.reply_text(
            "⚠️ That doesn't look like a valid UTR / Transaction ID.\n\n"
            "Please send the exact UTR number from your UPI app.\n"
            "It's usually 12 digits (e.g. 407816234523)."
        )
        return

    db.save_pending_payment(user.id, plan_key, text)
    del pending_plan[user.id]

    display_name = f"@{user.username}" if user.username else user.full_name

    if ADMIN_ID:
        await ctx.bot.send_message(
            ADMIN_ID,
            f"💰 *New Payment — Needs Approval*\n\n"
            f"User: {display_name} (`{user.id}`)\n"
            f"Plan: *{label}*  (₹{inr})\n"
            f"UTR: `{text}`\n\n"
            f"✅ `/approve {user.id}`\n"
            f"❌ `/reject {user.id}`",
            parse_mode="Markdown"
        )

    await update.message.reply_text(
        f"✅ *UTR Received!*\n\n"
        f"Your transaction ID `{text}` has been sent for verification.\n\n"
        "You'll be added to all premium groups within a few minutes once approved. ⏳\n\n"
        "Please wait — do NOT pay again.",
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Admin: /approve {user_id}
# ─────────────────────────────────────────────
async def approve(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    if not ctx.args:
        await update.message.reply_text("Usage: /approve {user_id}")
        return

    try:
        target_id = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.")
        return

    pending = db.get_pending_payment(target_id)
    if not pending:
        await update.message.reply_text(f"No pending payment found for `{target_id}`.", parse_mode="Markdown")
        return

    plan_key = pending["plan"]
    label, days, inr, _ = PLANS[plan_key]
    expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

    db.activate_member(target_id, plan_key, expiry)
    db.clear_pending_payment(target_id)
    db.log_payment(target_id, plan_key, "fampay", inr, pending["utr"])

    await add_member_to_chats(ctx.application, target_id)

    exp_str = expiry[:10] if expiry else "Lifetime"
    await update.message.reply_text(
        f"✅ Approved!\nUser `{target_id}` added to all premium chats.\n"
        f"Plan: {label} | Expires: {exp_str}",
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Admin: /reject {user_id}
# ─────────────────────────────────────────────
async def reject(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    if not ctx.args:
        await update.message.reply_text("Usage: /reject {user_id}")
        return

    try:
        target_id = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.")
        return

    db.clear_pending_payment(target_id)

    try:
        await ctx.bot.send_message(
            target_id,
            "❌ *Payment Not Verified*\n\n"
            "Your UTR could not be verified. Possible reasons:\n"
            "• Wrong UTR entered\n"
            "• Payment was not completed\n"
            "• Amount was incorrect\n\n"
            "Please try again with /start or contact support.",
            parse_mode="Markdown"
        )
    except Exception:
        pass

    await update.message.reply_text(f"❌ Rejected and notified user `{target_id}`.", parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Admin: /pending
# ─────────────────────────────────────────────
async def list_pending(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    rows = db.get_all_pending()
    if not rows:
        await update.message.reply_text("✅ No pending payments.")
        return

    lines = [f"⏳ *Pending Approvals ({len(rows)})*\n"]
    for r in rows:
        lines.append(
            f"• `{r['user_id']}` — {r['plan']} — UTR: `{r['utr']}`\n"
            f"  /approve {r['user_id']}   /reject {r['user_id']}"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Admin: /members
# ─────────────────────────────────────────────
async def list_members(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    members = db.get_all_members()
    if not members:
        await update.message.reply_text("No active members yet.")
        return

    lines = [f"👥 *Active Members ({len(members)})*\n"]
    for m in members:
        exp = m["expiry"][:10] if m["expiry"] else "Lifetime"
        name = m.get("username") or str(m["user_id"])
        lines.append(f"• @{name} — {m['plan']} — exp: {exp}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ─────────────────────────────────────────────
#  /status
# ─────────────────────────────────────────────
async def status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    member = db.get_member(user.id)

    if not member:
        await update.message.reply_text("❌ No active membership.\nUse /start to subscribe.")
        return

    expiry = member["expiry"]
    if expiry:
        exp_dt = datetime.fromisoformat(expiry)
        if exp_dt < datetime.now():
            await update.message.reply_text("⏰ Your membership has expired.\nUse /start to renew.")
            return
        days_left = (exp_dt - datetime.now()).days
        exp_str = f"{expiry[:10]}  ({days_left} days left)"
    else:
        exp_str = "Lifetime ♾️"

    await update.message.reply_text(
        f"✅ *Membership Active*\n\n"
        f"Plan: *{member['plan'].capitalize()}*\n"
        f"Expires: {exp_str}",
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Add member to all premium chats
# ─────────────────────────────────────────────
async def add_member_to_chats(app: Application, user_id: int):
    for chat_id in PREMIUM_CHATS:
        try:
            await app.bot.unban_chat_member(chat_id, user_id)
            invite = await app.bot.create_chat_invite_link(
                chat_id,
                member_limit=1,
                expire_date=datetime.now() + timedelta(hours=24)
            )
            await app.bot.send_message(
                user_id,
                f"✅ *Access Granted!*\n\n👉 {invite.invite_link}\n\n"
                "_Link expires in 24 hours — join now!_",
                parse_mode="Markdown"
            )
            await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"Failed to add {user_id} to {chat_id}: {e}")


# ─────────────────────────────────────────────
#  Remove member from all premium chats
# ─────────────────────────────────────────────
async def remove_member_from_chats(app: Application, user_id: int):
    for chat_id in PREMIUM_CHATS:
        try:
            await app.bot.ban_chat_member(chat_id, user_id)
            await asyncio.sleep(0.3)
            await app.bot.unban_chat_member(chat_id, user_id)  # kick, not perma-ban
        except Exception as e:
            logger.error(f"Failed to remove {user_id} from {chat_id}: {e}")

    try:
        await app.bot.send_message(
            user_id,
            "⏰ *Your premium membership has expired.*\n\n"
            "You've been removed from the premium groups.\n"
            "Use /start to renew and get instant access again! 🚀",
            parse_mode="Markdown"
        )
    except Exception:
        pass


# ─────────────────────────────────────────────
#  Daily expiry cron job (midnight server time)
# ─────────────────────────────────────────────
async def check_expiry(app: Application):
    logger.info("Running daily expiry check...")
    for member in db.get_expired_members():
        user_id = member["user_id"]
        logger.info(f"Removing expired member: {user_id}")
        await remove_member_from_chats(app, user_id)
        db.deactivate_member(user_id)


# ─────────────────────────────────────────────
#  Called by payments.py after crypto payment confirmed
# ─────────────────────────────────────────────
async def handle_successful_payment(app: Application, user_id: int, plan_key: str):
    label, days, _, usdt = PLANS[plan_key]
    expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

    db.activate_member(user_id, plan_key, expiry)
    db.log_payment(user_id, plan_key, "crypto", usdt, "nowpayments-auto")
    await add_member_to_chats(app, user_id)

    if ADMIN_ID:
        try:
            user = db.get_user(user_id)
            name = user["name"] if user else str(user_id)
            await app.bot.send_message(
                ADMIN_ID,
                f"💰 *Crypto Payment Confirmed!*\n\n"
                f"User: {name} (`{user_id}`)\n"
                f"Plan: {label}\n"
                f"Amount: ${usdt} USDT\n"
                f"Expires: {expiry or 'Lifetime'}",
                parse_mode="Markdown"
            )
        except Exception:
            pass


# ─────────────────────────────────────────────
#  Main
# ─────────────────────────────────────────────
def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set. Check your environment variables.")
    if not ADMIN_ID:
        logger.warning("ADMIN_TELEGRAM_ID is not set — admin commands will not work.")
    if not PREMIUM_CHATS:
        logger.warning("PREMIUM_CHAT_IDS is empty — bot will not add/remove anyone anywhere.")

    db.init()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",   start))
    app.add_handler(CommandHandler("status",  status))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("reject",  reject))
    app.add_handler(CommandHandler("pending", list_pending))
    app.add_handler(CommandHandler("members", list_members))

    app.add_handler(CallbackQueryHandler(plan_selected, pattern=r"^plan:"))
    app.add_handler(CallbackQueryHandler(pay_selected,  pattern=r"^pay:"))
    app.add_handler(CallbackQueryHandler(back_to_plans, pattern=r"^back:plans"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        lambda: asyncio.create_task(check_expiry(app)),
        trigger="cron", hour=0, minute=0
    )
    scheduler.start()

    if ENABLE_CRYPTO:
        payments.set_app(app, handle_successful_payment)
        payments.start_webhook_server(port=int(os.getenv("WEBHOOK_PORT", "5000")))

    logger.info("Bot started. Polling for updates...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
