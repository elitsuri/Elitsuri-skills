# RepairDesk Pro — Security

## Model in one paragraph

RepairDesk Pro is a single-machine tool. The database is a local
SQLite file; the optional web UI is a local HTTP server. There are no
accounts, no cloud, and no telemetry. The security goal is narrow and
achievable: **nobody except the person holding the access token can
read or change shop data through the web UI, and the UI must not
become a hole into the machine it runs on.**

## Threats considered

1. **Another device on the same network** reaching the web UI when the
   owner binds beyond loopback (for example to use a tablet at the
   counter).
2. **A malicious website** in the owner's browser trying to drive the
   local UI (CSRF / DNS rebinding against `127.0.0.1`).
3. **Token leakage** through URLs, browser history, logs, or referers.
4. **Brute-force guessing** of the token over the network.
5. **Stored XSS** via customer names, issue text, or notes rendered in
   the UI.
6. **Resource abuse**: oversized or malformed request bodies.
7. **Spreadsheet formula injection** when exported CSVs are opened.

Out of scope: an attacker who already has local access to the machine
or the database file (protect those with OS accounts, disk encryption,
and backups), and TLS — the UI is plain HTTP by design (see below).

## Controls

### Binding and token
- Default bind is `127.0.0.1`. Binding a non-loopback address without
  a token (`--token` or `REPAIRDESK_TOKEN`) is **refused at startup**.
- On loopback with no configured token, a random ephemeral token
  (`secrets.token_urlsafe`, 256-bit class) is generated and printed
  **once** to stdout at startup. It is never placed in URLs, links,
  cookies, or log lines; request logging strips query strings.
- Token comparison uses `secrets.compare_digest` on UTF-8 bytes
  (constant time, and non-ASCII tokens work instead of erroring).
- A configured token must be at least 12 characters; shorter tokens
  are refused at startup. Generated tokens are far longer.

### Browser sessions and CSRF
- `POST /login` exchanges the token for a server-side session. The
  cookie is `HttpOnly` (not readable from JavaScript),
  `SameSite=Strict` (not sent on cross-site requests), `Path=/`, with
  an 8-hour expiry enforced server-side. Logout destroys the session.
  A new login invalidates all prior sessions (there is one shared
  token, so the newest login wins). Session and throttling state is
  pruned and size-capped; handler sockets time out after 30 seconds.
- Every state-changing form (status change, logout) carries a
  per-session CSRF token, verified in constant time.
- The JSON API accepts `Authorization: Bearer <token>` **only** — a
  session cookie alone gets 401 — so cookie CSRF cannot reach it.

### Request hardening
- **Host allowlist**: `localhost`, `127.0.0.1`, `[::1]`, plus the
  bound host; anything else is rejected (DNS-rebinding defense).
  Malformed Host values (userinfo-like `@`, whitespace, non-numeric
  port) are rejected outright. A
  wildcard bind (`0.0.0.0`) requires a token and accepts any Host,
  because the reachable LAN address is not known to the server.
- **Failed-auth throttling**: 10 failed attempts per IP within
  5 minutes → HTTP 429 until the window passes. While an IP is locked
  out, *all* authentication from that IP is refused with 429 —
  including a correct token on the login form and a correct Bearer
  token on the API — so lockout behavior is identical on both paths.
  Successful login clears the counter.
- **Body cap**: request bodies over 64 KB → 413. Invalid or negative
  `Content-Length` → 400; chunked bodies are rejected. Responses
  always carry one header block with an exact `Content-Length`.
- **Security headers** on every response, including errors:
  `Content-Security-Policy: default-src 'self'; frame-ancestors 'none';
  base-uri 'none'; form-action 'self'`, `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Cache-Control: no-store`.
- **Output encoding**: all user-derived text is HTML-escaped in pages;
  JSON responses are served as `application/json` with `nosniff`.

### Data layer
- Parameterized SQL throughout; no string-built queries with user data.
- Input bounds (money, quantities, text length, no NUL/control
  characters) are validated in the domain layer for both CLI and web.
- CSV export prefixes cells starting with `=`, `+`, `-`, `@`, tab, or
  CR with `'`, neutralizing spreadsheet formula injection; cells that
  already start with `'` followed by a formula prefix are guarded too,
  so export/import round trips preserve values exactly. Import is
  size/row bounded (the CLI reads at most the byte limit + 1) and
  reports row errors instead of aborting. A row is fully validated
  before any record is created, and duplicate-payment detection runs
  in the same transaction as recording, so concurrent imports cannot
  double-record.
- Every service mutation performs its reads and checks inside a
  `BEGIN IMMEDIATE` transaction, so concurrent connections serialize
  instead of racing check-then-act sequences. The database uses a
  10-second busy timeout; a still-locked database surfaces as a clean
  error (CLI exit 2, web HTTP 503), never a traceback.
- Case-insensitive uniqueness (email, SKU, serial) uses Unicode
  casefolding, including non-ASCII, via shadow columns maintained on
  write and backfilled when an older database is opened.
- Text fields reject control characters, lone surrogates, and
  bidirectional-format controls (U+202A–U+202E, U+2066–U+2069,
  U+200E/U+200F, U+FEFF). IDs are bounded to the SQLite int64 range
  and absurd digit strings are clean validation errors.
- `export --out` / `report --out` refuse any path that resolves to
  the database file (or its WAL sidecars), including via symlinks.

## Operator guidance

- Prefer loopback. If you bind to your LAN, set a long random token
  via `REPAIRDESK_TOKEN` (environment, not shell history or a file in
  the project folder) and treat the token like a password.
- The UI is HTTP, so on an untrusted network the token and data are
  visible in transit. For anything beyond a trusted LAN, put it behind
  a VPN or a TLS-terminating reverse proxy you control, or don't
  expose it.
- Back up the SQLite file; anyone who can read it can read the shop's
  data. File permissions and disk encryption are the controls there.
- Rotate the token by restarting with a new one; existing sessions are
  in-memory only and die with the process.

## Known limitations

- Single shared token, no per-user accounts or roles; the audit
  history records what happened, not who did it.
- Sessions are stored in memory: restarting the server logs everyone
  out (deliberate — no session data at rest).
- Throttling is per source IP; it slows guessing but is not a
  substitute for a strong token.
