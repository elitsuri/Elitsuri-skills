import copy
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_engine as re_  # noqa: E402

BASE = {
    "business_alias": "demo-clinic",
    "reviews": [
        {"id": "r1", "date": "2026-12-10", "rating": 5, "source": "google",
         "responded": True, "response_date": "2026-12-10", "themes": ["service"], "status": "responded"},
        {"id": "r2", "date": "2026-12-12", "rating": 1, "source": "google",
         "responded": False, "themes": ["waiting_time"], "status": "open"},
        {"id": "r3", "date": "2026-12-18", "rating": 4, "source": "facebook",
         "responded": False, "themes": ["service"], "status": "open"},
    ],
    "requests": [
        {"id": "q1", "date": "2026-12-11", "channel": "whatsapp", "consent": True, "outcome": "reviewed"},
        {"id": "q2", "date": "2026-12-11", "channel": "qr", "consent": True, "outcome": "no_response"},
    ],
}


class ReportTests(unittest.TestCase):
    def test_metrics_and_overdue_negative(self):
        out = re_.report(copy.deepcopy(BASE), date(2026, 12, 19))
        self.assertEqual(out["reviews"], 3)
        self.assertEqual(out["average_rating"], 3.33)
        self.assertEqual(out["overdue_negative_ids"], ["r2"])
        self.assertEqual(out["request_conversion_pct"], 50.0)
        self.assertTrue(out["small_sample_warning"])

    def test_future_reviews_excluded(self):
        out = re_.report(copy.deepcopy(BASE), date(2026, 12, 11))
        self.assertEqual(out["reviews"], 1)

    def test_empty_ledger(self):
        out = re_.report({"business_alias": "x", "reviews": [], "requests": []}, date(2026, 12, 19))
        self.assertIsNone(out["average_rating"])
        self.assertIsNone(out["request_conversion_pct"])


class ValidationTests(unittest.TestCase):
    def test_secret_field_rejected_without_echo(self):
        bad = copy.deepcopy(BASE)
        bad["reviews"][0]["phone"] = "050-0000000"
        with self.assertRaises(re_.LedgerError) as ctx:
            re_.validate(bad)
        self.assertNotIn("050", str(ctx.exception))

    def test_unknown_field_and_duplicate_id(self):
        bad = copy.deepcopy(BASE); bad["reviews"][0]["note"] = "x"
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)
        bad = copy.deepcopy(BASE); bad["reviews"][1]["id"] = "r1"
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)

    def test_rating_bounds_and_bool(self):
        for rating in (0, 6, True, 4.5):
            bad = copy.deepcopy(BASE); bad["reviews"][0]["rating"] = rating
            with self.assertRaises(re_.LedgerError):
                re_.validate(bad)

    def test_request_requires_consent(self):
        bad = copy.deepcopy(BASE); bad["requests"][0]["consent"] = False
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)

    def test_response_before_review_rejected(self):
        bad = copy.deepcopy(BASE); bad["reviews"][0]["response_date"] = "2026-12-09"
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)


class GateTests(unittest.TestCase):
    def test_allow_clean_request(self):
        verdict, _ = re_.check_request(True, False, False, 120, False)
        self.assertEqual(verdict, "allow")

    def test_blocks(self):
        cases = [
            (False, False, False, None, False),   # no consent
            (True, True, False, None, False),     # incentive
            (True, False, True, None, False),     # gating
            (True, False, False, 30, False),      # too soon
            (True, False, False, None, True),     # employee/family
        ]
        for args in cases:
            verdict, reasons = re_.check_request(*args)
            self.assertEqual(verdict, "block", args)
            self.assertTrue(reasons)


class ReviewFixTests(unittest.TestCase):
    def test_month_filter_and_positive_themes(self):
        out = re_.report(copy.deepcopy(BASE), date(2026, 12, 19), month="2026-12")
        self.assertEqual(out["period_month"], "2026-12")
        self.assertIn(("service", 2), out["positive_themes"])
        out = re_.report(copy.deepcopy(BASE), date(2026, 12, 19), month="2026-11")
        self.assertEqual(out["reviews"], 0)

    def test_duplicate_themes_counted_once(self):
        bad = copy.deepcopy(BASE)
        bad["reviews"][1]["themes"] = ["waiting_time"] * 3
        out = re_.report(bad, date(2026, 12, 19))
        self.assertEqual(dict(out["negative_themes"])["waiting_time"], 1)

    def test_status_consistency(self):
        bad = copy.deepcopy(BASE); bad["reviews"][1]["status"] = "responded"
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)
        bad = copy.deepcopy(BASE); del bad["reviews"][0]["response_date"]
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)

    def test_qr_needs_no_consent_but_direct_does(self):
        ok = copy.deepcopy(BASE); ok["requests"][1]["consent"] = False
        re_.validate(ok)
        verdict, _ = re_.check_request(False, False, False, None, False, channel="qr")
        self.assertEqual(verdict, "allow")
        verdict, _ = re_.check_request(False, False, False, None, False, channel="whatsapp")
        self.assertEqual(verdict, "block")

    def test_pii_like_id_and_alias_rejected(self):
        bad = copy.deepcopy(BASE); bad["reviews"][0]["id"] = "0501234567x"
        # digits-only-ish slug still matches ID_RE; alias guard is the PII check
        bad["business_alias"] = "owner@example.com"
        with self.assertRaises(re_.LedgerError):
            re_.validate(bad)

    def test_unresponded_excludes_resolved_and_flagged(self):
        led = copy.deepcopy(BASE); led["reviews"][1]["status"] = "flagged_fake"
        out = re_.report(led, date(2026, 12, 19))
        self.assertNotIn("r2", out["unresponded_ids"])
        self.assertEqual(out["overdue_negative_ids"], [])


if __name__ == "__main__":
    unittest.main()
