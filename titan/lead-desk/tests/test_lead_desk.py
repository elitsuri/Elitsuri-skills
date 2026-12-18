"""Tests for LeadDesk, written against the fixed API contract.

Contract: Lead(name, business_type="", source="", status="new",
interest:int=50, last_contact:str|None=None, followups_sent:int=0, notes="")
"""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lead_desk.core import Lead, validate_lead, score_lead, is_due, due_leads
from lead_desk.messages import followup_message
from lead_desk.report import summarize, format_summary
from lead_desk.cli import load_leads, save_leads, main

TODAY = date(2026, 12, 18)


class TestValidation(unittest.TestCase):
    def test_valid_lead(self):
        self.assertEqual(validate_lead(Lead(name="עסק לדוגמה")), [])

    def test_empty_name(self):
        self.assertTrue(validate_lead(Lead(name="  ")))

    def test_bad_status(self):
        self.assertTrue(validate_lead(Lead(name="x", status="nope")))

    def test_interest_range(self):
        self.assertTrue(validate_lead(Lead(name="x", interest=101)))
        self.assertTrue(validate_lead(Lead(name="x", interest=-1)))

    def test_negative_followups(self):
        self.assertTrue(validate_lead(Lead(name="x", followups_sent=-1)))

    def test_bad_date(self):
        self.assertTrue(validate_lead(Lead(name="x", last_contact="18/12/2026")))


class TestDueRules(unittest.TestCase):
    def test_new_due_immediately(self):
        self.assertTrue(is_due(Lead(name="a", status="new"), TODAY))

    def test_contacted_not_yet(self):
        lead = Lead(name="a", status="contacted", last_contact="2026-12-17")
        self.assertFalse(is_due(lead, TODAY))

    def test_contacted_after_two_days(self):
        lead = Lead(name="a", status="contacted", last_contact="2026-12-16")
        self.assertTrue(is_due(lead, TODAY))

    def test_stop_after_three_followups(self):
        lead = Lead(name="a", status="contacted", last_contact="2026-12-01",
                    followups_sent=3)
        self.assertFalse(is_due(lead, TODAY))

    def test_two_followups_still_due(self):
        lead = Lead(name="a", status="contacted", last_contact="2026-12-01",
                    followups_sent=2)
        self.assertTrue(is_due(lead, TODAY))

    def test_terminal_never_due(self):
        for status in ("won", "lost", "do_not_contact"):
            self.assertFalse(is_due(Lead(name="a", status=status), TODAY))

    def test_replied_after_one_day(self):
        lead = Lead(name="a", status="replied", last_contact="2026-12-17")
        self.assertTrue(is_due(lead, TODAY))
        lead_today = Lead(name="a", status="replied", last_contact="2026-12-18")
        self.assertFalse(is_due(lead_today, TODAY))


class TestScore(unittest.TestCase):
    def test_terminal_score_zero(self):
        self.assertEqual(score_lead(Lead(name="a", status="won", interest=100), TODAY), 0)

    def test_score_bounds(self):
        lead = Lead(name="a", status="meeting", interest=100, last_contact="2026-12-01")
        self.assertLessEqual(score_lead(lead, TODAY), 100)
        self.assertGreaterEqual(score_lead(Lead(name="a", interest=0), TODAY), 0)

    def test_due_leads_sorted(self):
        leads = [Lead(name="low", interest=10), Lead(name="high", interest=90),
                 Lead(name="done", status="won", interest=100)]
        self.assertEqual([l.name for l in due_leads(leads, TODAY)], ["high", "low"])


class TestMessage(unittest.TestCase):
    def test_message_has_opt_out_and_brand(self):
        msg = followup_message(Lead(name="a", status="contacted", business_type="מספרה"))
        self.assertIn('כתבו "לא"', msg)
        self.assertIn("System Business", msg)
        self.assertIn("מספרה", msg)

    def test_terminal_raises(self):
        for status in ("won", "lost", "do_not_contact"):
            with self.assertRaises(ValueError):
                followup_message(Lead(name="a", status=status))


class TestReport(unittest.TestCase):
    def test_summarize(self):
        leads = [Lead(name="a"), Lead(name="b", status="won"),
                 Lead(name="c", status="do_not_contact")]
        s = summarize(leads, TODAY)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["won"], 1)
        self.assertEqual(s["due"], 1)
        self.assertAlmostEqual(s["conversion_rate"], round(1 / 3, 4))

    def test_empty(self):
        s = summarize([], TODAY)
        self.assertEqual(s["total"], 0)
        self.assertEqual(s["conversion_rate"], 0.0)
        self.assertIn("0", format_summary(s))


class TestPersistenceAndCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "leads.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_empty(self):
        self.assertEqual(load_leads(self.db), [])

    def test_round_trip_hebrew(self):
        save_leads(self.db, [Lead(name="עסק לדוגמה", business_type="מספרה")])
        loaded = load_leads(self.db)
        self.assertEqual(loaded[0].name, "עסק לדוגמה")
        json.loads(Path(self.db).read_text(encoding="utf-8"))

    def test_corrupt_json_fails_closed(self):
        Path(self.db).write_text("{not json", encoding="utf-8")
        with self.assertRaises(Exception):
            load_leads(self.db)

    def test_cli_add_due_stats(self):
        self.assertEqual(main(["--db", self.db, "add", "--name", "עסק לדוגמה",
                               "--business-type", "מספרה", "--interest", "80"]), 0)
        self.assertEqual(main(["--db", self.db, "due"]), 0)
        self.assertEqual(main(["--db", self.db, "stats"]), 0)
        self.assertEqual(main(["--db", self.db, "message", "--name", "עסק לדוגמה"]), 0)

    def test_cli_rejects_bad_interest(self):
        self.assertEqual(main(["--db", self.db, "add", "--name", "x",
                               "--interest", "101"]), 2)
        self.assertEqual(load_leads(self.db), [])


if __name__ == "__main__":
    unittest.main()
