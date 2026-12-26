# DiveDesk Pro — Independent Adversarial Review

Reviewer did not write this code. Review only: no code was fixed,
nothing was pushed, packaged, or listed. All findings below were
reproduced with the reviewer's own probe scripts (run from `/tmp`,
not added to the product tree) against the Python API / CLI / web
server, using a fixed clock of 2026-12-20 unless stated otherwise.

## Verdict: FAIL

No critical findings, but ten major findings — several are safety
gates (damaged/QC-failed life-support gear back in service, tank
tests expiring mid-rental, stale-medical certification, ungated
boat passengers) and one traps customer money with no recovery
path. PASS requires no critical/major, so this fails until at
least the major items are addressed.

## Score: 8.0 / 10

| Dimension | Score | Notes |
|---|---|---|
| Value | 8 | Genuinely useful end-to-end shop system: rental, fills, workshop, courses, trips, POS, gift cards, invoices, reports in one offline file. |
| Uniqueness | 8 | Certification/depth-aware rental, gas-analysis fill log with MOD, QC-gated workshop — domain depth generic POS/rental tools do not have. |
| Depth | 9 | 81 CLI commands (verified), 24 tables, tender-exact money core shared by six billable record types, frozen invoice snapshots, validated backup/restore. |
| Tests | 8 | 314 tests, all passing (see below), good gate/money/concurrency coverage; the holes found are mostly in sequences the suite does not exercise (cancel paths, date windows, restore cross-ties). |
| Safety / privacy | 6 | Core gates are real and re-checked at checkout, localhost-only dashboard, no network. But the major findings below are exactly gate bypasses via ordinary operator sequences; backup/CSV are plaintext PII (documented local-first trade-off). |
| Clarity | 9 | README/REPORT are accurate about almost everything — which is why the places where behaviour contradicts them (backup tamper claim, cross-site POST claim, CSV exact round trip) stand out. |

## Test suite (run by reviewer)

```
python3 -m unittest discover -s tests
Ran 314 tests in 1.947s — OK
```

Builder's claim of 314 passing tests and 81 CLI commands both
confirmed independently. Demo seed via `launcher.py` also works.

## Critical findings

None. Nothing unauthenticated/remote, and no money creation in
normal (non-restore) operation was found.

## Major findings

### M1. Deposit on a cancelled rental is trapped — no refund path exists
Create rental (BCD, deposit 20,000¢), collect deposit by card,
cancel the rental. `refund_payment(kind="deposit")` then raises
"a deposit can be refunded directly only before checkout" (status
is `cancelled`, not `reserved`), and `release_deposit` raises
"deposit is released after the rental is returned". Held amount
stays 20,000¢ forever; there is no API path that returns it. Same
for a gift-card deposit (card balance stays debited, both
`refund_to_gift_card` and cash refund raise). Cancelling a rental
with a held deposit should either be blocked (like a live invoice
blocks cancellation) or make the deposit refundable.

### M2. Equipment in `damaged` condition rents and checks out
`add_equipment("REG-DMG", "regulator", condition="damaged",
status="available", service_due_on=<future>)`, rent it to a
certified customer, pay deposit: checkout succeeds, equipment
becomes `rented/damaged`. Also via the normal flow: return a
regulator with `condition="damaged"` (goes to `maintenance`), call
`set_equipment_status(..., "available")` (condition stays
`damaged`), re-rent and check out — succeeds. Rental creation and
checkout gate on status and service dates but never on condition,
so known-damaged life-support gear goes back in the water.

### M3. QC-failed fleet gear returns to `available` via rework + cancel
Fleet regulator job with `REG-ANNUAL`: advance to
`quality_check`, `record_qc(passed=False, pressure_bar=200,
notes="leaks")`, advance back to `in_progress` (rework, clears the
QC record), then `cancel_job`. Equipment status becomes
`available` (its service-due date was still in the future), and it
immediately rents and checks out. The QC gate only guards the
`ready` transition; the cancel path silently returns failed gear
to the rental fleet with the failure record cleared.

### M4. Tank VIP/hydro and annual-service expiry are not checked against the rental period
Gates check the rental **start** date (creation) and **today**
(checkout), never the rental end, and `extend_rental` performs no
safety-date check at all.
- Tank with VIP expiring 2026-12-21, 7-day rental starting
  2026-12-20: creation and checkout succeed; the tank is legally
  out of test for 6 of the 7 rental days.
