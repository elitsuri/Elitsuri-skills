# ChildcareDesk Pro — Interface Specification (build contract)

Local-first management for kindergartens, nurseries, and after-school
centers. Python 3.11+ standard library only. SQLite storage. Money is
integer cents everywhere; no floats for money. Dates are ISO
`YYYY-MM-DD`, times are 24-hour `HH:MM`, billing periods are `YYYY-MM`.
All documentation and code comments in English only. Fictional demo data
only; no personal details. This is an operations tool, not medical,
legal, or regulatory advice; always follow local childcare regulations.

Package: `src/childcaredesk/` modules `errors`, `domain`, `store`,
`services`, `reports`, `io_csv`, `cli`, `web`, `__init__`, `__main__`.
Console script `childcaredesk`. Env: `CHILDCAREDESK_DB`,
`CHILDCAREDESK_TOKEN`. Default web port 8772. Price $49.

## errors.py
`ChildcareDeskError(Exception)` base; `ValidationError`, `NotFoundError`,
`ConflictError` subclasses.

## domain.py (pure, no DB)
Constants: `MAX_CENTS=10**12`, `MIN_YEAR=2000`, `MAX_YEAR=2100`,
`CHILD_STATUSES=("waitlist","enrolled","withdrawn","graduated")`,
`STAFF_ROLES=("lead","assistant","cook","admin","other")`,
`ATTENDANCE_STATUSES=("present","checked_out","absent","sick","vacation")`,
`CHARGE_KINDS=("tuition","registration","late_fee","meal","activity","other")`,
`CHARGE_STATUSES=("open","partially_paid","paid","voided")`,
`PAYMENT_METHODS=("cash","card","transfer","check","other")`,
`WAITLIST_STATUSES=("waiting","offered","accepted","declined","expired","withdrawn")`,
`INCIDENT_TYPES=("injury","illness","behavior","other")`,
`SEVERITIES=("low","medium","high")`,
`DOCUMENT_TYPES=("immunization","medical_form","consent","other")`,
`MEAL_QUALITIES=("none","little","half","most","all","")`,
`MOODS=("happy","calm","tired","upset","")`.

Functions (raise ValidationError):
- `parse_money_to_cents(value, *, allow_negative=False) -> int` string only,
  max 2 decimals, reject bool/float/separators/exponent, cap MAX_CENTS.
- `format_cents(cents) -> str` int only (not bool).
- `validate_date(value, field="date") -> str` strict ISO real date, year range.
- `validate_period(value, field="period") -> str` strict `YYYY-MM`, month 01-12.
- `validate_time(value, field="time") -> str` strict `HH:MM` 00:00-23:59;
  empty string allowed only when caller passes `allow_empty=True` keyword.
- `time_to_minutes(value) -> int`, `minutes_between(start, end) -> int`
  signed end-start in minutes.
- `validate_text(value, field, *, required=True, max_len=200) -> str` stripped,
  reject control characters.
- `validate_email(value) -> str` empty allowed else simple shape.
- `validate_int(value, field, *, minimum, maximum) -> int` int or digit
  string (optional leading `-` only if minimum<0), reject bool/float.
- `validate_bool(value, field) -> int` accepts bool, 0/1, "0"/"1"/"true"/
  "false"/"yes"/"no".
- `validate_choice(value, choices, field) -> str`.
- `percent_of_cents(cents, bp) -> int` basis points, round half up,
  cents>=0, 0<=bp<=10000.
- `days_between(a,b) -> int`, `add_days(date, days) -> str`, `today_iso()`.
- `age_months(date_of_birth, on_date) -> int` completed months; reject
  on_date before birth.
- `period_bounds(period) -> tuple[str,str]` first and last day of month.
- `expiry_state(expiry_date, on_date, warn_days=30) -> str` one of
  "expired" (expiry < on), "expiring" (on <= expiry <= on+warn), "ok".
  Empty expiry returns "ok".

## store.py
`Store(path)`: sqlite3 `isolation_level=None`, Row factory,
`check_same_thread=False`, re-entrant `lock`, `transaction()` context
manager (BEGIN IMMEDIATE outermost, savepoints nested, rollback on
exception), `close()`, context-manager protocol, `one/all/execute`
helpers. Foreign keys ON, WAL for file DBs. `SCHEMA_VERSION=1`.
Tables (id INTEGER PK AUTOINCREMENT, created_at TEXT default
datetime('now') unless noted):
- `settings(key TEXT PK, value TEXT NOT NULL)` seeded:
  center_name='My Childcare Center', currency='USD', tax_bp='0',
  closing_time='17:00', late_grace_minutes='10',
  late_fee_per_15min_cents='500', document_warn_days='30'.
