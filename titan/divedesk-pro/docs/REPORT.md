# DiveDesk Pro — Build Report

## What was built

A complete, offline management application for a scuba diving shop:
certification-aware equipment rental, tank fills, a service
workshop, dive courses, guided dives/boat trips and retail.
Python 3.11+ standard library only; one SQLite database file; no
network calls in the product. Built following the established
SkiDesk Pro package pattern (module layout, launcher, Windows
batch files, demo seeding, docs), with the domain designed from
scratch for diving.

### Modules (`src/divedesk/`)
- `errors.py` — typed errors with stable codes
  (VALIDATION / CONFLICT / NOT_FOUND).
- `domain.py` — enums, certification levels with depth limits,
  course prerequisites, gas-mix validation (O2/helium bounds,
  analyzer tolerance, MOD at ppO2 1.4), validators (integer-cents
  money; booleans and floats rejected as money), rate-plan billing
  units, late-fee and overlap math, settings schema.
- `store.py` — SQLite schema (24 tables), WAL, serialized access,
  re-entrant `BEGIN IMMEDIATE` transactions, never-reused sequence
  counters, foreign/corrupt/newer database refusal.
- `services.py` — all business logic: customers/certification,
  staff roles, fleet with permanent tags/serials, service catalog,
  retail products/stock moves, rental contracts (double-booking
  protection; waiver, deposit, certification/depth, tank VIP/hydro
  and annual-service checkout gates re-checked at the counter;
  partial returns, extensions, capped late/damage/lost charges,
  tender-exact deposit release), tank fills (air/nitrox/trimix,
  analysis log, VIP/hydro and certification gates), workshop jobs
  (guarded pipeline with a QC pressure-test gate before `ready`,
  rework loop, parts consumption, labor logging, service/VIP/hydro
  clock resets at pickup), courses (medical/waiver/prerequisite/
  dives/age enrollment gates, capacity, sessions with instructor
  clash protection, certification issuance on paid completion),
  trips (guide/depth/certification gates, capacity, manifest,
  weather cancellation), sales with proportional tender-exact
  returns, one capped payment/refund core across all six billable
  record types, gift cards with ledger, sequential invoices with
  frozen snapshots, demo seeding. Every mutation is wrapped in one
  write transaction covering validation and writes.
- `reports.py` — summary, daily revenue and revenue by category
  (deposits excluded), fleet utilization, overdue rentals,
  service-due, tank-tests-due, fill-station log, technician
  workload, payroll, top customers, low stock, outstanding
  balances, deposits held, gift-card liability/breakage, equipment
  profitability, course fill rates, trip occupancy.
- `io_csv.py` — CSV import/export (customers, fleet, products;
  all-or-nothing imports with row numbers, BOM/minimal-column
  tolerant, formula-injection-neutralized exports, exact round
  trip) and SHA-256-checksummed JSON backup/restore with full
  validation (settings, types, ranges, enums, uniqueness, all
  references, counters, money consistency including ledger
  replays and invoice ties, and equipment/job/course/trip state
  consistency) and forward-only counters.
- `cli.py` — 81 argparse subcommands, JSON output, integer-cents
  money arguments.
- `web.py` — localhost-only dashboard on port 8767 (dashboard,
  customers, fleet, rentals, fills, workshop, courses, trips,
  sales, reports) with add-customer / add-equipment forms;
  HTML-escaped, cross-site POSTs refused, capped request bodies,
  no external assets.

### Package files
`README.md`, `LICENSE` (MIT), `pyproject.toml`, `launcher.py`,
`install.bat`, `run.bat`, `build-exe.bat` (optional PyInstaller
EXE), `examples/demo-data.json` (fictional Blue Reef Dive Center),
`docs/MEETING.md`, this report. `docs/REVIEW.md` is intentionally
absent — the reviewer adds it.

## Safety gates (enforced in core logic)
- Expired or unrecorded tank VIP/hydro blocks fill **and** rental
  creation/checkout; checkout re-checks on the day.
- Life-support gear (BCD/regulator/tank/computer) rents standalone
  only to open-water+ divers; planned depth may not exceed the
  certification limit (discover 12 m, OW 18, AOW 30, rescue+ 40)
  for rentals and guided dives.
- Regulator/BCD/computer annual-service date (or missing record)
  blocks rental.
- Nitrox/trimix fills need an analyzer reading within 1.0% O2 of
  target and a nitrox-certified customer (trimix also advanced+).
- Course enrollment: waiver + medical form ≤12 months +
  prerequisite certification + logged dives + minimum age;
  capacity never overbooked; certification issued only when paid.
