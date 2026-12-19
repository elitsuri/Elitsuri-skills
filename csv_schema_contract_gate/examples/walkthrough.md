# Walkthrough

## 1. Validate before loading

```bash
python3 scripts/csv_contract.py validate examples/orders.csv --schema examples/orders.schema.json
# decision: PASS (3 rows, 0 errors, 0 warnings)   exit 0

python3 scripts/csv_contract.py validate examples/orders_bad.csv --schema examples/orders.schema.json
# decision: FAIL ... exit 3
```

The bad file shows one of each classic failure — extra column,
duplicate id, case-insensitive duplicate email, negative amount,
unknown enum value, non-integer id, malformed email, amount over the
maximum — each with its row number and a masked value, safe to paste
into a ticket back to the producer.

## 2. Profile an unknown file first

```bash
python3 scripts/csv_contract.py profile examples/orders.csv
```

Counts, null rates with denominators, distinct counts, and inferred
types — enough to draft a contract without eyeballing raw customer
rows.

## 3. Evolve the contract safely

```bash
python3 scripts/csv_contract.py diff examples/orders.schema.json examples/orders_v2.schema.json
# decision: COMPATIBLE (enum value added, optional column added)  exit 0
python3 scripts/csv_contract.py fingerprint examples/orders.schema.json
```

Run `diff` in CI on schema changes; a BREAKING decision exits 3 and
blocks the merge until producers/consumers are migrated deliberately.
Record the fingerprint with every load.
