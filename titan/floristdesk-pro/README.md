# FloristDesk Pro

Local-first management software for a small flower shop / florist,
by TITAN Software Labs. One SQLite file, Python 3.11+ standard
library only, no account, no cloud, no subscription. Your data stays
on your computer.

## What it does

- **Flower inventory** — varieties (name + color), dated batches with
  received date and shelf-life days, **FEFO** (first-expired,
  first-out) consumption, a full audited stock-movement ledger,
  waste/shrinkage recording with reasons and cost, low-stock and
  expiring-soon alerts, suppliers, and purchase orders whose
  receiving creates dated batches (partial receipts supported).
- **Arrangements catalog** — recipes in stems per variety plus
  addons (vase, card, chocolates, balloon, ...), with computed cost,
  margin % and markup % against the net (ex-VAT) price, and a
  "how many can current stock make" availability check. Addons are
  **charged**: an arrangement's effective unit price is its base
  price plus qty × addon price for every configured addon, and
  order/sale/quote lines default to that effective price (an
  explicit `--line ID:QTY:PRICE` overrides the whole unit price,
  addons included).
- **Customers** — retail and corporate accounts, corporate credit
  limits enforced at order confirmation, on unpaid POS sales and at
  invoicing, discounts, payment terms, occasion reminders
  (birthdays/anniversaries with reminder lead time), and **flower
  subscriptions** (weekly / biweekly / monthly) that generate due
  orders idempotently. Monthly subscriptions keep their anchor day
  (Jan 31 → Feb 28 → Mar 31), and one failing subscription is
  reported and skipped without blocking the others. Inactive
  customers/arrangements (see the `*-deactivate` commands) cannot
  take new orders, sales, quotes or subscriptions.
- **Orders** — pickup or delivery with delivery zones (fee +
  minimum order), delivery time slots with capacity (the scheduled
  time must fall inside the slot window), driver assignment with
  capacity checked by actual delivery-window overlap (overlapping
  slots and slot/no-slot mixes count the same; an unslotted delivery
  occupies one hour), florist assignment with
  per-day capacity, recipient + card message, substitution notes,
  and the full lifecycle
  `draft -> confirmed -> in_production -> ready ->
  out_for_delivery -> delivered` (or `picked_up`, or `cancelled`).
  Production consumes recipe stems FEFO and fails atomically if
  stock is short — no half-made orders. Event/wedding orders have a
  **deposit gate** (default 30%) before confirmation, and
  cancellation fees follow hour-based tiers (72h+ free, 48–72h 25%,
  24–48h 50%, under 24h 100%; cancelling a draft is always free).
- **Wedding/event quotes** — line items, guaranteed minimum
  (enforced at conversion), deposit tracking, and one-step
  conversion to an order with deposits carried over. Only sent or
  accepted quotes convert, `valid_until` is enforced, and payments
  on converted/cancelled/expired quotes are refused (refunds of
  money already held still work; pay the converted order instead).
- **Money** — POS-lite sales (consume stock FEFO, or not, for
  pre-made arrangements), invoices (including from an order, with
  the delivery fee as an explicit line; payments already made on
  the order carry over, so a fully paid order invoices as paid and
  nothing is double-counted), payments/refunds with overpayment
  protection (`order-pay`, `quote-pay`, `invoice-pay --kind refund`,
  `sale-pay --kind refund`; voiding a paid invoice or sale requires
  refunding first), arrears with aging buckets covering open
  invoices, unpaid sales and unpaid cancellation fees, and exact
  **18% VAT** in integer cents (see below).
- **Staff** — florists/drivers/managers, shifts with overlap checks
  and labor-cost calculation.
- **Reports** — daily/period sales, waste % of stems received,
  expiry-risk value, delivery load per slot/driver, production
  sheet with aggregate stem needs and shortfalls, top arrangements,
  arrears aging, subscriptions due, staff hours.
- **Data** — CSV import/export for the main entities (atomic;
  import validates enums, ranges, dates and foreign keys, rejects
  rows with extra fields, and export escapes spreadsheet formula
  injection) and a full JSON snapshot backup/restore (atomic,
  foreign-key checked, complete snapshots only — an empty or
  partial snapshot is rejected; a bad snapshot changes nothing).
- **Interfaces** — a complete CLI (`--json` output for scripting)
  and a local web dashboard (127.0.0.1 only, access token, read
  views plus basic forms).

