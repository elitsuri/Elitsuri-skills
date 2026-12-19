# HotelDesk Pro — Interface Specification (build contract)

Local-first hotel / guesthouse management for small properties.
Python 3.11+ standard library only. SQLite storage. Money is integer
cents everywhere; no floats for money. Dates are ISO `YYYY-MM-DD`.
All documentation and code comments in English only. Fictional demo
data only; no personal details.

Package: `src/hoteldesk/` with modules `errors`, `domain`, `store`,
`services`, `reports`, `io_csv`, `cli`, `web`, `__init__`, `__main__`.

## errors.py
- `HotelDeskError(Exception)` base.
- `ValidationError(HotelDeskError)`, `NotFoundError(HotelDeskError)`,
  `ConflictError(HotelDeskError)`.

## domain.py (pure, no DB)
Constants: `MAX_CENTS = 10**12`, `MIN_YEAR=2000`, `MAX_YEAR=2100`,
`RESERVATION_STATUSES = ("reserved","checked_in","checked_out","cancelled","no_show")`,
`ROOM_STATUSES = ("clean","dirty","cleaning","out_of_order")`,
`HOUSEKEEPING_STATUSES = ("pending","in_progress","done")`,
`MAINTENANCE_STATUSES = ("open","in_progress","resolved")`,
`MAINTENANCE_PRIORITIES = ("low","normal","high","urgent")`,
`CHARGE_KINDS = ("room","breakfast","minibar","laundry","parking","other","cancellation_fee","tax")`,
`PAYMENT_METHODS = ("cash","card","transfer","other")`,
`CHANNELS = ("direct","phone","walk_in","ota","other")`.

Functions (raise ValidationError on bad input):
- `parse_money_to_cents(value, *, allow_negative=False) -> int` — string
  only, max 2 decimals, rejects bool/float/separators, cap MAX_CENTS.
- `format_cents(cents) -> str` — int only (not bool).
- `validate_date(value, field="date") -> str` — strict ISO, real calendar
  date, year in range. Returns normalized string.
- `validate_text(value, field, *, required=True, max_len=200) -> str` —
  str, stripped, length cap, rejects control chars except none.
- `validate_email(value) -> str` — empty allowed, else simple shape.
- `validate_int(value, field, *, minimum, maximum) -> int` — int or digit
  string, rejects bool/float.
- `validate_choice(value, choices, field) -> str`.
- `nights_between(check_in, check_out) -> int` — >0 required.
- `date_range(check_in, check_out) -> list[str]` — each night date,
  half-open [check_in, check_out).
- `overlaps(a_in, a_out, b_in, b_out) -> bool` — half-open overlap.
- `cancellation_fee_cents(total_room_cents, first_night_cents, check_in, cancel_date) -> int`
  — cancel >=7 days before check-in: 0; 2–6 days: 50% of total room
  (round half up); 0–1 days or after: first night. Negative inputs invalid.
- `percent_of_cents(cents, percent_bp) -> int` — basis points, round half up.
- `today_iso() -> str`.

## store.py
`Store(path)` — sqlite3, `isolation_level=None`, row factory dict-like
(sqlite3.Row), `check_same_thread=False`, re-entrant `lock`,
`transaction()` context manager: BEGIN IMMEDIATE outermost, savepoints
nested, rollback on exception. `close()`, context manager protocol.
`SCHEMA_VERSION = 1`; tables (all with id INTEGER PK AUTOINCREMENT and
created_at default):
- `settings(key TEXT PK, value TEXT NOT NULL)`
- `room_types(id, name UNIQUE COLLATE NOCASE, capacity INT>0,
  base_rate_cents INT>=0, description, created_at)`
- `rooms(id, room_type_id FK, number TEXT UNIQUE COLLATE NOCASE,
  floor INT DEFAULT 0, status in ROOM_STATUSES DEFAULT 'clean', notes, created_at)`
- `rate_rules(id, room_type_id FK, name, start_date, end_date,
  nightly_rate_cents>=0, priority INT DEFAULT 0, created_at,
  CHECK end_date>=start_date)`
- `guests(id, full_name, email, phone, country, notes, created_at)`
- `reservations(id, guest_id FK, room_id FK, check_in, check_out,
  adults INT>=1, children INT>=0, status DEFAULT 'reserved',
  channel DEFAULT 'direct', total_room_cents>=0, tax_cents>=0,
  deposit_cents>=0, cancellation_fee_cents>=0 DEFAULT 0,
  first_night_cents>=0 DEFAULT 0 (booked first-night rate snapshot,
  added by an idempotent additive migration for legacy databases,
  which default to 0), notes, created_at, CHECK check_out>check_in)`
- `charges(id, reservation_id FK, kind, description, amount_cents
  (may be negative only for kind='other'? NO: amount_cents != 0, any sign
  allowed for adjustments), charge_date, voided INT 0/1 DEFAULT 0, created_at)`
- `payments(id, reservation_id FK, amount_cents>0, method, paid_date,
  reference, voided INT 0/1 DEFAULT 0, created_at)`
