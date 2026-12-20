# TattooDesk Pro — Independent Review

Reviewer: independent QA/security reviewer (did not build this product).
Date: 2026-12-20. Scope: all of `src/tattoodesk/`, `README.md`,
`docs/REPORT.md`, `tests/`. Every defect below was verified by running a
reproduction snippet against the code (fixed clock Monday 2026-02-02 09:00,
the test-suite fixtures) or, where marked, by direct code inspection.
No code was changed.

## Overall score: 6/10

The core is genuinely well built: integer-cents money with half-up
rounding, half-open scheduling overlaps, safety gates re-checked at
completion, parameterized SQL, escaped web output, atomic backup-file
writes, and a real 309-test suite. But the money layer has several
holes a paying studio would hit in normal use — deposits can be spent
twice, invoices can be "paid" with money that never existed, gift cards
can be redeemed multiple times under concurrency, and a partial backup
restore silently wipes all policy settings (including the 18+ minimum
age). Those must be fixed before charging $49.

## Test suite (run by reviewer)

```
cd ~/workspace/software-upload/tattoodesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
→ Ran 309 tests in 0.632s — OK
```

Builder's claim of 309 passing tests is accurate. The defects below are
in areas the suite does not cover (cross-operation sequences, payment
method abuse, concurrency, restore payload validation).

## Critical

### C1. Invoice can be paid with method `deposit` — money from nothing
`services.py:1080` (`record_payment`), CLI `pay --method deposit`.
`PAYMENT_METHODS` includes `deposit`, but `record_payment` only
special-cases `gift_card`; a `deposit` payment is recorded with no
deposit-ledger debit and no check that any deposit exists.
Repro: create invoice 5000¢ (no appointment, no deposit anywhere) →
`record_payment(id, 5000, method="deposit")` → invoice `paid`,
`paid_cents=5000`. Same via retail: `sell_product(..., method="deposit")`
→ product leaves stock, invoice `paid` 1500¢, nothing collected.
This also inflates revenue and commission payroll ("collected" money).
Fix: reject `method="deposit"` in `record_payment` (deposit application
already has its own path in `create_invoice`); whitelist methods per
entry point.

### C2. Deposit paid by gift card never debits the gift card
`services.py:615` (`pay_deposit`). Any `PAYMENT_METHODS` value is
accepted and merely stored in the ledger `notes`; there is no gift-card
code parameter and no balance debit.
Repro: gift card `GC1` = 10000¢ → `pay_deposit(appt, 3000,
method="gift_card")` → deposit marked paid, card balance still 10000¢,
fully spendable again on an invoice. Double-spend of 3000¢.
Fix: either reject `gift_card`/`deposit` methods in `pay_deposit`, or
accept a code and debit the card inside the same transaction.

### C3. Deposit applied to an invoice, then appointment cancelled → deposit spent twice
`services.py:992` (`create_invoice`, no appointment-status check),
`services.py:641` (`cancel_appointment`), `services.py:675`
(`mark_no_show`). Cancellation/no-show computes forfeiture/refund from
`deposit_paid_cents`, ignoring that the deposit was already applied to
an invoice (ledger `applied` entry).
Repro: book 2026-02-10, pay deposit 3000¢ → invoice with
`apply_deposit=True` (`deposit_applied=3000`, invoice paid 3000¢) →
early-cancel → `refunded_cents=3000`, deposit ledger sum = **−3000¢**.
Late-cancel variant forfeits another 3000¢ on top of the applied 3000¢.
Client gets invoice credit *and* cash refund (or studio forfeits money
already credited).
Fix: `create_invoice` should require the appointment to be `completed`
(or at least not cancellable) before applying a deposit, and
cancel/no-show must base refund/forfeiture on the remaining ledger
balance (`_deposit_balance`), not `deposit_paid_cents`.

