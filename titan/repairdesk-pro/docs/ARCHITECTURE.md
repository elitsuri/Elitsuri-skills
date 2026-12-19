# RepairDesk Pro — Architecture

## Overview

A single Python package (`src/repairdesk/`) using only the standard
library, persisting to one SQLite file. Two front ends (CLI and local
web UI) share the same service layer, so business rules exist exactly
once.

```
CLI (cli.py) ──────┐
                   ├──> services.py ──> store.py ──> SQLite file
Web UI (web.py) ───┤         │
                   └──> reports.py ───┘
        domain.py / errors.py  (validation, workflow table, exceptions)
        io_csv.py              (import/export)
```

## Modules

- **domain.py** — pure rules with no I/O: status/priority/payment-method
  vocabularies, the allowed-transition table, money/date/text
  validation and bounds, due-date defaults. Unit-testable in isolation.
- **errors.py** — `RepairDeskError` base with `ValidationError`,
  `NotFoundError`, `ConflictError`. Front ends map these to CLI exit
  code 2 or HTTP 4xx; messages are safe to show the user.
- **store.py** — SQLite schema and row access (`Store` class plus
  `list_customers` / `list_parts` / `list_tickets`-style queries).
  Owns transactions; stock decrement and cancellation restock happen
  inside single transactions so they cannot half-apply.
- **services.py** — use cases: open/assign tickets, change status,
  estimates, parts usage, payments, warranty claims, archiving, and
  `ticket_detail`. Enforces workflow, capacity, approval, and warranty
  rules on top of the store.
- **reports.py** — read-only aggregates: `dashboard`, `overdue`,
  `arrears`, workload, revenue, turnaround, low stock. Reports never
  mutate.
- **io_csv.py** — CSV import/export with formula-injection guarding,
  header validation, row-level error collection, duplicate-payment
  detection, and size/row bounds.
- **cli.py** — argument parsing and presentation only. Parses decimal
  money strings to cents, formats cents back, prints tables or JSON,
  and translates `RepairDeskError` to exit code 2.
- **web.py** — `ThreadingHTTPServer`-based local UI/API. Imports the
  sibling modules lazily and opens a **fresh `Store` per request**
  (SQLite connections are not shared across threads), closing it after
  the response. Renders server-side HTML with every user-derived value
  escaped; the JSON API mirrors reads plus status change.

## Data model

Tables mirror the entities in SPEC.md: customers, technicians,
devices, parts, tickets, ticket_parts (with price snapshot and
`stock_returned` flag), payments, ticket_events (audit history).
Money columns are integer cents (`*_cents`). Dates are ISO
`YYYY-MM-DD` text; timestamps ISO seconds. Uniqueness (customer email,
part SKU, device serial) is enforced case-insensitively where the spec
requires, among non-empty values.

Key invariants:

- Ticket total = labor + Σ non-returned part lines (qty × snapshot).
- Balance = total − payments; arrears = non-cancelled, non-`received`
  tickets with balance > 0.
- Warranty tickets force labor 0 and snapshot parts at 0, so balance
  is 0 by construction rather than by special-casing reports.
- Cancellation is terminal, which is what makes restock exactly-once:
  a second cancel is an illegal transition, not a second restock.

## Web request lifecycle

1. Host header checked against the allowlist (loopback names plus the
   bound host; wildcard binds require a token and accept any Host).
2. `/api/*` requires `Authorization: Bearer <token>`; browser pages
   require a server-side session from the login form. Unauthenticated
   page requests redirect to `/login`; API requests get 401 JSON.
3. Failed authentication is throttled per IP (10 failures / 5 minutes
   → 429). Bodies over 64 KB are rejected with 413 before parsing;
   malformed `Content-Length` is a 400, never a crash.
4. Form posts verify the per-session CSRF token. The API accepts the
   Bearer token only, so cookie-based CSRF cannot reach it.
5. Every response carries CSP (`default-src 'self'`), `nosniff`,
   `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and
   `Cache-Control: no-store`, with a single header block and an exact
   `Content-Length`.

`make_server(store_path, host, port, token)` returns the server without
starting it (used by tests on an ephemeral port); `serve(...)` runs it
in the foreground. Token resolution and the non-loopback refusal live
in one place (`resolve_token`) so CLI and tests share the behavior.

## Testing

`tests/` uses `unittest` against temporary SQLite files. Web tests
start the real server on an ephemeral port and exercise it over HTTP
(login flow, CSRF, Bearer API, XSS escaping, security headers,
oversized bodies, throttling, bind refusal). No test touches the
network beyond loopback.

## Packaging

The release zip contains the source tree, docs, and Windows wrappers
(`install.bat`, `run.bat`, `build-exe.bat`) plus this README. There is
nothing to compile and no dependency to vendor.
