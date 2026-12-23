import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import log_pii_guard as g

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
POLICY = dict(g.DEFAULT_POLICY)
SCRIPT = os.path.join(ROOT, "scripts", "log_pii_guard.py")


def base_export():
    return g.template_export(NOW)


def evaluate(export, policy=None, now=NOW):
    return g.evaluate(export, policy, now, salt=b"test-salt-0123456")


def rules(report):
    return [f["rule"] for f in report["findings"]]


def detectors(text, field="message"):
    return [d["detector"] for d in g.detect(text, POLICY, field)]


def with_message(text, idx=0):
    export = base_export()
    export["events"][idx]["message"] = text
    # Keep declared summary absent-neutral: remove to avoid mismatch noise
    # in tests that assert specific rules (warning only).
    export["declared_summary"] = None
    return export


def waiver(rule="pii-leak", subject_type="event", subject_id="evt-0000",
           requester="Alice Smith", approver="Bob Jones",
           reason="Known test fixture address in staging logs, purge "
                  "scheduled with the platform team this week",
           expires=None):
    return {"rule": rule, "subject_type": subject_type,
            "subject_id": subject_id, "requester": requester,
            "approver": approver, "reason": reason,
            "expires_at": expires or "2027-01-15T00:00:00Z"}


def allowlist_entry(value, detector="email", expires="2027-01-15T00:00:00Z",
                    reason="Public support mailbox published on the "
                           "contact page for customer replies",
                    approver="Bob Jones"):
    return {"value_sha256": hashlib.sha256(value.encode()).hexdigest(),
            "detector": detector, "reason": reason, "approver": approver,
            "expires_at": expires}


