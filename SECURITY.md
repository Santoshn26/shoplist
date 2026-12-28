# Security Policy

## Scope

ShopList is designed for **private LAN or VPN use only** (for example, a home server behind your router firewall). Do **not** expose it directly to the public internet without HTTPS and a proper reverse proxy.

## Built-In Protections

- Web UI requires login with an HMAC-SHA256 signed `HttpOnly`, `SameSite=Lax` cookie.
- `POST /api/items` accepts either a valid session cookie or a token matching `API_TOKEN` (`Authorization: Bearer <token>` or `X-API-Key`).
- Constant-time credential comparisons via SHA-256 digests and `hmac.compare_digest`.
- Basic in-memory login rate limiting.
- Defaults to binding `127.0.0.1:3040` unless `BIND_ADDR` is explicitly configured in `.env`.
- `.env` must remain `chmod 600` and untracked in Git.

## Reporting a Vulnerability

Please do not open a public issue with exploit details or credentials. Report security issues privately via GitHub Security Advisories on the repository.
