# VetDesk Pro

Local veterinary-clinic management software for small clinics: owners, pets,
staff, appointments, vaccinations, charges, payments, arrears and supplies —
in one SQLite file on your own machine.

VetDesk Pro is written in Python 3.11+ using **only the standard library**.
There is nothing to install from the network, no account, no subscription,
and no telemetry. Money is handled as integer cents everywhere, so balances
never drift from floating-point rounding.

## Features

- **Owners and pets** — contact details, species/breed, sex, birth date,
  weight, and free-text notes per pet.
- **Appointments** — book a pet with a veterinarian for a time slot;
  overlapping bookings for the same vet are rejected as conflicts.
  Appointment lifecycle: `scheduled -> checked_in -> in_progress ->
  completed`, with `cancelled` and `no_show` as terminal outcomes.
- **Vaccinations** — record each vaccination with its due date (sensible
  default booster intervals per vaccine type) and list what is due or
  overdue within a chosen window.
- **Billing** — charges and payments per pet, exact balance in cents,
  and an arrears report of pets with money outstanding.
- **Supplies** — stock levels with reorder thresholds and a low-stock list.
- **Reports** — dashboard (counts, arrears total, overdue vaccinations,
  low stock, today's schedule), daily schedule, vaccinations due, arrears.
- **CSV import/export** — owners, pets and other records move in and out as
  CSV, with a spreadsheet formula-injection guard on export.
- **Local web UI** — a token-protected, server-rendered interface plus a
  small JSON API, bound to `127.0.0.1` by default.
- **Demo data** — one command seeds a fictional clinic so you can explore
  safely before entering real records.

## Quick start

Requires Python 3.11 or newer. No third-party packages.

```bash
# Option A: run straight from the source tree
PYTHONPATH=src python3 -m vetdesk --help

# Option B: install the `vetdesk` command
pip install .
vetdesk --help
```

### Try the demo

```bash
make demo            # seeds demo.db with fictional data, prints the dashboard
# or manually:
PYTHONPATH=src python3 -m vetdesk --db demo.db demo
PYTHONPATH=src python3 -m vetdesk --db demo.db dashboard
```

Demo data is only seeded into an empty database. If `demo.db` already
exists (for example from a previous `make demo`), delete `demo.db`
(and any `demo.db-wal` / `demo.db-shm`) first, then re-run to reseed.

### Start the web UI

```bash
PYTHONPATH=src python3 -m vetdesk --db vetdesk.db serve
# VetDesk Pro: http://127.0.0.1:8765/?token=<random-token>
```

Open the printed link once; it sets a session cookie (`HttpOnly;
SameSite=Strict`; there is no `Secure` flag because the local server
speaks plain HTTP, so do not expose it beyond trusted networks). Keep
the link private — anyone with the token has full access to the clinic
data. To use a fixed token instead (for example in Docker), pass
`--token` or set the `VETDESK_TOKEN` environment variable to a long
random value (at least 16 characters; shorter tokens trigger a
warning). A configured token is never printed.

### Docker

```bash
docker build -t vetdesk-pro .
docker run -p 8765:8765 \
  -e VETDESK_TOKEN=<long-random-token> \
  -v vetdesk-data:/data vetdesk-pro
```

## CLI overview

All commands accept `--db PATH` (default `vetdesk.db`) before the command
name. Run `vetdesk <command> --help` for exact options.

| Command | What it does |
|---|---|
| `init` / `demo` | Create the database / seed fictional demo data |
| `dashboard` | Counts, arrears total, overdue vaccinations, low stock, today |
| `owner add/list/archive` | Manage pet owners |
| `pet add/list/show/update/status` | Manage pets and view one pet in detail |
| `staff add/list/activate/deactivate` | Manage vets, nurses and receptionists |
| `appointment book/list/reschedule/status/cancel` | Appointments (conflicts rejected) |
| `schedule [--date YYYY-MM-DD]` | One day's appointment schedule |
| `visit ...` | Clinical visit records |
| `vaccination add` / `vaccination due` | Record a vaccination / list what is due |
| `charge add/void/list`, `payment add/list` | Billing per pet |
| `balance --pet ID` / `arrears` | One pet's balance / all outstanding balances |
| `supply add/list/adjust/use`, `low-stock` | Supply stock and reorder list |
| `revenue`, `workload`, `no-show-rate` | Period reports |
| `export` / `import` / `export-all` | CSV data exchange |
| `serve [--host H] [--port P] [--token T]` | Start the local web UI and JSON API |

Add `--json` to any command for machine-readable output.

## Data and privacy

- All data lives in a single local SQLite database file that you choose with
  `--db`. To back it up, stop the app first and copy the file, or copy
  the `.db` file together with its `-wal` and `-shm` companions (the
  database runs in WAL mode, so copying only the `.db` while the app
  is running can miss recent writes). `export-all` is a safe
  alternative snapshot.
- The program makes **no network connections** of its own. The optional web
  UI listens on `127.0.0.1` (loopback) unless you explicitly bind another
  host, and every request requires the access token.
- Demo data is entirely fictional. No real client, patient or business data
  is bundled with the software.
- Amounts are stored as integer cents; the currency unit is whatever your
  clinic uses — VetDesk Pro only formats `12345` cents as `123.45`.

## Security notes

- Token authentication with constant-time comparison; the session cookie is
  `HttpOnly` and `SameSite=Strict` (no `Secure` flag on plain HTTP).
- State-changing POSTs always require the `X-VetDesk-Request: 1` custom
  header — cookie authentication alone is never sufficient — and a JSON
  `Content-Type` (CSRF defense); a token inside a POST body is never
  accepted as sole authentication.
- `Host` header validation blocks DNS-rebinding attacks against the local
  server; request bodies are capped at 64 KiB.
- All user values are HTML-escaped in the web UI; CSV export neutralizes
  spreadsheet formula injection.
- See [docs/SECURITY.md](docs/SECURITY.md) for the full threat model.

## Development

The test suite uses `pytest` (the only development dependency; the
product itself is standard-library only):

```bash
pip install ".[dev]"   # installs pytest
make test              # runs: python3 -m pytest -q
```

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements and scope
- [docs/SPEC.md](docs/SPEC.md) — entities, rules, workflows, reports
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — modules and data flow
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and defenses
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — a day at the clinic, step by step
- [docs/MEETING.md](docs/MEETING.md) — design meeting transcript

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 TITAN Software Labs.
