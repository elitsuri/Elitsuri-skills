# WeddingDesk Pro — Independent Review

Reviewer: independent (did not write this code). Date: 2026-12-20.
Scope: all of `src/weddingdesk/*.py`, README, `install.bat` / `run.bat` /
`build-exe.bat`, `pyproject.toml`, `examples/demo-data.json`, plus
adversarial probes (throwaway scripts in `/tmp`, product code untouched)
against money math, double-booking/capacity/seating, pipeline, CSV,
backup/restore, SQLi/XSS, dates/timezones, idempotency, concurrency,
error/exit codes, demo integrity, bat files and README-vs-CLI accuracy.

## Test suite (run by reviewer)

```
cd weddingdesk-pro && PYTHONPATH=src python3 -m unittest discover -s tests
Ran 256 tests in 8.286s — OK
```

256 tests, all passing, as claimed in `docs/REPORT.md`. The README
example flow (wedding-add → checklist → payment-schedule → vendor-add →
vendor-book → guest-add → table-add → guest-seat → report summary) was
run verbatim against a scratch DB and works. Demo seeds 4 weddings /
10 vendors / 22 guests and is idempotent on a plain second run.
Refund-tier boundaries are exactly as documented (180→100%, 179→75%,
90→75%, 89→50%, 60→50%, 59→25%, 30→25%, 29→10%, 14→10%, 13→0%).
Payment-schedule cent splits are exact (remainder in final, incl.
1-cent and 100%-deposit cases). HTML escaping and Host-header
validation hold (script/img payloads render escaped; `127.0.0.1.evil.com`,
`0.0.0.0`, empty Host all rejected). SQL injection via names is inert
(parameterized). Seating capacity, plus-one overflow rollback, invoice
numbering under 8-thread concurrency, and same-service seating races
all behave correctly.

That is the good news. The findings below are real and reproduced.

**Score: 6.5 / 10. Verdict: FIX FIRST, then ship.**

---

## Critical

### C1. The shipped zip is a stale, different product
`~/workspace/software-upload/weddingdesk-pro.zip` is dated 2026-12-19
(6,142 bytes) and contains an old single-file `weddingdesk.py`, one
test file and stub bat files (29–74 bytes) — not this product. If that
zip is what gets uploaded to Payhip, a $49 customer receives the old
build. Re-zip from the current tree (excluding `__pycache__`, which is
present in `src/` and `tests/`) and verify contents before listing.

### C2. Restore validates structure, not semantics — a bad backup bricks the app
`io_csv.py:240-303` (`_validate_backup`, `restore`, `_load_tables`)
checks app id, schema version, list/dict shapes and that values are
`str|int|None`, then dry-runs FK/unique constraints. It never validates
enum values, dates, money ranges, or column types. Reproduced, each
restoring "successfully" over live data:

- `status="bogus"` → restore OK, then `report summary` crashes with
  uncaught `KeyError: 'bogus'` (`reports.py:14` indexes `by_status`).
- `wedding_date="not-a-date"` → restore OK, then summary/upcoming raise
  `ValidationError [DATE]` on every read.
- `package_price_cents=-999` → negative money accepted.
- `guest_estimate="lots"` → string in an INTEGER column accepted
  (SQLite affinity); `guest_estimate=true` → bool accepted
  (`isinstance(True, int)`), stored as 1.
- Unknown columns are silently dropped; unknown settings keys are
  kept (`{"key":"hacked"}` survives into `settings()` output).
- `tables={}` or a payload missing the `weddings` key restores as a
  successful **wipe of all live data** (returns zero counts). A
  truncated/hand-edited backup destroys the studio's database while
  reporting success. There is no confirmation prompt in the CLI either.
- `package_price_cents=10**30` → uncaught `OverflowError: Python int
  too large to convert to SQLite INTEGER` (traceback; `cli.py:735`
  catches only `WeddingError/OSError/ValueError`). Live data survives
  only because the scratch dry-run hits it first.

Fix: validate every row through the domain rules (enums, ISO dates,
money ≥ 0 and ≤ cap, strict int-not-bool, known columns only, all 17
tables present, known settings keys only) in the scratch pass; reject
missing tables; catch `OverflowError`/`sqlite3.Error` as `[BACKUP]`.

