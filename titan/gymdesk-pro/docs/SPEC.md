# GymDesk Pro — Integration Contract (SPEC)

Version 1.0.0. Python 3.11+ standard library only. Single SQLite file.
All documentation, comments, and user-facing strings in English only.
No personal data anywhere; demo data is clearly fictional (DEMO prefix).

## Global rules

- Money is integer cents (`*_cents`), bounded `0..10**12` unless stated;
  plan prices and payment amounts must be `> 0`. Floats never carry
  money. Display formatting only at the edge, no currency symbol
  assumed (format as `1234.56`). `format_cents` must handle any int
  without leaking huge-integer conversion errors (reject out-of-bound
  input with ValidationError instead).
- Dates are ISO `YYYY-MM-DD` strings, validated as real calendar dates,
  year 2000..2100. Periods are `YYYY-MM`, month 01..12. Times are
  `HH:MM` 24-hour strings, validated (hour 00..23, minute 00..59).
- Strings are stripped, non-empty where required, max length 200
  (notes/description max 1000). Control characters and lone surrogates
  are rejected everywhere (ValidationError; per-row CSV error; HTTP
  400), never an encoding crash.
- IDs are positive ints. Booleans are not accepted as ints anywhere
  (strict type checks: `type(x) is int`).
- Errors: `gymdesk.errors` defines `GymDeskError` (base),
  `ValidationError`, `NotFoundError`, `StateError`, `ConflictError`
  (subclass of StateError). All domain/service failures raise these,
  never bare ValueError/KeyError/sqlite errors leaking upward
  (sqlite IntegrityError must be translated).

## Modules and ownership

- Builder A: `errors.py`, `domain.py`, `store.py`,
  `tests/test_domain_store.py`
- Builder B: `services.py`, `reports.py`,
  `tests/test_services_reports.py`
- Builder C: `io_csv.py`, `web.py`, `tests/test_csv_web.py`
- Builder D: `cli.py`, `__init__.py`, `__main__.py`, `pyproject.toml`,
  `Dockerfile`, `Makefile`, `.gitignore`, `.dockerignore`,
  `.github/workflows/ci.yml`, `LICENSE`, `README.md`, `docs/PRD.md`,
  `docs/ARCHITECTURE.md`, `docs/USER_GUIDE.md`, `docs/SECURITY.md`,
  `docs/MEETING.md`, `examples/demo-data.json`, `tests/test_cli.py`
- Lead: this SPEC, integration, `docs/REPORT.md`, release.

Builders may read `~/workspace/titan/propertydesk-pro/` as a reference
for established patterns (security posture, CSV guards, web auth, CLI
style, atomic store transactions) and adapt them; they must not edit
files outside their ownership. Package name is `gymdesk`, source under
`src/gymdesk/`, project root `~/workspace/titan/gymdesk-pro/`.

## domain.py

Frozen dataclasses (all fields typed):

- `Member(id, name, email, phone, status, joined_on)`
  status in {active, archived}; email may be empty, else conservative
  pattern (one `@`, non-empty local/domain, dot in domain, no spaces);
  phone may be empty, max 40 chars, chars `[0-9+()\- ]` only.
- `Plan(id, name, duration_days, price_cents, max_checkins, status)`
  duration_days 1..730, price > 0, max_checkins 0..10000
  (0 means unlimited), status in {active, archived}.
- `Trainer(id, name, specialty, status)` specialty may be empty,
  status in {active, archived}.
- `Subscription(id, member_id, plan_id, start_on, end_on, price_cents,
  status, frozen_days_total)` end_on >= start_on, price > 0,
  frozen_days_total 0..730,
  status in {active, frozen, expired, cancelled}.
- `ClassSession(id, trainer_id, title, session_on, start_time,
  duration_min, capacity, room)` duration_min 5..480,
  capacity 1..500, room may be empty.
- `Booking(id, session_id, member_id, status, booked_on)`
  status in {booked, waitlisted, cancelled, attended, no_show}.
