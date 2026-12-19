# SalonDesk Pro - Security

SalonDesk Pro is local-first software. Its security model is simple
on purpose: your data is in one file on your machine, the CLI makes
no network calls at all, and the web dashboard is a local tool for a
trusted network - not a public website. This document states what
is protected, how, and where the boundary is.

## Threat model

In scope:

- Someone on the salon network (or, if misconfigured, beyond it)
  reaching the dashboard without authorisation.
- A malicious web page in a staff browser trying to make the
  dashboard perform actions (cross-site request forgery) or trick
  it via DNS rebinding / hostile Host headers.
- Spreadsheet formula injection through exported CSV files opened
  by the owner or an accountant.
- Accidental data loss or silent corruption: partial writes,
  double-bookings, negative stock, overpayments.
- Curious hands on a shared computer reading the database file.

Out of scope:

- An attacker who already controls the salon computer or its OS
  account. Anyone who can read the database file can read the data;
  protect the machine itself.
- Internet-facing deployment. The dashboard has no TLS of its own
  and must not be port-forwarded to the public internet.
- Payment-card security: the software never sees card numbers, so
  card handling stays entirely with your payment terminal provider.

## Token authentication

- The dashboard always requires a token. It comes from the
  `SALONDESK_TOKEN` environment variable when set; otherwise the
  server generates a fresh random token at startup and the `serve`
  command prints it. The token is never stored in the database.
- Default bind is `127.0.0.1:8765` (this computer only). Before
  binding to any non-loopback address (for example `--host
  0.0.0.0` for the salon LAN), set your own `SALONDESK_TOKEN` of
  24 or more random characters; a generated token printed in a
  terminal or container log is easy to leak and changes on every
  restart.
- Sign-in compares the submitted token in constant time (as bytes,
  so non-ASCII input is a clean refusal, never an error page). A
  token you supply must be at least 16 characters. There is one
  token for the salon, not per-person accounts; treat it like the
  shop key. Rotate it by restarting the server with a new value;
  cookies derived from the old token stop working.
- The token is submitted by POST to `/login`, never in a URL, so it
  does not land in browser history, bookmarks, or proxy logs. A
  token in a `/login?token=...` URL is not accepted. Repeated
  failed sign-ins (20 within a minute from one address) lock that
  address out with HTTP 429 until the window passes.
- Keep the token out of shell history, screenshots, source control,
  and shared documents. On Windows, set it in the environment of
  the session that launches `serve`, not in a file in the package
  folder.

## Sessions and CSRF

- After sign-in, the browser holds a cookie whose value is an
  HMAC of the token - never the token itself - marked `HttpOnly`
  and `SameSite=Strict` with a 12-hour `Max-Age`. The built-in
  server is plain HTTP, so the cookie has no `Secure` flag there;
  behind a TLS reverse proxy that sends `X-Forwarded-Proto: https`
  the `Secure` flag is added. API clients may instead send the
  token as an `Authorization: Bearer` header.
- Every state-changing form carries a CSRF token derived by HMAC
  from the access token, verified in constant time before acting.
  Combined with `SameSite=Strict`, a hostile page in another tab
  cannot ride a signed-in session to book, cancel, or charge.
- On a loopback bind, Host headers are validated against loopback
  names, which blunts DNS-rebinding attacks against a local
  server. Request bodies are capped at 64 KB. Ambiguous request
  framing (`Transfer-Encoding`, conflicting/invalid/oversized
  `Content-Length`, a body on a GET) is rejected or consumed and
  the connection closed, so bytes can never be reinterpreted as a
  second request (request smuggling).

## Response headers and output safety

- Dashboard responses send a restrictive `Content-Security-Policy`
  (self only, no external scripts or styles), `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`.
- All client-supplied text (names, notes, descriptions) is
  HTML-escaped on render. A client named with angle brackets is
  data, never markup.
- Error pages show the domain refusal message without stack traces,
  file paths, or SQL. Unexpected internal errors render a generic
  "Internal error." page, never raw exception text.

## CSV formula injection

Client names and notes are free text. If a name began with `=`, `+`,
`-`, `@`, or `|` - including after leading whitespace, which
spreadsheets skip - a spreadsheet could interpret the exported
cell as a formula. CSV export therefore neutralises such cells
(prefixing them so spreadsheets treat them as text), and import
reverses that neutralisation so round-trips preserve the original
value. Imports also validate every row against the domain
invariants before writing, so a tampered file cannot load negative
stock, impossible balances, or unknown statuses. Treat exports as
sensitive regardless: they contain client contact details and
balances.

## Localhost and LAN guidance

- Prefer the default loopback bind and use the dashboard on the
  salon computer itself.
- If front desk needs it on another machine, bind to the LAN only
  (`--host 0.0.0.0` with your own strong `SALONDESK_TOKEN`),
  restrict the port with the OS firewall to the salon network, and never forward
  the port from your router to the internet.
- The dashboard speaks plain HTTP. On a trusted salon LAN that is a
  reasonable trade-off; if you need access from outside, put a
  reverse proxy with TLS and its own authentication in front, or
  use a VPN - do not expose the dashboard directly.
- Docker: the container binds `0.0.0.0:8765` inside the container,
  so set `SALONDESK_TOKEN` there too
  (`docker run -e SALONDESK_TOKEN=<long-random-token> ...`);
  otherwise a random token is generated and printed in the
  container logs. Publish the port only to the interface you intend
  (`-p 127.0.0.1:8765:8765` for this machine only).

## Data file and backups

- The database is a single SQLite file. Protect it with OS
  account security and disk encryption; anyone who can read the
  file can read the salon's data.
- Back up with `snapshot-export` (or copy the database file while
  the server is stopped) and keep at least one copy off the salon
  machine, in a place only you can read. A backup contains
  everything, including client contact details - encrypt it if it
  leaves your control.
- Imports are all-or-nothing. CSV import appends to one
  whitelisted table; snapshot import replaces all data and runs a
  foreign-key check before committing, so a damaged or tampered
  snapshot cannot half-load. Because snapshot import overwrites,
  restore into a fresh database file unless replacement is what
  you intend.
- Demo data is fictional. Never type real client details into a
  demo database you might share, and never share your real database
  or exports as a "sample".

## What SalonDesk Pro does not do

- It does not process payments, store card numbers, or connect to
  banks or payment providers. It records payments you took by other
  means.
- It does not send SMS, email, or chat messages, and it makes no
  outbound network calls: no telemetry, no update checks, no
  activation server, no analytics.
- It does not provide per-user accounts, roles, or an audit log of
  which person performed an action. The token identifies the salon,
  not an individual. Stock movements record their reasons, but
  not who typed them.
- It is not a certified tax, invoicing, or privacy-compliance
  system. VAT figures are computed exactly as documented, but
  filing duties remain yours.