- Checked-out tank rental (VIP expires 2026-12-25) extended to
  2027-01-19: extension succeeds.
Same shape applies to regulator/BCD/computer `service_due_on`.

### M5. Checkout ignores the rental window entirely
- A rental starting 2027-01-19 (30 days out) checks out today;
  the gear is marked `rented`, and a legitimate same-day booking
  for the same BCD (non-overlapping, so creation succeeds) then
  cannot check out ("BCD-001 is rented").
- A rental whose `end_at` was 2026-12-21 checks out on
  2026-12-25 without complaint.
Checkout should be bounded to a sane window around
`[start_at, end_at)`.

### M6. Backdated course + years-stale medical form issues a certification
Enrollment gates evaluate medical-form age (and age) against the
course `starts_on`, with no check that the course is current.
Create an Open Water course with `starts_on="2020-06-01"`, enroll
a customer whose medical form is dated 2020-01-01 (almost 7 years
old today) — enrollment succeeds because the form was within 12
months of the 2020 start — pay 0 (price 0) and
`complete_enrollment` issues `CERT-000001` and upgrades the
customer to `open_water`. The mirror bug also exists: a course
starting 2028-06-01 rejects a customer with a current medical
form as "older than 12 months".

### M7. Boat-trip safety gate covers only the booker, and is never re-checked
- `book_trip(..., seats=3)` gates waiver/certification/depth for
  the booking customer only; the other two passengers are never
  identified or gated, and the manifest shows one name for three
  seats on an 18 m trip.
- Book as Advanced Open Water, then `update_customer(
  cert_level="none", active=False)`: `check_in_booking` still
  succeeds and the manifest lists the diver with depth limit 0 m
  on an 18 m trip. Rental checkout and course completion re-check
  their gates; trip check-in re-checks nothing.

### M8. Nitrox/trimix fill with no customer and no operator; tank gas content is not tracked
`create_fill(tank, gas_type="trimix", o2=180, helium=450,
measured=180)` with `customer_id=None` and `filled_by_id=None`
succeeds and logs a MOD of 67 m. README states nitrox/trimix "go
only to nitrox-certified customers". Filling fleet tanks is
legitimate, but the system records no gas content on the tank, so
that trimix tank can next be rented standalone to an Open Water
diver with no nitrox certification — the rental gate has nothing
to check against.

### M9. Resealed-backup validation accepts states the live service could never produce
README/io_csv claim: "a tampered backup that the live service
could never have produced is rejected, even with a recomputed
checksum." Each of the following was resealed with a correct
SHA-256 and **accepted** on restore:
- **Gift-card double spend:** a sale marked paid in full (8,999¢)
  by gift card `GIFT-BASE` with no corresponding ledger debit;
  after restore the card still holds its full 10,000¢ and the
  same money is redeemed again against a second sale.
- **Gift balance above initial:** `initial_cents=10000`,
  balance and ledger consistently inflated to 1,000,000¢ —
  accepted; spendable balance is 100× what was issued.
- **Invoice detached from its record:** invoice subtotal/total/
  lines rewritten from 8,999¢ to 100¢ against an 8,999¢ sale —
  accepted (the validator computes `record_money` but never
  compares it).
- **500% tax:** sale `tax_bps=50000` with recomputed tax/total
  (8,999¢ → 53,994¢) — accepted, although settings cap tax at
  10,000 bps.
- **Corrupt fill record:** nitrox fill with O2 90.0%, analyzer
  reading 20.0%, helium 50%, MOD 999 — accepted.
- **Live checked-out rental that violates every gate:** expired
  VIP tank (2020), uncertified customer, no waiver, no deposit
  collected, planned depth 40 m, status `checked_out` — accepted.
- **Picked-up job with `qc_passed=0`**, course `capacity=-5`,
  customer `waiver_signed=2 / nitrox_certified=99 /
  logged_dives=-50`, arbitrary `sales.refunded_cents`, and
  stock inflated to 100,000 via a consistent stock ledger — all
  accepted.
Restore is a privileged operator action, so this is major rather
than critical — but it directly contradicts the stated guarantee,
and the gift-card cases create spendable money.

