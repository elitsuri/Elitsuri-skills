# MusicDesk Pro

Local-first management software for a music school or private lessons
studio. One SQLite file on your own computer, Python standard library
only, no accounts, no cloud, no network calls except the localhost
dashboard you start yourself.

## Features

- **Students** — instrument, level (beginner to professional), status
  (active / paused / left), guardian name, phone and email, birthdate,
  notes. Duplicate students (same name, guardian phone and instrument)
  are rejected.
- **Teachers and rooms** — instruments taught (at least one is
  required), hourly rate in cents, active flag; rooms with capacity,
  piano/drums flags and features. A piano lesson cannot be booked
  into a room without a piano, a drums lesson needs a drums room,
  and a teacher cannot be booked for an instrument they do not
  teach.
- **Tuition plans and lesson packages** — monthly plans, lesson packs,
  trial and term plans, each with lessons included, price, validity
  window and optional instrument restriction. Enrolling a student
  creates the credit balance and the tuition invoice together.
- **Scheduling with real conflict detection** — every booking checks
  teacher, student **and** room overlap (half-open, so back-to-back
  lessons are fine), working hours, room and group capacity, and
  that teacher and students are active. **Recurring weekly slots**
  generate dated lessons for a range, skipping (and reporting) weeks
  that clash or run out of credits; re-running generation is safe,
  including after an occurrence was cancelled (it is reported as
  already generated, never rebooked against a second credit).
  Rescheduling re-validates duration, conflicts and credit expiry
  against the new date.
- **Credits, cancellation and make-up policy** — booking reserves one
  credit. A teacher/school cancellation or a timely student
  cancellation (default: 24 hours ahead, configurable) converts the
  reserved credit into a **make-up credit** with its own expiry —
  never both a refund and a make-up. A late student cancellation
  keeps the credit consumed (configurable) and can add a fee invoice.
  Excused absences also become make-up credits. Settlement is
  recorded per lesson place: flipping attendance into and out of
  excused reverses and re-applies exactly one credit, cancelling a
  place already settled (or marked present/late) never grants a
  second one, and an excused or late-cancelled make-up lesson
  releases its funding credit back. Make-up credits book make-up
  lessons and cannot be reused or used after expiry. Enrollment
  status follows an explicit lifecycle: cancelling goes through the
  cancellation flow (credits forfeited, invoice written off,
  outstanding make-up credits voided) and credits cannot be
  adjusted on a cancelled/completed/expired enrollment.
- **Group lessons and workshops** — capacity-limited, students can
  join or leave individually under the same cancellation policy.
- **Attendance and lesson notes** — present / absent / late / excused
  per student, lesson notes and a practice assignment per lesson.
- **Payments, invoices and balances** — partial payments against an
  enrollment or any invoice, overpayment rejected, refunds, manual
  invoices (recital fees etc.), voiding unpaid invoices, outstanding
  balances per student and an overdue list with arrears aging.
- **Instrument rentals** — inventory with serial numbers, rent +
  deposit on one invoice with the deposit tracked separately as a
  liability (never as revenue), double-renting prevented, overdue
  list, late fees per day and damage fees deducted from the deposit
  actually held: the applied part becomes revenue, the rest of the
  held deposit is refunded as a recorded movement, and deductions
  beyond the held deposit are invoiced. An unpaid deposit refunds
  nothing. Rentals can be cancelled with a full recorded refund.
- **Accessory sales** — strings, rosin, notebooks and the like with
  stock that can never go negative, low-stock alerts, paid-in-full or
  balance-on-invoice sales.
- **Practice log and progress reports** — minutes per day per student
  (one entry per instrument per day, editable), attendance rate,
  credits and make-up credits remaining, balance, last practice
  assignment, and a practice leaderboard.
- **Reports** — teacher **payroll** (completed lessons plus late
  student cancellations by default; timely and teacher cancellations
  excluded; group lessons count once; per-lesson minutes × the
  hourly rate snapshotted at completion/cancellation, rounded
  half-up to cents, so later rate or policy changes never rewrite
  past payroll; completed lessons with no students are flagged
  empty and not paid), **revenue** by month (invoiced vs cash
  received, deposit liability excluded), by instrument and by
  teacher (earned value of completed lesson places, including
  make-up lessons), room/teacher **utilization** against working
  hours (outside-hours lessons can push it over 100% and are
  reported separately), attendance/no-show rates, arrears aging,
  inventory.
