# DojoDesk Pro

Complete, fully-local management software for martial arts dojos and
combat sports gyms: students and belt ranks, instructors, class
scheduling with enforced safety rules, memberships and class packs,
belt grading exams, private lessons, seminars, retail, equipment
loans, invoices, payroll and reports.

**Price: $49 (one-time, single business).** Python 3.11+ standard
library only — no downloads, no subscriptions, no cloud. Your data
lives in one SQLite file on your own computer.

## Quick start

Windows:

1. Double-click `install.bat` (checks Python, creates a local venv;
   works offline).
2. Double-click `run.bat` — it starts the server and opens the
   dashboard in your browser at `http://127.0.0.1:8765/` (this
   computer only).

Any platform:

```bash
python3 launcher.py --db dojodesk.db init
python3 launcher.py --db dojodesk.db seed-demo examples/demo-data.json
python3 launcher.py --db dojodesk.db report summary
python3 launcher.py --db dojodesk.db serve --port 8765 --open
```

The demo data is dated relative to today (sessions in the next days,
memberships currently valid) and seeding twice is safe — the second
run reports `already_seeded` and changes nothing.

## Setting up your own dojo (no Python needed)

Everything can be done from the CLI below, or from the dashboard's
**Setup & actions** page (`/setup`), which has forms for instructors,
areas, class types, plans, sessions, students, products, equipment,
grading exams, booking, check-in, selling memberships/products and
recording payments. IDs are printed by every create command and shown
in the `list-*` commands. Money is always integer cents.

```bash
DB="python3 launcher.py --db dojodesk.db"
$DB init
$DB set-setting business_name "My Dojo"
$DB set-setting vat_bps 1700            # optional: 17% VAT

# 1. Instructor (rank brown or above to teach; black-1dan+ to examine)
$DB add-instructor "Sensei Example" --disciplines karate,judo \
  --rank black-2dan --per-class-fee-cents 6000 --revenue-share-bps 1000
$DB add-certification 1 "Weapons Instructor" --cert-type weapons \
  --expires-on 2028-06-01

# 2. Training area and class type
$DB add-area "Main Tatami" --surface tatami --capacity 20
$DB add-class-type "Karate Fundamentals" --discipline karate \
  --duration-minutes 60 --price-cents 2000 --credit-cost 1
$DB add-class-type "Karate Sparring" --discipline karate \
  --duration-minutes 60 --price-cents 2500 --min-rank green \
  --min-age 14 --sparring

# 3. Plans: credit packs, or unlimited memberships (credits must be 0)
$DB add-plan "10-Class Pack" --kind pack --credits 10 \
  --price-cents 18000 --valid-days 180 --freeze-allowance-days 30
$DB add-plan "Monthly Unlimited" --kind membership \
  --price-cents 9900 --valid-days 30 --freeze-allowance-days 7

# 4. Schedule sessions (or a recurring timetable)
$DB create-session 1 1 1 2026-02-03T18:00
$DB generate-timetable 1 1 1 --weekdays monday,wednesday \
  --start-time 18:00 --from 2026-02-02 --to 2026-05-31

# 5. Students, memberships, booking, check-in
$DB add-student "Jane Doe" --discipline karate --rank green \
  --date-of-birth 1995-04-12 --waiver-expires-on 2028-12-31 \
  --medical-expires-on 2028-12-31 --protective-gear
$DB sell-membership 1 1
$DB pay 1 18000
$DB book 1 1                 # spends 1 credit
$DB check-in 1               # from 2h before to 4h after the session
$DB balance 1
$DB credit-balance 1

# 6. Grading, retail, equipment, reports, backup
$DB create-exam "Spring Grading" --discipline karate \
  --instructor-id 1 --area-id 1 --starts-at 2026-03-01T10:00 \
  --fee-cents 4000
$DB register-grading 1 1
$DB record-grading-result 1 pass
$DB add-product GI-160 "Karate Gi 160cm" 5900 --stock 12
$DB sell-product 1 --student-id 1
$DB add-equipment "Loaner Gi #1" --deposit-cents 3000
$DB loan-equipment 1 1 --due-on 2026-02-10
$DB return-equipment 1
$DB report summary
$DB payroll 1 2026-02-01 2026-02-28
$DB backup backup.json
$DB export students --out students.csv
```

Every entity also has `update-*` and `deactivate-*` commands
(students, instructors, areas, class types, plans, sessions,
products, equipment; exams have `update-exam`/`cancel-exam`), plus
`cancel-session`, `cancel-booking`, `mark-no-show`, waitlist commands
(`join-waitlist`, `list-waitlist`, `promote-waitlist`),
`book-private-lesson`, `create-seminar`, `sell-seminar-ticket`,
`freeze-membership`/`unfreeze-membership`/`expire-memberships`,
`adjust-credits`, `create-invoice`, `void-invoice`, `refund-invoice`
and `log-incident`. Run `python3 launcher.py --help` and
`python3 launcher.py <command> --help` for the full list.

## What it does

- **Students** — belt rank ladder (white → yellow → orange → green →
  blue → purple → brown → black 1–5 dan), disciplines (karate, judo,
  BJJ, taekwondo, muay-thai, boxing, MMA, kung-fu), guardian contacts
  required for minors, medical and waiver expiry tracking, health
  flags, protective-gear flag. Recognized health flags are enforced:
  `medical-hold` blocks all training; `no-sparring`/`no-contact`,
  `no-weapons`, `no-throws` and `no-grappling` block those classes.
- **Instructors** — disciplines, rank, certifications (first-aid,
  weapons, coaching, referee, safeguarding) with expiry, weekly
  availability, per-class fee + revenue share for payroll. Teaching
  requires rank brown or above (and above the class minimum rank);
  examining a grading requires black-1dan or above.
