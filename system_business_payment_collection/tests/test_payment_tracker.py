import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import payment_tracker as pt

TODAY = date(2026, 12, 18)


def item(**over):
    base = {"id": "p1", "client_ref": "CLIENT_A", "track": "business",
            "description": "אוטומציית לידים", "amount": 1000, "currency": "ILS",
            "paid_amount": 0, "issued_date": "2026-12-01",
            "due_date": "2026-12-15", "paid_date": None,
            "status_override": None, "reminders_sent": []}
    base.update(over)
    return pt.validate(base, TODAY)


class TestStatusAndLevels(unittest.TestCase):
    def test_overdue_and_level3(self):
        self.assertEqual(pt.status(item(), TODAY), "overdue")
        self.assertEqual(pt.days_overdue(item(), TODAY), 3)
        self.assertEqual(pt.reminder_level(item(), TODAY), 3)

    def test_level_boundaries(self):
        cases = {"2026-12-22": None, "2026-12-21": 1, "2026-12-19": 1,
                 "2026-12-18": 2, "2026-12-17": 3, "2026-12-11": 3,
                 "2026-12-10": 4}
        for due, level in cases.items():
            self.assertEqual(pt.reminder_level(item(due_date=due), TODAY), level, due)

    def test_partial_reminds_on_balance_only(self):
        part = item(paid_amount=400)
        self.assertEqual(pt.status(part, TODAY), "partial_overdue")
        self.assertEqual(pt.balance(part), 600)
        self.assertIn("600.00 ILS", pt.build_reminder(part, TODAY)["text"])

    def test_paid_disputed_cancelled_never_remind(self):
        for over in ({"paid_amount": 1000, "paid_date": "2026-12-16"},
                     {"status_override": "disputed"},
                     {"status_override": "cancelled"}):
            self.assertFalse(pt.should_remind(item(**over), TODAY))
            self.assertIsNone(pt.build_reminder(item(**over), TODAY))


class TestAntiSpam(unittest.TestCase):
    def test_same_day_blocked(self):
        sent = [{"date": "2026-12-18", "level": 3}]
        self.assertFalse(pt.should_remind(item(reminders_sent=sent), TODAY))

    def test_three_day_gap_same_level(self):
        sent = [{"date": "2026-12-17", "level": 3}]
        self.assertFalse(pt.should_remind(item(reminders_sent=sent), TODAY))
        sent = [{"date": "2026-12-15", "level": 3}]
        self.assertTrue(pt.should_remind(item(reminders_sent=sent), TODAY))

    def test_escalation_allows_earlier(self):
        old = item(due_date="2026-12-10",
                   reminders_sent=[{"date": "2026-12-17", "level": 3}])
        self.assertTrue(pt.should_remind(old, TODAY))


class TestValidationAndSummary(unittest.TestCase):
    def test_bad_amounts_rejected(self):
        for over in ({"amount": 0}, {"amount": -5}, {"paid_amount": 1001},
                     {"currency": "BTC"}, {"due_date": "15/12/2026"}):
            with self.assertRaises(ValueError):
                item(**over)

    def test_currencies_never_mixed(self):
        items = [item(), item(id="p2", currency="USD", amount=200)]
        out = pt.summarize(items, TODAY)["by_currency"]
        self.assertEqual(out["ILS"]["open_balance"], 1000)
        self.assertEqual(out["USD"]["open_balance"], 200)

    def test_disputed_excluded_from_open(self):
        items = [item(status_override="disputed")]
        out = pt.summarize(items, TODAY)["by_currency"]["ILS"]
        self.assertEqual(out["open_balance"], 0)
        self.assertEqual(out["disputed_balance"], 1000)


class TestMetrics(unittest.TestCase):
    def test_honest_metrics(self):
        items = [
            item(paid_amount=1000, paid_date="2026-12-14",
                 reminders_sent=[{"date": "2026-12-12", "level": 1}]),
            item(id="p2", paid_amount=500, paid_date="2026-12-20",
                 amount=500, reminders_sent=[{"date": "2026-12-17", "level": 3},
                                             {"date": "2026-12-18", "level": 3}]),
            item(id="p3", status_override="disputed"),
        ]
        m = pt.metrics(items, month="2026-12", target=5000)
        self.assertEqual(m["paid_in_full"], 2)
        self.assertEqual(m["on_time_pct"], 50.0)
        self.assertEqual(m["reminders_per_paid"], 1.5)
        self.assertEqual(m["collected_in_month"]["amount"], 1500)
        self.assertEqual(m["collected_in_month"]["pct_of_target"], 30.0)
        self.assertEqual(m["excluded_disputed_or_cancelled"], 1)

    def test_empty_metrics_are_none_not_fake_zero(self):
        m = pt.metrics([])
        self.assertIsNone(m["on_time_pct"])
        self.assertIsNone(m["avg_days_issue_to_paid"])


class TestReviewerFixes(unittest.TestCase):
    def test_reminder_needs_level_and_past_date(self):
        for sent in ([{"date": "2026-12-17"}], [{"date": "2026-12-17", "level": 9}],
                     [{"date": "2026-12-19", "level": 3}]):
            with self.assertRaises(ValueError):
                item(reminders_sent=sent)

    def test_events_must_match_paid_amount(self):
        with self.assertRaises(ValueError):
            item(paid_amount=0, payment_events=[{"date": "2026-12-10", "amount": 9000}])

    def test_bool_and_non_dict_and_real_email_alias_rejected(self):
        with self.assertRaises(ValueError):
            item(amount=True)
        with self.assertRaises(ValueError):
            pt.validate("nope", TODAY)
        with self.assertRaises(ValueError):
            item(client_ref="someone@example.com")

    def test_paid_before_issued_rejected(self):
        with self.assertRaises(ValueError):
            item(paid_amount=1000, paid_date="2026-11-01")

    def test_cancelled_collected_excluded_everywhere(self):
        items = [item(status_override="cancelled", paid_amount=400,
                      payment_events=[{"date": "2026-12-10", "amount": 400}])]
        out = pt.summarize(items, TODAY)["by_currency"]["ILS"]
        self.assertEqual(out["collected"], 0)
        m = pt.metrics(items, month="2026-12", target=5000)
        self.assertEqual(m["collected_in_month"]["amount"], 0)

    def test_cli_rejects_bad_month_target_currency(self):
        path = str(Path(__file__).resolve().parents[1] / "examples" / "payments.example.json")
        for argv in (["metrics", path, "--month", "garbage"],
                     ["metrics", path, "--month", "2026-12", "--target", "-5"],
                     ["metrics", path, "--currency", "BTC"]):
            self.assertEqual(pt.main(argv), 1, argv)


if __name__ == "__main__":
    unittest.main()