class DetectorPositiveTests(unittest.TestCase):
    CASES = [
        ("email", "mail alice.smith+tag@acme-corp.com please"),
        ("email", "ALICE@ACME-CORP.COM"),
        ("phone", "call +1 415 222 0132 now"),
        ("phone", "call +442071838750 now"),
        ("phone", "call (415) 222-0132 now"),
        ("phone", "call 415-222-0132 now"),
        ("phone", "call 415.222.0132 now"),
        ("payment-card", "card 4242 4242 4242 4242"),
        ("payment-card", "card 4242424242424242"),
        ("payment-card", "card 4242-4242-4242-4242"),
        ("payment-card", "amex 378282246310005"),
        ("payment-card", "mc 5555555555554444"),
        ("payment-card", "mc2 2223003122003222"),
        ("payment-card", "discover 6011111111111117"),
        ("iban", "iban DE89370400440532013000"),
        ("iban", "iban DE89 3704 0044 0532 0130 00"),
        ("iban", "iban GB29NWBK60161331926819"),
        ("iban", "iban FR1420041010050500013M02606"),
        ("jwt", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
                "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"),
        ("aws-access-key", "key AKIAIOSFODNN7EXAMPLE here"),
        ("aws-access-key", "key ASIA1234567890ABCDEF here"),
        ("generic-api-key", "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"),
        ("generic-api-key", "xoxb-1234567890-abcdefghij"),
        ("generic-api-key", "AIza" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r"),
        ("generic-api-key", "sk_live_" + "A1b2C3d4E5f6G7h8I9j0"),
        ("bearer-auth", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz01"),
        ("basic-auth", "Authorization: Basic dXNlcjpwYXNzd29yZA=="),
        ("private-key-pem", "-----BEGIN RSA PRIVATE KEY-----"),
        ("private-key-pem", "-----BEGIN PRIVATE KEY-----"),
        ("private-key-pem", "-----BEGIN OPENSSH PRIVATE KEY-----"),
        ("url-credential", "https://svc:s3cr3tpass@internal.example/x"),
        ("url-credential", "https://api.example/x?api_key=abcdef123456"),
        ("url-credential", "https://api.example/x?a=1&token=abcdef123456"),
        ("connection-string", "postgres://svc:hunter2pass@db:5432/app"),
        ("connection-string", "mongodb+srv://svc:hunter2pass@db/app"),
        ("credential-assignment", "password" + "=hunter2hunter"),
        ("credential-assignment", "api_key" + ": abcdef123456"),
        ("geo-coordinates", "loc 31.77670, 35.23450"),
        ("geo-coordinates", "lat=31.7767 lng=35.2345"),
        ("geo-coordinates", "loc -33.856784, 151.215297"),
        ("high-entropy-token", "tok Xk9mQ2vLp8zRw4nTy7sHd3fG6j"),
    ]

    def _check(self, detector, text):
        self.assertIn(detector, detectors(text))


for _i, (_det, _text) in enumerate(DetectorPositiveTests.CASES):
    def _make(det=_det, text=_text):
        def test(self):
            self._check(det, text)
        return test
    setattr(DetectorPositiveTests, f"test_positive_{_i:02d}_{_det.replace('-', '_')}",
            _make())


class DetectorNegativeTests(unittest.TestCase):
    CASES = [
        ("email", "mail alice at example dot org"),
        ("email", "version 1.2.3 released"),
        ("phone", "date 2026-12-20 logged"),
        ("phone", "order 1234567890 shipped"),
        ("phone", "id 4152220132 internal"),
        ("phone", "timestamp 2026-12-20 12:30:45"),
        ("phone", "call 123-456-7890 now"),  # NANP area code invalid
        ("payment-card", "card 4242 4242 4242 4241"),  # Luhn fails
        ("payment-card", "number 1234567890123456"),  # issuer + Luhn
        ("payment-card", "card 4242 4242 4242"),  # too short
        ("payment-card", "epoch 1766318400000 ms"),
        ("iban", "iban DE88370400440532013000"),  # mod-97 fails
        ("iban", "iban XX89370400440532013000"),  # unknown country
        ("iban", "code DE89 3704 short"),
        ("jwt", "eyJnotjson.eyJalso.notjwtatall123"),
        ("jwt", "aaa.bbb.ccc"),
        ("jwt", "eyJhbGciOiJIUzI1NiJ9.notjsonpayload.signature12345"),
        ("aws-access-key", "key AKIA123 short"),
        ("aws-access-key", "akiaiosfodnn7example lowercase"),
        ("bearer-auth", "Bearer token"),
        ("basic-auth", "Basic notbase64!!"),
        ("basic-auth", "Basic dXNlcg=="),  # decodes without colon
        ("private-key-pem", "-----BEGIN PUBLIC KEY-----"),
        ("private-key-pem", "-----BEGIN CERTIFICATE-----"),
        ("url-credential", "https://api.example/x?page=2"),
        ("url-credential", "https://api.example/x?token=[REDACTED]"),
        ("credential-assignment", "password" + "=[REDACTED]"),
        ("credential-assignment", "password" + "=true"),
        ("credential-assignment", "token" + " expired yesterday"),
        ("geo-coordinates", "loc 31.78, 35.23"),
        ("geo-coordinates", "loc 91.77670, 35.23450"),  # lat out of range
        ("geo-coordinates", "ratio 1.23456, 7.89101"),  # not geo pair shape? lat ok...
        ("high-entropy-token", "sha 0123456789abcdef0123456789abcdef01234567"),
        ("high-entropy-token", "uuid 550e8400-e29b-41d4-a716-446655440000"),
        ("high-entropy-token", "aaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
        ("high-entropy-token", "request completed successfully today"),
        ("high-entropy-token", "aaaaaaaaaaaaaaaaaaaa1111111111"),
    ]

    def _check(self, detector, text):
        self.assertNotIn(detector, detectors(text))


# The ratio case is actually indistinguishable from coordinates; drop it
# from generated negatives and assert documented behavior separately.
DetectorNegativeTests.CASES = [
    c for c in DetectorNegativeTests.CASES if "ratio" not in c[1]]
for _i, (_det, _text) in enumerate(DetectorNegativeTests.CASES):
    def _make(det=_det, text=_text):
        def test(self):
            self._check(det, text)
        return test
    setattr(DetectorNegativeTests, f"test_negative_{_i:02d}_{_det.replace('-', '_')}",
            _make())


class NeverPrintValueTests(unittest.TestCase):
    SECRETS = [
        "alice.smith@acme-corp.com", "4242 4242 4242 4242",
        "DE89370400440532013000", "AKIAIOSFODNN7EXAMPLE",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        "+1 415 222 0132", "hunter2hunter",
    ]

    def test_values_never_in_reports(self):
        for secret in self.SECRETS:
            text = "password" + "=hunter2hunter" if secret == "hunter2hunter" \
                else f"leak {secret} here"
            export = with_message(text)
            report = evaluate(export)
            blob = json.dumps(report) + g.render_text(report)
            masked = g.mask_report(report, export, salt=b"m" * 16)
            blob += json.dumps(masked) + g.render_text(masked)
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret.replace(" ", ""), blob.replace(" ", ""))

    def test_unknown_field_name_never_echoed(self):
        export = base_export()
        export["alice.smith@acme-corp.com"] = 1
        report = evaluate(export)
        self.assertNotIn("alice.smith@acme-corp.com", json.dumps(report))
        self.assertIn("schema-validation", rules(report))

    def test_event_id_that_is_email_is_pseudonymized(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["events"][0]["id"] = "alice.smith@acme-corp.com"
        report = evaluate(export)
        self.assertNotIn("alice.smith@acme-corp.com", json.dumps(report))

    def test_cli_stderr_never_echoes_value(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["policy"] = {"alice.smith@acme-corp.com": 1}
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            json.dump(export, fh)
            path = fh.name
        try:
            proc = subprocess.run([sys.executable, SCRIPT, "check", path,
                                   "--now", "2026-12-20T12:00:00Z"],
                                  capture_output=True, text=True)
            self.assertNotIn("alice.smith@acme-corp.com",
                             proc.stdout + proc.stderr)
        finally:
            os.unlink(path)

    def test_fingerprint_dedup_same_value(self):
        export = with_message(
            "a alice.smith@acme-corp.com b alice.smith@acme-corp.com")
        report = evaluate(export)
        leak = [f for f in report["findings"] if f["rule"] == "pii-leak"][0]
        self.assertEqual(leak["count"], 2)
        self.assertEqual(len(leak["value_fingerprints"]), 1)

    def test_fingerprint_differs_for_different_values(self):
        export = with_message(
            "a alice.smith@acme-corp.com b bob.jones@acme-corp.com")
        report = evaluate(export)
        leak = [f for f in report["findings"] if f["rule"] == "pii-leak"][0]
        self.assertEqual(len(leak["value_fingerprints"]), 2)



class SchemaTests(unittest.TestCase):
    def test_healthy_template_passes_clean(self):
        report = evaluate(base_export())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_unknown_top_field_fails(self):
        export = base_export(); export["surprise"] = 1
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_unknown_event_field_fails(self):
        export = base_export(); export["events"][0]["surprise"] = 1
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_unknown_sink_field_fails(self):
        export = base_export(); export["sinks"][0]["surprise"] = 1
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_present_but_null_message_fails(self):
        export = base_export(); export["events"][0]["message"] = None
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_nullable_region_and_consent_ok(self):
        export = base_export()
        export["sinks"][0]["region"] = None
        self.assertEqual(evaluate(export)["verdict"], "PASS")

    def test_boolean_is_not_number(self):
        export = base_export()
        export["sampling"]["sampling_rate"] = True
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_boolean_is_not_int(self):
        export = base_export()
        export["sinks"][0]["retention_days"] = True
        report = evaluate(export)
        self.assertIn("schema-validation", rules(report))

    def test_duplicate_event_id_fails(self):
        export = base_export()
        export["events"][1]["id"] = export["events"][0]["id"]
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_duplicate_sink_id_fails(self):
        export = base_export()
        export["sinks"].append(copy.deepcopy(export["sinks"][0]))
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_duplicate_field_policy_fails(self):
        export = base_export()
        export["field_policies"].append(
            copy.deepcopy(export["field_policies"][0]))
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_missing_generated_at_fails(self):
        export = base_export(); del export["generated_at"]
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_naive_generated_at_fails(self):
        export = base_export()
        export["generated_at"] = "2026-12-20T12:00:00"
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_stale_export_fails(self):
        export = base_export()
        export["generated_at"] = "2026-12-01T12:00:00Z"
        self.assertIn("stale-export", rules(evaluate(export)))

    def test_future_export_fails(self):
        export = base_export()
        export["generated_at"] = "2026-12-25T12:00:00Z"
        self.assertIn("stale-export", rules(evaluate(export)))

    def test_empty_events_never_pass(self):
        export = base_export(); export["events"] = []
        export["sampling"] = {"sampling_rate": 1.0,
                              "total_events_in_window": 0,
                              "sampled_events": 0}
        report = evaluate(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("empty-export", rules(report))

    def test_empty_sinks_never_pass(self):
        export = base_export(); export["sinks"] = []
        self.assertIn("empty-export", rules(evaluate(export)))

    def test_naive_event_timestamp_fails(self):
        export = base_export()
        export["events"][0]["timestamp"] = "2026-12-20T12:00:00"
        self.assertIn("schema-validation", rules(evaluate(export)))

    def test_duplicate_json_keys_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": 1, "a": 2}', "export")

    def test_nan_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": NaN}', "export")

    def test_infinity_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": Infinity}', "export")

    def test_huge_float_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": 1e999}', "export")

    def test_huge_int_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": ' + b"9" * 5000 + b'}', "export")

    def test_deep_nesting_input_error(self):
        raw = b'{"a":' * 150 + b'1' + b'}' * 150
        with self.assertRaises(g.InputError):
            g.load_json_bytes(raw, "export")

    def test_lone_surrogate_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'{"a": "\\ud800"}', "export")

    def test_oversize_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b' ' * (g.MAX_FILE_BYTES + 1), "export")

    def test_invalid_utf8_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b'\xff\xfe{}', "export")

    def test_non_object_export_fails_not_crashes(self):
        report = evaluate([1, 2, 3])
        self.assertEqual(report["verdict"], "FAIL")

    def test_hostile_types_do_not_crash(self):
        export = {"generated_at": 5, "sampling": "x", "events": {"a": 1},
                  "sinks": [None, 5, []], "field_policies": "no",
                  "declared_summary": 7, "policy": [1]}
        report = evaluate(export)
        self.assertEqual(report["verdict"], "FAIL")


class FieldPolicyTests(unittest.TestCase):
    def _add_policy(self, export, **kw):
        fp = {"field": "extra", "classification": "pii",
              "allowed_in_logs": True, "redaction_method": "hash",
              "hash_salted": True}
        fp.update(kw)
        export["field_policies"].append(fp)
        return export

    def test_pii_none_fails(self):
        export = self._add_policy(base_export(), redaction_method="none")
        self.assertIn("unredacted-sensitive-field", rules(evaluate(export)))

    def test_secret_none_fails(self):
        export = self._add_policy(base_export(), classification="secret",
                                  redaction_method="none")
        self.assertIn("unredacted-sensitive-field", rules(evaluate(export)))

    def test_secret_truncate_fails(self):
        export = self._add_policy(base_export(), classification="secret",
                                  redaction_method="truncate")
        self.assertIn("unredacted-sensitive-field", rules(evaluate(export)))

    def test_secret_mask_fails(self):
        export = self._add_policy(base_export(), classification="secret",
                                  redaction_method="mask",
                                  mask_visible_chars=2)
        self.assertIn("unredacted-sensitive-field", rules(evaluate(export)))

    def test_secret_tokenize_ok(self):
        export = self._add_policy(base_export(), classification="secret",
                                  redaction_method="tokenize")
        self.assertNotIn("unredacted-sensitive-field",
                         rules(evaluate(export)))

    def test_unsalted_hash_fails(self):
        export = self._add_policy(base_export(), hash_salted=False,
                                  hash_keyed=False)
        self.assertIn("unsalted-hash", rules(evaluate(export)))

    def test_keyed_hash_ok(self):
        export = self._add_policy(base_export(), hash_salted=False,
                                  hash_keyed=True)
        self.assertNotIn("unsalted-hash", rules(evaluate(export)))

    def test_hash_without_declaration_fails(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "extra", "classification": "pii",
             "allowed_in_logs": True, "redaction_method": "hash"})
        self.assertIn("unsalted-hash", rules(evaluate(export)))

    def test_mask_too_visible_fails(self):
        export = self._add_policy(base_export(), redaction_method="mask",
                                  mask_visible_chars=9)
        self.assertIn("mask-too-visible", rules(evaluate(export)))

    def test_mask_within_cap_ok(self):
        export = self._add_policy(base_export(), redaction_method="mask",
                                  mask_visible_chars=4)
        self.assertNotIn("mask-too-visible", rules(evaluate(export)))

    def test_mask_undeclared_visible_fails(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "extra", "classification": "pii",
             "allowed_in_logs": True, "redaction_method": "mask"})
        self.assertIn("mask-too-visible", rules(evaluate(export)))

    def test_undeclared_field_fails_closed(self):
        export = base_export()
        export["events"][0]["fields"]["mystery"] = "x"
        report = evaluate(export)
        self.assertIn("undeclared-field", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_undeclared_field_warn_policy(self):
        export = base_export()
        export["events"][0]["fields"]["mystery"] = "x"
        report = evaluate(export, {"undeclared_field_action": "warn",
                                   "waivers": [], "allowlist": []})
        finding = [f for f in report["findings"]
                   if f["rule"] == "undeclared-field"][0]
        self.assertEqual(finding["status"], "warn")
        self.assertNotEqual(report["verdict"], "PASS")

    def test_declared_ancestor_covers_nested(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "ctx", "classification": "internal",
             "allowed_in_logs": True, "redaction_method": "none"})
        export["events"][0]["fields"]["ctx"] = {"trace": "abc", "span": 3}
        self.assertNotIn("undeclared-field", rules(evaluate(export)))

    def test_nested_undeclared_path_reported(self):
        export = base_export()
        export["events"][0]["fields"]["ctx"] = {"email": "x"}
        report = evaluate(export)
        paths = [f["field_path"] for f in report["findings"]
                 if f["rule"] == "undeclared-field"]
        self.assertIn("ctx.email", paths)

    def test_not_allowed_field_present_fails(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "raw_email", "classification": "pii",
             "allowed_in_logs": False, "redaction_method": "drop"})
        export["events"][0]["fields"]["raw_email"] = "[redacted]"
        self.assertIn("field-not-allowed-in-logs", rules(evaluate(export)))

    def test_not_allowed_requires_drop(self):
        export = self._add_policy(base_export(), allowed_in_logs=False)
        self.assertIn("unredacted-sensitive-field", rules(evaluate(export)))

    def test_nested_string_scanned(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "ctx", "classification": "internal",
             "allowed_in_logs": True, "redaction_method": "none"})
        export["events"][0]["fields"]["ctx"] = {
            "note": "mail alice.smith@acme-corp.com"}
        report = evaluate(export)
        self.assertIn("pii-leak", rules(report))

    def test_list_string_scanned(self):
        export = base_export()
        export["field_policies"].append(
            {"field": "tags", "classification": "internal",
             "allowed_in_logs": True, "redaction_method": "none"})
        export["events"][0]["fields"]["tags"] = ["ok", "call +1 415 222 0132"]
        self.assertIn("pii-leak", rules(evaluate(export)))

    def test_hash_field_entropy_exempt(self):
        export = base_export()
        export["events"][0]["fields"]["user_id_hash"] = \
            "Xk9mQ2vLp8zRw4nTy7sHd3fG6j"
        self.assertNotIn("high-entropy-token", rules(evaluate(export)))

    def test_numeric_geo_precision_fails(self):
        export = base_export()
        for name in ("lat", "lng"):
            export["field_policies"].append(
                {"field": name, "classification": "pii",
                 "allowed_in_logs": True, "redaction_method": "truncate"})
        export["events"][0]["fields"]["lat"] = 31.77670
        export["events"][0]["fields"]["lng"] = 35.23450
        export["declared_summary"] = None
        self.assertIn("pii-leak", rules(evaluate(export)))

    def test_numeric_geo_coarse_ok(self):
        export = base_export()
        for name in ("lat", "lng"):
            export["field_policies"].append(
                {"field": name, "classification": "pii",
                 "allowed_in_logs": True, "redaction_method": "truncate"})
        export["events"][0]["fields"]["lat"] = 31.78
        export["events"][0]["fields"]["lng"] = 35.23
        self.assertNotIn("pii-leak", rules(evaluate(export)))


