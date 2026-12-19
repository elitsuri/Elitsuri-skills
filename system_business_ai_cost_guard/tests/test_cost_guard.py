import copy
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cost_guard import check_spend, project_report, validate  # noqa: E402

AS_OF = date(2026, 12, 19)


def ledger():
    return {"currency": "ILS", "projects": [{
        "id": "demo-bot", "label": "בוט הדגמה", "status": "active",
        "quoted_price_ils": 3000, "other_direct_costs_ils": 200,
        "ai_budget_ils": 300, "min_margin_pct": 40, "warn_pct": 70,
        "hard_stop_pct": 100,
        "entries": [
            {"id": "e1", "date": "2026-12-10", "provider": "example-ai",
             "category": "llm", "cost_ils": 60, "billable": False},
            {"id": "e2", "date": "2026-12-18", "provider": "example-ai",
             "category": "image", "cost_ils": 30, "billable": True},
        ]}]}


class ValidateTests(unittest.TestCase):
    def test_valid_ledger(self):
        self.assertEqual(validate(ledger(), AS_OF), [])

    def test_duplicate_entry_blocked(self):
        led = ledger(); led["projects"][0]["entries"].append(
            dict(led["projects"][0]["entries"][0]))
        self.assertTrue(any("duplicate entry" in e for e in validate(led, AS_OF)))

    def test_secret_key_blocked_without_value(self):
        led = ledger(); led["projects"][0]["api_key"] = "should-not-print"
        errors = validate(led, AS_OF)
        self.assertTrue(any("secret-like" in e for e in errors))
        self.assertFalse(any("should-not-print" in e for e in errors))

    def test_future_and_negative_and_bad_category(self):
        led = ledger(); e = led["projects"][0]["entries"][0]
        e.update(date="2027-01-01", cost_ils=-5, category="magic")
        errors = " ".join(validate(led, AS_OF))
        for needle in ("after as_of", "cost_ils", "category"):
            self.assertIn(needle, errors)

    def test_warn_must_be_below_hard_stop(self):
        led = ledger(); led["projects"][0]["warn_pct"] = 100
        self.assertTrue(any("warn_pct" in e for e in validate(led, AS_OF)))

    def test_non_ils_rejected(self):
        led = ledger(); led["currency"] = "USD"
        self.assertTrue(any("ILS" in e for e in validate(led, AS_OF)))


class ReportTests(unittest.TestCase):
    def test_totals_margin_and_burn(self):
        r = project_report(ledger()["projects"][0], AS_OF)
        self.assertEqual((r["spent_ils"], r["billable_ils"], r["remaining_ils"]), (90, 30, 210))
        self.assertEqual(r["pct_used"], 30.0)
        # margin: (3000-200-(90-30))/3000 = 91.3%
        self.assertEqual(r["margin_pct"], 91.3)
        self.assertEqual(r["burn_7d_ils"], 30)  # only e2 inside last 7 days
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["by_category"], {"llm": 60, "image": 30})

    def test_warn_then_blocked(self):
        p = ledger()["projects"][0]
        p["entries"][0]["cost_ils"] = 200  # 230/300 = 76.7%
        self.assertEqual(project_report(p, AS_OF)["status"], "warn")
        p["entries"][0]["cost_ils"] = 280  # 310/300 > 100%
        self.assertEqual(project_report(p, AS_OF)["status"], "blocked")

    def test_margin_floor_blocks_even_with_budget_left(self):
        p = ledger()["projects"][0]
        p.update(quoted_price_ils=500, other_direct_costs_ils=250, min_margin_pct=40)
        r = project_report(p, AS_OF)  # margin (500-250-60)/500=38%
        self.assertEqual(r["status"], "blocked")

    def test_paused_project_reports_paused(self):
        p = ledger()["projects"][0]; p["status"] = "paused"
        self.assertEqual(project_report(p, AS_OF)["status"], "paused")


class CheckSpendTests(unittest.TestCase):
    def test_allow_small_spend(self):
        r = check_spend(ledger()["projects"][0], 50, False, AS_OF)
        self.assertEqual(r["decision"], "allow")

    def test_crossing_warn_needs_approval(self):
        r = check_spend(ledger()["projects"][0], 150, False, AS_OF)  # 240/300=80%
        self.assertEqual(r["decision"], "needs_approval")

    def test_crossing_hard_stop_blocked(self):
        r = check_spend(ledger()["projects"][0], 250, False, AS_OF)
        self.assertEqual(r["decision"], "block")

    def test_billable_spend_protects_margin_but_not_budget(self):
        p = ledger()["projects"][0]
        p.update(quoted_price_ils=400, other_direct_costs_ils=100, min_margin_pct=50,
                 ai_budget_ils=1000)
        self.assertEqual(check_spend(p, 100, False, AS_OF)["decision"], "block")
        self.assertEqual(check_spend(p, 100, True, AS_OF)["decision"], "allow")

    def test_paused_and_nonpositive_blocked(self):
        p = ledger()["projects"][0]; p["status"] = "done"
        self.assertEqual(check_spend(p, 10, False, AS_OF)["decision"], "block")
        self.assertEqual(check_spend(ledger()["projects"][0], 0, False, AS_OF)["decision"], "block")
        self.assertEqual(check_spend(ledger()["projects"][0], -5, False, AS_OF)["decision"], "block")


if __name__ == "__main__":
    unittest.main()


class ReviewRegressionTests(unittest.TestCase):
    def test_nan_inf_rejected_everywhere(self):
        import math
        for bad in (math.nan, math.inf, -math.inf):
            led = ledger(); led["projects"][0]["ai_budget_ils"] = bad
            self.assertTrue(validate(led, AS_OF), bad)
            led = ledger(); led["projects"][0]["entries"][0]["cost_ils"] = bad
            self.assertTrue(validate(led, AS_OF), bad)
            self.assertEqual(
                check_spend(ledger()["projects"][0], bad, False, AS_OF)["decision"],
                "block")

    def test_top_level_unknown_and_secret_variants_blocked(self):
        for key in ("access_token", "api-key", "private_key", "client_secret", "surprise"):
            led = ledger(); led[key] = "x"
            self.assertTrue(validate(led, AS_OF), key)

    def test_compact_date_rejected(self):
        led = ledger(); led["projects"][0]["entries"][0]["date"] = "20261210"
        self.assertTrue(any("YYYY-MM-DD" in e for e in validate(led, AS_OF)))

    def test_margin_just_below_floor_not_rounded_up(self):
        p = ledger()["projects"][0]
        # margin = (1000-0-600.4)/1000 = 39.96% -> displays 40.0, must block
        p.update(quoted_price_ils=1000, other_direct_costs_ils=0,
                 ai_budget_ils=5000, min_margin_pct=40)
        p["entries"] = [{"id": "x", "date": "2026-12-01", "provider": "p",
                         "category": "llm", "cost_ils": 600.4, "billable": False}]
        self.assertEqual(project_report(p, AS_OF)["status"], "blocked")
