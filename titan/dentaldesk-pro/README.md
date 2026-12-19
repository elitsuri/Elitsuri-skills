# DentalDesk Pro

Local-first dental clinic management for small practices. DentalDesk Pro
runs entirely on your own machine: a Python command-line tool plus a local
web dashboard, backed by a single SQLite database file. No cloud account,
no subscription service, and no patient data leaving the computer unless
you export it yourself.

Built by TITAN Software Labs. Python standard library only - there are
no third-party runtime dependencies to install or audit.

## Who it is for

- Small dental practices (one to a handful of dentists) that want patient,
  appointment, treatment-plan, lab, supply, billing, and recall tracking
  in one place.
- Clinics that prefer local data ownership over a hosted SaaS.
- Operators comfortable with a CLI, plus front-desk staff who prefer a
  browser dashboard on the local network.

## Features

- **Patients** - contact details and allergy notes, searchable list.
- **Dentists** - roster used for scheduling and workload reporting.
- **Appointments** - conflict-safe booking: neither a dentist nor a
  patient can be double-booked for overlapping scheduled/confirmed
  times; status lifecycle (scheduled, confirmed, completed, cancelled,
  no-show).
- **Treatment plans** - per-tooth items using FDI tooth numbering
  (permanent 11-48, deciduous 51-85) with tooth surfaces (M, O, D, B,
  L, I, V, F). Items are added while the plan is a draft; completing
  an item on an approved plan auto-creates its charge, linked both
  ways, so billing follows clinical work instead of being re-typed.
- **Visits and medical notes** - dated visit records linked to a patient
  (and optionally a dentist and appointment).
- **Lab orders** - tracked through ordered, sent, received, and fitted
  (cancelling is allowed from any non-fitted state), with due dates.
- **Supplies** - stock levels, low-stock alerts, and an append-only
  movement log; every adjustment requires a reason.
- **Billing** - charges, payments, patient balances (including
  patient credit from overpayment), and arrears. Money is stored as
  integer cents. Voiding a charge requires a recorded reason and is
  blocked when it would make the balance negative.
- **Recalls** - checkup and hygiene recalls, one pending per patient
  and type (setting again replaces the due date); completing one
  schedules the next (12 months checkup, 6 months hygiene, or an
  explicit date).
- **Reports** - dashboard summary, arrears, recalls due, dentist
  workload, and monthly charged/paid revenue.
- **CSV export and import** - one CSV per table (all twelve tables)
  in a directory you control; import is all-or-nothing with full
  domain validation, and `--replace` reloads a whole directory.
- **Local web dashboard** - token-authenticated dashboard, patients,
  appointments, arrears, and recalls pages served from the same
  database. A token (16+ characters) is mandatory when binding beyond
  loopback. Web booking never creates a charge.
- **Demo mode** - seeds a fictional clinic so you can explore safely.
  All demo names, people, and figures are fictional examples, not real
  patients and not performance claims.

## Quick start

Requirements: Python 3.11 or newer.

```bash
pip install .
dentaldesk demo
dentaldesk dashboard
```

`dentaldesk demo` creates a database (by default `./dentaldesk.db`, or
the path in `DENTALDESK_DB`) filled with fictional demo data and prints
a summary. Re-running demo against an existing non-empty database is
refused unless you point it at a fresh file, so real data is not
overwritten by accident.

Start from an empty clinic instead:

```bash
dentaldesk init
dentaldesk dentist-add --name "Dr. Example" --specialty "General"
dentaldesk patient-add --name "Fictional Patient" --phone "050-0000000" --allergies "Penicillin"
dentaldesk dashboard
```

Run the local web dashboard:

```bash
# Loopback only (this computer):
dentaldesk serve --host 127.0.0.1 --port 8765

# On the clinic LAN - a token is required:
export DENTALDESK_TOKEN="choose-a-long-random-token"
dentaldesk serve --host 0.0.0.0 --port 8765
```

