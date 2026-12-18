# Leumi Trade Portfolio Research

A professional skill project for reviewing a US-stock portfolio held through Leumi Trade: verified snapshots, concentration checks, earnings homework, commission-aware sizing, and a hard approval gate before any trade.

## Why it exists

Recurring portfolio work kept hitting the same traps: a buying-power ceiling mistaken for free cash, two positions quietly becoming almost the whole portfolio, a minimum commission eating a small position, and a research suggestion sounding like a decision. This skill turns those lessons into a repeatable method.

## Structure

- `SKILL.md` — the skill definition loaded by the agent.
- `skill.yaml` — skill metadata.
- `docs/protocol.md` — the full research and reporting protocol.
- `scripts/portfolio_analyzer.py` — concentration, commission-drag and sizing calculator.
- `templates/` — hourly check, earnings homework and trade proposal shapes (Hebrew).
- `examples/portfolio.example.json` — fictional snapshot for trying the analyzer.
- `tests/test_portfolio_analyzer.py` — unit tests for the calculator rules.

## Quick start

```bash
python3 scripts/portfolio_analyzer.py --snapshot examples/portfolio.example.json report
python3 scripts/portfolio_analyzer.py size --budget-usd 250 --price-usd 11.50 --min-commission-usd 24
python3 tests/test_portfolio_analyzer.py   # or: python3 -m pytest tests/ -q
```

The 24 USD minimum commission above is an example only. Verify the current figure with the broker before sizing a real trade, and pass `--commission-rate` when a percentage rate also applies.

## Rules in short

Verify the snapshot and its time. Flag concentration first. Show commission arithmetic on every proposal. Never trade without the user's explicit approval of that exact trade, and record execution only from confirmation or a fresh snapshot.

## License

MIT. See `LICENSE`.
