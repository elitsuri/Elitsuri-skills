# YogaDesk Pro — Independent Adversarial Review

Reviewer: independent TITAN reviewer (did not build this product).
Scope: `README.md`, `docs/MEETING.md`, `docs/REPORT.md`, all of
`src/yogadesk/` (`domain`, `errors`, `store`, `services`, `reports`,
`io_csv`, `web`, `cli`), packaging files. No code was changed.

## Verdict

**Score: 7.0 / 10**

- Critical: 4
- Major: 11
- Minor: 11

Test suite verified independently: `python3 -m unittest discover -s tests`
→ **236 tests, OK** (4.7s, Python 3.12), matching the builder's claim.
The core is genuinely strong: integer-cents money with exact
round-half-up VAT, `BEGIN IMMEDIATE` around validation+write,
half-open conflict checks, equipment safety re-checked at booking,
formula-injection-neutralized CSV export, escaped read-only dashboard.
It is not shippable as-is: one path mints credits out of thin air
(balance exceeds the pack size, `credits_used` goes negative), the
freeze feature is undone by the expiry job, attendance correction can
charge a member twice for one no-show, and backup restore — sold as
strictly validated — accepts files that crash the app or corrupt
balances. Every finding below was confirmed with a throwaway probe
script against the real API/CLI unless marked as reasoning.

## Critical

### C1. Studio cancellation refunds an already-refunded (excused) credit a second time — credits are minted

`src/yogadesk/services.py:1331-1353` (`cancel_session`)

`cancel_session` refunds every `booked` booking with
`credit_consumed=1` without looking at `attendance`/`settlement`.
An excused booking stays `status='booked'` after its credit was
already returned (`mark_attendance`, services.py:1664-1668), so the
studio-cancel path refunds it again.

Reproduction (confirmed): 10-credit pack → book (9 left) → mark
`excused` (10 left) → `cancel_session` → **11 credits remaining,
`credits_used = -1`**, ledger `grant 10, consume -1, refund +1,
refund +1` with `balance_after = 11`. The "balance can never go
negative / exactly one settlement" invariant is broken in the other
direction: the member now holds more credits than they bought.
The same path also refunds a `no_show` booking (credit forfeited +
fee charged, then studio-cancel returns the credit while the fee
invoice stands) and a `present` booking.

Fix: in `cancel_session`, skip the credit refund when
`settlement` already settled the credit (`excused_credit_refunded`,
`no_show`, `attended`), or route through `_refund_booking_credit`
guarded by settlement; assert `credits_used >= 0` after decrement.

### C2. `expire_memberships` expires frozen memberships mid-freeze, forfeiting credits the freeze was meant to protect

`src/yogadesk/services.py:947-949` (`expire_memberships`),
freeze at `services.py:848-894`

Freeze does not move `expires_on` until unfreeze, and the expiry job
selects `status IN ('active','frozen') AND expires_on < today`.
So the normal August-freeze-near-expiry case is destroyed by running
the documented maintenance command.

Reproduction (confirmed): pack expiring 2026-02-10, freeze 30 days
on 2026-02-09 → `expire_memberships(today=2026-02-15)` →
membership `expired`, all credits forfeited, freeze extension never
applied. This directly contradicts "unfreezing extends the expiry by
the days actually frozen".

Fix: exclude `frozen` rows whose freeze window covers/passes the
expiry (or extend `expires_on` at freeze time and reconcile at
unfreeze); never expire a membership with an open freeze.

### C3. Backup restore validation is shallow — tampered/truncated backups restore and then crash or corrupt balances

`src/yogadesk/io_csv.py:191-292` (`_ENUM_COLUMNS`,
`_NONNEGATIVE_COLUMNS`, `validate_backup`), `store.py:429-462`

README claims restore "validates shape, value domains (enums,
non-negative money, settings, credit balances, invoice tax
arithmetic), completeness, and foreign keys". Confirmed bypasses,
each restoring successfully:

- `prop_types: []` → restores; `rent_prop` then crashes
  `IndexError`, `update_prop_type` crashes `TypeError`.
- Garbage dates (`memberships.expires_on="not-a-date"`,
  `invoices.issued_on="garbage"`) → restores; arrears report and
  booking then raise `ValidationError` on unrelated operations.