- `groups(id,name TEXT UNIQUE COLLATE NOCASE,age_min_months INT>=0,
  age_max_months INT>=age_min_months,capacity INT>0,
  ratio_children_per_staff INT>0 DEFAULT 8,active INT 0/1 DEFAULT 1,
  notes,created_at)` — table name `groups` is fine in SQLite; quote it
  as `"groups"` everywhere.
- `staff(id,full_name,role DEFAULT 'assistant',email,phone,
  certification_expiry DEFAULT '',active INT 0/1 DEFAULT 1,notes,created_at)`
- `group_staff(id,group_id FK,staff_id FK,start_date,end_date DEFAULT '',
  created_at, CHECK end_date='' OR end_date>=start_date)`
- `guardians(id,full_name,email,phone,notes,created_at)`
- `children(id,first_name,last_name,date_of_birth,group_id FK NULL,
  status DEFAULT 'waitlist',enrollment_date DEFAULT '',allergies,
  medical_notes,notes,created_at)`
- `child_guardians(id,child_id FK,guardian_id FK,relationship,
  is_primary INT 0/1 DEFAULT 0,can_pickup INT 0/1 DEFAULT 1,
  emergency_order INT>=0 DEFAULT 0,created_at,
  UNIQUE(child_id,guardian_id))`
- `tuition_plans(id,name TEXT UNIQUE COLLATE NOCASE,monthly_cents INT>=0,
  registration_cents INT>=0 DEFAULT 0,sibling_discount_bp INT 0..10000
  DEFAULT 0,active INT 0/1 DEFAULT 1,notes,created_at)`
- `child_plans(id,child_id FK,plan_id FK,start_date,end_date DEFAULT '',
  created_at, CHECK end_date='' OR end_date>=start_date)`
- `attendance(id,child_id FK,attendance_date,check_in DEFAULT '',
  check_out DEFAULT '',picked_up_by_guardian_id FK NULL,
  status DEFAULT 'present',notes,created_at,
  UNIQUE(child_id,attendance_date))`
- `charges(id,child_id FK,period DEFAULT '',kind DEFAULT 'other',
  description,amount_cents INT>=0,discount_cents INT>=0 DEFAULT 0,
  tax_cents INT>=0 DEFAULT 0,total_cents INT>=0,paid_cents INT>=0
  DEFAULT 0,due_date,status DEFAULT 'open',created_at,
  CHECK paid_cents<=total_cents)`
  Partial unique index: one non-voided tuition charge per
  (child_id, period) where kind='tuition' and period<>''.
- `payments(id,charge_id FK,payment_date,amount_cents INT>0,
  method DEFAULT 'cash',reference,voided INT 0/1 DEFAULT 0,notes,
  created_at)`
- `waitlist(id,child_id FK,desired_group_id FK NULL,applied_date,
  priority INT>=0 DEFAULT 0,status DEFAULT 'waiting',
  offer_expires DEFAULT '',notes,created_at)`
- `incidents(id,child_id FK,incident_date,incident_time DEFAULT '',
  incident_type DEFAULT 'other',severity DEFAULT 'low',description,
  action_taken,guardian_notified INT 0/1 DEFAULT 0,
  reported_by_staff_id FK NULL,created_at)`
- `documents(id,child_id FK,document_type DEFAULT 'other',title,
  issued_date DEFAULT '',expiry_date DEFAULT '',notes,created_at)`
- `daily_notes(id,child_id FK,note_date,nap_minutes INT>=0 DEFAULT 0,
  meal_quality DEFAULT '',mood DEFAULT '',note,created_at,
  UNIQUE(child_id,note_date))`

## services.py
All functions take `store` first, validate via domain, run inside
`store.transaction()`, return plain dicts (or lists of dicts), raise
NotFoundError for missing ids and ConflictError for rule conflicts.
Ids are validated positive ints.

Settings: `get_settings(store) -> dict`, `update_setting(store, key, value)`
(known keys only; validate tax_bp 0..10000, closing_time HH:MM,
late_grace_minutes 0..240, late_fee_per_15min_cents money string or
cents int string, document_warn_days 0..365, center_name/currency text).