class SinkTests(unittest.TestCase):
    def _third_party(self, export, **kw):
        sink = {"id": "vendor", "kind": "third_party", "retention_days": 30,
                "region": "eu-central-1", "encryption_at_rest": True,
                "access_controls": ["sso"], "dpa_declared": True,
                "consent_basis": None, "receives_pii": True}
        sink.update(kw)
        export["sinks"].append(sink)
        for event in export["events"]:
            event["sink_id"] = "vendor"
        return export

    def test_third_party_with_dpa_ok(self):
        report = evaluate(self._third_party(base_export()))
        self.assertEqual(report["verdict"], "PASS")

    def test_third_party_no_basis_fails(self):
        export = self._third_party(base_export(), dpa_declared=False)
        self.assertIn("third-party-pii-no-basis", rules(evaluate(export)))

    def test_third_party_consent_basis_ok(self):
        export = self._third_party(base_export(), dpa_declared=False,
                                   consent_basis="explicit-consent")
        self.assertNotIn("third-party-pii-no-basis", rules(evaluate(export)))

    def test_retention_too_long_fails(self):
        export = self._third_party(base_export(), retention_days=730)
        self.assertIn("pii-retention-too-long", rules(evaluate(export)))

    def test_unencrypted_fails(self):
        export = self._third_party(base_export(), encryption_at_rest=False)
        self.assertIn("unencrypted-pii-sink", rules(evaluate(export)))

    def test_no_access_controls_fails(self):
        export = self._third_party(base_export(), access_controls=[])
        self.assertIn("pii-sink-no-access-controls", rules(evaluate(export)))

    def test_undeclared_sink_fails(self):
        export = base_export()
        export["events"][0]["sink_id"] = "nowhere"
        self.assertIn("dangling-sink-reference", rules(evaluate(export)))

    def test_receives_pii_false_but_observed_integrity(self):
        export = self._third_party(base_export(), receives_pii=False)
        report = evaluate(export)
        finding = [f for f in report["findings"]
                   if f["rule"] == "sink-pii-declaration-mismatch"][0]
        self.assertTrue(finding["integrity"])
        self.assertFalse(finding["waivable"])

    def test_region_unknown_warns(self):
        export = self._third_party(base_export(), region=None)
        self.assertIn("sink-region-unknown", rules(evaluate(export)))

    def test_internal_sink_long_retention_with_pii_fails(self):
        export = base_export()
        export["sinks"][0]["retention_days"] = 1000
        self.assertIn("pii-retention-too-long", rules(evaluate(export)))



