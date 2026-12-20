# LaundryDesk Pro

Local-first management software for laundry and dry-cleaning shops.
One JSON file, no subscription, no cloud account, no network: your
customers, garments, machines and money stay on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN Software
Labs. Proprietary single-business license (see `LICENSE`).

## Quick start

Windows: run `install.bat` once, then `run.bat` — the dashboard
opens in your browser at `http://127.0.0.1:8769/`. To load the demo
shop first:

```
run.bat demo
run.bat report summary
```

Any platform, from a terminal:

```
python3 launcher.py --db shop.json demo
python3 launcher.py --db shop.json serve --open
python3 launcher.py --db shop.json order-list --overdue
```

The database defaults to `laundrydesk.json` in the current folder
(override with `--db` or the `LAUNDRYDESK_DB` environment variable).
Every mutation is written atomically (temp file + fsync + rename),
so a crash mid-write can never corrupt the shop file. A corrupt or
empty database file is refused with a clear error instead of being
silently replaced.

## Features

- **Customers** — contact details (phone or email required, both
  unique among active customers), delivery address and zone, starch
  level (none/light/medium/heavy), fragrance preference
  (scented/unscented/hypoallergenic), allergy notes, free-text
  preferences, a credit limit with an on-account balance that can
  never exceed it, and a loyalty-points balance with a full ledger.
- **Garment intake & tagging** — every garment line gets a tag code
  (auto `LD-000001…` or your own barcode). Tags are unique forever,
  even after disposal. Each line records garment type, service,
  quantity, weight, colour group, fabric, colour, care
  instructions, existing damage/stain notes. Delicate items (silk,
  cashmere, leather, suede, leather-special care, or flagged
  manually) cannot be taken in without the customer's recorded
  acknowledgment.
- **Order pipeline** — a guarded state machine with no skipped
  stages: `intake → sorting → cleaning → pressing → quality-check →
  ready → picked-up / delivered`. Cancellation is only possible
  before cleaning starts. Quality check is recorded explicitly:
  pass moves the order to ready; fail sends it back to cleaning as a
  **free rewash** (counters incremented, price unchanged). Promised
  ready times default from rush level and price-list turnaround;
  overdue orders are flagged in lists, reports and the dashboard.
- **Pickup & delivery** — nothing leaves before the order is ready.
  Partial pickup by garment line is supported; the order completes
  when the last garment is out. An unpaid balance blocks handover
  unless it is explicitly put on the customer's account within their
  credit limit. Loyalty points are earned once, at completion.
- **Pricing** — a price list by service (wash & fold, wash,
  dry-clean, pressing, alterations, leather/special, shoe care,
  household) and garment type, exact-garment prices beating generic
  ones. Wash & fold is priced **per kilogram with a minimum charge**
  (weight in integer grams, rounded up to the cent). Rush surcharges:
  express +50%, same-day +100%. Discounts in cents and/or basis
  points; an over-large discount is rejected, not capped. Delivery fee with a
  free-delivery threshold. Prices are snapshotted onto the order at
  intake, so later price changes never rewrite open tickets.
- **Prepaid credit packs** — sell a pack (pay 90, spend 100 of
  cleaning), apply credit to orders with an **exactly-once ledger**:
  replaying an apply with the same idempotency key returns the
  original entry without debiting again. Expiry dates, exhausted
  status, pro-rata refund of unused credit on cancellation.
- **Loyalty** — points earned per whole currency unit of completed
  orders, redeemable against balances (never more than the balance
  due or the points held), manual adjustments with a floor of zero.
- **Machines & loads** — washers, dryers, dry-clean machines and
  presses with kilogram capacity, maintenance intervals and
  out-of-service state. A machine that is out of service or
  **maintenance-overdue cannot run loads**. Load creation enforces
  capacity, service/machine compatibility (dry-clean garments never
  go in a washer; alterations/leather are bench work), one live load
  per garment, and **colour/fabric separation rules** (whites never
  with darks/colours, delicate fabrics alone, mixed bags stay
  separate). `load-plan` suggests separation-safe batches that fit a
  machine. Completing a load records cycles and total kilograms.
- **Chemical & supply inventory** — detergent, solvent, chemicals,
  packaging, hangers with units, reorder points and a logged
  receive/consume history. Stock can never go negative; low-stock
  is flagged in reports and the dashboard.
- **Staff & payroll** — roles (counter, washer, presser, driver,
  manager, alterations), hourly rate, ironing **piece rate**, and
  commission on money collected net of refunds. Shifts cannot overlap or exceed
  24 hours. Piece work is paid **once per garment per work kind** —
  double-logging is rejected. Payroll combines hourly + piece +
  commission over any date window.
