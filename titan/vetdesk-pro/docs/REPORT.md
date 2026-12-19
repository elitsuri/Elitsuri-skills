# VetDesk Pro — Build Report

Date: 2026-12-19. Version 1.0.0. Price: $39.

## What was built

VetDesk Pro is local-first veterinary-clinic management software for small
practices: owners, pets (species/breed/weight/microchip/allergies/status),
staff, conflict-safe appointments with a status workflow, visits and medical
records, vaccination tracking with computed due dates and overdue reporting,
supplies inventory with low-stock alerts and charge-on-use, charges, payments,
arrears, revenue/workload/no-show reporting, CSV import/export, a full CLI,
and a token-protected local web UI with a JSON API. Python 3.11+ standard
library only, one SQLite file, money as integer cents. No network access is
required or used beyond the local web UI the operator starts.

## Team and process

Built by a real agent team under one shared contract: Core Engineer
(domain/store), Services Engineer (services/reports), CLI/IO Engineer
(cli/io_csv), Web/Docs Engineer (web, README, docs, packaging files), then
independent QA and an independent adversarial reviewer, then a Fixer.
The design discussion is recorded in `docs/MEETING.md`.

## Verification

- Builders: 366 tests passing (128 core, 115 services/reports, 70 CLI/CSV,
  53 web).
- QA: full suite green; CLI end-to-end hand-checked (demo arrears 105.00,
  charge 2 x 49.90, payment 40.00, balance 164.80 exact); web auth 401/200
  and overlap 409 verified; privacy/English audit clean (no personal data,
  demo emails only on example.invalid). QA found 3 packaging/doc defects.
- Independent reviewer: NO-GO with 3 high findings (VETDESK_TOKEN ignored
  by the CLI/Docker path, cookie-only POST CSRF from same-site loopback
  pages, check-then-act races on microchip/supply-name/appointment-status/
  void), 8 medium, several low — each reproduced before reporting.
- Fixer: all high/medium findings fixed (transactional check+write with
  re-read, partial unique indexes, custom-header CSRF requirement, env-token
  resolution, CSV import dedup and status/archived preservation, input
  bounds instead of crashes, streaming import, byte-compared tokens, socket
  timeouts, control-character rejection, documentation corrections) plus
  40 regression tests. Final suite: **406 passed**, re-verified by the lead.

## Packaging

Sale package `vetdesk-pro.zip`: README (English), pyproject, src, examples,
`install.bat`, `run.bat`, `build-exe.bat` (PyInstaller single-file EXE on
Windows), `launcher.py`. No prebuilt EXE is included because the build
machine is Linux without Wine; `build-exe.bat` produces
`dist\vetdesk-pro.exe` on any Windows machine with Python 3.11+.

## Known limitations

- Single clinic, single machine; no multi-branch sync, no online booking,
  no payment processing, no email/SMS reminders (reports list who is due;
  contacting owners stays with the clinic).
- The web UI is plain HTTP for local/LAN use behind a token; do not expose
  it directly to the internet.
- CSV import is per-row by design; duplicate payments and microchips are
  reported as row errors rather than silently merged.