- `CheckIn(id, member_id, checked_on, method)`
  method in {manual, card, app, other}.
- `Payment(id, subscription_id, amount_cents, paid_on, method,
  reference)` amount > 0, method in {bank, cash, card, cheque, other},
  reference may be empty max 200.

Validation helpers (used by every layer):
`validate_text(value, field, max_len=200, required=True)`,
`validate_cents(value, field, allow_zero=True)`,
`validate_date(value, field) -> str`, `validate_period(value)`,
`validate_time(value, field)`, `validate_choice(value, field, choices)`,
`validate_id(value, field)`, `validate_int_range(value, field, lo, hi)`,
`format_cents(cents) -> str` (123456 -> "1234.56", negative ok within
bound), `add_days(date_str, n) -> str`, `add_months(period, n) -> str`,
`iter_periods(start_period, end_period) -> list[str]`,
`period_of(date_str) -> str`, `days_between(a, b) -> int`.

Each dataclass has `validate()` called on construction via
`__post_init__` raising ValidationError. `id` may be 0 for unsaved.

## store.py

`Store(path)` — SQLite, WAL, `foreign_keys=ON`, `busy_timeout`.
Context manager + `close()`. `init_schema()` idempotent.
Parameterized SQL only. `Store.transaction()` is a re-entrant
`BEGIN IMMEDIATE` block (follow propertydesk store): every service
check-then-write sequence runs inside it so concurrent writers on
other connections cannot double-book a class, double-subscribe a
member, or double check-in.

Tables: members, plans, trainers, subscriptions, class_sessions,
bookings, checkins, payments. Unique: plans(name),
bookings(session_id, member_id) is NOT unique in SQL (cancelled rows
may repeat) — the service enforces one non-cancelled booking;
checkins(member_id, checked_on) unique. Indexes on foreign keys,
subscriptions(member_id, status), bookings(session_id, status),
checkins(member_id), payments(subscription_id).

Methods (return dataclasses / lists):
- `add_member(name, email='', phone='', joined_on) -> Member`,
  `get_member(id)`, `list_members(status=None)`,
  `set_member_status(id, status)`
- `add_plan(name, duration_days, price_cents, max_checkins=0) -> Plan`,
  `get_plan(id)`, `list_plans(status=None)`, `set_plan_status(id, status)`
- `add_trainer(name, specialty='') -> Trainer`, `get_trainer(id)`,
  `list_trainers(status=None)`, `set_trainer_status(id, status)`
- `add_subscription(member_id, plan_id, start_on, end_on, price_cents,
  status='active') -> Subscription`, `get_subscription(id)`,
  `list_subscriptions(member_id=None, status=None)`,
  `update_subscription(id, status=None, end_on=None,
  frozen_days_total=None) -> Subscription`
- `add_session(trainer_id, title, session_on, start_time, duration_min,
  capacity, room='') -> ClassSession`, `get_session(id)`,
  `list_sessions(trainer_id=None, session_on=None)`
- `add_booking(session_id, member_id, status, booked_on) -> Booking`,
  `get_booking(id)`, `list_bookings(session_id=None, member_id=None,
  status=None)`, `set_booking_status(id, status)`
- `add_checkin(member_id, checked_on, method='manual') -> CheckIn`,
  `list_checkins(member_id=None, checked_on=None)`
- `add_payment(subscription_id, amount_cents, paid_on, method='card',
  reference='') -> Payment`, `get_payment(id)`,
  `list_payments(subscription_id=None, period=None)`
- `counts() -> dict` table row counts.

Missing rows raise NotFoundError; unique violations raise
ConflictError; FK violations raise ValidationError/NotFoundError
(check parents first).

## services.py

`GymService(store)` with business rules; CLI/web/CSV go through it for
writes that have rules. All check-then-write sequences (subscription
creation, freeze/unfreeze, booking + waitlist promotion, check-in,
demo seed, CSV/web create-plus-status) run in one
`Store.transaction()`; status values are validated before creation.

