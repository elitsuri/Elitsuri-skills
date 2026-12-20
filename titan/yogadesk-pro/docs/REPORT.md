# YogaDesk Pro — Build Report

## What was built

A complete, fully-local yoga/pilates studio management product in
Python (standard library only), English documentation, no personal
details, fictional demo data.

- **Package:** `src/yogadesk/` — `errors`, `domain`, `store`,
  `services`, `reports`, `io_csv`, `web`, `cli`, `__init__`,
  `__main__`. SQLite single-file store (WAL, foreign keys,
  schema version, integrity check), `BEGIN IMMEDIATE` transactions
  around every mutation including validation reads.
- **Domain:** members (level, health flag + notes, waiver
  signed/expiry, guardian for minors, emergency contact, status,
  join date); instructors (specialties, certifications + expiry,
  weekly availability, per-class + revenue-share pay); rooms
  (capacity, mats, reformers, aerial rigs, heated) with enforced
  safety rules — reformer capacity ≤ reformers, aerial capacity ≤
  rigs, hot yoga requires a heated room, prenatal requires an
  unexpired prenatal certification — checked at scheduling,
  generation, capacity change, and booking.
- **Plans/credits:** unlimited, class packs, intro offers (one per
  member), drop-ins; freeze within per-plan allowance with expiry
  extension by actual frozen days; credit ledger
  (grant/consume/refund/expire/forfeit/adjust) with running
  balance, never negative; earliest-expiring credits spent first.
- **Scheduling:** one-off + recurring weekly timetable with
  idempotent generation; instructor/room/member conflict detection
  across classes, private sessions, and workshops; booking window;
  cancellation policy (free window refunds credit, late forfeits +
  optional fee, studio cancel refunds all, excused refunds,
  no-show forfeits + optional fee); waitlist with ordered
  promotion skipping ineligible members; check-in/attendance.
- **Commerce:** private sessions, workshops with ticket sales,
  retail with stock/low-stock, prop rentals (mat/towel/bolster/
  blanket/strap/blocks/wheel) with inventory and deposits held
  separately from revenue, late/damage/lost fees applied from
  deposit first.
- **Money:** integer cents everywhere; prices net of tax;
  configurable VAT (`tax_rate_bps`) with exact round-half-up;
  partial payments, overpayment rejection, refunds capped at cash
  paid, void/write-off, arrears aging.
- **Payroll/reports:** per-class fee + basis-point revenue share
  (pack credit value, configured unlimited-visit value, private
  price, workshop tickets), completed classes only; revenue by
  period/kind, utilization, attendance/no-show, membership
  health/churn/expiring packs/credit liability, instructor load,
  retail, expiring waivers/certifications.
- **Interfaces:** argparse CLI with ~70 subcommands printing JSON
  (`--db`, `--now` clock override), read-only localhost web
  dashboard (escaped output, no external assets, no POST), CSV
  export/import (all-or-nothing, formula-injection neutralized),
  JSON backup/restore with shape/domain/FK validation.
- **Packaging:** `launcher.py`, `pyproject.toml`, `LICENSE`,
  `install.bat`, `run.bat`, `build-exe.bat`, `README.md`,
  `examples/demo-data.json` (idempotent seed), `docs/MEETING.md`.

## Verification

- Test suite: **265 tests, all passing** (236 original + 29
  review-regression tests in `tests/test_review_fixes.py`).
  Command: `python3 -m unittest discover -s tests`
  Result: `Ran 265 tests ... OK` (Python 3.12).
  Coverage: domain/money/VAT, people/plans, safety rules,
  scheduling/conflicts, credits/ledger invariants, freeze,
  cancellation/no-show, attendance, waitlist, invoices/payments/
  refunds, private/workshops/tickets, retail, rentals/deposits,
  payroll, reports, CSV, backup/restore, CLI end-to-end, web
  escaping + real-HTTP smoke, two-connection concurrency
  (last credit, last place, payment, stock), validation matrices.
