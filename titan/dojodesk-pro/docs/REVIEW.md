# DojoDesk Pro — Independent Review

Reviewer: independent (did not write this code). Review only; nothing was
fixed. Method: read all source, ran the shipped test suite, then ran
throwaway adversarial probe scripts in `/tmp` (`dojo_probe_a.py`,
`dojo_probe_b.py`) plus CLI/web checks against a temp database. Every
finding below was reproduced or verified directly in code.

## Overall score: 6/10

The core engine is genuinely strong: 316 tests pass, money is integer
cents with correct half-up VAT, writes are serialized in
`BEGIN IMMEDIATE` transactions, overlaps/capacity/credit double-spend
are guarded, and the web dashboard escapes output and binds
127.0.0.1 only. It loses points for (a) no buyer-usable way to set up
a dojo (read-only dashboard, CLI cannot create instructors/areas/
class types/plans/sessions), (b) several safety gates that can be
bypassed at check-in / via discipline mismatch / missing date of
birth, (c) money consistency holes around voided invoices and paid
cancellations, and (d) a restore path that can silently wipe the
database. Fix the Criticals and this is a solid $49 product; as-is a
paying customer cannot actually run their dojo with it without
writing Python.

## Test suite result

`python3 -m unittest discover -s tests` → **Ran 316 tests in 2.480s,
OK** (exit 0), run by the reviewer on the shipped tree. README's
"316 tests" claim is accurate.

## Critical

### C1. Restore accepts an empty/partial backup and wipes the database; no schema-version check, no CLI confirmation
- Where: `src/dojodesk/io_csv.py:134` (`restore_backup`),
  `src/dojodesk/cli.py:91,179` (`restore` subcommand).
- Reproduction: seeded a DB via CLI, then
  `launcher.py --db t.db restore wipe.json` where `wipe.json` is
  `{"tables":{}}` → exit 0, `{"restored_tables": [], "rows": 0}`, and
  `list-students` afterwards returns `[]`. Settings are gone too
  (`get_settings()` → `{}`), so defaults silently change. Passing
  `{"schema_version": 999, "tables": {}}` is likewise accepted —
  `schema_version` is written by backup but never checked on restore.
  A backup missing some tables deletes those tables' rows and
  restores only what is present.
- Expected: reject backups with a missing/mismatched schema version
  or missing tables; CLI asks for confirmation (or requires a flag)
  before replacing all data, ideally after writing an automatic
  pre-restore backup.
- Fix direction: validate `schema_version == SCHEMA_VERSION` and
  `set(tables) == set(TABLES)` before touching the DB; add a
  `--yes` gate in the CLI.

### C2. Check-in re-checks only the waiver — medical, gear, status and session timing are all bypassable, and attendance can be farmed
- Where: `src/dojodesk/services.py:1112` (`check_in`); attendance
  feeds grading at `services.py:1256`.
- Reproduction 1: booked a sparring class while compliant, then set
  `medical_expires_on` to before the session,
  `protective_gear=False`, `status="suspended"` via
  `update_student`; `check_in` on the session day still succeeded.
- Reproduction 2: created a session 16 months in the future, booked
  pay-per-class, `check_in(now=<today>)` succeeded and
  `attendance_count` returned 1. Combined with grading (M6), a
  student can accumulate "classes attended" for sessions that have
  not happened.
- Expected: check-in re-runs the same safety gate as booking
  (`_check_student_safety`) as of the session date, and is only
  allowed in a sane window around the session start.
- Fix direction: call `_check_student_safety` in `check_in`; reject
  check-in before e.g. session day / after session end.

### C3. Voiding an invoice does not revoke what it bought — free membership credits, products and class spots
- Where: `src/dojodesk/services.py:536` (`void_invoice`); membership
  credits granted at sale in `sell_membership` (`services.py:557`).
- Reproduction: sold a 10-class pack, voided its (unpaid) invoice,
  then booked a class — booking confirmed, credit balance 9. Same
  pattern verified for a retail sale (stock stayed decremented,
  balance 0 after void) and a pay-per-class booking (check-in
  succeeded after voiding the booking invoice).
