# WeddingDesk Pro — Build Report

Author: TITAN Software Labs. Version 1.0.0. Price point: $49,
single-business proprietary license (see `LICENSE`).

## What was built

A complete local-first wedding & event planning studio product in
pure Python 3.11+ standard library, single SQLite file, integer-cent
money, timezone-aware ISO timestamps, fail-closed validation with
stable error codes.

- `src/weddingdesk/domain.py` (419 lines) — enums, settings
  (including studio `timezone`), validation, money/VAT math
  (strict thousands grouping, zero-decimal JPY), cancellation
  refund tiers, the 23-item months-before checklist template.
- `src/weddingdesk/store.py` (416 lines) — SQLite schema v1
  (17 tables), WAL, foreign keys, re-entrant `BEGIN IMMEDIATE`
  transactions with savepoints for nested units, migration that
  drops the early pair-unique constraints on assignments and
  reservations, friendly constraint errors (including huge-int
  overflow), refusal to create a database in a missing directory.
- `src/weddingdesk/services.py` (2,284 lines) — all business rules:
  couples with guarded status pipeline (no completed/cancelled at
  creation, date required before booking), venue-capacity checks
  for estimates and confirmed heads, date-move/revival conflict
  re-validation, no new work on cancelled/completed weddings;
  vendors with insurance/license expiry warnings; conflict-safe
  vendor bookings (only contracted/paid-in-full reserve the date)
  whose edits/cancellation reconcile unpaid vendor payments;
  budgets (planned vs actual, contingency, per-guest, over-budget
  alerts, per-line VAT); guests/RSVP/households/meals per party
  and per head, capacity-enforced seating and confirmed-only
  check-in; checklist tasks that re-anchor when the date moves,
  overdue detection, day-of run sheet with overlap warnings;
  client payment schedules with exact cent splits and monotonic
  due dates, overdue payments, sequential VAT invoices with a
  guarded lifecycle (paid never reopens; marking paid records a
  linked payment), cancellation refunds by policy tier with manual
  refunds counting toward the tier; staff assignments/shifts
  (second timed shift allowed, commission once per wedding),
  commission payroll excluding cancelled work; decor inventory
  with dateless-aware reservation conflicts, top-ups, partial
  returns and damage/loss fees. Every conflict/state check runs
  inside the transaction. Studio-local "today" (configurable
  IANA timezone) drives overdue flags and refund tiers.
- `src/weddingdesk/reports.py` (260 lines) — summary, upcoming,
  budget vs actual, vendor payments due, RSVP, seating, run sheet,
  revenue by month/package, lead conversion with honest
  denominators (`null` when empty). Money is grouped by currency
  and never summed across currencies; cancelled work never counts
  as due/overdue; over-capacity weddings are flagged.
- `src/weddingdesk/io_csv.py` (788 lines) — CSV export/import
  (guests, vendors, budget, payments) with atomic per-row
  savepoints, physical line numbers, BOM tolerance, duplicate
  warnings/`skip_duplicates`, spreadsheet formula-injection
  escaping on export, integer-only money formatting; JSON
  backup/restore with full semantic validation (all 17 tables,
  known columns/settings, enums, dates, money ranges, strict
  types, cross-field consistency) in a scratch database before an
  atomic replace, and an explicit confirmation to restore an empty
  backup over live data.
- `src/weddingdesk/cli.py` (1,172 lines) — 91 argparse commands
  including edit/delete/deactivate for every core entity, JSON
  output, coded errors (exit 1; usage errors exit 2), atomic
  idempotent demo seed that refuses a non-empty database without
  `--force`, `serve --open`.
- `src/weddingdesk/web.py` (271 lines) — read-only localhost
  dashboard (127.0.0.1 / localhost / ::1, Host validation against
  DNS rebinding, HTML escaping, security headers, no external
  assets, capacity and mixed-currency warnings).
