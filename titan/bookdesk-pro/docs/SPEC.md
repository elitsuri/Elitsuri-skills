# BookDesk Pro — Specification and Integration Contract

Version: 1.0.0. Python 3.11+, standard library only, SQLite single file.
All documentation, comments, and user-facing strings in English only.
No personal data anywhere; demo data is fictional and labelled as such.

## Product

Appointment booking for service businesses (salons, clinics, repair
shops, studios): services, bookable resources (staff, rooms,
equipment), weekly working hours, date blocks (breaks / time off),
conflict-safe bookings with buffer times, waitlist with automatic
backfill on cancellation, deposit / payment / no-show-fee ledger in
integer cents, utilization and revenue reporting, CSV interchange,
CLI, and a local token-authenticated web UI.

## Conventions

- Money: integer cents, `0 <= cents <= 100_000_000`. No floats for money.
- Times: minutes since midnight, `0..1440`. Dates: ISO `YYYY-MM-DD`,
  validated as real calendar dates, year 2000..2100. Weekday Monday=0.
- IDs: positive integers assigned by SQLite. Names: 1..120 chars after
  stripping. Notes/reasons: at most 500 chars. Email: optional, at most
  254 chars, must contain exactly one `@` with non-empty sides and no
  whitespace/control characters. Phone: optional, at most 32 chars,
  digits and `+()- ` only. All text fields reject C0/C1 control
  characters and bidirectional/format characters (U+202A..U+202E,
  U+2066..U+2069, U+200E, U+200F, U+FEFF); notes/reasons may contain
  newline/tab, which reports and CLI output escape.
- Every public function validates types strictly: `bool` is not an
  `int`; strings are not coerced to numbers.

## Modules and contract

### `errors.py`
`BookDeskError(Exception)`, subclasses `ValidationError`,
`NotFoundError`, `ConflictError`, `StateError`, `AuthError`.

### `domain.py`
Frozen dataclasses, each validating in `__post_init__` and raising
`ValidationError`:
- `Customer(id, name, email="", phone="", notes="", created_at="")`
- `Service(id, name, duration_minutes, price_cents, buffer_minutes=0,
  deposit_cents=0, active=True)`; duration 5..480, buffer 0..120,
  deposit <= price.
- `Resource(id, name, kind="staff", active=True)`;
  kind in {"staff", "room", "equipment"}.
- `WorkingHours(id, resource_id, weekday, start_minute, end_minute)`;
  weekday 0..6, start < end.
- `Block(id, resource_id, date, start_minute, end_minute, reason="")`;
  start < end (a full day is 0..1440).
- `Booking(id, customer_id, service_id, resource_id, date,
  start_minute, end_minute, status="confirmed", price_cents=0,
  deposit_cents=0, notes="", created_at="")`;
  status in {"confirmed", "completed", "cancelled", "no_show"};
  start < end. `occupied_end(buffer)` returns end+buffer capped at 1440.
- `WaitlistEntry(id, customer_id, service_id, resource_id, date,
  earliest_minute, latest_minute, status="waiting", created_at="")`;
  resource_id may be None (any resource); status in
  {"waiting", "offered", "booked", "expired", "cancelled"};
  earliest < latest.
- `LedgerEntry(id, customer_id, booking_id, kind, amount_cents,
  note="", created_at="")`; booking_id may be None; kind in
  {"deposit_paid", "deposit_refunded", "no_show_fee", "payment",
  "refund"}; amount 1..100_000_000.
- `Slot(resource_id, date, start_minute, end_minute)` frozen dataclass.
- Helpers: `validate_date(value) -> str`, `validate_minutes(value,
  field) -> int`, `format_minutes(m) -> "HH:MM"`,
  `parse_time("HH:MM") -> int` (strict, 00:00..24:00, 24:00 only as end),
  `weekday_of(date) -> int`, `overlaps(a_start, a_end, b_start, b_end)
  -> bool` (half-open intervals).