### M10. Outstanding-balances report hides money owed on returned rentals
Check out a BCD, return it damaged with a 10,000¢ damage charge
(balance owed 12,500¢). `Reports.outstanding_balances()` returns
`[]` and `summary()["outstanding_cents"]` is 0, because the
report skips every record with status `returned`. Late/damage
balances on returned rentals — a routine dive-shop receivable —
are invisible in the report and on the dashboard.

## Minor findings

- **Instructor cross-clash:** an instructor's course session
  (09:00–13:00) and the same person guiding a trip (10:00–14:00)
  the same day are both accepted; session-vs-session and
  trip-vs-trip clashes are caught, session-vs-trip is not.
  Sessions/enrollment also proceed after the instructor is
  deactivated.
- **Late fee erased by extending while overdue:** return would
  have cost a 5,000¢ late fee (10 h overdue); extending first and
  returning inside the new window yields `late_fee_cents=0` (only
  the extra rental day is charged).
- **Live invoice vs. later money movement:** a partial sale
  return under an issued invoice refunds 8,999¢ while the invoice
  still stands at the full 17,998¢ (no credit-note path); job
  parts and rental extensions likewise change totals under a live
  invoice. Frozen snapshots are documented, but the VAT total is
  left overstated with no correction mechanism short of voiding.
- **Refund after certification:** pay, complete (cert issued),
  refund in full — certification and upgraded customer record
  remain, paid net is 0. Operator-initiated, but the "issued once
  paid" gate is trivially undone with no flag.
- **Pressure sanity:** QC "passed" at 1 bar is accepted; fills
  accept `end_pressure_bar=0` or 1. Only `> 0` is checked.
- **Web dashboard:** cross-site POST with an `Origin` header is
  refused (403, verified), but a POST with **no** `Origin` header
  is accepted and creates the customer, and any
  `http://localhost:<any-port>` origin is trusted; there is no
  CSRF token. Malformed `Content-Length` (`abc`, `-5`) crashes
  the handler thread with an empty reply instead of a 400.
- **CSV round trip is not exact:** a customer named `'=cmd`
  exports as `''=cmd` and re-imports as `''=cmd` (gains a quote);
  leading-space/tab names are normalized. Formula leaders
  themselves (`= + - @ | %`, whitespace-prefixed) are all
  neutralized correctly.
- **Customer search LIKE wildcards:** `search="%"` returns every
  customer, `search="_ob"` matches "Bob" — wildcards are not
  escaped (parameter binding itself is safe; no SQL injection
  found anywhere).
- **Backup robustness:** duplicate counter rows pass validation
  then crash restore with a raw `sqlite3.IntegrityError` (not a
  `ValidationError`); invoice numbers of arbitrary format
  (`HACKED-1`) and extra top-level keys are accepted.
- **Absurd-money edge:** subtotals above 10^15¢ are rejected with
  a misleading `amount_cents is out of range` (via `percent_of`),
  and a return whose damage charge pushes taxable over 10^15¢ is
  rejected, leaving the rental stuck `checked_out`. No overflow
  or partial write occurs — rejection is clean, just unhelpful.
- **CLI tracebacks:** `sale-create MASK:abc` and
  `restore /nonexistent.json` print Python tracebacks instead of
  the JSON error envelope.

## Areas probed and found clean

- **Money caps:** overpayment, over-refund, refund by a tender
  that never collected, discount above subtotal / above the
  configured cap / without reason, deposit overpayment, damage
  and lost charges above replacement value, late fee hitting the
  cap exactly, double deposit release, release before return —
  all rejected. Float/bool/string/NaN/negative/zero/huge
  (>10^15¢) money inputs rejected everywhere probed.
- **Gift cards (live operation):** over-redemption (balance and
  bill balance), negative/bool/float issuance, past expiry,
  redeeming voided cards, refunding onto a different card — all
  rejected; redemption on the expiry day itself works, tender-
  exact sale returns split gift/card correctly across two partial
  returns and restock exactly.
- **Double-booking/capacity:** overlapping rentals, extension
  into another booking, course over-capacity, boat overbooking,
  instructor session clash — all rejected; back-to-back rentals
  allowed.
