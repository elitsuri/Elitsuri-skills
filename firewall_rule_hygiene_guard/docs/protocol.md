# Firewall Rule Hygiene Guard — Protocol

Version: 1.3.0

Offline, read-only gate over a normalized JSON export of firewall /
security-group rules. The export is evidence, not truth: exposure, rule
interactions and summary counts are recomputed from the raw rules.
Verdicts: `PASS` (exit 0) only when there are no findings at all;
`FAIL`, `PASS_WITH_WAIVERS` and `PASS_WITH_WARNINGS` exit 1 (precedence
in that order — a waived finding plus an unwaived warning reports
`PASS_WITH_WAIVERS`, with the warning still listed); input/usage
errors exit 2 with a clean message, never a traceback.

## Export schema

Top level (unknown fields fail; `policy`, `waivers` and
`declared_summary` are optional, everything else required):

| Field | Type | Notes |
|---|---|---|
| `generated_at` | timestamp | Required, timezone-aware ISO 8601. Missing/naive is exit 2. |
| `rules` | list | Required (may be empty only to FAIL as `empty-export`). |
| `policy` | object | Optional embedded policy overrides (see Policy). |
| `waivers` | list | Optional audited waivers (see Waivers). |
| `declared_summary` | object | Optional counts, cross-checked (see below). |

### Rule

All fields required; nullable only where stated. Unknown fields,
wrong types (booleans are not numbers, numbers are not booleans; a
list/dict value for any field — including an enum such as
`direction: []` or a waiver `rule: []` — is a clean
`schema-validation`/`invalid-waiver` FAIL, never a traceback) and
present-but-null elsewhere are `schema-validation` failures.

| Field | Type | Notes |
|---|---|---|
| `id` | string | Unique; duplicates keep the first copy and fail. |
| `name` | string | Human name; duplicates per direction/environment warn. |
| `direction` | `ingress` \| `egress` | |
| `action` | `allow` \| `deny` | |
| `protocol` | `tcp` \| `udp` \| `icmp` \| `any` | |
| `source_cidrs` | list of CIDR strings | Non-empty, no duplicates. |
| `destination_cidrs` | list of CIDR strings | Non-empty, no duplicates. |
| `port_ranges` | list of `{"from": int, "to": int}` or null | Required non-empty list for `tcp`/`udp` (0-65535, `from <= to`); must be `null` for `icmp`/`any`, where ports do not apply. |
| `priority` | int 0-1000000 | Lower evaluates first. Unique among enabled rules per direction+environment (disabled rules do not participate). |
| `enabled` | bool | Disabled rules are exempt from exposure checks but not from lingering-duplicate checks. |
| `logging` | bool | |
| `owner` | string or null | Substantive value required in effect: enabled prod allow fails when missing/placeholder, enabled nonprod allow and enabled prod deny warn; disabled rules exempt. |
| `justification` | string or null | Enabled prod allow fails when missing/placeholder, enabled nonprod allow warns; deny and disabled rules exempt. |
| `ticket_ref` | string or null | Same scope as `justification`. |
| `created_at` | timestamp | Timezone-aware. |
| `expires_at` | timestamp or null | Required in effect when `temporary` is true. |
| `last_hit_at` | timestamp or null | Hit evidence; must agree with `hit_count`. |
| `hit_count` | int >= 0 | |
| `environment` | `prod` \| `nonprod` | Pairwise analysis is per direction+environment: separate rulesets never shadow each other. |
| `temporary` | bool | |

**CIDR strictness.** Every CIDR must be explicit network notation
`address/prefix` with a numeric prefix, parsed with the stdlib
`ipaddress` module in strict mode: host bits set
(`10.1.2.3/24`) is a schema failure naming the corrected network
(`10.1.2.0/24`), because exporters disagree on whether the host part
was meant. Bare IPs, netmask notation (`/255.0.0.0`), scope ids
(`fe80::1%eth0/64`) and IPv4-mapped IPv6 networks
(`::ffff:10.0.0.0/120` — export the IPv4 CIDR) are likewise rejected.
IPv4 and IPv6 CIDRs may be mixed in one rule; a rule whose source and
destination share no address family can never match
(`family-mismatch`).

