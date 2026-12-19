import copy
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import no_show_rescue as nsr  # noqa: E402

AS_OF = datetime(2026, 12, 19, 9, 0)


def ledger():
    return {
        "business_slug": "demo-clinic",
        "appointments": [
            {"id": "a1", "service": "checkup", "starts_at": "2026-12-20T10:00",
             "booked_at": "2026-12-01T09:00", "duration_min": 45,
             "value_ils": 350, "status": "booked", "consent": True,
             "opted_out": False, "reminders_sent": 0, "first_visit": True,
             "previous_no_shows": 1},
            {"id": "a2", "service": "checkup", "starts_at": "2026-12-20T11:00",
             "booked_at": "2026-12-18T09:00", "duration_min": 45,
             "value_ils": 350, "status": "confirmed", "consent": True,
             "opted_out": False, "reminders_sent": 2, "first_visit": False,
             "previous_no_shows": 0},
            {"id": "a3", "service": "checkup", "starts_at": "2026-12-21T10:00",
             "booked_at": "2026-12-10T09:00", "duration_min": 45,
             "value_ils": 350, "status": "cancelled", "consent": True,
             "opted_out": False, "reminders_sent": 1, "first_visit": False,
             "previous_no_shows": 0},
            {"id": "a4", "service": "checkup", "starts_at": "2026-12-05T10:00",
             "booked_at": "2026-11-20T09:00", "duration_min": 45,
             "value_ils": 350, "status": "no_show", "consent": True,
             "opted_out": False, "reminders_sent": 3, "first_visit": False,
             "previous_no_shows": 0},
            {"id": "a5", "service": "checkup", "starts_at": "2026-12-06T10:00",
             "booked_at": "2026-12-01T09:00", "duration_min": 45,
             "value_ils": 350, "status": "completed", "consent": True,
             "opted_out": False, "reminders_sent": 2, "first_visit": False,
             "previous_no_shows": 0, "recovered": True},
        ],
        "waitlist": [
            {"id": "w1", "service": "checkup", "duration_min": 45,
             "consent": True, "opted_out": False,
             "waiting_since": "2026-12-12", "min_notice_hours": 4},
            {"id": "w2", "service": "checkup", "duration_min": 60,
             "consent": True, "opted_out": False,
             "waiting_since": "2026-12-01", "min_notice_hours": 4},
            {"id": "w3", "service": "checkup", "duration_min": 45,
             "consent": False, "opted_out": False,
             "waiting_since": "2026-12-01", "min_notice_hours": 0},
        ],
    }


class ValidateTests(unittest.TestCase):
    def test_valid_ledger(self):
        self.assertEqual(nsr.validate(ledger()), [])

    def test_pii_key_rejected_without_echo(self):
        bad = ledger()
        bad["appointments"][0]["customer_phone"] = "0501234567"
        errors = nsr.validate(bad)
        self.assertTrue(errors)
        self.assertNotIn("0501234567", " ".join(errors))

    def test_pii_value_rejected(self):
        bad = ledger()
        bad["appointments"][0]["service"] = "x@example.com"
        self.assertTrue(nsr.validate(bad))

    def test_duplicate_id_and_bad_status(self):
        bad = ledger()
        bad["appointments"][1]["id"] = "a1"
        bad["appointments"][1]["status"] = "maybe"
        errors = " ".join(nsr.validate(bad))
        self.assertIn("duplicated", errors)
        self.assertIn("unknown status", errors)


class RiskTests(unittest.TestCase):
    def test_high_risk_explained(self):
        r = nsr.risk(ledger()["appointments"][0], AS_OF)
        self.assertEqual(r["band"], "high")
        self.assertTrue(any("first_visit" in x for x in r["reasons"]))

    def test_low_risk_confirmed_regular(self):
        r = nsr.risk(ledger()["appointments"][1], AS_OF)
        self.assertEqual(r["band"], "low")
        self.assertLess(r["score"], 30)

    def test_score_capped(self):
        a = copy.deepcopy(ledger()["appointments"][0])
        a["previous_no_shows"] = 9
        self.assertLessEqual(nsr.risk(a, AS_OF)["score"], 100)


