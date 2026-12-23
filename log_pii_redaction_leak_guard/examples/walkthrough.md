# Walkthrough — Log PII Redaction Leak Guard

Real captured output (2026-12-20 fixture time, v1.1.1). Note that no
leaked value appears anywhere in the breaking report — only detector
type, field path, event id, count, and a per-run salted value
fingerprint (fingerprints differ on every run). All values in
`breaking.json` are well-known public test fixtures.

## Healthy example (clean PASS, exit 0)

```bash
$ python3 scripts/log_pii_guard.py check examples/healthy.json --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
verdict: PASS
fingerprint: be7e516bfa3b2666847b928a1d983715ab46409ae4ee1426a775c909008790b6
events scanned: 40 (sampling 40/40), strings scanned: 160, leaks: 0 (secret 0, pii 0), events with leaks: 0/40, redaction coverage: 1/1, sinks receiving pii: 2/2, allowlist suppressed: 0, waived: 0
findings: none
skipped checks: allowlist suppression (no valid entries)
# exit 0
```

## Breaking example (FAIL, exit 1; values withheld)

```bash
$ python3 scripts/log_pii_guard.py check examples/breaking.json --now 2026-12-20T12:00:00Z
verdict: FAIL
fingerprint: 9bac55a2bfaa80eca627c994706fc45f2cbc4288956553cff94ca162f86ea1fe
events scanned: 40 (sampling 40/40000), strings scanned: 163, leaks: 8 (secret 2, pii 6), events with leaks: 8/40, redaction coverage: 2/3, sinks receiving pii: 1/1, allowlist suppressed: 0, waived: 0
findings:
  [FAIL] secret-leak (critical) event:evt-0004 field:message x1 fps:2e58f8333da36002 - jwt detected in message of event evt-0004 (value withheld)
  [FAIL] secret-leak (critical) event:evt-0005 field:message x1 fps:e4f7643760bf6c52 - aws-access-key detected in message of event evt-0005 (value withheld)
  [FAIL] secret-to-third-party-sink (critical) sink:analytics-vendor x1 - secret-class content was observed in events routed to a third-party sink
  [FAIL] declared-summary-mismatch (critical) export:export x1 - declared total_leaks=0 but recomputed 8 from raw events
  [FAIL] declared-summary-mismatch (critical) export:export x1 - declared secret_leaks=0 but recomputed 2 from raw events
  [FAIL] declared-summary-mismatch (critical) export:export x1 - declared pii_leaks=0 but recomputed 6 from raw events
  [FAIL] declared-summary-mismatch (critical) export:export x1 - declared events_with_leaks=0 but recomputed 8 from raw events
  [FAIL] declared-summary-mismatch (critical) export:export x1 - declared redaction_coverage disagrees with recomputation from field policies
  [FAIL] iban-leak (critical) event:evt-0003 field:message x1 fps:4bc1b203912c3acd - iban detected in message of event evt-0003 (value withheld)
  [FAIL] payment-card-leak (critical) event:evt-0002 field:message x1 fps:471c47917017f4f4 - payment-card detected in message of event evt-0002 (value withheld)
  [FAIL] pii-leak (high) event:evt-0000 field:message x1 fps:8b6e7e8e866d1ed3 - email detected in message of event evt-0000 (value withheld)
  [FAIL] pii-leak (high) event:evt-0001 field:email x1 fps:9e4a7014e2940584 - email detected in field email of event evt-0001 (value withheld)
  [FAIL] pii-leak (high) event:evt-0006 field:message x1 fps:f394298ec51e8998 - phone detected in message of event evt-0006 (value withheld)
  [FAIL] pii-leak (high) event:evt-0008 field:message x1 fps:37429e32cb936ff6 - geo-coordinates detected in message of event evt-0008 (value withheld)
  [FAIL] sink-pii-declaration-mismatch (critical) sink:analytics-vendor x1 - sink declares receives_pii=false but PII/secret content was observed routed to it
  [FAIL] third-party-pii-no-basis (critical) sink:analytics-vendor x1 - PII reaches a third-party sink with no declared DPA or substantive consent/legal basis
  [FAIL] unredacted-sensitive-field (critical) field:email x1 - pii field has redaction method none
  [FAIL] unsalted-hash (high) field:phone_hash x1 - hash redaction of a sensitive field must declare hash_salted or hash_keyed
  [FAIL] undeclared-field (high) field:debug_note field:debug_note x1 - field appears in 1 event(s) with no field policy
  [FAIL] undeclared-field (high) field:undeclared_blob field:undeclared_blob x1 - field appears in 1 event(s) with no field policy
  [FAIL] pii-retention-too-long (high) sink:analytics-vendor x1 - sink receiving PII retains 730 days, beyond max_pii_retention_days=90
  [FAIL] unencrypted-pii-sink (high) sink:analytics-vendor x1 - sink receiving PII does not declare encryption at rest
  [FAIL] pii-sink-no-access-controls (high) sink:analytics-vendor x1 - sink receiving PII declares no substantive access controls
  [WARN] sampling-too-thin (medium) export:export x1 - sampled 40/40000 events (0.0010), below min_sampling_fraction=0.05; absence of leaks in a sliver proves little
  [WARN] sink-region-unknown (medium) sink:analytics-vendor x1 - third-party sink receiving PII declares no region
skipped checks: allowlist suppression (no valid entries)
remediation (prioritized):
  1. Rotate/revoke every leaked secret immediately and purge it from log storage; treat as compromised.
  2. Purge payment-card/IBAN values from logs and sinks; notify the payment/privacy owner.
  3. Stop PII flowing to third-party sinks without a DPA/consent basis, or redact before export.
  4. Fix field redaction policies: sensitive fields must drop, salted/keyed-hash, or tokenize.
  5. Declare salted/keyed hashing and cap mask visibility.
  6. Declare a field policy for every logged field (fail-closed).
  7. Shorten PII retention and enable encryption at rest on PII sinks.
  8. Add access controls to PII sinks.
# exit 1
```

## Breaking example, masked JSON (excerpt)

```bash
$ python3 scripts/log_pii_guard.py check examples/breaking.json --masked --format json --now 2026-12-20T12:00:00Z
{
  "tool": "log-pii-redaction-leak-guard",
  "version": "1.1.1",
  "verdict": "FAIL",
  "generated_at": "masked-8fc85623d474",
  "origin": "masked-6749cb89265c",
  "metrics": {
    "events_scanned": 40,
    "events_exported": 40,
    "total_events_in_window": 40000,
    "sampling_fraction": 0.001,
    "sampling_fraction_display": "40/40000",
    "strings_scanned": 163,
    "metadata_strings_scanned": 608,
    "fields_scanned": 203,
    "total_leaks": 8,
    "secret_leaks": 2,
    "pii_leaks": 6,
    "leaks_by_detector": {
      "aws-access-key": 1,
      "email": 2,
      "geo-coordinates": 1,
      "iban": 1,
      "jwt": 1,
      "payment-card": 1,
      "phone": 1
    },
    "events_with_leaks": 8,
  ...
# exit 1
```
