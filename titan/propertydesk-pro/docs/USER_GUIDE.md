# PropertyDesk Pro — User Guide

This guide walks through everyday use from the command line, then
CSV interchange and the web UI. All examples use fictional data.

## Conventions

- `--db PATH` selects the database file (default `propertydesk.db`)
  and comes **before** the subcommand:
  `propertydesk --db rentals.db dashboard`.
- Money flags are **integer cents**: `--monthly-rent-cents 120000`
  means 1200.00. There is no currency symbol anywhere; amounts are
  in whatever currency you operate in.
- Dates are `YYYY-MM-DD`; rent periods are `YYYY-MM`.
- Commands that depend on "today" accept `--as-of YYYY-MM-DD`, so
  you can reproduce any past view exactly.
- Output is `key=value` lines; money appears both formatted
  (`monthly_rent=1200.00`) and raw (`monthly_rent_cents=120000`).
- Exit codes: `0` success, `1` domain/file error (message starts
  with `error: ` on stderr), `2` usage error.
- From a source checkout without installing, prefix commands with
  `PYTHONPATH=src python3 -m propertydesk` instead of
  `propertydesk`.

## 1. Create a database and explore the demo

```bash
propertydesk --db rentals.db init
propertydesk --db rentals.db demo
propertydesk --db rentals.db dashboard --as-of 2026-04-15
propertydesk --db rentals.db arrears --as-of 2026-04-15
propertydesk --db rentals.db property-list
```

`demo` seeds fictional, DEMO-prefixed data (2 properties, 4 units,
3 tenants, 3 leases, payments, maintenance, expenses) with fixed
2026 dates. As of the demo date 2026-04-15 exactly one lease is a
month in arrears, so the arrears and dashboard output is
predictable. Demo seeding refuses to run if the database already
has properties — use a throwaway file for exploring, and a fresh
file for real data. `examples/demo-data.json` documents the demo
set.

## 2. Properties and units

```bash
propertydesk --db rentals.db property-add --name "Maple Court" \
    --address "1 Example Street" --city "Example City" \
    --kind residential            # residential | commercial | mixed
propertydesk --db rentals.db property-list [--status active|archived]

propertydesk --db rentals.db unit-add --property-id 1 --label 1A \
    --bedrooms 2 --bathrooms 1 --area-sqm 70 \
    --monthly-rent-cents 120000   # asking rent: 1200.00
propertydesk --db rentals.db unit-list [--property-id 1] \
    [--status vacant|occupied|maintenance]
```

Unit labels must be unique within a property. New units start
`vacant` unless you pass `--status`.

## 3. Tenants

```bash
propertydesk --db rentals.db tenant-add --name "Example Tenant" \
    --email tenant@example.invalid --phone "+1 (555) 010-2030"
propertydesk --db rentals.db tenant-list [--status active|archived]
```

Email and phone are optional; if given they are format-checked.

## 4. Leases

```bash
propertydesk --db rentals.db lease-add --unit-id 1 --tenant-id 1 \
    --start-on 2026-01-01 --end-on 2026-12-31 \
    --monthly-rent-cents 120000 --deposit-cents 240000 \
    --rent-due-day 1
propertydesk --db rentals.db lease-list [--unit-id 1] [--tenant-id 1] \
    [--status draft|active|ended|terminated]
```

By default a new lease is **activated immediately**: the tenant and
property must be active, the unit must not be in maintenance, and no
other active lease on the unit may overlap the term — otherwise the
command fails and nothing is written. The unit becomes `occupied`.

