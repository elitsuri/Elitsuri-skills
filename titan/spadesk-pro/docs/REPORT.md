# SpaDesk Pro — Build Report

## What was built

A complete, local-first spa & wellness center management product in
Python 3.11+ standard library only, backed by a single SQLite file
(WAL, foreign keys on, schema version 2 (v1 databases/backups upgrade in place), integrity check). Every
mutation — including its validation reads — runs inside one
`BEGIN IMMEDIATE` transaction.

Domain coverage:

- **Clients**: status, health flags, allergies, pregnancy flag,
  intake/consent signed + expiry, emergency contact.
- **Therapists**: specialties, certifications with expiry, weekly
  availability, per-treatment fee + revenue-share bps.
- **Rooms**: massage / facial / wet / hammam / sauna / couples,
  capacity, active switch.
- **Services & add-ons**: duration, cleanup buffer, net price, credit
  cost, required specialty/certification, required room type,
  contraindicated flags, couples/prenatal/heat/deep-pressure markers;
  add-on allergen tags.
- **Safety rules enforced at booking**: room-type match; heat refused
  for pregnancy/hypertension/heart condition/fever; deep-pressure
  refused for pregnancy/osteoporosis/blood thinners/recent surgery;
  catalog contraindications; prenatal requires pregnant client and
  unexpired prenatal certification; couples requires couples room
  (capacity 2+) and two distinct therapists, atomically; allergen
  add-ons refused; expired/missing consent blocks (configurable).
- **Packages**: credit ledger (grant/consume/refund/expire/forfeit/
  adjust), never negative, earliest-expiring first, freeze within
  allowance extending expiry (capped), cancel with forfeit.
- **Appointments**: conflict-safe across therapist/room/client
  including cleanup buffer; couples with two therapists; check-in
  window; completion; cancellation/no-show policy (free window,
  late/no-show fees, spa/excused full refund of credits and money,
  gift-card money restored to the card, fee invoiced separately).
- **Waitlist**: ordered promotion on cancellation or manually,
  skipping ineligible entries, savepoint-rolled-back attempts.
- **Retail**: stock, low-stock, atomic sale + invoice.
- **Gift cards**: issue/redeem/expire/cancel, ledger, balance never
  negative, held as liability (issuance is not revenue).
- **Money**: integer cents, net prices, configurable VAT
  (`tax_rate_bps`) exact round-half-up, partial payments, overpayment
  refusal, refunds capped at amounts actually paid per method,
  void/write-off, arrears aging.
- **Payroll**: fee + revenue share per completed treatment; couples
  price split between both therapists.
- **Reports**: summary, revenue by kind, arrears, room/therapist
  utilization, outcomes/no-show rate, package liability, gift-card
  liability, expiring consents/certifications/packages/cards, retail,
  payroll, client statement.
- **Interfaces**: argparse CLI (69 subcommands, JSON output,
  `--db`, `--now` clock override), read-only localhost dashboard
  (escaped output, no external assets, POST returns 405), idempotent
  demo seed from `examples/demo-data.json`.
- **Data portability**: CSV export/import per table
  (formula-injection neutralization, all-or-nothing) and JSON
  backup/restore with shape/FK/domain validation.
- **Packaging**: `launcher.py`, `pyproject.toml`, `LICENSE`,
  `install.bat`, `run.bat`, `build-exe.bat`, English `README.md`,
  `docs/MEETING.md`.

## Verification

Test suite (run from the product directory):

```
$ python3 -m unittest discover -s tests
Ran 366 tests
OK
```

Coverage includes domain/money validation matrices, safety and
contraindication rules, scheduling conflicts incl. buffer edges and
couples atomicity, credit ledger invariants and freeze, cancellation
settlement (cash and gift-card), waitlist promotion order/skipping,
invoices/VAT/refunds/void/write-off, retail stock atomicity, gift
cards, payroll incl. couples split, all reports, CSV round-trip and
rollback, backup tamper rejection, CLI end-to-end via subprocess,
web escaping plus a real-HTTP smoke (200/404/405), and two-connection
concurrency races (last room slot, last credit, last stock item,
gift-card balance, invoice payment — exactly one winner each).

Two bugs were found by the tests during the build and fixed:
health flags were dropped by a double-parse in the booking safety
check (contraindications silently not enforced), and CSV import
needed deferred foreign keys because packages and invoices reference
each other.

Smoke run (fictional demo data, clock pinned to 2026-02-02 09:00):

