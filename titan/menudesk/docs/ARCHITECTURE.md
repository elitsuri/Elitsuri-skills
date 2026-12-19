# MenuDesk — Architecture

## Overview
A layered, standard-library-only Python package. No network access
except the explicitly started local web server.

```
src/menudesk/
  errors.py    typed exceptions (Validation/NotFound/Conflict/Csv)
  domain.py    Ingredient, Dish, RecipeLine, Decimal costing math
  store.py     SQLite persistence (Decimals as TEXT)
  services.py  demo seed, ingredient price-change impact report
  reports.py   dashboard, menu report, alerts (+ text formatting)
  io_csv.py    CSV export/import (validate-first, upsert by name)
  cli.py       argparse CLI
  web.py       Hebrew RTL web UI (http.server, token auth)
```

## Key design decisions
1. **Cost is computed, never stored.** Dish cost derives from live
   ingredient prices on every read, so a single price edit reprices
   the whole menu with no cache invalidation bugs. This is the core
   product promise, and it falls out of the data model.
2. **Exact money.** All arithmetic is `decimal.Decimal`; floats are
   rejected in `to_decimal`; SQLite stores Decimals as TEXT. Display
   rounding is half-up to 2 places (money) / 1 place (percent).
3. **Ex-VAT canonical price.** Food-cost % is defined against the
   ex-VAT price; incl-VAT is a derived display value (x1.18).
4. **Thin interfaces.** CLI and web both call the same
   store/services/reports layer; neither contains costing logic.
5. **Zero dependencies.** `sqlite3`, `http.server`, `argparse`,
   `csv`, `decimal`, `hmac` — nothing to install, nothing to audit
   beyond CPython.

## Data flow (price change)
`ingredient price` -> services captures affected dishes before the
update -> store updates one row -> dishes are reloaded and recomputed
-> before/after cost and food-cost % are reported, flagging any dish
now over target.

## Testing
`tests/` mirrors the layers: domain math, store/services/reports,
CLI/CSV, and web auth/pages over a real local HTTP server. Run with
`make test` or `python -m unittest discover -s tests`.
