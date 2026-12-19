# GymDesk Pro — Security

GymDesk Pro holds member names, contact details, and payment
records. It is designed so that data stays on the operator's
machine, and so that the one network surface — the local web UI —
fails closed.

## Data at rest

- Everything is in one SQLite file. There is no account, no cloud
  sync, and no telemetry; nothing is sent anywhere.
- Protect the database file with ordinary filesystem permissions and
  encrypted backups. CSV exports contain member/payment data, so
  `export --out FILE` creates the file owner-only (mode 0600) and
  tightens an existing file to match.
- Demo data is fictional and `DEMO`-prefixed; the demo seed refuses
  to run on a database that already has members.

## Web authentication

- The web UI requires an access token. The token is supplied via
  the `GYMDESK_TOKEN` environment variable (selectable with
  `--token-env VAR`) — never as a command-line value, where it would
  leak into shell history and process listings, and never baked
  into the Docker image.
- If no token is set on a **loopback** bind, one is generated with
  `secrets.token_urlsafe(32)` and printed once to stderr. On a
  **non-loopback** bind with no token, the server refuses to start:
  a network-facing bind never gets a generated token the operator
  did not choose.
- API clients send `Authorization: Bearer <your-token>`. Browsers
  log in at `/login`; the server sets an `HttpOnly`,
  `SameSite=Strict` cookie holding a server-side session id — never
  the token itself.
- The token is never accepted in a URL query string and is never
  logged. Documentation examples use the placeholder
  `<your-token>`; generate a real one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- Cookie-authenticated POSTs require a CSRF token. Bearer-token API
  calls are not cookie-based and are not CSRF-exposed.
- Failed logins **and** failed Bearer-token attempts are throttled
  per client IP (separate tables, same limits): after 5 failures
  the IP is locked out for 60 seconds with HTTP 429 and
  `Retry-After`, even for the correct token; a success resets the
  counter. A valid session cookie is unaffected by the Bearer
  lockout, so the API header is not an unthrottled guessing oracle
  and a locked-out API client does not lock the browser out.

## Web hardening

- **Host-header allowlist:** only loopback names and the bound host
  are accepted, which blocks DNS-rebinding attacks from other sites
  in the operator's browser.
- **Security headers on every response** (including framework
  errors): `Content-Security-Policy: default-src 'self'`,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`.
- **Resource bounds:** request bodies are capped at 1 MiB,
  connections have a per-socket timeout, and concurrent connections
  are capped (excess requests get 503), so a slow or flooding client
  cannot wedge the front desk. Early error responses close the
  connection when the body was not consumed, preventing keep-alive
  request poisoning.
- **Header framing:** duplicate singleton headers
  (`Content-Length`, `Host`, `Authorization`) are rejected (400, or
  403 for a duplicate `Host`) with the connection closed — never
  silently first-wins — so this server and any front proxy cannot
  disagree about framing or identity. The `Content-Length` digit
  count is bounded before any integer conversion; an over-long or
  non-numeric length is a clean 400 with security headers, checked
  before authentication, so it cannot crash the handler.
- **Strict JSON:** unknown fields, booleans where integers are
  expected, and lone-surrogate text are rejected with HTTP 400 —
  the same validation the CLI and CSV layers apply.
- **Escaped HTML:** the dashboard page escapes all member/plan text;
  stored text cannot inject markup.

## Reverse-proxy deployment

Two environment variables exist for deployment behind a **trusted**
reverse proxy that terminates TLS:

- `GYMDESK_ALLOW_ANY_HOST=1` relaxes the Host-header allowlist.
  Set it only when the proxy controls the `Host` header. **Never
  publish the GymDesk port directly with this set** — that removes
  the DNS-rebinding protection.
- `GYMDESK_COOKIE_SECURE=1` marks the login cookie `Secure`, so it
  is only sent over HTTPS. Set it whenever TLS is in front.

The Docker image binds `0.0.0.0` inside the container with the token
required; publish the port on loopback (`-p 127.0.0.1:8765:8765`)
unless a TLS-terminating proxy fronts it. There is no
unauthenticated health endpoint by design; probe the TCP port and
never put the token in a healthcheck.

## Input handling (all front doors)

CLI, web, and CSV share the domain validation layer:

- Control characters and lone surrogates are rejected everywhere
  with a clean error (CLI exit 1, per-row CSV error, HTTP 400),
  never an encoding crash.
- Integers are strictly typed and bounded; money is integer cents
  within `0..10**12`; CLI integer flags are digit-count bounded so
  absurd inputs cannot trip parser limits.
- SQL is parameterized only; sqlite errors are translated into
  domain errors and never leak schema details upward.
- CSV export guards spreadsheet formula injection (cells starting
  with `= + - @`, tab, or carriage return get a leading apostrophe,
  which import strips only where it guards such a cell, so
  round-trips are exact). CSV import is size- and row-bounded, and
  exact-duplicate payments are row errors.
- CLI output escapes stored text to one line, so a crafted name
  cannot forge extra output lines in logs or scripts.

## Concurrency integrity

Check-then-write sequences (booking the last seat, waitlist
promotion, subscription overlap, check-in) run in a single
`BEGIN IMMEDIATE` transaction, so concurrent terminals cannot
double-book, double-subscribe, or double check-in. Uniqueness of
plan names and one-check-in-per-day is also enforced by database
constraints.

## Out of scope

GymDesk Pro does not process card payments, store card data, send
email/SMS, or provide multi-user roles. The single web token is the
whole authorization model: anyone with the token has full access,
so treat it like a password, rotate it by restarting with a new
value, and keep the bind on loopback unless a trusted proxy with
TLS fronts it.
