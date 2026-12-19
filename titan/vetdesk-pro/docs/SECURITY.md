# VetDesk Pro — Security

## Threat model

VetDesk Pro holds client contact details and patient/billing records for one
clinic, on one machine. The realistic threats are:

1. **A malicious website** in the receptionist's browser trying to reach the
   local web UI (CSRF, DNS rebinding) while it is running.
2. **Another user/process on the same machine or LAN** probing the web port.
3. **Malicious record content** — a pet or owner name containing HTML/JS, or
   a CSV cell that executes as a spreadsheet formula when exported data is
   opened.
4. **Accidental exposure** — binding the web UI to all interfaces, or
   sharing the access link, without understanding the consequence.
5. **Oversized or malformed input** crashing the server or poisoning the
   database.

Out of scope: an attacker who already controls the clinic's OS account or
the database file (they own the data by definition), and internet-facing
deployment — VetDesk Pro is not a public web service and must not be
port-forwarded to the internet.

## Web UI defenses

- **Loopback by default.** `serve` binds `127.0.0.1` unless `--host` says
  otherwise.
- **Token authentication on every request.** The token comes from the
  `--token`/argument, else the `VETDESK_TOKEN` environment variable, else a
  fresh `secrets.token_urlsafe(24)` value printed once at startup as part of
  the access URL. Clients present it as `Authorization: Bearer <token>`, as
  `?token=` (first visit only), or via the session cookie set by that visit.
  Comparison uses `hmac.compare_digest`. Missing/wrong token -> `401` with a
  plain-text body and no data.
- **Cookie hardening.** `vetdesk_token` is `HttpOnly; SameSite=Strict;
  Path=/`, so page scripts cannot read it and browsers do not send it on
  cross-site requests. There is no `Secure` flag because the local
  server speaks plain HTTP.
- **CSRF defense.** Every state-changing POST requires the custom header
  `X-VetDesk-Request: 1` (which a cross-site form cannot set) plus
  `Content-Type: application/json` (415 otherwise). Cookie
  authentication alone is **never** sufficient — a same-site page on
  another port would still send the `SameSite=Strict` cookie. A token
  inside a POST body/form is **never** accepted as sole authentication,
  and a Bearer/query token alone is not enough for a POST either — the
  custom header must also be present. Configured tokens shorter than
  16 characters trigger a startup warning.
- **DNS-rebinding defense.** The `Host` header must be `127.0.0.1`,
  `localhost` or `[::1]` (optional port); anything else gets `403`. When the
  operator explicitly binds a specific non-loopback host, that host is
  allowed. When bound to `0.0.0.0`/`::` (Docker mode), any Host is accepted
  because the operator has deliberately exposed the port — token auth still
  applies to every request. **In Docker mode you must set a strong
  `VETDESK_TOKEN`** and only publish the port to trusted networks; without
  the variable a random token is generated and printed once in the container
  log.
- **Request limits.** Bodies over 64 KiB get `413`; invalid or negative
  `Content-Length`, a duplicate `Content-Length`, or any
  `Transfer-Encoding` header gets `400` without crashing. Connections
  time out after 30 seconds, and error responses close the connection.
  Only GET and POST exist; other methods get `405`.
- **Response headers on every response, exactly once:**
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Content-Security-Policy: default-src 'self'; style-src 'unsafe-inline'`,
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.
- **Output encoding.** Every user value rendered into HTML passes through
  `html.escape`. The UI loads no external resources and needs no JavaScript.
- **Error hygiene.** Validation -> `400`, not found -> `404`, conflict ->
  `409`, anything unexpected -> generic `500`. Tracebacks and internal paths
  are never sent to the client. Request logging to stderr is suppressed so
  tokens in URLs are not written to logs.

## Data-layer defenses

- All values are bound parameters. The only identifiers interpolated
  into SQL text (table/column/order names) come from a fixed internal
  whitelist in `store.py` and are validated against it before use;
  user input can never become an identifier.
- Domain validation bounds every field: text length, choice lists, positive
  integer ids, money as integer cents capped at 10^12, strict ISO dates.
  Booleans/floats are rejected where integers are required.
- CSV export prefixes cells starting with `=`, `+`, `-`, `@`, tab or CR with
  a single quote, neutralizing spreadsheet formula injection. CSV import
  goes through the same validators as every other interface.
- Demo data is fictional; the package ships no real personal data.

## Operator guidance

- Treat the database file and the access URL/token as the keys to the
  clinic's records: restrict file permissions, back up to encrypted media,
  and do not share the token link.
- Keep the web UI on loopback. If other machines on the LAN need it, set a
  long random `VETDESK_TOKEN`, bind deliberately, and understand that plain
  HTTP offers no transport encryption — prefer a VPN or SSH tunnel.
- There are no in-app user accounts; anyone with the token has full access.
  Rotate the token by restarting with a new `VETDESK_TOKEN`.
