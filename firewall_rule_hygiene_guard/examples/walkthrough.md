# Walkthrough

Both examples are evaluated at a pinned instant so results reproduce:

```bash
python3 scripts/firewall_rule_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00+00:00
python3 scripts/firewall_rule_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00+00:00
```

## Healthy → PASS (exit 0)

Ten prod rules: a logged telnet deny first, public web on 443 over both
IPv4 (`0.0.0.0/0`) and IPv6 (`::/0`) — the documented broad-CIDR
exemption for public web ports, with family parity — SSH only from the
bastion network, app-to-database on a private path, a temporary vendor
rule with a hard expiry inside the policy window, and egress limited to
HTTPS (both families) plus DNS to declared resolvers
(`dns_resolver_cidrs`). Every prod allow has an owner, justification
and ticket; logging is on; hit evidence is recent; the declared
summary matches recomputation. The only skipped check is waivers
(none in the export) — skipped is reported, never silently passed.

## Breaking → FAIL (exit 1)

Fourteen exported rules (13 evaluated; one duplicate id) and most of
the rule book firing: attempted policy weakening (prefix floor and
unused window clamped, sensitive port refused as standard egress,
`0.0.0.0/0` refused as a DNS resolver) plus an unknown embedded policy
field; SSH open to the world; an any-any protocol-any allow with no
owner/justification/ticket, logging off and a broad local side
(integrity in prod); a
database deny fully shadowed by that allow (integrity) with logging
disabled; a host-bits-set CIDR; an expired temporary rule still
enabled; a forgotten unused rule (validly waived) and a lingering
disabled rule; partially overlapping allow/deny rules; duplicate
egress rules sharing a priority (the later copy also redundant); DNS egress to anywhere; an IPv6
parity gap on the public SSH exposure; a declared summary disagreeing
with recomputation on every field (unwaivable integrity); and a
self-approved filler-reason waiver trying to waive the any-any
integrity finding. The remediation plan orders fixes by severity, then
exposure breadth.

Try `--format json`, `--format md`, and `--masked` (rule ids, names,
owners, tickets and waiver people become `redacted-N`; CIDRs become
family+prefix classes such as `cidr-v4-prefix-24`; rule ids of checks
and verdicts stay) on either example.
