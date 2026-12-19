# RealtyDesk — Security

## Data model
Client names, phone numbers, budgets, and owner contacts are sensitive
business data. RealtyDesk keeps them in one local SQLite file chosen by the
operator. There is no cloud sync, account, telemetry, or outbound network
call anywhere in the product. Back up the `.db` file like any business file;
CSV exports contain the same sensitive fields — handle them accordingly.

## Web UI protections
- **Token required**: the server refuses to start with a token shorter than
  16 characters. The CLI generates a random token and prints it once when
  none is supplied (`--token` / `REALTYDESK_TOKEN`).
- **Auth**: `Authorization: Bearer <token>` or a session cookie from
  `POST /login` (token in the form body, never in a URL). Comparison uses
  `hmac.compare_digest`. Sessions rotate on login, expire after 12 hours,
  are capped in number, and the cookie is `HttpOnly; SameSite=Strict`.
- **CSRF**: every POST requires a CSRF token that is an HMAC, under a
  separate random server secret, of the session id (or a fixed label for
  Bearer auth) — a leaked CSRF token is not an oracle for the auth token.
- **Host allowlist**: blocks DNS-rebinding; binding a wildcard address does
  not widen it. Default bind is `127.0.0.1`.
- **Throttling**: failed logins/Bearer attempts are delayed exponentially
  per client IP after a small failure budget; success resets it.
- **Hardening**: 256 KiB body cap, GET/POST only (405 otherwise), all user
  data HTML-escaped, CSP `default-src 'none'` with inline style only,
  `nosniff`, frame-deny, no-referrer, request logging disabled, error pages
  without tracebacks, token never appears in URLs, pages, or logs.

## Messaging safety
WhatsApp text is generated for manual review and sending only. The product
contains no code that sends messages, and owner phone numbers are never
included in client-facing message text.

## Demo data
Seed/demo records are invented (names marked as examples, `050-0000xxx`
numbers) and labeled fictional in their notes. No real personal data ships
with the product.

## Operator guidance
Keep the database and CSV exports on an encrypted disk, do not expose the
web UI beyond a trusted network without a TLS-terminating reverse proxy,
and treat the access token like a password.
