# PropertyDesk Pro — Release Report

Version 1.0.0, built 2026-12-19.

## What was built

Rental property management for small landlords and independent property
managers: properties, units, tenants, leases with inclusive-overlap
protection, rent schedules and payments, arrears and credit balances,
lease-expiry alerts, vacancy and contracted-rent reporting, maintenance
requests with priority workflow, expenses, and per-property profit and
loss. Command line plus a local token-authenticated web UI, CSV
import/export with spreadsheet formula-injection guards, Markdown
reports, and clearly fictional DEMO seed data. Python 3.11+ standard
library only, one SQLite file, integer cents for all money, no account,
no cloud sync, no telemetry. All documentation in English.

## Team and process

Four builders worked in parallel against a frozen contract
(`docs/SPEC.md`): domain/store, services/reports, CSV/web, and
CLI/packaging/docs. Independent QA and an independent pre-release
reviewer then audited the integrated product; a fixer addressed every
review finding. Decisions and rationale are recorded in
`docs/MEETING.md`.

## Verification

- Test suite: 393 tests, all passing
  (`PYTHONPATH=src python3 -m unittest discover -s tests`).
- QA: PASS — demo money math hand-checked (arrears 120000 cents at
  2026-04-15, contracted rent 420000, deposits held 740000, property
  P&L verified), overlap rejection, credit balance, CSV round-trip
  byte-identical, web auth (401 without token, token in URL rejected),
  README examples run as written.
- Independent review: NO-GO with 1 high (double-lease race), 5 medium
  and 6 low findings. All fixed with 35 regression tests, including
  concurrent lease activation from two stores proving exactly one
  succeeds, surrogate-input handling, web slowloris timeout/connection
  cap, removal of a valid example token from the docs, duplicate
  payment detection on CSV re-import, and rent due dates clamped into
  the lease term. Demo figures unchanged after fixes.

## Scope boundaries

No online payments or bank feeds, no tenant portal, no multi-user
accounts, no cloud sync, no automatic reminders (reports only — the
operator decides who gets contacted), no currency conversion, and no
proration of partial first/last months (full-month charging, documented
in the README and user guide).
