# ShiftDesk Pro — Functional Specification

Version 1.0.0. This document is the normative description of the data
model, business rules, CSV formats, and CLI surface. Where code and this
spec disagree, that is a bug in one of them; the test suite arbitrates.

## 1. Conventions

| Concept | Representation |
| --- | --- |
| Money | Integer cents (`hourly_rate_cents`, `cost_cents`). No floats in pay math. |
| Time of day | Integer minutes since midnight, `0..1440` (`1440` = `24:00`). |
| Dates | ISO strings `YYYY-MM-DD`; ranges are inclusive at both ends. |
| Weekday | Monday=0 .. Sunday=6 (Python convention). |
| Week | Monday-start. `week_start_of(date)` returns that week's Monday. |
| Skills | Short strings, max 40 chars, max 20 per employee. Skills are matching keys: the domain strips and case-folds them on construction, so CLI, web, CSV and API entry all agree (`POS` = `pos`). `;` is rejected in a skill (it is the CSV separator). |
| Names/roles | Non-empty after stripping, max 120 chars. Names keep their case; roles are matching keys and are stripped + case-folded by the domain (`Cashier` = `cashier`) at every entry point. C0 control characters (including ESC, newline, tab) are rejected in names, roles, skills and time-off reasons. Ids must fit SQLite's signed 64-bit range. |
| Shifts | Same-day only: `end_min > start_min`, never crossing midnight. |

