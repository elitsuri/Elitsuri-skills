"""Tests for domain helpers, scheduling, plans and packages.

The product source lives in ~/workspace/software-upload/physiodesk-pro
(the packaged deliverable); tests import it from there.
"""

import os
import sys
import unittest
from datetime import date

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(__file__), "..", "..", "..",
        "software-upload", "physiodesk-pro", "src"))

from physiodesk import PhysioService, Store, vat_split  # noqa: E402
from physiodesk.domain import (  # noqa: E402
    overlaps,
    parse_datetime,
    progress_percent,
    validate_working_hours,
    within_working_hours,
    working_minutes,
)
from physiodesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    PhysioError,
    ValidationError,
)

MONDAY = "2026-12-07"
FRIDAY = "2026-12-11"
SATURDAY = "2026-12-12"


def make_clinic():
    store = Store(":memory:")
    svc = PhysioService(store)
    ids = {}
    ids["therapist"] = svc.add_therapist("Therapist A", license_no="L1")
    ids["therapist2"] = svc.add_therapist("Therapist B", license_no="L2")
    ids["room"] = svc.add_room("Room 1")
    ids["room2"] = svc.add_room("Room 2")
    ids["treatment"] = svc.add_treatment_type("Session", 45, 25000)
    ids["patient"] = svc.add_patient("Patient One", phone="050-1111111")
    ids["patient2"] = svc.add_patient("Patient Two", phone="050-2222222")
    return store, svc, ids


class TestErrorsAndDomain(unittest.TestCase):
    def test_error_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, PhysioError))

    def test_vat_split_exact(self):
        self.assertEqual(vat_split(11800), (10000, 1800))
        self.assertEqual(vat_split(25000), (21186, 3814))
        self.assertEqual(vat_split(0), (0, 0))
        self.assertEqual(vat_split(1), (1, 0))

    def test_vat_split_always_sums(self):
        for gross in range(0, 5000, 7):
            net, vat = vat_split(gross)
            self.assertEqual(net + vat, gross)

    def test_vat_split_negative_refund(self):
        net, vat = vat_split(-11800)
        self.assertEqual((net, vat), (-10000, -1800))

    def test_vat_split_rejects_float(self):
        with self.assertRaises(ValidationError):
            vat_split(10.5)

    def test_overlaps_half_open(self):
        self.assertTrue(overlaps("2026-12-07 09:00", "2026-12-07 09:45",
                                 "2026-12-07 09:30", "2026-12-07 10:00"))
        self.assertFalse(overlaps("2026-12-07 09:00", "2026-12-07 09:45",
                                  "2026-12-07 09:45", "2026-12-07 10:30"))

    def test_parse_datetime_bad(self):
        with self.assertRaises(ValidationError):
            parse_datetime("not a date")

    def test_working_hours_validation(self):
        with self.assertRaises(ValidationError):
            validate_working_hours({"0": "18:00-08:00"})
        with self.assertRaises(ValidationError):
            validate_working_hours({"9": "08:00-18:00"})
        with self.assertRaises(ValidationError):
            validate_working_hours("not json")

    def test_within_working_hours(self):
        hours = validate_working_hours(None)
        self.assertTrue(within_working_hours(
            hours, parse_datetime(f"{MONDAY} 09:00"),
            parse_datetime(f"{MONDAY} 09:45")))
        self.assertFalse(within_working_hours(
            hours, parse_datetime(f"{SATURDAY} 09:00"),
            parse_datetime(f"{SATURDAY} 09:45")))
        self.assertFalse(within_working_hours(
            hours, parse_datetime(f"{FRIDAY} 12:30"),
            parse_datetime(f"{FRIDAY} 13:15")))

    def test_working_minutes(self):
        hours = validate_working_hours(None)
        # Mon-Thu 600 each + Fri 300 = 2700 for Mon 2026-12-07..Fri.
        self.assertEqual(
            working_minutes(hours, date(2027, 1, 4), date(2027, 1, 8)), 2700)

    def test_progress_percent(self):
        self.assertEqual(progress_percent(8, 2, 5, None, None, None), 50.0)
        self.assertEqual(progress_percent(8, 2, 2, 90, 170, 170), 100.0)
        self.assertEqual(progress_percent(8, 2, 9, None, None, None), 0.0)
        self.assertIsNone(progress_percent(None, None, None, None, None, None))


