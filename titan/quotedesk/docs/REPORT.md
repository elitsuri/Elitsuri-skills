# QuoteDesk - Build Report

## Delivered

A complete, local, standard-library-only Python product:

- Domain: exact `Decimal` money/VAT (18% default, configurable,
  ex-VAT or VAT-included), percent/fixed discount, fractional
  quantities, status transitions, reminder and expiry rules,
  per-year automatic numbering.
- Storage: SQLite with profile, catalog, quotes, quote items and
  counters; catalog values snapshotted into quote lines.
- Interfaces: full CLI (init, seed-demo, profile, catalog, quote
  create/list/show/status/duplicate/delete/print/pdf,
  due-reminders, dashboard, report, export/import, serve) and a
  token-protected Hebrew RTL web UI (dashboard, quotes, new quote,
  detail + status actions, print view, catalog, reminders, profile).
- Output: printable Hebrew RTL quote clearly labeled as a price
  quote, not a tax invoice; stdlib summary PDF; CSV export/import.
- Fictional demo seed (electrician/renovation/AC/photo/design
  catalog, five quotes across statuses, two reminders due).
- Packaging: pyproject, Dockerfile, Makefile, CI workflow, Windows
  install/run/build-exe batch files and launcher, zip archive.

## Verification

The unittest suite (domain math, numbering, status flow, reminders,
store/services, CLI, CSV, rendering/PDF, web auth and pages) passes
in full; see the test run in the delivery report. The packaged copy
was smoke-tested (init, seed-demo, dashboard, quote print).

## Known limitations

- Summary PDF is ASCII-only; use the HTML print view for the full
  Hebrew document / browser PDF.
- Single operator, local only; no sending, payments or e-signature.
- A quote is not a tax invoice and does not replace accounting.
