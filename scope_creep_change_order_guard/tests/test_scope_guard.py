import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scope_guard as sg  # noqa: E402

BASE = {
    "project": "Demo website",
    "currency": "USD",
    "contracted_hours": 100,
    "hourly_rate": 80,
    "contingency_pct": 10,
    "goodwill_hours_cap": 2,
    "hours_per_day": 6,
    "deliverables": ["Five-page website"],
    "exclusions": ["Copywriting", "Logo design"],
    "changes": [
        {"id": "CR-1", "title": "Add booking calendar page",
         "estimated_hours": 6, "status": "approved", "approved_by": "Client"},
        {"id": "CR-2", "title": "Extra revision round on homepage",
         "estimated_hours": 1.5, "status": "absorbed"},
        {"id": "CR-3", "title": "Multilingual checkout flow",
         "estimated_hours": 12, "status": "requested"},
    ],
}


def ledger(**overrides):
    data = copy.deepcopy(BASE)
    data.update(overrides)
    return data


class AssessTests(unittest.TestCase):
    def test_totals_and_values(self):
        r = sg.assess(ledger())
        self.assertEqual(r["billable_change_hours"], 6)
        self.assertEqual(r["billable_change_value"], 480)
        self.assertEqual(r["absorbed_value_given_away"], 120)
        self.assertEqual(r["pending_value_at_risk"], 960)
        self.assertEqual(r["scope_creep_pct_of_contracted"], 19.5)
        self.assertEqual(r["risk"], "amber")

    def test_green_when_no_changes(self):
        r = sg.assess(ledger(changes=[]))
        self.assertEqual(r["risk"], "green")
        self.assertEqual(r["scope_creep_pct_of_contracted"], 0)

    def test_unapproved_done_is_red_leakage(self):
        data = ledger(changes=[{"id": "CR-9", "title": "Rush landing page variant",
                                "estimated_hours": 4, "status": "done"}])
        r = sg.assess(data)
        self.assertEqual(r["risk"], "red")
        self.assertEqual(r["unapproved_done_value"], 320)
        self.assertTrue(any("no recorded approver" in f for f in r["flags"]))

    def test_actual_hours_override_estimate(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Add booking calendar page",
                                "estimated_hours": 6, "actual_hours": 9,
                                "status": "done", "approved_by": "Client"}])
        self.assertEqual(sg.assess(data)["billable_change_hours"], 9)

    def test_goodwill_cap_flag(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Free extra design tweak",
                                "estimated_hours": 5, "status": "absorbed"}])
        r = sg.assess(data)
        self.assertEqual(r["goodwill_remaining_hours"], 0)
        self.assertTrue(any("goodwill cap" in f for f in r["flags"]))

    def test_duplicate_title_flag(self):
        change = {"id": "CR-1", "title": "Add booking calendar page",
                  "estimated_hours": 6, "status": "requested"}
        twin = dict(change, id="CR-2")
        r = sg.assess(ledger(changes=[change, twin]))
        self.assertTrue(any("duplicate" in f for f in r["flags"]))

    def test_rejected_counts_nowhere(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Rejected big feature",
                                "estimated_hours": 40, "status": "rejected"}])
        r = sg.assess(data)
        self.assertEqual(r["scope_creep_pct_of_contracted"], 0)
        self.assertEqual(r["risk"], "green")

    def test_contingency_overdrawn_is_red(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Huge approved addition",
                                "estimated_hours": 30, "status": "approved",
                                "approved_by": "Client"}])
        r = sg.assess(data)
        self.assertLess(r["contingency_remaining_hours"], 0)
        self.assertEqual(r["risk"], "red")


class ValidationTests(unittest.TestCase):
    def test_missing_field(self):
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger({"project": "x"})

    def test_duplicate_id_rejected(self):
        change = {"id": "CR-1", "title": "Some real change request",
                  "estimated_hours": 1, "status": "requested"}
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger(ledger(changes=[change, dict(change)]))

    def test_vague_title_rejected(self):
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger(ledger(changes=[
                {"id": "CR-1", "title": "stuff", "estimated_hours": 1,
                 "status": "requested"}]))

    def test_bad_status_rejected(self):
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger(ledger(changes=[
                {"id": "CR-1", "title": "Some real change request",
                 "estimated_hours": 1, "status": "maybe"}]))

    def test_negative_hours_rejected(self):
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger(ledger(contracted_hours=-5))

    def test_defaults_applied(self):
        data = {"project": "P", "currency": "EUR", "contracted_hours": 10,
                "hourly_rate": 50}
        sg.validate_ledger(data)
        self.assertEqual(data["contingency_pct"], 10)
        self.assertEqual(data["changes"], [])


