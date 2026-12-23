# Rate Limit & Abuse Defense Guard — Protocol

Offline gate over a normalized JSON export of API rate-limit /
abuse-defense configuration plus enforcement evidence. Read-only,
stdlib-only, no network, no API keys, no live probing. A PASS means
the exported configuration and evidence satisfy policy — not that a
running system enforces them.

## Exit codes and verdicts

| Exit | Meaning |
|---|---|
| 0 | `PASS`, `PASS_WITH_WARNINGS`, or `PASS_WITH_WAIVERS` |
| 1 | `FAIL` (any unwaived error) |
| 2 | Input/usage error (never a traceback) |

Verdict precedence: unwaived error → `FAIL`; else any waived finding →
`PASS_WITH_WAIVERS`; else unwaived warning → `PASS_WITH_WARNINGS`;
else `PASS`. Waived findings never yield a clean PASS. Input errors
(exit 2): invalid JSON, duplicate object keys, NaN/Infinity constants
or overflow floats (`1e999`), integers over 19 digits, nesting over
100 levels, lone surrogates, invalid UTF-8, input over 5 MB, naive
`--now`, unreadable files, non-object export/policy.

Evaluation time is `--now` (default: current time). Freshness and
evidence ages are computed against evaluation time, so re-running an
old export correctly reports it stale. Examples and the export
template are dated 2026-12-20 and are evaluated with
`--now 2026-12-20T12:00:00Z` in the docs/tests. The export template
(`templates/export-template.json`) mirrors the healthy example
(`examples/healthy.json`) exactly — same surface, same values — so
starting from either gives the same clean PASS; replace every value
with your real configuration before gating.

## Export schema

Unknown fields anywhere are `schema-validation` FAIL findings.
Present-but-null is allowed only for the named nullable fields (marked
`?` below). Booleans are not numbers. Non-canonical enum spellings
(`FAIL_OPEN`, ` ip `, `IP+User`, sensitivity alias `login`) are
normalized for checking so evasion gains nothing, and still fail
schema. Caps: 10,000 endpoints/rules/tiers/allowlist entries,
512-char strings, rule `limit` in [1, 10,000,000], `window_seconds`
in [1, 2,592,000], `burst_limit` in [1, 100,000,000], `cost_weight`
in (0, 1000], `records_per_response` in [0, 1,000,000],
`replica_count` in [1, 100,000]. Duplicate ids, duplicate
method+path routes and dangling references fail. Routes are compared
in canonical form (query/fragment stripped, percent-decoded,
NFKC+casefolded, duplicate slashes collapsed, dot segments resolved),
so `/V1/AUTH/LOGIN`, `//v1/auth//login`, `/v1/auth/%6cogin` and
`/v1/auth/login?x=1` are the same route as `/v1/auth/login`.

### Top level

| Field | Type | Notes |
|---|---|---|
| `generated_at` | datetime with offset | required; stale/future checked (integrity) |
| `source_system` | string | exporter provenance; masked in shareable reports |
| `environment` | `prod\|staging\|dev\|test` | non-prod warns |
| `endpoints` | list | the API surface; empty is integrity FAIL |
| `rules` | list | limit rules |
| `counter_store` | object or null | null/absent = missing evidence, fails closed |
| `identity` | object or null | client-IP identity quality |
| `auth_controls` | object or null | lockout/OTP/reset controls |
| `response_behavior` | object or null | 429 behavior |
| `quota_tiers` | list | per-plan quotas; empty warns |
| `global_limits` | object or null | global ceiling |
| `allowlist` | list | bypass entries |
| `bot_defense` | object or null | challenge/fingerprinting |
| `observability` | object or null | metrics/alerts/owner/runbook |
| `enforcement_evidence` | object or null | test evidence |
| `declared_summary` | object or null | cross-checked, never trusted |
| `policy` | object | embedded policy (prefer pinning with `--policy`) |

### `endpoints[]`

