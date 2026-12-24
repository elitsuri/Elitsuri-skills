# FrameDesk Pro — build report

## Summary

FrameDesk Pro is a local-first management application for a
picture framing studio, built to the Desk-series pattern: Python 3
standard library only, single SQLite file, transactional service
layer, 148-command CLI, localhost-only read-only web dashboard,
CSV import/export and validated JSON backup/restore. All
documentation is in English. No personal data; the demo data is
fictional.

## Domain coverage

- **Customers** with contact validation (phone or email required,
  unique among active customers), credit limits and on-account
  balances with settlement.
- **Artwork registry**: title, artist, medium (oil, acrylic,
  watercolor, photograph, textile, mirror, …), year, dimensions
  in millimetres, declared value, condition grade/report,
  provenance, photo filename references; permanent sequential
  tags; per-artwork history; insurance-expiry warnings;
  dimensions frozen while a job is open.
- **Framing geometry** (exact integer mm/mm²): mat window
  (artwork − 2×overlap), mat outer / rabbet size (artwork +
  2×border), glass/backing cut size (rabbet − clearance), frame
  outer size (rabbet + 2×moulding width), four mitred moulding
  pieces, required moulding length with kerf and waste, material
  areas, diagonal, aspect ratio; sheet planning with rotation,
  waste area and utilisation; mat-border suggestions
  (standard/wide/narrow/bottom-weighted) and standard-size fit.
  Worked example (400×300 mm art, 60 mm mat, 30 mm moulding,
  5 mm overlap, 2 mm clearance, 3 mm kerf, 10% waste): window
  390×290, mat outer 520×420, glass 518×418, outer 580×480,
  pieces [580, 580, 480, 480], perimeter 2120 mm, required
  2346 mm.
- **Price calculation**: materials + labor in integer cents,
  each component rounded up — moulding per metre on required
  length, mat/glass/backing per square metre on piece area (or
  per sheet), labor per minute at an hourly rate, hardware,
  markup and capped discount. The same pricing snapshots chosen
  materials into a job estimate.
- **Framing jobs**: ten kinds (custom frame, reframe, mat only,
  glass replacement, mount only, frame repair, shadow box,
  canvas stretch, conservation mount, installation) on one
  guarded pipeline (intake → design → estimate approved → cutting
  → assembly → quality check → ready → delivered, plus on-hold
  with resume, cancelled, unclaimed, disposed).
  Estimate-approval gate and deposit policy before cutting.
- **Materials inventory**: moulding stocked by millimetre, mat
  board / glass / backing by sheet (with sheet dimensions),
  hardware and retail by piece; logged stock moves, low-stock
  alerts, stock counts, and cutting that decrements exactly once
  under idempotency keys, all-or-nothing across materials, with
  per-cut waste and utilisation records. Hardware fitted to a job
  decrements and bills atomically.
- **Quality-check gate**: diagonal square tolerance (default
  3 mm) plus corners/glass/mat/backing/hardware checks; ready is
  blocked until the latest check passes; rework loop counted.
- **Money**: integer cents only; payments/refunds capped at the
  balance; idempotency keys; on-account settlement; gift
  cards/store credit with an exactly-once ledger and expiry;
  sequential VAT invoices (never reused, including across
  restore) with supplementary, credit and void invoices.
- **Retail sales** of framed artwork, prints, hardware and
  moulding by the millimetre, with discounted-share returns that
  refund to the cent.
- **Damage/loss claims** with frozen declared value and an
  aggregate liability cap per job.
- **Unclaimed artwork**: storage-fee accrual (idempotent per
  day), collection warnings, disposal after notice period plus
  minimum warnings plus final-warning grace.
- **Staff**: bench assignments by stage, shifts with overlap
  protection, hourly/piece/commission payroll with rate
  snapshots, certification/insurance expiry warnings.