All domain objects are frozen dataclasses that validate on construction
and raise `ValidationError` (a `ShiftDeskError`) on bad input, so invalid
state cannot be represented. Booleans are rejected where integers are
required (Python's `bool` is an `int` subclass; the domain checks for it).

## 2. Data model

### Employee
`id`, `name`, `role`, `skills` (tuple of str), `hourly_rate_cents`
(0..1,000,000), `max_weekly_minutes` (0..10,080; `0` means *no cap* for
eligibility), `active` (bool, default true). Inactive employees are never
auto-assigned and fail eligibility.

### Availability
`employee_id`, `weekday`, `start_min`, `end_min`. One row per window;
multiple windows per weekday model split days. The store replaces an
employee's whole availability set atomically (`set_availability`); the CLI
merges additively on top of that (see §7).

### TimeOff
`id`, `employee_id`, `start_date`, `end_date` (inclusive, end >= start),
`reason` (max 500 chars), `status` in `pending | approved | rejected`.

### ShiftTemplate
`id`, `name`, `role`, `weekday`, `start_min`, `end_min`, `headcount`
(1..100), `required_skill` (single skill string or `None`).

### Shift
`id`, `date`, `template_id` (nullable), `role`, `start_min`, `end_min`,
`headcount`, `required_skill`, `status` in `open | published | cancelled`.
Generated shifts start as `open`; `publish` moves them to `published`.
Auto-assignment fills `open` and `published` shifts, never `cancelled`.

### Assignment
`id`, `shift_id`, `employee_id`, `status` in
`assigned | confirmed | declined`. `assigned` and `confirmed` are *active*
(they occupy headcount and count for hours/cost); `declined` frees the
slot and is *final* for that employee/shift: auto-assignment and swaps
never re-assign someone who declined, and a manual re-assignment needs
`force=True` (manager override). `(shift_id, employee_id)` is unique in
the database.

### SwapRequest
`id`, `assignment_id`, `from_employee_id`, `to_employee_id` (nullable =
open swap anyone eligible may take), `status` in
`pending | approved | rejected | cancelled`.

### Storage
SQLite tables mirror the model (`employees`, `availability`, `time_off`,
`shift_templates`, `shifts`, `assignments`, `swap_requests`) with foreign
keys enforced, CHECK constraints mirroring domain bounds, skills stored as
JSON text, WAL journaling for file databases, and indexes on the foreign
keys and shift date. All queries are parameterized.

## 3. Eligibility rules

`Scheduler.eligibility(employee, shift)` returns `(True, "ok")` or
`(False, reason)`, checking in this order:

0. The shift is not `cancelled`, and the employee has not declined this
   shift (a decline is final unless a manager forces a manual assign).
1. Employee is active.
2. Employee role exactly equals shift role.
3. If the shift has a `required_skill`, the employee has it.
4. A single availability window on the shift's weekday fully covers the
   shift (`window.start <= shift.start` and `shift.end <= window.end`).
   Adjacent windows do not combine.
5. No **approved** time off covers the shift date (pending/rejected do not block).
6. No overlapping active assignment that date. Overlap is half-open:
   a shift ending at 13:00 and another starting at 13:00 do not overlap,
   so back-to-back shifts are allowed. Already holding the same shift is
   reported distinctly.
7. Weekly cap: minutes already actively assigned in the shift's
   Monday-start week plus this shift must not exceed
   `max_weekly_minutes` (skipped when the cap is 0).

Assignment integrity rules apply **even with `force=True`**: the shift
must not be cancelled, the employee must not already hold an active
assignment on it, and active assignments must be below `headcount`.
`force` skips only the eligibility checks above (including a prior
decline of the shift, which it revives) — it is the manager's explicit
override, never used by auto-assignment or swaps.

## 4. Scheduling operations

### Generate shifts
`generate_shifts(date_from, date_to)` creates one shift per template whose
weekday falls in the inclusive range, copying role/times/headcount/skill.
It is **idempotent**: a template/date pair that already has a shift is
skipped. Returns `{"created": n, "skipped_existing": m}`. Runs in one
transaction.

### Publish
`publish_range(date_from, date_to)` marks every `open` shift in the range
`published` in one transaction. Already-published shifts are skipped and
`cancelled` shifts are never resurrected. Returns
`{"published": n, "skipped_published": m, "skipped_cancelled": k,
"total": t}`. The CLI `publish` command and the web publish action both
use it.

### Auto-assign
`auto_assign(date_from, date_to)` greedily fills open/published shifts:

- Order: by date, then start time; shifts starting together are ordered
  **scarcest-first** (fewest role/skill-eligible employees), so
  hard-to-fill shifts get first pick of the pool.
- Candidate scoring: fewest minutes already assigned that week (fairness),
  then lower hourly rate (cost), then employee id (determinism).
- Every eligibility and integrity rule is respected; caps are never exceeded.
- Returns `{"assigned": n, "assignments": [...], "unfilled": [...]}` where
  each unfilled entry carries `shift_id`, `date`, `role`, `missing`, and
  `reasons` (a count per eligibility failure reason across the roster).
- The whole run is one transaction: it either lands completely or not at all.

This is a greedy heuristic, not a global optimizer: it can leave a slot
unfilled that a solver might fill by reshuffling earlier choices. Manual
assign/swap is the corrective tool. (Rationale: [MEETING.md](MEETING.md).)

### Manual assignment lifecycle
- `assign(shift_id, employee_id, force=False)` → `Assignment` (`assigned`).
- `unassign(assignment_id)` deletes the assignment, freeing the slot.
- `confirm_assignment` / `decline_assignment`: idempotent when already in
  the target status; a declined assignment cannot later be confirmed.
  Declining frees headcount, and the declined employee can only be put
  back on that shift by a manual `assign(..., force=True)`.

### Swap lifecycle
`pending -> approved | rejected | cancelled`; terminal states are final
(re-applying the same terminal transition is idempotent, crossing to a
different one is a conflict).

- `request_swap(assignment_id, to_employee_id=None)`: only active
  (`assigned`/`confirmed`) assignments can be swapped, and never on a
  `cancelled` shift; at most one pending swap per assignment; target, if
  given, must exist and differ from the current holder.
- `approve_swap(swap_id)`: rejected if the shift has been cancelled;
  revalidates the target's eligibility **at approval time** (so an
  employee who declined the shift cannot receive it via a swap, directed
  or open). For an open swap, picks the best eligible employee with
  the auto-assign scoring (excluding the current holder); if nobody is
  eligible, raises `ConflictError` and the swap **stays pending**. On
  success the old assignment is deleted and a new one created for the
  replacement (same status) in the same transaction, so headcount is
  unchanged throughout.
- `reject_swap` / `cancel_swap`: assignment unchanged.

### Time-off lifecycle
`pending -> approved | rejected`; terminal states are final.

- `request_time_off(employee_id, start, end, reason="")` creates a pending request.
- `approve_time_off(id)` always succeeds for a pending request (managers
  may reassign later) and returns the request plus
  `conflicting_assignments`: ids of active assignments the employee
  already holds inside the approved window, so they can be swapped or
  unassigned. Approval does not delete those assignments.
- `reject_time_off(id)` leaves everything unchanged.
- Only approved time off blocks future assignment (rule 5 in §3).

