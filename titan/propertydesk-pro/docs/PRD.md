# PropertyDesk Pro — Product Requirements

Version 1.0.0.

## Problem

Small landlords and independent property managers — a handful of
buildings, a few dozen units — typically track leases, rent, and
repairs in spreadsheets or notebooks. The failure modes are
predictable: two tenants promised the same unit, a missed rent
payment nobody notices for months, a lease expiring without warning,
repair costs that never reach the profit calculation, and no quick
answer to "what is vacant and what does it earn?".

Hosted property-management platforms solve this with accounts,
subscriptions, and tenant data on someone else's servers. For a small
portfolio that trade is often not worth it, and the data — tenant
names, contact details, payment history — is exactly the kind of
data an operator may prefer to keep on their own machine.

## Product

PropertyDesk Pro is a local-first rental management tool: one Python
package, standard library only, one SQLite database file. It runs as
a command-line tool and as a token-authenticated local web UI. There
are no accounts, no cloud sync, and no telemetry; backup is copying
one file (with the web server stopped, or via SQLite online
backup, because WAL sidecars may hold recent commits).

## Target users

- Independent landlords with roughly 1–200 units.
- Small property-management businesses that want an offline,
  inspectable system of record.
- Operators who script: every operation is available from the CLI
  with deterministic `--as-of` dates and machine-readable
  `key=value` output, and bulk data moves through CSV.

## Scope (v1.0.0)

### Portfolio structure

- Properties (residential / commercial / mixed; active / archived).
- Units per property: label (unique within the property), bedrooms,
  bathrooms, area in square metres, asking monthly rent, status
  (vacant / occupied / maintenance).
- Tenants: name, optional email and phone, active / archived.

### Leases

- A lease binds one unit to one tenant for a date range, with
  monthly rent, security deposit, and rent due day (1–28, so the due
  date exists in every month).
- Lease states: draft, active, ended, terminated.
- Activation rules: tenant and property must be active; the unit
  must not be in maintenance; no other active lease on the same unit
  may overlap the term (inclusive dates). Activation marks the unit
  occupied; ending/terminating frees the unit unless another active
  lease covers it or it is in maintenance.
- Draft leases skip activation checks, so a future lease can be
  prepared before the current one ends.

### Rent, balances, arrears

- Payments are recorded against a lease with amount, paid date,
  rent period (`YYYY-MM`, defaulting to the month paid), method
  (bank / cash / card / cheque / other), and an optional reference.
  The period must lie within the lease term's periods. Payments on
  draft leases are refused; overpayment is allowed and becomes a
  credit balance.
- Expected rent: one full monthly charge per period from the start
  month to the end month, due on the rent due day clamped into the
  lease term (nothing due before the start or after the end).
  Partial first and last months are not prorated (explicit product
  decision; see `docs/MEETING.md`), and ended/terminated leases
  accrue to the contractual end date.
- Lease balance as of a date: expected (charges due on or before
  the date), paid (payments made on or before the date), balance,
  and arrears.
- Arrears report: every non-draft lease that owes money as of a
  date, largest arrears first, with unit label and tenant name.
- Expiring report: active leases ending within a configurable
  window (default 60 days).

### Operations

- Maintenance requests per unit: title, description, priority
  (low / normal / high / urgent), status flow
  open → in progress → resolved → closed (open → resolved allowed;
  closed is terminal), reported/resolved dates, cost, vendor.
- Expenses per property (optionally per unit): category (tax /
  insurance / utilities / repairs / management / mortgage / other),
  amount, incurred date, vendor, note. A unit-tagged expense must
  belong to the named property.
- Per-property profit and loss over a period range: rent collected
  (by payment period) minus expenses (by incurred period) minus
  resolved maintenance costs (by resolved period).
- Vacancy: unit counts by status, vacancy rate, potential monthly
  rent versus contracted monthly rent.
- Dashboard: counts, vacancy, arrears total/count, expiring count,
  open/urgent maintenance, contracted rent, deposits held.

### Interfaces

- CLI with subcommands for every operation, integer-cents money
  flags, `--as-of` for date-dependent views, Markdown reports, and
  exit codes 0 (success) / 1 (domain or file error) / 2 (usage).
- CSV import/export for properties, units, tenants, and payments,
  with exact headers, row-level error reporting, size/row bounds,
  and spreadsheet formula-injection guards.
- Local web UI: token-authenticated dashboard page and JSON API
  (read endpoints for dashboard/properties/units/tenants/leases/
  arrears/maintenance; create endpoints for properties, units,
  tenants, leases, payments, maintenance, expenses). The token is
  supplied via environment variable only.
- Demo mode: seeds clearly fictional, DEMO-prefixed data with fixed
  2026 dates into an empty database; refuses to seed over existing
  data.

## Non-goals (v1.0.0)

- No online rent collection, payment processing, or bank feeds.
- No tenant-facing portal, messaging, or document storage.
- No multi-user accounts or roles; the web token is a single
  operator credential.
- No tax reporting, accounting exports beyond CSV, or jurisdiction
  specific compliance logic.
- No proration, late fees, rent escalation schedules, or
  multi-currency support (amounts are unitless integer cents; the
  operator's currency is implied).
- No cloud hosting, sync, or mobile app.

## Data and correctness requirements

- Money is integer cents everywhere, bounded, never floats; display
  formatting happens only at the edge and assumes no currency
  symbol.
- Dates are validated ISO calendar dates (years 2000–2100); periods
  are validated `YYYY-MM`.
- All validation failures raise typed errors with operator-readable
  messages; no stack traces for user errors, no raw database errors
  leaking to the interface.
- Writes are transactional; the database enforces foreign keys and
  the per-property unit-label uniqueness.
- Stored text is length-bounded and control characters are rejected,
  so reports and terminal output cannot be forged by stored content.

## Success criteria

- An operator can go from an empty database to a leased unit with a
  recorded payment and a correct arrears view using only the README
  quick start.
- Overlapping active leases on one unit are impossible through any
  interface (CLI, CSV, web).
- Arrears, balance, vacancy, and P&L figures are reproducible for
  any `--as-of` date and covered by automated tests.
- The full test suite passes on Python 3.11 and 3.12 with no
  third-party installs.
