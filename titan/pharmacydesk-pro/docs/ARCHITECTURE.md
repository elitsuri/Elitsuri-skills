# PharmacyDesk Pro - Architecture

## 1. Principles

- **Local-first.** One process, one SQLite file, no network dependency.
- **Standard library only.** Python 3.11+; nothing to install beyond
  Python itself.
- **Integer cents.** Money is never a float. Decimal strings enter at
  the boundary and are parsed to cents immediately.
- **Atomic mutations.** Every write runs inside a transaction; a
  failed operation leaves no partial state.
- **Void, never delete.** Sales, payments, and recalls keep their
  history; stock changes always write a movement row.
- **FEFO always.** Sellable stock is allocated earliest-expiry first.

## 2. Package layout

```text
src/pharmacydesk/
  __init__.py    package metadata
  __main__.py    python -m pharmacydesk entry point
  errors.py      PharmacyDeskError, ValidationError, NotFoundError,
                 ConflictError
  domain.py      pure validation and money/date helpers (no database)
  store.py       SQLite connection, schema, transactions
  services.py    PharmacyService: all business rules and mutations
  reports.py     Reports: read-only aggregations
  io_csv.py      CSV export/import for every table
  cli.py         argparse command line interface
  web.py         stdlib http.server local web interface
tests/           unittest suites per module
examples/        fictional demo data
docs/            PRD, architecture, user guide, security, meeting,
                 build report, and the interface specification
```

The console script is `pharmacydesk` (`pharmacydesk.cli:main`).
Configuration comes from `--db`, the `PHARMACYDESK_DB` and
`PHARMACYDESK_TOKEN` environment variables, and the `settings` table
(pharmacy name, currency, tax basis points, expiry warning days).
The default web port is 8771.

## 3. Layers

### 3.1 domain.py - pure rules
Constants for every status and category vocabulary, plus pure
functions: money parsing/formatting (`parse_money_to_cents`,
`format_cents`, `percent_of_cents` with round-half-up), strict ISO
date validation, text/email/int/bool/choice validators, date
arithmetic, and `expiry_state`. Expiry semantics are deliberate: a
batch expiring **on** a date is sellable that day (`expiry >= on_date`
is sellable; `expiry < on_date` is expired). Money parsing accepts
strings only, at most two decimals, and rejects booleans, floats,
thousands separators, and exponent notation; amounts are capped at
`MAX_CENTS = 10**12`.

### 3.2 store.py - persistence
`Store` wraps a `sqlite3` connection with `isolation_level=None`
(explicit transaction control), row factory, `check_same_thread=False`,
and a re-entrant lock so the threaded web server can share one store.
`transaction()` issues `BEGIN IMMEDIATE` at the outermost level and
savepoints when nested, rolling back on any exception. Foreign keys
are on; file databases use WAL. Schema version 2 defines settings,
suppliers, products, batches, customers, prescriptions and items,
sales and items, payments, purchase orders and items, stock
movements, recalls, and stock counts and items, with indexes on
foreign keys and the hot query paths (batches by product/expiry/status,
sales by date/status, prescriptions by customer/status, movements by
product/date). Uniqueness is enforced in the schema where it matters:
product SKU (case-insensitive), batch product+lot+expiry, purchase
order item per product, count item per batch, prescription item per
product. New databases also CHECK that category-derived safety flags
are consistent. Opening an older database additively migrates the
refill-cycle columns (`prescription_items.refill_cycle`,
`sale_items.rx_cycle`).

### 3.3 services.py - business logic
`PharmacyService` is the only writer. Every mutating method runs in
`store.transaction()` and returns plain dicts. Money inputs are
decimal strings; quantities are ints. Key flows:

- **FEFO allocation** selects sellable batches (status `active`,
  expiry on or after the sale date, received on or before it)
  ordered by expiry, then id. Expired, quarantined, recalled, and
  not-yet-received batches are never allocated. Sale, refill, and
  payment dates are bounded to +1/-366 days around today.
- **Sale creation** merges duplicate lines, checks product activity,
  prescription requirements (ownership, status, validity window,
  product membership, remaining quantity), the controlled-substance
  customer requirement, and the allergy guard (whole-word match
  ignoring case, diacritics, and zero-width characters). Every
  product named on a prescription is limited by remaining quantity,
  batches in a draft stock count cannot be sold, and line/subtotal/
  tax/total cents are capped. It then deducts batches, writes sale
  items per batch and stock movements (`sale`, or `dispense` with a
  prescription), updates prescription dispensed quantities and status,
  computes tax on the taxable subtotal, and optionally records a
  payment capped at the total. Insufficient stock raises
  `ConflictError` and the whole sale rolls back.