- `examples/demo-data.json` — demo studio (4 weddings across the
  pipeline, 10 vendors, 22 guests, budgets, seating, timeline,
  staff, inventory) used by `demo`.
- `install.bat` (prefers the `py` launcher, detects the Microsoft
  Store python stub), `run.bat` (pauses only for interactive
  no-argument errors, otherwise returns the CLI exit code),
  `build-exe.bat` (pinned PyInstaller), `launcher.py` (no
  arguments = dashboard with `--open`, like `run.bat`),
  `pyproject.toml`, `README.md`, `LICENSE`, `docs/MEETING.md`,
  `docs/REVIEW.md` (independent review) and
  `tests/test_review_fixes.py` (its regression suite).

## Independent review fixes

An independent review (`docs/REVIEW.md`, score 6.5/10) found
4 critical, 15 major and 10 minor issues. All code findings are
fixed and covered by `tests/test_review_fixes.py` (60 tests, one
per finding): semantic restore validation, vendor-payment sync on
booking edit/cancel, double-booking bypasses (date change,
resurrection, booking onto a cancelled wedding), pipeline bypass
at creation, refund stacking and dateless refunds, confirmed
guests over capacity, multi-currency report mixing, cancelled
work in due/overdue/payroll views, CSV row atomicity, duplicate
warnings, formula injection, BOM/line numbers, CLI
edit/delete/deactivate commands, demo-over-live-data guard,
conflict checks inside transactions, inventory dateless/partial
return rules, payment-schedule date ordering, invoice lifecycle
guards, studio-local today, checklist re-anchoring, and the minor
items (inquiry bookings not blocking, meal/dietary head counts,
check-in rules, money parsing traps, CLI error contract,
`serve --host ::1`, timeline off-date guard, bat-file nits, demo
data consistency, command count). The one remaining review item
is packaging: the stale `weddingdesk-pro.zip` must be rebuilt from
this tree before listing (handled outside this code change).

Behaviour notes where compatibility was kept deliberately:
`rsvp_summary` still reports party counts in `meals` /
`dietary_flags`, with caterer head counts in `meal_heads` /
`dietary_heads`; CSV re-import warns about exact duplicates by
default and skips them with `--skip-duplicates` (importing the
same file into a different wedding still works).

## Verification

Test suite: **316 tests, all passing** (256 original + 60 review
regressions).

```bash
cd weddingdesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 316 tests ... OK
```

Coverage areas: domain validation and money/VAT/refund math;
settings; wedding pipeline transitions and capacity; vendors and
expiry warnings; vendor double-booking (including cancelled-booking
and override paths); budget totals, contingency, per-guest basis,
VAT; RSVP counts, meals, households, response rate; seating
capacity with plus-ones, decline-frees-seat, rollback on overflow;
checklist idempotency and due dates; overdue tasks; run-sheet
ordering, durations and overlap warnings; payment schedules (exact
splits, remainder, 0%/100% deposit); overdue payments; invoices
(sequential numbers, VAT, void rules); cancellation refund tiers
and manual refund caps; staff shifts, overlap rejection, commission
and payroll; inventory reservation conflicts and damage/loss fees;
reports; CSV round-trips and bad rows; backup/restore validation
(wrong app, bad JSON, broken references, bad types, data intact
after failed restore); CLI demo/report/error paths; web rendering,
escaping, 404/405, non-loopback refusal; demo-data integrity; plus
the review regression suite listed above.

Smoke tests (manual, this build): `launcher.py demo` seeded
4 weddings / 10 vendors / 22 guests and was idempotent on re-run;
`report summary` and `run-sheet 1` returned correct JSON; the web
dashboard served HTTP 200 on `/`, `/weddings` and `/reports` and
stopped cleanly.

## Known limitations

- Web dashboard is read-only; data entry is CLI-only.
- Single studio/location, no sync, no online RSVP, no payment
  processing, no email/SMS.
- One currency per wedding; reports group by currency, no
  conversion.
- Cancellation refund tiers are fixed policy; exceptions use manual
  refunds.
