# MenuDesk — Delivery Report

## What was built
A complete, local, standard-library-only dish-costing product:
ingredients with price per kg/litre/unit and waste %, dishes as
recipes, exact Decimal costing, food-cost % vs a configurable target
(default 30%, per-dish override), recommended prices before and
including 18% VAT, instant repricing of all dishes when one
ingredient price changes (with before/after report), red over-target
flags plus an alerts list, a profitability-sorted menu report, a
dashboard, a fictional demo menu, CSV export/import, and persistent
SQLite storage. Two interfaces: full CLI and a token-protected
Hebrew RTL web UI.

## Verification
- Extensive `unittest` suite (160+ tests) covering waste/VAT/
  recommended-price math, alert thresholds (including exactly-on-
  target), price-change propagation, store integrity, CLI flows,
  CSV round-trip and rejection cases, and web auth/CSRF/Host/XSS.
  All tests pass; see the repository test run.
- Demo smoke test: seed loads 16 ingredients / 8 dishes; the report
  ranks Grilled chicken plate most profitable and flags Classic
  burger (34.9% food cost) over the 30% target.
- Packaged copy smoke-tested from the upload folder/zip.

## Known limitations
- VAT rate fixed at 18% (single-market assumption, documented).
- No sub-recipes, inventory, or supplier ordering (see PRD non-goals).
- Web UI is single-token (one operator), not multi-user accounts.

## Pricing suggestion
Suggested list price: $29 one-time (see listing copy in the delivery
summary). Comparable TITAN desk products sit in the same band.