CRUD create/list/get for: groups (`create_group(store, name,
age_min_months, age_max_months, capacity, ratio_children_per_staff=8,
notes="")`, `list_groups(store, active_only=False)`, `get_group`,
`set_group_active(store, group_id, active)`), staff (`create_staff(store,
full_name, role="assistant", email="", phone="",
certification_expiry="", notes="")`, `list_staff`, `get_staff`,
`set_staff_active`), guardians (`create_guardian`, `list_guardians`,
`get_guardian`), tuition plans (`create_tuition_plan(store, name,
monthly, registration="0", sibling_discount_bp=0, notes="")` money as
strings, `list_tuition_plans`, `get_tuition_plan`,
`set_tuition_plan_active`).

Assignments: `assign_staff(store, group_id, staff_id, start_date,
end_date="")` — staff and group must be active; same staff+group
overlapping assignment is a ConflictError (open end = infinity).
`list_group_staff(store, group_id=None, on_date=None)` rows include
group_name and staff_name. `end_staff_assignment(store, assignment_id,
end_date)`.

Children: `create_child(store, first_name, last_name, date_of_birth,
allergies="", medical_notes="", notes="")` starts as waitlist, no group.
`list_children(store, status=None, group_id=None)`, `get_child` (includes
group_name or None). `link_guardian(store, child_id, guardian_id,
relationship="", is_primary=False, can_pickup=True, emergency_order=0)`
— at most one primary per child: setting a new primary clears the old.
`list_child_guardians(store, child_id)` includes guardian name/phone.
`update_guardian_link(store, child_id, guardian_id, relationship=None,
is_primary=None, can_pickup=None, emergency_order=None)` updates only
the given fields of an existing link (e.g. revoking `can_pickup`);
setting `is_primary` clears the child's other primary flags. CLI:
`update-guardian-link CHILD_ID GUARDIAN_ID [--relationship X]
[--primary|--no-primary] [--can-pickup|--no-can-pickup]
[--emergency-order N]`.
`enroll_child(store, child_id, group_id, enrollment_date, plan_id=None)`
— child must be waitlist/withdrawn; group active; age in months on
enrollment_date within [age_min, age_max] inclusive; enrolled count in
group < capacity (checked inside the transaction); sets status enrolled,
group, enrollment_date; optional plan assignment starting same date;
marks any waiting/offered waitlist rows for the child accepted.
`withdraw_child(store, child_id, status="withdrawn")` status in
withdrawn/graduated; only an enrolled child can withdraw/graduate
(waitlist/withdrawn/graduated is a ConflictError); clears group; ends
open child_plans (end_date=today if start<=today else start_date).
`assign_plan(store, child_id, plan_id, start_date, end_date="")` — plan
active; overlapping child_plans for the child is a ConflictError.
`list_child_plans(store, child_id)` includes plan_name.

Attendance: `record_attendance(store, child_id, attendance_date,
check_in="", status="present", notes="")` — child must be enrolled;
attendance_date must be >= enrollment_date when set and not more than
366 days in the future; present requires check_in; absent/sick/vacation
require empty check_in; duplicate child+date is ConflictError.
`check_out(store, attendance_id, check_out_time, guardian_id)` — child
must still be enrolled; row must be present with check_in;
check_out must be after check_in; guardian must be linked to the child
with can_pickup=1, else ConflictError; sets status checked_out.
`list_attendance(store, attendance_date=None, child_id=None,
group_id=None)` includes child name. `late_pickup_minutes(store,
attendance_id) -> int` minutes past closing_time+grace (0 if none or
not checked out). `create_late_fee_charge(store, attendance_id,
due_date)` — fee = ceil(late_minutes/15) * late_fee_per_15min_cents;
ConflictError if late_minutes is 0 or a non-voided late_fee charge
already exists for that child with the exact description
`Late pickup YYYY-MM-DD`.