- Negative `rooms.reformers`, `plans.credits_included=-3`,
  `validity_days=-10`, `memberships.freeze_days_used=-100`
  (→ a 100-day freeze on a 30-day allowance, confirmed),
  `instructors.pay_percent_bps=999999` (payroll later raises).
  `_NONNEGATIVE_COLUMNS` is an incomplete allowlist.
- Wrong types: `rooms.capacity="abc"` restores (only `str`/`int`
  scalar check, non-negativity only checked `isinstance(int)`);
  session creation then crashes `TypeError`. JSON `true` passes as
  capacity `1` (bool is an `int` subclass).
- Missing columns are not checked (only extra ones): a row without
  `members.name` gets past validation and dies inside
  `replace_all` with a raw `sqlite3.IntegrityError` (data is rolled
  back, but the API contract leaks sqlite errors).
- Enum coverage has holes: `workshops.class_type="bogus_type"`,
  `workshops.level`, `class_sessions.level` all restore.
  `invoices.membership_id=888` and `credit_ledger.booking_id=999`
  dangle (no FK on those columns, no manual check).
- Settings are validated one-by-one, not jointly:
  `open_time=22:00, close_time=06:00` restores and then every
  session creation fails "outside studio hours".
- Cross-row invariants unchecked: a backup with a 999,999-cent
  payment on a 45,000-cent invoice restores with
  `balance_cents = -954,999`, status `open`, and summary
  `outstanding_cents = -954,999`. Ledger `balance_after` need not
  match membership balances; bookings may exceed session capacity.

Fix: validate per-column types (reject bool/str for int columns),
require exact column sets, validate every date/datetime column,
extend enum/non-negative/range coverage to all columns
(`pay_percent_bps`/`tax_rate_bps` ≤ 10000, weekday 0-6, durations,
equipment counts, freeze fields), require the 7 `prop_types` rows,
check settings jointly, and check payment sums ≤ invoice totals
and ledger/membership consistency before `replace_all`.

### C4. Correcting attendance away from no-show orphans a paid fee; flipping back charges the member twice

`src/yogadesk/services.py:1655-1679` (`mark_attendance`)

When attendance changes from `absent`/`no_show`, the fee invoice is
only voided if open and unpaid. If the member already paid, the
code silently sets `fee_invoice_id = None` and keeps the money with
no link to the booking; marking `no_show` again creates a second
fee invoice.

Reproduction (confirmed, `no_show_fee_cents=2000`): no-show → fee
invoice paid 2000 → mark `present` (fee invoice still `paid`,
booking link cleared) → mark `no_show` again → **second 2000 fee
invoice**, member owes 2000 more, 2000 already collected for the
same absence.

Fix: if the fee was paid/part-paid, either refuse the attendance
change or refund/credit it explicitly; never clear
`fee_invoice_id` while a settled fee exists.

## Major

### M1. Cancelling a membership frees places but never promotes the waitlist

`services.py:897-943` (`cancel_membership`, `_cancel_future_bookings`)

Confirmed: capacity-1 class, member A booked, member B waitlisted;
`cancel_membership(A)` → `booked_count=0`, B still `waiting`, no
booking created. `cancel_booking` and capacity increase promote;
membership cancellation (and expiry, M2) do not. The place sits
empty until someone manually runs `waitlist-promote`.

Fix: collect affected session ids in `_cancel_future_bookings` and
call `_promote_waitlist` for each.

### M2. Expiring a membership leaves its future bookings and waitlist entries live

`services.py:944-962`

Confirmed: membership expires 2026-02-05 with a booked place on
2026-02-04 session; after `expire_memberships(2026-02-06)` the
booking is still `booked`, still occupies capacity, waitlist still
`waiting`, and completing the session still pays the instructor
revenue share on that booking's value. Expiry forfeits credits but
does not settle the bookings those credits paid for.

Fix: on expiry, cancel future bookings (settlement recorded),
expire/promote waitlist entries for freed places, mirroring
`cancel_membership`.

### M3. A member can hold two overlapping private sessions

`services.py:1806-1878` (`book_private_session`)

The member-overlap check only queries class `bookings`, not
`private_sessions`. Confirmed: same member, two privates
18:00-19:00 and 18:30-19:30 with different instructors/rooms both
accepted. (Class booking does check privates — the asymmetry is
the bug.) Private booking also has no past-time or booking-window
check: a private in 2020 was accepted, completed, and counted in
payroll (see M8).

Fix: add the private-vs-private overlap query; reject
`starts <= now` like `book` does.

### M4. Workshop ticket sales never re-check safety, eligibility, or time

