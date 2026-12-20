# NailDesk Pro

Complete, fully-local management software for nail salons
(manicure, pedicure, gel polish, acrylic full sets and fill-ins,
nail art, soak-off removal): clients with allergy and medical
safety gates, an under-16 acrylic/gel guardian-consent policy and
consent-form expiry, technicians with skill and certification
expiry, stations blocked when UV/LED lamp bulb hours, maintenance,
ventilation filters or tool sterilization are overdue,
conflict-safe scheduling with recurring fill-ins, a waitlist and
deposits, prepaid membership packs with an exactly-once credit
ledger, chemical lot/expiry inventory, VAT invoices, gift cards,
commission payroll on collected money only, hygiene/compliance
logs and reports.

**Price: $49 (one-time, single business).** Python 3.11+ standard
library only — no downloads, no subscriptions, no cloud. Your data
lives in one SQLite file on your own computer. No network calls.

## Quick start

Windows:

1. Double-click `install.bat` (checks Python, creates a local venv;
   works offline).
2. Double-click `run.bat` — it starts the server and opens the
   dashboard in your browser at `http://127.0.0.1:8767/` (this
   computer only; it rejects non-local `Host` headers so DNS
   rebinding cannot read it, and its forms carry a CSRF token, so
   other websites cannot drive it). The dashboard has no login:
   `serve --host 0.0.0.0` is refused unless you also pass
   `--allow-remote`, acknowledging that anyone who can reach it can
   read client/medical data.

Any platform:

```bash
python3 launcher.py --db naildesk.db init
python3 launcher.py --db naildesk.db seed-demo
python3 launcher.py --db naildesk.db report summary
python3 launcher.py --db naildesk.db serve --port 8767 --open
```

Demo data is fictional and dated relative to today; seeding twice is
safe — the second run reports `already_seeded` and changes nothing.
Seeding works even if you already added real clients, and it is
atomic: a failure leaves no partial demo data.

## What it enforces (not just records)

- **Allergy & medical gates:** every service declares its chemicals
  (gel = HEMA/acrylate, acrylic/fill-in = acrylate/HEMA, removal =
  acetone, by default); a client allergic to any of them cannot be
  booked or completed. The catalog cannot weaken these gates:
  chemicals may be extended but never reduced below the
  kind-inherent set, required skill/station cannot be blanked for
  kinds that need them, and changing a service's kind recomputes
  its chemicals/skill/station defaults. Fungal infection and open
  wounds hard-refuse every hands-on service (consultations stay
  open). Diabetes, neuropathy and poor circulation gate pedicures
  behind a recorded medical clearance.
- **Minors:** acrylic/gel/fill-in work under 16 (configurable)
  requires recorded guardian consent and a guardian name; chemical
  services are never offered under the absolute floor (default 12),
  and a date of birth is mandatory before chemical work so the
  policy can be verified. Consent forms expire (default 365 days)
  and an expired consent blocks booking and completion.
- **Technicians:** required-skill matching (manicure / pedicure /
  gel / acrylic / nail-art / removal), weekly availability windows,
  days off, and valid license + hygiene certification required to
  book (checked on the appointment date) and to complete (checked
  on the completion day). Expiry dates are inclusive. Note: a
  technician with **no availability windows recorded is bookable at
  any hour** — record windows if that is not intended.
- **Stations:** manicure tables, pedicure chairs, UV/LED lamps and
  ventilation units. A station is blocked when its autoclave
  sterilization log is stale (default: same-day) or failed, when
  maintenance or the ventilation filter is overdue, and — for
  lamp-cured gel/acrylic/art work — when lamp bulb hours are
  exhausted. Booking checks sterilization as of today and
  maintenance/lamp state as of the appointment date; completion
  re-checks everything on the day. Completing lamp-cured work
  automatically logs bulb hours (ceil of duration/60) against the
  station, so the exhaustion gate cannot be bypassed by never
  logging hours; manual logging adds on top. Logging a lamp-bulb
  or filter change resets the corresponding counter/due date.
- **Appointments:** technician/station/client overlap protection
  including cleanup buffers (back-to-back after the buffer is fine;
  completed appointments keep occupying their slot), deposits
  (default 20%, per-service override), late-cancellation and
  no-show forfeiture per policy (deposit refunds go back to the
  original tender — a gift-card-funded deposit re-credits the card,
  never pays out cash), recurring fill-in series on a 2- or 3-week
  cycle booked atomically (all occurrences or none), a waitlist
  with offer/book flow that enforces queue order, desired
  date/window and technician preference (explicit `--override`
  to jump the queue), and rescheduling that re-runs every
  eligibility gate including membership expiry/freeze. Work cannot
  be completed before its start time (60-minute early-arrival
  grace), the deposit must be paid in full, and fresh single-use
  items (file/buffer) must be confirmed for the client before
  completion; chemical lots used are recorded.
- **Memberships / prepaid packs:** visit packs with a credit ledger
  (purchase / redeem / restore / cancelled), expiry,
  freeze/unfreeze (expiry extends only by days actually spent
  frozen), and a service-kind restriction option. A credit is
  debited **exactly once per visit**: redeem-then-complete and
  invoice-apply never double-debit, cancelling restores the credit,
  a no-show consumes it, credit value applies only to a completed
  visit and only from the pack debited for it, and a second
  invoice for the same visit cannot re-apply it (later extras go
  on an explicit extras-only invoice, which applies no deposit or
  membership value). Credits promised to already-booked visits are
  reserved, so a 1-credit pack cannot back a recurring series.
  Per-credit value is `price // credits` with the division
  remainder carried by the final credit, so no cent is stranded;
  the pack price is pre-VAT (the purchase invoice adds VAT on top,
  credit value derives from the pre-VAT price). Refunding a pack
  purchase — or voiding its invoice — cancels an unused pack in
  the same transaction; a partly-used pack cannot be refunded or
  voided into free credits.