- **Expiry/cert gates (point-in-time):** expired or unrecorded
  VIP/hydro blocks fill and rental; expiry-day itself is allowed;
  overdue/unrecorded annual service blocks rental; uncertified
  life-support rental, depth-limit exceedance (OW 19 m) rejected,
  exactly-at-limit allowed; nitrox without certification, missing
  analyzer reading, analyzer off by 1.1% O2 rejected (1.0%
  allowed); trimix without advanced cert rejected; course
  prerequisite/medical/waiver/age/logged-dives gates reject
  correctly, medical at exactly 365 days passes, 366 fails.
- **Invoice sequence:** failed creation leaves no gap
  (next is still `INV-000001`), voided numbers are never reused,
  restoring an older backup does not reissue `INV-000002`
  (next is `INV-000003`), second live invoice blocked.
- **Backup (the parts that do hold):** checksum tamper without
  resealing, counter rollback behind issued numbers, negative
  gift balance, dangling references, enum corruption,
  ledger `balance_after` inconsistency, duplicate invoice
  numbers, payments exceeding record totals, bool/float money —
  all rejected.
- **Concurrency:** with separate service instances on one file
  database and barrier-synchronized threads (8–10 racers):
  last-unit stock sale, full-balance payment, full refund,
  gift-card redemption, overlapping rental creation, last course
  seat, last boat seat, same-record invoice creation, same-rental
  checkout, and deposit release each succeeded **exactly once**,
  with final state consistent (stock 0, paid exact, rental_count
  incremented once, one invoice).
- **Injection/escaping:** customer/shop names containing
  `<script>`/`<img onerror>` are HTML-escaped on every dashboard
  page; bad `Host` headers (`evil.example`,
  `127.0.0.1.evil.example`) get 403; SQL-injection strings in
  names, search, size filter, and setting keys are stored/searched
  literally with tables intact; CSV formula leaders are
  neutralized; CSV import is all-or-nothing with row-numbered
  errors. Backup/restore file paths are operator-supplied CLI
  arguments (no web file path exists to traverse).

## Recommendation

Fix M1–M10 (most are small, localized checks: condition gate,
cancel-path status, expiry-vs-end-date, checkout window, course
currency, trip check-in re-check + named passengers, fill
customer/operator or tank-content tracking, backup cross-ties for
gift ledger↔payments / balance≤initial / invoice↔record / tax
range / fill mix / live-rental gates, outstanding-report status
filter), then re-review. The underlying architecture — one
transactional core, integer cents, tender-exact refunds, forward-
only counters — is sound; the failures are missing checks at the
edges, not design flaws.

---

## Fixer response (appended after the review; findings above unchanged)

All major findings M1–M10 and the listed minors were addressed,
with regression tests in `tests/test_review_fixes.py`. Suite:
361 tests, all passing (was 314). Summary:

- **M1** Deposit on a cancelled rental is refundable by original
  tender (cash/card and gift card) and releasable in full via
  `release_deposit`.
- **M2** Damaged equipment is quarantined in `maintenance`,
  cannot be status-flipped to `available`, and rental
  create/checkout/extend gate on condition.
- **M3** QC fail/rework sets a quarantine flag (schema v2);
  cancelling leaves fleet gear in `maintenance`, unflippable to
  `available` until a later job passes QC.
- **M4** Tank/service dates must cover the whole rental period;
  extension re-runs safety gates.
- **M5** Checkout bounded to `[start_at, end_at)`.
- **M6** Medical currency judged against today at enrollment
  and completion, not the course start date.
- **M7** Named passenger per seat with per-diver gates at
  booking and check-in; manifest lists all divers.
- **M8** Enriched fills require certified customer + named
  operator; tank gas contents tracked from latest fill and
  gated (cert + MOD) at rental.
- **M9** Resealed-backup validation now rejects the listed
  states (gift double-spend/ledger tie, balance > issued,
  detached issued invoice, 500% tax, corrupt fill, unsafe
  checked-out rental, picked-up job without QC, negative
  capacity, bad flags, arbitrary `refunded_cents`, detached
  stock moves, duplicate counters, bad invoice numbers, extra
  keys, unnamed seats). Two documented exceptions remain
  indistinguishable from operator action: stock adjustments
  recorded as adjustments, and v1-backup trip seats.
- **M10** Outstanding report/summary include returned-rental
  damage/late debt.