- **CSV import/export** — export students, teachers, rooms, plans,
  enrollments, lessons, payments, invoices, products, rentals and
  practice; import students, teachers, lessons, payments, products
  and practice with row-numbered validation errors (valid rows still
  import). Imports are duplicate-safe (re-importing the same file
  skips rows already present and reports them as skipped; cancelled
  or completed lessons are never resurrected as new bookings), and
  exports neutralise spreadsheet formula injection. Plus **JSON
  snapshot backup/restore** of the whole database: backup is one
  consistent read transaction, and restore validates version,
  completeness and every value before replacing anything.
- **Local web dashboard** (read-only) with today's lessons, balances
  and utilization, plus students, balances and reports pages and an
  `/api/summary` JSON endpoint. Binds to localhost only and rejects
  non-localhost Host headers (DNS-rebinding protection).
- **CLI** covering every flow above; all output is JSON, money in
  integer cents.

## Install and run

Requires Python 3.11 or newer. No downloads are needed: MusicDesk Pro
uses only the standard library.

Windows:

1. Run `install.bat` once (creates a local `.venv` and checks the app).
2. Run `run.bat` to start the dashboard at http://127.0.0.1:8766/
3. Or use the CLI: `run.bat --db studio.db student-list`

Any platform:

```bash
python3 launcher.py --db studio.db demo examples/demo-data.json
python3 launcher.py --db studio.db serve            # dashboard
python3 launcher.py --db studio.db report summary
python3 launcher.py --help                          # all commands
```

Try the demo data first: it creates 3 teachers, 3 rooms, 3 plans,
4 students with enrollments, a recurring weekly slot with generated
lessons, a partial payment, practice entries, accessory stock and
rental instruments:

```bash
python3 launcher.py --db demo.db demo examples/demo-data.json
python3 launcher.py --db demo.db lesson-list
python3 launcher.py --db demo.db balance
```

## Optional: build a standalone EXE (Windows)

`build-exe.bat` uses PyInstaller, installed inside the local
`.venv` (never into the system Python), to produce
`dist\musicdesk-pro.exe`. This step needs internet access: it
downloads PyInstaller and the build dependencies. The demo data
(`examples/demo-data.json`) is **not bundled** into the EXE — copy it
next to the EXE if you want to load it. No prebuilt EXE is required;
the source runs as-is.

## Day-to-day CLI examples

All money is integer cents (150000 = 1,500.00). Dates are ISO
(`YYYY-MM-DD`), lesson times `YYYY-MM-DDTHH:MM`.