`services.py:1987-2025` (`sell_workshop_tickets`)

Safety is checked when the workshop is created, but ticket sale —
the actual booking step — re-checks nothing. Confirmed: reformer
workshop capacity 2, room's reformers then set to 0, tickets still
sold (2 places, zero reformers). Also confirmed: tickets sold to a
member with `status='left'` and no waiver; no level/overlap check;
no check that the workshop hasn't already started/passed. This
breaks the headline "safety re-checked at booking time" rule for
the workshop surface.

Fix: in `sell_workshop_tickets`, re-run `_check_class_safety`
against current room/instructor/cert state, require active member
+ waiver + level when `member_id` is given, reject past workshops.

### M5. Prenatal certification check is a substring match with no issue-date check

`services.py:398-408` (`_has_valid_cert`)

Any cert whose name merely contains "prenatal" counts, `issued_on`
is ignored, and empty `expires_on` means valid forever. Confirmed:
cert named `"NOT prenatal - revoked"`, issued 2030-01-01, no
expiry → prenatal session created. For the one safety rule that is
about instructor qualification/liability, this is too weak; it also
false-negatives legitimate names like "Pre-Natal Yoga".

Fix: structured certification kind (or normalized exact/word
match), require `issued_on <= class date`, and decide explicitly
whether no-expiry certs are acceptable.

### M6. Voiding an invoice does not touch what it paid for — free memberships, tickets, goods

`services.py:677-689` (`void_invoice`) and callers' absence

Confirmed: enroll → void the unpaid membership invoice → member
still books classes, balance 0. Same shape elsewhere by code
inspection: void a workshop-ticket invoice and the ticket stays
`sold` (capacity + payroll), void a retail invoice and stock stays
decremented, void a private invoice and the session still
completes into payroll. Invoice lifecycle and entitlement
lifecycle are disconnected.

Fix: `void_invoice` should refuse (or cascade-cancel) when the
invoice is linked to a live membership/ticket/sale/private, the
way `cancel_membership`/`cancel_workshop_ticket` already handle
their own invoices.

### M7. Plan edits retroactively rewrite live memberships (kind, price, freeze allowance)

`services.py:517-529` (`update_plan`), value at `services.py:1460-1463`

Confirmed: pack plan edited to `kind='unlimited', price=1` →
existing pack membership immediately books without consuming
credits. Editing an intro plan's kind to `pack` erases the
one-intro-per-member history, and a second intro enrollment then
succeeds (confirmed). Price edits change per-credit payroll value
for credits already sold; `max_freeze_days` edits change live
allowances.

Fix: snapshot kind/price/credits/freeze allowance onto the
membership at enrollment (or forbid kind/price edits on plans with
live memberships).

### M8. Backdated sessions/privates/workshops complete straight into payroll

`services.py:1219-1240` (`create_session`), `1929+` (`add_workshop`),
`1806+` (`book_private_session`), payroll `reports.py:208-266`

None of the create paths reject past start times, and completion
only requires `now >= ends_at`. Confirmed: create a session in
2020 with zero bookings, complete it, payroll pays the full
per-class fee (15,000). Same for past private/workshop. Backfilling
history may be a legitimate operator need, but then it should be an
explicit, flagged path — currently the "payroll only counts taught
classes" guard is trivially bypassed by construction order.

Fix: reject creating scheduled items in the past (or add an
explicit `backfill` flag excluded from/flagged in payroll).

### M9. Payroll counts unpaid revenue and applies today's pay terms to history

`reports.py:208-266` (`instructor_payroll`)

Confirmed: workshop tickets sold but invoice unpaid → revenue
share paid on 20,000 of uncollected ticket value. Class/private
revenue likewise ignores invoice payment state. Pay terms are read
from the instructor's current row: raising `pay_per_class_cents`
after the fact changed a past period's payroll from 17,000 to
101,900 on re-run. A payroll report for a closed month is not
stable.

Fix: snapshot pay terms (and ideally collected-vs-attributed
basis) per completed class, or document and gate: revenue share on
collected amounts only.

### M10. Lost props return to the rentable pool

`services.py:2219-2230` (`list_prop_types`), `2304-2355` (`return_prop`)

Availability is `total_qty - active rentals`; a `lost` rental is
not active, so the lost item becomes available again. Confirmed:
1 wheel, rent it, return as lost (deposit forfeited), availability
back to 1, and the same lost wheel was rented out again. Damaged
returns likewise re-enter the pool with no quarantine. Inventory
silently inflates after every loss.

