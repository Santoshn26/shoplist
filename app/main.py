"""FastAPI server for the shared Mission Control shopping list PWA."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.calculations import compute_list_stats, compute_order_summary, compute_topup
from app.db import (
    CATEGORIES,
    bump_version,
    db_session,
    get_free_delivery_threshold,
    get_version,
    init_db,
    normalize_category,
    normalize_name,
    normalize_urgency,
    record_memory,
    resolve_remembered_defaults,
    row_to_dict,
    utc_now_iso,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

COOKIE_NAME = "shoplist_session"
COOKIE_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days on mobile
SESSION_SECRET = os.environ.get("SESSION_SECRET", "") or secrets.token_hex(32)

# Simple in-memory rate limit for login attempts (per client IP)
_login_attempts: dict[str, list[float]] = defaultdict(list)
MAX_LOGIN_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 60


def _get_cookie_secure() -> bool:
    return os.environ.get("COOKIE_SECURE", "false").lower() == "true"


def _get_api_token() -> str:
    return os.environ.get("API_TOKEN", "")


def _get_configured_users() -> dict[str, str]:
    """Return {username: password} from WEB_USERS or WEB_USER/WEB_PASSWORD."""
    multi = os.environ.get("WEB_USERS", "").strip()
    users: dict[str, str] = {}
    if multi:
        for pair in multi.split(","):
            if ":" in pair:
                u, p = pair.split(":", 1)
                if u.strip() and p:
                    users[u.strip()] = p
        if users:
            return users
    single_user = os.environ.get("WEB_USER", "admin").strip() or "admin"
    single_pass = os.environ.get("WEB_PASSWORD", "")
    if single_pass:
        users[single_user] = single_pass
    return users


def _const_eq(a: str, b: str) -> bool:
    """Constant-time equality via SHA-256 digests (avoids length leakage)."""
    da = hashlib.sha256(a.encode("utf-8")).digest()
    db = hashlib.sha256(b.encode("utf-8")).digest()
    return hmac.compare_digest(da, db)


def _sign_session(username: str) -> str:
    payload = {
        "u": username,
        "exp": int(time.time()) + COOKIE_TTL_SECONDS,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=")
    sig = hmac.new(SESSION_SECRET.encode("utf-8"), raw, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")
    return f"{raw.decode()}.{sig_b64.decode()}"


def _verify_session(cookie_val: str | None) -> str | None:
    if not cookie_val or "." not in cookie_val:
        return None
    try:
        raw_s, sig_s = cookie_val.split(".", 1)
        expected = hmac.new(SESSION_SECRET.encode("utf-8"), raw_s.encode(), hashlib.sha256).digest()
        expected_b64 = base64.urlsafe_b64encode(expected).rstrip(b"=").decode()
        if not hmac.compare_digest(sig_s, expected_b64):
            return None
        padded = raw_s + "=" * (-len(raw_s) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return str(payload.get("u", "")) or None
    except Exception:
        return None


def _extract_api_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    x_key = request.headers.get("x-api-key")
    if x_key:
        return x_key.strip()
    return None


def _is_valid_api_token(token: str | None) -> bool:
    api_token = _get_api_token()
    if not api_token or not token:
        return False
    return _const_eq(token, api_token)


def require_session(request: Request) -> str:
    user = _verify_session(request.cookies.get(COOKIE_NAME))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Login required")
    return user


def require_session_or_token(request: Request) -> str:
    token = _extract_api_token(request)
    if _is_valid_api_token(token):
        return "Shortcut"
    user = _verify_session(request.cookies.get(COOKIE_NAME))
    if user:
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required (session cookie or valid API token)",
    )


def _check_login_rate_limit(client_ip: str) -> None:
    now = time.time()
    recent = [t for t in _login_attempts[client_ip] if now - t < LOGIN_WINDOW_SECONDS]
    _login_attempts[client_ip] = recent
    if len(recent) >= MAX_LOGIN_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please wait a minute.",
        )


def _clean_price(value: float | int | str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = round(float(value), 2)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Price must be a valid number")
    if num < 0 or num > 1_000_000:
        raise HTTPException(status_code=422, detail="Price out of range")
    return num


def _clean_text(value: str | None, max_len: int = 120) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        return None
    return cleaned[:max_len]


def _resolve_actor(body_added_by: str | None, request: Request, fallback: str) -> str:
    label = _clean_text(body_added_by, 32) or _clean_text(request.headers.get("x-user-label"), 32)
    return label or fallback


def _split_multi_names(raw: str) -> list[str]:
    """Split comma-separated input into unique clean item names preserving order."""
    parts: list[str] = []
    seen: set[str] = set()
    for chunk in raw.split(","):
        cleaned = _clean_text(chunk, 120)
        if not cleaned:
            continue
        norm = normalize_name(cleaned)
        if norm not in seen:
            seen.add(norm)
            parts.append(cleaned)
    return parts


# ── Pydantic Models ──────────────────────────────────────────────────

class LoginBody(BaseModel):
    username: str
    password: str


class ItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=600)
    category: str | None = None
    quantity: str | None = None
    approx_price: float | int | str | None = None
    urgency: str | None = None
    added_by: str | None = None
    allow_duplicate: bool = False
    save_as_staple: bool = False


class ItemUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    quantity: str | None = None
    approx_price: float | int | str | None = None
    urgency: str | None = None
    bought: bool | None = None


class BulkBoughtBody(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=100)
    bought: bool = True


class StapleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    category: str | None = None
    quantity: str | None = None
    approx_price: float | int | str | None = None
    urgency: str | None = None


class SettingsUpdate(BaseModel):
    free_delivery_threshold: float = Field(..., ge=0, le=100000)


class OrderCreateBody(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    item_ids: list[int] | None = None
    status: str = "pending"
    mark_bought: bool = True


class OrderUpdateBody(BaseModel):
    status: str | None = None
    title: str | None = Field(default=None, max_length=80)


# ── App Lifecycle ────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="ShopList", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


# ── Health & Auth ────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/version")
def data_version(_: str = Depends(require_session)):
    with db_session() as conn:
        return {"version": get_version(conn)}


@app.get("/api/me")
def get_me(request: Request):
    user = _verify_session(request.cookies.get(COOKIE_NAME))
    if not user:
        return {"authenticated": False, "categories": list(CATEGORIES)}
    return {"authenticated": True, "username": user, "categories": list(CATEGORIES)}


@app.post("/api/login")
def login(body: LoginBody, request: Request, response: Response):
    users = _get_configured_users()
    if not users:
        raise HTTPException(status_code=500, detail="Server credentials are not configured")
    client_ip = request.client.host if request.client else "unknown"
    _check_login_rate_limit(client_ip)

    username = body.username.strip()
    matched_user = None
    for cfg_user, cfg_pass in users.items():
        if _const_eq(username, cfg_user) and _const_eq(body.password, cfg_pass):
            matched_user = cfg_user
            break

    if not matched_user:
        _login_attempts[client_ip].append(time.time())
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    _login_attempts.pop(client_ip, None)
    token = _sign_session(matched_user)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=COOKIE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_get_cookie_secure(),
        path="/",
    )
    return {"ok": True, "username": matched_user}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(key=COOKIE_NAME, path="/")
    return {"ok": True}


# ── Helpers for Items & Staples ──────────────────────────────────────

def _upsert_staple(
    conn,
    *,
    name: str,
    category: str,
    quantity: str | None,
    approx_price: float | None,
    urgency: str,
    bump_count: bool = False,
) -> dict[str, Any]:
    now = utc_now_iso()
    existing = conn.execute(
        "SELECT * FROM staples WHERE lower(trim(name)) = lower(trim(?))",
        (name,),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE staples
            SET category = ?,
                quantity = COALESCE(?, quantity),
                approx_price = COALESCE(?, approx_price),
                urgency = ?,
                times_added = times_added + ?,
                last_added_at = ?
            WHERE id = ?
            """,
            (category, quantity, approx_price, urgency, 1 if bump_count else 0, now, existing["id"]),
        )
        row = conn.execute("SELECT * FROM staples WHERE id = ?", (existing["id"],)).fetchone()
        return row_to_dict(row)

    cur = conn.execute(
        """
        INSERT INTO staples (name, category, quantity, approx_price, urgency, times_added, last_added_at, created_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (name, category, quantity, approx_price, urgency, now, now),
    )
    row = conn.execute("SELECT * FROM staples WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_dict(row)


def _insert_or_bump_item(
    conn,
    *,
    name: str,
    category: str | None,
    quantity: str | None,
    approx_price: float | None,
    urgency: str | None,
    added_by: str,
    allow_duplicate: bool = False,
    save_as_staple: bool = False,
) -> tuple[dict[str, Any], bool]:
    now = utc_now_iso()
    defaults = resolve_remembered_defaults(conn, name)

    final_category = normalize_category(category) if category and category.strip() else normalize_category(defaults["category"])
    final_qty = quantity if quantity is not None else defaults["quantity"]
    final_price = approx_price if approx_price is not None else defaults["approx_price"]
    final_urgency = normalize_urgency(urgency) if urgency and urgency.strip() else normalize_urgency(defaults["urgency"])

    if not allow_duplicate:
        existing = conn.execute(
            """
            SELECT * FROM items
            WHERE bought = 0 AND lower(trim(name)) = lower(trim(?))
            ORDER BY id DESC LIMIT 1
            """,
            (name,),
        ).fetchone()
        if existing:
            updates: dict[str, Any] = {}
            if final_urgency == "now" and existing["urgency"] != "now":
                updates["urgency"] = "now"
            if final_qty and not existing["quantity"]:
                updates["quantity"] = final_qty
            if final_price is not None and existing["approx_price"] is None:
                updates["approx_price"] = final_price
            if final_category != "Other" and existing["category"] == "Other":
                updates["category"] = final_category
            if updates:
                updates["updated_at"] = now
                set_clause = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE items SET {set_clause} WHERE id = ?",
                    (*updates.values(), existing["id"]),
                )
                existing = conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
            return row_to_dict(existing), True

    cur = conn.execute(
        """
        INSERT INTO items (name, category, quantity, approx_price, urgency, bought, added_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (name, final_category, final_qty, final_price, final_urgency, added_by, now, now),
    )
    item_row = conn.execute("SELECT * FROM items WHERE id = ?", (cur.lastrowid,)).fetchone()

    record_memory(
        conn,
        name=name,
        category=final_category,
        quantity=final_qty,
        approx_price=final_price,
        bought_increment=0,
        is_add=True,
    )

    if save_as_staple:
        _upsert_staple(
            conn,
            name=name,
            category=final_category,
            quantity=final_qty,
            approx_price=final_price,
            urgency=final_urgency,
        )

    return row_to_dict(item_row), False


# ── Items Routes ─────────────────────────────────────────────────────

@app.get("/api/items")
def list_items(
    category: str | None = Query(default=None),
    _: str = Depends(require_session),
):
    with db_session() as conn:
        params: list[Any] = []
        cat_filter = ""
        if category and category.lower() != "all":
            cat_filter = "AND category = ?"
            params.append(normalize_category(category))

        active_rows = conn.execute(
            f"""
            SELECT * FROM items
            WHERE bought = 0 {cat_filter}
            ORDER BY CASE WHEN urgency = 'now' THEN 0 ELSE 1 END, id DESC
            """,
            params,
        ).fetchall()

        bought_rows = conn.execute(
            """
            SELECT * FROM items
            WHERE bought = 1
            ORDER BY bought_at DESC, id DESC
            LIMIT 25
            """
        ).fetchall()

        all_active_rows = conn.execute("SELECT * FROM items WHERE bought = 0").fetchall()
        all_active = [row_to_dict(r) for r in all_active_rows]
        threshold = get_free_delivery_threshold(conn)
        stats = compute_list_stats(all_active, threshold)

        return {
            "active": [row_to_dict(r) for r in active_rows],
            "bought": [row_to_dict(r) for r in bought_rows],
            "stats": stats,
            "version": get_version(conn),
            "server_time": utc_now_iso(),
        }


@app.post("/api/items", status_code=status.HTTP_201_CREATED)
def create_item(body: ItemCreate, request: Request, actor: str = Depends(require_session_or_token)):
    names = _split_multi_names(body.name)
    if not names:
        raise HTTPException(status_code=422, detail="Item name is required")

    added_by = _resolve_actor(body.added_by, request, actor)
    explicit_category = body.category if (body.category and body.category.strip()) else None
    explicit_qty = _clean_text(body.quantity, 40) if len(names) == 1 else None
    explicit_price = _clean_price(body.approx_price) if len(names) == 1 else None
    explicit_urgency = body.urgency if (body.urgency and body.urgency.strip()) else None

    added: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []

    with db_session() as conn:
        for nm in names:
            item, already_exists = _insert_or_bump_item(
                conn,
                name=nm,
                category=explicit_category,
                quantity=explicit_qty,
                approx_price=explicit_price,
                urgency=explicit_urgency,
                added_by=added_by,
                allow_duplicate=body.allow_duplicate,
                save_as_staple=body.save_as_staple if len(names) == 1 else False,
            )
            if already_exists:
                duplicates.append(item)
            else:
                added.append(item)
        version = bump_version(conn)

    all_items = added + duplicates
    first = all_items[0]
    code = status.HTTP_201_CREATED if added else status.HTTP_200_OK
    return JSONResponse(
        status_code=code,
        content={
            "item": first,
            "already_exists": len(added) == 0 and len(duplicates) > 0,
            "items": all_items,
            "added": added,
            "duplicates": duplicates,
            "version": version,
        },
    )


@app.post("/api/items/mark-bought")
def bulk_mark_bought(body: BulkBoughtBody, _: str = Depends(require_session)):
    now = utc_now_iso()
    bought_int = 1 if body.bought else 0
    bought_at = now if body.bought else None
    placeholders = ",".join("?" for _ in body.ids)
    with db_session() as conn:
        before_rows = conn.execute(
            f"SELECT * FROM items WHERE id IN ({placeholders})",
            tuple(body.ids),
        ).fetchall()
        conn.execute(
            f"""
            UPDATE items
            SET bought = ?, bought_at = ?, updated_at = ?
            WHERE id IN ({placeholders})
            """,
            (bought_int, bought_at, now, *body.ids),
        )
        if body.bought:
            for r in before_rows:
                if not r["bought"]:
                    record_memory(
                        conn,
                        name=r["name"],
                        category=r["category"],
                        quantity=r["quantity"],
                        approx_price=r["approx_price"],
                        bought_increment=1,
                    )
        rows = conn.execute(
            f"SELECT * FROM items WHERE id IN ({placeholders})",
            tuple(body.ids),
        ).fetchall()
        version = bump_version(conn)
    return {"items": [row_to_dict(r) for r in rows], "version": version}


@app.delete("/api/items/bought")
def clear_bought(_: str = Depends(require_session)):
    with db_session() as conn:
        cur = conn.execute("DELETE FROM items WHERE bought = 1")
        deleted = cur.rowcount
        version = bump_version(conn)
    return {"deleted": deleted, "version": version}


@app.patch("/api/items/{item_id}")
def update_item(item_id: int, body: ItemUpdate, _: str = Depends(require_session)):
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Item not found")

        updates: dict[str, Any] = {}
        fields = body.model_fields_set

        if "name" in fields:
            cleaned = _clean_text(body.name, 120)
            if not cleaned:
                raise HTTPException(status_code=422, detail="Item name cannot be empty")
            updates["name"] = cleaned
        if "category" in fields:
            updates["category"] = normalize_category(body.category)
        if "quantity" in fields:
            updates["quantity"] = _clean_text(body.quantity, 40)
        if "approx_price" in fields:
            updates["approx_price"] = _clean_price(body.approx_price)
        if "urgency" in fields:
            updates["urgency"] = normalize_urgency(body.urgency)

        newly_bought = False
        if "bought" in fields and body.bought is not None:
            newly_bought = bool(body.bought) and not bool(existing["bought"])
            updates["bought"] = 1 if body.bought else 0
            updates["bought_at"] = utc_now_iso() if body.bought else None

        if updates:
            updates["updated_at"] = utc_now_iso()
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE items SET {set_clause} WHERE id = ?",
                (*updates.values(), item_id),
            )

        updated = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        # Update remembered category, quantity, and price on edits or purchases
        if updates:
            record_memory(
                conn,
                name=updated["name"],
                category=updated["category"],
                quantity=updated["quantity"],
                approx_price=updated["approx_price"],
                bought_increment=1 if newly_bought else 0,
            )
            # Keep matching staple metadata fresh when user edits price/qty
            conn.execute(
                """
                UPDATE staples
                SET category = ?,
                    quantity = COALESCE(?, quantity),
                    approx_price = COALESCE(?, approx_price)
                WHERE lower(trim(name)) = lower(trim(?))
                """,
                (updated["category"], updated["quantity"], updated["approx_price"], updated["name"]),
            )
        version = bump_version(conn)
        return {"item": row_to_dict(updated), "version": version}