- Expected: voiding a membership/product/booking invoice either is
  blocked while the entitlement is live, or cancels the entitlement
  (membership cancelled / credits reversed / booking cancelled /
  stock returned).
- Fix direction: track invoice→entitlement links and reverse them on
  void, or refuse to void invoices referenced by active
  memberships/bookings.

### C4. A buyer cannot set up their own dojo: dashboard is read-only and the CLI cannot create core entities
- Where: `src/dojodesk/cli.py:22` (subcommands are only init,
  seed-demo, serve, add-student, list-*, book, check-in,
  cancel-booking, sell-membership, pay, balance, report, payroll,
  backup, restore, export, import, set-setting);
  `src/dojodesk/web.py:112` (GET-only handler; POST/HEAD return 501,
  verified live).
- Reproduction: `launcher.py --help` shows no way to add an
  instructor, area, class type, plan, session, product, grading
  exam, private lesson or seminar, and no way to cancel a session,
  freeze a membership, or record a grading result. The only
  populated starting point is the demo data; after that, normal
  operation requires writing Python against `DojoService`. There are
  also no update/deactivate methods at all for instructors, areas,
  class types, plans or products (only `update_student` exists), so
  the `active` flags and instructor `status` can never be changed
  through the product.
- Expected: README sells "complete management software" and a
  dashboard; a $49 buyer needs create/edit flows for the core
  entities in the dashboard or CLI.
- Fix direction: add CLI subcommands (cheapest) or dashboard forms
  for instructors/areas/class types/plans/sessions/products/exams,
  plus deactivate/update operations; disclose the read-only
  dashboard in README until then.

### C5. Restore accepts corrupt values (invalid rank/date, negative invoice) that break the app later; duplicate PKs crash with a raw traceback
- Where: `src/dojodesk/io_csv.py:134` (only unknown tables/columns
  and FK violations are validated; types, enums, ranges and dates
  are not).
- Reproduction: took a real backup, set a student's `rank="banana"`
  and `waiver_expires_on="not-a-date"` → restore succeeded; booking
  that student then raised `ValidationError: date is not a valid ISO
  date`. Restoring an invoice with `total_cents=-5000` succeeded and
  produced `balance_cents=-5000`. Restoring a backup with a
  duplicated student id raised uncaught
  `sqlite3.IntegrityError: UNIQUE constraint failed: students.id`
  (data rolled back intact, but the CLI prints a traceback because
  it only catches `DojoError`/`FileNotFoundError`, `cli.py:200`).
- Expected: restore validates row types/enums/ranges/dates (or at
  minimum converts DB errors into a clean `ValidationError`).
- Fix direction: per-table column type/enum checks before insert;
  wrap `sqlite3.Error` during restore into `ValidationError`.

## Major

### M1. Student discipline is never checked against the class discipline; instructor rank is never checked
- Where: `_check_student_safety` (`services.py:909`) checks waiver,
  rank, age, gear, medical, guardian — not discipline.
  `_create_session` (`services.py:745`) checks the instructor teaches
  the discipline but not the instructor's rank.
- Reproduction: a karate/green student booked a judo class taught by
  a white-belt instructor — confirmed. A private lesson with
  `discipline="judo"` for the karate student on a concrete floor
  also succeeded (`book_private_lesson`, `services.py:1197`, passes
  `class_type=None`, so no surface/sparring/weapons rules apply).
  A "Weapons seminar" on concrete with an uncertified instructor
  was created the same way (`create_seminar`, `services.py:1223`).
- Expected: booking requires the student's discipline to match the
  session discipline (or an explicit cross-training allowance);
  private lessons/seminars get the same surface/cert safety options
  as class types; instructor rank floor for teaching/examining.
- Fix direction: add discipline check in `_check_student_safety`;
  accept safety flags on private lessons/seminars and pass a
  synthetic class-type dict to `_create_session`.

