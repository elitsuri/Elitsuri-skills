# MusicDesk Pro — Build Report

## What was built

A complete, local-first music school / private lessons studio
management product (Python 3.11+ standard library only, single SQLite
file, no network, no API keys):

- `src/musicdesk/domain.py` — pure rules: integer-cents money,
  round-half-up payroll and per-lesson values, ISO date/datetime/time
  parsing, half-open overlap, cancellation-policy classification,
  working-hours checks, validation helpers.
- `src/musicdesk/store.py` — SQLite schema (20 tables), `BEGIN
  IMMEDIATE` write transactions, foreign keys, whole-database
  dump/replace for snapshot restore with column-name validation.
- `src/musicdesk/services.py` — all business rules: settings;
  students (guardian contacts, instrument, level, status); teachers
  (instruments, hourly rate); rooms (capacity, piano/drums); tuition
  plans (monthly/pack/trial/term) and enrollments with credits and
  tuition invoices; one-off and group/workshop lessons with
  teacher+student+room conflict detection, working hours, capacity
  and piano-room checks; recurring weekly slots with standing-clash
  checks and idempotent lesson generation; cancellation/make-up
  policy; attendance (present/absent/late/excused) with lesson notes
  and practice assignments; payments/refunds/invoices/balances/
  overdue; instrument rentals with deposits and late/damage fees;
  accessory sales with stock; practice logs; demo seeding;
  backup/restore.
- `src/musicdesk/reports.py` — summary, teacher payroll, revenue by
  month/instrument/teacher, room/teacher utilization, student
  progress, practice leaderboard, attendance/no-show, arrears aging,
  inventory.
- `src/musicdesk/io_csv.py` — CSV export (11 kinds) and validated
  import (students, teachers, lessons, payments, products,
  practice) with row-numbered errors.
- `src/musicdesk/web.py` — read-only localhost dashboard (dashboard
  with today's lessons, balances and utilization; lessons, students,
  balances, reports pages; `/api/summary` JSON), HTML-escaped.
- `src/musicdesk/cli.py` — CLI for every flow, JSON output, money in
  cents.
- `examples/demo-data.json` — fictional studio (3 teachers, 3 rooms,
  3 plans, 4 students, 4 accessory products, 2 rental instruments);
  seeding also creates enrollments, a recurring slot with 4 generated
  lessons, a partial payment and practice entries.
- `README.md`, `LICENSE`, `pyproject.toml`, `launcher.py`,
  `install.bat`, `run.bat`, `build-exe.bat`, `docs/MEETING.md`.

## Key domain rules

- Booking a lesson reserves one enrollment credit immediately, so a
  pack cannot be over-booked and credits never go negative; a failed
  booking rolls back every participant's credit.
- Cancellation: teacher/school or timely student cancellation
  (default 24 h window) converts the reserved credit into a make-up
  credit (default 60-day expiry) — never both a refund and a
  make-up. Late student cancellation keeps the credit consumed
  (configurable) and may add a fee invoice. Excused absence converts
  to a make-up credit once. Cancelling a make-up lesson in time
  releases the same credit instead of minting a new one.
- Conflicts: teacher, student and room overlap (half-open),
  working hours (default 08:00–21:00, explicit override), room and
  group capacity, inactive teacher/room, non-active student, teacher
  instrument match, piano lesson requires a piano room.
- Recurring slots reject standing teacher/room/student clashes;
  generation skips and reports clashing or credit-less weeks and is
  idempotent.
- Money: integer cents everywhere; overpayment and over-refund
  rejected; voiding only for unpaid invoices; cancelling an
  enrollment (blocked while future lessons exist) writes off the
  unpaid balance and forfeits credits with a ledger entry.
- Rentals: double-renting prevented, rent + deposit on one invoice,
  late/damage deducted from the deposit with any excess invoiced.
  Sales: stock never negative, unpaid balance requires a student.
- Payroll: completed lessons + late student cancellations by
  default (switchable), timely/teacher cancellations excluded,
  group lessons count once, per-lesson minutes × hourly rate rounded
  half-up to cents. Revenue by month/instrument is cash received;
  revenue by teacher is earned value (plan price ÷ credits).
  Utilization is booked minutes over working-hours minutes for every
  day in the range (documented).

## Verification

- `python3 -m unittest discover -s tests` — **325 tests, all
  passing** (the original 266, with a few updated where they encoded
  the buggy behaviour the review flagged — unpaid-deposit refunds
  and completing future lessons — plus 59 regression/compatibility
  tests in `tests/test_review_fixes.py`).
- CLI smoke: demo seeding from `examples/demo-data.json`, summary
  and payroll reports, CSV export, JSON backup — all green.
- Web smoke: dashboard server on 127.0.0.1, `/` renders today's
  lessons, `/api/summary` returns the summary JSON, `/reports`
  returns 200; unknown paths 404, POST 405 (covered by tests).

## Known gaps / deliberate limits

- Dashboard is read-only by design; all changes go through the CLI
  or Python API.
- No tax/VAT handling: amounts are as entered (the studio's
  accountant owns tax treatment); no pricing is embedded.
- Utilization counts weekends in the range; owners choose ranges
  matching their opening days (documented in README).
- No multi-branch, multi-user login, online booking or messaging —
  single-studio local product.
- Packaging (zip), GitHub push and marketplace publishing are
  separate later steps, intentionally not done here.


## Independent-review fixes (2026-12-20)

All findings in `docs/REVIEW.md` were fixed: **4/4 critical,
16/16 major, 11/11 minor**, each with regression tests in
`tests/test_review_fixes.py`. No finding is disputed.