@app.delete("/api/items/{item_id}")
def delete_item(item_id: int, _: str = Depends(require_session)):
    with db_session() as conn:
        cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Item not found")
        version = bump_version(conn)
    return {"deleted": True, "id": item_id, "version": version}


# ── Local Offline Autocomplete ───────────────────────────────────────

@app.get("/api/autocomplete")
def autocomplete(
    q: str = Query(default="", max_length=120),
    _: str = Depends(require_session),
):
    query = normalize_name(q)
    if not query:
        return {"query": "", "suggestions": []}

    with db_session() as conn:
        active_norms = {
            normalize_name(r["name"])
            for r in conn.execute("SELECT name FROM items WHERE bought = 0").fetchall()
        }
        staple_rows = conn.execute("SELECT * FROM staples").fetchall()
        mem_rows = conn.execute("SELECT * FROM item_memory").fetchall()
        cat_rows = conn.execute("SELECT * FROM catalog").fetchall()

    # Build unified candidates keyed by norm_name
    candidates: dict[str, dict[str, Any]] = {}

    for r in cat_rows:
        norm = r["norm_name"]
        aliases = json.loads(r["aliases_json"] or "[]")
        candidates[norm] = {
            "name": r["name"],
            "norm_name": norm,
            "category": r["category"],
            "quantity": r["default_qty"],
            "approx_price": None,
            "urgency": "wait",
            "is_staple": False,
            "buy_count": 0,
            "recency": "",
            "aliases": aliases,
            "source": "catalog",
        }

    for r in mem_rows:
        norm = r["norm_name"]
        recency = max(r["last_bought_at"] or "", r["last_added_at"] or "")
        if norm in candidates:
            c = candidates[norm]
            c["name"] = r["name"]
            c["category"] = r["category"] or c["category"]
            if r["quantity"]:
                c["quantity"] = r["quantity"]
            if r["last_price"] is not None:
                c["approx_price"] = r["last_price"]
            c["buy_count"] = max(c["buy_count"], int(r["buy_count"] or 0))
            c["recency"] = max(c["recency"], recency)
            c["source"] = "memory"
        else:
            candidates[norm] = {
                "name": r["name"],
                "norm_name": norm,
                "category": r["category"],
                "quantity": r["quantity"],
                "approx_price": r["last_price"],
                "urgency": "wait",
                "is_staple": False,
                "buy_count": int(r["buy_count"] or 0),
                "recency": recency,
                "aliases": [],
                "source": "memory",
            }

    for r in staple_rows:
        norm = normalize_name(r["name"])
        recency = r["last_added_at"] or ""
        if norm in candidates:
            c = candidates[norm]
            c["is_staple"] = True
            c["category"] = r["category"] or c["category"]
            if r["quantity"]:
                c["quantity"] = r["quantity"]
            if r["approx_price"] is not None:
                c["approx_price"] = r["approx_price"]
            c["urgency"] = r["urgency"] or "wait"
            c["buy_count"] = max(c["buy_count"], int(r["times_added"] or 0))
            c["recency"] = max(c["recency"], recency)
            c["source"] = "staple"
        else:
            candidates[norm] = {
                "name": r["name"],
                "norm_name": norm,
                "category": r["category"],
                "quantity": r["quantity"],
                "approx_price": r["approx_price"],
                "urgency": r["urgency"] or "wait",
                "is_staple": True,
                "buy_count": int(r["times_added"] or 0),
                "recency": recency,
                "aliases": [],
                "source": "staple",
            }

    matches: list[tuple[tuple, dict[str, Any]]] = []
    for c in candidates.values():
        norm = c["norm_name"]
        norm_aliases = [normalize_name(a) for a in c["aliases"]]
        matched_alias = None
        match_rank = None

        if norm.startswith(query):
            match_rank = 0
        elif any(a.startswith(query) for a in norm_aliases):
            match_rank = 1
            matched_alias = next(a for a in c["aliases"] if normalize_name(a).startswith(query))
        elif query in norm:
            match_rank = 2
        elif any(query in a for a in norm_aliases):
            match_rank = 3
            matched_alias = next(a for a in c["aliases"] if query in normalize_name(a))

        if match_rank is None:
            continue

        # Sort key: staples first, then frequency, recency, match quality, alpha
        # Note: negate numeric recency/frequency using reverse-friendly tuple
        rec_key = c["recency"] or "0000"
        sort_key = (
            0 if c["is_staple"] else 1,
            -c["buy_count"],
            -int(rec_key[:19].replace("-", "").replace(":", "").replace("T", "") or "0") if rec_key != "0000" else 0,
            match_rank,
            c["name"].lower(),
        )
        matches.append((
            sort_key,
            {
                "name": c["name"],
                "category": c["category"],
                "quantity": c["quantity"],
                "approx_price": c["approx_price"],
                "urgency": c["urgency"],
                "is_staple": c["is_staple"],
                "on_list": norm in active_norms,
                "matched_alias": matched_alias,
                "buy_count": c["buy_count"],
            },
        ))

    matches.sort(key=lambda pair: pair[0])
    return {"query": q, "suggestions": [m[1] for m in matches[:5]]}