### Labor cost and overtime
`labor_cost(date_from, date_to)` counts active assignments on
non-cancelled shifts in range. Overtime is per Monday-start week:
minutes beyond **2400 (40 h)** in a week are paid at **1.5x** the hourly
rate. Weeks are clipped to the requested range, so a partial week at a
range edge counts only the minutes inside the range (and therefore may
show no overtime even if the full calendar week had some — query whole
weeks for payroll-style figures).

Cost math is integer cents. Per employee-week:

```
cost = round_half_up((2*regular_minutes + 3*overtime_minutes)
                     * hourly_rate_cents / 120)
```

(the 3/2 factor folded into the numerator), rounded half-up **once per
employee-week**, then summed. Returns per-employee minutes / regular /
overtime / cost plus totals. Exactly 40 h in a week incurs no overtime.

### Coverage and hours
- `coverage(date_from, date_to)`: per-shift needed/assigned/missing plus a
  summary; cancelled shifts are counted separately and excluded from
  headcount figures.
- `employee_hours(employee_id, date_from, date_to)`: the employee's active
  shifts and total minutes in range.

### Demo seed
`seed_demo(store)` creates the fictional dataset described in
`examples/demo-data.json` (8 "Demo" employees, availability, 6 templates,
two weeks of shifts from next Monday, auto-assignments, one pending open
swap, one pending time-off request). If any employees already exist it
creates nothing and returns `{"seeded": False, ...}`.

## 5. Reports (Markdown)

All reports escape user-controlled text for Markdown (the special
characters `\ | \` * _ [ ] < > #` are backslash-escaped and newlines become
`<br>`, so a name cannot break a table or inject formatting).

Report date ranges are capped at **366 days** (`ValidationError`
beyond that, in the report functions, the CLI and the web reports page),
so a typo cannot render an unbounded report.

- `weekly_schedule_md(store, week_start)`: one table per day of that
  Monday-start week — shift, role, time, required skill, assigned names,
  filled/headcount, missing, status — plus a week total. Cancelled
  shifts are listed but excluded from the week-total slot counts.
- `coverage_md(store, date_from, date_to)`: per-day shifts/slots/filled/
  missing/coverage %, plus a total row.
- `labor_cost_md(store, date_from, date_to)`: per-employee hours and cost
  plus a total, using §4 cost rules.
- `employee_hours_md(store, employee_id, date_from, date_to)`: one
  employee's shifts, total hours, and estimated pay computed with the
  §4 labor-cost rules (weekly overtime premium included). An unknown
  employee id raises `NotFoundError`.
- `dashboard_md(store)`: active employees, shifts and unfilled slots in
  the next 7 days, pending swaps/time-off, projected cost of the current
  week.

## 6. CSV formats

UTF-8, comma-separated, header row required, `\r\n` or `\n` line endings
accepted. At most 5,000 data rows per import; every cell is length-capped;
integers are parsed strictly (optional sign + digits, bounded range).

### Employees
Header: `id,name,role,skills,hourly_rate_cents,max_weekly_minutes,active`
(the `id` column may be omitted on import; on export it is written for
reference and ignored on import — new ids are always assigned).
`skills` is `;`-separated; `active` is `true`/`false`.

### Templates
Header: `id,name,role,weekday,start_min,end_min,headcount,required_skill`
(same `id` policy). `weekday` is Monday=0..Sunday=6; times are minutes
since midnight; `required_skill` may be empty.

### Import semantics
- A wrong header or an over-long file raises `ValidationError` before
  anything is imported.
- Otherwise import is row-by-row: valid rows land (each in its own
  transaction), invalid rows are reported as `{"row": line, "error": msg}`
  with 1-based line numbers (header is row 1). The CLI prints the summary
  and exits 1 if any row failed.
- Importing the same file twice creates duplicates. There is no upsert.
- Availability, shifts, assignments, swaps, and time off are not part of
  CSV interchange in v1.

### Formula-injection guard
On export, a text cell starting with `=`, `+`, `-`, `@`, tab, or carriage
return is prefixed with a single quote so spreadsheet applications treat
it as text, not a formula. A value already starting with quotes followed
by a formula character (e.g. `'=cmd`) gets one more quote; import removes
exactly one guard quote, so an export/import round trip preserves every
original value exactly (`=cmd`, `'=cmd`, `''=cmd`, ...).

## 7. CLI reference

