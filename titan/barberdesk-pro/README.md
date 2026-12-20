# BarberDesk Pro

Local-first management software for a single barbershop: appointments,
walk-ins, memberships, retail, money and payroll — in one program that
runs on the shop computer. No account, no subscription, no internet
needed. All data lives in a single SQLite file you own.

Built by TITAN Software Labs. Python 3.11+ standard library only.

## Features

- **Clients** — contact details, preferred barber, haircut/style notes,
  product allergies, no-show count with automatic flagging, minors
  (under 16) require guardian name + phone, chemical-service consent
  with expiry, patch tests with validity windows.
- **Barbers** — specialties (fades, beard, hot towel shave, color, kids
  cuts, …), license expiry (expired or missing license blocks
  booking), commission % + hourly base, working hours per weekday,
  days off / vacations.
- **Chairs & stations** — standard, shave and wash stations; sanitation
  log with overdue blocking (default: disinfection older than 24h
  blocks new bookings, and check-in/start re-check freshness at the
  actual moment, not the scheduled time); out-of-service flag.
  Check-in/start also re-validate barber active/license, client
  eligibility and service rules, so changes after booking still bite.
- **Services** — duration, cleanup buffer, price, category
  (cut/beard/shave/color/kids/package), required station type,
  chemical flag (requires valid consent + passed patch test),
  required specialty, per-service deposit percent.
- **Appointments** — conflict-safe scheduling for barber *and* chair
  including buffers, add-ons that extend the booking, reschedule,
  recurring weekly/biweekly series, enforced status lifecycle
  (booked → checked in → in service → completed / cancelled / no-show;
  completion before starting is rejected, and no-show only applies to
  a booked appointment). The main service price is snapshotted at
  booking, so later catalog price changes never reprice an existing
  booking, its invoice or its fees. A standard service may be booked
  without a chair; services that require a station type may not. The
  cleanup buffer may extend past closing time, but an appointment may
  not cross midnight into a barber's day off.
- **Deposits & fees** — deposits for long/chemical services (and full
  prepay for flagged no-show clients, including clients flagged after
  booking — the requirement is raised at check-in and enforced at
  start). Adding an add-on recomputes the deposit on the new total.
  Late-cancellation and no-show fees with deposit forfeiture; excess
  deposit becomes client credit automatically. Cancelling exactly
  `cancel_window_hours` ahead is on time (no fee). Fees are quoted
  ex-VAT: VAT is added on the fee invoice, and deposit forfeiture
  settles against that invoice total.
- **Walk-in queue** — estimated wait per barber (called walk-ins and
  booked appointments ahead still count), call/seat/leave flow,
  seating creates a checked-in appointment, and finishing a walk-in
  completes its appointment (invoice issued, barber and chair freed);
  completing the appointment closes the walk-in.
- **Memberships** — monthly plans with a fair-use cap, prepaid cut
  packs with a credit ledger and expiry, freeze/pause (expiry and the
  fair-use period both extend by the frozen days), family bundles
  with shared credits. One credit is burned exactly once per
  appointment: redeeming before completion debits then, completion
  does not debit again, and cancelling, no-show or voiding the
  invoice restores the credit. Redemption is judged on the
  appointment date (a membership that starts later or expires before
  the appointment cannot be redeemed for it). `valid_days` is
  inclusive: expiry = start date + valid_days, usable through that
  date. Voiding a membership sale invoice cancels the membership.
- **Retail inventory** — pomades, oils, shampoos, tools: stock,
  reorder point, stock movements, sales attached to an appointment or
  standalone, low-stock report.
- **Money** — invoices/receipts with configurable VAT (integer-cent
  math, half-up rounding), payments (cash/card/other/gift card/client
  credit), tips tracked per barber separately, gift cards with
  balance/expiry/ledger, refunds capped at what was paid, discounts
  capped by shop policy, client credit balances. A tip paid by gift
  card or client credit is debited from that source too (amount +
  tip), so payroll never owes an uncollected tip. Refunds return to a
  spendable place: deposit payments refund to client credit, and a
  refund to an expired gift card goes to client credit. Issuing a
  gift card or client credit records no sale — revenue is recognized
  when the balance is spent — and creating an already-expired gift
  card is rejected. Chemical services are never offered under 16
  (by date of birth or the minor flag), consent signed in the future
  is rejected on every path, and allergy text matching any token of
  the chemical type (e.g. "PPD allergy" vs `ppd-dye`) blocks booking.
- **Payroll** — commission on *collected* money only, allocated
  across all invoice lines including the negative membership-credit
  line, so a membership-covered service earns no commission and
  commissionable pay never exceeds the money collected for that
  invoice (net of VAT and discount; tips never commissionable and
  paid in full; retail/fees excluded unless you turn them on).
  Payments count in the period received; refunds count as a clawback
  (negative commission/tips) in the period the refund was issued, so
  history is never rewritten. Hourly base from scheduled hours minus
  days off, per-barber period report.
