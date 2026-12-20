"""Tests for http_security_headers_csp_guard.

unittest-style (also pytest-compatible):
    python3 -m unittest discover -s tests
"""
import copy
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "http_security_headers_csp_guard.py"
spec = importlib.util.spec_from_file_location(
    "http_security_headers_csp_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-20T12:00:00Z"
GOOD_NONCE = "xQ41HT7AUEIr88+c72WDGe3k"  # 18 bytes, high-entropy shape


def healthy():
    return copy.deepcopy(guard.template_export(NOW))


def audit(export, policy=None):
    embedded = {}
    if isinstance(export, dict) and export.get("policy") is not None:
        embedded = guard.validate_policy(export["policy"], "embedded")
    merged = dict(embedded)
    if policy:
        merged.update(guard.validate_policy(policy, "policy"))
    report, aud = guard.audit(export, merged, NOW)
    report["policy_source"] = "test"
    return report, aud


def rules(report):
    return {f["rule"] for f in report["findings"]}


def severities(report, rule):
    return [f["severity"] for f in report["findings"] if f["rule"] == rule]


def site(export, index=0):
    return export["sites"][index]


def set_header(export, name, values, index=0):
    headers = site(export, index)["headers"]
    for key in list(headers):
        if key.lower() == name.lower():
            del headers[key]
    if values is not None:
        headers[name] = values


def set_csp(export, value, index=0):
    set_header(export, "Content-Security-Policy",
               [value] if value is not None else None, index)


def run_cli(*args, stdin_file=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, timeout=60)


def write_tmp(payload):
    fh = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    if isinstance(payload, str):
        fh.write(payload)
    else:
        json.dump(payload, fh)
    fh.close()
    return fh.name


class TestTemplateAndVerdicts(unittest.TestCase):
    def test_template_passes_clean(self):
        report, _ = audit(healthy())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["risk_score"], 0)

    def test_healthy_example_passes(self):
        export = json.loads((ROOT / "examples" / "healthy.json").read_text())
        report, _ = audit(export)
        self.assertEqual(report["verdict"], "PASS")

    def test_failing_example_fails(self):
        export = json.loads((ROOT / "examples" / "failing.json").read_text())
        report, _ = audit(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["risk_score"], 100)
        for rule in ("csp-unsafe-inline", "csp-unsafe-eval",
                     "cache-sensitive-public", "cookie-session-insecure",
                     "cors-credentialed-wildcard", "hsts-missing"):
            self.assertIn(rule, rules(report))

    def test_warnings_only_verdict_exit_1(self):
        export = healthy()
        set_header(export, "Server", ["ExampleServer"])
        report, _ = audit(export)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(report["exit_code"], 1)

    def test_empty_sites_never_pass(self):
        export = healthy()
        export["sites"] = []
        report, _ = audit(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("empty-export", rules(report))

    def test_missing_sites_field(self):
        export = healthy()
        del export["sites"]
        report, _ = audit(export)
        self.assertIn("missing-field", rules(report))
        self.assertIn("empty-export", rules(report))

    def test_stale_export(self):
        export = healthy()
        export["generated_at"] = "2026-12-01T12:00:00Z"
        report, _ = audit(export)
        self.assertIn("stale-export", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_future_export(self):
        export = healthy()
        export["generated_at"] = "2026-12-20T13:00:00Z"
        report, _ = audit(export)
        self.assertIn("future-export", rules(report))

    def test_naive_generated_at_rejected(self):
        export = healthy()
        export["generated_at"] = "2026-12-20T12:00:00"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))
        self.assertTrue(report["skipped_checks"])

    def test_date_only_generated_at_rejected(self):
        export = healthy()
        export["generated_at"] = "2026-12-20"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_environment_pin_mismatch(self):
        export = healthy()
        export["environment"] = "staging"
        report, _ = audit(export)
        self.assertIn("environment-mismatch", rules(report))

    def test_unknown_top_field(self):
        export = healthy()
        export["surprise"] = True
        report, _ = audit(export)
        self.assertIn("unknown-field", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_unknown_site_field(self):
        export = healthy()
        site(export)["owner"] = "someone"
        report, _ = audit(export)
        self.assertIn("unknown-field", rules(report))

    def test_unknown_cookie_field(self):
        export = healthy()
        site(export)["cookies"][0]["priority"] = "high"
        report, _ = audit(export)
        self.assertIn("unknown-field", rules(report))

    def test_present_but_null_headers(self):
        export = healthy()
        site(export)["headers"] = None
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_present_but_null_cookies(self):
        export = healthy()
        site(export)["cookies"] = None
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_boolean_is_not_int_for_max_age(self):
        export = healthy()
        site(export)["cookies"][0]["max_age_seconds"] = True
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_float_max_age_rejected(self):
        export = healthy()
        site(export)["cookies"][0]["max_age_seconds"] = 3600.0
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_duplicate_site_id(self):
        export = healthy()
        export["sites"].append(copy.deepcopy(export["sites"][0]))
        report, _ = audit(export)
        self.assertIn("duplicate-site-id", rules(report))
        self.assertEqual(report["counts"]["sites"], 2)

    def test_invalid_sensitivity_skips_site(self):
        export = healthy()
        site(export)["sensitivity"] = "super-secret"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))
        self.assertTrue(any(s["site"] == "app-authenticated"
                            for s in report["skipped_checks"]))

    def test_origin_userinfo_flagged(self):
        export = healthy()
        site(export)["origin"] = "https://user:pass@app.example.com"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_origin_with_path_flagged(self):
        export = healthy()
        site(export)["origin"] = "https://app.example.com/login?next=/"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_non_http_origin_rejected(self):
        export = healthy()
        site(export)["origin"] = "ftp://app.example.com"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))
        self.assertEqual(report["counts"]["sites"], 1)

    def test_header_bare_string_value(self):
        export = healthy()
        site(export)["headers"]["X-Frame-Options"] = "DENY"
        report, _ = audit(export)
        self.assertIn("schema-invalid", rules(report))

    def test_header_empty_value_list(self):
        export = healthy()
        set_header(export, "X-Frame-Options", [])
        report, _ = audit(export)
        self.assertIn("header-empty-values", rules(report))

    def test_checks_denominators_honest(self):
        report, _ = audit(healthy())
        counts = report["counts"]
        self.assertEqual(counts["checks_eligible"],
                         counts["checks_run"] + counts["checks_skipped"])
        self.assertGreater(counts["checks_run"], 0)


