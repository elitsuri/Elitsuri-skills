# BikeDesk Pro — product meeting

**Attendees:** Product lead (chair), bicycle-workshop domain
advisor (head mechanic, 15 years on the tools), engineering, QA.
**Purpose:** agree the domain model and the non-negotiable rules
before building the Desk-series product for bicycle repair shops.

## Who this is for

A small repair shop (1–6 stands) taking in everything from a
puncture to a full custom build and e-bike diagnostics. Bikes are
worth enough that the serial number matters (theft, insurance,
proof of ownership), work runs from an hour to a few weeks, and
the classic failure modes are well known: work started before the
customer approved the estimate, a deposit that no longer covers
the parts fitted, a bike handed back with the brakes never actually
checked, parts leaving the shelf without hitting the bill, and the
finished bike nobody collects slowly becoming the shop's problem.
The shop also sells parts and accessories over the counter and
wants customers reminded when the next service is due.

## Decisions

1. **The bike is a first-class record, not a job note.** Registry
   entry per bike: permanent tag, unique serial number (padded and
   respelled variants are the same serial; a retired serial is
   never reissued), brand, model, type, frame size, wheel size,
   colour, model year, declared value with currency, condition
   grade/report, photo filename references (filenames only —
   never paths or URLs), owner or shop-owned for-sale status, and
   next-service-due date. One open job per bike. While a job is
   open, owner, serial and declared value are frozen.

2. **One guarded pipeline for all thirteen job kinds.** Intake →
   diagnosed → estimate approved → in repair → quality check →
   ready → delivered, plus on-hold (resumes to the stage it left),
   cancelled, unclaimed and disposed. No skipping. Cancellation
   only before repair, and only after collected money is refunded —
   the shop never keeps a deposit on a cancelled job by accident.

3. **Estimate approval and deposit are hard gates.** Approving an
   estimate records the approved amount and computes the deposit
   due (configurable percent, rounded up). Repair cannot start
   until the deposit is collected. Two holes sibling products were
   failed for are closed by design: labor lines and parts added
   after approval raise the deposit due in step (approval cannot
   be bypassed by fitting expensive parts against the original
   small deposit), and a refund after repair starts — including
   while on hold from repair — cannot drop held money below the
   deposit due. Storage fees are excluded from the deposit basis:
   they accrue after the gate has legitimately been passed.

4. **QC gate with epochs.** Each check records brakes, gears,
   wheels, torque and test ride plus a safety score; the pass/fail
   verdict and threshold are frozen on the row, so a settings
   change never retro-passes or retro-fails a logged check. Ready
   is blocked until the latest check in the current epoch passes.
   Rework (quality check → in repair) is counted and increments
   the epoch, so a pre-rework pass — even one logged the same
   day — can never carry a bike to ready.

5. **Labor is flat or hourly, parts are stock.** The catalog
   prices a tune-up flat and e-bike diagnostics by the minute
   (integer math, half-up rounding, worked example in the
   README). Parts are consumed only once repair has legitimately
   started, exactly once under idempotency keys, all-or-nothing
   across lines, with a logged stock move for every change and
   stock that can never go negative.

6. **Money in integer cents, currencies never mixed.** Deposits,
   payments and refunds capped at the balance and at the method
   bucket they came from (gift money back to a card, account money
   off the account); idempotency keys on payments, deposits,
   settlements, gift-card issue, stock receiving, parts
   consumption and retail sales so a double-click or retry never
   double-charges or double-decrements. Credit accounts with
   limits. Sequential VAT invoices and credit notes; numbers
   never reused, even across a restore of an older backup. A
   future `as_of` date can never expire gift cards, invent
   storage fees, mark a bike unclaimed or pull future payroll in.

7. **Claims freeze the declared value** at job intake (amount,
   currency, cap multiplier) and share one aggregate liability
   cap per job. A zero cap stays zero — it is never recomputed
   from live settings. Approving a second claim cannot push the
   aggregate over the cap, and a partially paid claim cannot be
   investigated or rejected out from under its payout.

8. **Unclaimed bikes** accrue storage fees after a free period
   (accrual idempotent per day, daily rate frozen on each
   accrual), warnings are logged by channel, and disposal
   requires the notice period, a minimum number of warnings
   recorded after the free period, and a final-warning grace
   period, with the remaining balance written off.

9. **Payroll snapshots, no double-counting.** Hourly rate on the
   shift, piece rate on the assignment (paid once per stage per
   job unless declared rework, which needs a real rework cycle),
   commission rate on the payment, net of refunds — later rate
   changes never rewrite history. A mechanic never earns both
   piece rate and commission on the same job. Assignments can
   only start in repair or quality check, so piece pay cannot be
   created before the deposit gate or after the bike is ready.
   Payroll groups by currency; future shifts earn nothing.

10. **Service reminders close the loop.** Delivery creates a
    next-service reminder at a configurable interval and updates
    the bike's due date; reminders can also be created manually
    per bike (service, suspension, chain, battery, …) and are
    listed due/overdue by date.

11. **Fail-closed data exchange.** CSV import is all-or-nothing
    per file; export is formula-injection safe. JSON backup
    validation rejects unknown fields, booleans posing as
    integers, floats, dangling references, duplicate unique
    values, negative money and foreign app markers — and
    reconciles across tables (gift payments vs the gift ledger,
    claim caps vs the frozen declared value, invoice gross vs
    job/sale totals, stock ledger chains, QC epoch coherence,
    job totals vs lines + parts + storage) before anything is
    written. Retired identifiers are honoured — including the
    target database's own retired set — and settings are replaced
    wholesale on restore.

## Explicitly out of scope

Online payments, customer-facing portal, photo storage (filename
references only), live parts-supplier feeds, multi-shop sync, and
any network access. The dashboard binds localhost and is
read-only.

## Quality bar

Same as the rest of the Desk series: Python standard library
only, single SQLite file, transactional mutations, 350+ unit
tests including adversarial input (NaN/Infinity, booleans as
ints, SQL injection strings, formula-injection CSV cells,
concurrent payments and consumption, restore tampering), a
130+ command CLI, demo data, and English documentation
throughout.
