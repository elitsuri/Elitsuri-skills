# DentalDesk Pro — Build Report

Date: 2026-12-19. Built by TITAN Software Labs: 4 builder agents
(core, CLI/CSV/reports, web, docs/packaging), independent QA,
independent security/code reviewer, and a fixer agent.

## Product

Local-first dental clinic management for small practices: patients
with allergy notes, dentists, conflict-safe appointments
(scheduled/confirmed/completed/cancelled/no-show), treatment plans
with per-tooth FDI items (permanent and deciduous) and surfaces,
draft-only item editing and approved-only completion that creates
exactly one charge per item, visits, lab orders, supplies with
movement ledger and low-stock alerts, charges/payments/arrears with
reason-required voids, checkup/hygiene recall replacement and
automatic successor recalls, reports (dashboard, arrears, recalls,
workload, monthly revenue, lab due, plan progress), CSV
export/import with domain validation, CLI (35 subcommands) and a
token-authenticated local web dashboard. Python standard library
only, SQLite, integer-cents money, data stays on the machine.

## Verification

- 592 automated tests pass (domain/store, services, CLI/CSV,
  reports, web over real HTTP, regression suite).
- Independent QA: full E2E CLI, web smoke, hand-checked money
  (1549.99 plan, payments to zero balance), CSV round-trip,
  English-only and no-personal-data scans clean. QA initially
  failed the build on plan-approval gating, missing `confirmed`
  status, and non-running user-guide examples.
- Independent reviewer initially returned NO-GO (18 findings),
  including a plan-item double-complete race that could
  double-charge, draft-plan billing, missing recall
  replacement/successor, LAN Host rejection, deterministic
  sessions, and CSV import domain-validation gaps.
- Fixer addressed every finding: transactional conditional
  updates for all status transitions, plan gating, recall rules
  with migration, confirmed appointments with schema migration,
  LAN/IP Host handling with hostname allow-list, random
  server-side sessions with logout revocation and per-session
  CSRF, full CSV domain validation and OWASP formula escaping,
  HTTP desync hardening, bounded DB-worker queue with cancelled
  timeouts, snapshot export with symlink refusal, audit reasons,
  clean CLI errors, 0600 database file, and documentation aligned
  to the code. 44 regression tests added.
- User guide: all 18 command blocks executed verbatim end to end,
  exit 0; both serve examples answered the login page.
- Lead re-verified: 592/592 tests, demo seed and dashboard
  (charged 310000 cents, paid 130000, arrears 185000 across
  2 patients, one patient holding credit), zero non-ASCII bytes.

## Packaging

Sale package `dentaldesk-pro.zip` with `install.bat`, `run.bat`,
`build-exe.bat` (PyInstaller single-file EXE on Windows) and an
English README; listed at $39. No prebuilt EXE is included because
the build machine is Linux without Wine.
