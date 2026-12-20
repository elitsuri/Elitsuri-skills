# DojoDesk Pro — Build Report

Date: 2026-12-20. Price point: $49. Status: built and tested;
**not** zipped, pushed, or published (later stage, after independent
review).

## What was built

Fully-local martial arts dojo / combat sports gym management,
Python 3.11+ standard library only, single SQLite file.

- Students: ordered belt ladder (white → black-5dan), 8 disciplines,
  guardian required for minors, medical/waiver expiry, health flags,
  protective-gear flag.
- Instructors: disciplines, rank, certifications with expiry
  (first-aid/weapons/coaching/referee/safeguarding), weekly
  availability, per-class fee + revenue share.
- Areas with surface safety rules (throws/grappling/sparring/weapons
  surface matrix), class types with min rank/age/discipline and
  sparring/weapons/throws/grappling flags.
- Safety enforcement: sparring = valid waiver + medical + gear + min
  rank; weapons = certified instructor + min rank + medical; expired
  waiver blocks booking and check-in; incident/injury log.
- Memberships/class packs with credit ledger, freeze allowance that
  extends expiry, expiry sweep, unlimited plans.
- Belt grading: eligibility (classes since last grading + days in
  grade), exam fees, pass promotes + certificate number.
- Conflict-safe scheduling (instructor/area/student overlap),
  recurring weekly timetable generation with skip report, capacity,
  waitlist promotion that skips ineligible students, cancellation /
  no-show policy with credit handling, check-in attendance.
- Private lessons, seminars with ticket sales, retail stock
  (gi/gloves/gear), equipment loans with deposits and withheld-
  deposit invoicing.
- Invoices with configurable VAT (integer cents only), partial
  payments, balances; instructor payroll; revenue/utilization/
  attendance/retention/rank/expiry/grading reports with honest
  denominators.
- CSV export (any table) + import (students/products, per-row
  errors), atomic JSON backup/restore with FK validation.
- CLI (argparse subcommands) and localhost-only web dashboard
  (127.0.0.1, HTML-escaped, JSON summary endpoint).
- Concurrency: `BEGIN IMMEDIATE` transactions with validation inside;
  thread-safe store.

## Verification (actually run)

- `python3 -m unittest discover -s tests` → **Ran 316 tests, OK**
  (domain, people/catalog, scheduling safety, credits/cancellation,
  grading, money/retail/equipment/payroll, reports/IO/CLI/web,
  concurrency races for last spot / last credit / payment / stock).
- Smoke: fresh temp DB → `init` → `seed-demo` (4 areas, 3
  instructors, 7 class types, 4 plans, 3 students, 3 sessions,
  3 products, 3 equipment) → `report summary` → `book 1 1`
  (confirmed, 1 credit) → `check-in 1` (checked_in) → `serve` on
  127.0.0.1:18765 → `GET /` 200, `GET /students` 200,
  `GET /api/summary` returned JSON. Server stopped after the check.

## Known limitations

- One primary discipline/rank per student record (a student training
  two arts at different ranks needs two records).
- Payroll revenue share uses attributed session revenue (price ×
  confirmed bookings), not cash collected; documented in README.
- Dashboard is read-only; mutations go through the CLI/API layer.
- No email/SMS reminders, no online payments, no multi-location —
  deliberate for a fully-local $49 product.
- Windows .bat launchers follow the proven TITAN pattern but were
  not executed on Windows in this build environment; the Python
  entry points they call were smoke-tested on Linux.

## Next stage

Independent review → fix findings → zip to
`~/workspace/software-upload/dojodesk-pro.zip` → GitHub push →
Payhip listing at $49, then additional marketplaces per listings.

## Review fixes (2026-12-20, fixer pass)

Every finding in `docs/REVIEW.md` (5 Critical, 15 Major, all Minor)
was fixed in `src/dojodesk/`, each with regression tests in
`tests/test_review_fixes.py` (49 new tests). Full suite:
**365 tests, OK** (`python3 -m unittest discover -s tests`).
Smoke re-run: fresh temp DB → `init` → instructor/area/class
type/plan/session/student created via CLI only → sell membership →
book (1 credit) → check-in → `report summary` → `serve` →
`GET /` 200, `GET /setup` 200.

