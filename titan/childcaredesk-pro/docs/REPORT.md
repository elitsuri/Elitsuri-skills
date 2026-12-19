# ChildcareDesk Pro — Build Report

Date: 2026-12-19. Price: $49 one-time. Python 3.11+ standard library
only, SQLite storage, integer cents, English documentation only,
fictional demo data only, no personal details.

## What was built

Local-first management for kindergartens, nurseries, and after-school
centers: groups with capacity and staff-ratio rules, staff assignments,
children and guardians with pickup authorization, enrollment with age
bounds, attendance with authorized check-out and late-pickup fees,
tuition plans with sibling discounts, idempotent monthly billing,
charges/payments/arrears, waitlist offers and promotion, incidents,
documents/immunization expiry, daily notes, ten reports, CSV
import/export for all 16 tables, a full CLI, and a token-protected
local web interface.

## Team and process

Five real builder agents worked in parallel on disjoint files against
docs/SPEC.md (core, services, reports/CSV, CLI/web, docs/packaging),
followed by independent QA and an adversarial security/correctness
review, then a fixer. Meeting transcript: docs/MEETING.md.

## Verification

- Builders: 187 tests passing (core 51, services 74, reports/CSV 38,
  CLI/web 24).
- QA: PASS — full suite, init/demo/dashboard, idempotent bill-month,
  partial payment, all nine reports, CSV round-trip byte-identical,
  web token/headers/Host checks, hand-checked sibling-discount and tax
  arithmetic, English-only and privacy scans clean. One documentation
  defect found (report billing missing --period) and fixed.
- Independent review: NO-GO initially. High finding: CSV import
  bypassed domain validation (capacity, pickup authorization, charge
  consistency, settings). Medium findings included withdraw state
  machine, irrevocable pickup permission, demo loading into a
  non-empty database, huge-input crashes, sibling-rank/inactive-plan
  billing semantics, locked-database errors, and non-atomic report
  snapshots, plus low-severity web/CSV hardening items.
- Fixer: all findings fixed with 35 new regression tests
  (tests/test_regressions.py). Final suite verified by lead:
  222 tests, all passing.
- Concurrency verified by reviewer: capacity, double payment, double
  monthly billing, and double check-out each admit exactly one winner
  across threads and separate connections.

## Packaging

Packaged as childcaredesk-pro.zip with install.bat, run.bat,
build-exe.bat, launcher.py, and an English README. No prebuilt EXE:
the build machine is Linux without Wine; build-exe.bat produces
dist\childcaredesk-pro.exe on Windows via PyInstaller. Packaged-copy
smoke test (demo + dashboard from the unzipped package) passed.

## Release

Pushed to the owner's GitHub repository under titan/childcaredesk-pro
and listed for sale at $49 (see the project ledger for commit and
store links). Gumroad remains blocked on the owner's saved-login
rejection and missing payout method (known blocker, recorded
previously); no bank/tax details were entered anywhere.
