"""Regression tests for the independent review findings
(docs/REVIEW.md): C1-C3, M1-M8 and the Minor list."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime

from helpers import DanceTestCase
from dancedesk import DanceService
from dancedesk.cli import main as cli_main
from dancedesk.domain import parse_date, parse_datetime
from dancedesk.errors import ConflictError, ValidationError
from dancedesk.io_csv import CsvIO, backup_json, restore_json
from dancedesk.web import make_server, render_dashboard

CLOCK = lambda: datetime(2026, 2, 2, 9, 0)  # noqa: E731


def run_concurrently(fn_a, fn_b):
    """Run two callables released at the same instant; return
    (results, errors) lists."""
    barrier = threading.Barrier(2)
    results, errors = [], []

    def wrap(fn):
        barrier.wait(timeout=10)
        try:
            results.append(fn())
        except Exception as exc:  # noqa: BLE001 - asserted by caller
            errors.append(exc)

    threads = [threading.Thread(target=wrap, args=(fn,))
               for fn in (fn_a, fn_b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results, errors


class DashboardHttpTests(DanceTestCase):
    def test_c1_dashboard_serves_over_real_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "dash.db")
            seed = DanceService(db, clock=CLOCK)
            seed.add_studio("Main Studio", 20, floor_type="sprung")
            seed.close()
            server = make_server(db, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever,
                                      daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                for _ in range(3):
                    with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/",
                            timeout=10) as response:
                        self.assertEqual(response.status, 200)
                        body = response.read().decode("utf-8")
                    self.assertIn("DanceDesk Pro", body)
                # Concurrent requests must not crash either.
                results, errors = run_concurrently(
                    lambda: urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/",
                        timeout=10).status,
                    lambda: urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/",
                        timeout=10).status)
                self.assertEqual(errors, [])
                self.assertEqual(sorted(results), [200, 200])
            finally:
                server.shutdown()
                server.server_close()

    def test_minor_dashboard_upcoming_excludes_past(self):
        self.session(starts_at="2026-01-05T17:00", title="Past Class")
        self.session(starts_at="2026-02-09T17:00", title="Future Class")
        self.svc.add_performance("Past Show", "2026-01-10T19:00")
        self.svc.add_performance("Future Show", "2026-06-20T19:00")
        html = render_dashboard(self.svc, today="2026-02-02")
        self.assertIn("Future Class", html)
        self.assertNotIn("Past Class", html)
        self.assertIn("Future Show", html)
        self.assertNotIn("Past Show", html)

    def test_minor_serve_non_localhost_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                server = make_server(os.path.join(tmp, "x.db"),
                                     host="0.0.0.0", port=0)
            server.server_close()
            self.assertIn("WARNING", err.getvalue())


class ConcurrencyTests(unittest.TestCase):
    """C2: two connections on one file (two terminals)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "studio.db")
        self.a = DanceService(self.db, clock=CLOCK)
        self.b = DanceService(self.db, clock=CLOCK)
        self.studio = self.a.add_studio("Main", 20,
                                        floor_type="sprung")
        self.vera = self.a.add_instructor("Vera", ["ballet"])
        self.pack = self.a.add_plan("Pack", "pack", 10000,
                                    credits_included=10,
                                    validity_days=365)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.tmp.cleanup()

    def _student(self, svc, name, plan=None):
        student = svc.add_student(
            name, email=f"{name.lower()}@example.com",
            birthdate="2000-01-15", waiver_signed=True,
            waiver_expires="2027-12-31")
        enrollment = svc.enroll(student["id"],
                                (plan or self.pack)["id"],
                                starts_on="2026-01-01")
        return student, enrollment

    def _session(self, svc, starts="2026-02-02T17:00", **kwargs):
        return svc.create_session(self.vera["id"], self.studio["id"],
                                  "ballet", starts, **kwargs)

    def test_c2_capacity_one_not_overbooked(self):
        session = self._session(self.a, capacity=1)
        first, _ = self._student(self.a, "First")
        second, _ = self._student(self.a, "Second")
        results, errors = run_concurrently(
            lambda: self.a.book(session["id"], first["id"]),
            lambda: self.b.book(session["id"], second["id"]))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ConflictError)
        self.assertEqual(
            self.a.get_session(session["id"])["booked_count"], 1)

    def test_c2_one_credit_not_double_spent(self):
        trial = self.a.add_plan("Trial", "trial", 1000,
                                credits_included=1, validity_days=365)
        student, enrollment = self._student(self.a, "Solo", plan=trial)
        one = self._session(self.a, "2026-02-02T17:00")
        two = self._session(self.a, "2026-02-03T17:00")
        results, errors = run_concurrently(
            lambda: self.a.book(one["id"], student["id"]),
            lambda: self.b.book(two["id"], student["id"]))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        refreshed = self.a.get_enrollment(enrollment["id"])
        self.assertEqual(refreshed["credits_used"], 1)
        self.assertEqual(refreshed["credits_remaining"], 0)

    def test_c2_invoice_not_double_paid(self):
        student, enrollment = self._student(self.a, "Payer")
        invoice_id = enrollment["invoice_id"]
        results, errors = run_concurrently(
            lambda: self.a.record_payment(invoice_id, 10000),
            lambda: self.b.record_payment(invoice_id, 10000))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        invoice = self.a.get_invoice(invoice_id)
        self.assertEqual(invoice["paid_cents"], 10000)
        self.assertEqual(invoice["balance_cents"], 0)
        self.assertEqual(invoice["status"], "paid")

    def test_c2_tickets_not_oversold_and_stock_not_negative(self):
        performance = self.a.add_performance(
            "Recital", "2026-06-20T19:00", ticket_price_cents=1000,
            ticket_capacity=1)
        results, errors = run_concurrently(
            lambda: self.a.sell_tickets(performance["id"], 1),
            lambda: self.b.sell_tickets(performance["id"], 1))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        product = self.a.add_product("SHOE", "Shoes", 1000,
                                     stock_qty=1)
        results, errors = run_concurrently(
            lambda: self.a.sell(
                [{"product_id": product["id"], "quantity": 1}]),
            lambda: self.b.sell(
                [{"product_id": product["id"], "quantity": 1}]))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.a.get_product(product["id"])["stock_qty"],
                         0)


