# GymDesk Pro — Release Report

Version 1.0.0, released 2026-12-19 by TITAN Software Labs.

## What shipped

GymDesk Pro is a local-first management system for small gyms and
fitness studios: members, membership plans, subscriptions with
freeze/unfreeze/cancel/expiry, trainers, class sessions with
capacity, fair waitlist promotion, check-ins with plan limits,
payments with arrears tracking, expiring-subscription and
inactive-member retention lists, class utilization and revenue
reporting, CSV import/export, a token-authenticated local web
dashboard and JSON API, and a full CLI. Python 3.11+ standard
library only; all data stays in one local SQLite file. No network
calls, no telemetry, no personal data; demo data is fictional and
DEMO-prefixed.

## Team and process

Four builders worked in parallel against a frozen integration
contract (`SPEC.md`), each owning separate modules and tests:
domain/store, services/reports, CSV/web, and CLI/packaging/docs.
The product lead integrated, then independent QA and an independent
pre-release reviewer worked against the contract. The decision log
is in `MEETING.md`.

## Verification

- Build suite: 340 tests passing at integration.
- QA: PASS — full suite, CLI end-to-end from scratch with
  hand-checked money math (balances, arrears as-of snapshots,
  revenue), waitlist promotion, freeze caps and overlap rules,
  check-in gating/limits, CSV duplicate-payment protection, web
  auth smoke, English-only and no-personal-data scans. Two
  low-severity logic observations (waitlist promotion eligibility,
  cross-midnight trainer overlap).
- Independent review: NO-GO with three medium findings (huge
  Content-Length handler crash, duplicate security headers
  accepted, waitlist queue-jumping after a no-show) and low
  findings (unthrottled Bearer guessing, boundary-date reporting
  windows, missing archive path, cross-midnight overlap, member
  report as-of filtering).
- Fix round: all medium findings and the addressed lows fixed,
  with 22 new regression tests; one existing utilization test
  updated for the intended promotion behavior.
- Final suite: 362 tests, all passing
  (`PYTHONPATH=src python3 -m unittest discover -s tests`),
  verified by the product lead after the fix round.

## Size

31 files. 7,481 lines of source, 4,810 lines of tests, plus
documentation (README, PRD, architecture, user guide, security,
specification, decision log, this report).

## Known limitations (documented, not hidden)

- Full subscription price is due at start; no installment schedule.
- No unarchive in the CLI (archiving is one-way in v1; records and
  history are preserved).
- Web POSTs have no idempotency keys; API clients must not
  blind-retry payment creation (CSV import is duplicate-guarded).
- Single-operator local tool: one shared token, no per-user roles.
