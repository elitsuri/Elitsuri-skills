import unittest

from helpers import DanceTestCase
from dancedesk.errors import ConflictError, ValidationError


class SessionRuleTests(DanceTestCase):
    def test_create_session_ok(self):
        s = self.session()
        self.assertEqual(s["status"], "scheduled")
        self.assertEqual(s["ends_at"], "2026-02-02T18:00:00")

    def test_instructor_must_teach_style(self):
        with self.assertRaises(ConflictError):
            self.session(instructor=self.marcus, style="ballet")

    def test_ballet_on_wood_floor_rejected(self):
        with self.assertRaises(ConflictError):
            self.session(studio=self.hall, style="ballet")

    def test_pointe_on_marley_ok(self):
        s = self.session(studio=self.annex, style="pointe")
        self.assertTrue(s["is_pointe"])

    def test_pointe_flag_on_wood_rejected(self):
        with self.assertRaises(ConflictError):
            self.session(studio=self.hall, style="contemporary",
                         is_pointe=True)

    def test_hip_hop_on_wood_ok(self):
        s = self.session(instructor=self.marcus, studio=self.hall,
                         style="hip_hop")
        self.assertEqual(s["style"], "hip_hop")

    def test_capacity_above_studio_rejected(self):
        with self.assertRaises(ConflictError):
            self.session(capacity=21)

    def test_before_opening_rejected(self):
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-02T06:00")

    def test_after_closing_rejected(self):
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-02T21:30",
                         duration_minutes=60)

    def test_instructor_overlap_rejected(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-02T17:30",
                         studio=self.annex)

    def test_studio_overlap_rejected(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-02T17:30",
                         instructor=self.marcus, style="jazz")

    def test_back_to_back_classes_ok(self):
        self.session()
        second = self.session(starts_at="2026-02-02T18:00")
        self.assertEqual(second["starts_at"], "2026-02-02T18:00:00")

    def test_inactive_instructor_rejected(self):
        self.svc.update_instructor(self.vera["id"], active=False)
        with self.assertRaises(ConflictError):
            self.session()

    def test_complete_session_idempotent(self):
        s = self.session()
        self.svc.complete_session(s["id"], now="2026-02-02T18:00")
        again = self.svc.complete_session(s["id"],
                                          now="2026-02-02T19:00")
        self.assertEqual(again["status"], "completed")

    def test_cancelled_session_cannot_complete(self):
        s = self.session()
        self.svc.cancel_session(s["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_session(s["id"])


class TimetableTests(DanceTestCase):
    def _slot(self, **kwargs):
        kwargs.setdefault("weekday", 0)  # Monday
        kwargs.setdefault("start_time", "17:00")
        return self.svc.add_timetable_slot(
            kwargs.pop("weekday"), kwargs.pop("start_time"),
            self.vera["id"], self.main["id"], "ballet", **kwargs)

    def test_generate_creates_mondays(self):
        self._slot()
        result = self.svc.generate_sessions("2026-02-02", "2026-02-22")
        self.assertEqual(result["created"], 3)  # 2, 9, 16 Feb

    def test_generate_idempotent(self):
        self._slot()
        self.svc.generate_sessions("2026-02-02", "2026-02-22")
        again = self.svc.generate_sessions("2026-02-02", "2026-02-22")
        self.assertEqual(again["created"], 0)
        self.assertEqual(again["skipped_existing"], 3)

    def test_cancelled_occurrence_not_recreated(self):
        self._slot()
        created = self.svc.generate_sessions("2026-02-02",
                                             "2026-02-08")
        self.svc.cancel_session(created["created_ids"][0])
        again = self.svc.generate_sessions("2026-02-02", "2026-02-08")
        self.assertEqual(again["created"], 0)
        sessions = self.svc.list_sessions()
        self.assertEqual(sessions[0]["status"], "cancelled_studio")

    def test_generate_respects_effective_window(self):
        self._slot(effective_from="2026-02-09",
                   effective_to="2026-02-15")
        result = self.svc.generate_sessions("2026-02-02", "2026-02-22")
        self.assertEqual(result["created"], 1)

    def test_generate_conflict_skipped_and_reported(self):
        self._slot()
        self.session()  # manual class same time/room
        result = self.svc.generate_sessions("2026-02-02", "2026-02-02")
        self.assertEqual(result["created"], 0)
        self.assertEqual(len(result["skipped_conflict"]), 1)

    def test_inactive_slot_not_generated(self):
        slot = self._slot()
        self.svc.set_slot_active(slot["id"], False)
        result = self.svc.generate_sessions("2026-02-02", "2026-02-22")
        self.assertEqual(result["created"], 0)

    def test_slot_weekday_validation(self):
        with self.assertRaises(ValidationError):
            self._slot(weekday=7)

    def test_generate_reversed_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.generate_sessions("2026-02-22", "2026-02-02")


class BookingTests(DanceTestCase):
    def test_book_consumes_credit(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.assertEqual(booking["credit_source"], "enrollment")
        self.assertEqual(
            self.svc.get_enrollment(e["id"])["credits_remaining"], 9)

    def test_book_unlimited_consumes_nothing(self):
        student, e = self.enrolled_student(plan=self.unlimited)
        booking = self.svc.book(self.session()["id"], student["id"])
        self.assertEqual(booking["credit_source"], "unlimited")

    def test_book_without_credit_rejected(self):
        student = self.student()
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_book_exhausted_pack_rejected(self):
        student, _ = self.enrolled_student(plan=self.trial)
        self.svc.book(self.session()["id"], student["id"])
        second = self.session(starts_at="2026-02-03T17:00")
        with self.assertRaises(ConflictError):
            self.svc.book(second["id"], student["id"])

    def test_book_full_class_rejected(self):
        session = self.session(capacity=1)
        first, _ = self.enrolled_student()
        second, _ = self.enrolled_student()
        self.svc.book(session["id"], first["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], second["id"])

    def test_double_booking_same_class_rejected(self):
        student, _ = self.enrolled_student()
        session = self.session()
        self.svc.book(session["id"], student["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_student_overlap_rejected(self):
        student, _ = self.enrolled_student()
        self.svc.book(self.session()["id"], student["id"])
        overlapping = self.session(starts_at="2026-02-02T17:30",
                                   instructor=self.marcus,
                                   studio=self.annex, style="jazz")
        with self.assertRaises(ConflictError):
            self.svc.book(overlapping["id"], student["id"])

    def test_paused_student_cannot_book(self):
        student, _ = self.enrolled_student()
        self.svc.update_student(student["id"], status="paused")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_no_waiver_cannot_book(self):
        student, _ = self.enrolled_student(waiver_signed=False,
                                           waiver_expires="")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_expired_waiver_cannot_book(self):
        student, _ = self.enrolled_student(
            waiver_expires="2026-01-31")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_waiver_not_required_when_disabled(self):
        self.svc.update_settings({"waiver_required": "0"})
        student, _ = self.enrolled_student(waiver_signed=False,
                                           waiver_expires="")
        booking = self.svc.book(self.session()["id"], student["id"])
        self.assertEqual(booking["status"], "booked")

    def test_age_band_too_young(self):
        student, _ = self.enrolled_student(
            birthdate="2020-01-01", guardian_name="P",
            guardian_phone="050-1")
        session = self.session(age_min=10)
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_age_band_too_old(self):
        student, _ = self.enrolled_student()  # born 2000
        session = self.session(age_max=17)
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_age_band_without_birthdate_rejected(self):
        student, _ = self.enrolled_student(birthdate="")
        session = self.session(age_min=5, age_max=50)
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_style_restricted_plan(self):
        plan = self.svc.add_plan("Ballet Only", "pack", 10000,
                                 credits_included=5,
                                 validity_days=365,
                                 style_restriction="ballet")
        student, _ = self.enrolled_student(plan=plan)
        jazz = self.session(instructor=self.marcus, studio=self.annex,
                            style="jazz")
        with self.assertRaises(ConflictError):
            self.svc.book(jazz["id"], student["id"])

    def test_book_outside_enrollment_window(self):
        student, _ = self.enrolled_student(starts_on="2026-03-01")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_paused_enrollment_cannot_book(self):
        student, e = self.enrolled_student()
        self.svc.set_enrollment_status(e["id"], "paused")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"])

    def test_book_cancelled_session_rejected(self):
        student, _ = self.enrolled_student()
        session = self.session()
        self.svc.cancel_session(session["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])


class CancellationTests(DanceTestCase):
    def _booked(self, plan=None):
        student, e = self.enrolled_student(plan=plan)
        session = self.session()
        booking = self.svc.book(session["id"], student["id"])
        return student, e, session, booking

    def test_timely_cancel_issues_makeup(self):
        student, e, session, booking = self._booked()
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")  # 24h before
        self.assertEqual(result["settlement"], "cancelled_makeup")
        makeups = self.svc.list_makeups(student_id=student["id"],
                                        status="available")
        self.assertEqual(len(makeups), 1)
        self.assertEqual(makeups[0]["style_restriction"], "ballet")

    def test_timely_cancel_credit_not_refunded(self):
        # Make-up instead of refund: balance stays consumed.
        student, e, session, booking = self._booked()
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        self.assertEqual(
            self.svc.get_enrollment(e["id"])["credits_remaining"], 9)

    def test_late_cancel_consumes_credit_no_makeup(self):
        student, e, session, booking = self._booked()
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-02T16:00")
        self.assertEqual(result["settlement"], "cancelled_consumed")
        self.assertEqual(self.svc.list_makeups(
            student_id=student["id"]), [])

    def test_late_cancel_fee_invoice(self):
        self.svc.update_settings({"late_cancel_fee_cents": "1500"})
        student, e, session, booking = self._booked()
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-02T16:00")
        invoice = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(invoice["amount_cents"], 1500)
        self.assertEqual(invoice["kind"], "fee")

    def test_timely_cancel_unlimited_no_makeup(self):
        student, e, session, booking = self._booked(
            plan=self.unlimited)
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        self.assertEqual(result["settlement"], "cancelled_released")
        self.assertEqual(self.svc.list_makeups(
            student_id=student["id"]), [])

    def test_cancel_twice_idempotent(self):
        student, e, session, booking = self._booked()
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        again = self.svc.cancel_booking(booking["id"],
                                        now="2026-02-01T18:00")
        self.assertTrue(again["already_cancelled"])
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"])), 1)

    def test_makeup_booking_timely_cancel_restores_makeup(self):
        student, e, session, booking = self._booked()
        cancelled = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        makeup_id = cancelled["makeup_id"]
        second = self.session(starts_at="2026-02-09T17:00")
        rebooked = self.svc.book(second["id"], student["id"])
        self.assertEqual(rebooked["credit_source"], "makeup")
        self.svc.cancel_booking(rebooked["id"], now="2026-02-08T17:00")
        self.assertEqual(self.svc.get_makeup(makeup_id)["status"],
                         "available")

    def test_makeup_single_use(self):
        student, e, session, booking = self._booked()
        cancelled = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        second = self.session(starts_at="2026-02-09T17:00")
        self.svc.book(second["id"], student["id"],
                      makeup_id=cancelled["makeup_id"])
        third = self.session(starts_at="2026-02-16T17:00")
        with self.assertRaises(ConflictError):
            self.svc.book(third["id"], student["id"],
                          makeup_id=cancelled["makeup_id"])

    def test_makeup_expired_cannot_book(self):
        student, e, session, booking = self._booked()
        cancelled = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        far = self.session(starts_at="2026-06-01T17:00")
        with self.assertRaises(ConflictError):
            self.svc.book(far["id"], student["id"],
                          makeup_id=cancelled["makeup_id"])

    def test_makeup_style_restriction(self):
        student, e, session, booking = self._booked()
        cancelled = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        jazz = self.session(starts_at="2026-02-09T17:00",
                            instructor=self.marcus, studio=self.annex,
                            style="jazz")
        with self.assertRaises(ConflictError):
            self.svc.book(jazz["id"], student["id"],
                          makeup_id=cancelled["makeup_id"])

    def test_studio_cancel_issues_makeups_to_all(self):
        session = self.session()
        students = [self.enrolled_student()[0] for _ in range(3)]
        for s in students:
            self.svc.book(session["id"], s["id"])
        result = self.svc.cancel_session(session["id"], by="studio",
                                         now="2026-02-02T16:00")
        self.assertEqual(result["bookings_settled"], 3)
        for s in students:
            self.assertEqual(len(self.svc.list_makeups(
                student_id=s["id"], status="available")), 1)

    def test_instructor_cancel_no_fee(self):
        self.svc.update_settings({"late_cancel_fee_cents": "1500"})
        student, e, session, booking = self._booked()
        self.svc.cancel_session(session["id"], by="instructor",
                                now="2026-02-02T16:30")
        settled = self.svc.get_booking(booking["id"])
        self.assertIsNone(settled["fee_invoice_id"])
        self.assertEqual(settled["settlement"], "cancelled_makeup")

    def test_cancel_session_idempotent(self):
        session = self.session()
        self.svc.cancel_session(session["id"])
        again = self.svc.cancel_session(session["id"])
        self.assertTrue(again["already_cancelled"])

    def test_expire_makeups(self):
        student, e, session, booking = self._booked()
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        result = self.svc.expire_makeups(today="2027-01-01")
        self.assertEqual(result["expired"], 1)
        again = self.svc.expire_makeups(today="2027-01-02")
        self.assertEqual(again["expired"], 0)


class AttendanceTests(DanceTestCase):
    def _booked(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        return student, e, booking

    def test_present(self):
        _, _, booking = self._booked()
        result = self.svc.mark_attendance(
            booking["id"], "present", now="2026-02-02T18:00")
        self.assertEqual(result["attendance"], "present")

    def test_absent_consumes_credit(self):
        student, e, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "absent",
                                 now="2026-02-02T18:00")
        self.assertEqual(
            self.svc.get_enrollment(e["id"])["credits_remaining"], 9)
        self.assertEqual(self.svc.list_makeups(
            student_id=student["id"]), [])

    def test_excused_issues_makeup(self):
        student, e, booking = self._booked()
        result = self.svc.mark_attendance(booking["id"], "excused",
                                          now="2026-02-02T18:00")
        self.assertEqual(result["settlement"], "excused_makeup")
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"], status="available")), 1)

    def test_excused_idempotent_no_double_makeup(self):
        student, e, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        again = self.svc.mark_attendance(booking["id"], "excused",
                                         now="2026-02-02T19:00")
        self.assertTrue(again["idempotent"])
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"])), 1)

    def test_excused_reversal_voids_makeup(self):
        student, e, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        makeups = self.svc.list_makeups(student_id=student["id"])
        self.assertEqual(makeups[0]["status"], "void")

    def test_excused_reversal_blocked_if_makeup_spent(self):
        student, e, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        second = self.session(starts_at="2026-02-09T17:00")
        self.svc.book(second["id"], student["id"])  # spends make-up
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")

    def test_present_to_excused_issues_makeup_once(self):
        student, e, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"], status="available")), 1)

    def test_attendance_on_cancelled_booking_rejected(self):
        student, e, booking = self._booked()
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")

    def test_attendance_pending_rejected(self):
        _, _, booking = self._booked()
        with self.assertRaises(ValidationError):
            self.svc.mark_attendance(booking["id"], "pending")

    def test_class_notes_and_choreography(self):
        session = self.session()
        self.svc.add_class_note(session["id"], "Worked on pirouettes")
        self.svc.add_class_note(session["id"], "Finale formation B",
                                note_type="choreography")
        notes = self.svc.list_class_notes(session["id"])
        self.assertEqual(len(notes), 2)
        refreshed = self.svc.get_session(session["id"])
        self.assertIn("Finale formation B",
                      refreshed["choreography_notes"])


class WaitlistTests(DanceTestCase):
    def _full_session(self):
        session = self.session(capacity=1)
        first, _ = self.enrolled_student()
        booking = self.svc.book(session["id"], first["id"])
        return session, first, booking

    def test_join_waitlist_when_full(self):
        session, first, booking = self._full_session()
        waiter, _ = self.enrolled_student()
        entry = self.svc.join_waitlist(session["id"], waiter["id"])
        self.assertEqual(entry["status"], "waiting")

    def test_promotion_on_cancellation(self):
        session, first, booking = self._full_session()
        waiter, waiter_e = self.enrolled_student()
        self.svc.join_waitlist(session["id"], waiter["id"])
        result = self.svc.cancel_booking(booking["id"],
                                         now="2026-02-01T17:00")
        self.assertEqual(len(result["promoted"]), 1)
        self.assertEqual(result["promoted"][0]["student_id"],
                         waiter["id"])
        self.assertEqual(
            self.svc.get_enrollment(waiter_e["id"])
            ["credits_remaining"], 9)

    def test_waitlist_order_respected(self):
        session, first, booking = self._full_session()
        w1, _ = self.enrolled_student()
        w2, _ = self.enrolled_student()
        self.svc.join_waitlist(session["id"], w1["id"])
        self.svc.join_waitlist(session["id"], w2["id"])
        result = self.svc.cancel_booking(booking["id"],
                                         now="2026-02-01T17:00")
        self.assertEqual(result["promoted"][0]["student_id"], w1["id"])

    def test_promotion_skips_ineligible(self):
        session, first, booking = self._full_session()
        w1, w1_e = self.enrolled_student(plan=self.trial)
        w2, _ = self.enrolled_student()
        self.svc.join_waitlist(session["id"], w1["id"])
        self.svc.join_waitlist(session["id"], w2["id"])
        # Spend w1's only credit elsewhere, then free the place.
        other = self.session(starts_at="2026-02-03T17:00")
        self.svc.book(other["id"], w1["id"])
        result = self.svc.cancel_booking(booking["id"],
                                         now="2026-02-01T17:00")
        self.assertEqual(result["promoted"][0]["student_id"], w2["id"])

    def test_join_waitlist_twice_rejected(self):
        session, first, booking = self._full_session()
        waiter, _ = self.enrolled_student()
        self.svc.join_waitlist(session["id"], waiter["id"])
        with self.assertRaises(ConflictError):
            self.svc.join_waitlist(session["id"], waiter["id"])

    def test_cancel_waitlist_entry(self):
        session, first, booking = self._full_session()
        waiter, _ = self.enrolled_student()
        entry = self.svc.join_waitlist(session["id"], waiter["id"])
        cancelled = self.svc.cancel_waitlist(entry["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_waitlist_promotes_immediately_when_place_free(self):
        session = self.session(capacity=2)
        waiter, _ = self.enrolled_student()
        entry = self.svc.join_waitlist(session["id"], waiter["id"])
        self.assertEqual(entry["status"], "promoted")


if __name__ == "__main__":
    unittest.main()
