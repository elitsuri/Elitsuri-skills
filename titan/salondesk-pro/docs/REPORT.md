# SalonDesk Pro - Build Report

Date: 2026-12-19. Built by the TITAN team: four builders (core,
reports/CSV, CLI/web, docs/packaging), an independent QA lead, an
independent security/code reviewer, and a fixer. All documentation is
in English; demo data is fictional; no personal data is included.

## Product

Local-first beauty salon and barbershop management: clients, stylists,
services, stations, conflict-safe appointments, prepaid packages,
retail products and stock, charges/payments/arrears with exact
integer-cent VAT math (18% default), waitlist, gift cards, expenses,
stylist commissions, reporting, CSV and snapshot import/export, a full
CLI and a local web dashboard with token authentication and CSRF
protection. Python 3.11+ standard library only; one SQLite file; no
account, subscription, or network required.

## Verification

- Builders: 228 tests passing.
- Independent QA: full CLI end-to-end with hand-checked VAT, package,
  gift-card, commission and revenue arithmetic; web smoke test
  (401/403/200, security headers); documentation commands executed
  verbatim; English-only and privacy checks clean. One blocking defect:
  CSV round-trip failed on empty optional text fields.
- Independent review: NO-GO with verified findings - CSV round-trip,
  voiding a charge leaving a free package/product, import bypassing
  domain invariants, gift-card double-counted revenue, web request
  smuggling, non-ASCII token 500s, whitespace formula injection,
  UTC/local date mismatch, and extreme-input crashes.
- Fixer: all findings fixed with 39 regression tests, including
  charge linkage with void reversal, full import invariant validation,
  a coherent gift-card cash model, POST login with minimum token
  length and lockout, and local-time consistency.
- Final: 267/267 tests passing, verified by the lead, plus a
  packaged-copy smoke test.

## Packaging

`salondesk-pro.zip` contains `install.bat`, `run.bat`, `build-exe.bat`
(PyInstaller; produces `dist\salondesk-pro.exe` on Windows - no
prebuilt EXE is included), `launcher.py`, an English README, source,
and examples. Marketplace price: $49 one-time.