`endpoint_id` (unique), `method` (canonical uppercase HTTP method),
`path` (starts with `/`), `sensitivity`
(`public|read|search|write|auth|password_reset|otp|payment|admin|export|webhook|health`;
aliases `login/signin/signup/registration→auth`,
`reset/forgot_password→password_reset`, `mfa/totp/verification→otp`,
`billing/checkout→payment`, `download/data_export→export` are
recognized for checking but fail canonical-form schema),
`auth_required` (bool), `owner` (named individual required on
sensitive endpoints; placeholder/team owners fail), 
`records_per_response` (int), `contains_pii` (bool), `expensive`
(bool). Sensitive = auth, password_reset, otp, payment, admin, export.
Admin/payment/export with `auth_required: false` fail. Declared
sensitivity is cross-checked against normalized path/endpoint-id
keywords (`login|auth|admin|payment|billing|checkout|export|download|
otp|reset|password|token|search|webhook|health|...`): a path carrying
such a keyword must be declared with a compatible sensitivity, else
`sensitivity-path-mismatch` (integrity) — relabeling `/v1/auth/login`
as `write`/`public` fails however the summary is fixed. Auth-level
keywords include `passcode` and `magic-link`/`magic_link` (compatible:
auth/password_reset/otp); `internal` and `manage` are admin-level
(compatible: admin/export, like `admin` itself), so
`/v1/internal/users` or `/v1/manage/users` declared `public` fails.
`records_per_response: 0` on export/search/admin, and near-zero
(<10) on export, is `records-per-response-implausible` (error): the
declaration would hide scraping throughput from the math. `health`
is valid only on a real health/readiness/liveness path with no
PII, not expensive, at most 1 record/response; a valid health
endpoint needs no rule and is excluded from the coverage denominator.
Claiming `health` on any other route fails integrity.

### `rules[]`

`rule_id` (unique), `endpoint_id` (must exist), `algorithm`
(`fixed_window|sliding_window|token_bucket|leaky_bucket|gcra`),
`limit`, `window_seconds`, `burst_limit?`, `keying`
(`ip|account|user|api_key|ip_and_account|ip_and_user|device|fingerprint|tenant|global|none`),
`cost_weight`, `mode` (`enforce|shadow|log_only|disabled`),
`tier_id?` (must exist when present). Shadow/log-only/disabled rules
never count as enforcement. **Coverage is universal coverage**: a
tier-scoped rule covers only its tier. An endpoint/dimension counts
as covered only via a non-tier rule, or — on an authenticated
endpoint — via tier rules covering *every* tier (weakest tier binds
the math). Tier-only coverage on auth/payment/export (or anywhere
unauthenticated: that traffic has no tier) is `tier-only-coverage`
plus `endpoint-without-enforced-rule`, and the coverage denominators
reflect it. Auth-family endpoints (auth, password_reset, otp)
require a universal enforced per-account rule (account/user keying;
missing = integrity) **and** a universal enforced per-IP rule;
`ip_and_account` pair keying satisfies neither dimension alone.
`user`/`api_key`/`tenant` keying on an unauthenticated endpoint
fails (that identity is absent/spoofable). `none`/`global` keying
fails on sensitive/write endpoints.

### Sections

- `counter_store`: `mode`
  (`shared_redis|shared_database|shared_memcached|global_edge|per_instance_local|in_memory_single|none`),
  `replica_count`, `atomic`, `ttl_seconds?`, `fail_mode`
  (`fail_closed|fail_open|fail_open_with_local_fallback`),
  `consistency` (`strong|eventual|none`). Mode `none` is integrity.
  Fail-open with auth/password_reset/otp/payment/admin endpoints is
  integrity. `fail_open_with_local_fallback` on a sensitive surface
  errors unless `local_fallback_strict: true` is declared (then it
  warns). Eventual/none counter consistency errors when sensitive
  endpoints exist.
