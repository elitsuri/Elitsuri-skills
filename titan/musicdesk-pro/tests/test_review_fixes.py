"""Regression tests for every finding in docs/REVIEW.md.

Each test class names the finding(s) it covers: C1-C4 critical,
M1-M16 major, and the eleven minor findings.
"""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

from helpers import (book, future, future_date, make_enrolled,
                     make_reports, make_room, make_service,
                     make_student, make_teacher, past_date)

from musicdesk import io_csv
from musicdesk.cli import main as cli_main
from musicdesk.domain import parse_datetime
from musicdesk.errors import ConflictError, MusicError, ValidationError
from musicdesk.web import make_handler, render_lessons, serve


def available_makeups(svc, student_id):
    return svc.list_makeup_credits(student_id=student_id,
                                   status="available")


def makeup_lesson(svc, ctx, days=12, hour=16):
    """Book, teacher-cancel, and rebook with the make-up credit."""
    if days < 0:
        lesson = book(svc, ctx, days=days, hour=hour - 2)
    else:
        lesson = book(svc, ctx, days=days - 2, hour=hour)
    result = svc.cancel_lesson(lesson["id"], cancelled_by="teacher",
                               cancelled_at=future(1, 10))
    credit_id = result["cancellation"]["students"][0]["makeup_credit_id"]
    makeup = svc.create_lesson(
        ctx["teacher"]["id"], future(days, hour),
        student_ids=[ctx["student"]["id"]],
        makeup_credit_ids={ctx["student"]["id"]: credit_id},
        room_id=ctx["room"]["id"], kind="makeup")
    return makeup, credit_id


class C1CreditSettlementTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        self.sid = self.ctx["student"]["id"]

    def test_flip_flop_mints_exactly_one(self):
        lesson = book(self.svc, self.ctx, days=5)
        for attendance in ("excused", "present", "excused", "absent",
                           "excused"):
            self.svc.mark_attendance(lesson["id"], self.sid, attendance)
        self.assertEqual(len(available_makeups(self.svc, self.sid)), 1)

    def test_excused_then_cancel_grants_no_second(self):
        lesson = book(self.svc, self.ctx, days=5)
        self.svc.mark_attendance(lesson["id"], self.sid, "excused")
        self.svc.cancel_lesson(lesson["id"], cancelled_by="student",
                               cancelled_at=future(1, 10))
        self.assertEqual(len(available_makeups(self.svc, self.sid)), 1)

    def test_present_student_cannot_be_cancelled(self):
        lesson = book(self.svc, self.ctx, days=5)
        self.svc.mark_attendance(lesson["id"], self.sid, "present")
        with self.assertRaises(ConflictError):
            self.svc.cancel_lesson(lesson["id"],
                                   cancelled_by="teacher",
                                   cancelled_at=future(1, 10))
        with self.assertRaises(ConflictError):
            self.svc.cancel_student_from_lesson(
                lesson["id"], self.sid, cancelled_by="teacher",
                cancelled_at=future(1, 10))
        self.assertEqual(available_makeups(self.svc, self.sid), [])

    def test_completed_lesson_flip_flop(self):
        lesson = book(self.svc, self.ctx, days=-1)
        self.svc.complete_lesson(lesson["id"])
        for attendance in ("excused", "present", "excused"):
            self.svc.mark_attendance(lesson["id"], self.sid, attendance)
        self.assertEqual(len(available_makeups(self.svc, self.sid)), 1)

    def test_unexcuse_blocked_after_makeup_spent(self):
        lesson = book(self.svc, self.ctx, days=5)
        self.svc.mark_attendance(lesson["id"], self.sid, "excused")
        credit = available_makeups(self.svc, self.sid)[0]
        self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(7, 16),
            student_ids=[self.sid],
            makeup_credit_ids={self.sid: credit["id"]},
            room_id=self.ctx["room"]["id"], kind="makeup")
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(lesson["id"], self.sid, "present")