```bash
# People and places
python3 launcher.py --db studio.db student-add "Dana Levi" \
  --instrument piano --level intermediate \
  --guardian-name "Ruth Levi" --guardian-phone 050-1111111
python3 launcher.py --db studio.db teacher-add "Maya Levi" \
  --instruments piano,theory --hourly-rate-cents 12000
python3 launcher.py --db studio.db room-add "Studio 1" \
  --capacity 4 --has-piano

# Plan, enrollment, payment
python3 launcher.py --db studio.db plan-add "10-lesson pack" \
  --kind pack --lessons 10 --price-cents 150000 --validity-days 120
python3 launcher.py --db studio.db enroll 1 1
python3 launcher.py --db studio.db pay 75000 --enrollment-id 1 \
  --method card
python3 launcher.py --db studio.db balance

# Recurring weekly slot, then generate a month of lessons
python3 launcher.py --db studio.db slot-add 1 monday 16:00 16:45 \
  --student-ids 1 --enrollment-ids 1 --room-id 1
python3 launcher.py --db studio.db slot-generate 1 2027-01-04 2027-01-31

# One-off and group lessons
python3 launcher.py --db studio.db lesson-add 1 2027-01-06T17:00 \
  --student-ids 1 --enrollment-ids 1 --room-id 1
python3 launcher.py --db studio.db lesson-add 1 2027-01-07T18:00 \
  --kind group --capacity 6 --student-ids 1,2 --room-id 3

# Attendance, completion, cancellation, make-up
python3 launcher.py --db studio.db attendance 1 1 present \
  --practice-assignment "Scales in G major, Hanon #1"
python3 launcher.py --db studio.db lesson-complete 1
python3 launcher.py --db studio.db lesson-cancel 2 --by teacher
python3 launcher.py --db studio.db makeup-list --student-id 1

# Practice, rentals, sales
python3 launcher.py --db studio.db practice-add 1 35
python3 launcher.py --db studio.db instrument-add "Violin 3/4 #1" \
  --instrument violin --serial VN-1001 \
  --deposit-cents 30000 --rent-cents 8000
python3 launcher.py --db studio.db rent 1 3 --paid-cents 38000
python3 launcher.py --db studio.db rental-return 1
python3 launcher.py --db studio.db product-add "Guitar strings" \
  --sku ACC-STR --price-cents 4500 --stock-qty 20
python3 launcher.py --db studio.db sell 1:2 --student-id 2

# Updates, expiry, ledger, sales
python3 launcher.py --db studio.db teacher-update 1 \
  --hourly-rate-cents 13500
python3 launcher.py --db studio.db student-update 1 --level advanced
python3 launcher.py --db studio.db enrollments-expire
python3 launcher.py --db studio.db makeup-expire
python3 launcher.py --db studio.db credit-ledger --enrollment-id 1
python3 launcher.py --db studio.db sale-list
python3 launcher.py --db studio.db practice-update 1 --minutes 40
python3 launcher.py --db studio.db instrument-status 1 maintenance

# Reports, CSV, backup
python3 launcher.py --db studio.db report payroll \
  --start 2027-01-01 --end 2027-01-31
python3 launcher.py --db studio.db report revenue-month
python3 launcher.py --db studio.db report utilization
python3 launcher.py --db studio.db report progress --student-id 1
python3 launcher.py --db studio.db export-csv students --out students.csv
python3 launcher.py --db studio.db import-csv students students.csv
python3 launcher.py --db studio.db backup studio-backup.json
python3 launcher.py --db studio.db restore studio-backup.json
```

## Settings

`settings` shows the current values; `set-setting KEY VALUE` changes
one. Available: `school_name`, `open_time`, `close_time`,
`free_cancel_hours` (default 24), `late_cancel_fee_cents` (default 0),
`late_cancel_consumes_credit` (default 1), `makeup_expiry_days`
(default 60), `rental_late_fee_cents_per_day` (default 500) and
`currency` (a display suffix such as `ILS`, empty by default).

## Data location and backups

Everything lives in the single SQLite file you pass with `--db`
(default `musicdesk.db` in the current folder, or `$MUSICDESK_DB`).
Use `backup`/`restore` for a portable JSON snapshot. If you copy
the SQLite file itself, stop the app first or also copy its
`-wal`/`-shm` sidecar files — copying only the main file while the
app is running can lose the most recent writes. There is no cloud
copy: your data never leaves the machine.

## Rules worth knowing

- Booking reserves a credit immediately; a pack cannot be
  over-booked, and credits never go negative.
- A cancelled lesson's credit becomes a make-up credit **or** stays
  consumed (late cancellation) — it is never both refunded and
  converted, so credits cannot be duplicated.
- Payroll pays the teacher for late student cancellations by default
  (`report payroll --exclude-late-cancellations` turns that off) and
  never for timely or teacher cancellations. Rates and the
  free-cancel window are frozen on each lesson when it completes or
  is cancelled.
- Revenue by month/instrument is cash actually received (refunds
  negative), excluding rental-deposit liability movements; revenue
  by teacher is the earned value of completed lesson places (plan
  price ÷ credits), including make-up lessons.
- Utilization divides booked minutes by working-hours minutes for
  every day in the range, weekends included — pick ranges that match
  how your studio actually opens. Lessons outside working hours
  count in full and can push utilization over 100%.
- Lifecycle policy: paused/left students cannot enroll or rent, a
  student who has left cannot buy on credit or log practice, a
  lesson cannot be completed before it starts, and payments/refunds
  cannot be dated in the future. Practice is capped at 1440 minutes
  per day across all instruments.

## Tests

```bash
python3 -m unittest discover -s tests
```

325 tests cover domain rules, scheduling conflicts, credits and
cancellation/make-up policy, payments and balances, rentals and
sales, reports, CSV, CLI, the web dashboard, edge cases, and a
regression test for every finding in `docs/REVIEW.md`.

## License

Single-business use; see `LICENSE`. Your data is yours.
