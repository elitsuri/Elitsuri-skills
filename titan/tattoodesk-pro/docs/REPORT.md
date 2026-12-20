# TattooDesk Pro — build report

Built 2026-12-20 by the TITAN builder agent. Fully local tattoo &
piercing studio management; Python 3.11+ standard library only;
single SQLite file; integer cents; no network calls; English docs.

## Layout

- `src/tattoodesk/errors.py` — typed errors
- `src/tattoodesk/domain.py` — constants and pure rules (age, money,
  availability, validation)
- `src/tattoodesk/store.py` — SQLite schema, thread-safe store,
  BEGIN IMMEDIATE transactions
- `src/tattoodesk/services.py` — all business logic and safety gates
- `src/tattoodesk/reports.py` — revenue, utilization, no-show n/N,
  forfeitures, service mix, payroll, compliance, follow-ups,
  inventory, balances
- `src/tattoodesk/io_csv.py` — CSV export/import, atomic JSON
  backup/restore with FK validation
- `src/tattoodesk/web.py` — local dashboard (http.server, escaped,
  no external assets)
- `src/tattoodesk/cli.py` — argparse CLI + relative-dated demo seed
- `examples/demo-data.json`, `launcher.py`, `install.bat`, `run.bat`,
  `build-exe.bat`, `LICENSE`, `pyproject.toml`, `README.md`

## Domain coverage

Clients (DOB/18+ or guardian policy, medical flags incl. blocking
set, ID verification, consent expiry, patch tests); artists/piercers
(styles, piercing types, license/bloodborne/first-aid expiry, hourly
rate, commission, availability, portfolio tags); stations with
sterilization + spore-test blocking; services (hourly/flat/piercing
with jewelry/consultation/touch-up free-window/cover-up);
conflict-safe appointments with deposits, cancellation/no-show
forfeiture, design approval gate, multi-session series with
progress; needle/ink-lot traceability, aftercare flag, healing
follow-ups, incident log; inventory (inks, needles, jewelry with
material/gauge/sterilized, aftercare retail) with movements and
low-stock alerts; quotes with range, VAT invoices, partial payments,
gift cards, deposit ledger, commission payroll; reports; CSV and
JSON backup/restore; CLI and web dashboard; demo seed.

## Verification

- Test suite: **370 tests, all passing** (309 original +
  61 review regression tests in `tests/test_review_fixes.py`)
  (`PYTHONPATH=src python3 -m unittest discover -s tests -v`).
  Coverage: domain math, eligibility/age/consent, patch tests,
  artist/station/service rules, sterilization blocking, scheduling
  conflicts, deposits/cancellation/no-show/reschedule, design
  workflow, completion gates and traceability, series, touch-ups,
  incidents, quotes, invoices/VAT/deposit application, payments,
  gift cards, inventory, all reports, CSV import/export,
  backup/restore validation, CLI end-to-end (init/seed/report/
  export/backup), web rendering and HTML escaping.
- CLI smoke (after review fixes, temp DB): `seed-demo` (3 clients,
  3 artists, 4 stations, 6 services, 4 products, 3 appointments),
  `report summary` (deposits held 10050 cents) — succeeded.

## How to run

```bash
python3 launcher.py --db tattoodesk.db seed-demo
python3 launcher.py --db tattoodesk.db report summary
python3 launcher.py --db tattoodesk.db serve --port 8766 --open
```

Windows: `install.bat` then `run.bat`. Optional EXE: `build-exe.bat`.

## Known limitations

- Dashboard is read-mostly (add-client and complete-follow-up POSTs);
  full operations are CLI-first.
- No reminders/online booking/multi-location (by design: fully local).
- Booking checks station sterilization as of today, not the
  appointment date (see docs/MEETING.md decision 2); completion
  re-checks on the day.

## Independent review fixes (2026-12-20, docs/REVIEW.md)

All 4 Critical, 11 Major and 8 Minor findings fixed; regression
tests in `tests/test_review_fixes.py` (61 tests).

- **C1** `record_payment`/`sell_product` reject `method="deposit"`
  (external-method whitelist); deposit application keeps its own
  ledger path.
- **C2** `pay_deposit` accepts `gift_card_code` and debits the card
  in the same transaction; `deposit` method rejected there too.
- **C3** Deposits apply only to completed appointments;
  cancel/no-show refund/forfeit from the remaining ledger balance,
  never `deposit_paid_cents`.
- **C4** Check-then-write operations open `BEGIN IMMEDIATE` before
  any balance/status check (public wrapper + `_impl` body, nested
  savepoints in the store, `busy_timeout` for concurrent
  connections). Thread-race tests: 6 concurrent gift-card payments
  and 4 concurrent deposit payments each succeed exactly once.
- **M1** Retail sale is one transaction (invoice + stock + payment)
  with `gift_card_code`; failure rolls everything back.
- **M2** Restore validates all tables present, every column's type/
  range/status/date, uniqueness, cross-field rules, FKs and the
  full settings set with valid values; sqlite errors surface as
  `ValidationError`. Older backups missing the new
  `guardian_min_age`/`demo_seeded` settings or
  `payments.refund_of_payment_id` restore with safe defaults.
- **M3** Completion refused before start (60-minute grace);
  completed appointments still occupy their slot in conflict checks.
- **M4** Reschedule re-runs client/artist/station eligibility for
  the new date and reprices `deposit_required_cents`.
- **M5** `cancelled_at` cannot predate booking or be future;
  `paid_on` cannot be future or predate issue; gift-card expiry is
  judged against today; already-expired cards cannot be created.
- **M6** New `guardian_min_age` setting (default 16) floors the
  guardian-consent policy.
- **M7** `update_artist`/`update_service`/`update_product`/
  `update_station` + client `date_of_birth`, with add-path
  validation and CLI commands (`update-*`). No separate audit-log
  table (the review marked it a plus, not a requirement).
- **M8** Payroll prorates payments by `paid_on` in the period
  (refunds claw back in theirs); forfeited deposits count in
  summary/revenue collected money (`forfeited_deposits_cents`,
  `deposit_forfeiture` by-method).
- **M9** Dashboard POSTs need a per-process CSRF token and a
  same-origin `Origin` when present; Content-Length/body validated
  inside the handler (clean 400, server survives).
- **M10** CSV export prefixes formula-leading text cells
  (`= + - @ tab CR | %`) with a single quote.
- **M11** `refund_payment` (partial/full) and
  `void_invoice(refund_payments=True)` / CLI `--refund`:
  negative payment rows linked via `refund_of_payment_id`,
  gift-card and deposit balances restored, restock, audit note.
  Plain void of a paid invoice still refuses by default.
- **Minors:** hourly cover-up pricing; series session numbers reuse
  freed slots and series service mismatch is rejected; positive
  patch test blocks completion for named substances and chemical
  sterilization logs carry a record-only warning; inactive products
  are not sellable/invoiceable; zero-total (and deposit-covered)
  invoices are born `paid`; demo seed uses an explicit marker and
  one transaction (works with existing real clients); inclusive
  expiry-date convention documented in README; web POSTs redirect
  (303); CLI surfaces sqlite/corrupt-DB errors as `error: ...`
  exit 1 instead of tracebacks.

Existing tests updated where behavior legitimately changed:
deposit application now requires completion first; creating an
already-expired gift card is rejected; follow-up dates follow the
appointment day; a completed slot stays occupied (was
`test_completed_frees_slot`); client `date_of_birth` is updatable
so the unknown-field test uses `created_at`; test helpers advance
the clock to the appointment start before completing.
