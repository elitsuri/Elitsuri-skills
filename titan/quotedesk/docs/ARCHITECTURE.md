# QuoteDesk - Architecture

Python 3.11+ standard library only; no third-party packages, no
network calls except the optional local web server the user starts.

```
src/quotedesk/
  domain.py    pure logic: Decimal money/VAT/discount, statuses,
               transitions, reminder/expiry rules, validation
  store.py     SQLite persistence (Decimals stored as TEXT),
               atomic per-year quote numbering
  services.py  business operations shared by CLI and web:
               profile, catalog, quote lifecycle, reminders,
               dashboard/report, fictional demo seed
  render.py    printable Hebrew RTL HTML quote (escaped, logo embed)
  pdf.py       minimal PDF 1.4 writer for the ASCII summary
  io_csv.py    CSV export/import with row-level errors
  cli.py       argparse CLI
  web.py       token-protected local web UI (http.server)
  errors.py    typed user-facing errors
tests/         unittest: domain, store/services, CLI/CSV/render/PDF, web
```

## Data model

SQLite tables: `profile` (single row), `catalog_items`, `quotes`,
`quote_items` (cascade delete), `counters` (per-year sequence).
Money and quantities are stored as TEXT and parsed back to `Decimal`,
so no binary float ever touches a price. Float inputs are rejected
at the domain boundary.

## Key decisions

- Rounding is explicit and documented: line total, discount amount
  and VAT are each quantized to agorot with ROUND_HALF_UP; in
  VAT-included mode VAT = gross - net so the split always sums.
- Catalog data is snapshotted into quote lines.
- The web layer is a thin shell over the same service layer as the
  CLI; both share validation and error types.
- Demo data is fictional and seeding refuses a non-empty database.
