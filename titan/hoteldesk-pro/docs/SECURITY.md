# HotelDesk Pro — Security

HotelDesk Pro is local-first: the database is a single SQLite file on
your machine, the application makes no external network calls, and
there is no account, telemetry, or cloud component. The security model
is therefore mostly about (a) not exposing the local web dashboard
accidentally, and (b) validating everything that enters the database,
whether from the CLI, the web forms, or CSV import.

## Threat model

In scope:

- A second computer or phone on the property's LAN reaching the web
  dashboard (front-desk tablet, office PC).
- Accidental or malicious input: malformed money/dates, oversized
  requests, HTML/script injection through guest names or notes,
  spreadsheet formula injection through CSV export, CSRF from another
  site in the operator's browser, DNS-rebinding style Host-header
  tricks.
- Data integrity: double-bookings, partial writes, silent rounding.

Out of scope:

- An attacker with access to the machine or the `.db` file itself.
  Protect the file with OS accounts, disk encryption, and backups,
  exactly as you would a spreadsheet of guest records.
- Internet-facing deployment. The dashboard is designed for localhost
  or a trusted LAN behind a token — not for direct exposure to the
  public internet. If remote access is required, put it behind a VPN
  or a reverse proxy with TLS and its own authentication.

## Web dashboard protections

- **Localhost by default.** `hoteldesk serve` binds `127.0.0.1:8765`.
  Binding a non-localhost host without a token raises an error and
  the server does not start — there is no exposed-and-open mode.
- **Token authentication.** Set `HOTELDESK_TOKEN` in the environment.
  Clients authenticate with an HttpOnly `hoteldesk_token` cookie, an
  `Authorization: Bearer <token>` header, or a one-time `?token=`
  visit that sets the cookie. Comparison is constant-time over UTF-8
  bytes (`hmac.compare_digest`), so the token cannot be probed byte
  by byte through timing, and non-ASCII tokens work (the cookie value
  is percent-encoded).
- **CSRF protection.** Every form carries a CSRF field that is
  verified on POST — in token mode derived from the token, in
  tokenless localhost mode from a per-server random secret. The only
  exemption is a POST authenticated with an `Authorization: Bearer`
  header, which a cross-origin form cannot forge; cookie, `?token=`,
  and tokenless POSTs all require the field, and a mismatched
  `Origin`/`Referer` header on a non-Bearer POST is refused. A
  malicious page in the operator's browser therefore cannot submit
  bookings or payments even to a tokenless localhost dashboard.
- **Host-header allowlist.** Requests are only served for
  `localhost`, loopback IP literals (the whole 127.0.0.0/8 range,
  parsed as an address — a DNS name such as `127.evil.example` is
  refused), `::1`, or the configured bind host, blunting
  DNS-rebinding attacks against a localhost service. The same strict
  check decides whether a bind host counts as localhost.
- **Security headers.** `Content-Security-Policy: default-src 'self'`,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`.
- **Output encoding.** All rendered values (guest names, notes,
  references, ...) are HTML-escaped; stored XSS through a guest record
  is not possible.
- **Request limits.** Request bodies are capped at 1 MB, rendered
  list tables at 500 rows (with a note), and connections time out
  after 30 seconds. Errors return a plain message — never a stack
  trace or filesystem path.

Choose a long, random token (20+ characters) and treat it like a
password: anyone with it has full front-desk access. Rotate it by
restarting the server with a new `HOTELDESK_TOKEN`; old cookies stop
working immediately.

## Input validation

All writes pass through the service layer, which validates via the
pure domain module before touching the database:

- **Money** is integer cents. Input strings must be plain decimals
  with at most two fraction digits — no separators, symbols, floats,
  or booleans — and are capped (`MAX_CENTS`). Percentages use basis
  points with round-half-up. No floating-point money anywhere.
- **Dates** must be strict ISO `YYYY-MM-DD`, real calendar dates,
  within years 2000–2100. Stay length must be positive.
- **Text** is stripped, length-capped, and rejected if it contains
  control characters.
- **Enums** (statuses, channels, charge kinds, payment methods,
  priorities) must be exact members of their allowed sets.
- **Emails**, when provided, must have a simple valid shape.
- **State machines** are enforced: only `reserved` can check in,
  cancel, or no-show; only `checked_in` can check out; check-in
  requires a date inside the stay and a clean, unoccupied room;
  no-show cannot be marked before the check-in date; cancel dates
  cannot be backdated before creation or past check-out; charges are
  refused on cancelled/no-show folios (except a positive cancellation
  fee), and room/tax/cancellation-fee charges cannot be voided.
- **Money snapshots**: the cancellation/no-show fee uses the
  first-night rate snapshotted at booking, capped at the booked room
  total, so later rate changes cannot inflate it; deposits cannot
  exceed the grand total.
- **Conflicts** (overlapping reservation, out-of-order room,
  over-capacity party) are checked inside the same `BEGIN IMMEDIATE`
  transaction as the write, so concurrent requests cannot race a
  double-booking through.

SQL is parameterized throughout; user input is never interpolated into
queries.

## CSV safety

- **Export** prefixes any cell starting with `=`, `+`, `-`, `@`, tab,
  or carriage return (including after leading spaces or apostrophes)
  with an apostrophe, so a guest named `=cmd|...` cannot become a
  live formula when the CSV is opened in a spreadsheet. Import
  removes exactly one guard, so text such as `'=cmd` round-trips
  unchanged.
- **Import** validates the header against the table schema and runs
  atomically: cross-row validation and insertion share one
  `BEGIN IMMEDIATE` transaction, so a concurrent booking cannot slip
  between the overlap check and the insert, and any invalid row rolls
  back the whole import. Imported reservations are re-checked for
  overlap and capacity with the same rules as interactive bookings —
  CSV cannot smuggle in a double-booking. Settings imports accept
  only the known keys with service-valid values, explicit ids are
  capped so one row cannot brick future inserts, live charges are
  refused on cancelled/no-show folios, and absurdly long numeric
  cells are validation errors, not crashes.

## Data handling guidance for operators

- **Backups**: copy the `.db` file regularly to a second location
  (external drive or encrypted cloud folder). The file contains guest
  personal data — encrypt backup media.
- **Access**: run HotelDesk Pro under an OS account only staff use;
  lock the desk computer when unattended. The token protects the web
  UI, not the file.
- **Guest data minimization**: only record what you need. Notes fields
  are free text — avoid storing card numbers or ID documents there.
  Payments record amount/method/reference only; card processing stays
  with your payment terminal.
- **Demo data** is entirely fictional and clearly seeded on demand;
  never mix it into a live database (the seed refuses to run on a
  non-empty database).

## Dependency posture

Python 3.11+ standard library only — zero third-party runtime
dependencies. There is no package-registry supply chain to audit, and
updating Python updates the whole stack. `pytest` is a development
dependency only and is not needed to run the product.

## Reporting issues

If you find a security problem, please report it privately to the
vendor (TITAN Software Labs) with reproduction steps, and avoid
posting guest data in the report. Include the HotelDesk Pro version
(`hoteldesk --help` / package metadata) and your Python version.
