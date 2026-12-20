# BakeryDesk Pro

Local-first management software for a bakery or pastry shop: ingredient
inventory with audited stock and expiry alerts, recipes with food-cost
and margin, production planning with ingredient reservation and
oven/station capacity checks, finished-goods FEFO stock and waste
tracking, retail and wholesale customers with discount tiers, custom
cake orders with a deposit gate and cancellation fees, daily POS-lite
sales, wholesale invoices, staff shifts, owner reports, and CSV / JSON
snapshot backup.

Everything runs on your own computer. There are no accounts, no cloud,
no subscriptions and no network calls. All data lives in a single
SQLite file you can copy, back up and restore.

**Requirements:** Python 3.11 or newer. Nothing else — the product uses
only the Python standard library.

## Quick start (Windows)

1. Unzip the product folder anywhere.
2. Double-click `install.bat` (creates a local virtual environment and
   verifies the install; works fully offline).
3. Double-click `run.bat` to start the local web dashboard. It prints a
   URL like `http://127.0.0.1:8769/?token=...` — open it in your
   browser. The token keeps other programs on the machine out of your
   data; a session cookie is set after the first visit.
4. To explore with fictional data first, run
   `run.bat --db demo.db demo` and then `run.bat --db demo.db serve`.

`build-exe.bat` optionally builds a single-file `bakerydesk-pro.exe`
with PyInstaller (that step downloads PyInstaller; the product itself
never needs the network).

## Quick start (command line, any OS)

```bash
cd bakerydesk-pro
python3 launcher.py --db bakery.db demo        # fictional demo data
python3 launcher.py --db bakery.db dashboard   # headline numbers
python3 launcher.py --db bakery.db serve       # web dashboard
python3 launcher.py --help                     # all commands
```

Or install as a package: `pip install .` provides the `bakerydesk`
command. `python3 -m bakerydesk` also works from the `src` folder.

## Money, VAT and quantities — the exact rules

- **Money is integer cents** (agorot). No floating point anywhere.
- **Shelf prices are gross** (VAT included), the way a bakery price
  tag reads. Every document (sale, wholesale invoice, cake order)
  splits gross into net + **18% VAT** with integer math, so
  `net + VAT == gross` always holds exactly.
- **Ingredient quantities are integer milli-units** (1000 = 1.0 unit),
  so 0.35 kg of flour per batch is stored as `350` and scaling a
  recipe by batch count is exact.
- **Food cost %** is unit ingredient cost divided by the *net*
  (ex-VAT) sale price — the way bakery food-cost targets are normally
  set. The default target is 30% (`setting target_food_cost_percent`).

## What it does

### Ingredients and stock

- Ingredients with unit (kg, g, l, ml, pcs, pack, box, tray), supplier,
  cost per unit, stock, low-stock threshold and expiry date.
- Every stock change is an **audited movement** (receipt, production,
  adjustment, waste, expiry, return, count) carrying the balance
  after the change. Stock can never go negative.
- **Expiry alerts** in FEFO order (earliest expiry first) with the
  value at risk; finished batches past shelf life can be written off
  as expired waste in one command.
- Changing an ingredient's cost reports every affected product's old
  and new unit cost, food-cost % and the suggested shelf price at your
  target food cost. `reprice --apply` applies those prices.

### Products and recipes

- Products with category, batch yield, allergens, shelf life in hours
  and gross shelf price.
- A bill of materials per batch. Batch cost, unit cost, food-cost %
  and margin are computed exactly from current ingredient costs.

### Production planning

- Production orders with lifecycle `planned → in_production → done`
  (or `cancelled`). Planned quantity = batches × recipe yield.
- Planning **reserves ingredients**: availability is stock minus other
  planned orders, so two bakers cannot plan against the same flour.
  Starting production consumes the scaled recipe; it refuses to
  over-consume even if the order was planned with `--allow-shortage`.
  While orders are planned, the recipe is **locked** (editing it would
  silently change their reservations) and stock adjustments may not
  pull stock below the reserved quantity. Starting production with an
  **expired ingredient** is blocked; `--allow-expired-ingredients`
  overrides explicitly.