### M2. Age gates are bypassed when date of birth is missing (max-age classes, minor/guardian rule)
- Where: `services.py:933` — the missing-DOB rejection only fires
  when `min_age` is set; a `max_age`-only class lets anyone in.
  The minor/guardian check (`services.py:955`) also only fires when
  DOB is known, and `add_student` allows no DOB at all.
- Reproduction: class type "Kids" with `max_age=12`, `min_age=0`;
  a student with no DOB booked it — confirmed.
- Expected: any age-restricted class (min or max) requires a DOB.
- Fix direction: `elif (min_age or max_age) and not dob: raise`.

### M3. Credit-only classes are free via pay-per-class when price is 0
- Where: `_book_in_txn` (`services.py:1015`): with
  `use_credits=False` it invoices `price_cents`; if that is 0, no
  invoice and no credits are charged.
- Reproduction: class type `price_cents=0, credit_cost=1`; student
  with no membership booked with `use_credits=False` — confirmed,
  `credits_used=0`, `invoice_id=None`. Via CLI this is
  `book <session> <student> --pay-per-class`.
- Expected: pay-per-class on a zero-price, credit-cost class is
  rejected (or credits are still required).
- Fix direction: if `not use_credits and price_cents == 0 and
  credit_cost > 0: raise ConflictError`.

### M4. A "membership" plan with credits > 0 sells an unusable product
- Where: `add_plan` (`services.py:400`) allows
  `kind="membership", credits=8`; `sell_membership` only grants
  ledger credits for `kind="pack"`, and `_membership_dict` treats
  it as non-unlimited because credits ≠ 0.
- Reproduction: created plan "Monthly8" (membership, 8 credits,
  8000¢), sold it → `credits_balance=0`, `unlimited=False`; booking
  then failed with "no usable membership/credits". The customer
  paid for 8 classes they can never use.
- Expected: either reject `credits > 0` for memberships at plan
  creation, or grant the credits.
- Fix direction: validate in `add_plan` (membership ⇒ credits == 0,
  or treat credited memberships like packs everywhere).

### M5. Paid cancellations keep the money with no refund record
- Where: `cancel_booking` (`services.py:1060`) and
  `cancel_session` (`services.py:878`) only void unpaid invoices.
- Reproduction: pay-per-class booking paid 2000¢, cancelled on time
  (policy says refund) → invoice stays `paid`, `paid_cents=2000`,
  balance 0, no credit note/refund anywhere. Same when the dojo
  cancels the whole session: paid invoice untouched.
- Expected: a refund/credit-note record (negative payment or credit
  memo) so revenue reports and the student's balance reflect money
  owed back.
- Fix direction: insert a refund payment row / credit invoice on
  on-time cancel and session cancel when `paid_cents > 0`.

### M6. Grading gates: suspended students, results before the exam, unpaid fees, and attendance counting
- Where: `register_for_grading` (`services.py:1327`),
  `record_grading_result` (`services.py:1380`),
  `attendance_count` (`services.py:1256`),
  `grading_eligibility` (`services.py:1269`).
- Reproductions (all succeeded): (1) a suspended student registered
  for a grading exam; (2) a pass was recorded 10 months before the
  exam date with the 5000¢ fee invoice still `open`, promoting
  green→blue and issuing `CERT-0001-0001`; (3) eligibility counted
  a judo seminar check-in toward a karate grading (attendance counts
  every checked-in booking regardless of kind/discipline, including
  seminars and private lessons); (4) a class attended **on**
  `last_grading_on` counts toward the next grade (`since` is
  inclusive), so classes from before/on the previous exam day
  double-count; (5) a future session checked in early (C2) counted
  toward registration for an earlier exam.
- Expected: registration requires active status; results only on/
  after the exam date; promotion blocked (or explicitly waived)
  while the fee is unpaid; attendance counts only classes of the
  exam discipline after the last grading date.
- Fix direction: status + date checks in register/record; filter
  attendance by session kind/discipline and `starts_at >
  last_grading_on`.
