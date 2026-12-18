import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import watchdog  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def auto(**kw):
    base = {"name": "lead-intake", "criticality": "critical",
            "expected_interval_hours": 1,
            "last_success_at": "2026-12-18T11:30:00Z",
            "runs_24h": 24, "failures_24h": 0, "consecutive_failures": 0}
    base.update(kw)
    return base


class CheckTests(unittest.TestCase):
    def test_healthy(self):
        r = watchdog.check_automation(auto(), NOW)
        self.assertEqual(r["severity"], "ok")
        self.assertEqual(r["score"], 100)
        self.assertFalse(r["alert_client"])

    def test_no_data_is_unknown_not_healthy(self):
        r = watchdog.check_automation({"name": "x"}, NOW)
        self.assertEqual(r["severity"], "unknown")
        self.assertIsNone(r["score"])

    def test_empty_snapshot_unknown(self):
        out = watchdog.check_snapshot({"automations": []}, NOW)
        self.assertEqual(out["overall"], "unknown")

    def test_silent_failure_no_errors(self):
        r = watchdog.check_automation(
            auto(last_success_at="2026-12-18T02:00:00Z", failures_24h=0), NOW)
        self.assertEqual(r["severity"], "P1")  # critical, 10h vs hourly
        self.assertTrue(r["alert_client"])
        self.assertIn("silent_failure", [f["code"] for f in r["findings"]])

    def test_zero_runs_scheduled(self):
        r = watchdog.check_automation(
            auto(last_success_at=None, runs_24h=0), NOW)
        self.assertIn(r["severity"], ("P1", "P2"))

    def test_auth_expired_never_retry(self):
        r = watchdog.check_automation(auto(last_error_code=401), NOW)
        self.assertIn("auth_expired", [f["code"] for f in r["findings"]])
        self.assertFalse(r["safe_retry"])

    def test_repeated_failure_escalates(self):
        r = watchdog.check_automation(
            auto(consecutive_failures=3, failures_24h=3, last_error_code=503), NOW)
        self.assertEqual(r["severity"], "P1")
        self.assertFalse(r["safe_retry"])

    def test_transient_single_failure_may_retry(self):
        r = watchdog.check_automation(
            auto(consecutive_failures=1, failures_24h=1, last_error_code=503,
                 irreversible=False), NOW)
        self.assertTrue(r["safe_retry"])
        self.assertFalse(r["alert_client"])

    def test_future_timestamp_invalid(self):
        r = watchdog.check_automation(
            auto(last_success_at="2027-01-01T00:00:00Z", runs_24h=None), NOW)
        self.assertEqual(r["severity"], "unknown")
        self.assertIsNone(r["score"])

    def test_inconsistent_counts_invalid(self):
        r = watchdog.check_automation(auto(runs_24h=5, failures_24h=9), NOW)
        self.assertIn("invalid_counts", [f["code"] for f in r["findings"]])

    def test_secret_flagged_and_not_echoed(self):
        r = watchdog.check_automation(
            auto(note="Authorization: Bearer abcdefghijklmnop"), NOW)
        self.assertEqual(r["severity"], "P1")
        self.assertNotIn("abcdefghijklmnop", str(r))

    def test_connection_expiring(self):
        r = watchdog.check_automation(
            auto(connection_expires_at="2026-12-21T00:00:00Z"), NOW)
        self.assertIn("connection_expiring", [f["code"] for f in r["findings"]])

    def test_volume_drop(self):
        r = watchdog.check_automation(auto(volume_vs_baseline_pct=5), NOW)
        self.assertIn("volume_drop", [f["code"] for f in r["findings"]])

    def test_score_bounds(self):
        r = watchdog.check_automation(
            auto(last_success_at="2026-12-10T00:00:00Z", consecutive_failures=9,
                 failures_24h=24, last_error_code=401, volume_vs_baseline_pct=0), NOW)
        self.assertGreaterEqual(r["score"], 0)
        self.assertLessEqual(r["score"], 100)


