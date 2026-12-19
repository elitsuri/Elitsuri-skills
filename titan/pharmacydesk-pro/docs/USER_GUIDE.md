# PharmacyDesk Pro - User Guide

PharmacyDesk Pro is local-first pharmacy management software. Price:
$49 one-time. This guide covers every command and workflow.

> PharmacyDesk Pro is an operations tool, not medical advice and not
> a substitute for regulated pharmacy systems where the law requires
> them.

## How to read the examples

Sections 1-14 are **one consistent sequence**: run the commands in
order, starting in an empty folder, and every command succeeds with
the IDs shown in the text. The sequence starts by loading the
fictional demo data, so product 1 is Paracetamol, product 2 is
Amoxicillin (prescription), product 3 is Codeine (controlled), and
the demo already contains sale 1, prescription 1, and purchase
order 1. Later examples build on that state; do not run a later
block on its own against a different database and expect the same
IDs. Section 15 (web interface) is a standalone fragment because the
server runs until you stop it.

The global `--db` option goes **before** the subcommand. Without it,
the database path comes from the `PHARMACYDESK_DB` environment
variable, or defaults to `pharmacydesk.db` in the current folder.
The sequence below uses that default file.

Conventions:

- Money is typed as a decimal amount, for example `12.50`. It is
  stored as integer cents; more than two decimals is rejected.
  Money fields print as raw cents plus the formatted amount, for
  example `total_cents: 2650 (26.50)`.
- Dates are ISO format: `YYYY-MM-DD`, with ASCII digits. Sale,
  refill, and payment dates must be within one day in the future
  and 366 days in the past; the sequence uses today's date by
  default for those, and far-future expiry/validity dates so it
  keeps working whenever you run it.
- Item lists use a repeatable `--item` option:
  - sale: `--item PRODUCT_ID:QTY`
  - prescription: `--item PRODUCT_ID:QTY:REFILLS`
  - purchase order: `--item PRODUCT_ID:QTY:COST`
- Errors print `Error: ...` and exit with code 1. Nothing is written
  when an operation fails - each command is atomic.

## 1. Getting started

```bash
pharmacydesk init      # create pharmacydesk.db
pharmacydesk demo      # load fictional demo data (empty database only)
pharmacydesk dashboard # see where things stand
pharmacydesk --help    # full command help
```

`demo` creates a fictional pharmacy with suppliers, products,
batches (including one expiring soon and one already expired),
customers, a dispensed prescription, a paid sale, and an ordered
purchase order. Dates are relative to today, so the expiry
demonstration always works.

## 2. Dashboard and settings

```bash
pharmacydesk dashboard
pharmacydesk settings show
pharmacydesk settings set --pharmacy-name "My Pharmacy" --currency USD --tax-bp 0 --expiry-warn-days 90
```

The dashboard shows active products, sellable units, inventory
value, low-stock count, batches expiring soon or already expired,
open recalls, active prescriptions, sales today and this month,
arrears, and open purchase orders. This sequence sets the tax rate
to 0 so the sale totals below are easy to check; the demo default
is 500 basis points (5%).

Settings: pharmacy name, currency (three uppercase letters), tax
rate in basis points (0-10000; 875 means 8.75%), and the expiry
warning window in days (0-3650, default 90). Tax applies to taxable
products only and is rounded half up to the nearest cent.

## 3. Suppliers

The demo already has suppliers 1 and 2, so this adds supplier 3:

```bash
pharmacydesk supplier add --name "Acme Pharma Distribution" --email orders@example.com --phone "+1-555-0100" --lead-days 3
pharmacydesk supplier list
```

Suppliers have a lead time in days (default 3) used for planning.
Inactive suppliers cannot receive new purchase orders.

## 4. Products

The demo catalogue has products 1-8, so this adds product 9:

```bash
pharmacydesk product add --sku ALOE-100 --name "Aloe Vera Gel 100ml" --price 10.00 --category personal_care --manufacturer "Acme" --unit tube --cost 4.00 --reorder-point 5
pharmacydesk product list
pharmacydesk product show 9
```

Categories: `otc`, `prescription`, `controlled`, `vitamin`,
`personal_care`, `device`, `other`. SKUs are unique ignoring case.
The category drives the safety flags: a `controlled` category
product is always controlled and prescription-required, and a
`prescription` category product always requires a prescription,
even if you do not pass `--controlled` or
`--requires-prescription`. The reorder point drives the low-stock
report. Inactive products cannot be sold.

