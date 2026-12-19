# ConstructionDesk Pro

Local-first construction project management for small contractors.

ConstructionDesk Pro keeps clients, projects, budgets, tasks, subcontractors,
materials, expenses, change orders, progress invoices, payments, safety checks
and daily site logs in one SQLite file on your own computer. There is no cloud
account, no subscription and no telemetry. A command-line interface covers
every workflow, and a token-authenticated local web dashboard gives a quick
visual overview and data-entry forms on your own network.

Price: **$49** (one-time).

## Why local-first

- Your project and money data never leaves your machine unless you export it.
- The whole business fits in one SQLite database file you can copy or back up.
- Python standard library only: no third-party runtime dependencies to audit,
  update or break.
- Money is stored as integer cents, never as floating point, so totals add up
  exactly.
- Works offline on a site laptop; the dashboard binds to localhost by default.

## Features

- **Clients and projects** - contract value, site address, dates and a status
  workflow (planned, active, on_hold, completed, cancelled).
- **Budget vs actual** - budget lines per category compared with real,
  non-voided expenses, with variance in money and percent.
- **Tasks and milestones** - due dates, percent-complete progress and
  dependencies: a task cannot start until its dependency is 100% complete.
- **Subcontractors and subcontracts** - trades, agreed amounts
  and subcontract status.
- **Materials** - planned, received and used quantities per project, on-hand
  stock and a shortage report showing what still has to arrive.
- **Expenses** - vendor, category, date and amount, with voiding that requires
  a recorded reason instead of silent deletion.
- **Change orders** - draft, submitted, approved or rejected. Only an approved
  change order adjusts the revised contract value.
- **Progress invoices** - automatic invoice numbers, capped so total invoiced
  can never exceed the revised contract value.
- **Payments and balances** - payments against invoices, overpayment refused,
  outstanding balances and an arrears report for amounts past their due date.
- **Safety checks** - pass/fail inspection items with corrective-action due
  dates, resolved with the date the fix was completed.
- **Daily site logs** - crew count, weather, work done and delays.
- **Reports** - dashboard, budget vs actual, arrears, schedule, material
  shortages and monthly cashflow.
- **CSV export and import** - one CSV per table, with spreadsheet formula
  escaping on export.
- **Demo seed** - fictional sample data so you can explore before entering
  real projects.

## Requirements

- Python 3.11 or newer.
- No third-party packages. SQLite is part of Python.

## Quick start

```bash
python -m pip install .
constructiondesk --db demo.db init
constructiondesk --db demo.db demo
constructiondesk --db demo.db report dashboard
CONSTRUCTIONDESK_TOKEN=choose-a-long-random-token-42 \
  constructiondesk --db demo.db serve --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765/` in your browser and sign in with the token.
Prefer the `CONSTRUCTIONDESK_TOKEN` environment variable over `--token`:
command-line arguments are visible in the process list and shell history.
Binding beyond loopback requires a supplied token of at least 24 characters
with at least 8 distinct characters.

The database path can also come from the `CONSTRUCTIONDESK_DB` environment
variable. Add `--json` to read commands when you want machine-readable output
for scripts.

See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for a complete worked example that
runs from an empty database to invoices, payments and reports.

## Windows

The sale zip ships `install.bat`, `run.bat` and `build-exe.bat`:

1. Install Python 3.11+ from python.org and tick "Add python.exe to PATH".
2. Unzip the package and double-click `install.bat` (creates a local virtual
   environment and installs ConstructionDesk Pro into it).
3. Double-click `run.bat` to start the local dashboard, or open a terminal in
   the folder and use the `constructiondesk` command from the virtual
   environment.
4. Optionally double-click `build-exe.bat` to build a standalone
   `ConstructionDeskPro.exe` with PyInstaller on your own Windows machine.

Honest note: no prebuilt EXE is included. The release is built on a Linux
machine without Wine, so a genuine Windows executable cannot be produced or
tested there. `build-exe.bat` builds it locally on Windows instead of shipping
an unverified binary.

## Docker

```bash
docker build -t constructiondesk-pro .
docker run --rm -p 127.0.0.1:8765:8765 -v constructiondesk-data:/data \
  -e CONSTRUCTIONDESK_TOKEN=choose-a-long-random-token-42 \
  constructiondesk-pro
```

The image runs as a non-root user and stores the database on the `/data`
volume. Inside the container the server binds `0.0.0.0` (that is how Docker
port publishing works), so a strong token (24+ characters, 8+ distinct) is
required at startup, and publishing on `127.0.0.1` as above keeps the
dashboard reachable only from the host itself. To reach it from your LAN,
publish `-p 8765:8765` instead and treat the token like a password; for
anything beyond a trusted LAN, put a TLS-terminating reverse proxy in front
and set `CONSTRUCTIONDESK_COOKIE_SECURE=1` so session cookies carry the
`Secure` attribute.

## Documentation

- [docs/PRD.md](docs/PRD.md) - product requirements and scope.
- [docs/SPEC.md](docs/SPEC.md) - functional specification and CLI reference.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - design and data model.
- [docs/SECURITY.md](docs/SECURITY.md) - threat model and protections.
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) - step-by-step worked example.
- [docs/MEETING.md](docs/MEETING.md) - design meeting record.
- [examples/demo-data.json](examples/demo-data.json) - fictional example data.

## Data and backups

Everything lives in the SQLite file named by `--db` (or `CONSTRUCTIONDESK_DB`).
Back it up by copying the file while the program is not running, or use
`constructiondesk --db demo.db export backup-folder` for CSV copies. Keep
backups somewhere separate from the working machine.

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 TITAN Software Labs.