- **Inventory:** gel polishes (brand/color), acrylic powder/liquid,
  single-use files/buffers, retail products and chemicals with lot
  numbers and expiry dates. Expired or inactive stock cannot be
  sold, invoiced or used in a visit; product invoice lines check
  and decrement stock in the same transaction (voiding restocks
  exactly what the invoice decremented, per the stock ledger);
  low-stock and expiring-soon alerts are reported; every stock
  movement is ledgered and stock never goes below zero.
- **Money:** invoices with configurable VAT, deposits applied to
  the final invoice once the visit is completed, membership credit
  applied at its per-visit value, partial payments, gift cards
  (usable for deposits, invoices and retail, always debited in the
  same transaction), atomic retail sales, and kind-aware refunds
  and void-with-reversal: refunding a deposit debits the deposit
  ledger, refunding a gift-card sale cancels the unused card,
  refunding/voiding a membership purchase cancels the unused pack,
  gift-card and deposit balances are restored to their original
  tenders, stock is restocked, and an audit note is kept — funded
  value never survives its own refund. One live visit invoice per
  appointment (extras-only invoices excepted), so a visit cannot
  be double-charged or double-pay commission. Invoice issue and
  payment dates are bounded (not future, not over a year back) so
  revenue cannot be shifted between periods at will. Revenue
  counts cash once: gift-card sales and membership purchases count
  when the money arrives, redemptions/applications are not counted
  again.
  **Commission payroll is computed only on money actually
  collected** — the membership-covered portion of a visit earns no
  commission, a half-paid invoice earns half, refunds claw back —
  plus hourly pay for completed minutes. Every check-then-write
  money operation runs inside one `BEGIN IMMEDIATE` transaction, so
  the dashboard and CLI can share one database file without
  double-spending. All money is integer cents.
- **Hygiene & compliance:** autoclave/chemical/UV sterilization log
  with cycle IDs, maintenance log, incident log with resolution,
  and a compliance report (blocked stations, expiring consents and
  certifications, expired/expiring products with lots, low stock,
  open incidents, expiring memberships).
- **Reports:** summary, revenue by method/kind with VAT, technician
  utilization against scheduled hours, no-show/cancellation rates
  with honest n/N denominators, membership liability, retail sales,
  rebooking rate, service mix, commission payroll, compliance,
  inventory value, client balances.
- **Data:** CSV export of any table (spreadsheet formula injection
  neutralized, including BOM/zero-width-prefixed formulas), CSV
  import for clients, products, technicians and services with
  per-row errors, and atomic JSON backup/restore. Restore fully
  validates the payload first — app tag, all tables, column types
  and ranges (negative stock/prices, absurd commission, string
  booleans and bad dates are rejected), choice vocabularies,
  cross-field consistency (invoice totals, credit value, gift-card
  balance), uniqueness, the complete settings set and foreign
  keys — so a corrupt backup is rejected instead of wiping your
  data. Backups from older versions restore with defaults for
  newer columns.

## CLI examples

Money is always integer cents (4500 = 45.00).

```bash
DB="python3 launcher.py --db naildesk.db"
$DB init
$DB settings --set business_name "Glow Nails"
$DB settings --set vat_bps 1800            # optional: 18% VAT

$DB technician add "Mia Polish" --skills manicure,pedicure,gel,acrylic,nail-art,removal \
  --hourly-rate-cents 1800 --commission-bps 2000 \
  --license-expires-on 2027-06-01 --hygiene-cert-expires-on 2027-06-01
$DB station add "Table 1" --type manicure-table
$DB station sterilize 1 --method autoclave --cycle-id CYC-1
$DB service add "Gel Polish" gel-polish --duration-minutes 60 \
  --buffer-minutes 10 --price-cents 4500
$DB client add "Alex Adult" --dob 1996-05-10 \
  --consent-signed-on 2026-01-15 --preferred-shape almond

$DB appointment book 1 1 1 "2026-02-03 10:00" --station-id 1
$DB appointment pay-deposit 1 900
$DB appointment complete 1 --single-use-confirmed --chemical-lots LOT-G100
$DB appointment invoice 1
$DB invoice pay 1 3600 --method card

$DB membership buy 1 "Gel Pack" 4 16000 --service-kind gel-polish
$DB appointment book-recurring 1 1 5 "2026-02-17 10:00" \
  --station-id 1 --occurrences 4 --interval-weeks 2
$DB waitlist add 1 1 2026-02-05 --window-start 10:00 --window-end 14:00
$DB product sell 1 3 --qty 1 --method cash
$DB gift-card create GIFT-1 10000
$DB report payroll
$DB report compliance --within-days 30
$DB export-csv clients --out clients.csv
$DB import-csv clients clients.csv
$DB backup backup.json
```

Run `python3 launcher.py --help` for every command (grouped:
`client`, `technician`, `station`, `service`, `appointment`,
`waitlist`, `membership`, `product`, `gift-card`, `invoice`,
`incident`, `report`).

## Policy settings

`vat_bps`, `default_deposit_percent`, `cancel_window_hours`,
`late_cancel_forfeit_percent`, `no_show_forfeit_percent`,
`consent_valid_days`, `sterilization_valid_days`,
`minor_enhancement_age`, `chemical_min_age`, `fill_cycle_weeks`,
`invoice_due_days`, `gift_card_valid_days`, `membership_valid_days`,
`lamp_bulb_max_hours`, `filter_interval_days`, `business_name`,
`currency` — set with `settings --set KEY VALUE`, view with
`settings`.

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