Use `--draft` to prepare a lease without activating it (for example
next year's renewal while the current lease runs); drafts skip the
overlap checks. Activate later with:

```bash
propertydesk --db rentals.db lease-activate 2
```

End a lease when the tenant leaves, or mark it terminated:

```bash
propertydesk --db rentals.db lease-end 1
propertydesk --db rentals.db lease-end 1 --terminated
```

Ending an **active** lease frees the unit back to `vacant` unless
another active lease covers it or the unit is in maintenance.
Ending a **draft** lease never changes the unit status (a draft
never occupied the unit). Vacancy counts units by this stored
status, which activation and ending keep in sync.

Rent is charged as one full monthly amount per period from the
start month to the end month, due on `--rent-due-day` (1–28).
Partial first/last months are **not prorated** — if a lease starts
mid-month, that month is still charged in full; adjust the first
payment or the rent if your agreement says otherwise. Each
charge's due date is clamped into the lease term: a lease starting
on 2026-01-20 with due day 1 has its first (full-month) charge due
on 2026-01-20, not 2026-01-01, and the last charge is never due
after `end_on`. An ended or terminated lease keeps accruing
charges up to its contractual `end_on` — end a lease at the
tenant's actual departure and record any final payment, rather
than relying on the status alone to stop arrears.

## 5. Rent payments, balances, arrears

```bash
propertydesk --db rentals.db payment-add --lease-id 1 \
    --amount-cents 120000 --paid-on 2026-01-01 \
    --method bank --reference "January rent"
propertydesk --db rentals.db payment-list [--lease-id 1] \
    [--period 2026-01]
```

`--method` is one of `bank`, `cash`, `card`, `cheque`, `other`.
`--period` says which rent month the payment covers and defaults to
the month of `--paid-on`; it must fall inside the lease term.
Payments cannot be recorded on draft leases. Overpaying is allowed
and becomes a credit balance.

```bash
propertydesk --db rentals.db balance --lease-id 1 --as-of 2026-02-15
propertydesk --db rentals.db arrears --as-of 2026-02-15
propertydesk --db rentals.db expiring --as-of 2026-02-15 \
    --within-days 60
propertydesk --db rentals.db vacancy
propertydesk --db rentals.db dashboard --as-of 2026-02-15
```

- `balance` shows expected (charges due on/before the date), paid
  (payments made on/before the date), balance, and arrears for one
  lease.
- `arrears` lists every lease that owes money, largest first, with
  unit label and tenant name.
- `expiring` lists active leases ending within the window
  (default 60 days) — your renewal to-do list.
- `vacancy` shows unit counts, vacancy rate, potential rent (sum of
  asking rents), and contracted rent (sum of active lease rents).
- `dashboard` combines counts, vacancy, arrears, expiring,
  maintenance, contracted rent, and deposits held.

## 6. Maintenance

```bash
propertydesk --db rentals.db maintenance-add --unit-id 1 \
    --title "Leaking tap" --description "Kitchen sink" \
    --priority urgent --reported-on 2026-04-10
propertydesk --db rentals.db maintenance-list --open
propertydesk --db rentals.db maintenance-list [--unit-id 1] \
    [--status open|in_progress|resolved|closed]
propertydesk --db rentals.db maintenance-resolve 1 \
    --resolved-on 2026-04-12 --cost-cents 15000 \
    --vendor "Example Plumbing"
```

Priorities: `low`, `normal`, `high`, `urgent`. `--open` lists open
and in-progress requests, urgent first, then oldest. Resolving
records the date, cost, and vendor; the cost feeds the property
P&L. A closed request is final.

## 7. Expenses and profit & loss

```bash
propertydesk --db rentals.db expense-add --property-id 1 \
    --category insurance --amount-cents 60000 \
    --incurred-on 2026-01-10 --vendor "Example Insurer"
propertydesk --db rentals.db expense-add --property-id 1 --unit-id 1 \
    --category repairs --amount-cents 25000 --incurred-on 2026-03-01
propertydesk --db rentals.db pnl --property-id 1 \
    --from 2026-01 --to 2026-03
```

Categories: `tax`, `insurance`, `utilities`, `repairs`,
`management`, `mortgage`, `other`. `--unit-id` is optional; when
given, the unit must belong to the property. `pnl` reports rent
collected (by payment period) minus expenses (by incurred period)
minus resolved maintenance costs (by resolved period) over the
inclusive period range.

## 8. Markdown reports

```bash
propertydesk --db rentals.db report dashboard --as-of 2026-04-15
propertydesk --db rentals.db report arrears --as-of 2026-04-15
propertydesk --db rentals.db report expiring --within-days 90
propertydesk --db rentals.db report vacancy
propertydesk --db rentals.db report maintenance
```

Reports print Markdown to stdout, ready to paste into notes or
redirect to a file (`... > arrears.md`).

## 9. CSV import and export

Entities: `properties`, `units`, `tenants`, `payments`.

```bash
propertydesk --db rentals.db export properties --out properties.csv
propertydesk --db rentals.db export tenants          # to stdout
propertydesk --db rentals.db import tenants tenants.csv
propertydesk --db rentals.db import payments - < payments.csv
```

Exact headers (import requires an exact match):

```
properties: id,name,address,city,kind,status,created_on
units:      id,property_id,label,bedrooms,bathrooms,area_sqm,monthly_rent_cents,status
tenants:    id,name,email,phone,status
payments:   id,lease_id,amount_cents,paid_on,period,method,reference
```

Rules to know:

- Money columns are integer cents, as everywhere else.
- Imported `id` values for properties and tenants are ignored (new
  ids are assigned). `units.property_id` and `payments.lease_id`
  must reference rows that already exist in the database, so import
  properties before units, and create leases before importing
  payments.
- Payments import through the same rules as `payment-add`
  (non-draft lease, period inside the term).
- **Re-importing a payments file does not double the money.** A
  row that exactly duplicates an existing payment (same lease,
  amount, paid date, period, method, and reference) is reported as
  a row error and skipped — this also catches the same row twice
  in one file. If a tenant genuinely made two identical payments,
  enter the second one with `payment-add`, or give the imported
  row a distinct `--reference` value in the file. Properties,
  units, and tenants have **no** duplicate guard (units are
  protected only by the unique label per property), so
  re-importing those files creates duplicate rows — import each
  file once.
- Valid rows import even if other rows fail; each failure is
  reported with its row number and the command exits 1.
- Input is bounded (5 MiB, 10,000 rows).
- Export guards cells that a spreadsheet could interpret as
  formulas (leading `=`, `+`, `-`, `@`, tab, CR) with an
  apostrophe; import removes that guard, so guarded values
  round-trip exactly (subject to the duplicate-payment rule
  above when re-importing into the same database).
- `--out` files are created owner-only (0600) where supported —
  exports contain tenant and payment data, treat them accordingly.

Leases, maintenance requests, and expenses are not part of CSV
scope in this version.

## 10. Web UI

Generate your own token first — never reuse an example value from documentation:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste the generated value in place of `<paste-generated-token-here>` below. The placeholder itself is deliberately not a valid token (the server rejects it), so a copied example can never run with a published credential.

```bash
PROPERTYDESK_TOKEN='<paste-generated-token-here>' \
    propertydesk --db rentals.db serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765`, log in with the token, and use the
dashboard. The token comes from the environment only
(`--token-env VAR` selects a different variable); it is never a
command-line value and never accepted in the URL. On a loopback
bind with no token set, one is generated and printed once to
stderr; on any other host the server refuses to start without a
token. API clients authenticate with
`Authorization: Bearer <token>`; endpoints include
`GET /api/dashboard`, `/api/properties`, `/api/units`,
`/api/tenants`, `/api/leases`, `/api/arrears`, `/api/maintenance`
and `POST` create endpoints for properties, units, tenants,
leases, payments, maintenance, and expenses. Keep the server on
loopback unless you put TLS and a reverse proxy in front of it.
Behind a trusted reverse proxy, set two extra environment
variables: `PROPERTYDESK_ALLOW_ANY_HOST=1` accepts the proxy's
`Host` header (by default only loopback and the bound host are
allowed, which blocks DNS-rebinding), and
`PROPERTYDESK_COOKIE_SECURE=1` marks the session cookie `Secure`
so browsers only send it over HTTPS. Only set
`PROPERTYDESK_ALLOW_ANY_HOST=1` when a trusted proxy is the only
way to reach the server — see `docs/SECURITY.md`.

## 11. Backup and housekeeping

- The whole portfolio is the single `.db` file. Back it up by
  copying it while nothing is using it: stop the web server first
  and make sure no CLI command is running (or use SQLite's online
  backup). The database uses WAL mode, so while it is open there
  may also be `.db-wal` and `.db-shm` sidecar files holding recent
  commits — copying only the `.db` file from a live database can
  miss or corrupt data; either stop everything first, copy all
  three files together, or use the online backup. Keep copies
  somewhere other than the same disk.
- CSV exports are a useful second copy of properties, units,
  tenants, and payments, but they do not include leases,
  maintenance, or expenses — the `.db` copy is the real backup.
- Never commit a real database or export to version control; the
  shipped `.gitignore` already excludes `*.db` and `*.csv`.