### `store.py`
`Store(path)` — SQLite, foreign keys on, CHECK constraints mirroring
domain rules, parameterized SQL only, WAL, `threading.RLock`,
`transaction()` context manager using `BEGIN IMMEDIATE` with nesting
depth, rollback on exception. `close()`, context-manager protocol.
Methods (returning domain objects; `get_*` raises `NotFoundError`):
- `add_customer(name, email="", phone="", notes="") -> Customer`,
  `get_customer(id)`, `list_customers() -> list[Customer]` (by name, id)
- `add_service(name, duration_minutes, price_cents, buffer_minutes=0,
  deposit_cents=0) -> Service`, `get_service(id)`, `list_services()`,
  `set_service_active(id, active)`
- `add_resource(name, kind="staff") -> Resource`, `get_resource(id)`,
  `list_resources()`, `set_resource_active(id, active)`
- `set_working_hours(resource_id, weekday, start_minute, end_minute)
  -> WorkingHours` (replaces any existing row for that resource+weekday),
  `list_working_hours(resource_id=None)`,
  `working_hours_for(resource_id, weekday) -> WorkingHours | None`
- `add_block(resource_id, date, start_minute, end_minute, reason="")
  -> Block`, `list_blocks(resource_id=None, date=None)`,
  `delete_block(id)`
- `add_booking(customer_id, service_id, resource_id, date,
  start_minute, end_minute, price_cents, deposit_cents, notes="")
  -> Booking`, `get_booking(id)`,
  `list_bookings(date=None, start_date=None, end_date=None,
  resource_id=None, customer_id=None, status=None) -> list[Booking]`
  (ordered by date, start, id), `set_booking_status(id, status)`,
  `update_booking_time(id, resource_id, date, start_minute, end_minute)`
- `add_waitlist(customer_id, service_id, resource_id, date,
  earliest_minute, latest_minute) -> WaitlistEntry`,
  `get_waitlist(id)`, `list_waitlist(date=None, status=None)`,
  `set_waitlist_status(id, status)`
- `add_ledger(customer_id, booking_id, kind, amount_cents, note="")
  -> LedgerEntry`, `list_ledger(customer_id=None, booking_id=None)`
- `counts() -> dict[str, int]` with keys customers, services,
  resources, bookings, waitlist_waiting.

### `services.py`
`BookDeskService(store)`:
- `create_customer(...)`, `create_service(...)`,
  `create_resource(...)`, `set_hours(resource_id, weekday, start, end)`,
  `add_block(...)` — thin validated wrappers over the store.
- `find_slots(service_id, date, resource_id=None, step_minutes=15)
  -> list[Slot]`: for each active resource (or the given one), starts
  on the step grid inside working hours such that
  start+duration+buffer <= closing, no overlap with a block, and no
  overlap with an occupying booking (confirmed/completed) including
  that booking's service buffer after it and the candidate's own
  buffer. Sorted by start, then resource_id. Inactive service raises
  `StateError`. step 5..120.
- `book(customer_id, service_id, resource_id, date, start_minute,
  notes="") -> Booking`: revalidates everything `find_slots` checks
  (exact start need not be on the step grid), plus the same customer
  may not hold two overlapping confirmed bookings on that date
  (`ConflictError`). Snapshots price/deposit from the service.
  Runs in one store transaction so concurrent bookings cannot both win.
- `cancel(booking_id) -> tuple[Booking, Booking | None]`: only from
  confirmed (`StateError` otherwise). After cancelling, promotes the
  earliest-created waiting waitlist entry for the same date and
  service whose resource matches (or is None) and whose
  [earliest, latest] window contains a feasible start at or after the
  freed start; books it (same resource as freed slot when entry
  resource is None), marks the entry booked, returns the new booking.
  Promotion failure (conflict) leaves the entry waiting.
- `complete(booking_id) -> Booking`, `no_show(booking_id,
  fee_cents=None) -> Booking`: only from confirmed. `no_show` charges
  `fee_cents` (default: the booking deposit) as a `no_show_fee` ledger
  entry when > 0, atomically with the status change. An explicit fee
  must not exceed the booking price snapshot (`ValidationError`,
  booking stays confirmed).
