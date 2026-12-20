"""Scheduling conflicts and safety enforcement."""
import unittest

from helpers import ConflictError, DojoTestCase, ValidationError


class TestSessionCreation(DojoTestCase):
    def test_create_session(self):
        s = self.session()
        self.assertEqual(s["status"], "scheduled")
        self.assertEqual(s["ends_at"], "2026-02-03T19:00:00")

    def test_session_capacity_defaults_to_area(self):
        s = self.session()
        self.assertEqual(s["capacity"], 30)

    def test_session_capacity_over_area(self):
        with self.assertRaises(ConflictError):
            self.session(capacity=31)

    def test_instructor_discipline_mismatch(self):
        with self.assertRaises(ConflictError):
            self.session(class_type=self.bjj, instructor=self.akira,
                         area=self.mats)

    def test_throws_on_wood_blocked(self):
        with self.assertRaises(ConflictError):
            self.session(class_type=self.judo, area=self.wood)

    def test_throws_on_tatami_ok(self):
        s = self.session(class_type=self.judo, area=self.tatami)
        self.assertEqual(s["title"], "Judo Throws")

    def test_grappling_on_wood_blocked(self):
        with self.assertRaises(ConflictError):
            self.session(class_type=self.bjj, instructor=self.maria,
                         area=self.wood)

    def test_sparring_on_concrete_blocked(self):
        with self.assertRaises(ConflictError):
            self.session(class_type=self.sparring, area=self.concrete)

    def test_weapons_without_cert_blocked(self):
        # Maria has no weapons cert and does not teach karate either;
        # use a karate instructor without the cert.
        ken = self.svc.add_instructor("Ken", ["karate"])
        with self.assertRaises(ConflictError):
            self.session(class_type=self.weapons, instructor=ken,
                         area=self.wood)

    def test_weapons_with_cert_ok(self):
        s = self.session(class_type=self.weapons, area=self.wood)
        self.assertEqual(s["title"], "Bo Staff Weapons")

    def test_expired_cert_blocked(self):
        ken = self.svc.add_instructor("Ken", ["karate"])
        self.svc.add_certification(ken["id"], "Weapons",
                                   cert_type="weapons",
                                   issued_on="2020-01-01",
                                   expires_on="2025-01-01")
        with self.assertRaises(ConflictError):
            self.session(class_type=self.weapons, instructor=ken,
                         area=self.wood)

    def test_instructor_overlap_blocked(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(area=self.mats,
                         starts_at="2026-02-03T18:30:00")

    def test_area_overlap_blocked(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(class_type=self.bjj, instructor=self.maria,
                         area=self.tatami,
                         starts_at="2026-02-03T18:30:00")

    def test_adjacent_sessions_ok(self):
        self.session()
        s2 = self.session(starts_at="2026-02-03T19:00:00")
        self.assertEqual(s2["starts_at"], "2026-02-03T19:00:00")

    def test_outside_availability_blocked(self):
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T06:00:00")

    def test_buffer_extends_end(self):
        ct = self.svc.add_class_type("Long Class", "karate", 60,
                                     buffer_minutes=15)
        s = self.session(class_type=ct)
        self.assertEqual(s["ends_at"], "2026-02-03T19:15:00")

    def test_cancel_session(self):
        s = self.session()
        cancelled = self.svc.cancel_session(s["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_session_twice(self):
        s = self.session()
        self.svc.cancel_session(s["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_session(s["id"])

    def test_cancelled_session_frees_slot(self):
        s = self.session()
        self.svc.cancel_session(s["id"])
        s2 = self.session()
        self.assertNotEqual(s["id"], s2["id"])


class TestTimetable(DojoTestCase):
    def test_generate_weekly(self):
        result = self.svc.generate_timetable(
            self.karate["id"], self.akira["id"], self.tatami["id"],
            ["tuesday", "thursday"], "18:00", "2026-02-03",
            "2026-02-12")
        self.assertEqual(len(result["created"]), 4)
        self.assertEqual(result["skipped"], [])

    def test_generate_skips_conflicts(self):
        self.session()  # Tue 2026-02-03 18:00 already taken
        result = self.svc.generate_timetable(
            self.karate["id"], self.akira["id"], self.tatami["id"],
            ["tuesday"], "18:00", "2026-02-03", "2026-02-10")
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(result["skipped"]), 1)

    def test_generate_bad_weekday(self):
        with self.assertRaises(ValidationError):
            self.svc.generate_timetable(
                self.karate["id"], self.akira["id"], self.tatami["id"],
                ["funday"], "18:00", "2026-02-03", "2026-02-10")

    def test_generate_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.svc.generate_timetable(
                self.karate["id"], self.akira["id"], self.tatami["id"],
                ["tuesday"], "18:00", "2026-02-10", "2026-02-03")

    def test_generate_range_too_long(self):
        with self.assertRaises(ValidationError):
            self.svc.generate_timetable(
                self.karate["id"], self.akira["id"], self.tatami["id"],
                ["tuesday"], "18:00", "2026-01-01", "2027-06-01")


class TestBookingSafety(DojoTestCase):
    def test_book_ok(self):
        booking = self.book()
        self.assertEqual(booking["status"], "confirmed")
        self.assertEqual(booking["credits_used"], 1)

    def test_expired_waiver_blocks_booking(self):
        s = self.student(waiver_signed_on="2025-01-05", waiver_expires_on="2026-01-31")
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_missing_waiver_blocks_booking(self):
        s = self.student(waiver_signed_on="", waiver_expires_on="")
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_waiver_valid_on_session_day_ok(self):
        s = self.student(waiver_expires_on="2026-02-03")
        booking = self.book(student=s)
        self.assertEqual(booking["status"], "confirmed")

    def test_sparring_requires_rank(self):
        s = self.student(rank="yellow")
        sess = self.session(class_type=self.sparring, area=self.padded)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_sparring_requires_gear(self):
        s = self.student(rank="green", protective_gear=False)
        sess = self.session(class_type=self.sparring, area=self.padded)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_sparring_requires_medical(self):
        s = self.student(rank="green", medical_expires_on="2026-01-01")
        sess = self.session(class_type=self.sparring, area=self.padded)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_sparring_min_age(self):
        s = self.student(rank="green", date_of_birth="2015-01-01",
                         guardian_name="Mom",
                         guardian_phone="050-1111111")
        sess = self.session(class_type=self.sparring, area=self.padded)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_sparring_qualified_ok(self):
        s = self.student(rank="blue")
        sess = self.session(class_type=self.sparring, area=self.padded)
        booking = self.svc.book(sess["id"], s["id"])
        self.assertEqual(booking["status"], "confirmed")

    def test_weapons_requires_rank(self):
        s = self.student(rank="green")
        sess = self.session(class_type=self.weapons, area=self.wood)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_weapons_requires_medical(self):
        s = self.student(rank="blue", medical_expires_on="")
        sess = self.session(class_type=self.weapons, area=self.wood)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_kids_class_adult_blocked(self):
        s = self.student()
        sess = self.session(class_type=self.kids)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_kids_class_kid_ok(self):
        s = self.student(date_of_birth="2018-06-01",
                         guardian_name="Mom",
                         guardian_phone="050-1111111")
        sess = self.session(class_type=self.kids)
        booking = self.svc.book(sess["id"], s["id"])
        self.assertEqual(booking["status"], "confirmed")

    def test_double_booking_same_session(self):
        s = self.student()
        sess = self.session()
        self.svc.book(sess["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_student_overlap_blocked(self):
        s = self.student()
        self.book(student=s)
        other = self.session(class_type=self.bjj, instructor=self.maria,
                             area=self.mats,
                             starts_at="2026-02-03T18:30:00")
        with self.assertRaises(ConflictError):
            self.svc.book(other["id"], s["id"])

    def test_capacity_full_blocked(self):
        sess = self.session(capacity=1)
        self.svc.book(sess["id"], self.student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], self.student()["id"])

    def test_inactive_student_blocked(self):
        s = self.student()
        self.svc.update_student(s["id"], status="suspended")
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_book_cancelled_session_blocked(self):
        sess = self.session()
        self.svc.cancel_session(sess["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], self.student()["id"])


class TestCheckIn(DojoTestCase):
    def test_check_in_ok(self):
        booking = self.book()
        done = self.svc.check_in(booking["id"],
                                 now="2026-02-03T18:00:00")
        self.assertEqual(done["status"], "checked_in")
        self.assertTrue(done["checked_in_at"])

    def test_check_in_twice_blocked(self):
        booking = self.book()
        self.svc.check_in(booking["id"], now="2026-02-03T18:00:00")
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"])

    def test_check_in_expired_waiver_blocked(self):
        s = self.student(waiver_expires_on="2026-02-03")
        booking = self.book(student=s)
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"], now="2026-02-04T18:00:00")

    def test_check_in_cancelled_blocked(self):
        booking = self.book()
        self.svc.cancel_booking(booking["id"])
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"])


class TestWaitlist(DojoTestCase):
    def test_join_waitlist(self):
        sess = self.session(capacity=1)
        entry = self.svc.join_waitlist(sess["id"], self.student()["id"])
        self.assertEqual(entry["status"], "waiting")

    def test_join_waitlist_twice(self):
        sess = self.session(capacity=1)
        s = self.student()
        self.svc.join_waitlist(sess["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.join_waitlist(sess["id"], s["id"])

    def test_promotion_on_cancel(self):
        sess = self.session(capacity=1)
        first = self.student()
        booking = self.svc.book(sess["id"], first["id"])
        waiting = self.student()
        self.svc.join_waitlist(sess["id"], waiting["id"])
        result = self.svc.cancel_booking(booking["id"])
        self.assertIsNotNone(result["promoted_booking_id"])
        promoted = self.svc.get_booking(result["promoted_booking_id"])
        self.assertEqual(promoted["student_id"], waiting["id"])
        self.assertEqual(self.svc.list_waitlist(sess["id"])[0]["status"],
                         "promoted")

    def test_promotion_skips_ineligible(self):
        sess = self.session(class_type=self.sparring, area=self.padded,
                            capacity=1)
        first = self.student(rank="blue")
        booking = self.svc.book(sess["id"], first["id"])
        ineligible = self.student(rank="white")
        eligible = self.student(rank="green")
        self.svc.join_waitlist(sess["id"], ineligible["id"])
        self.svc.join_waitlist(sess["id"], eligible["id"])
        result = self.svc.cancel_booking(booking["id"])
        promoted = self.svc.get_booking(result["promoted_booking_id"])
        self.assertEqual(promoted["student_id"], eligible["id"])

    def test_no_promotion_when_full(self):
        sess = self.session(capacity=1)
        self.svc.book(sess["id"], self.student()["id"])
        self.svc.join_waitlist(sess["id"], self.student()["id"])
        self.assertEqual(self.svc.promote_waitlist(sess["id"]), [])


class TestPrivateAndSeminar(DojoTestCase):
    def test_private_lesson(self):
        s = self.student()
        result = self.svc.book_private_lesson(
            s["id"], self.akira["id"], self.tatami["id"],
            "2026-02-05T10:00:00", price_cents=8000)
        self.assertEqual(result["session"]["kind"], "private")
        self.assertEqual(result["booking"]["status"], "confirmed")
        invoice = self.svc.get_invoice(result["booking"]["invoice_id"])
        self.assertEqual(invoice["total_cents"], 8000)

    def test_private_lesson_expired_waiver(self):
        s = self.student(waiver_signed_on="2025-01-05", waiver_expires_on="2026-01-01")
        with self.assertRaises(ConflictError):
            self.svc.book_private_lesson(
                s["id"], self.akira["id"], self.tatami["id"],
                "2026-02-05T10:00:00", price_cents=8000)

    def test_seminar_ticket_sale(self):
        seminar = self.svc.create_seminar(
            "Guest Seminar", self.maria["id"], self.mats["id"],
            "2026-02-07T10:00:00", capacity=20,
            ticket_price_cents=5000, discipline="bjj")
        s = self.student(discipline="bjj")
        ticket = self.svc.sell_seminar_ticket(seminar["id"], s["id"])
        invoice = self.svc.get_invoice(ticket["invoice_id"])
        self.assertEqual(invoice["total_cents"], 5000)

    def test_seminar_ticket_on_class_blocked(self):
        sess = self.session()
        with self.assertRaises(ConflictError):
            self.svc.sell_seminar_ticket(sess["id"],
                                         self.student()["id"])

    def test_seminar_capacity(self):
        seminar = self.svc.create_seminar(
            "Tiny Seminar", self.maria["id"], self.mats["id"],
            "2026-02-07T10:00:00", capacity=1, ticket_price_cents=100,
            discipline="bjj")
        self.svc.sell_seminar_ticket(
            seminar["id"], self.student(discipline="bjj")["id"])
        with self.assertRaises(ConflictError):
            self.svc.sell_seminar_ticket(
                seminar["id"], self.student(discipline="bjj")["id"])


if __name__ == "__main__":
    unittest.main()