class DoubleMakeupTests(DanceTestCase):
    def _booked(self):
        student, enrollment = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        return student, enrollment, booking

    def test_c3_excused_then_cancel_booking_no_second_makeup(self):
        student, _, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(booking["id"],
                                    now="2026-02-01T17:00")
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"], status="available")), 1)

    def test_c3_excused_then_cancel_session_no_second_makeup(self):
        student, _, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "excused",
                                 now="2026-02-02T18:00")
        self.svc.cancel_session(booking["session_id"], by="studio",
                                now="2026-02-02T19:00")
        self.assertEqual(len(self.svc.list_makeups(
            student_id=student["id"], status="available")), 1)

    def test_c3_present_then_cancel_rejected(self):
        _, _, booking = self._booked()
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(booking["id"],
                                    now="2026-02-01T17:00")


class TimeMachineTests(DanceTestCase):
    def test_m1_cannot_book_past_class(self):
        student, _ = self.enrolled_student(starts_on="2020-01-01")
        past = self.session(starts_at="2026-01-05T17:00")
        with self.assertRaises(ConflictError):
            self.svc.book(past["id"], student["id"])
        with self.assertRaises(ConflictError):
            self.svc.join_waitlist(past["id"], student["id"])

    def test_m1_attendance_timing(self):
        student, _ = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(booking["id"], "present",
                                     now="2026-02-01T17:00")
        # Excused may be reported in advance.
        result = self.svc.mark_attendance(booking["id"], "excused",
                                          now="2026-02-01T17:00")
        self.assertEqual(result["settlement"], "excused_makeup")

    def test_m1_cannot_complete_future_class_into_payroll(self):
        session = self.session(starts_at="2026-03-02T17:00")
        with self.assertRaises(ConflictError):
            self.svc.complete_session(session["id"],
                                      now="2026-02-02T09:00")
        report = self.reports.instructor_payroll("2026-03-01",
                                                 "2026-03-31")
        self.assertEqual(report["total_pay_cents"], 0)
        done = self.svc.complete_session(session["id"],
                                         now="2026-03-02T18:00")
        self.assertEqual(done["status"], "completed")


