# Vendor SLA Credit Recovery Guard

Offline, read-only gate over a normalized JSON export of vendor
contracts and SLA measurement periods. Recomputes availability and
service credits from raw evidence; catches unclaimed/lost credits before
claim deadlines, exclusion abuse, chronic breaches, renewal-notice
risk, vendors with no evaluated periods, periods not yet ended at
evaluation time, periods extending beyond a non-renewing contract end,
and exporter inconsistencies. Extreme dates (years 0001/9999) evaluate
overflow-safely; waiver self-approval matching is token-order-insensitive
(`Lee, Sam` is `Sam Lee`).

## Quick start

```bash
python3 scripts/vendor_sla_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00            # PASS, exit 0
python3 scripts/vendor_sla_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00            # FAIL, exit 1
python3 scripts/vendor_sla_guard.py check export.json --format md --masked
python3 scripts/vendor_sla_guard.py fingerprint export.json
python3 scripts/vendor_sla_guard.py explain lost-credit
python3 -m unittest discover -s tests -v
```

Exit codes: `0` clean PASS only; `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; `2` input/usage error (never a traceback).

## Layout

- `SKILL.md` — when/how an agent should use this skill
- `docs/protocol.md` — full schema, semantics, policy table, rules
- `scripts/vendor_sla_guard.py` — the gate (stdlib only, no network)
- `examples/` — healthy (PASS) and breaking (FAIL) exports + walkthrough
- `templates/` — export/policy templates and a CI workflow
- `tests/` — unittest suite

Contract terms in the export are user-supplied data; this tool is not
legal advice and never contacts vendors or sends claims.
