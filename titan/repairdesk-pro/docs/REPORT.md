# RepairDesk Pro — Build Report

Date: 2026-12-19. Built by a real subagent team: 4 builders (core,
services/reports/CSV, CLI/packaging, web/docs), 1 QA agent, 1
independent adversarial reviewer, 1 fixer. All documentation in
English only; no personal data; demo data is fictional and
`DEMO`-prefixed.

## Product

Local repair-shop management for small businesses: customers,
technicians, devices, repair tickets with a guarded status workflow
and audit history, estimates with approval, parts inventory with
atomic stock handling, technician assignment with capacity limits,
payments and arrears, warranty claims, SLA/overdue, workload,
revenue and turnaround reporting, CSV import/export, and a local
token-authenticated web UI. Python 3.11+ standard library only,
single SQLite file, no telemetry.

## Verification

- Builders: 143 tests passing (domain/store 46, services/reports 62,
  CLI 20, web 15).
- QA: PASS — full suite, independent CLI end-to-end with hand-checked
  money (ready ticket total 229.00, paid 50.00, arrears 179.00),
  lifecycle, warranty claim, CSV formula-injection round trip, web
  auth smoke, English-only and privacy scans clean. Two documentation
  defects found and fixed.
- Independent reviewer: NO-GO — one critical check-then-act
  concurrency cluster (part added to cancelled ticket, cancelled
  ticket resurrected, capacity/archive races, double-cancel audit),
  warranty payment bypass, CSV import integrity bugs, and medium
  findings (Unicode case-insensitive uniqueness, stock-cap blocking
  returns, non-ASCII token crash, deep-JSON 500, unbounded integers,
  non-atomic demo seed, DB-lock handling, `--out` overwriting the
  database, web hardening gaps, CSV quote round-trip, date/unicode
  edges). All repro-verified.
- Fixer: all findings fixed with 52 new regression tests, including
  two-connection race tests. Final suite: **195 passed**, re-verified
  by the lead.

## Packaging

Packaged as `repairdesk-pro.zip` with `install.bat`, `run.bat`,
`build-exe.bat` (PyInstaller) and an English README; listed at $39.
Marketplace draft upload remains blocked by the previously recorded
account login rejection and missing payout method; no bank/tax
details were entered.
