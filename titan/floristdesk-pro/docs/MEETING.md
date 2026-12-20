# FloristDesk Pro — Product Meeting Transcript

Participants: Product Lead, Lead Engineer, QA Engineer, Florist
Domain Advisor (small-shop operator perspective). All names are
roles; the product contains no personal data.

## Problem statement

Small flower shops lose money in three places: stems that expire
unnoticed, wedding/event orders confirmed without a deposit, and
delivery slots promised beyond what drivers can actually run. The
product must be local-first (one file, no subscription), exact about
money, and honest about stock.

## Discussion

**Domain Advisor:** Flowers are not shelf-stable inventory. A rose
received Monday is a different asset from a rose received Thursday.
If the system cannot tell me which batch expires first, it is a
spreadsheet with extra steps.

**Lead Engineer:** Then stock is dated batches, consumed FEFO, and
expired batches are never consumed by production. Shelf life is
per-batch: usable through received date + shelf-life days inclusive.

**QA:** Inclusive or exclusive expiry is exactly the kind of edge
that produces off-by-one bugs. We document it, and we test the
expiry day itself and the day after.

**Product Lead:** Arrangements are recipes: stems per variety plus
addons like a vase or card. Cost and margin must be computed from
the recipe, against the net-of-VAT price, or the margin number lies.

**Domain Advisor:** Weddings are where shops get hurt. A quote
needs a guaranteed minimum, and nobody confirms a wedding order
before the deposit lands. Default deposit 30%.

**Lead Engineer:** Deposit gate at confirmation, payable in parts,
recordable in the same step. Cancellation fees by hours before the
event: 72h free, then 25/50/100. Cancelling a draft is free — it
was never a commitment.

**Domain Advisor:** Delivery promises need capacity: zones with
fees and minimums, time slots with a cap, drivers with a per-slot
cap, florists with a per-day cap. And a substitution note on every
order — "same color family" saves arguments.

**QA:** Production must be atomic. If one variety is short, nothing
is consumed and the order stays confirmed. Same for POS sales,
purchase-order receiving, quote conversion, CSV import and snapshot
restore: all or nothing, inside BEGIN IMMEDIATE transactions.

**Product Lead:** Corporate accounts (hotels, offices) get credit
limits that actually block invoicing. A corporate account with no
limit set is cash-only — that is safer than silently unlimited.
Subscriptions and occasion reminders are the retention engine:
weekly lobby flowers, birthday reminders with lead time.

**Lead Engineer:** Money is integer cents, gross prices, exact 18%
VAT split with round-half-up, net + VAT always equals gross.
Standard library only, single SQLite file, localhost dashboard with
an access token, full CLI with JSON output.

## Decisions

1. Dated batches + FEFO; expired stock is waste, never production.
2. Expiry day is inclusive (received + shelf-life days).
3. Recipe-based arrangement cost/margin against net price.
4. Event/wedding deposit gate (default 30%); hour-tiered
   cancellation fees; draft cancellation free.
5. Quotes carry a guaranteed minimum enforced at conversion;
   deposits carry over to the converted order.
6. Slot, driver and florist capacity checks are hard conflicts.
7. Corporate credit limit 0 means cash-only; retail has no credit.
8. Subscriptions generate confirmed orders idempotently per due date.
9. Integer cents, exact 18% VAT, documented rounding.
10. Local-first: one SQLite file, stdlib only, token-guarded
    localhost dashboard, no accounts, no cloud, no prebuilt EXE
    claim (build-exe.bat is optional and needs internet).
11. Independent-review fixes (see docs/REPORT.md): credit is
    checked wherever a balance is created (order confirmation,
    unpaid sales, invoicing) and outstanding/arrears count every
    unpaid balance once; addon prices are charged in the effective
    arrangement price; driver capacity is by delivery-window
    overlap; subscriptions isolate failures and keep their monthly
    anchor day; imports are domain-validated and snapshots must be
    complete; the dashboard refuses non-loopback hosts.

## Out of scope for 1.0

Online payments, SMS/email sending, map routing, multi-branch,
multi-currency, hosted service. Voiding a sale does not restore
stems; adjustments handle physical returns explicitly.