- **Voiding** a sale restores quantities only to batches still active
  and unexpired on the void date; anything else is written off with an
  adjustment movement and reason. Prescription dispensed quantities
  are decremented (floor zero) only for the current refill cycle
  (the sale item's `rx_cycle` snapshot), so voiding a pre-refill
  sale cannot steal quantity from the new cycle; status is
  recomputed unless cancelled or expired. Payments stay in place, so a
  voided sale's balance is the negative of its non-voided payments -
  the refund owed.
- **Refills** require dispensed status, remaining refills, and a
  refill date not after `valid_until`; refilled items reset
  dispensed quantity to zero and advance `refill_cycle`, items
  without refills stay dispensed, and status becomes active or
  partially dispensed.
- **Purchasing** moves orders draft -> ordered -> partially received ->
  received; receiving creates or merges batches with the order's
  supplier and unit cost.
- **Recalls** move a batch to `recalled` permanently, capture the
  affected quantity, and reject duplicate open recalls.
- **Stock counts** snapshot expected quantities (one draft at a
  time) and freeze counted batches for sales, receipts, adjustments,
  and void returns until completion, then apply counted quantities
  with `count` movements for non-zero variances. Stock cannot be
  added to quarantined or recalled batches by any path.
- **Demo seed** populates a fictional pharmacy only on an empty
  database, with dates relative to today so the expiry demonstration
  always works.

### 3.4 reports.py - read models
`Reports` is read-only and returns dicts/lists: dashboard aggregates,
low stock with suggested order quantities, expiry exposure with value,
sales by category and top products, arrears with age in days,
prescription status/expiring/refillable lists, supplier totals, and
movement totals. Inventory value uses batch cost, falling back to
product cost when batch cost is zero. All money keys end in
`_cents`; there are no bare-name money aliases.

### 3.5 io_csv.py - data exchange
Export and import cover all sixteen tables. Export prefixes cells
starting with `=`, `+`, `-`, `@`, tab, carriage return, or `|`
(including after leading spaces/BOM) with a single quote to
neutralize spreadsheet formula injection, while negative numbers
stay numeric. Import requires the header to match the table
columns (`id`/`created_at`/cycle columns optional), validates
types, enums, dates, and foreign keys, rejects duplicate unique
keys, enforces category flags, batch on-hand <= received, payments
<= sale total, and unique prescription products, marks batches
recalled for imported open recalls, collects row errors into one
`ValidationError`, and applies all-or-nothing in a single
transaction. Caps: 100,000 rows and 10 MB.
Importing sales does not deduct stock; it is a migration path, and
that is documented for operators.

### 3.6 cli.py - command line
`main(argv=None) -> int`. The global `--db` option precedes the
subcommand. Command groups: `init`, `demo`, `dashboard`, `settings`,
`supplier`, `product`, `batch`, `customer`, `prescription`, `sale`,
`payment`, `po`, `recall`, `count`, `adjust`, `report`, `export`,
`import`, `serve`. Item syntax: `--item PRODUCT_ID:QTY` for sales,
`--item PRODUCT_ID:QTY:REFILLS` for prescriptions,
`--item PRODUCT_ID:QTY:COST` for purchase orders. Money fields print
as raw cents plus the formatted amount (`total_cents: 2000
(20.00)`). Export refuses to overwrite without `--force` and never
overwrites the database; import files are size-checked before
reading. Domain and database errors print `Error: ...` to stderr
and return exit code 1 - no tracebacks.

### 3.7 web.py - local web interface
`make_server` / `serve` build a `ThreadingHTTPServer`. Pages:
dashboard (`/`), `/products`, `/batches`, `/prescriptions`, `/sales`,
`/reports`. POST forms (CSRF-protected): add product, receive batch,
add customer, create single-item sale, add payment, quarantine batch.
Successful POSTs answer 303 redirects. Security is covered in
[SECURITY.md](SECURITY.md): token cookie or Bearer header,
constant-time comparison, CSRF on form posts, Host allowlist, strict
headers, HTML escaping everywhere, 1 MB body cap, no stack traces,
refusal to bind non-localhost without a token of at least 16
characters, and a 303 token-stripping redirect with a 12-hour
cookie after query-token login.

## 4. Error model

All expected failures raise subclasses of `PharmacyDeskError`:
`ValidationError` for malformed input, `NotFoundError` for missing
records, and `ConflictError` for state conflicts (duplicate SKU,
insufficient stock, allergy match, invalid lifecycle transition).
Interfaces translate these into clean messages; unexpected exceptions
are bugs, not user errors.

## 5. Testing

Each module has a `unittest` suite under `tests/`, runnable with both
`pytest` and `python -m unittest discover`. No network access except
loopback web tests. Coverage targets: core 60+ tests, services 80+,
reports/CSV 50+, CLI/web 50+, plus a regression suite for review
fixes (402 tests total at last run, all passing).

## 6. Deployment

- Windows: `install.bat`, `run.bat`, `build-exe.bat` (PyInstaller).
- Any OS: `pip install .` or `PYTHONPATH=src python -m pharmacydesk`.
- Docker: `Dockerfile` runs the web interface; mount a volume for the
  database file.
- CI: GitHub Actions runs the test suite on push and pull request.