**Remote vs local side.** For `ingress` the remote side is
`source_cidrs` and the local side is `destination_cidrs`; for `egress`
the reverse. Exposure checks (broad CIDR, sensitive/management,
egress posture) apply to the remote side of enabled allows, and the
local side is breadth-checked too (`broad-local-allow`): ingress to
`0.0.0.0/0` or egress from `0.0.0.0/0` is exposure even when the
remote side is narrow.

**Accountability substance.** Presence is not enough: placeholder
and gamed values count as missing. Owner needs a real name/team
token pattern — at least one token with 3+ letters (`netops`,
`Sam Lee`, `S. Lee`, `netops-lead`, an email local part); `a b`,
`ab cd`, `123`, a repeated token (`abc abc`), and junk-only owners
(`aaa` repeated character, `foo`, `abc` / `abc def` sequences) are
not owners — one junk token beside a real name (`Sam Stu`) still
passes. Ticket_ref needs a plausible reference: 5+ characters
containing a letter and a digit (`NET-100`, `INC0012345`), or a 6+
digit numeric id, with 3+ distinct alphanumerics — `123`, `12345`
and `111111` are not tickets, and neither are test-marker
references (`TEST1`, `TEST-123`, `DEMO42`, `SAMPLE-1`; a real
prefix merely containing such a word, `ATTEST-1`, is unaffected).
Justification needs at least 8 characters, two distinct words, and
must not be filler or placeholder text: lorem-ipsum vocabulary (a
`lorem`/`ipsum`/`placeholder`/`foobar` marker, or two or more lorem
words such as `dolor sit amet`) is rejected in justification,
waiver reasons, owner and ticket alike, with suffix-tolerant
lexicon matching (`loremx ipsumx dolorx sitx` is lorem ipsum), a
long repeated-character token (`aaaaaaaa bbbbbbbb`) counts as
padding (the DNS `AAAA` record type stays legitimate), and text
built entirely from junk tokens (`abc def`) says nothing.
Owner/ticket coverage metrics count only substantive values.

**Public CIDR.** A CIDR is public when its integer interval is not
fully covered by the union of the non-global ranges (private, loopback,
link-local, CGNAT, multicast, reserved, and the documentation ranges
TEST-NET / `2001:db8::/32`, which never carry real traffic) — i.e. it
contains at least one globally routable address. `10.0.0.0/7` is
therefore public (it contains `11.0.0.0/8`); `203.0.113.0/24` is not.

**Untrusted CIDR.** Public, or overlapping CGNAT shared address space
`100.64.0.0/10`. CGNAT is non-global but operated by an ISP and shared
with other subscribers, so it is *not* trusted-private: sensitive/
management exposure, non-standard egress and DNS egress treat it
like public space. Other
non-global ranges (private, ULA `fc00::/7`, link-local `fe80::/10`,
documentation) remain trusted/non-routable for those checks.

### Declared summary (optional)

All five integer fields required when present; each is recomputed over
the evaluated (unique-id) rules and any disagreement is an unwaivable
`declared-summary-mismatch`: `rule_count`, `enabled_count`,
`disabled_count`, `prod_allow_count` (enabled prod allows),
`any_any_allow_count` (enabled allows with a `/0` on both sides).

### Waiver

`{"rule", "rule_id", "approver", "requested_by", "reason",
"approved_at", "expires_at"}` — scoped to one check on one rule.
See Waivers.

## Semantics (exact)

- **Sensitive ports** (built-in, policy can only add): 21, 22, 23, 25, 53, 69, 111, 135, 136, 137, 138, 139, 161, 389, 445, 512, 513, 514, 873, 1080, 1433, 1521, 2049, 2181, 2375, 2376, 3306, 3389, 4369, 5432, 5900, 5985, 5986, 6379, 6443, 7001, 8086, 9200, 9300, 10050, 11211, 15672, 27017, 50070.
  **Management-plane subset**: 22, 23, 111, 161, 2375, 3389, 5900, 5985, 5986, 6443. Port 53 is sensitive on ingress
  (open resolver); on egress it is governed by the DNS check instead,
  since DNS to a resolver is normal egress.
- **Protocol/port applicability**: sensitive ports apply to **udp as
  well as tcp** (SNMP/TFTP/DNS-style services are udp; a udp exposure
  of a listed port is flagged conservatively even where the named
  service is usually tcp). **icmp has no ports** and is excluded from
  every port-based check (sensitive/management, all-ports, broad port
  range, logging-sensitive, egress posture, DNS egress, parity,
  aggregate); it remains subject to any-any, broad-CIDR/local,
  lifecycle and shadowing checks. Protocol `any` spans all ports.