class GateTests(unittest.TestCase):
    def test_allows_clean_message(self):
        self.assertEqual(nsr.message_gate(True, False, 1, AS_OF), [])

    def test_blocks_no_consent_optout_cap(self):
        blocks = nsr.message_gate(False, True, 3, AS_OF)
        self.assertEqual(len(blocks), 3)

    def test_blocks_quiet_hours_and_threats(self):
        night = datetime(2026, 12, 19, 22, 30)
        blocks = nsr.message_gate(True, False, 0, night,
                                  deposit_threat=True, incentive=True)
        self.assertIn("quiet_hours_21_to_08", blocks)
        self.assertIn("deposit_threat_wording_forbidden", blocks)
        self.assertIn("incentive_for_showing_up_forbidden", blocks)


class PlanTests(unittest.TestCase):
    def test_confirm_stage_due_and_at_risk(self):
        out = nsr.plan(ledger(), AS_OF)
        ids = [a["id"] for a in out["send_now"]]
        self.assertIn("a1", ids)
        stage = next(a["stage"] for a in out["send_now"] if a["id"] == "a1")
        self.assertEqual(stage, "confirm_24h")
        self.assertIn("a1", [r["id"] for r in out["at_risk"]])

    def test_already_sent_stage_not_resent(self):
        out = nsr.plan(ledger(), AS_OF)
        self.assertNotIn("a2", [a["id"] for a in out["send_now"]])

    def test_quiet_hours_defers_not_sends(self):
        out = nsr.plan(ledger(), datetime(2026, 12, 19, 22, 0))
        self.assertEqual(out["send_now"], [])
        self.assertTrue(any("defer_until" in d
                            for d in out["deferred_or_blocked"]))

    def test_opted_out_blocked(self):
        led = ledger()
        led["appointments"][0]["opted_out"] = True
        out = nsr.plan(led, AS_OF)
        self.assertNotIn("a1", [a["id"] for a in out["send_now"]])
        self.assertTrue(any("customer_opted_out" in d.get("blocked", [])
                            for d in out["deferred_or_blocked"]))


class BackfillTests(unittest.TestCase):
    def test_ranked_one_offer_at_a_time(self):
        out = nsr.backfill(ledger(), "a3", AS_OF)
        self.assertEqual(out["ranked"][0]["id"], "w1")
        self.assertEqual(out["offer"]["to"], "w1")
        self.assertEqual(out["offer"]["action"], "send_offer_now")
        excluded = {e["id"]: e["why"] for e in out["excluded"]}
        self.assertEqual(excluded["w2"], "needs_longer_than_slot")
        self.assertEqual(excluded["w3"], "no_consent_or_opted_out")

    def test_active_slot_refused(self):
        self.assertIn("error", nsr.backfill(ledger(), "a1", AS_OF))

    def test_quiet_hours_defers_offer(self):
        out = nsr.backfill(ledger(), "a3", datetime(2026, 12, 19, 23, 0))
        self.assertEqual(out["offer"]["action"], "defer_offer")


class ReportTests(unittest.TestCase):
    def test_rates_carry_denominators(self):
        out = nsr.report(ledger(), "2026-12", AS_OF)
        self.assertEqual(out["resolved"], 2)
        self.assertEqual(out["no_show_rate"], {"n": 1, "of": 2, "pct": 50.0})
        self.assertTrue(out["small_sample_warning"])
        self.assertEqual(out["recovered_value_ils"], 350)

    def test_unconfirmed_within_24h_flagged(self):
        out = nsr.report(ledger(), "2026-12", AS_OF)
        self.assertNotIn("a1", out["unconfirmed_within_24h"])  # 25h away
        out2 = nsr.report(ledger(), "2026-12", datetime(2026, 12, 19, 11, 0))
        self.assertIn("a1", out2["unconfirmed_within_24h"])


if __name__ == "__main__":
    unittest.main()


