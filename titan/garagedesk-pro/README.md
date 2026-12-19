# GarageDesk Pro

**Price: $49 (one-time)**

Local-first management software for small auto workshops and garages.
GarageDesk Pro runs entirely on your own computer: no cloud account,
no subscription, and no customer or vehicle data ever leaves your
machine unless you export it yourself.

Built with Python 3.11+ standard library only and SQLite storage.
There are no runtime dependencies to install.

> **Disclaimer:** GarageDesk Pro is an operations tool for organizing
> appointments, work orders, parts, and billing. It is not legal, tax,
> or regulatory advice, and it does not replace a certified tax
> invoice system where one is required. You are responsible for
> complying with local vehicle-safety, consumer, tax, and privacy
> regulations. Figures shown are only as accurate as the data entered.

## Features

- **Customers and vehicles** - private/business/fleet customers,
  vehicles with unique normalized license plates, VIN, fuel, and an
  odometer that can never silently go backwards.
- **Mechanics and bays** - roles (mechanic, senior, electrician,
  diagnostician, apprentice), per-mechanic hourly rates, lift/pit/
  flat/alignment/diagnostics bays.
- **Conflict-safe appointments** - overlapping bookings for the same
  mechanic, bay, or vehicle are rejected inside the transaction;
  back-to-back appointments are allowed.
- **Work orders with a real lifecycle** - open, diagnosing, awaiting
  approval, approved, in progress, quality check, ready, delivered,
  cancelled, with only legal transitions permitted.
- **Estimates that convert atomically** - approving an estimate
  copies its lines into the work order and consumes part stock in
  one transaction; if any part is short, nothing is copied. The
  approved estimate's discount carries into billing automatically,
  and a billed work order is frozen until its charge is voided.
- **Parts inventory** - SKUs, cost/price, stock movements audit
  trail, low-stock alerts, stock can never go negative, removing a
  line restores stock.
- **Labor + parts billing** - fractional labor hours, per-mechanic
  rates, discounts, configurable VAT (18% by default), one charge
  per work order, partial payments, arrears with days overdue.
  Money is integer cents everywhere; no floating-point money.
- **Repair warranties** - created automatically on delivery for
  warranty-eligible lines, with date and odometer limits; claims
  outside either limit are rejected.
- **Service-due reminders** - oil, brakes, tires, battery,
  inspection and more, by date and by odometer.
- **Reports** - dashboard, work-order pipeline, mechanic workload,
  bay utilization, revenue, arrears, parts valuation, customer
  statements, vehicle history, warranty expiry. Revenue is billed by
  billing period (the month a charge was issued; legacy charges
  without a period fall back to their due date) and collected by
  payment date.
- **CSV export / import** - every table, formula-injection guarded
  on export, atomic all-or-nothing import, full snapshot restore.
- **Local web interface** - token-protected dashboard on
  `127.0.0.1:8765` by default. No external resources are loaded.
- **Demo data** - one command loads a fictional workshop so you can
  explore every screen before entering real data.

## Requirements

- Python 3.11 or newer (for the source / script install), **or**
- Windows with the packaged executable build (see below).

## Quick start (Windows package)

1. Unzip the package.
2. Run `install.bat` (creates a virtual environment and installs).
3. Run `run.bat` - with no arguments it starts the local web
   interface and prints the access URL with its token.
4. Optional: run `build-exe.bat` to produce a standalone
   `dist\garagedesk-pro.exe` via PyInstaller.

## Quick start (command line)

```bash
pip install .
garagedesk --db workshop.db init
garagedesk --db workshop.db demo
garagedesk --db workshop.db dashboard
garagedesk --db workshop.db serve --host 127.0.0.1 --port 8765
```

Run `garagedesk --help` and `garagedesk <command> --help` for the full
command list. See `docs/USER_GUIDE.md` for a walkthrough.

## Data and privacy

All data lives in one SQLite file you control (default
`garagedesk.db`). Back it up like any business file. The web
interface binds to loopback by default and requires an access token;
see `docs/SECURITY.md`. Do not expose it directly to the internet.

## Documentation

- `docs/USER_GUIDE.md` - day-to-day walkthrough
- `docs/PRD.md` - product requirements
- `docs/ARCHITECTURE.md` - design and module map
- `docs/SECURITY.md` - security model
- `docs/SPEC.md` - interface specification
- `docs/MEETING.md` - build-team meeting transcript
- `docs/REPORT.md` - verification report

## License

Proprietary; see `LICENSE`. One license covers one workshop
organization's internal use.
