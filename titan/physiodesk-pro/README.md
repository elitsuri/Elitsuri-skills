# PhysioDesk Pro

Local-first management software for a small physiotherapy or
rehabilitation clinic. PhysioDesk Pro runs entirely on your own
computer: a Python command-line tool plus a local web dashboard,
backed by a single SQLite database file. No cloud account, no
subscription service, and no patient data leaving the machine unless
you export it yourself. The product makes no network calls.

Built by TITAN Software Labs. Python 3.11 or newer, standard library
only - there are no third-party runtime dependencies to install or
audit.

## Who it is for

- A single physiotherapy / rehab clinic (owner plus a small team of
  therapists) that wants patients, appointments, treatment plans with
  outcome measures, home exercise programs, prepaid packages,
  insurer/HMO claims, billing and reports in one place.
- Clinics that prefer owning their data in one file over renting a
  hosted service month after month.
- Front-desk staff who like a browser dashboard, and owners who like
  a scriptable command line for reports and backups.

## Features

- **Patients** - name, phone, optional birth year, referring doctor,
  insurer/HMO, allergies/contraindications notes, active flag.
- **Therapists** - name, license number, specialties and weekly
  working hours (default: Sunday-Thursday 08:00-18:00, Friday
  08:00-13:00, Saturday closed; fully configurable per therapist).
- **Rooms / equipment stations** - bookable treatment rooms and gym
  stations with their equipment listed.
- **Treatment types** - duration in minutes and price. Prices are
  entered gross (VAT included) in integer agorot, the way Israeli
  clinic price lists quote them: `--price-agorot 25000` is 250.00 NIS
  including 18% VAT.
- **Treatment plans** - diagnosis, goals, prescribed session count,
  sessions used/remaining, status (active/completed/cancelled), and
  outcome measures: pain score (0-10) and range of motion in degrees
  at intake vs latest, with progress percentage toward the goal.
  Completing the last prescribed session completes the plan; a
  completed plan is terminal (it cannot be reactivated or completed
  beyond the prescribed count), while a cancelled plan may be
  reactivated.
- **Appointments** - conflict-safe scheduling: the therapist, the
  room and the patient can never be double-booked for overlapping
  times, and bookings outside the therapist's working hours are
  rejected. Lifecycle: booked, checked in, completed, no-show,
  late-cancel, cancelled. Cancelling less than 24 hours before the
  start is a late cancel; late-cancel and no-show fees default to
  50% of the treatment price (overridable per appointment, including
  zero) and are charged automatically. An appointment can only be
  completed or marked no-show on or after its appointment day
  (same-day early is fine); future-day appointments cannot be closed
  in advance.
- **Session notes (SOAP-lite)** - subjective, objective, assessment,
  plan, pain before/after, ROM, exercises prescribed and home-exercise
  adherence percentage, on checked-in or completed appointments only
  (not booked, cancelled or no-show). Pain/ROM from a note feed the
  linked plan's outcome measures automatically.
- **Home exercise programs** - an exercise catalog, programs assigned
  to a patient (optionally under a plan) with sets/reps/weekly
  frequency per exercise, and an adherence log with computed
  adherence percentages.
- **Prepaid packages** - session bundles with expiry; buying creates
  the charge, completing a session against a package consumes exactly
  one session instead of charging again. Expired, exhausted,
  wrong-patient or wrong-treatment packages are rejected.
