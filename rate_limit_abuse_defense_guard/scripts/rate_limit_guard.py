#!/usr/bin/env python3
"""Rate Limit & Abuse Defense Guard.

Offline gate over a normalized JSON export of API rate-limit and
abuse-defense configuration plus enforcement evidence. Recomputes
effective sustained rates, burst headroom, brute-force attempts per
day (per account and per IP), OTP guessing probability, password-reset
email-bombing rates, scraping throughput, cost-weighted quota burn and
the per-instance-local-counter replica multiplier from the raw rules
instead of trusting declared aggregates, and decides PASS /
PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.

Read-only, Python standard library only, no network, no API keys.
This is a configuration/evidence audit: it never probes a live API,
never sends traffic, and a PASS means the exported configuration and
evidence satisfy policy -- not that a running system enforces them.
"""
import argparse
import hashlib
import ipaddress
import json
import math
import re
import secrets
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

VERSION = "1.1.1"
MAX_FILE_BYTES = 5_000_000
MAX_ENTITIES = 10_000
MAX_STRING = 512
MAX_DEPTH = 100
MAX_INT = 10 ** 15

SENSITIVITIES = ("public", "read", "search", "write", "auth",
                 "password_reset", "otp", "payment", "admin", "export",
                 "webhook", "health")
SENSITIVE = {"auth", "password_reset", "otp", "payment", "admin",
             "export"}