class C2EnrollmentLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        self.eid = self.ctx["enrollment"]["id"]

    def test_set_status_cancelled_rejected(self):
        book(self.svc, self.ctx, days=5)
        with self.assertRaises(ConflictError):
            self.svc.set_enrollment_status(self.eid, "cancelled")
        enrollment = self.svc.get_enrollment(self.eid)
        self.assertEqual(enrollment["status"], "active")

    def test_adjust_credits_on_dead_enrollment_rejected(self):
        self.svc.cancel_enrollment(self.eid)
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(self.eid, 5, "top up")
        ctx2 = make_enrolled(self.svc)
        self.svc.set_enrollment_status(ctx2["enrollment"]["id"],
                                       "completed")
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(ctx2["enrollment"]["id"], 1, "x")

    def test_expired_cannot_flip_back_to_active(self):
        self.svc.expire_enrollments(as_of=future_date(365))
        self.assertEqual(
            self.svc.get_enrollment(self.eid)["status"], "expired")
        with self.assertRaises(ConflictError):
            self.svc.set_enrollment_status(self.eid, "active")
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(self.eid, 1, "x")

    def test_pause_resume_still_works(self):
        self.svc.set_enrollment_status(self.eid, "paused")
        resumed = self.svc.set_enrollment_status(self.eid, "active")
        self.assertEqual(resumed["status"], "active")


class C3DepositAccountingTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.reports = make_reports(self.svc)
        self.student = make_student(self.svc, instrument="violin")
        self.item = self.svc.add_rental_instrument(
            "Violin #1", instrument="violin", serial="VN-9",
            deposit_cents=30000, rent_cents=8000)

    def revenue(self):
        return self.reports.revenue_by_month(
            start=past_date(60), end=future_date(1))

    def test_unpaid_deposit_refunds_nothing(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=0,
            rented_on=past_date(10).isoformat(),
            due_on=future_date(10).isoformat())
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["deposit_refund_cents"], 0)
        invoice = self.svc.get_invoice(rental["invoice_id"])
        self.assertEqual(invoice["balance_cents"], 8000)
        self.assertEqual(self.revenue()["total_cash_cents"], 0)

    def test_paid_deposit_is_not_revenue(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000,
            rented_on=past_date(10).isoformat(),
            due_on=future_date(10).isoformat())
        report = self.revenue()
        self.assertEqual(report["total_cash_cents"], 8000)
        self.assertEqual(report["total_invoiced_cents"], 8000)
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["deposit_refund_cents"], 30000)
        self.assertEqual(self.revenue()["total_cash_cents"], 8000)
        kinds = [p["kind"] for p in self.svc.list_payments()]
        self.assertIn("deposit_received", kinds)
        self.assertIn("deposit_refund", kinds)

    def test_late_deduction_becomes_revenue(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000,
            rented_on=past_date(40).isoformat(),
            due_on=past_date(5).isoformat())
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["late_fee_cents"], 2500)
        self.assertEqual(returned["deposit_refund_cents"], 27500)
        report = self.revenue()
        # Rent 8000 + applied late fee 2500, invoiced and cash.
        self.assertEqual(report["total_cash_cents"], 10500)
        self.assertEqual(report["total_invoiced_cents"], 10500)

    def test_partial_payment_fills_deposit_first(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=10000,
            rented_on=past_date(10).isoformat(),
            due_on=future_date(10).isoformat())
        self.assertEqual(rental["deposit_held_cents"], 10000)
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["deposit_refund_cents"], 10000)
        invoice = self.svc.get_invoice(rental["invoice_id"])
        self.assertEqual(invoice["balance_cents"], 8000)

    def test_later_payment_splits_deposit_and_rent(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=0)
        self.svc.record_payment(38000, invoice_id=rental["invoice_id"])
        kinds = sorted(p["kind"] for p in self.svc.list_payments())
        self.assertEqual(kinds, ["deposit_received", "payment"])
        self.assertEqual(self.revenue()["total_cash_cents"], 8000)


