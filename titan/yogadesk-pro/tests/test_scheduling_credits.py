"""Scheduling, safety rules, conflicts, booking, credits, waitlist,
cancellation policy, attendance."""
from datetime import datetime

from helpers import ConflictError, ValidationError, YogaTestCase


class SafetyRuleTests(YogaTestCase):
    def test_reformer_capacity_capped_by_reformers(self):
        session = self.session(
            instructor=self.noa, room=self.reformer_room,
            class_type="pilates_reformer", capacity=6)
        self.assertEqual(session["capacity"], 6)
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-04T18:00",
                         instructor=self.noa, room=self.reformer_room,
                         class_type="pilates_reformer", capacity=7)

    def test_reformer_needs_reformers(self):
        with self.assertRaises(ConflictError):
            self.session(instructor=self.noa, room=self.plain,
                         class_type="pilates_reformer", capacity=4)

    def test_aerial_capacity_capped_by_rigs(self):
        self.session(instructor=self.adam, room=self.loft,
                     class_type="aerial", capacity=4)
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-04T18:00",
                         instructor=self.adam, room=self.loft,
                         class_type="aerial", capacity=5)
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-05T18:00",
                         instructor=self.adam, room=self.plain,
                         class_type="aerial", capacity=2)

    def test_hot_yoga_needs_heated_room(self):
        self.session(class_type="hot_yoga", room=self.sun)
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-04T18:00",
                         class_type="hot_yoga", room=self.plain)

    def test_instructor_must_teach_specialty(self):
        with self.assertRaises(ConflictError):
            self.session(instructor=self.adam, class_type="vinyasa")

    def test_prenatal_needs_valid_cert(self):
        # Noa has an unexpired prenatal cert.
        self.session(instructor=self.noa, room=self.plain,
                     class_type="prenatal")
        other = self.svc.add_instructor("Sara", ["prenatal"])
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-04T18:00", instructor=other,
                         room=self.plain, class_type="prenatal")
        self.svc.add_certification(
            other["id"], "Prenatal training", expires_on="2026-01-01")
        with self.assertRaises(ConflictError):  # expired cert
            self.session(starts_at="2026-02-04T18:00", instructor=other,
                         room=self.plain, class_type="prenatal")

    def test_capacity_capped_by_room(self):
        with self.assertRaises(ConflictError):
            self.session(capacity=21)

    def test_working_hours_and_midnight(self):
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T05:30")
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T21:30",
                         duration_minutes=60)
        with self.assertRaises(ValidationError):
            self.session(starts_at="2026-02-03T18:00",
                         duration_minutes=13 * 60)

    def test_availability_enforced(self):
        self.svc.set_availability(self.maya["id"], [
            {"weekday": "tuesday", "start_time": "06:00",
             "end_time": "12:00"}])
        self.session(starts_at="2026-02-03T07:00")  # Tuesday morning
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T18:00")
        with self.assertRaises(ConflictError):  # Wednesday: no window
            self.session(starts_at="2026-02-04T07:00")


class ConflictTests(YogaTestCase):
    def test_instructor_overlap(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T18:30", room=self.plain)

    def test_room_overlap(self):
        self.session()
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-02-03T18:30",
                         instructor=self.adam, class_type="hatha")

    def test_back_to_back_is_fine(self):
        self.session()
        second = self.session(starts_at="2026-02-03T19:00")
        self.assertTrue(second["id"])

    def test_cancelled_session_frees_slot(self):
        session = self.session()
        self.svc.cancel_session(session["id"])
        replacement = self.session()
        self.assertTrue(replacement["id"])

    def test_private_and_workshop_conflict_with_class(self):
        self.session()
        member, _m = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book_private_session(
                member["id"], self.maya["id"], self.plain["id"],
                "2026-02-03T18:30")
        with self.assertRaises(ConflictError):
            self.svc.add_workshop(
                "W", self.adam["id"], self.sun["id"],
                "2026-02-03T18:30", class_type="hatha")