- **Reports** grouped by currency (never mixed): summary,
  revenue, WIP/aging/overdue, artworks, inventory value,
  cutting yield/waste, technician productivity, payroll, gift
  cards, claims, unclaimed, invoices, customer balances,
  expenses, quality checks, retail, service mix, end-of-day.
- **CSV** export (formula-injection safe) and all-or-nothing
  import; **JSON backup/restore** validated fail-closed (unknown
  fields, bool-as-int, floats, dangling references, duplicate
  uniques, negative money, broken totals/ledgers/stock chains,
  foreign markers), with sequence high-water marks merged so
  numbers are never reissued.
- **Concurrency/atomicity**: one re-entrant lock, `BEGIN
  IMMEDIATE` transactions, rollback on any rejected operation;
  concurrent payments cannot over-collect and concurrent cutting
  cuts once (tested with threads).

## Verification

- `python3 -m unittest discover -s tests` — **460 tests, all
  passing** (geometry/pricing math, customers/staff/catalog/
  inventory/artworks, job pipeline, cutting and waste, QC gate,
  money/gift cards/invoices, retail/claims/unclaimed,
  assignments/shifts/payroll, reports, CSV, backup/restore, CLI,
  web dashboard, adversarial edge cases and concurrency).
- CLI smoke-tested end to end: demo seed, customer/artwork/job
  creation, estimate approval, deposit, cutting, QC gate, payment,
  invoice, delivery, backup/restore.
- Dashboard smoke-tested over HTTP on 127.0.0.1 (health, summary
  API, HTML, 404, forbidden Host, read-only POST), and
  non-localhost binding refused.

## Independent re-verification (post-review)

The adversarial review in `docs/REVIEW.md` (1 critical, 14 major,
11 minor at 363 tests) was fixed in three rounds and then
independently re-verified with 40 additional throwaway probes
driving the public API — variations, not copies of the regression
tests: restore tampering cross-checks (gift payment/ledger in
both directions, claim cap vs frozen declared value, job and
retail invoice gross, credit sign, padded retired identifiers
for all four kinds, settings replaced wholesale, incoherent
status/date states), future `as_of` (tomorrow, not just far
future), QC freshness after repeated rework and hold/resume,
cut-records requirement, deposit refund after the gate at
assembly/QC/ready, post-approval line/material/discount/
dimension changes, kerf/waste snapshot, retail-return credit
notes (partial and full), storage-supplementary void, credit
below amount paid, claim currency/zero-cap/partially-paid
rules, shop-currency relabel guard, payroll double piece /
commission on refunds / future work, artwork sale during an
open job, concurrency (parallel payments, gift spend, invoice
issue, cutting, refund), and web Host/method hardening.
All 40 probes pass; the suite is green at 460 tests.

Two findings from that re-verification, both fixed with
regression tests in `tests/test_fixer_round3.py`:

- **Custom gift codes advanced the GC sequence.** The restore
  high-water merge counted the trailing digits of any retired or
  live gift code, so a retired custom code `PROMO9` pushed the
  next auto-generated code to `GC-000010` (and `SALE2026` would
  have pushed it to `GC-002027`). The code was wrong, not the
  test: only identifiers in the system's own `PREFIX-<digits>`
  shape (`INV-`, `FRM-`, `GC-`, `ART-`, padding/case-insensitive)
  carry a sequence number. Custom codes remain protected from
  reuse by the retired-identifier and live-code checks, so the
  never-reuse invariant is unchanged.
- **Auto gift codes collided with custom GC-shaped codes.**
  Issuing a custom `GC-000001` (or cancelling one, retiring it)
  made the next auto-generated code fail with a conflict.
  Auto generation now skips taken/retired numbers; explicitly
  requesting a used code still conflicts.

## Known limitations

- Photos are filename references only; image files live outside
  the app.
- The dashboard is read-only; all writes go through the CLI or
  the service API.
- Single-studio, single-database design; no multi-user sync or
  online payments.
- Sheet-goods cutting plans one piece per sheet calculation
  (area-based sheet count with fit/rotation check); it does not
  nest multiple pieces onto one sheet.
