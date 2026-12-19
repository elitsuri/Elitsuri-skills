# BookDesk Pro — Security

BookDesk Pro holds a business's appointment book and customer contact
details on a local machine. It is designed to be safe to run on a shop
computer and, with care, reachable on a local network — not to be
exposed directly to the public internet. This document states the
threat model, the controls, and the operator's responsibilities.

## Threat model

In scope:

- **Unauthenticated access** to the web UI from the local network or
  another process/user on the machine.
- **DNS rebinding**: a malicious website in the operator's browser
  trying to reach the local BookDesk server by name.
- **Cross-site request forgery** against a logged-in operator browser.
- **Injection**: SQL injection through any field; HTML/script
  injection through customer/service names; Markdown injection through
  report content; spreadsheet formula injection through CSV export.
- **Secret leakage**: the access token appearing in URLs, logs, shell
  history, process listings, or the repository.
- **Resource exhaustion / malformed input**: oversized bodies, huge
  CSV files, absurd values (negative money, impossible dates).

Out of scope (operator / platform responsibility):

- An attacker with full control of the host OS or the database file —
  protect the file with OS permissions and disk encryption; back it up
  somewhere safe.
- TLS termination. The built-in server speaks plain HTTP for local
  use. If it must be reached beyond a trusted network, put it behind a
  reverse proxy that terminates TLS and passes an explicit
  `--allowed-host`.
- Multi-user authorization. There is one operator token, not per-user
  accounts or roles. Anyone with the token is the operator.

## Controls

### Authentication (web UI)

- A token is **mandatory**: empty or shorter than 16 characters raises
  `AuthError` and the server refuses to start. There is no
  unauthenticated mode and no default token.
- The token is read **only from the `BOOKDESK_TOKEN` environment
  variable** — never a CLI flag (shell history, `ps`), never a config
  file in the repo, never a URL.
- Clients authenticate with `Authorization: Bearer <token>` or a login
  form that sets an **HttpOnly, SameSite=Strict** session cookie with
  `Max-Age` matching the 12-hour server-side session lifetime. Token
  comparison is constant-time; the session id rotates on login.
- **Login throttling**: failed logins (and failed Bearer attempts)
  are counted per client IP. After 5 failures each further attempt
  is delayed exponentially (0.1s, 0.2s, 0.4s, ... capped at 2s); a
  successful login resets the budget. This slows online guessing to
  a crawl without locking the operator out permanently. It is a
  speed bump, not a substitute for a strong token (below).
- Generate a **32+ character** random token with:
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
  (43 characters). The 16-character minimum is a floor, not a
  recommendation. Rotate it by restarting the server with a new
  value; existing sessions do not survive a restart.
- **LAN exposure**: the built-in server is plain HTTP. If it is
  reachable beyond the local machine, put it behind a
  TLS-terminating reverse proxy, pass `--allowed-host <hostname>`
  for the proxied name, and add `--secure-cookies` so the session
  cookie carries the `Secure` attribute and is never sent over
  plain HTTP. `--secure-cookies` is off by default because it would
  break plain-HTTP local use.

### Request integrity

- **CSRF**: every POST requires a CSRF token form field tied to the
  session. Combined with SameSite=Strict, a third-party site cannot
  drive booking/cancellation actions through the operator's browser.
- **Host allowlist**: requests whose `Host` header is not the bind
  host or a loopback variant (`localhost`, `127.0.0.1`, `::1` —
  always kept) are rejected (403), defeating DNS rebinding. Binding
  a wildcard address (`0.0.0.0`/`::`, e.g. in Docker) does **not**
  widen the allowlist and the wildcard itself is never added to it;
  additional hostnames must be named explicitly with
  `--allowed-host` (repeatable), which extends the loopback defaults.
- **Method and size limits**: GET/POST only (unknown methods get a
  plain 501 with security headers and no version banner); request
  bodies are capped at 256 KiB; `Content-Length` must be a single
  strict-digit header (duplicates and forms like `1_0`/`+10` are
  rejected); query strings are capped at 50 fields (400, not 500).
- **Bounded concurrency**: at most 32 handler threads run at once
  (semaphore acquired before a thread is spawned). Excess
  connections wait briefly, then receive `503` with security
  headers and `Retry-After`, so connection floods cannot exhaust
  threads or memory.
- **Security headers** on responses (including error and 503
  responses): Content-Security-Policy `default-src 'none'` (inline
  styles allowed only via `style-src 'unsafe-inline'`; no scripts),
  `X-Content-Type-Options: nosniff`, `Referrer-Policy`, and
  `X-Frame-Options: DENY`.