- **Station capacity**: each oven/proofer/bench has a capacity in
  units; the peak *instantaneous* planned/in-production quantity may
  never exceed it (sequential bookings do not stack; back-to-back
  windows are fine). Capacity cannot shrink below the booked peak.
- Completing production creates a finished-goods batch that expires
  after the product's shelf life. Produced quantity may differ from
  planned (variance is recorded, not hidden) up to twice the planned
  quantity; beyond that it is rejected as a likely data-entry error.
- **Waste recording** (unsold / expired / damaged / production loss)
  removes finished goods FEFO, values the waste at unit cost, and
  feeds waste-% reporting per production order and per product.
- The **daily production sheet** lists today's orders, ingredient
  requirements vs stock, shifts and cake pickups. The **shopping
  list** aggregates planned requirements minus stock, with estimated
  cost per supplier line.

### Customers, wholesale tiers, cake orders

- Retail and wholesale customers. Wholesale tiers set the discount:
  standard 10%, silver 15%, gold 20%, platinum 25% (an explicit
  discount can override; clearing the tier or switching to retail
  resets the discount it granted). Optional credit limits are
  enforced across open invoices, unpaid sales and confirmed
  cake-order balances (inquiries do not count until confirmed).
- Duplicate phone/email detection (formatting-insensitive for phones).
- **Custom cake orders**: flavor, size, inscription, quantity, extras
  (delivery/decoration), pickup or delivery with address, lifecycle
  `inquiry → confirmed → in_production → ready → delivered`.
- **Deposit gate**: an order can be confirmed only once the deposit
  (default 50% of gross, configurable) is paid.
- **Cancellation fee tiers** by whole days before pickup: 7+ days
  free, 3–6 days 25%, 1–2 days 50%, same day 100%. Money paid above
  the fee becomes a refundable balance.

### Daily sales and wholesale invoices

- **POS-lite sales**: sale lines decrement finished-goods stock FEFO
  (earliest expiry first) and can never sell more than was produced.
  Expired batches are excluded from sales and invoices unless
  `--allow-expired` is passed explicitly; inactive customers and
  products cannot be sold to / sold. Pay in full at the till
  (default) or leave an arrears balance for a named customer. Voiding
  restores the exact batches — after refunds.
- **Wholesale invoices** with issue/due dates, tier discounts, stock
  decrement on issue, partial payments, automatic paid status (a
  zero-gross invoice is born paid), and void-with-restore.
- Payments can never overpay a document and refunds can never exceed
  what was paid. Payment kinds are restricted per document: sales
  and invoices take `payment`/`refund`; cake orders also take
  `deposit`, and `cancellation_fee` only once cancelled.
- **Arrears aging**: every due balance bucketed current / 1–30 /
  31–60 / 61–90 / over 90 days.

### Staff and shifts

- Bakers and other roles with hourly rates; shift assignment with
  overlap protection per person, station tagging and exact labor
  cost. Staff-hours report per period.

### Reports

Dashboard, daily production sheet, shopping list, waste report with
waste %, best sellers, revenue/VAT split (sales + invoices + cake
orders), revenue by month, arrears aging, expiry report, food-cost
report vs target, staff hours, customer statement, upcoming cake
orders.

### Backup, import, export

- `export-snapshot --out backup.json` writes the whole database as
  one JSON file; `import-snapshot` restores it atomically after full
  validation (types, ranges, exact money recomputation, foreign
  keys, capacity/overlap/payment invariants, document totals
  reconciled against lines and allocations, finished goods against
  production, ingredient stock against its movement ledger, and
  cancellation fees recomputed from their timestamps). Dates and
  datetimes are normalized to canonical form on import, so
  non-canonical representations cannot bypass overlap checks. A
  partial or tampered snapshot is rejected and nothing changes.
- `export-csv <table>` / `import-csv <table> <file>` per table, with
  spreadsheet formula-injection protection that round-trips losslessly
  (BOM and semicolon-delimited files are accepted).
- The `demo` command is the canonical way to explore: it seeds a
  fictional bakery with dates relative to today and refuses to run
  unless the database is completely empty.
  `examples/demo-data.json` is a snapshot of that demo for import
  testing; its dates are fixed at generation time, so prefer `demo`
  for a fresh, non-expired dataset.

