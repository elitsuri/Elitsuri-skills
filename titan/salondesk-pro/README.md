# SalonDesk Pro

Local-first management software for a beauty salon or barbershop.
SalonDesk Pro runs entirely on your own computer: a Python
command-line tool plus a local web dashboard, backed by a single
SQLite database file. No cloud account, no subscription service, and
no client data leaving the machine unless you export it yourself.

Built by TITAN Software Labs. Python 3.11 or newer, standard library
only - there are no third-party runtime dependencies to install or
audit.

## Who it is for

- A single salon or barbershop (owner plus a small team of stylists
  or barbers) that wants clients, appointments, packages, retail
  stock, billing, gift cards, expenses, and commissions in one place.
- Owners who prefer owning their data in one file over renting a
  hosted service month after month.
- Front-desk staff who like a browser dashboard, and owners who like
  a scriptable command line for reports and backups.

## Features

- **Clients** - name, phone, email, and notes (for example colour
  formula or allergy notes you choose to record), plus an optional
  birthday for the personal touch.
- **Stylists** - roster with a role and a per-stylist commission
  rate (basis points: 3000 bp = 30%).
- **Services** - name, duration in minutes, and price. Prices are
  entered net of VAT in integer cents; VAT (18% by default,
  1800 basis points) is added with exact integer-cent math, never
  floating point.
- **Stations** - chairs and treatment stations as bookable resources.
- **Appointments** - conflict-safe booking: neither a stylist nor a
  station can be double-booked for overlapping times. Book,
  reschedule, cancel, mark no-show (with an optional no-show fee
  charge), and complete appointments.
- **Packages** - prepaid bundles of sessions for a service (for
  example ten haircuts). Buying a package creates its charge;
  completing an appointment against a package consumes exactly one
  session instead of creating a service charge.
- **Retail products and stock** - products with SKU, price, cost,
  stock level, and reorder level. Selling decrements stock and
  creates the charge; stock can never go negative. Every manual
  stock adjustment is logged with its reason. A low-stock report
  flags items
  at or below their reorder level.
- **Charges, payments, and arrears** - charges carry net, VAT, and
  gross totals in integer cents. Payments can never overpay a
  charge. Voiding a charge is blocked once any payment exists;
  voiding a package or product-sale charge also reverses it (the
  package is deactivated, stock is restored). Arrears lists clients who still owe money, and a
  per-client statement shows charges, payments, and balance.
- **Waitlist** - clients waiting for a service on a preferred
  date, with notes (for example a preferred stylist or time of day).
- **Gift cards** - issue a card with a code and a balance, then
  redeem it against a charge. A redemption can never exceed the
  card balance or the amount still owed on the charge. Cash reports
  count the money when the card is sold, not again at redemption.
- **Expenses** - categorised business expenses by date.
- **Commissions** - per-stylist commission for a date range:
  completed appointments at their booked net price, times the
  stylist's rate, rounded half-up to the cent.
- **Reports** - dashboard summary, daily schedule, arrears,
  commissions, monthly revenue (charged, cash paid, expenses, net
  cash), client statements, and low stock.
- **CSV export and import** - export or import one table at a time
  as CSV, for spreadsheets and accountants. Import is
  all-or-nothing: every row lands or none do.
- **Snapshot export and import** - the whole database as one JSON
  snapshot file, for backup and migration.
- **Local web dashboard** - token-authenticated dashboard served
  from the same database, with session cookies and CSRF protection.
  It binds to 127.0.0.1 port 8765 by default and always requires a
  token: set `SALONDESK_TOKEN`, or use the random token the `serve`
  command prints at startup.
- **Demo mode** - seeds a fictional salon so you can explore safely.
  All demo names, people, and figures are fictional examples, not
  real clients and not performance claims.

## Install on Windows

1. Unzip the package into a folder you own, for example
   `C:\SalonDeskPro`.
2. Make sure Python 3.11 or newer is installed from python.org, with
   "Add python.exe to PATH" ticked during setup.
3. Double-click `install.bat`. It installs SalonDesk Pro for the
   current user with pip; no administrator rights are needed.
4. Double-click `run.bat` to seed the demo database (first run) and
   start the local web dashboard, then open
   `http://127.0.0.1:8765/` in your browser.
5. Optional: double-click `build-exe.bat` to build a standalone
   executable at `dist\salondesk-pro.exe` using PyInstaller, which
   the script installs into a local virtual environment if needed.
   No prebuilt EXE is included in the package; you build it yourself
   from the included source, so what you run is exactly what you can
   read.

Your database is a single file (by default `salondesk.db` next to
where you run the tool, or the path you pass with `--db`). Back it
up like any important file.

## Install on Linux or macOS

Requirements: Python 3.11 or newer.

```bash
unzip salondesk-pro.zip
cd salondesk-pro
pip install .
salondesk --db salon.db demo
salondesk --db salon.db dashboard
```

If `pip` is not available, use `python3 -m pip install .` instead.
A virtual environment (`python3 -m venv .venv`) works as usual and
is recommended on systems that protect the system Python.

## Quick start

The global `--db` option comes before the subcommand. All money
flags are in integer cents, net of VAT: `--price-cents 8500` means
85.00 before VAT, so 100.30 including 18% VAT.

