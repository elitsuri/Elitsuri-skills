"""Tests for charges/payments/refunds, claims, waitlist, home programs."""

import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(__file__), "..", "..", "..",
        "software-upload", "physiodesk-pro", "src"))

from physiodesk import PhysioService, Store  # noqa: E402
from physiodesk.errors import ConflictError, ValidationError  # noqa: E402

MONDAY = "2026-12-07"


def make_clinic():
    store = Store(":memory:")
    svc = PhysioService(store)
    ids = {
        "therapist": svc.add_therapist("Therapist A"),
        "room": svc.add_room("Room 1"),
        "treatment": svc.add_treatment_type("Session", 45, 25000),
        "patient": svc.add_patient("Patient One", insurer="Demo HMO"),
        "patient2": svc.add_patient("Patient Two"),
    }
    return store, svc, ids


class TestBilling(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_charge_vat_split(self):
        charge_id = self.svc.create_charge(
            self.ids["patient"], "Session", 11800)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual((charge["net_agorot"], charge["vat_agorot"]),
                         (10000, 1800))
        self.assertEqual(charge["status"], "open")
        self.assertEqual(charge["balance_agorot"], 11800)

    def test_partial_then_full_payment(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.record_payment(charge_id, 10000, method="card")
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["status"], "partial")
        self.assertEqual(charge["balance_agorot"], 15000)
        self.svc.record_payment(charge_id, 15000)
        self.assertEqual(self.svc.get_charge(charge_id)["status"], "paid")

    def test_overpay_blocked(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 10000)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(charge_id, 10001)

    def test_payment_validation(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 10000)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(charge_id, 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(charge_id, 100, method="gold")

    def test_refund_negative_entry(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.record_payment(charge_id, 25000)
        self.svc.record_refund(charge_id, 5000)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["paid_agorot"], 20000)
        self.assertEqual(charge["status"], "partial")
        payments = self.svc.list_payments(charge_id)
        self.assertEqual([p["amount_agorot"] for p in payments],
                         [25000, -5000])

    def test_refund_more_than_paid_blocked(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.record_payment(charge_id, 10000)
        with self.assertRaises(ConflictError):
            self.svc.record_refund(charge_id, 10001)

    def test_void_unpaid_charge(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.void_charge(charge_id)
        self.assertEqual(self.svc.get_charge(charge_id)["status"], "void")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(charge_id, 100)

    def test_void_paid_charge_blocked(self):
        charge_id = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.record_payment(charge_id, 100)
        with self.assertRaises(ConflictError):
            self.svc.void_charge(charge_id)

    def test_void_package_charge_deactivates_package(self):
        bought = self.svc.buy_package(self.ids["patient"], "Pack", 5, 100000)
        self.svc.void_charge(bought["charge_id"])
        self.assertEqual(
            self.svc.get_package(bought["package_id"])["active"], 0)


class TestClaims(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.plan = self.svc.add_plan(self.ids["patient"], "Knee rehab", 12)

    def tearDown(self):
        self.store.close()

    def use_sessions(self, count):
        for index in range(count):
            appt = self.svc.book_appointment(
                self.ids["patient"], self.ids["therapist"],
                self.ids["treatment"], f"{MONDAY} {9 + index:02d}:00",
                room_id=self.ids["room"], plan_id=self.plan)
            self.svc.complete_appointment(appt, create_charge=False)

    def test_claim_defaults_insurer_from_patient(self):
        claim_id = self.svc.create_claim(self.plan, 12, rate_agorot=18000)
        claim = self.svc.get_claim(claim_id)
        self.assertEqual(claim["insurer"], "Demo HMO")
        self.assertEqual(claim["status"], "draft")
        self.assertEqual(claim["claim_amount_agorot"], 0)

    def test_claim_amount_capped_at_approved(self):
        self.use_sessions(3)
        claim_id = self.svc.create_claim(
            self.plan, 2, rate_agorot=18000, copay_agorot=4000)
        claim = self.svc.get_claim(claim_id)
        self.assertEqual(claim["sessions_used"], 3)
        self.assertEqual(claim["sessions_remaining_approved"], 0)
        self.assertEqual(claim["claim_amount_agorot"], 36000)
        self.assertEqual(claim["copay_total_agorot"], 8000)

    def test_claim_lifecycle(self):
        claim_id = self.svc.create_claim(self.plan, 12)
        self.svc.set_claim_status(claim_id, "submitted")
        self.svc.set_claim_status(claim_id, "approved")
        claim = self.svc.set_claim_status(claim_id, "paid")
        self.assertEqual(claim["status"], "paid")

    def test_claim_illegal_transition(self):
        claim_id = self.svc.create_claim(self.plan, 12)
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim_id, "paid")
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim_id, "approved")

    def test_claim_rejected_can_resubmit(self):
        claim_id = self.svc.create_claim(self.plan, 12)
        self.svc.set_claim_status(claim_id, "submitted")
        self.svc.set_claim_status(claim_id, "rejected")
        claim = self.svc.set_claim_status(claim_id, "submitted")
        self.assertEqual(claim["status"], "submitted")


class TestWaitlist(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_cancel_offers_waitlist(self):
        appt = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            f"{MONDAY} 09:00", room_id=self.ids["room"])
        entry = self.svc.add_waitlist(
            self.ids["patient2"], self.ids["treatment"], MONDAY,
            therapist_id=self.ids["therapist"])
        result = self.svc.cancel_appointment(appt, at="2026-12-04 09:00")
        self.assertIsNotNone(result["waitlist_offer"])
        self.assertEqual(result["waitlist_offer"]["id"], entry)
        offered = self.svc.list_waitlist(status="offered")
        self.assertEqual(len(offered), 1)

    def test_no_offer_for_other_date(self):
        appt = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            f"{MONDAY} 09:00", room_id=self.ids["room"])
        self.svc.add_waitlist(
            self.ids["patient2"], self.ids["treatment"], "2026-12-08")
        result = self.svc.cancel_appointment(appt, at="2026-12-04 09:00")
        self.assertIsNone(result["waitlist_offer"])

    def test_promote_waitlist_books(self):
        entry = self.svc.add_waitlist(
            self.ids["patient2"], self.ids["treatment"], MONDAY)
        appt_id = self.svc.promote_waitlist(
            entry, f"{MONDAY} 10:00", self.ids["therapist"],
            room_id=self.ids["room"])
        appt = self.svc.get_appointment(appt_id)
        self.assertEqual(appt["patient_id"], self.ids["patient2"])
        self.assertEqual(self.svc.list_waitlist(status="booked")[0]["id"],
                         entry)

    def test_promote_twice_blocked(self):
        entry = self.svc.add_waitlist(
            self.ids["patient2"], self.ids["treatment"], MONDAY)
        self.svc.promote_waitlist(entry, f"{MONDAY} 10:00",
                                  self.ids["therapist"],
                                  room_id=self.ids["room"])
        with self.assertRaises(ConflictError):
            self.svc.promote_waitlist(entry, f"{MONDAY} 12:00",
                                      self.ids["therapist"],
                                      room_id=self.ids["room"])


class TestHomePrograms(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.exercise = self.svc.add_exercise("Squats", body_area="Legs")

    def tearDown(self):
        self.store.close()

    def test_assign_and_adherence(self):
        program_id = self.svc.assign_home_program(
            self.ids["patient"], "Leg program",
            [{"exercise_id": self.exercise, "sets": 3, "reps": 12,
              "frequency_per_week": 5}])
        program = self.svc.get_home_program(program_id)
        item = program["items"][0]
        self.assertEqual(item["exercise_name"], "Squats")
        self.assertIsNone(item["adherence_pct"])
        self.svc.log_adherence(item["id"], MONDAY, 4, 5)
        self.svc.log_adherence(item["id"], "2026-12-14", 5, 5)
        program = self.svc.get_home_program(program_id)
        self.assertEqual(program["items"][0]["adherence_pct"], 90.0)

    def test_assign_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.assign_home_program(self.ids["patient"], "Empty", [])
        with self.assertRaises(ValidationError):
            self.svc.assign_home_program(
                self.ids["patient"], "Bad",
                [{"exercise_id": self.exercise, "sets": 0}])

    def test_adherence_validation(self):
        program_id = self.svc.assign_home_program(
            self.ids["patient"], "P", [{"exercise_id": self.exercise}])
        item_id = self.svc.get_home_program(program_id)["items"][0]["id"]
        with self.assertRaises(ValidationError):
            self.svc.log_adherence(item_id, MONDAY, 6, 5)


if __name__ == "__main__":
    unittest.main()
