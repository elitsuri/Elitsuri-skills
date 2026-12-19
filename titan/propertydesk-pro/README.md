# PropertyDesk Pro

Rental property management for small landlords and property managers —
in a single Python package with **no third-party dependencies**
(Python 3.11+ standard library only) and a single SQLite database
file you own.

Track properties, units, tenants, and leases; record rent payments;
see who is in arrears, which leases expire soon, and how much of the
portfolio is vacant; log maintenance requests and expenses; and get a
per-property profit-and-loss. Use it from the command line or through
a local token-authenticated web UI. Your data never leaves your
machine: there is no account, no cloud sync, and no telemetry.

## Features

- **Properties and units** — residential / commercial / mixed
  properties; units with bedrooms, bathrooms, area, asking rent, and
  status (vacant / occupied / maintenance). Unit labels are unique
  per property.
- **Tenants** — name plus optional email and phone, active/archived.
- **Leases** — start/end dates, monthly rent, security deposit, and
  rent due day (1–28). Activating a lease is refused if another
  active lease on the same unit overlaps the term, if the tenant or
  property is archived, or if the unit is in maintenance; activation
  marks the unit occupied, ending a lease frees it. Draft leases skip
  the activation checks until you activate them.
- **Rent payments, balances, arrears** — payments are recorded
  against a lease and a rent period (`YYYY-MM`, defaulting to the
  month paid). The expected-rent schedule charges the full monthly
  rent for every period from the start month to the end month —
  partial first/last months are **not prorated** (full-month
  charging). Each charge's due date is clamped into the lease
  term, so nothing is due before the lease starts or after it
  ends; an ended/terminated lease keeps accruing charges up to its
  contractual `end_on`, so end a lease at the tenant's actual
  departure and record final payments against it. Balances compare
  rent due on or before a date with payments made on or before it;
  overpayment is allowed and shows as a credit. The arrears list
  shows every lease that owes money, largest first.
- **Expiring leases** — active leases ending within a window
  (default 60 days).
- **Vacancy** — vacant/occupied/maintenance counts by unit
  status (kept in sync by lease activation/ending), vacancy rate,
  potential monthly rent (sum of unit asking rents) versus
  contracted monthly rent (sum of active lease rents).
- **Maintenance requests** — priority (low / normal / high / urgent),
  status flow open → in progress → resolved → closed, resolution
  date, cost, and vendor. Open requests list urgent first.
- **Expenses and P&L** — categorized property expenses (tax,
  insurance, utilities, repairs, management, mortgage, other),
  optionally tied to a unit, and a per-property profit-and-loss over
  a period range: rent collected minus expenses minus resolved
  maintenance costs.
- **Dashboard** — counts, vacancy, arrears total and count, expiring
  count, open/urgent maintenance, contracted rent, deposits held.
- **CSV import/export** — properties, units, tenants, and payments,
  with spreadsheet formula-injection guards and row-level error
  reporting. (Leases, maintenance, and expenses are not in CSV
  scope.)
- **Markdown reports** — dashboard, arrears, expiring, vacancy, and
  maintenance reports.
- **Local web UI** — token-authenticated JSON API plus a dashboard
  page, loopback by default, CSRF protection, strict security
  headers.
- **Demo data** — one command seeds clearly labelled fictional data
  (DEMO-prefixed names, fixed 2026 dates) into an empty database so
  you can explore safely.

All money is **integer cents** — `--monthly-rent-cents 120000` means
1200.00 — never floats, and no currency symbol is assumed. Dates are
`YYYY-MM-DD`; periods are `YYYY-MM`.

## Quick start

No installation is required to try it from a source checkout:

```bash
cd propertydesk-pro
export PYTHONPATH=src

python3 -m propertydesk --db rentals.db init
python3 -m propertydesk --db rentals.db demo   # fictional DEMO data
python3 -m propertydesk --db rentals.db dashboard --as-of 2026-04-15
python3 -m propertydesk --db rentals.db arrears --as-of 2026-04-15
python3 -m propertydesk --db rentals.db property-list
```

Or install the `propertydesk` command:

```bash
pip install .
propertydesk --db rentals.db init
```

Add your own data (money is integer cents, dates are `YYYY-MM-DD`):