- `create_member(...)`, `create_plan(...)`, `create_trainer(...)`
  thin validated passthroughs.
- `archive_member(member_id)`, `archive_plan(plan_id)`,
  `archive_trainer(trainer_id)`: retire an existing row by setting
  status `archived` (history untouched, nothing deleted);
  idempotent for an already-archived row; unknown id raises
  NotFoundError. No unarchive in v1.
- `create_subscription(member_id, plan_id, start_on) -> Subscription`:
  member and plan must exist and be active; end_on =
  start_on + duration_days - 1 day; price snapshot = plan price;
  no other active/frozen subscription of the member may overlap
  [start_on, end_on] inclusive (ConflictError).
- `freeze_subscription(subscription_id, days)`: active -> frozen,
  days 1..90, end_on extended by days, frozen_days_total += days,
  total frozen cap 180 days (StateError beyond). Overlap re-checked
  against other active/frozen subscriptions of the member after
  extension (ConflictError, no partial change).
- `unfreeze_subscription(subscription_id)`: frozen -> active.
- `cancel_subscription(subscription_id)`: active/frozen -> cancelled.
- `expire_subscriptions(as_of) -> int`: active subscriptions with
  end_on < as_of become expired; returns count. Frozen ones do not
  auto-expire.
- `active_subscription_on(member_id, on_date) -> Subscription | None`:
  status active and start_on <= on_date <= end_on.
- `create_session(trainer_id, title, session_on, start_time,
  duration_min, capacity, room='')`: trainer must exist and be
  active; no other session of the same trainer may overlap in
  absolute time (start_time + duration_min, including spill-over
  past midnight into the next day and the previous day's spill,
  ConflictError). Back-to-back sessions do not overlap.
- `book_class(session_id, member_id, booked_on=None) -> Booking`:
  session and member exist; member active; member has an active
  subscription covering session_on (StateError otherwise); no
  existing non-cancelled booking for (session, member)
  (ConflictError); if booked+attended count < capacity -> booked,
  else waitlisted. booked_on defaults to session_on. Fairness:
  before the newcomer is seated, any free seat is first offered to
  the waitlist (see promotion rule), so an eligible waitlisted
  booking is never queue-jumped; ineligible waitlisted bookings do
  not block the newcomer.
- Waitlist promotion (shared by cancel, no-show and book): while a
  seat is free, promote the earliest waitlisted booking (by id)
  whose member is *currently eligible* — member active and holding
  an active subscription covering session_on. Ineligible bookings
  (archived member; frozen/expired/cancelled or non-covering
  subscription) are skipped and stay waitlisted, never cancelled.
- `cancel_booking(booking_id) -> Booking`: booked/waitlisted ->
  cancelled; cancelling a booked seat promotes per the rule above,
  atomically. Cancelling attended/no_show/cancelled raises
  StateError.
- `mark_attendance(booking_id, attended=True)`: booked -> attended
  or no_show; other states StateError. A no-show frees the seat and
  promotes per the rule above in the same transaction.
- `check_in(member_id, checked_on, method='manual') -> CheckIn`:
  member active; active subscription covering checked_on required
  (StateError); one check-in per member per day (ConflictError);
  if plan max_checkins > 0, check-ins within the subscription term
  must stay below it (StateError when exhausted).
- `record_payment(subscription_id, amount_cents, paid_on,
  method='card', reference='')`: subscription must exist and not be
  cancelled; overpayment allowed (credit).
- `subscription_balance(subscription_id, as_of=None) -> dict`:
  {subscription_id, price_cents, paid_cents, balance_cents =
  paid - price, arrears_cents = max(0, price - paid)}. With
  `as_of`, only payments with paid_on <= as_of count.
- `arrears(as_of) -> list[dict]`: active/frozen/expired subscriptions
  started on/before as_of with arrears > 0, sorted by arrears desc,
  with member name and plan name. Full price is due at start_on
  (documented decision; no installment schedule in v1).
