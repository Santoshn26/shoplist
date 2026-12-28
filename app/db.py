"""SQLite persistence layer for ShopList (WAL mode, zero external ORM)."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.starter_catalog import STARTER_ITEMS

CATEGORIES = ("Kitchen", "Groceries", "Toiletries", "Household", "Other")
CATEGORY_MAP = {c.lower(): c for c in CATEGORIES}

DEFAULT_FREE_DELIVERY = int(os.environ.get("DEFAULT_FREE_DELIVERY", "299") or "299")


def get_db_path() -> str:
    return os.environ.get("DB_PATH", "/data/shoplist.db")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_name(value: str) -> str:
    return " ".join(value.strip().lower().split())


def normalize_category(value: str | None) -> str:
    if not value:
        return "Other"
    return CATEGORY_MAP.get(value.strip().lower(), "Other")


def normalize_urgency(value: str | None) -> str:
    if not value:
        return "wait"
    v = value.strip().lower()
    if v in ("now", "urgent", "high", "asap", "1", "true"):
        return "now"
    return "wait"


def get_conn() -> sqlite3.Connection:
    db_path = get_db_path()
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    now = utc_now_iso()
    with db_session() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                quantity TEXT,
                approx_price REAL,
                urgency TEXT NOT NULL DEFAULT 'wait',
                bought INTEGER NOT NULL DEFAULT 0,
                bought_at TEXT,
                added_by TEXT NOT NULL DEFAULT 'web',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_items_bought_urgency
                ON items (bought, urgency, created_at DESC);

            CREATE TABLE IF NOT EXISTS staples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                quantity TEXT,
                approx_price REAL,
                urgency TEXT NOT NULL DEFAULT 'wait',
                times_added INTEGER NOT NULL DEFAULT 1,
                last_added_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_staples_name_nocase
                ON staples (lower(trim(name)));

            CREATE TABLE IF NOT EXISTS item_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norm_name TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                quantity TEXT,
                last_price REAL,
                buy_count INTEGER NOT NULL DEFAULT 0,
                last_added_at TEXT,
                last_bought_at TEXT
            );

            CREATE TABLE IF NOT EXISTS catalog (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norm_name TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                default_qty TEXT,
                aliases_json TEXT NOT NULL DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                item_count INTEGER NOT NULL DEFAULT 0,
                priced_count INTEGER NOT NULL DEFAULT 0,
                unpriced_count INTEGER NOT NULL DEFAULT 0,
                total_amount REAL NOT NULL DEFAULT 0,
                is_incomplete INTEGER NOT NULL DEFAULT 0,
                created_by TEXT NOT NULL DEFAULT 'web',
                completed_by TEXT,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_orders_status_created
                ON orders (status, created_at DESC);

            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Other',
                quantity TEXT,
                approx_price REAL,
                urgency TEXT NOT NULL DEFAULT 'wait',
                added_by TEXT NOT NULL DEFAULT 'web',
                FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_order_items_order_id
                ON order_items (order_id);
            """
        )

        conn.execute(
            """
            INSERT OR IGNORE INTO settings (key, value, updated_at)
            VALUES ('free_delivery_threshold', ?, ?)
            """,
            (str(DEFAULT_FREE_DELIVERY), now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO meta (key, value)
            VALUES ('data_version', '1')
            """
        )

        # Idempotently seed the 100-item Indian starter catalog (without prices)
        for name, category, default_qty, aliases in STARTER_ITEMS:
            conn.execute(
                """
                INSERT OR IGNORE INTO catalog (norm_name, name, category, default_qty, aliases_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (normalize_name(name), name, category, default_qty, json.dumps(aliases)),
            )


def bump_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = 'data_version'").fetchone()
    current = int(row["value"]) if row else 0
    nxt = current + 1
    conn.execute(
        """
        INSERT INTO meta (key, value) VALUES ('data_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(nxt),),
    )
    return nxt


def get_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = 'data_version'").fetchone()
    return int(row["value"]) if row else 1


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    if "bought" in d:
        d["bought"] = bool(d["bought"])
    return d


def get_free_delivery_threshold(conn: sqlite3.Connection) -> float:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'free_delivery_threshold'"
    ).fetchone()
    if row is None:
        return float(DEFAULT_FREE_DELIVERY)
    try:
        val = float(row["value"])
        return val if val >= 0 else float(DEFAULT_FREE_DELIVERY)
    except (TypeError, ValueError):
        return float(DEFAULT_FREE_DELIVERY)


def resolve_remembered_defaults(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    """Look up remembered category/quantity/price from staples, memory, and catalog."""
    norm = normalize_name(name)
    defaults: dict[str, Any] = {
        "name": " ".join(name.strip().split()),
        "category": None,
        "quantity": None,
        "approx_price": None,
        "urgency": None,
    }

    staple = conn.execute(
        "SELECT name, category, quantity, approx_price, urgency FROM staples WHERE lower(trim(name)) = ?",
        (norm,),
    ).fetchone()
    if staple:
        defaults["category"] = staple["category"]
        defaults["quantity"] = staple["quantity"]
        defaults["approx_price"] = staple["approx_price"]
        defaults["urgency"] = staple["urgency"]

    mem = conn.execute(
        "SELECT name, category, quantity, last_price FROM item_memory WHERE norm_name = ?",
        (norm,),
    ).fetchone()
    if mem:
        if not defaults["category"]:
            defaults["category"] = mem["category"]
        if not defaults["quantity"]:
            defaults["quantity"] = mem["quantity"]
        if defaults["approx_price"] is None:
            defaults["approx_price"] = mem["last_price"]

    # Match catalog by exact name or alias
    cat = conn.execute(
        "SELECT name, category, default_qty FROM catalog WHERE norm_name = ?",
        (norm,),
    ).fetchone()
    if cat is None:
        for row in conn.execute("SELECT name, category, default_qty, aliases_json FROM catalog").fetchall():
            aliases = [normalize_name(a) for a in json.loads(row["aliases_json"] or "[]")]
            if norm in aliases:
                cat = row
                break
    if cat:
        if not defaults["category"]:
            defaults["category"] = cat["category"]
        if not defaults["quantity"]:
            defaults["quantity"] = cat["default_qty"]

    return defaults


def record_memory(
    conn: sqlite3.Connection,
    *,
    name: str,
    category: str,
    quantity: str | None,
    approx_price: float | None,
    bought_increment: int = 0,
    is_add: bool = False,
) -> None:
    norm = normalize_name(name)
    if not norm:
        return
    now = utc_now_iso()
    existing = conn.execute("SELECT * FROM item_memory WHERE norm_name = ?", (norm,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE item_memory
            SET name = ?,
                category = ?,
                quantity = COALESCE(?, quantity),
                last_price = COALESCE(?, last_price),
                buy_count = buy_count + ?,
                last_added_at = CASE WHEN ? THEN ? ELSE last_added_at END,
                last_bought_at = CASE WHEN ? > 0 THEN ? ELSE last_bought_at END
            WHERE norm_name = ?
            """,
            (
                name,
                category if category != "Other" or existing["category"] == "Other" else existing["category"],
                quantity,
                approx_price,
                bought_increment,
                1 if is_add else 0,
                now,
                bought_increment,
                now,
                norm,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO item_memory (norm_name, name, category, quantity, last_price, buy_count, last_added_at, last_bought_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                norm,
                name,
                category,
                quantity,
                approx_price,
                bought_increment,
                now if is_add else None,
                now if bought_increment > 0 else None,
            ),
        )