- `identity`: `ip_source`
  (`direct_peer|trusted_proxy_chain|cf_connecting_ip_verified|x_forwarded_for_untrusted|x_real_ip_untrusted|custom_header_untrusted`),
  `trusted_proxy_count`, `trusted_proxies_configured`, `header_name?`,
  `ipv6_prefix_bits`, `shared_ip_considered`.
  `trusted_proxy_count` is the number of trusted reverse-proxy hops
  in front of the origin whose forwarded client-IP entries are
  believed/stripped when parsing the chain (0 = no trusted proxy
  hops; it is a hop count, not a replica or allowlist-entry count).
  It must be > 0 with `trusted_proxies_configured: true` for
  `trusted_proxy_chain` and `cf_connecting_ip_verified`, and 0 for
  `direct_peer` (a positive count there warns `proxy-ip-collapse`:
  per-IP limits would key on proxy addresses). Untrusted spoofable
  sources — or a spoofable header (`X-Forwarded-For`, `X-Real-IP`,
  `X-Client-IP`, `True-Client-IP`, `Forwarded`, `CF-Connecting-IP`,
  `X-Original-Forwarded-For`, `X-Forwarded`, `X-Azure-ClientIP`,
  `Fastly-Client-IP`) without a verified chain — are integrity
  (`spoofable-client-ip`); `CF-Connecting-IP` is exempt only under
  the verified `cf_connecting_ip_verified` source. Any declared
  `header_name` alongside `ip_source: direct_peer` with
  `trusted_proxies_configured: false` and `trusted_proxy_count: 0`
  is likewise `spoofable-client-ip` integrity, whatever the header
  is called: a read header with no trusted proxies is untrusted,
  and the contradictory direct-peer claim does not clear it. Contradictory identity evidence is
  `identity-evidence-inconsistent` (error): e.g.
  `cf_connecting_ip_verified` with `header_name: X-Forwarded-For`
  and/or unconfigured trusted proxies. IPv6 keying narrower than /64
  warns (/128 on a sensitive surface errors); broader than /48 warns.
- `auth_controls`: `lockout_enabled`, `lockout_threshold?`,
  `lockout_minutes?`, `progressive_backoff`, `captcha_after_failures?`
  (expected ≤5), `mfa_step_up`, `credential_stuffing_defense`,
  `breached_password_screening`, `enumeration_safe_responses`,
  `password_reset_token_expiry_minutes?` (expected ≤60),
  `otp_digits?` (fewer than 6 digits warns `otp-short-code` when OTP
  endpoints exist, even if the guessing-probability caps pass),
  `otp_expiry_minutes?` (policy-capped, default ≤15),
  `otp_max_attempts?`, `otp_resend_cooldown_seconds?` (expected ≥30),
  `otp_resend_invalidates_previous` (must be `true` when OTP
  endpoints exist; absent/false fails closed),
  `account_recovery_rate_limited`. `captcha_after_failures: 0` is an
  implausible-evidence warning (usually a disabled encoding). Checked when auth-family endpoints
  exist; an OTP endpoint with undeclared digits/expiry/attempts fails
  closed and the guessing math is recorded as skipped.
- `response_behavior`: `status_code` (must be 429; 200 is integrity),
  `retry_after_header`, `retry_after_seconds?` (0 errors; beyond the
  longest enforced window warns/errors; ≥12h is implausible-evidence
  error, >1h warns), `ratelimit_headers`,
  `headers_on_success`, `error_body_detail`
  (`minimal|verbose|verbose_internal|stack_trace`).
- `quota_tiers[]`: `tier_id`, `name`, `rank`, `requests_per_day?`
  (null = unlimited: error on free/lowest **and** top/enterprise
  tiers, warning on a middle tier; free tier above policy errors),
  `cost_units_per_day?`. Tiers must be monotonic by rank in both
  requests and cost; duplicate ranks fail.
- `global_limits`: `requests_per_second?`, `cost_units_per_second?`;
  both null = no ceiling (error with sensitive endpoints); above the
  policy maximum errors — a ceiling that can never bind (e.g. 1e9
  req/s) is not a ceiling.