Schema is now v2 (session safety-flag columns, exam
duration/end, `sales` table linking retail sales to invoices);
v1 databases are migrated in place and v1 backups restore with
defaults. Existing tests that encoded buggy behavior were updated
and are listed in the fixer report (early check-in, early no-show,
freeze-beyond-allowance, future-session payroll, single waitlist
promotion, withheld-deposit invoicing, unpaid/early grading
results, discipline-mismatched seminar/attendance).

### Critical
- C1: restore requires a supported `schema_version` and the exact
  table set; CLI restore requires `--yes` and writes an automatic
  pre-restore backup first.
- C2: check-in re-runs the full safety gate (status, discipline,
  waiver, rank, age, gear, medical, guardian, health flags) as of
  the session date, only from 2h before start to 4h after end.
- C3: void/refund revokes the entitlement in the same transaction
  (membership cancelled + unused credits reversed, confirmed
  booking cancelled + waitlist promoted, grading entry cancelled,
  retail stock returned) and is blocked when already consumed
  (credits spent, checked-in, decided grading). New
  `refund_invoice` for paid invoices.
- C4: full CLI create/update/deactivate for instructors, areas,
  class types, plans, sessions, products, exams, equipment (plus
  bookings/waitlist/private/seminar/memberships/invoices/incidents)
  and token-protected web POST forms on `/setup`. README documents
  the complete setup flow.
- C5: restore validates column types, enums, canonical dates,
  non-negative capped money, duplicate PKs/uniques and cross-field
  consistency before touching the DB; DB errors become clean
  `ValidationError`, never a traceback, never a wipe.

### Major
- M1: student discipline must match session discipline; teaching
  needs rank brown+ (above class minimum), examining black-1dan+;
  private lessons/seminars take the same safety flags/cert rules.
- M2: any age-restricted class (min or max) requires a DOB.
- M3: credit-only classes reject pay-per-class booking.
- M4: membership plans must have `credits=0` (create and update).
- M5: paid on-time cancellations and dojo-cancelled sessions write
  a negative refund payment and mark the invoice `refunded`.
- M6: grading registration needs active status; results only
  on/after exam date with fee paid; attendance counts only
  same-discipline classes strictly after the last grading date.
- M7: exams have duration/end and reserve instructor/area against
  sessions and other exams (both directions).
- M8: unfreeze caps the extension at the remaining allowance
  (expiring if the capped date passed); expiry sweep includes
  frozen memberships.
- M9: credits allocate across packs oldest-expiring first; refunds
  reverse each ledger spend.
- M10: `update_student` has full add-student validation (name,
  types, canonical dates, waiver order, guardian for minors);
  rank change is a documented admin override.
- M11: payroll only counts sessions started by `as_of` (default
  now), excludes void/refunded booking revenue, `projected: false`.
- M12: CSV export neutralizes formula cells; import accepts BOM,
  rejects unparseable booleans, reports duplicates instead of
  re-creating students.
- M13: money/qty/stock caps (10^12 cents etc.), CLI port range
  validation, clean errors for bad DB path/port/overflow.
- M14: waitlist promotion loops while spots remain; the dead
  `waitlist_promotion_hours` setting was removed.
- M15: ended sessions cannot be booked; no-show only after start.

### Minor
- Seminar/exam capacity defaults to the area capacity.
- Demo data is relative-dated, seeding is atomic (nested
  savepoint transactions) and idempotent.
- README matches behavior (dashboard forms, payroll basis,
  void/refund and deposit semantics); `run.bat` with no arguments
  serves and opens the browser (`serve --open`).
- `build-exe.bat` no longer runs `pip install .` (build-isolation
  download); it bundles `src` via `--paths` and demo data via
  `--add-data`, resolved at runtime through `sys._MEIPASS`.
- CLI: `--guardian-email` (and more student fields), `--force`
  overwrite guards on backup/export.
- Web: POST forms with per-server token, Host-header check, HEAD.
- Loose ends: `adjust_credits` blocked on expired/cancelled
  memberships; equipment loans need an active student; future
  `paid_on`/`joined_on`/`last_grading_on` rejected; dates stored
  canonical; recognized health flags enforced; withheld deposit
  is deducted from cash held, only damage above the deposit is
  invoiced; revenue report labels outstanding as all-time.

Not zipped, pushed, or published in this pass.