Billing: `create_charge(store, child_id, kind, description, amount,
due_date, period="", discount="0")` money strings; tax from settings
tax_bp applied to (amount-discount); total=amount-discount+tax;
discount<=amount. Tuition kind requires period; duplicate non-voided
tuition for child+period is ConflictError.
`generate_monthly_tuition(store, period, due_date) -> dict` with keys
created (list of charge dicts), skipped_child_ids: for every enrolled
child with a child_plan covering any day of the period, create a tuition
charge at plan monthly_cents unless one already exists (skip). An
inactive covering plan never bills new months: the child is skipped
and listed. Sibling discount: rank is counted only among siblings
actually billed in this run (sharing a primary guardian, ordered by
child id); the first billed sibling pays full, later billed siblings
get sibling_discount_bp of their own plan as discount. A skipped
sibling (no covering/active plan, or already billed) does not consume
the full-price slot. Children without a covering plan are skipped and
listed.
Idempotent: a second run creates nothing.
`record_payment(store, charge_id, payment_date, amount, method="cash",
reference="", notes="")` — charge not voided; amount>0; paid+amount must
not exceed total (ConflictError); updates paid_cents and status
(open/partially_paid/paid; a zero-total charge is paid).
`void_payment(store, payment_id)` — recomputes charge paid/status;
voiding twice, or voiding a payment on a voided charge, is
ConflictError. `void_charge(store, charge_id)` — only
when paid_cents=0. `list_charges(store, child_id=None, status=None,
period=None)`, `get_charge`, `list_payments(store, charge_id=None)`.
Charge dicts include balance_cents = total-paid and child_name.

Waitlist: `add_to_waitlist(store, child_id, applied_date,
desired_group_id=None, priority=0, notes="")` — child must be waitlist
status; one open (waiting/offered) row per child.
`list_waitlist(store, status=None)` ordered priority DESC, applied_date,
id; includes child name and desired group name.
`offer_waitlist_place(store, waitlist_id, offer_expires)`,
`decline_waitlist(store, waitlist_id)`, `expire_offers(store, on_date)
-> int` offered rows with offer_expires < on_date become expired.
`promote_from_waitlist(store, waitlist_id, enrollment_date, plan_id=None)`
— enrolls into desired_group (required) reusing enroll_child rules; an
offered row whose offer_expires is before enrollment_date is rejected.

Incidents/documents/notes: `record_incident(store, child_id,
incident_date, description, incident_type="other", severity="low",
incident_time="", action_taken="", guardian_notified=False,
reported_by_staff_id=None)`, `list_incidents(store, child_id=None,
severity=None)`. `add_document(store, child_id, title,
document_type="other", issued_date="", expiry_date="", notes="")`
expiry>=issued when both present. `list_documents(store, child_id=None)`.
`record_daily_note(store, child_id, note_date, nap_minutes=0,
meal_quality="", mood="", note="")` upsert on child+date.
`list_daily_notes(store, child_id=None, note_date=None)`.

Demo: `load_demo(store) -> dict` only on a completely empty database
(no groups, staff, guardians, children or tuition plans),
fictional data: 3 groups, 4 staff, assignments, 4 guardians, 6 children
(4 enrolled across groups, 1 waitlist, 1 withdrawn), plans, attendance
for a fixed recent date, charges with one partial payment, a waitlist
row, an incident, documents (one expiring soon relative to a fixed
demo date is not required), daily notes. Returns counts dict.