## 5. Batches, expiry, and stock

The demo has batches 1-10, so receiving product 9 creates batch 11
with 100 units; the adjustment leaves 98:

```bash
pharmacydesk batch receive --product-id 9 --lot LOT-1001 --expiry-date 2099-06-30 --quantity 100 --supplier-id 3 --cost 4.00
pharmacydesk batch list
pharmacydesk batch quarantine 11 --reason "Damaged outer packaging"
pharmacydesk batch release 11
pharmacydesk adjust --batch-id 11 --delta -2 --reason "Broken units found on shelf"
```

Rules that protect you:

- A batch's expiry date must be on or after its received date.
- Receiving the same product + lot + expiry again merges into the
  existing batch, unless that batch is quarantined or recalled, in
  which case the receipt is refused; use a different lot.
- Sellable stock counts only **active** batches that have already
  been received and expire today or later. A batch expiring today
  is still sellable today; tomorrow it is expired and can never be
  sold.
- Sales allocate **FEFO** - earliest expiry first - so short-dated
  stock moves before it becomes waste.
- Quarantined batches are unsellable until released. Recalled
  batches are unsellable forever. Stock cannot be added to a
  quarantined or recalled batch by adjustment, count, or receipt.
- Adjustments need a reason and can never drive stock below zero.
  Every stock change writes a movement record.

## 6. Customers

The demo has customers 1-3, so this adds customer 4:

```bash
pharmacydesk customer add --full-name "Jamie Example" --email jamie@example.com --phone "+1-555-0111" --allergies "Penicillin"
pharmacydesk customer list
```

Record allergies carefully: if the allergy text contains a product
name or manufacturer as a whole word, any sale of that product to
this customer is blocked. Matching ignores case, accents, and
zero-width characters, so spelling variants cannot slip past the
guard. Date of birth, when given, must be a real date and not in
the future.

## 7. Prescriptions

Prescription 1 is the demo prescription, so these create
prescriptions 2 and 3. Prescription 2 is for 10 units of product 2
(Amoxicillin) with one refill; prescription 3 is cancelled again
straight away to show that flow:

```bash
pharmacydesk prescription create --customer-id 4 --prescriber "Dr. Example" --issued-date 2020-01-01 --valid-until 2099-12-31 --item 2:10:1
pharmacydesk prescription create --customer-id 4 --prescriber "Dr. Example" --issued-date 2020-01-01 --valid-until 2099-12-31 --item 2:5:0
pharmacydesk prescription list
pharmacydesk prescription show 2
pharmacydesk prescription cancel 3
pharmacydesk prescription expire
```

- `--item PRODUCT_ID:QTY:REFILLS` adds an item with its refill
  count. At least one item is required; a product may appear only
  once per prescription.
- Status flow: `active` -> `partially_dispensed` -> `dispensed`,
  or `expired` / `cancelled`.
- Cancel is allowed only before anything has been dispensed.
- `expire` marks active or partially dispensed prescriptions whose
  validity ended before today (or `--date`) as expired and reports
  how many changed; in this sequence it expires none.
- `refill` works on a fully dispensed prescription while refills
  remain and the refill date is not after `valid_until`: refilled
  items reset to zero dispensed for the new cycle, items without
  refills stay dispensed. Section 8 shows a refill in action.

## 8. Sales and dispensing

Sale 1 is the demo sale. The over-the-counter sale below is sale 2
(2 x 10.00 + 1 x 6.50 = 26.50, no tax at the rate set in section
2). It deliberately uses only non-prescription products: product 9
and product 1. Dispensing prescription 2 in full is sale 3; after
a refill, dispensing it again is sale 4. Sale 5 is created and
voided to show the void flow:

```bash
# Over-the-counter sale (no prescription products)
pharmacydesk sale create --item 9:2 --item 1:1

# Dispensing against prescription 2, then refill and dispense again
pharmacydesk sale create --customer-id 4 --prescription-id 2 --item 2:10
pharmacydesk prescription refill 2
pharmacydesk sale create --customer-id 4 --prescription-id 2 --item 2:10

pharmacydesk sale create --item 1:1
pharmacydesk sale list
pharmacydesk sale show 3
pharmacydesk sale void 5 --reason "Customer returned the items"
```

