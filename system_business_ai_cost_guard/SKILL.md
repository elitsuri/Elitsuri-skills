---
name: system_business_ai_cost_guard
description: Guard AI/API spend per client project — budget ledger in ILS, burn-rate forecast, margin floor and a hard spend gate before any paid generation or automation run; no credentials in the ledger, no spend past the stop without explicit approval.
---

# System Business AI Cost Guard

Use this skill whenever work can burn paid AI/API budget: LLM calls, image
or video generation, voice, automation runs (Make/n8n operations), or any
metered tool. It complements the audit/quote skill (what the project should
cost), client delivery (building it) and the watchdog (is it still running):
this one answers *how much budget is left, how fast it is burning, and
whether the next spend is allowed* — before the money is gone, not after
the invoice.

## One ledger per business, one budget per project

- Keep one private ledger JSON (schema in `docs/protocol.md`, example in
  `examples/ledger.example.json`). Every client project and every internal
  experiment gets its own entry with: quoted price, other direct costs,
  AI budget, minimum margin %, warn % (default 70) and hard-stop %
  (default 100). Internal experiments are projects too — "free" tinkering
  is where budgets quietly die.
- Record every paid run the same day: date, provider, category
  (llm/image/video/voice/automation/other), cost in ILS, and whether it is
  billable to the client. Convert foreign currency at the rate actually
  charged and note it; the tool accepts ILS only, on purpose.
- The ledger never contains credentials, API keys, client personal data or
  prompts. The validator rejects secret-like keys and unknown fields
  (fail-closed) and never echoes their values.

## The spend gate (before, not after)

Before any single spend expected to exceed ₪20, any batch generation, or
any new recurring automation, run:

```bash
python3 scripts/cost_guard.py check ledger.json --project <id> --amount <ils> [--billable]
```

- `allow` (exit 0): proceed, then record the actual cost.
- `needs_approval` (exit 2): the spend crosses the warn threshold — tell
  the owner the numbers (used %, remaining, projected margin) and get an
  explicit yes for this spend.
- `block` (exit 3): the spend crosses the hard stop, breaks the margin
  floor, or the project is paused/done. Do not spend. Options to present:
  raise the budget with owner approval, bill it to the client, switch to a
  cheaper model/tier, cut scope, or stop. Never split one spend into small
  pieces to slip under the gate.

Estimates are labelled estimates; after the run, replace them with the
actual charged amount. If actuals are unavailable, say so and keep the
estimate flagged in the note — never present an estimate as a charge.

## Margin is the real budget

Budget % alone lies: a project can be under its AI budget and still lose
money. Margin = (quoted price − other direct costs − non-billable AI
spend) / quoted price. Billable spend is reimbursed, so it counts against
the budget cap but not against margin. When margin approaches the floor,
the conversation with the client (scope, price, billable pass-through)
happens *before* the next generation batch, using
`templates/budget-alert-he.md` — factual numbers, no invented fees.

## Weekly rhythm

- Weekly (or before any client report): `cost_guard.py report` — spent,
  remaining, % used, 7-day burn, days left at current burn, 30-day
  projection, margin. Any `warn` project gets a decision that week; any
  `blocked` project stops spending until the owner decides.
- Monthly: reconcile the ledger against provider invoices/statements.
  A mismatch means missing entries or double recording (duplicate entry
  ids are rejected for exactly this reason) — find it, do not adjust
  silently.
- At project close: final margin vs quoted margin goes into the proof
  vault only as an internal lesson; client-facing numbers follow the
  consent rules there.

## Hard boundaries

- No spend past a hard stop or below the margin floor without the owner's
  explicit approval of the concrete amount. A general "run the business"
  approval does not override a block.
- No credentials, tokens or client personal data in the ledger, templates
  or reports. Provider names and amounts only.
- No invented costs: every number is a recorded charge, a labelled
  estimate, or a tool-computed projection with its formula shown.
- Paused/done projects accept no new spend; reopening is an owner decision.
