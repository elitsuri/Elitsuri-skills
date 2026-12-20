# Protobuf Wire-Compatibility Guard

Offline gate for `.proto` schema changes: compare the deployed schema with
the proposed one and get a PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS /
FAIL verdict with categorized findings (WIRE / JSON / SOURCE / VALIDATION /
POLICY), honest denominators, and a prioritized remediation plan.

## Usage

```bash
# Compare old vs new (exit 0 pass, 1 fail, 2 usage/input error)
python3 scripts/protobuf_guard.py check old.proto new.proto
python3 scripts/protobuf_guard.py check old.proto new.proto \
    --policy templates/policy-template.json --format json
python3 scripts/protobuf_guard.py check old.proto new.proto --masked

# Validate one schema for self-consistency
python3 scripts/protobuf_guard.py validate schema.proto

# Canonical fingerprint (enum declaration order preserved)
python3 scripts/protobuf_guard.py fingerprint schema.proto

# Explain a check
python3 scripts/protobuf_guard.py explain FIELD_NUMBER_REUSED
```

## Examples

```bash
python3 scripts/protobuf_guard.py check examples/old-healthy.proto \
    examples/new-healthy.proto --policy templates/policy-template.json
# verdict: PASS

python3 scripts/protobuf_guard.py check examples/old-breaking.proto \
    examples/new-breaking.proto
# verdict: FAIL (exit 1)
```

## Policy

See `templates/policy-template.json`. Keys: `fail_on`
(`breaking`|`warning`), `require_reserved_on_removal` (bool),
`treat_rename_as` (severity), `unresolved_types`
(`warning`|`breaking`), `max_waiver_days` (≤ 180), `disabled_checks`
(only checks whose effective severity under the policy is non-breaking),
`severity_overrides` (escalation only, relative to effective severity),
and `waivers` (exact check + unique-per-finding subject, reason,
independent approver, strict `YYYY-MM-DD` expiry; one waiver waives
exactly one finding). Attempts to weaken hard floors — including
disabling a check a policy knob or override raised to breaking — fail
the gate. The JSON summary's `check_evaluations` counts evaluation units
performed, not distinct catalog checks.

## Tests

```bash
python3 -m unittest discover -s tests
```

Standard-option changes are gated too: `message_set_wire_format` /
`map_entry` changes break; `jstype`, `ctype`, `lazy`, `weak`,
`debug_redact`, `retention`, and rpc `idempotency_level` changes warn.
Unknown/misplaced bare options, invalid option values, and options on
the wrong field kind fail validation in every context.

Stdlib only, read-only, no network, no API keys. Full protocol, wire
matrix, and limitations: `docs/protocol.md`.