# ── Staples ──────────────────────────────────────────────────────────

@app.get("/api/staples")
def list_staples(_: str = Depends(require_session)):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT s.*,
                   EXISTS(
                       SELECT 1 FROM items i
                       WHERE i.bought = 0 AND lower(trim(i.name)) = lower(trim(s.name))
                   ) AS on_list
            FROM staples s
            ORDER BY s.times_added DESC, lower(s.name) ASC
            """
        ).fetchall()
        staples = []
        for r in rows:
            d = dict(r)
            d["on_list"] = bool(d["on_list"])
            staples.append(d)
    return {"staples": staples}


@app.post("/api/staples", status_code=status.HTTP_201_CREATED)
def create_staple(body: StapleCreate, _: str = Depends(require_session)):
    name = _clean_text(body.name, 120)
    if not name:
        raise HTTPException(status_code=422, detail="Staple name is required")
    with db_session() as conn:
        category = normalize_category(body.category)
        qty = _clean_text(body.quantity, 40)
        price = _clean_price(body.approx_price)
        urgency = normalize_urgency(body.urgency)
        staple = _upsert_staple(
            conn,
            name=name,
            category=category,
            quantity=qty,
            approx_price=price,
            urgency=urgency,
            bump_count=False,
        )
        record_memory(conn, name=name, category=category, quantity=qty, approx_price=price)
        version = bump_version(conn)
    return {"staple": staple, "version": version}


@app.post("/api/staples/{staple_id}/add")
def add_from_staple(staple_id: int, request: Request, actor: str = Depends(require_session)):
    added_by = _resolve_actor(None, request, actor)
    with db_session() as conn:
        staple = conn.execute("SELECT * FROM staples WHERE id = ?", (staple_id,)).fetchone()
        if not staple:
            raise HTTPException(status_code=404, detail="Staple not found")

        item, already_exists = _insert_or_bump_item(
            conn,
            name=staple["name"],
            category=staple["category"],
            quantity=staple["quantity"],
            approx_price=staple["approx_price"],
            urgency=staple["urgency"],
            added_by=added_by,
            allow_duplicate=False,
        )
        if not already_exists:
            conn.execute(
                "UPDATE staples SET times_added = times_added + 1, last_added_at = ? WHERE id = ?",
                (utc_now_iso(), staple_id),
            )
        version = bump_version(conn)
    return {"item": item, "already_exists": already_exists, "version": version}


@app.delete("/api/staples/{staple_id}")
def delete_staple(staple_id: int, _: str = Depends(require_session)):
    with db_session() as conn:
        cur = conn.execute("DELETE FROM staples WHERE id = ?", (staple_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Staple not found")
        version = bump_version(conn)
    return {"deleted": True, "id": staple_id, "version": version}


# ── Orders (Pending / Completed Log) ─────────────────────────────────

def _fetch_order_with_items(conn, order_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["is_incomplete"] = bool(d["is_incomplete"])
    item_rows = conn.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC",
        (order_id,),
    ).fetchall()
    d["items"] = [dict(r) for r in item_rows]
    return d


@app.get("/api/orders")
def list_orders(_: str = Depends(require_session)):
    with db_session() as conn:
        order_rows = conn.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT 100"
        ).fetchall()
        pending: list[dict[str, Any]] = []
        completed: list[dict[str, Any]] = []
        for r in order_rows:
            d = dict(r)
            d["is_incomplete"] = bool(d["is_incomplete"])
            item_rows = conn.execute(
                "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC",
                (r["id"],),
            ).fetchall()
            d["items"] = [dict(ir) for ir in item_rows]
            if d["status"] == "completed":
                completed.append(d)
            else:
                pending.append(d)
        return {
            "pending": pending,
            "completed": completed,
            "pending_count": len(pending),
            "completed_count": len(completed),
            "version": get_version(conn),
        }


@app.post("/api/orders", status_code=status.HTTP_201_CREATED)
def create_order(body: OrderCreateBody, request: Request, actor: str = Depends(require_session)):
    order_status = "completed" if body.status.strip().lower() == "completed" else "pending"
    who = _resolve_actor(None, request, actor)
    now = utc_now_iso()

    with db_session() as conn:
        if body.item_ids:
            placeholders = ",".join("?" for _ in body.item_ids)
            item_rows = conn.execute(
                f"SELECT * FROM items WHERE id IN ({placeholders}) ORDER BY CASE WHEN urgency = 'now' THEN 0 ELSE 1 END, id ASC",
                tuple(body.item_ids),
            ).fetchall()
        else:
            item_rows = conn.execute(
                "SELECT * FROM items WHERE bought = 0 ORDER BY CASE WHEN urgency = 'now' THEN 0 ELSE 1 END, id ASC"
            ).fetchall()

        if not item_rows:
            raise HTTPException(status_code=422, detail="No items to include in the order")

        items_list = [dict(r) for r in item_rows]
        summary = compute_order_summary(items_list)
        title = _clean_text(body.title, 80) or f"Order · {now[:10]}"

        cur = conn.execute(
            """
            INSERT INTO orders (
                title, status, item_count, priced_count, unpriced_count,
                total_amount, is_incomplete, created_by, completed_by, created_at, completed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                order_status,
                summary["item_count"],
                summary["priced_count"],
                summary["unpriced_count"],
                summary["total_amount"],
                1 if summary["is_incomplete"] else 0,
                who,
                who if order_status == "completed" else None,
                now,
                now if order_status == "completed" else None,
            ),
        )
        order_id = cur.lastrowid

        for r in item_rows:
            conn.execute(
                """
                INSERT INTO order_items (order_id, name, category, quantity, approx_price, urgency, added_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, r["name"], r["category"], r["quantity"], r["approx_price"], r["urgency"], r["added_by"]),
            )

        if body.mark_bought:
            ids = [r["id"] for r in item_rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE items SET bought = 1, bought_at = ?, updated_at = ? WHERE id IN ({placeholders})",
                (now, now, *ids),
            )
            for r in item_rows:
                if not r["bought"]:
                    record_memory(
                        conn,
                        name=r["name"],
                        category=r["category"],
                        quantity=r["quantity"],
                        approx_price=r["approx_price"],
                        bought_increment=1,
                    )

        version = bump_version(conn)
        order = _fetch_order_with_items(conn, order_id)
    return {"order": order, "version": version}


@app.patch("/api/orders/{order_id}")
def update_order(order_id: int, body: OrderUpdateBody, request: Request, actor: str = Depends(require_session)):
    who = _resolve_actor(None, request, actor)
    now = utc_now_iso()
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Order not found")

        updates: dict[str, Any] = {}
        fields = body.model_fields_set
        if "title" in fields:
            cleaned = _clean_text(body.title, 80)
            if cleaned:
                updates["title"] = cleaned
        if "status" in fields and body.status:
            new_status = "completed" if body.status.strip().lower() == "completed" else "pending"
            updates["status"] = new_status
            if new_status == "completed":
                updates["completed_at"] = now
                updates["completed_by"] = who
            else:
                updates["completed_at"] = None
                updates["completed_by"] = None

        if updates:
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE orders SET {set_clause} WHERE id = ?",
                (*updates.values(), order_id),
            )
        version = bump_version(conn)
        order = _fetch_order_with_items(conn, order_id)
    return {"order": order, "version": version}


@app.post("/api/orders/{order_id}/readd")
def readd_order_items(order_id: int, request: Request, actor: str = Depends(require_session)):
    who = _resolve_actor(None, request, actor)
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Order not found")
        order_items = conn.execute(
            "SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC",
            (order_id,),
        ).fetchall()

        added: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        for oi in order_items:
            item, already = _insert_or_bump_item(
                conn,
                name=oi["name"],
                category=oi["category"],
                quantity=oi["quantity"],
                approx_price=oi["approx_price"],
                urgency=oi["urgency"],
                added_by=who,
                allow_duplicate=False,
            )
            if already:
                duplicates.append(item)
            else:
                added.append(item)
        version = bump_version(conn)
    return {"added": added, "duplicates": duplicates, "version": version}


@app.delete("/api/orders/{order_id}")
def delete_order(order_id: int, _: str = Depends(require_session)):
    with db_session() as conn:
        cur = conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Order not found")
        version = bump_version(conn)
    return {"deleted": True, "id": order_id, "version": version}


# ── Settings, Top-Up & Export ────────────────────────────────────────

@app.get("/api/settings")
def get_settings(_: str = Depends(require_session)):
    with db_session() as conn:
        return {"free_delivery_threshold": get_free_delivery_threshold(conn)}


@app.put("/api/settings")
def update_settings(body: SettingsUpdate, _: str = Depends(require_session)):
    val = round(float(body.free_delivery_threshold), 2)
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES ('free_delivery_threshold', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (str(val), utc_now_iso()),
        )
        version = bump_version(conn)
    return {"free_delivery_threshold": val, "version": version}


@app.get("/api/topup")
def topup_suggestions(
    cart: float = Query(default=0.0, ge=0, le=1_000_000),
    threshold: float | None = Query(default=None, ge=0, le=1_000_000),
    selected: str | None = Query(default=None),
    _: str = Depends(require_session),
):
    selected_ids: set[int] = set()
    if selected:
        for tok in selected.split(","):
            tok = tok.strip()
            if tok.isdigit():
                selected_ids.add(int(tok))

    with db_session() as conn:
        target = round(float(threshold), 2) if threshold is not None else get_free_delivery_threshold(conn)
        rows = conn.execute("SELECT * FROM items WHERE bought = 0").fetchall()

    items = [row_to_dict(r) for r in rows]
    return compute_topup(items, cart=cart, threshold=target, selected_ids=selected_ids)


@app.get("/api/export")
def export_text(_: str = Depends(require_session)):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM items
            WHERE bought = 0
            ORDER BY CASE WHEN urgency = 'now' THEN 0 ELSE 1 END, category ASC, name ASC
            """
        ).fetchall()

    now_items = [r for r in rows if r["urgency"] == "now"]
    wait_items = [r for r in rows if r["urgency"] != "now"]

    def fmt(r) -> str:
        parts = [f"- {r['name']}"]
        if r["quantity"]:
            parts.append(f"({r['quantity']})")
        if r["approx_price"] is not None:
            p = int(r["approx_price"]) if float(r["approx_price"]).is_integer() else r["approx_price"]
            parts.append(f"~₹{p}")
        else:
            parts.append("(no price)")
        return " ".join(parts)

    lines = ["Shopping List"]
    if now_items:
        lines.append("\nNOW:")
        lines.extend(fmt(r) for r in now_items)
    if wait_items:
        lines.append("\nCan wait:")
        lines.extend(fmt(r) for r in wait_items)
    if not rows:
        lines.append("\n(List is empty)")

    return PlainTextResponse("\n".join(lines))


# ── Static & PWA Routes ──────────────────────────────────────────────

@app.get("/manifest.json")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/")
def index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache"},
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
