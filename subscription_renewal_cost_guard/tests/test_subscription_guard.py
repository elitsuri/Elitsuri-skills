import datetime
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import subscription_guard as guard  # noqa: E402

AS_OF = datetime.date(2026, 12, 19)


def sub(**overrides):
    base = {"id": "crm", "vendor": "Example CRM", "category": "crm", "owner": "ops",
            "criticality": "high", "status": "active", "amount_cents": 12000,
            "currency": "USD", "period": "monthly", "renewal_date": "2027-03-01",
            "notice_days": 14, "auto_renew": True, "last_used_date": "2026-12-18"}
    base.update(overrides)
    return base


class GateMixin:
    def evaluate(self, subs, policy=None):
        doc = {"subscriptions": subs}
        if policy is not None:
            doc["policy"] = policy
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "inv.json"
            path.write_text(json.dumps(doc))
            return guard.evaluate(str(path), AS_OF)

    def ids(self, report, severity="breaking"):
        return {f["id"] for f in report["findings"] if f["severity"] == severity}


class GateTest(GateMixin, unittest.TestCase):
    def test_healthy_passes_and_totals(self):
        report = self.evaluate([sub(), sub(id="hosting", category="hosting",
                                           amount_cents=120000, period="annual")])
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["monthly_totals"], {"USD": "USD 220.00"})

    def test_monthly_equivalents_exact(self):
        self.assertEqual(guard.monthly_cents({"amount_cents": 5200, "period": "weekly"}),
                         Fraction(5200 * 52, 12))
        self.assertEqual(guard.money(Fraction(100, 3), "USD"), "USD 0.33")
        self.assertEqual(guard.money(Fraction(101, 2), "EUR"), "EUR 0.51")  # half up

    def test_cancel_deadline_missed_breaking(self):
        report = self.evaluate([sub(renewal_date="2026-12-28", notice_days=14)])
        self.assertTrue(any("cancel-deadline-missed" in i for i in self.ids(report)))

    def test_renewal_windows_and_manual_renewal(self):
        soon = self.evaluate([sub(renewal_date="2027-01-10", notice_days=0)])
        self.assertTrue(any("renewal-soon" in i for i in self.ids(soon, "warning")))
        critical = self.evaluate([sub(renewal_date="2026-12-24", notice_days=0)])
        self.assertTrue(any("renewal-critical" in i for i in self.ids(critical)))
        manual = self.evaluate([sub(renewal_date="2026-12-24", notice_days=0, auto_renew=False)])
        self.assertTrue(any("renewal-critical" in i for i in self.ids(manual, "warning")))
        self.assertEqual(manual["counts"]["breaking"], 0)

    def test_renewal_date_passed_breaking(self):
        report = self.evaluate([sub(renewal_date="2026-12-01")])
        self.assertTrue(any("renewal-date-passed" in i for i in self.ids(report)))

    def test_trial_ending_and_ended(self):
        ending = self.evaluate([sub(status="trial", trial_end_date="2026-12-24",
                                    renewal_date="2026-12-24", notice_days=0)])
        self.assertTrue(any("trial-ending:" in i for i in self.ids(ending)))
        ended = self.evaluate([sub(status="trial", trial_end_date="2026-12-01",
                                   renewal_date="2027-03-01")])
        self.assertTrue(any("trial-ended" in i for i in self.ids(ended)))

    def test_price_increase_threshold(self):
        report = self.evaluate([sub(amount_cents=15000, previous_amount_cents=12000)])
        self.assertTrue(any("price-increase" in i for i in self.ids(report, "warning")))
        small = self.evaluate([sub(amount_cents=12500, previous_amount_cents=12000)])
        self.assertFalse(any("price-increase" in i for i in self.ids(small, "warning")))
        decrease = self.evaluate([sub(amount_cents=10000, previous_amount_cents=12000)])
        self.assertFalse(any("price-increase" in i for i in self.ids(decrease, "warning")))

    def test_no_owner_by_criticality(self):
        self.assertTrue(any("no-owner" in i for i in self.ids(self.evaluate([sub(owner="")]))))
        low = self.evaluate([sub(owner="", criticality="low")])
        self.assertTrue(any("no-owner" in i for i in self.ids(low, "warning")))

    def test_unused_seats_waste_math(self):
        report = self.evaluate([sub(seats_total=20, seats_used=5)])
        finding = next(f for f in report["findings"] if "unused-seats" in f["id"])
        self.assertIn("15/20", finding["message"])
        self.assertIn("USD 90.00/month", finding["message"])  # 120 * 15/20
        fine = self.evaluate([sub(seats_total=10, seats_used=9)])
        self.assertFalse(any("unused-seats" in i for i in self.ids(fine, "warning")))

    def test_unused_subscription_and_duplicate_category(self):
        report = self.evaluate([sub(last_used_date="2026-06-01"),
                                sub(id="crm-2", vendor="Other CRM")])
        self.assertTrue(any("unused-subscription" in i for i in self.ids(report, "warning")))
        self.assertTrue(any("duplicate-category" in i for i in self.ids(report, "warning")))

    def test_budget_per_currency_never_mixed(self):
        subs = [sub(amount_cents=40000), sub(id="eu", category="hosting",
                                             amount_cents=40000, currency="EUR")]
        report = self.evaluate(subs, policy={"monthly_budget_cents": {"USD": 30000, "EUR": 50000}})
        self.assertTrue(any(i == "budget-exceeded:USD" for i in self.ids(report)))
        self.assertFalse(any("EUR" in i for i in self.ids(report)))
        near = self.evaluate([sub(amount_cents=28000)],
                             policy={"monthly_budget_cents": {"USD": 30000}})
        self.assertTrue(any("budget-nearly" in i for i in self.ids(near, "warning")))

    def test_cancelled_and_paused_excluded(self):
        dead = sub(id="dead", category="old", status="cancelled", auto_renew=False,
                   owner="", renewal_date="2026-01-01")
        paused = sub(id="paused", category="old2", status="paused", owner="")
        report = self.evaluate([sub(), dead, paused])
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["subscriptions_live"], 1)
        inconsistent = self.evaluate([sub(), sub(id="dead", category="old",
                                                status="cancelled", auto_renew=True)])
        self.assertTrue(any("cancelled-but-auto-renew" in i
                            for i in self.ids(inconsistent, "warning")))

    def test_policy_weakening_warns_and_fingerprint(self):
        weak = self.evaluate([sub(owner="")], policy={"require_owner": False, "warn_days": 7, "critical_days": 0})
        self.assertTrue(any("policy-weakened" in i for i in self.ids(weak, "warning")))
        default = self.evaluate([sub()])
        self.assertNotEqual(weak["fingerprint"], default["fingerprint"])
        a = self.evaluate([sub(), sub(id="b", category="hosting")])
        b = self.evaluate([sub(id="b", category="hosting"), sub()])
        self.assertEqual(a["fingerprint"], b["fingerprint"])

    def test_strict_validation_fails_closed(self):
        cases = [
            [sub(amount_cents=12.5)], [sub(amount_cents=-1)], [sub(amount_cents=True)],
            [sub(currency="usd")], [sub(currency="US")], [sub(period="yearly")],
            [sub(status="live")], [sub(criticality="urgent")], [sub(unknown="x")],
            [sub(), sub()], [sub(seats_total=5, seats_used=6)],
            [sub(seats_total=0)], [sub(renewal_date="2027-02-30")],
            [sub(renewal_date="01/03/2027")], [sub(status="trial")],
            [sub(notice_days=-1)], [sub(auto_renew="yes")], [sub(id=" ")],
        ]
        for subs in cases:
            with self.assertRaises(guard.GateError, msg=str(subs)):
                self.evaluate(subs)
        with self.assertRaises(guard.GateError):
            self.evaluate([])
        with self.assertRaises(guard.GateError):
            self.evaluate([sub()], policy={"warn_days": 3, "critical_days": 7})
        with self.assertRaises(guard.GateError):
            self.evaluate([sub()], policy={"monthly_budget_cents": {"USD": 1.5}})

    def test_future_dates_rejected(self):
        with self.assertRaises(guard.GateError):
            self.evaluate([sub(started_date="2027-01-01")])
        with self.assertRaises(guard.GateError):
            self.evaluate([sub(last_used_date="2027-01-01")])

    def test_plan_ordered_by_cancel_by(self):
        doc = {"subscriptions": [
            sub(id="later", renewal_date="2027-03-01", notice_days=0),
            sub(id="decide-first", category="hosting", renewal_date="2027-02-01", notice_days=30),
            sub(id="dead", category="old", status="cancelled", auto_renew=False)]}
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "inv.json"
            path.write_text(json.dumps(doc))
            items = guard.renewal_plan(str(path), AS_OF)
        self.assertEqual([i["id"] for i in items], ["decide-first", "later"])
        self.assertEqual(items[0]["cancel_by"], "2027-01-02")

    def test_cli_exit_codes_and_examples(self):
        script = ROOT / "scripts" / "subscription_guard.py"
        examples = ROOT / "examples"
        ok = subprocess.run([sys.executable, str(script), "check",
                             str(examples / "inventory-healthy.json"),
                             "--as-of", "2026-12-19"], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        bad = subprocess.run([sys.executable, str(script), "check",
                              str(examples / "inventory-at-risk.json"),
                              "--as-of", "2026-12-19", "--json"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 3)
        self.assertEqual(json.loads(bad.stdout)["counts"], {"breaking": 3, "warning": 5})
        missing = subprocess.run([sys.executable, str(script), "check",
                                  str(examples / "nope.json")], capture_output=True, text=True)
        self.assertEqual(missing.returncode, 1)


if __name__ == "__main__":
    unittest.main()


class ReviewerRegressionTest(GateMixin, unittest.TestCase):
    def test_approaching_cancel_by_long_notice(self):
        # Renewal 45 days out, cancel-by tomorrow: must not PASS.
        report = self.evaluate([sub(period="annual", amount_cents=120000,
                                    renewal_date="2027-02-02", notice_days=44)])
        self.assertTrue(any("cancel-deadline-critical" in i for i in self.ids(report)))
        soon = self.evaluate([sub(period="annual", amount_cents=120000,
                                  renewal_date="2027-03-01", notice_days=45)])
        self.assertTrue(any("cancel-deadline-soon" in i for i in self.ids(soon, "warning")))
        today = self.evaluate([sub(period="annual", amount_cents=120000,
                                   renewal_date="2027-02-17", notice_days=60)])
        self.assertTrue(any("cancel-deadline-critical" in i for i in self.ids(today)))

    def test_trial_without_auto_renew_is_lapse_warning(self):
        report = self.evaluate([sub(status="trial", trial_end_date="2026-12-22",
                                    renewal_date="2026-12-22", notice_days=0,
                                    auto_renew=False)])
        self.assertEqual(report["counts"]["breaking"], 0)
        self.assertTrue(any("trial-ending" in i for i in self.ids(report, "warning")))

    def test_trial_not_counted_as_current_spend(self):
        report = self.evaluate(
            [sub(status="trial", trial_end_date="2027-01-10", amount_cents=40000)],
            policy={"monthly_budget_cents": {"USD": 30000}})
        self.assertFalse(any("budget-exceeded" in i for i in self.ids(report)))
        self.assertEqual(report["monthly_totals"], {})
        self.assertTrue(any("trial-forecast" in i for i in self.ids(report, "warning")))

    def test_free_to_paid_and_incomplete_seats_and_paused(self):
        report = self.evaluate([sub(previous_amount_cents=0)])
        self.assertTrue(any("price-increase" in i for i in self.ids(report, "warning")))
        seats = self.evaluate([sub(seats_total=100)])
        self.assertTrue(any("seat-data-incomplete" in i for i in self.ids(seats, "warning")))
        paused = self.evaluate([sub(status="paused", renewal_date="2026-12-21")])
        self.assertTrue(any("paused-renewing-soon" in i for i in self.ids(paused, "warning")))

    def test_unused_exactly_90_days_warns(self):
        report = self.evaluate([sub(last_used_date="2026-09-20")])
        self.assertTrue(any("unused-subscription" in i for i in self.ids(report, "warning")))


class ReviewerRound2RegressionTest(GateMixin, unittest.TestCase):
    def test_plan_with_paused_soon_does_not_crash(self):
        doc = {"subscriptions": [sub(), sub(id="paused", category="old",
                                            status="paused", renewal_date="2026-12-21")]}
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "inv.json"
            path.write_text(json.dumps(doc))
            items = guard.renewal_plan(str(path), AS_OF)
        self.assertEqual([i["id"] for i in items], ["crm"])

    def test_paused_past_renewal_warns(self):
        report = self.evaluate([sub(status="paused", renewal_date="2026-11-01")])
        self.assertTrue(any("paused-renewal-passed" in i for i in self.ids(report, "warning")))

    def test_currency_typo_rejected_and_unbudgeted_warns(self):
        with self.assertRaises(guard.GateError):
            self.evaluate([sub(currency="USO")])
        report = self.evaluate([sub(currency="EUR")],
                               policy={"monthly_budget_cents": {"USD": 30000}})
        self.assertTrue(any("currency-without-budget:EUR" in i
                            for i in self.ids(report, "warning")))

    def test_far_trial_no_forecast_no_double_breaking(self):
        far = self.evaluate([sub(status="trial", trial_end_date="2027-12-01",
                                 renewal_date="2027-12-01")])
        self.assertEqual(far["findings"], [])
        near = self.evaluate([sub(status="trial", trial_end_date="2026-12-22",
                                  renewal_date="2026-12-22", notice_days=14)])
        self.assertEqual(near["counts"]["breaking"], 1)  # trial-ending only

    def test_trial_inconsistency_and_ended_manual(self):
        report = self.evaluate([sub(status="trial", trial_end_date="2027-06-01",
                                    renewal_date="2026-12-22", notice_days=0)])
        self.assertTrue(any("trial-date-inconsistent" in i for i in self.ids(report, "warning")))
        ended = self.evaluate([sub(status="trial", trial_end_date="2026-12-01",
                                   auto_renew=False)])
        self.assertEqual(ended["counts"]["breaking"], 0)

    def test_control_chars_and_absurd_amounts_rejected(self):
        with self.assertRaises(guard.GateError):
            self.evaluate([sub(vendor="Evil\n- [ ] fake")])
        with self.assertRaises(guard.GateError):
            self.evaluate([sub(amount_cents=10 ** 400, previous_amount_cents=1)])