- **Charges, payments, refunds, arrears** - every charge stores gross,
  net and VAT in integer agorot with an exact 18% split
  (`net = round(gross / 1.18)`, `vat = gross - net`, so the parts
  always sum to the gross). Partial payments are supported, overpaying
  is blocked, refunds are negative payment entries capped at the
  amount paid (so a charge's paid amount never goes below zero), and
  a package charge cannot be voided once package sessions have been
  consumed. Arrears count only charges already due (due date on or
  before today; no due date means due on the creation date) and are
  aged into 0-30 / 31-60 / 61-90 / 90+ day buckets, consistently in
  the arrears report and on the dashboard.
- **Insurer claims** - exactly one claim per treatment plan, enforced
  in the service and by a unique constraint in the schema (opening a
  legacy database that already contains duplicate claims per plan
  fails with a clear error until the duplicates are removed):
  sessions approved vs used, per-session insurer rate and patient
  copay, computed claim amount, and a guarded status lifecycle
  (draft -> submitted -> approved/rejected -> paid).
- **Waitlist** - patients waiting for a treatment on a preferred date;
  when a cancellation or no-show frees a matching slot, the first
  matching entry is marked "offered", and it can then be promoted
  into a real booking in one command.
- **Recall / follow-up** - active-plan patients with no visit in N
  days, and plans expiring soon, so nobody falls through the cracks.
- **Reports** - dashboard, revenue (gross/net/VAT charged and cash
  collected, plus by month - months with only payments or only
  refunds are included too), therapist utilization against scheduled
  working hours, no-show and late-cancel rates with explicit
  denominators, plan completion rate, average pain improvement,
  arrears aging, package liability (value of unredeemed prepaid
  sessions), claims summary, adherence summary and per-patient
  statements.
- **CSV export and import** - export or import one table at a time as
  CSV, for spreadsheets and accountants. Import is all-or-nothing:
  every row lands or none do, with cross-field validation (for
  example net + VAT must equal gross, paid must be within
  0..gross, sessions used must not exceed those prescribed, an
  appointment must end after it starts, therapist working hours must
  be a valid weekly-hours object, and ids must be at least 1).
  Duplicate headers, rows with extra or missing fields, missing
  required columns and control characters in names are rejected; a
  UTF-8 BOM is accepted. Spreadsheet formula (DDE) injection is
  neutralized on export - including leading-whitespace payloads and
  sign-prefixed formulas such as `-2+3+cmd|...`, while plain numbers
  such as `-5` stay numeric - and export/import round-trips
  losslessly, even for literal values starting with a quote.
- **Snapshot export and import** - the whole database as one JSON
  snapshot file, for backup and migration. Import requires exactly
  the full set of tables and, per row, the full set of columns - a
  partial or empty snapshot is rejected instead of wiping the tables
  it omits - applies the same cross-field validation as CSV import,
  and swaps the contents atomically.
- **Local web dashboard** - token-authenticated, read-only dashboard
  served from the same database (dashboard, patients, today's
  appointments, treatment plans, arrears). It binds to 127.0.0.1 port
  8766 by default and always requires the access token printed at
  startup. Responses carry `Cache-Control: no-store`, a restrictive
  Content-Security-Policy and `X-Frame-Options: DENY`. Binding a
  non-loopback host prints a warning and requires a token of at
  least 16 characters (a shorter token on loopback also warns); the
  port must be in 1-65535. Keep it on localhost where possible: it
  shows patient data over plain HTTP.
- **Multi-process safety** - the CLI and dashboard (or two CLI runs)
  may use the same database file at once. Every write runs under
  SQLite's `BEGIN IMMEDIATE` write lock with state and balance checks
  repeated inside the transaction, so racing processes cannot
  double-charge, double-consume a plan/package session, overpay,
  over-refund or double-book; the loser gets a clear conflict error.
- **Demo mode** - seeds a fictional clinic so you can explore safely.
  All demo names, people and figures are fictional examples, not real
  patients and not performance claims.

## Install

Windows:

1. Install Python 3.11+ from https://www.python.org/downloads/
   (tick "Add python.exe to PATH").
2. Unzip this package and run `install.bat` once.
3. Run `run.bat` to start the web dashboard, or use the command line
   below from the package folder.

macOS / Linux:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

No third-party packages are required at runtime; `pip install .`
only registers the `physiodesk` command. You can also run everything
without installing, from the package folder:

```sh
python3 launcher.py --db clinic.db demo
```

## About the EXE

This package does **not** include a prebuilt Windows EXE. If you want
a single-file `physiodesk-pro.exe`, run `build-exe.bat` on a Windows
machine with Python installed: it installs PyInstaller (the only step
that downloads anything, and only on that build machine) and produces
`dist\physiodesk-pro.exe`. The EXE still stores its data in a local
SQLite file next to wherever you run it.

## Quick start

```sh
# Seed fictional demo data and look around
physiodesk --db demo.db demo
physiodesk --db demo.db dashboard
physiodesk --db demo.db report revenue
physiodesk --db demo.db serve        # dashboard at 127.0.0.1:8766

# Real clinic setup
physiodesk --db clinic.db add-therapist --name "Therapist Name" \
    --license-no "12345" --specialties "Orthopedic"
physiodesk --db clinic.db add-room --name "Room 1" --equipment "Plinth"
physiodesk --db clinic.db add-treatment --name "Physio session" \
    --duration-min 45 --price-agorot 25000
physiodesk --db clinic.db add-patient --name "Patient Name" \
    --phone "050-1234567" --insurer "HMO name"
physiodesk --db clinic.db add-plan --patient-id 1 \
    --diagnosis "Lower back pain" --prescribed-sessions 10 \
    --intake-pain 8 --goal-pain 2
physiodesk --db clinic.db book --patient-id 1 --therapist-id 1 \
    --treatment-type-id 1 --room-id 1 --plan-id 1 \
    --start "2026-12-21 09:00"
# On or after the appointment day:
physiodesk --db clinic.db complete --appointment-id 1
physiodesk --db clinic.db list-charges --patient-id 1
physiodesk --db clinic.db pay --charge-id 1 --amount-agorot 25000 \
    --method card
```

Run `physiodesk --help` and `physiodesk <command> --help` for the
full command list: patients, therapists, rooms, treatments, plans,
booking/check-in/complete/cancel/no-show/reschedule, session notes,
packages, charges/payments/refunds, claims, exercises and home
programs, waitlist, reports, CSV and snapshot import/export, and the
web dashboard (`serve`).

## Money and VAT

All money is integer agorot (100 agorot = 1 NIS), always gross (VAT
included). The 18% VAT split is exact integer math:
`net = round_half_up(gross / 1.18)` and `vat = gross - net`, so
net + VAT always equals the gross to the agora. Verify figures
against your accountant's requirements before relying on them for tax
filings; this tool is clinic management software, not tax advice, and
it does not issue tax invoices.

## Data, backup and privacy

- Everything lives in one SQLite file (default `physiodesk.db` in the
  folder you run from; choose with `--db`). Back it up by copying the
  file, or with `physiodesk export-snapshot --out backup.json`.
- The web dashboard binds to localhost by default and requires its
  access token; do not expose it to the internet. Anyone with the
  database file can read it, so protect the computer and your backups accordingly -
  patient data is sensitive.
- The software makes no network calls and sends nothing anywhere.

## Limitations (honest list)

- Single clinic, single database file; no multi-branch sync, no user
  accounts or role permissions beyond the dashboard token.
- The web dashboard is read-only; data entry is via the CLI.
- No online booking, SMS/email reminders, payment-gateway integration
  or tax-invoice issuing.
- One working-hours span per day per therapist (no split shifts).
- Claim amounts are computed from sessions used and the rate you
  enter; actual insurer/HMO rules vary and are your responsibility
  to verify.

## License

Single-business license - see `LICENSE`. Your data is yours.
