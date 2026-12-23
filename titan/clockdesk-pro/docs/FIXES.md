# ClockDesk Pro — review fixes

Fixes for the independent adversarial review in `docs/REVIEW.md`
(score 6.5/10: 0 critical, 12 major M1–M12, 9 minor), for the
residuals found by independent verification of that fix pass, and
for the round-2 re-verification residuals. Regression tests live
in `tests/test_review_fixes.py` (original findings and first
residual round) and `tests/test_reverify_fixes.py` (round 2);
each test replays the reviewer's scenario and asserts the fixed
behaviour. Full suite:
`PYTHONPATH=src python3 -m unittest discover -s tests`
— **421 tests, all passing** (schema version 4).

## Major (original review)

- **M1 — refunded deposit opened the workshop gate.** The gate
  and deposit re-collection now use net deposits (gross deposits
  minus refunds), so a refunded deposit neither opens the gate
  nor blocks re-collecting it.
- **M2 — regulation gate.** Qualifying days must be consecutive
  calendar days inside the current testing period; readings
  cannot predate intake or the start of testing, and a bad
  reading is not silently overwritten by a good one the same
  day. See also the residual and round-2 entries below.
- **M3 — storage fees accrued into the future.** `accrue_storage`
  and `mark_unclaimed` reject a future `as_of`, so the
  free-storage period cannot be bypassed.
- **M4 — gift-card refunds.** A refund cannot change currency or
  land on an expired/cancelled card; it returns to the original
  card or to a live same-currency card. Retail returns are the
  deliberate exception — goods are always returnable, so the
  refund is rerouted and recorded (round 2 below).
- **M5 — on-account currency mixing.** Foreign-currency jobs and
  sales cannot be charged to the (shop-currency) account, the
  shop currency cannot change while a balance is open, and
  settlement records the currency actually owed.
- **M6 — job total vs live invoice.** Line removal, discounts
  and storage accrual can no longer silently diverge from a
  live invoice: total changes after invoicing are blocked or
  forced through supplementary/credit invoices, and storage
  accrual after a paid invoice reopens the balance visibly.
- **M7 — claim cap not frozen.** The liability cap is frozen at
  job intake from the declared value (with its currency, the
  initial job total and the cap multiplier) and the aggregate
  of all claims is checked against that one cap; later
  declared-value or line changes cannot raise or lower it.
- **M8 — customer's clock sold mid-restoration.** Status flips
  to `for_sale` and retail clock sales are blocked while a job
  is open or the clock is customer-owned.
- **M9 — restore accepted tampered totals.** Backup validation
  recomputes cross-field consistency fail-closed: line sums vs
  totals, invoice net + VAT = gross, gift-card ledger vs
  balance, payment/refund caps, account balances, claim caps,
  status coherence, and currency/date/name validity — before
  anything is written. Note the backup is still **unsigned**:
  validation catches inconsistency, not authorship, so a
  consistently rewritten backup cannot be told from a genuine
  one. Protect the backup file like the database itself (also
  stated in `README.md` and `docs/REPORT.md`).
- **M10 — payroll.** Commission is net of refunds; piece rate
  is snapshotted at assignment finish and cannot be paid twice
  for the same stage without declared rework.
- **M11 — revenue double-counted gift cards.** Gift-card sale
  and redemption are counted once (likewise account charges and
  settlements); reports group by currency and never mix them.
- **M12 — dashboard Host check.** Non-localhost `Host` headers
  are rejected (403), closing the DNS-rebinding read path;
  duplicate `Host` headers are rejected too (round 2).

## Minor (original review)

- Supplementary invoices are capped and tied to the job total;
  supplementary/manual credit invoices are job-only.
- A fully returned sale cannot be invoiced; a disposed job
  cannot be paid, invoiced or claimed against, and claims on
  cancelled jobs are refused.
- Disposal warnings must be recorded after the free-storage
  period, on distinct days, before disposal can proceed.
- `seed_demo` is idempotent.
- A foreign SQLite file without the app marker is refused, not
  adopted.
- `::1` binds correctly; unknown report kwargs return 400, not
  a 500 leaking exception text.
- CSV formula escape covers leading-space/pipe and
  Unicode-whitespace formulas.
- Contact uniqueness is format-insensitive (phone spellings and
  email case); duplicate clock serial markings are refused.
