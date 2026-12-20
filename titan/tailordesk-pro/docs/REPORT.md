# TailorDesk Pro — Build Report

Author: TITAN Software Labs. Version 1.0.0. Price point: $49,
single-business proprietary license (see `LICENSE`).

## What was built

A complete local-first tailoring & alterations studio product in
pure Python 3.11+ standard library, single SQLite file, integer-cent
money, integer-millimetre measurements, integer milli-unit inventory
quantities, timezone-aware ISO timestamps, fail-closed validation
with stable error codes. Built following the established TITAN
desk-product pattern (WeddingDesk Pro conventions).

- `src/tailordesk/domain.py` (470 lines) — enums, settings
  (including studio `timezone`, rush/express percents, storage and
  unclaimed policy), validation, money/VAT math (strict thousands
  grouping, zero-decimal JPY), quantity parsing/formatting,
  measurement fields with plausible ranges, storage-fee accrual.
- `src/tailordesk/store.py` (444 lines) — SQLite schema v1
  (17 tables), WAL, foreign keys, re-entrant `BEGIN IMMEDIATE`
  transactions with savepoints for nested units, friendly constraint
  errors (including huge-int overflow), refusal to create a database
  in a missing directory.
- `src/tailordesk/services.py` (2,189 lines) — all business rules:
  clients; versioned measurement profiles (append-only, job-pinnable);
  tailors; price list with snapshot pricing; garment intake with
  tags unique forever and one live job per garment; guarded job
  pipeline (intake→measured→cutting→sewing→fitting→adjustments→qc→
  ready→picked-up, rework loops, unclaimed/disposed policy,
  cancel cascades to fittings/assignments); rush/express surcharges
  and discounts; deposits/balances with an unpaid-pickup guard and
  reasoned owner override; fitting scheduling with tailor/room
  conflict detection; payments with refund caps and immutable paid
  history; sequential VAT invoices (numbers never reused, paid
  records a linked payment, void removes it, paid never reopens);
  fabric/notions inventory with consumption/waste/adjustment moves,
  balance-after audit, never-negative stock and low-stock alerts;
  tailor stage assignments with piece-rate (bps of job total)
  snapshots and payroll excluding cancelled jobs; promised-date
  overdue and ready/unclaimed rail; idempotent storage-fee
  assessment into the balance; expenses; damage claims with
  settlement caps and balance-neutral payout recording. Every
  conflict/state check runs inside the transaction. Studio-local
  "today" (configurable IANA timezone) drives overdue/storage
  boundaries.
- `src/tailordesk/reports.py` (272 lines) — summary, pipeline,
  overdue, revenue by month / alteration type, tailor workload,
  client balances, expenses by category, profit summary, turnaround,
  on-time-ready rate. Money grouped by currency, never summed across
  currencies; cancelled work excluded; rates `null` when empty.
- `src/tailordesk/io_csv.py` (1,164 lines) — CSV export/import
  (clients, price list, inventory, expenses) with atomic per-row
  savepoints, physical line numbers, BOM tolerance, duplicate
  warnings/`skip_duplicates`, spreadsheet formula-injection
  escaping on export; JSON backup/restore with full semantic
  validation (all 17 tables, known columns/settings, enums, dates,
  money ranges, strict types, cross-field consistency including
  unique garment tags/invoice numbers and invoice arithmetic) in a
  scratch database before an atomic replace, and an explicit
  confirmation to restore an empty backup over live data.
- `src/tailordesk/cli.py` (1,203 lines) — 97 argparse commands
  including edit/delete/deactivate for every core entity, JSON
  output, coded errors (exit 1; usage errors exit 2), atomic
  idempotent demo seed that refuses a non-empty database without
  `--force`, `serve --open`.
- `src/tailordesk/web.py` (300 lines) — read-only localhost
  dashboard (127.0.0.1 / localhost / ::1, Host validation against
  DNS rebinding, HTML escaping, security headers, no external
  assets, low-stock and mixed-currency warnings).
- `examples/demo-data.json` — demo studio (4 clients, 6 garments,
  6 jobs across the pipeline including an overdue job and a
  ready job accruing storage, 4 tailors, 8 price items, 6 inventory
  items, fittings, deposits, expenses) used by `demo`.
- `install.bat` (prefers the `py` launcher, detects the Microsoft
  Store python stub), `run.bat` (pauses only for interactive
  no-argument errors, otherwise returns the CLI exit code),
  `build-exe.bat` (pinned PyInstaller), `launcher.py` (no arguments
  = dashboard with `--open`, like `run.bat`), `pyproject.toml`,
  `README.md`, `LICENSE`, `docs/MEETING.md`, this report.

## Verification

Test suite: **379 tests, all passing**.

```bash
cd tailordesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 379 tests ... OK
```