class TimetableTests(YogaTestCase):
    def _slot(self, **kwargs):
        defaults = dict(weekday="tuesday", start_time="18:00",
                        instructor_id=self.maya["id"],
                        room_id=self.sun["id"], class_type="vinyasa",
                        capacity=15)
        defaults.update(kwargs)
        return self.svc.add_timetable_slot(**defaults)

    def test_slot_conflict(self):
        self._slot()
        with self.assertRaises(ConflictError):
            self._slot(start_time="18:30", room_id=self.plain["id"])
        with self.assertRaises(ConflictError):
            self._slot(start_time="18:30", instructor_id=self.adam["id"],
                       class_type="hatha")
        # Different day is fine.
        self._slot(weekday="wednesday")

    def test_slot_safety_checked(self):
        with self.assertRaises(ConflictError):
            self._slot(instructor_id=self.noa["id"],
                       room_id=self.reformer_room["id"],
                       class_type="pilates_reformer", capacity=9)

    def test_generate_idempotent_and_no_rebook_cancelled(self):
        self._slot()
        first = self.svc.generate_sessions("2026-02-02", "2026-02-23")
        self.assertEqual(first["created_count"], 3)
        second = self.svc.generate_sessions("2026-02-02", "2026-02-23")
        self.assertEqual(second["created_count"], 0)
        victim = self.svc.list_sessions()[0]
        self.svc.cancel_session(victim["id"])
        third = self.svc.generate_sessions("2026-02-02", "2026-02-23")
        self.assertEqual(third["created_count"], 0)
        self.assertEqual(
            self.svc.get_session(victim["id"])["status"], "cancelled")

    def test_generate_effective_window(self):
        self._slot(effective_from="2026-02-10",
                   effective_to="2026-02-17")
        result = self.svc.generate_sessions("2026-02-02", "2026-03-31")
        self.assertEqual(result["created_count"], 2)

    def test_generate_skips_conflicts_and_reports(self):
        self._slot()
        self.session(starts_at="2026-02-10T18:00")  # blocks one week
        result = self.svc.generate_sessions("2026-02-02", "2026-02-23")
        self.assertEqual(result["created_count"], 2)
        self.assertTrue(any("already booked" in s["reason"]
                            for s in result["skipped"]))

    def test_generate_range_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.generate_sessions("2026-03-01", "2026-02-01")
        with self.assertRaises(ValidationError):
            self.svc.generate_sessions("2026-01-01", "2027-06-01")


