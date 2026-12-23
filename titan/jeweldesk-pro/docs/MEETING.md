# JewelDesk Pro — product meeting

**Attendees:** Product lead (chair), jewellery domain advisor
(master jeweller / gemmologist), engineering, QA.
**Purpose:** agree the domain model and the non-negotiable rules
before building the Desk-series product for jewellery repair
studios.

## Who this is for

A small repair studio (1–6 benches) taking in rings, necklaces,
bracelets, earrings and pendants that are often worth more than
the car they arrived in — and, unlike most repair trades, made of
materials whose value moves with the spot price. Work runs for
days to weeks, estimates need customer approval before metal is
cut or a stone is unset, and a piece is not "done" when it looks
finished — it is done when its weight, stone count, finish and
sizing have been checked against what came in. The studio also
sells finished jewellery and materials, writes insurance
valuations, and occasionally ends up storing a piece nobody
collects.

## Decisions

1. **The piece is a first-class record, not a job note.** Registry
   entry per piece: permanent tag, type, brand, hallmark year and
   hallmark, metal and purity (a purity is only valid for its
   metal — 18k silver does not exist), weight in integer
   milligrams, ring size in US half steps, identifying marks,
   provenance, declared value, condition grade/report, photo
   filename references (filenames only — never paths or URLs).
   Stones set in the piece are their own records (type, carat
   hundredths, count, setting, colour, clarity). Studio-owned
   pieces have no customer and sit `for_sale`.

2. **One guarded pipeline for all eleven job kinds.** Intake →
   assessment → estimate approved → bench work → quality check →
   ready → collected, plus on-hold (resumes to the stage it left),
   cancelled, unclaimed and disposed. No skipping. Cancellation
   only before bench work, and only after collected money is
   refunded — the studio never keeps a deposit on a cancelled job
   by accident.

3. **Estimate approval and deposit are hard gates.** Approving an
   estimate records the approved amount and computes the deposit
   due (configurable percent, rounded up). Bench work cannot start
   until the deposit is collected. Two holes sibling products were
   failed for are closed by design: lines/materials added after
   approval raise the deposit due in step (approval cannot be
   bypassed by fitting expensive materials against the original
   small deposit), and a refund after bench work starts cannot
   drop held money below the deposit due.

4. **QC gate with epochs.** Each check records weight variance vs
   the intake weight frozen on the job, finish score, stone-count
   variance vs the intake count, and sizing verified; the
   pass/fail verdict is computed and frozen on the row. Ready is
   blocked until the latest check in the current epoch passes.
   Rework (quality check → bench work) is counted and increments
   the epoch, so a pre-rework pass — even one logged the same
   day — can never carry a job to ready. Valuation jobs are
   exempt: nothing was touched.

5. **Integer jewellery math.** Weights are milligrams, stone
   weights are carat hundredths, ring sizes are US half steps with
   an exact US/UK/EU/circumference table, metal value is
   weight × fineness permille × spot price per gram. No float
   ever touches money, weight or size; rounding is half up and
   documented with a worked example in the README.

6. **Money in integer cents, currencies never mixed.** Deposits,
   payments and refunds capped at the balance; idempotency keys on
   payments, deposits, gift-card issue/redeem, stock moves,
   materials fitting/consumption and retail sales so a
   double-click or retry never double-charges or
   double-decrements. Credit accounts with limits. Gift-card
   refunds return to a live same-currency card. Sequential VAT
   invoices with supplementary/credit/void; numbers never reused,
   even across a restore of an older backup. A future `as_of`
   date can never expire gift cards, invent storage fees or mark
   a piece unclaimed.

7. **Materials are consumed exactly once, all-or-nothing.** Metal
   by the milligram, stones and findings by the piece. Fitting
   materials to a job bills and decrements in one transaction;
   multi-line consumption checks every line before decrementing
   any. Consumed-material lines cannot be deleted; material goes
   back through a logged stock return. Waste is its own stock
   reason so metal usage/waste reporting is honest.

8. **Claims freeze the declared value** at intake (amount,
   currency, initial job total, cap multiplier) and share one
   aggregate liability cap per job. A zero cap stays zero — it is
   never recomputed from live settings. Approving a second claim
   cannot push the aggregate over the cap, and a partially paid
   claim cannot be investigated or rejected out from under its
   payout.

9. **Unclaimed pieces** accrue storage fees after a free period
   (accrual idempotent per day), warnings are logged by channel,
   and disposal requires the notice period, a minimum number of
   warnings recorded after the free period, and a final-warning
   grace period.

10. **Payroll snapshots.** Hourly rate on the shift, piece rate on
    the assignment (paid once per stage per job unless declared
    rework), commission rate on the payment, net of refunds —
    later rate changes never rewrite history. Payroll groups by
    currency. Future-dated shifts and assignments cannot be paid.

11. **Fail-closed data exchange.** CSV import is all-or-nothing
    per file; export is formula-injection safe. JSON backup
    validation rejects unknown fields, booleans posing as
    integers, floats, dangling references, duplicate unique
    values, negative money and foreign app markers — and
    reconciles across tables (gift payments vs the gift ledger,
    claim caps vs the frozen declared value, invoice gross vs
    job/sale totals, stock ledger chains, QC epoch coherence)
    before anything is written. Retired identifiers are honoured
    and settings are replaced wholesale on restore.

## Explicitly out of scope

Online payments, customer-facing portal, photo storage (filename
references only), live spot-price feeds (spot prices are entered
by the studio), multi-studio sync, and any network access. The
dashboard binds localhost and is read-only.

## Quality bar

Same as the rest of the Desk series: Python standard library
only, single SQLite file, transactional mutations, 350+ unit
tests including adversarial input (NaN/Infinity, booleans as
ints, SQL injection strings, formula-injection CSV cells,
concurrent payments and consumption, restore tampering), a
130+ command CLI, demo data, and English documentation
throughout.
