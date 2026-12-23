# Firewall Rule Hygiene Guard

Version: 1.3.0

Offline, read-only gate over a normalized JSON export of firewall /
security-group rules. Recomputes exposure and rule interactions from
raw evidence with real CIDR/port interval arithmetic; catches any-any
allows, sensitive/management ports exposed to untrusted (public or
CGNAT) CIDRs (management-plane always fails, even one host),
aggregate split exposures (including many at-floor CIDRs packed into
one rule, and single-host sensitive exceptions split across ports or
environments), shadowed deny rules (even
when coverage is split across earlier rules), unused and
expired-temporary rules, missing or placeholder accountability,
logging gaps, IPv4/IPv6 parity gaps, non-standard untrusted
(public or CGNAT) egress and DNS egress to undeclared resolvers
(CGNAT included), and exporter inconsistencies. Waiver
self-approval matching is polynomial (no backtracking hang on
repeated-initial names); masked reports type-tag attempted-policy
values so raw exporter strings never leak; float exponents beyond
+/-400 are input errors so tiny numbers cannot amplify output.

## Quick start

```bash
python3 scripts/firewall_rule_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00            # PASS, exit 0
python3 scripts/firewall_rule_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00            # FAIL, exit 1
python3 scripts/firewall_rule_guard.py check export.json --format md --masked
python3 scripts/firewall_rule_guard.py fingerprint export.json
python3 scripts/firewall_rule_guard.py explain shadowed-deny
python3 -m unittest discover -s tests -v
```

Exit codes: `0` clean PASS only; `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; `2` input/usage error (never a traceback).

## Layout

- `SKILL.md` — when/how an agent should use this skill
- `docs/protocol.md` — full schema, semantics, policy table, rules
- `scripts/firewall_rule_guard.py` — the gate (stdlib only, no network)
- `examples/` — healthy (PASS) and breaking (FAIL) exports + walkthrough
- `templates/` — export/policy templates and a CI workflow
- `tests/` — unittest suite
