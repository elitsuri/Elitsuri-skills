# StockDesk Pro — Inventory, Supplier, and Purchase Order Management

A TITAN product for a small/retail business: product and supplier management, stock movements, purchase orders
and goods receipt, low-stock alerts and a reorder plan, inventory valuation, dead stock, CSV import/export,
a Markdown dashboard, and a local web server — everything in Hebrew RTL.

- **Local only:** Python 3.11+ using only the stdlib, SQLite. No external network,
  no message sending, no dependencies to install.
- **Money is always in agorot** as an integer (`cost_agorot`, `price_agorot`): for example
  `500` = 5.00 ₪. Quantities are integers.
- **Demo data is marked with the Hebrew prefix meaning "Demo —"** and is not real data.

## Installation and Quick Start

```bash
cd stockdesk-pro
export PYTHONPATH=src

python3 -m stockdesk --db stockdesk.db init
python3 -m stockdesk --db stockdesk.db seed-demo
python3 -m stockdesk --db stockdesk.db list products --json
python3 -m stockdesk --db stockdesk.db low-stock
python3 -m stockdesk --db stockdesk.db valuation
python3 -m stockdesk --db stockdesk.db dashboard
```

You can also install it as a command (`pip install .`) and then use `stockdesk` instead of
`python3 -m stockdesk`. The global `--db PATH` flag comes before the command; without `--db`,
`stockdesk.db` is created in the current directory (or according to the `STOCKDESK_DB` environment variable).

## A Complete Working Example (New Database)

```bash
export PYTHONPATH=src
DB="python3 -m stockdesk --db shop.db"

$DB init
$DB add-supplier --json '{"name":"Example Supplier","lead_time_days":3}'
$DB add-product --json '{"sku":"PEN-01","name":"Blue Pen","category":"Writing Tools","supplier_id":1,"cost_agorot":120,"price_agorot":290,"reorder_point":50,"reorder_qty":200}'

# Opening stock, a sale, and a count adjustment
$DB move --product 1 --kind purchase --qty 120 --unit-cost-agorot 120
$DB sale --product 1 --qty 5
$DB adjust --product 1 --to 110 --note "Shelf count"
$DB show product 1

# Purchase order: creation -> sending -> partial receipt -> full receipt
$DB create-po --json '{"supplier_id":1,"items":[{"product_id":1,"qty_ordered":200,"unit_cost_agorot":120}],"expected_date":"2026-12-31"}'
$DB send-po 1
$DB receive-po 1 --json '{"1": 80}'
$DB receive-po 1
$DB show po 1
$DB po-doc 1 --out po-1.md

# Reports
$DB low-stock
$DB reorder-plan
$DB valuation
$DB dead-stock --days 90
$DB dashboard --out dashboard.md
```

## CSV Import and Export

```bash
$DB export products --out products.csv
$DB export suppliers --out suppliers.csv
$DB export movements --out movements.csv
$DB import suppliers suppliers.csv
$DB import products products.csv
```

Import is an upsert (products by `sku`, suppliers by `name`); an erroneous row is reported
in `errors` and does not crash the rest of the import. The file headers are in English, for example:
`sku,name,category,supplier_name,cost_agorot,price_agorot,reorder_point,reorder_qty,active,on_hand`
(the `on_hand` column is for export only and is ignored on import).

## Local Web Server

```bash
$DB serve --host 127.0.0.1 --port 8000
# Open in the browser: http://127.0.0.1:8000
```

The default is to listen on `127.0.0.1` only. Exposing it to the network (`--host 0.0.0.0`)
requires a token; otherwise, the server refuses to start:

```bash
STOCKDESK_TOKEN='your-strong-token' STOCKDESK_ALLOWED_HOSTS='<computer-address-or-name>' \
  $DB serve --host 0.0.0.0 --port 8000
# First entry: http://<address>:8000/?token=<the-token>
```

After the first entry, the browser receives a cookie (`HttpOnly; SameSite=Strict`)
and continues with it — the token does not appear in links or forms. The token is read from the
`STOCKDESK_TOKEN` environment variable (not passed in argv). When binding to the network, it is also recommended to set
`STOCKDESK_ALLOWED_HOSTS` (or `--allowed-hosts`) for DNS
rebinding protection; without it, on `0.0.0.0` there is no Host check, and only the token and CSRF
protect it (details in `docs/SECURITY.md`).

## Docker

```bash
docker build -t stockdesk-pro .
docker run --rm -p 8000:8000 \
  -e STOCKDESK_TOKEN='your-strong-token' \
  -v stockdesk-data:/data \
  stockdesk-pro
```

The container runs as a non-root user, the data is stored in `/data`, and the token comes from an environment
variable only — without `STOCKDESK_TOKEN`, the server does not start on `0.0.0.0`.

## CLI Commands

| Command | Description |
|---|---|
| `init` | Create the database and schema (idempotent) |
| `seed-demo` | Demo data, Hebrew-marked (idempotent) |
| `add-supplier --json '{...}'` | Add a supplier |
| `add-product --json '{...}'` | Add a product (prices in agorot) |
| `list suppliers\|products\|pos\|movements [--json]` | Lists |
| `show product\|po ID` | Show a record (including `on_hand` / order items and total) |
| `move --product ID --kind K --qty N` | Stock movement (sign by kind: purchase/return positive, sale/damage negative) |
| `sale --product ID --qty N` | Record a sale |
| `adjust --product ID --to N` | Adjust to the counted quantity |
| `create-po --json '{...}'` | Draft purchase order |
| `send-po ID` / `cancel-po ID` | Send / cancel an order |
| `receive-po ID [--json '{"<product_id>":qty}']` | Receive goods (without JSON = the entire remainder) |
| `low-stock` / `reorder-plan` / `valuation` / `dead-stock [--days N]` | JSON reports |
| `dashboard [--out FILE]` / `po-doc ID [--out FILE]` | Markdown documents in Hebrew |
| `export products\|suppliers\|movements [--out FILE]` | CSV export |
| `import products\|suppliers FILE` | CSV import (upsert) |
| `serve [--host 127.0.0.1] [--port 8000] [--allowed-hosts a,b]` | Local server (token from `STOCKDESK_TOKEN`) |

Data commands print JSON. A domain error (for example, insufficient stock) is printed in Hebrew
to stderr with exit code `1`; invalid JSON — exit code `2`. No traceback.

## Tests and Structure

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
# Or: make test
```

```
src/stockdesk/   errors · domain · store (SQLite) · services · io_csv · reports · cli · web
tests/           unittest tests
docs/            PRD · ARCHITECTURE · SECURITY · USER_GUIDE · MEETING · REPORT · SPEC
examples/        demo-data.json (demo data)
```

Example data: [`examples/demo-data.json`](examples/demo-data.json).
