import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import DanceTestCase
from dancedesk.cli import main as cli_main
from dancedesk.errors import ValidationError
from dancedesk.io_csv import CsvIO, backup_json, restore_json
from dancedesk.web import render_dashboard


class ReportTests(DanceTestCase):
    def test_summary_counts(self):
        self.enrolled_student()
        summary = self.reports.summary(today="2026-02-01")
        self.assertEqual(summary["active_students"], 1)
        self.assertEqual(summary["active_enrollments"], 1)
        self.assertEqual(summary["outstanding_cents"], 32000)

    def test_outstanding_sorted_by_overdue(self):
        student = self.student()
        self.svc.create_invoice(student["id"], 1000,
                                issued_on="2026-01-01",
                                due_on="2026-01-10")
        self.svc.create_invoice(student["id"], 2000,
                                issued_on="2026-01-20",
                                due_on="2026-02-01")
        report = self.reports.outstanding(today="2026-02-15")
        self.assertEqual(report["total_outstanding_cents"], 3000)
        self.assertGreater(report["invoices"][0]["days_overdue"],
                           report["invoices"][1]["days_overdue"])

    def test_arrears_aging_buckets(self):
        student = self.student()
        self.svc.create_invoice(student["id"], 1000,
                                issued_on="2025-10-01",
                                due_on="2025-10-10")  # >90 days
        self.svc.create_invoice(student["id"], 2000,
                                issued_on="2026-02-10",
                                due_on="2026-02-20")  # current
        report = self.reports.arrears_aging(today="2026-02-15")
        self.assertEqual(report["buckets_cents"]["over_90"], 1000)
        self.assertEqual(report["buckets_cents"]["current"], 2000)
        self.assertEqual(report["total_cents"], 3000)

    def test_payroll_completed_classes_only(self):
        session = self.session(duration_minutes=90)
        self.svc.complete_session(session["id"],
                                  now="2026-02-02T19:00")
        self.session(starts_at="2026-02-03T17:00")  # not completed
        report = self.reports.instructor_payroll("2026-02-01",
                                                 "2026-02-28")
        self.assertEqual(report["total_classes"], 1)
        # 90 min at 120.00/hr = 180.00
        self.assertEqual(report["total_pay_cents"], 18000)

    def test_revenue_by_month_excludes_deposits(self):
        student, e = self.enrolled_student()
        self.svc.record_payment(e["invoice_id"], 32000,
                                paid_on="2026-02-05")
        costume = self.svc.add_costume("Tutu", quantity=1,
                                       deposit_cents=15000,
                                       rental_cents=0)
        self.svc.loan_costume(costume["id"], student["id"],
                              "2026-02-20", loaned_on="2026-02-10")
        report = self.reports.revenue_by_month()
        self.assertEqual(report["total_cents"], 32000)
        self.assertEqual(report["months"][0]["month"], "2026-02")

    def test_revenue_by_kind(self):
        student, e = self.enrolled_student()
        self.svc.record_payment(e["invoice_id"], 10000,
                                paid_on="2026-02-05")
        report = self.reports.revenue_by_kind()
        self.assertEqual(report["kinds"][0]["kind"], "tuition")
        self.assertEqual(report["total_cents"], 10000)

    def test_earned_by_style(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        report = self.reports.earned_by_style()
        self.assertEqual(report["rows"][0]["style"], "ballet")
        self.assertEqual(report["rows"][0]["earned_cents"], 3200)

    def test_earned_by_instructor(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.mark_attendance(booking["id"], "late",
                                 now="2026-02-02T18:00")
        report = self.reports.earned_by_instructor()
        self.assertEqual(report["rows"][0]["instructor_name"],
                         "Vera Lindqvist")

    def test_utilization(self):
        self.session(duration_minutes=60)
        report = self.reports.utilization("2026-02-02", "2026-02-02")
        main = [s for s in report["studios"]
                if s["studio_name"] == "Main Studio"][0]
        self.assertEqual(main["booked_minutes"], 60)
        # 07:00-22:00 = 900 available minutes; 60/900 = 6.67%
        self.assertEqual(main["utilization_percent_x100"], 667)

    def test_attendance_report_rates(self):
        for index, attendance in enumerate(
                ("present", "present", "absent", "late")):
            student, _ = self.enrolled_student()
            session = self.session(
                starts_at=f"2026-02-0{2 + index}T17:00")
            booking = self.svc.book(session["id"], student["id"])
            self.svc.mark_attendance(
                booking["id"], attendance,
                now=f"2026-02-0{2 + index}T18:00")
        report = self.reports.attendance_report()
        self.assertEqual(report["settled"], 4)
        self.assertEqual(report["attended"], 3)
        self.assertEqual(report["attendance_percent_x100"], 7500)
        self.assertEqual(report["no_show_percent_x100"], 2500)

    def test_student_progress(self):
        student, e = self.enrolled_student(styles=["ballet"])
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        progress = self.reports.student_progress(student["id"])
        self.assertEqual(progress["by_style"][0]["attended"], 1)
        self.assertEqual(progress["outstanding_cents"], 32000)

    def test_inventory_report(self):
        self.svc.add_product("BAG", "Dance bag", 5000, stock_qty=2,
                             low_stock_qty=5)
        report = self.reports.inventory_report()
        self.assertEqual(len(report["low_stock"]), 1)
        self.assertEqual(report["retail_stock_value_cents"], 10000)

    def test_performance_report(self):
        performance = self.svc.add_performance(
            "Recital", "2026-06-20T19:00", ticket_price_cents=1000,
            ticket_capacity=50)
        self.svc.sell_tickets(performance["id"], 5)
        report = self.reports.performance_report(performance["id"])
        self.assertEqual(report["ticket_sales_gross_cents"], 5000)
        self.assertEqual(report["ticket_revenue_cents"], 0)
        self.assertEqual(report["ticket_outstanding_cents"], 5000)
        self.assertEqual(report["tickets_remaining"], 45)


class CsvBackupTests(DanceTestCase):
    def test_export_students_csv(self):
        self.student("Csv Person", styles=["ballet"])
        text = CsvIO(self.svc).export_csv("students")
        self.assertIn("Csv Person", text)
        self.assertIn("ballet", text)
        self.assertTrue(text.startswith("id,name,"))

    def test_export_unknown_entity_rejected(self):
        with self.assertRaises(ValidationError):
            CsvIO(self.svc).export_csv("secrets")

    def test_import_students(self):
        text = ("name,email,birthdate,level,styles,waiver_signed\n"
                "Imported One,one@example.com,2000-01-01,beginner,"
                "ballet,true\n"
                "Imported Two,two@example.com,2001-01-01,advanced,"
                "jazz,true\n")
        result = CsvIO(self.svc).import_csv("students", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["errors"], [])

    def test_import_row_errors_numbered_and_nothing_imported(self):
        text = ("name,email,level\n"
                "Good One,good@example.com,beginner\n"
                "Bad One,not-an-email,beginner\n")
        result = CsvIO(self.svc).import_csv("students", text)
        # Parse-level validation catches the bad email by row; the
        # good row is not imported either (all-or-nothing parse).
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_import_instructors(self):
        text = ("name,styles,hourly_rate_cents\n"
                "New Teacher,tap;jazz,9000\n")
        result = CsvIO(self.svc).import_csv("instructors", text)
        self.assertEqual(result["imported"], 1)

    def test_import_bad_integer_row_error(self):
        text = "sku,name,price_cents\nX,Thing,abc\n"
        result = CsvIO(self.svc).import_csv("products", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_backup_restore_round_trip(self):
        student, e = self.enrolled_student()
        self.svc.book(self.session()["id"], student["id"])
        text = backup_json(self.svc)
        payload = json.loads(text)
        self.assertEqual(payload["format"], "dancedesk-pro-backup")
        # Wipe by restoring into a fresh service.
        from dancedesk import DanceService
        fresh = DanceService(":memory:")
        try:
            result = restore_json(fresh, text)
            self.assertEqual(result["restored"]["students"], 1)
            self.assertEqual(len(fresh.list_bookings()), 1)
            self.assertEqual(fresh.store.foreign_key_violations(), [])
        finally:
            fresh.close()

    def test_restore_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            restore_json(self.svc, "not json")

    def test_restore_rejects_wrong_format(self):
        with self.assertRaises(ValidationError):
            restore_json(self.svc, json.dumps({"format": "other"}))

    def test_restore_fk_violation_aborts_and_keeps_data(self):
        student, e = self.enrolled_student()
        payload = json.loads(backup_json(self.svc))
        payload["tables"]["bookings"].append({
            "id": 999, "session_id": 999, "student_id": student["id"],
            "credit_source": "enrollment", "status": "booked",
            "attendance": "pending"})
        with self.assertRaises(ValidationError):
            restore_json(self.svc, json.dumps(payload))
        self.assertEqual(len(self.svc.list_students()), 1)


class CliWebTests(DanceTestCase):
    def _cli(self, db, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli_seed_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            demo = os.path.join(os.path.dirname(__file__), "..",
                                "examples", "demo-data.json")
            code, out, _ = self._cli(db, "seed", "--file", demo)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["students"], 5)
            code, out, _ = self._cli(db, "summary")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["active_students"], 5)

    def test_cli_add_and_book_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            _, out, _ = self._cli(db, "add-studio", "Main", "20")
            studio_id = json.loads(out)["id"]
            _, out, _ = self._cli(db, "add-instructor", "Vera",
                                  "--styles", "ballet")
            instructor_id = json.loads(out)["id"]
            _, out, _ = self._cli(db, "add-student", "Ava",
                                  "--waiver-signed")
            student_id = json.loads(out)["id"]
            _, out, _ = self._cli(db, "add-plan", "Pack", "pack",
                                  "10000", "--credits", "5",
                                  "--validity-days", "365")
            plan_id = json.loads(out)["id"]
            from datetime import date, timedelta
            starts = date.today()
            session_day = starts + timedelta(days=7)
            code, out, _ = self._cli(db, "enroll", str(student_id),
                                     str(plan_id),
                                     "--starts-on",
                                     starts.isoformat())
            self.assertEqual(code, 0)
            _, out, _ = self._cli(db, "add-session", str(instructor_id),
                                  str(studio_id), "ballet",
                                  f"{session_day.isoformat()}T17:00")
            session_id = json.loads(out)["id"]
            code, out, _ = self._cli(db, "book", str(session_id),
                                     str(student_id))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["status"], "booked")

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            code, out, err = self._cli(db, "show-student", "999")
            self.assertEqual(code, 1)
            self.assertIn("error", json.loads(err))

    def test_dashboard_escapes_html(self):
        self.svc.update_settings(
            {"studio_name": "<script>alert(1)</script>"})
        self.student("<b>Evil</b>")
        html = render_dashboard(self.svc, today="2026-02-01")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_dashboard_shows_summary(self):
        self.enrolled_student()
        html = render_dashboard(self.svc, today="2026-02-01")
        self.assertIn("DanceDesk Pro", html)
        self.assertIn("Active students", html)


if __name__ == "__main__":
    unittest.main()