- `reschedule(booking_id, date, start_minute, resource_id=None)
  -> Booking`: only confirmed; validates the target exactly like
  `book` (excluding itself from overlap checks), then moves atomically;
  on failure the original booking is unchanged.
- `join_waitlist(customer_id, service_id, date, earliest, latest,
  resource_id=None) -> WaitlistEntry`, `cancel_waitlist(entry_id)`.
- Ledger integrity (enforced in-transaction; violations raise
  `ValidationError` and write nothing):
  - `record_deposit(booking_id, amount_cents=None) -> LedgerEntry`
    (default booking deposit; must be > 0; confirmed/completed only).
    Partial deposits are allowed, but cumulative `deposit_paid` for
    the booking must never exceed its deposit snapshot.
  - `record_payment(customer_id, amount_cents, booking_id=None,
    note="")` — a payment received (overpayment becomes credit).
  - `record_refund(customer_id, amount_cents, booking_id=None,
    note="")` — capped: refunds + deposit refunds for the customer
    must never exceed payments + deposits actually received minus
    amounts already refunded.
  - `record_deposit_refund(booking_id, amount_cents=None, note="")
    -> LedgerEntry` — only for a `cancelled` or `completed` booking
    (`StateError` otherwise; a confirmed booking still holds its
    deposit and a no-show settles via the no-show fee). The default
    amount is the deposit paid for that booking minus deposit
    refunds already recorded for it; an explicit amount must not
    exceed that remainder nor the customer's overall refundable
    total above.
- `customer_balance(customer_id) -> int` cents owed by the customer:
  completed-booking prices + no_show fees - payments - deposits paid
  + deposits refunded + refunds. Confirmed (future) bookings do not
  count until completed.
- `dashboard(today) -> dict`: counts, bookings_today, upcoming_7d,
  revenue_completed_cents (all time), no_show_rate (float 0..1 over
  completed+no_show, 0.0 when none), waitlist_waiting. Works at the
  top of the date range (`2100-12-31`): the 7-day horizon is clamped
  for querying, as no booking can exist past `2100-12-31`.
- `utilization(start_date, end_date) -> list[dict]`: per resource:
  resource_id, name, working_minutes (from weekly hours over the
  range, minus blocks), booked_minutes (confirmed+completed),
  utilization (0..1 float, 0 when no working minutes),
  revenue_cents (completed), bookings count. Range at most 366 days.
- `reminders(date) -> list[Booking]`: confirmed bookings on that date.
- `seed_demo(today) -> dict`: fictional labelled demo data (customers,
  services, resources, hours Mon-Sat, bookings around `today`,
  waitlist, ledger); idempotent — second call creates nothing new and
  reports `{"seeded": False, ...}`. Near `2100-12-31` demo bookings
  clamp onto the last working day instead of overflowing the range.

### `io_csv.py`
- `export_customers(store) -> str`, `import_customers(store, text)
  -> tuple[int, list[str]]` (imported count, row errors),
  `export_services(store) -> str`, `import_services(store, text)`.
- Exact headers; strict bounded parsing (at most 5000 rows, cell at
  most 1000 chars, ~10M chars total input; the reader is streamed
  and aborts past 5000 data rows without materialising the file;
  echoed headers/values in errors are truncated to ~200 chars);
  spreadsheet formula-injection guard on export (prefix `'` when a
  cell starts with `=`, `+`, `-`, `@`, `|`, `%`, tab, or CR) with
  round-trip removal on import; bad rows reported, good rows
  imported; a wrong header raises `ValidationError`.

### `reports.py`
Markdown string builders, escaping all user-controlled text
(`|`, backticks, backslashes, `[ ] ( ) ! < > * _ ~`, newlines,
leading `#`/`>`/`-`) so user text cannot render as a link, image,
or raw HTML:
`dashboard_md(service, today)`, `day_schedule_md(service, date)`,
`utilization_md(service, start, end)`,
`customer_statement_md(service, customer_id)`, `waitlist_md(service)`.
Money formatted as e.g. `123.45` from cents (no currency symbol
assumption; suffix ` (cents: N)` is not used — plain decimal).

