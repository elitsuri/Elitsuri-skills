# Walkthrough

## Healthy evolution (`old-healthy.proto` -> `new-healthy.proto`)

Adds an optional field, an enum value, and an rpc; reservations are kept.
Expected: `verdict: PASS`, exit 0, only info findings (plus the honest
`IMPORTS_NOT_RESOLVED` note, because the file imports
`google/protobuf/timestamp.proto` and imports are checked by name only).

```bash
python3 scripts/protobuf_guard.py check examples/old-healthy.proto \
  examples/new-healthy.proto --policy templates/policy-template.json
```

## Breaking change (`old-breaking.proto` -> `new-breaking.proto`)

Plants seven breaks: `int64 -> string` (cross wire group), a field removed
without reserving number/name, a new field reusing a reserved number, the
reserved range and name dropped, an enum value renumbered, and an rpc
gaining response streaming. Expected: `verdict: FAIL`, exit 1, with a
prioritized remediation plan.

```bash
python3 scripts/protobuf_guard.py check examples/old-breaking.proto \
  examples/new-breaking.proto
```