## reports.py
Pure read functions returning dicts/lists of dicts, money in cents:
- `dashboard(store, on_date=None)` keys: center_name, currency,
  children_by_status, groups (each: id,name,capacity,enrolled,
  occupancy_bp, staff_assigned, required_staff, ratio_ok),
  attendance_today {present,checked_out,absent,sick,vacation},
  open_balance_cents, overdue_balance_cents (due_date<on_date, not
  paid/voided), waitlist_waiting, expiring_documents (count within warn
  days), expired_documents, expiring_certifications, open_incidents_high
  (high severity in last 30 days), revenue_period_cents (payments in
  on_date's month, non-voided).
- `occupancy_report(store)` per group as above plus waitlist demand.
- `ratio_report(store, on_date=None)` per group enrolled, assigned staff
  (assignment covering on_date, staff active), required_staff =
  ceil(enrolled/ratio), ratio_ok, shortfall.
- `attendance_report(store, start_date, end_date)` per child counts by
  status and attendance_rate_bp = (present+checked_out)/total rows.
- `arrears_report(store, on_date=None)` charges with balance>0 and
  due_date<on_date, oldest first, with days_overdue and child/guardian
  primary contact.
- `billing_report(store, period)` totals billed/discount/tax/paid/
  balance for charges in period, by kind.
- `waitlist_report(store, on_date=None)` waiting/offered rows with
  waiting_days and age_months.
- `expiry_report(store, on_date=None)` documents and staff
  certifications expired or expiring within document_warn_days.
- `incident_report(store, start_date, end_date)` counts by type and
  severity plus rows.
- `children_report(store)` enrolled children with group, age_months
  today, primary guardian, plan name, open balance.

## io_csv.py
`TABLES` tuple of all table names. `export_csv(store, table) -> str`
header + rows ordered by id (settings by key), formula-injection guard:
prefix `'` when a cell starts with `=`, `+`, `-`, `@` or `|` (also
after leading whitespace/newlines), tab, CR, or LF.
`import_csv(store, table, text) -> int` atomic all-or-nothing: validate
header exactly matches table columns, domain-validate imported rows
against the existing database state (settings keys/values as in
`update_setting`; dates/enums/emails; enrolled children need a group,
within capacity and age bounds on enrollment_date; charge arithmetic
`total=amount-discount+tax`, `discount<=amount`, `paid<=total` and
status consistent with paid/total; non-voided payment sums equal
`paid_cents`; checked-out attendance needs check_in<check_out and a
pickup guardian linked with can_pickup=1; at most one primary guardian
per child; group/plan money, capacity, ratio and bp ranges; document/
incident/note/waitlist/plan/assignment dates with end>=start;
nap_minutes>=0), insert with explicit ids inside one transaction, any
error rolls back and raises ValidationError.
`export_all(store) -> dict[str,str]` reads all tables in one snapshot.
`import_all(store, mapping) -> dict[str,int]` in FK-safe order, single
transaction; tables present are replaced except `settings`, which
merges by key so a partial settings import never wipes defaults.

## cli.py
`main(argv=None) -> int`. Global `--db` before subcommand (env
`CHILDCAREDESK_DB`, default `childcaredesk.db`). Subcommands: `init`,
`demo`, `dashboard [--date]`, `settings`, `set KEY VALUE`,
`group add/list`, `staff add/list`, `guardian add/list`,
`plan add/list`, `child add/list/show`, `link-guardian`,
`update-guardian-link`,
`enroll`, `withdraw`, `assign-plan`, `assign-staff`,
`attendance record/list/check-out`, `charge add/list`,
`bill-month PERIOD --due DATE`, `pay`, `waitlist add/list/promote`,
`incident add/list`, `document add/list`, `note add/list`,
`report NAME` (occupancy|ratio|arrears|billing|waitlist|expiry|
incidents|children|attendance with date args), `export TABLE`,
`import TABLE FILE`, `serve [--host 127.0.0.1] [--port 8772]`.
Errors print `Error: ...` to stderr and return 1. Money in CLI output
formatted with format_cents. `serve` reads token from
`CHILDCAREDESK_TOKEN` env; if unset, generates one and prints the URL
with `?token=` once.

## web.py
`make_server(store, host, port, token)` and `serve(store, host, port,
token)` using http.server ThreadingHTTPServer. Token required: query
`?token=` sets an HttpOnly SameSite=Strict cookie; afterwards cookie or
`Authorization: Bearer` header. Constant-time compare. Host header must
be localhost/127.0.0.1/[::1] (with optional port) unless host is not
loopback. Security headers on every response: Content-Security-Policy
default-src 'none'; style-src 'unsafe-inline'; form-action 'self';
base-uri 'none'; frame-ancestors 'none'. X-Content-Type-Options nosniff,
Referrer-Policy no-referrer, X-Frame-Options DENY. All user data
HTML-escaped. POST forms require CSRF token field derived from the auth
token (HMAC). Content-Length bounded (64 KiB), reject oversized.
Pages: `/` dashboard, `/groups`, `/children`, `/attendance`,
`/charges`, `/waitlist`, `/reports`. POST actions: check-out,
record payment, generate monthly tuition. English UI. No external
resources.

## Packaging / docs (English only)
`pyproject.toml` (setuptools, src layout, console script, no runtime
dependencies), `README.md` ($49, features, Windows install/run/build-exe,
quickstart with real commands, disclaimer), `docs/PRD.md`,
`docs/ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/USER_GUIDE.md`,
`docs/MEETING.md` (team meeting transcript written from the real build
roles and decisions), `docs/REPORT.md` (final test/packaging results,
filled by lead), `examples/demo-data.json` (fictional), `LICENSE`
(proprietary-style short license), `Makefile`, `Dockerfile`
(python:3.11-slim, non-root, token env required note).
