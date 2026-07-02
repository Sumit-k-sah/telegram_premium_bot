"""
db.py — SQLite database layer
Tables: users, members, pending_payments, payments, blacklist, settings, trials
"""

import sqlite3
from datetime import datetime

DB_PATH = "members.db"


def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")   # better concurrency
    return con


def init():
    with _conn() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id    INTEGER PRIMARY KEY,
            name       TEXT,
            username   TEXT,
            joined_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS members (
            user_id    INTEGER PRIMARY KEY,
            plan       TEXT,
            expiry     TEXT,               -- NULL = lifetime
            active     INTEGER DEFAULT 1,
            source     TEXT DEFAULT 'payment',   -- payment | trial | manual
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS pending_payments (
            user_id      INTEGER PRIMARY KEY,
            plan         TEXT,
            utr          TEXT,
            submitted_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS payments (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER,
            plan       TEXT,
            method     TEXT,
            amount     REAL,
            reference  TEXT,
            paid_at    TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS blacklist (
            user_id    INTEGER PRIMARY KEY,
            reason     TEXT,
            added_at   TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS reminder_sent (
            user_id INTEGER PRIMARY KEY,
            sent_at TEXT
        );
        """)

        # Seed default settings
        defaults = {
            "welcome_message": "🎉 Welcome to Premium! You now have access to all exclusive groups and channels.",
            "expiry_message":  "⏰ Your premium membership has expired. Use /start to renew and get back in!",
            "reminder_days":   "3",
            "trial_days":      "3",
            "support_username": "",
        }
        for k, v in defaults.items():
            con.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )


# ── Settings ───────────────────────────────────
def get_setting(key: str, default: str = "") -> str:
    with _conn() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str):
    with _conn() as con:
        con.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value)
        )


# ── Users ──────────────────────────────────────
def upsert_user(user_id: int, name: str, username: str):
    with _conn() as con:
        con.execute("""
            INSERT INTO users (user_id, name, username)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE
            SET name=excluded.name, username=excluded.username
        """, (user_id, name, username))


def get_user(user_id: int):
    with _conn() as con:
        row = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return dict(row) if row else None


def search_user(query: str):
    """Search by username or user_id."""
    with _conn() as con:
        rows = con.execute("""
            SELECT u.*, m.plan, m.expiry, m.active
            FROM users u
            LEFT JOIN members m ON u.user_id = m.user_id
            WHERE u.username LIKE ? OR CAST(u.user_id AS TEXT) = ?
            LIMIT 5
        """, (f"%{query}%", query)).fetchall()
        return [dict(r) for r in rows]


# ── Members ────────────────────────────────────
def get_member(user_id: int):
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM members WHERE user_id=? AND active=1", (user_id,)
        ).fetchone()
        return dict(row) if row else None


def activate_member(user_id: int, plan: str, expiry, source: str = "payment"):
    with _conn() as con:
        con.execute("""
            INSERT INTO members (user_id, plan, expiry, active, source, updated_at)
            VALUES (?, ?, ?, 1, ?, datetime('now'))
            ON CONFLICT(user_id) DO UPDATE
            SET plan=excluded.plan, expiry=excluded.expiry,
                active=1, source=excluded.source, updated_at=datetime('now')
        """, (user_id, plan, expiry, source))


def deactivate_member(user_id: int):
    with _conn() as con:
        con.execute(
            "UPDATE members SET active=0, updated_at=datetime('now') WHERE user_id=?",
            (user_id,)
        )


def extend_member(user_id: int, extra_days: int):
    """Extend existing expiry by N days. If lifetime, do nothing."""
    member = get_member(user_id)
    if not member:
        return False
    if member["expiry"] is None:
        return True  # lifetime, nothing to extend
    from datetime import timedelta
    base = max(datetime.fromisoformat(member["expiry"]), datetime.now())
    new_expiry = (base + timedelta(days=extra_days)).isoformat()
    with _conn() as con:
        con.execute(
            "UPDATE members SET expiry=?, updated_at=datetime('now') WHERE user_id=?",
            (new_expiry, user_id)
        )
    return True


def get_expired_members():
    now = datetime.now().isoformat()
    with _conn() as con:
        rows = con.execute("""
            SELECT * FROM members
            WHERE active=1 AND expiry IS NOT NULL AND expiry < ?
        """, (now,)).fetchall()
        return [dict(r) for r in rows]


def get_expiring_soon(days: int = 3):
    """Members expiring within N days (for reminders)."""
    from datetime import timedelta
    now   = datetime.now()
    limit = (now + timedelta(days=days)).isoformat()
    with _conn() as con:
        rows = con.execute("""
            SELECT m.*, u.username, u.name
            FROM members m
            LEFT JOIN users u ON m.user_id = u.user_id
            WHERE m.active=1 AND m.expiry IS NOT NULL
              AND m.expiry > ? AND m.expiry < ?
        """, (now.isoformat(), limit)).fetchall()
        return [dict(r) for r in rows]


def get_all_members():
    with _conn() as con:
        rows = con.execute("""
            SELECT m.*, u.username, u.name
            FROM members m
            LEFT JOIN users u ON m.user_id = u.user_id
            WHERE m.active=1
            ORDER BY m.created_at DESC
        """).fetchall()
        return [dict(r) for r in rows]


def count_members():
    with _conn() as con:
        return con.execute("SELECT COUNT(*) FROM members WHERE active=1").fetchone()[0]


# ── Pending payments ────────────────────────────
def save_pending_payment(user_id: int, plan: str, utr: str):
    with _conn() as con:
        con.execute("""
            INSERT INTO pending_payments (user_id, plan, utr)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE
            SET plan=excluded.plan, utr=excluded.utr, submitted_at=datetime('now')
        """, (user_id, plan, utr))


def get_pending_payment(user_id: int):
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM pending_payments WHERE user_id=?", (user_id,)
        ).fetchone()
        return dict(row) if row else None


def clear_pending_payment(user_id: int):
    with _conn() as con:
        con.execute("DELETE FROM pending_payments WHERE user_id=?", (user_id,))


def get_all_pending():
    with _conn() as con:
        rows = con.execute("""
            SELECT p.*, u.username, u.name
            FROM pending_payments p
            LEFT JOIN users u ON p.user_id = u.user_id
            ORDER BY p.submitted_at ASC
        """).fetchall()
        return [dict(r) for r in rows]


def count_pending():
    with _conn() as con:
        return con.execute("SELECT COUNT(*) FROM pending_payments").fetchone()[0]


# ── Blacklist ───────────────────────────────────
def blacklist_add(user_id: int, reason: str = ""):
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO blacklist (user_id, reason) VALUES (?, ?)",
            (user_id, reason)
        )


def blacklist_remove(user_id: int):
    with _conn() as con:
        con.execute("DELETE FROM blacklist WHERE user_id=?", (user_id,))


def is_blacklisted(user_id: int) -> bool:
    with _conn() as con:
        row = con.execute(
            "SELECT 1 FROM blacklist WHERE user_id=?", (user_id,)
        ).fetchone()
        return row is not None


def get_blacklist():
    with _conn() as con:
        rows = con.execute("""
            SELECT b.*, u.username, u.name
            FROM blacklist b
            LEFT JOIN users u ON b.user_id = u.user_id
            ORDER BY b.added_at DESC
        """).fetchall()
        return [dict(r) for r in rows]


# ── Payments ────────────────────────────────────
def log_payment(user_id: int, plan: str, method: str, amount: float, reference: str):
    with _conn() as con:
        con.execute("""
            INSERT INTO payments (user_id, plan, method, amount, reference)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, plan, method, amount, reference))


def get_revenue_stats():
    with _conn() as con:
        total = con.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE method='fampay'"
        ).fetchone()[0]
        monthly = con.execute("""
            SELECT COALESCE(SUM(amount), 0) FROM payments
            WHERE method='fampay'
              AND paid_at >= datetime('now', '-30 days')
        """).fetchone()[0]
        total_tx = con.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
        return {"total": total, "monthly": monthly, "transactions": total_tx}


def get_recent_payments(limit: int = 10):
    with _conn() as con:
        rows = con.execute("""
            SELECT p.*, u.username, u.name
            FROM payments p
            LEFT JOIN users u ON p.user_id = u.user_id
            ORDER BY p.paid_at DESC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


# ── Expiry reminder tracking ────────────────────
def mark_reminder_sent(user_id: int):
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO reminder_sent (user_id, sent_at) VALUES (?, datetime('now'))",
            (user_id,)
        )


def was_reminder_sent(user_id: int) -> bool:
    member = get_member(user_id)
    if not member:
        return True
    with _conn() as con:
        row = con.execute(
            "SELECT sent_at FROM reminder_sent WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row:
            return False
        # If reminder was sent but member renewed since, reset
        sent_at = datetime.fromisoformat(row["sent_at"])
        updated_at = datetime.fromisoformat(member["updated_at"])
        return sent_at > updated_at


def clear_reminder(user_id: int):
    with _conn() as con:
        con.execute("DELETE FROM reminder_sent WHERE user_id=?", (user_id,))