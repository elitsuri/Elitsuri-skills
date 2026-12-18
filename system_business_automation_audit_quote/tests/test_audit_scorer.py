import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_scorer import score

BASE = dict(name="x", frequency_per_month=80, minutes_each=6, hourly_cost_ils=60,
            error_rate=0.25, pain_multiplier=1, readiness="high",
            setup_cost_ils=900, monthly_maintenance_ils=150, monthly_tool_cost_ils=50)

class TestScorer(unittest.TestCase):
    def test_do_now(self):
        r = score(BASE); self.assertEqual(r["monthly_hours"], 8.0)
        self.assertEqual(r["band"], "do_now"); self.assertLess(r["net_monthly_range_ils"][0], r["net_monthly_range_ils"][1])
    def test_not_worth_it(self):
        r = score({**BASE, "frequency_per_month": 1, "minutes_each": 30, "error_rate": 0, "pain_multiplier": 0})
        self.assertEqual(r["band"], "not_worth_it")
    def test_low_readiness_is_later(self):
        self.assertEqual(score({**BASE, "readiness": "low"})["band"], "later")
    def test_invalid_pain(self):
        with self.assertRaises(ValueError): score({**BASE, "pain_multiplier": 3})
    def test_later_by_payback(self):
        self.assertEqual(score({**BASE, "setup_cost_ils": 1500})["band"], "later")
    def test_missing_field(self):
        bad = dict(BASE); del bad["setup_cost_ils"]
        with self.assertRaises(ValueError): score(bad)
    def test_negative_cost(self):
        with self.assertRaises(ValueError): score({**BASE, "monthly_maintenance_ils": -1})
    def test_invalid_error_rate(self):
        with self.assertRaises(ValueError): score({**BASE, "error_rate": 2})

if __name__ == "__main__":
    unittest.main()
