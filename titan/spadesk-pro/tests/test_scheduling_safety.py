"""Booking conflicts, safety rules, couples, check-in/completion."""
import unittest
from datetime import datetime

from helpers import ALL_DAYS, SpaTestCase
from spadesk.errors import ConflictError, NotFoundError, ValidationError

TUE10 = "2026-02-03T10:00:00"


class BookingTests(SpaTestCase):
    def test_book_basic(self):
        appt = self.book()
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["ends_at"], "2026-02-03T11:00:00")
        self.assertEqual(appt["buffer_end_at"], "2026-02-03T11:15:00")
        self.assertEqual(appt["invoice"]["net_cents"], 28000)
    def test_book_in_past(self):
        with self.assertRaises(ConflictError):
            self.book(starts_at="2026-02-02T08:00:00")
    def test_book_beyond_horizon(self):
        with self.assertRaises(ConflictError):
            self.book(starts_at="2027-06-01T10:00:00")
    def test_book_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(9999, self.swedish["id"],
                                      self.massage_room["id"],
                                      self.maya["id"], TUE10)
    def test_inactive_service(self):
        self.svc.set_service_active(self.swedish["id"], False)
        with self.assertRaises(ConflictError):
            self.book()
    def test_inactive_room(self):
        self.svc.set_room_active(self.massage_room["id"], False)
        with self.assertRaises(ConflictError):
            self.book()
    def test_paused_client_cannot_book(self):
        with self.assertRaises(ConflictError):
            self.book(client=self.client(status="paused"))
    def test_left_therapist_cannot_book(self):
        self.svc.update_therapist(self.maya["id"], status="left")
        with self.assertRaises(ConflictError):
            self.book()
    def test_on_leave_therapist_cannot_book(self):
        self.svc.update_therapist(self.maya["id"], status="on_leave")
        with self.assertRaises(ConflictError):
            self.book()
    def test_wrong_room_type(self):
        with self.assertRaises(ConflictError):
            self.book(room=self.facial_room)
    def test_wet_treatment_needs_wet_room(self):
        scrub = self.svc.add_service(
            "Salt Scrub 45", 45, 24000, required_specialty="scrub",
            room_type="wet")
        with self.assertRaises(ConflictError):
            self.book(service=scrub, therapist=self.adam)
        appt = self.book(service=scrub, therapist=self.adam,
                         room=self.wet_room)
        self.assertEqual(appt["status"], "booked")
    def test_missing_specialty(self):
        with self.assertRaises(ConflictError):
            self.book(service=self.facial, room=self.facial_room,
                      therapist=self.maya)
    def test_therapist_unavailable_day(self):
        self.svc.update_therapist(
            self.maya["id"],
            availability={"monday": [["08:00", "20:00"]]})
        with self.assertRaises(ConflictError):
            self.book()  # Tuesday
    def test_therapist_unavailable_hour(self):
        with self.assertRaises(ConflictError):
            self.book(starts_at="2026-02-03T19:30:00")
    def test_buffer_may_run_past_close(self):
        # Treatment ends 20:00, cleanup buffer after hours is allowed.
        appt = self.book(starts_at="2026-02-03T19:00:00")
        self.assertEqual(appt["buffer_end_at"], "2026-02-03T20:15:00")
    def test_past_midnight_rejected(self):
        night = self.svc.add_therapist(
            "Night Owl", ["swedish"],
            availability={"tuesday": [["20:00", "24:00"]]})
        with self.assertRaises(ConflictError):
            self.book(therapist=night, starts_at="2026-02-03T23:30:00")
    def test_addon_extends_duration_and_price(self):
        addon = self.svc.add_addon("Scalp 15", 6000,
                                   duration_minutes=15)
        appt = self.book(addon_ids=[addon["id"]])
        self.assertEqual(appt["ends_at"], "2026-02-03T11:15:00")
        self.assertEqual(appt["buffer_end_at"], "2026-02-03T11:30:00")
        self.assertEqual(appt["invoice"]["net_cents"], 34000)
        self.assertEqual(len(appt["addons"]), 1)
    def test_addon_allergy_blocked(self):
        addon = self.svc.add_addon("Lavender Oil", 4000,
                                   allergen_tags=["lavender"])
        client = self.client(allergies=["lavender"])
        with self.assertRaises(ConflictError):
            self.book(client=client, addon_ids=[addon["id"]])
    def test_addon_duplicate_rejected(self):
        addon = self.svc.add_addon("Tea", 1000)
        with self.assertRaises(ValidationError):
            self.book(addon_ids=[addon["id"], addon["id"]])
    def test_inactive_addon(self):
        addon = self.svc.add_addon("Tea", 1000)
        self.svc.set_addon_active(addon["id"], False)
        with self.assertRaises(ConflictError):
            self.book(addon_ids=[addon["id"]])
    def test_second_therapist_on_solo_rejected(self):
        with self.assertRaises(ConflictError):
            self.book(therapist2_id=self.sara["id"])
    def test_partner_on_solo_rejected(self):
        with self.assertRaises(ConflictError):
            self.book(partner_client_id=self.client()["id"])


