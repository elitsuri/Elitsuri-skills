# ShoeDesk Pro — Build Report

## What was built

A complete, fully-local shoe repair / cobbler shop management
application in Python 3 (standard library only, single SQLite
file), mirroring the structure and quality bar of the existing
Desk Pro line with original shoe-repair domain logic:

- `src/shoedesk/` — `domain.py` (constants, validation, money/VAT
  math, pipeline and unit rules), `store.py` (SQLite store with
  WAL, foreign keys, re-entrant transactions, high-water sequence
  counters, retired-identifier registry, corruption refusal),
  `services.py` (all business logic), `reports.py`, `io_csv.py`
  (CSV + semantically validated backup/restore), `cli.py`
  (121 commands), `web.py` (read-only localhost dashboard with
  strict Host validation), `errors.py`, `__init__.py`,
  `__main__.py`.
- `examples/demo-data.json` — demo shop: 4 staff, 12 price-coded
  services, 8 inventory items, 4 customers, 6 jobs across pipeline
  stages (including a key-cutting job, a fragile suede heel, and a
  ready job past the free-storage window), 2 expenses. Seeded
  idempotently by `demo`; refuses to merge into a non-empty
  database without `--force`.
- `tests/` — helpers plus seven test files (including
  `test_review_fixes.py`, the adversarial-review regressions).
- `install.bat`, `run.bat`, `build-exe.bat`, `launcher.py`,
  `pyproject.toml`, `LICENSE`, `README.md`, `docs/MEETING.md`.

## Domain coverage

Customers (unique contacts, credit limit / on-account balance),
intake tickets with claim numbers and per-item tags (pair/single/
bag/belt/leather goods/key; shoe type, brand, size, colour,
material, condition and photo notes, declared value,
fragile/delicate acknowledgment gate), service catalog with price
codes and per-pair/single/item/key unit enforcement (resole,
half-sole, heels, stitching, zipper, leather patch, stretching,
cleaning, waterproofing, key cutting, hardware, dyeing,
orthopedic), guarded received→assessed→in_progress→
quality_check→ready→picked_up pipeline with free-rework QC loop,
rush surcharges (+50%/+100%), discounts (rejected when over-large,
never capped), deposits that cannot be re-collected, payments
capped at balance with idempotency keys, refunds by original
route, partial pickup and on-account handover within credit
limits, materials/retail inventory with logged stock moves and
low-stock alerts, retail sales with discounted-share returns,
bench assignments and hourly/piece/commission payroll with rate
snapshots, gift cards/store credit with exactly-once ledger and
expiry, damage/loss claims with aggregate liability cap,
unclaimed-items storage-fee accrual (idempotent) with warnings and
disposal policy, sequential VAT invoices (never reused, no double
invoicing, supplementary invoices for later charges),
multi-currency integer-cent money grouped by currency in reports,
14 reports including end-of-day reconciliation, CSV import/export
with formula-injection escaping, and JSON backup/restore validated
against the money invariants before replacing anything.

## Verification

- Test suite: **395 tests, all passing**
  (`PYTHONPATH=src python3 -m unittest discover -s tests`;
  plain `unittest`, also runs under pytest). Coverage includes the
  full illegal-transition matrix of the job pipeline, money
  parsing/VAT/settings boundaries, deposit and refund-route caps,
  gift-card ledger integrity, claims aggregate cap, storage
  accrual and disposal policy, inventory move accounting,
  payroll snapshots, CSV round-trips and formula injection,
  backup tamper rejection (totals, floats, dangling references,
  duplicate tickets, ledger sums, plus the review's cross-field
  tamper matrix: refund tender/currency, payment/invoice linkage,
  gift-card status vs balance, claim caps, deposit recomputation,
  duplicate phones, account-balance recomputation, settings
  completeness/normalization), restore never reissuing
  ticket/tag/invoice/gift-card numbers, concurrent payments never
  overpaying, CLI end-to-end counter flow, and the dashboard over
  HTTP (routes, health, 404, 405, non-local Host rejection).
- CLI commands: **121**, counted programmatically from the
  argparse subparser registry (and asserted unique in the suite).
- CLI smoke-tested in a clean directory: `init`, `demo` seed
  (4 staff / 12 services / 8 inventory / 4 customers / 6 jobs /
  2 expenses), `report-summary`, customer creation, key-cutting
  job intake (`T-000007`, tag `SD-000007`), and `backup` file
  output. Demo re-seed is a no-op; export/backup refuse to
  overwrite the live database file.

One defect was caught and fixed during the build: the bare
`advance` command excluded `in_progress` as a default next stage
(to block QC→rework without a QC record), which also blocked the
legitimate assessed→in_progress step; the exclusion now applies
only from `quality_check`. A second fix: demo seeding walked
picked-up jobs through the `unclaimed` stage; it now skips that
stage unless it is the target.

## Independent review fixes

The adversarial review in `docs/REVIEW.md` scored the as-built
product 6.5/10 with findings C1-C5 (critical), M1-M12 (major) and
m1-m7 (minor). All 24 findings are fixed in the service/domain/
io/web layers — no README claim was weakened to make a defect
disappear — and each repro is covered by regression tests in
`tests/test_review_fixes.py` (58 new tests; 337 -> 395 total, all
passing). `docs/FIXES.md` lists every finding, what changed, the
design choices made where the review left the behavior open
(expired gift-card payout, settled-account refund route, retail
invoice vs returns, storage rate history), and the covering test
names. The CLI command count is unchanged at **121**
(`customer-update` gained a `--reactivate` flag; no command was
added or removed). Schema version is now 2 (commission snapshots
on payment/refund rows, assignment currency, soft-delete stamps);
v1 backups still restore, with legacy defaults for the new
columns, and v1 databases are migrated in place.

## Known gaps / deliberate limits

- Dashboard is read-only by design; all mutations go through the
  CLI/service layer.
- No card-terminal, SMS/email, cloud sync or multi-branch support
  (see `docs/MEETING.md` non-goals). Intake photos are referenced
  by note, not stored.
- On-account charging is available only in the shop currency
  (account balances are single-currency by design); other
  currencies settle per job.
- Prices are VAT-inclusive; the invoice extracts the VAT portion
  at the configured rate.
- Independently reviewed (docs/REVIEW.md, 6.5/10 as built); every
  finding C1-C5, M1-M12 and m1-m7 has been fixed with regression
  tests — see docs/FIXES.md. Not yet packaged or published — that
  is the next step in the TITAN pipeline.
