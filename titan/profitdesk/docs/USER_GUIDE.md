# ProfitDesk - User Guide

The web interface is in Hebrew (right-to-left); this guide is in
English and names the screens by their Hebrew titles in
transliteration where helpful.

## 1. Start and load the demo

```bash
export PYTHONPATH=src
python3 -m profitdesk --db profitdesk.db init
python3 -m profitdesk --db profitdesk.db seed-demo
python3 -m profitdesk --db profitdesk.db dashboard
```

The demo catalogue is fictional. Delete it by importing your own CSV
or starting from a fresh database file.

## 2. Set your business type

```bash
# Authorized dealer (osek murshe) - the default, 18% VAT extracted:
python3 -m profitdesk --db profitdesk.db settings set --business-type authorized
# Exempt dealer (osek patur) - no VAT extraction:
python3 -m profitdesk --db profitdesk.db settings set --business-type exempt
# Platform subscription spread over orders:
python3 -m profitdesk --db profitdesk.db settings set \
  --platform-monthly-fee 118 --platform-monthly-orders 100
```

In the web UI this is the settings screen ("hagdarot esek").

## 3. Add a product

Enter amounts as you pay/charge them, including VAT where charged:

```bash
python3 -m profitdesk --db profitdesk.db add \
  --sku MUG-1 --name "Ceramic mug" --sale-price 59 \
  --product-cost 17.70 --shipping-cost 17.70 --packaging-cost 2.36 \
  --payment-fee-percent 2.5 --returns-percent 5 \
  --ad-cost 8.85 --monthly-units 80
```

You immediately get the breakdown: profit per order, margin,
traffic light, maximum ad spend and minimum ROAS.

## 4. Read the dashboard

`dashboard` (web: "luach bakara") ranks products by margin. Green is
20%+ margin, yellow 5-20%, red under 5%. "Max ad" is the most you
can spend per sale on ads before losing money; "Min ROAS" is the
lowest return on ad spend that still breaks even. If your actual
ROAS is below the minimum, the product loses money at that ad cost.

## 5. What-if before you change a price

```bash
python3 -m profitdesk --db profitdesk.db what-if --sku MUG-1 --sale-price 69
python3 -m profitdesk --db profitdesk.db what-if --sku MUG-1 --ad-cost 12
```

Nothing is saved. In the web UI, open a product's edit screen,
change one number, and press the what-if preview button; press save
only when you like the result.

## 6. Backup and restore

```bash
python3 -m profitdesk --db profitdesk.db export backup.csv
python3 -m profitdesk --db new.db import backup.csv          # replace
python3 -m profitdesk --db profitdesk.db import more.csv --mode append
```

The CSV includes your settings and opens in a spreadsheet.

## 7. Web UI

```bash
export PROFITDESK_TOKEN='a-long-random-token-you-choose'
python3 -m profitdesk --db profitdesk.db serve
```

Open http://127.0.0.1:8000/ and log in with the token. All screens -
dashboard, product form, what-if preview, settings, CSV export -
are in Hebrew, right-to-left.

## Notes

- Authorized-dealer mode assumes input VAT on costs is reclaimable.
  For a cost with no VAT charged, enter its VAT-inclusive equivalent.
- Returns are modelled as expected value: the returned unit can be
  resold, but shipping/packaging/fees/ads on that order are lost.
- This is a planning estimate, not tax advice.