### `web.py`
`make_server(service, host, port, token, allowed_hosts=None, *,
secure_cookies=False, max_handler_threads=32,
handler_wait_seconds=0.5, login_max_failures=5,
login_delay_base_seconds=0.1, login_delay_max_seconds=2.0)` and
`serve(...)` with the same options. Token mandatory: empty/short
(< 16 chars) token raises `AuthError`; server refuses to start
unauthenticated (use a generated 32+ character token). Auth:
`Authorization: Bearer <token>` or login form setting an HttpOnly
SameSite=Strict session cookie (`Max-Age` = 12h session lifetime;
`Secure` only with `secure_cookies=True`, for TLS-proxy use);
constant-time comparison; session id rotates on login. Failed
logins/Bearer attempts are throttled per client IP: after
`login_max_failures` failures each further attempt is delayed
exponentially from `login_delay_base_seconds`, capped at
`login_delay_max_seconds`; success resets the budget. Concurrent
handler threads are capped by a semaphore (`max_handler_threads`);
excess connections wait up to `handler_wait_seconds`, then get 503.
CSRF token required on every POST (form field). `Host` allowlist
(default: the bind host plus localhost/127.0.0.1/::1 variants;
wildcard binds never widen it) against DNS rebinding. Body cap
256 KiB; strict single-digit `Content-Length` (duplicates and
underscore/signed forms rejected); at most 50 query fields (400).
GET/POST only; unknown methods get a plain 501. HTML-escaped
output, restrictive security headers on every response including
errors (CSP default-src 'none' with inline style allowed only via
`style-src 'unsafe-inline'`, X-Content-Type-Options, Referrer-Policy,
X-Frame-Options DENY). Pages: `/` dashboard, `/bookings?date=`,
`/customers`, `/services`, `/resources`, `/waitlist`, `/reports`,
`/login`, `/logout`. POST actions: book, cancel, complete, no-show,
waitlist join/cancel, customer/service/resource create. Errors shown
as plain messages without tracebacks. Token never appears in URLs,
links, or logs.

### `cli.py`
`main(argv=None) -> int`. Subcommands: `init`, `seed-demo`,
`dashboard`, `customer add|list`, `service add|list`,
`resource add|list`, `hours set|list`, `block add|list|delete`,
`slots`, `book`, `bookings`, `cancel`, `complete`, `no-show`,
`reschedule`, `waitlist add|list|cancel`, `deposit`,
`deposit-refund BOOKING_ID [--amount-cents N]`, `pay`, `refund`,
`balance`, `reminders`, `report day|utilization|statement|waitlist`,
`export customers|services`, `import customers|services`, `serve`.
Global `--db PATH` (default `bookdesk.db`). Times accepted as strict
`HH:MM`. Money flags in integer cents (`--price-cents`); integer
arguments are length-checked before parsing, so absurd digit strings
fail cleanly. CSV import reads at most ~10M characters from the file
or stdin. `serve` reads the token only from the `BOOKDESK_TOKEN`
environment variable, accepts repeatable `--allowed-host` (extending
the loopback defaults, `::1` included; a wildcard bind host is never
added) and `--secure-cookies` for TLS-proxy deployments.
Exit 0 on success, 2 on user error with `Error: ...` on stderr and no
traceback. `__main__.py` delegates to `cli.main`.

## Security requirements (all builders)

Parameterized SQL only; no `eval`/`exec`/`shell=True`; no secrets in
code, URLs, argv, or logs; bounded inputs everywhere; HTML and
Markdown escaping of user text; CSV formula-injection guarding.

## Team

Product lead (scope, contract, integration, release), Builder A
(domain, errors, store + tests), Builder B (services, reports + tests),
Builder C (io_csv, web + tests), Builder D (cli, packaging, docs +
tests), QA (independent test pass), independent reviewer (pre-release
gate), fixer (review findings). Decisions in `docs/MEETING.md`.