class UpdateValidationTests(DanceTestCase):
    def test_m2_update_minor_cannot_drop_guardian(self):
        minor = self.student(birthdate="2018-05-01",
                             guardian_name="Parent",
                             guardian_phone="050-1")
        with self.assertRaises(ValidationError):
            self.svc.update_student(minor["id"], guardian_name="",
                                    guardian_phone="",
                                    guardian_email="")
        self.assertEqual(self.svc.get_student(minor["id"])
                         ["guardian_name"], "Parent")

    def test_m2_update_future_birthdate_rejected(self):
        student = self.student()
        with self.assertRaises(ValidationError):
            self.svc.update_student(student["id"],
                                    birthdate="2999-01-01")


class BookingRevalidationTests(DanceTestCase):
    def test_m3_floor_change_blocks_pointe_booking(self):
        session = self.session(style="pointe")
        self.svc.update_studio(self.main["id"], floor_type="concrete")
        student, _ = self.enrolled_student()
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_m3_instructor_deactivated_or_style_removed(self):
        session = self.session()
        student, _ = self.enrolled_student()
        self.svc.update_instructor(self.vera["id"], active=False)
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])
        self.svc.update_instructor(self.vera["id"], active=True,
                                   styles=["jazz"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])

    def test_m3_studio_deactivated_blocks_booking(self):
        session = self.session()
        self.svc.update_studio(self.main["id"], active=False)
        student, _ = self.enrolled_student()
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], student["id"])


class EnrollmentEndTests(DanceTestCase):
    def test_m4_spent_makeup_voided_and_reported_on_cancel(self):
        student, enrollment = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        future = self.session(starts_at="2026-02-09T17:00")
        rebooked = self.svc.book(future["id"], student["id"])
        self.assertEqual(rebooked["credit_source"], "makeup")
        result = self.svc.cancel_enrollment(enrollment["id"],
                                            now="2026-02-03T10:00")
        self.assertEqual(result["future_bookings_cancelled"], 1)
        self.assertEqual(result["makeups_voided"], 1)
        makeups = self.svc.list_makeups(student_id=student["id"])
        self.assertEqual(makeups[0]["status"], "void")
        self.assertEqual(self.svc.get_booking(rebooked["id"])
                         ["status"], "cancelled")

    def test_m4_excused_after_enrollment_cancel_issues_nothing(self):
        student, enrollment = self.enrolled_student()
        session = self.session()
        booking = self.svc.book(session["id"], student["id"])
        self.svc.complete_session(session["id"],
                                  now="2026-02-02T18:00")
        self.svc.cancel_enrollment(enrollment["id"],
                                   now="2026-02-03T10:00")
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(booking["id"], "excused",
                                     now="2026-02-03T11:00")
        self.assertEqual(self.svc.list_makeups(
            student_id=student["id"], status="available"), [])


