# BookDesk Pro — Release Report

Version: 1.0.0
Date: 2026-12-19
Status: **Released 2026-12-19 after QA, independent review, and fixes.**
Values below are verified results from the final run, not placeholders.

| Item | Value |
| --- | --- |
| Total tests run | 262 |
| Tests passed / failed | 262 passed / 0 failed |
| Source lines (src/bookdesk) | 6,372 |
| Test lines (tests) | 3,647 |
| Python versions verified | 3.12 locally (CI targets 3.11 and 3.12) |
| QA outcome | PASS: full suite, end-to-end CLI scenario with hand-checked money arithmetic, web login/CSRF/booking smoke test, English-only and privacy scans, documentation spot-checks |
| Independent review outcome | Initial NO-GO (10 findings: 5 medium, 5 low; no critical or high); all 10 fixed with 49 regression tests, suite green |
| Commit | Recorded in the TITAN ledger after push (this file ships inside that commit) |
| Repository | elitsuri/Elitsuri-skills, path titan/bookdesk-pro |

## What was built

BookDesk Pro is an appointment-booking product for service businesses
(salons, clinics, repair shops, studios), implemented in Python 3.11+
using **only the standard library**, with SQLite persistence in a
single file.

- **Domain model** (`domain.py`, `errors.py`): validated frozen
  dataclasses for Customer, Service, Resource, WorkingHours, Block,
  Booking, WaitlistEntry, LedgerEntry, and Slot; integer conventions
  (cents, minutes since midnight, ISO dates, Monday=0); strict type
  validation (bool is not an int, no string coercion); control and
  bidi/format character rejection; typed error hierarchy.
- **Store** (`store.py`): SQLite schema with foreign keys and CHECK
  constraints, parameterized SQL only, `BEGIN IMMEDIATE` transactions
  with savepoint nesting, WAL journaling, thread-safe sharing.
- **Booking service** (`services.py`): buffer-aware slot search inside
  weekly working hours; conflict-safe booking (resource overlap
  including buffers, date blocks, customer double-booking) in a single
  transaction so concurrent bookings cannot both win; cancellation
  with FIFO waitlist auto-backfill that skips infeasible entries;
  complete / no-show with deposit-default fee; atomic reschedule;
  deposit, payment, refund, and deposit-refund ledger with integrity
  caps (cumulative deposits capped at the booking deposit, refunds
  capped at amounts received, no-show fee capped at price); customer
  balance; dashboard; per-resource utilization and revenue; reminders
  list; fictional, labelled, idempotent demo seed.
- **CSV interchange** (`io_csv.py`): customer/service export and import
  with exact headers, streaming bounded parsing, row-level error
  reporting, and spreadsheet formula-injection guarding (including
  `|` and `%` DDE-style prefixes) with round-trip preservation.
- **Markdown reports** (`reports.py`): dashboard, day schedule,
  utilization, customer statement, and waitlist, with full Markdown
  escaping of user-controlled text (links, images, and raw HTML cannot
  be injected through names or notes).
- **Local web UI** (`web.py`): dashboard, bookings, customers,
  services, resources, waitlist, and reports. Mandatory token
  authentication (Bearer header or login-session cookie, constant-time
  comparison, session rotation, 12-hour expiry), per-IP login
  throttling with exponential delay, capped handler threads, CSRF
  tokens on every POST, `Host` allowlist against DNS rebinding,
  256 KiB body cap, strict Content-Length validation, GET/POST only,
  HTML escaping, restrictive security headers. Refuses to start
  unauthenticated; the token never appears in URLs, links, or logs.
- **CLI** (`cli.py`): full command surface (init, seed-demo, dashboard,
  customer/service/resource, hours, block, slots, book, bookings,
  cancel, complete, no-show, reschedule, waitlist, deposit,
  deposit-refund, pay, refund, balance, reminders, report,
  export/import, serve) with strict `HH:MM`/ISO-date parsing, stable
  exit codes, `Error: ...` without tracebacks, and the web token
  accepted only from the `BOOKDESK_TOKEN` environment variable.
- **Packaging**: `pyproject.toml` (setuptools, src layout, `bookdesk`
  console script, zero dependencies), `Dockerfile` (python:3.12-slim,
  non-root user, data volume, token required at runtime),
  `.dockerignore`, `Makefile` (test/demo/serve/clean), `.gitignore`,
  GitHub Actions CI on Python 3.11/3.12 running byte-compilation and
  the unittest suite with read-only permissions.
- **Documentation** (English): README, PRD, SPEC, ARCHITECTURE,
  SECURITY, USER_GUIDE, MEETING (team decision log), this report, and
  a fictional example dataset (`examples/demo-data.json`).

## Team

Built by the TITAN Software Labs agent team, by role: product lead
(scope, contract, integration, release), Builder A (domain and store),
Builder B (services and reports), Builder C (CSV and web), Builder D
(CLI, packaging, and docs), QA (independent test pass), an independent
reviewer (pre-release code review gate), and a fixer (review
findings). Decisions and rationale are recorded in
[MEETING.md](MEETING.md).

## How to run

```bash
# Option A: install (editable), then use the console script
pip install -e .
bookdesk --db bookdesk.db seed-demo
bookdesk --db bookdesk.db dashboard

# Option B: run from source without installing
PYTHONPATH=src python3 -m bookdesk --db bookdesk.db seed-demo
PYTHONPATH=src python3 -m bookdesk --db bookdesk.db slots --service 1 --date 2026-12-21

# Web UI (token required, from the environment only)
BOOKDESK_TOKEN='replace-with-a-generated-32-plus-char-token' \
  PYTHONPATH=src python3 -m bookdesk --db bookdesk.db serve --host 127.0.0.1 --port 8000

# Tests
PYTHONPATH=src python3 -m unittest discover -s tests
```
