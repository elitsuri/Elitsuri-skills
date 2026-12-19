# PharmacyDesk Pro - Build Report

> Build report with verified results from the final test run.

## Product

- **Name:** PharmacyDesk Pro
- **Price:** $49 one-time
- **License:** MIT, TITAN Software Labs
- **Stack:** Python 3.11+, standard library only, SQLite
- **Interfaces:** CLI (`pharmacydesk`) and local web UI (port 8771)

## Scope delivered

- Domain validation and integer-cents money handling (`domain.py`)
- SQLite store with transactions and schema version 2, including the
  additive refill-cycle migration for older databases (`store.py`)
- Business services: suppliers, products, batches, customers,
  prescriptions, FEFO sales/dispensing, payments, purchase orders,
  recalls, stock counts, adjustments, demo seed (`services.py`)
- Reports: dashboard, low stock, expiry, sales, arrears,
  prescriptions, suppliers, movements (`reports.py`)
- CSV export/import for all tables with formula-injection protection
  and atomic validated import (`io_csv.py`)
- Command line interface covering every workflow (`cli.py`)
- Local web interface with token auth, CSRF, and strict headers
  (`web.py`)
- Documentation: README, PRD, architecture, user guide, security,
  meeting transcript, this report; fictional demo data example
- Packaging: `pyproject.toml`, Makefile, Dockerfile, LICENSE,
  `.gitignore`, GitHub Actions CI

## Design decisions (verified against docs/SPEC.md)

- Integer cents for all money; no floats
- FEFO stock allocation; expired/quarantined/recalled never sold
- A batch expiring today is sellable today
- Prescription and allergy guards block with full rollback
- Sales and payments are voided, never deleted
- Local-first security; non-localhost bind requires a token
- $49 pricing; English-only documentation; fictional demo data

## Test results

Full suite: **403 tests, all passing**
(`PYTHONPATH=src python3 -m unittest discover -s tests`), including
36 regression tests in `tests/test_regressions.py` covering the
independent-review fixes: category-derived safety flags, ASCII-only
digits, refill-cycle void protection, operational-date bounds,
draft-count stock freeze, CSV consistency checks, allergy
normalization, money caps, web token hardening, CLI export/import
guards, quarantined-stock guards, formula-injection variants,
strict `created_at`, bidi/C1 text rejection, and cents display.

## Final verification

- [x] Full test suite passes (403 tests)
- [x] User-guide example sequence (sections 1-14) runs end to end
      exactly as written, in order, from an empty folder
- [x] Demo seed loads on an empty database and dashboard renders
- [x] Web UI refuses non-localhost binding without a token or with
      a token shorter than 16 characters
- [ ] Package builds from `pyproject.toml`; console script works
- [ ] Sale package zip contains `install.bat`, `run.bat`,
      `build-exe.bat`, and the English README

## Notes

- PharmacyDesk Pro is an operations tool, not medical advice and not
  a substitute for regulated pharmacy systems where the law requires
  them.
- Known limitation: sale, refill, and payment dates are bounded to
  one day in the future and 366 days in the past, by design.
