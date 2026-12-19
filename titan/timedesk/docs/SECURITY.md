# TimeDesk — Security

## Posture

TimeDesk is local-first: no network calls, no telemetry, no accounts,
no third-party code. The attack surface is the optional local web UI
and the database file itself.

## Data at rest

- One SQLite file, created with permissions `0600` (owner only).
- Contains whatever the operator types: client names, project names,
  work descriptions, rates. Treat the file and CSV exports as
  business-confidential; back them up encrypted.
- Demo data is fictional; the product ships no personal data.

## Web UI controls

- **Mandatory token**: the server refuses to start without an access
  token of at least 16 characters. It is read from the
  `TIMEDESK_TOKEN` environment variable only — never a CLI argument
  (shell history / process listings), never in a URL, never logged
  (request logging is disabled), never rendered into a page.
- **Authentication**: `Authorization: Bearer <token>` or a session
  cookie from `POST /login` (token in the form body). Comparisons use
  `hmac.compare_digest`. Sessions rotate on login (the pre-login
  anonymous session is discarded), expire after 12 hours, are capped
  in count, and the cookie is `HttpOnly` + `SameSite=Strict`
  (`Secure` available behind a TLS proxy via `--secure-cookies`).
- **CSRF**: every POST — login, logout, and all actions, cookie or
  Bearer — requires a CSRF token: an HMAC under a separate random
  server secret (so a leaked CSRF token is not an offline oracle for
  the auth token) of the session id or a fixed Bearer label.
- **Host allowlist**: the `Host` header must be loopback by default,
  blocking DNS-rebinding. Binding `0.0.0.0` (Docker) does not widen
  the allowlist; extra hostnames are explicit (`--allowed-host`).
- **Login throttling**: per-IP exponential delay after a small failure
  budget; success resets it.
- **Request hardening**: 256 KiB body cap, GET/POST only (405
  otherwise), all user data HTML-escaped, plain error pages without
  tracebacks, and response headers: restrictive CSP
  (`default-src 'none'`, inline style/script only), `nosniff`,
  frame-deny, no-referrer, no-store.

## Input handling

- All domain input is validated in `domain.py`/`services.py` (names,
  emails, rates, dates, durations, increments); floats are rejected
  for money so binary float noise cannot enter amounts.
- SQL is parameterized everywhere; no string-built queries with user
  data. CSV import goes through the same service validation as the
  UI, with line-numbered errors.

## Deployment guidance

- Default bind is `127.0.0.1`. Exposing beyond a trusted network
  should sit behind a TLS-terminating reverse proxy with
  `--secure-cookies` and an explicit `--allowed-host`.
- Choose a long random token (e.g. `openssl rand -hex 24`) and keep
  it out of shell history files where possible.
- There is deliberately no unauthenticated health endpoint.