- **Standard egress ports**: 53, 80, 123, 443, 465, 587, 993, 995, 8443 (policy may add non-sensitive
  ports). **Public web exemption** from the broad-CIDR check: tcp with
  only ports 80/443, or udp with only port 443 (QUIC) — `0.0.0.0/0 ->
  443` is the normal shape of a public web service; udp/80 is not a
  web service and is not exempt. Every other check still applies, and
  the local side has no web exemption.
- **Broad CIDR**: a remote (or local) CIDR whose prefix is shorter
  than the policy minimum fails only when it contains globally
  routable addresses. Fully non-global CIDRs are exempt: SSH from
  `fd00::/8` or `fe80::/10` is no broader in trust terms than from
  `10.0.0.0/8`, while `10.0.0.0/7` (contains public `11.0.0.0/8`)
  still fails. The check is also applied to the **union** of a
  single rule's CIDRs per side and family: packing many at-floor
  CIDRs into one rule (64 x /8 remote on tcp/8080, 64 x v6 /16, or
  64 x /8 on the local side even on tcp/443) fails when the
  untrusted-address union exceeds the largest single CIDR the floor
  allows, however many CIDRs carry it. Overlaps are unioned, not
  summed (a /8 plus a /9 inside it is exactly at the floor and
  passes), and trusted private/ULA/documentation space does not
  count toward the union. The remote side keeps the public-web
  exemption; the local side has none.
- **Severity by breadth**: a sensitive port reachable from untrusted
  space warns only when the *total* untrusted remote space is exactly
  one host (`/32` or `/128`); anything broader — a `/25`, a v6 `/65`,
  several `/32`s in one rule — fails, so splitting a broad range
  cannot downgrade the finding. Management-plane untrusted exposure
  always fails.
- **Aggregate (split) exposure**: enabled allows are grouped by
  direction/environment/protocol (web-only rules are excluded from
  the remote-side aggregate only — they still aggregate on the local
  side; single-member groups are judged too). If the
  union of untrusted addresses on the remote side — or separately
  the local side — exceeds the largest single CIDR the prefix floor
  allows (`2^(32-min_prefix_v4)` / `2^(128-min_prefix_v6)`),
  `aggregate-exposure` fails: 256 rules of `i.0.0.0/8` aggregate to
  the whole IPv4 space. The aggregate is suppressed only when every
  member that alone exceeds the floor actually drew a per-rule
  broad finding for that side/family, so a mix such as one rule
  with 2 x /8 plus another with 1 x /8 still fails (per-rule union
  on the first, no duplicate aggregate). Separately, 256+ distinct
  single-host untrusted remotes on sensitive ports aggregate to a
  fail **per direction across ports and environments**: 200 hosts
  on 5432 plus 200 on 3306, or 200 in prod plus 200 in nonprod, is
  the same exposure as 400 on one port in one environment. The same
  host on two ports unions to one address. icmp is excluded.
- **Interval math and exact union coverage**: CIDRs become inclusive
  integer intervals per family; ports become integer intervals
  (`any` spans 0-65535; icmp is port-less). A rule matches the cross
  product of its source list, destination list and ports (list
  semantics: every cross pair is covered), so per-dimension union
  coverage is **exact for a single covering rule**. Across several
  earlier rules, coverage accumulates per action and is decided by
  exact rectangle-union subdivision: two allows `10.0.0.0/25` +
  `10.0.0.128/25` on tcp/22 fully cover a later deny `10.0.0.0/24`
  tcp/22 (likewise port unions 22 + 23 covering 22-23), while
  cross-product holes are not falsely claimed (`A x X` plus `B x Y`
  does not cover `(A|B) x (X|Y)`). Protocol compatibility applies
  (`any` covers everything; `tcp` never covers `udp`; only `any`
  covers a later `any`). Subdivision has a node budget (20000 per
  later-rule/action query); exhaustion is conservative — coverage is
  reported as not proven in an overlapping-conflict finding, never as
  a shadow claim.
