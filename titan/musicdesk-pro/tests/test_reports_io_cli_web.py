"""Reports, CSV, backup/restore, CLI and web dashboard."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer

from helpers import (book, future, future_date, make_enrolled,
                     make_reports, make_service, make_student,
                     past_date)

from musicdesk import io_csv
from musicdesk.cli import main as cli_main
from musicdesk.errors import ConflictError, MusicError, ValidationError
from musicdesk.web import (make_handler, render_balances,
                           render_dashboard, render_lessons,
                           render_reports, render_students)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.reports = make_reports(self.svc)
        self.ctx = make_enrolled(self.svc, credits=10,
                                 price_cents=150000)

    def _completed(self, days=2, hour=16):
        lesson = book(self.svc, self.ctx, days=days, hour=hour)
        self.svc.complete_lesson(lesson["id"])
        return lesson

    def test_summary_counts(self):
        book(self.svc, self.ctx, days=0)
        summary = self.reports.summary()
        self.assertEqual(summary["active_students"], 1)
        self.assertEqual(summary["lessons_today"], 1)
        self.assertEqual(summary["outstanding_cents"], 150000)

    def test_payroll_completed_lessons(self):
        self._completed(days=-1, hour=16)
        self._completed(days=-1, hour=18)
        payroll = self.reports.teacher_payroll(
            start=past_date(1), end=future_date(7))
        self.assertEqual(payroll["total_lessons_taught"], 2)
        # 45 min at 120.00/h = 90.00 per lesson.
        self.assertEqual(payroll["total_amount_cents"], 18000)

    def test_payroll_late_cancel_included_by_default(self):
        lesson = book(self.svc, self.ctx, days=3, hour=16)
        self.svc.cancel_lesson(lesson["id"], cancelled_by="student",
                               cancelled_at=future(3, 10))
        payroll = self.reports.teacher_payroll(
            start=past_date(1), end=future_date(7))
        self.assertEqual(payroll["total_amount_cents"], 9000)
        excluded = self.reports.teacher_payroll(
            start=past_date(1), end=future_date(7),
            include_late_cancellations=False)
        self.assertEqual(excluded["total_amount_cents"], 0)

    def test_payroll_timely_and_teacher_cancels_excluded(self):
        timely = book(self.svc, self.ctx, days=5, hour=16)
        self.svc.cancel_lesson(timely["id"], cancelled_by="student",
                               cancelled_at=future(1, 10))
        teacher = book(self.svc, self.ctx, days=6, hour=16)
        self.svc.cancel_lesson(teacher["id"], cancelled_by="teacher",
                               cancelled_at=future(6, 10))
        payroll = self.reports.teacher_payroll(
            start=past_date(1), end=future_date(10))
        self.assertEqual(payroll["total_amount_cents"], 0)
        row = payroll["teachers"][0]
        self.assertEqual(row["timely_cancellations"], 1)
        self.assertEqual(row["teacher_cancellations"], 1)

    def test_payroll_group_counts_once(self):
        from helpers import make_room
        other = make_student(self.svc)
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(-1, 18),
            duration_minutes=60,
            student_ids=[self.ctx["student"]["id"], other["id"]],
            enrollments={self.ctx["student"]["id"]:
                         self.ctx["enrollment"]["id"]},
            room_id=make_room(self.svc, capacity=6)["id"],
            kind="group", capacity=4)
        self.svc.complete_lesson(lesson["id"])
        payroll = self.reports.teacher_payroll(
            start=past_date(1), end=future_date(7))
        self.assertEqual(payroll["total_lessons_taught"], 1)
        self.assertEqual(payroll["total_amount_cents"], 12000)

    def test_revenue_by_month(self):
        self.svc.record_payment(
            50000, enrollment_id=self.ctx["enrollment"]["id"])
        report = self.reports.revenue_by_month(
            start=past_date(30), end=future_date(1))
        self.assertEqual(report["total_cash_cents"], 50000)
        self.assertGreaterEqual(report["total_invoiced_cents"], 150000)

    def test_revenue_by_instrument(self):
        self.svc.record_payment(
            50000, enrollment_id=self.ctx["enrollment"]["id"])
        product = self.svc.add_product("Notebook", price_cents=1500,
                                       stock_qty=5)
        self.svc.sell_accessories([(product["id"], 2)],
                                  student_id=self.ctx["student"]["id"])
        report = self.reports.revenue_by_instrument(
            start=past_date(30), end=future_date(1))
        buckets = {r["instrument"]: r["cash_cents"]
                   for r in report["instruments"]}
        self.assertEqual(buckets["piano"], 50000)
        self.assertEqual(buckets["retail"], 3000)

    def test_revenue_by_teacher_earned(self):
        self._completed(days=-1, hour=16)
        self._completed(days=-1, hour=18)
        report = self.reports.revenue_by_teacher(
            start=past_date(1), end=future_date(7))
        # 150000 / 10 credits = 15000 per completed place.
        self.assertEqual(report["total_earned_cents"], 30000)

    def test_utilization(self):
        book(self.svc, self.ctx, days=1, hour=16)
        report = self.reports.utilization(
            start=future_date(1), end=future_date(1))
        teacher = report["teachers"][0]
        self.assertEqual(teacher["booked_minutes"], 45)
        self.assertEqual(teacher["available_minutes"], 780)
        room = report["rooms"][0]
        self.assertEqual(room["booked_minutes"], 45)

    def test_student_progress(self):
        self._completed(days=-1)
        self.svc.log_practice(self.ctx["student"]["id"], 30)
        self.svc.log_practice(self.ctx["student"]["id"], 45,
                              practiced_on=past_date(1))
        progress = self.reports.student_progress(
            self.ctx["student"]["id"],
            start=past_date(7), end=future_date(7))
        self.assertEqual(progress["practice_minutes"], 75)
        self.assertEqual(progress["practice_days"], 2)
        self.assertEqual(progress["attendance"]["present"], 1)
        self.assertEqual(progress["credits_remaining"], 9)

    def test_practice_leaderboard(self):
        other = make_student(self.svc)
        self.svc.log_practice(self.ctx["student"]["id"], 60)
        self.svc.log_practice(other["id"], 20)
        board = self.reports.practice_leaderboard()
        self.assertEqual(board["students"][0]["student_id"],
                         self.ctx["student"]["id"])

    def test_attendance_report(self):
        self._completed(days=-1, hour=16)
        lesson = book(self.svc, self.ctx, days=-1, hour=18)
        self.svc.mark_attendance(lesson["id"],
                                 self.ctx["student"]["id"], "absent")
        self.svc.complete_lesson(lesson["id"])
        report = self.reports.attendance_report(
            start=past_date(1), end=future_date(7))
        self.assertEqual(report["attendance"]["present"], 1)
        self.assertEqual(report["attendance"]["absent"], 1)
        self.assertEqual(report["no_show_rate_percent_x100"], 5000)

    def test_arrears_aging(self):
        self.svc.create_invoice(
            self.ctx["student"]["id"], 10000,
            issued_on=past_date(100).isoformat(),
            due_on=past_date(95).isoformat())
        aging = self.reports.arrears_aging()
        self.assertEqual(aging["buckets_cents"]["over_90"], 10000)
        self.assertGreater(aging["total_cents"], 10000)

    def test_inventory_report(self):
        self.svc.add_product("Rosin", price_cents=2500, cost_cents=1000,
                             stock_qty=2, low_stock_qty=5)
        self.svc.add_rental_instrument("Violin", instrument="violin")
        report = self.reports.inventory_report()
        self.assertEqual(len(report["low_stock"]), 1)
        self.assertEqual(report["stock_value_cents"], 2000)
        self.assertEqual(report["rental_by_status"]["available"], 1)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)

    def test_export_students(self):
        text = io_csv.export_csv(self.svc, "students")
        self.assertIn("name", text.splitlines()[0])
        self.assertIn(self.ctx["student"]["name"], text)

    def test_export_all_kinds(self):
        book(self.svc, self.ctx, days=3)
        for kind in io_csv.EXPORT_KINDS:
            text = io_csv.export_csv(self.svc, kind)
            self.assertTrue(text.splitlines(), kind)

    def test_export_unknown_kind(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.svc, "secrets")

    def test_import_students_with_row_errors(self):
        text = ("name,instrument,level,guardian_phone\n"
                "New Kid,piano,beginner,050-1212121\n"
                ",piano,beginner,050-1313131\n"
                "Bad Level,piano,virtuoso,050-1414141\n")
        result = io_csv.import_csv(self.svc, "students", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_import_teachers(self):
        text = ("name,instruments,hourly_rate_cents\n"
                "New Teacher,\"piano,theory\",13000\n")
        result = io_csv.import_csv(self.svc, "teachers", text)
        self.assertEqual(result["imported"], 1)
        teacher = self.svc.get_teacher(result["ids"][0])
        self.assertEqual(teacher["instruments_list"],
                         ["piano", "theory"])

    def test_import_lessons(self):
        start = future(4, 16).strftime("%Y-%m-%dT%H:%M")
        text = ("teacher_id,starts_at,duration_minutes,student_ids,"
                "enrollment_ids,room_id,kind\n"
                f"{self.ctx['teacher']['id']},{start},45,"
                f"{self.ctx['student']['id']},"
                f"{self.ctx['enrollment']['id']},"
                f"{self.ctx['room']['id']},private\n")
        result = io_csv.import_csv(self.svc, "lessons", text)
        self.assertEqual(result["imported"], 1, result)

    def test_import_payments(self):
        text = ("amount_cents,enrollment_id,method\n"
                f"20000,{self.ctx['enrollment']['id']},card\n"
                f"99999999,{self.ctx['enrollment']['id']},card\n")
        result = io_csv.import_csv(self.svc, "payments", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_import_products_and_practice(self):
        result = io_csv.import_csv(
            self.svc, "products",
            "name,sku,price_cents,stock_qty\nReeds,REED,3000,12\n")
        self.assertEqual(result["imported"], 1)
        result = io_csv.import_csv(
            self.svc, "practice",
            f"student_id,minutes\n{self.ctx['student']['id']},25\n")
        self.assertEqual(result["imported"], 1)

    def test_import_unknown_kind(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "rooms", "name\nX\n")

    def test_import_empty_csv(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "students", "")


class BackupDemoTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_backup_restore_roundtrip(self):
        ctx = make_enrolled(self.svc)
        book(self.svc, ctx, days=3)
        snapshot = self.svc.backup()
        other = make_service()
        other.restore(json.dumps(snapshot))
        self.assertEqual(len(other.list_students()), 1)
        self.assertEqual(len(other.list_lessons()), 1)
        self.assertEqual(
            other.get_enrollment(ctx["enrollment"]["id"])
            ["credits_remaining"], 9)

    def test_restore_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            self.svc.restore("not json")
        with self.assertRaises(ValidationError):
            self.svc.restore({"nope": 1})

    def test_restore_rejects_unknown_table(self):
        with self.assertRaises(MusicError):
            self.svc.restore({"app": "musicdesk-pro",
                              "tables": {"evil": [{"id": 1}]}})

    def test_restore_rejects_bad_column(self):
        with self.assertRaises(MusicError):
            self.svc.restore({"app": "musicdesk-pro",
                              "tables": {"students": [
                                  {"id": 1, "name; DROP": "x"}]}})

    def test_seed_demo(self):
        created = self.svc.seed_demo()
        self.assertEqual(len(created["students"]), 4)
        self.assertEqual(len(created["generated_lesson_ids"]), 4)
        self.assertEqual(len(self.svc.list_teachers()), 3)

    def test_seed_demo_twice_rejected(self):
        self.svc.seed_demo()
        with self.assertRaises(ConflictError):
            self.svc.seed_demo()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "cli.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_main(["--db", self.db, *args])
        return code, out.getvalue()

    def test_demo_and_summary(self):
        code, out = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("students", json.loads(out))
        code, out = self.run_cli("report", "summary")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["active_students"], 4)

    def test_full_flow(self):
        code, out = self.run_cli(
            "student-add", "CLI Kid", "--instrument", "piano",
            "--guardian-phone", "050-1231231")
        student = json.loads(out)
        code, out = self.run_cli(
            "teacher-add", "CLI Teacher", "--instruments", "piano",
            "--hourly-rate-cents", "12000")
        teacher = json.loads(out)
        code, out = self.run_cli("room-add", "CLI Room",
                                 "--capacity", "4", "--has-piano")
        room = json.loads(out)
        code, out = self.run_cli(
            "plan-add", "CLI Pack", "--lessons", "10",
            "--price-cents", "150000")
        plan = json.loads(out)
        code, out = self.run_cli(
            "enroll", str(student["id"]), str(plan["id"]),
            "--starts-on", past_date(2).isoformat())
        enrollment = json.loads(out)
        start = future(-1, 16).strftime("%Y-%m-%dT%H:%M")
        code, out = self.run_cli(
            "lesson-add", str(teacher["id"]), start,
            "--student-ids", str(student["id"]),
            "--enrollment-ids", str(enrollment["id"]),
            "--room-id", str(room["id"]))
        self.assertEqual(code, 0, out)
        lesson = json.loads(out)
        code, out = self.run_cli("lesson-complete", str(lesson["id"]))
        self.assertEqual(json.loads(out)["status"], "completed")
        code, out = self.run_cli(
            "pay", "50000", "--enrollment-id", str(enrollment["id"]))
        self.assertEqual(code, 0)
        code, out = self.run_cli("balance", str(student["id"]))
        self.assertEqual(json.loads(out)["balance_cents"], 100000)

    def test_cli_error_exit_code(self):
        code, _ = self.run_cli("student-show", "999")
        self.assertEqual(code, 1)

    def test_cli_export_csv(self):
        self.run_cli("demo")
        code, out = self.run_cli("export-csv", "students")
        self.assertEqual(code, 0)
        self.assertIn("Dana Levi", out)

    def test_cli_backup_restore(self):
        self.run_cli("demo")
        path = os.path.join(self.tmp.name, "backup.json")
        code, _ = self.run_cli("backup", path)
        self.assertEqual(code, 0)
        self.db = os.path.join(self.tmp.name, "restored.db")
        code, _ = self.run_cli("restore", path)
        self.assertEqual(code, 0)
        code, out = self.run_cli("student-list")
        self.assertEqual(len(json.loads(out)), 4)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)
        book(self.svc, self.ctx, days=0)

    def test_dashboard_renders(self):
        html = render_dashboard(self.svc)
        self.assertIn("Today's lessons", html)
        self.assertIn(self.ctx["student"]["name"], html)

    def test_pages_render(self):
        self.assertIn("Lessons", render_lessons(self.svc))
        self.assertIn("Students", render_students(self.svc))
        self.assertIn("Outstanding", render_balances(self.svc))
        self.assertIn("payroll", render_reports(self.svc))

    def test_html_escaping(self):
        make_student(self.svc, "<script>alert(1)</script>")
        html = render_students(self.svc)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_http_server_endpoints(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("MusicDesk", resp.read().decode())
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/summary",
                    timeout=5) as resp:
                data = json.loads(resp.read().decode())
                self.assertEqual(data["active_students"], 1)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(caught.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
