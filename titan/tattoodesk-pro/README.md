# TattooDesk Pro

Complete, fully-local management software for tattoo and piercing
studios: clients with strict 18+ enforcement, medical flags and
consent-form expiry, artists and piercers with certification expiry,
stations blocked when sterilization or spore tests are overdue,
conflict-safe scheduling with deposits and a design-approval workflow,
single-use needle-lot traceability, healing follow-ups, inventory,
quotes, VAT invoices, gift cards, commission payroll and reports.

**Price: $49 (one-time, single business).** Python 3.11+ standard
library only — no downloads, no subscriptions, no cloud. Your data
lives in one SQLite file on your own computer. No network calls.

## Quick start

Windows:

1. Double-click `install.bat` (checks Python, creates a local venv;
   works offline).
2. Double-click `run.bat` — it starts the server and opens the
   dashboard in your browser at `http://127.0.0.1:8766/` (this
   computer only; its forms carry a CSRF token, so other websites
   cannot drive it).

Any platform:

```bash
python3 launcher.py --db tattoodesk.db init
python3 launcher.py --db tattoodesk.db seed-demo
python3 launcher.py --db tattoodesk.db report summary
python3 launcher.py --db tattoodesk.db serve --port 8766 --open
```

Demo data is fictional and dated relative to today; seeding twice is
safe — the second run reports `already_seeded` and changes nothing.
Seeding works even if you already added real clients, and it is
atomic: a failure leaves no partial demo data.

## What it enforces (not just records)

- **Age & consent:** tattoo/piercing clients must meet the minimum
  age (default 18; optional guardian-consent policy with its own
  age floor, default 16 — guardian consent never applies below it),
  have verified ID, and a signed, unexpired consent form. Blocking
  medical flags (e.g. pregnancy, hemophilia, isotretinoin) stop
  work; consultations stay open to everyone. Expiry dates are
  inclusive: a consent, certification, spore test or gift card is
  valid through its expiry date.
- **Artists:** role and specialty/piercing-type matching, weekly
  availability windows, and valid license + bloodborne-pathogens
  certification required to book or complete work.
- **Stations:** tattoo/piercing station types, and a station is
  blocked when its autoclave or weekly spore test is overdue or
  failed. Booking checks compliance as of today; completion
  re-checks on the day. Chemical sterilization logs are kept for
  traceability only and do not satisfy compliance (the CLI warns
  when you log one).
- **Appointments:** artist/station/client overlap protection
  (back-to-back allowed; completed appointments keep occupying
  their slot), deposits (default 30%, per-service override; hourly
  services — including hourly cover-ups — price by duration),
  late-cancellation and no-show forfeiture per policy, design
  workflow (sketch → revision → approved) that must reach
  "approved" before tattoo work, and multi-session series with
  progress tracking. Rescheduling re-runs every eligibility gate
  for the new date and reprices the deposit. Work cannot be
  completed before its start time (60-minute early-arrival grace),
  and a positive patch test blocks completion for that substance
  (`complete --substances "red ink"`).
- **Traceability & aftercare:** completing work requires the
  single-use needle lot number, records ink lots and jewelry,
  consumes sterilized jewelry from stock, flags aftercare issued,
  and schedules 2-week and 6-week healing check follow-ups.
- **Money:** quotes with an honest range, invoices with configurable
  VAT, deposits applied to the final invoice once the work is
  completed, partial payments, gift cards (usable for deposits and
  retail too, always debited in the same transaction), atomic
  retail sales, refunds and void-with-reversal (gift-card and
  deposit balances restored, stock restocked, audit note kept), and
  a commission payroll report prorated by payments collected in the
  period. Forfeited deposits count as collected revenue. Every
  check-then-write money operation runs inside one write
  transaction, so the dashboard and CLI can share one database
  file without double-spending. All money is integer cents — no
  floating-point rounding surprises.
- **Reports:** revenue, artist utilization, no-show/cancellation
  rates with honest n/N denominators, deposit forfeitures, service
  mix, compliance/expiry, follow-ups due, inventory value, client
  balances.
- **Data:** CSV export of any table (spreadsheet formula injection
  neutralized), CSV import for clients and products with per-row
  errors, and atomic JSON backup/restore. Restore fully validates
  the payload first — all tables, column types, ranges, statuses,
  dates, the complete settings set and foreign keys — so a partial
  or corrupt backup is rejected instead of wiping policy settings.
- **Updates:** artists (renewed license/bloodborne dates), services,
  products, stations and client date of birth can all be corrected
  in place with `update-artist`, `update-service`, `update-product`,
  `update-station` and `update-client` — no recreating records.

## CLI examples

Money is always integer cents (10000 = 100.00).

```bash
DB="python3 launcher.py --db tattoodesk.db"
$DB init
$DB set-setting business_name "Ink & Anchor"
$DB set-setting vat_bps 1700            # optional: 17% VAT

$DB add-artist "Maya Ink" --role both \
  --specialties traditional,blackwork --piercing-types ear-lobe,helix \
  --hourly-rate-cents 12000 --commission-bps 5000 \
  --license-expires-on 2027-06-01 --bloodborne-expires-on 2027-06-01
$DB add-station "Station 1" --type tattoo
$DB log-sterilization 1 --method spore_test
$DB log-sterilization 1 --method autoclave
$DB add-service "Custom Tattoo" tattoo_hourly \
  --duration-minutes 120 --hourly-rate-cents 12000 --min-charge-cents 8000
$DB add-client "Alex Adult" --date-of-birth 1996-05-10 \
  --id-verified --consent-signed-on 2026-01-15

$DB book 1 1 1 "2026-02-03 10:00" --station-id 1
$DB pay-deposit 1 7200
$DB design 1 approved
$DB complete 1 --needle-lot NDL-LOT-001 --ink-lots BLK-1
$DB invoice 1 --appointment-id 1 --apply-deposit \
  --line "Custom tattoo session|1|24000||1"
$DB pay 1 16800 --method card
$DB refund-payment 2 --amount-cents 1000 --reason "goodwill"
$DB void-invoice 3 --refund --reason "issued in error"
$DB update-artist 1 --license-expires-on 2028-06-01
$DB sell 1 4 --qty 1 --method gift_card --gift-card-code GIFT-1
$DB report payroll
$DB export clients --out clients.csv
$DB backup backup.json
```

Run `python3 launcher.py --help` for every command.

## Policy settings

`min_age`, `allow_minor_with_guardian`, `guardian_min_age`,
`default_deposit_percent`,
`cancel_window_hours`, `late_cancel_forfeit_percent`,
`no_show_forfeit_percent`, `touchup_free_days`, `consent_valid_days`,
`spore_test_interval_days`, `sterilization_valid_days`,
`healing_check_1_days`, `healing_check_2_days`, `quote_range_percent`,
`invoice_due_days`, `vat_bps`, `business_name`, `currency` — set with
`set-setting`, view with `settings`.

## Build a standalone EXE (optional)

`build-exe.bat` uses PyInstaller inside a local venv (needs internet
once to download PyInstaller). The product itself runs from source
with no EXE and no downloads.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

Proprietary, single-business use — see `LICENSE`.
