# DanceDesk Pro

Local-first management software for a dance studio / dance classes
business. One SQLite file on your own computer, no account, no
subscription, no network except the read-only localhost dashboard you
start yourself. Python 3.11+ standard library only — nothing to
download, installation works fully offline.

## What it does

**People**
- Students/dancers with level (beginner … professional, company),
  dance styles, status (active/paused/left), birthdate, guardian
  contact for minors (required and enforced on create and on
  update), medical notes, and a waiver flag with expiry date.
  Duplicate detection by name + email/phone. Student/session level
  and student styles are descriptive (they do not gate booking);
  a plan's style/level restriction does gate enrollment/booking.
- Instructors with the styles they teach (at least one required) and
  an hourly rate. An instructor cannot be booked for a style they do
  not teach.
- Studio rooms with capacity, floor type (sprung/marley/wood/…),
  mirrors/barre flags and features. **Ballet and pointe classes
  require a sprung or marley floor** — enforced when a class is
  scheduled, during timetable generation, and again at booking
  time, so changing a room's floor (or deactivating the room or
  instructor, or removing a taught style) after scheduling blocks
  new bookings into the now-unsafe class.

**Plans, credits and money**
- Membership plans: monthly unlimited, class packs, trial, term —
  price, credits included, validity window, optional style/level
  restriction. Enrollment creates the credit balance and the tuition
  invoice together, atomically.
- Booking reserves a credit (make-up credits are spent first, then
  the earliest-expiring enrollment). Unlimited plans consume nothing.
- Cancellation policy (configurable, default 12 hours): timely
  cancellation issues a make-up credit with an expiry — never both a
  refund and a make-up, and exactly one settlement per credit (a
  booking already settled as excused/present/absent/late cannot be
  cancelled into a second make-up); late cancellation consumes the
  credit and can add a fee invoice; studio/instructor cancellation
  issues make-ups to unsettled bookings and never charges a fee;
  excused absence issues a make-up. A make-up replaces the missed
  class, so it is restricted to that class's style (or the plan's
  style restriction when the plan has one). Attendance settlement
  is idempotent and reversible (reversing an excused absence voids
  its make-up, and is refused if that make-up was already spent).
  Make-up credits are single-use and expiry is enforced.
- Time rules: a class that has already started cannot be booked or
  waitlisted; present/late/absent cannot be marked before the class
  starts (excused may be reported in advance); a class cannot be
  completed before it ends, so payroll only counts taught classes.
- Enrollment lifecycle: cancel forfeits credits, voids make-ups
  (including a make-up already spent on a future booking, which is
  voided and reported in the result), and cancels future bookings.
  Money is never trapped: a fully paid tuition invoice stays paid
  and refundable, a partially paid one is written off for the
  remainder while the paid part stays refundable, and an unpaid one
  is voided. No credit adjustment or new make-up issuance on
  cancelled/completed/expired enrollments.
- Invoices and payments in integer cents: partial payments,
  overpayment rejected, refunds capped at cash actually paid (a
  costume deposit applied to fees settles the balance but is not
  refundable in cash), void only when unpaid, outstanding balances
  and arrears aging buckets.

**Scheduling**
- One-off classes and a recurring weekly timetable that generates
  dated sessions idempotently — re-running never duplicates a class,
  and a cancelled occurrence is never silently rebooked. Conflicting
  occurrences are skipped and reported.
- Conflict detection for instructor, studio room and student
  (half-open overlap, so back-to-back classes are fine), working
  hours, room capacity, active checks, age-band restrictions, and
  waiver enforcement (no signed/in-date waiver, no booking — can be
  switched off in settings).
- Waitlist for full classes with ordered promotion when a place
  frees up; promotion respects credits, waiver and overlaps, skips
  students who are no longer eligible, and expires stale entries.
  Joining the waitlist when a place is actually free promotes (and
  books) immediately, in queue order — the returned entry shows
  status `promoted`.
- Attendance (present/absent/late/excused), class notes and
  choreography/rehearsal notes per session.

