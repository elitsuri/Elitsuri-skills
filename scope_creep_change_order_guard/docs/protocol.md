# Operating Protocol

## Weekly rhythm (15 minutes)

1. Log every ask from the week, including ones already handled.
2. Run `assess`. Read the flags before the totals; flags are where
   money leaks (unapproved done work, duplicates, spent goodwill).
3. For each pending request, either send a change order, absorb it
   deliberately inside goodwill, or defer it to phase 2 — in writing.
4. Before invoicing, run `report` and invoice approved changes only.
   Pending and absorbed items never appear on an invoice by surprise.

## Setting the numbers

- **Contingency** covers honest estimation error on approved extras.
  10% suits well-defined work; discovery-heavy work may need 15-20%.
  Contingency is not free scope: approved changes still get priced.
- **Goodwill cap** is the total courtesy budget for the project, not a
  per-ask allowance. 2 hours suits a small project; scale it to the
  contract, then defend it. When it is spent, the next small ask is
  charged or deferred — that is the moment the system earns its keep.
- **Effective rate for fixed fees:** divide the fee by contracted
  hours. Change-order prices are then a floor consistent with the
  original deal, which is exactly what a client needs to see.

## Edge cases

- **True emergency** (production down, legal deadline): do the minimum
  to stabilize, log it the same day as `done` with the requester's
  name, and send the change order within one business day. The ledger
  will flag it as leakage until approved — that flag is your reminder,
  not an accusation.
- **Client approves verbally in a meeting:** send the change order the
  same day with "per our conversation" and wait for the written reply
  before starting. Memory diverges; documents do not.
- **Estimate overrun:** if actual effort will exceed the estimate by
  more than 20%, pause and re-estimate. Record `actual_hours` so the
  assessment uses reality, not the original hope.
- **Many tiny asks:** each one under the absorb threshold, together
  over the cap. The cap is cumulative precisely for this pattern;
  when it runs out, batch the next few asks into one priced change
  order so the client sees the pattern kindly and clearly.
- **Scope swap:** client drops a deliverable to fund a change. Log the
  dropped item as a rejected/negative decision in your notes and keep
  contracted hours unchanged, or renegotiate the baseline in writing.
  Never quietly net them off in your head.

## What good looks like

Creep percentage known at all times, zero unapproved done work,
goodwill spent deliberately and named as courtesy, pending requests
priced within two business days, and a client who trusts the numbers
because they have seen them every week.
