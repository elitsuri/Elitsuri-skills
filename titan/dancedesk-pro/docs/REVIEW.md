# DanceDesk Pro — Independent Review

Reviewer: independent reviewer (did not build this product).
Scope: `README.md`, `docs/REPORT.md`, `docs/MEETING.md`, and the full
source (`domain`, `store`, `services`, `reports`, `io_csv`, `cli`,
`web`). Method: read everything, ran the shipped test suite
(**255 tests, all passing**, 0.6 s), ran the README quickstart
end-to-end (works), started the real dashboard server and fetched it
over HTTP, and probed the service layer with throwaway scripts
(temp/in-memory databases, two connections on one file for
concurrency) targeting credit/money double-spend, settlement
reversals, waitlist promotion, recurring generation, conflicts,
deposits, tickets, invoice caps, CSV atomicity, backup/restore,
injection/escaping, CLI errors, settings, date parsing,
negative/overflow values, and state-machine violations. Every
finding below was reproduced; inputs and wrong outputs are given.

## Score and verdict

**Score: 6/10. Verdict: ship after fixes.**

The single-threaded core is genuinely good: integer cents, careful
cancellation/make-up policy, half-open conflicts, idempotent
timetable generation, atomic CSV import, FK-checked restore, and a
large passing test suite. But the product's headline entry point
(`run.bat` → dashboard) crashes on the first HTTP request, the
README's central concurrency claim is false in a way that allows
credit double-spend and double payment from two terminals, and one
ordinary attendance-then-cancel sequence mints a free make-up
credit. Those three are localized fixes; until they land, do not
ship. The Major findings below should be fixed in the same pass —
several are one-guard-clause changes.

---

## Critical

### C1. The dashboard server crashes on every request (thread-unsafe SQLite connection)

- Where: `src/dancedesk/web.py:159` (`ThreadingHTTPServer` sharing
  one `DanceService`), `src/dancedesk/store.py:305`
  (`sqlite3.connect(...)` without `check_same_thread=False`).
- Reproduction: start `serve` on a temp DB, `GET /`. The handler
  thread raises `sqlite3.ProgrammingError: SQLite objects created in
  a thread can only be used in that same thread`, the connection is
  dropped, and no page is ever served. This is the exact path
  `run.bat` / `launcher.py` (no args) takes, and the README
  quickstart's `serve` step.
- Why tests missed it: `tests/test_reports_io_cli_web.py` only calls
  `render_dashboard()` in the main thread; `serve()` is never
  exercised.
- Fix direction: open a connection per request (or per thread), or
  use a non-threading `HTTPServer`. Add a smoke test that starts
  the server on an ephemeral port and fetches `/`. Note that simply
  adding `check_same_thread=False` without a lock would trade this
  crash for cross-thread transaction interleaving on one connection.

### C2. Validation happens outside the write transaction — two terminals can double-spend credits, overbook, and double-pay

- Where: pattern throughout `services.py`, e.g. `book()` at
  `services.py:1295` (capacity/credit checks, then
  `with self.store.write():` only around the insert),
  `record_payment()` at `services.py:563`,
  `refund_payment()` at `services.py:594`,
  `sell_tickets()` at `services.py:1780`, `loan_costume()`,
  `sell()`, `cancel_booking()` + `_promote_waitlist()`.
