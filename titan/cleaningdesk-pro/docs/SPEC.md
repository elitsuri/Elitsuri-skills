# CleaningDesk Pro - Interface Specification

Local-first management software for small cleaning-services companies.
Python 3.11+ standard library only. SQLite. All money is integer cents.
All documentation and code comments are English only. Fictional demo data
only; no personal data anywhere.

Package layout (src layout, package name `cleaningdesk`):

- `src/cleaningdesk/errors.py` - exception hierarchy
- `src/cleaningdesk/domain.py` - validators and pure helpers
- `src/cleaningdesk/store.py` - SQLite store
- `src/cleaningdesk/services.py` - business logic
- `src/cleaningdesk/reports.py` - reports (plain dicts/lists)
- `src/cleaningdesk/io_csv.py` - CSV export/import
- `src/cleaningdesk/cli.py` - argparse CLI, `main(argv=None) -> int`
- `src/cleaningdesk/web.py` - local web dashboard
- `src/cleaningdesk/__init__.py`, `__main__.py`

## Errors (errors.py)

`CleaningDeskError(Exception)` base; subclasses `ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`, `AuthError`, and
`LockedError(StateError)` for database lock contention.

## Domain (domain.py)

- `parse_money(value) -> int` cents. Accepts int (already cents? NO -
  int means whole currency units), float via Decimal(str(value)), and
  strings like "12", "12.3", "12.34". Rejects bool, negatives, more
  than 2 decimal places, thousands separators, scientific notation,
  empty/non-numeric, non-ASCII digits, and amounts over
  `MAX_MONEY_CENTS` (10**15) cents. Raises ValidationError (also for
  absurd magnitudes such as 5000-digit strings - never ValueError).
- `format_money(cents: int) -> str` e.g. 1234 -> "12.34", 5 -> "0.05".
- `parse_date(value) -> str` ISO YYYY-MM-DD, validates real calendar
  date, accepts date objects. `parse_time(value) -> str` "HH:MM"
  00:00-23:59. `time_to_minutes("HH:MM") -> int`,
  `minutes_to_time(int) -> str` (may exceed 23:59? cap at 24:00 only
  for end times; reject > 1440).
- `require_text(value, field, max_len=500) -> str` stripped, non-empty.
- `optional_text(value, max_len=1000) -> str` None -> "".
- `validate_email(value) -> str` "" allowed, else basic shape check.
- `validate_phone(value) -> str` "" allowed, else digits/+/- /space/()
  length 5..30.
- `require_int(value, field, minimum=None, maximum=None) -> int`
  rejects bool, non-integral floats, and strings that are not plain
  ASCII ints. Magnitudes are capped at `MAX_ABS_INT` (10**15) on any
  side the caller did not bound explicitly; row ids pass
  `maximum=MAX_ID` (2**63-1). All domain regexes use `[0-9]`, never
  `\d`, so Unicode digits are rejected.
- `overlaps(start_a, dur_a, start_b, dur_b) -> bool` half-open overlap
  in minutes.
- `vat_cents(net_cents, tax_rate_bp) -> int` round-half-up integer math:
  (net * bp + 5000) // 10000.
- Constants: `JOB_STATUSES = ("scheduled","in_progress","completed",
  "cancelled","no_access")`, `CHARGE_STATUSES = ("open","partial",
  "paid","void")`, `PAYMENT_METHODS = ("cash","card","transfer",
  "check","other")`, `ISSUE_SEVERITIES = ("low","medium","high")`,
  `ISSUE_STATUSES = ("open","resolved")`,
  `DEFAULT_TAX_RATE_BP = 1800`.

## Store (store.py)

`class Store:` `__init__(self, path, busy_timeout_ms=5000)` path may
be ":memory:". Creates schema if absent (new file chmod 600, best
effort); when the schema already exists, opening performs no writes
and needs no write lock. A non-SQLite file, or a foreign SQLite
database (user tables exist but the CleaningDesk schema does not),
is refused with ValidationError; a new/empty file auto-initialises.
Lock contention past `busy_timeout` raises LockedError. Enables
foreign keys, WAL for file DBs.
Methods:

- `transaction()` context manager: BEGIN IMMEDIATE, nested via
  SAVEPOINT, commit/rollback correctly.
- `execute(sql, params=()) -> cursor`, `one(sql, params=()) -> dict|None`,
  `all(sql, params=()) -> list[dict]`, `insert(table, fields: dict) -> int`
  (validates table/column names against schema whitelist),
  `update(table, row_id, fields: dict) -> None` (whitelist, sets
  updated_at when the table has it).
- `get_setting(key, default=None)`, `set_setting(key, value)`.
- `close()`, context manager protocol.
- `TABLES: dict[str, list[str]]` ordered table -> column names, used by
  CSV layer. Exported at module level.

Tables (all have `id INTEGER PRIMARY KEY`, `created_at TEXT`,
`updated_at TEXT` except settings and supply_movements which have
created_at only; settings is key/value):

- settings(key TEXT PRIMARY KEY, value TEXT)
- clients(name, email, phone, address, notes, active INTEGER 1)
- sites(client_id FK clients, name, address, area_sqm INTEGER,
  access_notes, active)
- cleaners(name, phone, email, hourly_rate_cents INTEGER, active,
  max_daily_minutes INTEGER default 600)
- plans(site_id FK sites, name, frequency_days INTEGER >=1,
  start_date, end_date nullable, start_time, duration_minutes,
  price_cents, checklist TEXT JSON list of labels, active)
- jobs(plan_id FK plans nullable, site_id FK sites,
  cleaner_id FK cleaners nullable, scheduled_date, start_time,
  duration_minutes, status, price_cents, notes, completed_at nullable)
  UNIQUE(plan_id, scheduled_date, start_time) where plan_id not null
  (partial unique index).
- job_checklist(job_id FK jobs, label, done INTEGER 0, done_at nullable,
  sort_order INTEGER)
- supplies(name UNIQUE, unit, stock_qty INTEGER, reorder_level INTEGER,
  unit_cost_cents INTEGER, active)
- supply_movements(supply_id FK supplies, job_id FK jobs nullable,
  delta INTEGER, reason)
- inspections(job_id FK jobs, inspector, score INTEGER 0..100, notes)
- charges(client_id FK clients, job_id FK jobs nullable,
  description, net_cents, discount_cents, tax_rate_bp, total_cents,
  status, issued_date, due_date) - partial unique index: one non-void
  charge per job.
- payments(charge_id FK charges, amount_cents, method, paid_date,
  reference)
- issues(site_id FK sites, job_id FK jobs nullable, severity,
  description, status, resolved_at nullable)

CHECK constraints mirror enums and non-negative money/quantities.
Seed settings: tax_rate_bp=1800, currency=ILS, company_name=
"CleaningDesk Demo Co", payment_terms_days=30.

Timestamps: UTC ISO seconds via a `now_iso()` helper in store.py.

## Services (services.py)

All functions take `store` first, validate via domain, run writes in
`store.transaction()`, return plain dicts (row dicts) or lists.
Raise the domain errors; never leak sqlite exceptions for expected
business failures.

Clients/sites/cleaners:
- `add_client(store, name, email="", phone="", address="", notes="")`
- `update_client(store, client_id, **fields)` whitelisted fields;
  `set_client_active(store, client_id, active: bool)`
- `get_client`, `list_clients(store, active_only=False, search="")`
- `add_site(store, client_id, name, address="", area_sqm=0,
  access_notes="")`, `update_site`, `set_site_active`, `get_site`,
  `list_sites(store, client_id=None, active_only=False)`
- `add_cleaner(store, name, phone="", email="", hourly_rate="0",
  max_daily_minutes=600)` hourly_rate is money-parsed.
  `update_cleaner` (hourly_rate money-parsed if present),
  `set_cleaner_active`, `get_cleaner`, `list_cleaners(active_only=False)`

