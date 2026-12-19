# ProfitDesk - Build Report

## What was built

ProfitDesk v1.0.0: an online-store profit calculator for Israeli
small businesses. Python 3.11+ standard library only, fully local,
no network calls, no personal data. Hebrew RTL web UI, English CLI
and documentation. Original code and copy throughout.

Features: products with VAT-inclusive sale price, product/shipping/
packaging costs, payment fee percent, returns percent, ad cost per
sale and monthly units; authorized dealer (osek murshe, 18% VAT
extracted, input VAT assumed reclaimable) vs exempt dealer (osek
patur); platform monthly fee spread over orders; per product net
profit per order, margin percent, maximum ad spend before losing
money, minimum and actual ROAS; traffic light (green >= 20% margin,
yellow >= 5%, red below); what-if editing in CLI and web preview;
dashboard/report sorted by profitability; fictional demo seed; CSV
export/import backup including settings; SQLite persistence with
Decimal-as-TEXT storage.

## Files and size

- Source tree: 28 files (see list below).
- Application code: 2,183 lines in `src/profitdesk/` (9 modules).
- Tests: 1,140 lines in `tests/` (4 suites).
- Documentation: README plus 7 documents in `docs/` (English only).
- Packaging: `pyproject.toml`, `Dockerfile`, `Makefile`,
  `.gitignore`, `.github/workflows/ci.yml`, `examples/demo-data.json`.
- Upload bundle: `software-upload/profitdesk/` (runtime files,
  `launcher.py`, `install.bat`, `run.bat`, `build-exe.bat`, English
  README) and `software-upload/profitdesk.zip`.

Source files: `.github/workflows/ci.yml`, `.gitignore`, `Dockerfile`,
`Makefile`, `README.md`, `docs/ARCHITECTURE.md`, `docs/MEETING.md`,
`docs/PRD.md`, `docs/REPORT.md`, `docs/SECURITY.md`, `docs/SPEC.md`,
`docs/USER_GUIDE.md`, `examples/demo-data.json`, `pyproject.toml`,
`src/profitdesk/__init__.py`, `src/profitdesk/__main__.py`,
`src/profitdesk/cli.py`, `src/profitdesk/domain.py`,
`src/profitdesk/errors.py`, `src/profitdesk/io_csv.py`,
`src/profitdesk/reports.py`, `src/profitdesk/services.py`,
`src/profitdesk/store.py`, `src/profitdesk/web.py`,
`tests/test_cli_csv.py`, `tests/test_domain.py`,
`tests/test_store_services.py`, `tests/test_web.py`.

## Tests and verification

- 158 unit/integration tests, all passing:
  `PYTHONPATH=src:tests python3 -m unittest discover -s tests`
  (Ran 158 tests, OK).
- Coverage areas: hand-verified money math for both VAT modes,
  payment fee, platform spread, returns model, break-even at exactly
  the maximum ad spend, ROAS (including none cases), traffic-light
  boundaries, agorot rounding and breakdown additivity, validation
  (floats/NaN/bad SKU/percents), SQLite store CRUD/persistence/
  atomic import, dashboard sorting/totals, seed-demo clobber guard,
  what-if non-mutation, CLI end-to-end, CSV round-trip including
  settings, BOM, quoted names and atomic failure, and web auth over
  real loopback HTTP (login, Bearer, CSRF, Host allowlist, cookie
  flags, security headers, XSS escaping, Hebrew RTL pages, preview
  non-mutation, settings switch, CSV download, logout).
- Smoke-tested the packaged copy: `launcher.py` init, seed-demo,
  dashboard, CSV export/import round-trip, and the web server
  (login page HTTP 200 with `dir="rtl"`, Bearer dashboard contains
  the demo catalogue).
- Demo dashboard sanity: 4 fictional products, projected monthly
  profit 4,525.35 ILS on 22,672.85 ILS projected revenue under the
  demo settings (authorized dealer, 118 ILS platform fee over 100
  orders).
- Zip integrity checked with `ZipFile.testzip()` (no bad entries).

## Known limitations

- Planning estimate, not tax advice. Authorized-dealer mode assumes
  input VAT on costs is reclaimable; costs with no VAT charged
  should be entered as their VAT-inclusive equivalent.
- Returns use an expected-value model (unit resellable, fulfilment
  and acquisition sunk).
- Single operator, local only; expose beyond loopback only behind a
  TLS reverse proxy (see SECURITY.md).

## Suggested listing

Price: $29. Copy: "ProfitDesk shows Israeli online sellers the real
profit on every product - after VAT (osek murshe or osek patur),
shipping, packaging, card fees, platform fees, returns and ads - in
a Hebrew right-to-left interface that runs fully offline. See your
maximum ad spend per sale and minimum ROAS, rank products by
traffic-light margin, and test price changes with what-if editing
before you commit. One local app, exact agora-level math, CSV
backup, no subscription and no data leaving your computer."