- Workshop `ready` requires a recorded passed QC pressure test;
  pickup requires zero balance; fleet clocks reset at pickup.
- Trip capacity, guide/instructor double-booking and equipment
  double-booking all rejected in the core.

## Money integrity
Integer cents only. Payments capped at balance, refunds capped at
net collected by the original tender (dead gift-card share falls
to cash), gift-card balances never negative, invoice sequence
sequential with no gaps on failure and never reused after void or
restore, deposits released by original tender minus unpaid
balance, damage/lost capped at replacement value, late fees
capped by setting, discounts capped with mandatory reason, tax
snapshotted per record.

## Tests

314 unittest tests, all passing
(`python3 -m unittest discover -s tests`, ~2 s):

- `test_domain_customers_fleet.py` — domain math (plans, tax,
  MOD, gas mixes), customers, staff role/certification rules,
  fleet tags/serials, settings, catalog/products.
- `test_rentals_fills.py` — rental pricing/discounts/tax, the
  certification/depth/tank/service gate matrix, checkout gates,
  overlap/back-to-back, late fees and caps, damage/lost caps,
  extensions, and the full fill gate matrix.
- `test_jobs_courses_trips.py` — workshop pipeline truth table,
  QC gate and rework, pickup payment gate, clock resets,
  course prerequisite/medical/age/capacity gates, certification
  issuance, sessions, trip capacity/manifest/weather cancellation.
- `test_sales_money.py` — POS stock, proportional tender-exact
  returns (including gift-card and expired-card fallback),
  payment/refund caps, deposit release by tender, gift-card
  lifecycle, invoice sequencing/snapshots across all ref types.
- `test_reports_io.py` — every report, CSV round trips and
  formula-injection neutralization, all-or-nothing imports,
  backup/restore including resealed-checksum tamper rejection
  (money, references, ledgers, state, counters) and forward-only
  counters.
- `test_cli_web_concurrency.py` — CLI end-to-end (demo seed,
  rental flow, invoice print, backup/restore, CSV export),
  dashboard rendering/escaping, live server GET/POST and
  cross-site POST refusal, concurrency (payments, checkout,
  gift redemption and stock races collect exactly once), corrupt
  database refusal.

## Verification performed
- Full test suite: 314 ran, OK.
- `demo-seed` on a fresh database via `launcher.py`, then
  `report summary`, `trip-manifest`, `invoice-create` and
  `invoice-print` exercised manually; output sane.
- Grep for ski/personal content: clean (only false positives such
  as "helium"/"elif", plus one test asserting a foreign app
  marker is rejected).

## Known gaps / deliberate limits
- Single-location, single-currency; no online booking, payments
  gateway or agency (PADI/SSI) integration — certification numbers
  are shop-issued records, not agency submissions.
- Dashboard is read-mostly (add customer/equipment forms); full
  operations run through the CLI/API, matching the pattern.
- CSV fleet import cannot recreate a live rental: rented gear
  imports as available (documented in README).
- No REVIEW.md yet (reviewer adds it), no zip, no GitHub push,
  listings/queue untouched — per coordinator instructions.

## Review-fix round (independent review: FAIL 8.0/10, M1–M10)

All ten major findings and the listed minors were fixed, each
with regression tests in `tests/test_review_fixes.py` (47 new
tests; suite now 361, all passing). Existing tests were adapted
only where the stricter gate changes the setup (named trip
passengers, fill operator for enriched gas, VIP expiry-day
rental ending that day, CLI rental dates inside the checkout
window) — no assertion was weakened.

- **M1** Cancelled-rental deposits are refundable by original
  tender (`refund_payment` / `refund_to_gift_card` accept
  `cancelled`) and `release_deposit` on a cancelled rental
  returns the whole deposit (cash and gift-card tender).
- **M2** Damaged gear is quarantined: created/updated into
  `maintenance`, status-flip to `available` refused while
  damaged, and rental creation/checkout/extension gate on
  condition.
- **M3** QC failure (or rework after a pass) sets
  `qc_quarantine`; cancelling a worked-on/QC-failed fleet job
  leaves equipment in `maintenance` and it cannot be flipped
  back to `available` until a later job passes QC and is picked
  up. Schema v2 (`service_jobs.qc_quarantine`,
  `trip_passengers` table) with v1 database/backup migration.
- **M4** VIP/hydro/annual-service must cover the whole rental
  period at create and checkout; `extend_rental` re-runs all
  safety gates against the new end.