class TestPatientsTherapists(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_add_and_get_patient(self):
        patient = self.svc.get_patient(self.ids["patient"])
        self.assertEqual(patient["name"], "Patient One")
        self.assertEqual(patient["active"], 1)

    def test_patient_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_patient("")
        with self.assertRaises(ValidationError):
            self.svc.add_patient("X", phone="call me maybe")
        with self.assertRaises(ValidationError):
            self.svc.add_patient("X", birth_year=1800)

    def test_missing_patient(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_patient(9999)

    def test_therapist_default_hours(self):
        therapist = self.svc.get_therapist(self.ids["therapist"])
        self.assertEqual(therapist["working_hours"]["6"], "08:00-18:00")
        self.assertNotIn("5", therapist["working_hours"])

    def test_treatment_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_treatment_type("Bad", 0, 1000)
        with self.assertRaises(ValidationError):
            self.svc.add_treatment_type("Bad", 30, -5)


class TestScheduling(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def book(self, start=f"{MONDAY} 09:00", **overrides):
        kwargs = dict(
            patient_id=self.ids["patient"],
            therapist_id=self.ids["therapist"],
            treatment_type_id=self.ids["treatment"],
            start_at=start,
            room_id=self.ids["room"],
        )
        kwargs.update(overrides)
        return self.svc.book_appointment(**kwargs)

    def test_book_ok(self):
        appt_id = self.book()
        appt = self.svc.get_appointment(appt_id)
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["end_at"], f"{MONDAY}T09:45:00")
        self.assertEqual(appt["price_agorot"], 25000)

    def test_therapist_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start=f"{MONDAY} 09:30",
                      patient_id=self.ids["patient2"],
                      room_id=self.ids["room2"])

    def test_room_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start=f"{MONDAY} 09:30",
                      patient_id=self.ids["patient2"],
                      therapist_id=self.ids["therapist2"])

    def test_patient_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start=f"{MONDAY} 09:30",
                      therapist_id=self.ids["therapist2"],
                      room_id=self.ids["room2"])

    def test_back_to_back_allowed(self):
        self.book()
        self.book(start=f"{MONDAY} 09:45")

    def test_outside_working_hours_evening(self):
        with self.assertRaises(ConflictError):
            self.book(start=f"{MONDAY} 17:30")

    def test_saturday_closed(self):
        with self.assertRaises(ConflictError):
            self.book(start=f"{SATURDAY} 09:00")

    def test_friday_short_day(self):
        self.book(start=f"{FRIDAY} 12:00")
        with self.assertRaises(ConflictError):
            self.book(start=f"{FRIDAY} 12:30",
                      patient_id=self.ids["patient2"],
                      therapist_id=self.ids["therapist2"],
                      room_id=self.ids["room2"])

    def test_room_required(self):
        with self.assertRaises(ValidationError):
            self.book(room_id=None)

    def test_no_room_treatment(self):
        tele = self.svc.add_treatment_type(
            "Tele-rehab", 30, 15000, requires_room=False)
        appt_id = self.book(treatment_type_id=tele, room_id=None)
        self.assertIsNone(self.svc.get_appointment(appt_id)["room_id"])

    def test_cancel_frees_slot(self):
        appt_id = self.book()
        result = self.svc.cancel_appointment(
            appt_id, at="2026-12-04 09:00")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["fee_agorot"], 0)
        self.book()  # same slot again

    def test_late_cancel_fee(self):
        appt_id = self.book()
        result = self.svc.cancel_appointment(
            appt_id, at=f"{MONDAY} 08:00")  # 1h before -> late
        self.assertEqual(result["status"], "late_cancel")
        self.assertEqual(result["fee_agorot"], 12500)  # 50% of 25000
        charge = self.svc.get_charge(result["charge_id"])
        self.assertEqual(charge["gross_agorot"], 12500)
        self.assertEqual(charge["net_agorot"] + charge["vat_agorot"], 12500)

    def test_late_cancel_fee_override_zero(self):
        appt_id = self.book()
        result = self.svc.cancel_appointment(
            appt_id, at=f"{MONDAY} 08:00", fee_agorot=0)
        self.assertEqual(result["fee_agorot"], 0)
        self.assertIsNone(result["charge_id"])

    def test_no_show_fee(self):
        appt_id = self.book()
        result = self.svc.mark_no_show(appt_id)
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(result["fee_agorot"], 12500)

    def test_check_in_and_complete(self):
        appt_id = self.book()
        self.svc.check_in(appt_id)
        result = self.svc.complete_appointment(appt_id)
        self.assertEqual(result["status"], "completed")
        charge = self.svc.get_charge(result["charge_id"])
        self.assertEqual(charge["gross_agorot"], 25000)
        self.assertEqual((charge["net_agorot"], charge["vat_agorot"]),
                         (21186, 3814))

    def test_complete_twice_blocked(self):
        appt_id = self.book()
        self.svc.complete_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt_id)

    def test_cancel_completed_blocked(self):
        appt_id = self.book()
        self.svc.complete_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(appt_id)

    def test_reschedule(self):
        appt_id = self.book()
        self.svc.reschedule_appointment(appt_id, f"{MONDAY} 11:00")
        self.assertEqual(self.svc.get_appointment(appt_id)["start_at"],
                         f"{MONDAY}T11:00:00")

    def test_reschedule_into_conflict(self):
        self.book()
        other = self.book(start=f"{MONDAY} 11:00",
                          patient_id=self.ids["patient2"])
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(other, f"{MONDAY} 09:15")

    def test_inactive_patient_cannot_book(self):
        self.svc.set_patient_active(self.ids["patient"], False)
        with self.assertRaises(ConflictError):
            self.book()


