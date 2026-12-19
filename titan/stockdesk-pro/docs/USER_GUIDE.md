# StockDesk Pro — User Guide

> Note: the product interface itself is in Hebrew, right-to-left (RTL). This guide is in English.

## Quick start
```bash
python3 -m pip install -e .     # from the project directory
stockdesk init                  # create a database
stockdesk seed-demo             # marked demo data (optional)
stockdesk serve                 # web interface: http://127.0.0.1:8000
```
Without installation: `PYTHONPATH=src python3 -m stockdesk --db stockdesk.db low-stock`
The `--db` flag comes before the command name.

> Every money amount is an integer number of **agorot**: `18000` = 180.00 ₪.

## Day-to-day work
```bash
# Supplier and product
stockdesk add-supplier --json '{"name":"Demo — Supplier A","lead_time_days":5}'
stockdesk add-product  --json '{"sku":"DEMO-001","name":"Demo — Product A","supplier_id":1,"cost_agorot":1200,"price_agorot":2500,"reorder_point":10,"reorder_qty":50}'

# Purchase order: create -> send (manually to the supplier) -> receive
stockdesk create-po --json '{"supplier_id":1,"items":[{"product_id":1,"qty_ordered":50,"unit_cost_agorot":1200}]}'
stockdesk po-doc 1 --out po-1.md     # document for printing/manual sending
stockdesk send-po 1
stockdesk receive-po 1               # full receiving; partial: --json '{"1":20}'

# Sale and count
stockdesk sale   --product 1 --qty 3
stockdesk adjust --product 1 --to 40 --note "shelf count"

# What needs ordering and what the inventory is worth
stockdesk low-stock
stockdesk reorder-plan
stockdesk valuation
stockdesk dead-stock --days 90
stockdesk dashboard --out dashboard.md
```

## CSV
```bash
stockdesk export products --out products.csv
stockdesk import products products.csv   # upsert by SKU, erroneous rows are reported
stockdesk export suppliers --out suppliers.csv
stockdesk import suppliers suppliers.csv
```

## Frequently asked questions
- **Why can't I sell more than there is?** So the inventory does not lie. If the count is
  wrong, fix it with `adjust` (recorded as a count, with a trail).
- **Where is the data?** In the `stockdesk.db` file (or whatever you gave in `--db`).
  Backup = copying the file while the server is off.
- **Can I open it from my phone on the home network?** Yes, but only with a token:
  `stockdesk serve --host 0.0.0.0 --port 8000` will be rejected without a token;
  set `STOCKDESK_TOKEN` (and also `STOCKDESK_ALLOWED_HOSTS` with the computer's
  address) and enter once with `?token=` + the token — after that the browser
  continues with a cookie. Do not expose it to the internet.
- **Does the system send the order to the supplier?** No. It prepares a document; you send it.