Coverage areas: domain money/quantity/measurement validation and
VAT/storage math; settings; clients and versioned measurements;
tailors; price list; garment tags (unique forever, including after
pickup); job creation (owner checks, garment-busy, rush/discount,
price snapshots); job lines; full pipeline transitions and illegal
skips; unpaid-pickup guard and override; overdue/ready lists;
storage-fee assessment (idempotent, incremental, grace period),
unclaimed and disposal windows; fitting tailor/room conflicts,
back-to-back, cancellation freeing slots, rescheduling; payments,
scheduled receivables, refund caps, immutable paid history;
sequential invoices (number reuse after void, VAT, job invoicing
with rush/discount, paid/void lifecycle); inventory consumption,
never-negative stock, low-stock alerts, move audit; assignments,
piece-rate defaults, payroll piece+hourly, cancelled exclusion,
mark-paid immutability; expenses; damage claims (caps, closed
states, balance-neutral settlement); reports (mixed currencies,
null rates, on-time/turnaround); CSV round-trips, bad rows, BOM,
duplicates, formula injection; backup/restore validation (wrong
app, bad JSON, missing tables, bad enums/types, broken references,
duplicate tags, invoice arithmetic, live data intact after failed
restore, empty-backup confirmation); CLI demo/full flow/error
contract/report variants; web rendering, escaping, 403/404/405,
non-loopback refusal; timezone behaviour; hostile input.

Smoke tests (manual, this build): `launcher.py demo` seeded
4 clients / 6 garments / 6 jobs and was idempotent on re-run;
`report summary`, `jobs-overdue` and `jobs-ready` returned correct
JSON (ready job shows 600 cents accrued storage); the web dashboard
served HTTP 200 on `/`, `/jobs`, `/clients` and `/reports` in the
test suite and stopped cleanly.

## Known limitations

- Web dashboard is read-only; data entry is CLI-only.
- Single studio/location, no sync, no online booking, no payment
  processing, no email/SMS.
- Reports group money by currency; no conversion between them.
- Storage/disposal policy is fixed by settings; exceptions use the
  reasoned unpaid-pickup override.
- No pattern drafting/CAD; measurements are recorded, not drafted.

## Independent review fixes

An independent adversarial review (`docs/REVIEW.md`, 6/10) found
4 Critical, 9 Major and 8 Minor defects; all are fixed, each with
a regression test in `tests/test_review_fixes.py` (28 tests,
including 12 crafted-backup mutations under M4):

- Critical: accrued-but-unassessed storage fees now join the
  balance and block pickup (C1); paying an assessed storage fee
  settles it instead of double-charging, and manual storage
  payments are credited (C2, via an explicit charge flag on
  assessed fee rows); ready/unclaimed jobs cannot be repriced,
  emptied or re-rushed (C3); settled/rejected claims are fully
  immutable (C4).
- Major: one live invoice per job, no invoicing cancelled jobs,
  invoice payment records only the outstanding balance so
  deposits are not re-collected (M1); voiding a paid invoice is
  refused when refunds were paid against it (M2); invoice-number,
  tag, price-code, SKU and measurement-version high-water marks
  survive deletes and restores (M3/m2); backup restore validates
  cross-field consistency (discount/refund caps, identity
  grammar, live-job/invoice uniqueness, VAT arithmetic, fitting
  clashes, inventory reconciliation, ownership, claim rules,
  measurement ranges, settings normalisation/completion) (M4);
  hourly payroll rate is snapshotted at completion and jobs with
  done/paid assignments cannot be deleted (M5); client balances,
  pipeline and revenue-by-alteration are grouped by currency in
  the service, reports and web pages (M6); cancelled
  fittings/assignments cannot be resurrected and fitting edits
  enforce duration/active-tailor/live-job/room-normalisation
  rules (M7); status dates cannot precede intake/ready dates
  (M8); money held on cancelled jobs is a visible liability and
  summary/revenue agree (M9).
- Minor: exact discount allocation for multi-quantity invoice
  lines (m1); deposit percent snapshotted per job (m3); stock
  move signs are validated and consumption against terminal jobs
  is refused (m4); CSV oversized fields are coded errors, the
  active flag round-trips, apostrophe-formula names round-trip,
  duplicate detection is exact, empty headers are rejected (m5);
  strict dashboard Host validation including `localhost.` (m6);
  invoice line/total money caps (m7); unpaid refunds are not
  overdue receivables, zero settlements are rejected everywhere,
  and profit-summary payroll is month-scoped (m8).

Schema additions are additive with migration for older database
files (job deposit-percent snapshot and disposal date, payment
charge flag, assignment hourly-rate snapshot, internal
high-water/tombstone settings); older backups restore with the
old semantics as defaults. One pre-existing test was updated to
the corrected behaviour (unclaimed pickup now settles accrued
storage first), and the demo seed now intakes the ready job
before its ready date.