- **Pairwise classification** (enabled rules, priority order, same
  direction+environment; coverage accumulated as above): earlier
  same-action union fully covers later → `redundant-rule` (warn);
  earlier allow union covers later deny → `shadowed-deny` (fail,
  integrity in prod); earlier deny union covers later allow →
  `shadowed-rule` (warn); different actions partially overlapping
  without full coverage → `overlapping-conflict` (warn). Findings are
  capped: at most one shadow/redundant finding per later rule per
  class (naming the earliest coverer(s)) and one aggregated
  overlapping-conflict per later rule with the overlap count, so
  finding volume and report size stay linear in rule count even for
  2000 mutually covering rules.
- **Unused**: enabled, and either `hit_count` 0 with no `last_hit_at`
  and age beyond both `unused_grace_days` and `unused_rule_days`, or
  `last_hit_at` older than `unused_rule_days` past the grace period.
  Contradictory hit evidence (0 hits with a last hit, hits without a
  last hit, future/pre-creation timestamps) is
  `hit-evidence-inconsistent`.
- **IPv4/IPv6 parity**: judged per direction/environment, and only
  where that ruleset publicly exposes sensitive/management/public-web
  services (port 53 and icmp excluded) on **both** families. A service
  exposed on one family with no equivalent public rule (overlapping
  protocol and ports) on the other warns as `ipv6-parity-gap` — the
  forgotten family is a classic blind spot. A merely private rule on
  the other family (or public exposure in another direction) creates
  no parity expectation; when no ruleset publicly exposes both
  families the check is reported skipped, never silently passed.
- **Egress posture / DNS egress**: egress checks gate on
  **untrusted** destinations (public or CGNAT), not merely public.
  A non-standard egress port to CGNAT space (e.g. tcp/4444 to
  `100.64.0.7/32`) warns like public egress. Port 53 egress to an
  untrusted destination not covered by a declared resolver warns —
  including a single undeclared host such as `45.33.10.7/32` or
  `100.64.0.7/32`, and the whole `100.64.0.0/10` — and fails for
  `0.0.0.0/0` / `::/0`. A declared CGNAT resolver is accepted;
  private destinations (internal resolvers) do not warn.
- **Exposure score** for remediation ordering is
  `log2(remote addresses x ports)`; the plan sorts by severity, then
  integrity, then exposure breadth.
- **Metrics** ship honest n/N denominators: prod-allow owner and
  ticket coverage, deny logging coverage, IPv6 rule coverage, hit
  evidence coverage. Skipped checks are listed with counts and
  reasons.

## Checks