class C4RestoreValidationTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        self.snapshot = self.svc.backup()

    def restore_into_fresh(self, snapshot):
        other = make_service()
        make_student(other)
        with self.assertRaises(MusicError):
            other.restore(snapshot)
        # Existing data intact after the failed restore.
        self.assertEqual(len(other.list_students()), 1)
        return other

    def test_negative_credits_rejected(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["tables"]["enrollments"][0]["credits_remaining"] = -50
        self.restore_into_fresh(snap)

    def test_paid_over_total_rejected(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["tables"]["invoices"][0]["paid_cents"] = 999999
        self.restore_into_fresh(snap)

    def test_partial_snapshot_rejected(self):
        snap = {"app": "musicdesk-pro", "version": 2,
                "tables": {"students": self.snapshot["tables"]
                           ["students"]}}
        self.restore_into_fresh(snap)

    def test_unknown_version_rejected(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["version"] = 999
        self.restore_into_fresh(snap)
        snap = json.loads(json.dumps(self.snapshot))
        del snap["version"]
        self.restore_into_fresh(snap)

    def test_text_in_integer_column_rejected(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["tables"]["rooms"][0]["capacity"] = "abc"
        self.restore_into_fresh(snap)

    def test_bad_status_rejected(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["tables"]["students"][0]["status"] = "bogus"
        self.restore_into_fresh(snap)

    def test_unique_violation_is_clean_error(self):
        snap = json.loads(json.dumps(self.snapshot))
        room = dict(snap["tables"]["rooms"][0])
        room["id"] = 999
        snap["tables"]["rooms"].append(room)
        self.restore_into_fresh(snap)

    def test_valid_snapshot_still_restores(self):
        other = make_service()
        result = other.restore(json.dumps(self.snapshot))
        self.assertEqual(result["version"], 2)
        self.assertEqual(len(other.list_students()), 1)


class MajorLessonTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        self.sid = self.ctx["student"]["id"]

    def test_m1_regenerate_after_cancel_does_not_double_consume(self):
        slot = self.svc.add_recurring_slot(
            self.ctx["teacher"]["id"], future_date(3).weekday(),
            "16:00", "16:45", student_ids=[self.sid],
            enrollments={self.sid: self.ctx["enrollment"]["id"]},
            room_id=self.ctx["room"]["id"], instrument="piano")
        first = self.svc.generate_lessons(
            slot["id"], future_date(3), future_date(3))
        self.assertEqual(len(first["created_lesson_ids"]), 1)
        self.svc.cancel_lesson(first["created_lesson_ids"][0],
                               cancelled_by="teacher",
                               cancelled_at=future(1, 10))
        credits = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])["credits_remaining"]
        second = self.svc.generate_lessons(
            slot["id"], future_date(3), future_date(3))
        self.assertEqual(second["created_lesson_ids"], [])
        self.assertEqual(second["skipped"][0]["status"],
                         "cancelled_teacher")
        self.assertEqual(
            self.svc.get_enrollment(
                self.ctx["enrollment"]["id"])["credits_remaining"],
            credits)
        self.assertEqual(len(available_makeups(self.svc, self.sid)), 1)

    def test_m2_private_lesson_join_guard(self):
        lesson = book(self.svc, self.ctx, days=5)
        other = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_student_to_lesson(lesson["id"], other["id"])
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(6, 16),
                student_ids=[self.sid], kind="private", capacity=5)

    def test_m3_both_funding_sources_rejected(self):
        credit = self.svc.grant_makeup_credit(self.sid, "gift")
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(
                self.ctx["teacher"]["id"], future(5, 16),
                student_ids=[self.sid],
                enrollments={self.sid: self.ctx["enrollment"]["id"]},
                makeup_credit_ids={self.sid: credit["id"]},
                room_id=self.ctx["room"]["id"], kind="makeup")
        group = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(6, 16),
            student_ids=[], kind="group", capacity=4,
            room_id=self.ctx["room"]["id"], instrument="piano")
        with self.assertRaises(ValidationError):
            self.svc.add_student_to_lesson(
                group["id"], self.sid,
                enrollment_id=self.ctx["enrollment"]["id"],
                makeup_credit_id=credit["id"])

    def test_m4_makeup_excused_releases_credit(self):
        makeup, credit_id = makeup_lesson(self.svc, self.ctx)
        self.svc.mark_attendance(makeup["id"], self.sid, "excused")
        credits = available_makeups(self.svc, self.sid)
        self.assertEqual([c["id"] for c in credits], [credit_id])
        # And flipping back re-consumes the same credit.
        self.svc.mark_attendance(makeup["id"], self.sid, "present")
        self.assertEqual(available_makeups(self.svc, self.sid), [])

    def test_m4_makeup_late_cancel_no_consume_releases(self):
        self.svc.set_setting("late_cancel_consumes_credit", "0")
        makeup, credit_id = makeup_lesson(self.svc, self.ctx)
        self.svc.cancel_lesson(makeup["id"], cancelled_by="student",
                               cancelled_at=future(12, 10))
        credits = available_makeups(self.svc, self.sid)
        self.assertEqual([c["id"] for c in credits], [credit_id])

    def test_m5_group_fee_accumulates(self):
        self.svc.set_setting("late_cancel_fee_cents", "2000")
        other_ctx = make_enrolled(self.svc)
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(3, 16),
            student_ids=[self.sid, other_ctx["student"]["id"]],
            enrollments={
                self.sid: self.ctx["enrollment"]["id"],
                other_ctx["student"]["id"]:
                    other_ctx["enrollment"]["id"]},
            room_id=self.ctx["room"]["id"], kind="group", capacity=4)
        self.svc.cancel_student_from_lesson(
            lesson["id"], self.sid, cancelled_at=future(3, 10))
        mid = self.svc.get_lesson(lesson["id"])
        self.assertEqual(mid["cancellation_fee_cents"], 2000)
        self.svc.cancel_student_from_lesson(
            lesson["id"], other_ctx["student"]["id"],
            cancelled_at=future(3, 10))
        done = self.svc.get_lesson(lesson["id"])
        self.assertEqual(done["cancellation_fee_cents"], 4000)

    def test_m11_reschedule_validation(self):
        lesson = book(self.svc, self.ctx, days=5)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_lesson(
                lesson["id"], future(400, 16))
        with self.assertRaises(ValidationError):
            self.svc.reschedule_lesson(
                lesson["id"], future(6, 16), duration_minutes=5)
        with self.assertRaises(ValidationError):
            self.svc.reschedule_lesson(
                lesson["id"], future(6, 16), duration_minutes=0)
        with self.assertRaises(ValidationError):
            self.svc.reschedule_lesson(
                lesson["id"], future(6, 16),
                new_ends_at=future(6, 17), duration_minutes=45)

    def test_m12_recurring_slot_validation(self):
        teacher = self.ctx["teacher"]["id"]
        with self.assertRaises(ValidationError):
            self.svc.add_recurring_slot(teacher, "monday", "08:00",
                                        "21:00")
        with self.assertRaises(ValidationError):
            self.svc.add_recurring_slot(
                teacher, "monday", "16:00", "16:45", kind="makeup",
                student_ids=[self.sid])
        no_piano = make_room(self.svc, has_piano=False)
        with self.assertRaises(ConflictError):
            self.svc.add_recurring_slot(
                teacher, "tuesday", "16:00", "16:45",
                student_ids=[self.sid], room_id=no_piano["id"],
                instrument="piano")
        self.svc.set_enrollment_status(self.ctx["enrollment"]["id"],
                                       "paused")
        with self.assertRaises(ConflictError):
            self.svc.add_recurring_slot(
                teacher, "wednesday", "16:00", "16:45",
                student_ids=[self.sid],
                enrollments={self.sid: self.ctx["enrollment"]["id"]},
                instrument="piano")

    def test_m13_grant_makeup_validation(self):
        with self.assertRaises(MusicError):
            self.svc.grant_makeup_credit(self.sid, "x",
                                         enrollment_id=9999)
        other = make_enrolled(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.grant_makeup_credit(
                self.sid, "x",
                enrollment_id=other["enrollment"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.grant_makeup_credit(
                self.sid, "x",
                expires_on=past_date(1).isoformat())

    def test_m14_cancel_enrollment_guards(self):
        lesson = book(self.svc, self.ctx, days=5)
        self.svc.mark_attendance(lesson["id"], self.sid, "present")
        with self.assertRaises(ConflictError):
            self.svc.cancel_enrollment(self.ctx["enrollment"]["id"])
        # Outstanding make-up credits are voided on cancellation.
        ctx2 = make_enrolled(self.svc)
        lesson2 = book(self.svc, ctx2, days=5, hour=18)
        self.svc.cancel_lesson(lesson2["id"], cancelled_by="teacher",
                               cancelled_at=future(1, 10))
        self.assertEqual(
            len(available_makeups(self.svc, ctx2["student"]["id"])), 1)
        result = self.svc.cancel_enrollment(
            ctx2["enrollment"]["id"])
        self.assertEqual(result["makeup_credits_voided"], 1)
        self.assertEqual(
            available_makeups(self.svc, ctx2["student"]["id"]), [])


class MajorReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.reports = make_reports(self.svc)
        self.ctx = make_enrolled(self.svc)

    def payroll(self):
        return self.reports.teacher_payroll(
            start=past_date(7), end=future_date(14))

    def test_m6_rate_snapshot(self):
        lesson = book(self.svc, self.ctx, days=-1)
        self.svc.complete_lesson(lesson["id"])
        self.assertEqual(self.payroll()["total_amount_cents"], 9000)
        self.svc.update_teacher(self.ctx["teacher"]["id"],
                                hourly_rate_cents=24000)
        self.assertEqual(self.payroll()["total_amount_cents"], 9000)

    def test_m6_free_cancel_window_snapshot(self):
        lesson = book(self.svc, self.ctx, days=3, hour=16)
        # Cancel 6 hours ahead: late under the 24h window.
        self.svc.cancel_lesson(lesson["id"], cancelled_by="student",
                               cancelled_at=future(3, 10))
        self.assertEqual(self.payroll()["total_amount_cents"], 9000)
        self.svc.set_setting("free_cancel_hours", "1")
        self.assertEqual(self.payroll()["total_amount_cents"], 9000)

    def test_m7_makeup_lesson_earned_and_empty_not_paid(self):
        makeup, _ = makeup_lesson(self.svc, self.ctx, days=-1, hour=18)
        self.svc.complete_lesson(makeup["id"])
        earned = self.reports.revenue_by_teacher(
            start=past_date(30), end=future_date(1))
        self.assertEqual(earned["total_earned_cents"], 15000)
        empty = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(-1, 19),
            student_ids=[], kind="group", capacity=4,
            room_id=self.ctx["room"]["id"], instrument="piano")
        self.svc.complete_lesson(empty["id"])
        payroll = self.payroll()
        self.assertEqual(payroll["total_empty_lessons"], 1)
        self.assertEqual(payroll["total_lessons_taught"], 1)
        self.assertEqual(payroll["total_amount_cents"], 9000)

    def test_m8_practice_average(self):
        sid = self.ctx["student"]["id"]
        self.svc.log_practice(sid, 45, practiced_on=past_date(9))
        self.svc.log_practice(sid, 45, practiced_on=past_date(1))
        progress = self.reports.student_progress(
            sid, start=past_date(9), end=date.today())
        self.assertEqual(
            progress["avg_practice_minutes_per_day_x100"], 900)


class MajorCsvTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)

    def test_m9_lessons_export_reimports_as_skips(self):
        book(self.svc, self.ctx, days=5)
        cancelled = book(self.svc, self.ctx, days=6)
        self.svc.cancel_lesson(cancelled["id"],
                               cancelled_by="teacher",
                               cancelled_at=future(1, 10))
        text = io_csv.export_csv(self.svc, "lessons")
        result = io_csv.import_csv(self.svc, "lessons", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(len(self.svc.list_lessons()), 2)

    def test_m9_scheduled_lesson_round_trip_fresh_db(self):
        book(self.svc, self.ctx, days=5)
        text = io_csv.export_csv(self.svc, "lessons")
        # Fresh DB with the same people/room/enrollment ids.
        other = make_service()
        other.restore(self.svc.backup())
        for lesson in other.list_lessons():
            other.cancel_lesson(lesson["id"], cancelled_by="teacher",
                                cancelled_at=future(1, 10))
        # Cancelled occurrence is skipped, not resurrected.
        result = io_csv.import_csv(other, "lessons", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 1)

    def test_m9_payments_reimport_does_not_double_pay(self):
        self.svc.record_payment(
            1000, enrollment_id=self.ctx["enrollment"]["id"])
        text = io_csv.export_csv(self.svc, "payments")
        result = io_csv.import_csv(self.svc, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 1)
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["paid_cents"], 1000)
        # Same file without ids is also duplicate-safe.
        plain = ("amount_cents,enrollment_id,method,paid_on,notes\n"
                 f"2000,{self.ctx['enrollment']['id']},cash,"
                 f"{date.today().isoformat()},desk\n")
        first = io_csv.import_csv(self.svc, "payments", plain)
        second = io_csv.import_csv(self.svc, "payments", plain)
        self.assertEqual(first["imported"], 1)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["skipped"], 1)

    def test_m9_students_without_phone_reimport(self):
        text = ("name,instrument,level\n"
                "No Phone Kid,piano,beginner\n")
        first = io_csv.import_csv(self.svc, "students", text)
        second = io_csv.import_csv(self.svc, "students", text)
        self.assertEqual(first["imported"], 1)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["skipped"], 1)

    def test_m10_formula_injection_escaped(self):
        make_student(self.svc, "=2+2+cmd|' /C calc'!A0")
        text = io_csv.export_csv(self.svc, "students")
        self.assertIn("'=2+2", text)
        self.assertNotIn(",=2+2", text)
        # Round-trip restores the original name in a fresh DB.
        other = make_service()
        result = io_csv.import_csv(other, "students", text)
        names = [s["name"] for s in other.list_students()]
        self.assertIn("=2+2+cmd|' /C calc'!A0", names)
        self.assertEqual(result["errors"], [])


class CliAndBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "cli.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, db=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli_main(["--db", db or self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_m15_bad_db_and_port_are_clean_errors(self):
        code, _, err = self.run_cli("student-list", db=self.tmp.name)
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)
        code, _, err = self.run_cli("serve", "--port", "99999")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)

    def test_m16_missing_cli_commands(self):
        self.run_cli("demo")
        code, out, _ = self.run_cli(
            "teacher-update", "1", "--hourly-rate-cents", "13500")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["hourly_rate_cents"], 13500)
        code, out, _ = self.run_cli(
            "student-update", "1", "--level", "advanced")
        self.assertEqual(json.loads(out)["level"], "advanced")
        code, out, _ = self.run_cli(
            "room-update", "1", "--capacity", "9")
        self.assertEqual(json.loads(out)["capacity"], 9)
        code, out, _ = self.run_cli(
            "plan-update", "1", "--price-cents", "111000")
        self.assertEqual(json.loads(out)["price_cents"], 111000)
        for args in (["enrollments-expire"], ["makeup-expire"],
                     ["credit-ledger"], ["sale-list"],
                     ["instrument-status", "1", "maintenance"],
                     ["practice-list"]):
            code, out, err = self.run_cli(*args)
            self.assertEqual(code, 0, (args, err))
        code, out, _ = self.run_cli("practice-list",
                                    "--student-id", "1")
        log_id = json.loads(out)[0]["id"]
        code, out, _ = self.run_cli("practice-update", str(log_id),
                                    "--minutes", "40")
        self.assertEqual(json.loads(out)["minutes"], 40)
        code, out, _ = self.run_cli("practice-delete", str(log_id))
        self.assertEqual(code, 0)

    def test_m16_backup_is_consistent_under_writes(self):
        svc = make_service()
        ctx = make_enrolled(svc)
        stop = threading.Event()

        def writer():
            n = 0
            while not stop.is_set():
                n += 1
                try:
                    svc.log_practice(
                        ctx["student"]["id"], 10,
                        practiced_on=date.today() - timedelta(days=n),
                        instrument=f"inst{n}")
                except MusicError:
                    pass

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        try:
            for _ in range(20):
                snapshot = svc.backup()
                other = make_service()
                other.restore(snapshot)  # FK check must pass
        finally:
            stop.set()
            thread.join(timeout=5)


class MinorTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        self.sid = self.ctx["student"]["id"]

    def test_minor1_update_validation_parity(self):
        with self.assertRaises(ValidationError):
            self.svc.update_student(
                self.sid, birthdate=future_date(30).isoformat())
        with self.assertRaises(ValidationError):
            self.svc.update_student(self.sid, phone="1" * 2000)
        other = make_student(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.update_student(
                other["id"], name=self.ctx["student"]["name"],
                guardian_phone=self.ctx["student"]["guardian_phone"],
                instrument="piano")
        with self.assertRaises(ValidationError):
            self.svc.update_plan(self.ctx["plan"]["id"],
                                 lesson_minutes=9999)

    def test_minor2_teacher_needs_instruments(self):
        with self.assertRaises(ValidationError):
            self.svc.add_teacher("No Instruments")
        with self.assertRaises(ValidationError):
            self.svc.update_teacher(self.ctx["teacher"]["id"],
                                    instruments="")

    def test_minor3_drums_room_enforced(self):
        drums_teacher = make_teacher(self.svc, instruments=("drums",))
        drummer = make_student(self.svc, instrument="drums")
        room = make_room(self.svc, has_drums=False)
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                drums_teacher["id"], future(3, 16),
                student_ids=[drummer["id"]], room_id=room["id"],
                instrument="drums")

    def test_minor4_bogus_filters_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.list_lessons(status="bogus")
        with self.assertRaises(ValidationError):
            self.svc.list_invoices(status="bogus")
        with self.assertRaises(ValidationError):
            self.svc.list_makeup_credits(status="bogus")
        with self.assertRaises(ValidationError):
            self.svc.list_rentals(status="bogus")

    def test_minor5_search_wildcards_escaped(self):
        self.assertEqual(self.svc.list_students(search="%"), [])
        self.assertEqual(self.svc.list_students(search="_"), [])

    def test_minor6_datetime_parsing(self):
        parsed = parse_datetime("2026-12-20T16:00+05:00")
        # Converted to local time, not stripped to 16:00 unless the
        # local offset really is +05:00.
        expected = parse_datetime("2026-12-20T11:00+00:00")
        self.assertEqual(parsed, expected)
        with self.assertRaises(ValidationError):
            self.svc.create_lesson(self.ctx["teacher"]["id"],
                                   "2027-01-05",
                                   student_ids=[self.sid])

    def test_minor7_lifecycle_policy(self):
        paused = make_student(self.svc, status="paused")
        with self.assertRaises(ConflictError):
            self.svc.enroll(paused["id"], self.ctx["plan"]["id"])
        item = self.svc.add_rental_instrument(
            "Cello", instrument="cello", rent_cents=1000)
        with self.assertRaises(ConflictError):
            self.svc.rent_instrument(item["id"], paused["id"])
        left = make_student(self.svc, status="left")
        product = self.svc.add_product("Reeds", price_cents=1000,
                                       stock_qty=5)
        with self.assertRaises(ConflictError):
            self.svc.sell_accessories([(product["id"], 1)],
                                      student_id=left["id"],
                                      paid_cents=0)
        lesson = book(self.svc, self.ctx, days=30)
        with self.assertRaises(ConflictError):
            self.svc.complete_lesson(lesson["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                100, enrollment_id=self.ctx["enrollment"]["id"],
                paid_on=future_date(1).isoformat())
        self.svc.record_payment(
            100, enrollment_id=self.ctx["enrollment"]["id"])
        invoice_id = self.ctx["enrollment"]["invoice_id"]
        with self.assertRaises(ValidationError):
            self.svc.record_refund(
                invoice_id, 50, paid_on=future_date(1).isoformat())
        with self.assertRaises(ConflictError):
            self.svc.log_practice(left["id"], 30)
        self.svc.log_practice(self.sid, 1000, instrument="piano")
        with self.assertRaises(ValidationError):
            self.svc.log_practice(self.sid, 500, instrument="theory")

    def test_minor8_rental_and_sale_loose_ends(self):
        student = make_student(self.svc, instrument="violin")
        item = self.svc.add_rental_instrument(
            "Violin", instrument="violin", serial="VN-8",
            condition="scratched", deposit_cents=10000,
            rent_cents=2000)
        rental = self.svc.rent_instrument(
            item["id"], student["id"], paid_cents=12000)
        self.svc.return_instrument(rental["id"], condition_in="")
        self.assertEqual(
            self.svc.get_rental_instrument(item["id"])["condition"],
            "scratched")
        # Cancel-rental refunds everything and frees the instrument.
        rental2 = self.svc.rent_instrument(
            item["id"], student["id"], paid_cents=12000)
        cancelled = self.svc.cancel_rental(rental2["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["deposit_refund_cents"], 10000)
        self.assertEqual(
            self.svc.get_rental_instrument(item["id"])["status"],
            "available")
        # Full sale refund restocks.
        product = self.svc.add_product("Strings", price_cents=1000,
                                       stock_qty=3)
        sale = self.svc.sell_accessories([(product["id"], 2)],
                                         student_id=self.sid)
        self.assertEqual(
            self.svc.get_product(product["id"])["stock_qty"], 1)
        self.svc.record_refund(sale["invoice_id"], 2000)
        self.assertEqual(
            self.svc.get_product(product["id"])["stock_qty"], 3)

    def test_minor9_web_details(self):
        with self.assertRaises(ValueError):
            serve(self.svc, host="::1", port=99999)
        html = render_lessons(self.svc, on_date=date.today())
        self.assertIn(
            (date.today() + timedelta(days=6)).isoformat(), html)
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/",
                headers={"Host": "evil.example.com"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 403)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                self.assertEqual(
                    resp.headers.get("X-Content-Type-Options"),
                    "nosniff")
                self.assertIn("Content-Security-Policy",
                              resp.headers)
        finally:
            server.shutdown()
            server.server_close()
        # Utilization over 100% is explained and quantified.
        self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(1, 6),
            duration_minutes=120, student_ids=[],
            kind="group", capacity=4, instrument="piano",
            allow_outside_hours=True)
        report = make_reports(self.svc).utilization(
            start=future_date(1), end=future_date(1))
        self.assertIn("outside working hours", report["note"])
        teacher = report["teachers"][0]
        self.assertGreater(teacher["outside_hours_minutes"], 0)

    def test_minor10_batch_expiry_atomic(self):
        ctx2 = make_enrolled(self.svc)
        self.svc.store.conn.execute(
            "CREATE TRIGGER fail_second_expiry BEFORE UPDATE OF "
            "status ON enrollments WHEN NEW.status = 'expired' AND "
            f"OLD.id = {ctx2['enrollment']['id']} BEGIN "
            "SELECT RAISE(ABORT, 'boom'); END")
        with self.assertRaises(Exception):
            self.svc.expire_enrollments(as_of=future_date(365))
        self.assertEqual(
            self.svc.get_enrollment(
                self.ctx["enrollment"]["id"])["status"], "active")

    def test_minor11_packaging_and_cli_kind(self):
        root = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        with open(os.path.join(root, "build-exe.bat"),
                  encoding="utf-8") as handle:
            bat = handle.read()
        self.assertIn(".venv", bat)
        with open(os.path.join(root, "README.md"),
                  encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn("-wal", readme)
        # CLI lesson-add no longer silently converts private->group.
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "x.db")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli_main(["--db", db, "demo"])
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(err):
                code = cli_main([
                    "--db", db, "lesson-add", "1",
                    future(30, 16).strftime("%Y-%m-%dT%H:%M"),
                    "--student-ids", "1,2", "--kind", "private"])
            self.assertEqual(code, 1)
            self.assertIn("exactly one student", err.getvalue())


if __name__ == "__main__":
    unittest.main()


class CompatibilityTests(unittest.TestCase):
    def test_scheduled_lesson_imports_into_fresh_db(self):
        svc = make_service()
        ctx = make_enrolled(svc)
        before = svc.backup()
        book(svc, ctx, days=5)
        text = io_csv.export_csv(svc, "lessons")
        other = make_service()
        other.restore(before)
        result = io_csv.import_csv(other, "lessons", text)
        self.assertEqual(result["imported"], 1, result)
        self.assertEqual(result["errors"], [])
        # The imported booking consumed exactly one credit.
        self.assertEqual(
            other.get_enrollment(
                ctx["enrollment"]["id"])["credits_remaining"], 9)
        again = io_csv.import_csv(other, "lessons", text)
        self.assertEqual(again["imported"], 0)
        self.assertEqual(again["skipped"], 1)

    def test_v1_snapshot_restores(self):
        svc = make_service()
        make_enrolled(svc)
        snap = json.loads(json.dumps(svc.backup()))
        snap["version"] = 1
        for table in snap["tables"].values():
            for row in table:
                for col in ("settlement",
                            "settlement_makeup_credit_id",
                            "payroll_rate_cents",
                            "cancellation_timely",
                            "free_cancel_hours_snapshot",
                            "deposit_cents", "deposit_paid_cents",
                            "deposit_applied_cents", "restocked"):
                    row.pop(col, None)
        other = make_service()
        result = other.restore(snap)
        self.assertEqual(result["version"], 1)
        self.assertEqual(len(other.list_students()), 1)

    def test_existing_db_migrates_new_columns(self):
        from musicdesk.store import Store
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            store = Store(path)
            for table, col in (
                    ("lessons", "payroll_rate_cents"),
                    ("lesson_students", "settlement"),
                    ("invoices", "deposit_cents"),
                    ("rentals", "deposit_paid_cents"),
                    ("sales", "restocked")):
                store.conn.execute(
                    f"ALTER TABLE {table} DROP COLUMN {col}")
            store.close()
            reopened = Store(path)
            try:
                for table, col in (
                        ("lessons", "payroll_rate_cents"),
                        ("lesson_students", "settlement"),
                        ("invoices", "deposit_cents"),
                        ("rentals", "deposit_paid_cents"),
                        ("sales", "restocked")):
                    cols = {r[1] for r in reopened.conn.execute(
                        f"PRAGMA table_info({table})")}
                    self.assertIn(col, cols)
            finally:
                reopened.close()

    def test_generic_refund_keeps_deposit_held_first(self):
        svc = make_service()
        student = make_student(svc, instrument="violin")
        item = svc.add_rental_instrument(
            "Violin", instrument="violin", deposit_cents=30000,
            rent_cents=8000)
        rental = svc.rent_instrument(item["id"], student["id"],
                                     paid_cents=38000)
        svc.record_refund(rental["invoice_id"], 8000)
        kinds = [p["kind"] for p in svc.list_payments()]
        self.assertIn("refund", kinds)
        self.assertNotIn("deposit_refund", kinds)
        returned = svc.return_instrument(rental["id"])
        self.assertEqual(returned["deposit_refund_cents"], 30000)
