"""
admin.py — Full Telegram Admin Panel (inline keyboard UI)

All admin interaction is via the /admin command and inline buttons.
No external dashboard needed — everything is managed inside Telegram.

Panel sections:
  📊 Dashboard     — stats overview (members, revenue, pending)
  👥 Members       — list, search, extend, revoke, add manually
  ⏳ Pending       — approve / reject UTR payments (with one-tap buttons)
  💰 Revenue       — earnings summary + recent transactions
  📢 Broadcast     — send message to all active members
  ⚙️  Settings     — edit plans, messages, support username
  🚫 Blacklist     — view and manage blacklisted users
  🎁 Grant Trial   — give a user free trial access
"""

import os
import asyncio
import logging
from datetime import datetime, timedelta

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CallbackQueryHandler, CommandHandler,
    MessageHandler, ConversationHandler, filters
)

import db

logger = logging.getLogger(__name__)

ADMIN_ID = int(os.getenv("ADMIN_TELEGRAM_ID", "0"))

# Conversation states for multi-step admin flows
(
    AWAIT_BROADCAST,
    AWAIT_SEARCH,
    AWAIT_EXTEND_DAYS,
    AWAIT_MANUAL_UID,
    AWAIT_MANUAL_PLAN,
    AWAIT_BLACKLIST_UID,
    AWAIT_BLACKLIST_REASON,
    AWAIT_TRIAL_UID,
    AWAIT_SETTING_VALUE,
) = range(9)

_extend_target: dict = {}    # admin_id -> user_id being extended
_manual_target: dict = {}    # admin_id -> {user_id, plan}
_setting_key: dict  = {}     # admin_id -> setting key being edited


def _is_admin(user_id: int) -> bool:
    if ADMIN_ID == 0:
        return False   # ADMIN_TELEGRAM_ID not configured — nobody gets in
    return user_id == ADMIN_ID


# ─────────────────────────────────────────────
#  Keyboards
# ─────────────────────────────────────────────
def _main_menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Dashboard",   callback_data="adm:dashboard"),
         InlineKeyboardButton("👥 Members",     callback_data="adm:members:0")],
        [InlineKeyboardButton("⏳ Pending",     callback_data="adm:pending"),
         InlineKeyboardButton("💰 Revenue",     callback_data="adm:revenue")],
        [InlineKeyboardButton("📢 Broadcast",   callback_data="adm:broadcast"),
         InlineKeyboardButton("🎁 Grant Trial", callback_data="adm:trial")],
        [InlineKeyboardButton("🚫 Blacklist",   callback_data="adm:blacklist"),
         InlineKeyboardButton("⚙️ Settings",    callback_data="adm:settings")],
        [InlineKeyboardButton("🔄 Refresh",     callback_data="adm:dashboard")],
    ])


def _back_kb(target: str = "adm:dashboard"):
    return InlineKeyboardMarkup([[InlineKeyboardButton("← Back", callback_data=target)]])