### Web dashboard

Read-only local dashboard (dashboard, production sheet, products/food
cost, inventory/expiry, cake orders, arrears, staff hours). Binds to
127.0.0.1 by default, always token-protected (tokens are at least 16
characters from a URL/cookie-safe charset; an empty host is rejected
rather than binding all interfaces), all values HTML-escaped, strict
Content-Security-Policy, no external assets. Binding a non-loopback
host warns that plain HTTP is unencrypted — keep it on localhost.

## Command reference (selection)

Money arguments are integer cents, gross. Ingredient quantities are
decimals in the ingredient's unit. Datetimes accept `"YYYY-MM-DD HH:MM"`.

```bash
bakerydesk ingredient-add --name "Bread flour" --unit kg --stock 120 \
    --low-stock 25 --cost-per-unit-cents 450 --supplier "Mill"
bakerydesk stock-receive 1 --qty 50 --expiry-date 2027-03-01
bakerydesk product-add --name "Sourdough loaf" --category bread \
    --yield-qty 10 --shelf-life-hours 48 --sale-price-cents 2400 \
    --allergens gluten
bakerydesk recipe-set --product-id 1 --ingredient-id 1 --qty-per-batch 5
bakerydesk station-add --name "Deck oven" --kind oven --capacity-qty 60
bakerydesk production-plan --product-id 1 --batches 2 \
    --start "2027-01-10 04:00" --end "2027-01-10 06:00" --station-id 1
bakerydesk production-start 1
bakerydesk production-complete 1 --produced-qty 19
bakerydesk production-sheet
bakerydesk shopping-list
bakerydesk customer-add --name "Corner Cafe" --kind wholesale --tier gold
bakerydesk cake-add --customer-id 2 --pickup-at "2027-01-14 10:00" \
    --unit-price-cents 22000 --flavor chocolate --size large \
    --inscription "Happy birthday"
bakerydesk cake-transition 1 confirmed --deposit-cents 11000
bakerydesk sale-add --line 1:3 --line 2:2
bakerydesk invoice-add --customer-id 1 --line 1:20 --due-days 30
bakerydesk invoice-pay 1 --amount-cents 50000
bakerydesk waste-add --product-id 1 --qty 2 --kind unsold
bakerydesk arrears
bakerydesk revenue-report --date-from 2027-01-01 --date-to 2027-01-31
bakerydesk export-snapshot --out backup.json
```

Run `bakerydesk --help` and `bakerydesk <command> --help` for the full
list (60+ commands).

## Python API

```python
from bakerydesk import BakeryService, Store

service = BakeryService(Store("bakery.db"))
flour = service.add_ingredient("Bread flour", stock=120,
                               cost_per_unit_cents=450)
loaf = service.add_product("Sourdough loaf", category="bread",
                           yield_qty=10, sale_price_cents=2400)
service.set_recipe_line(loaf["id"], flour["id"], 5)
print(service.get_product(loaf["id"])["food_cost_percent_x100"])
```

All deliberate errors derive from `BakeryError`
(`ValidationError`, `NotFoundError`, `ConflictError`).

## Concurrency and data safety

Several processes (CLI + dashboard, or two CLI runs) may share one
database file. Every write runs inside `BEGIN IMMEDIATE`, and stock,
capacity and balance checks repeat inside that transaction, so a race
cannot double-spend ingredients, finished goods, oven capacity or
payments. The database uses WAL journaling with a busy timeout, and a
clean shutdown checkpoints the log back into the main file.

## Settings

- `business_name` — shown on the dashboard.
- `default_deposit_percent` — cake-order deposit percent (default 50).
- `target_food_cost_percent` — repricing/food-cost target (default 30).

```bash
bakerydesk setting business_name "My Bakery"
bakerydesk setting target_food_cost_percent 28
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

355 tests cover domain math (VAT, food cost, fees), stock invariants,
production lifecycle and station capacity, deposit gate and
cancellation tiers, FEFO sales/invoices/arrears, reports, CSV and
snapshot round-trips with tamper rejection, the CLI end to end, and
the web dashboard including HTML escaping.

## License

Single-business license — see `LICENSE`. Your data is yours; the
software makes no network calls and collects nothing.
