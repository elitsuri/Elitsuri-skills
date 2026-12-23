# Rate Limit & Abuse Defense Guard

Version 1.1.1.

Offline gate for API rate-limit / abuse-defense configuration: given a
normalized JSON export (endpoints by sensitivity, limit rules with
algorithm/window/burst/keying/cost/mode, counter store, client-identity
handling, auth controls, 429 behavior, quota tiers, allowlist entries,
bot defense, observability, enforcement evidence), it recomputes the
effective math from the raw rules instead of trusting declared
aggregates and returns PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS /
FAIL.

Recomputed, never trusted: sustained req/s per identity vs per-
sensitivity caps, absolute burst caps per sensitivity (a day-long
window with a huge limit is a huge instant burst), universal
non-tier coverage (tier-only rules never cover unauthenticated
traffic), sensitivity-vs-path keyword integrity (relabeling
login/admin/payment/export/passcode/magic-link/internal/manage as
write/public fails), cross-endpoint
aggregate auth/reset/OTP budgets, allowlist identity and CIDR-union
aggregation (unspecified-address `0.0.0.0`/`::` identities are
wildcard-class), burst multipliers, fixed-window boundary bursts,
login attempts/day per account (lockout-capped) and per IP, OTP
guessing probability per code and per day (codes under 6 digits warn
`otp-short-code` even inside the probability caps), password-reset
emails/day (email bombing), scraping/export records/day/identity, cost-weighted
quota exhaustion minutes, and the per-instance-local-counter replica
multiplier (effective limit = limit x replicas). Declared-summary
mismatch, spoofable client-IP headers (incl. CF-Connecting-IP,
X-Original-Forwarded-For, X-Azure-ClientIP, Fastly-Client-IP, and
any declared header under direct_peer with no trusted proxies),
fail-open on auth/payment/
admin, missing per-account auth limits, wildcard/auth-bypassing
allowlist entries, a missing counter store, stale/future/empty
exports and policy hard-floor weakening are integrity findings that
no waiver can clear. Shadow/log-only rules never count as
enforcement, missing evidence sections fail closed, and skipped
checks are reported with honest denominators.

This is a configuration/evidence audit only: it never probes a live
API, sends traffic, or needs credentials. A PASS means the exported
configuration and evidence satisfy policy.

## Usage

```bash
# Gate an export (exit 0 PASS family, 1 FAIL, 2 input error)
python3 scripts/rate_limit_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/rate_limit_guard.py check export.json --format json --masked

# Canonical fingerprint (order-insensitive; binds effective+attempted policy)
python3 scripts/rate_limit_guard.py fingerprint export.json

# Explain a rule (or the whole 122-rule catalog)
python3 scripts/rate_limit_guard.py explain spoofable-client-ip
python3 scripts/rate_limit_guard.py explain all
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in
from the embedded one — pin `"waivers": []` explicitly. Hard floors
clamp weakening attempts and fail the gate either way.

## Examples

```bash
python3 scripts/rate_limit_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0), 0 findings

python3 scripts/rate_limit_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — 110 findings: spoofable XFF, fail-open,
# local counters x8 replicas, IP-only login at 115M attempts/day/IP,
# 4-digit OTP with 100%/day guessing probability, wildcard allowlist
# bypassing auth, 200 instead of 429, lying declared summary, policy
# weakening, invalid waiver...
```

Examples and the export template are dated 2026-12-20; evaluate them
with `--now 2026-12-20T12:00:00Z`. The export template mirrors the
healthy example exactly. See `examples/walkthrough.md` for
real captured output and `docs/protocol.md` for the full schema, math
definitions, policy bounds and waiver rules.

## Tests

```bash
python3 -m unittest discover -s tests   # 456 tests, stdlib only
```

## Policy

See `templates/policy-template.json`: per-sensitivity
`max_sustained_rps` caps plus scalar thresholds (login/reset attempts
per day, OTP probability ceilings, scraping/export records per day,
burst multiplier, evidence age, waiver/allowlist lifetimes, log
retention, free-tier and global ceilings, export freshness) and
`require_retry_after` / `require_ratelimit_headers`. Every threshold
has hard bounds the export cannot weaken; waivers are scoped,
expiring, independently approved, and never yield a clean PASS.
