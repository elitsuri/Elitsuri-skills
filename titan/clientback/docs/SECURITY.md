# ClientBack — Security

## Data handled

Client names, phone numbers, birthdays, visit history (date,
treatment, amount), and the text of messages the owner marked sent.
This is personal data about the salon's clients; ClientBack treats
it accordingly:

- Stored only in a local SQLite file the owner controls.
- No network transmission of any kind. The application makes no
  outbound connections; the optional web UI only listens.
- No analytics, telemetry, crash reporting, or update checks.
- Demo data is fictional (phones `050-0000001`…`050-0000008`) and
  the seed refuses to mix with real data.
- CSV export is an explicit owner action; exported files should be
  stored like the database itself.

## Web UI threat model

The web UI is a single-operator local interface. Defenses, matching
the other TITAN local tools:

- **Mandatory token:** `CLIENTBACK_TOKEN` (≥16 characters) from the
  environment only; the server refuses to start without it. Never
  passed as a CLI argument, never in URLs, pages, or logs (request
  logging is disabled).
- **Authentication:** `Authorization: Bearer <token>` or a session
  cookie from `POST /login`. Constant-time comparison
  (`hmac.compare_digest`).
- **Sessions:** random 32-byte ids, rotated at login, HttpOnly +
  SameSite=Strict cookie, 12-hour expiry, bounded session table.
- **CSRF:** every POST (login, logout, all actions) requires a
  CSRF token: an HMAC under a separate random server secret, so a
  leaked CSRF token cannot be used to guess the auth token.
- **DNS-rebinding:** Host header allowlist (loopback by default;
  binding `0.0.0.0` does not widen it; extra hosts must be named
  with `--allowed-host`).
- **Hardening:** 256 KiB body cap, GET/POST only, all user data
  HTML-escaped, plain error pages without tracebacks, CSP
  `default-src 'none'` (inline style only), `nosniff`,
  frame-deny, no-referrer.

If the UI is ever exposed beyond a trusted network, put it behind a
TLS-terminating reverse proxy and keep the token long and random.

## Input validation

All writes (CLI, web, CSV import) pass through the same domain
validators: name/treatment length and control characters, phone
shape, date ranges (no future visits/birthdays), money parsing with
at most two decimals and a sanity ceiling, message-kind enum.
SQL is parameterized everywhere; there is no string-built SQL with
user input.

## Operational guidance

- Back up by copying the `.db` file or running `export` to CSV.
- Keep the database and exports out of shared folders and git
  (the shipped `.gitignore` excludes `*.db` and `*.csv`).
- Deleting a client permanently removes her visits and messages.
- ClientBack never sends messages, so it cannot spam clients or
  violate messaging-platform rules; the owner sends personally.
