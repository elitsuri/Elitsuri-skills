# PropertyDesk Pro — Security

PropertyDesk Pro holds sensitive data — tenant names and contact
details, lease terms, payment history — on the operator's own
machine. This document describes the security posture, the threats
it addresses, and the operator's responsibilities. It makes no
claim of certification or formal audit.

## Threat model

In scope:

- Accidental exposure: a database, export, or token ending up in
  version control, shell history, process listings, logs, or a
  spreadsheet that executes embedded formulas.
- A local or network-adjacent attacker reaching the web UI without
  the token, riding a logged-in browser session (CSRF), or
  exploiting stored text (script/markdown/terminal injection).
- Malformed or hostile input (CLI, CSV, JSON) corrupting data,
  bypassing business rules, or crashing the tool with a traceback
  that leaks internals.

Out of scope:

- An attacker who already has the operator's OS account, the
  database file, or the token. There is no encryption at rest and
  no multi-user access control; protect the machine and the file.
- Network exposure without TLS. The web UI speaks plain HTTP and
  is designed for loopback or a TLS-terminating reverse proxy.

## Data protection

- **Local-first:** no accounts, no cloud sync, no telemetry, no
  outbound network calls in normal operation. Data lives in one
  SQLite file the operator controls.
- **No secrets in the package:** the access token is supplied via
  environment variable at runtime; it is never baked into an image,
  written to the database, or accepted as a command-line value
  (which would leak into shell history and process listings).
- **Version-control hygiene:** the shipped `.gitignore` and
  `.dockerignore` exclude `*.db*`, `*.csv` exports, and `.env`
  files.
- **Export files** written with `export --out` are created
  owner-only (0600) and tightened to match where the platform
  supports it. Exports still contain tenant/payment data — store
  and share them accordingly.
- **Demo data** is fictional and DEMO-prefixed; seeding refuses to
  run over an existing portfolio.

## Web UI

- **Authentication required for everything**, including the
  dashboard page. Two credential forms:
  - `Authorization: Bearer <token>` for API clients.
  - Browser login (`POST /login`) exchanging the token for a
    session cookie. The cookie holds a server-side session id —
    never the token itself — and is `HttpOnly` and
    `SameSite=Strict`.
- **Token handling:** taken from the environment
  (`PROPERTYDESK_TOKEN` by default, `--token-env VAR` to change).
  If unset, the server generates a token
  (`secrets.token_urlsafe(32)`) and prints it once to stderr — but
  the CLI only permits that fallback on a loopback bind. A
  non-loopback bind without an operator-chosen token refuses to
  start (fail closed). The token is never accepted in a URL query
  string and never logged.
- **CSRF:** cookie-authenticated POSTs require a CSRF token, on top
  of `SameSite=Strict`.
- **Host-header allowlist:** requests must carry a loopback (or the
  bound) Host, blunting DNS-rebinding against a local server.
  `PROPERTYDESK_ALLOW_ANY_HOST=1` disables the allowlist for use
  behind a trusted reverse proxy; only set it when the proxy is
  the only route to the server. Behind TLS, also set
  `PROPERTYDESK_COOKIE_SECURE=1` so the session cookie carries the
  `Secure` attribute (it is omitted on plain loopback HTTP, where
  a `Secure` cookie would never be sent back).
- **Security headers** on responses: Content-Security-Policy
  `default-src 'self'`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
- **Output escaping:** dashboard HTML escapes stored text; Markdown
  reports escape `|` and newlines in table cells; CLI output
  escapes control/bidi characters so stored text cannot forge
  lines.
- **Request bounds:** bodies are capped at 1 MiB; JSON is strictly
  typed (booleans rejected where integers are required, unknown
  fields rejected) before any service call. Each connection has a
  socket timeout and concurrent connections are capped (excess
  connections get 503), so slow-loris clients cannot hold threads
  indefinitely or spawn them without bound. An error response sent
  before the request body was consumed closes the connection, so
  unread body bytes cannot poison keep-alive parsing.
- **Error shape:** JSON `{error: message}` with 400 (validation),
  401 (unauthenticated), 403 (forbidden/CSRF/host), 404 (not
  found), 409 (conflict/state). No stack traces or SQL details.

## Input validation (all interfaces)

- One validation layer (`domain.py`) serves CLI, CSV, and web:
  bounded integer cents (never floats, booleans never accepted as
  ints), validated ISO dates and periods, enumerated choices,
  length-bounded strings with control characters rejected, email
  and phone format checks.
- Business rules are enforced in the service layer for every write
  path, so CSV and web imports cannot bypass lease-overlap,
  payment-period, or maintenance-transition rules.
- SQL is parameterized everywhere; foreign keys are on; writes are
  transactional; database errors are translated to typed,
  operator-readable errors.
- **CSV guards:** exact-header requirement, 5 MiB / 10,000-row
  bounds, strict integer parsing, and spreadsheet
  formula-injection protection on export (leading `= + - @`, tab,
  or CR cells get an apostrophe guard that import reverses
  exactly).
- **CLI guards:** strict integer parsing with a digit-length bound,
  import size bound, clean `error: ...` failures with exit code 1
  instead of tracebacks.

## Deployment guidance

- Prefer loopback (`--host 127.0.0.1`, the default). If you must
  serve a network, set a long random `PROPERTYDESK_TOKEN` (generate
  one with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`;
  never reuse a value printed in any documentation), put TLS
  and a reverse proxy in front, restrict who can reach the port,
  and set `PROPERTYDESK_ALLOW_ANY_HOST=1` plus
  `PROPERTYDESK_COOKIE_SECURE=1` for that proxy deployment (see
  "Web UI" above). The Docker image binds `0.0.0.0` inside the container and
  requires the token; publish the port on loopback
  (`-p 127.0.0.1:8765:8765`) unless you have that proxy.
- The container runs as a non-root user; the database lives on the
  `/data` volume.
- Rotate the token by changing the environment variable and
  restarting; existing sessions do not survive a restart.
- Back up the `.db` file to encrypted storage; anyone with the
  file has the portfolio. Stop the web server (and any CLI
  command) before copying it, or use SQLite's online backup: in
  WAL mode a live database also has `.db-wal`/`.db-shm` sidecars,
  and copying the `.db` file alone from a running server can miss
  recent commits or produce an inconsistent copy.

## Reporting a vulnerability

If you received this software from a vendor, report security issues
through that vendor's support channel with reproduction steps. Do
not include real tenant data in reports; the DEMO dataset reproduces
most behaviours.