- **Damage & loss claims** — claims against an order or a single
  garment, with a **liability cap** (default 10× the cleaning
  charge, configurable). Workflow: open → investigating →
  approved/rejected → paid; approval can exceed neither the cap nor
  the amount claimed, and the cap is aggregate per order/garment, so
  splitting a loss into several claims cannot multiply it; partial
  payments are capped at the approved compensation and recorded as
  payouts for end-of-day reconciliation.
- **Delivery & pickup routes** — scheduled stops with address, zone
  and fee (free over the threshold; never double-charged when the
  order already carries a delivery fee). The fee is charged to the
  order balance when the stop is scheduled and removed again if the
  stop is cancelled. Completing a delivery
  hands over a ready order through the same balance rules. Routes
  group same-day, same-zone stops under one driver with a maximum
  stop count.
- **Unclaimed items** — ready orders past the free-storage window
  (default 7 days) accrue a per-day storage fee; accrual is
  idempotent and never decreases. Warnings are recorded, and
  **disposal requires both** the policy period (default 90 days)
  and the minimum number of warnings (default 2).
- **Money** — payments (cash/card/bank/on-account), deposits,
  refunds capped at net money actually collected, account
  settlements, **sequential VAT invoices** (`INV-0001…`, numbers
  never reused, VAT-inclusive prices split net/VAT, one open invoice
  per order — an open invoice tracks later storage/delivery charges,
  and charges arising after an invoice was paid get a supplementary
  invoice; paying an invoice records the outstanding payment, never
  more than the invoice total),
  customer statements and **end-of-day reconciliation** by method
  and kind with expected cash.
- **Reports** — dashboard summary, revenue by service and by day,
  turnaround times with on-time rate, overdue orders, unclaimed
  items, machine utilization (cycles, fill rate, blocked machines),
  top customers, claims summary, low stock, staff productivity,
  delivery routes by zone. Rates are `null`, never a fake zero, when
  there is no denominator.
- **Import / export / backup** — CSV import/export for customers,
  price list and orders (one row per garment line on export; simple
  one-garment intake sheets on import). Imports report physical
  line numbers, tolerate Excel's UTF-8 BOM, reject duplicate
  headers and extra values, can skip duplicates, and exports
  neutralise spreadsheet formula injection. **JSON backup/restore
  validates the whole payload semantically** — structure, settings,
  enums, money ranges, references, tag/invoice/ticket uniqueness,
  package/claim/customer invariants and order-total consistency —
  before an atomic replace. Restoring an empty backup over live
  data requires `--yes`.

All money is exact integer cents — never floats. Weights are integer
grams, percentages basis points.

## Safety rules (enforced in code, covered by tests)

1. No pipeline stage can be skipped or reversed; the only backward
   edge is the QC-fail rewash loop, taken through `record_qc`.
2. Tag codes are unique across all garments ever issued.
3. No pickup/delivery before ready; partial pickup accounts for
   every garment; unpaid balances block handover unless put on
   account within the credit limit.
4. Payments, package credit and loyalty redemption never exceed
   the balance due; refunds never exceed net money collected;
   account balances never exceed credit limits; balances never go
   negative.
5. Package credit is exactly-once per idempotency key; loyalty is
   earned once per order; piece work is paid once per garment/kind.
6. Machine capacity is never exceeded; maintenance-overdue or
   out-of-service machines cannot run; separation rules hold.
7. Claim compensation never exceeds the liability cap (in
   aggregate per order/garment) or the amount claimed.
8. Storage fees are recomputed from the ready date — re-running
   accrual never double-charges; disposal needs period + warnings.
9. Invoice numbers are sequential and never reused; a paid invoice
   cannot reopen or be voided.
10. A corrupt database or invalid backup never destroys live data:
    writes are atomic and restores are validated before replacing.

## CLI reference

`laundrydesk --db FILE <command>` — money arguments are decimal
amounts like `12.50`; output is JSON. 91 commands:

- **Shop**: `demo`, `serve`, `settings`, `settings-set KEY VALUE`
- **Customers**: `customer-add`, `customer-list`, `customer-show`,
  `customer-update`, `customer-deactivate`, `customer-statement`,
  `loyalty-adjust`