- `allowlist[]`: `entry_id`, `identity_type`
  (`ip|cidr|api_key|user|service|wildcard`), `identity_ref`,
  `scope_endpoint_ids` (endpoint ids; `*` is integrity, empty scope
  errors), `owner` (named individual), `approved_by?` (named
  individual distinct from owner), `expires_at?` (required in effect:
  null errors, past warns, beyond policy errors), `bypass_auth`
  (true is integrity), `reason` (substantive). Wildcard identity
  (`*`, `0.0.0.0/0`, `::/0`, `all`) is integrity, and so is the
  unspecified address as an `ip`/`cidr` identity (`0.0.0.0`, `::`,
  any spelling, or `0.0.0.0/32`/`::/128`): it names no real host
  and is wildcard-class even scoped to one non-sensitive endpoint. Broad CIDRs are
  judged by scope: auth-family scope errors below IPv4 /24 (warns
  below /28), sensitive scope errors below /20, other scope errors
  at /12 and broader; IPv6 analogously (/56, /48, /32). Scope
  covering every endpoint, ≥3 sensitive, or ≥3 auth-family endpoints
  errors. Aggregation is checked both ways: one identity split
  across many single-endpoint entries whose scopes union broadly is
  `allowlist-aggregate-scope`, and CIDR entries scoped to one
  endpoint are unioned (eight /19s = a /16) before judging breadth.
- `bot_defense`: `challenge_enabled`, `challenge_type`
  (`none|captcha|proof_of_work|managed_challenge|behavioral`),
  `fingerprinting_enabled`, `bot_score_threshold?` in (0,1]
  (extremes ≥0.99/≤0.05 are implausible; 1.0/0.01 error),
  `verified_bot_handling`
  (`allow_verified|rate_limited|block_all|allow_all`). No challenge
  on a public auth/reset/OTP surface errors.
- `observability`: `metrics_enabled`, `alert_on_429_spike`,
  `alert_threshold_429_per_minute?` (a threshold above the global
  ceiling per minute can never fire: implausible-evidence error),
  `dashboard`, `owner` (named individual), `runbook_url?` (must be
  http(s); `javascript:`/schemeless errors), `log_retention_days?`.
- `enforcement_evidence`: `last_tested_at?`, `test_type`
  (`load|integration|manual|none`), `observed_429_30d`,
  `declared_enforced`, `last_incident_review_at?`. Never tested
  errors; stale beyond policy errors (warning past 75% of the
  interval); manual-only warns; zero observed 429s on a public
  surface warns. `last_incident_review_at` undeclared warns, >1 year
  warns, >2 years or future errors (implausible evidence).

### `declared_summary`

Optional fields, each cross-checked when present: `total_endpoints`,
`total_rules`, `enforced_rules`, `shadow_rules`,
`sensitive_endpoints`, `endpoints_without_enforced_rules`,
`allowlist_entries`, `quota_tiers`. Any mismatch is unwaivable
integrity. Absent/null/partial summary warns and is recorded as a
skipped check with its denominator.

## Recomputed math

- Replica multiplier: `per_instance_local`/`in_memory_single` counters
  with `replica_count > 1` multiply every effective limit by the
  replica count. All math below already includes it.
- Sustained rate: `limit / window_seconds x multiplier` per identity,
  vs the per-sensitivity `max_sustained_rps` cap (enforced rules).
- Burst multiplier: `burst_limit / limit` vs policy. Fixed-window
  rules on sensitive endpoints additionally allow a 2x boundary burst
  (error on auth/otp, warning otherwise).
- Absolute burst: what one identity may fire instantly —
  `burst_limit` (or `limit` itself when burst is undeclared, x2 for
  fixed windows, x replica multiplier) vs the per-sensitivity
  `max_burst_per_identity` cap (defaults: auth 1000, reset/OTP/export
  100, payment/admin 500, search/read/write 1000, public/webhook/
  health 10000). A `limit=43200, window=86400, burst=43200` payment
  rule therefore fails although its sustained rate is legal, and an
  exactly-86400s sensitive window with no shorter universal layer
  warns (`window-too-long-sensitive`; beyond
  `max_sensitive_window_seconds`, default/hard-max 86400, with no
  shorter layer it errors).
- Daily cap per keying dimension: minimum of
  `limit x 86400 / window_seconds x multiplier` across enforced rules
  keyed on that dimension (layered short+daily windows compose as
  independent caps).
