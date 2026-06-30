"""
db.py — SQLite database for membership management
Tables: users, members, pending_payments, payments
"""

import sqlite3
from datetime import datetime

DB_PATH = "members.db"


def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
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
            expiry     TEXT,
            active     INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now'))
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
        """)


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


# ── Members ────────────────────────────────────
def get_member(user_id: int):
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM members WHERE user_id=? AND active=1", (user_id,)
        ).fetchone()
        return dict(row) if row else None


def activate_member(user_id: int, plan: str, expiry):
    with _conn() as con:
        con.execute("""
            INSERT INTO members (user_id, plan, expiry, active)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id) DO UPDATE
            SET plan=excluded.plan, expiry=excluded.expiry, active=1
        """, (user_id, plan, expiry))


def deactivate_member(user_id: int):
    with _conn() as con:
        con.execute("UPDATE members SET active=0 WHERE user_id=?", (user_id,))


def get_expired_members():
    now = datetime.now().isoformat()
    with _conn() as con:
        rows = con.execute("""
            SELECT * FROM members
            WHERE active=1 AND expiry IS NOT NULL AND expiry < ?
        """, (now,)).fetchall()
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


# ── Pending payments (FamPay UTR) ──────────────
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


# ── Payment log ────────────────────────────────
def log_payment(user_id: int, plan: str, method: str, amount: float, reference: str):
    with _conn() as con:
        con.execute("""
            INSERT INTO payments (user_id, plan, method, amount, reference)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, plan, method, amount, reference))
