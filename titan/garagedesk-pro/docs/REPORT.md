# GarageDesk Pro - Verification Report

Date: 2026-12-19. Version: 1.0.0. Price: $49 one-time.

## Build team

Real subagent team: Lead (spec, docs, integration, packaging,
release), Builder A (core), Builder B (services), Builder C
(reports/CSV), Builder D (CLI/web), QA, Independent Reviewer,
Fixer. See docs/MEETING.md for the transcript.

## Verification

- Test suite: 417 tests passing
  (`PYTHONPATH=src python3 -m unittest discover -s tests`), covering
  domain/store (90), services (123), reports/CSV (75), CLI/web (64),
  and 65 regression tests for QA/review findings.
- Source: about 7,300 lines of product code, about 5,200 lines of
  tests. Python 3.11+ standard library only; no runtime dependencies.
- End-to-end: fresh database init, fictional demo load, dashboard
  (billed 1486.80, collected 477.90, outstanding 1008.90, overdue
  1 x 531.00), full lifecycle customer -> vehicle -> appointment ->
  work order -> estimate -> approve -> bill -> partial/full payment
  -> deliver -> warranty -> service-due, CSV export/import into a
  fresh database reproducing the dashboard exactly.
- Money hand-check (QA): labor 1.5 h x 199.99 = 299.99, parts
  3 x 33.33 = 99.99, subtotal 399.98, 10% discount 40.00, 18% VAT
  64.80, total 424.78; payments 100.00 + 324.78 settled it exactly.
- Concurrency (reviewer, 8 racers per scenario on a file database):
  appointment slot, part stock, billing, full-balance payment,
  estimate approval, plate, and case-insensitive SKU each resolved
  to exactly one winner with no negative stock or double charge.
- Web: unauthenticated 401, bad Host 403, cookie POST without CSRF
  403, stored script markup escaped, oversized body 413, security
  headers and strict CSP present.
- English-only: zero non-ASCII bytes in the tree. No personal data;
  demo data is fictional.

## Review outcome

QA conditional pass and independent review NO-GO (1 critical,
4 high, 7 medium, plus lows) were all fixed by the Fixer with
regression tests; the lead re-ran the full suite (417/417) and the
demo/dashboard flow after the fixes. Release rule: no push and no
store listing until tests pass and every review finding is fixed
and re-verified.

## Packaging

Windows package `garagedesk-pro.zip` contains install.bat, run.bat,
build-exe.bat (PyInstaller), launcher.py, English README, source,
and examples. No prebuilt EXE is included: the build machine is
Linux without Wine, so build-exe.bat produces
`dist\garagedesk-pro.exe` on any Windows machine with Python 3.11+.
Packaged-copy smoke test result is recorded in the release ledger.
