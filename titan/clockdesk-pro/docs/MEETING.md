# ClockDesk Pro — product meeting

**Attendees:** Product lead (chair), horology domain advisor
(master clock restorer), engineering, QA.
**Purpose:** agree the domain model and the non-negotiable rules
before building the Desk-series product for antique clock
restoration studios.

## Who this is for

A small restoration studio (1–6 benches) taking in longcase, wall,
mantel, carriage, cuckoo and tower clocks, often worth more than
the car they arrived in. Work runs for weeks, estimates need
customer approval before the movement is opened, and a clock is
not "done" when it ticks — it is done when it keeps time on the
test stand for several days. The studio also sells restored
clocks and parts, writes insurance appraisals, and occasionally
ends up storing a clock nobody collects.

## Decisions

1. **The clock is a first-class record, not a job note.** Registry
   entry per clock: permanent tag, type, maker, circa year,
   movement type, serial/dial markings, provenance, declared
   value, condition grade/report, photo filename references
   (filenames only — never paths or URLs). Service history is the
   clock's job list. Studio-owned clocks (bought to restore and
   sell) have no customer and sit `for_sale`.

2. **One guarded pipeline for all eight job kinds.** Intake →
   assessment → estimate approved → in workshop →
   testing/regulation → ready → delivered, plus on-hold (resumes
   to the stage it left), cancelled and unclaimed. No skipping.
   Cancellation only before workshop work, and only after
   collected money is refunded — the studio never keeps a deposit
   on a cancelled job by accident.

3. **Estimate approval and deposit are hard gates.** Approving an
   estimate records the approved amount and computes the deposit
   due (configurable percent, rounded up). The job physically
   cannot enter the workshop until the deposit is collected.
   Rejecting an estimate cancels the job and returns the clock
   status to the owner.

4. **Regulation gate.** Movement work (full overhaul, movement
   service, pendulum/weight, strike repair) must prove itself:
   configurable consecutive test days (default 3) with rate
   deviation within tolerance (default ±30 s/day), beat error
   ≤ 50 ms and amplitude ≥ 180°. A bad day breaks the run.
   Testing → workshop is the rework loop and is counted. Case,
   dial, appraisal and house-call jobs are exempt — no movement
   was regulated.

5. **Money in integer cents, currencies never mixed.** Deposits,
   payments and refunds capped at the balance; idempotency keys
   on payments, deposits, gift-card issue/redeem, stock moves,
   parts fitting and retail sales so a double-click or retry
   never double-charges or double-decrements. Credit accounts
   with limits; delivery on account only inside the limit.
   Gift-card refunds return to a card. Sequential VAT invoices
   with supplementary/credit/void; numbers never reused, even
   across a restore of an older backup.

6. **Parts fitted to a job are billed and decremented exactly
   once**, in one transaction: if stock is short, neither the
   stock nor the job changes. Consumed-parts lines cannot be
   deleted; parts go back through a logged shelf return.

7. **Claims freeze the declared value** at claim time and share
   one aggregate liability cap per job (the lesser of the frozen
   declared value and a configurable multiple of the job total).
   Approving a second claim cannot push the aggregate over the
   cap.

8. **Unclaimed clocks** accrue storage fees after a free period
   (accrual is idempotent per day), warnings are logged by
   channel, and disposal requires both the notice period and a
   minimum number of warnings. House calls never accrue storage.

9. **Payroll snapshots.** Hourly rate on the shift, piece rate on
   the assignment, commission rate on the payment — later rate
   changes never rewrite history. Payroll groups by currency.

10. **Fail-closed data exchange.** CSV import is all-or-nothing
    per file. JSON backup validation rejects unknown fields,
    booleans posing as integers, floats, dangling references,
    duplicate unique values, negative money and foreign app
    markers before anything is written.

## Explicitly out of scope

Online payments, customer-facing portal, photo storage (filename
references only), multi-studio sync, and any network access. The
dashboard binds localhost and is read-only.

## Quality bar

Same as the rest of the Desk series: Python standard library
only, single SQLite file, transactional mutations, 300+ unit
tests including adversarial input (NaN/Infinity, booleans as
ints, SQL injection strings, formula-injection CSV cells,
concurrent payments), a 100+ command CLI, demo data, and English
documentation throughout.