class BookingTests(YogaTestCase):
    def test_book_consumes_credit_and_ledger(self):
        member, membership = self.enrolled()
        booking = self.svc.book(self.session()["id"], member["id"])
        self.assertEqual(booking["credit_consumed"], 1)
        self.assertEqual(booking["value_cents"], 4500)
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 9)
        ledger = self.svc.credit_ledger(membership_id=membership["id"])
        self.assertEqual(ledger[-1]["kind"], "consume")
        self.assertEqual(ledger[-1]["balance_after"], 9)

    def test_book_unlimited_consumes_nothing(self):
        member, membership = self.enrolled(plan=self.unlimited)
        booking = self.svc.book(self.session()["id"], member["id"])
        self.assertEqual(booking["credit_consumed"], 0)
        self.assertEqual(self.svc.credit_ledger(
            membership_id=membership["id"]), [])

    def test_pack_spent_before_unlimited(self):
        member, pack_membership = self.enrolled()
        self.svc.enroll(member["id"], self.unlimited["id"],
                        starts_on="2026-01-01")
        booking = self.svc.book(self.session()["id"], member["id"])
        self.assertEqual(booking["membership_id"], pack_membership["id"])

    def test_earliest_expiring_pack_first(self):
        member, later = self.enrolled()
        soon_plan = self.svc.add_plan("5 Pack", "pack", 25000,
                                      credits_included=5,
                                      validity_days=30)
        soon = self.svc.enroll(member["id"], soon_plan["id"],
                               starts_on="2026-01-20")
        booking = self.svc.book(self.session()["id"], member["id"])
        self.assertEqual(booking["membership_id"], soon["id"])
        self.assertNotEqual(booking["membership_id"], later["id"])

    def test_no_credits_no_booking(self):
        member, membership = self.enrolled()
        self.svc.adjust_credits(membership["id"], -10)
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"])

    def test_expired_and_frozen_membership_cannot_book(self):
        member = self.member()
        old = self.svc.enroll(member["id"], self.intro["id"],
                              starts_on="2025-01-01")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"],
                          membership_id=old["id"])
        member2, membership2 = self.enrolled()
        self.svc.freeze_membership(membership2["id"], 7,
                                   today="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member2["id"])

    def test_membership_of_another_member_rejected(self):
        member, _m = self.enrolled()
        other, other_membership = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"],
                          membership_id=other_membership["id"])
        self.assertTrue(other["id"])

    def test_specialty_restricted_plan(self):
        plan = self.svc.add_plan(
            "Reformer Only", "pack", 60000, credits_included=10,
            validity_days=365,
            specialty_restriction="pilates_reformer")
        member, _m = self.enrolled(plan=plan)
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"])
        reformer = self.session(starts_at="2026-02-04T18:00",
                                instructor=self.noa,
                                room=self.reformer_room,
                                class_type="pilates_reformer",
                                capacity=6)
        self.assertTrue(self.svc.book(reformer["id"], member["id"]))

    def test_level_gate(self):
        session = self.session(level="advanced")
        beginner, _m = self.enrolled(level="beginner")
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], beginner["id"])
        advanced, _m2 = self.enrolled(level="advanced")
        self.assertTrue(self.svc.book(session["id"], advanced["id"]))

    def test_waiver_gate_and_setting_off(self):
        session = self.session()
        member, _m = self.enrolled(waiver_signed=False,
                                   waiver_expires="")
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])
        self.svc.update_settings({"waiver_required": "0"})
        self.assertTrue(self.svc.book(session["id"], member["id"]))

    def test_expired_waiver_gate(self):
        session = self.session()
        member, _m = self.enrolled(waiver_expires="2026-02-01")
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])

    def test_booking_window_and_past(self):
        member, _m = self.enrolled()
        far = self.session(starts_at="2026-04-01T18:00")
        with self.assertRaises(ConflictError):
            self.svc.book(far["id"], member["id"])
        past = self.session(starts_at="2026-02-02T07:00")
        with self.assertRaises(ConflictError):
            self.svc.book(past["id"], member["id"])

    def test_full_class_and_double_booking(self):
        session = self.session(capacity=1)
        member, _m = self.enrolled()
        self.svc.book(session["id"], member["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])
        other, _m2 = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], other["id"])

    def test_member_overlap(self):
        member, _m = self.enrolled()
        self.svc.book(self.session()["id"], member["id"])
        overlapping = self.session(starts_at="2026-02-03T18:30",
                                   instructor=self.adam,
                                   room=self.plain, class_type="hatha")
        with self.assertRaises(ConflictError):
            self.svc.book(overlapping["id"], member["id"])

    def test_room_change_after_scheduling_blocks_booking(self):
        session = self.session(instructor=self.noa,
                               room=self.reformer_room,
                               class_type="pilates_reformer", capacity=6)
        self.svc.update_room(self.reformer_room["id"], reformers=3)
        member, _m = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])

    def test_inactive_member_cannot_book(self):
        member, _m = self.enrolled()
        self.svc.update_member(member["id"], status="paused")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"])