class MoneyFixTests(DanceTestCase):
    def test_m5_deposit_applied_to_fees_not_refundable_in_cash(self):
        student = self.student()
        costume = self.svc.add_costume("Tutu", quantity=1,
                                       deposit_cents=1000,
                                       rental_cents=0)
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        returned = self.svc.return_costume(
            loan["id"], returned_on="2026-02-10",
            damage_fee_cents=1000)
        fee_invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(fee_invoice["status"], "paid")
        self.assertEqual(fee_invoice["refundable_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(fee_invoice["id"], 1000)

    def test_m5_only_cash_part_of_fee_is_refundable(self):
        student = self.student()
        costume = self.svc.add_costume("Tutu", quantity=1,
                                       deposit_cents=1000,
                                       rental_cents=0)
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        returned = self.svc.return_costume(
            loan["id"], returned_on="2026-02-10",
            damage_fee_cents=3000)
        fee_id = returned["fee_invoice_id"]
        self.svc.record_payment(fee_id, 2000)
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(fee_id, 3000)
        refund = self.svc.refund_payment(fee_id, 2000)
        self.assertEqual(refund["invoice"]["balance_cents"], 2000)

    def test_m6_fully_paid_enrollment_cancel_stays_refundable(self):
        _, enrollment = self.enrolled_student()
        self.svc.record_payment(enrollment["invoice_id"], 32000)
        cancelled = self.svc.cancel_enrollment(enrollment["id"])
        self.assertEqual(cancelled["invoice"]["status"], "paid")
        refund = self.svc.refund_payment(enrollment["invoice_id"],
                                         32000)
        self.assertEqual(refund["invoice"]["paid_cents"], 0)

    def test_m6_partial_payment_refundable_remainder_forgiven(self):
        _, enrollment = self.enrolled_student()
        self.svc.record_payment(enrollment["invoice_id"], 10000)
        cancelled = self.svc.cancel_enrollment(enrollment["id"])
        self.assertEqual(cancelled["invoice"]["status"],
                         "written_off")
        refund = self.svc.refund_payment(enrollment["invoice_id"],
                                         10000)
        self.assertEqual(refund["invoice"]["status"], "written_off")
        self.assertEqual(refund["invoice"]["balance_cents"], 0)
        self.assertEqual(refund["invoice"]["paid_cents"], 0)


class RestoreValidationTests(DanceTestCase):
    def _payload(self):
        if not getattr(self, "_seeded", False):
            self.enrolled_student()
            self._seeded = True
        return json.loads(backup_json(self.svc))

    def _assert_rejected_and_intact(self, payload):
        with self.assertRaises(ValidationError):
            restore_json(self.svc, json.dumps(payload))
        self.assertEqual(len(self.svc.list_students()), 1)
        # Waiver enforcement still on.
        self.assertEqual(self.svc.get_settings()["waiver_required"],
                         "1")

    def test_m7_bogus_settings_rejected(self):
        payload = self._payload()
        for row in payload["tables"]["settings"]:
            if row["key"] == "waiver_required":
                row["value"] = "banana"
            if row["key"] == "free_cancel_hours":
                row["value"] = "abc"
        self._assert_rejected_and_intact(payload)

    def test_m7_negative_invoice_rejected(self):
        payload = self._payload()
        payload["tables"]["invoices"][0]["amount_cents"] = -5000
        self._assert_rejected_and_intact(payload)

    def test_m7_empty_and_truncated_backups_rejected(self):
        payload = self._payload()
        payload["tables"] = {}
        self._assert_rejected_and_intact(payload)
        payload = self._payload()
        for table in payload["tables"]:
            payload["tables"][table] = []
        self._assert_rejected_and_intact(payload)

    def test_m7_duplicate_and_empty_rows_are_validation_errors(self):
        payload = self._payload()
        duplicate = dict(payload["tables"]["studios"][0])
        duplicate["id"] = 999
        payload["tables"]["studios"].append(duplicate)
        self._assert_rejected_and_intact(payload)
        payload = self._payload()
        payload["tables"]["students"] = [{}]
        self._assert_rejected_and_intact(payload)

    def test_m7_schema_version_bool_and_credit_overflow(self):
        payload = self._payload()
        payload["schema_version"] = True
        self._assert_rejected_and_intact(payload)
        payload = self._payload()
        payload["tables"]["enrollments"][0]["credits_used"] = 999
        self._assert_rejected_and_intact(payload)


class PerformanceLifecycleTests(DanceTestCase):
    def _performance(self, **kwargs):
        kwargs.setdefault("ticket_price_cents", 1000)
        kwargs.setdefault("ticket_capacity", 10)
        return self.svc.add_performance(
            "Recital", "2026-06-20T19:00", **kwargs)

    def test_m8_completed_is_terminal_and_closed(self):
        performance = self._performance()
        self.svc.set_performance_status(performance["id"],
                                        "completed")
        with self.assertRaises(ConflictError):
            self.svc.sell_tickets(performance["id"], 1)
        with self.assertRaises(ConflictError):
            self.svc.assign_cast(performance["id"],
                                 self.student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_performance_status(performance["id"],
                                            "scheduled")

    def test_m8_one_costume_cannot_dress_whole_cast(self):
        performance = self._performance()
        costume = self.svc.add_costume("Solo tutu", quantity=1)
        cast_a = self.svc.assign_cast(performance["id"],
                                      self.student()["id"],
                                      piece="Finale")
        cast_b = self.svc.assign_cast(performance["id"],
                                      self.student()["id"],
                                      piece="Finale")
        self.svc.assign_costume(cast_a["id"], costume["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_costume(cast_b["id"], costume["id"])

    def test_m8_cancel_surfaces_outstanding_tickets(self):
        performance = self._performance()
        sale = self.svc.sell_tickets(performance["id"], 2)
        self.svc.record_payment(sale["invoice_id"], 2000)
        result = self.svc.set_performance_status(performance["id"],
                                                 "cancelled")
        outstanding = result["outstanding_ticket_sales"]
        self.assertEqual(outstanding["sales"], 1)
        self.assertEqual(outstanding["quantity"], 2)
        self.assertEqual(outstanding["refund_due_cents"], 2000)


class MinorFixTests(DanceTestCase):
    def test_overflow_values_are_validation_errors(self):
        with self.assertRaises(ValidationError):
            self.svc.add_studio("Huge", 10 ** 30)
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Huge", "pack", 10 ** 30,
                              credits_included=1)
        with self.assertRaises(ValidationError):
            self.svc.update_settings(
                {"makeup_expiry_days": "999999999"})

    def test_csv_blank_rows_count_in_error_row_numbers(self):
        text = ("name,capacity\n"
                "\n"
                "Dup Studio,10\n"
                "Dup Studio,12\n")
        result = CsvIO(self.svc).import_csv("studios", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 4)

    def test_csv_export_neutralizes_formula_injection(self):
        self.student("=2+5+cmd|' /C calc'!A0")
        text = CsvIO(self.svc).export_csv("students")
        self.assertIn("'=2+5", text)
        self.assertNotIn("\n=2+5", text)

    def test_level_is_informational_not_a_booking_gate(self):
        # Documented policy: session/student level and student
        # styles are descriptive; plan restrictions are the gate.
        session = self.session(level="company")
        student, _ = self.enrolled_student(level="beginner")
        booking = self.svc.book(session["id"], student["id"])
        self.assertEqual(booking["status"], "booked")

    def test_waitlist_join_promotes_immediately_when_place_free(self):
        # Documented behavior: joining with a free place books it
        # (and the returned entry says so).
        session = self.session(capacity=2)
        waiter, _ = self.enrolled_student()
        entry = self.svc.join_waitlist(session["id"], waiter["id"])
        self.assertEqual(entry["status"], "promoted")
        self.assertEqual(len(entry["promoted"]), 1)

    def test_timetable_slot_duration_cap_matches_sessions(self):
        with self.assertRaises(ValidationError):
            self.svc.add_timetable_slot(
                0, "07:00", self.vera["id"], self.main["id"],
                "ballet", duration_minutes=900)

    def test_datetime_parsing_rejects_offsets_and_bare_dates(self):
        with self.assertRaises(ValidationError):
            parse_datetime("2027-01-04T17:00+05:00")
        with self.assertRaises(ValidationError):
            parse_datetime("2027-01-04")
        with self.assertRaises(ValidationError):
            parse_date("20270104")

    def test_student_search_wildcards_are_literal(self):
        self.student("100% Dancer")
        self.student("Plain Dancer")
        results = self.svc.list_students(search="%")
        self.assertEqual([r["name"] for r in results],
                         ["100% Dancer"])
        self.assertEqual(self.svc.list_students(search="_"), [])

    def test_seed_idempotent_and_atomic(self):
        path = os.path.join(os.path.dirname(__file__), "..",
                            "examples", "demo-data.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        fresh = DanceService(":memory:", clock=CLOCK)
        try:
            first = fresh.seed_demo(data)
            self.assertFalse(first["already_seeded"])
            second = fresh.seed_demo(data)
            self.assertTrue(second["already_seeded"])
            self.assertEqual(second["students"], 0)
            self.assertEqual(len(fresh.list_students()), 5)
        finally:
            fresh.close()
        broken = json.loads(json.dumps(data))
        broken["studios"].append(dict(broken["studios"][0],
                                      key="dupe"))
        fresh = DanceService(":memory:", clock=CLOCK)
        try:
            with self.assertRaises(Exception):
                fresh.seed_demo(broken)
            self.assertEqual(fresh.list_students(), [])
            self.assertEqual(fresh.list_studios(), [])
        finally:
            fresh.close()

    def test_ticket_revenue_is_collected_cash(self):
        performance = self.svc.add_performance(
            "Recital", "2026-06-20T19:00", ticket_price_cents=1000,
            ticket_capacity=10)
        sale = self.svc.sell_tickets(performance["id"], 3)
        report = self.reports.performance_report(performance["id"])
        self.assertEqual(report["ticket_sales_gross_cents"], 3000)
        self.assertEqual(report["ticket_revenue_cents"], 0)
        self.svc.record_payment(sale["invoice_id"], 3000)
        report = self.reports.performance_report(performance["id"])
        self.assertEqual(report["ticket_revenue_cents"], 3000)
        self.assertEqual(report["ticket_outstanding_cents"], 0)

    def test_makeup_restricted_to_missed_class_style(self):
        # Documented policy: a make-up replaces the missed class,
        # so it is restricted to that class's style (or the plan's
        # restriction when the plan has one).
        student, _ = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        cancelled = self.svc.cancel_booking(
            booking["id"], now="2026-02-01T17:00")
        makeup = self.svc.get_makeup(cancelled["makeup_id"])
        self.assertEqual(makeup["style_restriction"], "ballet")

    def test_cli_new_commands_and_error_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")

            def cli(*argv):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli_main(["--db", db, *argv])
                return code, out.getvalue(), err.getvalue()

            _, out, _ = cli("add-instructor", "Vera",
                            "--styles", "ballet")
            instructor_id = json.loads(out)["id"]
            code, out, _ = cli("update-instructor",
                               str(instructor_id),
                               "--styles", "ballet,jazz",
                               "--hourly-rate-cents", "15000")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["styles"],
                             ["ballet", "jazz"])
            _, out, _ = cli("add-studio", "Main", "20")
            studio_id = json.loads(out)["id"]
            code, out, _ = cli("update-studio", str(studio_id),
                               "--floor-type", "sprung")
            self.assertEqual(json.loads(out)["floor_type"], "sprung")
            _, out, _ = cli("add-plan", "Pack", "pack", "10000",
                            "--credits", "5")
            plan_id = json.loads(out)["id"]
            code, out, _ = cli("update-plan", str(plan_id),
                               "--price-cents", "12000")
            self.assertEqual(json.loads(out)["price_cents"], 12000)
            _, out, _ = cli("add-student", "Ava", "--waiver-signed")
            student_id = json.loads(out)["id"]
            code, out, _ = cli("update-student", str(student_id),
                               "--no-waiver-signed")
            self.assertEqual(code, 0)
            self.assertFalse(json.loads(out)["waiver_signed"])
            _, out, _ = cli("add-performance", "Recital",
                            "2099-06-20T19:00",
                            "--ticket-price-cents", "1000",
                            "--ticket-capacity", "10")
            performance_id = json.loads(out)["id"]
            _, out, _ = cli("assign-cast", str(performance_id),
                            str(student_id), "--piece", "Finale")
            cast_id = json.loads(out)["id"]
            code, out, _ = cli("remove-cast", str(cast_id))
            self.assertEqual(code, 0)
            cli("sell-tickets", str(performance_id), "2")
            code, out, _ = cli("list-ticket-sales")
            self.assertEqual(len(json.loads(out)), 1)
            code, out, _ = cli("performance-status",
                               str(performance_id), "completed")
            self.assertEqual(json.loads(out)["status"], "completed")
            code, out, _ = cli("list-sales")
            self.assertEqual(json.loads(out), [])
            # Overflow through the CLI is a JSON error, exit 1.
            code, out, err = cli("add-studio", "Huge",
                                 str(10 ** 30))
            self.assertEqual(code, 1)
            self.assertIn("error", json.loads(err))


if __name__ == "__main__":
    unittest.main()
