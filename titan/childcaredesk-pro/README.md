# ChildcareDesk Pro

**Price: $49 (one-time)**

Local-first management software for kindergartens, nurseries, and
after-school centers. ChildcareDesk Pro runs entirely on your own
computer: no cloud account, no subscription, and no child or family
data ever leaves your machine unless you export it yourself.

Built with Python 3.11+ standard library only and SQLite storage.
There are no runtime dependencies to install.

> **Disclaimer:** ChildcareDesk Pro is an operations tool for
> organizing enrollment, attendance, billing, and records. It is not
> medical, legal, or regulatory advice. Always follow your local
> childcare regulations, licensing requirements, staff-ratio rules,
> and guidance from qualified professionals. Ratio, capacity, and
> expiry figures shown by the software are only as accurate as the
> data you enter.

## Features

- **Groups and capacity** — age ranges in months, capacity limits, and
  a children-per-staff ratio target per group.
- **Children and guardians** — waitlist / enrolled / withdrawn /
  graduated statuses, allergies and medical notes fields, primary
  guardian, pickup authorization, and emergency-contact ordering.
- **Enrollment rules enforced** — age-in-months check against the
  group range, capacity check inside the transaction, and automatic
  acceptance of open waitlist rows on enrollment.
- **Staff and assignments** — roles, certification expiry dates, and
  date-ranged group assignments with overlap protection.
- **Attendance** — daily check-in / check-out, absent / sick /
  vacation statuses, and pickup only by a linked guardian who is
  authorized to pick up.
- **Late pickup fees** — configurable closing time, grace minutes,
  and a fee per started 15-minute block, with duplicate protection.
- **Billing** — tuition plans, registration fees, sibling discounts,
  tax in basis points, charges, partial payments, voids, and
  idempotent monthly tuition generation.
- **Waitlist** — priority ordering, offers with expiry dates,
  decline / expire handling, and promotion into the desired group.
- **Incidents, documents, daily notes** — incident log with severity,
  document expiry tracking (immunization, medical forms, consent),
  and daily nap / meal / mood notes.
- **Reports** — dashboard, occupancy, staff ratio, attendance,
  arrears, billing by period, waitlist, expiry, incidents, and
  children reports.
- **CSV export / import** — every table, formula-injection guarded on
  export, atomic all-or-nothing import.
- **Local web interface** — token-protected dashboard on
  `127.0.0.1:8772` by default, with check-out, payment, and monthly
  tuition actions. No external resources are loaded.
- **Money done right** — integer cents everywhere; no floating-point
  money anywhere in the system.

## Requirements

- Python 3.11 or newer (for the source / script install), **or**
- Windows with the packaged executable build (see below).
- No internet connection is required to run the software.

## Quickstart

All commands take the global `--db` option **before** the subcommand.
If `--db` is omitted, the `CHILDCAREDESK_DB` environment variable is
used, falling back to `childcaredesk.db` in the current folder.

```text
childcaredesk --db center.db init
childcaredesk --db center.db demo
childcaredesk --db center.db dashboard
childcaredesk --db center.db group list
childcaredesk --db center.db child list
childcaredesk --db center.db settings
childcaredesk --db center.db serve --host 127.0.0.1 --port 8772
```

Notes:

- `demo` loads fictional demo data and only works on an empty
  database (no children yet). Use a separate database file for the
  demo so your real data stays clean.
- `serve` reads its access token from the `CHILDCAREDESK_TOKEN`
  environment variable. If it is not set, a token is generated and
  the URL containing `?token=` is printed once — open that exact URL
  in your browser.
- Run `childcaredesk --help` and `childcaredesk --db center.db <command> --help`
  for the full argument list of every subcommand.

### A typical month

```text
childcaredesk --db center.db bill-month 2026-09 --due 2026-09-05
childcaredesk --db center.db charge list
childcaredesk --db center.db report arrears
childcaredesk --db center.db report billing --period 2026-09
childcaredesk --db center.db export charges
```

`bill-month` is idempotent: running it again for the same period
creates nothing new.

## Windows: install, run, build the executable

The packaged download contains three batch scripts:

- **`install.bat`** — checks for Python 3.11+, creates a local virtual
  environment, and installs ChildcareDesk Pro into it. Run this once.
- **`run.bat`** — starts the local web interface on
  `http://127.0.0.1:8772/` using the installed environment and prints
  the token URL to open. Keep the console window open while you work;
  close it (or press Ctrl+C) to stop the server.
- **`build-exe.bat`** — builds a standalone Windows executable with
  PyInstaller so the software can run on a PC without Python
  installed. The result appears in the `dist` folder.

Command-line use on Windows works the same as above, for example:

```bat
childcaredesk --db center.db init
childcaredesk --db center.db dashboard
```

## Installing from source (any platform)

```text
python -m pip install .
childcaredesk --db center.db init
```

Or run without installing, from the project folder:

```text
PYTHONPATH=src python -m childcaredesk --db center.db init
```

## Configuration

Settings are stored in the database and managed with the CLI:

```text
childcaredesk --db center.db settings
childcaredesk --db center.db set center_name "Sunshine Kindergarten"
childcaredesk --db center.db set closing_time 17:30
childcaredesk --db center.db set late_grace_minutes 10
```

Known keys: `center_name`, `currency`, `tax_bp`, `closing_time`,
`late_grace_minutes`, `late_fee_per_15min_cents`, `document_warn_days`.
Tax is expressed in basis points (100 bp = 1%).

Environment variables:

| Variable | Purpose |
| --- | --- |
| `CHILDCAREDESK_DB` | Default database path when `--db` is omitted |
| `CHILDCAREDESK_TOKEN` | Access token for the local web interface |

## Data, backup, and privacy

- All data lives in a single SQLite file (plus its `-wal` / `-shm`
  companions while running). Back up by copying the database file
  while the software is stopped, or export tables to CSV.
- The web interface binds to `127.0.0.1` by default and requires a
  token. Do not expose it to the internet; see `docs/SECURITY.md`.
- Demo data in `examples/demo-data.json` and loaded by the `demo`
  command is entirely fictional.

## Documentation

- `docs/USER_GUIDE.md` — day-to-day workflows.
- `docs/PRD.md` — product requirements and scope.
- `docs/ARCHITECTURE.md` — design and module map.
- `docs/SECURITY.md` — threat model and safe operation.
- `docs/SPEC.md` — interface specification (build contract).

## License

Proprietary. See `LICENSE`. One license covers use by a single
childcare center organization on its own computers.
