# PhotoDesk Pro — Build Report

Author: TITAN Software Labs. Version 1.0.0. Price point: $49,
single-business proprietary license (see `LICENSE`).

## What was built

A complete local-first photography studio management product in pure
Python 3.11+ standard library, single SQLite file, integer-cent
money, timezone-aware ISO timestamps, fail-closed validation with
stable error codes.

- `src/photodesk/domain.py` (463 lines) — enums, guarded lead and
  shoot pipelines, settings (including studio `timezone`, buffer and
  travel minutes, no-show fee percent, extra-image price, travel fee
  per kilometre and free kilometres), validation, money/VAT math
  (strict thousands grouping, zero-decimal JPY), deposit-forfeiture
  tiers, stage-SLA due dates, travel-fee math.
- `src/photodesk/store.py` (474 lines) — SQLite schema v1 (23
  tables), WAL, foreign keys, re-entrant `BEGIN IMMEDIATE`
  transactions with savepoints for nested units, additive column
  migration for older files, friendly constraint errors (including
  huge-int overflow), refusal to create a database in a missing
  directory.
- `src/photodesk/services.py` (2,945 lines) — all business rules:
  clients with a guarded lead pipeline, follow-up dates, minor/
  guardian and model-release tracking, lifetime value;
  photographers with working days/hours, commission, license/
  insurance expiry warnings and time off; packages and add-ons;
  studio spaces; gear inventory with maintenance windows, checkout/
  return, damage/loss fees; bookings (inquiry/booked creation only)
  with photographer/space/gear/second-shooter conflict detection
  including buffer and travel windows, working-hours and time-off
  checks, deposit schedules auto-created on booking and reconciled
  on price/deposit/travel-fee edits, contract and minor-consent gate
  before the shoot, proofing selection counts with extra-image
  charges, recurring series (atomic), outdoor weather holds,
  rescheduling that moves the final payment, cancellation with
  deposit-forfeiture tiers and refund-due computation, no-show fees,
  waitlist conversion; print/product orders with lab margins and a
  fulfilment pipeline; payments, exact-cent installment schedules,
  refunds capped at money held, tips; gift cards and session packs
  with idempotent ledgers; sequential VAT invoices (`INV-0001`, …,
  never reused) with a guarded lifecycle (paid never reopens;
  voiding a paid invoice offsets its payment); contract/release
  records synced to booking flags; second-shooter assignments with
  flat/hourly pay and conflict checks; commission payroll with refund
  clawback plus assignment-pay payroll; expenses with VAT split.
  Every conflict/state check runs inside the transaction. Studio-
  local "today" (configurable IANA timezone) drives overdue flags,
  SLA stages and forfeiture tiers.
- `src/photodesk/reports.py` (461 lines) — summary, upcoming shoots,
  delivery pipeline with stage due dates and overdue flags, overdue
  payments, outstanding balances, revenue by month/package/
  photographer, inquiry conversion and cancel/no-show rates,
  turnaround SLA compliance, photographer utilization, orders
  summary with margins, lead pipeline with follow-ups due, gear
  alerts and checked-out list, expenses by category/month, profit.
  Money is grouped by currency and never summed across currencies;
  cancelled/no-show bookings never count as due or overdue; rates
  report `null` when there is no denominator.
- `src/photodesk/io_csv.py` (878 lines) — CSV export/import
  (clients, photographers, packages, gear, bookings, expenses) with
  atomic per-row savepoints, physical line numbers, BOM tolerance,
  duplicate warnings/`skip_duplicates`, spreadsheet formula-
  injection escaping on export, integer-only money formatting; JSON
  backup/restore with full semantic validation (all 23 tables,
  known columns/settings, enums, dates, money ranges, strict types,
  cross-field consistency) in a scratch database before an atomic
  replace, and an explicit confirmation to restore an empty backup
  over live data.
- `src/photodesk/cli.py` (1,517 lines) — 127 argparse commands
  including edit/delete/deactivate for every core entity, JSON
  output, coded errors (exit 1; usage errors exit 2), atomic
  idempotent demo seed that refuses a non-empty database without
  `--force`, `serve --open`.
- `src/photodesk/web.py` (307 lines) — read-only localhost dashboard
  (127.0.0.1 / localhost / ::1, Host validation against DNS
  rebinding, HTML escaping, security headers, no external assets,
  photographer/gear/lead-follow-up and mixed-currency warnings;
  pages for dashboard, bookings, clients, delivery pipeline and
  reports).
