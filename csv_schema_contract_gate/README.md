# CSV Schema Contract Gate

Offline, deterministic CSV validation against an explicit schema
contract: strict types, nulls, enums, ranges, lengths, patterns,
single/composite uniqueness, ragged-row and row-bound checks, with
privacy-masked errors. Plus a counts-only profiler, breaking-change
schema diff, and canonical fingerprinting. Python 3 standard library
only — no API keys, no network, the CSV is never modified and raw
values are never printed.

## Quick start

```bash
python3 scripts/csv_contract.py validate examples/orders.csv --schema examples/orders.schema.json
python3 scripts/csv_contract.py validate examples/orders_bad.csv --schema examples/orders.schema.json  # exit 3
python3 scripts/csv_contract.py profile examples/orders.csv
python3 scripts/csv_contract.py diff examples/orders.schema.json examples/orders_v2.schema.json
python3 -m unittest discover -s tests -v
```

Exit codes: `0` pass/compatible, `2` pass with warnings, `3`
fail/breaking, `1` gate error (fail closed, including CLI usage
errors). Wire `validate` into the import job and `diff` into CI for
schema changes.

## Layout

- `SKILL.md` — when and how an agent should use this skill
- `scripts/csv_contract.py` — the whole tool
- `tests/test_csv_contract.py` — test suite
- `examples/` — a passing file, a failing file, two schema versions, walkthrough
- `templates/` — contract template, import runbook, acceptance tests
- `docs/protocol.md` — schema format, rules, diff classification, exit codes

## Why

CSV is where systems shake hands without a type system. The failures
are boring and expensive: a renamed column, a float in an id field, a
duplicate customer, a status value nobody mapped. An explicit contract
checked before load turns those into a clear, masked, row-numbered
report instead of corrupt production data.