Plans/jobs:
- `add_plan(store, site_id, name, frequency_days, start_date,
  start_time, duration_minutes, price, checklist=None, end_date=None)`
  price money-parsed; checklist list of non-empty labels (max 50).
- `set_plan_active`, `get_plan`, `list_plans(site_id=None, active_only=False)`
- `generate_jobs(store, plan_id, from_date, to_date) -> dict`
  {"created": n, "skipped_existing": n, "job_ids": [...]}. Occurrences:
  start_date + k*frequency_days within [max(from,start), min(to,end)].
  Idempotent. Each created job copies price/duration/start_time and
  gets checklist rows from the plan. Inactive plan -> StateError.
  Range longer than 366 days -> ValidationError.
- `add_job(store, site_id, scheduled_date, start_time,
  duration_minutes, price, cleaner_id=None, notes="",
  checklist=None) -> job dict`. Conflict rules below.
- `assign_cleaner(store, job_id, cleaner_id)` (None unassigns).
  Only for scheduled/in_progress jobs.
  `reschedule_job(store, job_id, scheduled_date, start_time,
  duration_minutes=None)` only scheduled jobs; re-checks conflicts,
  including a cancelled occurrence of the same plan (ConflictError,
  never a raw IntegrityError).
- `start_job`, `complete_job(store, job_id, force=False)` - completing
  with undone checklist items raises StateError unless force=True;
  sets completed_at. `cancel_job`, `mark_no_access`. Terminal states
  (completed/cancelled/no_access) cannot transition further.
- `get_job` (includes "checklist" list), `list_jobs(store, date_from=None,
  date_to=None, cleaner_id=None, site_id=None, status=None)`
- `set_checklist_item(store, item_id, done: bool)`

Conflict rules (checked inside the write transaction): a cleaner may
not have two non-cancelled jobs overlapping (half-open) on the same
date; a site may not have two non-cancelled jobs overlapping on the
same date; assigning a cleaner whose total assigned minutes that date
(excluding cancelled) would exceed max_daily_minutes -> ConflictError.
Inactive cleaner/site/client cannot receive new jobs/plans.

Supplies:
- `add_supply(store, name, unit="pcs", stock_qty=0, reorder_level=0,
  unit_cost="0")`, `update_supply`, `get_supply`, `list_supplies(
  active_only=False)`, `low_stock(store) -> list` (stock <= reorder).
- `adjust_stock(store, supply_id, delta, reason, job_id=None)` stock
  never goes negative (ConflictError); writes a movement row.
- `consume_supply(store, job_id, supply_id, qty)` qty>0, job must exist
  and not be cancelled; decrements + movement linked to job.

Inspections/issues:
- `add_inspection(store, job_id, inspector, score, notes="")` job must
  be completed; score int 0..100. `list_inspections(job_id=None)`.
- `add_issue(store, site_id, description, severity="medium",
  job_id=None)`, `resolve_issue(store, issue_id)`,
  `list_issues(status=None, site_id=None)`.

Billing:
- `create_charge(store, client_id, description, net, discount="0",
  tax_rate_bp=None, issued_date=None, due_date=None, job_id=None)`.
  net/discount money-parsed; discount <= net; tax defaults to setting;
  total = (net-discount) + vat(net-discount). due defaults to
  issued + payment_terms_days (the setting is clamped to 0..3650,
  falling back to 30 when out of range). If job_id given: job must be completed,
  its site's client must match client_id, and no other non-void charge
  for that job (ConflictError). issued_date defaults to today (UTC).
- `bill_job(store, job_id, issued_date=None)` creates charge from job
  price for the site's client.
- `void_charge(store, charge_id)` only if no payments exist.
- `record_payment(store, charge_id, amount, method="transfer",
  paid_date=None, reference="")` amount>0, cannot exceed outstanding
  total; updates charge status open->partial->paid. Void charge ->
  StateError.