### C4. Concurrent payments overpay invoices and multi-spend gift cards (TOCTOU)
`services.py:1080` (`record_payment`), similarly `pay_deposit` (615),
`cancel_appointment`, `complete_appointment`: all balance/status checks
run *before* `store.transaction()`; only the writes are inside
`BEGIN IMMEDIATE`. The store lock (`store.py:225`) is per-`Store`
instance, so the web dashboard + a CLI command (two connections to the
same file — a normal setup) race freely. (`book_appointment` correctly
re-checks conflicts inside the transaction; payments do not.)
Repro: file DB, invoice 5000¢, gift card 5000¢, 6 threads each with its
own `TattooService` on the same file paying 5000¢ by that card,
60 trials → **9/60 trials overpaid**, worst case `paid_cents=30000` on a
5000¢ invoice with the single 5000¢ card (each writer wrote back the
stale balance, so the card ended at 0, not negative — the spend is
invisible in the card balance).
Fix: move all reads/checks inside the write transaction (re-read
invoice, payments sum, gift-card balance after `BEGIN IMMEDIATE`), as
booking already does for conflicts.

## Major

### M1. Retail sale is not atomic; gift-card sale corrupts state
`services.py:1143` (`sell_product`). It commits `create_invoice`
(stock decremented) and *then* calls `record_payment`, with no
gift-card-code parameter.
Repro: `sell_product(client, balm, qty=2, method="gift_card")` raises
`ValidationError: gift_card_code is required` — but stock already went
20→18 and an unpaid 3000¢ invoice remains. The operator sees an error
and reasonably retries, decrementing again.
Fix: validate method/code before creating the invoice, or wrap both
steps so failure rolls back; add a `gift_card_code` parameter.

### M2. Backup restore accepts empty/garbage payloads; wipes policy settings
`io_csv.py:144` (`_validate_backup`), `io_csv.py:185` (`restore_backup`).
Validation checks table/column names and FK ids only — not that all
tables are present, not value types/ranges, not settings rows.
Repro 1: `restore_backup(svc, {"app":"tattoodesk-pro","version":1,
"tables":{}})` succeeds, deletes everything, and leaves **zero
settings**: `get_settings()=={}`, `setting_int("min_age")==0` — the 18+
gate, deposit percent, consent validity etc. all silently become 0
(`setting_int` defaults missing keys to `"0"`).
Repro 2: a backup with `stock_qty=-50`, `date_of_birth="not-a-date"`,
gift-card `balance_cents=-9999` restores without complaint.
Repro 3: a clients row of just `{"id":99}` raises raw
`sqlite3.IntegrityError` (uncaught by the CLI, which only handles
`TattooError/ValueError/OSError` → traceback), though the transaction
does roll back and existing data survives.
Fix: require all tables present; validate types/ranges/statuses/dates
per column; require the full settings key set with valid values; wrap
sqlite errors in `ValidationError`.

### M3. Future appointments can be completed, freeing the slot for double-booking
`services.py:728` (`complete_appointment` has no date check),
`services.py:509` (`_conflicts` only considers `status='scheduled'`).
Repro: book 2026-03-02, pay deposit, approve design, complete it on
2026-02-02 → `completed`, healing follow-ups scheduled from today
(2026-02-16/03-16). Then booking the *same* client/artist/station at
2026-03-02 10:00 succeeds — two records of work in one slot, and the
touch-up free-window clock starts a month early.
Fix: refuse completion before the appointment start (allow a small
grace window if desired); consider completed appointments in conflict
checks for their original slot.

### M4. Reschedule bypasses every eligibility gate and keeps the old deposit
`services.py:700` (`reschedule_appointment`) checks only availability
and conflicts — not client age/consent, artist license/bloodborne,
station compliance — and does not recompute `deposit_required_cents`
when duration changes.
Repro: book 2026-02-03 (60 min, deposit 3000¢) → reschedule to
2028-06-01 08:00 with `duration_minutes=720` succeeds although consent
expired 2027-01-15 and license 2027-06-01, and deposit due stays 3000¢
for a 12-hour session. (Completion re-checks would eventually block the
work, but the calendar/deposit state is wrong until then.)
Fix: run the same eligibility checks as booking for the new date and
recompute the deposit (requiring top-up before completion).