| Rule | Default severity | Integrity (unwaivable) | Meaning |
|---|---|---|---|
| `schema-validation` | fail | yes | Strict schema violation: unknown/missing field, wrong type (booleans are not numbers), present-but-null where not nullable, invalid CIDR/port/timestamp, host bits set in a CIDR, or out-of-range value. |
| `empty-export` | fail | yes | Export has no rules; empty proves nothing. |
| `stale-export` | fail | yes | generated_at is older than the policy maximum export age. |
| `future-export` | fail | yes | generated_at is in the future beyond the policy tolerance. |
| `duplicate-id` | fail | yes | Duplicate rule id; the first copy is kept. |
| `dangling-reference` | fail | yes | A waiver references a rule_id that does not exist. |
| `policy-weakening` | fail | yes | Policy attempted to weaken a threshold past its hard floor/cap (or to allowlist a sensitive egress port / an over-broad DNS resolver); the effective value was clamped or the entry ignored. |
| `unknown-policy-field` | fail | yes | Embedded policy contains an unknown field. |
| `declared-summary-mismatch` | fail | yes | declared_summary disagrees with counts recomputed from the rules. |
| `any-any-allow` | fail | yes | Enabled allow with 0.0.0.0/0 or ::/0 on both source and destination (integrity in prod). |
| `shadowed-deny` | fail | yes | A deny rule can never match because earlier allows (one rule, or the union of several) fully cover it (integrity in prod). One finding per shadowed rule, naming the earliest coverer(s). |
| `invalid-waiver` | fail | yes | Waiver is expired, self-approved (Unicode-aware name folding incl. initials), filler-reasoned, over-long, or references an unknown rule/check. |
| `waiver-integrity-attempt` | fail | yes | A waiver attempted to waive an integrity finding; integrity findings are unwaivable. |
| `sensitive-port-public` | fail | no | Sensitive port (tcp or udp; icmp has no ports and is excluded) allowed to/from an untrusted CIDR (public, or CGNAT 100.64.0.0/10 which is not trusted-private); fail unless the total untrusted remote space is exactly one host (/32 or /128), which warns. |
| `management-plane-public` | fail | no | Management-plane port (SSH/RDP/WinRM/Docker/Kubernetes API/...) allowed to/from an untrusted CIDR (public or CGNAT); always fail, even for a single host (the exactly-one-host warn applies only to sensitive-port-public). |
| `broad-cidr-allow` | fail | no | Allow rule whose remote CIDR prefix is shorter than the policy minimum (overly broad) and which contains globally routable addresses, outside public web ports (tcp 80/443, udp 443); also fails when the union of the rule's remote CIDRs (however many, each individually at/above the floor) exceeds the largest single CIDR the floor allows, so packing many /8s (or v6 /16s) into one rule does not evade it. Fully non-global CIDRs (private/ULA/link-local/...) are exempt. |
| `broad-local-allow` | fail | no | Allow rule whose local-side CIDR (destination for ingress, source for egress) prefix is shorter than the policy minimum and contains globally routable addresses, or whose local-side CIDR union exceeds the single-rule floor; the local side must be scoped too (no web-port exemption). |
| `aggregate-exposure` | fail | no | Split-exposure aggregate: the union of remote (or local) CIDRs across enabled allows sharing direction/environment/protocol exceeds the single-rule breadth floor (including a single rule packing many at-floor CIDRs, and mixes where one rule already exceeds the floor without a per-rule broad finding), or 256+ single-host untrusted remotes on sensitive ports aggregate across ports and environments per direction; splitting one broad exposure across rules, ports, or environments does not evade the gate. |
| `all-ports-allow` | fail | no | Allow rule spanning all ports 0-65535 (or protocol any); fail when the remote side is public/broad, warn when private. |
| `protocol-any-allow` | warn | no | Enabled allow with protocol 'any'; fail when the remote side is public. |
| `broad-port-range` | warn | no | Allow port range wider than the policy maximum span. |
| `shadowed-rule` | warn | no | A rule can never match because earlier rules with a different action (one, or their union) fully cover it. One finding per shadowed rule. |
| `redundant-rule` | warn | no | A rule can never change the outcome because earlier rules with the same action (one, or their union) fully cover it. One finding per redundant rule. |
| `overlapping-conflict` | warn | no | A rule partially overlaps earlier different-action rules without being fully covered; the overlap is decided by order alone. One aggregated finding per later rule, with the overlap count. |
| `duplicate-rule` | fail | no | Two rules are identical in direction, action, protocol, CIDRs and ports (fail when both enabled, warn otherwise). |
| `duplicate-priority` | fail | no | Two enabled rules share a priority within the same direction and environment, so evaluation order is ambiguous. Disabled rules do not participate. |
| `duplicate-name` | warn | no | Two rules share a name within the same direction and environment. |
| `family-mismatch` | fail | no | Source and destination CIDRs share no address family, so the rule can never match real traffic. |
| `unused-rule` | warn | no | Enabled rule with no hits inside the policy unused window (hit_count 0 past the grace period, or last hit older than the window). |
| `hit-evidence-inconsistent` | warn | no | hit_count and last_hit_at contradict each other, or hit timestamps are implausible (future, before creation). |
| `expired-temporary-rule` | fail | no | Temporary rule past its expires_at is still enabled. |
| `temporary-without-expiry` | fail | no | Temporary rule has no expires_at. |
| `temporary-too-long` | fail | no | Temporary rule lifetime exceeds the policy maximum temporary duration. |
| `temporary-expiring-soon` | warn | no | Temporary rule expires inside the policy warning window. |
| `expiry-on-permanent-rule` | warn | no | Non-temporary rule carries an expires_at; clarify whether it is temporary. |
| `owner-missing` | fail | no | Enabled prod allow has no substantive owner (fail); enabled nonprod allow or enabled prod deny warns. Disabled rules are exempt. Placeholder values such as 'x', 'a b' (owner), '123' (ticket) or lorem-ipsum text count as missing. |
| `justification-missing` | fail | no | Enabled prod allow has no substantive justification (fail); enabled nonprod allow warns. Deny and disabled rules are exempt. Placeholder values (including lorem-ipsum text) count as missing. |
| `ticket-missing` | fail | no | Enabled prod allow has no substantive ticket_ref (fail); enabled nonprod allow warns. Deny and disabled rules are exempt. Placeholder values (including lorem-ipsum text) count as missing. |
| `logging-disabled-deny` | fail | no | Enabled deny rule has logging disabled (fail in prod, warn otherwise). |
| `logging-disabled-sensitive` | fail | no | Enabled tcp/udp allow touching sensitive ports has logging disabled (icmp has no ports and is excluded). |
| `ipv6-parity-gap` | warn | no | Within a direction/environment that publicly exposes services on both families, a service exposed on one family has no equivalent public rule on the other; the forgotten family is a classic blind spot. A merely private rule on the other family does not trigger parity. |
| `egress-nonstandard-port` | warn | no | Egress tcp/udp allow to an untrusted CIDR (public, or CGNAT 100.64.0.0/10) on a port outside the standard egress set (fail in prod when the port is sensitive; icmp excluded). |
| `dns-egress-broad` | warn | no | Egress on port 53 to an untrusted (public or CGNAT) destination that is not a declared resolver, including a single undeclared host; a DNS-tunneling path (fail for 0.0.0.0/0 or ::/0). |
| `disabled-rule-lingering` | warn | no | Disabled rule older than the policy lingering window; delete it or re-enable it deliberately. |
| `unused-waiver` | warn | no | A valid waiver matched no finding. |

