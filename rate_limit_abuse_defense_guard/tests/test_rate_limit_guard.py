import copy
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import rate_limit_guard as g  # noqa: E402

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
HEALTHY = json.loads((ROOT / "examples" / "healthy.json").read_text())
BREAKING = json.loads((ROOT / "examples" / "breaking.json").read_text())
GOOD_REASON = ("Accepted for one release while the replacement limiter "
               "ships; compensating alerting is in place and reviewed weekly.")


def fresh():
    return copy.deepcopy(HEALTHY)


def fix_summary(data):
    eps = data.get("endpoints", [])
    rules = data.get("rules", [])
    enforced_eps = {r["endpoint_id"] for r in rules if r.get("mode") == "enforce"}
    data["declared_summary"] = {
        "total_endpoints": len(eps),
        "total_rules": len(rules),
        "enforced_rules": sum(1 for r in rules if r.get("mode") == "enforce"),
        "shadow_rules": sum(1 for r in rules
                            if r.get("mode") in ("shadow", "log_only")),
        "sensitive_endpoints": sum(1 for e in eps
                                   if e.get("sensitivity") in g.SENSITIVE),
        "endpoints_without_enforced_rules": sum(
            1 for e in eps if e["endpoint_id"] not in enforced_eps),
        "allowlist_entries": len(data.get("allowlist", [])),
        "quota_tiers": len(data.get("quota_tiers", [])),
    }
    return data


def ev(data, policy=None, masked=False):
    return g.evaluate(data, policy, now=NOW, masked=masked)


def rules_of(report):
    return [f["rule"] for f in report["findings"]]


def has(report, rule):
    return rule in rules_of(report)


def find(report, rule, subject=None):
    return [f for f in report["findings"] if f["rule"] == rule
            and (subject is None or f["subject"] == subject)]


def endpoint(data, eid):
    return next(e for e in data["endpoints"] if e["endpoint_id"] == eid)


def rule(data, rid):
    return next(r for r in data["rules"] if r["rule_id"] == rid)