- Idempotency fingerprints cover tender, gift card, method,
  expiry, customer, staff and notes, so key reuse for a
  materially different operation conflicts instead of silently
  replaying.

## Residuals fixed after first verification

- Regulation readings before intake or before the current
  testing period are rejected and never qualify; a failed run
  returns the job to the workshop, counts the rework and
  restarts the testing period, so ready on the intake day is
  impossible under the default three test days.
- `expire_gift_cards` rejects future `as_of` dates.
- Declared-value currency must match the job currency;
  appraisal revaluation under an open job and retail sale at a
  foreign-currency declared price are blocked.
- A retail return after invoicing auto-issues a credit invoice
  (which cannot be voided away), so net invoiced always equals
  what the customer kept.
- A job with a live invoice cannot be cancelled (void first);
  a credit invoice cannot take a total below the amount already
  paid (refund first); a refund after delivery stays visible
  as a receivable, including in currency-grouped reports.
- Restore rejects gift-card double-spend, claim-cap raises and
  incoherent job statuses, while legitimate backups (e.g. cap
  frozen below a later-grown total, ready jobs) still restore.
- Parallel same-stage assignments are blocked (declared rework
  excepted); future assignment timestamps are rejected.
- Disposal is blocked by early warnings or an open balance
  unless the balance is explicitly written off, which records
  the write-off and credits any live invoice.
- Phone identity covers country-code and local forms; CSV
  escape covers Unicode-whitespace formulas; idempotent
  deposit re-collection after refund works; dashboard Host
  parsing and non-GET methods are hardened.

## Round-2 re-verification residuals

- **Historical regulation readings.** Workshop or
  earlier-testing-period readings are retained history: they
  neither pass the gate nor make a legitimate backup
  unrestorable, and a backup tampered to `ready` on historical
  readings alone is rejected. A reading dated before intake in
  a backup is rejected.
- **Disposed is final.** After disposal, refunds, payments,
  invoice issue, credit/supplementary invoices and voiding any
  invoice (standard, supplementary or credit) are all blocked.
- **Delivered void coherence.** Voiding a credit invoice after
  delivery reopens exactly that amount as a receivable and the
  backup restores with the same balance; voiding a
  supplementary invoice after delivery leaves balance 0; a
  backup tampered to delivered-but-never-paid is rejected.
- **Frozen disposal parameters.** Disposal-after days,
  free-storage days and minimum warnings are frozen onto the
  job at disposal (schema v4), so raising the settings
  afterwards neither rewrites history nor breaks restore.
  Frozen parameters on a non-disposed job, or missing/implausible
  values on a disposed job, are rejected on restore. Legacy
  v2/v3 backups restore, freeze the parameters, and re-backup
  as v4.
- **Retail returns always refundable.** When the original
  tender can no longer take the refund — gift card since
  expired or cancelled, or an on-account charge already
  settled — the refund is rerouted (live same-currency card,
  explicit tender, settlement tender, or cash) and each leg is
  recorded as its own refund row. A partly settled account
  splits between the account and the settlement tender. An
  explicitly named wrong-currency gift card fails closed with
  no state change. Repeated partial returns refund each leg
  exactly once and sum to the amount paid.
- **Frozen regulation thresholds.** The thresholds a job passes
  under are frozen onto it; tampering them on an intake,
  testing or ready job is rejected on restore. A zero-test-day
  setting freezes the `-2` sentinel, which survives later
  tightening and restores as passed, while a tampered `0` (or
  `-2` on a merely-testing job) is rejected.
- **Minors.** A zero-declared-value studio clock needs an
  explicit positive sale price (implicit or explicit 0 is
  refused). Phone identity is class-aware: distinct explicit
  country codes never collide, trunk-0/`00` spellings within
  one country code do, and NANP local forms still collide.
  `validate_backup` and `restore` never mutate the caller's
  backup dict (v2, v3 and v4, including on validation
  failure). Duplicate `Host` headers are rejected in any order.

## Known limitation

Backup validation catches inconsistency, not authorship: the
backup is unsigned, so a consistently rewritten backup (every
field changed coherently) cannot be distinguished from a
genuine one. This is documented in `README.md`; protect the
backup file like the database itself. A domestic trunk-0 phone
number written without a country code likewise only matches
itself exactly, since its country is unknown.