class CancellationTests(YogaTestCase):
    def test_timely_cancel_refunds_credit(self):
        member, membership = self.enrolled()
        booking = self.svc.book(self.session()["id"], member["id"])
        result = self.svc.cancel_booking(
            booking["id"], now=datetime(2026, 2, 2, 12, 0))
        self.assertEqual(result["outcome"], "free")
        self.assertTrue(result["credit_refunded"])
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 10)

    def test_late_cancel_forfeits_and_fees(self):
        self.svc.update_settings({"late_cancel_fee_cents": "2500"})
        member, membership = self.enrolled()
        booking = self.svc.book(self.session()["id"], member["id"])
        result = self.svc.cancel_booking(
            booking["id"], now=datetime(2026, 2, 3, 15, 0))
        self.assertEqual(result["outcome"], "late")
        self.assertFalse(result["credit_refunded"])
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 9)
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["total_cents"], 2500)
        self.assertEqual(fee["kind"], "fee")

    def test_cancel_is_idempotent(self):
        member, _m = self.enrolled()
        booking = self.svc.book(self.session()["id"], member["id"])
        self.svc.cancel_booking(booking["id"])
        again = self.svc.cancel_booking(booking["id"])
        self.assertEqual(again["outcome"], "already_cancelled")

    def test_studio_cancel_refunds_everyone_no_fee(self):
        self.svc.update_settings({"late_cancel_fee_cents": "2500"})
        session = self.session()
        members = [self.enrolled() for _ in range(3)]
        for member, _m in members:
            self.svc.book(session["id"], member["id"])
        result = self.svc.cancel_session(
            session["id"], now=datetime(2026, 2, 3, 17, 0))
        self.assertEqual(result["bookings_cancelled"], 3)
        self.assertEqual(result["credits_refunded"], 3)
        for _member, membership in members:
            self.assertEqual(
                self.svc.get_membership(membership["id"])
                ["credits_remaining"], 10)

    def test_cancel_membership_cancels_future_bookings(self):
        member, membership = self.enrolled()
        self.svc.book(self.session()["id"], member["id"])
        result = self.svc.cancel_membership(membership["id"])
        self.assertEqual(result["bookings_cancelled"], 1)