### C3. Vendor-booking edits/cancellation never sync the payment schedule
`services.py:375` (`update_vendor_booking`) updates total/deposit/due
dates on the booking row only. Reproduced: book $1,000 total / $300
deposit, then update to $2,000 / $500 with a new deposit due date —
the auto-created vendor payments still say $300/$700 with the old due
date, while `list_vendor_bookings` reports `due_cents=200000`.
Cancelling the booking (`contract_status="cancelled"`) likewise leaves
both payments unpaid and due. The headline feature ("Booking creates
the vendor deposit/balance payment schedule automatically", README)
silently desyncs on the first renegotiation, and every downstream
number (vendor-due report, dashboard "Vendor due", overdue alerts) is
then wrong. Fix: reconcile unpaid vendor payments in the same
transaction (adjust amounts/dates, void unpaid rows on cancel), or
refuse total/deposit edits once payments exist and say so.

### C4. Double-booking protection is bypassable three ways
The clash check (`services.py:312-374`) only runs inside
`book_vendor`/`update_vendor_booking` against the wedding's *current*
date. Reproduced, all ending with two contracted bookings for the
same vendor on the same date and no error:

1. Book vendor for a dateless wedding, then `update_wedding(...,
   wedding_date=<clashing date>)` — `update_wedding`
   (`services.py:128`) never re-checks vendor clashes (or inventory
   reservations, or staff shifts).
2. Cancel wedding A (frees vendor), book vendor for wedding B same
   date, then resurrect A via `cancelled → lead → booked`
   (`domain.py:16` allows `cancelled → lead`; `set_wedding_status`
   does no clash check).
3. Book a vendor onto an already-cancelled wedding — accepted.

Fix: re-validate vendor/inventory/staff conflicts on wedding-date
change and on any transition out of `cancelled`; refuse new bookings,
guests, payments, invoices and checklists on cancelled/completed
weddings (all currently accepted — see M9).

---

## Major

### M1. `add_wedding` bypasses the guarded pipeline entirely
`services.py:73` accepts any initial status with no date requirement:
`add_wedding("A", status="completed")` with no wedding date succeeds,
as do `booked`/`cancelled` dateless. The pipeline guard and
"date required before booking" rule (`set_wedding_status`,
`services.py:176`) are thus decorative for anyone using
`wedding-add --status …` (which the README example itself models).
Either restrict initial status to lead/consultation/booked-with-date,
or document that creation is a trusted import path. Note a past-dated
`booked` wedding is also accepted without comment.

### M2. Cancellation-refund math stacks past policy; dateless = 100%
`services.py:1124` (`cancel_wedding`): percent is applied to
`paid - already_refunded`, so a prior manual refund stacks on top of
the policy tier. Reproduced: $1,000 paid, wedding 174 days out (75%
tier), manual refund $400, then cancel → further $450, total $850
refunded against a 75% policy; a further manual `add_refund` after
cancellation is still accepted up to the remaining net. A dateless
lead with money paid cancels at `days_before=9999` → 100% refund.
Fix: policy refund should be `percent × paid − already_refunded`
(floored at 0); refuse/define dateless cancellation; block
`add_refund` on cancelled weddings or require an explicit override.

### M3. Confirmed guests can exceed venue capacity without any warning
Only `guest_estimate` is checked against `venue_capacity`
(`services.py:128`, `_check_capacity`). Reproduced: capacity 2,
estimate 2, then 5 confirmed guests with plus-ones = 10 confirmed
heads, no error or warning anywhere (RSVP summary, dashboard).
Lowering capacity below confirmed heads is likewise silent. For a
product whose pitch includes capacity enforcement, confirmed-heads vs
capacity must at least surface as a warning.

### M4. Reports silently mix currencies
One currency per wedding is enforced, but `reports.py:14` (summary),
`revenue_by_month` (:101) and `revenue_by_package` (:123) sum cents
across weddings and label the total with the settings currency.
Reproduced: $500 collected (USD wedding) + €500 collected (EUR
wedding) → `net_collected_cents=100000`, currency `USD`. A studio
with one EUR wedding gets wrong books with no indication. Group by
currency or refuse/warn when weddings differ from settings currency.
Related: wedding currency can be changed after invoices exist (lock
checks payments only, `services.py:128`), leaving invoice currency
divergent from the wedding.

### M5. Cancelled work still counts as due/overdue in reports
`reports.py:71` (`vendor_payments_due`) and summary `vendor_due_cents`
include payments of cancelled bookings and cancelled weddings
(reproduced: still 2 rows / full amount after both cancellations),
while `overdue_payments` (`services.py:1013`) correctly excludes
cancelled weddings — the two views contradict each other.
`overdue_tasks` (`services.py:809`) excludes cancelled but not
completed weddings, so a finished wedding's stale tasks nag forever.
Payroll (`services.py:1293`-area `payroll`) includes assignments on
cancelled weddings at full commission.

### M6. CSV import rows are not atomic; re-import duplicates everything
`io_csv.py:96` (guests) and `:199` (payments) create the record, then
perform a second step (check-in / record-paid). If step two fails the
row is reported as an error **but the record remains**: declined +
`checked_in=yes` → error reported, guest created; payment with
`paid_on=not-a-date` → error reported, unpaid $100 payment created
(and it then blocks `payment-schedule` as a "schedule exists").
Re-importing the same file duplicates all rows (no natural-key
dedupe), so the natural retry after fixing errors double-counts
guests/vendors/payments. Fix: validate the whole row before inserting
(or wrap each row in a transaction), and warn/dedupe on re-import.

### M7. CSV export is spreadsheet-formula-injectable
`io_csv.py:84` exports raw cell values. A guest named
`=cmd|' /C calc'!A0`, household `+2+2`, dietary `@SUM(1+1)` export
verbatim and execute as formulas when the studio opens the CSV in
Excel/Sheets. Prefix cells starting with `= + - @ \t \r` with `'`.

### M8. No way to fix a typo: CLI has no edit/delete/deactivate commands
The service layer has `update_wedding/vendor/guest/task/budget_line/
vendor_booking`, but the CLI exposes none of them (only `task-done`
and `guest-rsvp`). A paying customer cannot change a wedding date or
price, correct a vendor phone, update budget actuals, deactivate a
vendor/staff member, or delete anything — short of editing SQLite by
hand. `guest-rsvp --plus-one` also cannot be unset (no `--no-plus-one`;
`cli.py:301`). This is the single biggest day-to-day usability gap at
$49. (It also means several service-level bugs above are currently
unreachable from the CLI — but they become live the moment edit
commands are added, so fix them together.)

### M9. Demo seed overwrites a real studio's settings and mixes data
`cli.py:45` (`seed_demo`) runs on any database where `demo_seeded`
isn't `1`, including a live one: reproduced on a DB with
`business_name="Real Studio"`, currency EUR and one real wedding →
settings overwritten to "Willow & Vine Weddings"/USD and 4 demo
weddings merged in, no warning. `demo_seeded` is also user-settable
(`set demo_seeded=0` succeeds; `domain.py:70,78`), after which
re-seeding fails midway on duplicate inventory SKU (transaction does
roll back cleanly — verified). Fix: refuse demo when weddings exist
unless `--force`; remove `demo_seeded` from user-settable settings.

### M10. Check-then-act races across processes
Several conflict checks run **before** `BEGIN IMMEDIATE`:
`book_vendor` clash check, `reserve_item` stock count
(`services.py:1293`), `assign_staff` overlap scan (:1199),
`client_payment_schedule` existing-schedule check (:930),
`cancel_wedding`/`add_refund` totals, `record_payment` already-paid
check (:988), `return_item` status check (:1322). Two CLI processes
(or CLI + a future write-capable dashboard) can both pass the check
and both commit — double-booked vendor, over-reserved stock, double
refund. (Single-process threading is safe via the store lock;
invoice numbering and seating correctly check inside the
transaction.) Move checks inside the transaction.

### M11. Inventory: dateless reservations ignore each other; partial return closes the reservation
`services.py:1293`: with no date, only `qty > stock` is checked, so
two dateless weddings can each reserve the full stock of 2 (plus a
dated reservation of 2 — total promised 6 of 2). `return_item`
(:1322) marks the reservation `returned` even when
`returned_qty < quantity` with no damage/loss, and a second return
call is rejected — the remaining items can never be accounted.
`UNIQUE(wedding_id, item_id)` also makes top-up and re-reserve after
return fail with a generic `[DUPLICATE]` message. Same pattern for
staff: `UNIQUE(wedding_id, staff_id)` forbids a second shift (e.g.
setup + teardown) for the same person, and a shift with only a start
time skips overlap checking entirely.

### M12. Payment-schedule due dates can be out of order; manual payment blocks scheduling forever
`services.py:930`: installment dates are spread over
today→wedding while final is wedding−14d, so with a wedding 30 days
out and 4 installments, installment 4 is due **after** the final
payment (2027-01-09 vs final 2027-01-05); wedding in 5 days → final
due 9 days *before* the deposit. Any pre-existing client payment —
even a $1 manual "other" — makes `payment-schedule` refuse with
"a client payment schedule already exists", with no override and no
way to delete the stray payment (see M8). A client payment labelled
`refund` recorded as paid counts as money collected in
`payment_totals`.

### M13. Invoice lifecycle is too loose for a financial document
`services.py:1046,1114`: `paid → open` reopening is allowed; due date
before issue date accepted; $0 invoices accepted; line
`quantity=10000 × unit=10^12` cents at 100% VAT produces a
2×10^16-cent invoice (the `require_money` cap doesn't apply to the
product); marking an invoice paid records no payment, so invoice
state and payment totals drift apart with no link (`payments.invoice_id`
exists in schema, never written). At minimum: forbid paid→open, cap
line totals, validate due ≥ issued.

### M14. "Today" is UTC, not studio-local
`services.py` `today()` derives from `datetime.now(timezone.utc)`.
For a studio in UTC+2/+3 (or UTC−5), overdue tasks/payments, vendor
warnings, deposit due dates and refund day-counts flip at UTC
midnight, i.e. 02:00/03:00 local — a payment due "today" shows
overdue the evening before, and cancelling at 01:00 local on the
180-day boundary computes the wrong tier. Use local date (or a
configured timezone setting). Related: naive timeline timestamps are
silently treated as UTC (`domain.py` `parse_timestamp`), so a run
sheet entered in local wall time shifts by the UTC offset when mixed
with offset-aware entries — undocumented in README.

### M15. Checklist goes stale when the wedding date moves
`services.py:756`: idempotency is keyed on template title only.
Apply checklist, move the wedding a year later, re-apply → 0 created,
all 23 due dates still anchored to the old date, no warning. Date
changes are routine in this business; either re-anchor open tasks or
warn. (Currently reachable only via service API — see M8 — but the
demo/README flow encourages checklist-first usage.)

---

## Minor

1. **Inquiry/quoted bookings block the vendor** (`services.py:363`):
   only `cancelled` frees a date, so a mere inquiry prevents
   contracting the same vendor for another wedding that day. README
   says "cannot be double-booked" without distinguishing; decide and
   document. Conversely `allow_double_book=True` exists in the API
   but is unreachable from the CLI.
2. **Meal counts ignore plus-ones** (`services.py:691`): 1 confirmed
   guest + plus-one, meal chicken → `meals={chicken:1}`,
   `confirmed_heads=2`. Caterers need 2. Dietary flags likewise
   count parties, not heads. Per-guest cost and response rate floor
   (`100//3=33`, `100c/3=33c`) — small but systematic undercount.
3. **Check-in/RSVP state leaks**: invited/maybe guests can check in;
   declining after check-in frees the seat but leaves
   `checked_in=1`, so RSVP summary still counts them checked in.
   Invited/maybe guests seated at a table block confirmed guests
   (capacity counts them) — defensible, but undocumented.
4. **Money parsing traps** (`domain.py:275`): `12,34` parses as
   $1,234.00 (comma stripped) — a European-format amount is silently
   ×100. `+5`, `.5`, `5.` rejected; no upper bound at parse time
   (`999999999999999999` → 10^20 cents, rejected later only where
   `require_money` runs). `parse_money(5)` returns 5 (cents) — API
   footgun. Currency validation accepts any 3 letters (`XXX`
   becomes the studio currency); `CURRENCIES` lists JPY but amounts
   still render with `.00` cents. Lowercase same-currency update
   (`usd` over `USD`) falsely trips `CURRENCY_LOCKED`.
5. **CSV import papering**: UTF-8 BOM header rejected
   (`unknown columns: ﻿name`) — Excel's default CSV export; duplicate
   headers silently take the last column; extra trailing values in a
   row are silently ignored; blank lines skew reported row numbers
   (bad row on physical line 5 reported as row 2), undermining the
   "row-numbered error reports" claim. Budget/payment export formats
   money via float division (`f"{cents/100:.2f}"`, `io_csv.py:155,187`)
   — exact at tested magnitudes but contradicts the "never floats"
   pitch; use integer formatting.
6. **CLI error contract**: README says errors exit 1 with
   `error [CODE]:`; argparse errors exit 2 with usage text, and
   `invoice-create 1 "Bad|xyz|10"` exits 1 with a bare
   `error: invalid literal for int()` (no code, `cli.py:632`).
   `--json` is a no-op (output is always JSON) and only works before
   the subcommand. `--db /typo/path.db` silently creates directories
   and a fresh empty database — a typo looks like "all my data is
   gone" instead of an error (`store.py:197`).
7. **Web dashboard nits**: `serve --host ::1` is advertised as local
   (`LOCAL_HOSTS`) but crashes with `gaierror` (ThreadingHTTPServer
   is AF_INET); Host `::1` without brackets is rejected (browsers
   send `[::1]`, which works). Unused `csrf_token` is generated and
   passed around a read-only dashboard — dead code suggesting a
   write path that doesn't exist. Reports page renders
   `conversion_percent=None` as "(None%)" for an empty studio.
   Dashboard money always uses settings currency (see M4).
8. **Timeline/run sheet**: events on entirely wrong dates (e.g. 2020
   for a 2027 wedding) are accepted; a long `setup` overlapping the
   ceremony warns (only logistics-vs-logistics is exempt) — probably
   intended, but README's "parallel vendor logistics don't warn"
   undersells it.
9. **Bat files**: correct paths/names overall (`launcher.py`,
   `.venv\Scripts\python.exe`, PyInstaller `--paths src
   --add-data "examples\demo-data.json;examples"` matches
   `_demo_path()`'s `_MEIPASS` lookup). Nits: `run.bat` `pause`s on
   any non-zero exit, which hangs scripted use and masks the exit
   code interactively; `build-exe.bat` does unpinned
   `pip install --upgrade pyinstaller`; `install.bat` relies on
   `where python`, which on stock Windows finds the Microsoft Store
   stub (the version check then fails with a confusing message);
   `launcher.py` with no args serves without `--open`, unlike
   `run.bat`. None are blockers.
10. **Docs drift**: `docs/REPORT.md` claims 62 CLI commands; actual
    count is 64. README says guest estimates over capacity are
    rejected (true) but doesn't mention M3/M5 behaviours; demo data
    has two guests with `plus_one_name` set but `plus_one:false`
    (Harper Lane, Grace Nolan) and pays vendor deposits for the
    second wedding before their due dates — harmless, but a
    detail-oriented customer will notice. `pyproject.toml` is clean
    (stdlib-only, console script correct); version 1.0.0 consistent
    across README/pyproject/`__init__.py`.

## What is genuinely good

Exact integer-cent splits, refund boundaries, half-up VAT
(`vat_split`/`add_vat` round-trip within a cent at small magnitudes),
seating capacity with rollback, checklist/demo/invoice idempotency in
the normal path, scratch-DB restore dry-run (structure-level),
parameterized SQL, escaped HTML, Host validation, security headers,
honest `null` rates, stable error codes on the domain paths, and a
256-test suite that passes as claimed. The core is sellable; the
gaps are in edit-paths, cross-entity consistency and restore
validation — exactly what a paying studio hits in month two.

## Verdict: fix first, in this order

1. **C1** — Rebuild `weddingdesk-pro.zip` from the current tree and
   verify its contents; do not list the stale zip.
2. **C2** — Semantic validation on restore (enums/dates/money/types,
   all tables required, unknown keys rejected); no silent wipe.
3. **C3** — Sync vendor payments on booking edit/cancel.
4. **C4 + M1 + M9** — Close pipeline/double-booking bypasses
   (date-change and resurrection re-checks, initial-status rules,
   no mutations on cancelled weddings, demo-over-live-data guard).
5. **M8** — Add CLI edit/deactivate commands (and `--no-plus-one`);
   without them the product cannot be operated day-to-day.
6. **M2, M4, M5** — Refund stacking, currency mixing in reports,
   cancelled work in due/overdue views.
7. **M6, M7** — Atomic CSV rows, re-import dedupe/warning, formula
   injection escaping; BOM tolerance.
8. **M10–M15** — Move conflict checks inside transactions; inventory
   dateless/partial-return rules; schedule due-date ordering;
   invoice lifecycle guards; local-timezone "today"; checklist
   re-anchoring on date change.
9. Minor items 1–10 as polish before or shortly after listing.

With 1–5 fixed this is a credible $49 product; as-is, ship would
risk refunds on the stale zip alone.
