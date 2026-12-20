# YogaDesk Pro

Local-first management software for a yoga / pilates studio. One
SQLite file on your own computer, no account, no subscription, no
network except the read-only localhost dashboard you start yourself.
Python 3.11+ standard library only — nothing to download,
installation works fully offline.

## What it does

**People**
- Members/students with level (beginner / intermediate / advanced /
  all-levels), status (active/paused/left), birthdate, guardian
  contact for minors (required and enforced on create and update),
  a health flag with notes the instructor sees on the roster,
  emergency contact, join date, and a waiver flag with expiry.
  Duplicate detection by name + email/phone.
- Instructors with specialties (hatha, vinyasa, yin, restorative,
  ashtanga, kundalini, hot, prenatal, postnatal, aerial,
  pilates-mat, pilates-reformer, meditation, breathwork, kids,
  seniors, yoga-therapy), certifications with expiry dates, weekly
  availability windows, and pay terms (per-class fee and/or a
  revenue-share percentage). An instructor cannot teach a class
  type outside their specialties.
- Rooms/spaces with capacity, mat count, reformer count, aerial
  rig count, and a heated flag. **Safety rules are enforced** when
  a class is scheduled, during timetable generation, on capacity
  changes, and again at booking time:
  - Reformer Pilates: capacity may not exceed the reformer count
    (one student per reformer), and the room must have reformers.
  - Aerial: capacity may not exceed the aerial rig count, and the
    room must have rigs.
  - Hot yoga: the room must be heated.
  - Prenatal: the instructor must hold a prenatal certification
    (whole-word name match; negated/revoked names never count) with
    an issue date on/before and an expiry date on/after the class
    date. A no-expiry certificate is not accepted for prenatal.
  - Mat-based classes: capacity may not exceed the room's mat count
    when mats are recorded.
  - Age-gated class types, checked at booking/ticket sale/private
    booking against the member's birthdate: kids under 18, seniors
    55+, hot yoga 16+, prenatal 18+.
  Changing equipment, deactivating a room/instructor, or removing
  a specialty after scheduling blocks new bookings into a class
  that has become unsafe.

**Plans, credits and money**
- Membership plans: unlimited monthly, class packs with credits and
  expiry, intro offers (one per member, enforced), and drop-ins.
  Optional specialty/level restrictions. Enrollment creates the
  credit balance and the invoice together, atomically.
- A credit ledger records every grant / consume / refund / expire /
  forfeit / adjustment with the running balance; the balance can
  never go negative. Booking spends the earliest-expiring pack
  credits before unlimited visits.
- Membership freeze/pause within the plan's freeze-day allowance;
  unfreezing extends the expiry by the days actually frozen.
  Frozen memberships cannot book, and the expiry job never expires
  a frozen membership mid-freeze.
- Plan terms are snapshotted onto each membership at enrollment:
  editing a plan's price/credits/freeze allowance/restrictions
  affects future enrollments only, never live memberships, and a
  plan with existing memberships cannot change kind (so the
  one-intro-per-member history cannot be edited away).
- Prices are **net of tax**; invoices add the configurable VAT/tax
  rate (`tax_rate_bps`, e.g. 1700 = 17%) with exact integer
  round-half-up math. All money is integer cents — no floats.
- Invoices and payments: partial payments, overpayment rejected,
  refunds capped at cash actually paid (a prop deposit applied to
  fees settles a balance but is not refundable in cash), void only
  when unpaid, write-off of remainders (cash already paid on a
  written-off invoice stays refundable), outstanding balances and
  arrears aging buckets. Zero-total invoices are settled (`paid`)
  immediately. Payment/refund dates must lie between the invoice
  issue date and today. Voiding is refused while the invoice pays
  for a live membership, sold workshop ticket, retail sale, live
  private session, or active rental — cancel the entitlement first
  (those flows settle their own invoices).

**Scheduling**
- One-off classes and a recurring weekly timetable that generates
  dated sessions idempotently — re-running never duplicates a class,
  a cancelled occurrence is never silently rebooked, and
  conflicting occurrences are skipped and reported.