class TestPlansAndPackages(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.plan = self.svc.add_plan(
            self.ids["patient"], "Back pain", 2,
            therapist_id=self.ids["therapist"],
            intake_pain=8, goal_pain=2, intake_rom_deg=90, goal_rom_deg=170)

    def tearDown(self):
        self.store.close()

    def book_and_complete(self, start, **kwargs):
        appt_id = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            start, room_id=self.ids["room"], plan_id=self.plan)
        return self.svc.complete_appointment(appt_id, **kwargs)

    def test_plan_initial_state(self):
        plan = self.svc.get_plan(self.plan)
        self.assertEqual(plan["remaining_sessions"], 2)
        self.assertEqual(plan["progress_pct"], 0.0)
        self.assertEqual(plan["latest_pain"], 8)

    def test_plan_session_consumption_and_completion(self):
        self.book_and_complete(f"{MONDAY} 09:00")
        plan = self.svc.get_plan(self.plan)
        self.assertEqual((plan["used_sessions"], plan["status"]), (1, "active"))
        result = self.book_and_complete(f"{MONDAY} 11:00")
        self.assertTrue(result["plan_completed"])
        plan = self.svc.get_plan(self.plan)
        self.assertEqual((plan["used_sessions"], plan["status"]),
                         (2, "completed"))
        self.assertEqual(plan["remaining_sessions"], 0)

    def test_book_against_completed_plan_blocked(self):
        self.book_and_complete(f"{MONDAY} 09:00")
        self.book_and_complete(f"{MONDAY} 11:00")
        with self.assertRaises(ConflictError):
            self.svc.book_appointment(
                self.ids["patient"], self.ids["therapist"],
                self.ids["treatment"], f"{MONDAY} 13:00",
                room_id=self.ids["room"], plan_id=self.plan)

    def test_plan_wrong_patient(self):
        with self.assertRaises(ConflictError):
            self.svc.book_appointment(
                self.ids["patient2"], self.ids["therapist"],
                self.ids["treatment"], f"{MONDAY} 09:00",
                room_id=self.ids["room"], plan_id=self.plan)

    def test_record_outcome_progress(self):
        plan = self.svc.record_outcome(self.plan, pain=5, rom_deg=130)
        # pain: (8-5)/(8-2)=50%; rom: (130-90)/(170-90)=50%
        self.assertEqual(plan["progress_pct"], 50.0)
        self.assertEqual(plan["pain_improvement"], 3)

    def test_outcome_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.record_outcome(self.plan, pain=11)
        with self.assertRaises(ValidationError):
            self.svc.record_outcome(self.plan)

    def test_session_note_feeds_plan(self):
        appt_id = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            f"{MONDAY} 09:00", room_id=self.ids["room"], plan_id=self.plan)
        self.svc.complete_appointment(appt_id)
        self.svc.add_session_note(
            appt_id, subjective="Better", pain_before=8, pain_after=4,
            rom_deg=140, adherence_pct=75)
        plan = self.svc.get_plan(self.plan)
        self.assertEqual(plan["latest_pain"], 4)
        self.assertEqual(plan["latest_rom_deg"], 140)

    def test_session_note_validation(self):
        appt_id = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            f"{MONDAY} 09:00", room_id=self.ids["room"])
        self.svc.complete_appointment(appt_id)
        with self.assertRaises(ValidationError):
            self.svc.add_session_note(appt_id, adherence_pct=101)

    def test_package_buy_creates_charge(self):
        result = self.svc.buy_package(
            self.ids["patient"], "10-pack", 10, 220000,
            treatment_type_id=self.ids["treatment"],
            expires_on="2027-12-31")
        package = self.svc.get_package(result["package_id"])
        self.assertEqual(package["remaining_sessions"], 10)
        charge = self.svc.get_charge(result["charge_id"])
        self.assertEqual(charge["gross_agorot"], 220000)

    def test_package_consumption_no_charge(self):
        bought = self.svc.buy_package(
            self.ids["patient"], "2-pack", 2, 44000,
            treatment_type_id=self.ids["treatment"],
            expires_on="2027-12-31")
        result = self.book_and_complete(
            f"{MONDAY} 09:00", package_id=bought["package_id"])
        self.assertIsNone(result["charge_id"])
        package = self.svc.get_package(bought["package_id"])
        self.assertEqual(package["remaining_sessions"], 1)

    def test_package_expired_blocked(self):
        bought = self.svc.buy_package(
            self.ids["patient"], "Old pack", 5, 100000,
            purchased_on="2026-01-01", expires_on="2026-06-01")
        with self.assertRaises(ConflictError):
            self.book_and_complete(f"{MONDAY} 09:00",
                                   package_id=bought["package_id"])

    def test_package_exhausted_blocked(self):
        bought = self.svc.buy_package(
            self.ids["patient"], "1-pack", 1, 22000,
            expires_on="2027-12-31")
        self.book_and_complete(f"{MONDAY} 09:00",
                               package_id=bought["package_id"])
        with self.assertRaises(ConflictError):
            self.book_and_complete(f"{MONDAY} 11:00",
                                   package_id=bought["package_id"])

    def test_package_wrong_patient_blocked(self):
        bought = self.svc.buy_package(
            self.ids["patient2"], "Other pack", 5, 100000,
            expires_on="2027-12-31")
        with self.assertRaises(ConflictError):
            self.book_and_complete(f"{MONDAY} 09:00",
                                   package_id=bought["package_id"])


if __name__ == "__main__":
    unittest.main()
