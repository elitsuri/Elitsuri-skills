# ConstructionDesk Pro - Security

## 1. Threat model

ConstructionDesk Pro is a local-first, single-operator product. There is no
cloud service to breach and no account system. The realistic threats are:

1. Someone on the same network reaching the web dashboard and reading
   commercial data (contract values, arrears, client details).
2. A malicious website in the operator's browser trying to talk to the local
   dashboard (CSRF / DNS-rebinding style attacks against localhost services).
3. Hostile text entered as data (client names, descriptions) breaking out in
   HTML or in a spreadsheet when CSV is opened.
4. Accidental or malicious tampering with the database file or CSV imports
   corrupting money records.
5. The operator losing the single database file.

Out of scope: an attacker who already has full access to the operator's
computer account. At that point the database file, like every other file, is
theirs; use operating-system disk encryption and a screen lock.

## 2. Local data

- All data lives in one SQLite file chosen by the operator (`--db` or
  `CONSTRUCTIONDESK_DB`). Nothing is transmitted anywhere; there is no
  telemetry, analytics or license check.
- The file is not encrypted by the application. Protect it like any financial
  record: disk encryption, sensible folder permissions, encrypted backups.
- Demo data is fictional. No real personal data ships with the product.

## 3. Web dashboard protections

- **Loopback by default.** `serve` binds `127.0.0.1` unless told otherwise.
  Binding a non-loopback address with a weak supplied token is refused at
  startup: at least 24 characters with at least 8 distinct characters
  (repeated-character tokens are rejected). On loopback a weak token still
  works but prints a startup warning.
- **Token authentication.** Prefer the `CONSTRUCTIONDESK_TOKEN` environment
  variable; `--token` also works but is visible in the process list and
  shell history. The token is compared in constant time. Every page except
  the sign-in page requires a valid session (or a bearer token). Failed
  logins and failed bearer attempts are both throttled (10 failures per
  5 minutes per IP, 50 globally, then HTTP 429). Choose a long random
  token; it is the only credential, and it protects writes as well as
  reads.
- **Session cookie.** After token sign-in, a random session id is stored in a
  cookie marked `HttpOnly` and `SameSite=Strict`, so page scripts cannot read
  it and cross-site requests do not carry it. Behind a TLS reverse proxy,
  set `CONSTRUCTIONDESK_COOKIE_SECURE=1` to add the `Secure` attribute.
  Server-side session and pre-login tables are capped, so repeated
  unauthenticated sign-in page loads cannot exhaust memory.
- **CSRF token.** State-changing requests (sign-in/sign-out) require a CSRF
  token tied to the session, on top of `SameSite=Strict`.
- **Host allowlist.** Requests whose `Host` header is not the bound
  host/localhost (or an explicitly expected name) are rejected. This blocks
  DNS-rebinding attacks where a public website resolves to 127.0.0.1 and tries
  to read the dashboard from the operator's browser.
- **Guarded write surface.** Dashboard forms can create records and change
  statuses, so the token must be treated like a password. Every form goes
  through the same service layer as the CLI: the invoice cap, no-overpayment,
  dependency gating and void-with-reason rules cannot be bypassed from the
  browser, and there is no delete operation.
- **Security headers.** Responses carry a restrictive
  `Content-Security-Policy` (no external resources, no inline script),
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (or CSP
  frame-ancestors), `Referrer-Policy: no-referrer` and `Cache-Control:
  no-store` for authenticated pages.
- **Output escaping.** All user-entered text is HTML-escaped before rendering,
  so a client named like a script tag is displayed, not executed.
- **No TLS in the app.** The built-in server speaks plain HTTP, intended for
  localhost or a trusted LAN. Do not expose it to the internet directly; if
  remote access is ever needed, put it behind a VPN or a TLS-terminating
  reverse proxy you control, with the token still set and
  `CONSTRUCTIONDESK_COOKIE_SECURE=1` so cookies are only sent over HTTPS.
  Money-moving forms carry one-time idempotency keys, so a double-submit
  or a retry after a timeout cannot record a payment twice; a database
  operation that times out while running reports an unknown outcome
  instead of inviting a blind retry.

## 4. CLI and database integrity

- Every command is one transaction; a refused operation changes nothing.
- Guard rules (invoice cap, no overpayment, dependency gating, material
  on-hand, void-with-reason) are enforced in the service layer for every
  interface, with CHECK constraints and foreign keys as backstops.
- Records are voided with reasons rather than deleted, preserving an audit
  trail for expenses and invoices. Invoice numbers are never reused.
- Money is integer cents end to end, removing float-rounding tampering and
  drift.

## 5. CSV safety

- Export prefixes text cells starting with `=`, `+`, `-`, `@`, tab or carriage
  return with a single quote, so opening an export in a spreadsheet cannot
  execute a formula smuggled in through a name or description field.
- Import validates headers, types, foreign keys, domain rules and
  cross-table money/task invariants (payments vs invoice status, revised
  contract vs invoiced total, dependency graph), and applies atomically.
  Overwriting existing data requires the explicit `--replace` flag;
  re-importing into a non-empty database without it is a clean conflict,
  not a partial write. Export stages every file before swapping it into
  place, so a failed export leaves the previous backup intact, and both
  export and import refuse symlinked directories, files and parent path
  components. Treat import files from other people as untrusted input and
  keep a backup of the database before importing.

## 6. Docker image

- Runs as a non-root user (uid 10001) on `python:3.11-slim`.
- The database lives on a `/data` volume; the token is passed at runtime via
  `CONSTRUCTIONDESK_TOKEN`, never baked into the image.
- Inside the container the server binds `0.0.0.0` (required for Docker port
  publishing), so the strong-token rule for non-loopback binds applies.
  Publish the port only where needed (`-p 127.0.0.1:8765:8765` keeps it on
  the host's loopback; `-p 8765:8765` exposes it to the LAN).

## 7. Operator checklist

- Use a long random dashboard token; rotate it by restarting with a new one.
- Keep the dashboard on localhost unless you have a reason not to.
- Back up the database file regularly, off the working machine, encrypted.
- Keep Python updated; ConstructionDesk Pro itself has no third-party
  dependencies to patch.
- Review arrears, open safety checks and shortages from the reports; the
  product surfaces risk, it does not chase clients or close findings for you.