- **M5** Checkout only inside `[start_at, end_at)`.
- **M6** Medical currency is judged against today at enrollment
  and re-checked at completion (backdated courses cannot
  launder stale forms; far-future courses accept current forms).
- **M7** Every trip seat is a named diver
  (`passenger_customer_ids`, CLI `--passenger-ids`); waiver/
  cert/depth gated per diver at booking and re-checked at
  check-in (guide activity too); duplicate divers rejected;
  manifest lists passengers.
- **M8** Nitrox/trimix fills require a certified customer and a
  named operator. Tank contents derive from the latest completed
  fill (`current_gas_type` on equipment views/dashboard) and
  gate rental create/checkout/extend, including MOD vs planned
  depth; an air fill resets contents.
- **M9** Backup validation strengthened to the README guarantee:
  gift payments tie per-record to the card ledger (double spend
  rejected), balance ≤ issued with issue-entry/reason/sign/
  expiry checks, issued invoices tie to their record (rental
  invoices may lag only by late/damage assessed at physical
  return), `tax_bps` 0–10000 and discount/reason checks, full
  gas-mix/MOD/pressure validation, checked-out rental safety
  gates, picked-up/ready QC state, capacity/flag/range checks,
  sale `refunded_cents`/status ties, stock moves tied to
  sale/job lines, tender-net refund caps, number formats,
  duplicate/unknown counters, exact top-level keys, passenger
  counts, instructor/guide clashes, timestamp/state consistency.
  Documented exceptions (indistinguishable from operator
  action): stock adjustments recorded as adjustments, and v1
  trip seats. Guarantee text in README/`io_csv.py` narrowed to
  match.
- **M10** Outstanding balances include returned-rental
  damage/late debt; summary total follows.
- **Minors:** instructor session↔trip-guide cross-clash both
  ways + inactive-instructor session/enrollment blocks;
  extending while overdue crystallizes the accrued late fee;
  sale returns / job parts / rental extensions blocked under a
  live invoice (physical gear return never blocked; void and
  reissue); refunds blocked after certification issuance; QC
  pass ≥100 bar and fill end-pressure floor (0 = unrecorded,
  1–49 rejected); web POST requires an Origin exactly matching
  the dashboard host:port and malformed/negative
  `Content-Length` returns 400; CSV leading-quote escaping
  round-trips `=cmd`/`'=cmd` (whitespace normalization
  documented); customer search escapes LIKE wildcards; duplicate
  backup counters / bad invoice numbers / extra keys are clean
  validation errors; computed money totals may exceed the
  per-input cap so absurd-money returns complete instead of
  sticking; CLI bad item specs and missing files return the
  JSON error envelope instead of tracebacks.

## Re-verification fix round 2 (FAIL 9.0/10: M3 residual + 2 minors)

14 new regression tests in `tests/test_review_fixes.py`
(`Round2QcQuarantineTests`, `Round2FillCancelAndDepthTests`);
suite now 375, all passing.

- **M3 residual** QC quarantine is equipment-level state derived
  from the whole job history (`domain.qc_quarantine_active`,
  exposed as `qc_quarantined` on equipment views), not the latest
  job. Creating and cancelling later jobs (received or
  in-progress, repeatedly), field updates, and retire/un-retire
  flips never clear it; status-flip to `available`, rental
  create/checkout/extend, tank fills and availability search all
  gate on it. Only a later job that passes QC **and is picked
  up** releases the gear (a QC pass awaiting pickup does not);
  a fresh QC failure re-quarantines. Backup validation applies
  the same history check (quarantined gear cannot restore as
  `available`/`rented`).
- **Fill-cancel minor** Cancelling a fill voids its charge but
  never erases recorded gas: tank contents are the most
  restrictive plausible contents across cancelled fills
  (`domain.tank_contents` — latest completed fill plus any
  cancelled fills after it), so a cancelled nitrox/trimix fill
  keeps gating rental, a cancelled air refill reverts to the
  prior nitrox, and a cancelled stronger mix keeps its shallower
  MOD. Only a later completed fill (e.g. air) resets contents.
  Backup validation uses the same contents for live rentals.
- **Depth-0 minor** `planned_max_depth_m=0` (unspecified, the CLI
  default) no longer skips the MOD/certification gates for
  nitrox/trimix tanks: an explicit planned depth within both
  the MOD and the diver's cert limit is required at rental
  create, checkout and extend (CLI help says so). Air tanks and
  soft gear still rent with unspecified depth; trip
  `max_depth_m` already required ≥1 and is now regression-tested.
  Backup validation rejects a checked-out enriched-gas rental
  with depth 0 or beyond MOD.