- `seed-demo` created 6 rooms, 4 therapists, 6 services, 3 add-ons,
  3 package plans, 4 clients, 4 products, 2 packages, 1 gift card,
  4 appointments; 0 skipped. Re-seeding is idempotent (covered by
  tests).
- Booked an additional Swedish massage via CLI: appointment 5,
  status `booked`, invoice total 32760 cents (28000 net + 17% VAT).
- `report summary`: 4 active clients, 5 upcoming appointments,
  12 package credits outstanding, gift-card liability 10000 cents,
  1 low-stock product.
- Dashboard over real HTTP: `GET /api/summary` → 200,
  `GET /` → 200 (2199 bytes).

## Design decisions

- Credits are reserved at booking; free/spa/excused cancellation
  refunds them, late/no-show forfeits them.
- Credit-paid appointments invoice only add-ons (package sale already
  invoiced); payroll share still uses the full service price.
- Cancellation voids the original invoice and re-invoices any fee,
  so collected-revenue reporting never double-counts retained money.
- Cash refunds are capped at non-gift payments; gift-card refunds
  restore the card. A gift card cannot be converted to cash.
- One appointment per room regardless of capacity; capacity only
  qualifies couples rooms. Cleanup buffer may run past closing;
  the treatment may not, and treatments cannot cross midnight.
- No hard deletes anywhere: deactivate / cancel / void / write-off.
- Waitlist preferred therapist is a preference: promotion tries the
  preferred therapist first, then the therapist whose slot freed.

## Independent review fixes (2026-12-20)

An independent adversarial review (`docs/REVIEW.md`) scored the
product **7.5/10** and found 2 Critical, 13 Major and 12 Minor
findings. All Critical and Major findings and all 12 Minor
findings were fixed, with 38 regression tests in
`tests/test_review_fixes.py` reproducing the reviewer's scenarios
(suite: 328 → 366 tests, all passing). One existing test was
updated: the integrity check now expects schema version 2.

- **Critical**: two-gift-card cancellation settlement no longer
  creates money (per-card fee retention/refund allocation, restore
  capped at initial value); couples partner allergens are checked.
- **Major**: restore/CSV domain validation now covers enums,
  ranges, settings, JSON columns, ledger/payment/invoice
  arithmetic and overlapping appointments, with clean errors for
  non-object rows; cancelled/expired gift cards no longer trap
  cancellations or strand invisible money (cash conversion /
  revive-with-extension, liability includes expired balances,
  sweep ledgers them); safety is re-checked at check-in and
  completion before start is refused; credits refunded to
  cancelled/expired packages reactivate them and summary/liability
  share one definition, and cancelling a package with reserved
  credits is blocked; already-expired package purchases are
  refused; payroll rates snapshot at completion (schema v2);
  waitlist couples promotion tries every second therapist and
  supports a partner client; certification matching is exact-type
  with issued-on validity; sauna/hammam implies heat; settlement
  uses the original tax rate and never resurrects written-off
  invoices; dashboard upcoming shows future appointments only;
  CLI bad `--now`/corrupt DB/bad `--lines` exit cleanly.
- **Minor**: exact-midnight end allowed; refunds capped per
  payment method; revenue excludes written-off and reports
  after-refunds figures; couples payroll odd cent to therapist 1;
  CSV quote/whitespace formula text round-trips; demo seed is
  idempotent on later days; intro plans are one-per-client;
  hopeless waitlist entries are refused; check-in closes at
  treatment end and freeze counts elapsed days; web HEAD/OPTIONS
  return 405, non-localhost binding warns, 500s are generic and
  `/api/appointments` hides notes; CLI parity commands added
  (69 total); `build-exe.bat` bundles the demo data and the CLI
  finds it inside the EXE.

Schema v2 adds payroll snapshot columns on appointments, a
waitlist partner column, certification `cert_type`, and package
plan `intro_only`. Existing databases migrate in place; v1
backups and older CSV exports restore/import with defaults.

## Known limitations

- Single business, single currency setting, naive local time (no
  timezone/DST handling), matching the rest of the Desk line.
- Dashboard is read-only by design; all writes go through the CLI
  (or the Python API).
- CSV import inserts rows as-is including ids — intended for a fresh
  database; JSON restore is the full-fidelity path.
- No online booking, reminders, or payment-gateway integration.
- `build-exe.bat` needs internet once to download PyInstaller; the
  product itself runs offline from source.