## Money and VAT rules (exact, documented)

- All money is **integer cents** (100 = 1 NIS). No floats, ever.
- Prices you enter are **gross** (VAT included), like a shop tag.
- Gross -> net: `net = round_half_up(gross * 100 / 118)`,
  `vat = gross - net`. Net -> gross:
  `vat = round_half_up(net * 18 / 100)`, `gross = net + vat`.
  Either way `net + vat == gross` always holds.
- Discounts apply per line, rounded half up; delivery fees are
  added after discounts; deposits are a percent of gross, rounded
  half up.

## Flower stock rules

- A batch received on date R with shelf life S days is usable
  through `R + S` **inclusive** and expired the day after.
- Consumption is FEFO among received, unexpired batches;
  future-dated batches are not usable before their received date,
  and expired stems are never consumed by production or sales
  (record them as waste). A low-stock threshold of 0 means "no
  alert configured" and never fires.
- Every stem movement is audited with the running balance.

## Install (Windows)

1. Install Python 3.11 or newer from https://www.python.org/downloads/
   (tick "Add Python to PATH").
2. Unzip FloristDesk Pro anywhere, then double-click **install.bat**.
   It creates a local `.venv` and verifies the app runs. Installation
   is fully offline — the app uses only the Python standard library.
3. Double-click **run.bat** to start the dashboard. It prints a URL
   like `http://127.0.0.1:8771/?token=...` — open it in your browser.
   Keep the console window open while you work; Ctrl+C stops it.

Optional: **build-exe.bat** builds a standalone `floristdesk-pro.exe`
with PyInstaller (that step downloads PyInstaller, so it needs
internet). The product ships as source; no prebuilt EXE is included.

On macOS/Linux: `python3 launcher.py` starts the dashboard, and
`python3 launcher.py --help` lists every command. Or install the
package with `pip install .` and use the `floristdesk` command.

## Quickstart (CLI)

Money below is integer cents: `24900` = 249.00 NIS.

```bash
# Start with fictional demo data in a fresh database:
python3 launcher.py --db demo.db seed-demo
python3 launcher.py --db demo.db dashboard
python3 launcher.py --db demo.db --json arrangement-list

# Or build your own shop from scratch (fresh shop.db; the commands
# below assume the ids a fresh database assigns, in this order):
python3 launcher.py --db shop.db supplier-add "Flower Market" --phone 050-1234567
python3 launcher.py --db shop.db variety-add Rose --color red --stem-cost-cents 350 --shelf-life-days 7 --low-stock-stems 40 --supplier-id 1
python3 launcher.py --db shop.db batch-receive 1 200
python3 launcher.py --db shop.db addon-add "Greeting card" --kind card --cost-cents 150 --price-cents 900
python3 launcher.py --db shop.db arrangement-add "Classic Rose Bouquet" --price-cents 24900
python3 launcher.py --db shop.db recipe-set 1 1 12
python3 launcher.py --db shop.db arrangement-addon-set 1 1 1
python3 launcher.py --db shop.db arrangement-show 1
python3 launcher.py --db shop.db customer-add "Customer A" --phone 050-7654321
python3 launcher.py --db shop.db zone-add "City center" --fee-cents 3500 --min-order-cents 9900
python3 launcher.py --db shop.db slot-add 2027-01-15 09:00 12:00 --capacity 12
python3 launcher.py --db shop.db order-create 1 --line 1:1 --scheduled-at "2027-01-15 10:00" --fulfillment delivery --delivery-zone-id 1 --delivery-slot-id 1 --recipient-name "Recipient" --recipient-address "1 Main Street" --card-message "Happy birthday!"
python3 launcher.py --db shop.db order-transition 1 confirmed
python3 launcher.py --db shop.db order-transition 1 in_production
python3 launcher.py --db shop.db order-transition 1 ready
python3 launcher.py --db shop.db staff-add "Driver A" --role driver
python3 launcher.py --db shop.db order-assign-driver 1 1
python3 launcher.py --db shop.db order-transition 1 out_for_delivery
python3 launcher.py --db shop.db order-transition 1 delivered
python3 launcher.py --db shop.db order-pay 1 29300
# (24900 bouquet + 900 greeting-card addon + 3500 delivery fee)
python3 launcher.py --db shop.db report sales --since 2027-01-15 --until 2027-01-15
# (report sales defaults to today only; pass --since/--until for
#  any other period, e.g. the 2027 order above)
python3 launcher.py --db shop.db stock-alerts
```

