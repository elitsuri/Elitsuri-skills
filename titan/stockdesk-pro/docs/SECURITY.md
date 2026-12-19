# StockDesk Pro — Security and Privacy

## Threat model
A single computer of a small business. The risks: exposing the dashboard to the local network/internet,
CSRF from a malicious site in the browser, DNS rebinding, formula injection in CSV files
opened in Excel, and HTML/Markdown injection via product/supplier names.

## Controls
- **Local web only by default:** bind to 127.0.0.1. A non-loopback bind
  without a token is rejected (`ValueError`) — it cannot be exposed by mistake.
- **Token:** when set, it is required on every request, otherwise 401. First entry with
  `?token=` or an `X-StockDesk-Token` header; after the first authentication a
  `stockdesk_token` cookie is set (`HttpOnly; SameSite=Strict; Path=/`)
  and the browser continues with it — the token does not appear in links/forms on pages.
  No `Secure` on purpose: this is local http, and `Secure` would prevent the browser
  from sending the cookie at all; therefore do not expose it to the internet without external TLS.
  Comparisons are on UTF-8-encoded bytes with `hmac.compare_digest` (a Hebrew
  token is valid; non-ASCII input gets a clean 401/403). In Docker and the CLI
  the token comes from `STOCKDESK_TOKEN` in the environment and is read by the CLI itself —
  it is not passed in argv (where it would be visible in `ps`).
- **Host check (DNS rebinding):** when binding to loopback or a specific
  address, the Host header must match the bind address, otherwise 403.
  When binding to all interfaces (`0.0.0.0`/`::`) the external host name is not known
  in advance: if an allowed-hosts list is set (the `allowed_hosts` parameter,
  the `--allowed-hosts` flag, or `STOCKDESK_ALLOWED_HOSTS`, comma-separated,
  `host` or `host:port`) it is enforced in full (403 for others).
  **If no list is set for such a bind, there is no Host check** — the protection is
  a mandatory token + CSRF only, and there is no full DNS-rebinding protection here.
  For exposure to a local network it is always recommended to set `STOCKDESK_ALLOWED_HOSTS`.
- **CSRF + PRG:** every POST must carry a session token embedded in the forms;
  missing/wrong → 403. A successful POST returns a 303 redirect to `/` with no token
  in the URL, so refreshing the page does not repeat the sale/adjustment.
- **Headers:** CSP `default-src 'none'; style-src 'unsafe-inline'`,
  `X-Content-Type-Options: nosniff` on every response — including unsupported
  methods (HEAD/OPTIONS/others → 405 after the Host/token gate) and protocol
  errors. There is no JavaScript at all.
- **Escaping:** all user data is HTML-escaped on the web; in Markdown reports,
  `|<>` are escaped as well as `[ ] ( ) !` and the backslash, so a product name
  does not become a link/image in the report.
- **CSV formula injection:** a cell starting with `= + - @` or tab/CR gets a
  `'` prefix on export, so Excel will not run it as a formula. On import the prefix
  is removed only in the exact export pattern (`'` followed by `= + - @`), so a value
  such as `+972...` returns in a roundtrip as it was.
- **Validation:** SKU/email/date/amounts are checked in the domain; bool is rejected as a number;
  every user-supplied integer has an absolute bound of 10^12 (agorot/quantities), so
  a huge value is rejected with a clean error and does not crash SQLite; SQL is parameterized only.
  An `--out` pointing at the DB file itself is rejected, so as not to overwrite the database.
- **Inventory integrity:** purchase-order receiving and stock adjustment run in a locked
  write transaction (`BEGIN IMMEDIATE`) from the first read — two concurrent
  receipts of the same order do not double inventory; the second sees an updated
  balance and is rejected. Movement sign is enforced by kind (purchase/return positive,
  sale/damage negative), sale/adjustment on an inactive product are rejected, and marking an
  order as "received" without an actual full receipt is rejected. A movement that drops below
  zero is rejected in the transaction, with no partial write.

## Privacy
- No telemetry, no outbound connections, no accounts. The data is in a single SQLite
  file under the business owner's control — backup = copying the file.
- Demo data is marked with the Hebrew prefix meaning "Demo —" and is not details of a real person.
- The product does not send messages to suppliers; the order document is intended for manual sending.

## Known limitations
- No encryption of the DB file at rest — protect the computer/disk itself.
- Single user: whoever has access to the file or the token is a full administrator.
  The cookie contains the token itself (HttpOnly + SameSite=Strict);
  whoever steals it from the browser is equivalent to whoever knows the token.
- On a bind to `0.0.0.0`/`::` without `STOCKDESK_ALLOWED_HOSTS` there is no Host
  check (see above) — token and CSRF are the only protection there.
- Backup and restore are the user's responsibility (copying the DB file while the server is off).