### Injection defences

- **SQL**: parameterized queries only, everywhere. No value is ever
  interpolated into SQL text. Foreign keys are on and CHECK
  constraints mirror domain validation.
- **HTML**: all user-controlled text is HTML-escaped on output; the
  CSP forbids scripts entirely, so even a missed escape cannot execute.
- **Markdown**: report builders escape `|`, backticks, backslashes,
  link/image syntax (`[ ] ( ) !`), emphasis markers (`* _ ~`),
  raw-HTML angle brackets (`< >`), newlines, and leading
  `#`/`>`/`-` in user text, so names cannot break tables or render
  as links, images, or raw HTML.
- **CSV**: exported cells starting with `=`, `+`, `-`, `@`, `|`, `%`
  (DDE-style payloads), tab, or CR are prefixed with `'` so
  spreadsheet apps treat them as text, not formulas; import strips
  the prefix for a lossless round trip.
- **Text spoofing**: stored text fields reject C0/C1 control
  characters and bidirectional/format characters (U+202A–U+202E,
  U+2066–U+2069, U+200E/U+200F, U+FEFF), and CLI list output escapes
  newlines in stored text (e.g. block reasons) so one record can
  never forge extra output lines.
- **Code execution**: no `eval`/`exec`, no `shell=True`, no dynamic
  imports of user input anywhere in the package.

### Input validation and bounds

- Strict types at every public boundary: `bool` is not an `int`,
  strings are never coerced to numbers. The CLI accepts only
  zero-padded `HH:MM` times, real `YYYY-MM-DD` dates (year
  2000..2100), and decimal integer cents.
- Bounded values: money 0..100,000,000 cents; service duration
  5..480 minutes; buffer 0..120; names 1..120 chars; notes/reasons
  at most 500 chars; email at most 254 chars with exactly one `@`;
  phone at most 32 chars from a small alphabet.
- CSV import is capped at 5000 rows and 1000 chars per cell; the
  reader is streamed and aborts past 5000 data rows without
  materialising the file, and the CLI reads at most ~10M characters
  from a file/stdin. A wrong header aborts, bad rows are reported
  without blocking good rows, and echoed headers/values in error
  messages are truncated. Absurd CLI integers (e.g. a 5000-digit
  weekday) are length-checked before parsing and fail cleanly.
- Utilization reports span at most 366 days.

### Ledger integrity

Money out is capped by money in, enforced in the service layer
inside the same transaction as the ledger write:

- Cumulative deposits paid for a booking never exceed its deposit
  snapshot (partial deposits are fine).
- Refunds plus deposit refunds for a customer never exceed what was
  actually received from them (payments + deposits paid) minus what
  was already refunded.
- A deposit refund (`deposit-refund` CLI / `record_deposit_refund`)
  is only for a cancelled or completed booking, defaults to the
  deposit still held for that booking, and is bounded by both caps
  above.
- An explicit no-show fee never exceeds the booking price.

### Error handling and information leakage

- CLI user errors print one `Error: ...` line on stderr and exit 2 —
  never a traceback. Web errors are plain messages. Internal details,
  file paths beyond what the operator typed, and the token are not
  reflected in responses or logs.
- The token never appears in URLs, links, redirects, or log lines.
  There is deliberately **no unauthenticated health endpoint**; probe
  the TCP port or `GET /login` with an allowed Host header instead,
  and never put the token in a healthcheck command.

### Data protection

- No personal data is shipped in the repository; demo/example data is
  fictional and labelled `(fictional)`.
- The database is one SQLite file (plus WAL sidecars while running).
  Restrict its filesystem permissions to the operator account, include
  it in encrypted backups, and treat CSV exports with the same care as
  the database — they contain customer contact details.
- The Docker image runs as a non-root user, contains no token, and
  keeps data on a `/data` volume.

## Operator checklist

1. Generate a long (32+ character) random `BOOKDESK_TOKEN`; store it
   in your password manager, not in a script or shell profile
   committed anywhere.
2. Bind to `127.0.0.1` unless the UI must be reachable from other
   machines; if it must, use a TLS-terminating reverse proxy, pass
   `--allowed-host <your-hostname>`, and add `--secure-cookies`.
3. Restrict database-file permissions; back up the file regularly and
   test a restore.
4. Keep Python updated; BookDesk Pro itself has no dependencies to
   patch, which is deliberate.
5. If the token may have leaked, restart with a new one — that also
   invalidates all sessions.

## Reporting a vulnerability

Report suspected vulnerabilities privately to the maintainers with a
minimal reproduction (fictional data only, please). Do not include a
real database, real customer data, or a live token in a report.