class ConflictTests(SpaTestCase):
    def test_room_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(therapist=self.noa)
    def test_therapist_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(room=self.massage_room2)
    def test_client_conflict(self):
        client = self.client()
        self.book(client=client)
        with self.assertRaises(ConflictError):
            self.book(client=client, room=self.massage_room2,
                      therapist=self.noa)
    def test_buffer_blocks_next_booking(self):
        self.book()  # 10:00-11:00 + buffer to 11:15
        with self.assertRaises(ConflictError):
            self.book(starts_at="2026-02-03T11:10:00")
    def test_booking_at_buffer_end_ok(self):
        self.book()
        appt = self.book(starts_at="2026-02-03T11:15:00")
        self.assertEqual(appt["status"], "booked")
    def test_booking_ending_at_next_start_ok(self):
        self.book(starts_at="2026-02-03T12:00:00")
        # 10:45 + 60m + 15m buffer = 12:00 exactly.
        appt = self.book(starts_at="2026-02-03T10:45:00")
        self.assertEqual(appt["buffer_end_at"], "2026-02-03T12:00:00")
    def test_cancelled_slot_frees_up(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"], promote_waitlist=False)
        again = self.book()
        self.assertEqual(again["status"], "booked")
    def test_completed_still_blocks(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(appt["id"], now=datetime(2026, 2, 2, 9, 30))
        self.svc.complete_appointment(
            appt["id"], now=datetime(2026, 2, 2, 11, 0))
        with self.assertRaises(ConflictError):
            self.book(starts_at="2026-02-02T10:30:00",
                      now=datetime(2026, 2, 2, 9, 0))


class SafetyTests(SpaTestCase):
    def test_consent_missing_blocked(self):
        client = self.svc.add_client("No Consent")
        with self.assertRaises(ConflictError):
            self.book(client=client)
    def test_consent_expired_blocked(self):
        client = self.client(consent_signed_on="2024-01-01",
                             consent_expires_on="2026-02-02")
        with self.assertRaises(ConflictError):
            self.book(client=client)  # appointment 2026-02-03
    def test_consent_expires_on_appointment_day_ok(self):
        client = self.client(consent_signed_on="2024-01-01",
                             consent_expires_on="2026-02-03")
        self.assertEqual(self.book(client=client)["status"], "booked")
    def test_consent_not_required_setting(self):
        self.svc.set_settings({"consent_required": 0})
        client = self.svc.add_client("No Consent")
        self.assertEqual(self.book(client=client)["status"], "booked")
    def test_heat_blocked_for_hypertension(self):
        client = self.client(health_flags=["hypertension"])
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.hammam,
                      room=self.hammam_room, therapist=self.adam)
    def test_heat_blocked_for_pregnant(self):
        client = self.client(pregnant=True)
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.hammam,
                      room=self.hammam_room, therapist=self.adam)
    def test_deep_blocked_for_pregnant(self):
        client = self.client(pregnant=True)
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.deep)
    def test_deep_blocked_for_blood_thinners(self):
        client = self.client(health_flags=["blood_thinners"])
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.deep)
    def test_explicit_contraindication(self):
        wrap = self.svc.add_service(
            "Algae Wrap", 60, 30000, room_type="wet",
            contraindicated_flags=["skin_condition"])
        client = self.client(health_flags=["skin_condition"])
        with self.assertRaises(ConflictError):
            self.book(client=client, service=wrap, room=self.wet_room,
                      therapist=self.adam)
    def test_swedish_ok_for_pregnant(self):
        client = self.client(pregnant=True)
        self.assertEqual(self.book(client=client)["status"], "booked")
    def test_prenatal_requires_pregnancy(self):
        with self.assertRaises(ConflictError):
            self.book(service=self.prenatal, therapist=self.noa)
    def test_prenatal_happy_path(self):
        client = self.client(pregnant=True)
        appt = self.book(client=client, service=self.prenatal,
                         therapist=self.noa)
        self.assertEqual(appt["status"], "booked")
    def test_prenatal_requires_certification(self):
        uncertified = self.svc.add_therapist(
            "Uma", ["prenatal"], availability=ALL_DAYS)
        client = self.client(pregnant=True)
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.prenatal,
                      therapist=uncertified)
    def test_prenatal_expired_certification(self):
        expired = self.svc.add_therapist(
            "Eve", ["prenatal"], availability=ALL_DAYS)
        self.svc.add_certification(
            expired["id"], "Prenatal Massage Certification",
            issued_on="2020-01-01", expires_on="2026-02-02")
        client = self.client(pregnant=True)
        with self.assertRaises(ConflictError):
            self.book(client=client, service=self.prenatal,
                      therapist=expired)
    def test_required_certification_generic(self):
        stone = self.svc.add_service(
            "Hot Stone 60", 60, 32000,
            required_specialty="hot_stone",
            required_certification="hot stone", room_type="massage",
            is_heat=True)
        with self.assertRaises(ConflictError):
            self.book(service=stone)
        self.svc.add_certification(self.maya["id"],
                                   "Hot Stone Therapy",
                                   expires_on="2028-01-01")
        self.assertEqual(self.book(service=stone)["status"], "booked")