class GateTests(unittest.TestCase):
    def gate(self, **kw):
        defaults = dict(hours=5, in_scope=False, written_approval=False,
                        urgent=False, delays_milestone=False,
                        goodwill_remaining=0)
        defaults.update(kw)
        return sg.check_change(**defaults)

    def test_in_scope_proceeds(self):
        self.assertTrue(self.gate(in_scope=True)["allow_start"])

    def test_written_approval_charges(self):
        r = self.gate(written_approval=True)
        self.assertEqual(r["decision"], "charge")
        self.assertTrue(r["allow_start"])

    def test_small_ask_absorbed_within_goodwill(self):
        r = self.gate(hours=1, goodwill_remaining=2)
        self.assertEqual(r["decision"], "absorb_goodwill")

    def test_small_ask_not_absorbed_when_goodwill_spent(self):
        r = self.gate(hours=1, goodwill_remaining=0)
        self.assertFalse(r["allow_start"])

    def test_urgency_does_not_waive_approval(self):
        r = self.gate(urgent=True)
        self.assertFalse(r["allow_start"])
        self.assertIn("does not waive", r["reason"])

    def test_milestone_delay_defers(self):
        r = self.gate(delays_milestone=True)
        self.assertEqual(r["decision"], "defer_to_next_phase")

    def test_big_ask_never_absorbed_even_with_goodwill(self):
        r = self.gate(hours=8, goodwill_remaining=10)
        self.assertFalse(r["allow_start"])


class OutputTests(unittest.TestCase):
    def test_change_order_math_and_exclusions(self):
        text = sg.change_order(ledger(), "CR-3")
        self.assertIn("960.00 USD", text)
        self.assertIn("2 working day", text)
        self.assertIn("Copywriting", text)
        self.assertIn("written approval", text)

    def test_change_order_refuses_absorbed(self):
        with self.assertRaises(sg.LedgerError):
            sg.change_order(ledger(), "CR-2")

    def test_change_order_unknown_id(self):
        with self.assertRaises(sg.LedgerError):
            sg.change_order(ledger(), "CR-404")

    def test_client_safe_report_hides_internal_numbers(self):
        text = sg.report(ledger(), client_safe=True)
        self.assertNotIn("given away", text)
        self.assertNotIn("Risk:", text)
        self.assertIn("awaiting a decision", text)

    def test_internal_report_shows_flags(self):
        self.assertIn("Risk: amber", sg.report(ledger()))


class CliTests(unittest.TestCase):
    def run_cli(self, data, *argv):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return sg.main([argv[0], str(path), *argv[1:]])

    def test_validate_ok(self):
        self.assertEqual(self.run_cli(ledger(), "validate"), 0)

    def test_assess_red_exits_3(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Unapproved rush work",
                                "estimated_hours": 3, "status": "done"}])
        self.assertEqual(self.run_cli(data, "assess"), 3)

    def test_invalid_ledger_exits_2(self):
        self.assertEqual(self.run_cli({"project": "x"}, "validate"), 2)

    def test_check_change_blocked_exits_3(self):
        self.assertEqual(sg.main(["check-change", "--hours", "5"]), 3)


if __name__ == "__main__":
    unittest.main()


class ReviewerRegressionTests(unittest.TestCase):
    """Regressions from the independent quality review (round 1)."""

    def test_approved_non_billable_counts_as_absorbed(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Approved free extra work",
                                "estimated_hours": 3, "status": "approved",
                                "billable": False, "approved_by": "Client"}])
        r = sg.assess(data)
        self.assertEqual(r["absorbed_hours"], 3)
        self.assertEqual(r["scope_creep_pct_of_contracted"], 3.0)

    def test_done_non_billable_is_goodwill_not_leakage(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Deliberate free fix done",
                                "estimated_hours": 2, "status": "done",
                                "billable": False}])
        r = sg.assess(data)
        self.assertEqual(r["absorbed_hours"], 2)
        self.assertEqual(r["unapproved_done_hours"], 0)
        self.assertNotEqual(r["risk"], "red")

    def test_zero_goodwill_cap_empty_project_is_green(self):
        r = sg.assess(ledger(changes=[], goodwill_hours_cap=0))
        self.assertEqual(r["risk"], "green")

    def test_check_change_rejects_zero_and_nan(self):
        for bad in (0, float("nan"), float("inf")):
            with self.assertRaises(sg.LedgerError):
                sg.check_change(hours=bad, in_scope=False,
                                written_approval=False, urgent=False,
                                delays_milestone=False, goodwill_remaining=0)

    def test_pending_aging_flag_with_as_of(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Waiting decision request",
                                "estimated_hours": 4, "status": "requested",
                                "requested_on": "2026-12-14"}])  # Monday
        r = sg.assess(data, as_of="2026-12-21")  # next Monday: 5 business days
        self.assertTrue(any("business days" in f for f in r["flags"]))
        fresh = sg.assess(data, as_of="2026-12-16")
        self.assertFalse(any("business days" in f for f in fresh["flags"]))

    def test_bad_requested_on_rejected(self):
        with self.assertRaises(sg.LedgerError):
            sg.validate_ledger(ledger(changes=[
                {"id": "CR-1", "title": "Some real change request",
                 "estimated_hours": 1, "status": "requested",
                 "requested_on": "14/12/2026"}]))

    def test_requested_without_billable_field_has_no_false_flag(self):
        r = sg.assess(ledger())  # CR-3 requested, no billable field
        self.assertFalse(any("non-billable" in f for f in r["flags"]))
        self.assertEqual(r["pending_hours"], 12)

    def test_change_order_refuses_non_billable(self):
        data = ledger(changes=[{"id": "CR-1", "title": "Approved free extra work",
                                "estimated_hours": 3, "status": "approved",
                                "billable": False, "approved_by": "Client"}])
        with self.assertRaises(sg.LedgerError):
            sg.change_order(data, "CR-1")
