# JewelDesk Pro — build report

## Summary

JewelDesk Pro is a local-first management application for a
jewellery repair studio, built to the Desk-series pattern: Python
3 standard library only, single SQLite file, transactional service
layer, 151-command CLI, localhost-only read-only web dashboard,
CSV import/export and validated JSON backup/restore. All
documentation is in English. No personal data; the demo data is
fictional.

## Domain coverage

- **Customers** with contact validation (phone or email required,
  unique among active customers, format-insensitive matching),
  credit limits and on-account balances with settlement.
- **Piece registry**: rings, necklaces, bracelets, earrings,
  pendants, brooches, anklets, cufflinks, charms, chains, bangles
  and tiaras; brand, hallmark year/hallmark, metal and purity
  (9k/14k/18k/22k/24k gold, 800/925/999 silver, 850/900/950
  platinum, palladium, titanium, steel — purity validated against
  metal), weight in integer milligrams, ring size in US half
  steps, identifying marks (unique among active pieces),
  provenance, declared value, condition grade/report, photo
  filename references; permanent sequential tags; per-piece
  history; insurance-expiry warnings.
- **Stones** set in a piece: type, carat hundredths, count,
  setting, colour, clarity; addition and removal blocked while a
  job is open, as are weight/metal/purity edits, so the piece
  record cannot diverge from the frozen intake snapshot.
- **Repair jobs**: eleven kinds (ring resize, stone replacement,
  stone resetting, prong retipping, chain repair/soldering, clasp
  replacement, polishing/rhodium plating, engraving, restringing,
  custom commission, valuation) on one guarded pipeline (intake →
  assessment → estimate approved → bench work → quality check →
  ready → collected, plus on-hold with resume, cancelled,
  unclaimed, disposed). Estimate-approval gate and deposit policy
  before bench work, with the estimate/approved amount floored at
  the job total so the deposit gate cannot be undercut;
  post-approval line/material growth raises
  the deposit due, the gate is re-checked at quality check, ready
  and resume from hold, and refunds after bench work starts —
  including while on hold from bench work — cannot drop held
  money below the deposit due.
- **QC gate**: weight variance vs the intake weight frozen on the
  job, finish score, stone-count variance, sizing verified;
  verdict and thresholds frozen per check (schema v5), so setting
  changes never retro-pass or retro-fail a logged check; ready
  blocked until the latest check
  in the current epoch passes (configurable minimum checks and
  thresholds, frozen onto the job when it passes). Rework is
  counted and increments the epoch, so a stale pre-rework pass —
  even same-day — never counts. Valuation jobs are exempt.
- **Jewellery math**: exact US/UK/EU/circumference ring-size
  table; pure-metal milligrams from fineness permille; metal
  value and alloy price per gram from a pure spot price; stone
  pricing from carat hundredths — all integer, half-up rounding,
  worked example in the README (4,200 mg of 18k at 6,000 cents/g
  pure = 18,900 cents).
- **Materials inventory**: metal wire/sheet/grain/solder by the
  milligram, stones by the piece with type/carat attributes,
  findings/clasps/chains by the piece, consumables; logged stock
  moves for every change (including waste), low-stock alerts,
  physical stock counts, materials fitted/consumed only in bench
  work or quality check (never pre-approval or on hold),
  decrementing exactly once under idempotency keys (retries
  return the original result, including stock returns), and
  multi-line `consume_materials` that is all-or-nothing.
- **Money**: integer cents only; payments/refunds capped at the
  balance; idempotency keys; on-account settlement; gift
  cards/store credit with an exactly-once ledger and expiry
  (future `as_of` can never destroy balances); sequential VAT
  invoices (never reused, including across restore) with
  supplementary, credit and void invoices; retail returns after
  invoicing auto-credit so invoice gross never diverges.
- **Retail sales** of finished jewellery and materials with
  discounted-share returns that refund to the cent.
- **Damage/loss claims** with frozen declared value, currency,
  basis and multiplier, one aggregate liability cap per job, and
  the zero-cap case (zero multiplier) held at zero.
- **Unclaimed pieces**: storage-fee accrual (idempotent per day,
  future `as_of` rejected), collection warnings, disposal after
  notice period plus minimum warnings plus final-warning grace.