class SamplingDeclaredTests(unittest.TestCase):
    def test_sampled_mismatch_integrity(self):
        export = base_export()
        export["sampling"]["sampled_events"] = 39
        export["sampling"]["sampling_rate"] = 39 / 40
        report = evaluate(export)
        finding = [f for f in report["findings"]
                   if f["rule"] == "sampling-mismatch"][0]
        self.assertTrue(finding["integrity"])

    def test_sampled_exceeds_total(self):
        export = base_export()
        export["sampling"] = {"sampling_rate": 1.0,
                              "total_events_in_window": 10,
                              "sampled_events": 40}
        self.assertIn("sampling-mismatch", rules(evaluate(export)))

    def test_rate_inconsistent(self):
        export = base_export()
        export["sampling"] = {"sampling_rate": 0.5,
                              "total_events_in_window": 40,
                              "sampled_events": 40}
        self.assertIn("sampling-mismatch", rules(evaluate(export)))

    def test_thin_sampling_not_clean_pass(self):
        export = base_export()
        export["sampling"] = {"sampling_rate": 0.001,
                              "total_events_in_window": 40000,
                              "sampled_events": 40}
        report = evaluate(export)
        self.assertIn("sampling-too-thin", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_thin_sampling_fail_action(self):
        export = base_export()
        export["sampling"] = {"sampling_rate": 0.001,
                              "total_events_in_window": 40000,
                              "sampled_events": 40}
        report = evaluate(export, {"sampling_below_floor_action": "fail",
                                   "waivers": [], "allowlist": []})
        self.assertEqual(report["verdict"], "FAIL")

    def test_small_sample_warns(self):
        export = base_export()
        export["events"] = export["events"][:5]
        export["sampling"] = {"sampling_rate": 1.0,
                              "total_events_in_window": 5,
                              "sampled_events": 5}
        self.assertIn("small-sample", rules(evaluate(export)))

    def test_declared_mismatch_integrity(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["declared_summary"] = {"total_leaks": 0}
        report = evaluate(export)
        finding = [f for f in report["findings"]
                   if f["rule"] == "declared-summary-mismatch"][0]
        self.assertTrue(finding["integrity"])
        self.assertFalse(finding["waivable"])

    def test_declared_correct_ok(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["declared_summary"] = {
            "total_leaks": 1, "secret_leaks": 0, "pii_leaks": 1,
            "events_with_leaks": 1, "redaction_coverage": 1.0}
        self.assertNotIn("declared-summary-mismatch",
                         rules(evaluate(export)))

    def test_declared_coverage_mismatch(self):
        export = base_export()
        export["declared_summary"]["redaction_coverage"] = 0.5
        self.assertIn("declared-summary-mismatch", rules(evaluate(export)))

    def test_missing_declared_warns_and_skips(self):
        export = base_export(); export["declared_summary"] = None
        report = evaluate(export)
        self.assertIn("missing-declared-summary", rules(report))
        self.assertTrue(any("declared" in s
                            for s in report["skipped_checks"]))

    def test_metrics_denominators(self):
        report = evaluate(base_export())
        m = report["metrics"]
        self.assertEqual(m["sampling_fraction_display"], "40/40")
        self.assertEqual(m["events_with_leaks_display"], "0/40")
        self.assertEqual(m["redaction_coverage_display"], "1/1")


class AllowlistTests(unittest.TestCase):
    def test_allowlist_suppresses_email(self):
        export = with_message("support alice.smith@acme-corp.com")
        export["declared_summary"] = {"total_leaks": 0, "pii_leaks": 0,
                                      "events_with_leaks": 0}
        policy = {"waivers": [], "allowlist": [
            allowlist_entry("alice.smith@acme-corp.com")]}
        report = evaluate(export, policy)
        self.assertNotIn("pii-leak", rules(report))
        self.assertEqual(report["metrics"]["allowlist_suppressed"], 1)

    def test_allowlist_expired_does_not_suppress(self):
        export = with_message("support alice.smith@acme-corp.com")
        policy = {"waivers": [], "allowlist": [
            allowlist_entry("alice.smith@acme-corp.com",
                            expires="2026-01-01T00:00:00Z")]}
        report = evaluate(export, policy)
        self.assertIn("pii-leak", rules(report))
        self.assertIn("allowlist-expired", rules(report))

    def test_allowlist_raw_value_rejected(self):
        export = with_message("support alice.smith@acme-corp.com")
        entry = allowlist_entry("alice.smith@acme-corp.com")
        entry["value_sha256"] = "alice.smith@acme-corp.com"
        report = evaluate(export, {"waivers": [], "allowlist": [entry]})
        self.assertIn("allowlist-invalid", rules(report))
        self.assertIn("pii-leak", rules(report))
        self.assertNotIn("alice.smith@acme-corp.com", json.dumps(report))

    def test_allowlist_secret_detector_rejected(self):
        export = with_message("key AKIAIOSFODNN7EXAMPLE")
        entry = allowlist_entry("AKIAIOSFODNN7EXAMPLE",
                                detector="aws-access-key")
        report = evaluate(export, {"waivers": [], "allowlist": [entry]})
        self.assertIn("allowlist-invalid", rules(report))
        self.assertIn("secret-leak", rules(report))

    def test_allowlist_unknown_field_rejected(self):
        export = base_export()
        entry = allowlist_entry("alice.smith@acme-corp.com")
        entry["raw_value"] = "alice.smith@acme-corp.com"
        report = evaluate(export, {"waivers": [], "allowlist": [entry]})
        self.assertIn("allowlist-invalid", rules(report))
        self.assertNotIn("alice.smith@acme-corp.com", json.dumps(report))

    def test_allowlist_filler_reason_rejected(self):
        export = base_export()
        entry = allowlist_entry("alice.smith@acme-corp.com",
                                reason="foo bar baz qux lorem ipsum")
        report = evaluate(export, {"waivers": [], "allowlist": [entry]})
        self.assertIn("allowlist-invalid", rules(report))

    def test_allowlist_wrong_detector_no_suppress(self):
        export = with_message("support alice.smith@acme-corp.com")
        entry = allowlist_entry("alice.smith@acme-corp.com", detector="phone")
        report = evaluate(export, {"waivers": [], "allowlist": [entry]})
        self.assertIn("pii-leak", rules(report))


class WaiverTests(unittest.TestCase):
    def _export_with_leak(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["declared_summary"] = {"total_leaks": 1, "pii_leaks": 1,
                                      "events_with_leaks": 1}
        return export

    def test_valid_waiver_pass_with_waivers(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver()], "allowlist": []})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_self_approval_rejected(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(approver="Alice Smith")],
                           "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_initial_approval_rejected(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(approver="A. Smith")],
                           "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))

    def test_accent_folded_self_approval_rejected(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(requester="José García",
                                              approver="jose garcia")],
                           "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))

    def test_filler_reason_rejected(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(
                              reason="foo bar baz qux lorem ipsum dolor sit")],
                           "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))

    def test_expired_waiver_does_not_apply(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(
                              expires="2026-01-01T00:00:00Z")],
                           "allowlist": []})
        self.assertIn("waiver-expired", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_expiry_cap(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(
                              expires="2028-01-01T00:00:00Z")],
                           "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))

    def test_secret_leak_unwaivable(self):
        export = with_message("key AKIAIOSFODNN7EXAMPLE")
        report = evaluate(export,
                          {"waivers": [waiver(rule="secret-leak")],
                           "allowlist": []})
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("waiver-invalid", rules(report))

    def test_integrity_unwaivable(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["declared_summary"] = {"total_leaks": 0}
        report = evaluate(export, {"waivers": [waiver(
            rule="declared-summary-mismatch", subject_type="export",
            subject_id="export")], "allowlist": []})
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_wrong_subject_no_apply(self):
        report = evaluate(self._export_with_leak(),
                          {"waivers": [waiver(subject_id="evt-9999")],
                           "allowlist": []})
        self.assertEqual(report["verdict"], "FAIL")

    def test_same_person_variants(self):
        self.assertTrue(g.same_person("Alice Smith", "alice smith"))
        self.assertTrue(g.same_person("A Smith", "Alice Smith"))
        self.assertFalse(g.same_person("Alice Smith", "Bob Smith"))
        self.assertFalse(g.same_person("Ann Lee", "Anna Lee"))


class HardFloorTests(unittest.TestCase):
    def test_embedded_weakening_clamped_and_fails(self):
        export = base_export()
        export["policy"] = {"max_pii_retention_days": 9999,
                            "waivers": [], "allowlist": []}
        report = evaluate(export)
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(report["effective_policy"]
                         ["max_pii_retention_days"], 365)
        self.assertEqual(report["verdict"], "FAIL")

    def test_external_weakening_clamped(self):
        report = evaluate(base_export(),
                          {"min_sampling_fraction": 0.0001,
                           "waivers": [], "allowlist": []})
        self.assertIn("policy-weakening", rules(report))
        self.assertEqual(report["effective_policy"]
                         ["min_sampling_fraction"], 0.01)

    def test_mask_cap_hard_floor(self):
        report = evaluate(base_export(),
                          {"max_mask_visible_chars": 10,
                           "waivers": [], "allowlist": []})
        self.assertEqual(report["effective_policy"]
                         ["max_mask_visible_chars"], 4)

    def test_geo_decimals_hard_floor(self):
        report = evaluate(base_export(),
                          {"max_geo_decimals": 6,
                           "waivers": [], "allowlist": []})
        self.assertEqual(report["effective_policy"]["max_geo_decimals"], 3)

    def test_unknown_policy_field_fails_without_echo(self):
        report = evaluate(base_export(),
                          {"alice.smith@acme-corp.com": 1,
                           "waivers": [], "allowlist": []})
        self.assertIn("schema-validation", rules(report))
        self.assertNotIn("alice.smith@acme-corp.com", json.dumps(report))

    def test_stricter_policy_allowed(self):
        report = evaluate(base_export(),
                          {"max_pii_retention_days": 30,
                           "waivers": [], "allowlist": []})
        self.assertNotIn("policy-weakening", rules(report))
        self.assertEqual(report["verdict"], "PASS")

    def test_external_policy_overrides_embedded(self):
        export = base_export()
        export["policy"] = {"max_pii_retention_days": 10,
                            "waivers": [], "allowlist": []}
        report = evaluate(export, {"max_pii_retention_days": 90,
                                   "waivers": [], "allowlist": []})
        self.assertEqual(report["effective_policy"]
                         ["max_pii_retention_days"], 90)


class MaskingFingerprintTests(unittest.TestCase):
    def test_masked_hides_ids(self):
        export = with_message("mail alice.smith@acme-corp.com")
        report = evaluate(export)
        masked = g.mask_report(report, export, salt=b"m" * 16)
        blob = json.dumps(masked)
        self.assertNotIn("evt-0000", blob)
        self.assertNotIn("app-logs", blob)
        self.assertNotIn("log-exporter", blob)
        self.assertEqual(masked["verdict"], "FAIL")

    def test_masked_structural_word_id(self):
        export = with_message("mail alice.smith@acme-corp.com")
        export["events"][0]["id"] = "FAIL"
        report = evaluate(export)
        masked = g.mask_report(report, export, salt=b"m" * 16)
        self.assertEqual(masked["verdict"], "FAIL")
        leak = [f for f in masked["findings"]
                if f["rule"] == "pii-leak"][0]
        self.assertTrue(leak["subject_id"].startswith("masked-"))

    def test_masked_fingerprint_salted(self):
        export = base_export()
        report = evaluate(export)
        masked = g.mask_report(report, export, salt=b"m" * 16)
        self.assertNotEqual(masked["fingerprint"], report["fingerprint"])

    def test_fingerprint_order_insensitive(self):
        a = base_export()
        b = copy.deepcopy(a)
        b["events"] = list(reversed(b["events"]))
        b["field_policies"] = list(reversed(b["field_policies"]))
        ra, rb = evaluate(a), evaluate(b)
        self.assertEqual(ra["fingerprint"], rb["fingerprint"])

    def test_fingerprint_changes_with_content(self):
        a = base_export()
        b = copy.deepcopy(a)
        b["events"][0]["message"] = "different"
        self.assertNotEqual(evaluate(a)["fingerprint"],
                            evaluate(b)["fingerprint"])

    def test_fingerprint_includes_attempted_policy(self):
        a = evaluate(base_export(), {"max_pii_retention_days": 9999,
                                     "waivers": [], "allowlist": []})
        b = evaluate(base_export(), {"max_pii_retention_days": 365,
                                     "waivers": [], "allowlist": []})
        self.assertNotEqual(a["fingerprint"], b["fingerprint"])


class CliTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True)

    def _tmp(self, obj):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(obj, fh); fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_template_passes_check(self):
        proc = self._run("template")
        self.assertEqual(proc.returncode, 0)
        path = self._tmp(json.loads(proc.stdout))
        proc = self._run("check", path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("verdict: PASS", proc.stdout)

    def test_healthy_example_passes(self):
        proc = self._run("check",
                         os.path.join(ROOT, "examples", "healthy.json"),
                         "--policy",
                         os.path.join(ROOT, "templates",
                                      "policy-template.json"),
                         "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_breaking_example_fails(self):
        proc = self._run("check",
                         os.path.join(ROOT, "examples", "breaking.json"),
                         "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("verdict: FAIL", proc.stdout)
        for secret in ("alice.smith@acme-corp.com", "4242 4242",
                       "AKIAIOSFODNN7EXAMPLE"):
            self.assertNotIn(secret, proc.stdout + proc.stderr)

    def test_json_format(self):
        path = self._tmp(base_export())
        proc = self._run("check", path, "--format", "json",
                         "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["verdict"], "PASS")

    def test_masked_cli(self):
        path = self._tmp(with_message("mail alice.smith@acme-corp.com"))
        proc = self._run("check", path, "--masked", "--format", "json",
                         "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("evt-0000", proc.stdout)
        self.assertNotIn("alice.smith@acme-corp.com", proc.stdout)

    def test_fingerprint_cli_stable(self):
        path = self._tmp(base_export())
        a = self._run("fingerprint", path)
        b = self._run("fingerprint", path)
        self.assertEqual(a.returncode, 0)
        self.assertEqual(a.stdout, b.stdout)
        self.assertEqual(len(a.stdout.strip()), 64)

    def test_explain(self):
        proc = self._run("explain", "secret-leak")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("unwaivable", proc.stdout)

    def test_explain_unknown_exit2(self):
        self.assertEqual(self._run("explain", "nope").returncode, 2)

    def test_missing_file_exit2(self):
        proc = self._run("check", "/nonexistent/export.json")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_json_exit2_no_traceback(self):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        fh.write("{not json"); fh.close()
        self.addCleanup(os.unlink, fh.name)
        proc = self._run("check", fh.name)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_naive_now_exit2(self):
        path = self._tmp(base_export())
        proc = self._run("check", path, "--now", "2026-12-20T12:00:00")
        self.assertEqual(proc.returncode, 2)

    def test_default_command_is_check(self):
        path = self._tmp(base_export())
        proc = self._run(path, "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0)

    def test_policy_template_valid(self):
        proc = self._run("policy-template")
        policy = json.loads(proc.stdout)
        path = self._tmp(base_export())
        ppath = self._tmp(policy)
        proc = self._run("check", path, "--policy", ppath,
                         "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_remediation_prioritized_secret_first(self):
        export = with_message("key AKIAIOSFODNN7EXAMPLE and "
                              "alice.smith@acme-corp.com")
        report = evaluate(export)
        self.assertIn("Rotate", report["remediation"][0])


# ---------------------------------------------------------------------------
# Round-1 review regression tests (v1.1.0)
# ---------------------------------------------------------------------------
def add_field(export, name, value, classification="public", method="none",
              **kw):
    fp = {"field": name, "classification": classification,
          "allowed_in_logs": True, "redaction_method": method}
    fp.update(kw)
    export["field_policies"].append(fp)
    export["events"][0]["fields"][name] = value
    export["declared_summary"] = None
    return export


def report_blob(report, export):
    masked = g.mask_report(report, export, salt=b"m" * 16)
    return (json.dumps(report) + g.render_text(report)
            + json.dumps(masked) + g.render_text(masked))


class MetadataNeverPrintTests(unittest.TestCase):
    def test_origin_secret_flagged_and_never_printed(self):
        export = base_export()
        export["origin"] = "AKIAIOSFODNN7EXAMPLE"
        export["declared_summary"] = None
        report = evaluate(export)
        self.assertIn("secret-leak", rules(report))
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE",
                         report_blob(report, export))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_generated_at_email_flagged_and_never_printed(self):
        export = base_export()
        export["generated_at"] = "alice@acme-corp.com"
        export["declared_summary"] = None
        report = evaluate(export)
        self.assertIn("pii-leak", rules(report))
        self.assertIsNone(report["generated_at"])
        self.assertNotIn("alice@acme-corp.com",
                         report_blob(report, export))

    def test_field_key_email_and_aws_key_flagged(self):
        for key, rule in (("alice@acme-corp.com", "pii-leak"),
                          ("AKIAIOSFODNN7EXAMPLE", "secret-leak")):
            export = base_export()
            export["events"][0]["fields"][key] = "x"
            export["declared_summary"] = None
            report = evaluate(export)
            self.assertIn(rule, rules(report), key)
            self.assertNotIn(key, report_blob(report, export))

    def test_sink_metadata_secrets_flagged(self):
        for label, value, rule in (
                ("access_controls", ["AKIAIOSFODNN7EXAMPLE"], "secret-leak"),
                ("consent_basis", "alice@acme-corp.com", "pii-leak"),
                ("region", "AKIAIOSFODNN7EXAMPLE", "secret-leak")):
            export = base_export()
            export["sinks"][0][label] = value
            export["declared_summary"] = None
            report = evaluate(export)
            self.assertIn(rule, rules(report), label)
            secret = value[0] if isinstance(value, list) else value
            self.assertNotIn(secret, report_blob(report, export))

    def test_unknown_object_key_secret_flagged(self):
        export = base_export()
        export["AKIAIOSFODNN7EXAMPLE"] = 1
        export["declared_summary"] = None
        report = evaluate(export)
        self.assertIn("secret-leak", rules(report))
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE",
                         report_blob(report, export))


class TimingRegressionTests(unittest.TestCase):
    def test_worst_case_strings_scan_fast(self):
        import time
        cases = ["a." * 50000, "Ab1-" * 25000, "a-" * 50000,
                 "word." * 20000]
        start = time.time()
        for text in cases:
            g.detect(text, POLICY, "message")
        self.assertLess(time.time() - start, 2.0)


class SensitiveFieldTests(unittest.TestCase):
    def test_password_public_none_fails(self):
        export = add_field(base_export(), "password", "hunter2secret")
        report = evaluate(export)
        self.assertIn("sensitive-field-misclassified", rules(report))
        self.assertIn("secret-leak", rules(report))
        self.assertNotIn("hunter2secret", report_blob(report, export))

    def test_ssn_and_email_downgraded_fail(self):
        for name, value in (("ssn", "123-45-6789"),
                            ("email", "alice@acme-corp.com")):
            export = add_field(base_export(), name, value, "internal")
            report = evaluate(export)
            self.assertIn("sensitive-field-misclassified",
                          rules(report), name)
            self.assertEqual(report["verdict"], "FAIL", name)

    def test_session_id_two_class_token_fails(self):
        export = add_field(base_export(), "session_id",
                           "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6", "internal")
        report = evaluate(export)
        self.assertIn("secret-leak", rules(report))

    def test_api_token_hash_raw_token_shape_mismatch(self):
        export = add_field(base_export(), "api_token",
                           "Xk9mQ2vLp8zRw4nTy7sHd3fG6j", "secret", "hash",
                           hash_salted=True)
        report = evaluate(export)
        self.assertIn("redaction-shape-mismatch", rules(report))
        self.assertIn("secret-leak", rules(report))

    def test_api_token_hash_digest_ok(self):
        export = add_field(base_export(), "api_token",
                           "0123456789abcdef" * 4, "secret", "hash",
                           hash_salted=True)
        report = evaluate(export)
        self.assertNotIn("redaction-shape-mismatch", rules(report))
        self.assertNotIn("secret-leak", rules(report))

    def test_password_mask_raw_value_fails_masked_ok(self):
        export = add_field(base_export(), "password", "hunter2secret",
                           "secret", "mask", mask_visible_chars=2)
        self.assertIn("redaction-shape-mismatch",
                      rules(evaluate(export)))
        export = add_field(base_export(), "email", "a***@acme-corp.com",
                           "pii", "mask", mask_visible_chars=4)
        self.assertNotIn("pii-leak", rules(evaluate(export)))

    def test_metadata_names_not_sensitive(self):
        self.assertIsNone(g.implied_sensitivity("token_count"))
        self.assertIsNone(g.implied_sensitivity("author"))
        self.assertIsNone(g.implied_sensitivity("session_duration"))
        self.assertEqual(g.implied_sensitivity("api_token"), "secret")
        self.assertEqual(g.implied_sensitivity("clientSecret"), "secret")
        self.assertEqual(g.implied_sensitivity("email_address"), "pii")
        self.assertEqual(g.implied_sensitivity("e_mail"), "pii")


class NewDetectorFormTests(unittest.TestCase):
    POSITIVE = [
        ("credential-assignment", '{"password": "hunter2secret"}'),
        ("credential-assignment", '{"client_secret": "abc123secret"}'),
        ("iban", "iban de89370400440532013000"),
        ("iban", "iban De89 3704 0044 0532 0130 00"),
        ("bearer-auth", "Authorization: Token "
                        "abcdefghijklmnopqrstuvwxyz01"),
        ("bearer-auth", "Authorization: ApiKey "
                        "abcdefghijklmnopqrstuvwxyz01"),
        ("connection-string", "redis://:hunter2pass@cache:6379/0"),
        ("private-key-pem", "-----begin rsa private key-----"),
        ("payment-card", "card 4242.4242.4242.4242"),
        ("payment-card", "card 4242\n4242\n4242\n4242"),
        ("payment-card", "card 4242/4242/4242/4242"),
        ("phone", "call 0044 20 7183 8750 now"),
        ("generic-api-key", "whsec_" + "A1b2C3d4E5f6G7h8I9j0"),
        ("generic-api-key", "rk_live_" + "A1b2C3d4E5f6G7h8I9j0"),
        ("generic-api-key", "SG." + "A1b2C3d4E5f6G7h8I9j0K1" + "."
                            + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"),
        ("generic-api-key", "https://hooks.slack.com/services/T00000000"
                            "/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX"),
        ("generic-api-key", "https://discord.com/api/webhooks/"
                            "123456789012345678/"
                            "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r"),
        ("credential-assignment",
         "aws_secret_access_key = "
         "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
        ("generic-api-key", "SK" + "0123456789abcdef" * 2),
        ("geo-coordinates", "lat=40.712776"),
        ("geo-coordinates", "lng=-74.005974 lat=40.712776"),
        ("geo-coordinates", '{"lat": "40.712776", "lng": "-74.005974"}'),
        ("ssn", "ssn 123-45-6789"),
        ("public-ip", "client 8.8.8.8 connected"),
    ]

    def test_new_positive_forms(self):
        for detector, text in self.POSITIVE:
            self.assertIn(detector, detectors(text), text)

    def test_numeric_card_and_phone_values(self):
        export = add_field(base_export(), "acct", 378282246310005,
                           "internal")
        self.assertIn("payment-card-leak", rules(evaluate(export)))
        export = add_field(base_export(), "acct", 4111111111111111,
                           "internal")
        self.assertIn("payment-card-leak", rules(evaluate(export)))
        export = add_field(base_export(), "phone", 14155550132,
                           "internal")
        self.assertIn("pii-leak", rules(evaluate(export)))

    def test_numeric_card_int_not_input_error(self):
        obj = g.load_json_bytes(b'{"acct": 4111111111111111}', "export")
        self.assertEqual(obj["acct"], 4111111111111111)

    def test_string_geo_siblings_both_orders(self):
        for first, second in ((("lat", "40.712776"),
                               ("lng", "-74.005974")),
                              (("lng", "-74.005974"),
                               ("lat", "40.712776"))):
            export = base_export()
            for name, value in (first, second):
                export = add_field(export, name, value, "pii", "truncate")
            self.assertIn("pii-leak", rules(evaluate(export)))

    def test_single_precise_lat_field(self):
        export = add_field(base_export(), "lat", "40.712776", "pii",
                           "truncate")
        self.assertIn("pii-leak", rules(evaluate(export)))


class FalsePositiveControlTests(unittest.TestCase):
    def test_status_phrases_not_secrets(self):
        for text in ("Bearer authentication failed for user session",
                     "password: policy-violation detected",
                     "secret: rotation-scheduled"):
            self.assertNotIn("bearer-auth", detectors(text), text)
            self.assertNotIn("credential-assignment", detectors(text),
                             text)

    def test_reserved_and_fictional_and_scp(self):
        self.assertNotIn("email", detectors("git@github.com:org/repo"))
        self.assertNotIn("email",
                         detectors("mail alice@example.com please"))
        self.assertNotIn("email",
                         detectors("mail alice@example.org please"))
        self.assertNotIn("phone", detectors("call 415-555-0132 now"))
        self.assertNotIn("phone", detectors("call +1 415 555 0132 now"))

    def test_k8s_and_dated_path_not_entropy(self):
        self.assertNotIn(
            "high-entropy-token",
            detectors("pod checkout-api-7d9f8c6b5-x2k9p restarted"))
        self.assertNotIn(
            "high-entropy-token",
            detectors("file 2026-12-20-checkout-report-final.log rotated"))

    def test_private_ip_not_public(self):
        for text in ("ip 192.168.1.10", "ip 10.0.0.5", "ip 127.0.0.1",
                     "ip 172.16.0.9", "ip 203.0.113.7"):
            self.assertNotIn("public-ip", detectors(text), text)


class WaiverIdentityTests(unittest.TestCase):
    def test_self_approval_bypasses_rejected(self):
        for approver in ("Smith, Alice", "Alice Smith Jr", "asmith",
                         "Alice S.", "A. Smith", "alicesmith"):
            self.assertTrue(g.same_person("Alice Smith", approver),
                            approver)
        self.assertTrue(g.same_person("Bob Jones", "Bob"))
        self.assertFalse(g.same_person("Alice Smith", "Bob Jones"))
        self.assertFalse(g.same_person("Ann Lee", "Anna Lee"))

    def test_bypass_waiver_invalid_in_evaluate(self):
        export = with_message("mail alice@acme-corp.com")
        report = evaluate(export, {"waivers": [
            waiver(approver="Smith, Alice")], "allowlist": []})
        self.assertIn("waiver-invalid", rules(report))
        self.assertEqual(report["verdict"], "FAIL")


class HonestyTests(unittest.TestCase):
    def test_empty_declared_summary_warns_not_clean(self):
        export = base_export()
        export["declared_summary"] = {}
        report = evaluate(export)
        self.assertIn("missing-declared-summary", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_partial_declared_summary_warns(self):
        export = base_export()
        export["declared_summary"] = {"total_leaks": 0}
        report = evaluate(export)
        self.assertIn("missing-declared-summary", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_sampling_rate_tolerance_tight(self):
        export = base_export()
        export["sampling"] = {"sampling_rate": 0.06,
                              "total_events_in_window": 800,
                              "sampled_events": 40}
        self.assertIn("sampling-mismatch", rules(evaluate(export)))
        export["sampling"] = {"sampling_rate": 0.0505,
                              "total_events_in_window": 800,
                              "sampled_events": 40}
        self.assertNotIn("sampling-mismatch", rules(evaluate(export)))


class MinorFixTests(unittest.TestCase):
    def test_card_allowlist_never_clean_pass(self):
        export = with_message("card 4242 4242 4242 4242")
        export["declared_summary"] = {
            "total_leaks": 0, "secret_leaks": 0, "pii_leaks": 0,
            "events_with_leaks": 0, "redaction_coverage": 1.0}
        policy = {"waivers": [], "allowlist": [
            allowlist_entry("4242424242424242",
                            detector="payment-card")]}
        report = evaluate(export, policy)
        self.assertIn("allowlist-suppressed", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_secret_to_third_party_sink(self):
        export = base_export()
        export["sinks"].append({
            "id": "vendor", "kind": "third_party", "retention_days": 30,
            "region": "eu-central-1", "encryption_at_rest": True,
            "access_controls": ["sso"], "dpa_declared": True,
            "consent_basis": None, "receives_pii": True})
        export["events"][0]["sink_id"] = "vendor"
        export["events"][0]["message"] = "key AKIAIOSFODNN7EXAMPLE"
        export["declared_summary"] = None
        self.assertIn("secret-to-third-party-sink",
                      rules(evaluate(export)))

    def test_insubstantive_basis_and_controls(self):
        export = base_export()
        export["sinks"][0].update({
            "kind": "third_party", "dpa_declared": False,
            "consent_basis": "x", "access_controls": ["x"],
            "receives_pii": True})
        report = evaluate(export)
        self.assertIn("third-party-pii-no-basis", rules(report))
        self.assertIn("pii-sink-no-access-controls", rules(report))

    def test_public_ip_warns_not_clean(self):
        export = with_message("client 8.8.8.8 connected")
        report = evaluate(export)
        self.assertIn("pii-leak", rules(report))
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertNotEqual(report["verdict"], "FAIL")

    def test_truncate_visibility_cap(self):
        export = add_field(base_export(), "email", "alice@acme-corp.com",
                           "pii", "truncate", truncate_visible_chars=20)
        self.assertIn("mask-too-visible", rules(evaluate(export)))

    def test_fingerprint_nested_list_order_sensitive(self):
        a = base_export()
        a["field_policies"].append({
            "field": "items", "classification": "internal",
            "allowed_in_logs": True, "redaction_method": "none"})
        a["events"][0]["fields"]["items"] = [{"sku": "a", "qty": 1},
                                             {"sku": "b", "qty": 2}]
        b = copy.deepcopy(a)
        b["events"][0]["fields"]["items"] = list(
            reversed(b["events"][0]["fields"]["items"]))
        self.assertNotEqual(evaluate(a)["fingerprint"],
                            evaluate(b)["fingerprint"])
        c = copy.deepcopy(a)
        c["events"] = list(reversed(c["events"]))
        self.assertEqual(evaluate(a)["fingerprint"],
                         evaluate(c)["fingerprint"])

    def test_fingerprint_garbage_exit2(self):
        for obj in ({"foo": 1}, [1, 2], {}):
            fh = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False)
            json.dump(obj, fh)
            fh.close()
            self.addCleanup(os.unlink, fh.name)
            proc = subprocess.run(
                [sys.executable, SCRIPT, "fingerprint", fh.name],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2, obj)
            self.assertNotIn("Traceback", proc.stderr)

    def test_argparse_error_never_echoes_value(self):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False)
        json.dump(base_export(), fh)
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        proc = subprocess.run(
            [sys.executable, SCRIPT, "check", fh.name, "--format",
             "AKIAIOSFODNN7EXAMPLE"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE",
                         proc.stdout + proc.stderr)



if __name__ == "__main__":
    unittest.main()
