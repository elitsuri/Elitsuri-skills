# FrameDesk Pro — product meeting

**Attendees:** Product lead (chair), framing domain advisor (master
framer, guild certified), engineering, QA.
**Purpose:** agree the domain model and the non-negotiable rules
before building the Desk-series product for picture framing
studios.

## Who this is for

A small framing studio (1–6 benches) taking in everything from a
marathon photo to a gallery oil worth more than the building. The
design conversation happens at the counter with corner samples;
the estimate must be approved and a deposit taken before anything
is cut, because cut moulding and glass cannot be un-cut. The
studio also sells framed pieces and prints, occasionally damages
something fragile, and occasionally stores a finished frame nobody
collects.

## Decisions

1. **The artwork is a first-class record, not a job note.**
   Registry entry per artwork: permanent tag, title, artist,
   medium, year, dimensions in millimetres, declared value,
   condition grade/report, provenance, photo filename references
   (filenames only — never paths or URLs). Dimensions freeze while
   a job is open: the cut list depends on them. Studio-owned
   pieces (framed to sell) have no customer and sit `for_sale`.

2. **Geometry is exact integer arithmetic.** Dimensions are
   integer millimetres, areas integer mm², money integer cents.
   The model: mat window = artwork − 2×overlap (the mat lip);
   mat outer = artwork + 2×border, which is also the rabbet size;
   glass/backing = rabbet − clearance; frame outer = rabbet +
   2×visible moulding width; moulding pieces are the outer sides
   (long points of the mitres), and the required length adds saw
   kerf per cut plus a waste allowance, rounded up. Impossible
   geometry — overlap swallowing the artwork, clearance larger
   than the package, a piece that fits the stocked sheet in
   neither orientation — is rejected at design time, before an
   estimate goes out.

3. **Materials are priced from the geometry, then cut from
   stock.** Moulding is stocked by the millimetre and priced per
   metre on the required length (kerf and waste included); sheet
   goods are stocked by the sheet and priced per square metre on
   the piece area, or per sheet on the sheets needed. The price is
   snapshotted into the job at design time. Cutting decrements
   stock exactly once (idempotency keys), all-or-nothing across
   materials, and records waste millimetres / waste area and
   utilisation per cut so yield is measurable, not guessed.

4. **One guarded pipeline for all ten job kinds.** Intake →
   design → estimate approved → cutting → assembly → quality
   check → ready → delivered, plus on-hold (resumes to the stage
   it left), cancelled and unclaimed. No skipping. Cancellation
   only before cutting, and only after collected money is
   refunded — the studio never keeps a deposit on a cancelled job
   by accident, and never cancels work whose materials are cut.

5. **Estimate approval and deposit are hard gates.** Approving an
   estimate records the approved amount and computes the deposit
   due (configurable percent, rounded up). The job physically
   cannot enter cutting until the deposit is collected. Rejecting
   an estimate cancels the job and returns the artwork status to
   the owner.

6. **Quality-check gate.** Everything that leaves the bench as a
   finished package must pass: diagonal difference within
   tolerance (default 3 mm — the square check), corners closed,
   glass clean, mat aligned, backing sealed, hardware fitted.
   The latest check must pass before `ready`; quality check →
   assembly is the rework loop and is counted, and rework bench
   time earns no piece pay. Pure installation visits are exempt —
   nothing was built.

7. **Money in integer cents, currencies never mixed.** Deposits,
   payments and refunds capped at the balance; idempotency keys
   on payments, deposits, gift-card issue/redeem, stock moves,
   material cutting, hardware fitting and retail sales so a
   double-click or retry never double-charges or
   double-decrements. Credit accounts with limits; delivery on
   account only inside the limit. Gift-card refunds return to a
   card. Sequential VAT invoices with supplementary/credit/void;
   numbers never reused, even across a restore of an older
   backup. Storage fees accruing after invoicing are billed as an
   internal supplementary invoice tied to the exact fee.

8. **Claims freeze the declared value** at intake and share one
   aggregate liability cap per job (the lesser of the frozen
   declared value and a configurable multiple of the job total).
   Approving a second claim cannot push the aggregate over the
   cap.

9. **Unclaimed artwork** accrues storage fees after a free period
   (accrual is idempotent per day), warnings are logged by
   channel, and disposal requires the notice period, a minimum
   number of warnings, and a 30-day grace after the final warning
   — recording every warning on the disposal day can never
   satisfy the rule. Installation jobs never accrue storage.

10. **Payroll snapshots.** Hourly rate on the shift, piece rate
    on the assignment (priced off the job total at finish time),
    commission rate on the payment — later rate changes never
    rewrite history. Payroll groups by currency.

11. **Fail-closed data exchange.** CSV import is all-or-nothing
    per file; CSV export escapes formula injection. JSON backup
    validation rejects unknown fields, booleans posing as
    integers, floats, dangling references, duplicate unique
    values, negative money, broken totals/ledgers/stock chains
    and foreign app markers before anything is written.

## Explicitly out of scope

Online payments, customer-facing portal, photo storage (filename
references only), moulding profile visualisation / corner-sample
rendering, multi-studio sync, and any network access. The
dashboard binds localhost and is read-only.

## Quality bar

Same as the rest of the Desk series: Python standard library
only, single SQLite file, transactional mutations, 300+ unit
tests including adversarial input (NaN/Infinity, booleans as
ints, SQL injection strings, formula-injection CSV cells,
concurrent payments and cutting), a 100+ command CLI, demo data,
and English documentation throughout.
