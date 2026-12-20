# DojoDesk Pro — Product Team Meeting Transcript

Date: 2026-12-20. Attendees: Product Lead, Backend Engineer, QA Lead,
Safety Reviewer, Release Manager. All names are roles; no personal
data.

## Goal

Ship a serious, complete, fully-local dojo / combat sports gym
management product at $49, Python 3 standard library only, following
the established TITAN layout (src package, tests, examples, docs,
launchers) with fresh domain code.

## Discussion

**Product Lead:** A dojo is not a generic booking system. The value is
rank progression, grading eligibility, and safety rules a spreadsheet
cannot enforce. Those three are the product.

**Safety Reviewer:** Agreed, and safety must be hard blocks, not
warnings: expired waiver blocks booking *and* check-in; sparring
needs waiver + medical + gear + minimum rank; weapons need a
certified instructor; throws on wood or concrete must be impossible
to schedule. Minors without a guardian cannot even be registered.

**Backend Engineer:** One ordered rank ladder shared across
disciplines (white to black 5 dan), one primary discipline per
student record. Surface rules as data: throws → tatami/mats only,
grappling → mats/padded/cage, sparring → padded surfaces,
weapons → not ring/concrete. Sessions carry denormalized price,
credit cost, min rank/age so later catalog edits never rewrite
history.

**QA Lead:** Concurrency is where these products lose trust: last
spot in class, last credit, stock of one gi, double payment. Every
mutation in `BEGIN IMMEDIATE` with validation inside the transaction,
plus thread-race tests against a real file database.

**Product Lead:** Money: integer cents only, VAT in basis points,
half-up rounding. Memberships: packs with a credit ledger and
unlimited plans; freeze allowance extends expiry day-for-day.

**Backend Engineer:** Grading eligibility counts checked-in classes
since `last_grading_on` plus days in grade; both thresholds are
settings with per-exam overrides. Pass promotes and issues a
certificate number; the entry records from/to rank so history
survives later promotions.

**QA Lead:** Waitlist promotion must skip a student who became
ineligible (expired waiver, wrong rank) without losing their place
or aborting the cancellation that freed the spot — savepoint per
promotion attempt.

**Release Manager:** No zip/publish in this stage. Builder delivers
source + tests + smoke evidence; independent review, then packaging
to Payhip at $49.

## Decisions

1. Rank ladder: white, yellow, orange, green, blue, purple, brown,
   black-1dan … black-5dan. Sparring/weapons class types default to
   a yellow-belt floor; weapons default to requiring a weapons
   certification.
2. Safety violations raise `ConflictError`; malformed input raises
   `ValidationError`; missing records raise `NotFoundError`.
3. Cancellation: on-time (≥ policy window, default 24h) refunds
   credits and voids unpaid invoices; late forfeits credits by
   default (configurable); no-show keeps credits spent and can add a
   fee invoice.
4. Private lessons and seminars are sessions with kind flags, so
   capacity, overlap, waiver and waitlist logic is shared.
5. Equipment deposit withholding creates an invoice for the withheld
   amount; deposit returned can never exceed deposit held.
6. Payroll = per-class fee + revenue share on attributed session
   revenue (price × confirmed bookings); cancelled sessions never
   pay. Documented as attribution, not cash collected.
7. Dashboard binds 127.0.0.1 only; all HTML escaped; JSON summary
   endpoint for integrations.
8. Datetimes stored naive UTC; aware inputs converted. Documented in
   README and domain module.
9. Test target 250+; ship only with the full suite green and a
   CLI + HTTP smoke run recorded in REPORT.md.