- **Price list**: `price-add`, `price-list`, `price-update`
- **Orders**: `order-create` (single line via flags or `--garments`
  JSON list), `order-list`, `order-show`, `order-advance`,
  `order-cancel`, `order-qc`, `order-pickup`, `order-deliver`,
  `tag-lookup`, `garment-list`, `garment-lost`, `garment-damaged`,
  `unclaimed`, `storage-accrue`, `unclaimed-warn`,
  `unclaimed-dispose`
- **Machines & loads**: `machine-add`, `machine-list`,
  `machine-update`, `machine-maintenance`,
  `machine-out-of-service`, `load-create`, `load-plan`,
  `load-list`, `load-start`, `load-complete`, `load-cancel`
- **Inventory**: `inventory-add`, `inventory-list`,
  `inventory-adjust`, `inventory-update`
- **Staff**: `staff-add`, `staff-list`, `staff-update`, `shift-add`,
  `shift-list`, `piece-work-add`, `payroll`
- **Money**: `payment-add`, `payment-list`, `refund-add`,
  `refund-list`, `package-sell`, `package-list`, `package-apply`,
  `package-cancel`, `package-expire`, `loyalty-redeem`,
  `invoice-create`, `invoice-list`, `invoice-show`, `invoice-pay`,
  `invoice-void`
- **Claims**: `claim-add`, `claim-list`, `claim-show`,
  `claim-investigate`, `claim-approve`, `claim-reject`, `claim-pay`
- **Deliveries**: `delivery-schedule`, `delivery-list`,
  `delivery-start`, `delivery-complete`, `delivery-fail`,
  `delivery-cancel`, `route-create`, `route-list`
- **Reports**: `report summary|revenue-service|revenue-day|
  turnaround|overdue|unclaimed|machines|top-customers|claims|
  low-stock|end-of-day|productivity|routes`
- **Data**: `export-customers`, `export-prices`, `export-orders`,
  `import-customers`, `import-prices`, `import-orders`, `backup`,
  `restore`

Run `laundrydesk <command> --help` for flags.

### Example session

```
laundrydesk demo
laundrydesk customer-add "Maya Chen" --phone 555-0205 --zone north --starch light
laundrydesk order-create 5 --garment-type shirt --service dry-clean --quantity 3
laundrydesk order-advance 5            # intake -> sorting
laundrydesk load-plan 4                # separation-safe batches
laundrydesk order-advance 5            # -> cleaning
laundrydesk order-advance 5            # -> pressing
laundrydesk order-advance 5            # -> quality-check
laundrydesk order-qc 5 pass            # -> ready
laundrydesk payment-add 19.50 --order 5 --method card
laundrydesk order-pickup 5
laundrydesk report end-of-day
```

## Settings

`settings-set KEY VALUE`: `business_name`, `currency` (USD, EUR,
GBP, ILS, AUD, CAD, CHF, JPY, NZD, ZAR, INR, AED; JPY has no minor
unit), `timezone` (IANA name; empty = computer local), `vat_bps`,
`invoice_due_days`, `storage_free_days`,
`storage_fee_cents_per_day`, `disposal_after_days`,
`disposal_min_warnings`, `claim_cap_multiple`,
`delivery_fee_cents`, `delivery_free_threshold_cents`,
`loyalty_points_per_unit`, `loyalty_point_value_cents`,
`max_route_stops`.

## Data model

One JSON document (`schema_version: 1`) with `settings`, `counters`
(id/ticket/tag/invoice sequences) and collections: `customers`,
`price_items`, `orders`, `garments`, `machines`, `loads`,
`inventory`, `stock_moves`, `staff`, `shifts`, `piece_work`,
`packages`, `package_ledger`, `loyalty_ledger`, `payments`,
`refunds`, `payouts` (package refunds and claim
compensation paid out), `invoices`, `claims`, `deliveries`, `routes`,
`qc_records`, `warnings`. Order totals are stored as
`subtotal + rush surcharge − discount + delivery fee`, with storage
fees, package credit and loyalty redemption tracked separately so
the balance due is always derivable. Timestamps are timezone-aware
ISO 8601 in UTC; naive input is read as shop-local wall time.

## Dashboard

`serve` starts a read-only dashboard on `127.0.0.1:8769`
(`/`, `/orders`, `/customers`, `/machines`, `/reports`, `/health`).
Only loopback binds are accepted (`--host 0.0.0.0` is refused);
non-local `Host` headers are rejected; all text is HTML-escaped;
mutations happen through the CLI only. The dashboard reloads the
database file when the CLI changes it, and concurrent writers are
serialized with a lock file so updates are never silently lost.

## Development

```
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

342 tests, standard library only (pytest also works if installed).
`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet for that one download; the product
itself runs fully offline from source).
