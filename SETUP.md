# Telegram Premium Bot — Setup & Deployment Guide

## ⚠️ Important note on hosting choice

You asked for Pella, but Pella's **free plan requires manual renewal every 24
hours** (each renewal only extends runtime by 16 hours). That makes it
unsuitable for an unattended, commercial membership bot that needs to run
silently and add/remove members around the clock — a missed renewal means
your bot goes offline and people don't get added or removed properly.

Instead, this guide deploys to **Kuberns**, which offers genuinely free,
always-on hosting for polling-based bots like this one — no manual renewal,
no sleep mode, no credit card. The exact same code in this folder will also
run on Pella's **paid tier** ($1.25/GB RAM/month) if you ever prefer Pella's
dashboard — nothing in the code is Kuberns-specific.

---

## How the bot works

### FamPay / UPI flow (manual, always free)
```
User /start → picks plan → picks FamPay
Bot sends QR image + UPI ID
User pays → sends UTR number to bot
Bot forwards UTR to you (admin)
You type /approve {user_id}
Bot auto-adds user to all premium groups/channels
```

### Crypto flow (optional, fully automatic)
```
User picks plan → picks Crypto
Bot generates a NOWPayments invoice link
User pays → NOWPayments confirms on-chain
Webhook fires → bot auto-adds user instantly
```
Crypto is **off by default** (`ENABLE_CRYPTO=false`) since it needs a public
HTTPS URL for the webhook. Turn it on later if you want it — see the section
at the bottom.

### Expiry (applies to both payment methods)
```
Daily cron job at midnight
Bot checks every member's expiry date
Expired members → removed from all groups + notified
```

---

## Step 1 — Create your Telegram bot

1. Open Telegram → message **@BotFather**
2. Send `/newbot` → follow the prompts → copy your **API token**
3. Optional: set bot commands via `/setcommands`:
   ```
   start - Subscribe / View plans
   status - Check my membership
   ```
4. Add the bot as **admin** in every premium group/channel with:
   - ✅ Invite users via link
   - ✅ Ban users

---

## Step 2 — Get your Telegram user ID

1. Message **@userinfobot** on Telegram
2. It replies with your numeric user ID
3. Save this as `ADMIN_TELEGRAM_ID` in `.env`

---

## Step 3 — Get all premium chat IDs

For each group/channel:
1. Temporarily add **@userinfobot** to the group
2. It shows the chat ID (a negative number, e.g. `-1001234567890`)
3. Remove @userinfobot after noting it down
4. Add all IDs comma-separated:
   ```
   PREMIUM_CHAT_IDS=-1001234567890,-1009876543210
   ```

---

## Step 4 — Get your FamPay QR code

1. Open the FamPay app → Profile → **Receive / QR Code**
2. Screenshot or save the QR image
3. Rename it to `qr.jpg`
4. Place it in the project root (same folder as `bot.py`)
5. Copy your UPI ID (shown as `yourname@fam`) into `.env` as `FAMPAY_UPI_ID`

---

## Step 5 — Push to GitHub

```bash
cd telegram_premium_bot
git init
git add .
git commit -m "initial commit"
git branch -M main
git remote add origin https://github.com/yourname/telegram-premium-bot.git
git push -u origin main
```

`.env` is already excluded via `.gitignore` — never commit real secrets.

---

## Step 6 — Deploy to Kuberns (free, always-on)

1. Sign up at **https://kuberns.com** (no credit card required)
2. Click **New Project** → **Deploy from GitHub** → select your repo
3. Kuberns auto-detects Python from `requirements.txt` — no Dockerfile or
   Procfile needed
4. In the **Environment** section, add every variable from your `.env` file:
   - `BOT_TOKEN`
   - `BOT_USERNAME`
   - `ADMIN_TELEGRAM_ID`
   - `PREMIUM_CHAT_IDS`
   - `FAMPAY_UPI_ID`
   - `FAMPAY_QR_PATH`
   - `ENABLE_CRYPTO` (leave as `false` for now)
5. Click **Deploy**

Kuberns installs dependencies, runs `python bot.py`, and keeps it alive
24/7 with automatic restarts on crash — no idle shutdown for polling bots.

6. Open Telegram, send `/start` to your bot — it should reply instantly.

---

## Admin commands

| Command | What it does |
|---|---|
| `/pending` | List all users awaiting UTR approval |
| `/approve {user_id}` | Approve payment → add user to all premium chats |
| `/reject {user_id}` | Reject payment → notify the user |
| `/members` | List all currently active premium members |

## User commands

| Command | What it does |
|---|---|
| `/start` | Show plan menu (or welcome-back message if already active) |
| `/status` | Check membership expiry |

---

## Customize plans & prices

Edit the `PLANS` dict in `bot.py`:

```python
PLANS = {
    "monthly":   ("Monthly",   30,  299,  4.0),   # label, days, ₹, USDT
    "quarterly": ("Quarterly", 90,  799,  10.0),
    "yearly":    ("Yearly",    365, 2499, 32.0),
    "lifetime":  ("Lifetime",  0,   4999, 65.0),  # days=0 = never expires
}
```
Push the change to GitHub — Kuberns redeploys automatically on every push.

---

## Adding/removing premium chats later

Just update `PREMIUM_CHAT_IDS` in Kuberns' Environment Variables panel and
redeploy. No code changes needed.

---

## Enabling crypto payments later (optional)

1. Sign up at **https://nowpayments.io** (free)
2. Get an API key under **Store Settings → API Keys**
3. Get your IPN secret under **IPN Settings**
4. Since Kuberns gives you a public URL automatically on deploy, copy it
   (e.g. `https://your-app.kuberns.app`) and set:
   ```
   ENABLE_CRYPTO=true
   NOWPAYMENTS_API_KEY=your_key
   NOWPAYMENTS_IPN_SECRET=your_secret
   BOT_PUBLIC_URL=https://your-app.kuberns.app
   WEBHOOK_PORT=5000
   ```
5. In NOWPayments IPN settings, set the callback URL to:
   ```
   https://your-app.kuberns.app/webhook/crypto
   ```
6. Redeploy. Crypto buttons will now appear in the bot's payment menu.

---

## Troubleshooting

**Bot doesn't respond at all:**
- Check Kuberns deployment logs for errors
- Confirm `BOT_TOKEN` is correct and has no extra spaces

**User not added after /approve:**
- Bot must be admin in the group with "Invite via link" + "Ban users"
- Confirm the chat ID is negative and correctly copied

**QR image not showing:**
- Confirm `qr.jpg` is committed to your GitHub repo (check it's not in
  `.gitignore`)
- Or update `FAMPAY_QR_PATH` to match your actual filename

**Expiry check seems to not run:**
- The cron runs at midnight **server time** — Kuberns servers run in UTC by
  default, so "midnight" may not match your local midnight. This is usually
  fine since it's just a daily check, not time-critical to the minute.

---

## File structure

```
telegram_premium_bot/
├── bot.py            ← main bot logic (polling mode, no public URL needed)
├── db.py             ← SQLite database
├── payments.py       ← optional NOWPayments crypto integration
├── requirements.txt
├── qr.jpg             ← your FamPay QR code image (you add this)
├── .env               ← secrets (never commit this)
├── .env.example       ← template to share/reference
└── .gitignore
```
