# KeyDesk Pro — build report

Version 1.0.0, TITAN Software Labs. Python 3.11+ standard library
only, single SQLite file.

## What was built

- `src/keydesk/domain.py` — pure rules: eight job kinds with
  per-kind pipelines, key types/origins, keyway profiles,
  master-key hierarchy, safe-opening methods, VIN validation,
  money/bps/VAT helpers.
- `src/keydesk/store.py` — SQLite store: WAL, foreign keys,
  serialized access, BEGIN IMMEDIATE transactions, high-water
  sequence counters, retired identifiers, corrupt/foreign file
  refusal.
- `src/keydesk/services.py` — all business logic: customers with
  credit accounts; jobs (key cutting, callouts with ID-verification
  gate, installation, rekey, master-key, safe, automotive with VIN,
  lock repair); restricted blanks and masked code records with
  logged reveal; master-key systems and key registry; inventory
  with logged stock moves; retail with discounted-share returns;
  deposits/payments/refunds (capped, concurrency-safe, idempotent);
  gift cards with exactly-once ledger; sequential VAT invoices with
  supplementary/credit/void; claims with aggregate cap; unclaimed
  storage/warnings/disposal; assignments, shifts, payroll with rate
  snapshots; staff licence/insurance expiry warnings; idempotent
  demo seeding.
- `src/keydesk/reports.py` — 16 reports, money grouped by currency,
  including end-of-day drawer reconciliation and a callout report
  that surfaces open callouts without ID verification.
- `src/keydesk/io_csv.py` — CSV export (11 tables, formula-injection
  escaping) and all-or-nothing import (customers, staff, services,
  inventory); JSON backup with semantic validation on restore
  (schema, types, enums, references, job totals, ledger sums, claim
  caps, VAT splits, callout ID gate) and counter/retired-identifier
  merging so numbers are never reissued.
- `src/keydesk/cli.py` — 126 commands, JSON output, `--db` /
  `KEYDESK_DB`.
- `src/keydesk/web.py` — localhost read-only dashboard (127.0.0.1,
  Host allowlist, GET only, HTML escaping, security headers).
- Packaging: `install.bat`, `run.bat`, `build-exe.bat`,
  `launcher.py`, `pyproject.toml`, `LICENSE`,
  `examples/demo-data.json` (demo locksmith shop: 4 customers,
  3 staff, 12 services, 9 inventory items, 1 master system, 5 jobs
  across key cutting / callout / rekey / automotive / safe).

## Verified

- Test suite: **356 tests, all passing**
  (`PYTHONPATH=src python3 -m unittest discover -s tests`),
  covering domain validation, customers/staff/catalog, inventory
  and restricted blanks, master-key registry, job pipelines and
  domain guards (ID gate, code-cut authorization, VIN, destructive
  safe opening), money (caps, concurrency, idempotency scope,
  refund routes), gift cards, retail returns, invoices, claims,
  payroll snapshots, all 16 reports, CSV import/export, backup
  tamper rejection and number non-reissue after restore, CLI flows
  and dashboard host/method/escaping rules, plus generated matrix
  coverage across job kinds, rush levels, key types, categories,
  keyway profiles, roles, levels, callout reasons, safe methods,
  key origins and warning channels.
- CLI command count: **126** (counted from the command registry,
  uniqueness asserted in tests).
- Smoke test in a clean temp directory: `init`, `demo` (seeded
  4/3/12/9/1/5), `report-summary`, `job-list --kind callout`,
  customer add, key-cutting job create (ticket J-000006),
  deposit collect, advance, `backup` → `restore` into a second
  database (6 jobs verified), CSV export. All succeeded.

## Known gaps / honest limits

- Piece-rate payroll is per finished assignment on the job
  subtotal; multiple assignments on one job each earn piece rate.
- Commission uses the member's current commission rate (hourly and
  piece rates are snapshotted; commission rate is not).
- Code records are masked and access-logged, but the SQLite file is
  not encrypted; shops must protect it at OS level.
- No dispatch routing, maps, SMS, card processing, cloud sync or
  multi-branch support (by design for 1.0.0).
- Retail sale lines store the discounted share as the line total;
  the pre-discount unit price is retained on the line.
- The JSON backup is unsigned: restore validation rejects
  inconsistent or tampered data, but a hand-edited backup that
  is fully self-consistent will restore. Protect backup files
  like the database itself; validation proves consistency, not
  authorship.
