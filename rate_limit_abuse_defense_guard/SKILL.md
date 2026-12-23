---
name: rate-limit-abuse-defense-guard
description: Gate API rate-limit and abuse-defense configuration offline over a normalized JSON export of endpoints, limit rules and enforcement evidence — recomputing effective sustained rates per sensitivity, absolute burst caps per sensitivity, universal (non-tier) coverage so tier-only rules never cover unauthenticated traffic, sensitivity-vs-path keyword integrity so relabeling login/admin/payment/export as write/public fails, cross-endpoint aggregate auth/reset/OTP budgets so channel rotation cannot multiply guessing or issuance, allowlist identity/CIDR-union aggregation, fixed-window boundary bursts, brute-force attempts/day per account and per IP (lockout-capped), OTP guessing probability per code and per day with expiry cap and a short-code warning under 6 digits, resend-invalidation evidence and concurrently-valid-code multiplication, password-reset email-bombing rates, scraping/export records/day/identity, cost-weighted quota exhaustion and the per-instance-local-counter replica multiplier (effective limit = limit x replicas) instead of trusting declared aggregates (summary mismatch is unwaivable integrity) — with per-account plus per-IP keying requirements on auth/password-reset/OTP (pair keying caps neither dimension), spoofable client-IP header detection (untrusted X-Forwarded-For/X-Real-IP/CF-Connecting-IP/X-Original-Forwarded-For/X-Forwarded/X-Azure-ClientIP/Fastly-Client-IP/True-Client-IP/custom headers are integrity, incl. any declared header under direct_peer with no trusted proxies), trusted-proxy and IPv6-prefix and shared-NAT identity quality, counter-store atomicity/TTL/consistency and fail-open-on-sensitive integrity, lockout/backoff/CAPTCHA-after-failures/MFA step-up/credential-stuffing/breached-password/enumeration-safety controls, 429 behavior (status misuse, Retry-After consistency, RateLimit headers, error-body leakage), monotonic capped quota tiers with free-tier and global ceilings, allowlist/bypass abuse (wildcard incl. unspecified-address 0.0.0.0/:: identities and auth-bypass integrity, expiry, broad CIDRs, named-individual owner and independent approver), bot challenge/fingerprinting, observability with named owner/runbook/retention, enforcement evidence freshness (shadow/log-only never counts as enforcement, zero observed 429s questioned), missing evidence sections failing closed, strict schema (unknown fields, present-but-null, booleans-as-numbers, duplicate ids/routes/JSON keys, dangling references, non-canonical enum evasions normalized then failed, plausibility caps, non-finite/hostile magnitudes as clean exit 2, stale/future/empty exports never clean-PASS), policy hard floors the export cannot weaken, audited expiring waivers scoped rule+subject with Unicode-aware self-approval folding incl. initials/homoglyphs/nicknames and filler-reason rejection that never yield a clean PASS and never waive integrity findings, a structurally masked shareable report (ids/paths/owners/allowlist identities pseudonymized incl. dotted forms, structural keys uncorrupted, fingerprint replaced), a canonical order-insensitive fingerprint binding effective plus attempted policy, honest n/N coverage denominators with skipped-check accounting, and a remediation plan ordered by severity then blast radius. Offline, read-only, no API keys, no network, no live probing.
version: 1.1.1
---

# Rate Limit & Abuse Defense Guard

Use this skill to audit an API's rate-limit / abuse-defense posture
from a normalized JSON export (schema in `docs/protocol.md`):
endpoints with sensitivity classes, limit rules (algorithm, limit,
window, burst, keying identity, cost weight, mode), counter store,
client-identity handling, auth controls, 429 behavior, quota tiers,
allowlist/bypass entries, bot defense, observability and enforcement
evidence. It recomputes the effective math from the raw rules —
sustained rates, brute-force attempts/day per account and per IP,
OTP guessing probability, reset email-bombing, scraping throughput,
quota burn, replica multiplier — cross-checks the declared summary,
and decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.

## When to use

- Gating a rate-limit/abuse-defense config change in CI before deploy.
- Reviewing whether login/reset/OTP/payment/admin endpoints are
  actually protected against credential stuffing, password spraying,
  OTP guessing, email bombing and scraping.
- Auditing a gateway/WAF/limiter export after an abuse incident, or
  before exposing a new public API surface.
- Checking that allowlist bypasses, quota tiers and fail-open behavior
  have not quietly nullified the limits.

## The hard gate: what is never done

- **No live probing, ever.** This is a configuration/evidence audit.
  It never sends traffic, never tries credentials, never touches the
  network, and needs no API keys. A PASS means the exported
  configuration and evidence satisfy policy — not that a running
  system enforces them. Pair it with real enforcement tests (the
  export must carry that evidence; stale/absent evidence fails).
- **No secrets in the export.** Configuration and evidence metadata
  only: never API keys, tokens, passwords, or allowlisted credentials.
  Allowlist entries name identities, they do not carry secrets.
- **Fail closed.** Missing/null evidence sections, an empty endpoint
  surface, stale/future exports, shadow/log-only rules presented as
  enforcement, and undeclared OTP controls can never produce a clean
  PASS. Absent evidence is a finding, not a pass.