# ─────────────────────────────────────────────
#  /admin entry point
# ─────────────────────────────────────────────
async def admin_entry(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        user = update.effective_user
        logger.warning(f"Unauthorized /admin attempt by {user.id} (@{user.username})")
        if update.message:
            await update.message.reply_text(
                "❌ Unknown command. Use /help for available commands."
            )
        return

    pending = db.count_pending()
    members = db.count_members()
    stats   = db.get_revenue_stats()

    text = (
        "🛡️ *Admin Panel*\n\n"
        f"👥 Active members: *{members}*\n"
        f"⏳ Pending approvals: *{pending}*\n"
        f"💰 Total revenue: *₹{stats['total']:.0f}*\n"
        f"📅 This month: *₹{stats['monthly']:.0f}*\n\n"
        f"_Last updated: {datetime.now().strftime('%d %b %H:%M')}_"
    )
    if update.message:
        await update.message.reply_text(text, reply_markup=_main_menu_kb(), parse_mode="Markdown")
    else:
        await update.callback_query.edit_message_text(text, reply_markup=_main_menu_kb(), parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Dashboard
# ─────────────────────────────────────────────
async def show_dashboard(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()
    await admin_entry(update, ctx)


# ─────────────────────────────────────────────
#  Members list (paginated)
# ─────────────────────────────────────────────
PAGE_SIZE = 8

async def show_members(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    page = int(query.data.split(":")[2])
    members = db.get_all_members()
    total   = len(members)
    chunk   = members[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    if not chunk:
        await query.edit_message_text("No active members.", reply_markup=_back_kb())
        return

    lines = [f"👥 *Members ({total} active)* — Page {page + 1}\n"]
    buttons = []
    for m in chunk:
        exp  = m["expiry"][:10] if m["expiry"] else "♾️"
        name = m.get("username") or str(m["user_id"])
        lines.append(f"• @{name} `{m['user_id']}` — {m['plan']} — {exp}")
        buttons.append([
            InlineKeyboardButton(f"@{name}", callback_data=f"adm:member:{m['user_id']}")
        ])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("← Prev", callback_data=f"adm:members:{page-1}"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("Next →", callback_data=f"adm:members:{page+1}"))
    if nav:
        buttons.append(nav)

    buttons.append([
        InlineKeyboardButton("🔍 Search", callback_data="adm:search"),
        InlineKeyboardButton("← Back",   callback_data="adm:dashboard"),
    ])

    await query.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Single member management
# ─────────────────────────────────────────────
async def show_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    user_id = int(query.data.split(":")[2])
    user    = db.get_user(user_id)
    member  = db.get_member(user_id)

    if not member:
        await query.edit_message_text(
            f"No active membership for `{user_id}`.",
            reply_markup=_back_kb("adm:members:0"),
            parse_mode="Markdown"
        )
        return

    name = (user.get("username") or user.get("name") or str(user_id)) if user else str(user_id)
    expiry = member["expiry"]
    if expiry:
        exp_dt    = datetime.fromisoformat(expiry)
        days_left = (exp_dt - datetime.now()).days
        exp_str   = f"{expiry[:10]} ({days_left}d left)"
    else:
        exp_str = "Lifetime ♾️"

    text = (
        f"👤 *Member Profile*\n\n"
        f"Name: {user.get('name', 'N/A') if user else 'N/A'}\n"
        f"Username: @{name}\n"
        f"User ID: `{user_id}`\n"
        f"Plan: *{member['plan'].capitalize()}*\n"
        f"Expires: {exp_str}\n"
        f"Source: {member.get('source', 'payment')}\n"
        f"Joined: {member['created_at'][:10]}"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Extend 7d",  callback_data=f"adm:extend7:{user_id}"),
         InlineKeyboardButton("➕ Extend 30d", callback_data=f"adm:extend30:{user_id}")],
        [InlineKeyboardButton("✏️ Custom Extend", callback_data=f"adm:extendx:{user_id}"),
         InlineKeyboardButton("🚫 Revoke",        callback_data=f"adm:revoke:{user_id}")],
        [InlineKeyboardButton("⛔ Blacklist",  callback_data=f"adm:bladd:{user_id}"),
         InlineKeyboardButton("← Back",        callback_data="adm:members:0")],
    ])

    await query.edit_message_text(text, reply_markup=kb, parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Extend membership
# ─────────────────────────────────────────────
async def extend_quick(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    parts   = query.data.split(":")
    days    = int(parts[1].replace("extend", "").replace("d", ""))
    user_id = int(parts[2])

    db.extend_member(user_id, days)
    member  = db.get_member(user_id)
    new_exp = member["expiry"][:10] if member and member["expiry"] else "Lifetime"

    await query.edit_message_text(
        f"✅ Extended `{user_id}` by {days} days.\nNew expiry: *{new_exp}*",
        reply_markup=_back_kb("adm:members:0"),
        parse_mode="Markdown"
    )


async def extend_custom_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    user_id = int(query.data.split(":")[2])
    _extend_target[update.effective_user.id] = user_id

    await query.edit_message_text(
        f"Enter number of days to extend for `{user_id}`:",
        parse_mode="Markdown"
    )
    return AWAIT_EXTEND_DAYS


async def extend_custom_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return ConversationHandler.END

    try:
        days    = int(update.message.text.strip())
        user_id = _extend_target.pop(update.effective_user.id, None)
        if not user_id:
            await update.message.reply_text("Session expired. Use /admin again.")
            return ConversationHandler.END
        db.extend_member(user_id, days)
        member  = db.get_member(user_id)
        new_exp = member["expiry"][:10] if member and member["expiry"] else "Lifetime"
        await update.message.reply_text(
            f"✅ Extended `{user_id}` by *{days}* days.\nNew expiry: *{new_exp}*",
            parse_mode="Markdown"
        )
    except ValueError:
        await update.message.reply_text("❌ Please enter a valid number.")

    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Revoke membership
# ─────────────────────────────────────────────
async def revoke_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    user_id = int(query.data.split(":")[2])

    # Import here to avoid circular import
    from bot import remove_member_from_chats
    await remove_member_from_chats(ctx.application, user_id)
    db.deactivate_member(user_id)

    await query.edit_message_text(
        f"✅ Revoked membership for `{user_id}` and removed from all groups.",
        reply_markup=_back_kb("adm:members:0"),
        parse_mode="Markdown"
    )


# ─────────────────────────────────────────────
#  Search member
# ─────────────────────────────────────────────
async def search_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text("🔍 Enter username (without @) or user ID to search:")
    return AWAIT_SEARCH


async def search_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return ConversationHandler.END

    term    = update.message.text.strip().lstrip("@")
    results = db.search_user(term)

    if not results:
        await update.message.reply_text("No users found.", reply_markup=_back_kb())
        return ConversationHandler.END

    buttons = []
    for r in results:
        name   = r.get("username") or str(r["user_id"])
        status = "✅" if r.get("active") else "❌"
        buttons.append([InlineKeyboardButton(
            f"{status} @{name} ({r['user_id']}) — {r.get('plan', 'no plan')}",
            callback_data=f"adm:member:{r['user_id']}"
        )])
    buttons.append([InlineKeyboardButton("← Back", callback_data="adm:members:0")])

    await update.message.reply_text(
        f"🔍 Results for *{term}*:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Pending approvals
# ─────────────────────────────────────────────
async def show_pending(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    rows = db.get_all_pending()
    if not rows:
        await query.edit_message_text(
            "✅ No pending payments.",
            reply_markup=_back_kb()
        )
        return

    text = f"⏳ *Pending Approvals ({len(rows)})*\n\n"
    buttons = []

    for r in rows:
        name = f"@{r['username']}" if r.get("username") else r.get("name") or str(r["user_id"])
        text += f"👤 {name} `{r['user_id']}`\nPlan: *{r['plan']}* | UTR: `{r['utr']}`\nSubmitted: {r['submitted_at'][:16]}\n\n"
        buttons.append([
            InlineKeyboardButton(f"✅ Approve {r['user_id']}", callback_data=f"adm:approve:{r['user_id']}"),
            InlineKeyboardButton(f"❌ Reject {r['user_id']}",  callback_data=f"adm:reject:{r['user_id']}"),
        ])

    buttons.append([InlineKeyboardButton("← Back", callback_data="adm:dashboard")])

    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")


async def approve_payment(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer("Approving...")

    user_id = int(query.data.split(":")[2])
    pending = db.get_pending_payment(user_id)

    if not pending:
        await query.answer("Already processed.", show_alert=True)
        return

    # Import PLANS at runtime to avoid circular import
    from bot import PLANS, add_member_to_chats
    plan_key = pending["plan"]
    label, days, inr, _ = PLANS[plan_key]
    expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

    db.activate_member(user_id, plan_key, expiry)
    db.clear_pending_payment(user_id)
    db.log_payment(user_id, plan_key, "fampay", inr, pending["utr"])
    db.clear_reminder(user_id)

    await add_member_to_chats(ctx.application, user_id)

    exp_str = expiry[:10] if expiry else "Lifetime"
    await query.answer(f"✅ Approved! Expires: {exp_str}", show_alert=True)

    # Refresh pending panel
    await show_pending(update, ctx)


async def reject_payment(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer("Rejecting...")

    user_id = int(query.data.split(":")[2])
    db.clear_pending_payment(user_id)

    try:
        await ctx.bot.send_message(
            user_id,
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

    await query.answer(f"❌ Rejected and notified {user_id}.", show_alert=True)
    await show_pending(update, ctx)


# ─────────────────────────────────────────────
#  Revenue
# ─────────────────────────────────────────────
async def show_revenue(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    stats   = db.get_revenue_stats()
    recent  = db.get_recent_payments(8)

    text = (
        f"💰 *Revenue Overview*\n\n"
        f"Total earnings: *₹{stats['total']:.0f}*\n"
        f"This month: *₹{stats['monthly']:.0f}*\n"
        f"Total transactions: *{stats['transactions']}*\n\n"
        f"📋 *Recent Payments*\n"
    )

    for p in recent:
        name = f"@{p['username']}" if p.get("username") else str(p["user_id"])
        text += f"• {name} — {p['plan']} — ₹{p['amount']:.0f} ({p['paid_at'][:10]})\n"

    await query.edit_message_text(text, reply_markup=_back_kb(), parse_mode="Markdown")


# ─────────────────────────────────────────────
#  Broadcast
# ─────────────────────────────────────────────
async def broadcast_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    count = db.count_members()
    await query.edit_message_text(
        f"📢 *Broadcast Message*\n\n"
        f"This will send a message to all *{count} active members*.\n\n"
        "Type your message below (supports Markdown):\n\n"
        "_Send /cancel to cancel._",
        parse_mode="Markdown"
    )
    return AWAIT_BROADCAST


async def broadcast_send(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return ConversationHandler.END

    text    = update.message.text
    members = db.get_all_members()
    sent    = 0
    failed  = 0

    status_msg = await update.message.reply_text(f"📤 Sending to {len(members)} members...")

    for m in members:
        try:
            await ctx.bot.send_message(m["user_id"], text, parse_mode="Markdown")
            sent += 1
            await asyncio.sleep(0.05)  # stay within Telegram rate limits
        except Exception:
            failed += 1

    await status_msg.edit_text(
        f"📢 *Broadcast Complete*\n\n"
        f"✅ Sent: {sent}\n"
        f"❌ Failed: {failed}",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Grant trial
# ─────────────────────────────────────────────
async def trial_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    trial_days = db.get_setting("trial_days", "3")
    await query.edit_message_text(
        f"🎁 *Grant Free Trial*\n\n"
        f"Trial duration: *{trial_days} days*\n\n"
        "Enter the user ID to grant trial access:\n\n"
        "_Send /cancel to cancel._",
        parse_mode="Markdown"
    )
    return AWAIT_TRIAL_UID


async def trial_grant(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return ConversationHandler.END

    try:
        user_id    = int(update.message.text.strip())
        trial_days = int(db.get_setting("trial_days", "3"))
        expiry     = (datetime.now() + timedelta(days=trial_days)).isoformat()

        db.activate_member(user_id, "trial", expiry, source="trial")

        from bot import add_member_to_chats, PLANS
        await add_member_to_chats(ctx.application, user_id)

        try:
            await ctx.bot.send_message(
                user_id,
                f"🎁 *You've been granted a free {trial_days}-day trial!*\n\n"
                "Check your access links above and enjoy the premium content.\n"
                "Use /status to see your trial expiry.",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        await update.message.reply_text(
            f"✅ Trial granted to `{user_id}` for *{trial_days} days*.",
            parse_mode="Markdown"
        )
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.")

    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Manual add member (without payment)
# ─────────────────────────────────────────────
async def manual_add_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Triggered by admin typing /addmember {user_id} {plan}"""
    if not _is_admin(update.effective_user.id):
        return

    args = ctx.args
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: `/addmember {user_id} {plan}`\n\n"
            "Plans: `monthly`, `quarterly`, `yearly`, `lifetime`",
            parse_mode="Markdown"
        )
        return

    try:
        user_id  = int(args[0])
        plan_key = args[1].lower()

        from bot import PLANS, add_member_to_chats
        if plan_key not in PLANS:
            await update.message.reply_text(f"Unknown plan `{plan_key}`. Valid: {', '.join(PLANS.keys())}", parse_mode="Markdown")
            return

        label, days, _, _ = PLANS[plan_key]
        expiry = None if days == 0 else (datetime.now() + timedelta(days=days)).isoformat()

        db.activate_member(user_id, plan_key, expiry, source="manual")
        await add_member_to_chats(ctx.application, user_id)

        exp_str = expiry[:10] if expiry else "Lifetime"
        await update.message.reply_text(
            f"✅ Manually added `{user_id}` on *{label}* plan.\nExpiry: {exp_str}",
            parse_mode="Markdown"
        )
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.")


# ─────────────────────────────────────────────
#  Blacklist
# ─────────────────────────────────────────────
async def show_blacklist(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    rows    = db.get_blacklist()
    buttons = []
    text    = f"🚫 *Blacklist ({len(rows)} users)*\n\n"

    for r in rows:
        name = f"@{r['username']}" if r.get("username") else str(r["user_id"])
        text += f"• {name} `{r['user_id']}` — {r.get('reason') or 'no reason'}\n"
        buttons.append([InlineKeyboardButton(
            f"Remove {r['user_id']}", callback_data=f"adm:blrem:{r['user_id']}"
        )])

    if not rows:
        text += "_No users blacklisted._"

    buttons.append([InlineKeyboardButton("← Back", callback_data="adm:dashboard")])

    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")


async def blacklist_add_from_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    user_id = int(query.data.split(":")[2])

    db.blacklist_add(user_id, "added by admin")
    db.deactivate_member(user_id)
    db.clear_pending_payment(user_id)

    from bot import remove_member_from_chats
    await remove_member_from_chats(ctx.application, user_id)

    await query.edit_message_text(
        f"⛔ User `{user_id}` blacklisted and removed from all groups.",
        reply_markup=_back_kb("adm:members:0"),
        parse_mode="Markdown"
    )


async def blacklist_remove_btn(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    user_id = int(query.data.split(":")[2])
    db.blacklist_remove(user_id)
    await show_blacklist(update, ctx)


# ─────────────────────────────────────────────
#  Settings panel
# ─────────────────────────────────────────────
SETTING_LABELS = {
    "welcome_message": "Welcome message",
    "expiry_message":  "Expiry message",
    "reminder_days":   "Reminder days before expiry",
    "trial_days":      "Free trial duration (days)",
    "support_username":"Support username (without @)",
}

async def show_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    buttons = []
    for key, label in SETTING_LABELS.items():
        val = db.get_setting(key)
        short = (val[:30] + "…") if len(val) > 30 else val
        buttons.append([InlineKeyboardButton(
            f"✏️ {label}: {short}", callback_data=f"adm:set:{key}"
        )])
    buttons.append([InlineKeyboardButton("← Back", callback_data="adm:dashboard")])

    await query.edit_message_text(
        "⚙️ *Settings*\n\nTap any setting to edit it:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )


async def setting_edit_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("⛔ Unauthorized.", show_alert=True)
        return
    await query.answer()

    key   = query.data.split(":", 2)[2]
    label = SETTING_LABELS.get(key, key)
    cur   = db.get_setting(key)

    _setting_key[update.effective_user.id] = key

    await query.edit_message_text(
        f"⚙️ *Edit: {label}*\n\n"
        f"Current value:\n`{cur}`\n\n"
        "Send the new value:\n\n"
        "_Send /cancel to cancel._",
        parse_mode="Markdown"
    )
    return AWAIT_SETTING_VALUE


async def setting_edit_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return ConversationHandler.END

    key = _setting_key.pop(update.effective_user.id, None)
    if not key:
        await update.message.reply_text("Session expired. Use /admin again.")
        return ConversationHandler.END

    value = update.message.text.strip()
    db.set_setting(key, value)
    label = SETTING_LABELS.get(key, key)

    await update.message.reply_text(
        f"✅ *{label}* updated successfully.\n\nUse /admin to return to the panel.",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Cancel any conversation
# ─────────────────────────────────────────────
async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "❌ Cancelled. Use /admin to return to the panel."
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
#  Register all admin handlers into the app
# ─────────────────────────────────────────────
async def _guard_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Rejects any adm: callback from non-admin users before routing."""
    query = update.callback_query
    if not _is_admin(query.from_user.id):
        await query.answer("Unauthorized.", show_alert=True)
        return True
    return False


def register(app):
    """Call this from bot.py to attach all admin handlers."""

    # Main entry
    app.add_handler(CommandHandler("admin", admin_entry))
    app.add_handler(CommandHandler("addmember", manual_add_start))

    # Inline button routing
    app.add_handler(CallbackQueryHandler(show_dashboard,          pattern=r"^adm:dashboard$"))
    app.add_handler(CallbackQueryHandler(show_members,            pattern=r"^adm:members:\d+$"))
    app.add_handler(CallbackQueryHandler(show_member,             pattern=r"^adm:member:\d+$"))
    app.add_handler(CallbackQueryHandler(extend_quick,            pattern=r"^adm:extend(7|30):\d+$"))
    app.add_handler(CallbackQueryHandler(revoke_member,           pattern=r"^adm:revoke:\d+$"))
    app.add_handler(CallbackQueryHandler(show_pending,            pattern=r"^adm:pending$"))
    app.add_handler(CallbackQueryHandler(approve_payment,         pattern=r"^adm:approve:\d+$"))
    app.add_handler(CallbackQueryHandler(reject_payment,          pattern=r"^adm:reject:\d+$"))
    app.add_handler(CallbackQueryHandler(show_revenue,            pattern=r"^adm:revenue$"))
    app.add_handler(CallbackQueryHandler(show_blacklist,          pattern=r"^adm:blacklist$"))
    app.add_handler(CallbackQueryHandler(blacklist_add_from_member, pattern=r"^adm:bladd:\d+$"))
    app.add_handler(CallbackQueryHandler(blacklist_remove_btn,    pattern=r"^adm:blrem:\d+$"))
    app.add_handler(CallbackQueryHandler(show_settings,           pattern=r"^adm:settings$"))

    # Multi-step conversations
    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(broadcast_start,    pattern=r"^adm:broadcast$"),
            CallbackQueryHandler(trial_start,        pattern=r"^adm:trial$"),
            CallbackQueryHandler(search_start,       pattern=r"^adm:search$"),
            CallbackQueryHandler(extend_custom_start, pattern=r"^adm:extendx:\d+$"),
            CallbackQueryHandler(setting_edit_start, pattern=r"^adm:set:.+$"),
        ],
        states={
            AWAIT_BROADCAST:    [MessageHandler(filters.TEXT & ~filters.COMMAND, broadcast_send)],
            AWAIT_SEARCH:       [MessageHandler(filters.TEXT & ~filters.COMMAND, search_done)],
            AWAIT_EXTEND_DAYS:  [MessageHandler(filters.TEXT & ~filters.COMMAND, extend_custom_done)],
            AWAIT_TRIAL_UID:    [MessageHandler(filters.TEXT & ~filters.COMMAND, trial_grant)],
            AWAIT_SETTING_VALUE:[MessageHandler(filters.TEXT & ~filters.COMMAND, setting_edit_done)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )
    app.add_handler(conv)