# ShoeDesk Pro

Local-first management software for shoe repair / cobbler shops —
including leather-goods repair and key cutting. One SQLite file, no
subscription, no cloud account, no network: your customers, repair
tickets, materials and money stay on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN
Software Labs. Proprietary single-business license (see `LICENSE`).

## Quick start

Windows: run `install.bat` once, then `run.bat` — the dashboard
opens in your browser at `http://127.0.0.1:8773/`. To load the demo
shop first:

```
run.bat demo
run.bat report-summary
```

Any platform, from a terminal:

```
python3 launcher.py --db shop.db demo
python3 launcher.py --db shop.db serve --open
python3 launcher.py --db shop.db job-list --overdue
```

The database defaults to `shoedesk.db` in the current folder
(override with `--db` or the `SHOEDESK_DB` environment variable).
A corrupt, empty or non-ShoeDesk file is refused with a clear error
instead of being silently replaced. Every mutation runs in one
SQLite transaction, so a rejected operation never leaves
half-written records.

## Features

- **Customers** — contact details (phone or email required, both
  unique among active customers, format-insensitive), address,
  source, and a credit limit with an on-account balance that can
  never exceed it. A customer cannot be deactivated while any job
  (including a picked-up or disposed one) still has a balance, or
  while money is owed on account; deactivated customers can be
  reactivated (`customer-update --reactivate`).
- **Repair intake tickets** — every job gets a claim/ticket number
  (`T-000001…`) and every item its own tag (`SD-000001…` or your
  own barcode). Tickets and tags are unique forever, even after
  disposal or a backup restore. Each item records kind
  (pair/single/bag/belt/leather goods/key), shoe type, brand, size,
  colour, material, condition, condition notes, a photo-note field
  (where the intake photo lives) and declared value. Fragile or
  damaged items and delicate materials (suede, nubuck, patent,
  exotic) cannot be taken in without the customer's recorded
  acknowledgment.
- **Service catalog with price codes** — resole, half-sole, heel
  replacement, stitching, zipper, leather patch, stretching,
  cleaning/polish, waterproofing, key cutting, hardware, dyeing,
  orthopedic work and more. Prices are per pair, per single shoe,
  per item or per key, with a turnaround in days; a per-pair price
  can never be charged on a single shoe. Prices are snapshotted
  onto the ticket at intake, so later price changes never rewrite
  open tickets. A coded line always takes the catalog price — it
  cannot be silently repriced inline; one-off work can be priced
  inline only without a code.
- **Guarded pipeline** — `received → assessed → in_progress →
  quality_check → ready → picked_up`, no skipped stages.
  Cancellation is only possible before bench work starts (and only
  after any money held is refunded); materials already consumed
  go back into stock as logged moves. Quality check is explicit:
  pass makes the job ready; fail sends it back for **free rework**
  with a counter. Promised dates default from rush level and
  catalog turnaround, and are locked once the job is ready so
  on-time history cannot be rewritten; overdue jobs are flagged
  everywhere. A job total can never be shrunk (line removal,
  discount, rush change) below money already collected or already
  invoiced — refund or void first.
- **Rush fees and discounts** — express +50%, same-day +100% of the
  service subtotal. Discounts in money and/or basis points; an
  over-large discount is rejected, never silently capped.
