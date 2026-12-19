# InvoiceDesk Pro — Release Report

Version: 1.0.0
Date: 2026-12-19
Status: **Released 2026-12-19 after QA, independent review, and fixes.**
Values below are verified results from the final run, not placeholders.

| Item | Value |
| --- | --- |
| Total tests run | 304 |
| Tests passed / failed | 304 passed / 0 failed |
| Source lines (src/invoicedesk) | 6,056 |
| Test lines (tests) | 4,020 |
| Files shipped | 30 |
| Python versions verified | 3.12 locally (CI targets 3.11 and 3.12) |
| QA outcome | Initial FAIL on one money defect (credit note after partial payment could drive balance negative); all six QA checks otherwise passed |
| Independent review outcome | Initial NO-GO (7 medium, 8 low findings); all 15 fixed with 29 regression tests, suite green |
| Commit | Recorded in the TITAN ledger after push (this file ships inside that commit) |
| Repository | elitsuri/Elitsuri-skills, path titan/invoicedesk-pro |

## What was built

InvoiceDesk Pro is an invoicing product for small businesses and
freelancers, implemented in Python 3.11+ using **only the standard
library**, with SQLite persistence in a single file.

- **Domain model** (`domain.py`, `errors.py`): validated frozen
  dataclasses for Client, CatalogItem, LineInput, DocumentLine,
  Document (quote / invoice / credit note), Payment,
  RecurringTemplate, and RecurringLine; integer conventions (cents,
  basis points, ISO dates); strict type validation (bool is not an
  int, no string coercion); control and bidi/format character
  rejection; half-up per-line money math (discount, then tax);
  weekly/monthly period arithmetic with month-end clamping.
- **Store** (`store.py`): SQLite schema with foreign keys and CHECK
  constraints, parameterized SQL only, `BEGIN IMMEDIATE` transactions
  with savepoint nesting, WAL journaling, thread-safe sharing,
  per-kind/per-year document numbering (`INV/QTE/CRN-YYYY-NNNN`),
  audit log recording table/record/action only (never values),
  database file restricted to mode 0600 where the OS allows.
- **Billing service** (`services.py`): quote lifecycle
  (draft, sent, accepted, rejected, expired, convert to invoice);
  invoice issue with payment-terms due dates; derived status
  (issued, partially paid, paid, overdue); payments capped at the
  outstanding balance inside the transaction; credit notes capped at
  the current balance (gross minus payments minus prior credits) so
  a balance can never go negative; void rules (blocked by payments or
  any issued credit note); recurring templates generating draft
  invoices idempotently, capped at 24 periods per run; dashboard
  aggregates grouped by currency (never summed across currencies);
  fictional, labelled, idempotent demo seed.
- **Markdown reports** (`reports.py`): dashboard, aging buckets
  (current, 1-30, 31-60, 61-90, 91+ days), dunning stages (gentle /
  firm / final notice; report only, sends nothing), revenue and tax
  by month, client statement, printable single-document view, with
  full Markdown escaping of user-controlled text.
- **CSV interchange** (`io_csv.py`): client/item export and import
  with exact headers, bounded streaming parsing, row-level error
  reporting (good rows import, bad rows are listed), spreadsheet
  formula-injection guarding with exact round-trip preservation, and
  an invoice summary export.
- **Local web UI** (`web.py`): dashboard, clients, items, documents,
  document detail, aging/dunning reports. Mandatory token
  authentication (Bearer header or login-session cookie, constant-time
  comparison, session rotation, 12-hour expiry, separate anonymous /
  authenticated session caps), per-IP throttling of failed logins and
  failed Bearer tokens with exponential delay, capped handler threads,
  per-connection read timeout, CSRF tokens on every POST, `Host`
  allowlist against DNS rebinding in every mode, connection close on
  any response sent before the request body is read (no request
  desync), 256 KiB body cap, strict Content-Length validation,
  GET/POST only, HTML escaping, restrictive security headers on every
  response including errors. Refuses to start unauthenticated; the
  token never appears in URLs, links, or logs. Optional `Secure`
  cookie flag for TLS-terminating proxy deployments.
- **CLI** (`cli.py`): full command surface (init, seed-demo,
  dashboard, client/item, quote create/send/accept/reject/expire/
  convert, invoice create/issue/void/list/show, credit
  create/issue/void, pay, payments, template create/list/generate,
  reports, export/import, serve) with strict parsing, stable exit
  codes, `Error: ...` without tracebacks, bounded import reads, and
  the web token accepted only from the `INVOICEDESK_TOKEN`
  environment variable.
- **Packaging**: `pyproject.toml` (setuptools, src layout,
  `invoicedesk` console script, zero dependencies), `Dockerfile`
  (python:3.12-slim, non-root user, data volume, token required at
  runtime), `.dockerignore`, `Makefile` (test/demo/serve/clean),
  `.gitignore`, GitHub Actions CI on Python 3.11/3.12 running
  byte-compilation and the unittest suite with read-only permissions.
- **Documentation** (English): README, PRD, SPEC, ARCHITECTURE,
  SECURITY, USER_GUIDE, MEETING (team decision log), this report, and
  a fictional example dataset (`examples/demo-data.json`).

## Verification evidence

- Full suite: `PYTHONPATH=src python3 -m unittest discover -s tests`
  — 304 tests, OK (domain/store 91, services/reports 78, CSV/web 55,
  CLI 51, security-fix regressions 29).
- QA end-to-end CLI scenario with hand-checked arithmetic (discount,
  tax, half-up rounding, partial payment, credit, final payment to a
  zero balance) matched exactly; web login/CSRF/Host smoke test
  passed; English-only and personal-data scans clean (only em/en
  dash punctuation is non-ASCII); CSV formula-injection round-trip
  byte-identical.
- QA and the independent reviewer both reproduced the negative-balance
  credit defect before the fix; after the fix, an over-balance credit
  is rejected with a clear error and an exact-balance credit settles
  the invoice to `paid` with balance 0 (re-verified by the lead).
- Reviewer findings fixed include Bearer throttling, request-desync
  connection handling, slowloris timeouts, session-flood isolation,
  oversized CSV numerals, CLI `--db` parsing, bounded import reads,
  huge-ID handling, IPv6 binding, per-document line caps, and CSV
  quote round-trip preservation.

## Team

Built by the TITAN Software Labs agent team, by role: product lead
(scope, contract, integration, release), Builder A (domain and
store), Builder B (services and reports), Builder C (CSV and web),
Builder D (CLI, packaging, and docs), QA (independent test pass), an
independent reviewer (pre-release code review gate), and a fixer
(review findings). Decisions and rationale are recorded in
[MEETING.md](MEETING.md).

## How to run

```bash
# Option A: install (editable), then use the console script
pip install -e .
invoicedesk --db invoicedesk.db seed-demo
invoicedesk --db invoicedesk.db dashboard

# Option B: run from source without installing
PYTHONPATH=src python3 -m invoicedesk --db invoicedesk.db seed-demo
PYTHONPATH=src python3 -m invoicedesk --db invoicedesk.db report aging

# Web UI (token required, from the environment only)
INVOICEDESK_TOKEN='<at least 16 characters>' \
  PYTHONPATH=src python3 -m invoicedesk --db invoicedesk.db serve --host 127.0.0.1 --port 8000

# Tests
PYTHONPATH=src python3 -m unittest discover -s tests
```