- **Staff**: bench assignments by stage (piece rate paid once per
  stage per job unless rework, and only on bench-stage work — an
  assignment can start only in bench work or quality check, or
  on hold from one of those, never at intake, before deposit,
  once ready/collected/unclaimed, or after cancellation, so
  piece pay cannot be created entirely after bench work;
  finishing a bench-started assignment may be recorded late in
  ready/collected/unclaimed), shifts
  with overlap protection and future shifts excluded from payroll
  until their day arrives, hourly/piece/commission payroll with
  rate snapshots and commission net of refunds and of gift-card
  cancellation payouts, certification/insurance expiry warnings.
- **Valuations** with valuation history grouped by currency and
  expiry warnings.
- **Reports** grouped by currency (never mixed): summary,
  revenue, WIP/aging/overdue, pieces, inventory value, metal
  usage/waste by metal and purity with pure-metal milligrams,
  stones, jeweller productivity, payroll, gift cards, claims,
  unclaimed, invoices, customer balances, expenses, QC, retail,
  service mix, end-of-day.
- **CSV** export (formula-injection safe) and all-or-nothing
  import (customers, staff, services, inventory, pieces, stones,
  expenses); **JSON backup/restore** validated fail-closed
  (unknown fields, bool-as-int, floats, dangling references,
  duplicate uniques, negative money, foreign markers, and
  cross-table reconciliation: gift payments vs ledger, claim caps
  vs frozen declared value/settings, invoice gross vs job/sale
  totals, stock chains, QC epoch coherence, purity/weight/stone
  ranges), with sequence high-water marks merged, retired
  identifiers honoured and settings replaced wholesale from a
  validated complete set (incomplete settings rejected; legacy
  backups fill defaults) so numbers are never reissued and the
  target's policy never leaks into a restore. Intake weight/stone
  snapshots are cross-checked against the piece for open jobs,
  approved estimates must cover the job total, and done
  assignments must belong to jobs that reached bench work.
- **Concurrency/atomicity**: one re-entrant lock, `BEGIN
  IMMEDIATE` transactions, rollback on any rejected operation;
  concurrent payments cannot over-collect and concurrent material
  consumption under one idempotency key consumes exactly once
  (both tested with threads).

## Verification

- `PYTHONPATH=src python3 -m unittest discover -s tests` —
  **507 tests, all passing** (customers/staff/catalog/inventory,
  pieces/stones/valuations, job pipeline and QC gate, money/gift
  cards/invoices, retail/claims/unclaimed, assignments/shifts/
  payroll, reports, CSV, backup/restore including tamper cases,
  CLI, web dashboard, adversarial edge cases, and a dedicated
  jewellery-domain suite: metal/stone/ring math, purity
  validation, QC stale-pass-after-rework, deposit invariants
  after bench work, all-or-nothing consumption, restore tampering
  on jewellery fields, a dedicated regression suite for the
  independent review's five majors and seven minors, and
  regression tests for the verifier residual on assignment
  starts in later job stages).
- CLI smoke-tested end to end: demo seed, customer/piece/stone/
  job creation, estimate approval, deposit, bench work, quality
  check, QC gate refusing `ready` without a passing check, then
  ready and collection.
- Dashboard smoke-tested over HTTP on 127.0.0.1 (health, summary
  API, HTML, 404), non-localhost binding refused, and foreign or
  duplicate `Host` headers rejected.

## Known limitations

- Photos are filename references only; image files live outside
  the app.
- The dashboard is read-only; all writes go through the CLI or
  the service API.
- Single-studio, single-database design; no multi-user sync or
  online payments.
- Spot prices are entered by the studio (no live price feed);
  QC readings are entered manually (no scale/sizer integration).
- Backup validation catches inconsistency, not authorship: the
  backup is unsigned, so a consistently rewritten backup cannot
  be told from a genuine one. Protect the backup file like the
  database itself.
- Legacy schema-v4 backups carry no frozen QC verdicts or
  thresholds, so restore reconstructs QC verdicts from the
  backup's settings. A v4 backup of a ready job whose settings
  were tightened after the job reached ready is therefore
  rejected fail-closed on restore (the reconstructed verdict
  no longer passes the ready gate) rather than restored with a
  retro-failed QC history.
- A domestic trunk-0 phone number written without a country
  code only matches itself exactly for contact uniqueness,
  since its country is unknown; explicit country-code and NANP
  local forms are matched class-aware.
