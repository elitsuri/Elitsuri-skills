"""Scheduling: conflicts, credits, cancellation, make-up, groups."""
import unittest
from datetime import timedelta

from helpers import (book, future, future_date, make_enrolled,
                     make_room, make_service, make_student,
                     make_teacher, past_date)

from musicdesk.errors import ConflictError, NotFoundError, ValidationError


class BookingTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)

    def test_book_private_lesson(self):
        lesson = book(self.svc, self.ctx)
        self.assertEqual(lesson["status"], "scheduled")
        self.assertEqual(lesson["duration_minutes"], 45)
        self.assertEqual(len(lesson["students"]), 1)

    def test_booking_reserves_credit(self):
        book(self.svc, self.ctx)
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["credits_remaining"], 9)

    def test_book_with_ends_at(self):
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(5, 16),
            ends_at=future(5, 17),
            student_ids=[self.ctx["student"]["id"]],
            enrollments={self.ctx["student"]["id"]:
                         self.ctx["enrollment"]["id"]})
        self.assertEqual(lesson["duration_minutes"], 60)

    def test_end_before_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                ends_at=future(5, 15),
                student_ids=[self.ctx["student"]["id"]])

    def test_end_equals_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                ends_at=future(5, 16),
                student_ids=[self.ctx["student"]["id"]])

    def test_both_ends_and_duration_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                ends_at=future(5, 17), duration_minutes=45,
                student_ids=[self.ctx["student"]["id"]])

    def test_too_short_lesson_rejected(self):
        with self.assertRaises(ValidationError):
            book(self.svc, self.ctx, duration_minutes=5)

    def test_outside_working_hours_rejected(self):
        with self.assertRaises(ValidationError):
            book(self.svc, self.ctx, hour=7)

    def test_outside_hours_override(self):
        lesson = book(self.svc, self.ctx, hour=7,
                      allow_outside_hours=True)
        self.assertEqual(lesson["status"], "scheduled")

    def test_lesson_ending_after_close_rejected(self):
        with self.assertRaises(ValidationError):
            book(self.svc, self.ctx, hour=20, minute=30,
                 duration_minutes=45)

    def test_teacher_conflict(self):
        book(self.svc, self.ctx)
        other = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(10, 16, 15),
                student_ids=[other["id"]],
                room_id=make_room(self.svc)["id"])

    def test_room_conflict(self):
        book(self.svc, self.ctx)
        other_teacher = make_teacher(self.svc)
        other_student = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                other_teacher["id"], future(10, 16, 15),
                student_ids=[other_student["id"]],
                room_id=self.ctx["room"]["id"])

    def test_student_conflict(self):
        book(self.svc, self.ctx)
        other_teacher = make_teacher(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                other_teacher["id"], future(10, 16, 15),
                student_ids=[self.ctx["student"]["id"]],
                room_id=make_room(self.svc)["id"])

    def test_back_to_back_ok(self):
        book(self.svc, self.ctx, hour=16)
        lesson = book(self.svc, self.ctx, hour=16, minute=45)
        self.assertEqual(lesson["status"], "scheduled")

    def test_cancelled_lesson_frees_slot(self):
        lesson = book(self.svc, self.ctx)
        self.svc.cancel_lesson(lesson["id"], cancelled_by="teacher",
                               cancelled_at=future(1, 10))
        rebooked = book(self.svc, self.ctx)
        self.assertEqual(rebooked["status"], "scheduled")

    def test_inactive_teacher_rejected(self):
        self.svc.update_teacher(self.ctx["teacher"]["id"], active=False)
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx)

    def test_paused_student_rejected(self):
        self.svc.set_student_status(self.ctx["student"]["id"], "paused")
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx)

    def test_left_student_rejected(self):
        self.svc.set_student_status(self.ctx["student"]["id"], "left")
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx)

    def test_teacher_wrong_instrument(self):
        guitar_teacher = make_teacher(self.svc, instruments=("guitar",))
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                guitar_teacher["id"], future(5, 16),
                student_ids=[self.ctx["student"]["id"]],
                instrument="piano")

    def test_piano_room_without_piano_rejected(self):
        room = make_room(self.svc, has_piano=False)
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx, room_id=room["id"])

    def test_room_capacity_exceeded(self):
        room = make_room(self.svc, capacity=2)
        with self.assertRaises(ValidationError):
            book(self.svc, self.ctx, room_id=room["id"], capacity=5)

    def test_no_credits_rejected(self):
        ctx = make_enrolled(self.svc, credits=1)
        book(self.svc, ctx, days=5)
        with self.assertRaises(ConflictError):
            book(self.svc, ctx, days=6)

    def test_expired_enrollment_rejected(self):
        student = make_student(self.svc)
        teacher = make_teacher(self.svc)
        from helpers import make_plan
        plan = make_plan(self.svc, validity_days=10)
        enrollment = self.svc.enroll(
            student["id"], plan["id"],
            starts_on=past_date(5).isoformat())
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                teacher["id"], future(30, 16),
                student_ids=[student["id"]],
                enrollments={student["id"]: enrollment["id"]})

    def test_paused_enrollment_rejected(self):
        self.svc.set_enrollment_status(
            self.ctx["enrollment"]["id"], "paused")
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx)

    def test_enrollment_of_other_student_rejected(self):
        other = make_student(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                student_ids=[other["id"]],
                enrollments={other["id"]:
                             self.ctx["enrollment"]["id"]})

    def test_duplicate_student_in_lesson(self):
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                student_ids=[self.ctx["student"]["id"],
                             self.ctx["student"]["id"]],
                kind="group", capacity=4)

    def test_private_with_two_students_rejected(self):
        other = make_student(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                student_ids=[self.ctx["student"]["id"], other["id"]],
                kind="private")

    def test_trial_without_enrollment_ok(self):
        student = make_student(self.svc)
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(5, 18),
            student_ids=[student["id"]], kind="trial",
            room_id=self.ctx["room"]["id"])
        self.assertEqual(lesson["kind"], "trial")
        self.assertEqual(lesson["students"][0]["credit_consumed"], 0)

    def test_missing_teacher(self):
        with self.assertRaises(NotFoundError):
            self.svc.create_lesson(999, future(5, 16),
                                   student_ids=[])


class GroupLessonTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.teacher = make_teacher(self.svc)
        self.room = make_room(self.svc, capacity=10)
        self.students = [make_student(self.svc) for _ in range(3)]

    def _group(self, capacity=3, **kwargs):
        return self.svc.create_lesson(
            self.teacher["id"], future(5, 17), duration_minutes=60,
            student_ids=[s["id"] for s in self.students],
            room_id=self.room["id"], kind="group",
            capacity=capacity, **kwargs)

    def test_group_lesson(self):
        lesson = self._group()
        self.assertEqual(len(lesson["students"]), 3)

    def test_group_over_capacity(self):
        with self.assertRaises(ValidationError):
            self._group(capacity=2)

    def test_join_group(self):
        lesson = self.svc.create_lesson(
            self.teacher["id"], future(5, 17), duration_minutes=60,
            student_ids=[self.students[0]["id"]],
            room_id=self.room["id"], kind="group", capacity=3)
        joined = self.svc.add_student_to_lesson(
            lesson["id"], self.students[1]["id"])
        self.assertEqual(len(joined["students"]), 2)

    def test_join_full_group_rejected(self):
        lesson = self._group(capacity=3)
        extra = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_student_to_lesson(lesson["id"], extra["id"])

    def test_join_twice_rejected(self):
        lesson = self._group()
        with self.assertRaises(ConflictError):
            self.svc.add_student_to_lesson(
                lesson["id"], self.students[0]["id"])

    def test_join_conflicting_student_rejected(self):
        lesson = self._group()
        other_teacher = make_teacher(self.svc)
        busy = make_student(self.svc)
        self.svc.create_lesson(
            other_teacher["id"], future(5, 17, 30),
            student_ids=[busy["id"]],
            room_id=make_room(self.svc)["id"])
        roomy = self.svc.create_lesson(
            self.teacher["id"], future(6, 17), duration_minutes=60,
            student_ids=[], room_id=self.room["id"], kind="group",
            capacity=5)
        # busy is free on day 6; make a real clash on day 5 instead
        with self.assertRaises(ConflictError):
            self.svc.add_student_to_lesson(lesson["id"], busy["id"])
        self.assertIsNotNone(roomy["id"])

    def test_leave_group_timely_grants_makeup(self):
        ctx = make_enrolled(self.svc)
        lesson = self.svc.create_lesson(
            ctx["teacher"]["id"], future(10, 17), duration_minutes=60,
            student_ids=[ctx["student"]["id"],
                         self.students[0]["id"]],
            enrollments={ctx["student"]["id"]:
                         ctx["enrollment"]["id"]},
            room_id=make_room(self.svc, capacity=10)["id"],
            kind="group", capacity=4)
        result = self.svc.cancel_student_from_lesson(
            lesson["id"], ctx["student"]["id"], cancelled_by="student",
            cancelled_at=future(1, 10))
        self.assertEqual(result["status"], "scheduled")
        self.assertIsNotNone(
            result["cancellation"]["students"][0]["makeup_credit_id"])

    def test_last_student_leaving_cancels_lesson(self):
        ctx = make_enrolled(self.svc)
        lesson = book(self.svc, ctx, days=10)
        result = self.svc.cancel_student_from_lesson(
            lesson["id"], ctx["student"]["id"], cancelled_by="student",
            cancelled_at=future(1, 10))
        self.assertEqual(result["status"], "cancelled_student")


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc, credits=10)

    def test_teacher_cancel_grants_makeup_not_refund(self):
        lesson = book(self.svc, self.ctx, days=10)
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="teacher",
            cancelled_at=future(9, 10))
        self.assertEqual(result["status"], "cancelled_teacher")
        summary = result["cancellation"]["students"][0]
        self.assertIsNotNone(summary["makeup_credit_id"])
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        # Reserved credit converted to make-up, not refunded too.
        self.assertEqual(enrollment["credits_remaining"], 9)
        makeups = self.svc.list_makeup_credits(
            student_id=self.ctx["student"]["id"], status="available")
        self.assertEqual(len(makeups), 1)

    def test_timely_student_cancel_grants_makeup(self):
        lesson = book(self.svc, self.ctx, days=10)
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="student",
            cancelled_at=future(8, 10))
        self.assertTrue(result["cancellation"]["outcome"]["timely"])
        self.assertIsNotNone(
            result["cancellation"]["students"][0]["makeup_credit_id"])

    def test_late_student_cancel_consumes_credit(self):
        lesson = book(self.svc, self.ctx, days=10, hour=16)
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="student",
            cancelled_at=future(10, 10))
        self.assertFalse(result["cancellation"]["outcome"]["timely"])
        self.assertIsNone(
            result["cancellation"]["students"][0]["makeup_credit_id"])
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["credits_remaining"], 9)

    def test_late_cancel_fee_invoice(self):
        self.svc.set_setting("late_cancel_fee_cents", "5000")
        lesson = book(self.svc, self.ctx, days=10, hour=16)
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="student",
            cancelled_at=future(10, 10))
        summary = result["cancellation"]["students"][0]
        self.assertEqual(summary["fee_cents"], 5000)
        invoice = self.svc.get_invoice(summary["fee_invoice_id"])
        self.assertEqual(invoice["kind"], "fee")
        self.assertEqual(invoice["total_cents"], 5000)
        self.assertEqual(result["cancellation_fee_cents"], 5000)

    def test_late_cancel_credit_refund_policy(self):
        self.svc.set_setting("late_cancel_consumes_credit", "0")
        lesson = book(self.svc, self.ctx, days=10, hour=16)
        self.svc.cancel_lesson(lesson["id"], cancelled_by="student",
                               cancelled_at=future(10, 10))
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["credits_remaining"], 10)

    def test_cancel_completed_rejected(self):
        lesson = book(self.svc, self.ctx, days=-1)
        self.svc.complete_lesson(lesson["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_lesson(lesson["id"])

    def test_cancel_twice_rejected(self):
        lesson = book(self.svc, self.ctx, days=10)
        self.svc.cancel_lesson(lesson["id"], cancelled_by="teacher",
                               cancelled_at=future(1, 10))
        with self.assertRaises(ConflictError):
            self.svc.cancel_lesson(lesson["id"])

    def test_makeup_credit_books_makeup_lesson(self):
        lesson = book(self.svc, self.ctx, days=10)
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="teacher",
            cancelled_at=future(9, 10))
        makeup_id = result["cancellation"]["students"][0][
            "makeup_credit_id"]
        makeup_lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(12, 16),
            student_ids=[self.ctx["student"]["id"]],
            makeup_credit_ids={self.ctx["student"]["id"]: makeup_id},
            room_id=self.ctx["room"]["id"], kind="makeup")
        self.assertEqual(makeup_lesson["kind"], "makeup")
        credit = self.svc.list_makeup_credits(
            student_id=self.ctx["student"]["id"])[0]
        self.assertEqual(credit["status"], "used")

    def test_makeup_credit_reuse_rejected(self):
        credit = self.svc.grant_makeup_credit(
            self.ctx["student"]["id"], "goodwill")
        self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(12, 16),
            student_ids=[self.ctx["student"]["id"]],
            makeup_credit_ids={self.ctx["student"]["id"]:
                               credit["id"]},
            room_id=self.ctx["room"]["id"], kind="makeup")
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(13, 16),
                student_ids=[self.ctx["student"]["id"]],
                makeup_credit_ids={self.ctx["student"]["id"]:
                                   credit["id"]},
                room_id=self.ctx["room"]["id"], kind="makeup")

    def test_makeup_credit_of_other_student_rejected(self):
        other = make_student(self.svc)
        credit = self.svc.grant_makeup_credit(other["id"], "goodwill")
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(12, 16),
                student_ids=[self.ctx["student"]["id"]],
                makeup_credit_ids={self.ctx["student"]["id"]:
                                   credit["id"]},
                room_id=self.ctx["room"]["id"], kind="makeup")

    def test_expired_makeup_credit_rejected(self):
        credit = self.svc.grant_makeup_credit(
            self.ctx["student"]["id"], "old",
            expires_on=future_date(3).isoformat())
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(12, 16),
                student_ids=[self.ctx["student"]["id"]],
                makeup_credit_ids={self.ctx["student"]["id"]:
                                   credit["id"]},
                room_id=self.ctx["room"]["id"], kind="makeup")

    def test_cancelling_makeup_lesson_releases_credit(self):
        credit = self.svc.grant_makeup_credit(
            self.ctx["student"]["id"], "goodwill")
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(12, 16),
            student_ids=[self.ctx["student"]["id"]],
            makeup_credit_ids={self.ctx["student"]["id"]:
                               credit["id"]},
            room_id=self.ctx["room"]["id"], kind="makeup")
        self.svc.cancel_lesson(lesson["id"], cancelled_by="teacher",
                               cancelled_at=future(11, 10))
        credits = self.svc.list_makeup_credits(
            student_id=self.ctx["student"]["id"], status="available")
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["id"], credit["id"])

    def test_expire_makeup_credits(self):
        credit = self.svc.grant_makeup_credit(
            self.ctx["student"]["id"], "old",
            expires_on=future_date(1).isoformat(),
            granted_on=past_date(90))
        expired = self.svc.expire_makeup_credits(
            as_of=future_date(2))
        self.assertIn(credit["id"], expired)


class AttendanceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)

    def test_mark_present(self):
        lesson = book(self.svc, self.ctx, days=2)
        result = self.svc.mark_attendance(
            lesson["id"], self.ctx["student"]["id"], "present")
        self.assertEqual(result["students"][0]["attendance"],
                         "present")

    def test_mark_late_and_absent(self):
        lesson = book(self.svc, self.ctx, days=2)
        self.svc.mark_attendance(lesson["id"],
                                 self.ctx["student"]["id"], "late")
        result = self.svc.mark_attendance(
            lesson["id"], self.ctx["student"]["id"], "absent")
        self.assertEqual(result["students"][0]["attendance"], "absent")

    def test_excused_grants_makeup_once(self):
        lesson = book(self.svc, self.ctx, days=2)
        self.svc.mark_attendance(lesson["id"],
                                 self.ctx["student"]["id"], "excused")
        self.svc.mark_attendance(lesson["id"],
                                 self.ctx["student"]["id"], "excused")
        makeups = self.svc.list_makeup_credits(
            student_id=self.ctx["student"]["id"], status="available")
        self.assertEqual(len(makeups), 1)

    def test_attendance_bad_value(self):
        lesson = book(self.svc, self.ctx, days=2)
        with self.assertRaises(ValidationError):
            self.svc.mark_attendance(
                lesson["id"], self.ctx["student"]["id"], "sleepy")

    def test_attendance_unknown_student(self):
        lesson = book(self.svc, self.ctx, days=2)
        with self.assertRaises(NotFoundError):
            self.svc.mark_attendance(lesson["id"], 999, "present")

    def test_complete_lesson_defaults_present(self):
        lesson = book(self.svc, self.ctx, days=-1)
        result = self.svc.complete_lesson(
            lesson["id"], practice_assignment="Scales in G major")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["students"][0]["attendance"],
                         "present")
        self.assertEqual(result["practice_assignment"],
                         "Scales in G major")

    def test_complete_twice_rejected(self):
        lesson = book(self.svc, self.ctx, days=-1)
        self.svc.complete_lesson(lesson["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_lesson(lesson["id"])

    def test_lesson_notes_update(self):
        lesson = book(self.svc, self.ctx, days=2)
        result = self.svc.update_lesson_notes(
            lesson["id"], notes="Worked on posture",
            practice_assignment="Two pages of Hanon")
        self.assertEqual(result["notes"], "Worked on posture")

    def test_reschedule(self):
        lesson = book(self.svc, self.ctx, days=5, hour=16)
        moved = self.svc.reschedule_lesson(lesson["id"], future(6, 17))
        self.assertIn("T17:00", moved["starts_at"])

    def test_reschedule_into_conflict(self):
        book(self.svc, self.ctx, days=6, hour=17)
        lesson = book(self.svc, self.ctx, days=5, hour=16)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_lesson(lesson["id"], future(6, 17))

    def test_reschedule_completed_rejected(self):
        lesson = book(self.svc, self.ctx, days=-1)
        self.svc.complete_lesson(lesson["id"])
        with self.assertRaises(ConflictError):
            self.svc.reschedule_lesson(lesson["id"], future(5, 16))

    def test_list_lessons_filters(self):
        book(self.svc, self.ctx, days=3)
        book(self.svc, self.ctx, days=4)
        self.assertEqual(len(self.svc.list_lessons(
            teacher_id=self.ctx["teacher"]["id"])), 2)
        self.assertEqual(len(self.svc.list_lessons(
            on_date=future_date(3))), 1)
        self.assertEqual(len(self.svc.list_lessons(
            student_id=self.ctx["student"]["id"])), 2)


class RecurringTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc, credits=20)

    def _slot(self, weekday=None, **kwargs):
        weekday = future_date(3).weekday() if weekday is None else weekday
        return self.svc.add_recurring_slot(
            self.ctx["teacher"]["id"], weekday, "16:00", "16:45",
            student_ids=[self.ctx["student"]["id"]],
            enrollments={self.ctx["student"]["id"]:
                         self.ctx["enrollment"]["id"]},
            room_id=self.ctx["room"]["id"], **kwargs)

    def test_add_slot(self):
        slot = self._slot()
        self.assertEqual(len(slot["students"]), 1)

    def test_slot_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.svc.add_recurring_slot(
                self.ctx["teacher"]["id"], 1, "17:00", "16:00")

    def test_slot_teacher_clash(self):
        slot = self._slot()
        other = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_recurring_slot(
                self.ctx["teacher"]["id"], slot["weekday"],
                "16:30", "17:15", student_ids=[other["id"]],
                room_id=make_room(self.svc)["id"])

    def test_slot_student_clash(self):
        slot = self._slot()
        other_teacher = make_teacher(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_recurring_slot(
                other_teacher["id"], slot["weekday"], "16:30", "17:15",
                student_ids=[self.ctx["student"]["id"]],
                room_id=make_room(self.svc)["id"])

    def test_generate_lessons(self):
        slot = self._slot()
        start = future_date(3)
        result = self.svc.generate_lessons(
            slot["id"], start, start + timedelta(days=27))
        self.assertEqual(len(result["created_lesson_ids"]), 4)
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["credits_remaining"], 16)

    def test_generate_is_idempotent(self):
        slot = self._slot()
        start = future_date(3)
        self.svc.generate_lessons(slot["id"], start,
                                  start + timedelta(days=13))
        again = self.svc.generate_lessons(
            slot["id"], start, start + timedelta(days=13))
        self.assertEqual(again["created_lesson_ids"], [])
        self.assertEqual(len(again["skipped"]), 2)

    def test_generate_skips_creditless_weeks(self):
        ctx = make_enrolled(self.svc, credits=2)
        weekday = future_date(3).weekday()
        slot = self.svc.add_recurring_slot(
            ctx["teacher"]["id"], weekday, "18:00", "18:45",
            student_ids=[ctx["student"]["id"]],
            enrollments={ctx["student"]["id"]:
                         ctx["enrollment"]["id"]},
            room_id=ctx["room"]["id"])
        start = future_date(3)
        result = self.svc.generate_lessons(
            slot["id"], start, start + timedelta(days=27))
        self.assertEqual(len(result["created_lesson_ids"]), 2)
        self.assertEqual(len(result["skipped"]), 2)

    def test_generate_bad_range(self):
        slot = self._slot()
        with self.assertRaises(ValidationError):
            self.svc.generate_lessons(slot["id"], future_date(10),
                                      future_date(3))

    def test_deactivate_slot(self):
        slot = self._slot()
        self.svc.deactivate_recurring_slot(slot["id"])
        self.assertEqual(self.svc.list_recurring_slots(), [])
        with self.assertRaises(ConflictError):
            self.svc.generate_lessons(slot["id"], future_date(3),
                                      future_date(10))


if __name__ == "__main__":
    unittest.main()