- `examples/demo-data.json` — demo studio (3 photographers, 5
  packages, 6 clients, 6 bookings across the pipeline including a
  wedding with a second shooter and travel fee, gear, an order, a
  gift card, a session pack, a waitlist entry, expenses) used by
  `demo`; `examples/clients.csv` — sample CSV import.
- `install.bat` (prefers the `py` launcher, detects the Microsoft
  Store python stub), `run.bat` (pauses only for interactive
  no-argument errors, otherwise returns the CLI exit code),
  `build-exe.bat` (pinned PyInstaller), `launcher.py` (no arguments
  = dashboard with `--open`, like `run.bat`), `pyproject.toml`,
  `README.md`, `LICENSE`, `docs/MEETING.md`.

## Verification

Test suite: **439 tests, all passing** (333 original + 106
review-fix regression tests; see "Independent review fixes" below).

```bash
cd photodesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 439 tests ... OK
```

Coverage areas: domain validation and money/VAT/forfeiture/travel-fee
math; settings and studio-local today; clients, minor/guardian rules,
lead pipeline transitions and follow-ups, lifetime value;
photographers, expiry warnings, time off; packages/add-ons/spaces;
booking creation rules (package defaults, deposit schedule, travel
fees), photographer/space/gear/staff double-booking including buffer
and travel windows, working hours/weekdays, inactive parties;
shoot pipeline stage guards, contract/minor-consent gate, proofing
extra-image charges, booking add-ons; cancellation forfeiture tiers,
no-show fees, rescheduling, weather holds, recurring series
atomicity; payment schedules (exact splits, remainder, 0%/100%
deposit, travel fee), paid-payment immutability, refund caps; orders
(margins, fulfilment pipeline, cancel voids payments); invoices
(sequential numbers never reused, per-line VAT, void offsets);
gift cards and packs (idempotent redemption/use, expiry, currency
mismatch); waitlist conversion; contract flag syncing; gear
lifecycle (maintenance windows, damage/loss fees, release on
cancel); second-shooter assignments (pay math, conflicts, payroll
buckets) and commission payroll with clawback; expenses and profit;
reports (summary, pipeline overdue, conversion/SLA/utilization
denominators, mixed currencies); CSV round-trips, bad rows,
duplicates, BOM, formula injection; backup/restore validation
(wrong app, bad JSON, missing tables, bad enums/types, broken
references, empty-over-live guard, data intact after failed
restore); CLI demo/report/error paths and command count; web
rendering, escaping, 404/405/403, non-loopback refusal.

Smoke tests (manual, this build): `launcher.py demo` seeded
3 photographers / 5 packages / 6 clients / 6 bookings / 1 order and
was idempotent on re-run; `report summary`, `report pipeline` and
`payroll` returned correct JSON; the web dashboard served HTTP 200
on `/` and `/reports` and stopped cleanly.

## Independent review fixes

An independent adversarial review (`docs/REVIEW.md`, 2026-12-20,
score 6.0/10) reported **29 findings: 7 Critical (C1–C7),
15 Major (M1–M15) and 7 Minor (m1–m7)**. All 29 were fixed, each
with regression tests in `tests/test_review_fixes_services.py`
(68 tests) and `tests/test_review_fixes_io.py` (38 tests), and
re-verified finding by finding against the review's reproductions,
including targeted probes for sub-cases without a dedicated test
(extra-image charges inside `payment_schedule`, idempotency keys
reused with a different amount/booking on the same card/pack, and
edit paths onto inactive parties). No finding was left open.

What was fixed, by area:

- **Money policy (C1, M6, M7, M8):** cancellation forfeiture is
  snapshotted at cancellation time (`cancelled_on`,
  `cancel_forfeit_percent`, `cancel_forfeited_cents`,
  `cancel_refund_due_cents`), so the refund cap no longer depends
  on today's date in either direction, and legacy cancelled rows
  without a snapshot stay capped; invoices must match their
  booking's client and currency, paying an invoice offsets the
  schedule instead of double-counting (document-only marking is
  available), and voiding offsets only money still held; refunds
  must match the booking's client and are capped per currency
  (client-level refunds infer a single currency or require one);
  order/payment/expense linkage enforces client and currency,
  manual `gift-card`/`pack` payment kinds are rejected, paid
  payments on cancelled bookings are rejected, gift redemption
  cannot exceed the balance due, and a paid-for booking add-on
  cannot be deleted.
- **Single counting (C3):** gift-card sale + redemption and invoice
  payment + schedule payment are each counted once in summary,
  revenue-by-month, profit, lifetime value and commission payroll,
  while redemptions still settle the booking balance.