- **Deposits and payments** — a configurable deposit percentage is
  due at intake and can be collected in parts, but never
  re-collected once covered. Payments are capped at the balance
  due and support idempotency keys, so a retried click never
  double-charges: a key identifies one exact operation (customer,
  job, kind, tender, staff), reusing it for anything else is an
  error, and a retried deposit collection returns the original
  payment. Refunds return by the route the money arrived: card
  money refunds to card, gift-card money refunds as store credit
  (never onto another customer's card), unsettled on-account
  charges reverse back to the account, and the settled portion of
  an account charge refunds by the settlement tender (cash/card),
  allocated oldest-charge-first. Payments and refunds cannot be
  dated before the job was taken in.
- **Pickup** — nothing leaves before the job is ready. Partial
  pickup by item is supported once the ticket is paid; an unpaid
  balance blocks handover unless it is explicitly put on the
  customer's account within their credit limit. Ready items may
  leave while another item is lost/damaged, but the job does not
  close until each lost/damaged item has a resolved (paid or
  rejected) claim.
- **Materials inventory** — soles, heels, laces, polish, glue,
  leather, zippers, key blanks and retail stock, with units,
  reorder levels, supplier and cost. Every stock change is a logged
  move (receive / consume on a job / adjust / retail sale / return /
  damage / count); stock can never go negative and low stock is
  flagged in reports and on the dashboard.
- **Retail shoe-care sales** — sell polish, laces, protector spray
  and other products from the same inventory, with discounts,
  gift-card tender, and returns that restock (optionally) and
  refund exactly the discounted share actually paid — sequential
  partial returns true up to the exact total paid, with no
  stranded cents. An invoiced sale must have its invoice voided
  before items are returned, then can be re-invoiced at the net
  amount actually charged.
- **Bench assignments and payroll** — assign cobblers to job stages
  (assessment, resole, heel, stitching, finishing, cleaning, key
  cutting, QC), track start/finish minutes, and pay hourly shifts
  (no overlaps, max 24h) plus a piece rate on finished work plus
  commission on money collected net of refunds. Hourly, piece and
  commission rates are all snapshotted (commission on each money
  row), so a raise never rewrites past payroll. Assignments need
  a live pre-ready job, must be started before they can be
  finished, and minutes must match the start/finish times.
  Future-dated shifts do not count in payroll until their date;
  deleted shifts and expenses are soft-deleted, keeping an audit
  row. Foreign-currency collections and piece work are reported
  separately per currency, never mixed into shop-currency totals.
- **Gift cards and store credit** — sell cards (auto `GC-000001…`
  or your own codes), redeem them on jobs and retail sales, refund
  onto them, cancel with payout of the unused balance, expire them
  on schedule (never into the future). Expiry blocks redemption
  but does not strand the money: an expired balance stays in the
  liability report and can still be paid out by cancelling the
  card with a refund. Every movement is in an exactly-once
  ledger; the balance always equals the ledger sum.
- **Damage / loss claims** — claims against a job or a single item
  with a **liability cap** (default 10× the repair charge or the
  declared value, whichever is higher, configurable). Workflow:
  open → investigating → approved/rejected → paid; the cap is
  aggregate per job, so splitting one loss into several claims
  cannot multiply it. Claims cannot be opened on a cancelled job,
  and a claim approved at zero is a terminal resolved outcome, not
  an unpayable open claim. Partial payments are capped at the
  approved amount and recorded as payouts for end-of-day
  reconciliation.
- **Unclaimed items** — ready jobs past the free-storage window
  (default 14 days) accrue a per-day storage fee; accrual is
  idempotent and never decreases or runs into the future. Changing
  the storage fee or free window first assesses everything due
  under the old policy, so a rise (including from a zero fee) or a
  shorter window never charges retroactively for days already
  lived through. Warnings (phone/SMS/email/letter) are recorded,
  and disposal is allowed only from the `unclaimed` stage, after
  the policy period (default 90 days) *and* the minimum recorded
  warnings on distinct days spanning at least a week, with the
  latest at least a week before disposal (counted from when the
  warning was recorded, so backdating cannot fabricate the trail)
  — so the shop can prove it tried.
- **Invoices with VAT** — sequential `INV-000001…` numbers that are
  never reused, not after a void and not after restoring an older
  backup. Prices are VAT-inclusive; the invoice splits net/VAT at
  the configured rate. A job cannot be double-invoiced; charges
  that appear later (storage fees) get a supplementary invoice for
  exactly the difference. Retail invoices are issued at the net
  amount after any returns.
- **Multi-currency money** — every amount is integer minor units
  (cents; whole units for JPY), never floats. Jobs, sales, gift
  cards, claims and expenses carry their own currency; reports
  group by currency and never mix or convert. The shop currency
  itself can only be changed before any money has been recorded,
  so existing balances are never silently redenominated.
- **Reports** — summary, pipeline, overdue/unclaimed, revenue by
  service category and by month, customer balances grouped by
  currency, cash-basis profit, turnaround, on-time rate, staff
  workload, expenses by category, retail summary, low stock, and
  end-of-day expected till totals by payment method.
- **CSV import/export** — customers, service catalog, inventory and
  expenses round-trip as CSV (jobs export too), with spreadsheet
  formula-injection escaping and per-line error reporting.
  Duplicate header columns are rejected; `--skip-duplicates`
  matches customers by email *or* phone and expenses by their full
  row, so re-importing an export does not duplicate records.
  Oversized amounts are clean validation errors, never crashes,
  and error messages never echo huge fields back.
- **Validated backup/restore** — one JSON backup of the whole shop.
  Restore validates structure, types (floats are rejected), enums,
  foreign keys, uniqueness and the money invariants (job totals,
  overpayment and refund-by-route caps, tender/currency/customer
  linkage of payments, refunds and invoices, status-vs-balance
  consistency, claim caps, deposit recomputation, date validity,
  duplicate active contacts, gift-card ledger running balances,
  stock-move running balances, invoice line sums and VAT splits,
  account balances recomputed from charges, settlements and
  refunds) *before* touching the live database. Settings must be
  complete and are normalized (e.g. currency upper-cased) rather
  than restored raw,
  refuses to wipe existing records without explicit confirmation,
  and merges sequence high-water marks plus retired identifiers so
  no ticket, tag, invoice or gift-card number is ever reissued.
- **Local dashboard** — read-only pages for the shop overview,
  jobs, customers, inventory and reports at
  `http://127.0.0.1:8773/`. It binds to localhost only and strictly
  validates the Host header against DNS rebinding on every method
  (including HEAD and OPTIONS); all output is HTML-escaped.
  Mutations only happen through the CLI/service layer.
- **121 CLI commands**, all printing JSON, so the shop is fully
  scriptable. Money arguments are decimal amounts (`80.00`)
  converted to integer cents — never floats.

## A day at the counter

```
run.bat customer-add --name "Emma Wilson" --phone 555-0201
run.bat job-create --customer 1 --service RESOLE-FULL --shoe-type boots --brand Generic --size 39 --color brown
run.bat deposit-collect --job 1 --method card
run.bat assign --job 1 --staff 1 --stage resole
run.bat job-advance 1            # assessed
run.bat job-advance 1            # in_progress
run.bat inventory-consume --job 1 --item 1 --quantity 1
run.bat job-advance 1            # quality_check
run.bat job-qc 1 --result pass   # ready
run.bat payment-add --job 1 --amount 42.50 --method card
run.bat invoice-create --job 1
run.bat job-pickup 1
run.bat report-end-of-day
```

Multi-item tickets and one-off pricing use JSON item specs:

```
run.bat job-create --customer 1 --item "{\"kind\":\"pair\",\"shoe_type\":\"heels\",\"material\":\"suede\",\"condition\":\"fragile\",\"acknowledged\":true,\"lines\":[{\"service_code\":\"HEEL-SINGLE\",\"quantity\":2}]}" --item "{\"kind\":\"key\",\"shoe_type\":\"key\",\"lines\":[{\"service_code\":\"KEY-CUT\",\"quantity\":3}]}"
```

## Settings

`settings` shows them, `settings-set key=value` updates them:
`business_name`, `currency`, `timezone` (IANA name, empty = computer
local), `vat_bps` (1800 = 18%), `invoice_due_days`,
`deposit_percent`, `storage_free_days`,
`storage_fee_cents_per_day`, `disposal_after_days`,
`disposal_min_warnings`, `claim_cap_multiple`,
`gift_card_expiry_days` (0 = never expires).

## Backup advice

Run `backup --out shop-backup.json` regularly and keep a copy
outside the shop PC. The database file itself (`shoedesk.db`, plus
its `-wal`/`-shm` companions while running) can also be copied
while the program is closed.

## Building a standalone EXE (optional)

`build-exe.bat` builds `dist\shoedesk-pro.exe` with PyInstaller
inside a local `.venv` (needs internet once, to download
PyInstaller). ShoeDesk Pro itself ships as source and runs without
any EXE.

## Development

```
PYTHONPATH=src python3 -m unittest discover -s tests
```

395 tests, standard library only. Layout: `src/shoedesk/`
(`domain`, `store`, `services`, `reports`, `io_csv`, `cli`, `web`,
`errors`), `tests/`, `examples/demo-data.json`, `docs/`.
