# CleaningDesk Pro

Local-first management software for small cleaning-services companies:
clients and sites, recurring cleaning plans with automatic job
generation, conflict-safe cleaner assignment, per-job checklists,
supplies with stock movements, quality inspections, client issues,
billing with VAT, payments and arrears, and profitability reporting.

Your data never leaves your computer. No account, no subscription, no
network access required. One SQLite file holds everything.

## Features

- **Clients and sites** with access notes, area, and active flags.
- **Recurring plans** (every N days) that generate jobs idempotently,
  each job carrying its own checklist copied from the plan.
- **Conflict-safe scheduling**: a cleaner or a site can never be
  double-booked, and a cleaner's daily minutes cap is enforced.
- **Job lifecycle**: scheduled, in progress, completed, cancelled,
  no-access. Completing with open checklist items requires an
  explicit override.
- **Supplies**: stock levels, reorder alerts, consumption per job,
  full movement history, stock can never go negative.
- **Quality**: scored inspections on completed jobs, per-cleaner and
  per-site averages, low-score flags; client issues with severity
  and resolution tracking.
- **Billing**: charges with discount and VAT (default 18%, exact
  integer-cent math), one charge per job, payments that can never
  overpay, void rules, arrears aging buckets.
- **Reports**: dashboard, schedule, cleaner workload and utilization,
  revenue by month, arrears, site profitability (revenue minus labor
  and supplies), quality, client statements.
- **CSV export/import** for every table plus full snapshot
  export/restore, with spreadsheet formula-injection protection.
- **Interfaces**: full CLI and a local web dashboard with token
  authentication, CSRF protection, and security headers.

## Install (Windows)

1. Install Python 3.11+ from https://www.python.org/downloads/
   (tick "Add python.exe to PATH").
2. Unzip the package.
3. Double-click `install.bat`, then `run.bat`. The web dashboard
   opens locally; the access token is printed in the console window.
4. Optional: `build-exe.bat` produces a standalone
   `dist\cleaningdesk-pro.exe` (PyInstaller). No prebuilt EXE is
   included in the zip.

## Install (Linux / macOS)

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install .
cleaningdesk --db cleaningdesk.db demo
cleaningdesk --db cleaningdesk.db dashboard
cleaningdesk --db cleaningdesk.db serve
```

Or run without installing: `PYTHONPATH=src python3 -m cleaningdesk
--db cleaningdesk.db dashboard`.

## Quick start

```sh
cleaningdesk --db demo.db demo          # fictional demo data
cleaningdesk --db demo.db dashboard
cleaningdesk --db demo.db schedule --from 2026-12-19 --to 2026-12-26
cleaningdesk --db demo.db arrears
cleaningdesk --db demo.db serve         # web dashboard on 127.0.0.1:8765
```

Set `CLEANINGDESK_TOKEN` to choose the web access token; otherwise one
is generated and printed at startup. Keep the server on localhost
unless you put it behind your own authenticated reverse proxy.

## Documentation

- `docs/USER_GUIDE.md` - day-to-day usage with examples
- `docs/SPEC.md` - interface specification
- `docs/ARCHITECTURE.md` - design and data model
- `docs/SECURITY.md` - security model and hardening notes
- `docs/PRD.md` - product requirements
- `docs/MEETING.md` - build team meeting transcript
- `docs/REPORT.md` - build and verification report

## License

Proprietary - see `LICENSE`. One-time purchase, use in your business.