- **Integrity findings cannot be waived**: declared-summary mismatch,
  spoofable client-IP identity, fail-open on auth/payment/admin,
  missing per-account limits on auth-family endpoints, wildcard or
  auth-bypassing allowlist entries, missing counter store, stale/
  future/empty exports, and policy hard-floor weakening.

## Workflow

1. Export the normalized JSON (start from
   `templates/export-template.json`; field semantics in
   `docs/protocol.md`). Pin policy with `--policy`
   (`templates/policy-template.json`); an embedded policy is
   exporter-controlled, and fields absent from the policy file merge
   in from the embedded one — pin `"waivers": []` explicitly.
2. Run the gate:
   `python3 scripts/rate_limit_guard.py check export.json --policy policy.json`
   (exit 0 = PASS family, 1 = FAIL, 2 = input error).
3. Read findings with recomputed numbers (attempts/day, guessing
   probability, records/day, replica multiplier), coverage
   denominators (enforced-rule coverage, auth fully keyed, evidence
   sections) and skipped checks — a skipped check is never a pass.
4. Fix in remediation-plan order (severity, then blast radius), or
   record an audited waiver: known rule, scoped `subject_id`,
   substantive reason, requester and a distinct named-individual
   approver (never the subject owner; for section/tier/unscoped
   waivers that owner is the observability owner, so the approver
   must differ from the observability owner), expiry within policy. Waived
   findings yield PASS_WITH_WAIVERS, never a clean PASS.
5. Share `--masked --format json` externally: ids, paths, owners and
   allowlist identities are pseudonymized with a per-report salt and
   the fingerprint is replaced. Use `fingerprint` to bind a reviewed
   export+policy in CI, and `explain <rule>` / `explain all` for the
   rule catalog.

## Input schema summary

Top level: `generated_at`, `source_system`, `environment`,
`endpoints[]`, `rules[]`, `counter_store`, `identity`,
`auth_controls`, `response_behavior`, `quota_tiers[]`,
`global_limits`, `allowlist[]`, `bot_defense`, `observability`,
`enforcement_evidence`, `declared_summary`, `policy`. Unknown fields
anywhere fail schema; present-but-null is allowed only for documented
nullable fields; booleans are not numbers; duplicate ids/routes/JSON
keys and dangling references fail; non-canonical enum spellings
(`FAIL_OPEN`, `IP+User`, sensitivity alias `login`) are normalized for
checking so evasion gains nothing, and still fail schema. Full field
tables, caps, math definitions, policy bounds and waiver rules are in
`docs/protocol.md`.

## Verdicts and exit codes

| Exit | Meaning |
|---|---|
| 0 | `PASS`, `PASS_WITH_WARNINGS`, or `PASS_WITH_WAIVERS` |
| 1 | `FAIL` (any unwaived error) |
| 2 | Input/usage error (never a traceback) |

Verdict precedence: unwaived error → FAIL; else any waived finding →
PASS_WITH_WAIVERS; else unwaived warning → PASS_WITH_WARNINGS; else
PASS. Examples are dated 2026-12-20; evaluate them with
`--now 2026-12-20T12:00:00Z` (freshness/ages use evaluation time, so an
old export correctly goes stale). See `examples/walkthrough.md`.

## Limits and honesty

- Config audit only: it cannot see rules the exporter omitted,
  in-code limiters, WAF rules outside the export, or whether counters
  really increment. Coverage denominators and skipped checks state
  exactly what was and was not evaluated.
- Math assumes rules compose as independent caps (effective daily =
  minimum across layered rules per keying dimension) and that
  per-instance local counters multiply limits by replica count.
  Tier-scoped rules are additional caps; scraping math uses the
  strongest non-tier rule.
- Owner/approver checks verify a named individual is recorded and
  approval is independent; they cannot verify the person exists.
  Nickname folding is fail-closed (Bobby=Robert, Peggy=Margaret,
  Al=Alice, hyphenated surname extension Maya Rosen=Maya Rosen-Levi;
  Ann≠Anna) and placeholder owners (John Doe, Foo Bar, Aaa Bbb,
  Lorem Ipsum) are rejected.
- Coverage means universal coverage: a tier-scoped rule covers only
  its tier, so tier-only auth/payment/export coverage fails; on an
  authenticated endpoint, rules covering every tier count (weakest
  tier binds). A `health` sensitivity exists only for real
  health/readiness/liveness paths with no PII/cost/records and needs
  no rule; claiming it on a real route fails integrity.
- Legitimate-but-unusual postures have documented escape hatches
  inside the hard floors (pin them in `--policy`, never by relabeling
  sensitivity): a public catalog at 100 req/s/IP raises
  `max_sustained_rps.public` (hard max 200) and
  `max_scraping_records_per_day` (hard max 100M); shared-NAT login
  raises `max_login_attempts_per_day_per_ip` (hard max 20,000) plus
  `max_sustained_rps.auth`, keeping per-account keying; a single-record
  export or a day-long quota window uses a scoped, expiring,
  independently approved waiver. See `docs/protocol.md`.