Fix: subtract lost units (decrement `total_qty` on loss, or count
`status='lost'` against availability).

### M11. Excused absence can be marked before the class, refunds the credit, but keeps the place

`services.py:1623-1636` (timing rules), `1664-1668`

`present`/`late` and `absent`/`no_show` have timing guards;
`excused` has none. Confirmed: marking excused a day before class
refunds the credit immediately while `booked_count` still includes
the booking — the place is neither freed nor offered to the
waitlist, and the member's overlap check still blocks them from
booking anything overlapping. Combined with C1 this is also the
setup for the double refund.

Fix: either treat pre-class excused as a cancellation (free the
place, promote waitlist) or forbid excused before class start.

## Minor

### m1. Booking can be cancelled after the class is over, generating a late fee

`services.py:1567-1612` (`cancel_booking`) has no `now < starts`
check. Confirmed: cancelling two days after the session produced
`outcome='late'` and a fee invoice. Attendance-settled bookings
are protected, pending ones are not.

Fix: reject cancellation at/after session start; route through
attendance settlement instead.

### m2. Deposit handling: VAT is charged on a forfeited deposit; deposit "refunded" while rental fee unpaid

`services.py:2324-2355` (`return_prop`). Confirmed with 17% VAT:
lost mat, deposit 2000 → fee invoice subtotal 2000, tax 340,
total 2340, deposit applied 2000, member still owes 340 for an
item the deposit was meant to cover. Also confirmed: return a
prop with the rental-fee invoice unpaid → `deposit_refunded_cents`
reports the full deposit back while the fee balance stands. There
is no cash record of deposit collection/refund at all (field only).

Fix: decide tax treatment of forfeited deposits explicitly
(apply deposit against subtotal, or gross-up), and net the refund
against unpaid rental fees or record actual cash movements.

### m3. Zero-total invoices are stuck `open`; write-off traps paid cash

`services.py:626-703`. Confirmed: a 0-cent invoice (free plan,
free private) stays `open` with balance 0 — cannot be paid,
written off ("nothing to write off"), only voided; it inflates
open-invoice counts. After `write_off_invoice` on a part-paid
invoice, `refund_payment` is refused, so cash actually collected
can never be returned through the API.

Fix: auto-settle zero-total invoices as `paid`; allow refunds on
written-off invoices up to cash paid.

### m4. Payment/refund dates are unvalidated, corrupting revenue-by-month

`services.py:626-676`. Confirmed: payment dated 2030 and refund
dated 2020 on a 2026 invoice both accepted; revenue report shows
`2020-01: -5000, 2030-01: 10000`. No `paid_on >= issued_on` or
`paid_on <= today` sanity.

Fix: bound `paid_on` to `[issued_on, today]` (or warn-level
override).

### m5. CSV import row numbers are not physical; product `active` does not round-trip

`io_csv.py:117` (`row_number = index + 2`). Confirmed: bad row on
physical line 6 (blank line + quoted multiline field above it) is
reported as "row 4", contradicting the README's "physical
row-numbered" claim. Atomicity itself held (nothing imported).
Separately, products export includes `active` but import filters
it out (`io_csv.py:150-156`): an inactive product re-imports as
active (confirmed).

Fix: use `reader.line_num`; include `active` in product import
fields.

### m6. Timetable slots ignore studio hours/availability and effective-date ranges

`services.py:1071-1125` (`add_timetable_slot`). Confirmed: a
03:00 slot is accepted and generation then skips every occurrence
("outside studio hours") — the error surfaces far from its cause.
Also confirmed: a seasonal successor slot (same weekday/time,
non-overlapping `effective_from/to`) is rejected as a conflict,
so term-based timetables cannot be pre-entered.

Fix: validate hours/availability at slot creation; only conflict
when effective ranges overlap.

### m7. Duplicate waitlist join leaks `sqlite3.IntegrityError`

`services.py:1696-1727` (`join_waitlist`). Confirmed: joining
twice raises raw `sqlite3.IntegrityError: UNIQUE constraint
failed` instead of `ConflictError`. CLI catches it; API consumers
get a storage-layer exception. (Same class of leak as C3's
missing-column restore.)

Fix: pre-check for an existing waiting entry and raise
`ConflictError`.

### m8. CLI `--now` accepts timezone offsets and date-only values; corrupt DB / bad port traceback

