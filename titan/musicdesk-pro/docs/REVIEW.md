# MusicDesk Pro — Independent Review

Reviewer role: independent reviewer (no code was changed by this review).
Date: 2026-12-20. Scope: `services.py`, `domain.py`, `store.py`, `cli.py`,
`web.py`, `io_csv.py`, `reports.py`, README, and the three `.bat` files.

## Verdict

**Score: 6.5 / 10 — not ready to ship as-is.**

The core is genuinely well built (see "What is solid"), and the builder's
claim checks out: `PYTHONPATH=src python3 -m unittest discover -s tests`
runs **266 tests, all passing** (verified independently, 2.7 s). However,
probing with small reproduction scripts confirmed several ways to mint
free lesson credits, bypass enrollment cancellation, misstate rental
money, and restore a corrupt snapshot over good data. Those are exactly
the invariants the README advertises ("credits cannot be duplicated",
"never both a refund and a make-up"), so they must be fixed before sale.

Findings: **4 critical, 16 major, 11 minor.** Every finding below was
reproduced against an in-memory store unless marked as code inspection.

---

## Critical

### C1. Attendance changes mint unlimited make-up credits
`src/musicdesk/services.py:1281` (`mark_attendance`, esp. 1303-1311),
`services.py:1123` (`_settle_participant_cancellation`), `services.py:1194`

`mark_attendance` grants a make-up credit whenever attendance becomes
`excused` from anything else, but changing attendance *away* from
`excused` never revokes it, and cancellation settlement never checks
whether a make-up was already granted for that place.

Reproductions (one booked credit each):
- `excused → present → excused → absent → excused` ⇒ **3 make-up credits**
  from 1 consumed credit (`credits_remaining` correctly 9/10, so the
  duplication is invisible in the enrollment balance).
- Mark `excused`, then timely-cancel the lesson ⇒ **2 make-up credits**.
- Mark `present`, then teacher-cancel ⇒ make-up credit granted to a
  student who already attended.
- Same flip-flop works on a *completed* lesson (2 credits minted after
  the lesson was taught and counted for payroll).

Fix: make attendance settlement a state machine with a recorded
settlement per `lesson_students` row (e.g. `makeup_credit_id` granted for
excused, voided/revoked when attendance leaves `excused` if still
`available`; block cancellation settlement for places already settled,
and block cancelling a place marked `present`/`late`).

### C2. `set_enrollment_status` bypasses cancellation; credits adjustable on dead enrollments
`src/musicdesk/services.py:542`, `services.py:597`

`set_enrollment_status(eid, "cancelled")` succeeds even with future
scheduled lessons, forfeits no credits, and writes off no invoice —
unlike `cancel_enrollment` (555), which enforces all three. Reproduced:
status `cancelled`, 9 credits remaining, full 100000 balance still open,
lesson still `scheduled`. Afterwards `adjust_credits(eid, +5)` happily
raises the cancelled enrollment to 14 credits, and
`expired → active` is allowed with no expiry-date change.

Fix: route `"cancelled"` through `cancel_enrollment` (or reject it in
`set_enrollment_status`); reject `adjust_credits` on
cancelled/completed enrollments; define an explicit transition table.

### C3. Rental deposits: phantom refunds and deposit counted as revenue
`src/musicdesk/services.py:1986` (`rent_instrument`),
`services.py:2092` (`return_instrument`), `src/musicdesk/reports.py:146`

- Rent with `paid_cents=0` (deposit 30000, rent 8000), return on time:
  `deposit_refund_cents = 30000` is recorded although the deposit was
  never paid, and the invoice still shows the full 38000 balance. The
  studio now "owes" a refund it never received, on top of the debt.
- When paid in full, the deposit is inside the invoice total, so
  `revenue_by_month` / `revenue_by_instrument` report rent **+ deposit**
  as cash revenue and invoiced revenue; the deposit refund on return is
  never recorded as a payment/refund, and late/damage deductions taken
  from the deposit never become revenue either. Reproduced: 5 days late
  (2500 fee), refund 27500, cash revenue still 38000 with no offsetting
  entry.