More everyday commands (all support `--json` before the command):

```bash
python3 launcher.py --db shop.db po-create 1 --line 1:200
python3 launcher.py --db shop.db po-receive 1 --receipt 1:120
python3 launcher.py --db shop.db waste-record 1 15 --reason wilted
python3 launcher.py --db shop.db occasion-add 1 --kind birthday --recipient-name Mom --month 3 --day 14
python3 launcher.py --db shop.db occasions --within-days 14
python3 launcher.py --db shop.db subscription-add 1 1 --frequency weekly --fulfillment pickup
python3 launcher.py --db shop.db subscription-generate
python3 launcher.py --db shop.db quote-create 1 --line 1:20 --event-at "2027-06-01 18:00" --title Wedding --guaranteed-minimum-cents 300000
python3 launcher.py --db shop.db quote-transition 1 sent
python3 launcher.py --db shop.db quote-transition 1 accepted
python3 launcher.py --db shop.db quote-pay 1 154800
python3 launcher.py --db shop.db quote-convert 1 --fulfillment pickup
python3 launcher.py --db shop.db sale-create --line 1:1 --payment-cents 25800
python3 launcher.py --db shop.db arrears
python3 launcher.py --db shop.db report waste
python3 launcher.py --db shop.db report expiry-risk --within-days 2
python3 launcher.py --db shop.db report delivery-load
```

Priced lines are `--line arrangement_id:qty[:unit_price_cents
[:discount_percent]]` (repeatable), or `--line-json '{"description":
"Chuppah flowers","qty":1,"unit_price_cents":300000}'` for custom
lines. Run `python3 launcher.py <command> --help` for any command.

## Dashboard

`run.bat` (or `python3 launcher.py serve`) starts the dashboard on
127.0.0.1 with a generated access token printed in the console.
`--host` accepts loopback addresses only (127.0.0.1, ::1,
localhost); anything else is refused.
Pages: dashboard, production sheet, inventory/expiry, arrangements,
orders, deliveries, arrears, subscriptions, occasions, customers —
with basic forms (add customer/variety, record waste, advance an
order). Keep it on localhost: it shows customer data over plain
HTTP. Do not expose it to the internet.

## Data, backup, restore

- Everything lives in one SQLite file (`floristdesk.db` by default,
  or `--db PATH`). Copy that file to back up, or use a snapshot:
- `python3 launcher.py --db shop.db backup --out backup.json`
- `python3 launcher.py --db shop.db restore backup.json`
  (replaces **all** data, atomically; validated before anything is
  written).
- CSV: `export-csv customers --out customers.csv`,
  `import-csv customers customers.csv` (add `--replace` to empty
  the table first). Import parent tables before children
  (suppliers before varieties, customers before orders, ...).
- `examples/demo-data.json` is a restorable demo snapshot. Prefer
  `seed-demo` on a fresh database — it uses dates relative to today.

## Limits and honest notes

- Single shop, single currency (NIS cents), 18% VAT fixed.
- The dashboard is a local tool, not a hosted service; there are no
  user accounts beyond the access token, and no online payments,
  SMS/email sending, or map routing.
- Credit-limit rule: a corporate account with limit 0 is cash-only
  (confirming an unpaid order, leaving a sale unpaid, or invoicing
  on credit is refused until a limit is set or the amount is
  prepaid). Retail customers cannot have a credit limit.
  Outstanding/arrears count every unpaid balance exactly once:
  open invoices, live uninvoiced orders, unpaid sales and unpaid
  cancellation fees.
- Voiding a sale does not restore stems (the flowers left the shop);
  use a batch adjustment if stems physically come back. A paid sale
  or invoice must be refunded before it can be voided.
- Cancellation fees are recorded on the order and appear in
  outstanding/arrears until collected with
  `order-pay <id> <cents> --kind cancellation_fee` (or a deposit is
  refunded with `--kind refund`). Only deposit/regular payments
  count toward an event deposit gate.
- Verify tax figures with your accountant; the software computes
  exactly what is documented above, but it is not tax advice.

## License

Proprietary, single-business use — see `LICENSE`.

## Support

Keep your `backup.json` snapshots somewhere safe. If a command
fails, it prints a plain-language reason and changes nothing —
fix the input and run it again.