- **C1/M3/M4 credit settlement state machine** — every lesson place
  records its settlement (`settlement` +
  `settlement_makeup_credit_id` on `lesson_students`). Excused
  attendance settles exactly once (make-up granted for
  enrollment-funded places, funding credit released for
  make-up-funded places); leaving excused reverses it, blocked if
  the make-up credit was already spent. Cancellation never
  re-settles a settled place and cannot cancel a present/late
  place. A place is funded by exactly one source (enrollment XOR
  make-up credit) at booking and on join. Late cancellation with
  `late_cancel_consumes_credit=0` releases make-up-funded places
  too.
- **C2/M14 enrollment lifecycle** — explicit transition table;
  `set_enrollment_status` cannot cancel or expire (those go through
  `cancel_enrollment` / `expire_enrollments`), expired cannot flip
  back to active, and `adjust_credits` rejects
  cancelled/completed/expired enrollments. Cancellation is blocked
  by any non-cancelled place on a scheduled lesson (including
  pre-marked present and make-up-funded places) and voids
  outstanding make-up credits issued from the enrollment.
- **C3 rental deposit accounting** — the deposit portion of the
  rental invoice is a liability (`invoices.deposit_cents`), filled
  first by desk/later payments as `deposit_received` movements.
  Return settles only the deposit actually held: applied
  late/damage deductions become revenue (`deposit_applied`), the
  remainder is refunded (`deposit_refund`, capped at held), excess
  deductions are fee-invoiced, and the rental invoice is restated
  to rent + applied. Revenue reports exclude deposit liability
  movements and the deposit portion of invoiced totals, so cash
  and invoiced revenue reconcile with money kept. Generic refunds
  come out of the rent portion first. `cancel_rental` refunds in
  full with recorded movements.
- **C4 restore validation** — snapshot version checked (v1 and v2
  accepted, v2 written), all tables required (partial snapshots
  refused), and every value type/range/enum/date validated with
  cross-field invariants (credits, paid ≤ total, durations,
  single funding source, deposit refund ≤ paid) before anything is
  deleted; sqlite errors are wrapped in `MusicError` and existing
  data survives a failed restore. Existing databases migrate the
  new columns in place.
- **M1** regenerating a recurring occurrence that was cancelled is
  reported as already generated with its status; no second credit
  is consumed. **M2** private/makeup/trial capacity is 1 at booking
  and on join. **M5** group cancellation fees accumulate on the
  lesson row per leaver.
- **M6/M7 payroll & earned revenue** — hourly rate, timely/late
  outcome and free-cancel window are snapshotted on the lesson at
  completion/cancellation; later changes never rewrite past
  payroll (legacy lessons without a snapshot fall back to current
  values). Earned revenue values make-up lessons through the
  make-up credit's enrollment; completed empty lessons are flagged
  (`empty_lessons`) and not paid. **M8** practice average fixed to
  `round_half_up(total * 100 / span_days)`.
- **M9/M10 CSV** — lessons export carries aligned
  enrollment/make-up ids; import prefers `ends_at`, skips
  non-scheduled lessons instead of resurrecting them, and is
  duplicate-safe for every kind (exported id, else natural-key
  multiset counting) with skipped rows reported. Text cells
  starting with `= + - @` tab/CR are quote-escaped on export and
  unescaped on import (formula-injection defence).
- **M11** reschedule re-validates duration bounds (including
  `duration_minutes=0`), working hours, conflicts, participant
  status and enrollment/make-up expiry. **M12** recurring slots
  validate duration, piano/drums room, reject `kind="makeup"`, and
  check enrollment status/expiry/plan instrument at creation.
  **M13** `grant_makeup_credit` validates enrollment existence,
  ownership, status and non-past expiry.
- **M15** CLI opens the store inside the error handler and catches
  `sqlite3.Error`/`OverflowError`; `serve --port 99999` and a
  directory `--db` are clean one-line errors. **M16** CLI gained
  the missing commands (`student-update`, `teacher-update`,
  `room-update`, `plan-update`, `product-update`,
  `enrollments-expire`, `makeup-expire`, `credit-ledger`,
  `sale-list`/`sale-show`, `practice-update`/`practice-delete`,
  `instrument-status`, `rental-cancel`, show commands and extra
  options), and backup dumps inside one read transaction.
- **Minor 1-11** — update-path validation parity (future birthdate,
  duplicate student, phone length, plan `lesson_minutes` cap);
  teachers must list instruments; drums rooms enforced; bogus
  status filters rejected; LIKE wildcards escaped; timezone
  offsets converted to local time and date-only lesson starts
  rejected; lifecycle policy (paused/left cannot enroll or rent,
  left cannot buy on credit or log practice, no completing future
  lessons, no future-dated payments/refunds, 1440 practice
  minutes/day across instruments); empty `condition_in` keeps the
  instrument condition, full sale refunds/voids restock, rental
  cancellation added; web serves `::1` via an IPv6 server class,
  validates the port, checks the Host header, sends security
  headers, fixes the lessons range heading, and utilization
  reports outside-hours minutes with an explanatory note; batch
  expiry is one transaction; `build-exe.bat` builds inside `.venv`,
  README documents WAL sidecars, and CLI `lesson-add` no longer
  silently converts private to group.

Verification after the fixes: **325 tests, all passing**
(`PYTHONPATH=src python3 -m unittest discover -s tests`). CLI
smoke: demo seeding, summary, `teacher-update`, lessons CSV
export + duplicate-safe re-import (4 skipped, 0 imported), backup
+ restore into a fresh DB, bad port exits 1 with a clean error.
Web smoke: dashboard on 127.0.0.1 and `/api/summary` on `[::1]`
both return 200 with security headers. Packaging (zip), GitHub
push and marketplace publishing were not done, per instructions.
