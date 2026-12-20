# DanceDesk Pro — Build Report

## Summary

DanceDesk Pro is a complete, local-first dance studio management
product: students with guardian/waiver tracking, instructors and
studio rooms with floor-safety enforcement, membership plans and
class-pack credits, a weekly timetable generating dated sessions,
conflict detection, cancellation/make-up policy, waitlists,
attendance, performances with cast/costumes/tickets, costume loans
with deposits, dancewear retail, payments/balances, instructor
payroll and revenue/utilization/attendance reports, CSV
import/export, JSON backup/restore, a JSON CLI covering the
operational flows (students/instructors/studios/plans CRUD,
enrollments, scheduling, bookings, waitlist, invoices, performances
including status/cast removal, tickets, costumes, retail sales,
reports, export/import, backup/restore, seed, serve) and a
read-only localhost dashboard.

Stack: Python 3.11+ standard library only, single SQLite file,
integer cents for money, `BEGIN IMMEDIATE` write transactions that
include validation reads, foreign keys on, no network except the
localhost dashboard.

## Structure

- `src/dancedesk/domain.py` — pure rules: money, dates, styles,
  levels, floor safety, cancellation outcome, settings validation.
- `src/dancedesk/store.py` — SQLite schema (26 tables), WAL,
  thread-safe re-entrant transactions, settings defaults.
- `src/dancedesk/services.py` — all business operations with rule
  enforcement before writing.
- `src/dancedesk/reports.py` — summary, outstanding/arrears,
  payroll, revenue, earned value, utilization, attendance, student
  progress, inventory, performance reports.
- `src/dancedesk/io_csv.py` — CSV export/import (all-or-nothing,
  physical row-numbered errors, formula-injection-safe export,
  dry-run against a throwaway copy) and versioned JSON
  backup/restore with shape, value-domain and foreign-key
  validation.
- `src/dancedesk/cli.py` — argparse CLI, JSON output, exit 1 with
  `{"error": ...}` on domain, database and overflow errors.
- `src/dancedesk/web.py` — read-only dashboard, HTML-escaped,
  per-request database connection, non-localhost bind warning.
- `tests/` — unittest suite (helpers + 7 test modules, including
  review regression tests).
- `examples/demo-data.json` — fictional demo studio.
- `install.bat`, `run.bat`, `build-exe.bat`, `launcher.py`,
  `pyproject.toml`, `LICENSE`, `README.md`.

## Key domain rules implemented

- Ballet/pointe requires sprung/marley floor; instructor must teach
  the style; room capacity, working hours, age bands, waiver
  validity and active status enforced at scheduling and re-checked
  at booking, so later floor/instructor/room edits cannot admit
  bookings into an unsafe class. Student/session level and student
  styles are descriptive; plan restrictions are the booking gate.
- Instructor/studio/student half-open overlap detection.
- Timetable generation idempotent; cancelled occurrence never
  recreated; conflicts skipped and reported.
- Booking reserves credit (make-up first); timely cancel → make-up
  with expiry, never refund+make-up and exactly one settlement per
  credit; late cancel consumes credit + optional fee;
  studio/instructor cancel → make-up for unsettled bookings, no
  fee; excused absence → make-up restricted to the missed class's
  style; attendance settlement idempotent/reversible; make-ups
  single-use with expiry and style restriction.
- Time state machine: no booking/waitlisting started classes, no
  present/late/absent before the class starts (excused may be
  reported in advance), no completing a class before it ends.
- Waitlist ordered promotion respecting credits/waiver/overlaps;
  joining with a free place promotes immediately.
- Enrollment cancel forfeits credits, voids make-ups (spent ones
  backing future bookings included, reported), cancels future
  bookings; paid tuition stays refundable, partial payments are
  written off only for the unpaid remainder.
- Partial payments, overpayment rejected, refunds capped at cash
  paid, void only unpaid, arrears aging.
- Costume deposit separate from revenue; late/damage fees applied
  from deposit first as `deposit_applied`, never refundable in
  cash a second time.
- Retail stock decremented atomically; ticket inventory cannot
  oversell; completed/cancelled performances are terminal and
  costume assignments count against quantity.
- Every mutating operation validates inside its `BEGIN IMMEDIATE`
  transaction, so two terminals cannot double-spend credits,
  overbook, oversell or double-pay.

## Verification

- Full test suite: 299 tests, all passing
  (`python3 -m unittest discover -s tests`), including regression
  tests for every independent-review finding (C1-C3, M1-M8,
  Minors), a real-HTTP dashboard smoke test, and two-connection
  concurrency tests.
- CLI smoke: seed demo data into a temp database (twice; second
  run is a no-op), summary report, timetable session generation,
  booking flow via CLI tests, and dashboard HTTP serving.

## Known limitations

- Single-studio, single-file design: no multi-branch sync, no online
  booking portal, no payment gateway (payments are recorded, not
  processed).
- Naive local datetimes (no timezone/DST handling), matching how a
  single studio schedules; offsets are rejected, not dropped.
- `ticket_revenue_cents` in the performance report is collected
  cash; gross sold value is `ticket_sales_gross_cents`.
- Demo seed is atomic and idempotent.
- Earned-value report spreads plan price over credits; unlimited and
  make-up bookings earn 0 in that view (cash is counted in revenue
  reports when collected).
- CSV import covers reference data (students, instructors, studios,
  plans, products, costumes); transactional history moves via JSON
  backup/restore.