- `get_charge` (includes "paid_cents", "outstanding_cents",
  "payments"), `list_charges(client_id=None, status=None)`.

Demo:
- `seed_demo(store) -> dict` counts. Fictional data, dates relative to
  today: 3 clients, 4 sites, 3 cleaners, 3 plans, generated jobs past
  and future, some completed+billed+paid, supplies, an inspection, an
  open issue. Idempotent-ish: if clients already exist, raise
  StateError("demo data already present").

## Reports (reports.py)

Pure reads returning JSON-serializable dicts; money stays cents ints,
plus formatted strings where noted with `_fmt` suffix is NOT required -
keep cents only, CLI/web format.

- `dashboard(store, today=None) -> dict`: counts (clients, sites,
  cleaners, jobs_today, jobs_next_7_days, unassigned_next_7_days,
  open_issues, low_stock_count), money (outstanding_cents,
  overdue_cents, revenue_this_month_cents = payments received this
  month, billed_this_month_cents), completion_rate_30d (float|None),
  avg_inspection_score_90d (float|None).
- `schedule(store, date_from, date_to) -> list[job dicts]` enriched
  with site_name, client_name, cleaner_name.
- `cleaner_workload(store, date_from, date_to) -> list` per cleaner:
  jobs, minutes, completed, utilization vs max_daily_minutes*days.
- `revenue_by_month(store, months=12, today=None) -> list` of
  {month "YYYY-MM", billed_cents, collected_cents} oldest first,
  zero-filled.
- `arrears(store, today=None) -> dict`: buckets current/1_30/31_60/
  61_90/over_90 by days past due (outstanding only), each
  {count, outstanding_cents}, plus "charges" list with days_overdue.
- `site_profitability(store, date_from, date_to) -> list` per site:
  completed_jobs, revenue_cents (net of VAT: net_cents -
  discount_cents over non-void charges for completed jobs in range;
  never the VAT-inclusive total), labor_cost_cents (completed job
  minutes * cleaner hourly rate / 60, integer round-half-up per job;
  unassigned = 0), supply_cost_cents (consumed qty * unit cost),
  profit_cents.
- `quality(store, date_from, date_to) -> dict`: inspections count,
  avg score, per-cleaner avg, per-site avg, low scores (<70) list.
- `client_statement(store, client_id) -> dict`: client, charges with
  paid/outstanding, totals.

## CSV (io_csv.py)

- `export_csv(store, table) -> str`, `export_all(store) -> dict[str,str]`
- `import_csv(store, table, text) -> int` rows imported. Atomic: any
  bad row rolls back everything. Validates header exactly matches
  TABLES[table], types per column (ints parsed strictly and bounded:
  ids within int64, other ints within 10**15), foreign keys exist
  (rely on FK constraint but convert to ValidationError), and
  semantics: real calendar dates, valid HH:MM times, plan checklist
  JSON is a list of at most 50 non-empty strings, charge total equals
  (net-discount) + VAT, and charge status agrees with payments (paid
  sum <= total; paid/partial/open/void exactly as services maintain
  them; payments only on non-void charges). Single-table import
  checks the imported rows plus every charge it touches; snapshot
  import checks the whole database. Import into a table replaces
  nothing; it inserts with explicit ids.
  Formula-injection guard: export prefixes a single quote to string
  cells a spreadsheet could read as a formula - starting with =, +,
  -, @, |, %, tab or CR, including after leading spaces/tabs; import
  strips exactly one leading quote from such cells. Round-trip must
  be byte-identical for values.
- `export_snapshot(store) -> dict[str,str]`, `import_snapshot(store,
  data: dict) -> dict[str,int]` imports in FK-safe order into an empty
  database (raise StateError if any table non-empty, settings excepted:
  settings rows are upserted).

## CLI (cli.py)

