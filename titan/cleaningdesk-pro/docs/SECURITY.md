# CleaningDesk Pro - Security Model

## Threat model

Single-operator local tool. The database file and the machine it runs
on are trusted. The realistic risks are: another device on the LAN
reaching the web dashboard, a malicious website in the operator's
browser attacking the localhost server (CSRF / DNS rebinding),
spreadsheet formula injection through exported CSV, and accidental
data corruption through bad imports.

## Controls

- **Token authentication**: every web request needs the access token,
  via an HttpOnly SameSite=Strict cookie set at login or an
  `Authorization: Bearer` header. The token comes from
  `CLEANINGDESK_TOKEN` or is generated and printed at startup; it is
  never written to the database or logs. A configured token must be
  at least 16 characters (shorter ones are refused at startup), and
  comparisons are constant-time over UTF-8 bytes.
- **Login rate limiting**: 5 failed logins from one IP within
  5 minutes lock further login attempts from that IP for 60 seconds
  (HTTP 429 with `Retry-After`); a successful login clears the count.
- **Bind warning**: starting the server on a non-loopback interface
  prints a warning to stderr; the default bind is 127.0.0.1.
- **Host allowlist**: requests whose Host does not strictly parse as
  localhost/127.0.0.1/[::1] (optional numeric port), or an entry from
  `CLEANINGDESK_ALLOWED_HOSTS` parsed with the same strict grammar,
  are rejected with 403, blunting DNS-rebinding attacks.
- **CSRF**: POST forms carry an HMAC-derived token tied to the access
  token; POSTs without it are rejected. SameSite=Strict cookie is a
  second layer.
- **Security headers**: nosniff, frame denial, no-referrer, and a
  restrictive Content-Security-Policy on every response.
- **Body cap**: request bodies over 1 MiB are rejected (413).
  Chunked/Transfer-Encoding bodies and duplicate Content-Length
  headers are rejected (400); whenever a response is sent without
  consuming the request body the connection is closed, so leftover
  bytes can never be parsed as the next request (no keep-alive
  desync / request smuggling). Handler sockets time out after 30s,
  and unsupported methods return 405 with the security headers.
- **Output escaping**: all user data is HTML-escaped in the web UI.
- **SQL**: parameterized queries only; table/column names in dynamic
  SQL come from a fixed whitelist.
- **CSV**: formula-injection guard on export (including values with
  leading spaces before `= + - @`, and leading `|`/`%`), strict
  header/type validation, semantic validation (real dates, charge
  totals, charge status versus payments, checklist shape) and atomic
  rollback on import - a corrupt snapshot never commits.
- **Money/quantity invariants**: enforced in services and mirrored by
  CHECK constraints; stock and outstanding balances cannot go
  negative; payments cannot overpay. Money and quantities are capped
  (10**15 cents/units; ids within int64) so absurd inputs fail with a
  clean error instead of overflowing storage.
- **Database file**: a newly created database file is chmod 600
  (best effort). Pointing the tool at a non-SQLite file or a foreign
  SQLite database is refused rather than adopting it. Opening an
  existing database takes no write lock; lock contention surfaces as
  a clean CLI error / HTTP 503, never a traceback.
- **Terminal safety**: the CLI strips ANSI escape sequences and
  control characters from displayed stored text, so a crafted record
  name cannot spoof terminal output.

## Operator guidance

- Keep the web server on localhost. If you must expose it, put it
  behind your own authenticated TLS reverse proxy and set a long
  random `CLEANINGDESK_TOKEN` (16 characters minimum; longer is
  better).
- Back up the `.db` file (or use CSV snapshot export). Anyone with
  the file has the data; use OS disk encryption.
- The demo data is fictional; delete `demo.db` when done exploring.