- Clean sub-areas: double promotion is correctly blocked (second
  pass with stale `from_rank` raises ConflictError); certificate
  numbers are unique per entry; target-rank and discipline mismatch
  on registration are enforced.

### M7. Grading exams double-book instructors and areas
- Where: `create_grading_exam` (`services.py:1290`) never calls
  `_check_session_conflicts` and exams have no duration/end time.
- Reproduction: created a class session and then two grading exams
  for the same instructor, same area, same start time — all three
  accepted.
- Expected: exams reserve instructor/area like sessions.
- Fix direction: give exams a duration and run the same conflict
  check (sessions + exams).

### M8. Freeze can permanently brick a membership
- Where: `unfreeze_membership` (`services.py:692`),
  `expire_memberships` (`services.py:715`).
- Reproduction: plan with 7 freeze-allowance days; froze on
  2026-02-02, tried to unfreeze 30 days later → ConflictError
  ("exceeds remaining allowance"), and every later attempt fails
  harder. `expire_memberships` only expires `active` rows, so the
  membership stays `frozen` forever with no recovery path.
- Expected: unfreeze after allowance expiry caps the extension at
  the allowance (or expires the membership), never a dead end.
- Fix direction: `days = min(days, remaining)` on unfreeze, and let
  the expiry sweep include frozen memberships past their (extended)
  expiry.

### M9. Credits split across packs cannot pay for a multi-credit class
- Where: `_find_credit_membership` (`services.py:637`) requires one
  membership whose balance covers the full cost.
- Reproduction: two 1-credit packs (`credit_balance` = 2), class
  with `credit_cost=2` → "no usable membership/credits".
- Expected: spend across memberships (oldest-expiring first), or at
  minimum document the limitation where credits are sold.
- Fix direction: allocate the spend across memberships in the
  ledger (booking needs to record multiple spends; refund must
  reverse each).

### M10. `update_student` skips most validation
- Where: `services.py:194` — only rank/discipline/status/email/gear
  and date *parseability* are checked.
- Reproductions (all accepted): `name=""`, `name=123` (stored as
  "123"), `waiver_expires_on` before `waiver_signed_on`, and
  `rank="black-5dan"` straight from green (bypassing grading
  entirely — acceptable only if this is a deliberate admin override,
  which is nowhere documented). Guardian removal for a minor is
  allowed at update time, though booking then correctly blocks
  (verified) — that part is clean.
- Expected: same `require_str`/consistency checks as `add_student`.
- Fix direction: reuse add-student validation for updated fields.

### M11. Payroll pays for future, untaught sessions
- Where: `instructor_payroll` (`services.py:1610`) counts every
  `scheduled` session in the window, including future ones, at
  price × confirmed bookings (including unpaid/void invoices).
- Reproduction: session 19 days in the future with one credit
  booking → payroll total 6200¢ (6000 fee + 200 share) today.
- Expected: payroll covers sessions that have taken place
  (`starts_at <= now`) unless explicitly a forecast.
- Fix direction: cap the window at today/now, or label the output
  as projected.

### M12. CSV export is spreadsheet-formula-injectable; import rejects BOM files and silently duplicates students
- Where: `export_table_csv` (`io_csv.py:38`),
  `import_students_csv` (`io_csv.py:65`), CLI opens files as
  `utf-8` not `utf-8-sig` (`cli.py:190`).
- Reproductions: a student named `=2+5+cmd|' /C calc'!A0` exports
  verbatim as a leading-`=` cell (formula injection when opened in
  Excel/Sheets). Importing a CSV with a UTF-8 BOM (the Excel
  default) fails with "CSV missing columns: ['name']". Importing
  the same student rows twice creates duplicates with no warning.
  `protective_gear=maybe` silently imports as False.
- Expected: neutralize leading `= + - @` cells on export; accept
  BOM; warn/skip duplicates; error on unparseable booleans.
- Fix direction: prefix dangerous cells with `'`; `utf-8-sig` on
  read; dedupe on (name, email) with a per-row error.