Fix: track deposit separately from revenue (own invoice kind or a
liability field excluded from revenue reports), cap the refund at the
deposit amount actually paid, and record refund/deduction movements as
payment rows so cash reports reconcile.

### C4. Snapshot restore accepts corrupt/partial data and can wipe the database
`src/musicdesk/store.py:296` (`replace_all`), `services.py:2363` (`restore`)

Column-name and foreign-key checks exist, but there is no value/type
validation, no version check, and missing tables are treated as empty:

- Restoring `credits_remaining = -50`, `paid_cents = 999999` on a 100000
  invoice: accepted; balance becomes **-899999**.
- Restoring `{"version": 999, "tables": {"students": [...]}}`: accepted,
  **all other tables deleted** (teachers 1 → 0). A truncated backup
  silently destroys the rest of the data.
- `capacity: "abc"` in a room row: accepted (SQLite type affinity stores
  text in an INTEGER column); later arithmetic on it will crash.
- A snapshot violating a UNIQUE constraint raises raw
  `sqlite3.IntegrityError`, which the CLI does not catch (traceback);
  the transaction does roll back correctly (verified: data intact).

Fix: require all tables present (or explicit opt-in for partial),
check `version`, validate types/ranges/statuses per column (or add CHECK
constraints to the schema), and wrap `sqlite3.Error` into `MusicError`.

---

## Major

### M1. Re-generating a recurring slot after cancellation double-consumes credits
`src/musicdesk/services.py:1560`, esp. 1587-1591

The idempotency check only skips `scheduled`/`completed` occurrences.
Generate → teacher-cancel (make-up granted) → generate same range again
creates a **new lesson and consumes a second enrollment credit**, while
the make-up credit also remains. README/REPORT claim generation is
idempotent. Fix: treat a cancelled occurrence as generated (report it
as skipped with its status), or require an explicit `regenerate` flag.

### M2. Joining a lesson bypasses the one-student rule for private/makeup/trial
`src/musicdesk/services.py:1001` (`add_student_to_lesson`)

`create_lesson` rejects >1 participant for `private`/`makeup`/`trial`,
but a private lesson created with `capacity=5` accepts a second student
via `add_student_to_lesson` (reproduced: private lesson with 2 students).
Fix: enforce kind/capacity rules on join (private/makeup/trial capacity
is effectively 1).

### M3. A participant can carry both an enrollment and a make-up credit
`src/musicdesk/services.py:851` (`_validate_credit_source`),
`services.py:903` (`_attach_student`)

With both ids given, validation returns after the make-up check and only
the make-up is consumed, yet `enrollment_id` is stored on the place.
Consequences reproduced: enrollment credits untouched (correct for the
make-up) but `revenue_by_teacher` counts the enrollment's per-lesson
value as earned for a make-up-funded place, and excused attendance on
such a place grants a fresh make-up while the original stays used.
Fix: reject both-sources in `_normalize_participants`/validation.

### M4. Make-up-funded lessons lose their credit on excused absence / no-consume late cancel
`src/musicdesk/services.py:1303`, `services.py:1123` (branch at ~1151)