- `housekeeping_tasks(id, room_id FK, reservation_id FK NULL, task_date,
  status DEFAULT 'pending', assignee, notes, created_at)`
- `maintenance_tickets(id, room_id FK, title, priority DEFAULT 'normal',
  status DEFAULT 'open', reported_date, resolved_date DEFAULT '', notes, created_at)`
Indexes on FKs, reservations(room_id, check_in, check_out), status columns.
Foreign keys ON. Helper `Store.one(sql, params)`, `Store.all(sql, params)`,
`Store.execute(sql, params)` returning cursor. Default settings seeded:
`property_name='My Hotel'`, `currency='USD'`, `tax_bp='0'`.

## services.py
`HotelService(store)`; every mutating method runs in `store.transaction()`
(read-check-write atomic). Returns plain dicts (row -> dict). Methods:
- Settings: `get_settings() -> dict`, `update_settings(property_name=None,
  currency=None, tax_bp=None)`.
- Room types: `add_room_type(name, capacity, base_rate, description="")`,
  `list_room_types()`, `get_room_type(id)`.
- Rooms: `add_room(room_type_id, number, floor=0, status="clean", notes="")`,
  `list_rooms(status=None)`, `get_room(id)`, `set_room_status(id, status)`.
- Rate rules: `add_rate_rule(room_type_id, name, start_date, end_date,
  nightly_rate, priority=0)`, `list_rate_rules(room_type_id=None)`,
  `delete_rate_rule(id)`.
- Guests: `add_guest(full_name, email="", phone="", country="", notes="")`,
  `list_guests(search=None)`, `get_guest(id)`.
- Pricing: `nightly_rate_cents(room_type_id, night_date) -> int`
  (highest priority covering rule wins; tie -> highest id; else base),
  `quote(room_type_id, check_in, check_out) -> dict` with keys
  nights, per_night (list of {date, rate_cents}), room_total_cents,
  tax_cents (tax_bp on room total), grand_total_cents,
  first_night_cents. Quotes/reservations are capped at 366 nights.
- Availability: `available_rooms(check_in, check_out, guests=1,
  room_type_id=None) -> list[dict]` — rooms not out_of_order, capacity
  fits, no overlapping reservation in status reserved/checked_in.
- Reservations: `create_reservation(guest_id, room_id, check_in, check_out,
  adults=1, children=0, channel="direct", deposit="0", notes="")` —
  validates capacity (adults+children <= capacity), overlap -> ConflictError,
  out_of_order room -> ConflictError, deposit <= grand total; stores
  totals and the first_night_cents snapshot from quote; creates room
  charge (kind room, amount=room_total, skipped when zero) and tax
  charge if tax>0; if deposit>0 creates payment method 'other'
  reference 'deposit' dated today.
  `get_reservation(id)`, `list_reservations(status=None, from_date=None,
  to_date=None)`.
  `cancel_reservation(id, cancel_date=None)` — only reserved;
  cancel_date (default today) must be >= creation date and <= check_out;
  sets status cancelled, computes fee via domain using the booked
  first_night_cents snapshot (never current rates), capped at
  total_room_cents; voids room+tax charges, adds cancellation_fee
  charge if >0.
  `mark_no_show(id, on_date=None)` — only reserved and on/after
  check_in; fee = booked first night capped at room total; same
  charge handling.
  `check_in(id, on_date=None)` — only reserved; on_date (default
  today) must be in [check_in, check_out); room must be clean (dirty /
  cleaning / out_of_order -> ConflictError) with no other checked-in
  reservation; room status unchanged; status checked_in.
  `check_out(id, on_date=None)` — only checked_in; status checked_out;
  room status -> dirty unless out_of_order; creates housekeeping task
  dated on_date/today.
- Folio: `add_charge(reservation_id, kind, amount, description="",
  charge_date=None)` — not on cancelled/no_show except kind
  cancellation_fee; amount money string, non-zero, and
  cancellation_fee must be positive.
  `void_charge(id)` — room/tax/cancellation_fee charges are not
  voidable (ConflictError); other kinds are.
  `add_payment(reservation_id, amount, method="card",
  paid_date=None, reference="")` amount>0, `void_payment(id)`,
  `folio(reservation_id) -> dict` {reservation, charges (non-voided),
  payments (non-voided), charges_total_cents, payments_total_cents,
  balance_cents}.
- Housekeeping: `add_housekeeping(room_id, task_date, assignee="", notes="")`,
  `list_housekeeping(status=None, task_date=None)`,
  `set_housekeeping_status(id, status)` — done sets room clean if room
  dirty/cleaning and no guest is checked in to it.
- Maintenance: `add_maintenance(room_id, title, priority="normal",
  reported_date=None, notes="")`, `list_maintenance(status=None)`,
  `set_maintenance_status(id, status, on_date=None)` — resolved sets
  resolved_date; reopening clears it.
- `seed_demo() -> dict` counts; fictional data relative to today:
  3 room types, 8 rooms, 1 rate rule, 5 guests, reservations covering
  checked_in / reserved future / checked_out past with payment, one
  housekeeping task, one maintenance ticket. Idempotent-ish: if room
  types exist, raise ConflictError("demo data already seeded").

