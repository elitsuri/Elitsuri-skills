import copy
import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import demo_planner as dp  # noqa: E402

EXAMPLE = json.loads(
    (Path(__file__).resolve().parents[1] / "examples" / "demo.example.json")
    .read_text(encoding="utf-8"))


def variant(**changes):
    spec = copy.deepcopy(EXAMPLE)
    spec.update(changes)
    return spec


class ValidateTests(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(dp.validate(EXAMPLE), [])

    def test_real_data_blocks(self):
        self.assertTrue(any("fake_data_only" in b
                            for b in dp.validate(variant(fake_data_only=False))))

    def test_missing_label_blocks(self):
        self.assertTrue(any("labeled" in b
                            for b in dp.validate(variant(labeled=False))))

    def test_real_credentials_block(self):
        self.assertTrue(any("credentials" in b
                            for b in dp.validate(variant(uses_real_credentials=True))))

    def test_cold_lead_blocks_bespoke_demo(self):
        self.assertTrue(any("warm_lead" in b
                            for b in dp.validate(variant(warm_lead=False))))

    def test_too_many_steps_blocks(self):
        steps = [f"step {i}" for i in range(9)]
        self.assertTrue(any("workflow_steps" in b
                            for b in dp.validate(variant(workflow_steps=steps))))

    def test_long_walkthrough_blocks(self):
        self.assertTrue(any("walkthrough" in b
                            for b in dp.validate(variant(walkthrough_minutes=10))))

    def test_oversized_timebox_blocks(self):
        self.assertTrue(any("timebox" in b
                            for b in dp.validate(variant(timebox_hours=20))))

    def test_promised_result_claim_blocks(self):
        self.assertTrue(any("banned" in b for b in dp.validate(
            variant(claim="המערכת מובטחת לחסוך לך שעות"))))

    def test_missing_field_blocks(self):
        spec = variant()
        del spec["pain_source"]
        self.assertTrue(any("pain_source" in b for b in dp.validate(spec)))


class ScoreTests(unittest.TestCase):
    def test_example_is_ready(self):
        result = dp.score(EXAMPLE)
        self.assertTrue(result["ready"])
        self.assertEqual(result["score"], 100)

    def test_blocker_means_not_ready_even_with_high_score(self):
        result = dp.score(variant(fake_data_only=False))
        self.assertFalse(result["ready"])

    def test_missing_fallback_lowers_score(self):
        result = dp.score(variant(recorded_fallback=False))
        self.assertEqual(result["score"], 90)

    def test_no_privacy_scan_is_blocker_not_just_points(self):
        result = dp.score(variant(recorded_fallback=False,
                                  privacy_scan_passed=False))
        self.assertFalse(result["ready"])
        self.assertTrue(any("privacy" in b for b in result["blockers"]))


class HostileInputTests(unittest.TestCase):
    def test_niqqud_claim_blocks(self):
        self.assertTrue(dp.validate(variant(claim="מֻבְטָח לחסוך")))

    def test_zero_width_claim_blocks(self):
        self.assertTrue(dp.validate(variant(claim="מו​בטח")))

    def test_claim_variant_blocks(self):
        self.assertTrue(dp.validate(variant(claim="מבטיח חיסכון")))

    def test_claim_in_workflow_step_blocks(self):
        steps = list(EXAMPLE["workflow_steps"]) + ["guaranteed savings"]
        self.assertTrue(dp.validate(variant(workflow_steps=steps)))

    def test_nan_and_bool_and_negative_numbers_block(self):
        self.assertTrue(dp.validate(variant(walkthrough_minutes=float("nan"))))
        self.assertTrue(dp.validate(variant(timebox_hours=float("inf"))))
        self.assertTrue(dp.validate(variant(expiry_days=True)))
        self.assertTrue(dp.validate(variant(walkthrough_minutes=-5)))
        self.assertTrue(dp.validate(variant(timebox_hours=0)))

    def test_undeclared_safety_flags_block(self):
        spec = variant()
        del spec["uses_real_credentials"]
        self.assertTrue(dp.validate(spec))
        spec = variant()
        del spec["privacy_scan_passed"]
        self.assertTrue(dp.validate(spec))

    def test_empty_content_blocks(self):
        self.assertTrue(dp.validate(variant(workflow_steps=["", "", ""])))
        self.assertTrue(dp.validate(variant(pain="   ")))
        self.assertTrue(dp.validate(variant(pain=123)))
        self.assertTrue(dp.validate(variant(prospect_alias="Real Name 050")))

    def test_non_object_spec_blocks_without_crash(self):
        self.assertTrue(dp.validate([1, 2, 3]))
        self.assertFalse(dp.score(42)["ready"])

    def test_expiry_rejects_bad_days(self):
        with self.assertRaises(ValueError):
            dp.expiry({"expiry_days": 10000}, date(2026, 12, 18))
        with self.assertRaises(ValueError):
            dp.expiry({"expiry_days": "14"}, date(2026, 12, 18))


class ExpiryTests(unittest.TestCase):
    def test_expiry_date(self):
        out = dp.expiry(EXAMPLE, date(2026, 12, 18))
        self.assertEqual(out["expires_on"], "2027-01-01")

    def test_status_active_then_expired(self):
        sent = date(2026, 12, 18)
        self.assertEqual(dp.status(EXAMPLE, sent, date(2026, 12, 25)), "active")
        self.assertEqual(dp.status(EXAMPLE, sent, date(2027, 1, 2)),
                         "expired-cleanup-due")


if __name__ == "__main__":
    unittest.main()