- `expiring(as_of, within_days=30) -> list[dict]`: active
  subscriptions with end_on in [as_of, as_of+within_days], sorted by
  end_on, with member/plan names. The horizon is clamped to
  2100-12-31, so boundary as_of/within_days never raise.
- `class_utilization(session_on=None) -> list[dict]`: per session
  {session_id, title, session_on, capacity, booked, waitlisted,
  attended, no_show, fill_pct (float 1dp)} sorted by date/time.
- `inactive_members(as_of, days=30) -> list[dict]`: active members
  with an active subscription covering as_of but no check-in in
  [as_of-days+1, as_of], with last check-in date or None, sorted by
  name. Retention call list. The window start is clamped to
  2000-01-01, so boundary as_of/days never raise.
- `revenue(start_period, end_period) -> dict`: payments by paid
  period in range {collected_cents, payment_count}, plus
  subscriptions started in range {subscriptions_started,
  contracted_cents (sum of price snapshots)}.
- `dashboard(as_of) -> dict`: counts, active subscriptions, frozen
  count, expiring in 30d count, arrears total + count, check-ins in
  the 7 days ending as_of, sessions on as_of, waitlisted count.
  Windows are clamped to 2000-01-01..2100-12-31 (boundary-safe).
- `seed_demo() -> dict`: fictional DEMO data: 3 plans, 2 trainers,
  6 members, subscriptions (one in arrears, one expiring soon, one
  frozen), 4 class sessions (one full with a waitlist), bookings,
  check-ins, payments. Guard: if members already exist raise
  StateError. Fixed 2026 dates, DEMO-prefixed names, deterministic.

## reports.py

Pure functions returning Markdown strings (English):
`dashboard_report(service, as_of)`, `arrears_report(service, as_of)`,
`expiring_report(service, as_of, within_days=30)`,
`utilization_report(service, session_on=None)`,
`inactive_report(service, as_of, days=30)`,
`revenue_report(service, start_period, end_period)`,
`member_report(service, member_id, as_of)`.
Escape `|` and newlines in user text inside tables. Money via
format_cents. `member_report` is an as-of snapshot for balances
(payments with paid_on <= as_of) and check-ins (checked_on <=
as_of); its subscription/booking lists are the full record and are
labelled as such.

## io_csv.py

Entities: members, plans, trainers, payments.
`export_csv(store, entity) -> str`, `import_csv(service, entity, text)
-> dict {imported, errors: [{row, message}]}`.
Exact headers:
- members: id,name,email,phone,status,joined_on
- plans: id,name,duration_days,price_cents,max_checkins,status
- trainers: id,name,specialty,status
- payments: id,subscription_id,amount_cents,paid_on,method,reference
Export guards spreadsheet formula injection: cells starting with
`= + - @ \t \r` get a leading apostrophe. Import strips that
apostrophe only when it guards such a cell, so round-trip is exact.
Import: header must match exactly; size bound 5 MiB, row bound 10000;
ids in file are ignored (new ids assigned) except
payments.subscription_id refers to existing DB ids; row errors
collected, valid rows imported through service/store rules; integer
fields strictly parsed (no floats, no bool, bounded). Status is
validated before creation and applied atomically with creation.
A payment row exactly duplicating an existing payment (same
subscription, amount, paid_on, method, reference) is a row error, so
re-importing cannot silently double the money. Duplicate plan names
are row errors (unique constraint). Lone-surrogate text is a per-row
error.

## web.py

