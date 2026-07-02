"""
Telegram Premium Membership Bot — Production Ready
─────────────────────────────────────────────────
Payment:  FamPay QR (manual UTR) + optional Crypto (NOWPayments)
Plans:    Monthly / Quarterly / Yearly / Lifetime
Admin:    Full inline panel via /admin
Hosting:  Kuberns free tier (polling, always-on, no public URL needed)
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
import admin as admin_module

load_dotenv()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN     = os.getenv("BOT_TOKEN")
ADMIN_ID      = int(os.getenv("ADMIN_TELEGRAM_ID", "0"))
FAMPAY_UPI    = os.getenv("FAMPAY_UPI_ID", "")
FAMPAY_QR     = os.getenv("FAMPAY_QR_PATH", "qr.jpg")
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
    "lifetime":  ("Lifetime",  0,   4999, 65.0),
}

# In-memory: which plan user is currently buying  { user_id: plan_key }
pending_plan: dict[int, str] = {}


# ─────────────────────────────────────────────
#  Keyboards
# ─────────────────────────────────────────────
def _plan_keyboard():
    buttons = []
    for key, (label, days, inr, usdt) in PLANS.items():
        dur = f"{days} days" if days else "Forever"
        price = f"₹{inr}"
        if ENABLE_CRYPTO:
            price += f" / ${usdt}"
        buttons.append([InlineKeyboardButton(
            f"{label} — {price}  ({dur})",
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
    rows.append([InlineKeyboardButton("← Back to Plans", callback_data="back:plans")])
    return InlineKeyboardMarkup(rows)


def _support_kb():
    support = db.get_setting("support_username")
    if support:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("💬 Contact Support", url=f"https://t.me/{support}")
        ]])
    return None


# ─────────────────────────────────────────────
#  /start
# ─────────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.upsert_user(user.id, user.full_name, user.username)

    # Blacklist check
    if db.is_blacklisted(user.id):
        await update.message.reply_text(
            "⛔ You are not allowed to use this bot."
        )
        return

    member = db.get_member(user.id)
    if member:
        expiry = member["expiry"]
        if expiry is None or datetime.fromisoformat(expiry) > datetime.now():
            exp_str = expiry[:10] if expiry else "Lifetime ♾️"
            await update.message.reply_text(
                f"✅ *Welcome back, {user.first_name}!*\n\n"
                f"Plan: *{member['plan'].capitalize()}*\n"
                f"Active till: *{exp_str}*\n\n"
                "Use /status to check details or /renew to extend.",
                parse_mode="Markdown"
            )
            return

    await update.message.reply_text(
        f"👋 *Welcome, {user.first_name}!*\n\n"
        "🔐 *Premium Membership Plans*\n\n"
        "Get instant access to all exclusive groups, channels & topics.\n"
        "Choose a plan to get started:",
        reply_markup=_plan_keyboard(),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  /status
# ─────────────────────────────────────────────
async def status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user   = update.effective_user
    member = db.get_member(user.id)

    if not member:
        await update.message.reply_text(
            "❌ You don't have an active membership.\nUse /start to subscribe.",
            reply_markup=_support_kb()
        )
        return

    expiry = member["expiry"]
    if expiry:
        exp_dt = datetime.fromisoformat(expiry)
        if exp_dt < datetime.now():
            await update.message.reply_text(
                "⏰ Your membership has expired.\nUse /renew to get back in!",
                reply_markup=_plan_keyboard()
            )
            return
        days_left = (exp_dt - datetime.now()).days
        exp_str   = f"{expiry[:10]}  ({days_left} days left)"
        warning   = "\n\n⚠️ *Expiring soon!* Renew now to avoid losing access." if days_left <= 5 else ""
    else:
        exp_str = "Lifetime ♾️"
        warning = ""

    await update.message.reply_text(
        f"✅ *Membership Active*\n\n"
        f"Plan: *{member['plan'].capitalize()}*\n"
        f"Expires: {exp_str}"
        f"{warning}",
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  /renew
# ─────────────────────────────────────────────
async def renew(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔄 *Renew your membership*\n\nChoose a plan:",
        reply_markup=_plan_keyboard(),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  /help
# ─────────────────────────────────────────────
async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    support = db.get_setting("support_username")
    support_line = f"• Need help? Contact @{support}\n" if support else ""

    await update.message.reply_text(
        "📖 *Help & Commands*\n\n"
        "/start — View plans and subscribe\n"
        "/status — Check your membership status\n"
        "/renew — Renew or upgrade your plan\n"
        "/help — Show this message\n\n"
        f"{support_line}"
        "━━━━━━━━━━━━━━━\n"
        "*How to pay via FamPay:*\n"
        "1. Pick a plan\n"
        "2. Scan the QR or pay to the UPI ID\n"
        "3. Send your UTR/Transaction ID here\n"
        "4. Admin verifies and you're added automatically ✅",
        parse_mode="Markdown",
        reply_markup=_support_kb()
    )


# ─────────────────────────────────────────────
#  Plan selected
# ─────────────────────────────────────────────
async def plan_selected(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    plan_key = query.data.split(":")[1]
    label, days, inr, usdt = PLANS[plan_key]
    dur   = "Lifetime" if not days else f"{days} days"
    price = f"₹{inr}" + (f"  /  ${usdt} USDT" if ENABLE_CRYPTO else "")

    await query.edit_message_text(
        f"📦 *{label} Plan*\n"
        f"Price: {price}\n"
        f"Duration: {dur}\n\n"
        "Choose your payment method:",
        reply_markup=_payment_keyboard(plan_key),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Payment method selected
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
            "📌 UTR is the 12-digit reference number shown in your UPI app after the payment succeeds.\n\n"
            "⏱ Approval is usually within 5–15 minutes."
        )

        await query.delete_message()

        try:
            with open(FAMPAY_QR, "rb") as qr_file:
                await ctx.bot.send_photo(chat_id=user.id, photo=qr_file,
                                         caption=caption, parse_mode="Markdown")
        except FileNotFoundError:
            await ctx.bot.send_message(chat_id=user.id, text=caption, parse_mode="Markdown")

    elif method == "crypto":
        if not ENABLE_CRYPTO:
            await query.edit_message_text("Crypto payment is currently unavailable.")
            return

        await query.edit_message_text("⏳ Generating your crypto invoice...")
        try:
            invoice = payments.create_crypto_invoice(usdt, user.id, plan_key)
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
#  Handle user text messages (UTR submission)
# ─────────────────────────────────────────────
async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()

    if db.is_blacklisted(user.id):
        return

    if user.id not in pending_plan:
        await update.message.reply_text(
            "Use /start to see our plans, or /help for assistance.",
            reply_markup=_support_kb()
        )
        return

    plan_key = pending_plan[user.id]
    label, days, inr, _ = PLANS[plan_key]

    # UTR validation
    if not (8 <= len(text) <= 22 and text.replace("-", "").isalnum()):
        await update.message.reply_text(
            "⚠️ That doesn't look like a valid UTR / Transaction ID.\n\n"
            "Please send the exact 12-digit UTR number from your UPI app.\n"
            "Example: `407816234523`",
            parse_mode="Markdown"
        )
        return

    # Duplicate UTR check
    existing = db.get_all_pending()
    if any(p["utr"] == text for p in existing):
        await update.message.reply_text(
            "⚠️ This UTR has already been submitted.\n"
            "If you made a mistake, please contact support.",
            reply_markup=_support_kb()
        )
        return

    db.save_pending_payment(user.id, plan_key, text)
    del pending_plan[user.id]

    display = f"@{user.username}" if user.username else user.full_name

    if ADMIN_ID:
        await ctx.bot.send_message(
            ADMIN_ID,
            f"💰 *New Payment — Needs Approval*\n\n"
            f"User: {display} (`{user.id}`)\n"
            f"Plan: *{label}* (₹{inr})\n"
            f"UTR: `{text}`\n\n"
            f"✅ `/approve {user.id}`\n"
            f"❌ `/reject {user.id}`\n\n"
            f"Or open /admin → Pending",
            parse_mode="Markdown"
        )

    await update.message.reply_text(
        f"✅ *UTR Received!*\n\n"
        f"Transaction ID `{text}` sent for verification.\n\n"
        "You'll be added to all premium groups within 5–15 minutes once approved. ⏳\n\n"
        "Please wait — do NOT pay again.",
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Quick admin commands (text shortcuts)
# ─────────────────────────────────────────────
async def approve_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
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
        await update.message.reply_text(f"No pending payment for `{target_id}`.", parse_mode="Markdown")
        return

    plan_key = pending["plan"]
    label, days, inr, _ = PLANS[plan_key]
    expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

    db.activate_member(target_id, plan_key, expiry)
    db.clear_pending_payment(target_id)
    db.clear_reminder(target_id)
    db.log_payment(target_id, plan_key, "fampay", inr, pending["utr"])
    await add_member_to_chats(ctx.application, target_id)

    exp_str = expiry[:10] if expiry else "Lifetime"
    await update.message.reply_text(
        f"✅ Approved `{target_id}` — {label} — expires {exp_str}",
        parse_mode="Markdown"
    )


async def reject_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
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
            "• Payment not completed\n"
            "• Incorrect amount\n\n"
            "Please try again with /start or contact support.",
            parse_mode="Markdown"
        )
    except Exception:
        pass
    await update.message.reply_text(f"❌ Rejected `{target_id}`.", parse_mode="Markdown")


async def pending_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    rows = db.get_all_pending()
    if not rows:
        await update.message.reply_text("✅ No pending payments.")
        return
    lines = [f"⏳ *Pending ({len(rows)})*\n"]
    for r in rows:
        name = f"@{r['username']}" if r.get("username") else str(r["user_id"])
        lines.append(f"• {name} `{r['user_id']}` — {r['plan']} — UTR: `{r['utr']}`\n  /approve {r['user_id']}  /reject {r['user_id']}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def members_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    members = db.get_all_members()
    if not members:
        await update.message.reply_text("No active members.")
        return
    lines = [f"👥 *Members ({len(members)})*\n"]
    for m in members:
        exp  = m["expiry"][:10] if m["expiry"] else "♾️"
        name = m.get("username") or str(m["user_id"])
        lines.append(f"• @{name} — {m['plan']} — {exp}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Add / Remove from premium chats
# ─────────────────────────────────────────────
async def add_member_to_chats(app: Application, user_id: int):
    welcome = db.get_setting("welcome_message")
    sent_welcome = False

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
                f"🔗 *Join here:* {invite.invite_link}\n_Link expires in 24 hours_",
                parse_mode="Markdown"
            )
            await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"Add {user_id} to {chat_id}: {e}")

    if not sent_welcome:
        try:
            await app.bot.send_message(user_id, welcome, parse_mode="Markdown")
        except Exception:
            pass


async def remove_member_from_chats(app: Application, user_id: int):
    for chat_id in PREMIUM_CHATS:
        try:
            await app.bot.ban_chat_member(chat_id, user_id)
            await asyncio.sleep(0.3)
            await app.bot.unban_chat_member(chat_id, user_id)
        except Exception as e:
            logger.error(f"Remove {user_id} from {chat_id}: {e}")

    expiry_msg = db.get_setting("expiry_message")
    try:
        await app.bot.send_message(user_id, expiry_msg, parse_mode="Markdown")
        await asyncio.sleep(0.2)
        await app.bot.send_message(
            user_id,
            "🔄 Use /start to renew and get back in!",
            reply_markup=_plan_keyboard()
        )
    except Exception:
        pass


# ─────────────────────────────────────────────
#  Cron: daily expiry check
# ─────────────────────────────────────────────
async def check_expiry(app: Application):
    logger.info("Running daily expiry check...")
    for member in db.get_expired_members():
        user_id = member["user_id"]
        logger.info(f"Removing expired: {user_id}")
        await remove_member_from_chats(app, user_id)
        db.deactivate_member(user_id)


# ─────────────────────────────────────────────
#  Cron: expiry reminders
# ─────────────────────────────────────────────
async def send_expiry_reminders(app: Application):
    days = int(db.get_setting("reminder_days", "3"))
    logger.info(f"Checking for members expiring within {days} days...")

    for member in db.get_expiring_soon(days):
        user_id = member["user_id"]
        if db.was_reminder_sent(user_id):
            continue

        expiry   = member["expiry"]
        exp_dt   = datetime.fromisoformat(expiry)
        days_left = (exp_dt - datetime.now()).days

        try:
            await app.bot.send_message(
                user_id,
                f"⚠️ *Membership Expiring Soon!*\n\n"
                f"Your *{member['plan'].capitalize()}* plan expires in *{days_left} day(s)* "
                f"on {expiry[:10]}.\n\n"
                "Renew now to keep your access:",
                reply_markup=_plan_keyboard(),
                parse_mode="Markdown"
            )
            db.mark_reminder_sent(user_id)
            await asyncio.sleep(0.3)
        except Exception as e:
            logger.warning(f"Could not send reminder to {user_id}: {e}")


# ─────────────────────────────────────────────
#  Called by payments.py on confirmed crypto
# ─────────────────────────────────────────────
async def handle_successful_payment(app: Application, user_id: int, plan_key: str):
    label, days, _, usdt = PLANS[plan_key]
    expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

    db.activate_member(user_id, plan_key, expiry)
    db.clear_reminder(user_id)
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
                f"Plan: {label} — ${usdt} USDT\n"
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
        raise SystemExit("❌ BOT_TOKEN not set.")
    if not ADMIN_ID:
        logger.warning("⚠️  ADMIN_TELEGRAM_ID not set — admin commands disabled.")
    if not PREMIUM_CHATS:
        logger.warning("⚠️  PREMIUM_CHAT_IDS is empty — no groups to manage.")

    db.init()

    app = Application.builder().token(BOT_TOKEN).build()

    # ── User commands ──
    app.add_handler(CommandHandler("start",   start))
    app.add_handler(CommandHandler("status",  status))
    app.add_handler(CommandHandler("renew",   renew))
    app.add_handler(CommandHandler("help",    help_cmd))

    # ── Quick admin text commands ──
    app.add_handler(CommandHandler("approve", approve_cmd))
    app.add_handler(CommandHandler("reject",  reject_cmd))
    app.add_handler(CommandHandler("pending", pending_cmd))
    app.add_handler(CommandHandler("members", members_cmd))

    # ── Inline buttons ──
    app.add_handler(CallbackQueryHandler(plan_selected, pattern=r"^plan:"))
    app.add_handler(CallbackQueryHandler(pay_selected,  pattern=r"^pay:"))
    app.add_handler(CallbackQueryHandler(back_to_plans, pattern=r"^back:plans$"))

    # ── Full admin panel ──
    admin_module.register(app)

    # ── UTR text handler (lowest priority) ──
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # ── Cron jobs ──
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        lambda: asyncio.create_task(check_expiry(app)),
        trigger="cron", hour=0, minute=0,    # midnight
        id="expiry_check"
    )
    scheduler.add_job(
        lambda: asyncio.create_task(send_expiry_reminders(app)),
        trigger="cron", hour=10, minute=0,   # 10am daily
        id="reminders"
    )
    scheduler.start()

    # ── Optional crypto webhook ──
    if ENABLE_CRYPTO:
        payments.set_app(app, handle_successful_payment)
        payments.start_webhook_server(port=int(os.getenv("WEBHOOK_PORT", "5000")))

    logger.info("✅ Bot started. Polling for updates...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()