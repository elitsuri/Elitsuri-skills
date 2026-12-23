# Log PII Redaction Leak Guard

Version 1.1.1.

Offline gate for log/analytics exports: given a normalized JSON export of
sampled log events, per-field redaction policies, and destination sinks,
it scans every message, nested string/numeric field, object key and
metadata string with bounded, linear-time validating detectors
(email, phone, Luhn+issuer payment cards, mod-97 IBANs, SSN, public
IPv4 warning, JWTs, cloud/API keys, auth headers, PEM private keys,
credentials in URLs/connection strings/assignments, precise geo
coordinates, high-entropy tokens), enforces a sensitive-name lexicon
over declared field classification, 
recomputes declared leak/coverage aggregates from the raw events, gates
sinks (third-party basis, retention, encryption, access controls), checks
sampling honesty with n/N denominators, and returns PASS /
PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL with a prioritized
remediation plan. **A detected value is never printed anywhere** — only
detector type, field path, event id, count, and a salted hash fingerprint.

## Usage

```bash
# Gate an export (exit 0 clean PASS, 1 fail/warnings/waivers, 2 input error)
python3 scripts/log_pii_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/log_pii_guard.py check export.json --format json --masked

# Canonical fingerprint (entity lists order-insensitive; garbage exports refused with exit 2)
python3 scripts/log_pii_guard.py fingerprint export.json

# Self-consistent template (passes check) and rule explanations
python3 scripts/log_pii_guard.py template > export.json
python3 scripts/log_pii_guard.py explain secret-leak
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in from
the embedded one — pin `"waivers": []` and `"allowlist": []` explicitly.
Hard floors clamp weakening attempts and fail the gate either way.

## Examples

```bash
python3 scripts/log_pii_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0)

python3 scripts/log_pii_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — secret/PII leaks, declared-summary mismatch,
# third-party sink without basis, excess retention, unredacted fields...
```

See `examples/walkthrough.md` for real captured output. All values in
`breaking.json` are well-known public test fixtures, not real credentials.

## Policy

See `templates/policy-template.json`. Keys: `max_export_age_hours`,
`future_tolerance_minutes`, `min_sampling_fraction`,
`sampling_below_floor_action`, `small_sample_warn_below`,
`max_pii_retention_days`, `max_mask_visible_chars`, `max_geo_decimals`,
`undeclared_field_action`, `entropy_min_length`,
`entropy_min_bits_per_char`, `waiver_max_days`, `declared_tolerance`,
`waivers` (exact rule + typed subject, substantive reason, independent
approver under strong Unicode-aware folding — order-insensitive tokens,
suffixes, single-token subsets, concatenated/surname-initial forms;
integrity/secret findings can never be waived), and `allowlist`
(sha256-of-value entries only; raw values rejected; secret-class
detectors never suppressible; expired entries do not suppress;
suppression never yields a clean PASS).
`--masked` pseudonymizes identifiers and salts the fingerprint, and never
echoes unknown policy field names.

## Tests

```bash
python3 -m unittest discover -s tests  # 235 tests
```

Stdlib only, read-only, no network, no API keys. Full export schema,
detector catalog, rule catalog, hard floors and limitations:
`docs/protocol.md`.
