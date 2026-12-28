# Changelog

All notable changes to ShopList are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and commits follow [Conventional Commits](https://www.conventionalcommits.org/).

## [0.2.0] - 2026-12-29

### Added
- Shared calculation module (`app/calculations.py`) ensuring all list counts, totals, Top Up gaps, and progress bars are computed strictly from item data.
- Clear `no price` labels and incomplete-estimate warnings whenever any active or selected item has no price.
- Comma-separated multi-add in both the web Quick Add bar and `POST /api/items` (including iPhone Shortcuts).
- Item memory (`item_memory`) remembering category, quantity, and last price, plus buy frequency and recency.
- Local offline autocomplete (1–2 letters, up to 5 suggestions above the mobile keyboard, multi-add trailing-token matching, staples-first ranking, `Already added` badge).
- Starter catalog of 100 common Indian kitchen, grocery, toiletry, and household items (no prices) with Hinglish/regional aliases (e.g., `dhania` = `coriander`, `atta` = `wheat flour`).
- `added_by` attribution with editable per-phone display label and optional `WEB_USERS` multi-account support.
- Lightweight version-based automatic sync across devices.
- Unit & API tests (`pytest`), lint config (`ruff`), and GitHub Actions CI with `gitleaks` secret scanning.
- Open-source repository docs (`LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `.env.example`, `.dockerignore`).

### Changed
- Parameterized `docker-compose.yml` (`BIND_ADDR`, `PORT`) and `scripts/backup.sh` (`BACKUP_DIR`) so zero personal IPs or paths are committed.
- Scrubbed repository comments and defaults of personal environment references.

## [0.1.0] - 2026-12-29

### Added
- Initial mobile-first FastAPI + SQLite (WAL) shopping list PWA with Staples, Top Up free-delivery calculator, Undo toast, copy-list export, daily online backup, and dark navy/cyan CSS variable theme.