# Sensitivities where a missing/failed-open limit is an integrity
# failure that no waiver can clear.
INTEGRITY_SENS = {"auth", "password_reset", "otp", "payment", "admin"}
DATA_SENS = {"public", "read", "search", "export"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
ALGORITHMS = ("fixed_window", "sliding_window", "token_bucket",
              "leaky_bucket", "gcra")
KEYINGS = ("ip", "account", "user", "api_key", "ip_and_account",
           "ip_and_user", "device", "fingerprint", "tenant", "global",
           "none")
ACCOUNT_KEYINGS = {"account", "user"}
IP_KEYINGS = {"ip"}
PAIR_KEYINGS = {"ip_and_account", "ip_and_user"}
MODES = ("enforce", "shadow", "log_only", "disabled")
STORE_MODES = ("shared_redis", "shared_database", "shared_memcached",
               "global_edge", "per_instance_local", "in_memory_single",
               "none")
SHARED_STORES = {"shared_redis", "shared_database", "shared_memcached",
                 "global_edge"}
FAIL_MODES = ("fail_closed", "fail_open", "fail_open_with_local_fallback")
IP_SOURCES = ("direct_peer", "trusted_proxy_chain",
              "cf_connecting_ip_verified", "x_forwarded_for_untrusted",
              "x_real_ip_untrusted", "custom_header_untrusted")
SPOOFABLE_IP_SOURCES = {"x_forwarded_for_untrusted",
                        "x_real_ip_untrusted", "custom_header_untrusted"}
ENVIRONMENTS = ("prod", "staging", "dev", "test")

SENS_ALIASES = {"login": "auth", "signin": "auth", "sign_in": "auth",
                "signup": "auth", "sign_up": "auth",
                "registration": "auth", "reset": "password_reset",
                "forgot_password": "password_reset",
                "mfa": "otp", "totp": "otp", "verification": "otp",
                "billing": "payment", "checkout": "payment",
                "data_export": "export", "download": "export"}
KEYING_ALIASES = {"ip+account": "ip_and_account", "ip+user": "ip_and_user",
                  "ip_account": "ip_and_account", "ip_user": "ip_and_user",
                  "username": "account", "email": "account",
                  "account_id": "account", "user_id": "user",
                  "apikey": "api_key", "api-key": "api_key",
                  "client_ip": "ip", "remote_ip": "ip"}
ALGO_ALIASES = {"fixed": "fixed_window", "sliding": "sliding_window",
                "token-bucket": "token_bucket", "leaky": "leaky_bucket"}
MODE_ALIASES = {"enforced": "enforce", "blocking": "enforce",
                "monitor": "shadow", "observe": "shadow",
                "log-only": "log_only", "off": "disabled"}

# rule -> (default severity, integrity/unwaivable, blast radius 1-5,
#          title, remediation)
RULES = {
 "schema-validation": ("error", False, 3, "Export violates the strict schema",
   "Fix the exporter to emit exactly the documented schema (docs/protocol.md)."),
 "duplicate-id": ("error", False, 3, "Duplicate entity id in export",
   "Emit each endpoint/rule/tier/allowlist entry once with a unique id."),
 "dangling-reference": ("error", False, 3, "Reference to an unknown entity",
   "Point rules/allowlist scopes at endpoint/tier ids present in the export."),
 "duplicate-endpoint-route": ("error", False, 3, "Two endpoints claim the same method+path",
   "Merge the duplicate route records; ambiguous routes hide unprotected handlers."),
 "stale-export": ("error", True, 4, "Export is stale",
   "Re-export the live configuration; an old snapshot proves nothing about today."),
 "future-export": ("error", True, 4, "Export timestamp is in the future",
   "Fix exporter clock/timezone handling and re-export."),
 "empty-surface": ("error", True, 5, "Export contains no endpoints",
   "Export the real API surface; an empty export can never pass."),
 "small-surface": ("warning", False, 2, "Suspiciously small API surface",
   "Confirm the export covers the whole API, not one service fragment."),
 "missing-evidence-section": ("error", False, 4, "Required evidence section missing/null",
   "Export the section (identity, counter store, auth controls, response, bot, observability, evidence); absent evidence fails closed."),
 "missing-declared-summary": ("warning", False, 2, "No declared summary to cross-check",
   "Emit declared_summary so the gate can catch exporter/config drift."),
 "declared-summary-mismatch": ("error", True, 5, "Declared summary disagrees with recomputation",
   "Find why the exporter's aggregates lie; treat the whole export as untrusted until fixed."),
 "policy-validation": ("error", False, 3, "Policy is malformed or has unknown fields",
   "Use only documented policy fields with finite numeric values."),
 "policy-hard-floor": ("error", True, 5, "Policy attempts to weaken past a hard floor",
   "Remove the weakening value; hard floors clamp it and fail the gate either way."),
 "endpoint-without-enforced-rule": ("error", False, 5, "Endpoint has no enforced rate-limit rule",
   "Add an enforced (not shadow/log-only) rule for this endpoint."),
 "shadow-mode-not-enforcement": ("warning", False, 3, "Rule is shadow/log-only, not enforcing",
   "Promote the rule to enforce mode after validating its thresholds; shadow mode stops nobody."),
 "disabled-rule": ("warning", False, 3, "Rule is disabled",
   "Re-enable the rule or delete it so the export reflects reality."),
 "unauthenticated-sensitive-endpoint": ("error", False, 5, "Sensitive endpoint does not require auth",
   "Require authentication on admin/payment/export endpoints, or reclassify with evidence."),
 "endpoint-owner-placeholder": ("error", False, 3, "Endpoint owner is not a named individual",
   "Name the individual who owns this endpoint's abuse posture."),
 "keying-none-or-global": ("error", False, 5, "Rule keys on nothing/global only",
   "Key limits per identity (ip/account/user/api_key); a global cap lets one abuser starve everyone and identifies nobody."),
 "keying-pair-not-sufficient": ("warning", False, 3, "ip+account pair keying caps neither dimension alone",
   "Add separate per-account and per-IP rules; pair keying is evaded by rotating either side."),
 "keying-mismatch-auth": ("error", False, 4, "Rule keys on an identity the endpoint never has",
   "Unauthenticated endpoints cannot key on user/api_key; key on ip/account/device instead."),
 "pii-weak-keying": ("warning", False, 3, "PII endpoint limited only by IP",
   "Add per-account/user keying so one account cannot enumerate PII from many IPs."),
 "missing-per-account-limit": ("error", True, 5, "Auth-family endpoint has no per-account limit",
   "Add an account-keyed enforced rule; IP-only limits fall to distributed credential stuffing."),
 "missing-per-ip-limit": ("error", False, 5, "Auth-family endpoint has no per-IP limit",
   "Add an IP-keyed enforced rule; account-only limits fall to password spraying across accounts."),
 "sustained-rate-too-high": ("error", False, 4, "Effective sustained rate exceeds policy for sensitivity",
   "Lower limit/window so sustained requests/second per identity fits the sensitivity cap."),
 "burst-allowance-excessive": ("error", False, 4, "Burst allowance dwarfs the sustained limit",
   "Cap burst_limit to a small multiple of limit; huge bursts nullify the window."),
 "burst-below-limit": ("warning", False, 2, "Burst limit below the window limit (inconsistent)",
   "Align burst_limit >= limit or remove it; inconsistent numbers mean the config is not understood."),
 "fixed-window-boundary-burst": ("warning", False, 3, "Fixed window allows 2x burst at window boundary",
   "Use sliding_window/token_bucket/gcra on sensitive endpoints, or halve the fixed-window limit."),
 "window-too-long-sensitive": ("warning", False, 2, "Very long window on a sensitive endpoint",
   "Layer a short-window rule over the long one so abuse is stopped in minutes, not days."),
 "expensive-endpoint-unweighted": ("warning", False, 3, "Expensive endpoint has cost_weight 1",
   "Weight expensive endpoints by real cost so quotas reflect burn, not request count."),
 "duplicate-rule": ("warning", False, 2, "Identical duplicate rules",
   "Remove the duplicate; duplicated rules drift apart silently."),
 "conflicting-rules": ("warning", False, 3, "Same endpoint+keying+window rules disagree on limit",
   "Keep one rule per endpoint/keying/window/tier; the effective limit is the minimum, which may not be intended."),
 "spoofable-client-ip": ("error", True, 5, "Client IP taken from an untrusted spoofable header",
   "Derive client IP from the direct peer or a verified trusted-proxy chain; untrusted XFF/X-Real-IP lets attackers mint fresh identities per request."),
 "trusted-proxy-misconfigured": ("error", False, 4, "Trusted-proxy chain claimed but not configured",
   "Configure the trusted proxy list/count, or stop trusting forwarded headers."),
 "proxy-ip-collapse": ("warning", False, 3, "Direct-peer IP behind declared proxies collapses all users to proxy IPs",
   "Parse the verified forwarded chain, or per-IP limits will throttle everyone as one user."),
 "ipv6-prefix-too-narrow": ("warning", False, 3, "IPv6 keyed at /128 (rotation evasion)",
   "Key IPv6 at /64 (or policy prefix) so address rotation inside one allocation does not reset limits."),
 "ipv6-prefix-too-broad": ("warning", False, 2, "IPv6 prefix broader than /48 (collateral throttling)",
   "Narrow the IPv6 keying prefix toward /64 to avoid throttling unrelated customers."),
 "shared-nat-not-considered": ("warning", False, 2, "Tight IP-only limits with no shared-NAT consideration",
   "Account for carrier-grade NAT / corporate egress: pair IP limits with account/device keying or raise IP caps."),
 "counter-store-missing": ("error", True, 5, "No counter store: limits cannot be counted",
   "Deploy a shared atomic counter store; without one every limit is decorative."),
 "local-counter-replica-multiplier": ("error", False, 5, "Per-instance local counters multiply the effective limit by replica count",
   "Move counters to a shared store; effective limit = limit x replicas while counters are local."),
 "counter-not-atomic": ("error", False, 4, "Counter increments are not atomic",
   "Use atomic increment-with-TTL (e.g. Redis INCR+EXPIRE / Lua) so concurrent requests cannot race past the limit."),
 "counter-ttl-too-short": ("error", False, 4, "Counter TTL shorter than the longest window",
   "Set counter TTL >= longest rule window, else counters expire mid-window and reset limits."),
 "counter-eventual-consistency": ("error", False, 3, "Counter store is only eventually consistent",
   "Use strong/atomic counters for sensitive endpoints; eventual counters overshoot under burst."),
 "fail-open-sensitive": ("error", True, 5, "Limiter fails open on sensitive endpoints when the store is down",
   "Fail closed (or to a strict local fallback) for auth/payment/admin; store outage must not open brute-force floodgates."),
 "fail-open": ("warning", False, 3, "Limiter fails open when the counter store is down",
   "Decide explicitly per sensitivity; silent fail-open converts an outage into an abuse window."),
 "fail-open-fallback": ("warning", False, 3, "Fail-open with local fallback on sensitive endpoints",
   "Verify the local fallback limit is strict and per-instance multiplier math still holds."),
 "brute-force-account-rate": ("error", False, 5, "Per-account login attempts/day exceeds policy",
   "Tighten the account-keyed login rule and/or lockout so daily guesses per account fit policy."),
 "brute-force-ip-rate": ("error", False, 4, "Per-IP login attempts/day exceeds policy",
   "Tighten the IP-keyed login rule so one source cannot spray/stuff at scale."),
 "lockout-missing": ("error", False, 4, "No account lockout/backoff lock on login",
   "Enable lockout or equivalent progressive delay after repeated failures."),
 "lockout-weak": ("warning", False, 3, "Lockout threshold/duration too weak to matter",
   "Lower the failure threshold and/or lengthen lockout so effective attempts/day drops materially."),
 "backoff-missing": ("warning", False, 2, "No progressive backoff on auth failures",
   "Add exponential/progressive delay between failed attempts."),
 "challenge-after-failures-weak": ("warning", False, 3, "CAPTCHA/challenge absent or only after many failures",
   "Challenge after a small number of failures (policy: <=5) on auth-family endpoints."),
 "mfa-step-up-missing": ("warning", False, 3, "No MFA step-up for risky logins",
   "Step up to MFA on anomalous/risky authentication attempts."),
 "credential-stuffing-defense-missing": ("error", False, 4, "No credential-stuffing defense declared",
   "Deploy stuffing defenses (breached-password screening, velocity/bot signals, per-account+per-IP limits together)."),
 "breached-password-screening-missing": ("warning", False, 3, "No breached-password screening",
   "Screen passwords against known-breached corpora at login/reset."),
 "enumeration-unsafe": ("error", False, 4, "Auth responses allow account enumeration",
   "Return identical status/body/timing for existing vs non-existing accounts on login/reset/OTP."),
 "password-reset-rate-account": ("error", False, 4, "Password-reset emails/day per account exceeds policy (email bombing)",
   "Cap reset issuance per account per day to policy."),
 "password-reset-rate-ip": ("error", False, 3, "Password-reset requests/day per IP exceeds policy",
   "Cap reset issuance per IP per day to policy."),
 "password-reset-token-expiry": ("error", False, 3, "Reset token expiry missing or too long",
   "Expire reset tokens within 60 minutes, single-use."),
 "otp-controls-missing": ("error", False, 5, "OTP endpoint present but OTP controls missing",
   "Declare digits, expiry, max attempts and resend cooldown; undeclared OTP controls fail closed."),
 "otp-guessing-probability": ("error", False, 5, "OTP guessing probability exceeds policy",
   "Increase digits, cut attempts per code, shorten expiry and cap codes/day so guessing probability fits policy."),
 "otp-attempts-excessive": ("error", False, 4, "OTP attempts per code exceeds policy",
   "Invalidate the code after policy-max failed attempts."),
 "otp-short-code": ("warning", False, 3, "OTP code is shorter than 6 digits",
   "Use at least 6 OTP digits; 4-5 digit codes have a small guessing space even when attempt/expiry caps keep the computed probability inside policy."),
 "otp-resend-cooldown-weak": ("warning", False, 3, "OTP resend cooldown too short / absent",
   "Enforce a resend cooldown (>=30s) and a codes-per-day cap."),
 "account-recovery-not-rate-limited": ("error", False, 4, "Account recovery is not rate limited",
   "Rate-limit recovery flows at least as strictly as login/reset."),
 "scraping-throughput": ("error", False, 4, "Scraping throughput (records/day/identity) exceeds policy",
   "Lower data-endpoint limits or records/response so one identity cannot harvest the dataset in a day."),
 "export-throughput": ("error", False, 4, "Export throughput (records/day/identity) exceeds policy",
   "Cap export rate/records so bulk extraction is slow, logged and alertable."),
 "response-status-not-429": ("error", False, 4, "Rate-limit rejection does not use HTTP 429",
   "Return 429 for throttling; 200 hides abuse, 503 breaks client retry semantics and monitoring."),
 "retry-after-missing": ("error", False, 3, "429 responses lack Retry-After",
   "Send Retry-After consistent with the limiting window."),
 "retry-after-inconsistent": ("warning", False, 2, "Retry-After inconsistent with rule windows",
   "Set Retry-After within the range of enforced windows so clients neither hammer nor stall."),
 "ratelimit-headers-missing": ("error", False, 3, "RateLimit headers not emitted",
   "Emit RateLimit-Limit/Remaining/Reset (or X-RateLimit-*) so clients can self-throttle."),
 "error-body-leaks-internals": ("error", False, 3, "429 error body leaks internal detail",
   "Return a minimal error body; no stack traces, store addresses, or rule internals."),
 "success-headers-missing": ("warning", False, 2, "No rate-limit headers on successful responses",
   "Emit remaining-quota headers on success so well-behaved clients back off before 429."),
 "quota-tier-nonmonotonic": ("error", False, 3, "Quota tiers are not monotonic by rank",
   "Higher tiers must get >= requests and >= cost units than lower tiers."),
 "quota-unlimited-tier": ("error", False, 4, "Quota tier is unlimited",
   "Cap every tier, including enterprise; unlimited tiers are an abuse and cost liability."),
 "quota-free-tier-excessive": ("error", False, 3, "Free tier quota exceeds policy",
   "Cap the free tier so abuse/farming economics stay negative."),
 "quota-cost-cap-missing": ("warning", False, 3, "Tier has no cost-unit cap while expensive endpoints exist",
   "Add cost_units_per_day so expensive endpoints burn quota proportionally."),
 "global-ceiling-missing": ("warning", False, 3, "No global request/cost ceiling",
   "Set a global ceiling as the last line of defense for cost and availability."),
 "global-ceiling-excessive": ("error", False, 3, "Global ceiling exceeds policy maximum",
   "Lower the global ceiling to a value the platform can actually absorb."),
 "allowlist-wildcard": ("error", True, 5, "Wildcard allowlist entry bypasses limits for everyone",
   "Remove wildcard identity/scope; allowlist named identities for named endpoints only."),
 "allowlist-no-expiry": ("error", False, 4, "Allowlist entry has no expiry",
   "Give every bypass an expiry and a re-approval path."),
 "allowlist-expiry-too-long": ("error", False, 3, "Allowlist entry lives longer than policy",
   "Shorten allowlist lifetime to policy and re-approve deliberately."),
 "allowlist-expired": ("warning", False, 2, "Expired allowlist entry still in export",
   "Remove expired entries so the export matches enforced reality."),
 "allowlist-owner-placeholder": ("error", False, 3, "Allowlist owner is not a named individual",
   "Name the individual accountable for this bypass."),
 "allowlist-self-approved": ("error", False, 4, "Allowlist entry approved by its owner or unapproved",
   "Require approval by a named individual distinct from the owner."),
 "allowlist-bypass-auth": ("error", True, 5, "Allowlist entry bypasses authentication",
   "Allowlisting may skip rate limits, never authentication; remove bypass_auth."),
 "allowlist-broad-network": ("error", False, 4, "Allowlist network range is dangerously broad",
   "Narrow CIDR allowlists; broad ranges exempt whole ISPs/clouds from limits."),
 "allowlist-reason-weak": ("warning", False, 2, "Allowlist reason is filler/too thin",
   "Record a substantive business reason for the bypass."),
 "allowlist-scope-too-broad": ("warning", False, 3, "Allowlist scope covers sensitive endpoints broadly",
   "Scope bypasses to the minimum endpoints; sensitive endpoints need explicit justification."),
 "bot-challenge-missing": ("error", False, 4, "No bot challenge on public auth/search surface",
   "Deploy a managed challenge/CAPTCHA/proof-of-work on abuse-prone public endpoints."),
 "bot-fingerprinting-missing": ("warning", False, 2, "No bot fingerprinting/signal collection",
   "Collect device/behavioral signals to distinguish bots from shared-NAT humans."),
 "bot-threshold-missing": ("warning", False, 2, "Bot scoring enabled without a threshold",
   "Declare the bot-score action threshold so behavior is auditable."),
 "verified-bot-allow-all": ("warning", False, 2, "Verified bots are fully exempt from limits",
   "Rate-limit verified crawlers too; user-agent verification is spoofable at the edges."),
 "metrics-missing": ("error", False, 4, "No rate-limit metrics",
   "Emit per-endpoint allowed/throttled metrics; unmeasured limits rot silently."),
 "alert-missing": ("error", False, 4, "No alert on 429/abuse spikes",
   "Alert on throttling spikes; a spike is either an attack or a broken client."),
 "alert-threshold-missing": ("warning", False, 2, "429 alert has no threshold",
   "Declare the alert threshold so sensitivity is reviewable."),
 "dashboard-missing": ("warning", False, 2, "No abuse dashboard",
   "Provide a dashboard of top throttled identities/endpoints."),
 "observability-owner-placeholder": ("error", False, 3, "Observability owner is not a named individual",
   "Name the individual who responds to abuse alerts."),
 "runbook-missing": ("warning", False, 3, "No abuse-response runbook",
   "Link a runbook for credential-stuffing/scraping incidents."),
 "log-retention-short": ("warning", False, 2, "Abuse log retention below policy",
   "Retain throttling/auth-failure logs at least policy-minimum days for forensics."),
 "enforcement-evidence-missing": ("error", False, 4, "No enforcement evidence (never tested)",
   "Test enforcement (integration/load) and export the evidence; config alone is not proof."),
 "enforcement-test-stale": ("error", False, 3, "Enforcement test evidence is stale",
   "Re-test enforcement within the policy interval; limits break during refactors."),
 "enforcement-test-weak": ("warning", False, 2, "Enforcement evidence is manual/none-grade",
   "Use automated integration or load tests that assert real 429s."),
 "observed-429-zero": ("warning", False, 2, "Zero observed 429s in 30d despite declared enforcement",
   "Verify limits actually trigger; zero throttling on a public surface usually means broken counting."),
 "waiver-invalid": ("error", False, 3, "Waiver is malformed, expired, or over-long",
   "Fix the waiver: known rule, named people, substantive reason, expiry within policy."),
 "waiver-self-approval": ("error", False, 4, "Waiver approved by requester/owner (self-approval)",
   "Waivers need an approver who is a named individual distinct from requester and subject owner."),
 "waiver-filler-reason": ("error", False, 3, "Waiver reason is filler",
   "Write a substantive reason: risk accepted, compensating control, expiry plan."),
 "waiver-unknown-rule": ("error", False, 3, "Waiver references an unknown rule",
   "Waive a real rule id from the catalog (explain subcommand lists them)."),
 "quota-tiers-missing": ("warning", False, 3, "No quota tiers exported",
   "Export quota tiers (or a single capped tier) so per-plan abuse economics are auditable."),
 "non-prod-export": ("warning", False, 2, "Export is not from production",
   "Gate the production configuration; staging limits prove nothing about prod."),
 "waiver-unscoped": ("warning", False, 2, "Waiver is unscoped (applies to every subject of the rule)",
   "Scope waivers to a subject_id so new violations are not silently covered."),
 "tier-only-coverage": ("error", False, 5, "Endpoint is covered only by tier-scoped rules",
   "Add a non-tier (universal) enforced rule, or tier rules covering every tier; unauthenticated traffic has no tier, so tier-only rules leave it unlimited."),
 "burst-absolute-excessive": ("error", False, 4, "Absolute burst allowance exceeds policy for sensitivity",
   "Cap burst_limit (and limit, when burst is undeclared) to the per-sensitivity absolute burst policy; a day-long window with a huge limit is a huge instant burst."),
 "sensitivity-path-mismatch": ("error", True, 5, "Declared sensitivity contradicts path/endpoint keywords",
   "Classify the endpoint by what its path does (login/admin/payment/export/otp/reset/...); relabeling a sensitive endpoint as write/public does not remove the abuse surface."),
 "records-per-response-implausible": ("error", False, 4, "records_per_response is implausible for the sensitivity",
   "Declare the real maximum records per response; 0 or near-zero on export/search/admin hides scraping throughput from the math."),
 "aggregate-auth-rate": ("error", False, 5, "Aggregate auth attempts/day across endpoints exceeds policy",
   "Sum per-account/per-IP daily caps across every auth endpoint; rotating between login channels must not multiply the guessing budget."),
 "aggregate-issuance-rate": ("error", False, 4, "Aggregate reset/OTP issuance across endpoints exceeds policy",
   "Cap total reset emails and OTP codes per account per day across all channels, not just per endpoint."),
 "allowlist-aggregate-scope": ("error", False, 4, "Allowlist entries for one identity aggregate to a broad bypass",
   "Splitting one identity across many single-endpoint entries is still one broad bypass; scope the identity to the minimum endpoints."),
 "otp-expiry-excessive": ("error", False, 4, "OTP code expiry exceeds policy",
   "Expire OTP codes within the policy maximum (default 15 minutes); long-lived codes widen the guessing window."),
 "otp-resend-not-invalidating": ("error", False, 4, "OTP resend does not invalidate the previous code (or is undeclared)",
   "Invalidate the previous code on resend and declare otp_resend_invalidates_previous=true; overlapping valid codes multiply guessing probability."),
 "identity-evidence-inconsistent": ("error", False, 4, "Client-identity evidence is internally contradictory",
   "Make ip_source, header_name and trusted-proxy configuration agree; contradictory evidence cannot prove spoofing resistance."),
 "implausible-evidence-value": ("warning", False, 3, "Evidence value is implausible / sanity bound exceeded",
   "Correct the declared value to the real configuration; extreme thresholds, stale reviews and non-HTTP runbook URLs are not credible evidence."),
}
UNWAIVABLE = {r for r, v in RULES.items() if v[1]}

PLACEHOLDER_OWNERS = {
 "team", "ops", "admin", "support", "oncall", "on call", "n a", "na",
 "none", "unknown", "tbd", "todo", "platform", "engineering",
 "security", "devops", "sre", "backend", "frontend", "api team",
 "the team", "owner", "user", "test", "example", "placeholder",
 "system", "service", "root", "webmaster", "info", "contact",
}
PLACEHOLDER_NAMES = {
 "john doe", "jane doe", "foo bar", "aaa bbb", "lorem ipsum",
 "test user", "example user", "john q public", "jane q public",
 "first last", "name surname", "your name", "some one",
}
PLACEHOLDER_TOKENS = {"foo", "bar", "baz", "lorem", "ipsum", "doe",
                      "placeholder", "example", "sample", "dummy",
                      "fake", "anonymous", "nobody", "somebody"}
TEAM_WORDS = {"team", "ops", "support", "oncall", "admin", "platform",
              "engineering", "security", "devops", "sre", "backend",
              "frontend", "group", "dept", "department", "squad",
              "tribe", "guild", "crew", "staff", "helpdesk"}
FILLER_REASONS = {"ok", "fine", "approved", "n/a", "na", "none", "temp",
                  "temporary", "known issue", "accepted risk", "risk accepted",
                  "business need", "needed", "required", "see ticket",
                  "as discussed", "legacy", "migration", "will fix later",
                  "low risk", "not important", "internal only", "trusted",
                  "partner", "vendor", "testing", "test", "misc", "other"}

# scalar policy: field -> (default, hard_lo, hard_hi)
SCALAR_POLICY = {
 "max_export_age_hours": (72, 1, 168),
 "future_tolerance_minutes": (5, 0, 60),
 "max_login_attempts_per_day_per_account": (500, 10, 2000),
 "max_login_attempts_per_day_per_ip": (2000, 50, 20000),
 "max_password_reset_per_day_per_account": (10, 1, 50),
 "max_password_reset_per_day_per_ip": (100, 5, 1000),
 "max_otp_attempts_per_code": (5, 1, 10),
 "max_otp_guess_probability": (0.001, 1e-9, 0.01),
 "max_otp_daily_guess_probability": (0.01, 1e-9, 0.1),
 "max_scraping_records_per_day": (5_000_000, 1000, 100_000_000),
 "max_export_records_per_day": (200_000, 100, 10_000_000),
 "max_burst_multiplier": (3, 1, 10),
 "max_enforcement_test_age_days": (90, 1, 365),
 "waiver_max_days": (90, 1, 180),
 "allowlist_max_days": (90, 1, 365),
 "min_log_retention_days": (30, 7, 3650),
 "max_free_tier_requests_per_day": (100_000, 100, 10_000_000),
 "max_global_ceiling_rps": (100_000, 10, 10_000_000),
 "small_surface_warn_below": (2, 0, 100),
 "max_otp_expiry_minutes": (15, 1, 30),
 "max_otp_codes_per_day_per_account": (50, 5, 500),
 "max_sensitive_window_seconds": (86400, 3600, 86400),
}
# per-sensitivity sustained rps cap: sens -> (default, hard_hi)
SUSTAINED_POLICY = {
 "public": (20, 200), "read": (10, 100), "search": (2, 20),
 "write": (5, 50), "auth": (0.05, 1), "password_reset": (0.01, 0.1),
 "otp": (0.01, 0.1), "payment": (1, 10), "admin": (1, 10),
 "export": (0.05, 1), "webhook": (10, 100), "health": (100, 1000),
}
# per-sensitivity absolute burst cap (requests one identity may fire
# instantly): sens -> (default, hard_hi). Applies to burst_limit, or to
# limit itself when burst_limit is undeclared.
BURST_POLICY = {
 "public": (10000, 100000), "read": (1000, 10000),
 "search": (1000, 10000), "write": (1000, 10000),
 "auth": (1000, 5000), "password_reset": (100, 1000),
 "otp": (100, 1000), "payment": (500, 5000), "admin": (500, 5000),
 "export": (100, 1000), "webhook": (10000, 100000),
 "health": (10000, 100000),
}
DICT_POLICY = {"max_sustained_rps": SUSTAINED_POLICY,
               "max_burst_per_identity": BURST_POLICY}
BOOL_POLICY = {"require_retry_after": True, "require_ratelimit_headers": True}
POLICY_FIELDS = (set(SCALAR_POLICY) | set(BOOL_POLICY)
                 | set(DICT_POLICY) | {"waivers"})


class InputError(Exception):
    """Clean input/usage error -> exit 2, never a traceback."""


def _reject_constant(name):
    raise InputError(f"non-finite JSON constant {name} is not allowed")


def _parse_int(text):
    if len(text.lstrip("-")) > 19:
        raise InputError("integer magnitude beyond supported range")
    return int(text)


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise InputError("non-finite number is not allowed")
    return value


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError("duplicate JSON object key")
        obj[key] = value
    return obj


def load_json_bytes(raw, what="export"):
    if len(raw) > MAX_FILE_BYTES:
        raise InputError(f"{what} exceeds {MAX_FILE_BYTES} byte cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{what} is not valid UTF-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_keys,
                          parse_constant=_reject_constant,
                          parse_int=_parse_int, parse_float=_parse_float)
    except InputError:
        raise
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{what} is not valid JSON: {exc.__class__.__name__}")
    _check_depth_and_surrogates(data, what)
    return data


def _check_surrogates(text, what):
    for ch in text:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError(f"{what} contains a lone surrogate")


def _check_depth_and_surrogates(data, what):
    stack = [(data, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise InputError(f"{what} nesting exceeds {MAX_DEPTH} levels")
        if isinstance(node, dict):
            for key, value in node.items():
                _check_surrogates(key, what)
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            if len(node) > MAX_ENTITIES * 2:
                raise InputError(f"{what} list exceeds size cap")
            for value in node:
                stack.append((value, depth + 1))
        elif isinstance(node, str):
            _check_surrogates(node, what)
            if len(node) > 100_000:
                raise InputError(f"{what} string exceeds size cap")


def load_json_file(path, what="export"):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise InputError(f"cannot read {what} file: {exc.strerror or exc}")
    data = load_json_bytes(raw, what)
    if not isinstance(data, dict):
        raise InputError(f"{what} must be a JSON object")
    return data


def parse_ts(value):
    """Timezone-aware datetime or None. Date-only/naive -> None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def parse_now_arg(text):
    dt = parse_ts(text)
    if dt is None:
        raise InputError("--now must be a timezone-aware ISO timestamp")
    return dt


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


_HOMOGLYPHS = {}
for _src, _dst in (("аеорсхуАВЕКМНОРСТХ", "aeopcxyABEKMHOPCTX"),
                   ("αειορτυχΑΒΕΗΙΚΜΝΟΡΤΧΖ", "aeioppyxABEHIKMNOPTXZ"),
                   ("іјѕһІЈЅҺ", "ijshIJSH")):
    for _a, _b in zip(_src, _dst):
        _HOMOGLYPHS[_a] = _b
# Nickname equivalence groups. A token may sit in several groups
# (al = Alice/Albert/Alan, ed = Edward/Edwin, pat = Patricia/Patrick);
# two tokens are equivalent only when one group contains both, so
# bridges never equate the full names on either side. Ann/Anne are
# deliberately NOT grouped with Anna.
_NICKNAME_GROUPS = [
 {"robert", "bob", "bobby", "rob", "robbie", "bert"},
 {"william", "bill", "will", "billy", "willie", "liam"},
 {"james", "jim", "jimmy", "jamie"},
 {"joseph", "joe", "joey"},
 {"michael", "mike", "mick", "mickey", "micky"},
 {"david", "dave", "davey"},
 {"stephen", "steven", "steve"},
 {"christopher", "chris", "topher"},
 {"christina", "chris", "tina", "christine"},
 {"thomas", "tom", "tommy"},
 {"daniel", "dan", "danny"},
 {"samuel", "sam", "sammy"},
 {"samantha", "sam"},
 {"benjamin", "ben", "benji", "benny"},
 {"alexander", "alex", "al"},
 {"alexandra", "alex", "lexi"},
 {"nicholas", "nick", "nicky", "nic"},
 {"katherine", "kate", "katie", "catherine", "cathy", "kathryn",
  "kat", "kitty"},
 {"elizabeth", "liz", "beth", "betty", "eliza", "lizzy"},
 {"edward", "ed", "eddie", "ted", "ned", "teddy"},
 {"edwin", "ed", "eddie"},
 {"theodore", "ted", "theo", "teddy"},
 {"alice", "al", "allie", "alicia"},
 {"albert", "al", "bert", "alberto"},
 {"alan", "al", "allen", "allan"},
 {"matthew", "matt", "matty"},
 {"andrew", "andy", "drew"},
 {"jonathan", "jon", "jonny", "jonathon"},
 {"john", "jack", "jon", "johnny", "sean", "ian", "ivan"},
 {"richard", "rick", "ricky", "dick", "rich", "rickie"},
 {"charles", "chuck", "charlie", "chas", "chad"},
 {"margaret", "peggy", "maggie", "meg", "marge", "peg"},
 {"jennifer", "jenny", "jen", "jenn"},
 {"jessica", "jess", "jessie"},
 {"patricia", "pat", "patty", "tricia"},
 {"patrick", "pat", "paddy"},
 {"sara", "sarah"},
 {"ann", "anne", "annie"},
 {"susan", "sue", "suzy", "susie"},
 {"deborah", "deb", "debra", "debbie"},
 {"barbara", "barb", "barbie"},
 {"dorothy", "dot", "dottie"},
 {"frederick", "fred", "freddie", "fritz"},
 {"alfred", "fred", "alfie", "alfredo"},
 {"gerald", "jerry", "gerry"},
 {"jerome", "jerry"},
 {"harold", "harry", "hal"},
 {"henry", "hank", "harry"},
 {"walter", "walt", "wally"},
 {"arthur", "art", "artie"},
 {"eugene", "gene"},
 {"francis", "frank", "fran"},
 {"franklin", "frank"},
 {"anthony", "tony", "antony"},
 {"donald", "don", "donny"},
 {"ronald", "ron", "ronny"},
 {"kenneth", "ken", "kenny"},
 {"kevin", "kev"},
 {"brian", "bryan"},
 {"eric", "erik", "erick"},
 {"mark", "marc", "marcus"},
 {"rebecca", "becky", "becca"},
 {"victoria", "vicky", "vicki", "tori"},
 {"amanda", "mandy"},
 {"melissa", "mel", "missy"},
 {"stephanie", "steph"},
 {"nicole", "nicki", "nikki"},
 {"michelle", "shelly", "michele"},
 {"kimberly", "kim"},
 {"angela", "angie", "angel"},
 {"rachel", "rachael"},
 {"jonathan", "nathaniel", "nate", "nathan"},
 {"zachary", "zach", "zack", "zac"},
 {"jacob", "jake"},
 {"joshua", "josh"},
 {"timothy", "tim", "timmy"},
 {"christopher", "kit"},
 {"margaret", "greta", "rita"},
 {"virginia", "ginny", "ginger"},
 {"penelope", "penny"},
 {"gabriel", "gabe"},
 {"gabriella", "gabby", "ella"},
 {"isabella", "bella", "izzy", "isabel"},
 {"olivia", "liv", "livvy"},
 {"sophia", "sophie", "sofia"},
 {"abigail", "abby", "gail"},
 {"madeline", "maddy", "madeleine", "madelaine"},
 {"eleanor", "ellie", "nora", "nell"},
 {"frederick", "rick"},
 {"lawrence", "larry", "laurence"},
 {"raymond", "ray"},
 {"walter", "walter"},
 {"arthur", "arturo"},
 {"albert", "alberto"},
 {"eugene", "eugenio"},
 {"russell", "rusty", "russ"},
 {"francis", "francisco"},
 {"stephen", "esteban", "stefan", "stefano"},
 {"peter", "pete", "pedro", "pierre"},
 {"paul", "paolo", "pablo"},
 {"george", "jorge", "georgio"},
 {"michael", "miguel", "michel", "mikhail"},
 {"joseph", "jose", "giuseppe", "jozef"},
 {"james", "jaime", "diego", "giacomo"},
 {"john", "juan", "jean", "giovanni", "hans", "jan"},
 {"william", "guillermo", "wilhelm"},
 {"charles", "carlos", "karl", "carlo"},
 {"henry", "enrique", "heinrich", "enrico"},
 {"francis", "francois", "franz"},
]
_NICKNAMES = {}
for _group in _NICKNAME_GROUPS:
    _canon = sorted(_group, key=lambda t: (-len(t), t))[0]
    for _tok in _group:
        _NICKNAMES.setdefault(_tok, _canon)


def _tokens_equivalent(x, y):
    if x == y:
        return True
    if len(x) == 1 and y.startswith(x):
        return True
    if len(y) == 1 and x.startswith(y):
        return True
    return any(x in group and y in group for group in _NICKNAME_GROUPS)


def fold_person(name):
    if not isinstance(name, str):
        return []
    text = "".join(_HOMOGLYPHS.get(ch, ch) for ch in name)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    if "," in text:
        parts = [p.strip() for p in text.split(",", 1)]
        if len(parts) == 2 and all(parts):
            text = parts[1] + " " + parts[0]
    tokens = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    return tokens


def same_person(a, b):
    ta, tb = fold_person(a), fold_person(b)
    if not ta or not tb:
        return False
    if len(ta) == len(tb):
        if all(_tokens_equivalent(x, y) for x, y in zip(ta, tb)):
            return True
        if all(_tokens_equivalent(x, y)
               for x, y in zip(sorted(ta), sorted(tb))):
            return True
    # Initial + surname: "D. Levi" = "Dana Levi" (surname must match
    # exactly or by nickname equivalence, first initial must match).
    if _tokens_equivalent(ta[-1], tb[-1]) and len(ta[-1]) > 1 \
            and ta[0][0] == tb[0][0]:
        if len(ta[0]) == 1 or len(tb[0]) == 1:
            return True
    # Hyphenated / extended surname and added middle names:
    # "Maya Rosen" = "Maya Rosen-Levi" = "Maya Levi-Rosen"; the
    # shorter name's tokens are a subset of the longer one's and the
    # first names are equivalent. Fail-closed: an added surname part
    # never creates a second person for approval purposes.
    if _tokens_equivalent(ta[0], tb[0]):
        small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if len(small) >= 2 and all(
                any(_tokens_equivalent(tok, other) for other in big)
                for tok in small):
            return True
    return False


def owner_is_named(owner):
    """Named individual: >=2 tokens, no placeholder/team words, not an
    email/handle, not initials-only, no digits."""
    if not isinstance(owner, str) or "@" in owner:
        return False
    if any(ch.isdigit() for ch in owner):
        return False
    tokens = fold_person(owner)
    if len(tokens) < 2:
        return False
    if " ".join(tokens) in PLACEHOLDER_OWNERS:
        return False
    if " ".join(tokens) in PLACEHOLDER_NAMES:
        return False
    if any(t in PLACEHOLDER_OWNERS or t in TEAM_WORDS
           or t in PLACEHOLDER_TOKENS for t in tokens):
        return False
    if any(len(t) >= 3 and len(set(t)) == 1 for t in tokens):
        return False  # "Aaa Bbb" style filler
    if len(set(tokens)) == 1:
        return False  # "Rosen Rosen" is not an accountable name
    if all(len(t) == 1 for t in tokens):
        return False
    if any(len(t) < 2 for t in tokens) and len(tokens) == 2:
        return False  # "D L" / "Dana L" is not an accountable name
    return True


def reason_is_substantive(reason):
    if not isinstance(reason, str):
        return False
    text = " ".join(reason.split())
    if len(text) < 40:
        return False
    if text.casefold().rstrip(".") in FILLER_REASONS:
        return False
    words = re.findall(r"[^\W_]+", text.casefold())
    if len(words) < 6 or len(set(words)) < 5:
        return False
    return True


class Gate:
    def __init__(self, now, masked=False):
        self.now = now
        self.masked = masked
        self.findings = []
        self.sensitive = set()
        self.skipped = {}
        self.waivers_applied = []
        self.waivers_rejected = []

    def add(self, rule, subject=None, message="", severity=None,
            integrity=None, details=None):
        default_sev, default_integrity, blast, title, action = RULES[rule]
        self.findings.append({
            "rule": rule,
            "severity": severity or default_sev,
            "integrity": default_integrity if integrity is None else integrity,
            "subject": subject,
            "blast_radius": blast,
            "title": title,
            "message": message or title,
            "details": details or {},
            "waived": False,
            "remediation": action,
        })

    def schema(self, message, subject=None):
        self.add("schema-validation", subject=subject, message=message)

    def skip(self, check, eligible, evaluated, reason):
        entry = self.skipped.setdefault(
            check, {"check": check, "eligible": 0, "evaluated": 0,
                    "reason": reason})
        entry["eligible"] += eligible
        entry["evaluated"] += evaluated

    def register_sensitive(self, value):
        if isinstance(value, str) and value:
            self.sensitive.add(value)


def default_policy():
    pol = {f: spec[0] for f, spec in SCALAR_POLICY.items()}
    pol.update(BOOL_POLICY)
    for field, table in DICT_POLICY.items():
        pol[field] = {s: spec[0] for s, spec in table.items()}
    pol["waivers"] = []
    return pol


def resolve_policy(gate, embedded, override):
    """Merge defaults <- embedded <- --policy file. Hard floors clamp
    and FAIL. Unknown fields rejected (name withheld when masked)."""
    source = "defaults"
    merged = {}
    if isinstance(embedded, dict) and embedded:
        merged.update(embedded)
        source = "embedded"
    if isinstance(override, dict):
        for key, value in override.items():
            if (key in DICT_POLICY and isinstance(value, dict)
                    and isinstance(merged.get(key), dict)):
                combined = dict(merged[key])
                combined.update(value)
                merged[key] = combined
            else:
                merged[key] = value
        source = "policy-file" if source == "defaults" else "policy-file+embedded"
    effective = default_policy()
    for key in merged:
        if key not in POLICY_FIELDS:
            gate.register_sensitive(key)
            shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
            gate.add("policy-validation",
                     message=f"Policy contains {shown}; unknown policy fields are rejected.")
    for field, (default, lo, hi) in SCALAR_POLICY.items():
        if field not in merged:
            continue
        value = merged[field]
        if not is_number(value) or not math.isfinite(value) or abs(value) > MAX_INT:
            gate.add("policy-validation",
                     message=f"Policy {field} must be a finite number.")
            continue
        if value < lo or value > hi:
            gate.add("policy-hard-floor",
                     message=(f"Policy {field}={value} is outside hard bounds "
                              f"[{lo}, {hi}]; clamped to {min(max(value, lo), hi)}."))
            value = min(max(value, lo), hi)
        effective[field] = value
    for field in BOOL_POLICY:
        if field not in merged:
            continue
        value = merged[field]
        if not isinstance(value, bool):
            gate.add("policy-validation",
                     message=f"Policy {field} must be a boolean.")
            continue
        if value is False:
            gate.add("policy-hard-floor",
                     message=f"Policy {field}=false weakens a hard floor; clamped to true.")
            value = True
        effective[field] = value
    for dict_field, table in DICT_POLICY.items():
        raw = merged.get(dict_field)
        if raw is None:
            continue
        if not isinstance(raw, dict):
            gate.add("policy-validation",
                     message=f"Policy {dict_field} must be an object keyed by sensitivity.")
            continue
        for key in raw:
            if key not in table:
                gate.register_sensitive(key)
                shown = "an unknown sensitivity" if gate.masked else f"unknown sensitivity {key!r}"
                gate.add("policy-validation",
                         message=f"Policy {dict_field} contains {shown}.")
        for sens, (default, hi) in table.items():
            if sens not in raw:
                continue
            value = raw[sens]
            if not is_number(value) or not math.isfinite(value) or value <= 0:
                gate.add("policy-validation",
                         message=f"Policy {dict_field}.{sens} must be a positive finite number.")
                continue
            if value > hi:
                gate.add("policy-hard-floor",
                         message=(f"Policy {dict_field}.{sens}={value} exceeds hard "
                                  f"maximum {hi}; clamped to {hi}."))
                value = hi
            effective[dict_field][sens] = value
    waivers = merged.get("waivers", [])
    if not isinstance(waivers, list):
        gate.add("policy-validation", message="Policy waivers must be a list.")
        waivers = []
    if len(waivers) > 1000:
        gate.add("policy-validation", message="Policy waivers list exceeds 1000 entries.")
        waivers = waivers[:1000]
    effective["waivers"] = waivers
    return effective, merged, source


# --------------------------------------------------------------------------
# Schema validation helpers. Each returns a usable value or None and
# records schema-validation findings; evaluation continues fail-closed.
# --------------------------------------------------------------------------

def check_fields(gate, obj, spec, where, subject=None):
    """spec: field -> nullable(bool). Unknown/missing/null checks."""
    if not isinstance(obj, dict):
        gate.schema(f"{where} must be an object.", subject)
        return False
    for key in obj:
        if key not in spec:
            gate.register_sensitive(key)
            shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
            gate.schema(f"{where} contains {shown}.", subject)
    for field, nullable in spec.items():
        if field not in obj:
            if nullable != "optional":
                gate.schema(f"{where} is missing required field {field}.", subject)
        elif obj[field] is None and not nullable:
            gate.schema(f"{where}.{field} must not be null.", subject)
    return True


def v_string(gate, obj, field, where, subject=None, allow_empty=False):
    value = obj.get(field)
    if not isinstance(value, str) or len(value) > MAX_STRING:
        gate.schema(f"{where}.{field} must be a string of at most {MAX_STRING} chars.", subject)
        return None
    if not allow_empty and not value.strip():
        gate.schema(f"{where}.{field} must not be empty.", subject)
        return None
    return value


def v_bool(gate, obj, field, where, subject=None):
    value = obj.get(field)
    if not isinstance(value, bool):
        gate.schema(f"{where}.{field} must be a boolean.", subject)
        return None
    return value


def v_int(gate, obj, field, where, lo, hi, subject=None):
    value = obj.get(field)
    if not is_int(value) or not (lo <= value <= hi):
        gate.schema(f"{where}.{field} must be an integer in [{lo}, {hi}].", subject)
        return None
    return value


def v_number(gate, obj, field, where, lo, hi, subject=None, lo_exclusive=False):
    value = obj.get(field)
    if (not is_number(value) or not math.isfinite(value)
            or value > hi or (value <= lo if lo_exclusive else value < lo)):
        gate.schema(f"{where}.{field} must be a finite number in range.", subject)
        return None
    return float(value)


def v_enum(gate, obj, field, allowed, where, subject=None, aliases=None):
    value = obj.get(field)
    if not isinstance(value, str):
        gate.schema(f"{where}.{field} must be one of {sorted(allowed)}.", subject)
        return None
    norm = value.strip().casefold().replace("-", "_").replace(" ", "_")
    if aliases and norm in aliases:
        norm = aliases[norm]
    elif aliases and value.strip().casefold() in aliases:
        norm = aliases[value.strip().casefold()]
    if norm not in allowed:
        gate.register_sensitive(value)
        shown = "an unrecognized value" if gate.masked else f"unrecognized value {value!r}"
        gate.schema(f"{where}.{field} has {shown}; expected one of {sorted(allowed)}.", subject)
        return None
    if value != norm and not (field == "method"):
        # Non-canonical spelling ("FAIL_OPEN", " ip ") is normalized for
        # checking so evasion gains nothing, but still fails schema.
        gate.schema(f"{where}.{field} value {value!r} is not in canonical form {norm!r}.", subject)
    return norm


def v_ts(gate, obj, field, where, subject=None):
    value = obj.get(field)
    dt = parse_ts(value)
    if dt is None:
        gate.schema(f"{where}.{field} must be a timezone-aware ISO timestamp.", subject)
        return None
    return dt


ENDPOINT_SPEC = {"endpoint_id": False, "method": False, "path": False,
                 "sensitivity": False, "auth_required": False,
                 "owner": False, "records_per_response": False,
                 "contains_pii": False, "expensive": False}
RULE_SPEC = {"rule_id": False, "endpoint_id": False, "algorithm": False,
             "limit": False, "window_seconds": False, "burst_limit": True,
             "keying": False, "cost_weight": False, "mode": False,
             "tier_id": True}
TIER_SPEC = {"tier_id": False, "name": False, "rank": False,
             "requests_per_day": True, "cost_units_per_day": True}
ALLOW_SPEC = {"entry_id": False, "identity_type": False,
              "identity_ref": False, "scope_endpoint_ids": False,
              "owner": False, "approved_by": True, "expires_at": True,
              "bypass_auth": False, "reason": False}
TOP_SPEC = {"generated_at": False, "source_system": False,
            "environment": False, "endpoints": False, "rules": False,
            "counter_store": "optional", "identity": "optional",
            "auth_controls": "optional", "response_behavior": "optional",
            "quota_tiers": False, "global_limits": "optional",
            "allowlist": False, "bot_defense": "optional",
            "observability": "optional", "enforcement_evidence": "optional",
            "declared_summary": "optional", "policy": False}
STORE_SPEC = {"mode": False, "replica_count": False, "atomic": False,
              "ttl_seconds": True, "fail_mode": False, "consistency": False,
              "local_fallback_strict": "optional"}
IDENTITY_SPEC = {"ip_source": False, "trusted_proxy_count": False,
                 "trusted_proxies_configured": False, "header_name": True,
                 "ipv6_prefix_bits": False, "shared_ip_considered": False}
AUTH_SPEC = {"lockout_enabled": False, "lockout_threshold": True,
             "lockout_minutes": True, "progressive_backoff": False,
             "captcha_after_failures": True, "mfa_step_up": False,
             "credential_stuffing_defense": False,
             "breached_password_screening": False,
             "enumeration_safe_responses": False,
             "password_reset_token_expiry_minutes": True,
             "otp_digits": True, "otp_expiry_minutes": True,
             "otp_max_attempts": True, "otp_resend_cooldown_seconds": True,
             "otp_resend_invalidates_previous": "optional",
             "account_recovery_rate_limited": False}
RESPONSE_SPEC = {"status_code": False, "retry_after_header": False,
                 "retry_after_seconds": True, "ratelimit_headers": False,
                 "headers_on_success": False, "error_body_detail": False}
GLOBAL_SPEC = {"requests_per_second": True, "cost_units_per_second": True}
BOT_SPEC = {"challenge_enabled": False, "challenge_type": False,
            "fingerprinting_enabled": False, "bot_score_threshold": True,
            "verified_bot_handling": False}
OBS_SPEC = {"metrics_enabled": False, "alert_on_429_spike": False,
            "alert_threshold_429_per_minute": True, "dashboard": False,
            "owner": False, "runbook_url": True, "log_retention_days": True}
EVIDENCE_SPEC = {"last_tested_at": True, "test_type": False,
                 "observed_429_30d": False, "declared_enforced": False,
                 "last_incident_review_at": True}
SUMMARY_FIELDS = {"total_endpoints", "total_rules", "enforced_rules",
                  "shadow_rules", "sensitive_endpoints",
                  "endpoints_without_enforced_rules", "allowlist_entries",
                  "quota_tiers"}


def _entity_list(gate, export, field):
    value = export.get(field)
    if not isinstance(value, list):
        gate.schema(f"export.{field} must be a list.")
        return []
    if len(value) > MAX_ENTITIES:
        gate.schema(f"export.{field} exceeds {MAX_ENTITIES} entries.")
        return value[:MAX_ENTITIES]
    return value


def _dedupe(gate, records, id_field, label):
    seen, kept = {}, []
    for rec in records:
        rid = rec.get(id_field)
        if rid is None:
            kept.append(rec)
            continue
        if rid in seen:
            gate.add("duplicate-id", subject=rid,
                     message=f"Duplicate {label} id {rid!r}; first copy kept, duplicate ignored for checks.")
            continue
        seen[rid] = rec
        kept.append(rec)
    return kept, seen


def normalize_path(path):
    """Canonical route form for duplicate detection and keyword
    inference: strip query/fragment, percent-decode (bounded,
    repeatedly), NFKC + casefold, collapse duplicate slashes, drop
    matrix params, resolve dot segments, drop trailing slash.
    /V1/AUTH/LOGIN, //v1/auth//login, /v1/auth/%6cogin?x=1 all
    canonicalize to /v1/auth/login."""
    if not isinstance(path, str):
        return ""
    text = path.split("?", 1)[0].split("#", 1)[0]
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    text = unicodedata.normalize("NFKC", text).casefold()
    segments = []
    for seg in text.split("/"):
        seg = seg.split(";", 1)[0].strip()
        if seg in ("", "."):
            continue
        if seg == "..":
            if segments:
                segments.pop()
            continue
        segments.append(seg)
    return "/" + "/".join(segments)


# Keyword -> sensitivities that legitimately serve such a path. The
# declared sensitivity must be in the union of acceptable sets for
# every keyword the normalized path/id carries; relabeling
# /v1/auth/login as write/public therefore fails integrity, while
# /v1/admin/exports declared export (or admin) stays legitimate.
_PATH_KEYWORDS = [
    ({"otp", "totp", "mfa", "2fa", "twofactor", "two-factor"},
     {"otp", "auth"}),
    ({"password-reset", "reset-password", "forgot-password",
      "passwordreset", "forgotpassword", "resetpassword"},
     {"password_reset", "auth"}),
    ({"login", "signin", "sign-in", "signup", "sign-up", "register",
      "registration", "auth", "oauth", "sso", "session", "sessions",
      "logout", "credentials", "credential"},
     {"auth", "password_reset", "otp"}),
    ({"passcode", "pass-code", "magic-link", "magiclink"},
     {"auth", "password_reset", "otp"}),
    ({"internal", "manage"},
     {"admin", "export"}),
    ({"password", "passwd", "pwd"},
     {"auth", "password_reset", "admin"}),
    ({"token", "tokens", "apikey", "api-key", "secret", "secrets"},
     {"auth", "payment", "admin"}),
    ({"admin", "administrator", "backoffice", "superuser",
      "sysadmin", "console"},
     {"admin", "export"}),
    ({"payment", "payments", "billing", "checkout", "charge",
      "charges", "payout", "payouts", "invoice", "invoices",
      "refund", "refunds"},
     {"payment", "admin", "webhook"}),
    ({"export", "exports", "download", "downloads", "dump",
      "data-export"},
     {"export", "admin"}),
    ({"search", "autocomplete", "typeahead"},
     {"search"}),
    ({"webhook", "webhooks"},
     {"webhook", "payment", "auth"}),
    ({"health", "healthz", "readiness", "liveness", "readyz",
      "livez", "ping"},
     {"health", "public", "read"}),
    ({"reset", "forgot", "recovery", "recover"},
     {"password_reset", "auth", "otp"}),
    ({"verify", "verification", "confirm"},
     {"otp", "auth", "password_reset"}),
]
_HEALTH_TOKENS = {"health", "healthz", "readiness", "liveness",
                  "readyz", "livez", "ping"}


def _path_tokens(path, endpoint_id=None):
    tokens = set()
    for raw in (normalize_path(path) if path else "",
                (endpoint_id or "").casefold()):
        for seg in re.split(r"[^a-z0-9]+", raw):
            if seg:
                tokens.add(seg)
        # hyphenated compounds as single tokens too
        for seg in raw.split("/"):
            seg = seg.strip("-_ ")
            if seg:
                tokens.add(seg.replace("_", "-"))
    return tokens


def inferred_sensitivities(path, endpoint_id=None):
    """(acceptable sensitivity set, matched keywords) from path/id."""
    tokens = _path_tokens(path, endpoint_id)
    acceptable, matched = None, []
    for keywords, sens_set in _PATH_KEYWORDS:
        hit = tokens & keywords
        if hit:
            matched.extend(sorted(hit))
            acceptable = set(sens_set) if acceptable is None \
                else acceptable | sens_set
    return acceptable, matched


def is_health_path(path, endpoint_id=None):
    # Path only: an endpoint_id mentioning health cannot turn an
    # arbitrary route into a health probe.
    return bool(_path_tokens(path) & _HEALTH_TOKENS)


def parse_endpoints(gate, export):
    records = []
    for i, raw in enumerate(_entity_list(gate, export, "endpoints")):
        where = f"endpoints[{i}]"
        if not check_fields(gate, raw, ENDPOINT_SPEC, where):
            continue
        eid = v_string(gate, raw, "endpoint_id", where)
        gate.register_sensitive(eid)
        method_raw = raw.get("method")
        method = None
        if isinstance(method_raw, str) and method_raw.strip().upper() in METHODS:
            method = method_raw.strip().upper()
            if method_raw != method:
                gate.schema(f"{where}.method value {method_raw!r} is not canonical {method!r}.", eid)
        else:
            gate.schema(f"{where}.method must be one of {list(METHODS)}.", eid)
        path = v_string(gate, raw, "path", where, eid)
        if path is not None and not path.startswith("/"):
            gate.schema(f"{where}.path must start with '/'.", eid)
        gate.register_sensitive(path)
        owner = v_string(gate, raw, "owner", where, eid)
        gate.register_sensitive(owner)
        rec = {
            "endpoint_id": eid, "method": method, "path": path,
            "sensitivity": v_enum(gate, raw, "sensitivity", SENSITIVITIES,
                                  where, eid, SENS_ALIASES),
            "auth_required": v_bool(gate, raw, "auth_required", where, eid),
            "owner": owner,
            "records_per_response": v_int(gate, raw, "records_per_response",
                                          where, 0, 1_000_000, eid),
            "contains_pii": v_bool(gate, raw, "contains_pii", where, eid),
            "expensive": v_bool(gate, raw, "expensive", where, eid),
        }
        records.append(rec)
    records, by_id = _dedupe(gate, records, "endpoint_id", "endpoint")
    routes = {}
    for rec in records:
        if rec["method"] and rec["path"]:
            key = (rec["method"], normalize_path(rec["path"]))
            if key in routes and routes[key] is not rec:
                gate.add("duplicate-endpoint-route", subject=rec["endpoint_id"],
                         message=f"Endpoints {routes[key]['endpoint_id']!r} and {rec['endpoint_id']!r} both claim {key[0]} {key[1]}.")
            else:
                routes[key] = rec
    return records, by_id


def parse_rules(gate, export, endpoint_ids, tier_ids):
    records = []
    for i, raw in enumerate(_entity_list(gate, export, "rules")):
        where = f"rules[{i}]"
        if not check_fields(gate, raw, RULE_SPEC, where):
            continue
        rid = v_string(gate, raw, "rule_id", where)
        gate.register_sensitive(rid)
        endpoint_id = v_string(gate, raw, "endpoint_id", where, rid)
        gate.register_sensitive(endpoint_id)
        tier_id = raw.get("tier_id")
        if tier_id is not None:
            tier_id = v_string(gate, raw, "tier_id", where, rid)
            gate.register_sensitive(tier_id)
        burst = raw.get("burst_limit")
        if burst is not None:
            burst = v_int(gate, raw, "burst_limit", where, 1, 100_000_000, rid)
        rec = {
            "rule_id": rid, "endpoint_id": endpoint_id,
            "algorithm": v_enum(gate, raw, "algorithm", ALGORITHMS, where,
                                rid, ALGO_ALIASES),
            "limit": v_int(gate, raw, "limit", where, 1, 10_000_000, rid),
            "window_seconds": v_int(gate, raw, "window_seconds", where, 1,
                                    2_592_000, rid),
            "burst_limit": burst,
            "keying": v_enum(gate, raw, "keying", KEYINGS, where, rid,
                             KEYING_ALIASES),
            "cost_weight": v_number(gate, raw, "cost_weight", where, 0,
                                    1000, rid, lo_exclusive=True),
            "mode": v_enum(gate, raw, "mode", MODES, where, rid, MODE_ALIASES),
            "tier_id": tier_id,
        }
        if endpoint_id is not None and endpoint_id not in endpoint_ids:
            gate.add("dangling-reference", subject=rid,
                     message=f"Rule {rid!r} references unknown endpoint {endpoint_id!r}.")
        if tier_id is not None and tier_id not in tier_ids:
            gate.add("dangling-reference", subject=rid,
                     message=f"Rule {rid!r} references unknown quota tier {tier_id!r}.")
        records.append(rec)
    records, _ = _dedupe(gate, records, "rule_id", "rule")
    return records


def parse_tiers(gate, export):
    records = []
    for i, raw in enumerate(_entity_list(gate, export, "quota_tiers")):
        where = f"quota_tiers[{i}]"
        if not check_fields(gate, raw, TIER_SPEC, where):
            continue
        tid = v_string(gate, raw, "tier_id", where)
        gate.register_sensitive(tid)
        name = v_string(gate, raw, "name", where, tid)
        gate.register_sensitive(name)
        req = raw.get("requests_per_day")
        if req is not None:
            req = v_int(gate, raw, "requests_per_day", where, 1, 10**12, tid)
        cost = raw.get("cost_units_per_day")
        if cost is not None:
            cost = v_number(gate, raw, "cost_units_per_day", where, 0,
                            10**12, tid, lo_exclusive=True)
        records.append({"tier_id": tid, "name": name,
                        "rank": v_int(gate, raw, "rank", where, 0, 1000, tid),
                        "requests_per_day": req,
                        "cost_units_per_day": cost})
    records, by_id = _dedupe(gate, records, "tier_id", "quota tier")
    return records, by_id


def parse_allowlist(gate, export, endpoint_ids):
    records = []
    for i, raw in enumerate(_entity_list(gate, export, "allowlist")):
        where = f"allowlist[{i}]"
        if not check_fields(gate, raw, ALLOW_SPEC, where):
            continue
        eid = v_string(gate, raw, "entry_id", where)
        gate.register_sensitive(eid)
        identity_ref = v_string(gate, raw, "identity_ref", where, eid)
        gate.register_sensitive(identity_ref)
        owner = v_string(gate, raw, "owner", where, eid)
        gate.register_sensitive(owner)
        approved_by = raw.get("approved_by")
        if approved_by is not None:
            approved_by = v_string(gate, raw, "approved_by", where, eid)
            gate.register_sensitive(approved_by)
        expires_at = raw.get("expires_at")
        if expires_at is not None:
            expires_at = v_ts(gate, raw, "expires_at", where, eid)
        scope = raw.get("scope_endpoint_ids")
        if not isinstance(scope, list) or len(scope) > MAX_ENTITIES:
            gate.schema(f"{where}.scope_endpoint_ids must be a list of endpoint ids.", eid)
            scope = []
        else:
            clean_scope = []
            for item in scope:
                if not isinstance(item, str) or len(item) > MAX_STRING:
                    gate.schema(f"{where}.scope_endpoint_ids entries must be strings.", eid)
                    continue
                clean_scope.append(item)
                gate.register_sensitive(item)
                if item != "*" and item not in endpoint_ids:
                    gate.add("dangling-reference", subject=eid,
                             message=f"Allowlist entry {eid!r} scopes unknown endpoint {item!r}.")
            scope = clean_scope
        reason = raw.get("reason")
        if not isinstance(reason, str) or len(reason) > 2000:
            gate.schema(f"{where}.reason must be a string.", eid)
            reason = None
        records.append({
            "entry_id": eid,
            "identity_type": v_enum(gate, raw, "identity_type",
                                    ("ip", "cidr", "api_key", "user",
                                     "service", "wildcard"), where, eid),
            "identity_ref": identity_ref, "scope_endpoint_ids": scope,
            "owner": owner, "approved_by": approved_by,
            "expires_at": expires_at,
            "bypass_auth": v_bool(gate, raw, "bypass_auth", where, eid),
            "reason": reason,
        })
    records, _ = _dedupe(gate, records, "entry_id", "allowlist entry")
    return records


def parse_section(gate, export, field, spec, label):
    raw = export.get(field)
    if raw is None:
        if field in export:
            gate.add("missing-evidence-section",
                     message=f"Section {field} ({label}) is null; absent evidence fails closed.")
        return None
    if not check_fields(gate, raw, spec, field):
        return None
    return raw


def _fmt(value):
    if isinstance(value, float):
        if value != 0 and abs(value) < 0.001:
            return f"{value:.3g}"
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return f"{value:,}"


def evaluate(export, policy_override=None, now=None, masked=False):
    now = now or datetime.now(timezone.utc)
    gate = Gate(now, masked=masked)
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    embedded = export.get("policy")
    if embedded is not None and not isinstance(embedded, dict):
        gate.add("policy-validation", message="Embedded policy must be an object.")
        embedded = {}
    policy, attempted_policy, policy_source = resolve_policy(
        gate, embedded if isinstance(embedded, dict) else {}, policy_override)

    check_fields(gate, export, TOP_SPEC, "export")
    source_system = None
    if isinstance(export.get("source_system"), str):
        source_system = v_string(gate, export, "source_system", "export")
        gate.register_sensitive(source_system)
    environment = None
    if "environment" in export and export.get("environment") is not None:
        environment = v_enum(gate, export, "environment", ENVIRONMENTS, "export")
    if environment and environment != "prod":
        gate.add("non-prod-export", severity="warning",
                 message=f"Export environment is {environment!r}, not prod; staging limits prove nothing about production.")
    generated_at = None
    if export.get("generated_at") is not None:
        generated_at = v_ts(gate, export, "generated_at", "export")
    if generated_at is not None:
        age_hours = (now - generated_at).total_seconds() / 3600
        if age_hours > policy["max_export_age_hours"]:
            gate.add("stale-export",
                     message=f"Export generated {_fmt(age_hours)}h ago; policy allows {policy['max_export_age_hours']}h.")
        if age_hours < -policy["future_tolerance_minutes"] / 60:
            gate.add("future-export",
                     message=f"Export generated_at is {_fmt(-age_hours * 60)} minutes in the future.")

    tiers, tier_by_id = parse_tiers(gate, export)
    endpoints, endpoint_by_id = parse_endpoints(gate, export)
    rules = parse_rules(gate, export, set(endpoint_by_id), set(tier_by_id))
    allowlist = parse_allowlist(gate, export, set(endpoint_by_id))

    if not endpoints:
        gate.add("empty-surface",
                 message="Export contains zero endpoints; an empty surface can never pass.")
    elif len(endpoints) < policy["small_surface_warn_below"]:
        gate.add("small-surface",
                 message=f"Only {len(endpoints)} endpoint(s) exported; confirm full API coverage.")

    sections = {}
    section_labels = {
        "counter_store": "counter store", "identity": "client identity",
        "auth_controls": "auth controls", "response_behavior": "429 behavior",
        "global_limits": "global ceiling", "bot_defense": "bot defense",
        "observability": "observability",
        "enforcement_evidence": "enforcement evidence"}
    section_specs = {
        "counter_store": STORE_SPEC, "identity": IDENTITY_SPEC,
        "auth_controls": AUTH_SPEC, "response_behavior": RESPONSE_SPEC,
        "global_limits": GLOBAL_SPEC, "bot_defense": BOT_SPEC,
        "observability": OBS_SPEC, "enforcement_evidence": EVIDENCE_SPEC}
    for field, spec in section_specs.items():
        if field not in export:
            gate.add("missing-evidence-section",
                     message=f"Section {field} ({section_labels[field]}) is absent; absent evidence fails closed.")
            sections[field] = None
        else:
            sections[field] = parse_section(gate, export, field, spec,
                                            section_labels[field])
    present_sections = sum(1 for v in sections.values() if v is not None)

    # ---- counter store / replica multiplier ------------------------------
    store = sections["counter_store"]
    multiplier = 1
    store_mode = fail_mode = None
    replica_count = 1
    if store is not None:
        store_mode = v_enum(gate, store, "mode", STORE_MODES, "counter_store")
        replica_count = v_int(gate, store, "replica_count", "counter_store",
                              1, 100_000) or 1
        atomic = v_bool(gate, store, "atomic", "counter_store")
        ttl = store.get("ttl_seconds")
        if ttl is not None:
            ttl = v_int(gate, store, "ttl_seconds", "counter_store", 0, 2_592_000)
        fail_mode = v_enum(gate, store, "fail_mode", FAIL_MODES, "counter_store")
        consistency = v_enum(gate, store, "consistency",
                             ("strong", "eventual", "none"), "counter_store")
        local = store_mode in ("per_instance_local", "in_memory_single")
        if local and replica_count > 1:
            multiplier = replica_count
        sens_present = any(e["sensitivity"] in SENSITIVE for e in endpoints)
        if store_mode == "none":
            gate.add("counter-store-missing", subject="counter_store",
                     message="Counter store mode is 'none'; declared limits cannot be counted or enforced.")
        if local and replica_count > 1:
            gate.add("local-counter-replica-multiplier", subject="counter_store",
                     severity="error" if sens_present else "warning",
                     message=(f"Counters are per-instance local across {replica_count} replicas; "
                              f"every effective limit is multiplied by {replica_count} "
                              f"(limit x replicas), which the math below already applies."),
                     details={"replica_count": replica_count,
                              "multiplier": multiplier})
        elif local and replica_count == 1:
            gate.add("local-counter-replica-multiplier", subject="counter_store", severity="warning",
                     message="Counters are in-process local; scaling beyond one replica silently multiplies every limit.")
        if atomic is False and store_mode != "none":
            gate.add("counter-not-atomic", subject="counter_store",
                     severity="error" if sens_present else "warning",
                     message="Counter increments are not atomic; concurrent requests race past limits.")
        windows = [r["window_seconds"] for r in rules
                   if r["window_seconds"] and r["mode"] == "enforce"]
        if windows and store_mode != "none":
            longest = max(windows)
            if ttl is None:
                gate.add("counter-ttl-too-short", subject="counter_store", severity="warning",
                         message="Counter TTL is undeclared; cannot verify counters outlive the longest window.",
                         details={"longest_window_seconds": longest})
            elif ttl < longest:
                gate.add("counter-ttl-too-short", subject="counter_store",
                         severity="error" if sens_present else "warning",
                         message=f"Counter TTL {ttl}s is shorter than longest enforced window {longest}s; counters reset mid-window.",
                         details={"ttl_seconds": ttl,
                                  "longest_window_seconds": longest})
        if consistency in ("eventual", "none") and store_mode in SHARED_STORES:
            gate.add("counter-eventual-consistency", subject="counter_store",
                     severity="error" if sens_present else "warning",
                     message=f"Counter consistency is {consistency!r}; bursts overshoot before counters converge, so sensitive limits overshoot exactly under attack.")
        if fail_mode == "fail_open":
            integrity_sens = [e for e in endpoints
                              if e["sensitivity"] in INTEGRITY_SENS]
            if integrity_sens:
                gate.add("fail-open-sensitive", subject="counter_store",
                         message=(f"Limiter fails open with {len(integrity_sens)} auth/payment/admin "
                                  "endpoint(s) present; a store outage removes brute-force protection."))
            elif sens_present:
                gate.add("fail-open", subject="counter_store", severity="error",
                         message="Limiter fails open with sensitive endpoints present.")
            else:
                gate.add("fail-open", subject="counter_store",
                         message="Limiter fails open when the counter store is down.")
        elif fail_mode == "fail_open_with_local_fallback" and sens_present:
            fallback_strict = store.get("local_fallback_strict")
            if fallback_strict is not None and not isinstance(fallback_strict, bool):
                gate.schema("counter_store.local_fallback_strict must be a boolean.")
                fallback_strict = None
            if fallback_strict is True:
                gate.add("fail-open-fallback", subject="counter_store",
                         message="Sensitive endpoints fall back to strict local counters on store outage; replica multiplier math still applies during the outage.")
            else:
                gate.add("fail-open-fallback", subject="counter_store",
                         severity="error",
                         message=("Sensitive endpoints fall back to local counters on store outage but "
                                  "local_fallback_strict is "
                                  + ("false" if fallback_strict is False else "undeclared")
                                  + "; an undeclared-strictness fallback is fail-open with extra steps."))
    else:
        gate.skip("counter-store", 1, 0, "counter_store section missing")

    def rule_daily(rule):
        return rule["limit"] * 86400 / rule["window_seconds"] * multiplier

    def rule_rps(rule):
        return rule["limit"] / rule["window_seconds"] * multiplier

    def valid_rule(rule):
        return (rule["limit"] is not None and rule["window_seconds"]
                and rule["keying"] and rule["mode"])

    enforced = [r for r in rules if valid_rule(r) and r["mode"] == "enforce"]
    rules_by_endpoint = {}
    for rule in rules:
        rules_by_endpoint.setdefault(rule["endpoint_id"], []).append(rule)
    enforced_by_endpoint = {}
    for rule in enforced:
        enforced_by_endpoint.setdefault(rule["endpoint_id"], []).append(rule)

    tier_ids = {t["tier_id"] for t in tiers if t["tier_id"]}

    def dimension_daily(ep, keyings):
        """Worst-case daily cap for one keying dimension, or None.

        A dimension is covered only by a non-tier (universal) rule,
        or -- on an authenticated endpoint -- by tier rules covering
        EVERY tier (the weakest tier binds). Tier-only rules on an
        unauthenticated endpoint cover nobody: unauthenticated
        traffic has no tier. Returns the binding daily cap."""
        rules_dim = [r for r in enforced_by_endpoint.get(ep["endpoint_id"], [])
                     if r["keying"] in keyings]
        universal = [r for r in rules_dim if r["tier_id"] is None]
        if universal:
            return min(rule_daily(r) for r in universal)
        if ep["auth_required"] and tier_ids:
            by_tier = {}
            for r in rules_dim:
                if r["tier_id"] in tier_ids:
                    by_tier.setdefault(r["tier_id"], []).append(r)
            if set(by_tier) == tier_ids:
                return max(min(rule_daily(r) for r in rs)
                           for rs in by_tier.values())
        return None

    def endpoint_daily_cap(ep):
        """Worst-case daily request cap from any keying (scraping)."""
        rules_ep = enforced_by_endpoint.get(ep["endpoint_id"], [])
        universal = [r for r in rules_ep if r["tier_id"] is None]
        if universal:
            return min(rule_daily(r) for r in universal)
        if ep["auth_required"] and tier_ids:
            by_tier = {}
            for r in rules_ep:
                if r["tier_id"] in tier_ids:
                    by_tier.setdefault(r["tier_id"], []).append(r)
            if set(by_tier) == tier_ids:
                return max(min(rule_daily(r) for r in rs)
                           for rs in by_tier.values())
        return None

    def has_universal_coverage(ep):
        return endpoint_daily_cap(ep) is not None

    def is_valid_health(ep):
        return (ep["sensitivity"] == "health"
                and is_health_path(ep["path"])
                and not ep["contains_pii"] and not ep["expensive"]
                and (ep["records_per_response"] or 0) <= 1)

    metrics = {"replica_multiplier": multiplier,
               "endpoints_total": len(endpoints),
               "rules_total": len(rules),
               "rules_enforced": len(enforced),
               "rules_shadow_or_log_only": sum(
                   1 for r in rules if r["mode"] in ("shadow", "log_only")),
               "sections_present": present_sections,
               "sections_total": len(section_specs)}

    # ---- per-endpoint and per-rule checks --------------------------------
    auth_family = [e for e in endpoints
                   if e["sensitivity"] in ("auth", "password_reset", "otp")]
    sensitive_eps = [e for e in endpoints if e["sensitivity"] in SENSITIVE]
    metrics["sensitive_endpoints"] = len(sensitive_eps)
    endpoints_with_enforced = 0
    coverage_denominator = 0
    auth_fully_keyed = 0
    max_scraping = 0.0
    for ep in endpoints:
        eid, sens = ep["endpoint_id"], ep["sensitivity"]
        ep_rules = [r for r in rules_by_endpoint.get(eid, []) if valid_rule(r)]
        ep_enforced = [r for r in ep_rules if r["mode"] == "enforce"]
        health_ok = is_valid_health(ep)
        if sens == "health" and not health_ok:
            gate.add("sensitivity-path-mismatch", subject=eid,
                     message=(f"Endpoint {eid!r} claims health sensitivity but path "
                              f"{ep['path']!r} is not a health/readiness/liveness route"
                              + (" or it carries PII/cost/records" if is_health_path(ep["path"]) else "")
                              + "; health classification cannot exempt a real route from limits."))
        acceptable, matched_keywords = inferred_sensitivities(
            ep["path"], eid)
        if acceptable is not None and sens is not None \
                and sens not in acceptable:
            gate.add("sensitivity-path-mismatch", subject=eid,
                     message=(f"Endpoint {eid!r} path {ep['path']!r} carries keyword(s) "
                              f"{matched_keywords} implying sensitivity in {sorted(acceptable)}, "
                              f"but is declared {sens!r}; relabeling does not remove the abuse surface."),
                     details={"keywords": matched_keywords,
                              "declared": sens,
                              "acceptable": sorted(acceptable)})
        if not health_ok:
            coverage_denominator += 1
            if has_universal_coverage(ep):
                endpoints_with_enforced += 1
            else:
                if ep_enforced:
                    gate.add("tier-only-coverage", subject=eid,
                             integrity=sens in INTEGRITY_SENS,
                             message=(f"Endpoint {eid!r} ({sens}) is covered only by tier-scoped "
                                      f"rule(s) {[r['rule_id'] for r in ep_enforced]}; "
                                      + ("unauthenticated traffic has no tier and is unlimited."
                                         if ep["auth_required"] is False else
                                         "tiers without a rule are unlimited.")))
                gate.add("endpoint-without-enforced-rule", subject=eid,
                         integrity=sens in INTEGRITY_SENS,
                         message=(f"Endpoint {eid!r} ({sens}) has no universal enforced rate-limit rule"
                                  + ("; tier-scoped/shadow/log-only rules do not count as universal coverage."
                                     if ep_rules else ".")))
        if sens in ("admin", "payment", "export") and ep["auth_required"] is False:
            gate.add("unauthenticated-sensitive-endpoint", subject=eid,
                     message=f"Endpoint {eid!r} is {sens} but auth_required is false.")
        if ep["owner"] is not None and not owner_is_named(ep["owner"]):
            gate.add("endpoint-owner-placeholder", subject=eid,
                     severity="error" if sens in SENSITIVE else "warning",
                     message=f"Endpoint {eid!r} owner {ep['owner']!r} is not a named individual.")
        universal_rules = [r for r in ep_enforced if r["tier_id"] is None]
        keyings = {r["keying"] for r in universal_rules}
        if sens in ("auth", "password_reset", "otp"):
            has_account = dimension_daily(ep, ACCOUNT_KEYINGS) is not None
            has_ip = dimension_daily(ep, IP_KEYINGS) is not None
            if has_account and has_ip:
                auth_fully_keyed += 1
            if not has_account:
                gate.add("missing-per-account-limit", subject=eid,
                         message=f"Endpoint {eid!r} ({sens}) has no universal enforced per-account rule; distributed IPs (and tier-less traffic) bypass IP-only/tier-only limits.")
            if not has_ip:
                gate.add("missing-per-ip-limit", subject=eid,
                         integrity=sens in INTEGRITY_SENS,
                         message=f"Endpoint {eid!r} ({sens}) has no universal enforced per-IP rule; password spraying across accounts is uncapped per source.")
        if ep["contains_pii"] and universal_rules and keyings <= {"ip", "none", "global"}:
            gate.add("pii-weak-keying", subject=eid,
                     message=f"Endpoint {eid!r} contains PII but is limited only by {sorted(keyings)}.")
        records = ep["records_per_response"]
        if records == 0 and sens in ("export", "search", "admin"):
            gate.add("records-per-response-implausible", subject=eid,
                     message=f"Endpoint {eid!r} ({sens}) declares 0 records/response; scraping/export throughput cannot be verified and the declaration is not credible for this sensitivity.")
        elif records == 0 and sens in ("public", "read") and ep["contains_pii"]:
            gate.add("records-per-response-implausible", subject=eid,
                     severity="warning",
                     message=f"Endpoint {eid!r} contains PII but declares 0 records/response; throughput math is unverifiable.")
        elif sens == "export" and records is not None and 0 < records < 10:
            gate.add("records-per-response-implausible", subject=eid,
                     message=(f"Endpoint {eid!r} is an export endpoint declaring only {records} "
                              "record(s)/response; bulk export returning near-zero records is "
                              "implausible and understates extraction throughput (waive with "
                              "evidence if this is a single-record export)."))
        # scraping / export throughput: universal cap (weakest tier if
        # tier-complete), never a tier-scoped rule alone
        if sens in DATA_SENS and records:
            daily_cap = endpoint_daily_cap(ep)
            if daily_cap is not None:
                daily_records = daily_cap * records
                max_scraping = max(max_scraping, daily_records)
                if sens == "export":
                    if daily_records > policy["max_export_records_per_day"]:
                        gate.add("export-throughput", subject=eid,
                                 message=(f"Endpoint {eid!r} allows {_fmt(daily_records)} exported "
                                          f"records/day/identity; policy allows "
                                          f"{_fmt(policy['max_export_records_per_day'])}."),
                                 details={"records_per_day": round(daily_records, 2)})
                elif daily_records > policy["max_scraping_records_per_day"]:
                    gate.add("scraping-throughput", subject=eid,
                             message=(f"Endpoint {eid!r} allows {_fmt(daily_records)} records/day/identity "
                                      f"({_fmt(daily_cap)} req/day x "
                                      f"{records} records); policy allows "
                                      f"{_fmt(policy['max_scraping_records_per_day'])}."),
                             details={"records_per_day": round(daily_records, 2)})
            else:
                gate.skip("scraping-throughput", 1, 0,
                          "no universal enforced rule to compute throughput")
        if ep["expensive"] and universal_rules and all(
                (r["cost_weight"] or 1) <= 1 for r in universal_rules):
            gate.add("expensive-endpoint-unweighted", subject=eid,
                     message=f"Endpoint {eid!r} is expensive but every universal enforced rule has cost_weight 1.")
    metrics["endpoints_with_enforced_rule"] = endpoints_with_enforced
    metrics["coverage_denominator"] = coverage_denominator
    metrics["auth_family_endpoints"] = len(auth_family)
    metrics["auth_family_fully_keyed"] = auth_fully_keyed
    metrics["max_scraping_records_per_day"] = round(max_scraping, 2)

    seen_rule_shapes = {}
    for rule in rules:
        rid = rule["rule_id"]
        ep = endpoint_by_id.get(rule["endpoint_id"])
        sens = ep["sensitivity"] if ep else None
        if rule["mode"] in ("shadow", "log_only"):
            gate.add("shadow-mode-not-enforcement", subject=rid,
                     severity="error" if sens in INTEGRITY_SENS and not any(
                         r["mode"] == "enforce" for r in
                         rules_by_endpoint.get(rule["endpoint_id"], []))
                     else "warning",
                     message=f"Rule {rid!r} is in {rule['mode']} mode; it observes abuse, it does not stop it.")
        elif rule["mode"] == "disabled":
            gate.add("disabled-rule", subject=rid,
                     message=f"Rule {rid!r} is disabled.")
        if not valid_rule(rule):
            gate.skip("rule-math", 1, 0, "rule fields invalid")
            continue
        if rule["keying"] in ("none", "global"):
            gate.add("keying-none-or-global", subject=rid,
                     severity="error" if sens in SENSITIVE or sens in (
                         "write", "search") or (ep and (ep["contains_pii"]
                                                        or ep["expensive"]))
                     else "warning",
                     message=f"Rule {rid!r} keys on {rule['keying']!r} on a {sens} endpoint; no per-identity limit exists, so one abuser is indistinguishable from everyone.")
        if rule["keying"] in PAIR_KEYINGS:
            gate.add("keying-pair-not-sufficient", subject=rid,
                     message=f"Rule {rid!r} keys on {rule['keying']!r}; rotating IP or account evades the pair cap.")
        if (ep is not None and ep["auth_required"] is False
                and rule["keying"] in ("user", "api_key", "tenant")):
            gate.add("keying-mismatch-auth", subject=rid,
                     message=(f"Rule {rid!r} keys on {rule['keying']!r} but endpoint "
                              f"{rule['endpoint_id']!r} does not require auth, so that identity is absent/spoofable."))
        if rule["mode"] == "enforce" and sens in SUSTAINED_POLICY:
            rps = rule_rps(rule)
            cap = policy["max_sustained_rps"][sens]
            if rps > cap:
                gate.add("sustained-rate-too-high", subject=rid,
                         message=(f"Rule {rid!r} allows {_fmt(rps)} req/s/identity sustained on a "
                                  f"{sens} endpoint (limit {rule['limit']}/{rule['window_seconds']}s"
                                  + (f" x{multiplier} replicas" if multiplier > 1 else "")
                                  + f"); policy cap is {_fmt(cap)} req/s."),
                         details={"sustained_rps": round(rps, 6), "cap_rps": cap})
        if rule["burst_limit"] is not None:
            ratio = rule["burst_limit"] / rule["limit"]
            if ratio > policy["max_burst_multiplier"]:
                gate.add("burst-allowance-excessive", subject=rid,
                         severity="error" if sens in SENSITIVE else "warning",
                         message=(f"Rule {rid!r} burst_limit {rule['burst_limit']} is {_fmt(ratio)}x its "
                                  f"limit {rule['limit']}; policy allows {_fmt(policy['max_burst_multiplier'])}x."),
                         details={"burst_multiplier": round(ratio, 3)})
            elif rule["burst_limit"] < rule["limit"] \
                    and rule["window_seconds"] < 86400:
                gate.add("burst-below-limit", subject=rid,
                         message=f"Rule {rid!r} burst_limit {rule['burst_limit']} < limit {rule['limit']}.")
        if rule["mode"] == "enforce" and sens in BURST_POLICY:
            # Absolute burst: what one identity may fire instantly.
            # Undeclared burst_limit means the whole window limit can
            # land at once; fixed windows double at the boundary.
            instant = (rule["burst_limit"] if rule["burst_limit"] is not None
                       else rule["limit"]) * multiplier
            if rule["algorithm"] == "fixed_window":
                instant *= 2
            burst_cap = policy["max_burst_per_identity"][sens]
            if instant > burst_cap:
                gate.add("burst-absolute-excessive", subject=rid,
                         message=(f"Rule {rid!r} lets one identity fire {_fmt(instant)} requests "
                                  f"instantly on a {sens} endpoint ("
                                  + (f"burst_limit {rule['burst_limit']}"
                                     if rule["burst_limit"] is not None
                                     else f"limit {rule['limit']}/{rule['window_seconds']}s with no burst cap")
                                  + (f" x{multiplier} replicas" if multiplier > 1 else "")
                                  + f"); policy absolute burst cap is {_fmt(burst_cap)}."),
                         details={"instant_burst": instant,
                                  "cap": burst_cap})
        if rule["algorithm"] == "fixed_window" and sens in SENSITIVE \
                and rule["mode"] == "enforce":
            gate.add("fixed-window-boundary-burst", subject=rid,
                     severity="error" if sens in ("auth", "otp") else "warning",
                     message=(f"Rule {rid!r} uses fixed_window on a {sens} endpoint; "
                              f"boundary burst allows {2 * rule['limit']} requests around the window edge."))
        if sens in SENSITIVE and rule["mode"] == "enforce" \
                and rule["window_seconds"] >= 86400:
            shorter_layer = any(
                other is not rule and other["mode"] == "enforce"
                and other["tier_id"] is None
                and other["window_seconds"]
                and other["window_seconds"] < 86400
                for other in rules_by_endpoint.get(rule["endpoint_id"], [])
                if valid_rule(other))
            max_window = policy["max_sensitive_window_seconds"]
            if rule["window_seconds"] > max_window and not shorter_layer:
                gate.add("window-too-long-sensitive", subject=rid,
                         severity="error",
                         message=(f"Rule {rid!r} window is {rule['window_seconds']}s on a {sens} "
                                  f"endpoint, beyond the policy maximum {max_window}s, with no "
                                  "shorter universal layer; abuse runs for the whole window "
                                  "before the cap binds."))
            elif rule["window_seconds"] > max_window:
                gate.add("window-too-long-sensitive", subject=rid,
                         message=f"Rule {rid!r} window is {rule['window_seconds']}s on a {sens} endpoint (policy maximum {max_window}s); a shorter layer exists, but the long window alone would not stop abuse.")
            elif not shorter_layer:
                gate.add("window-too-long-sensitive", subject=rid,
                         message=(f"Rule {rid!r} is a day-long ({rule['window_seconds']}s) window on a "
                                  f"{sens} endpoint with no shorter universal layer; exactly-86400s "
                                  "windows do not evade the absolute burst cap, and a short-window "
                                  "layer should stop abuse in minutes."))
        shape = (rule["endpoint_id"], rule["keying"], rule["window_seconds"],
                 rule["tier_id"], rule["mode"])
        if shape in seen_rule_shapes:
            other = seen_rule_shapes[shape]
            if other["limit"] == rule["limit"] and other["algorithm"] == rule["algorithm"]:
                gate.add("duplicate-rule", subject=rid,
                         message=f"Rule {rid!r} duplicates rule {other['rule_id']!r} exactly.")
            elif other["limit"] != rule["limit"]:
                gate.add("conflicting-rules", subject=rid,
                         message=(f"Rules {other['rule_id']!r} (limit {other['limit']}) and {rid!r} "
                                  f"(limit {rule['limit']}) share endpoint/keying/window/tier; effective is the minimum."))
        else:
            seen_rule_shapes[shape] = rule

    # ---- client identity quality ------------------------------------------
    identity = sections["identity"]
    if identity is not None:
        ip_source = v_enum(gate, identity, "ip_source", IP_SOURCES, "identity")
        proxy_count = v_int(gate, identity, "trusted_proxy_count", "identity",
                            0, 100)
        proxies_configured = v_bool(gate, identity,
                                    "trusted_proxies_configured", "identity")
        header_name = identity.get("header_name")
        if header_name is not None:
            header_name = v_string(gate, identity, "header_name", "identity")
            gate.register_sensitive(header_name)
        ipv6_bits = v_int(gate, identity, "ipv6_prefix_bits", "identity", 0, 128)
        shared_ip = v_bool(gate, identity, "shared_ip_considered", "identity")
        header_norm = (header_name or "").strip().casefold().replace(
            "_", "-")
        spoofable_header = header_norm in (
            "x-forwarded-for", "x-real-ip", "x-client-ip",
            "true-client-ip", "forwarded", "cf-connecting-ip",
            "x-original-forwarded-for", "x-forwarded",
            "x-azure-clientip", "fastly-client-ip")
        # A declared client-IP header alongside direct_peer with no
        # trusted proxies configured is untrusted-header reading,
        # whatever the header is called: the two claims cannot both
        # be true, and the spoofable reading wins fail-closed.
        # (cf-connecting-ip is exempt only via the verified
        # cf_connecting_ip_verified source, like the other known
        # spoofable headers under a verified trusted chain.)
        untrusted_declared_header = (
            bool(header_norm) and ip_source == "direct_peer"
            and proxies_configured is False and not proxy_count)
        if ip_source in SPOOFABLE_IP_SOURCES or (
                spoofable_header and ip_source not in
                ("trusted_proxy_chain", "cf_connecting_ip_verified")) \
                or untrusted_declared_header:
            gate.add("spoofable-client-ip", subject="identity",
                     message=(f"Client IP source is {ip_source!r}"
                              + (f" via header {header_name!r}" if header_name else "")
                              + " without verified trusted proxies; attackers rotate the header to mint fresh rate-limit identities."))
        if ip_source == "trusted_proxy_chain" and (
                proxies_configured is False or not proxy_count):
            gate.add("trusted-proxy-misconfigured", subject="identity",
                     message="ip_source claims a trusted proxy chain but trusted proxies are not configured / count is zero.")
        # Contradictory identity evidence cannot prove spoofing
        # resistance, however reassuring each field looks alone.
        if ip_source == "cf_connecting_ip_verified":
            if header_norm and header_norm != "cf-connecting-ip":
                gate.add("identity-evidence-inconsistent", subject="identity",
                         message=(f"ip_source claims cf_connecting_ip_verified but header_name is "
                                  f"{header_name!r}, not CF-Connecting-IP; the verified-Cloudflare "
                                  "claim contradicts the header actually read, which is spoofable "
                                  "by anyone who can reach the origin."))
            elif not header_norm:
                gate.add("identity-evidence-inconsistent", subject="identity",
                         severity="warning",
                         message="ip_source claims cf_connecting_ip_verified but header_name is undeclared; name the verified header (CF-Connecting-IP).")
            if proxies_configured is False or not proxy_count:
                gate.add("identity-evidence-inconsistent", subject="identity",
                         message=("ip_source claims cf_connecting_ip_verified but trusted proxies "
                                  f"are {'not configured' if proxies_configured is False else 'configured'} "
                                  f"with trusted_proxy_count={proxy_count}; a verified proxy header "
                                  "with no trusted-proxy configuration is contradictory evidence."))
        if ip_source == "trusted_proxy_chain" and header_norm == "cf-connecting-ip":
            gate.add("identity-evidence-inconsistent", subject="identity",
                     severity="warning",
                     message="ip_source is trusted_proxy_chain but header_name is CF-Connecting-IP; declare cf_connecting_ip_verified if Cloudflare verification is what is enforced.")
        if ip_source in SPOOFABLE_IP_SOURCES and proxies_configured:
            gate.add("identity-evidence-inconsistent", subject="identity",
                     severity="warning",
                     message=f"ip_source is {ip_source!r} (untrusted) yet trusted_proxies_configured is true; the evidence contradicts itself and the untrusted reading wins fail-closed.")
        if (proxies_configured is False and proxy_count
                and ip_source != "cf_connecting_ip_verified"):
            gate.add("identity-evidence-inconsistent", subject="identity",
                     severity="warning",
                     message=f"trusted_proxies_configured is false but trusted_proxy_count is {proxy_count}; contradictory proxy evidence.")
        if ip_source == "direct_peer" and header_norm \
                and not spoofable_header \
                and not untrusted_declared_header:
            gate.add("identity-evidence-inconsistent", subject="identity",
                     severity="warning",
                     message=f"ip_source is direct_peer but header_name {header_name!r} is declared; either the header is read (declare its trust) or it is not (remove it).")
        if ip_source == "direct_peer" and proxy_count:
            gate.add("proxy-ip-collapse", subject="identity",
                     message=f"Client IP is the direct peer but {proxy_count} trusted proxies are declared; per-IP limits collapse to proxy addresses.")
        if ipv6_bits is not None:
            if ipv6_bits > 64:
                gate.add("ipv6-prefix-too-narrow", subject="identity",
                         severity="error" if ipv6_bits >= 128 and sensitive_eps else "warning",
                         message=f"IPv6 keyed at /{ipv6_bits}; rotation within one /64 allocation evades per-IP limits.")
            elif ipv6_bits < 48:
                gate.add("ipv6-prefix-too-broad", subject="identity",
                         message=f"IPv6 keyed at /{ipv6_bits}; unrelated customers share one bucket.")
        if shared_ip is False:
            tight_ip = [r for r in enforced if r["keying"] == "ip"
                        and rule_daily(r) < 1000]
            if tight_ip:
                gate.add("shared-nat-not-considered", subject="identity",
                         message=(f"{len(tight_ip)} tight IP-only rule(s) (<1000/day) with shared_ip_considered=false; "
                                  "carrier-grade NAT users will throttle each other."))
    else:
        gate.skip("client-identity", 1, 0, "identity section missing")

    # ---- auth controls + brute-force / OTP / reset math -------------------
    def min_daily(ep, keyings):
        # Universal-coverage daily cap (tier-only rules do not count
        # for unauthenticated traffic; weakest tier binds otherwise).
        return dimension_daily(ep, keyings)

    auth = sections["auth_controls"]
    auth_vals = {}
    if auth is not None:
        for field in ("lockout_enabled", "progressive_backoff", "mfa_step_up",
                      "credential_stuffing_defense",
                      "breached_password_screening",
                      "enumeration_safe_responses",
                      "account_recovery_rate_limited"):
            auth_vals[field] = v_bool(gate, auth, field, "auth_controls")
        for field, lo, hi in (("lockout_threshold", 1, 10000),
                              ("lockout_minutes", 1, 100000),
                              ("captcha_after_failures", 0, 10000),
                              ("password_reset_token_expiry_minutes", 1, 100000),
                              ("otp_digits", 4, 12),
                              ("otp_expiry_minutes", 1, 100000),
                              ("otp_max_attempts", 1, 10000),
                              ("otp_resend_cooldown_seconds", 0, 86400)):
            value = auth.get(field)
            auth_vals[field] = (v_int(gate, auth, field, "auth_controls", lo, hi)
                                if value is not None else None)
        invalidates = auth.get("otp_resend_invalidates_previous")
        if invalidates is not None and not isinstance(invalidates, bool):
            gate.schema("auth_controls.otp_resend_invalidates_previous must be a boolean.")
            invalidates = None
        auth_vals["otp_resend_invalidates_previous"] = invalidates
    if auth_family and auth is None:
        gate.skip("auth-controls", len(auth_family), 0,
                  "auth_controls section missing")
    if auth_family and auth is not None:
        if auth_vals.get("lockout_enabled") is False:
            gate.add("lockout-missing", subject="auth_controls",
                     message="Account lockout is disabled on an auth surface.")
        elif auth_vals.get("lockout_enabled"):
            threshold, minutes = (auth_vals.get("lockout_threshold"),
                                  auth_vals.get("lockout_minutes"))
            if threshold is None or minutes is None:
                gate.add("lockout-weak", subject="auth_controls", severity="error",
                         message="Lockout is enabled but threshold/duration are undeclared; effectiveness cannot be verified.")
            elif threshold > 20 or minutes < 15:
                gate.add("lockout-weak", subject="auth_controls",
                         message=f"Lockout after {threshold} failures for {minutes} minutes is too weak to bound daily guessing.")
        if auth_vals.get("progressive_backoff") is False:
            gate.add("backoff-missing", subject="auth_controls",
                     message="No progressive backoff between failed auth attempts.")
        captcha_after = auth_vals.get("captcha_after_failures")
        if captcha_after is None or captcha_after > 5:
            gate.add("challenge-after-failures-weak", subject="auth_controls",
                     message=("CAPTCHA/challenge after failures is "
                              + ("undeclared" if captcha_after is None
                                 else f"only after {captcha_after} failures")
                              + "; policy expects <=5."))
        if captcha_after == 0:
            gate.add("implausible-evidence-value", subject="auth_controls",
                     message="captcha_after_failures is 0; challenge-before-any-failure is usually a disabled/placeholder encoding, not a real threshold. Declare the real failure count (1-5) or document always-on challenge via a waiver.")
        if auth_vals.get("mfa_step_up") is False:
            gate.add("mfa-step-up-missing", subject="auth_controls",
                     message="No MFA step-up for risky logins.")
        if auth_vals.get("credential_stuffing_defense") is False:
            gate.add("credential-stuffing-defense-missing", subject="auth_controls",
                     message="No credential-stuffing defense declared for the auth surface.")
        if auth_vals.get("breached_password_screening") is False:
            gate.add("breached-password-screening-missing", subject="auth_controls",
                     message="Passwords are not screened against breached corpora.")
        if auth_vals.get("enumeration_safe_responses") is False:
            gate.add("enumeration-unsafe", subject="auth_controls",
                     message="Auth responses are not enumeration-safe; attackers can harvest valid accounts.")
        if auth_vals.get("account_recovery_rate_limited") is False:
            gate.add("account-recovery-not-rate-limited", subject="auth_controls",
                     message="Account recovery flow is not rate limited.")

    lockout_daily_cap = None
    if (auth_vals.get("lockout_enabled") and auth_vals.get("lockout_threshold")
            and auth_vals.get("lockout_minutes")):
        lockout_daily_cap = (auth_vals["lockout_threshold"] * 1440
                             / max(auth_vals["lockout_minutes"], 1))
    metrics["lockout_daily_cap_per_account"] = (
        round(lockout_daily_cap, 2) if lockout_daily_cap else None)

    for ep in auth_family:
        eid, sens = ep["endpoint_id"], ep["sensitivity"]
        account_daily = min_daily(ep, ACCOUNT_KEYINGS)
        ip_daily = min_daily(ep, IP_KEYINGS)
        if sens == "auth":
            if account_daily is not None:
                effective = account_daily
                if lockout_daily_cap is not None:
                    effective = min(effective, lockout_daily_cap)
                metrics.setdefault("login_attempts_per_day_per_account", {})[eid] = round(effective, 2)
                if effective > policy["max_login_attempts_per_day_per_account"]:
                    gate.add("brute-force-account-rate", subject=eid,
                             message=(f"Endpoint {eid!r} allows {_fmt(effective)} login attempts/day/account "
                                      f"(rule math {_fmt(account_daily)}/day"
                                      + (f", lockout cap {_fmt(lockout_daily_cap)}/day" if lockout_daily_cap else "")
                                      + f"); policy allows {_fmt(policy['max_login_attempts_per_day_per_account'])}."),
                             details={"attempts_per_day": round(effective, 2)})
            else:
                gate.skip("brute-force-account-math", 1, 0,
                          "no per-account rule; attempts unbounded")
            if ip_daily is not None:
                metrics.setdefault("login_attempts_per_day_per_ip", {})[eid] = round(ip_daily, 2)
                if ip_daily > policy["max_login_attempts_per_day_per_ip"]:
                    gate.add("brute-force-ip-rate", subject=eid,
                             message=(f"Endpoint {eid!r} allows {_fmt(ip_daily)} login attempts/day/IP; "
                                      f"policy allows {_fmt(policy['max_login_attempts_per_day_per_ip'])}."),
                             details={"attempts_per_day": round(ip_daily, 2)})
            else:
                gate.skip("brute-force-ip-math", 1, 0,
                          "no per-IP rule; attempts unbounded")
        elif sens == "password_reset":
            if account_daily is not None:
                metrics.setdefault("reset_per_day_per_account", {})[eid] = round(account_daily, 2)
                if account_daily > policy["max_password_reset_per_day_per_account"]:
                    gate.add("password-reset-rate-account", subject=eid,
                             message=(f"Endpoint {eid!r} allows {_fmt(account_daily)} reset emails/day/account "
                                      f"(email bombing); policy allows {_fmt(policy['max_password_reset_per_day_per_account'])}."),
                             details={"per_day": round(account_daily, 2)})
            if ip_daily is not None and ip_daily > policy["max_password_reset_per_day_per_ip"]:
                gate.add("password-reset-rate-ip", subject=eid,
                         message=(f"Endpoint {eid!r} allows {_fmt(ip_daily)} reset requests/day/IP; "
                                  f"policy allows {_fmt(policy['max_password_reset_per_day_per_ip'])}."),
                         details={"per_day": round(ip_daily, 2)})
    # Cross-endpoint aggregation: rotating between login/reset
    # channels must not multiply the daily budget. Lockout is NOT
    # credited across endpoints (per-channel counters are the
    # fail-closed assumption); per-endpoint math above still credits it.
    login_eps = [e for e in auth_family if e["sensitivity"] == "auth"]
    for label, eps, keyings, cap, metric_key in (
            ("login attempts/day/account", login_eps, ACCOUNT_KEYINGS,
             policy["max_login_attempts_per_day_per_account"],
             "aggregate_login_attempts_per_day_per_account"),
            ("login attempts/day/IP", login_eps, IP_KEYINGS,
             policy["max_login_attempts_per_day_per_ip"],
             "aggregate_login_attempts_per_day_per_ip")):
        dailies = [dimension_daily(e, keyings) for e in eps]
        if eps and all(d is not None for d in dailies):
            total = sum(dailies)
            metrics[metric_key] = round(total, 2)
            if len(eps) >= 2 and total > cap:
                gate.add("aggregate-auth-rate", subject="auth_controls",
                         message=(f"Aggregate {label} across {len(eps)} auth endpoints is "
                                  f"{_fmt(total)}/day ({' + '.join(_fmt(d) for d in dailies)}); "
                                  f"policy allows {_fmt(cap)}/day in total. Per-endpoint "
                                  "compliance does not bound channel rotation."),
                         details={"aggregate_per_day": round(total, 2),
                                  "endpoints": len(eps)})
        elif len(eps) >= 2:
            gate.skip("aggregate-auth-math", len(eps),
                      sum(1 for d in dailies if d is not None),
                      "some auth endpoints lack universal dimension coverage; aggregate unbounded")
    reset_eps = [e for e in auth_family if e["sensitivity"] == "password_reset"]
    for label, keyings, cap, metric_key in (
            ("reset emails/day/account", ACCOUNT_KEYINGS,
             policy["max_password_reset_per_day_per_account"],
             "aggregate_reset_per_day_per_account"),
            ("reset requests/day/IP", IP_KEYINGS,
             policy["max_password_reset_per_day_per_ip"],
             "aggregate_reset_per_day_per_ip")):
        dailies = [dimension_daily(e, keyings) for e in reset_eps]
        if reset_eps and all(d is not None for d in dailies):
            total = sum(dailies)
            metrics[metric_key] = round(total, 2)
            if len(reset_eps) >= 2 and total > cap:
                gate.add("aggregate-issuance-rate", subject="auth_controls",
                         message=(f"Aggregate {label} across {len(reset_eps)} reset endpoints is "
                                  f"{_fmt(total)}/day; policy allows {_fmt(cap)}/day in total "
                                  "(email bombing via channel rotation)."),
                         details={"aggregate_per_day": round(total, 2),
                                  "endpoints": len(reset_eps)})
    if reset_eps and auth is not None:
        expiry = auth_vals.get("password_reset_token_expiry_minutes")
        if expiry is None or expiry > 60:
            gate.add("password-reset-token-expiry", subject="auth_controls",
                     message=("Password-reset token expiry is "
                              + ("undeclared" if expiry is None else f"{expiry} minutes")
                              + "; policy expects <=60 minutes, single-use."))
    otp_eps = [e for e in auth_family if e["sensitivity"] == "otp"]
    if otp_eps:
        digits = auth_vals.get("otp_digits")
        expiry_min = auth_vals.get("otp_expiry_minutes")
        max_attempts = auth_vals.get("otp_max_attempts")
        cooldown = auth_vals.get("otp_resend_cooldown_seconds")
        if auth is None or digits is None or expiry_min is None \
                or max_attempts is None:
            gate.add("otp-controls-missing", subject="auth_controls",
                     message="OTP endpoint(s) present but digits/expiry/max-attempts are not all declared; undeclared OTP controls fail closed.")
            gate.skip("otp-guessing-math", len(otp_eps), 0,
                      "OTP controls undeclared")
        else:
            if expiry_min > policy["max_otp_expiry_minutes"]:
                gate.add("otp-expiry-excessive", subject="auth_controls",
                         message=(f"OTP codes live {expiry_min} minutes; policy allows "
                                  f"{policy['max_otp_expiry_minutes']} minutes. Long-lived codes "
                                  "widen the guessing window and overlap resends."))
            invalidates = auth_vals.get("otp_resend_invalidates_previous")
            if invalidates is not True:
                gate.add("otp-resend-not-invalidating", subject="auth_controls",
                         message=("otp_resend_invalidates_previous is "
                                  + ("false" if invalidates is False else "undeclared")
                                  + "; without invalidation on resend, every resent code stays "
                                  "valid until expiry and guessing probability multiplies by "
                                  "the number of concurrently valid codes."))
            if max_attempts > policy["max_otp_attempts_per_code"]:
                gate.add("otp-attempts-excessive", subject="auth_controls",
                         message=f"OTP allows {max_attempts} attempts per code; policy allows {policy['max_otp_attempts_per_code']}.")
            if digits < 6:
                gate.add("otp-short-code", subject="auth_controls",
                         message=(f"OTP codes are {digits} digits; codes shorter "
                                  "than 6 digits have a small guessing space "
                                  "even when attempt/expiry caps keep the "
                                  "computed probability inside policy."))
            if cooldown is None or cooldown < 30:
                gate.add("otp-resend-cooldown-weak", subject="auth_controls",
                         severity="error" if cooldown == 0 else "warning",
                         message=("OTP resend cooldown is "
                                  + ("undeclared" if cooldown is None else f"{cooldown}s")
                                  + "; policy expects >=30s."))
            invalidates = auth_vals.get("otp_resend_invalidates_previous")
            if invalidates is True:
                concurrent_codes = 1
            elif cooldown:
                concurrent_codes = max(
                    1, math.ceil(expiry_min * 60 / cooldown))
            else:
                concurrent_codes = max(1, expiry_min * 60)
            metrics["otp_concurrent_codes"] = concurrent_codes
            otp_codes_total = 0.0
            otp_daily_prob_total = 0.0
            otp_aggregate_known = True
            for ep in otp_eps:
                eid = ep["endpoint_id"]
                account_rules = [r for r in enforced_by_endpoint.get(eid, [])
                                 if r["keying"] in ACCOUNT_KEYINGS
                                 and r["tier_id"] is None]
                expiry_seconds = expiry_min * 60
                # Each concurrently valid code carries its own attempt
                # budget; the account rule caps total guesses in the
                # expiry window regardless of how many codes live.
                attempts_in_expiry = max_attempts * concurrent_codes
                if account_rules:
                    attempts_in_expiry = min(
                        attempts_in_expiry,
                        min(r["limit"] * math.ceil(expiry_seconds
                                                   / r["window_seconds"])
                            * multiplier for r in account_rules))
                space = 10 ** digits
                prob = min(1.0, attempts_in_expiry / space)
                account_daily = min_daily(ep, ACCOUNT_KEYINGS)
                codes_per_day = 86400 / cooldown if cooldown else float("inf")
                if account_daily is not None:
                    codes_per_day = min(codes_per_day, account_daily)
                daily_prob = min(1.0, max_attempts * codes_per_day / space) \
                    if math.isfinite(codes_per_day) else 1.0
                metrics.setdefault("otp_guess_probability", {})[eid] = prob
                metrics.setdefault("otp_daily_guess_probability", {})[eid] = daily_prob
                if math.isfinite(codes_per_day):
                    otp_codes_total += codes_per_day
                else:
                    otp_aggregate_known = False
                otp_daily_prob_total += daily_prob
                if prob > policy["max_otp_guess_probability"]:
                    gate.add("otp-guessing-probability", subject=eid,
                             message=(f"Endpoint {eid!r}: {_fmt(attempts_in_expiry)} guesses against a "
                                      f"{digits}-digit code within {expiry_min}min expiry = "
                                      f"{prob:.3%} success probability; policy allows "
                                      f"{policy['max_otp_guess_probability']:.3%}."),
                             details={"probability": prob})
                if daily_prob > policy["max_otp_daily_guess_probability"]:
                    gate.add("otp-guessing-probability", subject=eid,
                             message=(f"Endpoint {eid!r}: daily OTP guessing probability "
                                      f"{daily_prob:.3%} ({max_attempts} attempts x "
                                      f"{_fmt(codes_per_day) if math.isfinite(codes_per_day) else 'unbounded'} codes/day "
                                      f"against {digits} digits); policy allows "
                                      f"{policy['max_otp_daily_guess_probability']:.3%}/day."),
                             details={"daily_probability": daily_prob})

            if otp_aggregate_known:
                metrics["aggregate_otp_codes_per_day_per_account"] = round(
                    otp_codes_total, 2)
                if otp_codes_total > policy["max_otp_codes_per_day_per_account"]:
                    gate.add("aggregate-issuance-rate", subject="auth_controls",
                             message=(f"Aggregate OTP issuance is {_fmt(otp_codes_total)} codes/day/account "
                                      f"across {len(otp_eps)} OTP endpoint(s); policy allows "
                                      f"{_fmt(policy['max_otp_codes_per_day_per_account'])}/day in total."),
                             details={"aggregate_per_day": round(otp_codes_total, 2),
                                      "endpoints": len(otp_eps)})
            metrics["aggregate_otp_daily_guess_probability"] = min(
                1.0, otp_daily_prob_total)
            if len(otp_eps) >= 2 and otp_daily_prob_total > \
                    policy["max_otp_daily_guess_probability"]:
                gate.add("otp-guessing-probability", subject="auth_controls",
                         message=(f"Aggregate daily OTP guessing probability across {len(otp_eps)} "
                                  f"OTP endpoints is {otp_daily_prob_total:.3%}; policy allows "
                                  f"{policy['max_otp_daily_guess_probability']:.3%}/day in total."),
                         details={"daily_probability": otp_daily_prob_total})

    # ---- 429 response behavior ---------------------------------------------
    response = sections["response_behavior"]
    if response is not None:
        status = v_int(gate, response, "status_code", "response_behavior",
                       100, 599)
        retry_after = v_bool(gate, response, "retry_after_header",
                             "response_behavior")
        retry_seconds = response.get("retry_after_seconds")
        if retry_seconds is not None:
            retry_seconds = v_int(gate, response, "retry_after_seconds",
                                  "response_behavior", 0, 2_592_000)
        rl_headers = v_bool(gate, response, "ratelimit_headers",
                            "response_behavior")
        success_headers = v_bool(gate, response, "headers_on_success",
                                 "response_behavior")
        body_detail = v_enum(gate, response, "error_body_detail",
                             ("minimal", "verbose", "verbose_internal",
                              "stack_trace"), "response_behavior")
        if status is not None and status != 429:
            gate.add("response-status-not-429", subject="response_behavior",
                     integrity=status == 200,
                     message=f"Throttled requests return HTTP {status}, not 429"
                             + ("; returning 200 hides abuse from clients and monitoring." if status == 200 else "."))
        if retry_after is False:
            gate.add("retry-after-missing", subject="response_behavior",
                     severity="error" if policy["require_retry_after"] else "warning",
                     message="429 responses do not carry Retry-After.")
        elif retry_after:
            windows = [r["window_seconds"] for r in enforced]
            if retry_seconds is None:
                gate.add("retry-after-inconsistent", subject="response_behavior",
                         message="Retry-After header claimed but retry_after_seconds is undeclared.")
            elif retry_seconds == 0:
                gate.add("retry-after-inconsistent", subject="response_behavior", severity="error",
                         message="Retry-After is 0 seconds; clients retry immediately.")
            elif windows and retry_seconds > max(windows):
                gate.add("retry-after-inconsistent", subject="response_behavior",
                         severity="error" if retry_seconds >= 43200 else "warning",
                         message=f"Retry-After {retry_seconds}s exceeds the longest enforced window {max(windows)}s.")
            if retry_seconds is not None and retry_seconds >= 43200:
                gate.add("implausible-evidence-value", subject="response_behavior",
                         severity="error",
                         message=(f"Retry-After is {retry_seconds}s (>=12h); telling every throttled "
                                  "client to wait half a day or more is not a credible limiter "
                                  "configuration and breaks legitimate retry behavior."))
            elif retry_seconds is not None and retry_seconds > 3600:
                gate.add("implausible-evidence-value", subject="response_behavior",
                         message=f"Retry-After is {retry_seconds}s (>1h); verify this matches a real daily-quota window rather than a placeholder.")
        if rl_headers is False:
            gate.add("ratelimit-headers-missing", subject="response_behavior",
                     severity="error" if policy["require_ratelimit_headers"] else "warning",
                     message="RateLimit headers are not emitted on throttled responses.")
        if success_headers is False:
            gate.add("success-headers-missing", subject="response_behavior",
                     message="No rate-limit headers on successful responses.")
        if body_detail in ("verbose_internal", "stack_trace"):
            gate.add("error-body-leaks-internals", subject="response_behavior",
                     message=f"429 error body detail is {body_detail!r}; internals leak to abusers.")
        elif body_detail == "verbose":
            gate.add("error-body-leaks-internals", subject="response_behavior", severity="warning",
                     message="429 error body is verbose; verify it reveals no rule/store internals.")
    else:
        gate.skip("response-behavior", 1, 0, "response_behavior section missing")

    # ---- quota tiers + global ceiling --------------------------------------
    expensive_eps = [e for e in endpoints if e["expensive"]]
    if not tiers:
        gate.add("quota-tiers-missing", subject="quota_tiers",
                 message="No quota tiers exported; per-plan caps cannot be audited.")
    ranked = [t for t in tiers if t["rank"] is not None]
    ranks_seen = {}
    for tier in ranked:
        if tier["rank"] in ranks_seen:
            gate.add("quota-tier-nonmonotonic", subject=tier["tier_id"],
                     message=f"Tiers {ranks_seen[tier['rank']]!r} and {tier['tier_id']!r} share rank {tier['rank']}.")
        ranks_seen[tier["rank"]] = tier["tier_id"]
    ordered = sorted(ranked, key=lambda t: t["rank"])
    for lower, higher in zip(ordered, ordered[1:]):
        for field in ("requests_per_day", "cost_units_per_day"):
            lo_v, hi_v = lower[field], higher[field]
            if lo_v is not None and hi_v is not None and hi_v < lo_v:
                gate.add("quota-tier-nonmonotonic", subject=higher["tier_id"],
                         message=(f"Tier {higher['tier_id']!r} (rank {higher['rank']}) has lower "
                                  f"{field} ({_fmt(hi_v)}) than tier {lower['tier_id']!r} "
                                  f"(rank {lower['rank']}, {_fmt(lo_v)})."))
    for tier in tiers:
        tid = tier["tier_id"]
        is_free = (tier["name"] or "").strip().casefold() in (
            "free", "trial", "hobby", "starter") or (
            ordered and tier is ordered[0] and tier["rank"] == ordered[0]["rank"])
        is_top = bool(ordered) and tier["rank"] == ordered[-1]["rank"]
        if tier["requests_per_day"] is None:
            gate.add("quota-unlimited-tier", subject=tid,
                     severity="error" if is_free or is_top else "warning",
                     message=(f"Tier {tid!r} has unlimited requests_per_day"
                              + ("; an unlimited top/enterprise tier is an unbounded cost and abuse liability." if is_top and not is_free else ".")))
        elif is_free and tier["requests_per_day"] > policy["max_free_tier_requests_per_day"]:
            gate.add("quota-free-tier-excessive", subject=tid, severity="error",
                     message=(f"Free/lowest tier {tid!r} allows {_fmt(tier['requests_per_day'])} "
                              f"requests/day; policy allows {_fmt(policy['max_free_tier_requests_per_day'])}. "
                              "Free-tier farming economics must stay negative."))
        if expensive_eps and tier["cost_units_per_day"] is None:
            gate.add("quota-cost-cap-missing", subject=tid,
                     message=f"Tier {tid!r} has no cost_units_per_day while {len(expensive_eps)} expensive endpoint(s) exist.")
    if tiers and enforced:
        max_cost_rule = max(enforced, key=lambda r: r["cost_weight"] or 1)
        burn = {}
        for tier in tiers:
            if tier["cost_units_per_day"]:
                per_minute = (max_cost_rule["cost_weight"] or 1) \
                    * rule_rps(max_cost_rule) * 60
                if per_minute > 0:
                    burn[tier["tier_id"]] = round(
                        tier["cost_units_per_day"] / per_minute, 2)
        metrics["quota_exhaustion_minutes_at_max_cost_rule"] = burn
    global_limits = sections["global_limits"]
    global_rps = None
    if global_limits is not None:
        global_rps = global_limits.get("requests_per_second")
        if global_rps is not None:
            global_rps = v_number(gate, global_limits, "requests_per_second",
                                  "global_limits", 0, 10**9, lo_exclusive=True)
        global_cost = global_limits.get("cost_units_per_second")
        if global_cost is not None:
            global_cost = v_number(gate, global_limits,
                                   "cost_units_per_second", "global_limits",
                                   0, 10**12, lo_exclusive=True)
        if global_rps is None and global_cost is None:
            gate.add("global-ceiling-missing", subject="global_limits",
                     severity="error" if sensitive_eps else "warning",
                     message="Global limits section declares neither a request nor a cost ceiling; there is no last line of defense for cost/availability.")
        elif global_rps is not None and global_rps > policy["max_global_ceiling_rps"]:
            gate.add("global-ceiling-excessive", subject="global_limits",
                     severity="error",
                     message=(f"Global ceiling {_fmt(global_rps)} req/s exceeds policy maximum "
                              f"{_fmt(policy['max_global_ceiling_rps'])} req/s by "
                              f"{_fmt(global_rps / policy['max_global_ceiling_rps'])}x; a ceiling "
                              "that can never bind is not a ceiling."))
        metrics["global_ceiling_rps"] = global_rps
    else:
        gate.skip("global-ceiling", 1, 0, "global_limits section missing")

    # ---- allowlist / bypass --------------------------------------------------
    def parse_network(entry):
        ref = (entry["identity_ref"] or "").strip()
        if entry["identity_type"] == "cidr":
            try:
                return ipaddress.ip_network(ref, strict=False)
            except ValueError:
                gate.schema(
                    f"Allowlist entry {entry['entry_id']!r} identity_ref is not a valid CIDR network.",
                    entry["entry_id"])
                return None
        if entry["identity_type"] == "ip":
            try:
                return ipaddress.ip_network(
                    ipaddress.ip_address(ref))
            except ValueError:
                gate.schema(
                    f"Allowlist entry {entry['entry_id']!r} identity_ref is not a valid IP address.",
                    entry["entry_id"])
                return None
        return None

    def scope_sensitivities(scope):
        return {endpoint_by_id[s]["sensitivity"] for s in scope
                if s in endpoint_by_id}

    for entry in allowlist:
        eid = entry["entry_id"]
        ref = (entry["identity_ref"] or "").strip()
        scope = entry["scope_endpoint_ids"]
        # The unspecified address (0.0.0.0 / ::, in any spelling, or
        # as a /32//128) is wildcard-class: it names no real host
        # and in several stacks matches any source.
        unspecified_ref = False
        if entry["identity_type"] in ("ip", "cidr"):
            addr_part, _, prefix_part = ref.partition("/")
            if not prefix_part or prefix_part in ("32", "128"):
                try:
                    unspecified_ref = ipaddress.ip_address(
                        addr_part).is_unspecified
                except ValueError:
                    unspecified_ref = False
        if entry["identity_type"] == "wildcard" or unspecified_ref \
                or ref in ("*", "0.0.0.0/0", "::/0", "all"):
            gate.add("allowlist-wildcard", subject=eid,
                     message=f"Allowlist entry {eid!r} is a wildcard identity; everyone bypasses limits.")
        if "*" in scope:
            gate.add("allowlist-wildcard", subject=eid,
                     message=f"Allowlist entry {eid!r} scopes every endpoint ('*').")
        if entry["bypass_auth"]:
            gate.add("allowlist-bypass-auth", subject=eid,
                     message=f"Allowlist entry {eid!r} bypasses authentication, not just rate limits.")
        if entry["expires_at"] is None:
            gate.add("allowlist-no-expiry", subject=eid,
                     message=f"Allowlist entry {eid!r} has no expiry; bypasses must expire and be re-approved.")
        else:
            days_left = (entry["expires_at"] - now).total_seconds() / 86400
            if days_left < 0:
                gate.add("allowlist-expired", subject=eid,
                         message=f"Allowlist entry {eid!r} expired {_fmt(-days_left)} days ago but is still exported.")
            elif days_left > policy["allowlist_max_days"]:
                gate.add("allowlist-expiry-too-long", subject=eid,
                         message=(f"Allowlist entry {eid!r} lives another {_fmt(days_left)} days; "
                                  f"policy allows {_fmt(policy['allowlist_max_days'])}."))
        if entry["owner"] is not None and not owner_is_named(entry["owner"]):
            gate.add("allowlist-owner-placeholder", subject=eid,
                     message=f"Allowlist entry {eid!r} owner {entry['owner']!r} is not a named individual.")
        approver = entry["approved_by"]
        if not approver or not owner_is_named(approver) or (
                entry["owner"] and same_person(approver, entry["owner"])):
            gate.add("allowlist-self-approved", subject=eid,
                     message=(f"Allowlist entry {eid!r} is "
                              + ("unapproved" if not approver else
                                 "approved by its owner or a non-individual")
                              + "; bypasses need independent approval."))
        network = parse_network(entry)
        entry["_network"] = network
        if network is not None and entry["identity_type"] == "cidr":
            prefix = network.prefixlen
            is_v6 = network.version == 6
            sens_scope = scope_sensitivities(scope) or (
                set(SENSITIVE) if "*" in scope else set())
            auth_scoped = bool(sens_scope & {"auth", "password_reset", "otp"})
            sensitive_scoped = bool(sens_scope & SENSITIVE)
            if auth_scoped:
                # A broad network exempt from login/reset/OTP limits
                # is a credential-stuffing free pass.
                error_below, warn_below = (56, 64) if is_v6 else (24, 28)
            elif sensitive_scoped:
                error_below, warn_below = (48, 56) if is_v6 else (20, 24)
            else:
                error_below, warn_below = (32, 48) if is_v6 else (13, 16)
            if prefix < warn_below:
                gate.add("allowlist-broad-network", subject=eid,
                         severity="error" if prefix < error_below else "warning",
                         message=(f"Allowlist entry {eid!r} exempts {ref} (/{prefix}, "
                                  f"{_fmt(network.num_addresses)} addresses) scoped to "
                                  f"{sorted(sens_scope) or 'non-sensitive'} endpoints; "
                                  + ("auth-family scope demands a narrow network."
                                     if auth_scoped else
                                     "that is a huge exempt network.")),
                         details={"prefix": prefix,
                                  "addresses": network.num_addresses})
        if entry["reason"] is not None and not reason_is_substantive(entry["reason"]):
            gate.add("allowlist-reason-weak", subject=eid,
                     message=f"Allowlist entry {eid!r} reason is filler or too thin to audit.")
        scoped_sensitive = [s for s in scope
                            if endpoint_by_id.get(s, {}).get("sensitivity")
                            in SENSITIVE]
        scoped_auth = [s for s in scope
                       if endpoint_by_id.get(s, {}).get("sensitivity")
                       in ("auth", "password_reset", "otp")]
        covers_all = bool(endpoints) and set(scope) >= {
            e["endpoint_id"] for e in endpoints if e["endpoint_id"]}
        if covers_all or len(scoped_sensitive) >= 3 or len(scoped_auth) >= 3:
            gate.add("allowlist-scope-too-broad", subject=eid,
                     severity="error",
                     message=(f"Allowlist entry {eid!r} bypasses "
                              + ("every endpoint" if covers_all else
                                 f"{len(scope)} endpoints including {len(scoped_sensitive)} sensitive")
                              + f" {scoped_sensitive}; a bypass that broad nullifies the limiter."))
        elif len(scope) > 1 and scoped_sensitive:
            gate.add("allowlist-scope-too-broad", subject=eid,
                     message=(f"Allowlist entry {eid!r} bypasses {len(scope)} endpoints including "
                              f"sensitive {scoped_sensitive}; scope bypasses minimally."))
        if not scope:
            gate.add("allowlist-scope-too-broad", subject=eid, severity="error",
                     message=f"Allowlist entry {eid!r} has an empty scope; ambiguous bypass scope fails closed.")

    # Aggregate allowlist scope per identity: splitting one identity
    # into many single-endpoint entries is one broad bypass.
    identity_groups = {}
    for entry in allowlist:
        ref_norm = (entry["identity_ref"] or "").strip().casefold()
        if entry.get("_network") is not None:
            ref_norm = str(entry["_network"])
        key = (entry["identity_type"], ref_norm)
        identity_groups.setdefault(key, []).append(entry)
    all_endpoint_ids = {e["endpoint_id"] for e in endpoints
                        if e["endpoint_id"]}
    for (itype, ref_norm), entries in identity_groups.items():
        if len(entries) < 2:
            continue
        union_scope = set()
        for entry in entries:
            union_scope.update(entry["scope_endpoint_ids"])
        union_sensitive = [s for s in union_scope
                           if endpoint_by_id.get(s, {}).get("sensitivity")
                           in SENSITIVE]
        union_auth = [s for s in union_scope
                      if endpoint_by_id.get(s, {}).get("sensitivity")
                      in ("auth", "password_reset", "otp")]
        covers_all = bool(all_endpoint_ids) and union_scope >= all_endpoint_ids
        if covers_all or len(union_sensitive) >= 3 or len(union_auth) >= 2:
            gate.add("allowlist-aggregate-scope",
                     subject=entries[0]["entry_id"], severity="error",
                     message=(f"Allowlist identity {ref_norm!r} is split across {len(entries)} "
                              f"entries whose scopes union to {len(union_scope)} endpoints "
                              f"({len(union_sensitive)} sensitive, {len(union_auth)} auth-family)"
                              + (" covering every endpoint" if covers_all else "")
                              + "; split entries do not narrow the bypass."),
                     details={"entries": len(entries),
                              "union_endpoints": len(union_scope),
                              "union_sensitive": len(union_sensitive)})
        elif len(union_sensitive) >= 2:
            gate.add("allowlist-aggregate-scope",
                     subject=entries[0]["entry_id"], severity="warning",
                     message=(f"Allowlist identity {ref_norm!r} across {len(entries)} entries "
                              f"unions to {len(union_scope)} endpoints including sensitive "
                              f"{sorted(union_sensitive)}; review the aggregate scope."))
    # CIDR union per endpoint: many narrow networks that union to a
    # broad exempt range are a broad exempt range.
    for ep in endpoints:
        eid = ep["endpoint_id"]
        for version in (4, 6):
            networks = [entry["_network"] for entry in allowlist
                        if entry.get("_network") is not None
                        and entry["_network"].version == version
                        and (eid in entry["scope_endpoint_ids"]
                             or "*" in entry["scope_endpoint_ids"])]
            if len(networks) < 2:
                continue
            union_addresses = sum(
                net.num_addresses
                for net in ipaddress.collapse_addresses(networks))
            sens = ep["sensitivity"]
            if sens in ("auth", "password_reset", "otp"):
                limit_addresses = 256 if version == 4 else 2 ** 64
            elif sens in SENSITIVE:
                limit_addresses = 4096 if version == 4 else 2 ** 80
            else:
                limit_addresses = 65536 if version == 4 else 2 ** 96
            if union_addresses > limit_addresses:
                gate.add("allowlist-broad-network", subject=eid,
                         severity="error",
                         message=(f"Allowlist networks scoped to endpoint {eid!r} ({sens}) union to "
                                  f"{_fmt(union_addresses)} IPv{version} addresses across "
                                  f"{len(networks)} entries; splitting a broad range into "
                                  "narrow CIDRs does not narrow the exemption."),
                         details={"union_addresses": union_addresses,
                                  "entries": len(networks)})
    for entry in allowlist:
        entry.pop("_network", None)

    # ---- bot defense ---------------------------------------------------------
    bot = sections["bot_defense"]
    public_abuse_surface = [e for e in endpoints
                            if e["auth_required"] is False
                            and e["sensitivity"] in
                            ("auth", "password_reset", "otp", "search", "public")]
    if bot is not None:
        challenge = v_bool(gate, bot, "challenge_enabled", "bot_defense")
        challenge_type = v_enum(gate, bot, "challenge_type",
                                ("none", "captcha", "proof_of_work",
                                 "managed_challenge", "behavioral"),
                                "bot_defense")
        fingerprinting = v_bool(gate, bot, "fingerprinting_enabled",
                                "bot_defense")
        threshold = bot.get("bot_score_threshold")
        if threshold is not None:
            threshold = v_number(gate, bot, "bot_score_threshold",
                                 "bot_defense", 0, 1, lo_exclusive=True)
        verified = v_enum(gate, bot, "verified_bot_handling",
                          ("allow_verified", "rate_limited", "block_all",
                           "allow_all"), "bot_defense")
        if public_abuse_surface and (challenge is False
                                     or challenge_type == "none"):
            gate.add("bot-challenge-missing", subject="bot_defense",
                     severity="error" if any(
                         e["sensitivity"] in ("auth", "otp", "password_reset")
                         for e in public_abuse_surface) else "warning",
                     message=(f"No bot challenge on {len(public_abuse_surface)} public abuse-prone "
                              "endpoint(s) (auth/search/reset)."))
        if fingerprinting is False and public_abuse_surface:
            gate.add("bot-fingerprinting-missing", subject="bot_defense",
                     message="No bot fingerprinting/signal collection on the public surface.")
        if threshold is not None and (threshold >= 0.99 or threshold <= 0.05):
            gate.add("implausible-evidence-value", subject="bot_defense",
                     severity="error" if threshold >= 1.0 or threshold <= 0.01
                     else "warning",
                     message=(f"bot_score_threshold is {threshold}; a threshold at the extreme "
                              "of the score range challenges essentially everyone or no one "
                              "and is not a credible tuned value."))
        if fingerprinting and threshold is None and bot.get("bot_score_threshold") is None:
            gate.add("bot-threshold-missing", subject="bot_defense",
                     message="Bot fingerprinting is enabled but bot_score_threshold is undeclared.")
        if verified in ("allow_all", "allow_verified"):
            gate.add("verified-bot-allow-all", subject="bot_defense",
                     severity="error" if verified == "allow_all" else "warning",
                     message=f"Verified bots handling is {verified!r}; crawlers must stay rate limited.")
    else:
        gate.skip("bot-defense", 1, 0, "bot_defense section missing")

    # ---- observability -------------------------------------------------------
    obs = sections["observability"]
    obs_owner = None
    if obs is not None:
        metrics_on = v_bool(gate, obs, "metrics_enabled", "observability")
        alert_on = v_bool(gate, obs, "alert_on_429_spike", "observability")
        alert_threshold = obs.get("alert_threshold_429_per_minute")
        if alert_threshold is not None:
            alert_threshold = v_int(gate, obs,
                                    "alert_threshold_429_per_minute",
                                    "observability", 1, 10**9)
        dashboard = v_bool(gate, obs, "dashboard", "observability")
        obs_owner = v_string(gate, obs, "owner", "observability")
        gate.register_sensitive(obs_owner)
        runbook = obs.get("runbook_url")
        if runbook is not None:
            runbook = v_string(gate, obs, "runbook_url", "observability")
            gate.register_sensitive(runbook)
        retention = obs.get("log_retention_days")
        if retention is not None:
            retention = v_int(gate, obs, "log_retention_days",
                              "observability", 0, 36500)
        if metrics_on is False:
            gate.add("metrics-missing", subject="observability",
                     message="Rate-limit metrics are disabled.")
        if alert_on is False:
            gate.add("alert-missing", subject="observability",
                     severity="error" if sensitive_eps else "warning",
                     message="No alert on 429/abuse spikes.")
        elif alert_on and alert_threshold is None:
            gate.add("alert-threshold-missing", subject="observability",
                     message="429 spike alert is enabled but its threshold is undeclared.")
        if alert_threshold is not None:
            ceiling_per_minute = global_rps * 60 if global_rps else None
            if alert_threshold > 10_000_000 or (
                    ceiling_per_minute
                    and alert_threshold > ceiling_per_minute):
                gate.add("implausible-evidence-value", subject="observability",
                         severity="error",
                         message=(f"429 alert threshold is {_fmt(alert_threshold)}/minute"
                                  + (f", above the global ceiling of {_fmt(ceiling_per_minute)}/minute"
                                     if ceiling_per_minute else "")
                                  + "; the alert can never fire before the ceiling binds, "
                                  "so it is decorative."))
            elif alert_threshold > 1_000_000:
                gate.add("implausible-evidence-value", subject="observability",
                         message=f"429 alert threshold is {_fmt(alert_threshold)}/minute; verify this is a tuned value, not a placeholder.")
        if dashboard is False:
            gate.add("dashboard-missing", subject="observability",
                     message="No abuse dashboard.")
        if obs_owner is not None and not owner_is_named(obs_owner):
            gate.add("observability-owner-placeholder", subject="observability",
                     message=f"Observability owner {obs_owner!r} is not a named individual.")
        if not runbook:
            gate.add("runbook-missing", subject="observability",
                     severity="error" if sensitive_eps else "warning",
                     message="No abuse-response runbook linked.")
        elif not runbook.strip().casefold().startswith(("https://", "http://")):
            gate.add("implausible-evidence-value", subject="observability",
                     severity="error",
                     message=("Runbook URL does not use http(s) scheme; javascript:/data:/"
                              "schemeless values are not a reachable runbook and must never "
                              "be rendered as a link."))
        if retention is None:
            gate.add("log-retention-short", subject="observability",
                     message="Abuse log retention is undeclared.")
        elif retention < policy["min_log_retention_days"]:
            gate.add("log-retention-short", subject="observability",
                     severity="error" if retention < 7 else "warning",
                     message=(f"Abuse logs retained {retention} days; policy minimum is "
                              f"{policy['min_log_retention_days']} days."))
    else:
        gate.skip("observability", 1, 0, "observability section missing")

    # ---- enforcement evidence ------------------------------------------------
    evidence = sections["enforcement_evidence"]
    if evidence is not None:
        last_tested = evidence.get("last_tested_at")
        if last_tested is not None:
            last_tested = v_ts(gate, evidence, "last_tested_at",
                               "enforcement_evidence")
        test_type = v_enum(gate, evidence, "test_type",
                           ("load", "integration", "manual", "none"),
                           "enforcement_evidence")
        observed = v_int(gate, evidence, "observed_429_30d",
                         "enforcement_evidence", 0, 10**12)
        declared_enforced = v_bool(gate, evidence, "declared_enforced",
                                   "enforcement_evidence")
        review = evidence.get("last_incident_review_at")
        if review is not None:
            review = v_ts(gate, evidence, "last_incident_review_at",
                          "enforcement_evidence")
        if last_tested is None or test_type == "none":
            gate.add("enforcement-evidence-missing", subject="enforcement_evidence",
                     message="Enforcement has never been tested (no last_tested_at / test_type none); config alone is not proof.")
        else:
            age_days = (now - last_tested).total_seconds() / 86400
            if age_days < -1:
                gate.add("enforcement-test-stale", subject="enforcement_evidence", severity="error",
                         message="Enforcement test timestamp is in the future.")
            elif age_days > policy["max_enforcement_test_age_days"]:
                gate.add("enforcement-test-stale", subject="enforcement_evidence",
                         message=(f"Last enforcement test was {_fmt(age_days)} days ago; policy allows "
                                  f"{policy['max_enforcement_test_age_days']} days."))
            elif age_days > policy["max_enforcement_test_age_days"] * 0.75:
                gate.add("enforcement-test-stale", subject="enforcement_evidence", severity="warning",
                         message=f"Last enforcement test was {_fmt(age_days)} days ago, nearing the {policy['max_enforcement_test_age_days']}-day policy limit.")
            metrics["enforcement_test_age_days"] = round(age_days, 2)
        if test_type == "manual":
            gate.add("enforcement-test-weak", subject="enforcement_evidence",
                     message="Enforcement evidence is manual-only; automate 429 assertions.")
        if declared_enforced and observed == 0 and public_abuse_surface:
            gate.add("observed-429-zero", subject="enforcement_evidence",
                     message="Declared enforced but zero 429s observed in 30d on a public surface; verify counting actually triggers.")
        if declared_enforced is False and enforced:
            gate.add("enforcement-evidence-missing", subject="enforcement_evidence", severity="warning",
                     message="Evidence declares enforcement off while enforced rules exist; export is internally inconsistent.")
        if review is None:
            gate.add("implausible-evidence-value", subject="enforcement_evidence",
                     message="last_incident_review_at is undeclared; abuse incidents must be reviewed on a cadence, and undeclared review evidence fails closed as a warning.")
        else:
            review_age = (now - review).total_seconds() / 86400
            metrics["incident_review_age_days"] = round(review_age, 2)
            if review_age < -1:
                gate.add("implausible-evidence-value", subject="enforcement_evidence",
                         severity="error",
                         message="last_incident_review_at is in the future; evidence timestamps must be real.")
            elif review_age > 730:
                gate.add("implausible-evidence-value", subject="enforcement_evidence",
                         severity="error",
                         message=f"Last incident review was {_fmt(review_age)} days ago (>2 years); abuse posture has not been reviewed in any meaningful cadence.")
            elif review_age > 365:
                gate.add("implausible-evidence-value", subject="enforcement_evidence",
                         message=f"Last incident review was {_fmt(review_age)} days ago (>1 year); review the abuse posture.")
        metrics["observed_429_30d"] = observed
    else:
        gate.skip("enforcement-evidence", 1, 0,
                  "enforcement_evidence section missing")

    # ---- declared summary cross-check ---------------------------------------
    recomputed_summary = {
        "total_endpoints": len(endpoints),
        "total_rules": len(rules),
        "enforced_rules": len([r for r in rules if r["mode"] == "enforce"]),
        "shadow_rules": metrics["rules_shadow_or_log_only"],
        "sensitive_endpoints": len(sensitive_eps),
        "endpoints_without_enforced_rules": coverage_denominator
        - endpoints_with_enforced,
        "allowlist_entries": len(allowlist),
        "quota_tiers": len(tiers),
    }
    declared = export.get("declared_summary")
    if declared is None:
        gate.add("missing-declared-summary",
                 message="No declared_summary exported; exporter drift cannot be cross-checked.")
        gate.skip("declared-summary", len(SUMMARY_FIELDS), 0,
                  "declared_summary absent/null")
    elif not isinstance(declared, dict):
        gate.schema("export.declared_summary must be an object or null.")
    else:
        evaluated_fields = 0
        for key in declared:
            if key not in SUMMARY_FIELDS:
                gate.register_sensitive(key)
                shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
                gate.schema(f"declared_summary contains {shown}.")
        for field in sorted(SUMMARY_FIELDS):
            if field not in declared:
                continue
            evaluated_fields += 1
            value = declared[field]
            if not is_int(value) or value < 0 or value > MAX_INT:
                gate.schema(f"declared_summary.{field} must be a non-negative integer.")
                continue
            if value != recomputed_summary[field]:
                gate.add("declared-summary-mismatch",
                         message=(f"declared_summary.{field}={value} but recomputation from raw "
                                  f"entities gives {recomputed_summary[field]}; the exporter's "
                                  "aggregates cannot be trusted."),
                         details={"field": field, "declared": value,
                                  "recomputed": recomputed_summary[field]})
        if evaluated_fields < len(SUMMARY_FIELDS):
            gate.add("missing-declared-summary", severity="warning",
                     message=(f"Declared summary covers only {evaluated_fields}/"
                              f"{len(SUMMARY_FIELDS)} fields; absent fields cannot be cross-checked."))
            gate.skip("declared-summary", len(SUMMARY_FIELDS),
                      evaluated_fields, "summary fields absent")

    # ---- waivers ---------------------------------------------------------------
    owner_map = {}
    for ep in endpoints:
        if ep["endpoint_id"]:
            owner_map[ep["endpoint_id"]] = ep["owner"]
    for rule in rules:
        if rule["rule_id"]:
            owner_map[rule["rule_id"]] = owner_map.get(rule["endpoint_id"])
    for entry in allowlist:
        if entry["entry_id"]:
            owner_map[entry["entry_id"]] = entry["owner"]
    for tier in tiers:
        if tier["tier_id"]:
            owner_map[tier["tier_id"]] = obs_owner
    for section in section_specs:
        owner_map[section] = obs_owner
    owner_map["quota_tiers"] = obs_owner
    known_subjects = set(owner_map)

    waiver_spec = {"rule": False, "subject_id": "optional", "reason": False,
                   "requested_by": False, "approved_by": False,
                   "expires_at": False}
    seen_waivers = set()
    for raw_waiver in policy["waivers"]:
        if not isinstance(raw_waiver, dict):
            gate.add("waiver-invalid", message="Waiver entry is not an object.")
            gate.waivers_rejected.append({"rule": None, "subject_id": None,
                                          "reason": "not an object"})
            continue
        for key in raw_waiver:
            if key not in waiver_spec:
                gate.register_sensitive(key)
                shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
                gate.add("waiver-invalid",
                         message=f"Waiver contains {shown}.")
        rule_id = raw_waiver.get("rule")
        subject_id = raw_waiver.get("subject_id")
        reason = raw_waiver.get("reason")
        requested_by = raw_waiver.get("requested_by")
        approved_by = raw_waiver.get("approved_by")
        for person in (requested_by, approved_by, subject_id):
            gate.register_sensitive(person)
        label = rule_id if isinstance(rule_id, str) else None
        def reject(why):
            gate.waivers_rejected.append({"rule": label,
                                          "subject_id": subject_id,
                                          "reason": why})
        if not isinstance(rule_id, str) or rule_id not in RULES:
            gate.add("waiver-unknown-rule", subject=subject_id,
                     message=f"Waiver references unknown rule {rule_id!r}.")
            reject("unknown rule")
            continue
        if subject_id is not None and not isinstance(subject_id, str):
            gate.add("waiver-invalid", message="Waiver subject_id must be a string or null.")
            reject("subject_id not a string")
            continue
        if subject_id is not None and subject_id not in known_subjects:
            gate.add("waiver-invalid", subject=subject_id,
                     message=f"Waiver subject {subject_id!r} is not a known endpoint/rule/tier/allowlist/section id.")
            reject("unknown subject")
            continue
        if rule_id in UNWAIVABLE:
            gate.add("waiver-invalid", subject=subject_id,
                     message=f"Rule {rule_id!r} is an integrity rule and can never be waived.")
            reject("integrity rule unwaivable")
            continue
        key = (rule_id, subject_id)
        if key in seen_waivers:
            gate.add("waiver-invalid", subject=subject_id,
                     message=f"Duplicate waiver for rule {rule_id!r} subject {subject_id!r}.")
            reject("duplicate waiver")
            continue
        seen_waivers.add(key)
        expires = parse_ts(raw_waiver.get("expires_at"))
        if expires is None:
            gate.add("waiver-invalid", subject=subject_id,
                     message="Waiver expires_at must be a timezone-aware timestamp.")
            reject("bad expiry")
            continue
        days = (expires - now).total_seconds() / 86400
        if days <= 0:
            gate.add("waiver-invalid", subject=subject_id,
                     message="Waiver is already expired.")
            reject("expired")
            continue
        if days > policy["waiver_max_days"]:
            gate.add("waiver-invalid", subject=subject_id,
                     message=(f"Waiver lives {_fmt(days)} days; policy allows "
                              f"{policy['waiver_max_days']}."))
            reject("over-long")
            continue
        if not reason_is_substantive(reason):
            gate.add("waiver-filler-reason", subject=subject_id,
                     message=f"Waiver for {rule_id!r} has a filler/thin reason.")
            reject("filler reason")
            continue
        if not owner_is_named(requested_by) or not owner_is_named(approved_by):
            gate.add("waiver-self-approval", subject=subject_id,
                     message="Waiver requester and approver must both be named individuals.")
            reject("unnamed requester/approver")
            continue
        subject_owner = owner_map.get(subject_id) if subject_id else obs_owner
        if same_person(requested_by, approved_by) or (
                subject_owner and same_person(approved_by, subject_owner)):
            gate.add("waiver-self-approval", subject=subject_id,
                     message=(f"Waiver for {rule_id!r} is approved by its requester or the "
                              "subject owner; independent approval required."))
            reject("self-approval")
            continue
        matched = [f for f in gate.findings
                   if f["rule"] == rule_id and not f["waived"]
                   and not f["integrity"]
                   and (subject_id is None or f["subject"] == subject_id)]
        if not matched:
            reject("no matching unwaived finding")
            continue
        if subject_id is None:
            gate.add("waiver-unscoped",
                     message=f"Waiver for {rule_id!r} has no subject_id and covers every subject.")
        for finding in matched:
            finding["waived"] = True
        gate.waivers_applied.append({
            "rule": rule_id, "subject_id": subject_id,
            "requested_by": requested_by, "approved_by": approved_by,
            "expires_at": expires.isoformat(), "findings_waived": len(matched)})

    # ---- verdict + remediation -------------------------------------------------
    unwaived_errors = [f for f in gate.findings
                       if f["severity"] == "error" and not f["waived"]]
    waived = [f for f in gate.findings if f["waived"]]
    unwaived_warnings = [f for f in gate.findings
                         if f["severity"] == "warning" and not f["waived"]]
    if unwaived_errors:
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif unwaived_warnings:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"
    severity_rank = {"error": 0, "warning": 1}
    remediation = sorted(
        [f for f in gate.findings if not f["waived"]],
        key=lambda f: (severity_rank[f["severity"]], -f["blast_radius"],
                       f["rule"], str(f["subject"])))
    remediation_plan = [{
        "rule": f["rule"], "subject": f["subject"],
        "severity": f["severity"], "blast_radius": f["blast_radius"],
        "action": f["remediation"],
    } for f in remediation]
    fingerprint = compute_fingerprint(export, policy, attempted_policy)
    report = {
        "tool": "rate-limit-abuse-defense-guard",
        "version": VERSION,
        "verdict": verdict,
        "fingerprint": fingerprint,
        "policy_source": policy_source,
        "source_system": source_system,
        "environment": environment,
        "generated_at": generated_at.isoformat() if generated_at else None,
        "evaluated_at": now.isoformat(),
        "metrics": metrics,
        "recomputed_summary": recomputed_summary,
        "coverage": {
            "endpoints_with_enforced_rule":
                f"{endpoints_with_enforced}/{coverage_denominator}",
            "auth_family_fully_keyed":
                f"{auth_fully_keyed}/{len(auth_family)}",
            "evidence_sections_present":
                f"{present_sections}/{len(section_specs)}",
        },
        "findings": gate.findings,
        "finding_counts": {
            "total": len(gate.findings),
            "errors": sum(1 for f in gate.findings if f["severity"] == "error"),
            "warnings": sum(1 for f in gate.findings if f["severity"] == "warning"),
            "integrity": sum(1 for f in gate.findings if f["integrity"]),
            "waived": len(waived),
            "unwaived_errors": len(unwaived_errors),
        },
        "waivers_applied": gate.waivers_applied,
        "waivers_rejected": gate.waivers_rejected,
        "skipped_checks": sorted(gate.skipped.values(),
                                 key=lambda s: s["check"]),
        "remediation_plan": remediation_plan,
        "effective_policy": {k: v for k, v in policy.items()
                             if k != "waivers"},
    }
    if masked:
        report = mask_report(report, gate.sensitive)
    return report


def _canon(node):
    """Canonical, order-insensitive encoding. Int/float/bool distinct."""
    if node is None:
        return "null"
    if node is True:
        return "true"
    if node is False:
        return "false"
    if isinstance(node, int):
        return f"int:{node}"
    if isinstance(node, float):
        return f"float:{node!r}"
    if isinstance(node, str):
        return "str:" + json.dumps(node, ensure_ascii=False)
    if isinstance(node, list):
        return "list:[" + ",".join(sorted(_canon(v) for v in node)) + "]"
    if isinstance(node, dict):
        return "dict:{" + ",".join(
            json.dumps(k, ensure_ascii=False) + "=" + _canon(node[k])
            for k in sorted(node)) + "}"
    return "other:" + repr(node)


def compute_fingerprint(export, effective_policy, attempted_policy):
    payload = _canon({"export": export,
                      "effective_policy": effective_policy,
                      "attempted_policy": attempted_policy})
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mask_report(report, sensitive):
    """Pseudonymize registered sensitive strings everywhere in values.
    Structural keys are never rewritten; the fingerprint is replaced."""
    salt = secrets.token_hex(16)
    values = sorted({v for v in sensitive if isinstance(v, str) and v},
                    key=len, reverse=True)

    def pseudo(value):
        digest = hashlib.sha256((salt + "\0" + value).encode()).hexdigest()
        return "masked-" + digest[:10]

    replacements = []
    for value in values:
        token = pseudo(value)
        variants = {value, repr(value)[1:-1]}
        for variant in variants:
            if variant:
                replacements.append((variant, token))
    replacements.sort(key=lambda pair: len(pair[0]), reverse=True)

    def mask_string(text):
        for variant, token in replacements:
            if variant not in text:
                continue
            if text == variant:
                return token
            # Token-boundary replacement so an id like "error" cannot
            # corrupt unrelated words, while dotted ids still match.
            pattern = re.compile(
                r"(?<![A-Za-z0-9_])" + re.escape(variant)
                + r"(?![A-Za-z0-9_])")
            text = pattern.sub(token, text)
        return text

    structural = {"tool", "version", "verdict", "fingerprint",
                  "policy_source", "source_system", "environment",
                  "generated_at", "evaluated_at", "metrics",
                  "recomputed_summary", "coverage", "findings",
                  "finding_counts", "waivers_applied", "waivers_rejected",
                  "skipped_checks", "remediation_plan", "effective_policy",
                  "rule", "severity", "integrity", "subject",
                  "blast_radius", "title", "message", "details", "waived",
                  "remediation", "total", "errors", "warnings", "masked",
                  # sensitivity + policy + metric vocabulary is structural
                  "public", "read", "search", "write", "auth",
                  "password_reset", "otp", "payment", "admin", "export",
                  "webhook", "max_sustained_rps", "replica_multiplier",
                  "endpoints_total", "rules_total", "rules_enforced",
                  "rules_shadow_or_log_only", "sections_present",
                  "sections_total", "sensitive_endpoints",
                  "endpoints_with_enforced_rule", "auth_family_endpoints",
                  "auth_family_fully_keyed", "max_scraping_records_per_day",
                  "lockout_daily_cap_per_account",
                  "login_attempts_per_day_per_account",
                  "login_attempts_per_day_per_ip",
                  "reset_per_day_per_account", "otp_guess_probability",
                  "otp_daily_guess_probability",
                  "quota_exhaustion_minutes_at_max_cost_rule",
                  "global_ceiling_rps", "enforcement_test_age_days",
                  "observed_429_30d", "total_endpoints", "total_rules",
                  "enforced_rules", "shadow_rules",
                  "endpoints_without_enforced_rules", "allowlist_entries",
                  "quota_tiers", "auth_family_fully_keyed",
                  "evidence_sections_present", "check", "eligible",
                  "evaluated", "reason", "subject_id", "requested_by",
                  "approved_by", "expires_at", "findings_waived",
                  "action", "unwaived_errors", "waived", "integrity",
                  "field", "declared", "recomputed",
                  "max_burst_per_identity", "coverage_denominator",
                  "aggregate_login_attempts_per_day_per_account",
                  "aggregate_login_attempts_per_day_per_ip",
                  "aggregate_reset_per_day_per_account",
                  "aggregate_reset_per_day_per_ip",
                  "aggregate_otp_codes_per_day_per_account",
                  "aggregate_otp_daily_guess_probability",
                  "otp_concurrent_codes", "incident_review_age_days",
                  "keywords", "acceptable", "instant_burst", "cap",
                  "prefix", "addresses", "entries", "union_endpoints",
                  "union_sensitive", "union_addresses",
                  "aggregate_per_day", "health"}
    structural |= set(SCALAR_POLICY) | set(BOOL_POLICY)
    sensitive_set = set(values)

    def walk(node):
        if isinstance(node, dict):
            return {(pseudo(key) if key in sensitive_set
                     and key not in structural else key): walk(value)
                    for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        if isinstance(node, str):
            return mask_string(node)
        return node

    masked = walk(report)
    masked["fingerprint"] = "masked"
    masked["masked"] = True
    return masked


def render_text(report):
    counts = report["finding_counts"]
    lines = [
        f"verdict: {report['verdict']}",
        f"fingerprint: {report['fingerprint']}",
        (f"policy_source: {report['policy_source']}  "
         f"generated_at: {report['generated_at']}  "
         f"evaluated_at: {report['evaluated_at']}"),
        (f"endpoints: {report['metrics']['endpoints_total']} "
         f"({report['metrics']['sensitive_endpoints']} sensitive), "
         f"enforced-rule coverage "
         f"{report['coverage']['endpoints_with_enforced_rule']}, "
         f"auth fully keyed {report['coverage']['auth_family_fully_keyed']}, "
         f"evidence sections {report['coverage']['evidence_sections_present']}"),
        (f"rules: {report['metrics']['rules_total']} total, "
         f"{report['metrics']['rules_enforced']} enforced, "
         f"{report['metrics']['rules_shadow_or_log_only']} shadow/log-only, "
         f"replica multiplier x{report['metrics']['replica_multiplier']}"),
        (f"findings: {counts['total']} ({counts['errors']} errors, "
         f"{counts['warnings']} warnings, {counts['integrity']} integrity, "
         f"{counts['waived']} waived)"),
    ]
    for finding in report["findings"]:
        tag = "WAIVED " if finding["waived"] else ""
        subject = f" [{finding['subject']}]" if finding["subject"] else ""
        lines.append(f"- {tag}{finding['severity'].upper()} "
                     f"{finding['rule']}{subject}: {finding['message']}")
    if report["skipped_checks"]:
        lines.append("skipped checks (honest denominators):")
        for skip in report["skipped_checks"]:
            lines.append(f"  - {skip['check']}: evaluated "
                         f"{skip['evaluated']}/{skip['eligible']} ({skip['reason']})")
    if report["remediation_plan"]:
        lines.append("remediation plan (severity, then blast radius):")
        for i, item in enumerate(report["remediation_plan"], 1):
            subject = f" [{item['subject']}]" if item["subject"] else ""
            lines.append(f"  {i}. {item['rule']}{subject}: {item['action']}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="rate_limit_guard.py",
        description="Offline rate-limit / abuse-defense configuration gate.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="gate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--format", choices=("text", "json"), default="text")
    check.add_argument("--masked", action="store_true")
    check.add_argument("--now")
    finger = sub.add_parser("fingerprint", help="canonical fingerprint")
    finger.add_argument("export")
    finger.add_argument("--policy")
    explain = sub.add_parser("explain", help="explain a rule (or 'all')")
    explain.add_argument("rule")
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            if args.rule == "all":
                for rule_id in sorted(RULES):
                    sev, integrity, blast, title, action = RULES[rule_id]
                    print(f"{rule_id} [{sev}{' integrity' if integrity else ''} "
                          f"blast {blast}] {title}\n  -> {action}")
                return 0
            if args.rule not in RULES:
                raise InputError(f"unknown rule {args.rule!r}; try 'explain all'")
            sev, integrity, blast, title, action = RULES[args.rule]
            print(f"{args.rule}\nseverity: {sev}\nintegrity/unwaivable: "
                  f"{integrity}\nblast radius: {blast}\n{title}\n"
                  f"remediation: {action}")
            return 0
        export = load_json_file(args.export, "export")
        policy_override = (load_json_file(args.policy, "policy")
                           if args.policy else None)
        if args.command == "fingerprint":
            gate = Gate(datetime.now(timezone.utc))
            embedded = export.get("policy")
            policy, attempted, _ = resolve_policy(
                gate, embedded if isinstance(embedded, dict) else {},
                policy_override)
            print(compute_fingerprint(export, policy, attempted))
            return 0
        now = parse_now_arg(args.now) if args.now else datetime.now(timezone.utc)
        report = evaluate(export, policy_override, now=now,
                          masked=args.masked)
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False,
                             sort_keys=False))
        else:
            sys.stdout.write(render_text(report))
        return 1 if report["verdict"] == "FAIL" else 0
    except InputError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
