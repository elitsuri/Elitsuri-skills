# FleetDesk Pro

Fleet management for small businesses — delivery, trades, and field
service — in a single Python package with **no third-party
dependencies** (Python 3.11+ standard library only) and a single
SQLite database file you own.

Track vehicles and drivers, assign them without double-booking, get
warned before maintenance is due and before driving licences expire,
log fuel and expenses, and see what each vehicle really costs per
kilometre. Use it from the command line or through a local
token-authenticated web UI. Your data never leaves your machine:
there is no account, no cloud sync, and no telemetry.

## Features

- **Vehicles** — plate (unique, stored upper-case), make/model/year,
  fuel type, status (active / maintenance / retired), purchase data,
  and an odometer that can never go backwards.
- **Drivers** — licence number, category, and expiry date, with
  expiry alerts (default: within 60 days, expired ones included).
- **Assignments** — vehicle/driver pairing with overlap protection
  for both the vehicle and the driver, and a licence-expiry check
  (a driver must be licensed on the start date and, when given, the
  end date); open-ended assignments are supported and closed with
  an end date and odometer reading.
- **Maintenance plans** — recurring by distance and/or time
  (e.g. every 10,000 km or 365 days), with due-soon (within 14 days
  or 500 km) and overdue detection.
- **Maintenance records, fuel logs, expenses** — integer cents for
  money (never floats), integer millilitres for fuel, monotonic
  odometer enforcement on every record.
- **Fuel efficiency** — full-tank to full-tank consumption
  (ml per 100 km) computed from your fills.
- **Cost reporting** — fuel + maintenance + expenses per vehicle,
  expense breakdown by category, distance driven, and cost per
  kilometre; fleet-wide totals on the dashboard.
- **CSV import/export** — vehicles, drivers, fuel, and maintenance
  (assignments, plans, and expenses are not in CSV scope), with
  formula-injection guards and row-level error reporting. Exported
  history re-imports into a fresh database exactly.
- **Markdown reports** — dashboard, maintenance due list, licence
  expiries, fleet costs, and per-vehicle reports.
- **Local web UI** — token-authenticated, loopback by default, CSRF
  protection, strict security headers.
- **Demo data** — one command seeds clearly labelled fictional data
  (DEMO plates) so you can explore safely.

## Quick start

No installation is required to try it from a source checkout:

```bash
cd fleetdesk-pro
export PYTHONPATH=src

python3 -m fleetdesk --db fleet.db init
python3 -m fleetdesk --db fleet.db demo        # fictional DEMO data
python3 -m fleetdesk --db fleet.db dashboard
python3 -m fleetdesk --db fleet.db due
python3 -m fleetdesk --db fleet.db vehicle-list
```

Or install the `fleetdesk` command:

```bash
pip install .
fleetdesk --db fleet.db init
```

Add your own data (money is integer cents, fuel is integer
millilitres, dates are `YYYY-MM-DD`):

```bash
fleetdesk --db fleet.db vehicle-add --plate AB-1234 --make "Example" \
    --model "Cargo Van" --year 2021 --fuel-type diesel \
    --odometer-km 84500
fleetdesk --db fleet.db driver-add --name "Demo Driver" \
    --licence-category B --licence-expiry 2027-05-31
fleetdesk --db fleet.db assign --vehicle-id 1 --driver-id 1 \
    --start-date 2026-01-05 --odometer-start-km 84500
fleetdesk --db fleet.db plan-add --vehicle-id 1 \
    --kind "Oil and filter change" --interval-km 10000 \
    --interval-days 365
fleetdesk --db fleet.db fuel-add --vehicle-id 1 --date 2026-01-10 \
    --odometer-km 84900 --volume-ml 47500 --cost-cents 8075 --full-tank
fleetdesk --db fleet.db due
fleetdesk --db fleet.db licences
fleetdesk --db fleet.db report costs
```

Run `fleetdesk --help` or `fleetdesk <command> --help` for the full
command list. See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for a
complete walkthrough.

## Web UI

```bash
FLEETDESK_TOKEN='choose-a-long-random-token' \
    fleetdesk --db fleet.db serve --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765` and log in with the token
(16-512 characters, letters/digits and `. _ ~ -` only); login
exchanges it for a derived, expiring session cookie. If
`FLEETDESK_TOKEN` is not set on a loopback bind, a token is
generated and printed once to stderr; a non-loopback bind without
`FLEETDESK_TOKEN` refuses to start. The token is never accepted in
the URL. Keep the server on loopback, or put TLS and a reverse
proxy in front of it before exposing it to a network — see
[docs/SECURITY.md](docs/SECURITY.md).

## Docker

```bash
docker build -t fleetdesk-pro .
docker run --rm -p 127.0.0.1:8765:8765 \
    -e FLEETDESK_TOKEN='choose-a-long-random-token' \
    -v fleetdesk-data:/data fleetdesk-pro
```

The container runs as a non-root user and stores the database on the
`/data` volume. It binds `0.0.0.0` inside the container, so
`FLEETDESK_TOKEN` is required (no generated token), and the port is
published on `127.0.0.1` only in the example above.

## Development

```bash
make test    # full unittest suite, standard library only
make demo    # throwaway demo database + dashboard/due/list output
make serve   # web UI on 127.0.0.1:8765
```

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements and scope
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module map and data flow
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and controls
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — day-to-day usage
- [docs/SPEC.md](docs/SPEC.md) — the frozen integration contract
- [examples/demo-data.json](examples/demo-data.json) — fictional demo
  data shape (labelled, invented; no real people or vehicles)

## Design principles

- **Standard library only.** Nothing to install, nothing to audit
  beyond this repository and Python itself.
- **Exact arithmetic.** Money is integer cents, fuel is integer
  millilitres, distances are integer kilometres. No floats.
- **Fail closed.** Strict type and range validation everywhere,
  overlap and odometer-monotonicity rules enforced in the service
  layer, and clean `Error: ...` messages with exit code 2 instead
  of tracebacks.
- **Local first.** One SQLite file, generated reports state they
  were generated locally, and nothing is ever sent anywhere.

## License

MIT. See `pyproject.toml`.