`shiftdesk [--db PATH] COMMAND ...` — the global `--db` (default
`shiftdesk.db`) comes before the subcommand. `python -m shiftdesk` is
equivalent. Exit codes: `0` success; `1` expected error (message
`Error: ...` on stderr, no traceback) including partial CSV import;
`2` usage error (argparse, help on stderr).

Input rules: dates strict `YYYY-MM-DD`; times strict zero-padded 24-hour
`HH:MM` (`24:00` accepted only as an end time); weekdays `0`–`6` or
`mon`..`sun` (full names ok), repeatable and/or comma-separated where
shown; skills `;`-separated; roles/skills are stripped and case-folded
by the domain, identically for CLI, web and CSV entry. CSV import files
over 5 MB are rejected before being read.

| Command | Purpose |
| --- | --- |
| `init` | Create database file and schema (idempotent). |
| `seed-demo` | Load fictional demo data (no-op if employees exist). |
| `dashboard` | Markdown dashboard summary. |
| `employee add --name N [--role R] [--skills a;b] [--rate-cents C] [--max-weekly-minutes M]` | Add employee (defaults: role `general`, no skills, rate 0, cap 2400). |
| `employee list` | List employees with role, skills, rate, cap. |
| `availability set --employee ID --weekday DAY [--weekday DAY...] --start HH:MM --end HH:MM` | Add window(s). Repeatable/comma weekdays; additive across calls (existing windows are kept, exact duplicates dropped). |
| `availability list [--employee ID]` | List windows. |
| `template add --name N --weekday DAY... --start HH:MM --end HH:MM [--role R] [--skill S] [--headcount H]` | Add template(s), one per weekday. At most one required skill. |
| `template list` | List templates. |
| `generate --from D --to D` | Generate shifts from templates (idempotent). |
| `auto-assign --from D --to D` | Fill shifts fairly; report unfilled reasons. |
| `shifts list --from D --to D` | List shifts with status and assigned employee/assignment ids. |
| `assign --shift ID --employee ID [--force]` | Assign; `--force` skips eligibility only. |
| `unassign --assignment ID` | Delete an assignment. |
| `confirm --assignment ID` / `decline --assignment ID` | Assignment lifecycle. |
| `publish --from D --to D` | Atomically mark all `open` shifts in range `published`; cancelled shifts stay cancelled. |
| `swap request --assignment ID [--to-employee ID]` | Request swap (open if no target). |
| `swap approve|reject|cancel --swap ID` | Decide a swap. |
| `swap list` | List swap requests. |
| `time-off request --employee ID --from D --to D [--reason TEXT]` | Request time off. |
| `time-off approve|reject --time-off ID` | Decide; approval warns about conflicting assignments. |
| `time-off list [--employee ID]` | List time-off requests. |
| `report schedule|coverage|cost|hours [--week D \| --from D --to D] [--employee ID]` | Markdown report. `--week` takes any date in the week; default is the current week. `hours` without `--employee` prints one section per employee. |
| `export employees\|templates [--out FILE]` | CSV to stdout or file. |
| `import employees\|templates --in FILE` | CSV import; exit 1 if any row failed. |
| `serve [--host H] [--port P] [--allowed-host HOST...]` | Web UI. Token from `SHIFT_DESK_TOKEN` env only; refuses to start without one of at least 32 characters. Defaults `127.0.0.1:8000`. |

## 8. Web UI surface

Routes (all behind authentication except `/login`): `/` dashboard,
`/employees` (list + add), `/schedule` (week view; generate / auto-assign /
publish actions), `/shifts` (assign/unassign), `/swaps` (approve/reject),
`/time-off` (request/approve/reject), `/reports`, `/logout`. Only GET and
POST are accepted. Security behavior is specified in
[SECURITY.md](SECURITY.md).

## 9. Error model

All expected failures derive from `ShiftDeskError`:
`ValidationError` (bad input), `NotFoundError` (missing record),
`ConflictError` (state conflict: duplicate, full shift, illegal lifecycle
transition, ineligible assignment), `AuthError` (web authentication).
The CLI maps them to `Error: <message>` + exit 1; the web UI maps them to
clean error pages without tracebacks. SQLite lock contention is mapped
to `ConflictError` ("database is busy; please retry") by the store, and
the CLI also catches raw `sqlite3.Error` / `UnicodeDecodeError` as clean
`Error: ...` exit 1. Nested store transactions run under SAVEPOINTs: an
inner failure rolls back only the inner block.