### M13. Huge integers crash with raw `OverflowError` tracebacks
- Where: money/qty inputs have no upper bound (`require_money`/
  `require_int` in `domain.py:85`); SQLite INTEGER is 64-bit.
- Reproductions: `add_product("X","X",10**30)` and
  `create_invoice(None,[("x",10**20,10**20)])` both raised
  `OverflowError: Python int too large to convert to SQLite
  INTEGER`, which the CLI does not catch (traceback, exit 1).
  Same class of crash: `serve --port 99999` (OverflowError from
  bind) and `--db <a directory>` (sqlite3.OperationalError
  traceback), both verified via CLI.
- Expected: sane caps on money/qty (e.g. ≤ 10^12 cents) and clean
  CLI errors for bad port/db path.
- Fix direction: `maximum=` on money/qty validators; validate port
  1–65535 in argparse; catch `sqlite3.Error`/`OSError` in CLI main.

### M14. Waitlist promotion fills only one spot and ignores the promotion-hours setting
- Where: `_promote_waitlist` (`services.py:1163`) returns after one
  promotion; `waitlist_promotion_hours` exists in settings
  (`domain.py:60`, settable) but is referenced nowhere else
  (verified by grep).
- Reproduction: capacity-2 session, two waitlisted students with
  credits, `promote_waitlist` → booked 1/2, second student still
  `waiting`.
- Expected: promote while spots remain; either implement or remove
  the dead setting.
- Fix direction: loop `_promote_waitlist` until full/no eligible;
  wire up or drop `waitlist_promotion_hours`.

### M15. Past sessions can be booked; no-shows can be marked before the session
- Where: `_book_in_txn` (`services.py:969`) and `mark_no_show`
  (`services.py:1093`) have no time checks. (Booking a past session
  with credits is incidentally blocked when the membership wasn't
  valid then, but pay-per-class is not.)
- Reproductions: booked a session from 13 months ago pay-per-class
  — confirmed. Marked a booking `no_show` a month before its
  session — accepted (and would invoice the no-show fee).
- Expected: booking requires a future session; no-show requires the
  session to have started.
- Fix direction: compare `starts_at` with `self.now()` in both.

## Minor

- **Seminar default capacity exceeds typical areas**:
  `create_seminar(capacity=30)` fails against a 20-capacity area
  with ConflictError instead of defaulting to the area capacity
  like `create_session` does (`services.py:1223` vs `795`).
- **Demo data is stale and seed is not idempotent/atomic**: demo
  sessions are 2026-02-03/04, so seeding on 2026-12-20 (verified)
  creates three past "scheduled" sessions and mostly-expired plans;
  the README quick-start then books a past session (which succeeds,
  see M15). Seeding twice fails part-way (`area 'Main Tatami'
  already exists`) after settings were already re-applied —
  `seed_demo` (`io_csv.py:184`) is not transactional.
- **README/dashboard mismatch**: README says double-clicking
  `run.bat` opens the dashboard — `run.bat`/`launcher.py` only start
  the server; no browser is opened. README also never discloses the
  dashboard is read-only (docs/REPORT.md does), and payroll's
  attributed-revenue basis is documented in REPORT.md/MEETING.md
  but not in README, contrary to REPORT.md's claim.
- **build-exe.bat**: PyInstaller bundles `examples\demo-data.json`,
  but the CLI default seed path is the relative
  `examples/demo-data.json` (`cli.py:31`), which will not resolve
  inside the one-file EXE (no `sys._MEIPASS` handling), so
  `dojodesk-pro.exe seed-demo` fails unless the examples folder sits
  next to the EXE. `pip install .` also needs internet for build
  isolation despite the "local venv" framing (README does disclose
  internet is needed once for PyInstaller).
- **CLI gaps**: `add-student` has no `--guardian-email`, so a minor
  whose guardian contact is email-only cannot be added via CLI
  (verified: guardian name alone is rejected). No `--yes`/
  confirmation on `restore` (see C1) or overwrite warning on
  `backup`/`export --out`.