- Login attempts/day/account: universal daily account cap, further
  bounded by the lockout cap
  `lockout_threshold x 1440 / lockout_minutes` when lockout is
  configured. Per-IP likewise from IP-keyed rules.
- **Cross-endpoint aggregation**: per-account and per-IP daily caps
  are summed across *all* auth endpoints and compared to the same
  policy totals (`aggregate-auth-rate`); 21 login channels at
  50/day/account each are 1,050/day, not 21 compliant endpoints.
  Lockout is not credited across endpoints (per-channel counters are
  the fail-closed assumption). Reset issuance is likewise summed
  across reset endpoints (`aggregate-issuance-rate`), and OTP codes/
  day plus daily guessing probability are summed across OTP
  endpoints (`max_otp_codes_per_day_per_account`, default 50).
- Password-reset emails/day: daily account/IP caps on reset endpoints.
- OTP guessing: expiry is policy-capped (`max_otp_expiry_minutes`,
  default 15, hard max 30). Concurrently valid codes = 1 when
  `otp_resend_invalidates_previous: true`, else
  `ceil(expiry_seconds / resend_cooldown)`; attempts within expiry =
  `min(otp_max_attempts x concurrent_codes, min over universal
  account rules of limit x ceil(expiry/window) x multiplier)`;
  per-code probability = attempts / 10^digits. Codes/day =
  `min(86400 / resend_cooldown, daily account cap)` (unbounded when
  cooldown is 0/absent and no account cap); daily probability =
  `otp_max_attempts x codes/day / 10^digits`, capped at 1.
- Scraping/export throughput: universal daily cap (weakest tier when
  tier-complete) x `records_per_response`, vs policy records/day.
  Tier-scoped rules alone never establish throughput coverage.
- Quota exhaustion: for each tier with a cost cap, minutes to exhaust
  at the highest-cost enforced rule's sustained burn
  (`cost_weight x sustained_rps x 60` cost units/minute).

## Policy and hard floors

Merge order: defaults ← embedded `policy` ← `--policy` file
(per-field; `max_sustained_rps` and `max_burst_per_identity` merge
per sensitivity; `waivers`
replace wholesale when present — pin `"waivers": []` to override
embedded waivers). Unknown policy fields/sensitivities are rejected
(`policy-validation`; the name is withheld in masked reports).
Every scalar has hard bounds; a value outside them is clamped and
fails as unwaivable `policy-hard-floor` — in both directions, so a
typo cannot silently change the gate. `require_retry_after` and
`require_ratelimit_headers` cannot be set false. Defaults and bounds
are in `templates/policy-template.json` and `SCALAR_POLICY` /
`SUSTAINED_POLICY` in the script; e.g. login ≤500 attempts/day/account
(hard max 2000), ≤2000/day/IP (hard max 20000), reset ≤10/day/account,
OTP ≤5 attempts/code, per-code guessing ≤0.1% (hard max 1%), daily
≤1% (hard max 10%), OTP expiry ≤15min (hard max 30), OTP codes
≤50/day/account, burst ≤3x (hard max 10x) plus absolute burst caps
per sensitivity, sensitive windows ≤86400s (hard max), sustained caps
from 0.01 rps (password_reset/otp) to 20 rps (public) and 100 rps
(health).

### Legitimate-but-unusual postures (escape hatches)

Raise the pinned `--policy` value inside its hard floor, or record a
scoped expiring waiver — never relabel sensitivity or split entries:

- Public catalog at 100 req/s/IP: `max_sustained_rps.public: 100`
  (hard max 200) and `max_scraping_records_per_day` up to the 100M
  hard max, sized to the real records/response.
- Shared-NAT / carrier-grade egress on login: keep per-account
  keying and raise `max_login_attempts_per_day_per_ip` (hard max
  20,000) plus `max_sustained_rps.auth`; declare
  `shared_ip_considered: true`.
- Health probes: sensitivity `health` on the real
  `/healthz`-style path needs no rule (see endpoints above).
- Single-record export, day-long quota windows, always-on CAPTCHA:
  scoped waiver with evidence, or a shorter layered rule.