### M5. Backdating defeats late-cancel forfeiture and gift-card expiry
`services.py:641` (`cancelled_at` parameter), `services.py:1080`
(`paid_on` parameter; gift-card expiry is compared to the
caller-supplied `paid_on`, not today).
Repro 1: appointment 25h away (late, 100% forfeit) cancelled with
`cancelled_at="2026-01-20 10:00"` → `late=False`, full 3000¢ refund.
Repro 2: gift card expired 2026-01-01 (also: creating an
already-expired card is allowed) redeemed on 2026-02-02 with
`paid_on="2025-12-31"` → invoice `paid`, card `redeemed`.
The CLI does not expose these parameters, so this is an API-level hole;
any future UI/import path that passes dates through inherits it.
Fix: clamp `cancelled_at`/`paid_on` to not-before-record-creation /
not-after-now, or compare expiry against `max(paid_on, today)`; reject
gift cards created already expired.

### M6. Guardian-consent policy has no age floor
`services.py:191` (`check_client_eligible`). With
`allow_minor_with_guardian=1`, any age passes if guardian name+consent
are set. Repro: client born 2021-01-01 (age 5) with guardian consent →
tattoo appointment booked successfully. If the policy is meant for
16–17-year-old piercing, this is a serious safety/legal exposure.
Fix: add a `guardian_min_age` setting (e.g. 16) enforced below
`min_age`.

### M7. No way to update artists, services, products, or stations
There is `update_client` but no `update_artist`/`update_service`/
`update_product`/`update_station` in the service or CLI (verified by
grep). When an artist's license/bloodborne certification is renewed,
the studio cannot record it — the artist stays blocked forever unless
recreated as a new artist (splitting payroll/history) or the DB/backup
is hand-edited. Same for service prices, product price/sterilized flag,
station type. Client `date_of_birth` is likewise immutable, so a typo'd
DOB can never be corrected.
Fix: add update methods + CLI commands with the same validation as the
add paths (audit-logging cert changes would be a plus).

### M8. Payroll period and revenue misstate collected money
`reports.py:154` (`commission_payroll` filters by invoice `issued_on`,
not payment date); `reports.py:61`/`29` (revenue/summary `collected`
sums `payments` only).
Repro 1: invoice issued 2026-01-15, paid in full 2026-02-02, artist at
50% → January payroll shows 5000¢ commission (before cash existed),
February payroll (when cash was collected) shows 0. Running payroll
monthly as documented either pays early or loses the commission.
Repro 2: late-cancel forfeiting a 3000¢ deposit → revenue/summary
`collected_cents` does not include the forfeited 3000¢ at all (it only
appears in the separate forfeitures report), understating income.
Fix: prorate commission by payments in the period (by `paid_on`);
include forfeited deposits (minus refunds) in collected revenue.

### M9. Web dashboard: no CSRF protection; malformed POST crashes the handler
`web.py:187` (`do_POST`). No Origin/Referer/token check: while the
dashboard runs, any website the operator visits can auto-submit a form
to `http://127.0.0.1:8766/clients` or `/followups/complete` and mutate
data (classic localhost CSRF; verified by code inspection — the handler
performs the mutation for any POST with a parseable body).
Also `int(self.headers.get("Content-Length") or 0)` and the UTF-8
decode sit *outside* the `try`, so a non-numeric/negative/huge
Content-Length or invalid UTF-8 raises uncaught and kills the request
handler (negative length makes `rfile.read(-1)` block until EOF).
Fix: check `Origin`/`Host` or embed a per-process CSRF token in forms;
validate Content-Length (0 ≤ n ≤ some cap) inside the try.

### M10. CSV export is vulnerable to spreadsheet formula injection
`io_csv.py:54` (`export_csv`) writes cell values verbatim.
Repro: client named `=2+5+cmd|' /C calc'!A0` exports as a raw
`=2+5+cmd|...` cell, which Excel/Sheets will evaluate as a formula when
the studio opens the export. Names/notes come from CSV import too, so
an imported client list can plant the payload.
Fix: prefix cells starting with `=`, `+`, `-`, `@`, tab, or CR with a
single quote (or tab) on export.

