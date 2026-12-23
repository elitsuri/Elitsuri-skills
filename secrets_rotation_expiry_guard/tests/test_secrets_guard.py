"""Tests for the Secrets Rotation & Expiry Guard.

Expectations are derived from docs/protocol.md (boundaries, hard floors,
evidence gates), not copied from implementation output.
"""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "secrets_guard", ROOT / "scripts" / "secrets_guard.py")
sg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sg)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
_counter = [0]


def make_secret(sid=None, **overrides):
    _counter[0] += 1
    n = _counter[0]
    secret = {
        "secret_id": sid or f"secret-{n:03d}",
        "fingerprint_ref": "sha256:" + f"{n:032x}",
        "kind": "api_key", "sensitivity": "high", "environment": "prod",
        "status": "active", "owner": "Dana Levi",
        "created_at": "2026-09-01T09:00:00Z",
        "last_rotated_at": "2026-12-01T09:00:00Z",
        "rotation_interval_days": 60,
        "declared_next_rotation_due": "2027-01-30",
        "expires_at": "2027-06-01", "revoked_at": None,
        "usage": {"last_used_at": "2026-12-20T08:00:00Z",
                  "use_count_30d": 100},
        "consumers": [{"service_id": "billing-api",
                       "access_level": "write",
                       "principal_type": "machine"}],
        "scopes": ["read", "write"], "principal_type": "machine",
        "human_access": None, "storage_class": "vault",
        "encrypted_at_rest": True, "access_logging": True,
        "rotation_mode": "auto",
        "rotation_evidence": {"verified": True,
                              "old_version_revoked": True,
                              "overlap_window_days": 3},
        "active_version_count": 1, "break_glass": None,
    }
    secret.update(overrides)
    return secret


def make_export(secrets=None, **overrides):
    if secrets is None:
        secrets = [make_secret("alpha-key"), make_secret("beta-key")]
    export = {
        "generated_at": "2026-12-20T10:00:00Z",
        "source_system": "vault-exporter",
        "services": [{"service_id": "billing-api", "environment": "prod"},
                     {"service_id": "staging-worker",
                      "environment": "staging"}],
        "secrets": secrets,
        "declared_summary": {
            "total_secrets": len(secrets),
            "active_secrets": sum(1 for s in secrets
                                  if s.get("status") == "active"),
            "overdue_count": 0, "expired_count": 0},
        "policy": {"waivers": []},
    }
    export.update(overrides)
    return export


def run(export, **kwargs):
    kwargs.setdefault("now", NOW)
    return sg.evaluate(export, **kwargs)


def rules(report):
    return [f["rule"] for f in report["findings"]]


def findings(report, rule):
    return [f for f in report["findings"] if f["rule"] == rule]


class HealthyTests(unittest.TestCase):
    def test_healthy_passes_clean(self):
        report = run(make_export())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_single_secret_warns_small_inventory(self):
        report = run(make_export([make_secret("only")]))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertIn("small-inventory", rules(report))

    def test_empty_export_fails(self):
        report = run(make_export([]))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("empty-export", rules(report))

    def test_missing_declared_summary_warns_not_clean(self):
        export = make_export()
        del export["declared_summary"]
        report = run(export)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertIn("missing-declared-summary", rules(report))
        self.assertTrue(report["skipped_checks"])

    def test_stale_export_fails(self):
        export = make_export(generated_at="2026-12-10T10:00:00Z")
        self.assertIn("stale-export", rules(run(export)))

    def test_future_export_fails(self):
        export = make_export(generated_at="2026-12-21T10:00:00Z")
        self.assertIn("future-export", rules(run(export)))

    def test_export_exactly_at_age_limit_passes(self):
        export = make_export(generated_at="2026-12-17T12:00:00Z")
        self.assertNotIn("stale-export", rules(run(export)))