Then open `http://127.0.0.1:8765/` (or the machine's LAN address) and
sign in with the token. Without `DENTALDESK_TOKEN`, the server refuses
to bind a non-loopback address; on a non-loopback bind the token must
be at least 16 characters (24+ recommended) and is used exactly as
set, whitespace included.

Choose the database location with the environment variable
`DENTALDESK_DB` or the global `--db` option:

```bash
export DENTALDESK_DB=/path/to/clinic.db
dentaldesk dashboard
dentaldesk --db /path/to/clinic.db patient-list
```

With Docker:

```bash
docker build -t dentaldesk-pro .
docker run --rm -p 8765:8765 \
  -e DENTALDESK_TOKEN="choose-a-long-random-token" \
  -v dentaldesk-data:/data dentaldesk-pro
```

## CLI reference

Global options: `--db PATH` (database file; default from
`DENTALDESK_DB` or `./dentaldesk.db`). Run `dentaldesk <command> --help`
for the exact flags of any command. Amounts on the command line are
given in major currency units (for example `250.00`) and stored
internally as integer cents.

| Command | Purpose |
|---|---|
| `init` | Create/initialise the database schema |
| `demo` | Seed fictional demo data into a fresh database |
| `patient-add` | Add a patient (name, phone, email, allergies, notes) |
| `patient-list` | List/search patients |
| `dentist-add` | Add a dentist |
| `dentist-list` | List dentists |
| `appointment-book` | Book an appointment (conflict-checked) |
| `appointment-list` | List appointments, optionally by date/dentist |
| `appointment-status` | Set appointment status |
| `plan-create` | Create a treatment plan for a patient |
| `plan-item-add` | Add a per-tooth (FDI) item with surfaces and price |
| `plan-approve` | Approve a draft plan |
| `plan-item-complete` | Complete an item; auto-creates its charge |
| `plan-item-cancel` | Cancel a plan item |
| `plan-show` | Show a plan with items and progress |
| `visit-add` | Record a visit / medical note |
| `visit-list` | List visits for a patient |
| `lab-add` | Create a lab order |
| `lab-status` | Advance lab status: ordered, sent, received, fitted |
| `lab-list` | List lab orders; `--due` shows open orders by due date |
| `supply-add` | Add a supply item with stock and reorder level |
| `supply-adjust` | Adjust stock (`--reason` required, logged) |
| `supply-list` | List supplies, flagging low stock |
| `charge-add` | Add a manual charge to a patient |
| `charge-void` | Void a charge (`--reason` required, void protection) |
| `payment-add` | Record a payment from a patient |
| `balance` | Show a patient's balance |
| `recall-set` | Set a checkup/hygiene recall due date |
| `recall-list` | List recalls, optionally only those due |
| `recall-complete` | Complete a recall and set the next due date |
| `dashboard` | Clinic summary: counts, today, arrears, recalls, lab, low stock |
| `arrears` | Patients with outstanding balances (credit excluded) |
| `recalls` | Recalls due within a window (default 30 days, overdue included) |
| `workload` | Per-dentist appointments/minutes (default: current month) |
| `revenue` | Monthly charged and paid totals with net |
| `export` | Export all tables to a CSV directory |
| `import` | Import a CSV directory (all-or-nothing; `--replace` reloads) |
| `serve` | Run the local web dashboard (token auth) |

## Data and privacy

- All data lives in one SQLite file on your machine. Back it up like
  any important file (copy it while the app is stopped, or use
  SQLite's backup). There is no telemetry and no network call in the
  CLI; the web server only listens where you tell it to.
- Demo data is fictional. Do not enter real patient data into a demo
  database you share.
- CSV exports contain whatever you export, including patient contact
  details if you export patients. Store and share exports accordingly.
- You are responsible for your own regulatory duties (medical records,
  privacy law, retention). DentalDesk Pro is a management tool, not a
  certified medical-record system.

## Security notes

- Set `DENTALDESK_TOKEN` to a long random value (enforced minimum 16
  characters on non-loopback binds, 24+ recommended) before serving
  on any non-loopback address; the server refuses to start on
  `0.0.0.0` without it. The token is used exactly as set, whitespace
  included. Keep it out of shell history and source control.
- Sessions are random server-side records (24-hour expiry, revoked on
  logout) behind an `HttpOnly`, `SameSite=Strict` cookie, with
  per-session CSRF tokens. IP-literal Host headers (including LAN
  addresses) are accepted when a token is configured; other
  hostnames need `DENTALDESK_ALLOWED_HOSTS`.
- The dashboard is intended for a trusted clinic LAN, not the public
  internet. Put a reverse proxy with TLS in front of it if you need
  remote access, and restrict the port with a firewall.
- The database file is created owner-only (0600); still protect it
  with OS account security, because anyone who can read the file can
  read the clinic data. Encrypt backups.
- See `docs/SECURITY.md` for the full model and hardening checklist.

## Documentation

- `docs/PRD.md` - product requirements
- `docs/SPEC.md` - functional specification
- `docs/ARCHITECTURE.md` - design and module layout
- `docs/SECURITY.md` - security model
- `docs/USER_GUIDE.md` - worked examples
- `docs/MEETING.md` - project meeting record
- `examples/demo-data.json` - fictional sample data shape

## License

MIT. See `LICENSE`. Copyright (c) 2026 TITAN Software Labs.
