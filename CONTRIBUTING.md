# Contributing to ShopList

Thanks for helping improve ShopList! Keep changes small, dependency-light, and privacy-safe.

## Local Setup

```bash
cp .env.example .env
chmod 600 .env
# Edit .env with local credentials and random tokens
docker compose up -d --build
```

## Running Tests & Lint

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
pytest -v
```

## Pull Request Guidelines

- Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`).
- Keep totals, counts, and progress calculations in `app/calculations.py` and add unit tests for any math change.
- **No external APIs or CDNs** — keep autocomplete, fonts, icons, and styling self-contained.
- **No real IPs, hostnames, usernames, tokens, or personal data** in code, tests, docs, or screenshots.
- Keep `app/static/theme.css` as the single source of visual tokens.
