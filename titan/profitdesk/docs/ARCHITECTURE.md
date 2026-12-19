# ProfitDesk - Architecture

## Overview

A single-process, standard-library-only Python application. The same
domain core drives the CLI and the Hebrew RTL web UI, so a figure can
never differ between interfaces.

```
CLI (cli.py) ----+
                 +--> services.py --> domain.py (pure math)
Web UI (web.py) -+         |               ^
                           v               |
                     store.py (SQLite)  io_csv.py
                     reports.py (text rendering)
```

## Modules

- `domain.py` - Product, Settings, Analysis, `analyze()`, parsing
  and validation. Pure functions, no I/O. All money is `Decimal`;
  components are quantized to agorot before summing.
- `store.py` - SQLite persistence. Decimals are stored as TEXT so no
  binary float ever touches a money value. Thread-safe with a lock;
  bulk import is a single transaction.
- `services.py` - Dashboard assembly (sorting, totals, traffic-light
  counts), what-if preview, fictional demo seed data.
- `io_csv.py` - CSV backup format v1 with a settings metadata line;
  full validation before any write.
- `reports.py` - English plain-text dashboard/report rendering.
- `cli.py` - argparse front end; errors exit 1 with a plain message.
- `web.py` - `http.server` based local UI, Hebrew RTL strings,
  token auth, CSRF, Host allowlist (see SECURITY.md).
- `errors.py` - typed errors (validation, not found, conflict, auth).

## Data model

Two tables: `settings(key, value)` and `products(sku PRIMARY KEY,
name, ...)` with money/percent columns as TEXT and `monthly_units`
as INTEGER. One file, easy to back up by copying or CSV export.

## Design decisions

- Expected-value returns model: revenue and product cost scale by
  `(1 - returns)`, fulfilment and acquisition costs are sunk. This
  is conservative and matches how sellers feel returns.
- Component-level rounding: a printed breakdown always sums exactly
  to the printed profit, which makes the math hand-verifiable.
- What-if is a pure function over an unsaved copy; previewing can
  never mutate the catalogue.
- No JavaScript in the web UI: the preview is a server round-trip,
  so the browser can never show a figure the domain core did not
  compute. CSP therefore allows no scripts at all.

## Testing

`tests/` holds unittest suites for domain math, store/services,
CLI/CSV and the web layer (real HTTP against a loopback server on an
ephemeral port). Run with `make test`.