class ReportTests(unittest.TestCase):
    def test_honest_report(self):
        out = watchdog.monthly_report({
            "planned_runs": 50, "succeeded_clean": 44,
            "failed_rescued": 3, "failed_impacted": 3,
            "incidents": [
                {"signature": "api_timeout", "detected_at": "2026-12-01T10:00:00Z",
                 "restored_at": "2026-12-01T10:18:00Z"},
                {"signature": "api_timeout", "detected_at": "2026-12-05T10:00:00Z",
                 "restored_at": "2026-12-05T11:14:00Z"},
            ]})
        self.assertEqual(out["effective_availability"], "47/50 = 94.0%")
        self.assertEqual(out["mttr"]["n"], 2)
        self.assertEqual(out["recurring_faults"],
                         [{"signature": "api_timeout", "occurrences": 2}])

    def test_no_incidents_mttr_undefined(self):
        out = watchdog.monthly_report({
            "planned_runs": 12, "succeeded_clean": 12,
            "failed_rescued": 0, "failed_impacted": 0, "incidents": []})
        self.assertIsNone(out["mttr"]["median_minutes"])
        self.assertEqual(out["effective_availability"], "12/12 = 100.0%")

    def test_counts_must_add_up(self):
        out = watchdog.monthly_report({
            "planned_runs": 50, "succeeded_clean": 44,
            "failed_rescued": 3, "failed_impacted": 1})
        self.assertEqual(out["status"], "invalid")

    def test_missing_counts_unknown(self):
        out = watchdog.monthly_report({"planned_runs": 50})
        self.assertEqual(out["status"], "unknown")


class CriticFixTests(unittest.TestCase):
    def test_irreversible_missing_means_no_retry(self):
        r = watchdog.check_automation(
            auto(name="send-whatsapp-to-customers", consecutive_failures=1,
                 failures_24h=1, last_error_code=503), NOW)
        self.assertFalse(r["safe_retry"])

    def test_ok_with_old_error_no_retry(self):
        r = watchdog.check_automation(
            auto(last_error_code=503, irreversible=False), NOW)
        self.assertFalse(r["safe_retry"])

    def test_secret_in_name_redacted(self):
        r = watchdog.check_automation(auto(name="x token=supersecretvalue"), NOW)
        self.assertNotIn("supersecretvalue", str(r))
        self.assertEqual(r["severity"], "P1")

    def test_secret_patterns(self):
        for bad in ("Bearer abcdefghijklmnop", "-----BEGIN PRIVATE KEY-----",
                    "https://user:pass123@host.example", "AKIAIOSFODNN7EXAMPLE"):
            r = watchdog.check_automation(auto(note=bad), NOW)
            self.assertEqual(r["severity"], "P1", bad)
            self.assertNotIn(bad.split()[-1], str(r["findings"]))

    def test_runs_alone_not_evidence(self):
        r = watchdog.check_automation({"name": "x", "runs_24h": 0}, NOW)
        self.assertEqual(r["severity"], "unknown")

    def test_unknown_not_masked_by_p3(self):
        out = watchdog.check_snapshot({"automations": [
            auto(connection_expires_at="2026-12-21T00:00:00Z"), {"name": "y"}]}, NOW)
        self.assertEqual(out["overall"], "unknown")
        self.assertEqual(out["unchecked_count"], 1)

    def test_error_code_string(self):
        r = watchdog.check_automation(auto(last_error_code="401"), NOW)
        self.assertIn("auth_expired", [f["code"] for f in r["findings"]])
        self.assertTrue(r["client_action_needed"])

    def test_monthly_negative_invalid(self):
        out = watchdog.monthly_report({"planned_runs": 10, "succeeded_clean": 15,
                                       "failed_rescued": 0, "failed_impacted": -5})
        self.assertEqual(out["status"], "invalid")

    def test_monthly_fraction_invalid(self):
        out = watchdog.monthly_report({"planned_runs": 50.5, "succeeded_clean": 50.5,
                                       "failed_rescued": 0, "failed_impacted": 0})
        self.assertEqual(out["status"], "invalid")

    def test_monthly_signature_secret_redacted(self):
        out = watchdog.monthly_report({
            "planned_runs": 2, "succeeded_clean": 0, "failed_rescued": 2,
            "failed_impacted": 0,
            "incidents": [{"signature": "token=supersecretvalue"},
                          {"signature": "token=supersecretvalue"}]})
        self.assertNotIn("supersecretvalue", str(out))


if __name__ == "__main__":
    unittest.main()