Global `--db PATH` before subcommand (default env CLEANINGDESK_DB or
"cleaningdesk.db"). Subcommands (at least): init, demo, client-add,
client-list, site-add, site-list, cleaner-add, cleaner-list, plan-add,
plan-list, generate, job-add, job-list, job-show, job-assign,
job-start, job-complete, job-cancel, job-no-access, checklist-done,
supply-add, supply-list, supply-adjust, supply-consume, low-stock,
inspect-add, issue-add, issue-list, issue-resolve, bill-job,
charge-add, charge-list, charge-show, charge-void, pay, dashboard,
schedule, workload, revenue, arrears, profitability, quality,
statement, export, import, serve. Export/import forms: positional
`export TABLE` / `import TABLE FILE`, or `export --table T --out F`
/ `import --table T --in F`, or snapshot `export --all --dir D` /
`import --all --dir D` (13 CSVs; restore requires an empty database
and fails cleanly otherwise). Export overwriting an existing file
requires `--force`. `--checklist` splits on commas and is repeatable.
`--db` may appear before or after the subcommand; two different
values are an error. Option abbreviations are disabled
(`allow_abbrev=False`); flags are spelled in full. Human-readable
tables; money via format_money; ANSI/control characters are stripped
from displayed stored text. Errors (domain, database, OS, magnitude)
print "error: ..." to stderr and exit 1, never a traceback; success
exit 0. `serve` starts web.

## Web (web.py)

`make_server(store_or_path, host="127.0.0.1", port=8765, token=None)`
and `serve(...)`. Standard library http.server, ThreadingHTTPServer.
Auth: token from arg or env CLEANINGDESK_TOKEN (configured tokens
must be at least 16 characters); if none set, generate one and print
it (serve only). Failed logins are rate-limited per client IP (5
failures in 5 minutes locks login for 60 seconds, HTTP 429).
Binding a non-loopback host warns on stderr. Secret comparisons use
UTF-8 bytes so non-ASCII input cannot crash them. Requests need
cookie `cd_token`
(HttpOnly, SameSite=Strict) set via POST /login with the token, or
`Authorization: Bearer <token>`. Unauthenticated -> login page (GET /)
or 401. Host header allowlist: localhost/127.0.0.1/[::1] (+ optional
env CLEANINGDESK_ALLOWED_HOSTS comma list, entries parsed with the
same strict grammar; an entry may pin a port); else 403. Host parsing
is strict: `^(localhost|127\.0\.0\.1|\[::1\])(:[0-9]+)?$` for the
built-in names, no whitespace/underscores/userinfo/trailing dots.
CSRF: POST forms
require a per-session csrf field derived from token (HMAC) - implement
simple: hidden field value = hmac_sha256(token, "csrf") hex; check on
every POST except /login. Security headers: X-Content-Type-Options
nosniff, X-Frame-Options DENY, Referrer-Policy no-referrer,
Content-Security-Policy default-src 'self'; style-src 'unsafe-inline'.
Request body cap 1 MiB (413). Chunked/Transfer-Encoding bodies are
rejected (400, connection closed); duplicate Content-Length is
rejected; any response sent without consuming the request body
closes the connection (no keep-alive desync). Unsupported methods
(OPTIONS/TRACE/PUT/...) return 405 with security headers. Handler
sockets time out after 30s. Form integers are strict ASCII. Locked
database -> 503, other database failures -> clean 500 page, bad
input -> 400; never a traceback or empty reply. All user data
HTML-escaped.
Pages: / dashboard, /schedule (next 14 days), /clients, /jobs,
/charges, /supplies, /issues. Forms: add client, add job (basic),
complete job, record payment. Keep it functional, not fancy.

## Tests

Each builder writes tests for their modules under tests/ using
unittest, runnable with `python -m unittest discover -s tests` from
repo root with PYTHONPATH=src. Tests must not depend on other
builders' unfinished modules beyond the SPEC contract; use real
modules where they exist. No network, no sleeps.