class TestHostileInput(unittest.TestCase):
    def load(self, text):
        return guard.load_json_bytes(text.encode(), "export")

    def test_duplicate_json_keys(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": 1, "a": 2}')

    def test_nan_constant(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": NaN}')

    def test_infinity_constant(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": Infinity}')

    def test_huge_float_non_finite(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": 1e999}')

    def test_huge_integer(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": 123456789012345678901234567890}')

    def test_deep_nesting(self):
        with self.assertRaises(guard.InputError):
            self.load("[" * 200 + "]" * 200)

    def test_lone_surrogate(self):
        with self.assertRaises(guard.InputError):
            self.load('{"a": "\\ud800"}')

    def test_invalid_utf8(self):
        with self.assertRaises(guard.InputError):
            guard.load_json_bytes(b'{"a": "\xff"}', "export")

    def test_oversized_file(self):
        with self.assertRaises(guard.InputError):
            guard.load_json_bytes(b" " * (guard.MAX_FILE_BYTES + 1),
                                  "export")

    def test_too_many_sites(self):
        export = healthy()
        export["sites"] = [dict(site(export), id="s%d" % i)
                           for i in range(guard.MAX_SITES + 1)]
        with self.assertRaises(guard.InputError):
            audit(export)

    def test_too_many_header_values(self):
        export = healthy()
        set_header(export, "X-Custom", ["v"] * (guard.MAX_VALUES_PER_HEADER + 1))
        with self.assertRaises(guard.InputError):
            audit(export)

    def test_oversized_header_value_input_error(self):
        export = healthy()
        set_header(export, "X-Custom", ["v" * (guard.MAX_HEADER_VALUE_LEN + 1)])
        with self.assertRaises(guard.InputError):
            audit(export)

    def test_cli_input_error_exit_2_no_traceback(self):
        path = write_tmp('{"sites": [], "sites": []}')
        proc = run_cli("check", path)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr + proc.stdout)

    def test_cli_input_error_json(self):
        path = write_tmp("not json")
        proc = run_cli("check", path, "--json")
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["verdict"], "INPUT_ERROR")

    def test_cli_missing_file_exit_2(self):
        proc = run_cli("check", "/nonexistent/export.json")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("/nonexistent", proc.stderr)

    def test_cli_usage_error_exit_2(self):
        proc = run_cli("check")
        self.assertEqual(proc.returncode, 2)

    def test_crlf_header_injection_critical_not_echoed(self):
        export = healthy()
        set_header(export, "X-Custom", ["ok\r\nSet-Cookie: evil=1"])
        report, _ = audit(export)
        self.assertIn("header-injection", rules(report))
        self.assertIn("critical", severities(report, "header-injection"))
        blob = json.dumps(report)
        self.assertNotIn("evil=1", blob)
        self.assertNotIn("\r\nSet-Cookie", blob)

    def test_control_char_header_injection(self):
        export = healthy()
        set_header(export, "X-Custom", ["a\x01b"])
        report, _ = audit(export)
        self.assertIn("header-injection", rules(report))

    def test_obs_fold_flagged(self):
        export = healthy()
        set_header(export, "X-Custom", [" folded"])
        report, _ = audit(export)
        self.assertIn("header-obs-fold", rules(report))

    def test_invalid_header_name(self):
        export = healthy()
        site(export)["headers"]["Bad Header"] = ["x"]
        report, _ = audit(export)
        self.assertIn("header-name-invalid", rules(report))

    def test_duplicate_header_case_merged(self):
        export = healthy()
        site(export)["headers"]["x-frame-options"] = ["SAMEORIGIN"]
        report, _ = audit(export)
        self.assertIn("duplicate-header-case", rules(report))
        # merged conflicting XFO also flagged
        self.assertIn("xfo-invalid", rules(report))

    def test_oversized_header_value_warns(self):
        export = healthy()
        set_header(export, "X-Custom", ["v" * 5000])
        report, _ = audit(export)
        self.assertIn("header-value-oversized", rules(report))


class TestCSP(unittest.TestCase):
    def test_csp_missing_authenticated(self):
        export = healthy()
        set_csp(export, None)
        report, _ = audit(export)
        self.assertIn("high", severities(report, "csp-missing"))

    def test_csp_missing_api_json_is_info_free(self):
        export = healthy()
        s = site(export)
        s["sensitivity"] = "api"
        s["cookies"] = []
        set_csp(export, None)
        set_header(export, "Content-Type", ["application/json"])
        report, _ = audit(export)
        self.assertNotIn("csp-missing", rules(report))

    def test_report_only_is_not_enforcement(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, None)
        set_header(export, "Content-Security-Policy-Report-Only", [value])
        report, _ = audit(export)
        self.assertIn("csp-missing", rules(report))
        self.assertIn("csp-report-only", rules(report))

    def test_unsafe_inline_script_critical_authenticated(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'unsafe-inline'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("critical", severities(report, "csp-unsafe-inline"))

    def test_unsafe_inline_ignored_with_nonce(self):
        # script-src-attr closed explicitly: nonces do not apply to
        # attributes, so without that the inherited 'unsafe-inline'
        # would still allow inline event handlers (see regression
        # tests below).
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'nonce-%s' "
                        "'unsafe-inline'; script-src-attr 'none'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'"
                        % GOOD_NONCE)
        report, _ = audit(export)
        self.assertIn("csp-unsafe-inline-ignored", rules(report))
        self.assertNotIn("critical",
                         severities(report, "csp-unsafe-inline"))

    def test_unsafe_eval_admin_critical(self):
        export = healthy()
        site(export)["sensitivity"] = "admin"
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'unsafe-eval'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("critical", severities(report, "csp-unsafe-eval"))

    def test_wasm_unsafe_eval_info_only(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'wasm-unsafe-eval'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertEqual(severities(report, "csp-unsafe-eval"), ["info"])

    def test_fallback_default_src_poisons_script(self):
        export = healthy()
        set_csp(export, "default-src 'unsafe-inline'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-unsafe-inline", rules(report))

    def test_fallback_worker_via_child_and_script(self):
        directives, _ = guard.parse_csp(
            "default-src 'none'; script-src 'self'; child-src blob:")
        tokens, src = guard.csp_effective(directives, "worker-src")
        self.assertEqual(src, "child-src")
        directives, _ = guard.parse_csp(
            "default-src 'none'; script-src https://cdn.example.com")
        tokens, src = guard.csp_effective(directives, "worker-src")
        self.assertEqual(src, "script-src")

    def test_fallback_frame_via_child(self):
        directives, _ = guard.parse_csp(
            "default-src 'none'; child-src 'self'")
        tokens, src = guard.csp_effective(directives, "frame-src")
        self.assertEqual(src, "child-src")

    def test_non_fetch_directives_do_not_fall_back(self):
        export = healthy()
        set_csp(export, "default-src 'none'; script-src 'self'; "
                        "style-src 'self'; img-src 'self'")
        report, _ = audit(export)
        # default-src 'none' does not cover these:
        self.assertIn("csp-base-uri", rules(report))
        self.assertIn("csp-form-action", rules(report))
        self.assertIn("csp-frame-ancestors", rules(report))
        # but object-src falls back to 'none':
        self.assertNotIn("csp-object-src", rules(report))

    def test_duplicate_directive_first_wins(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "script-src 'unsafe-inline'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-duplicate-directive", rules(report))
        self.assertNotIn("csp-unsafe-inline", rules(report))

    def test_duplicate_directive_permissive_first_still_flagged(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'unsafe-inline'; "
                        "script-src 'self'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-unsafe-inline", rules(report))
        self.assertIn("csp-duplicate-directive", rules(report))

    def test_wildcard_script_via_default(self):
        export = healthy()
        set_csp(export, "default-src *; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-wildcard-script", rules(report))

    def test_wildcard_connect_medium(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "connect-src *; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-wildcard"))

    def test_data_scheme_in_script(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' data:; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        # data: in effective script sources is critical (non-http(s)
        # scheme in script), not merely high.
        self.assertIn("critical", severities(report, "csp-scheme-source"))

    def test_blob_worker_info(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "worker-src blob:; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("info", severities(report, "csp-scheme-source"))

    def test_http_source_on_https(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "http://cdn.example.com; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-http-source"))
        self.assertIn("csp-no-upgrade-insecure", rules(report))

    def test_http_source_with_upgrade_info(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' http:; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'; "
                        "upgrade-insecure-requests")
        report, _ = audit(export)
        self.assertEqual(severities(report, "csp-http-source"), ["info"])

    def test_wildcard_host_breadth(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src "
                        "*.example.com; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-wildcard-host"))

    def test_wildcard_public_suffix_high(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src *.com; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("high", severities(report, "csp-wildcard-host"))

    def test_object_src_not_none(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'self'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-object-src", rules(report))

    def test_base_uri_wildcard_high(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri *; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("high", severities(report, "csp-base-uri"))

    def test_frame_ancestors_wildcard_authenticated_critical(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors *; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "csp-frame-ancestors"))

    def test_form_action_wildcard_high(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action *")
        report, _ = audit(export)
        self.assertIn("high", severities(report, "csp-form-action"))

    def test_none_combined_flagged(self):
        export = healthy()
        set_csp(export, "default-src 'none' 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-none-combined", rules(report))

    def test_unknown_directive_warns_not_crashes(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; frobnicate-src 'self'")
        report, _ = audit(export)
        self.assertIn("csp-unknown-directive", rules(report))

    def test_invalid_source_token(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "unsafe-inline; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        # unquoted unsafe-inline is invalid, not an allowance
        self.assertIn("csp-invalid-source", rules(report))
        self.assertNotIn("csp-unsafe-inline", rules(report))

    def test_weak_nonce_flagged_value_not_echoed(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'nonce-abc123'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-weak-nonce", rules(report))
        self.assertNotIn("abc123", json.dumps(report["findings"]))

    def test_malformed_hash_flagged(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src "
                        "'sha256-AAAA'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-weak-nonce", rules(report))

    def test_valid_hash_accepted(self):
        import base64 as b64
        import hashlib
        digest = b64.b64encode(
            hashlib.sha256(b"inline-block").digest()).decode()
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'sha256-%s'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'"
                % digest)
        report, _ = audit(export)
        self.assertNotIn("csp-weak-nonce", rules(report))

    def test_strict_dynamic_without_nonce(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'strict-dynamic'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-strict-dynamic"))

    def test_strict_dynamic_with_nonce_hosts_ignored_info(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'nonce-%s' "
                        "'strict-dynamic' https://cdn.example.com; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'"
                % GOOD_NONCE)
        report, _ = audit(export)
        self.assertIn("info", severities(report, "csp-strict-dynamic"))

    def test_unsafe_hashes(self):
        import base64 as b64
        import hashlib
        digest = b64.b64encode(
            hashlib.sha256(b"inline-block").digest()).decode()
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'sha256-%s' "
                        "'unsafe-hashes'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'" % digest)
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-unsafe-hashes"))

    def test_sandbox_escape_combo(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; sandbox allow-scripts "
                                "allow-same-origin")
        report, _ = audit(export)
        self.assertIn("high", severities(report, "csp-sandbox"))

    def test_sandbox_unknown_token(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; sandbox allow-frobnicate")
        report, _ = audit(export)
        self.assertIn("low", severities(report, "csp-sandbox"))

    def test_report_uri_deprecated_only(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; report-uri https://reports.example.com/csp")
        report, _ = audit(export)
        self.assertIn("csp-reporting", rules(report))
        self.assertNotIn("reports.example.com",
                         json.dumps(guard.mask_report(report, _aud(export))))

    def test_report_to_undefined_group(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; report-to csp-endpoint")
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "csp-reporting"))

    def test_report_to_defined_group_ok(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; report-to csp-endpoint")
        set_header(export, "Reporting-Endpoints",
                   ['csp-endpoint="https://reports.example.com/csp"'])
        report, _ = audit(export)
        self.assertNotIn("csp-reporting", rules(report))

    def test_multiple_csp_intersection_union_findings(self):
        export = healthy()
        good = site(export)["headers"]["Content-Security-Policy"][0]
        set_header(export, "Content-Security-Policy",
                   [good, "default-src * 'unsafe-inline'"])
        report, _ = audit(export)
        self.assertIn("csp-multiple-policies", rules(report))
        self.assertIn("csp-unsafe-inline", rules(report))

    def test_style_unsafe_inline_low_and_policy_allow(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "style-src 'self' 'unsafe-inline'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("low",
                      severities(report, "csp-unsafe-inline-style"))
        report2, _ = audit(export, {"allow_unsafe_inline_style": True})
        self.assertIn("info",
                      severities(report2, "csp-unsafe-inline-style"))

    def test_script_src_attr_unsafe_inline(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "script-src-attr 'unsafe-inline'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("csp-unsafe-inline", rules(report))

    def test_no_default_src_low(self):
        export = healthy()
        set_csp(export, "script-src 'self'; style-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'none'; form-action 'self'; "
                        "connect-src 'self'; img-src 'self'; "
                        "font-src 'self'; media-src 'self'; "
                        "worker-src 'self'; manifest-src 'self'")
        report, _ = audit(export)
        self.assertIn("csp-no-default-src", rules(report))


def _aud(export):
    _, aud = audit(export)
    return aud


class TestHSTS(unittest.TestCase):
    def test_hsts_missing_production_authenticated_high(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security", None)
        report, _ = audit(export)
        self.assertIn("high", severities(report, "hsts-missing"))

    def test_hsts_missing_staging_low(self):
        export = healthy()
        export["environment"] = "staging"
        export["policy"]["expected_environment"] = "staging"
        set_header(export, "Strict-Transport-Security", None)
        report, _ = audit(export)
        self.assertEqual(severities(report, "hsts-missing"), ["low"])

    def test_hsts_max_age_below_floor(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=86400; includeSubDomains"])
        report, _ = audit(export)
        self.assertIn("hsts-max-age-low", rules(report))

    def test_hsts_quoted_max_age_rejected(self):
        # Browsers reject quoted max-age (RFC 6797 delta-seconds is
        # unquoted); it must not certify the policy.
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ['max-age="31536000"; includeSubDomains'])
        report, _ = audit(export)
        self.assertIn("high", severities(report, "hsts-invalid"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_hsts_non_numeric_max_age(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=forever; includeSubDomains"])
        report, _ = audit(export)
        self.assertIn("high", severities(report, "hsts-invalid"))

    def test_hsts_negative_max_age(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=-5; includeSubDomains"])
        report, _ = audit(export)
        self.assertIn("hsts-invalid", rules(report))

    def test_hsts_max_age_zero_deletes(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=0; includeSubDomains"])
        report, _ = audit(export)
        self.assertIn("high", severities(report, "hsts-invalid"))

    def test_hsts_duplicate_directive_first_wins(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=31536000; max-age=0; includeSubDomains"])
        report, _ = audit(export)
        self.assertIn("hsts-invalid", rules(report))
        # first wins: no max-age=0 deletion finding at high severity
        self.assertNotIn("high", severities(report, "hsts-invalid"))

    def test_hsts_no_include_subdomains(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=31536000"])
        report, _ = audit(export)
        self.assertIn("hsts-no-include-subdomains", rules(report))

    def test_hsts_preload_invalid(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=15552000; includeSubDomains; preload"])
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "hsts-preload-invalid"))

    def test_hsts_preload_valid_info(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=63072000; includeSubDomains; preload"])
        report, _ = audit(export)
        self.assertEqual(severities(report, "hsts-preload-invalid"),
                         ["info"])

    def test_hsts_over_http_ignored(self):
        export = healthy()
        site(export)["origin"] = "http://app.example.com"
        report, _ = audit(export)
        self.assertIn("hsts-over-http", rules(report))

    def test_http_origin_without_hsts(self):
        export = healthy()
        site(export)["origin"] = "http://app.example.com"
        set_header(export, "Strict-Transport-Security", None)
        report, _ = audit(export)
        self.assertIn("hsts-missing", rules(report))

    def test_multiple_hsts_headers_first_wins(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=31536000; includeSubDomains", "max-age=0"])
        report, _ = audit(export)
        self.assertIn("hsts-multiple", rules(report))
        self.assertNotIn("hsts-invalid", rules(report))


class TestFramingReferrer(unittest.TestCase):
    def test_frame_protection_missing_authenticated(self):
        export = healthy()
        set_header(export, "X-Frame-Options", None)
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "form-action 'self'")
        report, _ = audit(export)
        self.assertIn("frame-protection-missing", rules(report))

    def test_xfo_allow_from_obsolete(self):
        export = healthy()
        set_header(export, "X-Frame-Options",
                   ["ALLOW-FROM https://partner.example.com"])
        report, _ = audit(export)
        self.assertIn("xfo-invalid", rules(report))

    def test_xfo_invalid_value(self):
        export = healthy()
        set_header(export, "X-Frame-Options", ["MAYBE"])
        report, _ = audit(export)
        self.assertIn("xfo-invalid", rules(report))

    def test_xfo_conflict_frame_ancestors_wildcard(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors *; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("high", severities(report, "xfo-conflict"))

    def test_xfo_deny_vs_frame_ancestors_self_low(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'self'; "
                        "frame-ancestors 'self'; form-action 'self'")
        report, _ = audit(export)
        self.assertIn("low", severities(report, "xfo-conflict"))

    def test_referrer_missing_authenticated_medium(self):
        export = healthy()
        set_header(export, "Referrer-Policy", None)
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "referrer-policy-missing"))

    def test_referrer_unsafe_url_high(self):
        export = healthy()
        set_header(export, "Referrer-Policy", ["unsafe-url"])
        report, _ = audit(export)
        self.assertIn("high", severities(report, "referrer-policy-unsafe"))

    def test_referrer_last_valid_wins_safe(self):
        export = healthy()
        set_header(export, "Referrer-Policy",
                   ["unsafe-url, strict-origin-when-cross-origin"])
        report, _ = audit(export)
        self.assertNotIn("referrer-policy-unsafe", rules(report))

    def test_referrer_last_valid_wins_unsafe(self):
        export = healthy()
        set_header(export, "Referrer-Policy",
                   ["strict-origin, unsafe-url"])
        report, _ = audit(export)
        self.assertIn("referrer-policy-unsafe", rules(report))

    def test_referrer_invalid_token_skipped(self):
        export = healthy()
        set_header(export, "Referrer-Policy",
                   ["banana, strict-origin"])
        report, _ = audit(export)
        self.assertIn("referrer-policy-invalid", rules(report))
        self.assertNotIn("referrer-policy-unsafe", rules(report))

    def test_referrer_no_referrer_when_downgrade(self):
        export = healthy()
        set_header(export, "Referrer-Policy",
                   ["no-referrer-when-downgrade"])
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "referrer-policy-unsafe"))


class TestPermissionsPolicy(unittest.TestCase):
    def test_pp_camera_wildcard_critical_authenticated(self):
        export = healthy()
        set_header(export, "Permissions-Policy", ["camera=*"])
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "permissions-policy-grant"))

    def test_pp_sensitive_cross_origin_medium(self):
        export = healthy()
        set_header(export, "Permissions-Policy",
                   ['geolocation=(self "https://maps.example.net")'])
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "permissions-policy-grant"))

    def test_pp_same_origin_grant_ok(self):
        export = healthy()
        set_header(export, "Permissions-Policy",
                   ['payment=(self "https://app.example.com")'])
        report, _ = audit(export)
        self.assertNotIn("permissions-policy-grant", rules(report))

    def test_pp_fullscreen_wildcard_low(self):
        export = healthy()
        set_header(export, "Permissions-Policy", ["fullscreen=*"])
        report, _ = audit(export)
        self.assertIn("low", severities(report, "permissions-policy-grant"))

    def test_pp_malformed_fails_closed(self):
        export = healthy()
        set_header(export, "Permissions-Policy", ["camera=(self"])
        report, _ = audit(export)
        self.assertIn("high",
                      severities(report, "permissions-policy-malformed"))

    def test_pp_quoted_self_malformed(self):
        export = healthy()
        set_header(export, "Permissions-Policy", ["camera=('self')"])
        report, _ = audit(export)
        self.assertIn("permissions-policy-malformed", rules(report))

    def test_pp_unknown_feature_low(self):
        export = healthy()
        set_header(export, "Permissions-Policy", ["frobnicate=()"])
        report, _ = audit(export)
        self.assertIn("permissions-policy-unknown-feature", rules(report))

    def test_pp_duplicate_feature(self):
        export = healthy()
        set_header(export, "Permissions-Policy",
                   ["camera=(), camera=*"])
        report, _ = audit(export)
        self.assertIn("permissions-policy-malformed", rules(report))
        self.assertIn("permissions-policy-grant", rules(report))

    def test_feature_policy_legacy(self):
        export = healthy()
        set_header(export, "Feature-Policy", ["camera 'none'"])
        report, _ = audit(export)
        self.assertIn("feature-policy-legacy", rules(report))

    def test_pp_missing_authenticated_low(self):
        export = healthy()
        set_header(export, "Permissions-Policy", None)
        report, _ = audit(export)
        self.assertIn("low",
                      severities(report, "permissions-policy-missing"))

    def test_pp_missing_required_by_policy_medium(self):
        export = healthy()
        set_header(export, "Permissions-Policy", None)
        report, _ = audit(export, {"permissions_policy_required": True})
        self.assertIn("medium",
                      severities(report, "permissions-policy-missing"))


class TestCrossOrigin(unittest.TestCase):
    def test_coop_invalid_value(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy", ["banana"])
        report, _ = audit(export)
        self.assertIn("coop-invalid", rules(report))

    def test_coop_missing_authenticated_low(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy", None)
        set_header(export, "Cross-Origin-Embedder-Policy", None)
        report, _ = audit(export)
        self.assertIn("coop-missing", rules(report))

    def test_coop_unsafe_none_sensitive_medium(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy", ["unsafe-none"])
        set_header(export, "Cross-Origin-Embedder-Policy", None)
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "coop-invalid"))

    def test_coep_invalid_value(self):
        export = healthy()
        set_header(export, "Cross-Origin-Embedder-Policy", ["banana"])
        report, _ = audit(export)
        self.assertIn("coep-invalid", rules(report))

    def test_coep_required_by_policy(self):
        export = healthy()
        set_header(export, "Cross-Origin-Embedder-Policy", None)
        report, _ = audit(
            export, {"coep_required_sensitivities": ["authenticated"]})
        self.assertIn("coep-missing", rules(report))

    def test_corp_cross_origin_sensitive_medium(self):
        export = healthy()
        set_header(export, "Cross-Origin-Resource-Policy",
                   ["cross-origin"])
        set_header(export, "Cross-Origin-Embedder-Policy", None)
        report, _ = audit(export)
        self.assertIn("corp-invalid", rules(report))

    def test_coep_without_coop_inconsistent(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy", None)
        report, _ = audit(export)
        self.assertIn("cross-origin-isolation", rules(report))

    def test_coop_report_only_info(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy-Report-Only",
                   ["same-origin"])
        report, _ = audit(export)
        self.assertIn("info", severities(report, "cross-origin-isolation"))


class TestCache(unittest.TestCase):
    def test_public_cache_authenticated_critical(self):
        export = healthy()
        set_header(export, "Cache-Control", ["public, max-age=3600"])
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "cache-sensitive-public"))

    def test_s_maxage_sensitive_critical(self):
        export = healthy()
        site(export)["cookies"] = []
        set_header(export, "Cache-Control", ["private, s-maxage=600"])
        report, _ = audit(export)
        self.assertIn("cache-sensitive-public", rules(report))

    def test_set_cookie_plus_public_critical_even_public_site(self):
        export = healthy()
        set_header(export, "Cache-Control", ["public, max-age=60"],
                   index=1)
        set_header(export, "Set-Cookie",
                   ["prefs=dark; Secure; HttpOnly; SameSite=Lax"],
                   index=1)
        report, _ = audit(export)
        self.assertIn("cache-sensitive-public", rules(report))

    def test_missing_cache_control_sensitive_high(self):
        export = healthy()
        set_header(export, "Cache-Control", None)
        report, _ = audit(export)
        self.assertIn("high", severities(report, "cache-sensitive-weak"))

    def test_private_no_cache_default_policy_medium(self):
        export = healthy()
        set_header(export, "Cache-Control", ["private, no-cache"])
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "cache-sensitive-weak"))

    def test_private_no_cache_allowed_by_policy(self):
        export = healthy()
        set_header(export, "Cache-Control", ["private, no-cache"])
        report, _ = audit(export,
                          {"sensitive_cache_mode": "private-no-cache"})
        self.assertNotIn("cache-sensitive-weak", rules(report))

    def test_no_store_satisfies_sensitive(self):
        report, _ = audit(healthy())
        self.assertNotIn("cache-sensitive-weak", rules(report))
        self.assertNotIn("cache-sensitive-public", rules(report))

    def test_public_and_no_store_conflict(self):
        export = healthy()
        set_header(export, "Cache-Control", ["public, no-store"])
        report, _ = audit(export)
        self.assertIn("cache-control-invalid", rules(report))

    def test_malformed_max_age(self):
        export = healthy()
        set_header(export, "Cache-Control", ["no-store, max-age=banana"])
        report, _ = audit(export)
        self.assertIn("cache-control-invalid", rules(report))

    def test_pragma_only_legacy(self):
        export = healthy()
        set_header(export, "Cache-Control", None)
        set_header(export, "Pragma", ["no-cache"])
        report, _ = audit(export)
        self.assertIn("cache-legacy", rules(report))

    def test_api_with_cookies_sensitive(self):
        export = healthy()
        s = site(export)
        s["sensitivity"] = "api"
        set_header(export, "Content-Type", ["application/json"])
        set_header(export, "Cache-Control", ["public, max-age=60"])
        report, _ = audit(export)
        self.assertIn("cache-sensitive-public", rules(report))

    def test_api_without_cookies_public_ok(self):
        export = healthy()
        s = site(export)
        s["sensitivity"] = "api"
        s["cookies"] = []
        set_header(export, "Content-Type", ["application/json"])
        set_header(export, "Cache-Control", ["public, max-age=60"])
        report, _ = audit(export)
        self.assertNotIn("cache-sensitive-public", rules(report))


class TestCookies(unittest.TestCase):
    def cookie(self, export, **overrides):
        base = {"name": "prefs", "secure": True, "http_only": True,
                "same_site": "Lax", "domain": None, "path": "/",
                "max_age_seconds": 3600, "partitioned": False,
                "session_cookie": False}
        base.update(overrides)
        site(export)["cookies"] = [base]
        return export

    def test_session_cookie_insecure_critical(self):
        export = healthy()
        site(export)["cookies"][0]["secure"] = False
        site(export)["cookies"][0]["name"] = "session"
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "cookie-session-insecure"))

    def test_session_cookie_no_httponly_critical(self):
        export = healthy()
        site(export)["cookies"][0]["http_only"] = False
        report, _ = audit(export)
        self.assertIn("cookie-session-insecure", rules(report))

    def test_session_cookie_samesite_none_critical(self):
        export = healthy()
        site(export)["cookies"][0]["same_site"] = "None"
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "cookie-session-samesite-none"))

    def test_session_cookie_samesite_missing_high(self):
        export = healthy()
        site(export)["cookies"][0]["same_site"] = None
        report, _ = audit(export)
        self.assertIn("high",
                      severities(report, "cookie-samesite-missing"))

    def test_samesite_none_without_secure_high(self):
        export = self.cookie(healthy(), secure=False, same_site="None")
        report, _ = audit(export)
        self.assertIn("cookie-samesite-none-insecure", rules(report))

    def test_samesite_invalid_medium(self):
        export = self.cookie(healthy(), same_site="Sometimes")
        report, _ = audit(export)
        self.assertIn("cookie-samesite-invalid", rules(report))

    def test_host_prefix_violations(self):
        export = self.cookie(healthy(), name="__Host-session",
                             domain="app.example.com", path="/app")
        report, _ = audit(export)
        self.assertIn("cookie-prefix-violation", rules(report))

    def test_secure_prefix_without_secure(self):
        export = self.cookie(healthy(), name="__Secure-token",
                             secure=False)
        report, _ = audit(export)
        self.assertIn("cookie-prefix-violation", rules(report))

    def test_partitioned_requires_secure_and_none(self):
        export = self.cookie(healthy(), partitioned=True,
                             same_site="Lax")
        report, _ = audit(export)
        self.assertIn("cookie-partitioned-invalid", rules(report))

    def test_partitioned_valid(self):
        export = self.cookie(healthy(), partitioned=True,
                             same_site="None", secure=True)
        report, _ = audit(export)
        self.assertNotIn("cookie-partitioned-invalid", rules(report))

    def test_cookie_domain_parent_broad(self):
        export = self.cookie(healthy(), domain="example.com")
        report, _ = audit(export)
        self.assertIn("cookie-domain-broad", rules(report))

    def test_cookie_domain_public_suffix_critical(self):
        export = self.cookie(healthy(), domain="co.uk")
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "cookie-domain-invalid"))

    def test_cookie_domain_single_label_critical(self):
        export = self.cookie(healthy(), domain="com")
        report, _ = audit(export)
        self.assertIn("cookie-domain-invalid", rules(report))

    def test_cookie_domain_mismatch_high(self):
        export = self.cookie(healthy(), domain="other.example.net")
        report, _ = audit(export)
        self.assertIn("high",
                      severities(report, "cookie-domain-invalid"))

    def test_cookie_duplicate_name_shadowing(self):
        export = healthy()
        site(export)["cookies"] = [
            {"name": "session", "secure": True, "http_only": True,
             "same_site": "Lax", "domain": None, "path": "/",
             "max_age_seconds": 60, "partitioned": False,
             "session_cookie": True},
            {"name": "session", "secure": True, "http_only": True,
             "same_site": "Lax", "domain": None, "path": "/app",
             "max_age_seconds": 60, "partitioned": False,
             "session_cookie": True},
        ]
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "cookie-duplicate-name"))

    def test_session_cookie_max_age_over_cap(self):
        export = healthy()
        site(export)["cookies"][0]["max_age_seconds"] = 91 * 86400
        report, _ = audit(export)
        self.assertIn("cookie-max-age", rules(report))

    def test_cookie_over_400_days_low(self):
        export = self.cookie(healthy(), max_age_seconds=401 * 86400)
        report, _ = audit(export)
        self.assertIn("low", severities(report, "cookie-max-age"))

    def test_deletion_cookie_info_skips_attributes(self):
        export = self.cookie(healthy(), name="session", secure=False,
                             http_only=False, same_site=None,
                             max_age_seconds=0, session_cookie=True)
        report, _ = audit(export)
        self.assertIn("info", severities(report, "cookie-max-age"))
        self.assertNotIn("cookie-session-insecure", rules(report))

    def test_auth_like_cookie_without_secure_high(self):
        export = self.cookie(healthy(), name="auth_token", secure=False)
        report, _ = audit(export)
        self.assertIn("high",
                      severities(report, "cookie-attributes-weak"))

    def test_cookie_path_invalid(self):
        export = self.cookie(healthy(), path="app")
        report, _ = audit(export)
        self.assertIn("cookie-path-invalid", rules(report))

    def test_raw_set_cookie_header_parsed(self):
        export = healthy()
        site(export)["cookies"] = []
        set_header(export, "Set-Cookie", ["session_id=abc; Path=/"])
        report, _ = audit(export)
        self.assertIn("missing-evidence", rules(report))
        self.assertIn("cookie-session-insecure", rules(report))
        self.assertNotIn("abc", json.dumps(report["findings"]))


class TestMiscAndCors(unittest.TestCase):
    def test_server_version_disclosure_low(self):
        export = healthy()
        set_header(export, "Server", ["ExampleServer/2.4.58"])
        report, _ = audit(export)
        self.assertIn("low", severities(report, "info-disclosure"))

    def test_aspnet_version_disclosure_medium(self):
        export = healthy()
        set_header(export, "X-AspNet-Version", ["4.0.30319"])
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "info-disclosure"))

    def test_xcto_missing_medium_html(self):
        export = healthy()
        set_header(export, "X-Content-Type-Options", None)
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "xcto-missing"))

    def test_xcto_invalid_value(self):
        export = healthy()
        set_header(export, "X-Content-Type-Options", ["sniff-please"])
        report, _ = audit(export)
        self.assertIn("xcto-missing", rules(report))

    def test_xss_protection_block_low(self):
        export = healthy()
        set_header(export, "X-XSS-Protection", ["1; mode=block"])
        report, _ = audit(export)
        self.assertIn("xss-protection-legacy", rules(report))

    def test_xss_protection_zero_ok(self):
        export = healthy()
        set_header(export, "X-XSS-Protection", ["0"])
        report, _ = audit(export)
        self.assertNotIn("xss-protection-legacy", rules(report))

    def test_expect_ct_deprecated(self):
        export = healthy()
        set_header(export, "Expect-CT", ["max-age=86400"])
        report, _ = audit(export)
        self.assertIn("deprecated-header", rules(report))

    def test_cors_credentialed_wildcard_critical(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin", ["*"])
        set_header(export, "Access-Control-Allow-Credentials", ["true"])
        report, _ = audit(export)
        self.assertIn("critical",
                      severities(report, "cors-credentialed-wildcard"))

    def test_cors_wildcard_authenticated_medium(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin", ["*"])
        report, _ = audit(export)
        self.assertIn("cors-wildcard-sensitive", rules(report))

    def test_cors_null_origin_invalid(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin", ["null"])
        report, _ = audit(export)
        self.assertIn("cors-invalid", rules(report))

    def test_cors_multiple_origins_invalid(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin",
                   ["https://a.example.com, https://b.example.com"])
        report, _ = audit(export)
        self.assertIn("cors-invalid", rules(report))

    def test_cors_vary_missing_low(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin",
                   ["https://partner.example.com"])
        report, _ = audit(export)
        self.assertIn("cors-vary-missing", rules(report))

    def test_cors_vary_origin_ok(self):
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin",
                   ["https://partner.example.com"])
        set_header(export, "Vary", ["Origin"])
        report, _ = audit(export)
        self.assertNotIn("cors-vary-missing", rules(report))


class TestPolicyFloors(unittest.TestCase):
    def test_hsts_floor_cannot_be_lowered(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=86400; includeSubDomains"])
        report, _ = audit(export, {"hsts_min_max_age": 60})
        self.assertIn("policy-weakening", rules(report))
        self.assertIn("hsts-max-age-low", rules(report))
        self.assertEqual(report["effective_policy"]["hsts_min_max_age"],
                         guard.HARD_HSTS_MIN_MAX_AGE)

    def test_hsts_floor_can_be_raised(self):
        export = healthy()
        report, _ = audit(export, {"hsts_min_max_age": 63072000})
        self.assertNotIn("policy-weakening", rules(report))
        self.assertIn("hsts-max-age-low", rules(report))

    def test_export_age_cap_cannot_be_raised(self):
        report, _ = audit(healthy(), {"max_export_age_hours": 100000})
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(
            report["effective_policy"]["max_export_age_hours"], 720)

    def test_waiver_days_cap_180(self):
        report, _ = audit(healthy(), {"max_waiver_days": 3650})
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(report["effective_policy"]["max_waiver_days"],
                         180)

    def test_session_cookie_cap_cannot_be_raised(self):
        report, _ = audit(healthy(),
                          {"session_cookie_max_age_days": 3650})
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(
            report["effective_policy"]["session_cookie_max_age_days"], 90)

    def test_include_subdomains_cannot_be_disabled(self):
        export = healthy()
        set_header(export, "Strict-Transport-Security",
                   ["max-age=31536000"])
        report, _ = audit(export,
                          {"hsts_require_include_subdomains": False})
        self.assertIn("policy-weakening", rules(report))
        self.assertIn("hsts-no-include-subdomains", rules(report))

    def test_csp_coverage_floor_authenticated_admin(self):
        export = healthy()
        set_csp(export, None)
        report, _ = audit(export, {"require_csp_sensitivities": ["public"]})
        self.assertIn("policy-weakening", rules(report))
        self.assertIn("csp-missing", rules(report))

    def test_csp_coverage_public_can_be_dropped(self):
        export = healthy()
        set_csp(export, None, index=1)
        report, _ = audit(
            export,
            {"require_csp_sensitivities": ["authenticated", "admin"]})
        self.assertNotIn("policy-weakening", rules(report))
        self.assertNotIn("medium", severities(report, "csp-missing"))

    def test_frame_coverage_floor(self):
        report, _ = audit(
            healthy(),
            {"require_frame_protection_sensitivities": []})
        self.assertIn("policy-weakening", rules(report))

    def test_unknown_policy_field_input_error(self):
        with self.assertRaises(guard.InputError):
            guard.validate_policy({"nope": 1})

    def test_policy_wrong_type_input_error(self):
        with self.assertRaises(guard.InputError):
            guard.validate_policy({"hsts_min_max_age": "lots"})

    def test_policy_bool_is_not_int(self):
        with self.assertRaises(guard.InputError):
            guard.validate_policy({"max_waiver_days": True})


def waiver(**overrides):
    base = {"site_id": "app-authenticated",
            "rule": "hsts-no-include-subdomains",
            "requester": "a.person", "approver": "b.person",
            "reason": "subdomain migration in progress",
            "expires_at": "2027-01-15"}
    base.update(overrides)
    return base


def waivable_export():
    export = healthy()
    set_header(export, "Strict-Transport-Security",
               ["max-age=31536000"])
    return export


class TestWaivers(unittest.TestCase):
    def test_valid_waiver_pass_with_waivers_exit_1(self):
        report, _ = audit(waivable_export(), {"waivers": [waiver()]})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(len(report["waived_findings"]), 1)
        self.assertNotIn("hsts-no-include-subdomains", rules(report))

    def test_waiver_self_approval_separator_variants(self):
        for approver in ("A.Person", "a_person", "a-person", "a person",
                         "a.person@example.com"):
            report, _ = audit(waivable_export(),
                              {"waivers": [waiver(approver=approver)]})
            self.assertIn("waiver-invalid", rules(report), approver)
            self.assertIn("hsts-no-include-subdomains", rules(report))

    def test_waiver_expired(self):
        report, _ = audit(waivable_export(),
                          {"waivers": [waiver(expires_at="2026-12-01")]})
        self.assertIn("waiver-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_expiry_over_cap(self):
        report, _ = audit(waivable_export(),
                          {"waivers": [waiver(expires_at="2028-01-01")]})
        self.assertIn("waiver-invalid", rules(report))

    def test_waiver_unknown_rule(self):
        report, _ = audit(waivable_export(),
                          {"waivers": [waiver(rule="no-such-rule")]})
        self.assertIn("waiver-invalid", rules(report))

    def test_waiver_unknown_site(self):
        report, _ = audit(waivable_export(),
                          {"waivers": [waiver(site_id="ghost")]})
        self.assertIn("waiver-invalid", rules(report))

    def test_waiver_missing_reason(self):
        report, _ = audit(waivable_export(),
                          {"waivers": [waiver(reason="")]})
        self.assertIn("waiver-invalid", rules(report))

    def test_waiver_unknown_field(self):
        bad = waiver()
        bad["ticket"] = "SEC-1"
        report, _ = audit(waivable_export(), {"waivers": [bad]})
        self.assertIn("waiver-invalid", rules(report))

    def test_unwaivable_rule_stays(self):
        export = healthy()
        set_header(export, "Cache-Control", ["public, max-age=60"])
        report, _ = audit(export, {"waivers": [waiver(
            rule="cache-sensitive-public")]})
        self.assertIn("cache-sensitive-public", rules(report))
        self.assertIn("waiver-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_unsafe_eval_unwaivable_on_authenticated(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'unsafe-eval'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'none'; "
                        "form-action 'self'")
        report, _ = audit(export, {"waivers": [waiver(
            rule="csp-unsafe-eval")]})
        self.assertIn("csp-unsafe-eval", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_unsafe_eval_waivable_on_public(self):
        export = healthy()
        set_csp(export, "default-src 'self'; script-src 'self' "
                        "'unsafe-eval'; object-src 'none'; "
                        "base-uri 'self'; frame-ancestors 'self'; "
                        "form-action 'self'", index=1)
        report, _ = audit(export, {"waivers": [waiver(
            site_id="www-public", rule="csp-unsafe-eval")]})
        self.assertNotIn("csp-unsafe-eval", rules(report))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_stale_waiver_info_taints_clean_pass(self):
        # Stale waiver: info finding, so PASS_WITH_WARNINGS (exit 1)
        # — never a clean PASS, never PASS_WITH_WAIVERS. A dead
        # waiver could silently cover a future regression.
        report, _ = audit(healthy(), {"waivers": [waiver()]})
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(report["exit_code"], 1)
        self.assertIn("info", severities(report, "waiver-invalid"))
        self.assertEqual(report["waived_findings"], [])
        self.assertEqual(report["risk_score"], 0)

    def test_waived_risk_quarter_weight(self):
        report, _ = audit(waivable_export(), {"waivers": [waiver()]})
        # medium (5) waived -> 5//4 = 1
        self.assertEqual(report["risk_score"], 1)


class TestMasking(unittest.TestCase):
    def masked_blob(self, export, policy=None):
        report, aud = audit(export, policy)
        return json.dumps(guard.mask_report(report, aud))

    def test_masked_hides_ids_origins_cookies(self):
        blob = self.masked_blob(waivable_export(),
                                {"waivers": [waiver()]})
        for secret in ("app-authenticated", "app.example.com",
                       "www-public", "www.example.com",
                       "__Host-session", "a.person", "b.person",
                       "subdomain migration"):
            self.assertNotIn(secret, blob)
        self.assertIn("masked", blob)

    def test_masked_fingerprint_replaced(self):
        report, aud = audit(healthy())
        masked = guard.mask_report(report, aud)
        self.assertEqual(masked["fingerprint"], "masked")

    def test_masked_site_id_equal_to_rule_id(self):
        export = healthy()
        site(export)["id"] = "csp-missing"
        set_csp(export, None)
        report, aud = audit(export)
        masked = guard.mask_report(report, aud)
        finding = [f for f in masked["findings"]
                   if f["rule"] == "csp-missing"][0]
        # structural rule id stays readable, site position masked
        self.assertEqual(finding["rule"], "csp-missing")
        self.assertEqual(finding["site"], "masked")

    def test_masked_site_id_equal_to_header_name(self):
        export = healthy()
        site(export)["id"] = "content-security-policy"
        set_csp(export, None)
        report, aud = audit(export)
        masked = guard.mask_report(report, aud)
        finding = [f for f in masked["findings"]
                   if f["rule"] == "csp-missing"][0]
        self.assertEqual(finding["evidence"], "content-security-policy")
        self.assertEqual(finding["site"], "masked")

    def test_masked_cookie_name_equal_to_directive(self):
        export = healthy()
        site(export)["cookies"][0]["name"] = "script-src"
        site(export)["cookies"][0]["secure"] = False
        blob = self.masked_blob(export)
        self.assertNotIn('"evidence": "script-src"', blob)

    def test_masked_nonce_and_report_endpoint(self):
        export = healthy()
        value = site(export)["headers"]["Content-Security-Policy"][0]
        set_csp(export, value + "; report-uri "
                                "https://secret-reports.example.net/csp")
        blob = self.masked_blob(export)
        self.assertNotIn("secret-reports", blob)
        nonce = value.split("'nonce-")[1].split("'")[0]
        self.assertNotIn(nonce, blob)

    def test_masked_repr_escaped_forms(self):
        export = healthy()
        site(export)["id"] = 'weird"quote\\id'
        set_header(export, "Strict-Transport-Security", None)
        blob = self.masked_blob(export)
        self.assertNotIn("weird", blob)

    def test_masked_unknown_field_name(self):
        export = healthy()
        site(export)["secret-field-name"] = 1
        blob = self.masked_blob(export)
        self.assertNotIn("secret-field-name", blob)

    def test_masked_cli(self):
        path = write_tmp(waivable_export())
        proc = run_cli("check", path, "--now", NOW_ISO,
                       "--json", "--masked")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("app.example.com", proc.stdout)
        self.assertIn("hsts-no-include-subdomains", proc.stdout)


class TestFingerprint(unittest.TestCase):
    def fp(self, export, policy=None):
        merged = {}
        if export.get("policy"):
            merged.update(guard.validate_policy(export["policy"]))
        if policy:
            merged.update(guard.validate_policy(policy))
        pol = guard.effective_policy(merged, guard.Auditor())
        return guard.fingerprint(export, pol)

    def test_fingerprint_stable_and_generated_at_excluded(self):
        a, b = healthy(), healthy()
        b["generated_at"] = "2026-12-21T12:00:00Z"
        # template nonce differs per call; pin it
        for export in (a, b):
            for index in (0, 1):
                set_csp(export, "default-src 'self'; script-src "
                                "'nonce-%s' 'strict-dynamic'; "
                                "object-src 'none'; base-uri 'self'; "
                                "frame-ancestors 'none'; "
                                "form-action 'self'" % GOOD_NONCE,
                        index=index)
        self.assertEqual(self.fp(a), self.fp(b))

    def test_fingerprint_site_and_header_order_insensitive(self):
        export = healthy()
        base = self.fp(export)
        reordered = copy.deepcopy(export)
        reordered["sites"] = list(reversed(reordered["sites"]))
        headers = reordered["sites"][0]["headers"]
        reordered["sites"][0]["headers"] = dict(
            reversed(list(headers.items())))
        self.assertEqual(base, self.fp(reordered))

    def test_fingerprint_header_case_insensitive(self):
        export = healthy()
        base = self.fp(export)
        lowered = copy.deepcopy(export)
        lowered["sites"][0]["headers"] = {
            k.lower(): v for k, v in
            lowered["sites"][0]["headers"].items()}
        self.assertEqual(base, self.fp(lowered))

    def test_fingerprint_cookie_order_insensitive(self):
        export = healthy()
        extra = dict(site(export)["cookies"][0], name="prefs",
                     session_cookie=False)
        site(export)["cookies"].append(extra)
        base = self.fp(export)
        site(export)["cookies"] = list(
            reversed(site(export)["cookies"]))
        self.assertEqual(base, self.fp(export))

    def test_fingerprint_value_sensitive(self):
        export = healthy()
        base = self.fp(export)
        set_header(export, "Referrer-Policy", ["no-referrer"])
        self.assertNotEqual(base, self.fp(export))

    def test_fingerprint_policy_and_waiver_sensitive(self):
        export = healthy()
        base = self.fp(export)
        self.assertNotEqual(
            base, self.fp(export, {"max_waiver_days": 30}))
        self.assertNotEqual(
            base, self.fp(export, {"waivers": [waiver()]}))

    def test_fingerprint_cli(self):
        path = write_tmp(healthy())
        proc = run_cli("fingerprint", path)
        self.assertEqual(proc.returncode, 0)
        self.assertRegex(proc.stdout.strip(), r"^[0-9a-f]{64}$")


class TestCLI(unittest.TestCase):
    def test_template_cli_then_check_passes(self):
        proc = run_cli("template", "--now", NOW_ISO)
        self.assertEqual(proc.returncode, 0)
        path = write_tmp(proc.stdout)
        proc = run_cli("check", path, "--now", NOW_ISO)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("PASS", proc.stdout)

    def test_template_policy_cli(self):
        proc = run_cli("template", "--policy")
        self.assertEqual(proc.returncode, 0)
        policy = json.loads(proc.stdout)
        self.assertIn("waivers", policy)

    def test_check_json_shape(self):
        path = write_tmp(healthy())
        proc = run_cli("check", path, "--now", NOW_ISO, "--json")
        self.assertEqual(proc.returncode, 0)
        report = json.loads(proc.stdout)
        for key in ("verdict", "exit_code", "risk_score",
                    "policy_source", "effective_policy", "fingerprint",
                    "counts", "findings", "waived_findings",
                    "remediation_plan", "skipped_checks"):
            self.assertIn(key, report)

    def test_policy_source_reporting(self):
        export = healthy()
        path = write_tmp(export)
        proc = run_cli("check", path, "--now", NOW_ISO, "--json")
        self.assertEqual(json.loads(proc.stdout)["policy_source"],
                         "embedded")
        policy_path = write_tmp({"waivers": []})
        proc = run_cli("check", path, "--now", NOW_ISO, "--json",
                       "--policy", policy_path)
        self.assertEqual(json.loads(proc.stdout)["policy_source"],
                         "caller-supplied+embedded")
        bare = healthy()
        del bare["policy"]
        proc = run_cli("check", write_tmp(bare), "--now", NOW_ISO,
                       "--json")
        self.assertEqual(json.loads(proc.stdout)["policy_source"],
                         "defaults")

    def test_caller_policy_overrides_embedded_waivers(self):
        export = waivable_export()
        export["policy"]["waivers"] = [waiver()]
        path = write_tmp(export)
        policy_path = write_tmp({"waivers": []})
        proc = run_cli("check", path, "--now", NOW_ISO, "--json",
                       "--policy", policy_path)
        report = json.loads(proc.stdout)
        self.assertEqual(report["verdict"], "FAIL")

    def test_explain_known_rule(self):
        proc = run_cli("explain", "csp-unsafe-inline")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Remediation", proc.stdout)

    def test_explain_lists_all_rules(self):
        proc = run_cli("explain")
        self.assertEqual(proc.returncode, 0)
        for rule in guard.RULES:
            self.assertIn(rule, proc.stdout)

    def test_explain_unknown_rule_exit_2(self):
        proc = run_cli("explain", "no-such-rule")
        self.assertEqual(proc.returncode, 2)

    def test_summary_and_plan_modes(self):
        path = write_tmp(waivable_export())
        proc = run_cli("summary", path, "--now", NOW_ISO)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Verdict", proc.stdout)
        proc = run_cli("plan", path, "--now", NOW_ISO)
        self.assertIn("Remediation plan", proc.stdout)

    def test_invalid_now_exit_2(self):
        path = write_tmp(healthy())
        proc = run_cli("check", path, "--now", "tomorrow")
        self.assertEqual(proc.returncode, 2)

    def test_every_emitted_rule_in_catalog(self):
        export = json.loads((ROOT / "examples" / "failing.json").read_text())
        report, _ = audit(export)
        for finding in report["findings"]:
            self.assertIn(finding["rule"], guard.RULES)
            self.assertTrue(finding["remediation"])

    def test_every_rule_documented(self):
        protocol = (ROOT / "docs" / "protocol.md").read_text()
        for rule in guard.RULES:
            self.assertIn("`%s`" % rule, protocol)

    def test_skill_frontmatter_name_hyphenated(self):
        skill = (ROOT / "SKILL.md").read_text()
        self.assertIn("name: http-security-headers-csp-guard", skill)

    def test_risk_score_deterministic(self):
        export = json.loads((ROOT / "examples" / "failing.json").read_text())
        first, _ = audit(copy.deepcopy(export))
        second, _ = audit(copy.deepcopy(export))
        self.assertEqual(first["risk_score"], second["risk_score"])
        self.assertEqual(first["findings"], second["findings"])



STRICT_SUFFIX = ("; object-src 'none'; base-uri 'self'; "
                 "frame-ancestors 'none'; form-action 'self'")


def csp_report(value, index=0, policy=None):
    export = healthy()
    set_csp(export, value, index=index)
    report, _ = audit(export, policy)
    return report


def findings_for(report, rule):
    return [f for f in report["findings"] if f["rule"] == rule]


class TestCSPElemAttrRegression(unittest.TestCase):
    """Explicit -elem/-attr directives are evaluated, not ignored."""

    def test_script_elem_unsafe_inline_critical(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-elem 'unsafe-inline'" + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-unsafe-inline"))
        self.assertEqual(
            findings_for(report, "csp-unsafe-inline")[0]["evidence"],
            "script-src-elem")

    def test_script_attr_unsafe_inline_critical_authenticated(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr 'unsafe-inline'" + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-unsafe-inline"))

    def test_script_attr_unsafe_inline_high_public(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr 'unsafe-inline'" + STRICT_SUFFIX, index=1)
        self.assertIn("high", severities(report, "csp-unsafe-inline"))

    def test_script_elem_wildcard_critical(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-elem *" + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-wildcard-script"))
        self.assertEqual(
            findings_for(report, "csp-wildcard-script")[0]["evidence"],
            "script-src-elem")

    def test_script_attr_wildcard_critical(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr *" + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-wildcard-script"))

    def test_script_elem_scheme_sources(self):
        for token, rule in (("https:", "csp-scheme-wildcard"),
                            ("data:", "csp-scheme-source"),
                            ("ftp:", "csp-scheme-wildcard")):
            with self.subTest(token=token):
                report = csp_report(
                    "default-src 'self'; script-src 'self'; "
                    "script-src-elem 'self' %s" % token + STRICT_SUFFIX)
                self.assertIn("critical", severities(report, rule))
                self.assertNotEqual(report["verdict"], "PASS")

    def test_script_attr_scheme_sources(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr https:" + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-scheme-wildcard"))

    def test_style_elem_attr_unsafe_inline_low(self):
        for directive in ("style-src-elem", "style-src-attr"):
            with self.subTest(directive=directive):
                report = csp_report(
                    "default-src 'self'; script-src 'self'; "
                    "style-src 'self'; %s 'unsafe-inline'"
                    % directive + STRICT_SUFFIX)
                self.assertIn(
                    "low",
                    severities(report, "csp-unsafe-inline-style"))

    def test_style_elem_attr_wildcard_and_scheme_medium(self):
        for directive, token, rule in (
                ("style-src-elem", "*", "csp-wildcard"),
                ("style-src-attr", "*", "csp-wildcard"),
                ("style-src-elem", "https:", "csp-scheme-wildcard"),
                ("style-src-attr", "https:", "csp-scheme-wildcard"),
                ("style-src-elem", "data:", "csp-scheme-source")):
            with self.subTest(directive=directive, token=token):
                report = csp_report(
                    "default-src 'self'; script-src 'self'; "
                    "style-src 'self'; %s %s" % (directive, token)
                    + STRICT_SUFFIX)
                self.assertIn("medium", severities(report, rule))

    def test_elem_eval_and_hashes(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-elem 'self' 'unsafe-eval'" + STRICT_SUFFIX)
        self.assertIn("high", severities(report, "csp-unsafe-eval"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr 'unsafe-hashes'" + STRICT_SUFFIX)
        self.assertIn("csp-unsafe-hashes", rules(report))

    def test_elem_strict_dynamic_without_nonce(self):
        report = csp_report(
            "default-src 'self'; script-src 'nonce-%s'; "
            "script-src-elem 'strict-dynamic' https://cdn.example.com"
            % GOOD_NONCE + STRICT_SUFFIX)
        self.assertIn("medium",
                      severities(report, "csp-strict-dynamic"))

    def test_nonce_does_not_suppress_attr_unsafe_inline(self):
        # Explicit attr: nonce in the same list does not apply.
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "script-src-attr 'nonce-%s' 'unsafe-inline'"
            % GOOD_NONCE + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-unsafe-inline"))
        # Inherited attr: script-src nonce suppresses elem/base
        # (info) but the inherited 'unsafe-inline' still allows
        # inline event handlers via script-src-attr fallback.
        report = csp_report(
            "default-src 'self'; script-src 'nonce-%s' "
            "'unsafe-inline'" % GOOD_NONCE + STRICT_SUFFIX)
        self.assertIn("info",
                      severities(report, "csp-unsafe-inline-ignored"))
        self.assertIn("critical",
                      severities(report, "csp-unsafe-inline"))

    def test_nonce_does_not_suppress_style_attr(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "style-src 'nonce-%s' 'unsafe-inline'"
            % GOOD_NONCE + STRICT_SUFFIX)
        self.assertIn("low",
                      severities(report, "csp-unsafe-inline-style"))
        self.assertIn("info",
                      severities(report, "csp-unsafe-inline-style"))

    def test_inherited_findings_not_double_counted(self):
        # One source directive poisoning several effective
        # directives is one finding listing them.
        report = csp_report("default-src *; object-src 'none'; "
                            "base-uri 'self'; frame-ancestors 'none'; "
                            "form-action 'self'")
        self.assertEqual(
            len(findings_for(report, "csp-wildcard-script")), 1)
        report = csp_report("script-src *; default-src 'self'"
                            + STRICT_SUFFIX)
        self.assertEqual(
            len(findings_for(report, "csp-wildcard-script")), 1)
        report = csp_report("default-src 'unsafe-inline'"
                            + STRICT_SUFFIX)
        self.assertEqual(
            len(findings_for(report, "csp-unsafe-inline")), 1)
        report = csp_report("default-src https:" + STRICT_SUFFIX)
        scheme = findings_for(report, "csp-scheme-wildcard")
        self.assertEqual(len(scheme), 1)
        self.assertEqual(scheme[0]["severity"], "critical")
        self.assertEqual(scheme[0]["evidence"], "default-src")
        self.assertIn("script-src", scheme[0]["message"])


class TestCSPSchemeWildcardRegression(unittest.TestCase):
    """Bare scheme sources are wildcard-equivalent, everywhere."""

    def test_scheme_wildcard_severity_by_directive(self):
        cases = [
            ("script-src https:", "critical"),
            ("script-src ftp:", "critical"),
            ("script-src chrome-extension:", "critical"),
            ("worker-src https:", "high"),
            ("frame-src https:", "high"),
            ("connect-src https:", "medium"),
            ("connect-src wss:", "medium"),
            ("connect-src ws:", "medium"),
            ("style-src https:", "medium"),
            ("img-src https:", "low"),
            ("font-src https:", "low"),
            ("media-src https:", "low"),
            ("manifest-src https:", "low"),
            ("prefetch-src https:", "low"),
            ("navigate-to https:", "medium"),
        ]
        for directive, severity in cases:
            with self.subTest(directive=directive):
                prefix = ("default-src 'self'; "
                          if directive.startswith("script-src ")
                          else "default-src 'self'; "
                               "script-src 'self'; ")
                report = csp_report(prefix + directive + STRICT_SUFFIX)
                self.assertIn(
                    severity,
                    severities(report, "csp-scheme-wildcard"))
                self.assertNotEqual(report["verdict"], "PASS")

    def test_scheme_wildcard_non_fetch_directives(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors https:; form-action 'self'")
        self.assertIn("critical",
                      severities(report, "csp-scheme-wildcard"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action https:")
        self.assertIn("high",
                      severities(report, "csp-scheme-wildcard"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src https:; base-uri 'self'; "
            "frame-ancestors 'none'; form-action 'self'")
        self.assertIn("high",
                      severities(report, "csp-scheme-wildcard"))
        # ...without double-counting via the dedicated rule.
        self.assertNotIn("csp-object-src", rules(report))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri https:; "
            "frame-ancestors 'none'; form-action 'self'")
        self.assertIn("high",
                      severities(report, "csp-scheme-wildcard"))
        self.assertNotIn("csp-base-uri", rules(report))

    def test_child_src_scheme_grouped_at_worst_severity(self):
        # frame-src/worker-src inherit child-src: one finding, high.
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "child-src https:" + STRICT_SUFFIX)
        scheme = findings_for(report, "csp-scheme-wildcard")
        self.assertEqual(len(scheme), 1)
        self.assertEqual(scheme[0]["severity"], "high")
        self.assertEqual(scheme[0]["evidence"], "child-src")

    def test_default_scheme_only_where_it_still_applies(self):
        # Everything strict except img-src, which inherits
        # default-src https: -> low only, not critical.
        report = csp_report(
            "default-src https:; script-src 'self'; "
            "style-src 'self'; connect-src 'self'; "
            "worker-src 'self'; frame-src 'self'; "
            "child-src 'self'; prefetch-src 'self'; "
            "font-src 'self'; media-src 'self'; "
            "manifest-src 'self'" + STRICT_SUFFIX)
        self.assertEqual(
            severities(report, "csp-scheme-wildcard"), ["low"])

    def test_opaque_scheme_by_directive(self):
        cases = [
            ("worker-src data:", "medium"),
            ("frame-src data:", "medium"),
            ("connect-src data:", "low"),
            ("form-action data:", None),  # handled below (suffix)
        ]
        for directive, severity in cases[:3]:
            with self.subTest(directive=directive):
                report = csp_report(
                    "default-src 'self'; script-src 'self'; "
                    + directive + STRICT_SUFFIX)
                self.assertIn(severity,
                              severities(report, "csp-scheme-source"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action data:")
        self.assertIn("high", severities(report, "csp-scheme-source"))

    def test_img_font_media_data_blob_allowed(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "style-src 'self'; img-src 'self' data: blob:; "
            "font-src 'self' data:; media-src 'self' blob: "
            "mediastream:; connect-src 'self'; worker-src 'self'; "
            "manifest-src 'self'" + STRICT_SUFFIX)
        self.assertNotIn("csp-scheme-source", rules(report))
        self.assertNotIn("csp-scheme-wildcard", rules(report))

    def test_other_fetch_wildcards(self):
        for directive, severity in (
                ("child-src *", "high"), ("frame-src *", "high"),
                ("worker-src *", "high"), ("img-src *", "low"),
                ("prefetch-src *", "low"), ("manifest-src *", "low")):
            with self.subTest(directive=directive):
                report = csp_report(
                    "default-src 'self'; script-src 'self'; "
                    + directive + STRICT_SUFFIX)
                self.assertIn(severity,
                              severities(report, "csp-wildcard"))
        # child-src * poisons frame/worker by inheritance: grouped.
        report = csp_report(
            "default-src 'self'; script-src 'self'; child-src *"
            + STRICT_SUFFIX)
        self.assertEqual(len(findings_for(report, "csp-wildcard")), 1)

    def test_non_http_host_scheme_in_script(self):
        report = csp_report(
            "default-src 'self'; script-src ftp://cdn.example.com"
            + STRICT_SUFFIX)
        self.assertIn("critical",
                      severities(report, "csp-scheme-source"))

    def test_keyword_misplacement_flagged(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "connect-src 'unsafe-inline'; style-src 'unsafe-eval'"
            + STRICT_SUFFIX)
        self.assertIn("low", severities(report, "csp-invalid-source"))

    def test_scheme_wildcard_unwaivable_on_authenticated(self):
        report = csp_report(
            "default-src 'self'; script-src https:" + STRICT_SUFFIX,
            policy={"waivers": [waiver(
                rule="csp-scheme-wildcard")]})
        self.assertIn("csp-scheme-wildcard", rules(report))
        self.assertIn("waiver-invalid", rules(report))


class TestHSTSGrammarRegression(unittest.TestCase):
    def hsts_report(self, value):
        export = healthy()
        set_header(export, "Strict-Transport-Security", [value])
        report, _ = audit(export)
        return report

    def test_browser_rejected_forms_do_not_certify(self):
        for value in ('max-age="31536000"; includeSubDomains',
                      "max-age =31536000; includeSubDomains",
                      "max-age= 31536000; includeSubDomains",
                      "max-age = 31536000; includeSubDomains",
                      "max-age=; includeSubDomains",
                      "max-age=31536000 includeSubDomains"):
            with self.subTest(value=value):
                report = self.hsts_report(value)
                self.assertIn("high",
                              severities(report, "hsts-invalid"))
                self.assertNotEqual(report["verdict"], "PASS")

    def test_include_subdomains_with_value_not_counted(self):
        for value in ("max-age=31536000; includeSubDomains=false",
                      "max-age=31536000; includeSubDomains=true"):
            with self.subTest(value=value):
                report = self.hsts_report(value)
                self.assertIn("high",
                              severities(report, "hsts-invalid"))
                self.assertIn("hsts-no-include-subdomains",
                              rules(report))

    def test_preload_with_value_not_counted(self):
        report = self.hsts_report(
            "max-age=31536000; includeSubDomains; preload=1")
        self.assertIn("high", severities(report, "hsts-invalid"))
        self.assertNotIn("hsts-preload-invalid", rules(report))

    def test_ows_around_separators_is_fine(self):
        for value in ("max-age=31536000; includeSubDomains",
                      "max-age=31536000 ; includeSubDomains",
                      "max-age=31536000;\tincludeSubDomains",
                      "max-age=31536000;includeSubDomains;"):
            with self.subTest(value=value):
                report = self.hsts_report(value)
                self.assertNotIn("hsts-invalid", rules(report))


class TestWeakNonceEntropyRegression(unittest.TestCase):
    def nonce_report(self, nonce, extra=""):
        return csp_report(
            "default-src 'self'; script-src 'nonce-%s' %s"
            % (nonce, extra) + STRICT_SUFFIX)

    def test_predictable_nonces_flagged(self):
        for nonce in ("A" * 24, "ab" * 12, "abc" * 8,
                      "abcdefghijklmnopqrstuvwx",
                      "AAECAwQFBgcICQoLDA0ODw==",  # counter bytes
                      "passwordpasswordpassword"):
            with self.subTest(nonce=nonce):
                report = self.nonce_report(nonce)
                self.assertIn("csp-weak-nonce", rules(report))

    def test_weak_nonce_with_strict_dynamic_high(self):
        report = self.nonce_report("A" * 24, "'strict-dynamic'")
        self.assertIn("high", severities(report, "csp-weak-nonce"))

    def test_random_shaped_nonce_not_flagged(self):
        report = self.nonce_report(GOOD_NONCE, "'strict-dynamic'")
        self.assertNotIn("csp-weak-nonce", rules(report))

    def test_low_entropy_hash_flagged(self):
        report = csp_report(
            "default-src 'self'; script-src 'sha256-%s'"
            % ("A" * 43 + "=") + STRICT_SUFFIX)
        self.assertIn("csp-weak-nonce", rules(report))


class TestMinorRegressions(unittest.TestCase):
    def test_schema_version_exact_int_type(self):
        for bad in (True, 1.0, "1", 2, None):
            with self.subTest(schema_version=bad):
                export = healthy()
                export["schema_version"] = bad
                with self.assertRaises(guard.InputError):
                    audit(export)
        export = healthy()
        export["schema_version"] = 1
        report, _ = audit(export)
        self.assertEqual(report["verdict"], "PASS")

    def test_waiver_plus_tag_self_approval(self):
        for requester, approver in (
                ("a.person@example.com",
                 "a.person+review@example.com"),
                ("alice@example.com", "alice+1@example.org"),
                ("alice", "alice+tag")):
            with self.subTest(requester=requester, approver=approver):
                report, _ = audit(waivable_export(), {"waivers": [
                    waiver(requester=requester, approver=approver)]})
                self.assertIn("waiver-invalid", rules(report))
                self.assertIn("hsts-no-include-subdomains",
                              rules(report))

    def test_waiver_plus_tag_distinct_people_still_valid(self):
        report, _ = audit(waivable_export(), {"waivers": [
            waiver(requester="a.person+ci@example.com",
                   approver="b.person@example.com")]})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_fingerprint_value_trimming_canonicalization(self):
        # Documented canonicalization: leading/trailing SP/HTAB in
        # header values is stripped (as the audit itself does);
        # internal whitespace and value case are significant.
        base = healthy()
        for index in (0, 1):
            set_csp(base, "default-src 'self'; script-src 'self'"
                    + STRICT_SUFFIX, index=index)
        fp = TestFingerprint().fp
        trimmed = copy.deepcopy(base)
        set_header(trimmed, "Referrer-Policy",
                   ["  strict-origin-when-cross-origin\t"])
        self.assertEqual(fp(base), fp(trimmed))
        internal = copy.deepcopy(base)
        set_csp(internal, "default-src  'self'; script-src 'self'"
                + STRICT_SUFFIX)
        # internal whitespace is significant: fingerprint changes
        self.assertNotEqual(fp(base), fp(internal))
        changed = copy.deepcopy(base)
        set_header(changed, "Referrer-Policy", ["no-referrer"])
        self.assertNotEqual(fp(base), fp(changed))
        case_changed = copy.deepcopy(base)
        set_header(case_changed, "X-Frame-Options", ["deny"])
        self.assertNotEqual(fp(base), fp(case_changed))

    def test_coop_coverage_hard_floor(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy", None)
        set_header(export, "Cross-Origin-Embedder-Policy", None)
        report, _ = audit(export,
                          {"coop_required_sensitivities": []})
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(
            set(report["effective_policy"]
                ["coop_required_sensitivities"]),
            {"authenticated", "admin"})
        self.assertIn("medium", severities(report, "coop-missing"))


class TestPostPassPolishRegression(unittest.TestCase):
    """Reviewer polish after the 9.1/10 gate (v1.0.1)."""

    # -- 1. duplicate single-value headers --
    def test_xcto_conflicting_duplicates_not_nosniff(self):
        export = healthy()
        set_header(export, "X-Content-Type-Options",
                   ["nosniff", "garbage"])
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "xcto-missing"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_xcto_identical_duplicates_combined_not_nosniff(self):
        # Combined header-list value 'nosniff, nosniff' != 'nosniff'.
        for values in (["nosniff", "nosniff"], ["nosniff, nosniff"],
                       ["NOSNIFF", "nosniff"]):
            with self.subTest(values=values):
                export = healthy()
                set_header(export, "X-Content-Type-Options", values)
                report, _ = audit(export)
                self.assertIn("medium",
                              severities(report, "xcto-missing"))

    def test_xfo_duplicate_values_not_frame_protection(self):
        for values in (["DENY", "DENY"], ["DENY", "SAMEORIGIN"]):
            with self.subTest(values=values):
                export = healthy()
                set_header(export, "X-Frame-Options", values)
                set_csp(export, "default-src 'self'; "
                                "script-src 'self'; object-src 'none'; "
                                "base-uri 'self'; form-action 'self'")
                report, _ = audit(export)
                self.assertIn("medium", severities(report, "xfo-invalid"))
                self.assertIn("frame-protection-missing", rules(report))

    def test_coop_coep_corp_duplicate_values(self):
        cases = [
            ("Cross-Origin-Opener-Policy", ["same-origin", "same-origin"],
             "coop-invalid"),
            ("Cross-Origin-Embedder-Policy",
             ["require-corp", "require-corp"], "coep-invalid"),
            ("Cross-Origin-Resource-Policy",
             ["same-origin", "cross-origin"], "corp-invalid"),
        ]
        for header, values, rule in cases:
            with self.subTest(header=header):
                export = healthy()
                set_header(export, header, values)
                report, _ = audit(export)
                self.assertEqual(severities(report, rule), ["medium"])
                self.assertNotEqual(report["verdict"], "PASS")

    def test_duplicate_content_type_and_credentials(self):
        export = healthy()
        set_header(export, "Content-Type",
                   ["application/json", "application/json"])
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "duplicate-header-value"))
        export = healthy()
        set_header(export, "Access-Control-Allow-Origin", ["*"])
        set_header(export, "Access-Control-Allow-Credentials",
                   ["true", "true"])
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "cors-invalid"))
        self.assertIn("critical",
                      severities(report, "cors-credentialed-wildcard"))

    def test_xss_protection_duplicate_zero_low(self):
        export = healthy()
        set_header(export, "X-XSS-Protection", ["0", "0"])
        report, _ = audit(export)
        self.assertIn("low",
                      severities(report, "xss-protection-legacy"))

    # -- 2. scriptable content types require CSP --
    def test_scriptable_content_types_require_csp(self):
        for content_type in ("image/svg+xml", "application/xml",
                             "text/xml", "application/xhtml+xml",
                             "application/atom+xml", "text/html",
                             "image/svg+xml; charset=utf-8"):
            with self.subTest(content_type=content_type):
                export = healthy()
                set_header(export, "Content-Type", [content_type])
                set_csp(export, None)
                report, _ = audit(export)
                self.assertIn("high", severities(report, "csp-missing"))

    def test_non_scriptable_content_types_downgrade_csp(self):
        for content_type in ("application/json", "text/plain",
                             "image/png"):
            with self.subTest(content_type=content_type):
                export = healthy()
                set_header(export, "Content-Type", [content_type])
                set_csp(export, None)
                report, _ = audit(export)
                self.assertNotIn("csp-missing", rules(report))

    def test_malformed_content_type_fails_closed(self):
        for content_type in ("banana", "", "text/html/extra"):
            with self.subTest(content_type=content_type):
                export = healthy()
                set_header(export, "Content-Type", [content_type])
                set_csp(export, None)
                report, _ = audit(export)
                self.assertIn("csp-missing", rules(report))

    def test_scriptable_type_xcto_missing_medium(self):
        export = healthy()
        set_header(export, "Content-Type", ["image/svg+xml"])
        set_header(export, "X-Content-Type-Options", None)
        report, _ = audit(export)
        self.assertIn("medium", severities(report, "xcto-missing"))

    # -- 3. waiver identity folding: NFKC + zero-width --
    def test_waiver_identity_nfkc_and_zero_width(self):
        for requester, approver in (
                ("alice", "ＡＬＩＣＥ"),
                ("a.person", "Ａ．ｐｅｒｓｏｎ"),
                ("alice", "alice\u200b"),
                ("alice@example.com", "alice\u200b@example.com"),
                ("alice", "al\u200cice\ufeff")):
            with self.subTest(requester=requester, approver=approver):
                report, _ = audit(waivable_export(), {"waivers": [
                    waiver(requester=requester, approver=approver)]})
                self.assertIn("waiver-invalid", rules(report))
                self.assertIn("hsts-no-include-subdomains",
                              rules(report))

    def test_waiver_identity_distinct_people_still_valid(self):
        report, _ = audit(waivable_export(), {"waivers": [
            waiver(requester="alice", approver="bob\u200b")]})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_waiver_zero_width_only_approver_missing(self):
        report, _ = audit(waivable_export(), {"waivers": [
            waiver(approver="\u200b\u200d")]})
        self.assertIn("waiver-invalid", rules(report))
        self.assertIn("hsts-no-include-subdomains", rules(report))

    # -- 4. nonce predictability: sequential + repeated words --
    def test_sequential_alphanumeric_nonces_flagged(self):
        for nonce in ("0123456789abcdefghijkl",
                      "123456789012345678901234",
                      "987654321098765432109876",
                      "xyzabcdefghijklmnopqrstu",
                      "aBcDeFgHiJkLmNoPqRsTuV"):
            with self.subTest(nonce=nonce):
                report = csp_report(
                    "default-src 'self'; script-src 'nonce-%s'"
                    % nonce + STRICT_SUFFIX)
                self.assertIn("csp-weak-nonce", rules(report))

    def test_repeated_word_nonces_flagged(self):
        for nonce in ("aGVsbG8td29ybGRoZWxsby13b3JsZA==",
                      "aGVsbG8td29ybGQtaGVsbG8td29ybGQtaGVsbG8td29ybGQ=",
                      "hello-worldhello-world"):
            with self.subTest(nonce=nonce):
                report = csp_report(
                    "default-src 'self'; script-src 'nonce-%s'"
                    % nonce + STRICT_SUFFIX)
                self.assertIn("csp-weak-nonce", rules(report))

    def test_random_shaped_nonces_not_flagged(self):
        for nonce in (GOOD_NONCE, "mZ8kQ2xW9pL4nR7tY3sD6f",
                      "K9d2F7hJ4mN8qR5tW1xZ3c",
                      "pL3nB8vC2xZ9qW4eR7tY6u",
                      "H4jK9mN2pQ7rS5tV8wX1yZ"):
            with self.subTest(nonce=nonce):
                report = csp_report(
                    "default-src 'self'; script-src 'nonce-%s' "
                    "'strict-dynamic'" % nonce + STRICT_SUFFIX)
                self.assertNotIn("csp-weak-nonce", rules(report))

    # -- 5. scheme-wildcard host form https://* / wss://* --
    def test_scheme_wildcard_host_form_by_directive(self):
        cases = [
            ("script-src https://*", "critical", 0),
            ("script-src wss://*", "critical", 0),
            ("connect-src wss://*", "medium", 0),
            ("connect-src https://*", "medium", 0),
            ("img-src https://*", "low", 0),
            ("worker-src https://*", "high", 0),
        ]
        for directive, severity, index in cases:
            with self.subTest(directive=directive):
                prefix = ("default-src 'self'; "
                          if directive.startswith("script-src ")
                          else "default-src 'self'; "
                               "script-src 'self'; ")
                report = csp_report(prefix + directive + STRICT_SUFFIX,
                                    index=index)
                self.assertIn(severity,
                              severities(report, "csp-scheme-wildcard"))
                self.assertNotIn("csp-invalid-source", rules(report))

    def test_scheme_wildcard_host_frame_ancestors(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors https://*; form-action 'self'")
        self.assertIn("critical",
                      severities(report, "csp-scheme-wildcard"))
        self.assertIn("high", severities(report, "xfo-conflict"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors https://*; form-action 'self'", index=1)
        self.assertIn("high", severities(report, "csp-scheme-wildcard"))

    def test_scheme_wildcard_host_port_and_default_grouping(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action https://*:443")
        self.assertIn("high", severities(report, "csp-scheme-wildcard"))
        self.assertNotIn("csp-form-action", rules(report))
        report = csp_report("default-src https://*" + STRICT_SUFFIX)
        scheme = findings_for(report, "csp-scheme-wildcard")
        self.assertEqual(len(scheme), 1)
        self.assertEqual(scheme[0]["severity"], "critical")
        self.assertIn("https://*", scheme[0]["message"])

    # -- 6. polish: COEP note, trusted-types, Cache-Control args --
    def test_coep_unsafe_none_isolation_note_low(self):
        export = healthy()
        set_header(export, "Cross-Origin-Embedder-Policy",
                   ["unsafe-none"])
        report, _ = audit(export)
        self.assertIn("low",
                      severities(report, "cross-origin-isolation"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_coep_unsafe_none_no_note_without_coop(self):
        export = healthy()
        set_header(export, "Cross-Origin-Opener-Policy",
                   ["unsafe-none"], index=1)
        set_header(export, "Cross-Origin-Embedder-Policy",
                   ["unsafe-none"], index=1)
        report, _ = audit(export)
        self.assertNotIn("cross-origin-isolation", rules(report))

    def test_coep_unsafe_none_required_medium_no_double_note(self):
        export = healthy()
        set_header(export, "Cross-Origin-Embedder-Policy",
                   ["unsafe-none"])
        report, _ = audit(
            export, {"coep_required_sensitivities": ["authenticated"]})
        self.assertIn("medium", severities(report, "coep-missing"))
        self.assertNotIn("cross-origin-isolation", rules(report))

    def test_trusted_types_wildcard_info_named_ok(self):
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "require-trusted-types-for 'script'; trusted-types *"
            + STRICT_SUFFIX)
        self.assertIn("info", severities(report, "csp-trusted-types"))
        report = csp_report(
            "default-src 'self'; script-src 'self'; "
            "require-trusted-types-for 'script'; "
            "trusted-types app-policy allow-duplicates"
            + STRICT_SUFFIX)
        self.assertNotIn("csp-trusted-types", rules(report))

    def test_cache_no_store_with_argument_not_protection(self):
        export = healthy()
        set_header(export, "Cache-Control", ["no-store=foo"])
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "cache-control-invalid"))
        self.assertIn("cache-sensitive-weak", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_cache_public_with_argument_still_dangerous(self):
        export = healthy()
        set_header(export, "Cache-Control", ["public=foo"])
        report, _ = audit(export)
        self.assertIn("medium",
                      severities(report, "cache-control-invalid"))
        self.assertIn("critical",
                      severities(report, "cache-sensitive-public"))

    def test_cache_conflicting_duplicate_and_quoted_max_age(self):
        for value in ("no-store, max-age=0, max-age=3600",
                      'no-store, max-age="3600"'):
            with self.subTest(value=value):
                export = healthy()
                set_header(export, "Cache-Control", [value])
                report, _ = audit(export)
                self.assertIn("medium",
                              severities(report, "cache-control-invalid"))

    def test_cache_identical_duplicates_harmless(self):
        export = healthy()
        set_header(export, "Cache-Control", ["no-store", "no-store"])
        report, _ = audit(export)
        self.assertNotIn("cache-control-invalid", rules(report))
        self.assertEqual(report["verdict"], "PASS")

    def test_cache_field_selective_private_no_cache(self):
        export = healthy()
        set_header(export, "Cache-Control",
                   ['private="Set-Cookie", no-cache="Set-Cookie"'])
        report, _ = audit(
            export, {"sensitive_cache_mode": "private-no-cache"})
        self.assertIn("cache-sensitive-weak", rules(report))


if __name__ == "__main__":
    unittest.main()
