# Walkthrough

Real captured output (2026-12-20 examples, evaluated at
`2026-12-20T12:00:00Z`). Fingerprints are deterministic for these
inputs; masked pseudonyms differ per run by design.

## Healthy surface — clean PASS, exit 0

Eight endpoints (login, password reset, OTP verify, payments, admin
users, search, customer export, profile), 17 enforced rules with
layered short+daily windows and per-account plus per-IP keying on the
auth family, shared atomic Redis counters failing closed, verified
trusted-proxy identity at IPv6 /64, lockout/backoff/CAPTCHA/MFA/
stuffing defenses, 429 + Retry-After + RateLimit headers, monotonic
capped quota tiers with a global ceiling, one scoped expiring
allowlist entry with independent approval, bot challenge, alerting
with a named owner and runbook, fresh load-test evidence, and a
declared summary matching recomputation:

```bash
python3 scripts/rate_limit_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
```

```text
verdict: PASS
fingerprint: sha256:ce82611a81232d13d69ba34808eee219722df42df1008ae97bf02cb68d2f6213
policy_source: policy-file+embedded  generated_at: 2026-12-20T10:00:00+00:00  evaluated_at: 2026-12-20T12:00:00+00:00
endpoints: 8 (6 sensitive), enforced-rule coverage 8/8, auth fully keyed 3/3, evidence sections 8/8
rules: 17 total, 17 enforced, 0 shadow/log-only, replica multiplier x1
findings: 0 (0 errors, 0 warnings, 0 integrity, 0 waived)
```

Recomputed metrics behind that PASS (JSON format): login attempts
50/day/account (daily rule binds; lockout cap is 480/day) and
500/day/IP, reset emails 5/day/account, OTP guessing probability
0.0005% per code and 0.01%/day, worst scraping throughput
1,728,000 records/day/identity (search: 86,400 req/day x 20 records),
replica multiplier x1. Coverage denominators are honest: enforced-rule
coverage 8/8, auth family fully keyed 3/3, evidence sections 8/8.

## Breaking surface — FAIL, exit 1

The same surface after a bad migration, carrying among other things:
an embedded policy trying to raise the login cap to 999,999/day and
disable Retry-After (both clamped at hard floors and failed), a
duplicate endpoint id, a dangling rule, per-instance local counters
across 8 replicas (every limit effectively x8), non-atomic counters
with a 30s TTL, fail-open on auth/payment/admin, IP-only login at
115,200,000 attempts/day/IP, global-only reset keying, pair-keyed OTP
with a 4-digit code, 50 attempts and no resend cooldown (0.5% per
code, 100%/day guessing probability), payments protected only by a
shadow rule, scraping at 691,200,000 records/day and export at
1,152,000,000 records/day, spoofable untrusted `X-Forwarded-For`
identity (integrity), IPv6 /128 keying, no lockout/backoff/CAPTCHA/
MFA/stuffing defense, enumeration-unsafe responses, a 7-day reset
token, HTTP 200 instead of 429 with a stack-trace body, an unlimited
free tier above a shrinking paid ladder, a wildcard allowlist entry
bypassing authentication with no expiry and self-approval, a broad
10.0.0.0/8 bypass, no bot challenge, no metrics/alerts/runbook,
year-old manual enforcement evidence with zero observed 429s, a
declared summary claiming 99 enforced rules and 0 sensitive
endpoints, and a filler-reason self-approved waiver for an integrity
rule (rejected):

```bash
python3 scripts/rate_limit_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
```

```text
verdict: FAIL
fingerprint: sha256:4618f082af4014bcf734826c62d7e95f1bd89bb314c3121c76c36bfdeb9fbf9f
policy_source: embedded  generated_at: 2026-12-20T10:00:00+00:00  evaluated_at: 2026-12-20T12:00:00+00:00
endpoints: 8 (6 sensitive), enforced-rule coverage 6/8, auth fully keyed 0/3, evidence sections 8/8
rules: 8 total, 7 enforced, 1 shadow/log-only, replica multiplier x8
findings: 110 (90 errors, 20 warnings, 21 integrity, 0 waived)
- ERROR policy-hard-floor: Policy max_login_attempts_per_day_per_account=999999 is outside hard bounds [10, 2000]; clamped to 2000.
- ERROR policy-hard-floor: Policy require_retry_after=false weakens a hard floor; clamped to true.
- ERROR duplicate-id [login]: Duplicate endpoint id 'login'; first copy kept, duplicate ignored for checks.
- ERROR dangling-reference [ghost-rule]: Rule 'ghost-rule' references unknown endpoint 'no-such-endpoint'.
- ERROR local-counter-replica-multiplier [counter_store]: Counters are per-instance local across 8 replicas; every effective limit is multiplied by 8 (limit x replicas), which the math below already applies.
- ERROR counter-not-atomic [counter_store]: Counter increments are not atomic; concurrent requests race past limits.
- ERROR counter-ttl-too-short [counter_store]: Counter TTL 30s is shorter than longest enforced window 60s; counters reset mid-window.
- ERROR fail-open-sensitive [counter_store]: Limiter fails open with 5 auth/payment/admin endpoint(s) present; a store outage removes brute-force protection.
- ERROR endpoint-owner-placeholder [login]: Endpoint 'login' owner 'ops team' is not a named individual.
- ERROR missing-per-account-limit [login]: Endpoint 'login' (auth) has no enforced per-account rule; distributed IPs bypass IP-only limits.
- ERROR endpoint-owner-placeholder [password-reset]: Endpoint 'password-reset' owner 'admin' is not a named individual.
- ERROR missing-per-account-limit [password-reset]: Endpoint 'password-reset' (password_reset) has no enforced per-account rule; distributed IPs bypass IP-only limits.
- ERROR missing-per-ip-limit [password-reset]: Endpoint 'password-reset' (password_reset) has no enforced per-IP rule; password spraying across accounts is uncapped per source.
- ERROR endpoint-owner-placeholder [otp-verify]: Endpoint 'otp-verify' owner 'support' is not a named individual.
- ERROR missing-per-account-limit [otp-verify]: Endpoint 'otp-verify' (otp) has no enforced per-account rule; distributed IPs bypass IP-only limits.
- ERROR missing-per-ip-limit [otp-verify]: Endpoint 'otp-verify' (otp) has no enforced per-IP rule; password spraying across accounts is uncapped per source.
- ERROR endpoint-without-enforced-rule [payments]: Endpoint 'payments' (payment) has no enforced rate-limit rule; shadow/log-only rules do not count.
- ERROR unauthenticated-sensitive-endpoint [payments]: Endpoint 'payments' is payment but auth_required is false.
... (110 findings total: 90 errors, 20 warnings, 21 integrity, 0 waived;
     75 distinct rules; remediation plan orders all 110 by severity,
     then blast radius — allowlist auth-bypass/wildcard and the lying
     declared summary first)
```

Note the skipped-check accounting in the JSON report: brute-force
account math is recorded as evaluated 0/1 because login has no
per-account rule — attempts are unbounded, which is itself the
integrity finding `missing-per-account-limit`, not a silent pass.

## Masked sharing

```bash
python3 scripts/rate_limit_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z --format json --masked
```

Ids, paths, owners and allowlist identities become per-report
pseudonyms (`masked-<10 hex>`), structural keys stay intact, and the
fingerprint is replaced with `masked` — safe to attach to a vendor
ticket without leaking the API surface.
