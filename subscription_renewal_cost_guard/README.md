# Subscription Renewal & Cost Guard

Stop renewals nobody decided on from charging the card. Keep one
subscription inventory and gate it in CI against cancel-by deadlines,
trial conversions, price hikes, unused seats, duplicate tools, and
per-currency monthly budgets.

## Quick start

```bash
python3 scripts/subscription_guard.py check examples/inventory-healthy.json --as-of 2026-12-19
python3 scripts/subscription_guard.py check examples/inventory-at-risk.json --as-of 2026-12-19
python3 scripts/subscription_guard.py plan examples/inventory-at-risk.json --as-of 2026-12-19
python3 -m unittest discover -s tests
```

Exit codes: `0` PASS, `2` PASS_WITH_WARNINGS, `3` FAIL (breaking
findings), `1` gate error (fail closed). Money is integer cents;
monthly equivalents are exact fractions, rounded only for display.

## Layout

- `SKILL.md` — when and how an agent applies the guard.
- `docs/protocol.md` — inventory schema, policy, and severity table.
- `scripts/subscription_guard.py` — the checker (stdlib only, offline).
- `examples/` — a healthy inventory, an at-risk one, and a walkthrough.
- `templates/` — inventory template and CI workflow to copy.
- `tests/` — the test suite.

No network, no API keys, read-only.