```bash
# Seed a fictional demo salon and look around
salondesk --db salon.db demo
salondesk --db salon.db dashboard
salondesk --db salon.db clients
salondesk --db salon.db arrears

# Or start empty and build your own salon
salondesk --db mysalon.db add-client --name "Fictional Client" --phone "050-0000001"
salondesk --db mysalon.db add-stylist --name "Fictional Stylist" --commission-bp 3000
salondesk --db mysalon.db add-service --name "Haircut" --duration-min 45 --price-cents 8500
salondesk --db mysalon.db add-station --name "Chair 1"
salondesk --db mysalon.db book --client 1 --stylist 1 --service 1 --station 1 --start 2027-01-05T10:00
salondesk --db mysalon.db appointments --from 2027-01-05 --to 2027-01-05
salondesk --db mysalon.db complete 1
salondesk --db mysalon.db charges --client 1
salondesk --db mysalon.db pay 1 --amount-cents 10030 --method card
salondesk --db mysalon.db statement 1
```

Run the local web dashboard:

```bash
# This computer only (default):
salondesk --db salon.db serve

# On the salon network - set your own token first:
export SALONDESK_TOKEN="replace-with-a-long-random-token"
salondesk --db salon.db serve --host 0.0.0.0 --port 8765
```

Then open `http://127.0.0.1:8765/` (or the machine's LAN address)
and paste the token into the sign-in form (it is sent by POST,
never in the URL). A token you set yourself must be at least 16
characters. If `SALONDESK_TOKEN` is not set, the
server generates a random token and prints it at startup - fine
for loopback use, but set your own long random token before
binding beyond this computer. On Windows PowerShell, set it with
`$env:SALONDESK_TOKEN = "your-long-random-token"`.

Back up and restore:

```bash
salondesk --db salon.db snapshot-export --out salon-backup.json
salondesk --db restored.db snapshot-import salon-backup.json
salondesk --db salon.db export clients --out clients.csv
```

## CLI reference

Global option: `--db PATH` (database file), placed before the
subcommand. Run `salondesk <command> --help` for the exact flags of
any command. Money flags are integer cents, net of VAT unless the
flag says otherwise; payment and gift-card amounts are gross amounts
actually paid or redeemed.

| Command | Purpose |
|---|---|
| `demo` | Seed fictional demo data (idempotent) |
| `dashboard` | Salon summary: counts, today, arrears, low stock |
| `add-client` | Add a client (name, phone, email, notes) |
| `clients` | List or search clients |
| `add-stylist` | Add a stylist with a commission rate |
| `stylists` | List stylists |
| `add-service` | Add a service (duration, price in cents) |
| `services` | List services |
| `add-station` | Add a chair or station |
| `stations` | List stations |
| `book` | Book an appointment (conflict-checked) |
| `appointments` | List appointments by date, stylist, or status |
| `reschedule` | Move an appointment (conflict-checked again) |
| `cancel` | Cancel a scheduled appointment |
| `no-show` | Mark a no-show, optionally charging a fee |
| `complete` | Complete an appointment; charge or package session |
| `buy-package` | Sell a prepaid session package to a client |
| `packages` | List packages and remaining sessions |
| `add-product` | Add a retail product with stock |
| `products` | List products and stock levels |
| `adjust-stock` | Adjust stock by a delta (reason logged) |
| `sell` | Sell a product to a client (stock and charge) |
| `charge` | Add a manual charge to a client |
| `charges` | List charges, optionally per client or status |
| `pay` | Record a payment against a charge (no overpay) |
| `void-charge` | Void a charge with no payments |
| `waitlist-add` | Add a client to the waitlist |
| `waitlist` | List waitlist entries |
| `gift-card-issue` | Issue a gift card with a code and balance |
| `gift-card-redeem` | Redeem a gift card against a charge |
| `add-expense` | Record a business expense |
| `expenses` | List expenses, optionally by month |
| `schedule` | One day's schedule, optionally per stylist |
| `arrears` | Clients with outstanding balances |
| `commissions` | Per-stylist commissions for a date range |
| `revenue` | Monthly charged, cash paid, expenses, net cash |
| `statement` | One client's charges, payments, and balance |
| `low-stock` | Products at or below reorder level |
| `export` | Export one table as CSV (`export clients --out clients.csv`) |
| `import` | Import a CSV file into one table (all-or-nothing) |
| `snapshot-export` | Export the whole database as one JSON file |
| `snapshot-import` | Replace all data from a JSON snapshot (all-or-nothing) |
| `serve` | Run the local web dashboard (token auth) |

## Documentation

- [Product requirements](docs/PRD.md) - problem, users, scope.
- [Specification](docs/SPEC.md) - entities, invariants, CLI surface.
- [Architecture](docs/ARCHITECTURE.md) - modules and data flow.
- [Security](docs/SECURITY.md) - token auth, CSRF, safe operation.
- [User guide](docs/USER_GUIDE.md) - day-to-day walkthrough.
- [Kickoff meeting](docs/MEETING.md) - design decisions and risks.

## Data and privacy

- All data lives in one SQLite file on your machine. There is no
  telemetry and no network call in the CLI; the web server only
  listens where you tell it to.
- Demo data is fictional. Do not enter real client data into a demo
  database you share with anyone.
- CSV and snapshot exports contain whatever you export, including
  client contact details. Store and share exports accordingly, and
  keep backups somewhere only you can read.
- SalonDesk Pro records payments; it does not process card payments,
  send messages, or file taxes. You remain responsible for your own
  tax, privacy, and consumer-law duties.

## License

SalonDesk Pro is licensed for use by a single business; see
[LICENSE](LICENSE) for the full terms. In short: install it on your
own machines for your own salon, keep backups, and do not resell or
redistribute the software itself.