- Excused absence on a lesson paid with a make-up credit: nothing is
  released and no new credit is granted — the credit is simply gone
  (enrollment-funded places get a make-up; make-up-funded places don't).
- Late student cancel with `late_cancel_consumes_credit=0` on a
  make-up-funded lesson: the make-up stays `used`, although policy says
  the credit is not consumed (enrollment-funded places are refunded).

Fix: mirror the timely-cancel release logic in both paths.

### M5. Group-lesson `cancellation_fee_cents` under-records fees
`src/musicdesk/services.py:1232` (`cancel_student_from_lesson`)

Fee invoices are created correctly per student, but the lesson row's
`cancellation_fee_cents` is only updated when the *last* student leaves,
and only by that student's fee. Reproduced: two late leavers, two 2000
fee invoices, lesson row shows 2000 (and 0 after the first leaver).
Fix: accumulate the fee on every leave.

### M6. Payroll is retroactively rewritten by rate and policy changes
`src/musicdesk/reports.py:75` (rate read at ~79/92),
`reports.py:131` (`_was_late_cancellation`, ~139)

Payroll uses the teacher's *current* hourly rate and the *current*
`free_cancel_hours` to classify past cancellations; neither is
snapshotted on the lesson. Reproduced: raising a rate 12000 → 24000
doubled last month's payroll (9000 → 18000); changing
`free_cancel_hours` 24 → 12 turned a paid late cancellation into an
unpaid timely one (9000 → 0). Fix: snapshot rate (and late/timely
outcome) on the lesson at completion/cancellation time.

### M7. Earned revenue ignores make-up lessons; empty lessons still pay
`src/musicdesk/reports.py:208`, `reports.py:75`

A completed make-up lesson (the normal end of the cancellation flow) has
`enrollment_id = NULL` on its place, so it lands in `unpriced_places`
with 0 earned — earned revenue systematically understates every
rescheduled lesson (reproduced). Conversely, a completed lesson with
**zero students** counts as taught and pays the teacher (45 min ⇒ 9000
reproduced). Fix: value make-up places via the make-up credit's
enrollment; decide and document empty-lesson payroll (at minimum flag
it).

### M8. `avg_practice_minutes_per_day_x100` is 100× too large
`src/musicdesk/reports.py:334`

It calls `percent_x100(total_minutes, span_days)`, which computes
`total/span × 10000`. Reproduced: 90 minutes over 10 days ⇒ `90000`
instead of `900` (9.00 min/day × 100). Fix:
`round_half_up_div(total_minutes * 100, span_days)`.

### M9. CSV lessons export cannot be re-imported; imports are not idempotent
`src/musicdesk/io_csv.py:161` (esp. 192-194), `io_csv.py:248`

Exported lesson rows contain both `ends_at` and `duration_minutes`;
`_import_lesson` passes both to `create_lesson`, which rejects every
row ("Give either ends_at or duration_minutes, not both") — reproduced
with the product's own export. The exported `status` is also ignored, so
a fixed importer would resurrect cancelled/completed lessons as new
scheduled bookings consuming fresh credits. Separately, re-importing
the same payments file double-pays (1000 → 2000 reproduced) and
re-importing students without a guardian phone duplicates them; there
is no idempotency key or warning. Fix: importer should prefer `ends_at`
and drop `duration_minutes`; skip/reject non-scheduled lesson rows;
document (or guard) duplicate imports.

### M10. CSV export is vulnerable to spreadsheet formula injection
`src/musicdesk/io_csv.py:91`

Cell values are written verbatim. A student named
`=2+2+cmd|' /C calc'!A0` exports as a live formula cell (reproduced in
the students export). Fix: prefix cells starting with `=`, `+`, `-`,
`@`, tab or CR with a single quote (standard CSV-injection defence).

### M11. Reschedule bypasses expiry and duration rules
`src/musicdesk/services.py:1053` (`reschedule_lesson`)

No re-validation of enrollment/makeup expiry, participant status, or
the 10-480 minute duration bounds. Reproduced: lesson moved past its
enrollment expiry (2027-12-31 → 2028-06-01), shrunk to 5 minutes, and
`duration_minutes=0` silently ignored (kept previous duration). Fix:
reuse `create_lesson`'s validation for the new slot.

### M12. Recurring-slot validation gaps create slots that can never generate
`src/musicdesk/services.py:1421` (`add_recurring_slot`)

No duration bounds (a 13-hour 08:00-21:00 slot is accepted, then every
generation is skipped for exceeding 480 minutes — reproduced), no
piano-room check (piano slot in a no-piano room accepted), `kind=
"makeup"` slots accepted although generation can never supply a
make-up credit, and enrollment status/expiry/plan-instrument are not
checked at slot creation. Fix: validate at slot creation with the same
rules as `create_lesson`.

### M13. `grant_makeup_credit` crashes or accepts nonsense
`src/musicdesk/services.py:1388`

Nonexistent `enrollment_id` ⇒ raw `sqlite3.IntegrityError` (CLI
traceback); an enrollment belonging to a *different* student is
accepted; `expires_on` in the past is accepted, creating an
already-expired "available" credit. Fix: existence/ownership/date
validation like `_validate_credit_source`.

### M14. `cancel_enrollment` guard and make-up leftovers
`src/musicdesk/services.py:555`

The "future lessons" guard only counts `scheduled` + `pending` places,
so a scheduled lesson whose attendance was pre-marked `present` does
not block cancellation (reproduced). Available make-up credits issued
from the enrollment also remain bookable after cancellation
(reproduced). Fix: count all non-cancelled places on scheduled lessons;
void outstanding make-up credits (or document why not).

### M15. CLI tracebacks on ordinary errors
`src/musicdesk/cli.py:632-635`, `src/musicdesk/web.py:290`

`Store(args.db)` is constructed *outside* the `try`, so `--db` pointing
at a directory (or an unwritable path) dumps a raw
`sqlite3.OperationalError` traceback. `serve --port 99999` dumps
`OverflowError`. Other `sqlite3.Error`s (see C4, M13) are likewise
uncaught — `main` only handles `MusicError`, `OSError`, `ValueError`.
Fix: move store creation inside the `try`, catch `sqlite3.Error` and
`OverflowError`, validate the port range.

### M16. README overstates CLI coverage; backup is not a consistent snapshot
`README.md` ("CLI covering every flow above"), `services.py:2356`,
`src/musicdesk/store.py:293`

There is no CLI command to update a student/teacher (including the
hourly rate), room or plan, expire enrollments/make-up credits, view
the credit ledger, list sales, edit/delete practice logs, or change a
rental instrument's status — several documented flows are API-only.
Also `backup()` dumps tables one query at a time with the lock released
between tables, so a concurrent write can produce a cross-table
inconsistent snapshot (restore may then fail its FK check). Fix: add
the missing commands or soften the claim; dump inside one read
transaction.

---

## Minor

1. **Update-path validation gaps** (`services.py:190`, `services.py:404`):
   `update_student` accepts a future birthdate (add rejects it), skips
   the duplicate check, and allows 2000-char phone fields;
   `update_plan` accepts `lesson_minutes=9999` (add caps at 480).
2. **Teacher with no instruments teaches everything**
   (`services.py:655`): empty instrument list disables the check, so a
   teacher with no listed instruments can be booked for "didgeridoo"
   (reproduced) — contradicts the README's "cannot be booked for an
   instrument they do not teach". Document or require instruments.
3. **Drums rooms not enforced** (`services.py:736` area): piano lessons
   require a piano room, but a drums lesson books fine into a no-drums
   room despite the `has_drums` flag.
4. **Silent empty results for bogus filters**: `list_lessons(status=
   "bogus")`, invoice/makeup/rental status filters return `[]` instead
   of a validation error (inconsistent with `require_choice` elsewhere).
5. **Search LIKE wildcards not escaped** (`services.py:174`):
   `search="%"` matches every student.
6. **Datetime parsing surprises** (`domain.py:182`): timezone offsets
   are stripped without conversion (`16:00+05:00` stored as 16:00
   local); a date-only lesson start becomes midnight.
7. **Lifecycle looseness**: paused students can enroll and rent; a
   `left` student can be sold accessories on credit; a lesson in 2030
   can be completed today; payments/refunds accept future dates;
   practice can be logged for left students and up to 1440 min *per
   instrument* per day. Individually defensible, collectively worth a
   policy pass.
8. **Rental/sale loose ends**: return with empty `condition_in` resets
   the instrument condition to `"good"`; refunding a sale never
   restocks; there is no cancel-rental operation despite the
   `cancelled` status existing.
9. **Web details** (`web.py:290`, `web.py` lessons page): `serve(host=
   "::1")` is allow-listed but `ThreadingHTTPServer` is IPv4-only and
   raises `gaierror` (reproduced); the lessons heading says "to
   day+7" while the range excludes day+7; no `Host`-header check or
   security headers (acceptable for a read-only localhost tool, but
   DNS-rebinding could read the pages — worth one line in README);
   utilization can exceed 100% when outside-hours lessons exist
   (123.08% reproduced) with no note.
10. **Batch expiry not atomic** (`services.py:633` and
    `expire_makeup_credits`): one transaction per row; a crash mid-loop
    leaves a half-expired set (idempotent on re-run, so low impact).
11. **Packaging/docs nits**: `build-exe.bat` installs PyInstaller and the
    package into the system Python (unpinned, no venv) — works, but
    pollutes the machine; `install.bat`/`run.bat` are otherwise correct
    (offline, version check, error pause, exit-code propagation).
    README's "copy the SQLite file" advice ignores WAL sidecar files
    (`-wal`/`-shm`) while the app is running. CLI `lesson-add` silently
    converts `private` → `group` for multiple students (undocumented).

---

## What is solid

- **Test suite**: 266 tests, all passing, covering domain, conflicts,
  credits, money, reports, CSV, CLI, web, edge cases. (The gaps above
  are precisely the paths the tests don't flip-flop through.)
- **Conflict detection**: half-open interval overlap in SQL for
  teacher/room/student — back-to-back lessons correctly allowed
  (verified), touching recurring slots likewise; group capacity, room
  capacity, working hours, inactive teacher/room/student, and
  piano-room checks all enforced at booking.
- **Atomicity**: multi-row writes run in `BEGIN IMMEDIATE` transactions
  with state re-checked inside; a group booking where one student has
  no credits rolls back every participant (verified — no partial
  credit consumption, no orphan lesson). Stock and credit decrements
  use guarded `UPDATE ... WHERE qty >= ?` with rowcount checks.
- **Money handling**: integer cents everywhere, round-half-up payroll
  per lesson, overpayment/over-refund rejected, void only for unpaid
  invoices, partial payments supported.
- **Cancellation core policy** (single-shot paths): timely/teacher
  cancel converts the reserved credit to exactly one make-up (releasing
  the same credit for make-up-funded lessons), late cancel keeps the
  credit and can fee-invoice — the design is right; the holes are in
  *repeated* state changes (C1/M4).
- **Web dashboard**: read-only, binds localhost only and refuses other
  hosts, all interpolated values HTML-escaped (verified with script/img
  payloads in names, guardian and school name), 404/405/400 handling,
  no stack-trace leakage.
- **CSV import**: row-level errors with row numbers, valid rows still
  import, duplicate-student/teacher/SKU/serial guards on the paths that
  have natural keys; UTF-8-BOM tolerated.
- **Restore safety basics**: column-name whitelist prevents SQL
  injection via snapshot keys, FK check before commit, failed restore
  rolls back leaving data intact (verified).
- **README accuracy** (apart from M16): feature descriptions, settings,
  credit/cancellation/payroll/revenue/utilization definitions, demo
  flow and bat-file behaviour match the code; demo data is fictional;
  no personal data, no network calls, stdlib only.

## Recommended fix order

1. C1 + M3 + M4 (credit settlement state machine — one coherent fix).
2. C2 + M14 (enrollment lifecycle transitions).
3. C3 (deposit accounting) and C4 (restore validation).
4. M1, M2, M5, M8 (small, mechanical).
5. M6/M7 (payroll/earned snapshots), M9/M10 (CSV), M11-M13, M15/M16.
