# System Business AI Cost Guard

A budget guardrail for paid AI/API work: one ILS ledger, a budget and a
margin floor per project, a burn-rate forecast, and a hard spend gate that
runs *before* generation or automation spend — not after the invoice.

## Quick start

```bash
cd system_business_ai_cost_guard
python3 scripts/cost_guard.py validate examples/ledger.example.json --as-of 2026-12-19
python3 scripts/cost_guard.py report   examples/ledger.example.json --as-of 2026-12-19
python3 scripts/cost_guard.py check    examples/ledger.example.json \
  --project demo-lead-bot --amount 150 --as-of 2026-12-19   # exit 2: needs approval
python3 -m unittest discover -s tests -v
```

Copy the example ledger to a private location for real data. Never commit
a real ledger, credentials, or client personal data. See `SKILL.md` for the
operating rules and `docs/protocol.md` for the schema and formulas.
Hebrew explanation: `README.he.md`.
