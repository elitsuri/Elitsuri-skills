# Expense Policy Reimbursement Guard

Offline, read-only gate over a normalized JSON export of employees,
expense reports, expenses, and approvals. Recomputes report/category/
summary totals, per-diem, and mileage from raw evidence; catches
duplicate receipts, split transactions evading approval limits,
self-approval, category-cap and evidence violations, and exporter
inconsistencies. Integer cents only; currencies are never mixed or
converted.

## Quick start

```bash
python3 scripts/expense_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00            # PASS, exit 0
python3 scripts/expense_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00            # FAIL, exit 1
python3 scripts/expense_guard.py check export.json --format md --masked
python3 scripts/expense_guard.py fingerprint export.json
python3 scripts/expense_guard.py explain split-transaction
python3 -m unittest discover -s tests -v
```

Exit codes: `0` clean PASS only; `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; `2` input/usage error (never a traceback).

## Layout

- `SKILL.md` — when/how an agent should use this skill
- `docs/protocol.md` — full schema, semantics, policy table, rules
- `scripts/expense_guard.py` — the gate (stdlib only, no network)
- `examples/` — healthy (PASS) and breaking (FAIL) exports + walkthrough
- `templates/` — export/policy templates and a CI workflow
- `tests/` — unittest suite

The expense policy in the export is user-supplied data; this tool is
not legal advice and never pays, approves, or contacts anyone.
