# RepairDesk Pro

Local repair-shop management for small businesses: customers, devices,
technicians, parts inventory, repair tickets with a guarded status
workflow, estimates, payments, warranty claims, and reports — in one
Python program with a single SQLite file.

- **Python 3.11+ standard library only.** No dependencies to install,
  no build step, no telemetry, no network access except the optional
  local web UI you start yourself.
- **Your data stays on your machine.** One SQLite file you can back up
  by copying it.
- **Money is exact.** Amounts are stored as integer cents; the CLI
  accepts and prints decimal strings such as `49.90`.

## Features

- Customers, technicians (with per-technician open-ticket capacity),
  devices, and parts with stock levels and reorder alerts.
- Ticket workflow: `received → diagnosing → awaiting_approval →
  in_repair → quality_check → ready → delivered`, plus `cancelled`.
  Illegal transitions are rejected; every transition is recorded in an
  audit history.
- Estimates with approval: work cannot start from
  `awaiting_approval` until the estimate is approved; changing the
  estimate resets approval.
- Parts usage with price snapshots and atomic stock decrement.
  Cancelling a ticket returns its parts to stock exactly once.
- Payments (overpayment becomes credit), balances, and an arrears
  report: non-cancelled, non-`received` tickets with balance > 0,
  largest first.
- Warranty claims: a delivered ticket inside its warranty window can
  spawn a claim ticket with labor and parts charged at 0.
- Reports: dashboard, overdue, arrears, technician workload, monthly
  revenue, turnaround time (with the sample size shown), low stock,
  and per-topic Markdown reports.
- CSV import/export for customers, technicians, parts, and payments,
  with formula-injection protection on export and row-level error
  reporting on import.
- Local web UI and JSON API with token authentication (see Security).
- Fictional demo data (`DEMO`-prefixed) so you can explore safely.

## Quickstart

```bash
# from the project root; no installation required
export PYTHONPATH=src

python -m repairdesk --db shop.db init
python -m repairdesk --db shop.db demo          # optional fictional data
python -m repairdesk --db shop.db dashboard
```

On Windows, `install.bat` / `run.bat` wrappers are provided in the
packaged release; `build-exe.bat` builds a standalone executable with
PyInstaller if you have it installed.

## CLI overview

```bash
python -m repairdesk --db shop.db customer-add "DEMO Customer"
python -m repairdesk --db shop.db technician-add "DEMO Tech"
python -m repairdesk --db shop.db device-add 1 --kind phone --brand DEMO --model X1
python -m repairdesk --db shop.db part-add DEMO-SCR-1 "Screen" 49.90 --stock 5
python -m repairdesk --db shop.db ticket-open 1 "Cracked screen" --priority high
python -m repairdesk --db shop.db ticket-show 1
python -m repairdesk --db shop.db ticket-status 1 diagnosing
python -m repairdesk --db shop.db overdue
python -m repairdesk --db shop.db arrears
python -m repairdesk --db shop.db report arrears
```

Command groups: `init`, `demo`, `dashboard`; `customer-add/list/archive`;
`technician-add/list/archive`; `device-add/list/archive`;
`part-add/list/archive/restock/low-stock`;
`ticket-open/list/show/assign/status/estimate/estimate-approve/labor/
part-add/part-remove/pay/warranty-claim`; `overdue`, `arrears`,
`workload`, `revenue`, `turnaround`, `report`; `export`, `import`;
`serve`. Run any command with `--help` for its options. List, dashboard,
and show commands accept `--json` where practical. Exit code `0` means
success; `2` means a validation or domain error, explained on stderr.

Due dates default by priority from the received date: urgent +1 day,
high +3, normal +7, low +14.

## Web UI

```bash
python -m repairdesk --db shop.db serve            # http://127.0.0.1:8765/
REPAIRDESK_TOKEN=choose-a-long-random-token \
  python -m repairdesk --db shop.db serve --port 8765
```

Pages: dashboard, tickets, ticket detail (with status change),
customers, parts, arrears, overdue. JSON API: `GET /api/dashboard`,
`GET /api/tickets`, `GET /api/tickets/<id>`,
`POST /api/tickets/<id>/status` with body `{"status": "diagnosing"}`.

## Security

- Binds to `127.0.0.1` by default. Binding a non-loopback address
  without a token (`--token` or `REPAIRDESK_TOKEN`) is refused.
- If no token is configured on loopback, a random ephemeral token is
  generated and printed once at startup. Tokens never appear in URLs
  or logs.
- Browser login exchanges the token for a server-side session cookie
  (`HttpOnly`, `SameSite=Strict`, 8-hour expiry); forms carry CSRF
  tokens. The JSON API requires `Authorization: Bearer <token>`.
- Security headers (CSP, `nosniff`, frame denial, no-referrer), Host
  header allowlist, per-IP throttling of failed logins, and a 64 KB
  request-body cap are built in. Configured tokens must be at least
  12 characters.

See [docs/SECURITY.md](docs/SECURITY.md) for the full threat model.
The web UI is plain HTTP: keep it on loopback or behind your own
TLS-terminating reverse proxy / VPN if you expose it further.

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — module design
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and controls
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — day-to-day workflows
- [docs/SPEC.md](docs/SPEC.md) — the implementation specification

## License

See [LICENSE](LICENSE).
