# ConstructionDesk Pro — Build Report

Date: 2026-12-19. Built by TITAN Software Labs: 4 builder agents
(core, CLI/CSV/reports, web, docs/packaging), independent QA,
independent security/code reviewer, and a fixer agent.

## Product

Local-first construction project management for small contractors:
clients, projects/sites with contract value and status workflow,
budget lines versus actual expenses, tasks and milestones with
dependency gating, subcontractors and subcontracts, materials
planned/received/used with shortage tracking, expenses with
reason-required voids, change orders whose approval adjusts the
revised contract, progress invoices capped at the revised contract
with automatic numbering, payments with overpay protection,
balances and arrears, safety checks with corrective actions, daily
site logs, reports (dashboard, budget vs actual, arrears, schedule,
shortages, subcontractor workload, monthly cashflow), CSV
export/import with cross-table invariant validation, a full CLI and
a token-authenticated local web dashboard. Python standard library
only, SQLite, integer-cents money, data stays on the machine.

## Verification

- 634 automated tests pass (domain/store, services, CLI/CSV,
  reports, web over real HTTP, regression suite).
- Independent QA: full E2E CLI with hand-checked money (revised
  contract 128500.00, invoiced 55000.00, paid 40000.00, outstanding
  15000.00), dependency gating, invoice cap, overpay refusal, CSV
  round-trip, web login smoke, all 65 user-guide commands executed
  verbatim with exit 0, English-only and no-personal-data scans
  clean. QA failed only the then-missing sale packaging.
- Independent reviewer initially returned NO-GO (4 high, 10 medium
  findings), including CSV import invariant bypass, pre-login
  session exhaustion, unthrottled bearer guessing, and
  mutation-after-timeout / duplicate payment submission.
- Fixer addressed every finding: cross-table CSV invariant
  validation, capped sessions, bearer throttling and token entropy
  floor, job cancellation lifecycle plus idempotency keys on money
  forms, dependency reopen protection, iterative formula guard,
  symlink-safe atomic export, invoice-number format validation,
  import/service cap alignment, huge-integer 400s, connection caps
  and error surfacing, symlinked-database refusal, and
  completed/cancelled project write protection. 64 regression tests
  added.
- Lead re-verified: 634/634 tests, demo seed and dashboard
  (outstanding 3425000 cents, 1 overdue invoice, 1 open safety
  fail), zero non-ASCII bytes.

## Packaging

Sale package `constructiondesk-pro.zip` with `install.bat`,
`run.bat`, `build-exe.bat` (PyInstaller single-file EXE on Windows)
and an English README; listed at $49. No prebuilt EXE is included
because the build machine is Linux without Wine.
