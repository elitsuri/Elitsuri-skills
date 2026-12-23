# Secrets Rotation & Expiry Guard

Version 1.2.1.

Offline, metadata-only gate for a secrets estate: given a normalized
JSON export of the inventory (per-secret tier/environment/kind/owner,
rotation and expiry dates, usage, consumers, scopes, storage class,
rotation evidence, break-glass state — never values), it recomputes
rotation due dates, overdue/expired counts and declared summaries
instead of trusting them, and returns PASS / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS / FAIL with per-tier policy and hard floors,
value-reuse detection via `fingerprint_ref`, shared-environment and
blast-radius checks, break-glass hygiene, missing/partial evidence
gates with honest denominators, audited waivers, a masked shareable
report, and a prioritized remediation plan.

A secret value anywhere in the export — including normalized
value-like key variants (`secret-value`, `apiKey`, `passwd`,
`session_key`, `key_material`, `raw_value`), credential-shaped key
names, JWTs (padded segments, `alg=none` empty signature),
Bearer/Basic tokens, Stripe/GitHub-PAT/GitLab/Slack-webhook/Azure/
PGP shapes, and whole DSNs — is an unwaivable integrity failure and
is never printed, not even as a finding subject or `source_system`,
in any format, masked or not. Zero usage/consumer/fingerprint
evidence coverage fails like below-floor partial coverage (all
three denominators exclude break-glass secrets), and
stale/empty/schema/policy-hard-floor findings cannot be waived;
evidence findings are deliberately waivable only through an audited
waiver, never to a clean PASS.

## Usage

```bash
# Gate an export (exit 0 clean PASS, 1 fail/warnings/waivers, 2 input error)
python3 scripts/secrets_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/secrets_guard.py check export.json --format json --masked

# Canonical fingerprint (order-insensitive; binds effective+attempted policy)
python3 scripts/secrets_guard.py fingerprint export.json

# Explain a rule
python3 scripts/secrets_guard.py explain reused-secret-value
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in
from the embedded one — pin `"waivers": []` explicitly. Hard floors
clamp weakening attempts and fail the gate either way.

## Examples

```bash
python3 scripts/secrets_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0)

python3 scripts/secrets_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — expired critical, reused value shared across
# prod/staging, secret in a repo, value in export, declared-summary lies,
# unsealed break-glass, policy weakening, invalid waiver...
```

Examples and the export template are dated 2026-12-20; evaluate them
with `--now 2026-12-20T12:00:00Z` (freshness and ages are computed
against evaluation time, so an old export correctly goes stale).
See `examples/walkthrough.md` for real captured output.

## Policy

See `templates/policy-template.json`. Per-tier keys:
`max_rotation_days`, `expiry_warn_days`, `unused_revoke_days`,
`max_consumers`, `max_overlap_days`, `max_human_session_hours`.
Scalars: `due_soon_warn_days`, `never_used_grace_days`,
`max_active_versions`, `break_glass_test_interval_days`,
`max_export_age_hours`, `future_tolerance_minutes`,
`min_usage_evidence_rate`, `min_consumer_evidence_rate`,
`min_fingerprint_evidence_rate`, `waiver_max_days`,
`small_inventory_warn_below`, plus `waivers`. Every threshold has hard
bounds the export cannot weaken past; see `docs/protocol.md`.

## Tests

```bash
python3 -m unittest discover -s tests
```

232 tests: boundaries (exactly at interval/due/expiry/overlap/cadence),
hostile input, value rejection, masking leaks, waiver self-approval
(initials/homoglyphs), fingerprint reorder, policy weakening, declared
mismatch, reuse, shared environment, stale export, break-glass, CLI
exit codes, and the shipped examples/template.

## Layout

- `scripts/secrets_guard.py` — the gate (stdlib only, offline, read-only)
- `docs/protocol.md` — export schema, rule catalog, policy, waivers,
  masking, fingerprint, honest limits
- `examples/` — healthy + breaking exports and a walkthrough
- `templates/` — export template, policy template, CI workflow
- `tests/` — unittest suite