## reports.py
Functions taking `service` (HotelService) or store; pure reads:
- `dashboard(service, on_date=None) -> dict`: date, total_rooms,
  occupied_tonight (checked_in or reserved covering date), arrivals
  (check_in=date, reserved), departures (check_out=date, checked_in),
  dirty_rooms, open_maintenance, pending_housekeeping,
  revenue_mtd_cents (non-voided payments in month), arrears_cents
  (sum positive balances of checked_out), arrivals_list, departures_list.
- `occupancy_report(service, start, end) -> dict`: per-day rows
  {date, rooms_total, rooms_sold, occupancy_bp, room_revenue_cents}
  where rooms_sold counts distinct rooms with a reservation status in
  (reserved, checked_in, checked_out) covering the night (never above
  100%); room revenue is the nightly rate recomputed per night via
  service.nightly_rate_cents for the room's type, counted once per
  room-night (checked_in preferred over reserved over checked_out
  when sold stays overlap). `revenue_by_room_type` uses the same
  one-count-per-room-night rule.
  Totals: room_nights_sold, room_nights_available, occupancy_bp,
  adr_cents (revenue/sold, 0 if none), revpar_cents (revenue/available).
  Range max 366 days.
- `revenue_by_room_type(service, start, end) -> list[dict]`
  {room_type_id, name, room_nights, revenue_cents}.
- `channel_mix(service, start, end) -> list[dict]` {channel, reservations,
  room_revenue_cents} by check_in in range, excluding cancelled/no_show.
- `arrears(service) -> list[dict]` checked_out with balance>0:
  {reservation_id, guest_name, room_number, check_out, balance_cents}
  sorted balance desc.
- `housekeeping_board(service, on_date=None) -> list[dict]` rooms with
  status + pending tasks.

## io_csv.py
`TABLES` tuple of exportable tables. `export_table(store, table) -> str`
CSV text; formula-injection guard: cells starting with = + - @ tab CR
(optionally after spaces, or after leading apostrophes) get a leading
apostrophe, and import removes exactly one guard, so round-trips are
exact. `import_table(service, table, text) -> dict`
{inserted, skipped, errors:[str]} — validates header matches columns
(id/created_at/first_night_cents optional), then cross-row validation
(foreign keys, uniqueness, settings keys/values as in update_settings,
charges on cancelled/no-show, deposit cap, explicit ids capped at
10^9, mixed explicit/auto ids simulated) and insertion run inside one
BEGIN IMMEDIATE transaction: any error -> rollback, inserted=0, errors
listed. Reservations import re-checks overlaps/capacity. Imported
reservations do not synthesize folio charges; stored totals are taken
as given, so charges/payments must be imported separately.

## cli.py
`main(argv=None) -> int`, `main_entry()`. argparse, `--db PATH`
(default env HOTELDESK_DB or `hoteldesk.db`), subcommands:
init, demo, settings show/set, room-type add/list, room add/list/status,
rate add/list/delete, guest add/list, quote, availability,
reservation create/list/show/cancel/no-show/check-in/check-out,
charge add/void, payment add/void, folio, housekeeping add/list/status,
maintenance add/list/status, dashboard, occupancy, arrears,
export TABLE [--out FILE], import TABLE FILE, serve [--host --port].
Human-readable output; money formatted. Domain and sqlite errors ->
stderr + exit 1 (no tracebacks). Date flags are `--date`
(`--on-date` accepted as an alias; cancel also `--cancel-date`;
no-show takes `--date`). Token: serve reads env HOTELDESK_TOKEN.

## web.py
`make_server(service, host, port, token=None) -> HTTPServer`,
`serve(service, host, port, token=None)`. Stdlib http.server,
ThreadingHTTPServer. Routes: GET / (dashboard), /rooms, /reservations,
/guests, /housekeeping, /reports; POST forms for: room status,
reservation create/cancel/check-in/check-out, charge add, payment add,
housekeeping status, maintenance add/status, guest add, room add.
Security: if token set, require cookie `hoteldesk_token` or
`Authorization: Bearer` or `?token=` once (sets HttpOnly cookie);
constant-time byte comparison (non-ASCII tokens supported, cookie
value percent-encoded); CSRF field required on every POST except
Bearer-authenticated ones — including cookie, `?token=`, and tokenless
localhost mode (per-server random secret) — plus Origin/Referer
mismatch refusal for non-Bearer POSTs; Host header allowlist is
`localhost`, loopback IP literals only (127.0.0.0/8 parsed as an
address, so `127.evil.example` is refused), plus the configured host;
security headers (CSP default-src 'self', X-Content-Type-Options,
X-Frame-Options DENY); HTML-escape everything; Content-Length cap
1MB; rendered tables capped at 500 rows with a note; 30s request
timeout; no stack traces to client. English UI.
If binding non-localhost without token -> raise ValidationError.

## Tests
Each builder writes thorough tests for their modules (target 120+ total).
Use tmp_path DBs. No network except localhost ephemeral port for web.