class ReviewRegressionTests(unittest.TestCase):
    """Edge cases from the independent review round."""

    def test_late_booking_stage_not_resent(self):
        led = ledger()
        a = led["appointments"][0]
        a["stages_sent"] = ["confirm_24h"]; a["reminders_sent"] = 1
        out = nsr.plan(led, AS_OF)
        self.assertNotIn("a1", [x["id"] for x in out["send_now"]])

    def test_string_consent_rejected_and_gated(self):
        led = ledger(); led["appointments"][0]["consent"] = "false"
        self.assertTrue(nsr.validate(led))
        out = nsr.plan(led, AS_OF)
        self.assertNotIn("a1", [x["id"] for x in out["send_now"]])

    def test_pii_variants_rejected(self):
        for mutate in (
                lambda d: d["appointments"][0].update(name="x"),
                lambda d: d["appointments"][0].update(service="03-1234567"),
                lambda d: d["appointments"][0].update(service="+972-50-1234567"),
                lambda d: d["appointments"][0].update(service="123456789"),
                lambda d: d["appointments"][0].update(**{"x@example.com": 1})):
            led = ledger(); mutate(led)
            self.assertTrue(nsr.validate(led), mutate)

    def test_malformed_ledger_errors_not_crashes(self):
        led = ledger(); led["appointments"][0] = "oops"
        self.assertTrue(nsr.validate(led))
        led = ledger(); led["waitlist"] = {"w1": {}}
        self.assertTrue(nsr.validate(led))
        led = ledger(); led["waitlist"][0]["time_window"] = ["09:00"]
        self.assertTrue(nsr.validate(led))
        led = ledger()
        led["appointments"][0]["starts_at"] = "2026-12-20T10:00+02:00"
        self.assertTrue(nsr.validate(led))

    def test_backfill_no_offer_when_slot_before_quiet_end(self):
        led = ledger()
        led["appointments"][2]["starts_at"] = "2026-12-20T07:00"
        out = nsr.backfill(led, "a3", datetime(2026, 12, 19, 23, 0))
        self.assertEqual(out["offer"]["action"], "no_offer_possible")

    def test_backfill_expiry_never_past_slot_start(self):
        led = ledger()
        led["appointments"][2]["starts_at"] = "2026-12-19T09:10"
        led["waitlist"][0]["min_notice_hours"] = 0
        out = nsr.backfill(led, "a3", AS_OF)
        self.assertLessEqual(out["offer"]["expires_in_min"], 10)
        self.assertEqual(out["offer"]["warning"], "very_short_notice")

    def test_backfill_rerun_advances_queue(self):
        led = ledger()
        led["waitlist"][0]["last_offer_slot"] = "a3"
        led["waitlist"].append(
            {"id": "w4", "service": "any", "duration_min": 30,
             "consent": True, "opted_out": False,
             "waiting_since": "2026-12-18", "min_notice_hours": 49})
        out = nsr.backfill(led, "a3", AS_OF)  # notice is exactly 49h
        self.assertEqual(out["offer"]["to"], "w4")
        why = {e["id"]: e["why"] for e in out["excluded"]}
        self.assertEqual(why["w1"], "already_offered_this_slot")

    def test_offer_cap_excludes(self):
        led = ledger(); led["waitlist"][0]["offers_sent"] = 3
        out = nsr.backfill(led, "a3", AS_OF)
        why = {e["id"]: e["why"] for e in out["excluded"]}
        self.assertEqual(why["w1"], "offer_cap_reached_owner_review")

    def test_report_month_format_and_recovered_status(self):
        self.assertIn("error", nsr.report(ledger(), "2026-1", AS_OF))
        led = ledger(); led["appointments"][3]["recovered"] = True  # no_show
        out = nsr.report(led, "2026-12", AS_OF)
        self.assertEqual(out["recovered_slots"], 1)  # only completed a5

    def test_report_zero_resolved_pct_null(self):
        out = nsr.report(ledger(), "2027-01", AS_OF)
        self.assertIsNone(out["no_show_rate"]["pct"])
        self.assertTrue(out["small_sample_warning"])

    def test_overnight_time_window(self):
        self.assertTrue(nsr._in_window("23:30", ["22:00", "02:00"]))
        self.assertTrue(nsr._in_window("01:00", ["22:00", "02:00"]))
        self.assertFalse(nsr._in_window("12:00", ["22:00", "02:00"]))

    def test_quiet_hours_boundaries(self):
        self.assertTrue(nsr.in_quiet_hours(datetime(2026, 12, 19, 21, 0)))
        self.assertFalse(nsr.in_quiet_hours(datetime(2026, 12, 19, 8, 0)))
        self.assertFalse(nsr.in_quiet_hours(datetime(2026, 12, 19, 20, 59)))