```bash
propertydesk --db rentals.db property-add --name "Maple Court" \
    --address "1 Example Street" --city "Example City" \
    --kind residential
propertydesk --db rentals.db unit-add --property-id 1 --label 1A \
    --bedrooms 2 --bathrooms 1 --area-sqm 70 \
    --monthly-rent-cents 120000
propertydesk --db rentals.db tenant-add --name "Example Tenant" \
    --email tenant@example.invalid
propertydesk --db rentals.db lease-add --unit-id 1 --tenant-id 1 \
    --start-on 2026-01-01 --end-on 2026-12-31 \
    --monthly-rent-cents 120000 --deposit-cents 240000 \
    --rent-due-day 1
propertydesk --db rentals.db payment-add --lease-id 1 \
    --amount-cents 120000 --paid-on 2026-01-01 --method bank
propertydesk --db rentals.db balance --lease-id 1 --as-of 2026-02-15
propertydesk --db rentals.db arrears --as-of 2026-02-15
propertydesk --db rentals.db expiring --within-days 60
propertydesk --db rentals.db vacancy
propertydesk --db rentals.db report dashboard
```

`--db` is a global option and comes **before** the subcommand. Run
`propertydesk --help` or `propertydesk <command> --help` for the full
command list. See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for a
complete walkthrough.

Exit codes: `0` success, `1` domain or file error (message on stderr
prefixed `error: `), `2` command-line usage error.

## Web UI

The access token comes from an environment variable only — never
from the command line, where it would leak into shell history and
process listings. Generate your own token first — never reuse an example value from documentation:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste the generated value in place of `<paste-generated-token-here>` below. The placeholder itself is deliberately not a valid token (the server rejects it), so a copied example can never run with a published credential.


```bash
PROPERTYDESK_TOKEN='<paste-generated-token-here>' \
    propertydesk --db rentals.db serve --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765` and log in with the token; login
exchanges it for an HttpOnly, SameSite=Strict session cookie (the
cookie never holds the token itself). API clients can instead send
`Authorization: Bearer <token>`. The token is never accepted in the
URL. Use `--token-env VAR` to read the token from a different
environment variable.

If `PROPERTYDESK_TOKEN` is not set on a loopback bind, a token is
generated and printed once to stderr; a non-loopback bind without
the token refuses to start. Keep the server on loopback, or put TLS
and a reverse proxy in front of it before exposing it to a network.
Behind a trusted reverse proxy, set `PROPERTYDESK_ALLOW_ANY_HOST=1`
(accept the proxy's `Host` header instead of only loopback/bound
hosts) and `PROPERTYDESK_COOKIE_SECURE=1` (mark the session cookie
`Secure` so browsers only send it over HTTPS) — see
[docs/SECURITY.md](docs/SECURITY.md).

## Docker

```bash
docker build -t propertydesk-pro .
docker run --rm -p 127.0.0.1:8765:8765 \
    -e PROPERTYDESK_TOKEN='<paste-generated-token-here>' \
    -v propertydesk-data:/data propertydesk-pro
```

The database lives on the `/data` volume; the container runs as a
non-root user and requires the token because it binds `0.0.0.0`
inside the container.

## CSV import/export

```bash
propertydesk --db rentals.db export properties --out properties.csv
propertydesk --db rentals.db export payments            # to stdout
propertydesk --db rentals.db import tenants tenants.csv
```

Entities: `properties`, `units`, `tenants`, `payments`. Headers must
match exactly; valid rows import even if other rows fail, and each
failed row is reported.

> **Re-importing:** importing the same payments file twice does
> **not** double the money — a payment row that exactly duplicates
> an existing payment (same lease, amount, paid date, period,
> method, and reference) is reported as a row error and skipped.
> Properties, units, and tenants have no such duplicate guard
> (units are protected only by their unique label per property),
> so re-importing those files creates new rows: import each file
> once. Exported files are written owner-only
(0600) where the platform supports it, and cells that could act as
spreadsheet formulas are guarded. See the user guide for the exact
headers and id rules.

## Development

```bash
make test    # full unittest suite, standard library only
make demo    # throwaway demo database + dashboard/arrears
make serve   # web UI on 127.0.0.1:8765
```

Layout: `src/propertydesk/` (domain, store, services, reports,
io_csv, web, cli), `tests/`, `docs/`, `examples/demo-data.json`.
Architecture and security notes live in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/SECURITY.md](docs/SECURITY.md).

Scale note: balances, arrears, and the dashboard are computed from
the schedule and payments on each request (nothing derived is
stored), scanning leases and their payments. That is comfortably
fast for the intended small-landlord portfolios (hundreds to a few
thousand leases); it is not designed for tens of thousands of
leases with long payment histories per lease.

## License

MIT — see [LICENSE](LICENSE).
