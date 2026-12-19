# ShiftDesk Pro — Release Report

Version: 1.0.0
Date: 2026-12-19
Status: **Released 2026-12-19 after QA, independent review, and fixes.**
Values below are verified results from the final run, not placeholders.

| Item | Value |
| --- | --- |
| Total tests run | 182 |
| Tests passed / failed | 182 passed / 0 failed |
| Python versions verified | 3.12.3 locally (CI targets 3.11 and 3.12) |
| Independent review outcome | Initial NO-GO (15 findings) + 1 QA defect; all fixed with 42 regression tests, suite green |
| Commit | Recorded in the TITAN ledger after push (this file ships inside that commit) |
| Repository | elitsuri/Elitsuri-skills, path titan/shiftdesk-pro |

## What was built

ShiftDesk Pro is a workforce shift-scheduling product for small
businesses, implemented in Python 3.11+ using **only the standard
library**, with SQLite persistence in a single file.

- **Domain model** (`domain.py`, `errors.py`): validated frozen
  dataclasses for Employee, Availability, TimeOff, ShiftTemplate, Shift,
  Assignment, and SwapRequest; integer conventions (cents, minutes since
  midnight, ISO dates, Monday=0); typed error hierarchy.
- **Store** (`store.py`): SQLite schema with foreign keys and CHECK
  constraints, parameterized SQL only, `BEGIN IMMEDIATE` transactions
  with nesting, WAL journaling, thread-safe sharing.
- **Scheduler service** (`services.py`): idempotent shift generation from
  templates; seven-rule eligibility engine with human-readable reasons;
  greedy scarcity-first, fairness-scored, deterministic auto-assignment
  with per-reason unfilled reporting; manual assign with bounded
  `--force` override, unassign, confirm/decline; swap lifecycle with
  approval-time revalidation and atomic assignment move (targeted and
  open swaps); time-off lifecycle with conflict reporting on approval;
  labor-cost forecasting with 1.5x overtime beyond 40 h/week in exact
  integer cents; coverage and per-employee hours; fictional, labelled,
  idempotent demo seed.
- **CSV interchange** (`io_csv.py`): employee/template export and import
  with exact headers, strict bounded parsing, row-level error reporting,
  and spreadsheet formula-injection guarding with round-trip preservation.
- **Markdown reports** (`reports.py`): weekly schedule, coverage, labor
  cost, employee hours, and dashboard, with Markdown escaping of all
  user-controlled text.
- **Local web UI** (`web.py`): dashboard, employees, schedule
  (generate/auto-assign/publish), shifts (assign/unassign), swaps, time
  off, and reports. Mandatory token authentication (Bearer or
  login-session cookie, constant-time comparison, session rotation),
  CSRF tokens on every POST, `Host` allowlist against DNS rebinding,
  256 KiB body cap, GET/POST only, HTML escaping, restrictive security
  headers. Refuses to start unauthenticated.
- **CLI** (`cli.py`): full command surface (init, seed-demo, dashboard,
  employee, availability, template, generate, auto-assign, shifts,
  assign/unassign/confirm/decline, publish, swap, time-off, report,
  export/import, serve) with strict `HH:MM`/ISO-date parsing, stable exit
  codes, `Error: ...` without tracebacks, and the web token accepted only
  from the `SHIFT_DESK_TOKEN` environment variable.
- **Packaging**: `pyproject.toml` (setuptools, src layout, `shiftdesk`
  console script, zero dependencies), `Dockerfile` (python:3.12-slim,
  non-root user, data volume, token required at runtime), `Makefile`
  (test/demo/serve/clean), `.gitignore`, GitHub Actions CI on Python
  3.11/3.12 running byte-compilation and the unittest suite.
- **Documentation** (English): README, PRD, SPEC, ARCHITECTURE, SECURITY,
  USER_GUIDE, MEETING (team decision log), this report, and a fictional
  example dataset (`examples/demo-data.json`).

## Team

Built by the TITAN Software Labs agent team, by role: product lead
(scope, contract, integration, release), Builder A (domain and store),
Builder B (services and reports), Builder C (CSV and web), Builder D
(CLI, packaging, and docs), QA (independent test pass), and an
independent reviewer (pre-release code review gate). Decisions and
rationale are recorded in [MEETING.md](MEETING.md).

## How to run

```bash
# Option A: install (editable), then use the console script
pip install -e .
shiftdesk --db demo.db init
shiftdesk --db demo.db seed-demo
shiftdesk --db demo.db dashboard

# Option B: straight from source, no install
PYTHONPATH=src python3 -m shiftdesk --db demo.db seed-demo
PYTHONPATH=src python3 -m shiftdesk --db demo.db dashboard

# Web UI (token from the environment only; refuses to start without it)
SHIFT_DESK_TOKEN="<a long random value>" \
    shiftdesk --db demo.db serve --host 127.0.0.1 --port 8000

# Tests
PYTHONPATH=src:tests python3 -m unittest discover -s tests -v
# or: make test
```

Docker: `docker build -t shiftdesk-pro .` then run with
`-e SHIFT_DESK_TOKEN=... -p 8000:8000 -v shiftdesk-data:/data`
(see README for the `--allowed-host` guidance when serving under a
custom hostname).

## Verification

- Test suite: **182** tests, **182** passed (140 build tests + 42
  security/regression tests), final full run by the product lead.
- Coverage areas: domain validation, store CRUD/transactions, eligibility
  matrix, auto-assignment fairness/determinism/unfilled reasons,
  swap/time-off lifecycles, overtime math boundaries, CSV round trips
  and hostile inputs, report content/escaping, web auth/CSRF/Host/body
  limits, CLI end-to-end flows and clean-error guarantees.
- Independent review: initial **NO-GO** — 15 findings (cancelled-shift
  resurrection via publish/swap, auto-assign reviving declined
  assignments, unbounded report range, weak-token/CSRF-oracle, Bearer
  session leak, lock-contention tracebacks, nested-transaction rollback,
  case-normalization split, bad-input tracebacks, hidden time-off
  conflicts, control-character injection, CSV round-trip corruption, and
  hardening gaps) plus one QA display defect. All were fixed and covered
  by regression tests before release; no finding was accepted as-is.
- Manual smoke check: seed demo → dashboard → generate/auto-assign →
  reports → CSV round trip → authenticated web UI. Confirmed by QA
  end-to-end (CLI and real HTTP) before release.

## Limitations

Stated plainly, as in the README and SECURITY.md:

- Single operator, single business: one shared web token, no
  per-employee accounts, roles, or audit log.
- Labor cost is a planning forecast (40 h / 1.5x overtime default), not
  payroll, tax, or jurisdiction-specific labor-law compliance.
- Greedy auto-assignment is fair and deterministic, not globally optimal;
  unfilled slots are explained, and manual assign/swap is the remedy.
- No notifications, time-clock, overnight (midnight-crossing) shifts,
  multi-location, or time-zone support in v1.
- Availability windows are additive via the CLI; there is no
  remove/edit-window command yet. CSV covers employees/templates only.
- The database file and backups are not encrypted by the application;
  the built-in web server is plain HTTP with no login rate limiting —
  keep it on loopback or behind a TLS reverse proxy (SECURITY.md §7).
- No schema-migration framework yet; v1 schema only.

## Follow-ups

Priority candidates after v1, per PRD §6 and MEETING.md open risks:
availability editing, employee notifications on publish, per-employee
accounts with audit log, login rate limiting, overnight-shift modeling,
rest-period rules, ICS calendar export, and schema migrations when the
first schema change lands.