- README claim contradicted: "Every write runs in a `BEGIN
  IMMEDIATE` transaction … so two terminals on the same database
  cannot interleave a half-finished booking, payment or costume
  loan." The insert is transactional; the *checks that make it
  valid* are not, so the claim is false where it matters.
- Reproductions (two `DanceService` instances on one DB file,
  threads synchronized so both validate before either writes — the
  exact interleaving two terminals can produce):
  - Capacity 1 session, two students book concurrently → both
    succeed; `booked_count = 2 / capacity 1`.
  - One student, 1-credit pack, books two different sessions
    concurrently → both succeed; `credits_total=1, credits_used=2,
    credits_remaining=-1`.
  - Two concurrent full payments of a 10,000-cent invoice → both
    succeed; `paid_cents=20000, balance_cents=-10000,
    status='paid'` (overpayment, which the README says is
    rejected).
  The same shape applies to make-up double-spend (two bookings
  consuming one make-up), ticket oversell, costume over-loan,
  retail stock going negative, and double refunds.
- Fix direction: move the read-check-write sequence inside the
  `BEGIN IMMEDIATE` transaction (re-read state after acquiring the
  write lock), or add conditional updates
  (`UPDATE … WHERE credits_used < credits_total`, check rowcount).
  Add a two-connection concurrency test.

### C3. Excused absence followed by cancellation mints two make-ups for one credit

- Where: `mark_attendance()` `services.py:1462`,
  `cancel_booking()` `services.py:1404`, `cancel_session()`
  `services.py:1429`, settlement in
  `_settle_cancelled_booking()` `services.py:1362`. Neither cancel
  path looks at the booking's existing attendance/settlement.
- Reproduction: enroll (10-pack) → book → `mark_attendance(excused)`
  issues make-up #1 → `cancel_booking()` inside the free-cancel
  window issues make-up #2. Result: two `available` make-ups,
  `credits_used = 1`. One paid credit became two classes. The
  studio-cancellation variant is identical: excused, then
  `cancel_session()` → make-ups #1 (`excused_absence`) and #2
  (`cancelled_by_studio`) both available.
- This directly breaks the documented invariant "never both a
  refund and a make-up" / one settlement per credit, and is
  reachable through the normal CLI (`attendance … excused`, then
  `cancel-booking …`) with no race required.
- Fix direction: cancellation settlement must account for a prior
  excused settlement — either refuse to cancel a booking already
  settled as excused/present/absent, or void/reuse the make-up the
  excused absence issued (with the same spent-make-up guard as
  `_reverse_excused`).

---

## Major

### M1. No time state machine: book past classes, launder credits via "excused", complete future classes into payroll

- Where: `book()` `services.py:1295` (no check that the session is
  in the future), `mark_attendance()` `services.py:1462` (no check
  on session date/status beyond booking status),
  `complete_session()` `services.py:978` (no date check).
- Reproductions:
  - Enroll starting 2020-01-01, create a session 2020-06-01, book it
    "today" (2026-12-20) → succeeds. Mark `excused` → make-up
    issued expiring 2027-02-18. An expired-window credit is thus
    laundered into a fresh 60-day make-up at any time. (The README
    quickstart itself books a January class while "today" is
    December, which is how this went unnoticed.)
  - Mark `present` two days before the class, then timely-cancel →
    settlement `cancelled_makeup`, make-up issued for a class the
    student supposedly attended.
  - `complete_session()` on a class a month in the future →
    succeeds, and `instructor_payroll` for that month includes it
    (10,000 cents in my probe) before it is taught.
- Fix direction: reject booking/waitlisting sessions that have
  started; reject completing future sessions (or at least exclude
  future-dated completions from payroll); decide and enforce when
  attendance may be marked relative to the session.

### M2. `update_student` bypasses the minor/guardian and birthdate rules

- Where: `update_student()` `services.py:246` re-validates name,
  email, waiver and styles, but not the guardian requirement or the
  future-birthdate check that `add_student()` enforces.
- Reproduction: create a minor (born 2018) with guardian → update
  with `guardian_name=""`, `guardian_phone=""`,
  `guardian_email=""` → accepted, guardian gone. Update
  `birthdate="2999-01-01"` → accepted (later age-band booking then
  fails with "on_date is before birthdate").
- README claim contradicted: guardian for minors "required and
  enforced".
- Fix direction: run the same merged-record validation in update as
  in create (ideally one shared validator).

### M3. Floor-safety / instructor rules are not re-checked at booking time

- Where: `_check_student_can_book()` `services.py:1141` checks
  student status, waiver, age band and overlaps — not the room's
  current floor, the instructor's current styles, or either one's
  active flag. Those are only checked when the session/slot is
  created (`_check_session_rules`).
- Reproduction: create a pointe session in a sprung studio →
  `update_studio(floor_type="concrete")` → student books the pointe
  class on concrete successfully. Then
  `update_instructor(active=False, styles=["jazz"])` → a second
  student still books that instructor's pointe class.
- README claim contradicted: floor rule "enforced on every booking
  path, including timetable generation"; "An instructor cannot be
  booked for a style they do not teach." `docs/MEETING.md` calls
  the floor rule "non-negotiable… worse than paper" if bypassable.
- Fix direction: re-validate session rules (floor, instructor
  style/active, studio active) inside `book()` and waitlist
  promotion, or block studio/instructor edits that would invalidate
  future scheduled sessions.

### M4. Enrollment end-of-life loses or mints make-up credits

- Where: `cancel_enrollment()` `services.py:735`,
  `_cancel_future_bookings()` `services.py:769`,
  `set_enrollment_status()` (expired/completed path),
  `mark_attendance()` `services.py:1462`.
- Reproductions:
  - Timely-cancel a booking → make-up issued → spend the make-up on
    a future class → cancel the enrollment. The future booking is
    cancelled with settlement `cancelled_no_credit` and the make-up
    stays `used`: the credit vanishes with no restoration (the
    booking was paid by the make-up, which enrollment cancellation
    is documented to *void if available* — a used one backing a
    now-cancelled booking should come back or be explicitly
    forfeited, not silently stranded).
  - Book → complete the session (attendance still `pending`) →
    cancel the enrollment → `mark_attendance(excused)` still issues
    an `available` make-up tied to the cancelled enrollment, and
    the student can immediately book another class with it.
    Cancelling an enrollment therefore does not end its credit
    issuance.
- Fix direction: `_cancel_future_bookings` should restore
  make-up-source credits (or void them explicitly and report it);
  `mark_attendance` excused should refuse to issue a make-up when
  the enrollment is cancelled/expired/completed.

### M5. Costume deposit applied to fees can be refunded again in cash

- Where: `return_costume()` `services.py:1941` records the applied
  deposit as a `payment` row on the fee invoice;
  `refund_payment()` `services.py:594` caps refunds at
  `paid_cents`, which includes that deposit application.
- Reproduction: deposit 1,000, damage fee 1,000 → return applies
  the whole deposit, `deposit_refunded_cents=0`, fee invoice
  `paid`. Then `refund_payment(fee_invoice, 1000)` succeeds: the
  student gets the deposit back in cash *and* had it cover the
  fee; the invoice reopens with a 1,000 balance nobody may ever
  chase. The deposit was effectively spent twice.
- Fix direction: record deposit application as its own payment kind
  (the schema already defines `deposit_applied`, which is never
  used) and exclude it from the refundable amount, or block refunds
  on fee invoices settled from a deposit.

### M6. Cancelling a paid enrollment makes the money un-refundable

- Where: `cancel_enrollment()` `services.py:735` sets a paid
  tuition invoice to `written_off` (`services.py:759`);
  `refund_payment()` refuses `written_off` invoices.
- Reproduction: enroll, pay 10,000 in full, take no classes, cancel
  enrollment → invoice `written_off`, `paid_cents=10000`,
  `refund_payment(...)` → "Cannot refund a written_off invoice."
  Revenue reports keep the 10,000 as tuition income and there is no
  in-system path to give it back or to show it as owed.
- README says enrollment cancel "writes off the invoice", but
  writing off *money already collected* with no refund path is a
  books-corrupting trap, not a policy.
- Fix direction: on cancel, leave a paid invoice `paid` (refundable)
  or move it to an explicit refund-due state; only write off the
  unpaid remainder.

### M7. Restore validates shape/FKs only — bogus settings disable the waiver, negative money and DB wipes sail through, and constraint errors crash the CLI

- Where: `restore_json()` `src/dancedesk/io_csv.py:258`;
  CLI error handling `src/dancedesk/cli.py:627` (catches only
  `DanceError`, `OSError`, `ValueError`).
- Reproductions (all via a hand-edited backup JSON):
  - Settings `waiver_required="banana"`, `free_cancel_hours="abc"`
    restore cleanly. Waiver enforcement then silently turns **off**
    (the check is `== "1"`), so a student with no waiver books
    successfully; the next `cancel_booking` dies with a raw
    `ValueError: invalid literal for int()`.
  - An invoice with `amount_cents=-5000`, status `open`, restores
    cleanly; outstanding/arrears totals go to −5,000.
  - `{"tables": {}}` restores cleanly and wipes every table
    (arguably "valid shape", but there is no guard against an
    empty/truncated backup destroying live data).
  - Duplicate studio name → raw `sqlite3.IntegrityError`; a student
    row of `{}` → `sqlite3.OperationalError: near ")": syntax
    error`. Live data survives (transaction rollback — good), but
    through the CLI these are uncaught tracebacks, contradicting
    "Errors print `{"error": ...}` … and exit 1".
  - `schema_version: true` is accepted (`True == 1`).
- README claim overstated: "restore validates shape and foreign
  keys before replacing live data" — true but insufficient; it does
  not validate values, enums, settings, or non-negativity.
- Fix direction: validate restored rows against the same domain
  rules (settings via `validate_setting`, enums, non-negative
  cents, `credits_used <= credits_total`, etc.), reject empty
  backups, and wrap `sqlite3.Error` into `ValidationError` at the
  restore boundary (and in CLI `main`).

### M8. Performance lifecycle is unenforced; one costume can be assigned to the whole cast

- Where: `sell_tickets()` `services.py:1780` (blocks only
  `cancelled`), `set_performance_status()` `services.py:1721`
  (only `cancelled` is terminal), `assign_cast()`,
  `assign_costume()` `services.py:1882` (no quantity check).
- Reproductions: mark a performance `completed` → `sell_tickets`
  still sells; `completed → scheduled` succeeds; cast assignment to
  a completed performance succeeds; a costume with `quantity=1` is
  assigned to two different cast members without complaint.
  Cancelling a performance with sold/paid tickets does nothing about
  the tickets or their invoices.
- Fix direction: terminal `completed`, no ticket/cast changes after
  completion/cancellation, costume assignment counts against
  quantity, and performance cancellation should surface outstanding
  ticket sales/refunds.

---

## Minor

- **Overflow values crash with tracebacks.** `add_studio(capacity=
  10**30)` and `add_plan(price_cents=10**30)` raise raw
  `OverflowError: Python int too large to convert to SQLite
  INTEGER` (uncaught by the CLI). Settings have no upper bounds:
  `makeup_expiry_days=999999999` is accepted, then the next timely
  cancellation raises `OverflowError: date value out of range`
  (booking survives thanks to rollback). Add sane maxima in
  `require_*` / `validate_setting` (`domain.py:285`).
- **CSV import error row numbers are wrong when blank rows are
  present.** Dry-run errors use `index + 2` over the *parsed* list
  (`io_csv.py:138`), ignoring skipped blank rows: a duplicate on
  physical row 4 is reported as row 3. Also, exported CSV does not
  neutralize spreadsheet formula injection — a student named
  `=2+5+cmd|' /C calc'!A0` exports verbatim as a formula cell.
- **Dashboard "Upcoming" lists are not upcoming.**
  `render_dashboard` (`web.py:30,35`) takes the first 25
  `scheduled` sessions and first 10 `scheduled` performances in
  date order with no lower bound, so past classes/shows are shown
  under "Upcoming classes/performances" while the summary card
  correctly counts 0 upcoming. (Moot until C1 is fixed, but fix
  both together.)
- **Session level is decorative.** A `beginner` student books a
  `company`-level session without complaint; student styles are
  likewise not checked against session style. The README does not
  explicitly promise level enforcement at booking, but a level
  field on every session that does nothing will mislead operators.
  Enforce it or label it informational.
- **Waitlist join auto-books when the class is not full.**
  `join_waitlist()` (`services.py:1574`) immediately promotes, so
  "joining the waitlist" of an empty class silently creates a
  booking and consumes a credit. README frames the waitlist as
  "for full classes". Either reject joins when places are free or
  document the behavior in the CLI output.
- **Timetable slot duration cap differs from one-off sessions.**
  `create_session` rejects > 12 h (`services.py:915`);
  `add_timetable_slot` (`services.py:991`) accepts a 900-minute
  slot. Generated sessions can therefore exceed the stated class
  length limit.
- **Datetime parsing silently rewrites input.** `parse_datetime`
  (`domain.py:228`) strips timezone offsets without conversion
  (`2027-01-04T17:00+05:00` → 17:00 local), accepts a bare date as
  midnight, and `parse_date` accepts `20270104`. For a naive-local
  product, rejecting offsets (or converting them) is safer than
  silently dropping them.
- **Student search treats `%`/`_` as wildcards** (`services.py:318`
  `LIKE` without `ESCAPE`): searching `%` returns every student.
  Cosmetic, but it is the one place user input reaches SQL pattern
  semantics.
- **Report/CLI claims slightly overstated.** `docs/REPORT.md` says
  25 tables; there are 26 (`store.TABLES`). "JSON CLI for every
  flow" — there is no CLI for updating instructors/studios/plans,
  performance status, removing cast, listing sales/ticket sales, or
  un-setting a waiver (`update-student --waiver-signed` is
  store-true only). `seed` is not idempotent and not atomic:
  running it twice fails partway on the first duplicate studio.
  `performance_report.ticket_revenue_cents` (`reports.py:393`) sums
  gross sold value including unpaid invoices, unlike every other
  revenue figure which is collected cash.
- **Make-up style restriction can be narrower than the credit it
  replaces.** For an unrestricted plan, a timely-cancel make-up is
  restricted to the cancelled session's style (`_issue_makeup`), so
  a pack credit usable for any style becomes a single-style
  make-up. Possibly intended policy, but it is not stated in the
  README and will surprise students.
- **`serve --host` accepts non-localhost binds with no warning**,
  exposing student/medical-note-adjacent data (names, balances,
  overdue loans) to the LAN. Default is correctly `127.0.0.1`;
  warn when overridden.

## Verified correct (probed, no finding)

- Test suite: 255 tests pass; README quickstart runs end-to-end;
  seed demo data loads.
- Half-open conflicts: back-to-back classes (17:00–18:00,
  18:00–19:00) coexist; a 17:59 start is rejected. Instructor,
  room and student overlaps all enforced single-threaded.
- Cancellation boundary: cancelling exactly `free_cancel_hours`
  before start is timely and issues exactly one make-up; late
  cancel consumes the credit; make-ups are single-use, style- and
  expiry-checked at booking.
- Attendance settlement: double-marking `excused` issues one
  make-up (idempotent); reversing `excused` after the make-up was
  spent is refused; reversing with the make-up available voids it.
- Waitlist promotion: order respected, ineligible head-of-queue
  (waiver removed) is skipped and stays waiting, next eligible
  student is promoted on cancellation.
- Recurring generation: re-running creates no duplicates; a
  cancelled occurrence is not recreated (`skipped_existing`);
  conflicting occurrences are skipped and reported.
- Money caps single-threaded: overpayment rejected, refund capped
  at net paid, void only when unpaid, partial payments tracked,
  integer cents throughout, payroll round-half-up per class.
- Tickets/costumes/retail single-threaded: oversell rejected, paid
  tickets need explicit refund to release, costume deposit kept off
  the rental invoice and out of revenue (until applied to fees —
  see M5), late-fee math per day × quantity, stock decrement
  atomic within a sale including duplicate lines.
- CSV import is all-or-nothing against business rules (dry-run on a
  throwaway copy) with row-numbered parse errors (blank-row
  numbering aside, above); export covers the documented entities.
- Backup/restore: FK-violating backup is rejected and live data is
  unchanged; unknown tables/columns rejected.
- Injection/escaping: all SQL is parameterized (a
  `Robert'); DROP TABLE students;--` student name is stored
  harmlessly); dashboard HTML-escapes database values including a
  `<script>` studio name; no POST handlers exist.
- Settings validation: unknown keys, bad times, `open >= close`,
  negative fees and non-boolean `waiver_required` are rejected at
  the settings API (restore bypass aside, M7).
- Negative/zero amounts are rejected by `require_positive_int` on
  payment/refund/ticket/loan paths; guardian requirement, waiver
  expiry vs class date, age bands, plan-shape rules (trial = 1
  credit, unlimited = 0 credits) and enrollment status transitions
  all enforced at creation/booking time.

## Suggested fix order

1. C1 dashboard threading (+ server smoke test).
2. C2 move checks inside the write transaction (+ two-connection
   test).
3. C3 excused-then-cancel double make-up.
4. M1–M4 guard clauses (past booking, update validation, booking
   re-validation, enrollment-end credit handling).
5. M5–M8 money/lifecycle hardening, then the Minor list.