class SchemaTests(unittest.TestCase):
    def test_unknown_top_field(self):
        export = make_export()
        export["surprise"] = 1
        self.assertIn("schema-validation", rules(run(export)))

    def test_unknown_secret_field(self):
        secret = make_secret("a")
        secret["comment"] = "hi"
        self.assertIn("schema-validation", rules(run(make_export([secret, make_secret("b")]))))

    def test_unknown_consumer_field(self):
        secret = make_secret("a")
        secret["consumers"][0]["region"] = "eu"
        self.assertIn("schema-validation", rules(run(make_export([secret, make_secret("b")]))))

    def test_present_but_null_owner(self):
        report = run(make_export([make_secret("a", owner=None), make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_present_but_null_consumers(self):
        report = run(make_export([make_secret("a", consumers=None), make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_missing_field(self):
        secret = make_secret("a")
        del secret["owner"]
        self.assertIn("schema-validation", rules(run(make_export([secret, make_secret("b")]))))

    def test_boolean_is_not_int(self):
        report = run(make_export([make_secret("a", rotation_interval_days=True),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_float_interval_rejected(self):
        report = run(make_export([make_secret("a", rotation_interval_days=60.0),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_interval_zero_rejected(self):
        report = run(make_export([make_secret("a", rotation_interval_days=0),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_interval_hostile_magnitude_rejected(self):
        report = run(make_export([make_secret("a", rotation_interval_days=10 ** 12),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_bad_enum_kind(self):
        report = run(make_export([make_secret("a", kind="magic"), make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_bad_enum_tier(self):
        report = run(make_export([make_secret("a", sensitivity="urgent"),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_bad_scope(self):
        report = run(make_export([make_secret("a", scopes=["everything"]),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_duplicate_scope(self):
        report = run(make_export([make_secret("a", scopes=["read", "read"]),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_naive_created_at(self):
        report = run(make_export([make_secret("a", created_at="2026-09-01T09:00:00"),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_bare_date_created_at(self):
        report = run(make_export([make_secret("a", created_at="2026-09-01"),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_bad_fingerprint_format(self):
        report = run(make_export([make_secret("a", fingerprint_ref="hunter2"),
                                  make_secret("b")]))
        self.assertIn("schema-validation", rules(report))

    def test_duplicate_secret_id(self):
        report = run(make_export([make_secret("dup"), make_secret("dup")]))
        self.assertIn("duplicate-secret-id", rules(report))
        self.assertEqual(report["summary"]["total_secrets"], 1)

    def test_duplicate_service_id(self):
        export = make_export()
        export["services"].append({"service_id": "billing-api",
                                   "environment": "prod"})
        self.assertIn("duplicate-service-id", rules(run(export)))

    def test_dangling_consumer(self):
        secret = make_secret("a", consumers=[{"service_id": "ghost",
                                              "access_level": "read",
                                              "principal_type": "machine"}])
        self.assertIn("dangling-consumer", rules(run(make_export([secret, make_secret("b")]))))

    def test_duplicate_consumer(self):
        consumer = {"service_id": "billing-api", "access_level": "read",
                    "principal_type": "machine"}
        secret = make_secret("a", consumers=[consumer, dict(consumer)])
        self.assertIn("duplicate-consumer", rules(run(make_export([secret, make_secret("b")]))))

    def test_secrets_not_a_list(self):
        export = make_export()
        export["secrets"] = {}
        self.assertEqual(run(export)["verdict"], "FAIL")

    def test_missing_generated_at_is_input_error(self):
        export = make_export()
        del export["generated_at"]
        with self.assertRaises(sg.InputError):
            run(export)

    def test_naive_generated_at_is_input_error(self):
        with self.assertRaises(sg.InputError):
            run(make_export(generated_at="2026-12-20T10:00:00"))


class ValueRejectionTests(unittest.TestCase):
    def test_secret_value_field_integrity_and_never_printed(self):
        secret = make_secret("a")
        secret["secret_value"] = "SUPER-SECRET-VALUE-123"
        report = run(make_export([secret, make_secret("b")]))
        found = findings(report, "secret-value-in-export")
        self.assertTrue(found and found[0]["integrity"])
        self.assertNotIn("SUPER-SECRET-VALUE-123", json.dumps(report))
        self.assertNotIn("SUPER-SECRET-VALUE-123", sg.render_text(report))

    def test_password_key_rejected(self):
        secret = make_secret("a")
        secret["password"] = "hunter2hunter2"
        report = run(make_export([secret, make_secret("b")]))
        self.assertIn("secret-value-in-export", rules(report))
        self.assertNotIn("hunter2hunter2", json.dumps(report))

    def test_nested_value_key_rejected(self):
        secret = make_secret("a")
        secret["usage"]["token"] = "abc123abc123"
        report = run(make_export([secret, make_secret("b")]))
        self.assertIn("secret-value-in-export", rules(report))

    def test_pem_pattern_in_owner(self):
        secret = make_secret("a", owner="-----BEGIN PRIVATE KEY----- x")
        report = run(make_export([secret, make_secret("b")]))
        self.assertIn("secret-value-pattern", rules(report))
        self.assertNotIn("BEGIN PRIVATE KEY", json.dumps(report["findings"]))

    def test_aws_key_pattern(self):
        secret = make_secret("a", owner="AKIAIOSFODNN7EXAMPLE")
        self.assertIn("secret-value-pattern",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_dsn_pattern_in_source(self):
        export = make_export(source_system="postgres://user:pass123@db.internal/x")
        report = run(export)
        self.assertIn("secret-value-pattern", rules(report))

    def test_value_in_waiver_reason(self):
        export = make_export()
        export["policy"] = {"waivers": [{
            "rule": "rotation-due-soon", "secret_id": "alpha-key",
            "approver": "Noam Cohen",
            "reason": "temporary exception while ghp_" + "A" * 30 + " rotates",
            "approved_at": "2026-12-01T09:00:00Z",
            "expires_at": "2027-01-15T09:00:00Z"}]}
        self.assertIn("secret-value-pattern", rules(run(export)))


class RotationTests(unittest.TestCase):
    def test_overdue(self):
        secret = make_secret("a", last_rotated_at="2026-08-01T09:00:00Z",
                             declared_next_rotation_due="2026-09-30")
        report = run(make_export([secret, make_secret("b")]))
        found = findings(report, "rotation-overdue")
        self.assertTrue(found)
        self.assertGreater(found[0]["details"]["overdue_days"], 80)

    def test_exactly_at_due_is_not_overdue(self):
        # rotated 2026-10-21T12:00 + 60d = 2026-12-20T12:00 == now
        secret = make_secret("a", last_rotated_at="2026-10-21T12:00:00Z",
                             declared_next_rotation_due="2026-12-20")
        report = run(make_export([secret, make_secret("b")]))
        self.assertNotIn("rotation-overdue", rules(report))
        self.assertIn("rotation-due-soon", rules(report))

    def test_one_second_past_due_is_overdue(self):
        secret = make_secret("a", last_rotated_at="2026-10-21T11:59:59Z",
                             declared_next_rotation_due="2026-12-20")
        self.assertIn("rotation-overdue",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_interval_exactly_at_policy_max_passes(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09")
        self.assertNotIn("rotation-interval-too-long",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_interval_one_over_policy_max_fails(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=31,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-10")
        self.assertIn("rotation-interval-too-long",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_never_rotated_recent_warns(self):
        secret = make_secret("a", created_at="2026-12-01T09:00:00Z",
                             last_rotated_at=None, rotation_evidence=None,
                             declared_next_rotation_due="2027-01-30")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "never-rotated")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_never_rotated_old_high_is_error(self):
        secret = make_secret("a", created_at="2026-01-01T09:00:00Z",
                             last_rotated_at=None, rotation_evidence=None,
                             declared_next_rotation_due="2026-03-02")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "never-rotated")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_declared_due_mismatch_integrity(self):
        secret = make_secret("a", declared_next_rotation_due="2027-12-31")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "declared-due-mismatch")
        self.assertTrue(found and found[0]["integrity"])

    def test_declared_due_datetime_within_day_ok(self):
        secret = make_secret("a", declared_next_rotation_due="2027-01-30T20:00:00Z")
        self.assertNotIn("declared-due-mismatch",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_due_soon_window_boundary(self):
        # due in exactly 14d -> warns; 15d -> silent
        secret = make_secret("a", last_rotated_at="2026-11-04T12:00:00Z",
                             declared_next_rotation_due="2027-01-03")
        self.assertIn("rotation-due-soon",
                      rules(run(make_export([secret, make_secret("b")]))))
        secret2 = make_secret("a", last_rotated_at="2026-11-05T12:00:00Z",
                              declared_next_rotation_due="2027-01-04")
        self.assertNotIn("rotation-due-soon",
                         rules(run(make_export([secret2, make_secret("b")]))))

    def test_revoked_not_overdue(self):
        secret = make_secret("a", status="revoked",
                             revoked_at="2026-11-01T09:00:00Z", consumers=[],
                             active_version_count=0,
                             last_rotated_at="2026-01-01T09:00:00Z",
                             declared_next_rotation_due="2026-03-02",
                             usage={"last_used_at": "2026-10-01T09:00:00Z",
                                    "use_count_30d": 0})
        report = run(make_export([secret, make_secret("b")]))
        self.assertNotIn("rotation-overdue", rules(report))
        self.assertEqual(report["summary"]["overdue_count"], 0)

    def test_rotation_mode_none_high_error(self):
        secret = make_secret("a", rotation_mode="none")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "rotation-not-automated")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_manual_critical_prod_error(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             rotation_mode="manual")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "rotation-not-automated")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_manual_medium_silent(self):
        secret = make_secret("a", sensitivity="medium", rotation_mode="manual",
                             rotation_interval_days=90,
                             last_rotated_at="2026-11-20T09:00:00Z",
                             declared_next_rotation_due="2027-02-18")
        self.assertNotIn("rotation-not-automated",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_unverified_rotation(self):
        secret = make_secret("a", rotation_evidence={
            "verified": False, "old_version_revoked": True,
            "overlap_window_days": 3})
        self.assertIn("rotation-unverified",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_missing_rotation_evidence_after_rotation(self):
        secret = make_secret("a", rotation_evidence=None)
        self.assertIn("rotation-unverified",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_evidence_without_rotation_inconsistent(self):
        secret = make_secret("a", created_at="2026-12-01T09:00:00Z",
                             last_rotated_at=None,
                             declared_next_rotation_due="2027-01-30")
        self.assertIn("version-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_old_version_beyond_overlap(self):
        secret = make_secret("a", rotation_evidence={
            "verified": True, "old_version_revoked": False,
            "overlap_window_days": 3})
        found = findings(run(make_export([secret, make_secret("b")])),
                         "old-version-still-active")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_old_version_inside_overlap_warns(self):
        secret = make_secret("a", last_rotated_at="2026-12-19T09:00:00Z",
                             declared_next_rotation_due="2027-02-17",
                             rotation_evidence={
                                 "verified": True,
                                 "old_version_revoked": False,
                                 "overlap_window_days": 7})
        found = findings(run(make_export([secret, make_secret("b")])),
                         "old-version-still-active")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_overlap_exactly_at_max_passes(self):
        secret = make_secret("a", rotation_evidence={
            "verified": True, "old_version_revoked": True,
            "overlap_window_days": 7})  # high max = 7
        self.assertNotIn("overlap-too-long",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_overlap_over_max(self):
        secret = make_secret("a", rotation_evidence={
            "verified": True, "old_version_revoked": True,
            "overlap_window_days": 8})
        self.assertIn("overlap-too-long",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_too_many_active_versions(self):
        secret = make_secret("a", active_version_count=3)
        self.assertIn("too-many-active-versions",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_two_active_versions_allowed(self):
        secret = make_secret("a", active_version_count=2, rotation_evidence={
            "verified": True, "old_version_revoked": False,
            "overlap_window_days": 30})
        report = run(make_export([secret, make_secret("b")]))
        self.assertNotIn("too-many-active-versions", rules(report))

    def test_zero_active_versions_inconsistent(self):
        secret = make_secret("a", active_version_count=0)
        self.assertIn("version-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))


class ExpiryTests(unittest.TestCase):
    def test_expired_prod_high_is_integrity(self):
        secret = make_secret("a", expires_at="2026-12-01")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "secret-expired")
        self.assertTrue(found and found[0]["integrity"])

    def test_expired_dev_low_not_integrity(self):
        secret = make_secret("a", sensitivity="low", environment="dev",
                             expires_at="2026-12-01",
                             rotation_interval_days=180,
                             last_rotated_at="2026-10-01T09:00:00Z",
                             declared_next_rotation_due="2027-03-30",
                             consumers=[{"service_id": "staging-worker",
                                         "access_level": "read",
                                         "principal_type": "machine"}])
        # staging consumer of dev secret also flags shared-env; expiry only
        found = findings(run(make_export([secret, make_secret("b")])),
                         "secret-expired")
        self.assertTrue(found and not found[0]["integrity"])

    def test_expiry_today_date_only_not_expired(self):
        secret = make_secret("a", expires_at="2026-12-20")
        report = run(make_export([secret, make_secret("b")]))
        self.assertNotIn("secret-expired", rules(report))
        self.assertIn("secret-expiring-soon", rules(report))

    def test_expiry_yesterday_expired(self):
        secret = make_secret("a", expires_at="2026-12-19")
        self.assertIn("secret-expired",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_expiry_exact_instant_expired(self):
        secret = make_secret("a", expires_at="2026-12-20T12:00:00Z")
        self.assertIn("secret-expired",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_expiring_soon_critical_prod_error(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             expires_at="2027-01-05")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "secret-expiring-soon")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_missing_expiry_private_key_high_error(self):
        secret = make_secret("a", kind="private_key", expires_at=None)
        found = findings(run(make_export([secret, make_secret("b")])),
                         "missing-expiry")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_missing_expiry_api_key_high_prod_warns(self):
        secret = make_secret("a", expires_at=None)
        found = findings(run(make_export([secret, make_secret("b")])),
                         "missing-expiry")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_missing_expiry_low_dev_silent(self):
        secret = make_secret("a", sensitivity="low", environment="staging",
                             expires_at=None, rotation_interval_days=180,
                             last_rotated_at="2026-10-01T09:00:00Z",
                             declared_next_rotation_due="2027-03-30",
                             consumers=[{"service_id": "staging-worker",
                                         "access_level": "read",
                                         "principal_type": "machine"}])
        self.assertNotIn("missing-expiry",
                         rules(run(make_export([secret, make_secret("b")]))))


class UsageTests(unittest.TestCase):
    def test_unused_beyond_window(self):
        secret = make_secret("a", usage={
            "last_used_at": "2026-08-01T09:00:00Z", "use_count_30d": 0})
        found = findings(run(make_export([secret, make_secret("b")])),
                         "unused-secret")
        self.assertTrue(found and found[0]["severity"] == "error")  # high prod

    def test_unused_exactly_at_window_passes(self):
        # high window 60d: last used exactly 60d before now
        secret = make_secret("a", usage={
            "last_used_at": "2026-10-21T12:00:00Z", "use_count_30d": 0})
        self.assertNotIn("unused-secret",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_never_used_old(self):
        secret = make_secret("a", created_at="2026-01-01T09:00:00Z",
                             usage={"last_used_at": None, "use_count_30d": 0})
        self.assertIn("never-used-secret",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_never_used_within_grace_silent(self):
        secret = make_secret("a", created_at="2026-12-10T09:00:00Z",
                             last_rotated_at="2026-12-15T09:00:00Z",
                             declared_next_rotation_due="2027-02-13",
                             usage={"last_used_at": None, "use_count_30d": 0})
        self.assertNotIn("never-used-secret",
                         rules(run(make_export([secret, make_secret("b")]))))

    def test_missing_usage_evidence_all_fails(self):
        # Zero coverage is an error, never better than partial coverage.
        secrets = [make_secret("a", usage=None), make_secret("b", usage=None)]
        report = run(make_export(secrets))
        self.assertIn("missing-usage-evidence", rules(report))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(
            findings(report, "missing-usage-evidence")[0]["severity"],
            "error")
        self.assertEqual(report["summary"]["usage_evidence"], [0, 2])
        self.assertTrue(any(s["check"] == "usage"
                            for s in report["skipped_checks"]))

    def test_partial_usage_evidence_fails(self):
        secrets = [make_secret(f"s{i}", usage=None if i else {
            "last_used_at": "2026-12-20T08:00:00Z", "use_count_30d": 5})
            for i in range(10)]
        report = run(make_export(secrets))
        self.assertIn("partial-usage-evidence", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_usage_inconsistency_count_without_last_used(self):
        secret = make_secret("a", usage={"last_used_at": None,
                                         "use_count_30d": 5})
        self.assertIn("usage-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_usage_inconsistency_zero_count_recent_use(self):
        secret = make_secret("a", usage={
            "last_used_at": "2026-12-19T09:00:00Z", "use_count_30d": 0})
        self.assertIn("usage-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_last_used_future(self):
        secret = make_secret("a", usage={
            "last_used_at": "2027-01-01T09:00:00Z", "use_count_30d": 5})
        self.assertIn("timestamp-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_used_after_revocation_integrity(self):
        secret = make_secret("a", status="revoked",
                             revoked_at="2026-11-01T09:00:00Z", consumers=[],
                             active_version_count=0,
                             usage={"last_used_at": "2026-12-01T09:00:00Z",
                                    "use_count_30d": 3})
        found = findings(run(make_export([secret, make_secret("b")])),
                         "used-after-revocation")
        self.assertTrue(found and found[0]["integrity"])


class OwnerStorageAccessTests(unittest.TestCase):
    def test_team_owner_high_error(self):
        secret = make_secret("a", owner="platform team")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "owner-not-named")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_placeholder_owner_medium_warns(self):
        secret = make_secret("a", sensitivity="medium", owner="TBD",
                             rotation_interval_days=90,
                             last_rotated_at="2026-11-20T09:00:00Z",
                             declared_next_rotation_due="2027-02-18")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "owner-not-named")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_email_owner_not_named(self):
        secret = make_secret("a", owner="dana@example.com")
        self.assertIn("owner-not-named",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_single_name_owner_not_named(self):
        secret = make_secret("a", owner="Dana")
        self.assertIn("owner-not-named",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_repo_storage_integrity(self):
        secret = make_secret("a", storage_class="repo")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "exposed-storage")
        self.assertTrue(found and found[0]["integrity"])

    def test_chat_storage_integrity(self):
        secret = make_secret("a", storage_class="chat")
        self.assertIn("exposed-storage",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_spreadsheet_storage_error(self):
        secret = make_secret("a", storage_class="spreadsheet")
        self.assertIn("weak-storage",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_env_file_high_prod_error(self):
        secret = make_secret("a", storage_class="env_file")
        found = findings(run(make_export([secret, make_secret("b")])),
                         "env-file-storage")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_env_file_low_dev_warns(self):
        secret = make_secret("a", sensitivity="low", environment="staging",
                             storage_class="env_file",
                             rotation_interval_days=180,
                             last_rotated_at="2026-10-01T09:00:00Z",
                             declared_next_rotation_due="2027-03-30",
                             consumers=[{"service_id": "staging-worker",
                                         "access_level": "read",
                                         "principal_type": "machine"}])
        found = findings(run(make_export([secret, make_secret("b")])),
                         "env-file-storage")
        self.assertTrue(found and found[0]["severity"] == "warning")

    def test_not_encrypted_prod_error(self):
        secret = make_secret("a", encrypted_at_rest=False)
        found = findings(run(make_export([secret, make_secret("b")])),
                         "not-encrypted-at-rest")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_no_access_logging_high_prod_error(self):
        secret = make_secret("a", access_logging=False)
        found = findings(run(make_export([secret, make_secret("b")])),
                         "no-access-logging")
        self.assertTrue(found and found[0]["severity"] == "error")

    def test_human_without_mfa(self):
        secret = make_secret("a", principal_type="human", human_access={
            "mfa_enabled": False, "approval_required": True,
            "max_session_hours": 4})
        self.assertIn("human-access-unprotected",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_human_without_approval_critical(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             principal_type="mixed", human_access={
                                 "mfa_enabled": True,
                                 "approval_required": False,
                                 "max_session_hours": 2})
        self.assertIn("human-access-unprotected",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_human_principal_no_controls_exported(self):
        secret = make_secret("a", principal_type="human", human_access=None)
        self.assertIn("human-access-unprotected",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_machine_with_human_access_inconsistent(self):
        secret = make_secret("a", human_access={
            "mfa_enabled": True, "approval_required": True,
            "max_session_hours": 4})
        self.assertIn("principal-inconsistency",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_human_session_too_long(self):
        secret = make_secret("a", principal_type="human", human_access={
            "mfa_enabled": True, "approval_required": True,
            "max_session_hours": 48})
        self.assertIn("human-session-too-long",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_password_kind_machine_principal(self):
        secret = make_secret("a", kind="password")
        self.assertIn("kind-mismatch",
                      rules(run(make_export([secret, make_secret("b")]))))


class BlastRadiusTests(unittest.TestCase):
    def _consumers(self, n):
        return [{"service_id": f"svc-{i}", "access_level": "read",
                 "principal_type": "machine"} for i in range(n)]

    def _export_with_services(self, secret, n):
        export = make_export([secret, make_secret("b")])
        export["services"] += [{"service_id": f"svc-{i}",
                                "environment": "prod"} for i in range(n)]
        return export

    def test_too_many_consumers_critical(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             consumers=self._consumers(4))
        report = run(self._export_with_services(secret, 4))
        self.assertIn("too-many-consumers", rules(report))

    def test_consumers_exactly_at_max_passes(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             consumers=self._consumers(3))
        report = run(self._export_with_services(secret, 3))
        self.assertNotIn("too-many-consumers", rules(report))

    def test_missing_consumer_evidence(self):
        secrets = [make_secret("a", consumers=[]),
                   make_secret("b", consumers=[])]
        report = run(make_export(secrets))
        self.assertIn("missing-consumer-evidence", rules(report))

    def test_partial_consumer_evidence_fails(self):
        secrets = [make_secret(f"s{i}", consumers=[] if i else None)
                   for i in range(10)]
        secrets[0] = make_secret("s0")
        self.assertIn("partial-consumer-evidence",
                      rules(run(make_export(secrets))))

    def test_privileged_scope_low_tier(self):
        secret = make_secret("a", sensitivity="low", scopes=["admin"],
                             rotation_interval_days=180,
                             last_rotated_at="2026-10-01T09:00:00Z",
                             declared_next_rotation_due="2027-03-30")
        self.assertIn("scope-tier-mismatch",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_privileged_scope_shared_consumers(self):
        secret = make_secret("a", scopes=["payment"], consumers=[
            {"service_id": "billing-api", "access_level": "write",
             "principal_type": "machine"},
            {"service_id": "svc-x", "access_level": "write",
             "principal_type": "machine"}])
        export = make_export([secret, make_secret("b")])
        export["services"].append({"service_id": "svc-x",
                                   "environment": "prod"})
        self.assertIn("privileged-scope", rules(run(export)))

    def test_multiple_admin_consumers_critical(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09",
                             consumers=[
                                 {"service_id": "billing-api",
                                  "access_level": "admin",
                                  "principal_type": "machine"},
                                 {"service_id": "svc-x",
                                  "access_level": "admin",
                                  "principal_type": "machine"}])
        export = make_export([secret, make_secret("b")])
        export["services"].append({"service_id": "svc-x",
                                   "environment": "prod"})
        self.assertIn("privileged-scope", rules(run(export)))

    def test_shared_environment_value(self):
        secret = make_secret("a", environment="shared")
        self.assertIn("shared-environment",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_prod_secret_nonprod_consumer(self):
        secret = make_secret("a", consumers=[{
            "service_id": "staging-worker", "access_level": "read",
            "principal_type": "machine"}])
        self.assertIn("shared-environment",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_nonprod_secret_prod_consumer(self):
        secret = make_secret("a", environment="staging")
        self.assertIn("shared-environment",
                      rules(run(make_export([secret, make_secret("b")]))))

    def test_reused_fingerprint_integrity(self):
        fp = "sha256:" + "ab" * 16
        secrets = [make_secret("a", fingerprint_ref=fp),
                   make_secret("b", fingerprint_ref=fp)]
        found = findings(run(make_export(secrets)), "reused-secret-value")
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f["integrity"] for f in found))

    def test_reused_fingerprint_across_envs_shared(self):
        fp = "sha256:" + "cd" * 16
        secrets = [make_secret("a", fingerprint_ref=fp),
                   make_secret("b", fingerprint_ref=fp,
                               environment="staging",
                               consumers=[{"service_id": "staging-worker",
                                           "access_level": "read",
                                           "principal_type": "machine"}])]
        report = run(make_export(secrets))
        self.assertIn("shared-environment", rules(report))

    def test_reused_fingerprint_case_insensitive(self):
        secrets = [make_secret("a", fingerprint_ref="sha256:" + "AB" * 16),
                   make_secret("b", fingerprint_ref="sha256:" + "ab" * 16)]
        self.assertIn("reused-secret-value", rules(run(make_export(secrets))))

    def test_missing_fingerprint_evidence(self):
        secrets = [make_secret("a", fingerprint_ref=None),
                   make_secret("b", fingerprint_ref=None)]
        self.assertIn("missing-fingerprint-evidence",
                      rules(run(make_export(secrets))))

    def test_partial_fingerprint_evidence_fails(self):
        secrets = [make_secret(f"s{i}",
                               fingerprint_ref=None if i else "sha256:" + "ef" * 16)
                   for i in range(10)]
        self.assertIn("partial-fingerprint-evidence",
                      rules(run(make_export(secrets))))


class BreakGlassTests(unittest.TestCase):
    def _bg(self, **bg_overrides):
        bg = {"sealed": True, "alarm_enabled": True,
              "approval_required": True,
              "last_tested_at": "2026-11-20T09:00:00Z"}
        bg.update(bg_overrides)
        return make_secret(
            "bg", kind="password", sensitivity="critical",
            principal_type="human", consumers=[], usage=None,
            rotation_interval_days=30,
            last_rotated_at="2026-12-10T09:00:00Z",
            declared_next_rotation_due="2027-01-09",
            human_access={"mfa_enabled": True, "approval_required": True,
                          "max_session_hours": 2},
            break_glass=bg)

    def test_healthy_break_glass_passes(self):
        report = run(make_export([self._bg(), make_secret("b")]))
        self.assertEqual(report["verdict"], "PASS")

    def test_unsealed(self):
        self.assertIn("break-glass-unsealed",
                      rules(run(make_export([self._bg(sealed=False),
                                             make_secret("b")]))))

    def test_no_alarm(self):
        self.assertIn("break-glass-no-alarm",
                      rules(run(make_export([self._bg(alarm_enabled=False),
                                             make_secret("b")]))))

    def test_no_approval(self):
        self.assertIn("break-glass-no-approval",
                      rules(run(make_export(
                          [self._bg(approval_required=False),
                           make_secret("b")]))))

    def test_never_tested(self):
        self.assertIn("break-glass-untested",
                      rules(run(make_export(
                          [self._bg(last_tested_at=None),
                           make_secret("b")]))))

    def test_tested_exactly_at_cadence_passes(self):
        # 90d before 2026-12-20T12:00 is 2026-09-21T12:00
        report = run(make_export(
            [self._bg(last_tested_at="2026-09-21T12:00:00Z"),
             make_secret("b")]))
        self.assertNotIn("break-glass-untested", rules(report))

    def test_tested_past_cadence(self):
        self.assertIn("break-glass-untested",
                      rules(run(make_export(
                          [self._bg(last_tested_at="2026-09-01T09:00:00Z"),
                           make_secret("b")]))))

    def test_break_glass_exempt_from_usage_consumer_evidence(self):
        report = run(make_export([self._bg(), make_secret("b")]))
        self.assertEqual(report["summary"]["usage_evidence"], [1, 1])
        self.assertEqual(report["summary"]["consumer_evidence"], [1, 1])


class DeclaredSummaryTests(unittest.TestCase):
    def test_total_mismatch_integrity(self):
        export = make_export()
        export["declared_summary"]["total_secrets"] = 99
        found = findings(run(export), "declared-summary-mismatch")
        self.assertTrue(found and found[0]["integrity"])

    def test_overdue_mismatch(self):
        secret = make_secret("a", last_rotated_at="2026-08-01T09:00:00Z",
                             declared_next_rotation_due="2026-09-30")
        export = make_export([secret, make_secret("b")])
        self.assertIn("declared-summary-mismatch", rules(run(export)))

    def test_by_tier_mismatch(self):
        export = make_export()
        export["declared_summary"]["by_tier"] = {"high": 5}
        self.assertIn("declared-summary-mismatch", rules(run(export)))

    def test_by_environment_match_passes(self):
        export = make_export()
        export["declared_summary"]["by_environment"] = {"prod": 2}
        self.assertEqual(run(export)["verdict"], "PASS")

    def test_declared_unknown_key(self):
        export = make_export()
        export["declared_summary"]["healthy_count"] = 2
        self.assertIn("schema-validation", rules(run(export)))

    def test_declared_bool_rejected(self):
        export = make_export()
        export["declared_summary"]["total_secrets"] = True
        self.assertIn("schema-validation", rules(run(export)))


def waiver(**overrides):
    w = {"rule": "rotation-overdue", "secret_id": "alpha-key",
         "approver": "Noam Cohen",
         "reason": "Vendor maintenance window booked; rotation scheduled "
                   "with the platform team next week.",
         "approved_at": "2026-12-15T09:00:00Z",
         "expires_at": "2027-01-30T09:00:00Z"}
    w.update(overrides)
    return w


def overdue_export(waivers):
    secret = make_secret("alpha-key", created_at="2026-01-01T09:00:00Z",
                         last_rotated_at="2026-08-01T09:00:00Z",
                         declared_next_rotation_due="2026-09-30")
    export = make_export([secret, make_secret("beta-key")])
    export["declared_summary"]["overdue_count"] = 1
    export["policy"] = {"waivers": waivers}
    return export


class WaiverTests(unittest.TestCase):
    def test_valid_waiver_pass_with_waivers(self):
        report = run(overdue_export([waiver()]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(len(report["waivers_applied"]), 1)

    def test_waived_never_clean_pass(self):
        report = run(overdue_export([waiver()]))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_self_approval_rejected(self):
        report = run(overdue_export([waiver(approver="Dana Levi")]))
        self.assertIn("waiver-self-approval", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_self_approval_initial_form(self):
        report = run(overdue_export([waiver(approver="D. Levi")]))
        self.assertIn("waiver-self-approval", rules(report))

    def test_self_approval_reversed_name(self):
        report = run(overdue_export([waiver(approver="Levi, Dana")]))
        self.assertIn("waiver-self-approval", rules(report))

    def test_self_approval_homoglyph(self):
        # Cyrillic 'а' in Dana
        report = run(overdue_export([waiver(approver="Dаna Levi")]))
        self.assertIn("waiver-self-approval", rules(report))

    def test_different_person_same_surname_ok(self):
        report = run(overdue_export([waiver(approver="Ruth Levi")]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_expired_waiver(self):
        report = run(overdue_export([waiver(
            approved_at="2026-09-01T09:00:00Z",
            expires_at="2026-11-01T09:00:00Z")]))
        self.assertIn("waiver-expired", rules(report))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_too_long(self):
        report = run(overdue_export([waiver(
            approved_at="2026-12-01T09:00:00Z",
            expires_at="2027-06-01T09:00:00Z")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_filler_reason_rejected(self):
        report = run(overdue_export([waiver(reason="ok")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_repetitive_reason_rejected(self):
        report = run(overdue_export([waiver(
            reason="approved approved approved approved approved approved")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_integrity_rule_unwaivable(self):
        report = run(overdue_export([waiver(rule="reused-secret-value")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_expired_prod_high_unwaivable_via_finding(self):
        secret = make_secret("alpha-key", expires_at="2026-12-01")
        export = make_export([secret, make_secret("beta-key")])
        export["declared_summary"]["expired_count"] = 1
        export["policy"] = {"waivers": [waiver(rule="secret-expired")]}
        report = run(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(findings(report, "secret-expired")[0]["integrity"])
        self.assertFalse(findings(report, "secret-expired")[0]["waived"])

    def test_unknown_rule_waiver(self):
        report = run(overdue_export([waiver(rule="no-such-rule")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_waiver_unknown_secret(self):
        report = run(overdue_export([waiver(secret_id="ghost")]))
        self.assertIn("waiver-invalid", rules(report))

    def test_unused_waiver_warns(self):
        export = make_export()
        export["policy"] = {"waivers": [waiver()]}
        report = run(export)
        self.assertIn("waiver-unused", rules(report))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_duplicate_waiver_rejected(self):
        report = run(overdue_export([waiver(), waiver()]))
        self.assertIn("waiver-invalid", rules(report))

    def test_global_waiver(self):
        report = run(overdue_export([waiver(secret_id=None)]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_global_waiver_self_approval_any_owner(self):
        report = run(overdue_export([waiver(secret_id=None,
                                            approver="Dana Levi")]))
        self.assertIn("waiver-self-approval", rules(report))

    def test_team_approver_rejected(self):
        report = run(overdue_export([waiver(approver="security team")]))
        self.assertIn("waiver-invalid", rules(report))


class PolicyTests(unittest.TestCase):
    def test_policy_weakening_clamped_and_fails(self):
        export = make_export()
        export["policy"] = {"max_rotation_days": {"critical": 365},
                            "waivers": []}
        report = run(export)
        self.assertIn("policy-hard-floor", rules(report))
        self.assertEqual(
            report["effective_policy"]["max_rotation_days"]["critical"], 90)

    def test_policy_evidence_floor_weakening(self):
        export = make_export()
        export["policy"] = {"min_usage_evidence_rate": 0.1, "waivers": []}
        report = run(export)
        self.assertIn("policy-hard-floor", rules(report))
        self.assertEqual(
            report["effective_policy"]["min_usage_evidence_rate"], 0.5)

    def test_policy_waiver_cap_weakening(self):
        export = make_export()
        export["policy"] = {"waiver_max_days": 365, "waivers": []}
        self.assertIn("policy-hard-floor", rules(run(export)))

    def test_policy_stricter_allowed(self):
        secret = make_secret("a", sensitivity="critical",
                             rotation_interval_days=30,
                             last_rotated_at="2026-12-10T09:00:00Z",
                             declared_next_rotation_due="2027-01-09")
        export = make_export([secret, make_secret("b")])
        export["policy"] = {"max_rotation_days": {"critical": 14},
                            "waivers": []}
        report = run(export)
        self.assertNotIn("policy-hard-floor", rules(report))
        self.assertIn("rotation-interval-too-long", rules(report))

    def test_unknown_policy_field(self):
        export = make_export()
        export["policy"] = {"allow_everything": True, "waivers": []}
        self.assertIn("policy-validation", rules(run(export)))

    def test_unknown_policy_tier(self):
        export = make_export()
        export["policy"] = {"max_rotation_days": {"urgent": 5}, "waivers": []}
        self.assertIn("policy-validation", rules(run(export)))

    def test_policy_wrong_type(self):
        export = make_export()
        export["policy"] = {"due_soon_warn_days": "soon", "waivers": []}
        self.assertIn("policy-validation", rules(run(export)))

    def test_policy_file_overrides_embedded(self):
        export = overdue_export([waiver()])
        report = run(export, policy_override={"waivers": []})
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("policy-file", report["policy_source"])

    def test_policy_file_partial_tier_merge(self):
        export = make_export()
        report = run(export, policy_override={
            "max_rotation_days": {"critical": 21}, "waivers": []})
        eff = report["effective_policy"]["max_rotation_days"]
        self.assertEqual(eff["critical"], 21)
        self.assertEqual(eff["high"], 90)


class FingerprintMaskingTests(unittest.TestCase):
    def test_fingerprint_reorder_insensitive(self):
        export = make_export([make_secret("a"), make_secret("b"),
                              make_secret("c")])
        reordered = copy.deepcopy(export)
        reordered["secrets"] = list(reversed(reordered["secrets"]))
        reordered["services"] = list(reversed(reordered["services"]))
        self.assertEqual(run(export)["fingerprint"],
                         run(reordered)["fingerprint"])

    def test_fingerprint_changes_with_content(self):
        export = make_export()
        changed = copy.deepcopy(export)
        changed["secrets"][0]["owner"] = "Noam Cohen"
        self.assertNotEqual(run(export)["fingerprint"],
                            run(changed)["fingerprint"])

    def test_fingerprint_changes_with_attempted_policy(self):
        export = make_export()
        weakened = copy.deepcopy(export)
        weakened["policy"] = {"max_rotation_days": {"critical": 365},
                              "waivers": []}
        self.assertNotEqual(run(export)["fingerprint"],
                            run(weakened)["fingerprint"])

    def test_fingerprint_waiver_order_insensitive(self):
        export = overdue_export([waiver(),
                                 waiver(rule="rotation-due-soon")])
        reordered = copy.deepcopy(export)
        reordered["policy"]["waivers"] = list(
            reversed(reordered["policy"]["waivers"]))
        a = run(export)["fingerprint"]
        b = run(reordered)["fingerprint"]
        self.assertEqual(a, b)

    def test_masked_hides_ids_owners_services(self):
        secret = make_secret("payments.prod.key", owner="Dana Levi")
        export = make_export([secret, make_secret("b")])
        export["declared_summary"]["overdue_count"] = 5  # force findings
        report = run(export, masked=True)
        blob = json.dumps(report)
        for token in ("payments.prod.key", "Dana Levi", "billing-api",
                      "vault-exporter"):
            self.assertNotIn(token, blob)
        self.assertTrue(report["fingerprint"].startswith("masked-"))
        self.assertEqual(report["summary"]["by_environment"]["prod"], 2)

    def test_masked_unknown_field_name_hidden(self):
        export = make_export()
        export["policy"] = {"secret_backdoor_flag": True, "waivers": []}
        report = run(export, masked=True)
        self.assertNotIn("secret_backdoor_flag", json.dumps(report))

    def test_masked_structural_word_id(self):
        secret = make_secret("prod", last_rotated_at="2026-08-01T09:00:00Z",
                             declared_next_rotation_due="2026-09-30")
        export = make_export([secret, make_secret("b")])
        export["declared_summary"]["overdue_count"] = 1
        report = run(export, masked=True)
        subjects = [f["subject"] for f in report["findings"]]
        self.assertNotIn("prod", subjects)
        self.assertEqual(report["summary"]["by_environment"]["prod"], 2)

    def test_masked_fingerprint_ref_hidden(self):
        fp = "sha256:" + "ab" * 16
        secrets = [make_secret("a", fingerprint_ref=fp),
                   make_secret("b", fingerprint_ref=fp)]
        report = run(make_export(secrets), masked=True)
        self.assertNotIn("abababab", json.dumps(report))

    def test_unmasked_shows_subject(self):
        report = run(overdue_export([]))
        self.assertIn("alpha-key", json.dumps(report))


class HostileInputTests(unittest.TestCase):
    def load(self, text):
        return sg.load_json_bytes(text.encode(), "export")

    def test_duplicate_json_keys(self):
        with self.assertRaises(sg.InputError):
            self.load('{"a": 1, "a": 2}')

    def test_nan_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load('{"a": NaN}')

    def test_infinity_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load('{"a": 1e999}')

    def test_huge_int_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load('{"a": ' + "9" * 5000 + "}")

    def test_deep_nesting_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load("[" * 200 + "]" * 200)

    def test_lone_surrogate_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load('{"a": "\\ud800"}')

    def test_invalid_utf8_rejected(self):
        with self.assertRaises(sg.InputError):
            sg.load_json_bytes(b'{"a": "\xff"}', "export")

    def test_oversize_rejected(self):
        with self.assertRaises(sg.InputError):
            sg.load_json_bytes(b" " * (sg.MAX_INPUT_BYTES + 1), "export")

    def test_invalid_json_rejected(self):
        with self.assertRaises(sg.InputError):
            self.load("{not json")


class CliTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "secrets_guard.py"),
             *args], capture_output=True, text=True)

    def write_tmp(self, obj):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False)
        json.dump(obj, handle)
        handle.close()
        return handle.name

    def test_cli_healthy_exit_0(self):
        path = self.write_tmp(make_export())
        result = self.cli("check", path, "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verdict: PASS", result.stdout)

    def test_cli_fail_exit_1(self):
        path = self.write_tmp(overdue_export([]))
        result = self.cli("check", path, "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(result.returncode, 1)

    def test_cli_input_error_exit_2_no_traceback(self):
        path = self.write_tmp({"nope": True})
        result = self.cli("check", path)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_missing_file_exit_2(self):
        result = self.cli("check", "/nonexistent/export.json")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_naive_now_exit_2(self):
        path = self.write_tmp(make_export())
        result = self.cli("check", path, "--now", "2026-12-20T12:00:00")
        self.assertEqual(result.returncode, 2)

    def test_cli_json_format(self):
        path = self.write_tmp(make_export())
        result = self.cli("check", path, "--now", "2026-12-20T12:00:00Z",
                          "--format", "json")
        self.assertEqual(json.loads(result.stdout)["verdict"], "PASS")

    def test_cli_fingerprint(self):
        path = self.write_tmp(make_export())
        result = self.cli("fingerprint", path)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.strip().startswith("sha256:"))

    def test_cli_explain(self):
        result = self.cli("explain", "reused-secret-value")
        self.assertEqual(result.returncode, 0)
        self.assertIn("unwaivable: True", result.stdout)

    def test_cli_explain_unknown(self):
        self.assertEqual(self.cli("explain", "nope").returncode, 2)

    def test_examples_and_template(self):
        healthy = self.cli("check", str(ROOT / "examples" / "healthy.json"),
                           "--policy",
                           str(ROOT / "templates" / "policy-template.json"),
                           "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(healthy.returncode, 0, healthy.stdout)
        breaking = self.cli("check", str(ROOT / "examples" / "breaking.json"),
                            "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(breaking.returncode, 1)
        self.assertIn("verdict: FAIL", breaking.stdout)
        self.assertNotIn("REDACTED-EXAMPLE", breaking.stdout)
        template = self.cli(
            "check", str(ROOT / "templates" / "export-template.json"),
            "--policy", str(ROOT / "templates" / "policy-template.json"),
            "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(template.returncode, 0, template.stdout)


class ReviewFixRegressionTests(unittest.TestCase):
    """Round-1 independent-review findings (v1.1.0)."""

    AWS = "AKIA" + "1234567890ABCDEF"
    GHP = "ghp_" + "A" * 36

    def blob(self, report):
        return (json.dumps(report) + sg.render_text(report)
                + sg.render_md(report))

    # 1. Credential-shaped ids/source must never be printed.
    def test_credential_secret_id_and_source_never_printed(self):
        export = make_export(
            [make_secret(self.AWS), make_secret("beta-key")],
            source_system=self.GHP)
        for masked in (False, True):
            report = run(export, masked=masked)
            self.assertEqual(report["verdict"], "FAIL")
            self.assertIn("secret-value-pattern", rules(report))
            self.assertNotIn(self.AWS, self.blob(report))
            self.assertNotIn(self.GHP, self.blob(report))
            subjects = [f["subject"] for f in report["findings"]]
            self.assertIn(sg.REDACTED, subjects)

    def test_credential_service_id_never_printed(self):
        export = make_export()
        export["services"][0]["service_id"] = self.AWS
        for secret in export["secrets"]:
            secret["consumers"][0]["service_id"] = self.AWS
        report = run(export)
        self.assertIn("secret-value-pattern", rules(report))
        self.assertNotIn(self.AWS, self.blob(report))

    def test_explain_credential_rule_arg_not_echoed(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "secrets_guard.py"),
             "explain", self.AWS], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(self.AWS, result.stdout + result.stderr)

    # 2. Credential/value-like key NAMES are unwaivable integrity.
    def test_credential_key_name_integrity_not_schema(self):
        export = make_export()
        export["secrets"][0][self.AWS] = "anything"
        report = run(export)
        found = findings(report, "secret-value-pattern")
        self.assertTrue(found and all(f["integrity"] for f in found))
        self.assertNotIn("schema-validation", rules(report))
        self.assertNotIn(self.AWS, self.blob(report))

    def test_value_key_variants_normalized(self):
        for key in ("secret-value", "secretValue", "apiKey", "api-key",
                    "passwd", "passWord", "my_api_key", "clientSecret",
                    "prod_password", "bearerToken"):
            export = make_export()
            export["secrets"][0][key] = "hunter2"
            report = run(export)
            found = findings(report, "secret-value-in-export")
            self.assertTrue(found, key)
            self.assertTrue(all(f["integrity"] for f in found), key)
            self.assertNotIn("schema-validation", rules(report), key)
            self.assertNotIn("hunter2", self.blob(report), key)

    def test_metadata_keys_are_not_value_keys(self):
        # api_key_id / password_hash are metadata: unknown-field schema
        # failure, not a value-in-export integrity claim.
        for key in ("api_key_id", "password_hash", "password_policy"):
            export = make_export()
            export["secrets"][0][key] = "metadata"
            report = run(export)
            self.assertNotIn("secret-value-in-export", rules(report), key)
            self.assertIn("schema-validation", rules(report), key)

    def test_credential_key_in_policy_file_integrity(self):
        report = run(make_export(), policy_override={
            self.AWS: 1, "secret-value": "x", "waivers": []})
        self.assertIn("secret-value-pattern", rules(report))
        self.assertIn("secret-value-in-export", rules(report))
        self.assertNotIn(self.AWS, self.blob(report))

    # 3. Fingerprint prefix/truncation reuse.
    def test_fingerprint_truncated_copy_is_reuse(self):
        full = "sha256:" + "ab" * 32
        truncated = "sha256:" + "ab" * 8  # first 16 hex of full
        report = run(make_export([
            make_secret("a", fingerprint_ref=full),
            make_secret("b", fingerprint_ref=truncated)]))
        found = findings(report, "reused-secret-value")
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f["integrity"] for f in found))
        self.assertEqual(report["verdict"], "FAIL")

    def test_fingerprint_padded_copy_is_reuse(self):
        short = "sha256:" + "cd" * 8
        report = run(make_export([
            make_secret("a", fingerprint_ref=short),
            make_secret("b", fingerprint_ref=short + "00")]))
        self.assertIn("reused-secret-value", rules(report))

    def test_fingerprint_prefix_case_insensitive(self):
        report = run(make_export([
            make_secret("a", fingerprint_ref="sha256:" + "AB" * 8),
            make_secret("b", fingerprint_ref="sha256:" + "ab" * 32)]))
        self.assertIn("reused-secret-value", rules(report))

    def test_distinct_same_length_fingerprints_not_reuse(self):
        report = run(make_export([
            make_secret("a", fingerprint_ref="sha256:" + "ab" * 16),
            make_secret("b", fingerprint_ref="sha256:" + "ac" * 16)]))
        self.assertNotIn("reused-secret-value", rules(report))
        self.assertEqual(report["verdict"], "PASS")

    def test_prefix_reuse_across_envs_shared(self):
        report = run(make_export([
            make_secret("a", fingerprint_ref="sha256:" + "ef" * 8),
            make_secret("b", fingerprint_ref="sha256:" + "ef" * 16,
                        environment="staging",
                        consumers=[{"service_id": "staging-worker",
                                    "access_level": "read",
                                    "principal_type": "machine"}])]))
        self.assertIn("reused-secret-value", rules(report))
        self.assertIn("shared-environment", rules(report))

    # 4. JWT and Bearer shapes.
    def _jwt(self):
        import base64
        def b64(obj):
            return base64.urlsafe_b64encode(
                json.dumps(obj).encode()).decode().rstrip("=")
        return (b64({"alg": "HS256", "typ": "JWT"}) + "."
                + b64({"sub": "1234567890"}) + "."
                + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c")

    def test_jwt_detected_and_never_printed(self):
        token = self._jwt()
        export = make_export()
        export["secrets"][0]["owner"] = token
        report = run(export)
        self.assertIn("secret-value-pattern", rules(report))
        self.assertNotIn(token, self.blob(report))

    def test_jwt_shaped_non_jwt_not_flagged(self):
        self.assertFalse(sg.contains_credential(
            "eyJaaaaaaaa.bbbbbbbb.cccccccc"))

    def test_bearer_token_detected_and_never_printed(self):
        export = make_export(
            source_system="Bearer abc123def456ghi789jkl")
        report = run(export)
        self.assertIn("secret-value-pattern", rules(report))
        self.assertNotIn("abc123def456", self.blob(report))

    def test_bearer_prose_not_flagged(self):
        self.assertFalse(sg.contains_credential(
            "Bearer authentication is required for this API"))

    # 5a. Deleting all evidence fails, never better than partial.
    def test_all_evidence_deleted_fails(self):
        secrets = [make_secret(sid, usage=None, consumers=[],
                               fingerprint_ref=None)
                   for sid in ("a", "b")]
        report = run(make_export(secrets))
        self.assertEqual(report["verdict"], "FAIL")
        for rule in ("missing-usage-evidence",
                     "missing-consumer-evidence",
                     "missing-fingerprint-evidence"):
            found = findings(report, rule)
            self.assertTrue(found, rule)
            self.assertEqual(found[0]["severity"], "error", rule)

    def test_all_evidence_deleted_low_dev_still_fails(self):
        secrets = [make_secret(sid, usage=None, consumers=[],
                               fingerprint_ref=None, sensitivity="low",
                               environment="dev",
                               rotation_interval_days=365)
                   for sid in ("a", "b")]
        report = run(make_export(secrets))
        self.assertEqual(report["verdict"], "FAIL")

    def test_some_evidence_above_floor_still_warns(self):
        secrets = [make_secret(f"s{i}") for i in range(10)]
        secrets[0] = make_secret("s0", usage=None)
        report = run(make_export(secrets))
        found = findings(report, "missing-usage-evidence")
        self.assertTrue(found)
        self.assertEqual(found[0]["severity"], "warning")

    # 5b. Machinery rules are non-waivable.
    def _waive_globally(self, export, rule):
        policy = dict(export.get("policy") or {})
        policy["waivers"] = [waiver(rule=rule, secret_id=None)]
        export["policy"] = policy
        return run(export)

    def test_global_waiver_cannot_waive_stale_export(self):
        export = make_export(generated_at="2026-12-01T10:00:00Z")
        report = self._waive_globally(export, "stale-export")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("waiver-invalid", rules(report))
        self.assertFalse(any(f["waived"] for f in report["findings"]))

    def test_global_waiver_cannot_waive_empty_export(self):
        export = make_export([])
        report = self._waive_globally(export, "empty-export")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("waiver-invalid", rules(report))
        self.assertFalse(any(f["waived"] for f in report["findings"]))

    def test_global_waiver_cannot_waive_schema_validation(self):
        export = make_export()
        export["bogus_field"] = 1
        report = self._waive_globally(export, "schema-validation")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("waiver-invalid", rules(report))
        self.assertFalse(any(f["waived"] for f in report["findings"]))

    def test_global_waiver_cannot_waive_policy_hard_floor(self):
        export = make_export()
        export["policy"] = {"max_rotation_days": {"critical": 365}}
        report = self._waive_globally(export, "policy-hard-floor")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("waiver-invalid", rules(report))
        self.assertFalse(any(f["waived"] for f in report["findings"]))

    def test_non_waivable_set_covers_machinery(self):
        for rule in ("stale-export", "empty-export", "schema-validation",
                     "policy-hard-floor", "future-export",
                     "policy-validation"):
            self.assertIn(rule, sg.NON_WAIVABLE_RULES)

    # Minors.
    def test_owner_with_digits_not_named(self):
        self.assertFalse(sg.owner_is_named("Dana123 Levi"))
        report = run(make_export([
            make_secret("a", owner="Dana123 Levi"), make_secret("b")]))
        self.assertIn("owner-not-named", rules(report))

    def test_declared_due_null_warns_and_skips(self):
        report = run(make_export([
            make_secret("a", declared_next_rotation_due=None),
            make_secret("b")]))
        found = findings(report, "missing-declared-due")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "warning")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertTrue(any(s["check"] == "declared-due"
                            for s in report["skipped_checks"]))

    def test_declared_due_absent_warns(self):
        export = make_export()
        del export["secrets"][0]["declared_next_rotation_due"]
        report = run(export)
        self.assertIn("missing-declared-due", rules(report))


class ReviewFixRound2RegressionTests(unittest.TestCase):
    """Round-2 independent-review findings (v1.2.0)."""

    def blob(self, report):
        return (json.dumps(report) + sg.render_text(report)
                + sg.render_md(report))

    def assert_integrity_not_printed(self, report, *fragments):
        self.assertEqual(report["verdict"], "FAIL")
        found = findings(report, "secret-value-pattern")
        self.assertTrue(found)
        self.assertTrue(all(f["integrity"] for f in found))
        blob = self.blob(report)
        for fragment in fragments:
            self.assertNotIn(fragment, blob)

    # M1a. Bearer alpha-only token (length + case mix, no digit/punct).
    def test_bearer_alpha_only_40_char_token_detected(self):
        token = "AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMn"
        self.assertEqual(len(token), 40)
        self.assertTrue(token.isalpha())
        for masked in (False, True):
            export = make_export(source_system=f"Bearer {token}")
            self.assert_integrity_not_printed(
                run(export, masked=masked), token)
        export = make_export()
        export["secrets"][0]["owner"] = f"Bearer {token}"
        self.assert_integrity_not_printed(run(export), token)

    def test_bearer_and_basic_prose_not_flagged(self):
        for prose in ("Bearer authentication is required for this API",
                      "Bearer Authentication is required",
                      "Basic authentication is required",
                      "basic authentication scheme"):
            self.assertFalse(sg.contains_credential(prose), prose)
            report = run(make_export(source_system=prose))
            self.assertEqual(report["verdict"], "PASS", prose)

    # M1b. JWT padding and alg=none empty/short signature.
    def _jwt2(self, header, payload, signature, pad=False):
        import base64
        def b64(obj):
            text = base64.urlsafe_b64encode(
                json.dumps(obj).encode()).decode()
            return text if pad else text.rstrip("=")
        return f"{b64(header)}.{b64(payload)}.{signature}"

    def test_jwt_padded_segments_detected(self):
        token = self._jwt2({"alg": "HS256", "typ": "JWT"},
                           {"sub": "12345"}, "c2ln", pad=True)
        self.assertIn("=.", token)  # padded header/payload segments
        export = make_export()
        export["secrets"][0]["owner"] = token
        self.assert_integrity_not_printed(run(export), token)

    def test_jwt_alg_none_empty_signature_detected(self):
        for pad in (False, True):
            token = self._jwt2({"alg": "none", "typ": "JWT"},
                               {"sub": "12345"}, "", pad=pad)
            self.assertTrue(token.endswith("."))
            export = make_export(source_system=token)
            self.assert_integrity_not_printed(run(export), token)

    def test_jwt_short_signature_detected(self):
        token = self._jwt2({"alg": "HS256"}, {"sub": "1"}, "ab")
        self.assertTrue(sg.contains_credential(token))

    # M2. New credential patterns: integrity + never printed, in every
    # placement (value/owner, key name, source_system, waiver text)
    # and every format, masked or not.
    def _samples(self):
        import base64
        basic = "Basic " + base64.b64encode(
            b"alice:s3cret-pass").decode()
        azure_key = "Ab1+/" * 17 + "=="
        return [
            ("basic", basic, [basic.split(" ", 1)[1]]),
            ("stripe-sk-live", "sk_live_" + "A1" * 12, []),
            ("stripe-rk-live", "rk_live_" + "B2" * 12, []),
            ("stripe-sk-test", "sk_test_" + "C3" * 12, []),
            ("stripe-rk-test", "rk_test_" + "D4" * 12, []),
            ("stripe-whsec", "whsec_" + "E5" * 16, []),
            ("github-pat", "github_pat_" + "Ab1_" * 15, []),
            ("gitlab-pat", "glpat-" + "Ab1-_" * 5, []),
            ("slack-webhook",
             "https://hooks.slack.com/services/T0123ABCDEF/"
             "B0123ABCDEF/abcdefghijklmnopqrstuvwx",
             ["T0123ABCDEF", "B0123ABCDEF",
              "abcdefghijklmnopqrstuvwx", "hooks.slack.com"]),
            ("pgp-private-key-block",
             "-----BEGIN PGP PRIVATE KEY BLOCK-----", []),
            ("azure-connection-string",
             "DefaultEndpointsProtocol=https;AccountName=contosoacct;"
             f"AccountKey={azure_key};"
             "EndpointSuffix=core.windows.net",
             ["contosoacct", "core.windows.net", azure_key,
              "DefaultEndpointsProtocol"]),
            ("azure-account-key", f"AccountKey={azure_key}", [azure_key]),
        ]

    def test_new_patterns_never_printed_any_placement(self):
        for name, credential, fragments in self._samples():
            fragments = [credential] + fragments
            with self.subTest(pattern=name, placement="owner"):
                for masked in (False, True):
                    export = make_export()
                    export["secrets"][0]["owner"] = credential
                    self.assert_integrity_not_printed(
                        run(export, masked=masked), *fragments)
            with self.subTest(pattern=name, placement="key-name"):
                export = make_export()
                export["secrets"][0][credential] = "anything"
                report = run(export)
                self.assert_integrity_not_printed(report, *fragments)
                self.assertNotIn("schema-validation", rules(report))
            with self.subTest(pattern=name, placement="source-system"):
                export = make_export(source_system=credential)
                self.assert_integrity_not_printed(
                    run(export, masked=True), *fragments)
            with self.subTest(pattern=name, placement="waiver-reason"):
                export = make_export()
                export["policy"] = {"waivers": [waiver(
                    rule="rotation-overdue", secret_id="alpha-key",
                    reason=("Approved for the vendor maintenance window "
                            f"using {credential} until rotation lands "
                            "next week."))]}
                self.assert_integrity_not_printed(run(export), *fragments)
            with self.subTest(pattern=name, placement="waiver-approver"):
                export = make_export()
                export["policy"] = {"waivers": [waiver(
                    rule="rotation-overdue", secret_id="alpha-key",
                    approver=credential)]}
                self.assert_integrity_not_printed(run(export), *fragments)

    def test_distinctive_prefix_short_forms_detected(self):
        self.assertTrue(sg.contains_credential(
            "hooks.slack.com/services/T123/B456/abcdefghij"))
        self.assertTrue(sg.contains_credential("AccountKey=abc123"))
        self.assertFalse(sg.contains_credential(
            "hooks.slack.com/services"))

    def test_stripe_publishable_key_not_flagged(self):
        # pk_* is publishable by design, not a secret.
        self.assertFalse(sg.contains_credential("pk_live_" + "A1" * 12))

    # Minors: value-like key names.
    def test_more_value_key_names(self):
        for key in ("session_key", "encryption_key", "signing_key",
                    "key_material", "raw_value", "my_session_key",
                    "prod_signing_key", "keyMaterial", "rawValue",
                    "signingKey", "account_key", "shared_access_key"):
            export = make_export()
            export["secrets"][0][key] = "hunter2"
            report = run(export)
            found = findings(report, "secret-value-in-export")
            self.assertTrue(found, key)
            self.assertTrue(all(f["integrity"] for f in found), key)
            self.assertNotIn("schema-validation", rules(report), key)
            self.assertNotIn("hunter2", self.blob(report), key)

    def test_password_last_changed_is_metadata_not_value(self):
        for key in ("password_last_changed", "password_last_changed_at",
                    "session_key_id"):
            self.assertFalse(sg.is_value_key(key), key)
            export = make_export()
            export["secrets"][0][key] = "2026-12-01"
            report = run(export)
            self.assertNotIn("secret-value-in-export", rules(report), key)
            self.assertIn("schema-validation", rules(report), key)

    # Minor: DSN redaction leaves no host/path visible.
    def test_dsn_redacted_wholesale(self):
        dsn = ("postgres://svc_user:s3cret-pass@db.internal.example:5432"
               "/prod_billing?sslmode=require")
        for masked in (False, True):
            export = make_export(source_system=dsn)
            self.assert_integrity_not_printed(
                run(export, masked=masked), dsn, "svc_user",
                "s3cret-pass", "db.internal.example", "prod_billing")

    # Minor: fingerprint denominator aligned with usage/consumer
    # (break-glass exempt from all three).
    def _break_glass(self, sid, **overrides):
        base = dict(
            fingerprint_ref=None, usage=None, consumers=[],
            kind="password", sensitivity="critical",
            rotation_interval_days=30,
            declared_next_rotation_due="2026-12-31",
            principal_type="human",
            human_access={"mfa_enabled": True,
                          "approval_required": True,
                          "max_session_hours": 2},
            break_glass={"sealed": True, "alarm_enabled": True,
                         "approval_required": True,
                         "last_tested_at": "2026-12-01T09:00:00Z"})
        base.update(overrides)
        return make_secret(sid, **base)

    def test_break_glass_exempt_from_fingerprint_denominator(self):
        report = run(make_export([
            make_secret("a"), make_secret("b"),
            self._break_glass("break-glass-root")]))
        summary = report["summary"]
        self.assertEqual(summary["usage_evidence"], [2, 2])
        self.assertEqual(summary["consumer_evidence"], [2, 2])
        self.assertEqual(summary["fingerprint_evidence"], [2, 2])
        self.assertNotIn("missing-fingerprint-evidence", rules(report))
        self.assertNotIn("partial-fingerprint-evidence", rules(report))

    def test_non_break_glass_missing_fingerprint_still_counts(self):
        report = run(make_export([
            make_secret("a", fingerprint_ref=None), make_secret("b"),
            self._break_glass("break-glass-root")]))
        self.assertEqual(report["summary"]["fingerprint_evidence"], [1, 2])
        self.assertIn("partial-fingerprint-evidence", rules(report))

    # Evidence-rule waivability is deliberate: audited waiver only,
    # never a clean PASS.
    def test_evidence_rules_deliberately_waivable_audited_only(self):
        for rule in ("missing-usage-evidence", "partial-usage-evidence",
                     "missing-consumer-evidence",
                     "partial-consumer-evidence",
                     "missing-fingerprint-evidence",
                     "partial-fingerprint-evidence"):
            self.assertNotIn(rule, sg.NON_WAIVABLE_RULES, rule)
        # Zero usage coverage (error) waived by an independent approver.
        secrets = [make_secret(sid, usage=None) for sid in ("a", "b")]
        export = make_export(secrets)
        export["policy"] = {"waivers": [waiver(
            rule="missing-usage-evidence", secret_id=None)]}
        report = run(export)
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(len(report["waivers_applied"]), 1)
        # Partial coverage waived the same way.
        secrets = [make_secret(f"s{i}", usage=None if i < 5 else
                               {"last_used_at": "2026-12-20T08:00:00Z",
                                "use_count_30d": 10})
                   for i in range(10)]
        export = make_export(secrets)
        export["policy"] = {"waivers": [waiver(
            rule="partial-usage-evidence", secret_id=None)]}
        report = run(export)
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_version_is_1_2_1(self):
        self.assertEqual(sg.VERSION, "1.2.1")
        self.assertEqual(run(make_export())["version"], "1.2.1")

    def test_azure_connection_string_fully_scrubbed_any_order(self):
        # AccountName/EndpointSuffix topology must not survive scrubbing
        # whatever order the segments are in; surrounding prose stays.
        for conn in (
            "DefaultEndpointsProtocol=https;AccountName=contosoacct;"
            "AccountKey=abc123+/xyz==;EndpointSuffix=core.windows.net",
            "AccountKey=abc123+/xyz==;EndpointSuffix=core.windows.net;"
            "AccountName=contosoacct;DefaultEndpointsProtocol=https",
            "SharedAccessKey=abc123+/xyz==;AccountName=contosoacct",
        ):
            scrubbed = sg.scrub_credentials(f"owner is {conn} today")
            self.assertNotIn("contosoacct", scrubbed)
            self.assertNotIn("core.windows.net", scrubbed)
            self.assertNotIn("abc123", scrubbed)
            self.assertTrue(scrubbed.startswith("owner is "))
            self.assertTrue(scrubbed.endswith(" today"))


class PersonFoldingTests(unittest.TestCase):
    def test_same_person_exact(self):
        self.assertTrue(sg.same_person("Dana Levi", "dana levi"))

    def test_same_person_accents(self):
        self.assertTrue(sg.same_person("José García", "Jose Garcia"))

    def test_ann_vs_anna_distinct(self):
        self.assertFalse(sg.same_person("Ann Smith", "Anna Smith"))

    def test_initial_matches(self):
        self.assertTrue(sg.same_person("J. Smith", "John Smith"))

    def test_nickname_matches(self):
        self.assertTrue(sg.same_person("Bob Smith", "Robert Smith"))

    def test_owner_named(self):
        self.assertTrue(sg.owner_is_named("Dana Levi"))
        self.assertFalse(sg.owner_is_named("security team"))
        self.assertFalse(sg.owner_is_named("admin"))


if __name__ == "__main__":
    unittest.main()