### M11. No refund/void path once any money is applied
`services.py:1127` (`void_invoice` refuses if any payment exists,
including a deposit application). Repro: invoice with deposit applied
cannot be voided even if issued in error, and there is no refund
operation for payments or gift-card redemptions anywhere — the only
correction path is hand-editing the database. Combined with C3/M1,
mistakes become permanent.
Fix: allow void-with-reversal (negative payment rows, gift-card and
deposit-ledger restoration, restock) with an audit note.

## Minor

- **Cover-up pricing ignores its hourly rate** (`services.py:390`):
  `service_price_cents` only treats `tattoo_hourly` as hourly; a
  cover-up at 14000¢/h × 180 min with min charge 15000¢ prices at
  15000¢ (deposit 4500¢) instead of 42000¢. Quotes for the same work
  use the hourly rate, so quote and deposit disagree.
- **Series bookkeeping** (`services.py:528`): after cancelling session
  1 of 3, the next booking is numbered session 2 again (duplicate with
  the existing session 2); a series created for one service accepts
  bookings for a different service (verified: flash series, piercing
  session booked into it).
- **Patch tests and chemical sterilization are record-only**:
  completing tattoo work with a *positive* patch test for the ink used
  succeeds; a `chemical` sterilization log never satisfies station
  compliance (only `autoclave`+`spore_test` count) with no warning at
  log time. Either enforce/warn or document as records-only.
- **Inactive products remain sellable** (`sell_product`/`create_invoice`
  don't check `active`); verified sale of a deactivated product.
  Zero-total invoices stay in `issued` forever (never `paid`), showing
  as open invoices in client balances.
- **Demo seed false-positive** (`cli.py:44`): `seed_demo` treats *any*
  existing client as "already seeded", so a studio that added one real
  client can never load the demo; seeding is also not transactional, so
  a mid-seed failure leaves partial data that then blocks re-seeding.
- **Expiry-day semantics**: spore test performed Feb 2 with 7-day
  interval is valid through Feb 9 inclusive (8 days); consent signed
  Jan 15 + 365 days is valid through the following Jan 15 inclusive.
  Consistent and defensible, but "weekly spore test" arguably means
  due *on* day 7 — document the inclusive convention.
- **Web POST returns 200 + page** instead of redirect-after-POST, so a
  browser refresh resubmits and duplicates the client.
- **CLI tracebacks**: sqlite errors (e.g. restore M2 repro 3) and a
  corrupt/non-database `--db` file surface as Python tracebacks rather
  than `error: ...` exit 1.

## Verified correct (spot-checked by reviewer)

- Test suite: 309 tests, all pass (see above).
- Money math: `percent_of(1050, 5) = 53` (half-up), `bps_of` VAT
  rounding, hourly charge rounding; all integer cents, no floats.
- Scheduling: half-open overlaps — back-to-back appointments allowed,
  artist/station/client conflicts all detected; booking re-checks
  conflicts inside the write transaction.
- Age: 18th birthday itself counts as 18; blocking medical flags,
  ID verification, consent expiry, artist license/bloodborne expiry,
  design-approval and deposit-paid gates all re-checked at completion.
- Sequential money integrity: second `apply_deposit` on a drained
  deposit is refused; paying a void invoice is refused; duplicate
  invoice lines exceeding stock roll back atomically (stock and
  invoice unchanged); stock never goes negative in single-connection
  use, including jewelry consumption at piercing completion.
- SQL injection: client named `Robert'); DROP TABLE clients;--` is
  stored harmlessly; all values parameterized, table names whitelisted.
- XSS: `<script>alert(1)</script>` as a client name renders escaped
  (`&lt;script&gt;`) on the clients page; all dashboard output goes
  through `html.escape(..., quote=True)`.
- Backup file write is atomic (temp file + rename); restore is a single
  transaction with FK validation and rolls back cleanly on constraint
  failure (data intact after M2 repro 3).
- Demo seed is idempotent on a fresh database (second run reports
  `already_seeded`, per builder report and code path).

## Recommended fix order

1. C1 + C2 (method whitelists — small, closes free-money paths).
2. C3 (deposit lifecycle state machine).
3. C4 (move checks inside transactions).
4. M2 (restore validation; never lose settings), M1, M11.
5. M3–M6 safety/scheduling gates; M7 update paths; M8 reporting;
   M9–M10 web/CSV hardening; then minors.
