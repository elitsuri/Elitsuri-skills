# WatchDesk Pro

Local-first management software for watch and clock repair shops.
One SQLite file, no subscription, no cloud account, no network:
your customers, intake tickets, parts and money stay on your
computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN
Software Labs. Proprietary single-business license (see `LICENSE`).

## Quick start

Windows: run `install.bat` once, then `run.bat` — the dashboard
opens in your browser at `http://127.0.0.1:8774/`. To load the demo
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

The database defaults to `watchdesk.db` in the current folder
(override with `--db` or the `WATCHDESK_DB` environment variable).
A corrupt, empty or non-WatchDesk file is refused with a clear error
instead of being silently replaced. Every mutation runs in one
SQLite transaction, so a rejected operation never leaves
half-written records.

## Features

- **Customers** — contact details (phone or email required, both
  unique among active customers, format-insensitive), address,
  source, and a credit limit with an on-account balance that can
  never exceed it. A customer cannot be deactivated while a job
  still has a balance or money is owed on account; deactivated
  customers can be reactivated (`customer-update --reactivate`).
- **Watch/clock registry** — every piece is registered with kind
  (wristwatch, pocket watch, wall/mantel/grandfather/alarm clock,
  stopwatch), brand, model, caliber/movement, serial number (unique
  when present), case material, strap type, condition, condition
  notes, a photo-note field (where the intake photos live) and
  insurance value, plus its own tag (`WD-000001…` or your own).
  Serials are case-insensitive (`abc-1` is `ABC-1`). While a piece
  is on an active ticket, its owner, serial, insured value and
  condition are frozen, so the claim cap cannot be rewritten
  mid-job.
  Fragile, damaged or water-damaged pieces — and any piece insured
  at or above the high-value threshold — cannot be taken in without
  the customer's recorded acknowledgment — re-checked against
  current settings at every intake, including for pieces registered
  earlier. Full service history is
  one lookup by serial number (`watch-history --serial …`).
- **Intake tickets** — every job gets a claim number
  (`T-000001…`), never reused, even after disposal or restoring an
  older backup. One ticket can hold several pieces, each with its
  own service lines.
- **Service catalog with price codes** — overhaul, battery,
  crystal, crown, strap, bracelet, regulation, water-resistance
  test, dial, hands, case work, movement swap, gasket, polish,
  appraisal. Prices are per watch, per clock, per movement or per
  item, with turnaround and warranty days; a per-clock price can
  never be charged on a wristwatch. Prices are snapshotted onto the
  ticket at intake; a coded line always takes the catalog price —
  one-off work can be priced inline only without a code.
- **Guarded pipeline** — `received → assessed → in_progress →
  quality_check → ready → picked_up`, no skipped stages. Bench work
  requires the customer's recorded **estimate approval**
  (`job-approve-estimate`); changing lines, discount or rush after
  approval resets it, so the customer re-approves the new estimate.
  Cancellation is only possible before bench work starts (and only
  after money held is refunded); consumed parts go back into stock
  as logged moves. QC is explicit and horological: rate
  (seconds/day), amplitude, beat error and water-resistance result
  are recorded; pass makes the job ready, fail sends it back for
  **free rework** with a counter. A job total can never shrink
  below money already collected or invoiced.
- **Rush fees and capped discounts** — express +50%, same-day
  +100% of the service subtotal. Discounts (basis points and/or
  fixed) above the configured cap (default 30% of subtotal + rush)
  are rejected, never silently capped.
