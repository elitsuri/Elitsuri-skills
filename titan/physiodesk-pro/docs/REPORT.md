# PhysioDesk Pro - Build Report

Version 1.0.0, built 2026-12-19 by TITAN Software Labs.

## What it is

Local-first management for small physiotherapy and rehabilitation
clinics: patients, therapists with working hours, rooms/equipment,
treatment types, treatment plans with pain (0-10) and range-of-motion
outcome tracking, conflict-safe appointments (therapist + room +
patient), SOAP-lite session notes, home exercise programs with
adherence logging, prepaid session packages, charges/payments/refunds
with exact 18% VAT split in integer agorot, arrears aging, insurer
claims (one per plan), waitlist with automatic offers, recall lists,
and owner reports (revenue, utilization, no-show rate with
denominator, plan completion, pain improvement, package liability).
CSV export/import and JSON snapshot backup with cross-field
validation. Argparse CLI plus a token-authenticated read-only local
web dashboard. Python 3.11+ standard library only; SQLite storage;
no network calls; data never leaves the clinic computer.

## Verification

- 136 automated tests, all passing (core scheduling/plans/packages,
  billing/claims, reports/CSV/snapshot/CLI/web, plus regression tests
  from independent review).
- Independent QA + security review round 1: NO-GO with 3 high findings
  (multi-process races allowing double charge/consume/overpay, CSV
  formula/DDE injection via minus-digit payloads, partial snapshot
  wiping tables), 2 medium (import cross-field validation, duplicate
  claims per plan) and a low-severity bundle. All fixed: BEGIN
  IMMEDIATE transactions with in-transaction state checks and
  conditional updates, numeric-only CSV formula exemption with
  lossless round-trip, exact table-set snapshot validation,
  cross-field import checks, UNIQUE claim per plan, web hardening
  (401 on non-ASCII token, no-store/CSP/frame headers, weak-token and
  non-loopback guards), overflow and CSV strictness fixes. 41
  regression tests added, including real multi-process race tests.
- Packaged-copy smoke test from the shipped zip: demo seed, dashboard,
  revenue-by-month, snapshot export/import into a fresh database,
  arrears report, web dashboard 200 with token and security headers,
  401 for a bad token.

## Packaging

physiodesk-pro.zip contains install.bat, run.bat, build-exe.bat
(PyInstaller single-file EXE on Windows), launcher, source, English
README and fictional demo data. No prebuilt EXE is included; the
build machine is Linux. List price $49.