- Smoke run: seeded demo data via CLI, generated 10 sessions over
  two weeks, booked a member (credit consumed, value attributed),
  summary report correct; dashboard served on localhost and
  `/api/summary` + `/schedule` responded 200.

## Design decisions

- Prices are net of tax; invoices add VAT on top (documented).
- Unlimited-visit payroll value is a setting, default 0, so
  revenue-share payroll is explicit rather than invented.
- Aerial capacity is capped by rig count (one student per rig),
  mirroring the reformer rule.
- Prenatal certification requires a whole-word "prenatal" (or
  "pre natal") name with no negation/revocation marker, an issue
  date on/before the class date, and an expiry date on/after it;
  no-expiry certificates are not accepted for prenatal.
- Plan terms and instructor pay terms are snapshotted (onto the
  membership at enrollment, onto the class/private/workshop at
  completion); later edits never rewrite live memberships or
  closed payroll periods. Payroll revenue basis is attributed
  value with collected/unpaid amounts reported per line.
- Past-dated sessions are refused, except same-day records and
  explicit `backfill=True` historical records, which are flagged
  and excluded from payroll; private sessions and workshops cannot
  be created in the past at all.
- Schema version 2 (snapshot/backfill columns), migrated in place
  from v1; a newer-version database is refused, never downgraded.
  Backup restore validation is strict (exact columns/types, all
  enums/dates/ranges, joint settings, manual references, cross-row
  money/ledger/capacity invariants).
- Deposit-applied amounts settle fee invoices but are never
  revenue and never cash-refundable.
- Naive local datetimes; timezone offsets rejected.

## Known limitations

- Single-studio, single-file design; no multi-branch sync, online
  booking, card processing, or email/SMS reminders.
- Dashboard is read-only by design; all writes go through the CLI
  (or the Python API).
- No automatic membership renewal/billing runs; expiry is applied
  via `expire-memberships`.
- Independent adversarial review (`docs/REVIEW.md`, 7.0/10: 4
  critical, 11 major, 11 minor) has been fixed in full; see the
  review-fix notes below. Not zipped, pushed, or published —
  publish is a separate later step.

## Review fixes (all 26 findings)

- Critical: studio cancellation no longer re-refunds settled
  bookings (no minted credits); the expiry job never expires a
  frozen membership; backup restore validation is strict (see
  above); correcting attendance away from a paid no-show fee is
  refused, so one absence can never be charged twice.
- Major: membership cancellation/expiry settle bookings and
  promote/expire the waitlist; private-vs-private overlap and
  past-booking checks; workshop ticket sales re-check safety,
  member status/waiver/level/age/overlap/time; strict prenatal
  certification matching; invoice voiding refuses live
  entitlements; enrollment-time plan snapshots (kind changes on
  plans with memberships refused); backdated creation
  refused/flagged out of payroll; payroll pay-term snapshots with
  collected/unpaid disclosure; lost/damaged props leave the pool;
  pre-class excused absence frees the place and promotes.
- Minor: no cancellation at/after class start; forfeited deposits
  are gross (no VAT on top) with net position reported; zero-total
  invoices auto-settle and written-off cash stays refundable;
  payment/refund dates bounded; physical CSV row numbers and
  product `active` round-trip; timetable slots validate hours/
  availability and seasonal effective ranges; duplicate waitlist
  joins raise `ConflictError`; strict CLI `--now`, corrupt-DB and
  port handling with JSON errors; dashboard upcoming filter plus
  `Cache-Control: no-store`/CSP headers; retail single tax basis,
  frozen memberships in the expiring list, cumulative per-credit
  values; future-schema DB refusal, case-insensitive room/SKU
  uniqueness, age gating, mat-count capacity, typed sale-item
  validation, paused-member enrollment refusal, and
  already-expired enrollments recorded as expired.