- **Deposits and payments** — a configurable deposit percentage is
  due at intake, collectable in parts, never re-collected once
  covered. Payments are capped at the balance due and support
  idempotency keys, so a retried click never double-charges; a
  replayed key with a different amount, customer, method or gift
  card is a conflict, never silently accepted.
  Refunds return by the route the money arrived: card money refunds
  to card, gift-card money refunds as store credit (never onto
  another customer's card), unsettled on-account charges reverse to
  the account, and the settled portion refunds by the settlement
  tender. Payments and refunds cannot predate intake.
- **Pickup** — nothing leaves before the job is ready. Partial
  pickup by item is supported once the ticket is paid; an unpaid
  balance blocks handover unless explicitly put on the customer's
  account within their credit limit. Ready pieces may leave while
  another is lost/damaged, but the job does not close until each
  lost/damaged piece has a resolved (paid, rejected, or
  approved-at-zero) claim.
  A job whose only piece was lost/damaged still closes once its
  claim is resolved, even though there is nothing to hand over.
- **Repair warranty** — each service carries warranty days; the
  job's warranty runs from pickup (`job-warranty`). Inside the
  period, `job-warranty-rework` opens a free rework ticket linked
  to the original job, with the picked-up pieces (never lost,
  damaged or disposed ones) and zero-priced lines. Rework never
  renews the warranty: it ends on the original job's
  `warranty_until`.
- **Parts inventory** — movements, crystals, crowns, straps,
  bracelets, batteries, gaskets, dials, hands, spring bars and
  retail stock, with units, reorder levels, supplier and cost.
  Every stock change is a logged move (receive / consume on a job /
  adjust / retail sale / return / damage / count); stock can never
  go negative and low stock is flagged in reports and on the
  dashboard.
- **Retail sales** — sell straps and accessories from the same
  inventory, with capped discounts, gift-card or on-account tender,
  and returns that restock (optionally) and refund exactly the
  discounted share actually paid — sequential partial returns true
  up to the exact total paid, with no stranded cents, and duplicate
  return lines are aggregated before the quantity check. Returns
  follow the money: the unsettled on-account share returns to the
  account, the settled share refunds by the settlement tender. An
  invoiced
  sale must have its invoice voided before returns, then can be
  re-invoiced at the net amount.
- **Bench assignments and payroll** — assign watchmakers to job
  stages (assessment, disassembly, overhaul, regulation, case
  work, strap fitting, QC), track start/finish minutes, and pay
  hourly shifts (no overlaps, max 24h) plus a piece rate on
  finished work plus commission on cash actually collected, counted
  once (account money at settlement, gift cards at sale), net of
  refund clawbacks attributed to whoever collected the money.
  All rates are snapshotted, so a raise never rewrites past
  payroll. Future-dated shifts do not count until their date;
  deleted shifts and expenses are soft-deleted. Foreign-currency
  work is reported separately per currency.
- **Gift cards and store credit** — sell cards (auto `GC-000001…`
  or your own codes), redeem on jobs and retail, refund onto them,
  cancel with payout of the unused balance, expire on schedule
  (never into the future). An expired balance stays in the
  liability report and can still be paid out by cancelling with a
  refund. Refunds onto a card must match its currency; a refund
  onto an expired card reactivates it with a fresh expiry window
  instead of trapping the value. Every movement is in an
  exactly-once ledger; the balance always equals the ledger sum.
- **Damage / loss claims** — claims against a job or a single
  piece with a **liability cap** (default 10× the repair charge or
  the piece's insurance value, whichever is higher, configurable).
  The cap is aggregate per job, so splitting one loss into several
  claims cannot multiply it. Workflow: open → investigating →
  approved/rejected → paid, with partial payments recorded as
  payouts.
- **Unclaimed items** — ready jobs past the free-storage window
  (default 30 days) accrue a per-day storage fee; accrual is
  idempotent and never decreases or runs into the future. Changing
  the storage policy first assesses everything due under the old
  policy, so a rise never charges retroactively. Warnings are
  recorded, and disposal is allowed only from `unclaimed`, after
  the policy period (default 180 days) *and* the minimum recorded
  warnings on distinct days spanning at least a week, the latest
  at least a week before disposal.
- **Invoices with VAT** — sequential `INV-000001…` numbers never
  reused, not after a void and not after restoring an older
  backup. Prices are VAT-inclusive; the invoice splits net/VAT at
  the configured rate. A job cannot be double-invoiced; later
  charges (storage fees) get a supplementary invoice for exactly
  the difference.
- **Multi-currency money** — integer minor units (cents; whole
  units for JPY), never floats. Jobs, sales, gift cards, claims and
  expenses carry their own currency (from the supported currency
  list); reports group by currency and never mix or convert.
  On-account balances are shop-currency only — account tender in
  another currency is refused rather than mixed into the balance.
  Cash reports count gift-card money once (at sale) and account
  money at settlement. The shop currency can only change before
  any money is recorded.
- **18 reports** — summary, pipeline, overdue/unclaimed, revenue by
  service category and by month, customer balances by currency,
  cash-basis profit, turnaround, on-time rate, staff workload,
  expenses by category, retail summary, low stock, gift-card
  liability, warranties expiring, claims summary, inventory value,
  and end-of-day expected till totals by payment method.
- **CSV import/export** — customers, service catalog, staff,
  watches, inventory and expenses round-trip as CSV (jobs export
  too, including active flags and watch status; Excel UTF-8 BOM
  files import cleanly), with spreadsheet formula-injection
  escaping (including leading-whitespace and `|` leads) and
  per-line error reporting. Duplicate headers are rejected and
  rows with extra fields are reported, never silently trimmed;
  `--skip-duplicates` makes re-importing an export safe.
- **Validated backup/restore** — one JSON backup of the whole shop
  with a SHA-256 checksum. Restore validates structure, types
  (floats rejected), enums, foreign keys, uniqueness and the money
  invariants (job totals, estimate-approval and status
  consistency, overpayment caps, deposit recomputation, discount
  cap, claim caps, gift-card ledger and stock-move running
  balances, invoice line sums and VAT splits, account balances
  recomputed from charges, settlements and refunds, plus linkage
  checks — invoice/claim/refund/payment customer and currency
  against their job or sale, refund tender-route caps,
  invoiced-total caps, boolean/bps/currency ranges, required
  dates and date order, settings/counter uniqueness) *before*
  touching the live database, refuses to wipe existing records
  without explicit confirmation, and merges sequence high-water
  marks plus retired identifiers so no claim, tag, invoice or
  gift-card number is ever reissued.
- **Local dashboard** — read-only pages for the overview, jobs,
  customers, inventory and reports at `http://127.0.0.1:8774/`,
  plus `/api/summary` JSON. It binds to localhost only, validates
  the Host header against DNS rebinding on every method, answers
  GET/HEAD only, and HTML-escapes all output. Mutations happen
  only through the CLI/service layer.
- **131 CLI commands**, all printing JSON. Money arguments are
  decimal amounts (`280.00`) converted to integer cents in the
  shop currency (whole units in a JPY shop), or in the job/claim/
  gift-card currency where the money belongs to one.

## A day at the counter

```
run.bat customer-add --name "Emma Wilson" --phone 555-0201
run.bat job-create --customer 1 --service OVERHAUL-AUTO --brand Generic --caliber NH35 --serial ABC-123 --deposit
run.bat job-advance 1                 # assessed
run.bat job-approve-estimate 1        # customer approved the estimate
run.bat assign --job 1 --staff 1 --stage overhaul
run.bat job-advance 1                 # in_progress (bench)
run.bat inventory-consume --job 1 --item 1 --quantity 1
run.bat job-advance 1                 # quality_check
run.bat job-qc 1 --result pass --rate 3 --amplitude 285 --water-test pass
run.bat payment-add --job 1 --amount 140.00 --method card
run.bat invoice-create --job 1
run.bat job-pickup 1
run.bat report-end-of-day
```

Multi-piece tickets and one-off pricing use JSON item specs:

```
run.bat job-create --customer 1 --item "{\"kind\":\"wristwatch\",\"brand\":\"Generic\",\"caliber\":\"PC21\",\"serial\":\"Q-1\",\"lines\":[{\"service_code\":\"BATTERY\"}]}" --item "{\"kind\":\"mantel_clock\",\"condition\":\"fragile\",\"acknowledged\":true,\"lines\":[{\"service_code\":\"CLOCK-OVERHAUL\"}]}"
```

## Settings

`settings` shows them, `settings-set key=value` updates them:
`business_name`, `currency`, `timezone` (IANA name, empty =
computer local), `vat_bps` (1800 = 18%), `invoice_due_days`,
`deposit_percent`, `max_discount_bps`, `warranty_days`,
`high_value_threshold_cents`, `storage_free_days`,
`storage_fee_cents_per_day`, `disposal_after_days`,
`disposal_min_warnings`, `claim_cap_multiple`,
`gift_card_expiry_days` (0 = never expires).

## Honest limits

- Single shop, single computer: there is no multi-branch sync, no
  cloud backup, and no concurrent multi-user editing beyond the
  local dashboard reading while the CLI writes (SQLite serializes
  writers; keep one operator at a time for money operations).
- The dashboard is read-only by design; intake and money happen in
  the CLI. There is no card-terminal integration — card payments
  are recorded, not processed — and no SMS/email sending; warnings
  and reminders are recorded, you send them with your own tools.
- Photo notes store *where* intake photos live, not the photos
  themselves.
- Warranty, storage-fee, disposal and liability-cap defaults are
  configurable business policies, not legal advice; check your
  local consumer law before disposing of unclaimed property.
- Tax handling is a single VAT rate split on invoices; it is not a
  substitute for your accountant or a certified fiscal register
  where one is required.

## Backup advice

Run `backup --out shop-backup.json` regularly and keep a copy
outside the shop PC. The database file itself (`watchdesk.db`, plus
its `-wal`/`-shm` companions while running) can also be copied
while the program is closed.

## Building a standalone EXE (optional)

`build-exe.bat` builds `dist\watchdesk-pro.exe` with PyInstaller
inside a local `.venv` (needs internet once, to download
PyInstaller). WatchDesk Pro itself ships as source and runs without
any EXE.

## Development

```
PYTHONPATH=src python3 -m unittest discover -s tests
```

403 tests, standard library only. Layout: `src/watchdesk/`
(`domain`, `store`, `services`, `reports`, `io_csv`, `cli`, `web`,
`demo`, `errors`), `tests/`, `examples/demo-data.json`, `docs/`.
