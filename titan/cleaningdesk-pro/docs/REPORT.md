# CleaningDesk Pro - Build and Verification Report

Date: 2026-12-19. Version: 1.0.0. Price: $49 one-time.

## What was built

Local-first management software for small cleaning-services
companies: clients, sites, cleaners, recurring plans with idempotent
job generation, conflict-safe assignment (cleaner/site overlap and
daily minutes cap), per-job checklists, supplies with movement
history, quality inspections, client issues, VAT billing with
payments and arrears aging, site profitability (net of VAT), CSV
export/import with snapshot restore, full CLI (44 subcommands), and
a token-authenticated local web dashboard. Python standard library
only, SQLite, integer cents, English documentation, fictional demo
data.

Size: 5,770 lines of source, 3,834 lines of tests, 28 files.

## Team and process

Real subagent team: Lead (spec/docs/packaging), four builders on
disjoint files against docs/SPEC.md, QA, an independent reviewer,
and a fixer. Meeting transcript: docs/MEETING.md.

## Verification

- Builder test suites: core 74, services 45, reports/CSV 24,
  CLI/web 32 - all passing on delivery (175 total).
- QA: full suite pass, end-to-end CLI with hand-checked VAT and
  profitability, English-only and privacy scans clean, web smoke
  pass. QA blocked release on documented-workflow defects (missing
  CLI snapshot restore, checklist parsing, guide ID consistency,
  VAT-inclusive profitability).
- Independent review: NO-GO with 4 medium and 5 lower findings.
  Concurrency invariants verified under 8-process races; auth, CSRF,
  XSS, SQL injection verified under raw-socket attacks. Findings
  covered import integrity, crash-on-huge-input, non-ASCII
  credential crash, and Store write-lock on open.
- Fix round: all findings fixed, 52 regression tests added.
- Final: 227/227 tests passing, verified by the lead. Packaged-copy
  smoke test passed (demo seed + dashboard from the extracted zip).

## Known limitations

- No prebuilt Windows EXE in the zip (build machine is Linux);
  build-exe.bat produces one on Windows with Python 3.11+.
- Web dashboard is designed for localhost; exposing it requires the
  operator's own authenticated TLS reverse proxy and a long token.
- Charges are internal billing records, not tax invoices.
