# ShopList

A lightweight, self-hosted, mobile-first shared shopping list web app for iPhone — built with **FastAPI**, **SQLite**, and **plain HTML/CSS/JS** with zero external APIs or CDNs.

## Screenshots (Demo Data)

<p align="center">
  <img src="docs/screenshots/demo-list.svg" alt="ShopList main list screen (demo data)" width="300" />
  &nbsp;&nbsp;
  <img src="docs/screenshots/demo-topup.svg" alt="ShopList Top Up screen (demo data)" width="300" />
</p>

## Features

- **Add items in under 5 seconds:** only the item name is required. Supports **comma-separated multi-add** (e.g. `Milk, Dhania, AA Batteries`) in both the web app and the iPhone Shortcut.
- **Offline Indian autocomplete + aliases:** after 1–2 letters, displays up to 5 suggestions above the mobile keyboard (and works on the text after the last comma during multi-add). Includes a 100-item starter catalog (no prices) across Kitchen, Groceries, Toiletries, and Household with Hinglish/regional aliases (`dhania` → Coriander, `atta` → Wheat Flour, `pyaz` → Onion, etc.).
- **Smart memory & ranking:** remembers category, quantity, and last price; ranks suggestions **staples first**, then buy frequency and recency; marks active items **`Already added`**.
- **Exact calculated totals & `no price` honesty:** every count, rupee total, gap, and progress bar is computed from item data in `app/calculations.py`. Items without a price always show **`no price`** (never `₹0`), and estimates explicitly show when incomplete.
- **Tap to mark bought + Undo:** optimistic toggle with Undo toast and collapsible **Recently Bought** drawer with 1-tap Re-add and Clear All.
- **Staples:** frequent items sorted by usage with 1-tap re-add.
- **Top Up view:** enter your cart value to see how much is left for free delivery (default `₹299`, editable with presets `₹199 / ₹299 / ₹499 / ₹999`), ranked **Now first** then best-fit items, with live projection and 1-tap bulk mark-bought.
- **`added_by` attribution:** optional per-phone display name pill in the header (`localStorage`) plus optional multi-account `WEB_USERS` login support.
- **Automatic sync:** lightweight `/api/version` polling + `visibilitychange` refresh keeps multiple phones in sync.
- **Copy List export:** 1-tap plain text grouped `NOW:` / `Can wait:`.
- **Self-contained dark UI:** all colors, borders, glows, and spacing live in `app/static/theme.css` (zero third-party fonts, CDNs, or icon libraries).

## Quick Start (Docker Compose)

```bash
git clone <your-repo-url> shoplist
cd shoplist
cp .env.example .env
chmod 600 .env
```

Edit `.env` with strong secrets:
- Set `BIND_ADDR` to your **private LAN IP** (defaults safely to `127.0.0.1` — never expose directly to the internet).
- Set `WEB_USER` / `WEB_PASSWORD` (or `WEB_USERS=alex:pass1,sam:pass2` for separate logins).
- Generate `API_TOKEN`: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
- Generate `SESSION_SECRET`: `python3 -c "import secrets; print(secrets.token_hex(32))"`

Start the app:
```bash
docker compose up -d --build
```

Open `http://<SERVER_IP>:3040` on your home Wi-Fi.

## Install on iPhone Home Screen

1. Open `http://<SERVER_IP>:3040` in **Safari**.
2. Sign in once (cookie stays active for 30 days).
3. Tap **Share** → **Add to Home Screen** → **Add**.

## iPhone Shortcut ("Add to list" + Siri)

Supports single items **and** comma-separated multi-add (*"Milk, eggs, coriander"*).

1. Open **Shortcuts** → tap **+** → name it **`Add to list`**.
2. Add **Ask for Input**:
   - Type: `Text`
   - Prompt: `What should I add to the list?`
3. Add **Get Contents of URL**:
   - URL: `http://<SERVER_IP>:3040/api/items`
   - Method: `POST`
   - Headers:
     - `Authorization`: `Bearer <API_TOKEN>`
     - `Content-Type`: `application/json`
   - Request Body: `JSON`
     - `name` (Text) → `Provided Input`
     - *(Optional)* `added_by` (Text) → `Siri`
     - *(Optional)* `urgency` (Text) → `now` or `wait`
4. Add **Show Notification** (or **Speak Text**): `Added to ShopList`.
5. Say **"Hey Siri, Add to list"**.

## Backups & Restore

```bash
./scripts/backup.sh
```

Uses SQLite's online `.backup()` API (WAL-safe), compresses to `backups/shoplist-YYYYMMDD-HHMMSS.db.gz` (`chmod 600`), and rotates files older than `KEEP_DAYS` (default `14`).

Example daily cron (`crontab -e`):
```cron
15 3 * * * /path/to/shoplist/scripts/backup.sh >> /path/to/shoplist/backups/cron.log 2>&1
```

Restore:
```bash
gunzip -c backups/shoplist-YYYYMMDD-HHMMSS.db.gz > /tmp/restore.db
docker cp /tmp/restore.db shoplist:/data/shoplist.db
docker compose restart shoplist
rm /tmp/restore.db
```

## Development & Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
pytest -v
```

## Assets & License

All code, styles (`app/static/theme.css`), inline SVG icons, and generated PNG app icons are original to this project — zero third-party assets or external APIs are used.

Released under the [MIT License](LICENSE).