- **Minors** Instructor session↔trip clash + inactive
  instructor; late fee crystallizes on overdue extension; sale
  returns/job parts/extensions blocked under a live invoice
  (physical return never blocked — void/reissue); no refund
  after certification; QC ≥100 bar, fill pressure floor; web
  Origin must exactly match host:port, malformed
  `Content-Length` → 400; CSV `'=cmd` round-trips; LIKE
  wildcards escaped; clean backup/CLI errors; absurd-money
  returns no longer stick.

Nothing was pushed, packaged, or listed.

---

## Independent re-verification (appended; prior sections unchanged)

Re-verifier did not build or fix this code. Suite run directly:
`python3 -m unittest discover -s tests` → **361 tests, OK** (was
314; the 47 tests in `tests/test_review_fixes.py` also pass
standalone). Each major was re-probed with the re-verifier's own
`/tmp` scripts reproducing the original repro, plus fresh bypass
attempts; M9 was additionally checked against its named
regression tests and the validator code in `io_csv.py`.

### Per-major verdict

- **M1 PASS** — cancelled-rental deposit refundable by card and
  by gift card (balance restored), releasable in full via
  `release_deposit`; partial refund + release of remainder works;
  double release / further refund blocked. No trapped money.
- **M2 PASS** — damaged gear is quarantined to `maintenance` on
  creation and on damaged return, cannot be flipped to
  `available`, cannot rent; marking a reserved item damaged
  blocks checkout; extending a checked-out now-damaged item is
  blocked.
- **M3 FAIL (major residual)** — the original path is fixed
  (QC fail → rework → cancel leaves gear in `maintenance`,
  unflippable, unrentable), but the quarantine is keyed only to
  the *latest* job, so a second job erases it: create a new job
  on the quarantined regulator and cancel it while `received`
  and the equipment returns to `available`, rents and checks
  out with no QC pass. Variant: new job → `in_progress` →
  cancel leaves `maintenance`, but `set_equipment_status(...,
  "available")` then succeeds. QC-failed life-support gear is
  back in service via an ordinary two-step operator sequence.
  Fix direction: quarantine must persist on the equipment (or
  be checked across job history) until a job actually passes QC.
- **M4 PASS** — VIP/hydro/service dates must cover the whole
  rental period at creation; extension of reserved and
  checked-out rentals past expiry blocked; shortening VIP after
  reservation blocks checkout.
- **M5 PASS** — checkout before `start_at` and after `end_at`
  both blocked.
- **M6 PASS** — backdated course with years-stale medical
  blocked at enrollment; future course with current medical
  enrolls; completion re-checks medical currency (clock advanced
  400 days → blocked).
- **M7 PASS** — seats require named passengers, each gated
  (uncertified passenger blocked), manifest lists all divers;
  check-in re-checks booker and passenger (downgrade/deactivation
  blocked); duplicate passenger across bookings and over-capacity
  blocked; cancel frees seats/passenger for rebooking.
- **M8 PASS** — trimix/nitrox without customer or without
  operator blocked; uncertified customer blocked; tank contents
  tracked (`current_gas_type`/O2/MOD on the equipment view),
  nitrox/trimix tank blocked for non-nitrox / below-advanced
  renters, and filling a reserved tank with nitrox blocks the
  non-nitrox checkout. Minor residuals below.
- **M9 PASS (with documented exceptions)** — named regression
  tests pass for gift double-spend, balance > issued, detached
  issued invoice, 500% tax, corrupt fill, unsafe checked-out
  rental, picked-up job without QC, negative capacity/bad flags,
  arbitrary `refunded_cents`, detached stock move, duplicate
  counters/extra keys, unnamed seats; validator code ties gift
  payments to the ledger per record, caps balance ≤ initial,
  bounds `tax_bps` 0–10000. The two documented exceptions are
  acceptable limits, not majors: a stock adjustment recorded as
  an adjustment is indistinguishable from legitimate operator
  action (`adjust_stock` is a real feature), and v1-backup trip
  seats are a legacy-migration trade-off; both are now stated in
  the README guarantee instead of contradicting it.
- **M10 PASS** — returned rental with 10,000¢ damage shows
  12,500¢ in `outstanding_balances()` and the summary total.

### Minors spot-checked — all fixed