Severity can be raised/lowered per instance as documented above
(e.g. `any-any-allow` and `shadowed-deny` are integrity only in prod;
`sensitive-port-public` warns only for exactly one untrusted host).

## Policy

Embedded `policy` in the export and/or `--policy` file (external wins
per field). Unknown embedded fields fail; unknown external fields are
exit 2 and are never echoed. Every numeric threshold has a hard bound
the export cannot weaken: attempted weakening is a `policy-weakening`
integrity finding, the effective value is clamped, and both attempted
and effective values are bound into the fingerprint. Stricter values
are accepted.

| Field | Default | Hard bound |
|---|---|---|
| `max_export_age_days` | 7 | hard cap 30 |
| `future_tolerance_hours` | 1 | hard cap 24 |
| `unused_rule_days` | 90 | hard cap 180 |
| `unused_grace_days` | 30 | hard cap 90 |
| `disabled_lingering_days` | 90 | hard cap 365 |
| `temporary_max_days` | 90 | hard cap 180 |
| `expiry_warn_days` | 7 | hard floor 1 |
| `min_prefix_v4` | 8 | hard floor 8 |
| `min_prefix_v6` | 16 | hard floor 16 |
| `max_port_span` | 1024 | hard cap 8192 |
| `waiver_max_days` | 180 | hard cap 365 |

List fields (additive only):

- `extra_sensitive_ports`: ports added to the built-in sensitive set.
  The built-in list can never shrink.
- `extra_allowed_egress_ports`: ports added to the standard egress
  set. Sensitive/management ports are refused with a
  `policy-weakening` finding — they can never become standard egress.
- `dns_resolver_cidrs`: declared resolvers for the DNS-egress check.
  Each must be a specific host/range (prefix >= /24 v4, >= /64 v6);
  broader entries (e.g. `0.0.0.0/0`) are refused as weakening.

Attempted values are rendered in the report only in their valid
shape (numbers, integer ports, canonical valid resolver CIDRs);
every other shape — a string in a port list, a list where a number
belongs, a nested dict/list — is type-tagged (`<str>`, `<list>`,
`<dict>`), so no raw exporter string appears through
`policy.attempted` in any output format, masked or not, and list
rendering is capped at the schema maxima. Every string inside an
attempted policy value is additionally registered as sensitive, so
finding messages quoting a raw policy entry are scrubbed when
masked.

Cross-field: `unused_grace_days <= unused_rule_days` and
`expiry_warn_days <= temporary_max_days`, clamped with a finding.
`min_prefix_v4`, `min_prefix_v6` and `max_port_span` must be integers:
a fractional value (e.g. `min_prefix_v4: 8.9`) is rejected — embedded
as a `schema-validation` finding with the default used, in a
`--policy` file as exit 2 — never silently truncated. Day/hour
windows may be fractional.

## Waivers