- **Training areas** — tatami, mats, padded, wood, ring, cage,
  concrete, each with capacity. Unsafe combinations are blocked:
  throws need tatami/mats, grappling needs mats/padded/cage,
  sparring needs a padded surface, weapons are blocked on
  ring/concrete. This applies to classes, private lessons and
  seminars alike (pass `--sparring`/`--weapons`/`--throws`/
  `--grappling` when creating them).
- **Safety enforcement** — a student's discipline must match the
  session discipline (a seminar with no discipline is open to all);
  sparring requires a valid waiver, valid medical clearance,
  protective gear on file and a minimum rank; weapons classes
  require a certified instructor and minimum rank; age-restricted
  classes (minimum *or* maximum age) require a date of birth on
  file; minors need a guardian. The full gate is re-checked at
  check-in, and check-in is only allowed from 2 hours before the
  session until 4 hours after it ends. Injury/incident log with
  severity.
- **Memberships & class packs** — credit ledger (grant/spend/refund/
  adjust), credits can be spent across several packs (oldest-expiring
  first), freeze with allowance that extends expiry (freezing longer
  than the allowance caps the extension instead of bricking the
  membership), expiry sweep, unlimited memberships. A credit-only
  class (price 0, credit cost > 0) cannot be booked pay-per-class.
- **Scheduling** — conflict-safe sessions (instructor, area and
  student overlaps blocked; grading exams reserve instructor/area
  too), recurring weekly timetable generation, capacity, waitlists
  with automatic promotion of as many students as spots allow
  (ineligible students are skipped, not dropped), cancellation /
  no-show policy with credit handling and optional no-show fee,
  attendance check-in. Past sessions cannot be booked; no-shows
  cannot be marked before the session starts.
- **Belt grading** — eligibility from classes of the student's
  discipline attended *after* the last grading date (seminars and
  private lessons do not count) plus minimum time-in-grade.
  Registration requires an active student; results can only be
  recorded on/after the exam date and once the fee is paid; a pass
  promotes rank and issues a certificate number, a fail keeps rank.
  Changing a student's rank via `update-student` is a deliberate
  admin override (e.g. a grade earned elsewhere) and bypasses
  grading.
- **Private lessons & seminars** — one-to-one lessons and ticketed
  seminars/events with capacity (default: the area capacity),
  minimum rank/age and the same surface/certification safety flags
  as class types.
- **Retail & equipment** — gi/uniforms/gloves/gear with stock
  control; equipment loans/rentals with deposits. The deposit is
  cash held outside invoicing: a withheld part is deducted from the
  deposit and is *not* invoiced again; only damage above the deposit
  is invoiced (`return-equipment --damage-cents`).
- **Money** — invoices with configurable VAT, partial payments,
  balances; integer cents only, never floats. **Void/refund
  semantics:** voiding an unpaid invoice or refunding a paid one
  revokes what it bought in the same transaction — a live membership
  is cancelled and its unused credits reversed, a confirmed booking
  is cancelled (waitlist promoted), a registered grading entry is
  cancelled, and a retail sale returns its stock. If the entitlement
  was already consumed (credits spent, checked-in booking, decided
  grading), void/refund is blocked instead. On-time cancellations
  and dojo-cancelled sessions refund paid money with a negative
  refund payment record, so balances and revenue stay truthful.
- **Payroll** — per-class fee plus revenue share for sessions that
  have actually started by the payroll date (`--as-of`); future
  sessions are never paid. The revenue base is attributed session
  revenue (price × confirmed/checked-in bookings whose invoice is
  not void/refunded), not cash collected.
- **Reports** — revenue collected (windowed) and outstanding
  (all-time, labelled `outstanding_scope`), utilization, attendance
  show-rate, retention, rank distribution, expiring
  waivers/medicals/memberships, grading pass rate. Rates always show
  their denominators.
- **Data** — CSV export of any table (spreadsheet-formula cells are
  neutralized), CSV import for students and products (UTF-8 BOM
  accepted, duplicates reported instead of re-created, per-row error
  report), atomic JSON backup. **Restore** validates the schema
  version, exact table set, value domains and duplicate keys before
  touching the database — a bad backup never wipes your data — and
  the CLI requires `--yes` and writes an automatic pre-restore
  backup next to the database first. Schema v1 backups are migrated
  automatically. Overwriting a backup/export file requires
  `--force`.
- **Dashboard** — localhost-only web UI (127.0.0.1, Host header
  checked, all output HTML-escaped) with a Setup & actions page of
  token-protected POST forms for day-to-day operation.

## Conventions

- Money is integer cents everywhere.
- Datetimes are stored as naive UTC; timezone-aware inputs are
  converted to UTC. Dates must be canonical `YYYY-MM-DD`.
- Every write runs in a `BEGIN IMMEDIATE` SQLite transaction with its
  validation, so two terminals cannot oversell the last spot, double
  -spend a credit, or overpay an invoice.
- One primary discipline/rank per student record (a student training
  two arts at different ranks needs two records).

## Tests

```bash
python3 -m unittest discover -s tests
```

365 tests covering domain rules, scheduling safety, credits and
cancellation, grading, money/retail/equipment, reports/CSV/CLI/web,
concurrency, and regression tests for every independent-review
finding (`tests/test_review_fixes.py`).

## Building a Windows EXE (optional)

`build-exe.bat` builds a standalone `dist\dojodesk-pro.exe` with
PyInstaller inside a local venv (needs internet once to download
PyInstaller; the app itself runs from source without it). The demo
data is bundled into the EXE, so `dojodesk-pro.exe seed-demo` works
standalone.

## License

Proprietary, single-business use — see `LICENSE`.