Instructor session↔trip clash blocked both directions; inactive
instructor blocks session/enrollment; overdue extension
crystallizes the 5,000¢ late fee (still present after return
inside the new window); sale return / job part / rental extension
blocked under a live invoice while physical gear return still
works; refund after certification blocked; QC pass below 100 bar
blocked; fill end-pressure 1–49 blocked (0 = unrecorded,
documented); web POST with no Origin or another localhost port's
Origin → 403, malformed/negative `Content-Length` → 400, correct
Origin → 200; CSV `'=cmd` round-trips exactly (whitespace
normalization documented); LIKE `%`/`_ob` searches are literal;
CLI `sale-create MASK:abc` and `restore /nonexistent.json` return
the JSON error envelope, no traceback.

### Fresh probes / minor residuals

- Deposit release against damage balance applies then refunds
  correctly; double release blocked. Passenger cancel/rebook and
  v1-database reopen (schema v2 migration) work.
- Minor: cancelling a completed nitrox fill clears the tank's
  recorded gas, so it can then rent to a non-nitrox diver —
  operator voiding a fill record is trusted as "fill never
  happened"; worth a warning or gas-unknown quarantine.
- Minor: `planned_max_depth_m=0` (the CLI default) skips the MOD
  gate, so a nitrox-40 tank rents to a nitrox-certified diver
  with no planned depth declared.

## Re-verification verdict: FAIL — 9.0 / 10

Nine of ten majors and all spot-checked minors are genuinely
fixed, with real regression tests (361 passing). But M3's QC
quarantine is bypassable by creating and cancelling a second
job, returning QC-failed life-support gear to the rental fleet
with no QC pass — a major safety residual, so PASS (no
critical/major) is not met. Fix the quarantine persistence,
add a regression test for the second-job sequence, and this
should pass on re-check.

---

## Fixer response, round 2 (appended after re-verification; findings above unchanged)

All three re-verification items were addressed, with 14 new
regression tests in `tests/test_review_fixes.py`
(`Round2QcQuarantineTests`, `Round2FillCancelAndDepthTests`).
Suite: 375 tests, all passing (was 361).

- **M3 residual** QC quarantine is now equipment-level state
  derived from the whole job history
  (`domain.qc_quarantine_active`, exposed as `qc_quarantined`
  on equipment views), not keyed to the latest job. The exact
  repro (quarantined regulator → second job cancelled while
  `received`) and the variant (second job → `in_progress` →
  cancel → status-flip) both leave the gear in `maintenance`,
  unflippable to `available` and unrentable. Repeated
  create/cancel cycles, field updates (condition, service
  date) and retire/un-retire flips do not clear it; rental
  create/checkout/extend, tank fills and availability search
  gate on it. Only a later job that passes QC **and is picked
  up** releases the gear (QC pass awaiting pickup does not);
  a fresh QC failure after release re-quarantines. Backup
  validation applies the same history check, so a resealed
  backup with quarantined gear marked `available` is rejected
  while the honest backup restores with quarantine intact.
  There is no equipment-delete path; `update_equipment` cannot
  change status. Fleet CSV does not carry QC history or tank
  gas (documented in README, like rented→available); the JSON
  backup is the full-safety-state transfer.
- **Fill-cancel minor** Cancelling a completed fill voids its
  charge but never erases recorded gas. Tank contents are the
  most restrictive plausible contents across cancelled fills
  (`domain.tank_contents`: latest completed fill plus any
  cancelled fills after it), so a cancelled nitrox/trimix fill
  keeps gating rental to certified divers, a cancelled air
  refill reverts to the prior nitrox, and a cancelled stronger
  mix keeps its shallower MOD. Only a later completed fill
  (e.g. air) resets contents. Backup validation gates live
  rentals on the same contents.
- **Depth-0 minor** `planned_max_depth_m=0` (unspecified, the
  CLI default) no longer skips the MOD/certification gates for
  nitrox/trimix tanks: rental create, checkout and extend
  require an explicit planned depth within both the MOD and
  the diver's certification limit. Air tanks and soft gear
  still rent with unspecified depth; trip `max_depth_m`
  already required ≥1 (now regression-tested). Backup
  validation rejects a checked-out enriched-gas rental with
  depth 0 or beyond MOD.

Nothing was pushed, packaged, or listed.

---

## Independent re-verification, round 2 (appended; prior sections unchanged)

