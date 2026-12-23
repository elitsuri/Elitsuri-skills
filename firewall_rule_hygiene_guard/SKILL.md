---
name: firewall-rule-hygiene-guard
description: Gate firewall / security-group rule hygiene offline over a normalized JSON export — recompute exposure and rule interactions from raw evidence with real CIDR/port interval arithmetic (integer IP ranges per family, exact union-of-earlier-rules coverage, aggregate split-exposure detection across rules, ports and environments, public-vs-private classification against the non-global registry ranges with CGNAT treated as untrusted), never trusting a declared summary (mismatch is an unwaivable integrity failure), catch any-any allows (integrity in prod), sensitive ports (SSH/RDP/databases/caches/container and cluster APIs, tcp and udp; icmp excluded from port checks) exposed to untrusted CIDRs (fail, warn only for exactly one untrusted host) and management-plane ports exposed to any untrusted CIDR (always fail, even a single host), overly broad remote and local CIDRs including one rule packing many at-floor CIDRs whose union exceeds the single-rule floor, all-ports and protocol-any allows, shadowed deny rules that can never match even when coverage is split across earlier rules (integrity in prod), redundant and shadowed rules, aggregated partially overlapping conflicts with bounded finding volume, duplicate rules/priorities/names, source/destination family mismatch, unused rules by hit evidence and age, expired or expiry-less temporary rules, missing or placeholder/gamed owner ('a b', 'aaa', 'foo', 'abc def'), justification (lorem ipsum, suffix-gamed 'loremx ipsumx', repeated-character padding) or ticket ('123', 'TEST1') on prod allows, logging disabled on denies and sensitive allows, IPv4/IPv6 parity gaps where a ruleset publicly exposes both families, non-standard untrusted (public or CGNAT) egress and DNS egress to undeclared resolvers (even a single host, CGNAT included) that opens a tunneling path, and lingering disabled rules, with honest n/N denominators (owner/ticket coverage, deny logging, IPv6 coverage, hit evidence) and skipped-check accounting, strict schema (unknown fields anywhere, present-but-null only where nullable, booleans are not numbers, duplicate ids, dangling waiver references, host-bits-set CIDRs rejected with the corrected network named, IPv4-mapped IPv6 rejected, hostile magnitudes incl. float exponents beyond +/-400 (1e-999999 cannot amplify output), duplicate JSON keys, NaN/Infinity, lone surrogates, stale/future/empty exports never clean-PASS), hard policy floors/caps the export cannot weaken (minimum prefix lengths, unused/temporary/waiver windows, sensitive-port list that can only grow, sensitive ports that can never be allowlisted as standard egress, DNS resolvers that must be specific hosts), audited expiring waivers scoped to rule+check (Unicode-aware self-approval folding incl. initials and token order at any length via polynomial bipartite matching, never backtracking, with approver/requester names capped at 200 chars/16 tokens, filler/lorem-ipsum reasons rejected, integrity findings unwaivable, waived never clean PASS), a structurally masked shareable report (rule ids/names/owners/tickets/justifications and waiver people pseudonymized, CIDRs reduced to family+prefix-length class, attempted-policy values type-tagged so no raw exporter string appears in any policy field shape or output format, salted fingerprint), a canonical order-insensitive fingerprint (CIDR spellings canonicalized) binding effective and attempted policy, and a remediation plan ordered by severity then exposure breadth. Offline, read-only, no API keys, no network.
version: 1.3.0
---

# Firewall Rule Hygiene Guard

Use this skill when reviewing firewall or security-group rules: given a
normalized JSON export (schema in `docs/protocol.md`), it recomputes
exposure and rule interactions from raw evidence and decides PASS /
PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL. It never contacts a
firewall, never touches the network, and never writes a file.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), float exponents beyond +/-400 (`1e-999999`
  cannot amplify output), nesting over 100 levels, lone surrogates,
  invalid UTF-8, input over 5 MB, plausibility-cap violations
  (rule/CIDR/port counts, hit counts, hostile integer magnitudes), a malformed
  `--policy` file, missing/naive `generated_at`, naive `--now` — always
  a clean error, never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere, a
  wrong type (booleans are not numbers; a list/dict where an enum
  string belongs is a clean schema FAIL, never a traceback), or a
  present-but-null value
  where the schema does not name it nullable is a FAIL finding
  (`schema-validation`). CIDRs must be explicit network addresses:
  host bits set, bare IPs, netmask notation, scope ids and IPv4-mapped
  IPv6 are rejected. Duplicate rule ids keep the first copy and fail;
  waivers pointing at unknown rules fail. Empty, stale or future
  exports FAIL, never clean-PASS.