`cli.py:731-762`. Confirmed: `--now 2026-02-02T09:00+02:00`
add-member/enroll succeed and store `created_at` with `+02:00`
offset (the naive-local invariant is only enforced on paths that
pass `now` explicitly; the clock path is unchecked), while `book`
with the same flag errors. `--now 2026-02-02` is silently accepted
as midnight. A corrupt `--db` file and `serve --port 99999` both
die with Python tracebacks because `YogaService` construction and
`serve` sit outside the error handler.

Fix: parse `--now` through `domain.parse_datetime`; wrap service
construction/serve in the same JSON error handling; validate port
range.

### m9. Dashboard "Upcoming classes" lists past classes; no cache/security headers beyond nosniff

`web.py:58-85` (`render_overview`), `157-190`. Overview takes the
first 20 `scheduled` sessions by start time ascending with no
`starts_at >= now` filter — confirmed a 2020 class renders under
"Upcoming classes" while summary correctly counts 0 upcoming.
Responses carry `X-Content-Type-Options` but no
`Cache-Control: no-store`/CSP, on pages listing member
emails/phones/health flags. Escaping itself is correct everywhere
checked; routes are exact-match (no path traversal).

Fix: filter upcoming by now; add `Cache-Control: no-store` and a
restrictive CSP.

### m10. Reports: retail gross mixes tax bases; frozen memberships invisible in expiring list; per-credit rounding over-attributes

`reports.py:338-360`, `296-336`; `domain.py` per-credit value.
Confirmed: retail `gross_cents=23400` (incl. 17% VAT) while
`by_category` revenue sums to 20000 (net) in the same report.
`membership_health` uses `elif` so a frozen membership expiring
within the horizon never appears in `expiring_memberships`.
Per-credit value rounds half-up per credit: a 101-cent 2-credit
pack attributes 51+51=102 of payroll revenue; `adjust_credits(+90)`
dilutes attributed value from 4500 to 450 per booking because
value divides by current `credits_total`, not the sold pack size.

Fix: pick one tax basis per report; drop the `elif`; attribute
value from the enrollment-time pack size/price snapshot (see M7).

### m11. Assorted integrity nits

- `store.py:332`: opening any database unconditionally rewrites
  `PRAGMA user_version = 1`; a future-version DB is silently
  downgraded, and `integrity()` reports the constant, not the
  file's actual version (confirmed with `user_version=99`).
- Case-sensitive uniqueness: rooms `Sun`/`sun` and SKUs
  `ABC`/`abc` coexist (`services.py` add_room/add_product).
- No age gating by class type: a 8-year-old (with guardian) booked
  hot yoga and an adult booked a `kids` class, both confirmed.
  Not claimed in the README, but "kids"/"seniors" specialties imply
  an audience the booking path never checks; mats count is
  likewise never enforced against capacity.
- `sell_products` with a non-iterable item raises raw `TypeError`
  instead of `ValidationError` (`services.py` sell path).
- Enrollment accepts paused members and start dates so far in the
  past the membership is already expired yet `status='active'`
  with full credits (confirmed); booking checks dates, but
  reports/credit liability count it until `expire-memberships`
  runs.

## What held up under probing

- Money/VAT: integer cents, basis points, round-half-up verified
  at edges via the suite; overpayment and over-refund (incl.
  deposit-applied non-refundable) correctly rejected.
- Concurrency design: validation inside `BEGIN IMMEDIATE`;
  partial unique indexes for active booking/waitlist.
- Safety at class booking: reformer/aerial/hot/prenatal re-checked
  against current room/instructor state (workshops are the gap, M4).
- Waitlist promotion order, skipping ineligible members, expiry at
  class start; timely/late/studio cancellation settlement for the
  single-settlement paths that check `settlement`.
- CSV export formula-injection neutralization (including
  whitespace-trimmed leading `=`), all-or-nothing import rollback.
- Dashboard escaping and read-only POST refusal; CLI JSON errors
  for domain failures.

## Bottom line

Fix C1-C4 before charging money: they mint credits, destroy frozen
memberships, double-charge members, and let a bad backup file
corrupt or crash the studio's only database. M1-M11 are the
difference between a strong 7 and a shippable 8.5. The test suite
is broad but systematically misses cross-feature sequences
(excused→studio-cancel, freeze→expire, no-show→correct→no-show,
cancel-membership→waitlist) — add sequence-level tests for each
fix above.
