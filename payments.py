"""
payments.py — NOWPayments crypto integration + optional Flask webhook server

This module is only used if ENABLE_CRYPTO=true in your .env.
FamPay is fully manual (UTR verified by admin in bot.py), so it needs no API.

NOTE: The webhook server here requires a public HTTPS URL to receive
NOWPayments confirmations. If your host doesn't expose one (some free
tiers don't), you can either:
  1. Use a free Cloudflare Tunnel to expose this bot's webhook port, or
  2. Skip crypto entirely (set ENABLE_CRYPTO=false) and only use FamPay.
"""

import os
import hmac
import hashlib
import asyncio
import logging
import threading

import requests
from flask import Flask, request, jsonify

import db

logger = logging.getLogger(__name__)

NOWPAYMENTS_API_KEY    = os.getenv("NOWPAYMENTS_API_KEY", "")
NOWPAYMENTS_IPN_SECRET = os.getenv("NOWPAYMENTS_IPN_SECRET", "")
BOT_PUBLIC_URL          = os.getenv("BOT_PUBLIC_URL", "")

flask_app = Flask(__name__)

_app = None
_payment_success_callback = None


def set_app(app, callback):
    global _app, _payment_success_callback
    _app = app
    _payment_success_callback = callback


# ─────────────────────────────────────────────
#  Create NOWPayments invoice
# ─────────────────────────────────────────────
def create_crypto_invoice(amount_usdt: float, user_id: int, plan_key: str) -> dict:
    resp = requests.post(
        "https://api.nowpayments.io/v1/invoice",
        headers={"x-api-key": NOWPAYMENTS_API_KEY},
        json={
            "price_amount":      amount_usdt,
            "price_currency":    "usd",
            "pay_currency":      "usdttrc20",
            "order_id":          f"{user_id}:{plan_key}",
            "order_description": f"Telegram premium - {plan_key}",
            "ipn_callback_url":  f"{BOT_PUBLIC_URL}/webhook/crypto",
            "success_url":       f"https://t.me/{os.getenv('BOT_USERNAME', '')}",
        },
        timeout=10
    )
    resp.raise_for_status()
    return resp.json()


# ─────────────────────────────────────────────
#  NOWPayments IPN webhook
# ─────────────────────────────────────────────
@flask_app.route("/webhook/crypto", methods=["POST"])
def crypto_webhook():
    sig  = request.headers.get("x-nowpayments-sig", "")
    body = request.get_data(as_text=True)

    expected = hmac.new(
        NOWPAYMENTS_IPN_SECRET.encode(),
        body.encode(),
        hashlib.sha512
    ).hexdigest()

    if not hmac.compare_digest(expected, sig):
        logger.warning("Invalid NOWPayments IPN signature — rejected")
        return jsonify({"error": "bad signature"}), 400

    data   = request.json
    status = data.get("payment_status")

    if status == "finished":
        order_id = data.get("order_id", "")
        try:
            user_id_str, plan_key = order_id.split(":")
            user_id = int(user_id_str)
        except (ValueError, AttributeError):
            logger.error(f"Bad order_id format: {order_id}")
            return jsonify({"error": "bad order_id"}), 400

        amount = float(data.get("actually_paid", 0))
        ref    = str(data.get("payment_id", ""))

        db.log_payment(user_id, plan_key, "crypto", amount, ref)

        if _app and _payment_success_callback:
            asyncio.run_coroutine_threadsafe(
                _payment_success_callback(_app, user_id, plan_key),
                _app.loop
            )

    return jsonify({"status": "ok"})


@flask_app.route("/")
@flask_app.route("/health")
def health():
    return jsonify({"status": "running"})


def start_webhook_server(port: int = 5000):
    def _run():
        flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    logger.info(f"Crypto webhook server running on port {port}")
