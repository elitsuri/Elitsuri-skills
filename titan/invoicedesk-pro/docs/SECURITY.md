# InvoiceDesk Pro — Security

Version 1.0.0. InvoiceDesk Pro is a single-operator, self-hosted tool.
This document states the threat model, the controls that implement it,
and the operator responsibilities that no code can discharge. Controls
described here are requirements from [SPEC.md](SPEC.md) section 8 and
the domain/store rules; treat any deviation as a bug.

## 1. Threat model

In scope:

- An unauthenticated network attacker reaching the web UI (port scans,
  credential guessing, DNS-rebinding style Host attacks, CSRF from a
  malicious page in the operator's browser).
- Hostile data entered or imported by the operator: client names,
  notes, and CSV files crafted for SQL injection, HTML/Markdown
  injection, spreadsheet formula injection, or bidirectional-text
  spoofing.
- Accidental exposure: tokens in URLs, logs, shell history, or images;
  tracebacks or SQL leaking to users.

Out of scope:

- An attacker with local code execution or read access to the database
  file or the process environment. The token and the data live there;
  protect the host.
- Multi-user authorization. There is one shared token and no roles;
  anyone with the token is the operator.
- Transport encryption. The built-in server speaks plain HTTP; put it
  behind a TLS-terminating reverse proxy you control if traffic crosses
  an untrusted network, or keep it on loopback.

## 2. Authentication and sessions

- The web token comes only from the `INVOICEDESK_TOKEN` environment
  variable. There is no CLI flag (shell history, process list), no URL
  parameter (logs, referrers), and no config file.
- Tokens shorter than 16 characters refuse to start the server. Use a
  long random token, for example
  `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`.
- Bearer-token comparison is constant-time. The login form exchanges
  the token for a random session id in a cookie marked `HttpOnly` and
  `SameSite=Strict`, expiring after 12 hours and rotated on login.
  Behind a TLS reverse proxy, set `INVOICEDESK_SECURE_COOKIES=1` so
  the cookie also carries `Secure`; it is off by default because a
  Secure cookie is never sent over plain loopback HTTP, and
  `X-Forwarded-Proto` is not trusted (a direct client can spoof it).
- Login attempts and failed Bearer tokens are throttled per IP with
  exponential delay (separate buckets, so one channel cannot lock
  out the other); the throttle check, comparison, and failure
  recording are atomic under one lock, so parallel guesses cannot
  race past the check. Handler threads are capped by a semaphore;
  excess requests receive 503 instead of exhausting the process.
- Anonymous and authenticated sessions have separate caps, so
  flooding the login page cannot evict an authenticated session.
- The token is never written to logs, links, or error pages.

## 3. Request handling

- **Host allowlist:** `127.0.0.1`, `localhost`, `[::1]`, plus the bound
  host when it is not a wildcard. Anything else gets 403, in every
  mode including Docker. This blunts DNS-rebinding attacks against a
  loopback server. Practical consequence: in Docker, publish the port
  on the host loopback interface (`-p 127.0.0.1:8000:8000`) or place a
  reverse proxy in front that forwards a loopback Host header;
  browsing to a LAN hostname or container IP will be rejected by
  design.
- **CSRF:** every POST form carries a per-session CSRF token, compared
  in constant time. Mutations are POST-only and redirect after POST.
- **Body limits:** request bodies are capped at 256 KiB. POST requires
  a valid, non-negative Content-Length; missing or invalid values are
  rejected (400/411). Only GET and POST are accepted (405 otherwise).
  Any response sent before the body is fully read closes the
  connection (`Connection: close`), so unread body bytes can never
  be parsed as the next request (request desync). Each connection
  has a read timeout (default 10 seconds), so a client trickling a
  partial request (slowloris) is dropped instead of holding a
  handler thread.
- **Response headers:** `Content-Security-Policy: default-src 'self'`,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.
- **Output encoding:** all user-controlled text is HTML-escaped in the
  web UI and Markdown-escaped in reports (including newline
  flattening), so stored names and notes cannot inject markup, links,
  or images.
- **Error pages** are friendly English text: no tracebacks, no SQL, no
  file paths beyond what the operator typed.

## 4. Data-layer controls

- Parameterized SQL only; no string interpolation of values into SQL.
  CHECK constraints mirror domain bounds as defense in depth.
- Domain validation bounds every text field, rejects control and
  bidirectional/format characters (U+202A-U+202E, U+2066-U+2069,
  U+200E, U+200F, U+FEFF) that could spoof displayed names or amounts,
  and rejects booleans where integers are required.
- CSV imports are bounded (1 MiB, 5000 rows) with exact-header checks
  and row-numbered errors. CSV exports neutralize spreadsheet formula
  injection by quoting cells that start with `= + - @ | %`, tab, or CR.
- The audit log stores table, record id, action, and timestamp only —
  never field values — so it cannot become a second copy of sensitive
  data.
- Multi-step operations run in single transactions with in-transaction
  balance checks, so concurrent requests cannot overpay an invoice or
  double-allocate a document number.

## 5. Deployment guidance

- Prefer loopback: `invoicedesk serve --host 127.0.0.1`. The Docker
  image binds `0.0.0.0` inside the container only; keep the published
  port on the host loopback interface unless a proxy you control fronts
  it.
- The container runs as a non-root user and takes the token from the
  environment at runtime; never bake a token into an image or commit
  one to a repository.
- Rotate the token by restarting with a new `INVOICEDESK_TOKEN`;
  existing sessions do not survive a restart.
- Back up the single SQLite file (server stopped, or SQLite online
  backup) and treat backups as sensitive: they contain client and
  billing data in plain form. There is no at-rest encryption; use
  encrypted storage if your environment requires it.
- Keep the host and Python patched. The product has zero third-party
  dependencies, which removes dependency supply-chain risk but not
  interpreter or OS risk.

## 6. Known limitations

- One shared token, no per-user accounts, roles, or audit attribution
  beyond action and timestamp.
- Plain HTTP only; TLS is the operator's reverse-proxy concern.
- No rate limiting beyond login/Bearer throttling, the read timeout,
  and the handler-thread cap; do not expose the server directly to
  the public internet.
- Demo data is fictional and labelled; the seeded demo database must
  not be used for real billing.
