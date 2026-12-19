# GarageDesk Pro - Security Model

GarageDesk Pro is local-first: your database is one SQLite file on
your computer. There are no accounts, no cloud, and no outbound
network calls.

## Web interface

- Binds to `127.0.0.1` by default. Do not expose it directly to the
  internet; if you must reach it remotely, put it behind a VPN or an
  authenticating reverse proxy you control.
- Requires an access token (`GARAGEDESK_TOKEN` environment variable,
  or one generated and printed at startup). Token comparison is
  constant-time. `?token=` login sets an HttpOnly, SameSite=Strict
  cookie; a Bearer header is also accepted for API-style use.
- Host header allowlist (DNS-rebinding guard) on loopback and
  wildcard binds (`0.0.0.0`/`::`); it is bypassed only when binding
  an explicit non-loopback host AND setting
  `GARAGEDESK_ALLOW_ANY_HOST=1`. Explicit tokens (flag or
  `GARAGEDESK_TOKEN`) must be at least 16 characters. Request
  threads are capped, sockets time out after 10 seconds, and
  chunked or duplicate-Content-Length requests are rejected.
- CSRF HMAC token required on every POST form.
- Security headers: X-Content-Type-Options nosniff,
  X-Frame-Options DENY, Referrer-Policy no-referrer,
  Content-Security-Policy default-src 'self'.
- 64 KiB request-body cap; all rendered values HTML-escaped.
- No external resources (fonts, scripts, images) are loaded.

## Data handling

- SQL is always parameterized; identifiers never come from user input.
- CSV export neutralizes spreadsheet formula injection (leading
  `=`, `+`, `-`, `@`, tab, CR, including whitespace-prefixed
  leaders) with a reversible quote prefix; import strips exactly
  one prefix and validates values and cross-table invariants
  (charge arithmetic, payment totals/status, appointment overlaps,
  warranty/vehicle match, case-insensitive SKU/bay duplicates).
- A newly created database file is chmod 0600 (owner only).
- Input validation rejects control characters, oversized text,
  absurd money magnitudes, and invalid dates/plates/emails.
- Demo data is fictional. The software ships with no personal data.

## Your responsibilities

- Back up the database file; anyone with the file has the data.
- Keep the access token private; rotate it by restarting with a new
  `GARAGEDESK_TOKEN`.
- Comply with local privacy, tax, and consumer regulations for the
  customer data you store.
