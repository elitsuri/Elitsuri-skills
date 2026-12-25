# SkiDesk Pro

Local-first management software for a **ski & snowboard rental and
service shop** — equipment fleet, rental contracts with deposits and
waivers, tuning/repair workshop, retail sales, gift cards, invoices
and reports. One SQLite file, Python standard library only, no
accounts, no cloud, no network calls. Your shop data never leaves
your computer.

## Quick start

**Windows:** double-click `install.bat` once, then `run.bat`. The
dashboard opens in your browser at `http://127.0.0.1:8766/`
(localhost only).

**Any platform with Python 3.11+:**

```bash
python3 launcher.py demo-seed     # optional: load demo data
python3 launcher.py serve --open  # dashboard
python3 launcher.py --help        # all CLI commands
```

Try the demo: `demo-seed` loads a fictional shop (Powder House
Rentals) with customers, staff, a seven-item fleet, retail products,
one checked-out rental, one reservation and two workshop jobs.
Seeding needs an empty database and is a no-op when data exists.

## What it does

### Customers and waivers
Name, phone, email, height/weight/boot size and ability level for
fitting, plus a liability-waiver flag with the signed date. A rental
cannot be checked out until the waiver is signed.

### Equipment fleet
Skis, snowboards, boots, poles and helmets, each with a unique asset
code, brand/model, size/length, condition, status
(available / rented / maintenance / retired / lost), purchase cost,
half-day / day / weekend / week rental rates, deposit, and a binding
DIN range for skis. Rental counts drive the maintenance-due report.

### Rental contracts
Multi-item contracts (`RNT-000001`, never reused) with a rate plan
per item, priced by billing units over the booked period. The same
asset can never be double-booked: overlapping reservations and
active rentals are rejected, back-to-back bookings are fine, and
availability search filters by type, size, length and date range.
Deposits are collected before checkout (configurable), released on
return with any unpaid balance deducted first; a deposit cannot be
refunded mid-rental or re-collected after return. Partial returns,
extensions (unreturned items re-priced, conflict-checked; returned
items keep their price), late fees per hour with a
configurable cap, damage charges with condition notes, lost-item
charges, capped discounts with a mandatory reason, partial payments
and refunds — overpayment is always rejected. Overdue rentals are
flagged automatically.

### Tuning & repair workshop
A service catalog (hot wax, edge tune, full tune, binding mount,
binding release test, base repair, stone grind, boot fitting, race
tune — seed it with `service-seed`, then edit freely) with prices
and estimated minutes. Jobs for customer equipment or fleet
equipment run a guarded pipeline:
`received → in_progress → quality_check → ready → picked_up`
(rework loops back from quality check; cancellation restocks parts).
Technician assignment, parts consumed from retail stock, rush fees,
promised dates with overdue flags, labor-minute logging for payroll,
and pickup blocked until the balance is paid. Fleet equipment in
the workshop is marked maintenance and returns to available —
with its service counter reset — at pickup. One open job per fleet
item, and lost/retired/rented equipment cannot enter the workshop.

### Retail, gift cards, invoices
Products with stock levels, reorder points and low-stock alerts;
sales decrement stock, returns restock, reduce the amount owed by
the proportional value of the returned goods (discount and tax
included, paid or not), and refund only the excess actually
collected — back to the original tender, so gift-card money returns
to the card and can never be cashed out while the card is active or
refunded twice; a voided/expired card's share falls through to
cash instead of being trapped on the card. Manual refunds likewise
go back by the original tender only.
Gift cards issue, redeem partially against rentals/jobs/sales
(never a cancelled record), refund back to the card (never onto an
expired card — that share falls through to cash), expire and
void, with a full ledger. Expired card value is reported as
breakage, not liability.
Invoices (`INV-000001`, sequential, **never reused** — not after a
void, not after restoring an older backup) are generated from
rentals, jobs or sales (never a cancelled record or a fully
returned sale; a record with a live invoice must void it before
cancelling) with the tax snapshot from creation time and a frozen
snapshot of the line items and header (shop name, currency symbol,
customer name), so later late fees, damage, added parts, returns
or renames never rewrite an issued invoice. They print as plain
text ready to email, and the printed lines always sum to the
total.

### Money and configuration
Integer cents everywhere — no float ever touches money. Settings:
shop name, currency and symbol, tax rate (basis points), late-fee
rate and cap, deposit-required policy, maximum discount, fleet
maintenance interval, gift-card expiry, shop hours.

### Reports
Daily revenue by category (cash collected; deposits are liabilities,
reported separately), fleet utilization % overall and per type,
overdue rentals with contact details, equipment due for
maintenance, technician workload and payroll, top customers, low
stock, outstanding balances, deposits held, gift-card liability and
per-asset profitability versus purchase cost.

### Data safety
CSV import/export for customers, fleet and products (imports are
all-or-nothing with row-numbered errors, accept Excel BOM/minimal
columns, and exports neutralize spreadsheet formula injection —
including BOM- and apostrophe-prefixed formulas — with an exact
export/import round trip).
Full JSON backup with a SHA-256 checksum; restore verifies the
checksum and then validates settings, types, ranges, enums,
uniqueness, every cross-table reference (including payment,
invoice, stock-move and gift-ledger references), counters, money
consistency (gift-card payments reconciled against the gift
ledger per card and record, invoices tied to their record's
customer/tax/discount/totals, tender nets, sale refund totals,
stock moves tied to sale/job quantities) and cross-entity state
consistency (equipment status vs checked-out rentals and open
jobs, rental/job status vs items and timestamps, one open job per
fleet item, no overlapping bookings) before replacing data
atomically — a tampered backup that the live service could never
have produced is rejected, even with a recomputed checksum. Every mutation runs inside
one SQLite write transaction covering its validation checks as well
as its writes, so concurrent payments, refunds, deposit releases,
gift-card operations, job cancellations and stock adjustments can
never double-pay, double-restock or lose an update, and a second
checkout of the same asset fails cleanly. A corrupt or foreign
database file is refused rather than replaced.

## Interfaces

- **Web dashboard** (localhost only, no external assets, all values
  HTML-escaped, cross-site POSTs refused): dashboard, customers,
  fleet, rentals, service jobs, sales, reports, with add-customer
  and add-equipment forms.
- **CLI**: 50+ commands (`customer-add`, `rental-create`,
  `job-advance`, `sale-create`, `pay`, `gift-redeem`,
  `invoice-create`, `report …`, `backup`, `restore`, …). Money
  arguments are integer cents; output is JSON.
- **Python API**: `from skidesk import SkiService, Reports`.

## Development

```bash
python3 -m unittest discover -s tests -v   # 398 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (that step downloads PyInstaller; SkiDesk Pro itself
runs from source, fully offline).

## License

See `LICENSE`. Keep your own backups of your database file
(`backup` command) — it is the whole shop.