class AttendanceTests(YogaTestCase):
    def _booked(self):
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        return member, membership, session, booking

    def test_checkin_window(self):
        _m, _ms, _s, booking = self._booked()
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 12, 0))
        marked = self.svc.mark_attendance(
            booking["id"], "present", now=datetime(2026, 2, 3, 17, 45))
        self.assertEqual(marked["settlement"], "attended")

    def test_absent_before_start_rejected_excused_allowed(self):
        _m, membership, _s, booking = self._booked()
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(
                booking["id"], "absent", now=datetime(2026, 2, 3, 12, 0))
        excused = self.svc.mark_attendance(
            booking["id"], "excused", now=datetime(2026, 2, 3, 12, 0))
        self.assertEqual(excused["settlement"],
                         "excused_credit_refunded")
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 10)

    def test_no_show_fee_and_credit_forfeit(self):
        self.svc.update_settings({"no_show_fee_cents": "3000"})
        _m, membership, _s, booking = self._booked()
        marked = self.svc.mark_attendance(
            booking["id"], "no_show", now=datetime(2026, 2, 3, 19, 30))
        self.assertEqual(marked["settlement"], "no_show")
        self.assertEqual(
            self.svc.get_invoice(marked["fee_invoice_id"])
            ["total_cents"], 3000)
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 9)

    def test_attendance_idempotent_and_reversible(self):
        _m, membership, _s, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now=datetime(2026, 2, 3, 12, 0))
        again = self.svc.mark_attendance(
            booking["id"], "excused", now=datetime(2026, 2, 3, 12, 30))
        self.assertEqual(again["attendance"], "excused")
        present = self.svc.mark_attendance(
            booking["id"], "present", now=datetime(2026, 2, 3, 18, 5))
        self.assertEqual(present["settlement"], "attended")
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 9)

    def test_settled_booking_cannot_cancel(self):
        _m, _ms, _s, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now=datetime(2026, 2, 3, 12, 0))
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(booking["id"],
                                    now=datetime(2026, 2, 3, 12, 30))

    def test_complete_session_timing(self):
        session = self.session()
        with self.assertRaises(ConflictError):
            self.svc.complete_session(session["id"],
                                      now=datetime(2026, 2, 3, 18, 30))
        done = self.svc.complete_session(session["id"],
                                         now=datetime(2026, 2, 3, 19, 0))
        self.assertEqual(done["status"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.complete_session(session["id"],
                                      now=datetime(2026, 2, 3, 20, 0))


class WaitlistTests(YogaTestCase):
    def test_promotion_on_cancel_in_order(self):
        session = self.session(capacity=1)
        first, _m = self.enrolled()
        second, _m2 = self.enrolled()
        third, _m3 = self.enrolled()
        booking = self.svc.book(session["id"], first["id"])
        wait2 = self.svc.join_waitlist(session["id"], second["id"])
        wait3 = self.svc.join_waitlist(session["id"], third["id"])
        self.assertEqual(wait2["status"], "waiting")
        result = self.svc.cancel_booking(booking["id"])
        self.assertEqual(len(result["promoted_booking_ids"]), 1)
        promoted = self.svc.get_booking(
            result["promoted_booking_ids"][0])
        self.assertEqual(promoted["member_id"], second["id"])
        entries = {e["id"]: e["status"]
                   for e in self.svc.list_waitlist(
                       session_id=session["id"])}
        self.assertEqual(entries[wait2["id"]], "promoted")
        self.assertEqual(entries[wait3["id"]], "waiting")

    def test_join_when_place_free_books_immediately(self):
        session = self.session(capacity=2)
        member, _m = self.enrolled()
        entry = self.svc.join_waitlist(session["id"], member["id"])
        self.assertEqual(entry["status"], "promoted")
        self.assertTrue(entry["promoted_booking_id"])

    def test_promotion_skips_ineligible(self):
        session = self.session(capacity=1)
        first, _m = self.enrolled()
        booking = self.svc.book(session["id"], first["id"])
        broke, broke_membership = self.enrolled()
        self.svc.join_waitlist(session["id"], broke["id"])
        lucky, _m3 = self.enrolled()
        self.svc.join_waitlist(session["id"], lucky["id"])
        self.svc.adjust_credits(broke_membership["id"], -10)
        result = self.svc.cancel_booking(booking["id"])
        promoted = self.svc.get_booking(
            result["promoted_booking_ids"][0])
        self.assertEqual(promoted["member_id"], lucky["id"])

    def test_promotion_on_capacity_increase(self):
        session = self.session(capacity=1)
        first, _m = self.enrolled()
        second, _m2 = self.enrolled()
        self.svc.book(session["id"], first["id"])
        self.svc.join_waitlist(session["id"], second["id"])
        updated = self.svc.update_session_capacity(session["id"], 2)
        self.assertEqual(len(updated["promoted_booking_ids"]), 1)

    def test_capacity_below_bookings_rejected(self):
        session = self.session(capacity=2)
        for _ in range(2):
            member, _m = self.enrolled()
            self.svc.book(session["id"], member["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_session_capacity(session["id"], 1)

    def test_waitlist_cancel_and_duplicate(self):
        session = self.session(capacity=1)
        first, _m = self.enrolled()
        second, _m2 = self.enrolled()
        self.svc.book(session["id"], first["id"])
        entry = self.svc.join_waitlist(session["id"], second["id"])
        with self.assertRaises(Exception):
            self.svc.join_waitlist(session["id"], second["id"])
        cancelled = self.svc.cancel_waitlist(entry["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_roster_shows_health_flags(self):
        session = self.session()
        member, _m = self.enrolled(
            health_flag=True, health_notes="Pregnant, 2nd trimester.")
        self.svc.book(session["id"], member["id"])
        roster = self.svc.class_roster(session["id"])
        self.assertEqual(roster["roster"][0]["health_flag"], 1)
        self.assertIn("Pregnant", roster["roster"][0]["health_notes"])