Sale rules:

- Duplicate product lines merge into one.
- Prescription-required and controlled items need a prescription
  that belongs to the customer, is active or partially dispensed,
  is valid on the sale date, contains the product, and has enough
  quantity remaining. Controlled items always require a customer.
  Every product named on the prescription is limited by its
  remaining quantity, including non-prescription items.
- The allergy guard blocks conflicting products for the customer.
- Stock is deducted FEFO across batches already received by the
  sale date; if sellable stock is insufficient, the whole sale is
  rejected and nothing changes.
- Tax is added on taxable items at the configured rate.
- A payment can be recorded with the sale, up to the sale total.
- Sale and payment dates must be within one day in the future and
  366 days in the past.

**Voiding** a sale never deletes it. Stock returns only to batches
still active and unexpired; otherwise the quantity is written off
with a reason. Prescription quantities are restored only when the
sale belongs to the current refill cycle: voiding a sale from
before a refill never creates extra quantity in the new cycle.
Payments stay recorded, so the balance of a voided sale shows the
refund you owe (the negative of payments received).

## 9. Payments and arrears

Sale 2 totals 26.50 and is unpaid. A first payment of 10.00
(payment 2; payment 1 is the demo payment) is voided, then the full
amount is recorded as payment 3:

```bash
pharmacydesk payment add --sale-id 2 --amount 10.00 --method card --reference "AUTH-1234"
pharmacydesk payment void 2
pharmacydesk payment add --sale-id 2 --amount 26.50 --method card --reference "AUTH-1235"
pharmacydesk report arrears
```

Methods: `cash`, `card`, `transfer`, `insurance`, `other`.
Payments apply to completed sales only and can never exceed the
sale total in aggregate. Voiding a payment reverses it without
deleting history. The arrears report lists completed sales with a
balance due, the customer, amounts, and age in days; after this
section, sales 3 and 4 are the ones in arrears.

## 10. Purchase orders

Purchase order 1 is the demo order. This creates order 2, orders
it, and receives the product 9 line in full (the order stays
partially received because the product 1 line is still open), then
creates and cancels order 3:

```bash
pharmacydesk po create --supplier-id 3 --item 9:100:4.00 --item 1:50:3.00
pharmacydesk po list
pharmacydesk po show 2
pharmacydesk po order 2
pharmacydesk po receive --po-id 2 --product-id 9 --quantity 100 --lot LOT-2001 --expiry-date 2099-09-30
pharmacydesk po create --supplier-id 3 --item 9:10:4.00
pharmacydesk po cancel 3
```

`--item PRODUCT_ID:QTY:COST` sets quantity and unit cost. Status
flow: `draft` -> `ordered` -> `partially_received` -> `received`,
or `cancelled` (only before anything is received). Receiving
creates or merges the batch with the order's supplier and unit
cost, and cannot exceed the remaining ordered quantity.

## 11. Recalls

Batch 10 is the demo thermometer batch. Recalling it creates
recall 1; closing the recall keeps the batch recalled:

```bash
pharmacydesk recall create --batch-id 10 --reason "Manufacturer recall notice"
pharmacydesk recall list
pharmacydesk recall close 1
```

Recalling captures the affected on-hand quantity and makes the
batch permanently unsellable. A batch can have only one open
recall. Closing a recall records the closure; the batch never
returns to active stock.

## 12. Stock counts

Batch 11 held 98 units after section 5 and sold 2 in section 8,
so the count expects 96. Recording 97 found one extra unit;
completing the count applies that +1 variance:

```bash
pharmacydesk count start
pharmacydesk count record --count-id 1 --batch-id 11 --counted-quantity 97
pharmacydesk count complete 1
pharmacydesk count show 1
```

Starting a count snapshots expected quantities for every batch on
hand or active. Only one draft count may exist at a time. While a
draft count is open, batches in the count cannot be sold, received
into, adjusted, or returned to by a void - complete the count
first, so the snapshot stays reconcilable. Record what you
physically counted; unrecorded batches count as expected.
Completing applies counted quantities and records a movement for
every non-zero variance. Extra stock cannot be counted into a
quarantined or recalled batch.

## 13. Reports

The wide date ranges cover the demo data and everything created
above, whenever you run the sequence:

```bash
pharmacydesk report low-stock
pharmacydesk report expiry
pharmacydesk report sales --from-date 2000-01-01 --to-date 2099-12-31
pharmacydesk report arrears
pharmacydesk report prescriptions
pharmacydesk report suppliers
pharmacydesk report movements --from-date 2000-01-01 --to-date 2099-12-31
```

- **low-stock** - products at or below reorder point, with a
  suggested order quantity.
- **expiry** - expired and expiring batches with quantity and
  value.
- **sales** - completed sales totals, payments collected, revenue
  by category, and top products for the range.
- **arrears** - unpaid balances with age.
- **prescriptions** - counts by status, expiring within 30 days,
  refillable prescriptions.
- **suppliers** - purchase orders, ordered value, received units.
- **movements** - stock movement totals by type for the range.

All report money values are integer cents under `_cents` field
names.

## 14. CSV export and import

Export refuses to overwrite an existing file unless you pass
`--force`, and it never overwrites the database file. Importing
the exported products back into the same database would clash with
the existing SKUs, so the import below loads them into a fresh
database file:

```bash
pharmacydesk export products --out products.csv
pharmacydesk export sales
pharmacydesk --db import-demo.db init
pharmacydesk --db import-demo.db import products products.csv
```

Tables: `settings`, `suppliers`, `products`, `batches`,
`customers`, `prescriptions`, `prescription_items`, `sales`,
`sale_items`, `payments`, `purchase_orders`, `po_items`,
`stock_movements`, `recalls`, `stock_counts`, `count_items`.

Export protects spreadsheets from formula injection, including
cells with leading spaces or a byte-order mark before a formula
trigger and the `|` trigger. Import is all-or-nothing: the header
must match the table, types, enums, dates, and references are
validated, duplicate unique keys are rejected, and row errors are
listed together. Import enforces the same consistency rules as
the application: category-derived safety flags, batch on-hand not
above quantity received, payments not above the sale total, one
row per product per prescription, and an imported open recall
marks its batch recalled. Importing sales records history only -
it does not deduct stock. Limits: 100,000 rows, 10 MB; oversized
files are rejected before they are read.

## 15. Web interface

This section is a standalone fragment, not part of the sequence
above, because the server runs until you stop it with Ctrl+C:

```bash
pharmacydesk --db pharmacydesk.db serve --host 127.0.0.1 --port 8771
```

Open <http://127.0.0.1:8771/>. Pages: dashboard, products,
batches, prescriptions, sales, and reports. Forms let you add a
product, receive a batch, add a customer, create a single-item
sale, add a payment, and quarantine a batch.

For access beyond this computer, set a token of at least 16
characters first (`PHARMACYDESK_TOKEN`) and open the site once with
`?token=...`; the server sets a hardened cookie (12-hour Max-Age)
and redirects to the same page with the token removed from the
URL. The server refuses a non-localhost bind without a token, or
with a token shorter than 16 characters. See
[SECURITY.md](SECURITY.md).

## 16. Backups

Your entire pharmacy is one SQLite file. Copy it (while the app is
closed, or copy the `-wal` file with it) to back up, and keep
copies off-site. Restoring is copying the file back.

## 17. Troubleshooting

- **`Error: ... insufficient ... stock`** - sellable stock excludes
  expired, quarantined, recalled, and not-yet-received batches;
  check `batch list` and `report expiry`.
- **`Error: ... draft stock count ...`** - a stock count is open
  and the batch is part of it. Complete the count, then retry the
  sale, receipt, adjustment, or void.
- **`Error: ... must not be more than one day in the future`** -
  sale, refill, and payment dates are bounded relative to today;
  check the date you typed.
- **Prescription errors** - confirm the prescription belongs to
  the customer, is still valid, contains the product, and has
  quantity remaining (`prescription show`). Remember that the
  `prescription` and `controlled` categories always require a
  prescription, whatever flags were passed when the product was
  created.
- **Allergy block** - the customer's allergy text matched the
  product name or manufacturer. Verify with the pharmacist before
  proceeding; do not work around the guard by editing records
  casually.
- **Export refused** - the output file already exists (pass
  `--force` to overwrite it) or you pointed `--out` at the
  database file, which is never overwritten.
- **Demo refused** - demo data loads only into an empty database;
  use a fresh `--db` file to explore.