- **Invoice numbering (C2):** a persistent internal
  `invoice_counter` setting drives sequential numbers; it survives
  invoice deletion and restore never rolls it backwards (restore
  takes the maximum of the live counter, the backup counter and
  the highest invoice number on either side).
- **CLI currency parsing (C4):** package/addon/payment/refund/
  assignment/expense (and order/invoice) CLI money arguments parse
  in the entity's currency, so zero-decimal JPY amounts are no
  longer multiplied by 100 when the studio currency differs.
- **Conflicts (C5, C6, M5):** second shooters are conflict-checked
  against lead bookings, other assignments and themselves (editing
  a lead onto its own second shooter is rejected, and
  inquiry → booked re-checks staff); buffer/travel windows that
  cross midnight collide for photographer, space, gear and staff;
  time off cannot be added over staff assignments or over
  shot-or-later bookings.
- **Idempotency (C7):** gift-card and pack ledger keys are scoped
  to the exact operation (card/pack, amount/credits, booking,
  reason); reusing a key for a different operation — including a
  card's own issue key or a pack use key used to refund — is a
  conflict error, while an exact retry still returns
  `duplicate: True`.
- **Schedules and balances (M1, M2, M3, M13, M14):** revived or
  rebooked bookings get their unpaid final schedule back;
  `payment_schedule` reconciles to price + travel + add-ons +
  extra images minus money paid toward the price (deposit taken
  as-is, tips excluded); proof-count edits recompute extra-image
  charges and `selected ≤ total` holds even when total is 0; gear
  checkout/return enforce lifecycle states and damage/no-show fees
  are inside the booking balance; changing location type
  recomputes travel fee/minutes, and `lead_status` is no longer
  editable through `update_client`.
- **Lifecycle guards (M4, M9, M10, M15):** cancelled/no-show
  bookings are read-only and edits onto inactive space/package are
  rejected; converted waitlist entries cannot rewind or
  reconvert, cancelled assignments cannot be paid, and completed
  assignments are cancelled with their booking; contracts must
  belong to the booking's client and un-signing/deleting minor
  consent clears guardian consent and re-arms the shoot gate;
  voiding a gift card settles its balance through the ledger (no
  stranded liability), pack credits cannot be used on archived
  bookings or refunded on void packs, and refunding an exhausted
  pack reactivates it.
- **Backup/restore validation (M11):** restore now rejects
  internally inconsistent payloads — gift/pack ledger-vs-balance
  mismatches, booked bookings without a photographer, minors
  without a guardian, refunds exceeding money collected (per
  booking/client and currency), invoice `payment_id` pointing at
  a non-invoice payment, overlapping bookings (including staff
  double-booking and cross-midnight buffers), inconsistent
  extra-image/proof counts, status/balance mismatches, invoice
  line VAT that does not recompute, wrong client/currency linkage
  across payments/orders/contracts/expenses, unknown or missing
  columns, a non-integer `schema_version`, and a garbage invoice
  counter; settings values are normalized on restore (for example
  lowercase `usd` becomes `USD`), and older backups without the
  cancellation columns or the invoice counter still restore.
- **Reports (M12, m5, m6):** no-shows are counted once in
  conversion denominators; collected money on cancelled/no-show
  bookings appears in revenue-by-package/photographer; fee rows
  due on cancelled/no-show bookings count consistently in both
  outstanding and overdue (schedule rows on such bookings count in
  neither); utilization subtracts time off from the denominator
  and reports a null rate when no working time remains.
- **CSV and web (m1–m4, m7):** expense duplicate detection uses
  today's date for blank-date rows, an empty header column is an
  error instead of silently dropping values, absurdly long money
  digits are a per-row import error (and `parse_money` rejects
  them), the `active` flag round-trips through CSV, booking CSV
  export/import round-trips historical statuses plus deposit,
  buffer, travel minutes and included digitals, dashboard Host
  validation is strict, non-GET/POST methods return 405 with
  security headers (403 for a non-local Host), and a cancelled
  paid order surfaces `refund_due_cents` until it is settled.

Final verification after the fixes: **439 tests, all passing**
(`PYTHONPATH=src python3 -m unittest discover -s tests`), and the
CLI command count re-verified programmatically from the argparse
subparsers: **127 commands**, unchanged.

## Known limitations

- Web dashboard is read-only; data entry is CLI-only.
- Single studio/location, no sync, no online galleries or proofing
  portal, no payment processing, no email/SMS.
- One currency per booking; reports group by currency, no
  conversion.
- Cancellation forfeiture tiers are fixed policy; exceptions use
  manual refunds with `--override`.
- Proofing is tracked as counts; the photos themselves live outside
  the product.