- **Declared values are cross-checked, never trusted.** The declared
  summary is recomputed from the rules; disagreement is an unwaivable
  integrity failure.
- **Exposure is recomputed, not eyeballed.** Any-any allows and
  shadowed denies are integrity failures in prod. Sensitive and
  management-plane ports reachable from untrusted CIDRs (public, or
  CGNAT `100.64.0.0/10`, which is not trusted-private) fail.
  Sensitive ports warn only when the total untrusted remote space is
  exactly one host; management-plane exposure always fails, even a
  single host. Overly broad remote *and* local CIDRs — including one
  rule packing many at-floor CIDRs (64 x /8, 64 x v6 /16) whose
  untrusted union exceeds the single-rule floor — aggregate split
  exposures (many rules whose CIDR union exceeds the floor; 256+
  single-host sensitive exceptions aggregated across ports and
  environments per direction), all-ports and protocol-any allows,
  non-standard untrusted (public or CGNAT) egress and DNS egress to
  undeclared resolvers (CGNAT destinations included) all surface with
  the exact CIDRs and ports involved. Public web ports (tcp 80/443,
  udp 443 QUIC) from `0.0.0.0/0` are the one documented broad-CIDR
  exemption; fully non-global CIDRs
  (private/ULA/link-local) are exempt from broad-CIDR. Sensitive ports
  apply to tcp and udp; icmp has no ports and is excluded from
  port-based checks, while protocol `any` spans all ports.
- **Rule interaction uses real interval math.** Shadowing, redundancy
  and partial-overlap conflicts are decided by exact integer IP-range
  and port-range union coverage accumulated across earlier rules per
  action (split coverage counts; cross-product holes do not), with
  findings capped at one per later rule per class so volume stays
  linear. A deny fully covered by earlier allows protects nothing and
  fails.
- **Lifecycle hygiene is part of the gate.** Unused rules (hit evidence
  plus age), expired/expiry-less/over-long temporary rules, missing or
  placeholder/gamed owner (`x`, `a b`, `aaa`, `foo`, `abc def`),
  justification (lorem ipsum, suffix-gamed `loremx ipsumx`,
  repeated-character padding) or ticket (`123`, `TEST1`) on prod
  allows, logging
  disabled on denies and sensitive allows, IPv4/IPv6 parity gaps, and
  lingering disabled rules are findings, not suggestions.
- **Policy cannot be weakened by the export.** Every threshold has a
  hard floor/cap; attempted weakening is a finding and the effective
  value is clamped. The sensitive-port list can only grow; sensitive
  ports can never be allowlisted as standard egress; a declared DNS
  resolver must be a specific host/range. Unknown `--policy` fields
  are exit 2 and never echoed; unknown embedded fields fail.
- **Waivers are audited.** Scoped by rule + check, expiring,
  independently approved (Unicode-aware self-approval folding including
  initials, token order at any length, bare given name/surname, email
  local parts, titles and suffixes — `Lee`, `sam.lee@corp.example`,
  `Dr Sam Lee` and `Sam Lee Jr` are all `Sam Lee`; nicknames such as
  Samuel/Sam are a documented limitation and are not folded; matching
  is polynomial bipartite matching, never backtracking, so repeated-
  initial near-miss names cannot hang the gate, and approver/requester
  names over 200 chars or 16 tokens are invalid), substantive reason
  required (repeated-phrase and lorem-ipsum filler is rejected).
  Integrity findings are unwaivable; waived findings never yield a clean PASS.
- **Honest denominators and skipped checks.** Owner/ticket coverage,
  deny logging, IPv6 coverage and hit evidence ship as n/N; checks
  that could not run are listed with counts and reasons, never
  silently passed.

## Workflow

1. Export firewall/security-group rules to the schema in
   `docs/protocol.md` (start from `templates/export-template.json`).
2. Run `check` (pin `--now` for reproducibility); fix FAILs in
   remediation-plan order (severity, then exposure breadth).
3. Use `--masked` for shareable reports (attempted-policy values are
   type-tagged, so no raw exporter string appears in any format) and
   `fingerprint` to bind a
   reviewed export + policy in CI (`templates/ci-workflow.yml`).
4. `explain <rule-id>` documents any finding.

See `examples/walkthrough.md` for a worked healthy/breaking pair.