Re-verifier (round 2) did not build or fix this code. Suite run
directly: `python3 -m unittest discover -s tests` → **375 tests,
OK**, confirming the round-2 fixer's claim. All items below were
probed with the re-verifier's own `/tmp` scripts (81 checks plus
a second reseal/bypass script), not by relying on the fixer's
regression tests.

### Per-item verdict

- **M3 residual PASS** — both original repros fixed: quarantined
  regulator + second job cancelled while `received`, and second
  job → `in_progress` → cancel → status-flip, both leave the gear
  in `maintenance`, `qc_quarantined`, unflippable to `available`
  (with or without `condition="good"`) and unrentable. Variants
  also hold: four repeated create/cancel cycles (including via
  `advance_job(..., "cancelled")`), field updates (condition,
  service date, notes), retire → `available` blocked and
  retire → `maintenance` still quarantined, availability
  check/search exclude it, and a quarantined tank cannot be
  filled. A rental reserved *before* quarantine cannot check
  out or extend, including after a second job is created and
  cancelled and after a backup restore. QC pass awaiting pickup
  does not release; QC pass + pickup does (gear then rents);
  a fresh QC failure after release re-quarantines. Honest
  backup restores with quarantine intact; resealed backups
  marking quarantined gear `available` or `rented` are rejected.
- **Fill-cancel minor PASS** — cancelled nitrox (MOD 33) and
  cancelled trimix keep gating rental (non-nitrox and
  OW-nitrox-for-trimix blocked); nitrox → completed air resets,
  then cancelling that air fill reverts to nitrox and re-gates;
  a completed air fill after a cancelled nitrox resets contents
  and an OW diver checks out; a cancelled stronger mix
  (nitrox-40) keeps its shallower MOD 25 over a completed
  nitrox-32; double-cancel is blocked; filling a tank reserved
  to a non-nitrox diver with nitrox and then cancelling the
  fill still blocks that diver's checkout and extension.
- **Depth-0 minor PASS** — enriched tank (nitrox-40, MOD 25):
  create blocked at explicit depth 0, at omitted depth, and in
  a multi-item rental at depth 0; create/checkout/extend all
  allowed at exactly MOD 25 and blocked beyond it (26 create;
  a depth-30 or depth-0 reservation made while the tank held
  air is blocked at checkout and extension after a — even
  cancelled — nitrox-40 fill). Depth 0 still rents air tanks.
- **Regression spot-checks PASS** — M1: cancelled-rental card
  deposit refunded in full. M7: seats=3 unnamed blocked,
  uncertified named passenger blocked, manifest lists both
  divers, check-in re-gates a downgraded/deactivated passenger.
  M8: trimix without customer, nitrox without operator, and
  nitrox for an uncertified customer all blocked. M10:
  returned rental with 10,000¢ damage shows 12,500¢ in
  `outstanding_balances()` and the summary total.
- **M9 reseal probes (own, not the fixer's tests) PASS** —
  gift-card double-spend (payment kept, ledger debit dropped,
  balance restored) rejected ("gift-card payments do not tie
  to the card ledger"); gift balance inflated to 100× initial
  with a consistent ledger rejected; invoice detached to 100¢
  against an 8,999¢ sale rejected both with malformed lines
  and with internally consistent 100¢ lines ("issued invoice
  does not tie to its record"); negative course capacity and
  negative trip capacity rejected; 500% sale tax rejected;
  resealed checked-out enriched-gas rental at depth 0 or
  beyond MOD rejected, honest backup restores.

### Residuals

No critical or major residuals found. Remaining items are the
already-documented limits, none of them gate bypasses in live
operation: fleet CSV does not carry QC history/tank gas (JSON
backup is the full-safety-state transfer); a resealed backup
that erases QC history wholesale (quarantine flag cleared,
gear `available`) is accepted, but the resulting state is
indistinguishable from a legitimate history (a job cancelled
without a QC failure, then flipped available), as with the
previously documented stock-adjustment and v1-seat exceptions;
restore remains a privileged operator action.

## Round-2 re-verification verdict: PASS — 9.5 / 10

The M3 quarantine is now genuinely equipment-level, cancelled
fills fail safe on gas contents, and unspecified depth no
longer skips the MOD gate — verified independently at create,
checkout, extend, and backup-restore, with no regressions in
the spot-checked majors. 375 tests passing. Nothing was
fixed, pushed, packaged, or listed by this re-verifier.
