# HotelDesk Pro — Build Report

Date: 2026-12-19. Built by a real subagent team (5 builders: core,
services, reports/CSV, CLI/web, docs) plus independent QA, an
adversarial reviewer, and a fixer. All documentation in English only.
Fictional demo data only; no personal details.

## Product

Local-first hotel / guesthouse management for small properties:
room types and rooms, seasonal rate rules with priority resolution,
guests, conflict-safe reservations (half-open nights, capacity and
overlap protection), price quotes with tax, folio charges and
payments, deposits, cancellation/no-show fee policy with a
first-night rate snapshot, check-in/check-out, housekeeping tasks,
maintenance tickets, occupancy / ADR / RevPAR reporting, channel
mix, arrears, CSV import/export, CLI and a token-secured local web
dashboard. Python standard library only, SQLite storage, integer
cents for all money.

## Verification

- Builders: 433 tests passing across domain/store, services,
  reports/CSV and CLI/web.
- Independent QA: full suite green, end-to-end CLI flow, hand-checked
  money (seasonal rate + 10% tax, folio balance, cancellation tiers,
  no-show fee), CSV round-trip byte-identical for all 10 tables.
  One documentation defect found (flag spelling) and fixed.
- Independent adversarial review: NO-GO with 1 critical (CSRF in
  tokenless web mode), 3 high (Host allowlist prefix bypass, CSV
  import race, fee recomputation/backdating), 5 medium and 5 low
  findings.
- Fixer: all findings fixed with 72 regression tests.
- Final: 505 tests passed, 8 subtests passed, verified by the lead.

## Packaging

Packaged as `hoteldesk-pro.zip` with `install.bat`, `run.bat`,
`build-exe.bat` (PyInstaller single-file EXE on Windows), launcher and
English README. Listed at $49. No prebuilt EXE: the build machine is
Linux without Wine, so the EXE is produced on Windows by
`build-exe.bat`.