- Conflict detection for instructor, room, and member across
  classes, private sessions, and workshops (half-open overlap, so
  back-to-back classes are fine), studio hours, instructor
  availability, level gates, waiver enforcement (no signed/in-date
  waiver, no booking — can be switched off in settings), and a
  booking window (default 30 days ahead).
- Cancellation policy (configurable, default free up to 8 hours
  before): timely cancellation refunds the credit; late
  cancellation forfeits it and can add a fee invoice; studio
  cancellation refunds everyone not already settled and never
  charges a fee; excused absence refunds the credit and frees the
  place immediately (the waitlist promotes into it; reversing the
  excuse needs the place still free); no-show forfeits it and can
  add a fee. Exactly one settlement per booking — a settled
  booking is never refunded a second time, and correcting
  attendance away from a paid no-show fee is refused until the fee
  is refunded, so a member can never be charged twice for one
  absence. Bookings cannot be cancelled at/after class start;
  settle those through attendance.
- Waitlist for full classes with ordered promotion when a place
  frees up (cancellation, capacity increase, excused absence,
  membership cancellation or expiry); promotion respects credits,
  waiver, freeze, and overlaps, skips members who are no longer
  eligible, and expires when the class starts. Joining the
  waitlist when a place is free books immediately.
- Check-in/attendance (present/late/absent/no-show/excused) with
  timing rules; a class cannot be completed before it ends, so
  payroll only counts taught classes. Sessions, private sessions,
  and workshops cannot be created in the past; a same-day session
  recorded after the fact (or an explicit `--backfill` historical
  record) is flagged `backfill` and excluded from payroll.

**Private sessions, workshops, retail, rentals**
- Private sessions with focus/specialty safety checks, pricing and
  invoice, free/late cancellation handling. A member cannot hold
  overlapping class, private, or workshop commitments.
- Workshops/events with capacity and ticket sales (overselling
  rejected; paid tickets need an explicit refund to release;
  cancelling a workshop surfaces outstanding tickets and refunds
  due). Ticket sales re-check equipment/certification safety,
  member status, waiver, level, age, and overlaps at sale time,
  and stop once the workshop has started.
- Retail for mats/props/apparel: stock, atomic sales that decrement
  stock, low-stock flags.
- Prop rentals (mat, towel, bolster, blanket, strap, blocks, wheel)
  with per-kind inventory, rental fee invoice, and a deposit held
  separately from revenue. Late/damage/lost fees are applied from
  the deposit first; any remainder stays as an open balance. A lost
  unit decrements inventory (it never re-enters the pool) and its
  forfeited deposit is a gross amount — no VAT is charged on top of
  it. Damaged returns are quarantined until repaired/replaced.
  Return results show the deposit refund gross, the rental balance
  still owed, and the net position.

**Reports**
- Studio summary, collected revenue by month and kind (deposits
  excluded), arrears aging, class utilization by type/room/
  instructor, attendance and no-show rates, instructor load,
  instructor payroll (per-class fee + revenue share of pack-credit
  value, configured unlimited-visit value, private price, and
  workshop ticket value; rounded half-up per class), membership
  health (expiring memberships — frozen ones included — low
  credits, frozen, credit liability from enrollment-time snapshots,
  churn), retail (net-of-tax basis, tax-inclusive total reported
  separately), and expiring waivers/certifications. Payroll pay
  terms are snapshotted at completion, so later pay changes never
  rewrite a closed period; the revenue basis is attributed value
  (the instructor taught the class), with collected vs unpaid
  revenue reported on every line. Per-credit values are
  cumulative-rounded so a pack's credits sum to exactly its price,
  and goodwill credit adjustments do not dilute attributed value.

**Data**
- CSV export (members, instructors, rooms, plans, products,
  memberships, invoices, sessions, bookings, credit ledger; cells
  neutralized against spreadsheet formula injection) and
  all-or-nothing CSV import (members, instructors, rooms, plans,
  products) with physical row-numbered validation errors.
