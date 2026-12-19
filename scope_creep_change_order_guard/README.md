# Scope-Creep Change-Order Guard

Stop unpaid scope creep before it starts. Log every "one small thing"
in a project ledger, price it from your contracted hours and rate,
gate new work behind written approval or a capped goodwill budget,
generate a ready-to-send change order, and see creep, leakage, and
risk as honest numbers.

## Who it is for

Freelancers, consultants, designers, developers, and small agencies
whose projects grow faster than their invoices.

## Quick start

```bash
python3 scripts/scope_guard.py assess examples/project.example.json
python3 scripts/scope_guard.py check-change --hours 5
python3 scripts/scope_guard.py change-order examples/project.example.json --change-id CR-3
python3 scripts/scope_guard.py report examples/project.example.json --client-safe
python3 -m unittest discover -s tests -v
```

No dependencies beyond Python 3.10+. Fully offline; nothing is sent
anywhere, and no client is contacted automatically.

## What you get

- `SKILL.md` — the protocol: hard gate, four decisions, risk bands.
- `scripts/scope_guard.py` — validate / assess / check-change /
  change-order / report, with exit codes scripts can act on.
- `templates/` — change order, polite pushback, goodwill absorption,
  phase-2 deferral, and weekly scope report messages.
- `docs/protocol.md` — operating rhythm and edge cases.
- `examples/project.example.json` — a worked ledger to copy.
- `tests/` — 38 unit tests covering math, gate rules, and outputs.

## The rule in one line

Out-of-scope work starts after a written yes to a priced change order,
inside a capped goodwill budget, or not at all — urgency never waives
approval.