class HealthyBreaking(unittest.TestCase):
    def test_healthy_clean_pass(self):
        report = ev(fresh())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_healthy_with_policy_template(self):
        policy = json.loads((ROOT / "templates" / "policy-template.json").read_text())
        report = ev(fresh(), policy)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["policy_source"], "policy-file+embedded")

    def test_breaking_fails_hard(self):
        report = ev(copy.deepcopy(BREAKING))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertGreaterEqual(report["finding_counts"]["total"], 90)
        self.assertGreaterEqual(len(set(rules_of(report))), 65)
        self.assertGreaterEqual(report["finding_counts"]["integrity"], 15)

    def test_healthy_metrics_exact(self):
        m = ev(fresh())["metrics"]
        self.assertEqual(m["login_attempts_per_day_per_account"]["login"], 50)
        self.assertEqual(m["login_attempts_per_day_per_ip"]["login"], 500)
        self.assertEqual(m["reset_per_day_per_account"]["password-reset"], 5)
        self.assertAlmostEqual(m["otp_guess_probability"]["otp-verify"], 5e-6)
        self.assertAlmostEqual(m["otp_daily_guess_probability"]["otp-verify"], 1e-4)
        self.assertEqual(m["max_scraping_records_per_day"], 1728000)
        self.assertEqual(m["replica_multiplier"], 1)
        self.assertEqual(m["lockout_daily_cap_per_account"], 480)

    def test_coverage_denominators(self):
        cov = ev(fresh())["coverage"]
        self.assertEqual(cov["endpoints_with_enforced_rule"], "8/8")
        self.assertEqual(cov["auth_family_fully_keyed"], "3/3")
        self.assertEqual(cov["evidence_sections_present"], "8/8")

    def test_deterministic(self):
        a, b = ev(fresh()), ev(fresh())
        self.assertEqual(json.dumps(a, sort_keys=True),
                         json.dumps(b, sort_keys=True))

    def test_remediation_ordered(self):
        report = ev(copy.deepcopy(BREAKING))
        plan = report["remediation_plan"]
        keys = [(0 if p["severity"] == "error" else 1, -p["blast_radius"])
                for p in plan]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(plan[0]["severity"], "error")
        self.assertEqual(plan[0]["blast_radius"], 5)

    def test_warnings_only_verdict(self):
        data = fresh(); data["observability"]["dashboard"] = False
        report = ev(data)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertTrue(has(report, "dashboard-missing"))

    def test_non_prod_warns(self):
        data = fresh(); data["environment"] = "staging"
        report = ev(data)
        self.assertTrue(has(report, "non-prod-export"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")


class Schema(unittest.TestCase):
    def test_unknown_top_field(self):
        data = fresh(); data["surprise"] = 1
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_unknown_endpoint_field(self):
        data = fresh(); endpoint(data, "login")["surprise"] = 1
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_unknown_rule_field(self):
        data = fresh(); rule(data, "login-ip")["surprise"] = 1
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_unknown_section_field(self):
        data = fresh(); data["identity"]["surprise"] = 1
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_missing_endpoint_field(self):
        data = fresh(); del endpoint(data, "login")["owner"]
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_null_non_nullable(self):
        data = fresh(); endpoint(data, "login")["owner"] = None
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_bool_as_int_limit(self):
        data = fresh(); rule(data, "login-ip")["limit"] = True
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_string_limit(self):
        data = fresh(); rule(data, "login-ip")["limit"] = "20"
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_float_limit(self):
        data = fresh(); rule(data, "login-ip")["limit"] = 20.5
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_zero_limit(self):
        data = fresh(); rule(data, "login-ip")["limit"] = 0
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_huge_limit_capped(self):
        data = fresh(); rule(data, "login-ip")["limit"] = 10 ** 12
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_zero_window(self):
        data = fresh(); rule(data, "login-ip")["window_seconds"] = 0
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_zero_cost_weight(self):
        data = fresh(); rule(data, "login-ip")["cost_weight"] = 0
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_path_without_slash(self):
        data = fresh(); endpoint(data, "login")["path"] = "v1/login"
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_bad_method(self):
        data = fresh(); endpoint(data, "login")["method"] = "FETCH"
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_lowercase_method_noncanonical(self):
        data = fresh(); endpoint(data, "login")["method"] = "post"
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_duplicate_endpoint_id(self):
        data = fresh(); data["endpoints"].append(copy.deepcopy(data["endpoints"][0]))
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-id"))

    def test_duplicate_rule_id(self):
        data = fresh(); data["rules"].append(copy.deepcopy(data["rules"][0]))
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-id"))

    def test_duplicate_tier_id(self):
        data = fresh(); data["quota_tiers"].append(copy.deepcopy(data["quota_tiers"][0]))
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-id"))

    def test_duplicate_allowlist_id(self):
        data = fresh(); data["allowlist"].append(copy.deepcopy(data["allowlist"][0]))
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-id"))

    def test_dangling_rule_endpoint(self):
        data = fresh(); rule(data, "login-ip")["endpoint_id"] = "ghost"
        self.assertTrue(has(ev(data), "dangling-reference"))

    def test_dangling_rule_tier(self):
        data = fresh(); rule(data, "search-free-tier")["tier_id"] = "ghost"
        self.assertTrue(has(ev(data), "dangling-reference"))

    def test_dangling_allowlist_scope(self):
        data = fresh(); data["allowlist"][0]["scope_endpoint_ids"] = ["ghost"]
        self.assertTrue(has(ev(data), "dangling-reference"))

    def test_duplicate_route(self):
        data = fresh()
        clone = copy.deepcopy(endpoint(data, "profile"))
        clone["endpoint_id"] = "profile-2"
        data["endpoints"].append(clone)
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-endpoint-route"))

    def test_stale_export_integrity(self):
        data = fresh(); data["generated_at"] = "2026-12-01T10:00:00Z"
        report = ev(data)
        self.assertTrue(find(report, "stale-export")[0]["integrity"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_future_export_integrity(self):
        data = fresh(); data["generated_at"] = "2026-12-21T10:00:00Z"
        self.assertTrue(has(ev(data), "future-export"))

    def test_naive_generated_at_schema(self):
        data = fresh(); data["generated_at"] = "2026-12-20T10:00:00"
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_empty_surface_never_passes(self):
        data = fresh(); data["endpoints"] = []; data["rules"] = []
        data["allowlist"] = []
        report = ev(fix_summary(data))
        self.assertTrue(has(report, "empty-surface"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_small_surface_warns(self):
        data = fresh()
        data["endpoints"] = [endpoint(data, "profile")]
        data["rules"] = [rule(data, "profile-user")]
        data["allowlist"] = []
        self.assertTrue(has(ev(fix_summary(data)), "small-surface"))

    def test_missing_policy_field_schema(self):
        data = fresh(); del data["policy"]
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_endpoints_not_list(self):
        data = fresh(); data["endpoints"] = {}
        report = ev(data)
        self.assertTrue(has(report, "schema-validation"))
        self.assertEqual(report["verdict"], "FAIL")


class InputErrors(unittest.TestCase):
    def assert_input_error(self, raw):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(raw)

    def test_duplicate_json_keys(self):
        self.assert_input_error(b'{"a":1,"a":2}')

    def test_nan_constant(self):
        self.assert_input_error(b'{"a":NaN}')

    def test_infinity_constant(self):
        self.assert_input_error(b'{"a":Infinity}')

    def test_overflow_float(self):
        self.assert_input_error(b'{"a":1e999}')

    def test_huge_int(self):
        self.assert_input_error(b'{"a":123456789012345678901234567890}')

    def test_deep_nesting(self):
        self.assert_input_error(("[" * 500 + "]" * 500).encode())

    def test_invalid_utf8(self):
        self.assert_input_error(b'{"a":"\xff"}')

    def test_oversize(self):
        self.assert_input_error(b'{"a":"' + b"x" * (g.MAX_FILE_BYTES + 1) + b'"}')

    def test_lone_surrogate(self):
        self.assert_input_error(b'{"a":"\\ud800"}')

    def test_not_json(self):
        self.assert_input_error(b'not json at all')

    def test_non_object_file(self):
        with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as fh:
            fh.write(b"[1,2,3]"); path = fh.name
        with self.assertRaises(g.InputError):
            g.load_json_file(path)

    def test_missing_file(self):
        with self.assertRaises(g.InputError):
            g.load_json_file("/nonexistent/definitely-not-here.json")

    def test_naive_now_arg(self):
        with self.assertRaises(g.InputError):
            g.parse_now_arg("2026-12-20T12:00:00")


class EndpointRuleChecks(unittest.TestCase):
    def test_endpoint_without_rule_integrity_for_auth(self):
        data = fresh()
        data["rules"] = [r for r in data["rules"] if r["endpoint_id"] != "login"]
        report = ev(fix_summary(data))
        found = find(report, "endpoint-without-enforced-rule", "login")
        self.assertTrue(found and found[0]["integrity"])

    def test_shadow_only_is_not_enforcement(self):
        data = fresh(); rule(data, "payments-user")["mode"] = "shadow"
        report = ev(fix_summary(data))
        self.assertTrue(has(report, "endpoint-without-enforced-rule"))
        self.assertTrue(has(report, "shadow-mode-not-enforcement"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_log_only_warns(self):
        data = fresh()
        extra = copy.deepcopy(rule(data, "profile-user"))
        extra["rule_id"] = "profile-log"; extra["mode"] = "log_only"
        extra["window_seconds"] = 3600
        data["rules"].append(extra)
        self.assertTrue(has(ev(fix_summary(data)), "shadow-mode-not-enforcement"))

    def test_disabled_rule_warns(self):
        data = fresh()
        extra = copy.deepcopy(rule(data, "profile-user"))
        extra["rule_id"] = "profile-off"; extra["mode"] = "disabled"
        extra["window_seconds"] = 3600
        data["rules"].append(extra)
        self.assertTrue(has(ev(fix_summary(data)), "disabled-rule"))

    def test_missing_per_account_integrity(self):
        data = fresh()
        data["rules"] = [r for r in data["rules"]
                         if not (r["endpoint_id"] == "login"
                                 and r["keying"] == "account")]
        report = ev(fix_summary(data))
        found = find(report, "missing-per-account-limit", "login")
        self.assertTrue(found and found[0]["integrity"])

    def test_missing_per_ip(self):
        data = fresh()
        data["rules"] = [r for r in data["rules"]
                         if not (r["endpoint_id"] == "login"
                                 and r["keying"] == "ip")]
        self.assertTrue(has(ev(fix_summary(data)), "missing-per-ip-limit"))

    def test_pair_keying_warns_and_does_not_satisfy(self):
        data = fresh()
        for r in data["rules"]:
            if r["endpoint_id"] == "login":
                r["keying"] = "ip_and_account"
        report = ev(data)
        self.assertTrue(has(report, "keying-pair-not-sufficient"))
        self.assertTrue(has(report, "missing-per-account-limit"))
        self.assertTrue(has(report, "missing-per-ip-limit"))

    def test_global_keying_sensitive_error(self):
        data = fresh(); rule(data, "payments-user")["keying"] = "global"
        found = find(ev(data), "keying-none-or-global")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_none_keying(self):
        data = fresh(); rule(data, "profile-user")["keying"] = "none"
        self.assertTrue(has(ev(data), "keying-none-or-global"))

    def test_user_keying_on_unauthenticated(self):
        data = fresh(); rule(data, "login-ip")["keying"] = "user"
        self.assertTrue(has(ev(data), "keying-mismatch-auth"))

    def test_api_key_keying_on_unauthenticated(self):
        data = fresh(); rule(data, "search-ip")["keying"] = "api_key"
        self.assertTrue(has(ev(data), "keying-mismatch-auth"))

    def test_pii_ip_only_warns(self):
        data = fresh(); rule(data, "profile-user")["keying"] = "ip"
        self.assertTrue(has(ev(data), "pii-weak-keying"))

    def test_unauthenticated_admin(self):
        data = fresh(); endpoint(data, "admin-users")["auth_required"] = False
        self.assertTrue(has(ev(data), "unauthenticated-sensitive-endpoint"))

    def test_unauthenticated_payment(self):
        data = fresh(); endpoint(data, "payments")["auth_required"] = False
        self.assertTrue(has(ev(data), "unauthenticated-sensitive-endpoint"))

    def test_sustained_rate_too_high(self):
        data = fresh(); rule(data, "search-ip")["limit"] = 6000
        rule(data, "search-ip")["burst_limit"] = None
        self.assertTrue(has(ev(data), "sustained-rate-too-high"))

    def test_burst_excessive(self):
        data = fresh(); rule(data, "payments-user")["burst_limit"] = 3000
        self.assertTrue(has(ev(data), "burst-allowance-excessive"))

    def test_burst_below_limit(self):
        data = fresh(); rule(data, "payments-user")["burst_limit"] = 10
        self.assertTrue(has(ev(data), "burst-below-limit"))

    def test_fixed_window_auth_error(self):
        data = fresh(); rule(data, "login-ip")["algorithm"] = "fixed_window"
        found = find(ev(data), "fixed-window-boundary-burst")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_fixed_window_export_warns(self):
        data = fresh(); rule(data, "export-user")["algorithm"] = "fixed_window"
        found = find(ev(data), "fixed-window-boundary-burst")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_window_too_long_sensitive(self):
        data = fresh(); rule(data, "login-account")["window_seconds"] = 90000
        self.assertTrue(has(ev(data), "window-too-long-sensitive"))

    def test_expensive_unweighted(self):
        data = fresh(); rule(data, "payments-user")["cost_weight"] = 1
        self.assertTrue(has(ev(data), "expensive-endpoint-unweighted"))

    def test_duplicate_rule_warns(self):
        data = fresh()
        clone = copy.deepcopy(rule(data, "profile-user"))
        clone["rule_id"] = "profile-user-2"
        data["rules"].append(clone)
        self.assertTrue(has(ev(fix_summary(data)), "duplicate-rule"))

    def test_conflicting_rules_warn(self):
        data = fresh()
        clone = copy.deepcopy(rule(data, "profile-user"))
        clone["rule_id"] = "profile-user-2"; clone["limit"] = 60
        clone["burst_limit"] = 60
        data["rules"].append(clone)
        self.assertTrue(has(ev(fix_summary(data)), "conflicting-rules"))

    def test_layered_windows_not_conflict(self):
        self.assertFalse(has(ev(fresh()), "conflicting-rules"))

    def test_scraping_throughput(self):
        data = fresh(); endpoint(data, "search")["records_per_response"] = 1000
        self.assertTrue(has(ev(data), "scraping-throughput"))

    def test_export_throughput(self):
        data = fresh(); rule(data, "export-user")["limit"] = 100
        rule(data, "export-user")["burst_limit"] = 100
        self.assertTrue(has(ev(data), "export-throughput"))

    def test_export_zero_records_errors(self):
        data = fresh(); endpoint(data, "export-customers")["records_per_response"] = 0
        found = find(ev(data), "records-per-response-implausible")
        self.assertTrue(found and found[0]["severity"] == "error")


class StoreIdentity(unittest.TestCase):
    def test_local_counter_multiplier_math(self):
        data = fresh()
        data["counter_store"]["mode"] = "per_instance_local"
        data["counter_store"]["replica_count"] = 4
        report = ev(data)
        self.assertEqual(report["metrics"]["replica_multiplier"], 4)
        self.assertTrue(has(report, "local-counter-replica-multiplier"))
        # payments 30/60 x4 = 2 rps > 1 rps payment cap
        self.assertTrue(has(report, "sustained-rate-too-high"))
        self.assertEqual(
            report["metrics"]["login_attempts_per_day_per_account"]["login"], 200)

    def test_local_single_replica_warns(self):
        data = fresh()
        data["counter_store"]["mode"] = "in_memory_single"
        data["counter_store"]["replica_count"] = 1
        found = find(ev(data), "local-counter-replica-multiplier")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_counter_store_none_integrity(self):
        data = fresh(); data["counter_store"]["mode"] = "none"
        found = find(ev(data), "counter-store-missing")
        self.assertTrue(found and found[0]["integrity"])

    def test_counter_not_atomic(self):
        data = fresh(); data["counter_store"]["atomic"] = False
        self.assertTrue(has(ev(data), "counter-not-atomic"))

    def test_counter_ttl_too_short(self):
        data = fresh(); data["counter_store"]["ttl_seconds"] = 60
        self.assertTrue(has(ev(data), "counter-ttl-too-short"))

    def test_counter_ttl_undeclared_warns(self):
        data = fresh(); data["counter_store"]["ttl_seconds"] = None
        self.assertTrue(has(ev(data), "counter-ttl-too-short"))

    def test_counter_eventual_warns(self):
        data = fresh(); data["counter_store"]["consistency"] = "eventual"
        self.assertTrue(has(ev(data), "counter-eventual-consistency"))

    def test_fail_open_sensitive_integrity(self):
        data = fresh(); data["counter_store"]["fail_mode"] = "fail_open"
        found = find(ev(data), "fail-open-sensitive")
        self.assertTrue(found and found[0]["integrity"])
        self.assertEqual(ev(data)["verdict"], "FAIL")

    def test_fail_open_fallback_warns(self):
        data = fresh()
        data["counter_store"]["fail_mode"] = "fail_open_with_local_fallback"
        self.assertTrue(has(ev(data), "fail-open-fallback"))

    def test_spoofable_xff_integrity(self):
        data = fresh(); data["identity"]["ip_source"] = "x_forwarded_for_untrusted"
        found = find(ev(data), "spoofable-client-ip")
        self.assertTrue(found and found[0]["integrity"])

    def test_spoofable_header_with_direct_peer(self):
        data = fresh()
        data["identity"]["ip_source"] = "direct_peer"
        data["identity"]["trusted_proxy_count"] = 0
        self.assertTrue(has(ev(data), "spoofable-client-ip"))

    def test_trusted_chain_unconfigured(self):
        data = fresh(); data["identity"]["trusted_proxies_configured"] = False
        self.assertTrue(has(ev(data), "trusted-proxy-misconfigured"))

    def test_trusted_chain_zero_count(self):
        data = fresh(); data["identity"]["trusted_proxy_count"] = 0
        self.assertTrue(has(ev(data), "trusted-proxy-misconfigured"))

    def test_proxy_ip_collapse(self):
        data = fresh()
        data["identity"]["ip_source"] = "direct_peer"
        data["identity"]["header_name"] = None
        self.assertTrue(has(ev(data), "proxy-ip-collapse"))

    def test_ipv6_128_error(self):
        data = fresh(); data["identity"]["ipv6_prefix_bits"] = 128
        found = find(ev(data), "ipv6-prefix-too-narrow")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_ipv6_96_warns(self):
        data = fresh(); data["identity"]["ipv6_prefix_bits"] = 96
        self.assertTrue(has(ev(data), "ipv6-prefix-too-narrow"))

    def test_ipv6_too_broad(self):
        data = fresh(); data["identity"]["ipv6_prefix_bits"] = 32
        self.assertTrue(has(ev(data), "ipv6-prefix-too-broad"))

    def test_shared_nat_not_considered(self):
        data = fresh(); data["identity"]["shared_ip_considered"] = False
        self.assertTrue(has(ev(data), "shared-nat-not-considered"))


class AuthMath(unittest.TestCase):
    def test_brute_force_account_rate(self):
        data = fresh()
        rule(data, "login-account-daily")["limit"] = 5000
        rule(data, "login-account-daily")["burst_limit"] = 5000
        rule(data, "login-account")["limit"] = 500
        rule(data, "login-account")["burst_limit"] = 500
        data["auth_controls"]["lockout_enabled"] = False
        self.assertTrue(has(ev(data), "brute-force-account-rate"))

    def test_lockout_cap_bounds_attempts(self):
        data = fresh()
        data["rules"] = [r for r in data["rules"]
                         if r["rule_id"] != "login-account-daily"]
        data["auth_controls"]["lockout_threshold"] = 5
        data["auth_controls"]["lockout_minutes"] = 60
        report = ev(fix_summary(data))
        self.assertEqual(
            report["metrics"]["login_attempts_per_day_per_account"]["login"], 120)
        self.assertFalse(has(report, "brute-force-account-rate"))

    def test_brute_force_ip_rate(self):
        data = fresh()
        rule(data, "login-ip-daily")["limit"] = 50000
        rule(data, "login-ip-daily")["burst_limit"] = 50000
        rule(data, "login-ip")["limit"] = 2000
        rule(data, "login-ip")["burst_limit"] = 2000
        self.assertTrue(has(ev(data), "brute-force-ip-rate"))

    def test_lockout_missing(self):
        data = fresh(); data["auth_controls"]["lockout_enabled"] = False
        self.assertTrue(has(ev(data), "lockout-missing"))

    def test_lockout_weak_threshold(self):
        data = fresh(); data["auth_controls"]["lockout_threshold"] = 100
        self.assertTrue(has(ev(data), "lockout-weak"))

    def test_lockout_undeclared_params_error(self):
        data = fresh(); data["auth_controls"]["lockout_threshold"] = None
        found = find(ev(data), "lockout-weak")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_captcha_after_many_failures(self):
        data = fresh(); data["auth_controls"]["captcha_after_failures"] = 50
        self.assertTrue(has(ev(data), "challenge-after-failures-weak"))

    def test_enumeration_unsafe(self):
        data = fresh()
        data["auth_controls"]["enumeration_safe_responses"] = False
        self.assertTrue(has(ev(data), "enumeration-unsafe"))

    def test_reset_email_bombing_account(self):
        data = fresh()
        rule(data, "reset-account-daily")["limit"] = 100
        rule(data, "reset-account-daily")["burst_limit"] = 100
        self.assertTrue(has(ev(data), "password-reset-rate-account"))

    def test_reset_rate_ip(self):
        data = fresh()
        rule(data, "reset-ip-daily")["limit"] = 5000
        rule(data, "reset-ip-daily")["burst_limit"] = 5000
        rule(data, "reset-ip")["limit"] = 100
        rule(data, "reset-ip")["burst_limit"] = 100
        self.assertTrue(has(ev(data), "password-reset-rate-ip"))

    def test_reset_token_expiry_long(self):
        data = fresh()
        data["auth_controls"]["password_reset_token_expiry_minutes"] = 1440
        self.assertTrue(has(ev(data), "password-reset-token-expiry"))

    def test_reset_token_expiry_undeclared(self):
        data = fresh()
        data["auth_controls"]["password_reset_token_expiry_minutes"] = None
        self.assertTrue(has(ev(data), "password-reset-token-expiry"))

    def test_otp_controls_missing(self):
        data = fresh(); data["auth_controls"]["otp_digits"] = None
        report = ev(data)
        self.assertTrue(has(report, "otp-controls-missing"))
        self.assertTrue(any(s["check"] == "otp-guessing-math"
                            for s in report["skipped_checks"]))

    def test_otp_attempts_excessive(self):
        data = fresh(); data["auth_controls"]["otp_max_attempts"] = 20
        self.assertTrue(has(ev(data), "otp-attempts-excessive"))

    def test_otp_guessing_probability(self):
        data = fresh()
        data["auth_controls"]["otp_digits"] = 4
        data["auth_controls"]["otp_max_attempts"] = 50
        rule(data, "otp-account")["limit"] = 100
        rule(data, "otp-account")["burst_limit"] = 100
        self.assertTrue(has(ev(data), "otp-guessing-probability"))

    def test_otp_daily_probability_via_resends(self):
        data = fresh()
        data["auth_controls"]["otp_resend_cooldown_seconds"] = 0
        rule(data, "otp-account-daily")["limit"] = 100000
        rule(data, "otp-account-daily")["burst_limit"] = 100000
        rule(data, "otp-account")["limit"] = 100000
        rule(data, "otp-account")["burst_limit"] = 100000
        report = ev(data)
        self.assertTrue(has(report, "otp-guessing-probability"))
        self.assertTrue(has(report, "otp-resend-cooldown-weak"))

    def test_otp_cooldown_short_warns(self):
        data = fresh(); data["auth_controls"]["otp_resend_cooldown_seconds"] = 5
        self.assertTrue(has(ev(data), "otp-resend-cooldown-weak"))

    def test_recovery_not_rate_limited(self):
        data = fresh()
        data["auth_controls"]["account_recovery_rate_limited"] = False
        self.assertTrue(has(ev(data), "account-recovery-not-rate-limited"))


class ResponseQuotaAllowlist(unittest.TestCase):
    def test_status_503_not_429(self):
        data = fresh(); data["response_behavior"]["status_code"] = 503
        found = find(ev(data), "response-status-not-429")
        self.assertTrue(found and not found[0]["integrity"])

    def test_status_200_integrity(self):
        data = fresh(); data["response_behavior"]["status_code"] = 200
        found = find(ev(data), "response-status-not-429")
        self.assertTrue(found and found[0]["integrity"])

    def test_retry_after_missing(self):
        data = fresh(); data["response_behavior"]["retry_after_header"] = False
        self.assertTrue(has(ev(data), "retry-after-missing"))

    def test_retry_after_zero_error(self):
        data = fresh(); data["response_behavior"]["retry_after_seconds"] = 0
        found = find(ev(data), "retry-after-inconsistent")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_retry_after_beyond_window_warns(self):
        data = fresh()
        data["response_behavior"]["retry_after_seconds"] = 999999
        self.assertTrue(has(ev(data), "retry-after-inconsistent"))

    def test_retry_after_undeclared_seconds(self):
        data = fresh(); data["response_behavior"]["retry_after_seconds"] = None
        self.assertTrue(has(ev(data), "retry-after-inconsistent"))

    def test_ratelimit_headers_missing(self):
        data = fresh(); data["response_behavior"]["ratelimit_headers"] = False
        self.assertTrue(has(ev(data), "ratelimit-headers-missing"))

    def test_success_headers_missing_warns(self):
        data = fresh(); data["response_behavior"]["headers_on_success"] = False
        self.assertTrue(has(ev(data), "success-headers-missing"))

    def test_error_body_stack_trace(self):
        data = fresh()
        data["response_behavior"]["error_body_detail"] = "stack_trace"
        self.assertTrue(has(ev(data), "error-body-leaks-internals"))

    def test_error_body_verbose_warns(self):
        data = fresh(); data["response_behavior"]["error_body_detail"] = "verbose"
        found = find(ev(data), "error-body-leaks-internals")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_quota_nonmonotonic(self):
        data = fresh(); data["quota_tiers"][2]["requests_per_day"] = 10
        self.assertTrue(has(ev(data), "quota-tier-nonmonotonic"))

    def test_quota_rank_duplicate(self):
        data = fresh(); data["quota_tiers"][1]["rank"] = 1
        self.assertTrue(has(ev(data), "quota-tier-nonmonotonic"))

    def test_quota_unlimited_free_error(self):
        data = fresh(); data["quota_tiers"][0]["requests_per_day"] = None
        found = find(ev(data), "quota-unlimited-tier")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_quota_unlimited_enterprise_errors(self):
        data = fresh(); data["quota_tiers"][2]["requests_per_day"] = None
        found = find(ev(data), "quota-unlimited-tier")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_quota_free_excessive(self):
        data = fresh(); data["quota_tiers"][0]["requests_per_day"] = 500000
        data["quota_tiers"][1]["requests_per_day"] = 600000
        data["quota_tiers"][2]["requests_per_day"] = 700000
        self.assertTrue(has(ev(data), "quota-free-tier-excessive"))

    def test_quota_cost_cap_missing(self):
        data = fresh(); data["quota_tiers"][0]["cost_units_per_day"] = None
        self.assertTrue(has(ev(data), "quota-cost-cap-missing"))

    def test_quota_tiers_empty_warns(self):
        data = fresh(); data["quota_tiers"] = []
        rule(data, "search-free-tier")["tier_id"] = None
        self.assertTrue(has(ev(fix_summary(data)), "quota-tiers-missing"))

    def test_quota_exhaustion_metric(self):
        m = ev(fresh())["metrics"]
        self.assertIn("free", m["quota_exhaustion_minutes_at_max_cost_rule"])
        self.assertGreater(m["quota_exhaustion_minutes_at_max_cost_rule"]["free"], 0)

    def test_global_ceiling_missing(self):
        data = fresh()
        data["global_limits"] = {"requests_per_second": None,
                                 "cost_units_per_second": None}
        self.assertTrue(has(ev(data), "global-ceiling-missing"))

    def test_global_ceiling_excessive(self):
        data = fresh(); data["global_limits"]["requests_per_second"] = 10 ** 7
        self.assertTrue(has(ev(data), "global-ceiling-excessive"))

    def allow(self, **changes):
        data = fresh(); data["allowlist"][0].update(changes)
        return ev(data)

    def test_allowlist_wildcard_identity_integrity(self):
        report = self.allow(identity_type="wildcard", identity_ref="*")
        found = find(report, "allowlist-wildcard")
        self.assertTrue(found and found[0]["integrity"])

    def test_allowlist_wildcard_scope_integrity(self):
        report = self.allow(scope_endpoint_ids=["*"])
        self.assertTrue(has(report, "allowlist-wildcard"))

    def test_allowlist_bypass_auth_integrity(self):
        found = find(self.allow(bypass_auth=True), "allowlist-bypass-auth")
        self.assertTrue(found and found[0]["integrity"])

    def test_allowlist_no_expiry(self):
        self.assertTrue(has(self.allow(expires_at=None), "allowlist-no-expiry"))

    def test_allowlist_expired_warns(self):
        report = self.allow(expires_at="2026-01-01T00:00:00Z")
        self.assertTrue(has(report, "allowlist-expired"))

    def test_allowlist_expiry_too_long(self):
        report = self.allow(expires_at="2027-12-20T00:00:00Z")
        self.assertTrue(has(report, "allowlist-expiry-too-long"))

    def test_allowlist_owner_placeholder(self):
        self.assertTrue(has(self.allow(owner="ops"),
                            "allowlist-owner-placeholder"))

    def test_allowlist_self_approved(self):
        report = self.allow(approved_by="Noam Cohen")
        self.assertTrue(has(report, "allowlist-self-approved"))

    def test_allowlist_unapproved(self):
        self.assertTrue(has(self.allow(approved_by=None),
                            "allowlist-self-approved"))

    def test_allowlist_broad_cidr_v4(self):
        report = self.allow(identity_type="cidr", identity_ref="10.0.0.0/8")
        found = find(report, "allowlist-broad-network")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_allowlist_broad_cidr_v6(self):
        report = self.allow(identity_type="cidr",
                            identity_ref="2001:db8::/16")
        self.assertTrue(has(report, "allowlist-broad-network"))

    def test_allowlist_reason_weak(self):
        self.assertTrue(has(self.allow(reason="partner"),
                            "allowlist-reason-weak"))

    def test_allowlist_scope_broad(self):
        report = self.allow(scope_endpoint_ids=["payments", "login"])
        self.assertTrue(has(report, "allowlist-scope-too-broad"))

    def test_allowlist_scope_empty_error(self):
        report = self.allow(scope_endpoint_ids=[])
        found = find(report, "allowlist-scope-too-broad")
        self.assertTrue(found and found[0]["severity"] == "error")


class BotObsEvidence(unittest.TestCase):
    def test_bot_challenge_missing_error(self):
        data = fresh(); data["bot_defense"]["challenge_enabled"] = False
        found = find(ev(data), "bot-challenge-missing")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_bot_challenge_type_none(self):
        data = fresh(); data["bot_defense"]["challenge_type"] = "none"
        self.assertTrue(has(ev(data), "bot-challenge-missing"))

    def test_bot_fingerprinting_missing(self):
        data = fresh(); data["bot_defense"]["fingerprinting_enabled"] = False
        self.assertTrue(has(ev(data), "bot-fingerprinting-missing"))

    def test_bot_threshold_missing(self):
        data = fresh(); data["bot_defense"]["bot_score_threshold"] = None
        self.assertTrue(has(ev(data), "bot-threshold-missing"))

    def test_verified_bot_allow_all_error(self):
        data = fresh(); data["bot_defense"]["verified_bot_handling"] = "allow_all"
        found = find(ev(data), "verified-bot-allow-all")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_verified_bot_allow_verified_warns(self):
        data = fresh()
        data["bot_defense"]["verified_bot_handling"] = "allow_verified"
        self.assertTrue(has(ev(data), "verified-bot-allow-all"))

    def test_metrics_missing(self):
        data = fresh(); data["observability"]["metrics_enabled"] = False
        self.assertTrue(has(ev(data), "metrics-missing"))

    def test_alert_missing_error(self):
        data = fresh(); data["observability"]["alert_on_429_spike"] = False
        found = find(ev(data), "alert-missing")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_alert_threshold_missing(self):
        data = fresh()
        data["observability"]["alert_threshold_429_per_minute"] = None
        self.assertTrue(has(ev(data), "alert-threshold-missing"))

    def test_obs_owner_placeholder(self):
        data = fresh(); data["observability"]["owner"] = "oncall"
        self.assertTrue(has(ev(data), "observability-owner-placeholder"))

    def test_runbook_missing_error_sensitive(self):
        data = fresh(); data["observability"]["runbook_url"] = None
        found = find(ev(data), "runbook-missing")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_log_retention_short(self):
        data = fresh(); data["observability"]["log_retention_days"] = 14
        self.assertTrue(has(ev(data), "log-retention-short"))

    def test_log_retention_tiny_error(self):
        data = fresh(); data["observability"]["log_retention_days"] = 2
        found = find(ev(data), "log-retention-short")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_log_retention_undeclared(self):
        data = fresh(); data["observability"]["log_retention_days"] = None
        self.assertTrue(has(ev(data), "log-retention-short"))

    def test_evidence_never_tested(self):
        data = fresh(); data["enforcement_evidence"]["last_tested_at"] = None
        self.assertTrue(has(ev(data), "enforcement-evidence-missing"))

    def test_evidence_test_type_none(self):
        data = fresh(); data["enforcement_evidence"]["test_type"] = "none"
        self.assertTrue(has(ev(data), "enforcement-evidence-missing"))

    def test_evidence_stale(self):
        data = fresh()
        data["enforcement_evidence"]["last_tested_at"] = "2026-01-01T09:00:00Z"
        found = find(ev(data), "enforcement-test-stale")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_evidence_near_stale_warns(self):
        data = fresh()
        data["enforcement_evidence"]["last_tested_at"] = "2026-10-05T09:00:00Z"
        found = find(ev(data), "enforcement-test-stale")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_evidence_future_test(self):
        data = fresh()
        data["enforcement_evidence"]["last_tested_at"] = "2027-06-01T09:00:00Z"
        self.assertTrue(has(ev(data), "enforcement-test-stale"))

    def test_evidence_manual_weak(self):
        data = fresh(); data["enforcement_evidence"]["test_type"] = "manual"
        self.assertTrue(has(ev(data), "enforcement-test-weak"))

    def test_observed_429_zero_warns(self):
        data = fresh(); data["enforcement_evidence"]["observed_429_30d"] = 0
        self.assertTrue(has(ev(data), "observed-429-zero"))

    def test_declared_not_enforced_inconsistent(self):
        data = fresh()
        data["enforcement_evidence"]["declared_enforced"] = False
        self.assertTrue(has(ev(data), "enforcement-evidence-missing"))


class SummaryPolicy(unittest.TestCase):
    def test_summary_missing_warns_and_skips(self):
        data = fresh(); del data["declared_summary"]
        report = ev(data)
        self.assertTrue(has(report, "missing-declared-summary"))
        self.assertTrue(any(s["check"] == "declared-summary"
                            for s in report["skipped_checks"]))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_summary_null_warns(self):
        data = fresh(); data["declared_summary"] = None
        self.assertTrue(has(ev(data), "missing-declared-summary"))

    def test_summary_partial_warns(self):
        data = fresh()
        data["declared_summary"] = {"total_endpoints": 8}
        self.assertTrue(has(ev(data), "missing-declared-summary"))

    def test_summary_unknown_field(self):
        data = fresh(); data["declared_summary"]["surprise"] = 1
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_summary_bool_value_schema(self):
        data = fresh(); data["declared_summary"]["total_endpoints"] = True
        self.assertTrue(has(ev(data), "schema-validation"))

    def test_policy_unknown_field(self):
        data = fresh(); data["policy"] = {"surprise_threshold": 1}
        self.assertTrue(has(ev(data), "policy-validation"))

    def test_policy_unknown_sensitivity(self):
        data = fresh()
        data["policy"] = {"max_sustained_rps": {"banana": 5}}
        self.assertTrue(has(ev(data), "policy-validation"))

    def test_policy_non_numeric(self):
        data = fresh(); data["policy"] = {"waiver_max_days": "90"}
        self.assertTrue(has(ev(data), "policy-validation"))

    def test_policy_bool_weakening_hard_floor(self):
        data = fresh(); data["policy"] = {"require_ratelimit_headers": False}
        found = find(ev(data), "policy-hard-floor")
        self.assertTrue(found and found[0]["integrity"])

    def test_policy_sustained_weakening_clamped(self):
        data = fresh()
        data["policy"] = {"max_sustained_rps": {"auth": 500}}
        report = ev(data)
        self.assertTrue(has(report, "policy-hard-floor"))
        self.assertEqual(report["effective_policy"]["max_sustained_rps"]["auth"], 1)

    def test_policy_stricter_applies(self):
        data = fresh()
        report = ev(data, {"max_login_attempts_per_day_per_account": 10})
        self.assertTrue(has(report, "brute-force-account-rate"))

    def test_policy_file_merges_embedded_waivers(self):
        data = fresh(); data["observability"]["dashboard"] = False
        data["policy"] = {"waivers": [{
            "rule": "dashboard-missing", "subject_id": "observability",
            "reason": GOOD_REASON, "requested_by": "Maya Rosen",
            "approved_by": "Dana Levi",
            "expires_at": "2027-01-15T00:00:00Z"}]}
        report = ev(data, {"waiver_max_days": 60})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_policy_file_can_pin_empty_waivers(self):
        data = fresh(); data["observability"]["dashboard"] = False
        data["policy"] = {"waivers": [{
            "rule": "dashboard-missing", "subject_id": "observability",
            "reason": GOOD_REASON, "requested_by": "Maya Rosen",
            "approved_by": "Dana Levi",
            "expires_at": "2027-01-15T00:00:00Z"}]}
        report = ev(data, {"waivers": []})
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")


def waiver(rule_id="dashboard-missing", subject="observability",
           requested="Maya Rosen", approved="Dana Levi",
           reason=GOOD_REASON, expires="2027-01-15T00:00:00Z"):
    return {"rule": rule_id, "subject_id": subject, "reason": reason,
            "requested_by": requested, "approved_by": approved,
            "expires_at": expires}


def waived_data(waivers, dashboard=False):
    data = fresh()
    data["observability"]["dashboard"] = dashboard
    data["policy"] = {"waivers": waivers}
    return data


class Waivers(unittest.TestCase):
    def test_valid_waiver_pass_with_waivers_never_clean(self):
        report = ev(waived_data([waiver()]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(report["finding_counts"]["waived"], 1)
        self.assertEqual(len(report["waivers_applied"]), 1)

    def test_waived_error_plus_warning_still_waivers_verdict(self):
        data = waived_data([waiver(rule_id="metrics-missing")])
        data["observability"]["metrics_enabled"] = False
        report = ev(data)
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_unscoped_waiver_warns_but_applies(self):
        report = ev(waived_data([waiver(subject=None)]))
        self.assertTrue(has(report, "waiver-unscoped"))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_waiver_integrity_rule_rejected(self):
        data = fresh(); data["counter_store"]["fail_mode"] = "fail_open"
        data["policy"] = {"waivers": [waiver(
            rule_id="fail-open-sensitive", subject="counter_store")]}
        report = ev(data)
        self.assertTrue(has(report, "waiver-invalid"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_unknown_rule(self):
        report = ev(waived_data([waiver(rule_id="no-such-rule")]))
        self.assertTrue(has(report, "waiver-unknown-rule"))

    def test_waiver_unknown_subject(self):
        report = ev(waived_data([waiver(subject="ghost")]))
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_expired(self):
        report = ev(waived_data([waiver(expires="2026-01-01T00:00:00Z")]))
        self.assertTrue(has(report, "waiver-invalid"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_overlong(self):
        report = ev(waived_data([waiver(expires="2027-12-20T00:00:00Z")]))
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_filler_reason(self):
        report = ev(waived_data([waiver(reason="accepted risk")]))
        self.assertTrue(has(report, "waiver-filler-reason"))

    def test_waiver_self_approval_requester(self):
        report = ev(waived_data([waiver(approved="Maya Rosen")]))
        self.assertTrue(has(report, "waiver-self-approval"))

    def test_waiver_self_approval_subject_owner(self):
        # observability owner is Noam Cohen
        report = ev(waived_data([waiver(approved="Noam Cohen")]))
        self.assertTrue(has(report, "waiver-self-approval"))

    def test_waiver_unscoped_approver_is_obs_owner(self):
        report = ev(waived_data([waiver(subject=None, approved="Noam Cohen")]))
        self.assertTrue(has(report, "waiver-self-approval"))

    def test_waiver_placeholder_approver(self):
        report = ev(waived_data([waiver(approved="ops team")]))
        self.assertTrue(has(report, "waiver-self-approval"))

    def test_waiver_duplicate(self):
        report = ev(waived_data([waiver(), waiver()]))
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_no_matching_finding_rejected_quietly(self):
        report = ev(waived_data([waiver()], dashboard=True))
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(len(report["waivers_rejected"]), 1)

    def test_waiver_bad_expiry(self):
        report = ev(waived_data([waiver(expires="next week")]))
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_unknown_field(self):
        bad = waiver(); bad["surprise"] = 1
        report = ev(waived_data([bad]))
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_scoped_to_other_subject_does_not_apply(self):
        data = fresh()
        endpoint(data, "profile")["owner"] = "team"
        endpoint(data, "search")["owner"] = "team"
        data["policy"] = {"waivers": [waiver(
            rule_id="endpoint-owner-placeholder", subject="profile",
            requested="Maya Rosen", approved="Dana Levi")]}
        report = ev(data)
        # search owner finding remains unwaived warning; profile waived
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        unwaived = [f for f in report["findings"]
                    if f["rule"] == "endpoint-owner-placeholder"
                    and not f["waived"]]
        self.assertEqual([f["subject"] for f in unwaived], ["search"])


class MaskingFingerprint(unittest.TestCase):
    def test_masked_hides_ids_owners_paths(self):
        report = ev(fresh(), masked=True)
        blob = json.dumps(report)
        for secret in ("Dana Levi", "Noam Cohen", "Maya Rosen",
                       "/v1/auth/login", "edge-config-exporter",
                       "svc-billing-worker", "runbooks.example.invalid",
                       "billing-worker", "payments-user"):
            self.assertNotIn(secret, blob)
        self.assertEqual(report["fingerprint"], "masked")
        self.assertEqual(report["verdict"], "PASS")

    def test_masked_dotted_id(self):
        data = fresh()
        endpoint(data, "login")["endpoint_id"] = "login.v2.internal"
        for r in data["rules"]:
            if r["endpoint_id"] == "login":
                r["endpoint_id"] = "login.v2.internal"
        data["observability"]["dashboard"] = False
        report = ev(fix_summary(data), masked=True)
        self.assertNotIn("login.v2.internal", json.dumps(report))

    def test_masked_structural_keys_intact(self):
        report = ev(copy.deepcopy(BREAKING), masked=True)
        for key in ("verdict", "findings", "finding_counts", "metrics",
                    "remediation_plan", "coverage"):
            self.assertIn(key, report)
        self.assertEqual(report["verdict"], "FAIL")

    def test_masked_id_equal_structural_word(self):
        data = fresh()
        endpoint(data, "profile")["endpoint_id"] = "verdict"
        rule(data, "profile-user")["endpoint_id"] = "verdict"
        report = ev(fix_summary(data), masked=True)
        self.assertEqual(report["verdict"], "PASS")
        self.assertIn("findings", report)

    def test_masked_unknown_field_name_withheld(self):
        data = fresh(); data["internal-secret-field-name"] = 1
        report = ev(data, masked=True)
        self.assertNotIn("internal-secret-field-name", json.dumps(report))

    def test_masked_pseudonyms_salted(self):
        a = ev(fresh(), masked=True)["source_system"]
        b = ev(fresh(), masked=True)["source_system"]
        self.assertNotEqual(a, b)

    def test_fingerprint_order_insensitive(self):
        data = fresh()
        shuffled = fresh()
        shuffled["endpoints"] = list(reversed(shuffled["endpoints"]))
        shuffled["rules"] = list(reversed(shuffled["rules"]))
        shuffled = {k: shuffled[k] for k in reversed(list(shuffled))}
        self.assertEqual(ev(data)["fingerprint"], ev(shuffled)["fingerprint"])

    def test_fingerprint_changes_with_limit(self):
        data = fresh(); rule(data, "login-ip")["limit"] = 21
        self.assertNotEqual(ev(fresh())["fingerprint"], ev(data)["fingerprint"])

    def test_fingerprint_int_float_distinct(self):
        data = fresh(); rule(data, "login-ip")["cost_weight"] = 1.0
        self.assertNotEqual(ev(fresh())["fingerprint"], ev(data)["fingerprint"])

    def test_fingerprint_binds_attempted_policy(self):
        a = ev(fresh(), {"waiver_max_days": 999})
        b = ev(fresh(), {"waiver_max_days": 888})
        self.assertNotEqual(a["fingerprint"], b["fingerprint"])


class PeopleHelpers(unittest.TestCase):
    def test_named_individuals(self):
        for name in ("Dana Levi", "Noam Cohen", "Mary-Jane Watson",
                     "José García", "Anne Marie Smith"):
            self.assertTrue(g.owner_is_named(name), name)

    def test_reason_substantive(self):
        self.assertTrue(g.reason_is_substantive(GOOD_REASON))
        for bad in ("ok", "accepted risk", "needed for the partner integration",
                    "fix fix fix fix fix fix fix", "", None, 42):
            self.assertFalse(g.reason_is_substantive(bad), repr(bad))


class CLI(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rate_limit_guard.py"),
             *args], capture_output=True, text=True, timeout=60)

    def test_cli_healthy_exit_0(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--policy",
                            str(ROOT / "templates" / "policy-template.json"),
                            "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("verdict: PASS", proc.stdout)

    def test_cli_breaking_exit_1(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                            "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("verdict: FAIL", proc.stdout)

    def test_cli_warnings_exit_0(self):
        data = fresh(); data["observability"]["dashboard"] = False
        with tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False) as fh:
            json.dump(data, fh); path = fh.name
        proc = self.run_cli("check", path, "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("PASS_WITH_WARNINGS", proc.stdout)

    def test_cli_json_format(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--now", "2026-12-20T12:00:00Z",
                            "--format", "json")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["verdict"], "PASS")

    def test_cli_masked_json(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                            "--now", "2026-12-20T12:00:00Z",
                            "--format", "json", "--masked")
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)
        self.assertEqual(report["fingerprint"], "masked")
        self.assertNotIn("Dana Levi", proc.stdout)

    def test_cli_input_error_exit_2(self):
        with tempfile.NamedTemporaryFile("wb", suffix=".json",
                                         delete=False) as fh:
            fh.write(b'{"a":1,"a":2}'); path = fh.name
        proc = self.run_cli("check", path)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_naive_now_exit_2(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--now", "2026-12-20T12:00:00")
        self.assertEqual(proc.returncode, 2)

    def test_cli_fingerprint(self):
        proc = self.run_cli("fingerprint",
                            str(ROOT / "examples" / "healthy.json"))
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(proc.stdout.strip().startswith("sha256:"))

    def test_cli_explain_rule(self):
        proc = self.run_cli("explain", "spoofable-client-ip")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("integrity", proc.stdout)

    def test_cli_explain_all_covers_catalog(self):
        proc = self.run_cli("explain", "all")
        self.assertEqual(proc.returncode, 0)
        for rule_id in g.RULES:
            self.assertIn(rule_id, proc.stdout)

    def test_cli_explain_unknown_exit_2(self):
        proc = self.run_cli("explain", "no-such-rule")
        self.assertEqual(proc.returncode, 2)

    def test_cli_missing_file_exit_2(self):
        proc = self.run_cli("check", "/nonexistent/export.json")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)


# ---------------------------------------------------------------------------
# Table-driven cases: one generated test method per row so every row is
# counted, named and reported individually by unittest.
# ---------------------------------------------------------------------------

def _gen(cls_name, cases):
    cls = type(cls_name, (unittest.TestCase,), {})
    for name, fn in cases.items():
        setattr(cls, "test_" + name, lambda self, fn=fn: fn(self))
    globals()[cls_name] = cls
    return cls


# Placeholder / non-individual owners on a sensitive endpoint must error.
_PLACEHOLDERS = ["team", "ops", "admin", "support", "oncall", "on call",
                 "n/a", "none", "unknown", "tbd", "platform team",
                 "security team", "api team", "the team", "owner", "x",
                 "D L", "Dana L", "J. Smith", "dana@example.com",
                 "dana123 levi", "backend squad", "sre", "devops",
                 "engineering", "helpdesk", "root", "system"]
_gen("PlaceholderOwners", {
    f"placeholder_{i}": (lambda owner: lambda self: self.assertTrue(
        find(ev(_with_owner(owner)), "endpoint-owner-placeholder"),
        owner))(owner)
    for i, owner in enumerate(_PLACEHOLDERS)})


def _with_owner(owner):
    data = fresh()
    endpoint(data, "login")["owner"] = owner
    return data


# Every evidence section absent or null fails closed.
_SECTIONS = ["counter_store", "identity", "auth_controls",
             "response_behavior", "global_limits", "bot_defense",
             "observability", "enforcement_evidence"]
_section_cases = {}
for _section in _SECTIONS:
    _section_cases[f"missing_{_section}"] = (
        lambda section: lambda self: self.assertTrue(has(
            ev(_without_section(section)), "missing-evidence-section"),
            section))(_section)
    _section_cases[f"null_{_section}"] = (
        lambda section: lambda self: self.assertTrue(has(
            ev(_null_section(section)), "missing-evidence-section"),
            section))(_section)
_gen("MissingSections", _section_cases)


def _without_section(section):
    data = fresh(); del data[section]; return data


def _null_section(section):
    data = fresh(); data[section] = None; return data


# Policy weakening past every hard bound (both directions) is clamped+failed.
_policy_cases = {}
for _field, (_default, _lo, _hi) in g.SCALAR_POLICY.items():
    _policy_cases[f"weaken_{_field}"] = (
        lambda field, hi: lambda self: self.assertTrue(has(
            ev(_with_policy({field: hi * 2 + 1})), "policy-hard-floor"),
            field))(_field, _hi)
    _policy_cases[f"below_floor_{_field}"] = (
        lambda field, lo: lambda self: self.assertTrue(has(
            ev(_with_policy({field: lo - 1 if lo else -1})),
            "policy-hard-floor"), field))(_field, _lo)
for _sens, (_default, _hi) in g.SUSTAINED_POLICY.items():
    _policy_cases[f"weaken_sustained_{_sens}"] = (
        lambda sens, hi: lambda self: self.assertTrue(has(
            ev(_with_policy({"max_sustained_rps": {sens: hi * 2}})),
            "policy-hard-floor"), sens))(_sens, _hi)
_gen("PolicyHardFloors", _policy_cases)


def _with_policy(policy):
    data = fresh(); data["policy"] = policy; return data


# Sustained-rate cap enforced for every sensitivity class.
_SENS_RULE = {"auth": "login-ip", "password_reset": "reset-ip",
              "otp": "otp-ip", "payment": "payments-user",
              "admin": "admin-user", "search": "search-ip",
              "export": "export-user", "read": "profile-user"}
_gen("SustainedCaps", {
    f"sustained_{sens}": (lambda rid: lambda self: self.assertTrue(has(
        ev(_huge_rule(rid)), "sustained-rate-too-high"), rid))(rid)
    for sens, rid in _SENS_RULE.items()})


def _huge_rule(rid):
    data = fresh()
    r = rule(data, rid)
    r["limit"] = 1_000_000; r["window_seconds"] = 60; r["burst_limit"] = None
    return data


# Declared-summary mismatch is integrity for every field.
_gen("SummaryMismatch", {
    f"mismatch_{field}": (lambda field: lambda self: self.assertTrue(
        find(ev(_lying_summary(field)), "declared-summary-mismatch")[0]
        ["integrity"], field))(field)
    for field in sorted(g.SUMMARY_FIELDS)})


def _lying_summary(field):
    data = fresh()
    data["declared_summary"][field] += 7
    return data


# Auth-control toggles each produce their finding.
_AUTH_TOGGLES = {
    "progressive_backoff": "backoff-missing",
    "mfa_step_up": "mfa-step-up-missing",
    "credential_stuffing_defense": "credential-stuffing-defense-missing",
    "breached_password_screening": "breached-password-screening-missing",
    "enumeration_safe_responses": "enumeration-unsafe",
    "account_recovery_rate_limited": "account-recovery-not-rate-limited",
    "lockout_enabled": "lockout-missing",
}
_gen("AuthToggles", {
    f"toggle_{field}": (lambda field, expected: lambda self:
        self.assertTrue(has(ev(_auth_off(field)), expected), field))(
        field, expected)
    for field, expected in _AUTH_TOGGLES.items()})


def _auth_off(field):
    data = fresh(); data["auth_controls"][field] = False; return data


# Spoofable identity evasions: untrusted sources and header spellings.
_SPOOF_CASES = {
    "xff_untrusted": {"ip_source": "x_forwarded_for_untrusted"},
    "x_real_ip_untrusted": {"ip_source": "x_real_ip_untrusted",
                            "header_name": "X-Real-IP"},
    "custom_header_untrusted": {"ip_source": "custom_header_untrusted",
                                "header_name": "X-Client-IP"},
    "direct_peer_with_xff_header": {"ip_source": "direct_peer",
                                    "trusted_proxy_count": 0},
    "direct_peer_with_forwarded_header": {
        "ip_source": "direct_peer", "trusted_proxy_count": 0,
        "header_name": "Forwarded"},
    "direct_peer_with_true_client_ip": {
        "ip_source": "direct_peer", "trusted_proxy_count": 0,
        "header_name": "True-Client-IP"},
}
_gen("SpoofableIdentity", {
    name: (lambda changes: lambda self: self.assertTrue(has(
        ev(_identity(changes)), "spoofable-client-ip")))(changes)
    for name, changes in _SPOOF_CASES.items()})


def _identity(changes):
    data = fresh(); data["identity"].update(changes); return data


# Non-canonical enum spellings are normalized for checking (evasion gains
# nothing) and still fail schema.
_ENUM_EVASIONS = {
    "fail_open_upper": (lambda d: d["counter_store"].update(
        fail_mode="FAIL_OPEN"), "fail-open-sensitive"),
    "fail_open_spaces": (lambda d: d["counter_store"].update(
        fail_mode=" fail_open "), "fail-open-sensitive"),
    "mode_enforce_upper": (lambda d: rule(d, "login-ip").update(
        mode="ENFORCE"), "schema-validation"),
    "keying_ip_plus_user": (lambda d: rule(d, "login-ip").update(
        keying="IP+User"), "keying-pair-not-sufficient"),
    "sensitivity_login_alias": (lambda d: endpoint(d, "login").update(
        sensitivity="login"), "schema-validation"),
    "algorithm_token_dash": (lambda d: rule(d, "payments-user").update(
        algorithm="token-bucket"), "schema-validation"),
    "store_mode_upper": (lambda d: d["counter_store"].update(
        mode="SHARED_REDIS"), "schema-validation"),
    "bad_sensitivity": (lambda d: endpoint(d, "login").update(
        sensitivity="critical"), "schema-validation"),
    "bad_keying": (lambda d: rule(d, "login-ip").update(
        keying="cookie"), "schema-validation"),
    "bad_algorithm": (lambda d: rule(d, "login-ip").update(
        algorithm="magic"), "schema-validation"),
}
_gen("EnumEvasions", {
    name: (lambda mutate, expected: lambda self: self.assertTrue(has(
        ev(_mutated(mutate)), expected), name))(mutate, expected)
    for name, (mutate, expected) in _ENUM_EVASIONS.items()})


def _mutated(mutate):
    data = fresh(); mutate(data); return data


# Person folding: initials, nicknames, homoglyphs, name order, accents.
_SAME_PERSON = [
    ("Dana Levi", "D. Levi"), ("Levi, Dana", "Dana Levi"),
    ("Bob Smith", "Robert Smith"), ("José García", "Jose Garcia"),
    ("Dana Levi", "Dana Levi"), ("Chris Evans", "Christopher Evans"),
    ("Mike Cohen", "Michael Cohen"), ("Dana Levi", "DАNA LEVI"),
    ("Kate Rosen", "Katherine Rosen"), ("J Smith", "John Smith"),
]
_DIFF_PERSON = [
    ("Dana Levi", "Noam Cohen"), ("Ann Smith", "Anna Smith"),
    ("Dana Levi", "Dana Cohen"), ("Bob Smith", "Alice Smith"),
]
_person_cases = {}
for _i, (_a, _b) in enumerate(_SAME_PERSON):
    _person_cases[f"same_{_i}"] = (
        lambda a, b: lambda self: self.assertTrue(
            g.same_person(a, b), f"{a} vs {b}"))(_a, _b)
for _i, (_a, _b) in enumerate(_DIFF_PERSON):
    _person_cases[f"diff_{_i}"] = (
        lambda a, b: lambda self: self.assertFalse(
            g.same_person(a, b), f"{a} vs {b}"))(_a, _b)
_gen("PersonFolding", _person_cases)

# Waiver self-approval evasions through name folding.
_WAIVER_EVASIONS = ["M. Rosen", "Rosen, Maya", "maya rosen", "MAYA ROSEN",
                    "N. Cohen", "Noam  Cohen"]
_gen("WaiverSelfApprovalEvasions", {
    f"evasion_{i}": (lambda approver: lambda self: self.assertTrue(has(
        ev(waived_data([waiver(approved=approver)])),
        "waiver-self-approval"), approver))(approver)
    for i, approver in enumerate(_WAIVER_EVASIONS)})



# ---------------------------------------------------------------------------
# Improvement round 1 (v1.1.0): regression tests for every clean-PASS
# hole found by the independent reviewer (8.7/10 FAIL).
# ---------------------------------------------------------------------------

def _allow_entry(eid, scope, identity_type="service",
                 identity_ref="svc-billing-worker"):
    return {"entry_id": eid, "identity_type": identity_type,
            "identity_ref": identity_ref, "scope_endpoint_ids": scope,
            "owner": "Noam Cohen", "approved_by": "Dana Levi",
            "expires_at": "2027-01-15T00:00:00Z", "bypass_auth": False,
            "reason": ("Scoped bypass for a named internal worker during "
                       "provider incidents; reviewed monthly by owner.")}


class TierCoverage(unittest.TestCase):
    def test_login_rules_tier_enterprise_only_fails(self):
        data = fresh()
        for r in data["rules"]:
            if r["endpoint_id"] == "login":
                r["tier_id"] = "enterprise"
        report = ev(data)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "tier-only-coverage"))
        self.assertTrue(has(report, "missing-per-account-limit"))
        self.assertTrue(has(report, "missing-per-ip-limit"))
        self.assertEqual(report["coverage"]["endpoints_with_enforced_rule"],
                         "7/8")
        self.assertEqual(report["coverage"]["auth_family_fully_keyed"],
                         "2/3")

    def test_login_rules_tier_free_only_fails(self):
        data = fresh()
        for r in data["rules"]:
            if r["endpoint_id"] == "login":
                r["tier_id"] = "free"
        self.assertEqual(ev(data)["verdict"], "FAIL")

    def test_payment_tier_only_fails(self):
        data = fresh(); rule(data, "payments-user")["tier_id"] = "enterprise"
        report = ev(data)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "tier-only-coverage"))

    def test_export_tier_only_fails(self):
        data = fresh(); rule(data, "export-user")["tier_id"] = "free"
        report = ev(data)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "tier-only-coverage"))

    def test_authenticated_tier_complete_coverage_passes(self):
        data = fresh()
        base = rule(data, "payments-user")
        data["rules"] = [r for r in data["rules"]
                         if r["rule_id"] != "payments-user"]
        for tier in ("free", "pro", "enterprise"):
            clone = copy.deepcopy(base)
            clone["rule_id"] = f"payments-{tier}"
            clone["tier_id"] = tier
            data["rules"].append(clone)
        report = ev(fix_summary(data))
        self.assertFalse(has(report, "tier-only-coverage"))
        self.assertEqual(report["verdict"], "PASS")

    def test_authenticated_tier_incomplete_fails(self):
        data = fresh()
        base = rule(data, "payments-user")
        data["rules"] = [r for r in data["rules"]
                         if r["rule_id"] != "payments-user"]
        for tier in ("free", "pro"):  # enterprise missing
            clone = copy.deepcopy(base)
            clone["rule_id"] = f"payments-{tier}"
            clone["tier_id"] = tier
            data["rules"].append(clone)
        self.assertEqual(ev(fix_summary(data))["verdict"], "FAIL")


class AbsoluteBurst(unittest.TestCase):
    def _burst_mutation(self, rid, burst=43200):
        data = fresh()
        r = rule(data, rid)
        r["limit"] = 43200; r["window_seconds"] = 86400
        r["burst_limit"] = burst
        return ev(data)

    def test_payments_day_window_huge_burst_fails(self):
        report = self._burst_mutation("payments-user")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "burst-absolute-excessive"))

    def test_search_day_window_huge_burst_fails(self):
        report = self._burst_mutation("search-ip")
        self.assertTrue(has(report, "burst-absolute-excessive"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_admin_day_window_huge_burst_fails(self):
        report = self._burst_mutation("admin-user")
        self.assertTrue(has(report, "burst-absolute-excessive"))

    def test_profile_day_window_huge_burst_fails(self):
        report = self._burst_mutation("profile-user")
        self.assertTrue(has(report, "burst-absolute-excessive"))

    def test_undeclared_burst_uses_limit(self):
        report = self._burst_mutation("payments-user", burst=None)
        self.assertTrue(has(report, "burst-absolute-excessive"))

    def test_exactly_86400_window_no_shorter_layer_warns(self):
        data = fresh()
        r = rule(data, "payments-user")
        r["limit"] = 400; r["window_seconds"] = 86400; r["burst_limit"] = 400
        report = ev(data)
        self.assertTrue(has(report, "window-too-long-sensitive"))

    def test_burst_policy_hard_floor(self):
        data = fresh()
        data["policy"] = {"max_burst_per_identity": {"payment": 10 ** 9}}
        self.assertTrue(has(ev(data), "policy-hard-floor"))


class SensitivityPathCrossCheck(unittest.TestCase):
    def test_relabel_sensitive_to_write_or_public_fails(self):
        for eid in ("login", "password-reset", "otp-verify", "payments",
                    "admin-users", "export-customers", "search"):
            for fake in ("write", "public"):
                with self.subTest(endpoint=eid, fake=fake):
                    data = fresh()
                    endpoint(data, eid)["sensitivity"] = fake
                    report = ev(fix_summary(data))
                    found = find(report, "sensitivity-path-mismatch")
                    self.assertTrue(found and found[0]["integrity"])
                    self.assertEqual(report["verdict"], "FAIL")

    def test_records_zero_export_search_admin_error(self):
        for eid in ("export-customers", "search", "admin-users"):
            with self.subTest(endpoint=eid):
                data = fresh()
                endpoint(data, eid)["records_per_response"] = 0
                found = find(ev(data), "records-per-response-implausible")
                self.assertTrue(found and found[0]["severity"] == "error")

    def test_export_records_one_implausible(self):
        data = fresh()
        endpoint(data, "export-customers")["records_per_response"] = 1
        report = ev(data)
        self.assertTrue(has(report, "records-per-response-implausible"))
        self.assertEqual(report["verdict"], "FAIL")


class CrossEndpointAggregation(unittest.TestCase):
    def _extra_login_channels(self, count):
        data = fresh()
        login_ep = endpoint(data, "login")
        login_rules = [r for r in data["rules"]
                       if r["endpoint_id"] == "login"]
        for i in range(count):
            clone = copy.deepcopy(login_ep)
            clone["endpoint_id"] = f"login-{i}"
            clone["path"] = f"/v1/auth/login-{i}"
            data["endpoints"].append(clone)
            for r in login_rules:
                rc = copy.deepcopy(r)
                rc["rule_id"] = f"{r['rule_id']}-{i}"
                rc["endpoint_id"] = f"login-{i}"
                data["rules"].append(rc)
        return fix_summary(data)

    def test_twenty_extra_login_channels_aggregate_fails(self):
        report = ev(self._extra_login_channels(20))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "aggregate-auth-rate"))
        self.assertEqual(
            report["metrics"]["aggregate_login_attempts_per_day_per_account"],
            1050)

    def test_two_login_channels_within_budget_passes(self):
        report = ev(self._extra_login_channels(1))
        self.assertFalse(has(report, "aggregate-auth-rate"))
        self.assertEqual(report["verdict"], "PASS")

    def test_reset_channels_aggregate_issuance_fails(self):
        data = fresh()
        for i in range(3):
            clone = copy.deepcopy(endpoint(data, "password-reset"))
            clone["endpoint_id"] = f"password-reset-{i}"
            clone["path"] = f"/v1/auth/password-reset-{i}"
            data["endpoints"].append(clone)
            for r in [r for r in data["rules"]
                      if r["endpoint_id"] == "password-reset"]:
                rc = copy.deepcopy(r)
                rc["rule_id"] = f"{r['rule_id']}-{i}"
                rc["endpoint_id"] = f"password-reset-{i}"
                data["rules"].append(rc)
        report = ev(fix_summary(data))
        self.assertTrue(has(report, "aggregate-issuance-rate"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_otp_channels_aggregate_codes_fails(self):
        data = fresh()
        for i in range(3):
            clone = copy.deepcopy(endpoint(data, "otp-verify"))
            clone["endpoint_id"] = f"otp-verify-{i}"
            clone["path"] = f"/v1/auth/otp/verify-{i}"
            data["endpoints"].append(clone)
            for r in [r for r in data["rules"]
                      if r["endpoint_id"] == "otp-verify"]:
                rc = copy.deepcopy(r)
                rc["rule_id"] = f"{r['rule_id']}-{i}"
                rc["endpoint_id"] = f"otp-verify-{i}"
                data["rules"].append(rc)
        report = ev(fix_summary(data))
        self.assertTrue(has(report, "aggregate-issuance-rate"))
        self.assertEqual(
            report["metrics"]["aggregate_otp_codes_per_day_per_account"],
            80)


class AllowlistAggregation(unittest.TestCase):
    def test_same_identity_split_eight_entries_fails(self):
        data = fresh()
        data["allowlist"] = [
            _allow_entry(f"split-{i}", [e["endpoint_id"]])
            for i, e in enumerate(data["endpoints"])]
        report = ev(fix_summary(data))
        found = find(report, "allowlist-aggregate-scope")
        self.assertTrue(found and found[0]["severity"] == "error")
        self.assertEqual(report["verdict"], "FAIL")

    def test_eight_slash19_union_to_slash16_on_login_fails(self):
        data = fresh()
        data["allowlist"] = [
            _allow_entry(f"net-{i}", ["login"], "cidr",
                         f"10.{i * 32}.0.0/19") for i in range(8)]
        report = ev(fix_summary(data))
        self.assertTrue(has(report, "allowlist-broad-network"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_single_slash16_on_login_fails(self):
        data = fresh()
        data["allowlist"] = [_allow_entry("net", ["login"], "cidr",
                                          "10.0.0.0/16")]
        report = ev(fix_summary(data))
        found = find(report, "allowlist-broad-network")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_slash16_on_auth_family_errors_not_warns(self):
        data = fresh()
        data["allowlist"] = [_allow_entry(
            "net", ["login", "otp-verify", "password-reset"], "cidr",
            "10.0.0.0/16")]
        report = ev(fix_summary(data))
        found = find(report, "allowlist-broad-network")
        self.assertTrue(found and found[0]["severity"] == "error")
        self.assertEqual(report["verdict"], "FAIL")

    def test_narrow_slash32_on_login_ok(self):
        data = fresh()
        data["allowlist"] = [_allow_entry("net", ["login"], "cidr",
                                          "10.0.0.1/32")]
        self.assertFalse(has(ev(fix_summary(data)),
                             "allowlist-broad-network"))

    def test_allowlist_all_endpoints_one_entry_errors(self):
        data = fresh()
        data["allowlist"] = [_allow_entry(
            "all", [e["endpoint_id"] for e in data["endpoints"]])]
        found = find(ev(fix_summary(data)), "allowlist-scope-too-broad")
        self.assertTrue(found and found[0]["severity"] == "error")


class OtpOverlap(unittest.TestCase):
    def test_expiry_60min_fails(self):
        data = fresh()
        data["auth_controls"]["otp_expiry_minutes"] = 60
        data["auth_controls"]["otp_resend_cooldown_seconds"] = 60
        data["auth_controls"]["otp_max_attempts"] = 5
        report = ev(data)
        self.assertTrue(has(report, "otp-expiry-excessive"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_invalidation_absent_fails_closed(self):
        data = fresh()
        del data["auth_controls"]["otp_resend_invalidates_previous"]
        report = ev(data)
        self.assertTrue(has(report, "otp-resend-not-invalidating"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_invalidation_false_fails(self):
        data = fresh()
        data["auth_controls"]["otp_resend_invalidates_previous"] = False
        self.assertTrue(has(ev(data), "otp-resend-not-invalidating"))

    def test_concurrent_codes_multiply_probability(self):
        data = fresh()
        ac = data["auth_controls"]
        ac["otp_resend_invalidates_previous"] = False
        ac["otp_expiry_minutes"] = 15
        ac["otp_resend_cooldown_seconds"] = 30
        ac["otp_digits"] = 5
        rule(data, "otp-account")["limit"] = 200
        rule(data, "otp-account-daily")["limit"] = 200
        rule(data, "otp-account-daily")["burst_limit"] = 100
        report = ev(data)
        self.assertEqual(report["metrics"]["otp_concurrent_codes"], 30)
        self.assertTrue(has(report, "otp-guessing-probability"))

    def test_otp_expiry_policy_hard_floor(self):
        data = fresh()
        data["policy"] = {"max_otp_expiry_minutes": 600}
        self.assertTrue(has(ev(data), "policy-hard-floor"))


class NicknameFoldingRound1(unittest.TestCase):
    PAIRS = [("Robert", "Bobby"), ("Stephen", "Steve"),
             ("Edward", "Ed"), ("Alice", "Al"), ("Matthew", "Matt"),
             ("Andrew", "Andy"), ("Jonathan", "Jon"),
             ("Richard", "Rick"), ("Charles", "Chuck"),
             ("Margaret", "Peggy"), ("Jennifer", "Jenny"),
             ("Jessica", "Jess"), ("Patricia", "Pat"),
             ("Steven", "Stephen"), ("Sara", "Sarah")]

    def test_nickname_pairs_same_person(self):
        for a, b in self.PAIRS:
            with self.subTest(a=a, b=b):
                self.assertTrue(
                    g.same_person(f"{a} Smith", f"{b} Smith"))

    def test_hyphenated_surname_extension_same_person(self):
        self.assertTrue(g.same_person("Maya Rosen", "Maya Rosen-Levi"))
        self.assertTrue(g.same_person("Maya Rosen-Levi", "Maya Rosen"))
        self.assertTrue(g.same_person("Maya Levi", "Maya Rosen-Levi"))

    def test_ann_is_not_anna(self):
        self.assertFalse(g.same_person("Ann Smith", "Anna Smith"))

    def test_waiver_approver_hyphenated_owner_rejected(self):
        report = ev(waived_data([waiver(requested="Dana Levi",
                                        approved="Maya Rosen-Levi")]))
        # subject observability owner is Noam Cohen; use search subject
        data = fresh()
        data["observability"]["dashboard"] = False
        data["policy"] = {"waivers": [waiver(
            subject="search", requested="Dana Levi",
            approved="Maya Rosen-Levi")]}
        self.assertTrue(has(ev(data), "waiver-self-approval"))
        self.assertIsNotNone(report)


class IdentityConsistency(unittest.TestCase):
    def test_cf_verified_with_xff_and_no_proxies_fails(self):
        data = fresh()
        data["identity"].update(
            ip_source="cf_connecting_ip_verified",
            header_name="X-Forwarded-For",
            trusted_proxies_configured=False, trusted_proxy_count=0)
        report = ev(data)
        found = find(report, "identity-evidence-inconsistent")
        self.assertTrue(found and found[0]["severity"] == "error")
        self.assertEqual(report["verdict"], "FAIL")

    def test_cf_verified_consistent_passes(self):
        data = fresh()
        data["identity"].update(
            ip_source="cf_connecting_ip_verified",
            header_name="CF-Connecting-IP",
            trusted_proxies_configured=True, trusted_proxy_count=1)
        self.assertEqual(ev(data)["verdict"], "PASS")


class EscalatedPostures(unittest.TestCase):
    def test_global_ceiling_1e9_errors(self):
        data = fresh()
        data["global_limits"]["requests_per_second"] = 10 ** 9
        found = find(ev(data), "global-ceiling-excessive")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_free_tier_100m_errors(self):
        data = fresh()
        data["quota_tiers"][0]["requests_per_day"] = 100_000_000
        data["quota_tiers"][1]["requests_per_day"] = 200_000_000
        data["quota_tiers"][2]["requests_per_day"] = 300_000_000
        found = find(ev(data), "quota-free-tier-excessive")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_fallback_strictness_undeclared_errors(self):
        data = fresh()
        data["counter_store"]["fail_mode"] = "fail_open_with_local_fallback"
        found = find(ev(data), "fail-open-fallback")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_fallback_strict_declared_warns_only(self):
        data = fresh()
        data["counter_store"]["fail_mode"] = "fail_open_with_local_fallback"
        data["counter_store"]["local_fallback_strict"] = True
        report = ev(data)
        found = find(report, "fail-open-fallback")
        self.assertTrue(found and found[0]["severity"] == "warning")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_eventual_consistency_sensitive_errors(self):
        data = fresh()
        data["counter_store"]["consistency"] = "eventual"
        found = find(ev(data), "counter-eventual-consistency")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_search_keyed_none_or_global_errors(self):
        for keying in ("none", "global"):
            with self.subTest(keying=keying):
                data = fresh(); rule(data, "search-ip")["keying"] = keying
                found = find(ev(data), "keying-none-or-global", "search-ip")
                self.assertTrue(found and found[0]["severity"] == "error")

    def test_profile_keyed_global_errors(self):
        data = fresh(); rule(data, "profile-user")["keying"] = "global"
        found = find(ev(data), "keying-none-or-global", "profile-user")
        self.assertTrue(found and found[0]["severity"] == "error")


class PlausibilityRound1(unittest.TestCase):
    def test_retry_after_86400_errors(self):
        data = fresh()
        data["response_behavior"]["retry_after_seconds"] = 86400
        report = ev(data)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "implausible-evidence-value"))

    def test_alert_threshold_huge_errors(self):
        data = fresh()
        data["observability"]["alert_threshold_429_per_minute"] = 10 ** 9
        found = find(ev(data), "implausible-evidence-value")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_bot_threshold_extremes_error(self):
        for value in (1.0, 0.01):
            with self.subTest(value=value):
                data = fresh()
                data["bot_defense"]["bot_score_threshold"] = value
                found = find(ev(data), "implausible-evidence-value")
                self.assertTrue(found and found[0]["severity"] == "error")

    def test_incident_review_2020_errors(self):
        data = fresh()
        data["enforcement_evidence"]["last_incident_review_at"] = \
            "2020-01-01T09:00:00Z"
        found = find(ev(data), "implausible-evidence-value")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_runbook_javascript_scheme_errors(self):
        data = fresh()
        data["observability"]["runbook_url"] = "javascript:alert(1)"
        report = ev(data)
        self.assertTrue(has(report, "implausible-evidence-value"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_captcha_after_zero_not_clean_pass(self):
        data = fresh()
        data["auth_controls"]["captcha_after_failures"] = 0
        report = ev(data)
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertTrue(has(report, "implausible-evidence-value"))

    def test_placeholder_owners_rejected(self):
        for owner in ("John Doe", "Foo Bar", "Aaa Bbb", "Lorem Ipsum"):
            with self.subTest(owner=owner):
                self.assertFalse(g.owner_is_named(owner))
                data = fresh(); endpoint(data, "login")["owner"] = owner
                self.assertTrue(has(ev(data),
                                    "endpoint-owner-placeholder"))


class DuplicateRouteNormalization(unittest.TestCase):
    def _dup(self, path):
        data = fresh()
        clone = copy.deepcopy(endpoint(data, "login"))
        clone["endpoint_id"] = "login-alias"
        clone["path"] = path
        data["endpoints"].append(clone)
        return ev(fix_summary(data))

    def test_case_variant_duplicate(self):
        self.assertTrue(has(self._dup("/V1/AUTH/LOGIN"),
                            "duplicate-endpoint-route"))

    def test_double_slash_duplicate(self):
        self.assertTrue(has(self._dup("//v1/auth//login"),
                            "duplicate-endpoint-route"))

    def test_percent_encoded_duplicate(self):
        self.assertTrue(has(self._dup("/v1/auth/%6cogin"),
                            "duplicate-endpoint-route"))

    def test_query_string_duplicate(self):
        self.assertTrue(has(self._dup("/v1/auth/login?x=1"),
                            "duplicate-endpoint-route"))


class FalsePositiveEscapeHatches(unittest.TestCase):
    def test_health_endpoint_without_rule_passes(self):
        data = fresh()
        data["endpoints"].append({
            "endpoint_id": "healthz", "method": "GET", "path": "/healthz",
            "sensitivity": "health", "auth_required": False,
            "owner": "Maya Rosen", "records_per_response": 0,
            "contains_pii": False, "expensive": False})
        fix_summary(data)
        data["declared_summary"]["endpoints_without_enforced_rules"] = 0
        report = ev(data)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["coverage"]["endpoints_with_enforced_rule"],
                         "8/8")

    def test_health_sensitivity_on_real_route_fails(self):
        data = fresh()
        endpoint(data, "profile")["sensitivity"] = "health"
        report = ev(fix_summary(data))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "sensitivity-path-mismatch"))

    def test_public_catalog_100rps_via_policy(self):
        data = fresh()
        data["endpoints"].append({
            "endpoint_id": "catalog", "method": "GET",
            "path": "/v1/catalog", "sensitivity": "public",
            "auth_required": False, "owner": "Maya Rosen",
            "records_per_response": 10, "contains_pii": False,
            "expensive": False})
        data["rules"].append({
            "rule_id": "catalog-ip", "endpoint_id": "catalog",
            "algorithm": "token_bucket", "limit": 100,
            "window_seconds": 1, "burst_limit": 100, "keying": "ip",
            "cost_weight": 1, "mode": "enforce", "tier_id": None})
        fix_summary(data)
        self.assertTrue(has(ev(data), "sustained-rate-too-high"))
        report = ev(data, {"max_sustained_rps": {"public": 100},
                           "max_scraping_records_per_day": 90_000_000})
        self.assertEqual(report["verdict"], "PASS")

    def test_shared_nat_login_ip_cap_via_policy(self):
        data = fresh()
        daily = rule(data, "login-ip-daily")
        daily["limit"] = 10000; daily["burst_limit"] = 1000
        self.assertEqual(ev(data)["verdict"], "FAIL")
        report = ev(data, {
            "max_login_attempts_per_day_per_ip": 10000,
            "max_sustained_rps": {"auth": 0.2}})
        self.assertEqual(report["verdict"], "PASS")

class PostPassPolishV111(unittest.TestCase):
    # v1.1.1: cheap fixes from the independent PASS review.
    def test_spoofable_headers_direct_peer_no_trusted_proxies(self):
        for header in ("CF-Connecting-IP", "X-Original-Forwarded-For",
                       "X-Forwarded", "X-Azure-ClientIP",
                       "Fastly-Client-IP", "True-Client-IP",
                       "X-Real-IP"):
            with self.subTest(header=header):
                data = fresh()
                data["identity"].update(
                    ip_source="direct_peer",
                    trusted_proxies_configured=False,
                    trusted_proxy_count=0, header_name=header)
                report = ev(data)
                found = find(report, "spoofable-client-ip")
                self.assertTrue(found and found[0]["integrity"]
                                and found[0]["severity"] == "error")
                self.assertEqual(report["verdict"], "FAIL")

    def test_any_declared_header_direct_peer_no_trusted_proxies(self):
        data = fresh()
        data["identity"].update(
            ip_source="direct_peer", trusted_proxies_configured=False,
            trusted_proxy_count=0, header_name="X-Custom-Client-IP")
        report = ev(data)
        found = find(report, "spoofable-client-ip")
        self.assertTrue(found and found[0]["integrity"])
        self.assertEqual(report["verdict"], "FAIL")
        # No duplicate contradictory-evidence warning on top.
        self.assertFalse(has(report, "identity-evidence-inconsistent"))

    def test_declared_header_direct_peer_with_trusted_proxies_warns(self):
        # Proxies configured/declared: contradictory evidence and
        # proxy-IP collapse warnings, not spoofable-header integrity.
        data = fresh()
        data["identity"].update(ip_source="direct_peer",
                                header_name="X-Custom-Client-IP")
        report = ev(data)
        self.assertFalse(has(report, "spoofable-client-ip"))
        self.assertTrue(has(report, "identity-evidence-inconsistent"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_cf_connecting_ip_verified_variant_still_passes(self):
        data = fresh()
        data["identity"].update(
            ip_source="cf_connecting_ip_verified",
            header_name="CF-Connecting-IP",
            trusted_proxies_configured=True, trusted_proxy_count=1)
        self.assertEqual(ev(data)["verdict"], "PASS")

    def test_sensitivity_keyword_gaps_relabelled_public_fail(self):
        for path in ("/v1/passcode", "/v1/magic-link", "/v1/magic_link",
                     "/v1/internal/users", "/v1/manage/users"):
            with self.subTest(path=path):
                data = fresh()
                login = endpoint(data, "login")
                login["path"] = path
                login["sensitivity"] = "public"
                report = ev(fix_summary(data))
                found = find(report, "sensitivity-path-mismatch",
                             "login")
                self.assertTrue(found and found[0]["integrity"])
                self.assertEqual(report["verdict"], "FAIL")

    def test_sensitivity_keyword_mapping_levels(self):
        self.assertEqual(
            g.inferred_sensitivities("/v1/passcode")[0],
            {"auth", "password_reset", "otp"})
        self.assertEqual(
            g.inferred_sensitivities("/v1/magic-link")[0],
            {"auth", "password_reset", "otp"})
        self.assertEqual(
            g.inferred_sensitivities("/v1/magic_link")[0],
            {"auth", "password_reset", "otp"})
        self.assertEqual(
            g.inferred_sensitivities("/v1/internal/users")[0],
            {"admin", "export"})
        self.assertEqual(
            g.inferred_sensitivities("/v1/manage/users")[0],
            {"admin", "export"})

    def test_passcode_declared_auth_still_clean_pass(self):
        data = fresh()
        endpoint(data, "login")["path"] = "/v1/passcode"
        self.assertEqual(ev(data)["verdict"], "PASS")

    def test_otp_short_code_warns_at_probability_boundary(self):
        # Healthy caps: 4 digits sits exactly at the daily guessing
        # cap and inside the per-code cap, so only the short-code
        # warning fires -- PASS_WITH_WARNINGS, never a clean PASS.
        for digits in (4, 5):
            with self.subTest(digits=digits):
                data = fresh()
                data["auth_controls"]["otp_digits"] = digits
                report = ev(data)
                found = find(report, "otp-short-code")
                self.assertTrue(found
                                and found[0]["severity"] == "warning")
                self.assertFalse(has(report,
                                     "otp-guessing-probability"))
                self.assertEqual(report["verdict"],
                                 "PASS_WITH_WARNINGS")

    def test_otp_six_digits_no_short_code_warning(self):
        report = ev(fresh())
        self.assertFalse(has(report, "otp-short-code"))
        self.assertEqual(report["verdict"], "PASS")

    def test_allowlist_unspecified_address_is_wildcard(self):
        for ref in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0"):
            with self.subTest(ref=ref):
                data = fresh()
                data["allowlist"][0].update(
                    identity_type="ip", identity_ref=ref,
                    scope_endpoint_ids=["search"])
                report = ev(data)
                found = find(report, "allowlist-wildcard")
                self.assertTrue(found and found[0]["integrity"]
                                and found[0]["severity"] == "error")
                self.assertEqual(report["verdict"], "FAIL")

    def test_allowlist_unspecified_cidr_host_is_wildcard(self):
        for ref in ("0.0.0.0/32", "::/128"):
            with self.subTest(ref=ref):
                data = fresh()
                data["allowlist"][0].update(
                    identity_type="cidr", identity_ref=ref,
                    scope_endpoint_ids=["search"])
                report = ev(data)
                found = find(report, "allowlist-wildcard")
                self.assertTrue(found and found[0]["integrity"])
                self.assertEqual(report["verdict"], "FAIL")


if __name__ == "__main__":
    unittest.main()