- Versioned JSON backup/restore of the whole database; restore
  strictly validates exact column sets and per-column types (a
  string/bool never passes as an integer), every enum, date,
  datetime, and numeric range, the full settings set jointly
  (open before close), exactly the seven prop types, uniqueness,
  all references including columns without a SQLite foreign key,
  and cross-row invariants (invoice tax arithmetic, payment sums
  vs totals/status, credit-ledger running balances vs membership
  balances, capacity vs bookings/tickets, ticket/sale arithmetic)
  before replacing live data, and refuses empty/truncated backups.
  A database from a newer schema version is refused, never
  silently downgraded; older databases are migrated in place.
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
python3 launcher.py --db studio.db set-setting tax_rate_bps 1700
python3 launcher.py --db studio.db add-room "Sun Room" 20 --heated --mats 20
python3 launcher.py --db studio.db add-room "Reformer Room" 8 --reformers 8
python3 launcher.py --db studio.db add-instructor "Maya Levi" \
    --specialties vinyasa,hot,yin --pay-per-class-cents 15000 \
    --pay-percent-bps 1000
python3 launcher.py --db studio.db add-member "Dana Levi" \
    --email dana@example.com --level intermediate \
    --waiver-signed --waiver-expires 2028-12-31
python3 launcher.py --db studio.db add-plan "10-Class Pack" pack 45000 \
    --credits 10 --validity-days 120 --max-freeze-days 30
python3 launcher.py --db studio.db enroll 1 1 --starts-on 2027-01-04
python3 launcher.py --db studio.db add-slot tuesday 18:00 1 1 vinyasa \
    --duration-minutes 60 --title "Evening Vinyasa" --capacity 16
python3 launcher.py --db studio.db generate-sessions 2027-01-04 2027-03-29
python3 launcher.py --db studio.db book 1 1
python3 launcher.py --db studio.db roster 1
python3 launcher.py --db studio.db list-invoices --member-id 1
python3 launcher.py --db studio.db pay 1 52650 --method card
# After the class has taken place:
python3 launcher.py --db studio.db attendance 1 present
python3 launcher.py --db studio.db complete-session 1
python3 launcher.py --db studio.db report payroll \
    --date-from 2027-01-01 --date-to 2027-01-31
python3 launcher.py --db studio.db backup --out backup.json
```

Run `python3 launcher.py --help` and
`python3 launcher.py <command> --help` for the full command list
(members, instructors, certifications, availability, rooms, plans,
memberships, freeze, slots, sessions, bookings, waitlist, private
sessions, workshops, tickets, products, sales, props, rentals,
invoices, payments, reports, export/import, backup/restore, seed,
serve). `--now YYYY-MM-DDTHH:MM` overrides the clock for automation
and testing.

## Settings

`settings` / `set-setting KEY VALUE`: `studio_name`, `open_time`,
`close_time`, `free_cancel_hours` (default 8),
`late_cancel_fee_cents`, `no_show_fee_cents`,
`booking_window_days` (default 30), `waiver_required` (default on),
`tax_rate_bps` (default 0), `currency` (display only),
`unlimited_visit_value_cents` (value attributed to an unlimited
visit for revenue-share payroll, default 0),
`rental_late_fee_cents_per_day` (default 300).

## Design notes

- Money is integer cents everywhere; tax and revenue-share rates
  are integer basis points. Prices are net; invoices add tax.
- Every mutating operation — validation reads included — runs in a
  `BEGIN IMMEDIATE` transaction with foreign keys on, so two
  terminals on the same database cannot interleave the checks and
  the write of a booking, credit spend, payment, ticket sale, or
  stock sale.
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

265 tests covering domain rules, people/plans, equipment safety
rules, scheduling/conflicts, credits and the ledger, freeze,
cancellation/no-show policy, attendance settlement, waitlist,
money/VAT, private sessions, workshops/tickets, retail, prop
rentals/deposits, payroll, reports, CSV/backup, CLI, dashboard
escaping, a real-HTTP dashboard smoke test, and two-connection
concurrency (credits, capacity, payments, stock).

## License

Single-business license — see `LICENSE`. Your data is yours.
