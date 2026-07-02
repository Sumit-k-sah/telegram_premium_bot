"""
payments.py — NOWPayments (crypto) integration
Only used when ENABLE_CRYPTO=true
"""

import os, hmac, hashlib, asyncio, logging, threading
import requests
from flask import Flask, request, jsonify
import db

logger    = logging.getLogger(__name__)
flask_app = Flask(__name__)

NOWPAYMENTS_API_KEY    = os.getenv("NOWPAYMENTS_API_KEY", "")
NOWPAYMENTS_IPN_SECRET = os.getenv("NOWPAYMENTS_IPN_SECRET", "")
BOT_PUBLIC_URL          = os.getenv("BOT_PUBLIC_URL", "")

_app = None
_callback = None

def set_app(app, callback):
    global _app, _callback
    _app = app
    _callback = callback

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
            "success_url":       f"https://t.me/{os.getenv('BOT_USERNAME','')}",
        },
        timeout=10
    )
    resp.raise_for_status()
    return resp.json()

@flask_app.route("/webhook/crypto", methods=["POST"])
def crypto_webhook():
    sig  = request.headers.get("x-nowpayments-sig", "")
    body = request.get_data(as_text=True)
    expected = hmac.new(NOWPAYMENTS_IPN_SECRET.encode(), body.encode(), hashlib.sha512).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return jsonify({"error": "bad signature"}), 400
    data   = request.json
    status = data.get("payment_status")
    if status == "finished":
        order_id = data.get("order_id", "")
        try:
            uid_str, plan_key = order_id.split(":")
            user_id = int(uid_str)
        except (ValueError, AttributeError):
            return jsonify({"error": "bad order_id"}), 400
        db.log_payment(user_id, plan_key, "crypto", float(data.get("actually_paid", 0)), str(data.get("payment_id","")))
        if _app and _callback:
            asyncio.run_coroutine_threadsafe(_callback(_app, user_id, plan_key), _app.loop)
    return jsonify({"status": "ok"})

@flask_app.route("/")
@flask_app.route("/health")
def health():
    return jsonify({"status": "running"})

def start_webhook_server(port: int = 5000):
    t = threading.Thread(
        target=lambda: flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False),
        daemon=True
    )
    t.start()
    logger.info(f"Crypto webhook server on port {port}")