A waiver is valid only when: the check and rule exist (dangling
`rule_id` is `dangling-reference`); approver and requester are
different people under Unicode-aware folding (accents stripped,
token-order-insensitive, single-letter initials match full names, a
bare given name or surname matches the fuller name, email identities
contribute only their local part, and titles/suffixes are stripped —
`Lee, Sam`, `S. Lee`, `Sam`, `Lee`, `sam.lee@corp.example`,
`Dr Sam Lee` and `Sam Lee Jr` are all `Sam Lee`; distinct full given
names never merge — Ann is not Anna — and nicknames/diminutives such
as Samuel/Sam are a documented limitation and are not folded;
matching is polynomial bipartite matching (Hopcroft-Karp) at every
name length, never backtracking, so repeated-initial near-miss
names (`a a a ...` vs `a a a ... b`) cannot hang the gate and a
9-token initials-plus-reorder identity (`Lee A B C D E F G H` vs
`Ann Beth Cara Dana Erin Fay Gia Hope Lee`) is still one person;
approver/requester names over 200 characters or 16 tokens exceed
the plausibility cap and make the waiver invalid); the
reason is substantive (at least 12 characters, not filler such as
"ok" / "business reason", not lorem-ipsum/placeholder text such as
"Lorem ipsum dolor sit amet", not one repeated word, not a repeated
phrase such as "business reason business reason", and not built only
from filler vocabulary such as "approved approved approved ok"); `approved_at` is not in the future and
`expires_at` is in the future with duration at most `waiver_max_days`.
Invalid waivers are integrity findings and waive nothing. A valid
waiver waives matching findings for its rule+check only; integrity
findings refuse with `waiver-integrity-attempt`. Waived findings never
yield a clean PASS, and a valid waiver matching nothing warns as
`unused-waiver`.

## Hostile input (exit 2, clean error)

Invalid JSON, duplicate object keys, `NaN`/`Infinity` (including
`1e999`), float exponents beyond +/-400 or over-long float
coefficients (`1e-999999` is tiny in magnitude but would expand to
~1M characters in fixed-point rendering; Decimal rendering is
additionally bounded to scientific notation outside a sane window,
so fingerprinting such values cannot amplify output either),
nesting over 100 levels, lone surrogates, invalid UTF-8,
input over 5 MB, plausibility caps (2000 rules — pairwise shadow
analysis stays tractable — 64 CIDRs per side, 64 port ranges, 1000
waivers, hit counts over 10^15, integer magnitudes over 18 digits,
over-long strings), a malformed `--policy` file, missing/naive
`generated_at`, and naive `--now` are exit 2 with a clean error,
never a traceback. Schema problems inside an otherwise parseable
export are findings (exit 1), not input errors: the gate fails closed
with a verdict instead of refusing to judge. That includes
unhashable JSON values (lists/dicts) in enum or any other rule,
waiver, policy, or summary field: enum membership is only tested on
strings, so such values are schema FAILs, not `TypeError`s.

## Masked report

`--masked` pseudonymizes rule ids, names, owners, justifications,
ticket refs, waiver people and unknown field names as `redacted-N`
(including dotted/repr-escaped forms inside messages), and reduces
every CIDR to its family+prefix-length class (`cidr-v4-prefix-24`,
`cidr-v6-prefix-64`). Every textual form is registered — the raw
export string, the canonical `str(net)` form the report itself prints,
and case variants — so expanded or uppercase IPv6 input
(`2001:4860:0000:.../32`, `FD00::/16`) does not leak its canonical
form, and invalid CIDRs (including invalid `dns_resolver_cidrs`
entries) leak neither the raw string nor the corrected network named
in the error. Attempted-policy values are type-tagged (see Policy),
so a string planted in any policy field shape — a port list, a
numeric field given a list, a nested dict — never appears in a
masked report in JSON, text or Markdown. Structural keys and
protected values (verdict,
check ids, severities, direction/action/protocol/environment,
timestamps, n/N ratios) are never rewritten, even when a rule id
equals a structural word such as `verdict`. The masked fingerprint is
salted per run so masked reports cannot be correlated by hash.

## Fingerprint

SHA-256 over a canonical, type-tagged JSON form (int and float stay
distinct) of the export with `generated_at` excluded, rules sorted by
id, CIDR/port/waiver/policy lists sorted, plus the effective and
attempted policy. CIDR spellings are canonicalized first, so
`2001:db8::/32` and its expanded/uppercase forms fingerprint
identically (invalid CIDR strings are kept verbatim as distinct
broken evidence). Reordering rules or lists does not change it;
changing any rule, or attempting a policy weakening that clamps to the
same effective value, does. The `fingerprint` subcommand requires the
minimal export shape (timezone-aware `generated_at` and a `rules`
list); fingerprinting `{}` is exit 2, not a hash of nothing.