## Waivers

`policy.waivers[]`: `rule`, `subject_id` (endpoint/rule/tier/
allowlist/section id, or null for unscoped — which warns),
`reason`, `requested_by`, `approved_by`, `expires_at`. A waiver is
rejected (with a finding) when the rule is unknown or integrity, the
subject is unknown, it duplicates another waiver, expiry is past or
beyond `waiver_max_days`, the reason is filler (<40 chars, <6 words,
<5 distinct words, or a known filler phrase), requester/approver is
not a named individual, or the approver is the requester or the
subject owner under Unicode-aware folding — for section, tier and
unscoped waivers the subject owner is the observability owner, so
the approver must differ from the observability owner there: accents, case, Cyrillic/Greek homoglyphs,
`Surname, First` order, nickname equivalence groups (Bob/Bobby=
Robert, Steve=Stephen/Steven, Ed=Edward, Al=Alice, Matt=Matthew,
Andy=Andrew, Jon=Jonathan, Rick=Richard, Chuck=Charles,
Peggy=Margaret, Jenny=Jennifer, Jess=Jessica, Pat=Patricia,
Sara=Sarah; Ann≠Anna), hyphenated surname extension
(Maya Rosen = Maya Rosen-Levi), and initial forms
(`D. Levi` = `Dana Levi`). A waiver
matching no unwaived finding is recorded in `waivers_rejected`
without a finding. Integrity rules — `declared-summary-mismatch`,
`spoofable-client-ip`, `fail-open-sensitive`,
`missing-per-account-limit`, `allowlist-wildcard`,
`allowlist-bypass-auth`, `counter-store-missing`, `stale-export`,
`future-export`, `empty-surface`, `policy-hard-floor`,
`sensitivity-path-mismatch` — plus dynamically-integrity findings
(no universal enforced rule / tier-only coverage / no per-IP rule on
sensitive endpoints, HTTP 200 throttling) can never be waived.

Named-individual owners/approvers: at least two name tokens, no
placeholder/team words (`team`, `ops`, `admin`, `support`, `oncall`,
`n/a`, `platform`, …), no placeholder names (`John Doe`, `Jane Doe`,
`Foo Bar`, `Aaa Bbb`, `Lorem Ipsum`, `Test User`), no digits, not an
email/handle, not initials-only (`D L`, `Dana L`, `J. Smith` all
fail).

## Masked reports and fingerprint

`--masked` pseudonymizes registered sensitive strings (source system,
endpoint/rule/tier/allowlist ids incl. dotted forms, paths, owners,
approvers, allowlist identity refs, header name, runbook URL, unknown
field names) with a per-report salt, in values and in non-structural
dict keys (e.g. metrics keyed by endpoint id). Structural keys —
including sensitivity/policy/metric vocabulary — are never rewritten,
even when an id equals a structural word. The fingerprint is replaced
with `masked`. Pseudonyms differ per run by design.

The fingerprint is SHA-256 over a canonical, order-insensitive
encoding of the export plus effective and attempted policy (list and
dict order do not matter; int/float/bool are distinct), so weakening
attempts change the fingerprint even though they are clamped.

## Coverage and skipped checks

Every report carries honest denominators: endpoints with a
*universal* enforced rule n/N (valid health endpoints excluded from
N; tier-only coverage does not count), auth-family endpoints fully
keyed with universal per-account + per-IP rules n/N, evidence
sections present n/8, plus `skipped_checks` entries
(check, evaluated/eligible, reason) for anything that could not be
evaluated — missing sections, undeclared OTP controls, absent
declared-summary fields, unbounded brute-force math when the
per-account/per-IP rule itself is missing. A skipped check is never
a pass; the underlying absence is itself a finding.

## Rule catalog

122 rules; `python3 scripts/rate_limit_guard.py explain all` prints
each rule's severity, integrity flag, blast radius, title and
remediation (e.g. `explain otp-short-code` for the short-OTP-code
warning). The registry in the script and this catalog are the same
set; `explain` works for every rule id. The remediation plan orders unwaived findings by
severity, then blast radius descending.