class CouplesTests(SpaTestCase):
    def book_couples(self, **kwargs):
        kwargs.setdefault("service", self.couples)
        kwargs.setdefault("room", self.couples_room)
        kwargs.setdefault("therapist", self.adam)
        kwargs.setdefault("therapist2_id", self.sara["id"])
        return self.book(**kwargs)
    def test_couples_happy_path(self):
        partner = self.client()
        appt = self.book_couples(partner_client_id=partner["id"])
        self.assertEqual(appt["therapist2_id"], self.sara["id"])
        self.assertEqual(appt["partner_client_id"], partner["id"])
    def test_couples_needs_two_therapists(self):
        with self.assertRaises(ConflictError):
            self.book(service=self.couples, room=self.couples_room,
                      therapist=self.adam)
    def test_couples_same_therapist_twice(self):
        with self.assertRaises(ValidationError):
            self.book_couples(therapist2_id=self.adam["id"])
    def test_couples_wrong_room(self):
        with self.assertRaises(ConflictError):
            self.book_couples(room=self.massage_room)
    def test_couples_partner_same_as_client(self):
        client = self.client()
        with self.assertRaises(ValidationError):
            self.book_couples(client=client,
                              partner_client_id=client["id"])
    def test_couples_partner_contraindicated(self):
        # Heat couples treatment, partner hypertensive.
        heat_couples = self.svc.add_service(
            "Couples Hammam", 60, 60000,
            required_specialty="couples", room_type="couples",
            is_couples=True, is_heat=True)
        partner = self.client(health_flags=["hypertension"])
        with self.assertRaises(ConflictError):
            self.book_couples(service=heat_couples,
                              partner_client_id=partner["id"])
    def test_couples_second_therapist_conflict_atomic(self):
        # Sara busy solo at 10:00; couples booking must fail whole.
        self.book(therapist=self.sara)
        before = len(self.svc.list_appointments())
        invoices_before = len(self.svc.list_invoices())
        with self.assertRaises(ConflictError):
            self.book_couples()
        self.assertEqual(len(self.svc.list_appointments()), before)
        self.assertEqual(len(self.svc.list_invoices()),
                         invoices_before)
    def test_couples_blocks_both_therapists(self):
        self.book_couples()
        with self.assertRaises(ConflictError):
            self.book(therapist=self.sara, room=self.massage_room)
    def test_couples_blocks_partner_client(self):
        partner = self.client()
        self.book_couples(partner_client_id=partner["id"])
        with self.assertRaises(ConflictError):
            self.book(client=partner, room=self.massage_room,
                      therapist=self.maya)


class LifecycleTests(SpaTestCase):
    def test_check_in_and_complete(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        checked = self.svc.check_in(
            appt["id"], now=datetime(2026, 2, 2, 9, 30))
        self.assertEqual(checked["status"], "checked_in")
        done = self.svc.complete_appointment(
            appt["id"], now=datetime(2026, 2, 2, 11, 0))
        self.assertEqual(done["status"], "completed")
    def test_check_in_too_early(self):
        appt = self.book()  # tomorrow
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"])
    def test_check_in_after_slot(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 11, 30))
    def test_complete_requires_check_in(self):
        appt = self.book()
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt["id"])
    def test_cancel_checked_in_rejected(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(appt["id"], now=datetime(2026, 2, 2, 9, 30))
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(appt["id"])
    def test_double_check_in_rejected(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(appt["id"], now=datetime(2026, 2, 2, 9, 30))
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 9, 45))
    def test_list_filters(self):
        client = self.client()
        self.book(client=client)
        self.book(starts_at="2026-02-04T10:00:00")
        self.assertEqual(len(self.svc.list_appointments(
            client_id=client["id"])), 1)
        self.assertEqual(len(self.svc.list_appointments(
            therapist_id=self.maya["id"])), 2)
        self.assertEqual(len(self.svc.list_appointments(
            status="booked")), 2)
        self.assertEqual(len(self.svc.list_appointments(
            from_dt="2026-02-04T00:00:00")), 1)


if __name__ == "__main__":
    unittest.main()