- **Web**: only GET is implemented (POST/HEAD → bare 501 from
  `http.server`, verified); no `Host` header check, so DNS-rebinding
  reads of the read-only dashboard are possible from a malicious
  site (no CORS headers are sent, which limits ordinary cross-origin
  reads). No directory listing or traversal: `/../dojodesk.db` and
  `/%2e%2e/dojodesk.db` both 404 (verified).
- **Loose ends in services**: `adjust_credits` works on expired
  memberships (verified: +5 on an expired pack); equipment can be
  loaned to a suspended student (verified); payments accept future
  `paid_on` dates (verified, 2030); `add_student` accepts future
  `joined_on`/`last_grading_on` and stores non-canonical dates
  verbatim (`waiver_expires_on="20271231"` stored as-is — parses
  later, but string-sorted reports/exports will misorder);
  `health_flags` are stored but never consulted by any safety rule;
  equipment deposit withholding creates a new invoice for the
  withheld amount even though the deposit itself is never invoiced
  or recorded as collected, so if the dojo did collect cash deposit
  the student is charged twice (README documents "withholding
  invoiced", so this is a modeling ambiguity to clarify, verified
  behavior: deposit 3000, returned 1000 → new 2000¢ invoice).
- **Reports**: `revenue()` outstanding is all-time open/partial
  balance regardless of the requested window (defensible, but the
  field sits next to windowed `collected_cents` with no label
  distinction). Rates otherwise correctly carry denominators.

## Areas checked and clean

- **Money core**: integer cents everywhere in services/reports; no
  float money paths found. VAT half-up verified
  (`tax_cents(1050, 1700) = 179`); invoice subtotal/tax/total and
  line totals consistent; bool/float/str/negative/zero payments all
  rejected with ValidationError; overpayment blocked; voiding a
  paid invoice blocked.
- **Credits**: double-cancel cannot double-refund (second cancel
  raises; balance verified unchanged after cancel-booking +
  cancel-session); late-cancel forfeit and no-show fee paths are
  covered by tests and behave as documented.
- **Scheduling core**: instructor/area/student overlap, capacity,
  surface matrix (throws/grappling/sparring/weapons), weapons cert
  requirement and cert expiry, instructor availability, waitlist
  skipping ineligible students, and timetable conflict skipping are
  all enforced and test-covered; duplicate weekdays in
  `generate_timetable` are harmless (second pass conflicts/skips —
  actually verified: created once per date, no duplicates).
- **Grading core**: double promotion blocked; certificate numbers
  unique; eligibility reasons itemized.
- **Store/concurrency**: single-connection RLock + `BEGIN IMMEDIATE`
  + `busy_timeout`; FK on; backup write is atomic (temp + fsync +
  `os.replace`); restore runs in one transaction and rolls back on
  error (verified data intact after duplicate-PK failure). No SQL
  injection found: all values parameterized; the three f-string SQL
  sites use whitelisted table/column names only.
- **Web**: binds `127.0.0.1` only (`web.py:142`); every rendered
  field escaped — verified with `<script>` student name and
  `<img onerror>` business name, neither rendered raw; 500s expose
  only the exception type; unknown paths 404.
- **CLI**: argparse validation and exit codes are sane (unknown
  command / float amount → exit 2; domain errors → exit 1 with a
  clean `error:` line) except the traceback cases in M13/C5.
- **Packaging/docs**: LICENSE present (proprietary single-business),
  `pyproject.toml` consistent (stdlib-only, `requires-python
  >=3.11`, console script), `install.bat` checks Python ≥3.11 and
  works offline, `run.bat` prefers the venv and propagates exit
  codes, demo data loads (4 areas/3 instructors/7 class types/
  4 plans/3 students/3 sessions/3 products/3 equipment). README
  feature claims match behavior except the items noted above.
- **Privacy/language**: no personal details found (demo people use
  `example.com` addresses and an obviously fake `050-0000000`
  guardian phone); no non-English text in code/docs (only
  typographic `—`/`→`/`…`); no leftover references to other
  products. Authors are credited as "TITAN Software Labs" only.
