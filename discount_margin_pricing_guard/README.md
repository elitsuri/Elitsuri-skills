# Discount & Margin Pricing Guard

Audit a price-book + quote JSON export **offline, before quotes go out or a
price book publishes**. The tool recomputes every quote line's effective
price deterministically (quantity tier → percent promotions in declared
order → fixed promotions, floor per step, integer cents/basis points only)
and gates on margin floor, discount caps, approval tiers, promotion
validity, tier-table sanity, channel parity, tax consistency, and price
book freshness. Currencies are never mixed or converted. Read-only, stdlib
only, no network, no API keys.

## Quick start

```bash
python3 scripts/discount_guard.py check examples/price-book-healthy.json
python3 scripts/discount_guard.py check examples/price-book-unhealthy.json
python3 scripts/discount_guard.py check --json templates/price-book-template.json
DISCOUNT_GUARD_SALT=change-me python3 scripts/discount_guard.py check --masked examples/price-book-unhealthy.json
python3 scripts/discount_guard.py fingerprint examples/price-book-healthy.json
```

Exit codes for `check`: `0` PASS, `2` PASS_WITH_WARNINGS (including any
waived finding — never a clean PASS), `3` FAIL, `1` input/gate error.
`report` prints the same report but exits `0` unless the input is
malformed. `validate` / `validate-template` check schema only.

## Layout

- `SKILL.md` — agent-facing skill definition and the hard gate.
- `docs/protocol.md` — full schema, finding codes, policy limits, edge cases.
- `scripts/discount_guard.py` — the tool (Python 3.10+, stdlib only).
- `examples/` — healthy (PASS) and unhealthy (FAIL) exports + walkthrough
  with hand-verified arithmetic.
- `templates/` — a template export that passes cleanly, and a CI workflow.
- `tests/` — unittest suite: `python3 -m unittest discover -s tests`

## Design in one paragraph

Closed-world and fail-closed: duplicate JSON keys, unknown keys, floats as
cents, email-shaped ids, duplicate ids, unknown references, unsorted
tier thresholds, `null` for optional fields, and hostile JSON (oversized
integers, extreme nesting) are input errors with no verdict. Policy in
the export may tighten but never weaken past built-in hard floors
(attempts are flagged and clamped), approval tiers must be ordered
(senior ≥ approval) and are checked independently, and every list/tier
price is margin-checked against cost even when no quote touches it.
Threshold decisions are exact cross-multiplied integer comparisons (no
floored-bps slack). Below-cost lines and price points, policy weakening
or incoherence, self-approval, and declared-price mismatches can never
be waived; other findings can be waived only with an exact-scope,
independently approved, ≤180-day waiver, and a waived finding still
prevents a clean PASS. Masked reports pseudonymize every subject
component with a salted hash so they are safe to attach to a ticket.

MIT licensed. See `LICENSE`.
