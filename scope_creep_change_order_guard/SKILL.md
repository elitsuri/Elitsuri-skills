---
name: scope-creep-change-order-guard
description: Stop unpaid scope creep for freelancers and small agencies — log every extra ask in a project ledger, price it from contracted hours and rate, gate new work behind written approval or a capped goodwill budget, generate a ready-to-send change order, and report creep, leakage and risk with honest denominators.
version: 1.0.0
---

# Scope-Creep Change-Order Guard

Use this skill when a freelancer, consultant, designer, developer, or
small agency keeps hearing "one small thing" until the project is 30%
bigger and the invoice is not. It turns each extra ask into a logged,
priced decision — absorb, charge, defer, or block — before the work
starts, while the relationship is still friendly.

This skill never contacts the client, never starts work, and never
invents a price. Every number comes from the project ledger the user
supplies: contracted hours, hourly rate, contingency, goodwill cap.

## The hard gate: what is never done

- **No out-of-scope work starts on a verbal yes.** It needs written
  approval of a priced change order, a deliberate goodwill absorption
  inside the cap, or it waits. Urgency changes how fast you ask for a
  decision; it never waives approval or payment.
- **Goodwill is a budget, not a personality trait.** The ledger sets a
  goodwill cap in hours (default 2). Small asks (2h or less) may be
  absorbed only while goodwill remains, and every absorption is logged
  and named to the client as a one-off courtesy, not new scope.
- **Never quote the same work twice.** Duplicate or near-duplicate
  change titles are flagged; merge them before pricing.
- **Never hide creep from yourself.** Done work with no recorded
  approver is reported as leakage at full value. That number is the
  point of the skill — do not soften it.
- **No invented legal terms.** Change orders are templates aligned to
  the original agreement; payment terms, tax, and signature rules come
  from that agreement and local law, never from this skill.
- **No shaming scripts.** Every template offers the client a real
  choice (pay, defer, drop) and keeps the door open. Scope discipline
  protects the relationship; it is not a punishment.

Before starting any new ask, run the gate:

```bash
python3 scripts/scope_guard.py check-change --hours 5
python3 scripts/scope_guard.py check-change --hours 1 --goodwill-remaining 1.5
python3 scripts/scope_guard.py check-change --hours 5 --written-approval
# exit 0 = may start (reason says on what basis), exit 3 = blocked
# pass --in-scope / --urgent / --delays-milestone honestly when true
```

## The ledger

One JSON file per project (`examples/project.example.json`):

- `contracted_hours`, `hourly_rate`, `currency` — the agreed baseline.
- `contingency_pct` (default 10) — buffer for approved extras.
- `goodwill_hours_cap` (default 2) — free courtesies, total, not per ask.
- `deliverables` and `exclusions` — copied into every change order so
  "wasn't that included?" has a written answer.
- `changes[]` — every ask, however small: `id`, a specific `title`
  (vague titles like "stuff" are rejected), `estimated_hours`,
  `status` (`requested`, `approved`, `rejected`, `deferred`, `done`,
  `absorbed`), `approved_by` for approved/done work, optional
  `actual_hours` (which overrides the estimate once known),
  `requested_by`, `reason`, optional `requested_on` (`YYYY-MM-DD`, used
  by `assess --as-of` to flag decisions waiting over 2 business days),
  and optional `billable` (default true for approved/done work; set it
  to `false` only for deliberately free work, which is then counted as
  absorbed goodwill at every stage so it can never vanish from totals).

Log the ask the day it arrives, before deciding. An unlogged ask is
invisible creep; a logged ask is a priced option the client can choose.

## Assess: know the number before the conversation

```bash
python3 scripts/scope_guard.py assess ledger.json   # exit 3 when red
```

Returns billable change value, absorbed value given away, pending
value at risk, unapproved-done leakage, contingency and goodwill
remaining, scope creep as a percentage of contracted hours, a
green/amber/red risk, named flags, and one next action.

- **Green** — creep under 10%, nothing pending. Keep logging.
- **Amber** — creep 10-25%, pending requests, or goodwill spent. Price
  every pending request in writing before starting anything.
- **Red** — creep 25%+, contingency overdrawn, or any unapproved done
  work. Stop new extras, send change orders, invoice approved work,
  and renegotiate scope, price, or deadline before continuing.

Run `assess` weekly and before every invoice. The weekly habit is what
keeps a 3-hour courtesy from becoming a 30-hour habit.

## The four decisions

1. **Proceed in scope** — covered by the deliverables; log it against
   the original scope so the baseline stays honest.
2. **Absorb (goodwill)** — 2h or less, inside the remaining cap, no
   milestone delay. Use `templates/absorb-goodwill.md`: warm, explicit
   that it is a courtesy, explicit about what remains in scope.
3. **Charge** — generate the change order (below), send it, start on
   written approval. If actual effort will exceed the estimate by more
   than 20%, pause and re-estimate before continuing.
4. **Defer to phase 2** — especially when the ask delays a milestone.
   Use `templates/defer-to-phase-2.md`: the idea is good, the timing
   is the problem, here is the priced later slot.

For the awkward middle — a client pushing to start now and "sort it
out later" — use `templates/polite-pushback.md`. It never accuses,
never cites policy like a robot, and always offers the three choices
with prices and dates attached.

## Change orders

```bash
python3 scripts/scope_guard.py change-order ledger.json --change-id CR-3
```

Renders a ready-to-send change order: requested change, effort, price
(hours x rate, shown with the math), schedule impact in working days,
the original exclusions restated, and an approval line. It refuses to
render for rejected or absorbed changes, because a change order must
never contradict a recorded decision.

## Reporting

```bash
python3 scripts/scope_guard.py report ledger.json               # internal
python3 scripts/scope_guard.py report ledger.json --client-safe # shareable
```

The internal report shows absorbed value, leakage, risk, and flags.
The client-safe report shows contracted hours, approved changes,
pending decisions, deferred items, and scope growth — facts a good
client appreciates, with no internal margin or frustration language.
Send the client-safe version with `templates/weekly-scope-report.md`
when pending requests pile up; a shared number ends most scope debates
before they start.

## Worked example

A 100-hour website at 80 USD/hour, 10% contingency, 2h goodwill:
an approved 6h booking page (480 USD), an absorbed 1.5h revision
(120 USD given away, 0.5h goodwill left), and a requested 12h
multilingual checkout (960 USD at risk). Creep is 19.5% of contracted
hours: amber. The next step is not more work — it is a change order
for CR-3, priced and dated, so the client chooses with open eyes.
See `examples/project.example.json` and run `assess` on it.

## Limits

- Estimates are only as honest as the hours logged; this skill cannot
  detect work nobody wrote down.
- It prices time, not value. For fixed-fee or value-priced work, set
  `hourly_rate` to the effective rate implied by the fee and treat the
  output as a floor, not a quote.
- It is not legal, tax, or contract advice. Align templates with the
  original agreement and local law before use.