- **Reports** — daily revenue, revenue by barber/service/category,
  chair utilization (capacity assumes 600 open minutes/day unless
  changed in code), no-show rate with honest denominator,
  retention/rebooking rate, top clients, low stock, expiring
  memberships/consents/licenses/gift cards, walk-in wait stats.
  Revenue is payments received minus refunds issued in the period;
  the open-balance figure is all-time (what is owed right now).
- **Data** — CSV import/export (clients, barbers, services,
  appointments, inventory) with strict row-level errors and UTF-8 BOM
  tolerance. Exports re-import without duplicating: rows match by
  natural key (client email, barber email/name, service name, product
  SKU, appointment client+barber+service+start) and update in place.
  Booked appointments round-trip; completed/cancelled/no-show
  appointment rows are report-only. JSON backup/restore validates
  structure, types, numeric ranges, dates/timestamps, JSON fields,
  enum values, cross-field invariants (ledger tie-outs, refund caps,
  invoice totals) and foreign keys, fail-closed, before replacing
  data atomically.
- **Interfaces** — CLI covering add/update/deactivate for clients,
  barbers, services and products plus every workflow action, with
  `--json` output, plus a localhost web dashboard (binds 127.0.0.1
  only, rejects non-localhost Host/Origin headers against DNS
  rebinding, POST-only mutations with CSRF token, HTML escaping and
  security headers everywhere).

Money is always integer cents — never floats. Timestamps are
timezone-aware ISO 8601.

## Install and run (Windows)

1. Install Python 3.11+ from https://www.python.org/downloads/
   (tick "Add Python to PATH").
2. Double-click `install.bat` (creates a local `.venv`; no downloads —
   BarberDesk Pro uses only the standard library).
3. Double-click `run.bat` — the dashboard opens in your browser.
   `run.bat <command>` passes commands to the CLI instead, e.g.
   `run.bat report summary`.

Optional standalone EXE: `build-exe.bat` builds
`dist\barberdesk-pro.exe` with PyInstaller (needs internet once to
download PyInstaller).

## Run from source (any OS)

```bash
cd barberdesk-pro
PYTHONPATH=src python3 -m barberdesk --db shop.db seed-demo
PYTHONPATH=src python3 -m barberdesk --db shop.db report summary
PYTHONPATH=src python3 -m barberdesk --db shop.db serve --open
```

Or install the package: `pip install .` then use the `barberdesk`
command.

## CLI examples

```bash
barberdesk --db shop.db client add "Jordan Ellis" --email j@example.com
barberdesk --db shop.db barber add "Marcus Reed" --specialties fades,beard \
    --license-expires 2027-06-01 --commission-bps 4500
barberdesk --db shop.db chair add "Chair 1" --type standard
barberdesk --db shop.db chair sanitation 1
barberdesk --db shop.db service add "Skin Fade" --category cut \
    --duration 40 --price-cents 3500 --specialty fades
barberdesk --db shop.db appointment book 1 1 1 2026-02-03T10:00 --chair 1
barberdesk --db shop.db appointment check-in 1
barberdesk --db shop.db appointment start 1
barberdesk --db shop.db appointment complete 1
barberdesk --db shop.db invoice pay 1 3500 --method card --tip-cents 500
barberdesk --db shop.db walkin add 1 --name "Walk-in Walt"
barberdesk --db shop.db membership add-plan "10-Cut Pack" --type pack \
    --credits 10 --price-cents 27000
barberdesk --db shop.db payroll 2026-02-01 2026-02-28
barberdesk --db shop.db report no-show --start 2026-02-01 --end 2026-02-28
barberdesk --db shop.db export-csv clients --out clients.csv
barberdesk --db shop.db import-csv clients clients.csv
barberdesk --db shop.db backup backup.json
barberdesk --db shop.db restore backup.json
barberdesk --db shop.db setting set vat_bps 2000   # 20% VAT
```

Add `--json` before the command for machine-readable output.

> Demo data warning: `seed-demo` loads fictional data including a
> redeemable gift card with a publicly known code (`DEMO-GIFT-50`).
> Seed only into a throwaway database, never your live shop database.
> Seeding is atomic and idempotent.

## Settings

`setting list` shows everything: VAT rate, sanitation max age,
consent/patch-test validity, cancellation window and fee percents,
deposit rules, no-show flag threshold, discount cap, commission
inclusion switches, currency and business name.

## Data and privacy

Everything is local. The database is one SQLite file (`--db`); the
dashboard listens on 127.0.0.1 only and refuses any other bind
address. Nothing is sent anywhere. Back up the `.db` file (or use
`backup` for a portable JSON copy) — if the disk dies without a
backup, the data is gone.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

354 tests cover domain validation, scheduling conflicts,
sanitation/license/consent blocking, money math, membership credits,
payroll, report denominators, CSV round-trips and bad rows,
backup/restore validation, CLI and web smoke, plus regression tests
for every finding of the independent adversarial review
(`docs/REVIEW.md`, `tests/test_review_fixes.py`).

## License

Proprietary, single-business use — see `LICENSE`. One purchase covers
one barbershop location.