`serve(store_path, host='127.0.0.1', port=8765, token=None)` and a
testable `make_server(store_path, host, port, token) -> HTTPServer`.
Token: required; if None generate `secrets.token_urlsafe(32)` and
print once to stderr. Auth: `Authorization: Bearer <token>` header
or login cookie (POST /login sets HttpOnly SameSite=Strict cookie
holding a server-side session id, never the token). Token never in
URL query, never logged. Documentation examples must use a
placeholder like `<your-token>`, never a real-looking credential.
Host header allowlist (loopback + bound host; GYMDESK_ALLOW_ANY_HOST=1
behind a trusted reverse proxy, GYMDESK_COOKIE_SECURE=1 for Secure
cookie behind TLS), CSRF token required on cookie-authenticated
POSTs, security headers on every response including framework errors
(CSP default-src 'self', nosniff, X-Frame-Options DENY, Referrer
no-referrer), body bound 1 MiB, per-connection socket timeout and
concurrent-connection cap (excess gets 503), early error responses
close the connection when the body was not consumed, strict JSON
types (reject bool for ints, unknown fields, lone surrogates -> 400).
Duplicate singleton headers (Content-Length, Host, Authorization)
are rejected (400; 403 for duplicate Host) with the connection
closed, never first-wins. Content-Length digit count is bounded
(18) before any int conversion; over-long or non-numeric lengths
are a clean 400 with security headers and a closed connection,
checked before auth so unauthenticated requests cannot crash the
handler. Failed Bearer attempts are throttled per IP like failed
logins (5 failures -> 60s lockout, 429 + Retry-After, even for the
correct token; success resets; separate table from login, cookie
auth unaffected).
JSON API: GET /api/dashboard?as_of=, GET /api/members, GET /api/plans,
GET /api/trainers, GET /api/subscriptions, GET /api/sessions,
GET /api/arrears?as_of=, GET /api/expiring?as_of=,
POST /api/members, POST /api/plans, POST /api/trainers,
POST /api/subscriptions, POST /api/sessions, POST /api/bookings,
POST /api/checkins, POST /api/payments.
HTML: GET / dashboard page (escaped), GET /login.
Errors JSON {error: message}, 400/401/403/404/409 mapping.
Follow propertydesk web.py security patterns closely.

## cli.py

`main(argv=None) -> int`. Global `--db PATH` (default gymdesk.db).
Subcommands: init, demo, dashboard [--as-of], member-add, member-list,
member-archive --id, plan-add, plan-list, plan-archive --id,
trainer-add, trainer-list, trainer-archive --id, subscription-add,
subscription-list, subscription-freeze --id --days,
subscription-unfreeze --id, subscription-cancel --id, expire
[--as-of], session-add, session-list, book --session-id --member-id,
booking-list, booking-cancel --id, booking-attend --id [--no-show],
checkin --member-id [--on] [--method], payment-add, payment-list,
balance --subscription-id, arrears [--as-of], expiring [--as-of]
[--within-days], utilization [--on], inactive [--as-of] [--days],
revenue --from --to, report {dashboard,arrears,expiring,utilization,
inactive} [--as-of], export ENTITY [--out FILE], import ENTITY FILE,
serve [--host] [--port] [--token-env VAR] (token from env only,
default env GYMDESK_TOKEN).
Money args are integer cents, documented in help. Exit 0 success,
1 domain error (stderr, prefix "error: "), 2 argparse errors.
`revenue` prints totals plus one `key=value` line per period
(never a Python dict repr).

## Packaging

pyproject: name gymdesk-pro, version 1.0.0, requires-python >=3.11,
src layout, console script `gymdesk = gymdesk.cli:main`, no
dependencies, author TITAN Software Labs, MIT license text.
Dockerfile: python:3.12-slim, non-root user, token via env, binds
0.0.0.0 inside container only with token required, volume /data;
document that ALLOW_ANY_HOST is only for a trusted reverse proxy and
the port must not be published directly with it set. Makefile: test,
demo, serve targets. CI: python 3.11/3.12, unittest discover.
LICENSE file (MIT) included.

## Tests

unittest, stdlib only, temp dirs, no network except loopback web tests
on ephemeral ports. Each builder writes thorough tests for their area
including edge/boundary/security cases. Full suite must pass:
`PYTHONPATH=src python3 -m unittest discover -s tests`.