**Performances, costumes, retail**
- Performances/recitals with venue and date, cast assignments
  (student + role + piece), costume assignments per cast member
  (counted against the costume's quantity), and ticket sales with
  inventory (overselling rejected; paid tickets need an explicit
  refund to release). Completed and cancelled performances are
  terminal: no more ticket sales or cast/costume changes, and
  cancelling surfaces outstanding ticket sales and refunds due.
- Costume inventory with sizes and quantities; loans with the deposit
  tracked separately from revenue, late/damage fees applied from the
  deposit first (recorded as `deposit_applied`, not as a cash
  payment), any remainder left as an open invoice balance.
- Dancewear/shoes/accessories retail: stock, sales that decrement
  stock atomically, low-stock flags.

**Reports**
- Studio summary, outstanding invoices, arrears aging, instructor
  payroll per taught class (round-half-up per class), collected
  revenue by month and kind (deposits excluded), earned class value
  by style and instructor, studio/instructor utilization,
  attendance/no-show rates, inventory, student progress, performance
  ticket/cast report (`ticket_revenue_cents` is cash collected;
  gross sold value and outstanding are reported separately).

**Data**
- CSV export (students, instructors, studios, plans, products,
  costumes, enrollments, invoices, sessions, bookings; cells are
  neutralized against spreadsheet formula injection) and
  all-or-nothing CSV import with physical row-numbered validation
  errors.
- Versioned JSON backup/restore of the whole database; restore
  validates shape, value domains (enums, non-negative money,
  settings, credit balances), completeness and foreign keys before
  replacing live data, and refuses empty/truncated backups.
- Fictional demo data you can seed to explore; seeding is atomic
  and idempotent (running it twice changes nothing).

## Quickstart

Windows: double-click `install.bat` once, then `run.bat` starts the
dashboard at <http://127.0.0.1:8765/>.

Any platform:

```bash
python3 launcher.py --db studio.db seed        # fictional demo data
python3 launcher.py --db studio.db summary
python3 launcher.py --db studio.db serve       # read-only dashboard
```

Every CLI command prints JSON. A first real workflow:

```bash
python3 launcher.py --db studio.db add-studio "Main Studio" 24 \
    --floor-type sprung --mirrors --barre
python3 launcher.py --db studio.db add-instructor "Vera Lindqvist" \
    --styles ballet,pointe --hourly-rate-cents 14000
python3 launcher.py --db studio.db add-student "Ava Thompson" \
    --birthdate 2012-04-18 --level intermediate --styles ballet \
    --guardian-name "Nora Thompson" --guardian-phone 050-1000002 \
    --waiver-signed --waiver-expires 2028-12-31
python3 launcher.py --db studio.db add-plan "10-Class Pack" pack 32000 \
    --credits 10 --validity-days 120
python3 launcher.py --db studio.db enroll 1 1 --starts-on 2027-01-04
python3 launcher.py --db studio.db add-slot 0 17:00 1 1 ballet \
    --duration-minutes 90 --title "Intermediate Ballet"
python3 launcher.py --db studio.db generate-sessions 2027-01-04 2027-03-29
python3 launcher.py --db studio.db book 1 1
python3 launcher.py --db studio.db roster 1
python3 launcher.py --db studio.db pay 1 32000 --method card
# After the class has taken place:
python3 launcher.py --db studio.db attendance 1 present
python3 launcher.py --db studio.db complete-session 1
python3 launcher.py --db studio.db report payroll \
    --date-from 2027-01-01 --date-to 2027-01-31
python3 launcher.py --db studio.db backup --out backup.json
```

Run `python3 launcher.py --help` and
`python3 launcher.py <command> --help` for the full command list
(students, instructors, studios, plans, enrollments, slots,
sessions, bookings, waitlist, invoices, performances, cast, tickets,
costumes, loans, products, sales, reports, export/import,
backup/restore, seed, serve).

## Settings

`settings` / `set-setting KEY VALUE`: `studio_name`, `open_time`,
`close_time`, `free_cancel_hours` (default 12),
`late_cancel_fee_cents`, `makeup_expiry_days` (default 60),
`waiver_required` (default on), `costume_late_fee_cents_per_day`,
`currency` (display only).

## Design notes

- Money is integer cents everywhere; no floats near money. Payroll
  and per-class values use integer round-half-up division.
- Every mutating operation — validation reads included — runs in a
  `BEGIN IMMEDIATE` transaction with foreign keys on, so two
  terminals on the same database cannot interleave the checks and
  the write of a booking, payment or costume loan (no double-spent
  credits, overbooking or double payment).
- The dashboard is read-only (no forms, no POST), HTML-escapes
  every database value, and opens a fresh database connection per
  request. It binds to `127.0.0.1` by default and warns loudly if
  you bind it to a network address (it has no login).
- Dates/datetimes are naive local time, the way a single studio
  actually schedules; timezone offsets are rejected rather than
  silently dropped.

## Tests

```bash
python3 -m unittest discover -s tests
```

299 tests covering domain rules, people/plans, scheduling/credits,
cancellation/make-up policy, attendance settlement, waitlist,
money/costumes/sales, performances/tickets, reports, CSV/backup,
CLI, dashboard escaping, a real-HTTP dashboard smoke test, and
two-connection concurrency (capacity, credits, payments, tickets,
stock).

## License

Single-business license — see `LICENSE`. Your data is yours.
