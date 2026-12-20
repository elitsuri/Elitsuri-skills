"""Regression tests for the independent review (docs/REVIEW.md).

One or more tests per finding: C1-C5, M1-M15 and the minor items.
Each reproduces the reviewer's scenario and asserts fixed behavior.
"""
import copy
import http.client
import io
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer

from helpers import ConflictError, DojoTestCase, ValidationError
from dojodesk import DojoService
from dojodesk.cli import main as cli_main
from dojodesk.io_csv import (backup_dict, export_table_csv,
                             import_students_csv, restore_backup,
                             seed_demo)
from dojodesk.web import make_handler

DEMO_PATH = os.path.join(os.path.dirname(__file__), "..", "examples",
                         "demo-data.json")


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(argv)
    return code, out.getvalue(), err.getvalue()


class TestRestoreSafety(DojoTestCase):
    """C1 + C5."""

    def test_empty_backup_rejected_db_intact(self):
        self.student(name="Keep Me")
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, {"schema_version": 2,
                                      "tables": {}})
        self.assertIn("Keep Me",
                      [s["name"] for s in self.svc.list_students()])

    def test_wrong_schema_version_rejected(self):
        self.student(name="Keep Me")
        data = backup_dict(self.svc)
        data["schema_version"] = 999
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, data)
        del data["schema_version"]
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, data)
        self.assertIn("Keep Me",
                      [s["name"] for s in self.svc.list_students()])

    def test_missing_table_rejected(self):
        data = backup_dict(self.svc)
        del data["tables"]["students"]
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, data)

    def test_corrupt_values_rejected(self):
        s = self.student(name="Keep Me")
        for mutate in (
                lambda d: d["tables"]["students"][0].update(
                    rank="banana"),
                lambda d: d["tables"]["students"][0].update(
                    waiver_expires_on="not-a-date"),
                lambda d: d["tables"]["invoices"][0].update(
                    total_cents=-5000, subtotal_cents=-5000),
                lambda d: d["tables"]["students"].append(
                    dict(d["tables"]["students"][0])),
                lambda d: d["tables"]["students"][0].update(
                    protective_gear="yes"),
                lambda d: d["tables"]["settings"].clear(),
        ):
            data = backup_dict(self.svc)
            mutate(data)
            with self.assertRaises(ValidationError):
                restore_backup(self.svc, data)
        self.assertEqual(self.svc.get_student(s["id"])["name"],
                         "Keep Me")

    def test_v1_backup_migrates(self):
        self.student(name="Old Timer")
        data = backup_dict(self.svc)
        data["schema_version"] = 1
        del data["tables"]["sales"]
        for row in data["tables"]["sessions"]:
            for col in ("max_age", "is_sparring", "is_weapons",
                        "is_throws", "is_grappling",
                        "required_certification"):
                del row[col]
        for row in data["tables"]["grading_exams"]:
            del row["ends_at"], row["duration_minutes"]
        data["tables"]["settings"].append(
            {"key": "waitlist_promotion_hours", "value": "12"})
        other = DojoService(":memory:")
        try:
            restore_backup(other, data)
            self.assertIn("Old Timer",
                          [x["name"] for x in other.list_students()])
            self.assertNotIn("waitlist_promotion_hours",
                             other.get_settings())
        finally:
            other.close()

    def test_cli_restore_requires_yes_and_prebackup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            backup = os.path.join(tmp, "backup.json")
            self.assertEqual(run_cli(["--db", db, "init"])[0], 0)
            self.assertEqual(run_cli(
                ["--db", db, "add-student", "Cli Person",
                 "--waiver-expires-on", "2028-12-31"])[0], 0)
            self.assertEqual(run_cli(
                ["--db", db, "backup", backup])[0], 0)
            code, _, err = run_cli(["--db", db, "restore", backup])
            self.assertEqual(code, 1)
            self.assertIn("--yes", err)
            code, out, _ = run_cli(
                ["--db", db, "restore", backup, "--yes"])
            self.assertEqual(code, 0)
            result = json.loads(out)
            self.assertTrue(os.path.exists(
                result["pre_restore_backup"]))

    def test_cli_backup_overwrite_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            backup = os.path.join(tmp, "backup.json")
            run_cli(["--db", db, "init"])
            self.assertEqual(run_cli(
                ["--db", db, "backup", backup])[0], 0)
            self.assertEqual(run_cli(
                ["--db", db, "backup", backup])[0], 1)
            self.assertEqual(run_cli(
                ["--db", db, "backup", backup, "--force"])[0], 0)


class TestCheckInGate(DojoTestCase):
    """C2."""

    def test_check_in_reruns_safety_gate(self):
        s = self.student(rank="green")
        sess = self.session(class_type=self.sparring, area=self.padded)
        booking = self.svc.book(sess["id"], s["id"])
        self.svc.update_student(
            s["id"], medical_expires_on="2026-02-01",
            protective_gear=False, status="suspended")
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"],
                              now="2026-02-03T18:00:00")

    def test_check_in_future_session_blocked(self):
        booking = self.book()
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"],
                              now="2026-02-02T09:00:00")
        self.assertEqual(self.svc.attendance_count(
            booking["student_id"]), 0)

    def test_check_in_too_late_blocked(self):
        booking = self.book()
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"],
                              now="2026-02-04T18:00:00")


class TestVoidRevokes(DojoTestCase):
    """C3."""

    def test_void_membership_invoice_cancels_credits(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.pack10["id"])
        self.svc.void_invoice(m["invoice_id"])
        self.assertEqual(self.svc.get_membership(m["id"])["status"],
                         "cancelled")
        self.assertEqual(self.svc.credit_balance(s["id"]), 0)
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_void_membership_after_spend_blocked(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.pack10["id"])
        self.book(student=s)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(m["invoice_id"])

    def test_refund_paid_membership_revokes(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.pack10["id"])
        self.svc.record_payment(m["invoice_id"], 18000)
        result = self.svc.refund_invoice(m["invoice_id"])
        self.assertEqual(result["status"], "refunded")
        self.assertEqual(result["paid_cents"], 0)
        self.assertEqual(self.svc.credit_balance(s["id"]), 0)
        self.assertEqual(self.svc.student_balance(s["id"]), 0)

    def test_void_retail_sale_restocks(self):
        product = self.svc.add_product("GI-9", "Gi", 5000, stock=5)
        sale = self.svc.sell_product(product["id"], qty=2)
        self.assertEqual(
            self.svc.get_product(product["id"])["stock"], 3)
        self.svc.void_invoice(sale["invoice"]["id"])
        self.assertEqual(
            self.svc.get_product(product["id"])["stock"], 5)

    def test_void_booking_invoice_cancels_booking(self):
        s = self.student(plan=False)
        booking = self.book(student=s, use_credits=False)
        self.svc.void_invoice(booking["invoice_id"])
        self.assertEqual(self.svc.get_booking(booking["id"])["status"],
                         "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.check_in(booking["id"],
                              now="2026-02-03T18:00:00")

    def test_void_grading_fee_cancels_entry(self):
        s = self.student(last_grading_on="2025-09-01")
        self.attend(s, 3)
        exam = self.svc.create_grading_exam(
            "Grading", "karate", self.akira["id"],
            "2026-03-01T10:00:00", area_id=self.tatami["id"],
            fee_cents=4000, min_classes=3, min_days_in_grade=30)
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self.svc.void_invoice(entry["invoice_id"])
        entries = self.svc.list_grading_entries(exam_id=exam["id"])
        self.assertEqual(entries[0]["status"], "cancelled")


class TestCliCompleteness(DojoTestCase):
    """C4: a buyer can set up and run the dojo from the CLI."""

    def test_cli_full_setup_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "dojo.db")

            def run(*argv):
                code, out, err = run_cli(["--db", db, *argv])
                self.assertEqual(code, 0, f"{argv}: {err}")
                return json.loads(out) if out.strip() else None

            run("init")
            instructor = run("add-instructor", "Sensei Test",
                             "--disciplines", "karate",
                             "--rank", "black-2dan")
            area = run("add-area", "Main Tatami", "--surface",
                       "tatami", "--capacity", "20")
            class_type = run("add-class-type", "Karate Basics",
                             "--discipline", "karate",
                             "--duration-minutes", "60",
                             "--price-cents", "2000")
            plan = run("add-plan", "10 Pack", "--kind", "pack",
                       "--credits", "10", "--price-cents", "18000")
            starts = (datetime.now() + timedelta(hours=1)).isoformat(
                timespec="seconds")
            session = run("create-session", str(class_type["id"]),
                          str(instructor["id"]), str(area["id"]),
                          starts)
            waiver = (datetime.now() + timedelta(days=365)).date(
            ).isoformat()
            student = run("add-student", "Cli Student",
                          "--discipline", "karate",
                          "--waiver-expires-on", waiver)
            run("sell-membership", str(student["id"]), str(plan["id"]))
            booking = run("book", str(session["id"]),
                          str(student["id"]))
            checked = run("check-in", str(booking["id"]))
            self.assertEqual(checked["status"], "checked_in")
            summary = run("report", "summary")
            self.assertEqual(summary["students_active"], 1)
            # Update / deactivate flows exist for every entity.
            run("update-instructor", str(instructor["id"]),
                "--per-class-fee-cents", "5000")
            run("update-area", str(area["id"]), "--capacity", "25")
            run("update-class-type", str(class_type["id"]),
                "--price-cents", "2500")
            run("update-plan", str(plan["id"]), "--price-cents",
                "19000")
            run("update-session", str(session["id"]),
                "--capacity", "15")
            product = run("add-product", "GI-1", "Gi", "5900",
                          "--stock", "3")
            run("update-product", str(product["id"]), "--stock", "4")
            equipment = run("add-equipment", "Loaner Gi",
                            "--deposit-cents", "3000")
            run("update-equipment", str(equipment["id"]),
                "--deposit-cents", "3500")
            exam_starts = (datetime.now() + timedelta(days=30)
                           ).isoformat(timespec="seconds")
            exam = run("create-exam", "Spring Grading",
                       "--discipline", "karate",
                       "--instructor-id", str(instructor["id"]),
                       "--area-id", str(area["id"]),
                       "--starts-at", exam_starts,
                       "--fee-cents", "4000")
            run("update-exam", str(exam["id"]), "--fee-cents", "4500")
            run("cancel-exam", str(exam["id"]))
            for cmd, ident in (
                    ("deactivate-product", product["id"]),
                    ("deactivate-equipment", equipment["id"]),
                    ("deactivate-plan", plan["id"]),
                    ("deactivate-class-type", class_type["id"]),
                    ("deactivate-area", area["id"]),
                    ("deactivate-instructor", instructor["id"]),
                    ("deactivate-student", student["id"])):
                run(cmd, str(ident))

    def test_cli_guardian_email_minor(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "dojo.db")
            dob = (datetime.now() - timedelta(days=365 * 10)).date(
            ).isoformat()
            code, out, err = run_cli([
                "--db", db, "add-student", "Kid",
                "--date-of-birth", dob, "--guardian-name", "Parent",
                "--guardian-email", "parent@example.com",
                "--waiver-expires-on", "2028-12-31"])
            self.assertEqual(code, 0, err)
            self.assertIn("parent@example.com", out)

    def test_web_forms_create_and_token_and_host(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/setup",
                    timeout=5) as resp:
                page = resp.read().decode()
            token = re.search(r'name="_token" value="([0-9a-f]+)"',
                              page).group(1)
            body = urllib.parse.urlencode({
                "_token": token, "name": "Web Area",
                "surface": "mats", "capacity": "12"}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/create/area", data=body)
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            self.assertIn("Web Area",
                          [a["name"] for a in self.svc.list_areas()])
            # No token -> 403, bad Host -> 403, HEAD works.
            bad = urllib.request.Request(
                f"http://127.0.0.1:{port}/create/area",
                data=urllib.parse.urlencode(
                    {"name": "Nope", "surface": "mats"}).encode())
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("GET", "/", headers={"Host": "evil.example"})
            self.assertEqual(conn.getresponse().status, 403)
            conn.request("HEAD", "/")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), b"")
            conn.close()
        finally:
            server.shutdown()
            server.server_close()


class TestSafetyMajors(DojoTestCase):
    """M1, M2, M3, M15 + health flags."""

    def test_discipline_mismatch_blocked(self):
        s = self.student(rank="green")  # karate
        sess = self.session(class_type=self.judo)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_white_belt_instructor_cannot_teach(self):
        white = self.svc.add_instructor("White Belt", ["judo"],
                                        rank="white")
        with self.assertRaises(ConflictError):
            self.svc.create_session(self.judo["id"], white["id"],
                                    self.tatami["id"],
                                    "2026-02-03T18:00:00")

    def test_private_lesson_discipline_and_surface(self):
        s = self.student()  # karate
        with self.assertRaises(ConflictError):
            self.svc.book_private_lesson(
                s["id"], self.akira["id"], self.concrete["id"],
                "2026-02-05T10:00:00", discipline="judo")
        with self.assertRaises(ConflictError):
            self.svc.book_private_lesson(
                s["id"], self.akira["id"], self.concrete["id"],
                "2026-02-05T10:00:00", is_sparring=True)

    def test_weapons_seminar_safety(self):
        with self.assertRaises(ConflictError):
            self.svc.create_seminar(
                "Weapons seminar", self.akira["id"],
                self.concrete["id"], "2026-02-07T10:00:00",
                discipline="karate", is_weapons=True)
        uncertified = self.svc.add_instructor(
            "No Cert", ["karate"], rank="black-1dan")
        with self.assertRaises(ConflictError):
            self.svc.create_seminar(
                "Weapons seminar", uncertified["id"],
                self.tatami["id"], "2026-02-07T10:00:00",
                discipline="karate", is_weapons=True)

    def test_max_age_class_requires_dob(self):
        kids = self.svc.add_class_type("Kids Only", "karate", 45,
                                       price_cents=1000, max_age=12)
        s = self.student(date_of_birth="")
        sess = self.session(class_type=kids)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])

    def test_credit_only_class_not_free(self):
        ct = self.svc.add_class_type("Credit Only", "karate", 60,
                                     price_cents=0, credit_cost=1)
        s = self.student(plan=False)
        sess = self.session(class_type=ct)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"], use_credits=False)

    def test_past_session_booking_and_early_no_show(self):
        sess = self.session()
        booking = self.svc.book(sess["id"], self.student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(booking["id"],
                                  now="2026-02-02T09:00:00")
        self.svc._clock = lambda: datetime(2026, 3, 1, 9, 0)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], self.student()["id"],
                          use_credits=False)

    def test_health_flags_enforced(self):
        s = self.student(rank="green", health_flags=["no-sparring"])
        sess = self.session(class_type=self.sparring,
                            area=self.padded)
        with self.assertRaises(ConflictError):
            self.svc.book(sess["id"], s["id"])
        held = self.student(health_flags=["medical-hold"])
        with self.assertRaises(ConflictError):
            self.book(student=held)


class TestMoneyMajors(DojoTestCase):
    """M4, M5, M9, M11, M13."""

    def test_membership_plan_with_credits_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Monthly8", kind="membership",
                              credits=8, price_cents=8000)

    def test_paid_on_time_cancel_refunds(self):
        s = self.student(plan=False)
        booking = self.book(student=s, use_credits=False)
        self.svc.record_payment(booking["invoice_id"], 2000)
        self.svc.cancel_booking(booking["id"],
                                now="2026-02-02T09:00:00")
        invoice = self.svc.get_invoice(booking["invoice_id"])
        self.assertEqual(invoice["status"], "refunded")
        self.assertEqual(invoice["paid_cents"], 0)
        self.assertEqual(self.svc.student_balance(s["id"]), 0)
        report = self.reports.revenue("2026-02-01", "2026-02-28")
        self.assertEqual(report["collected_cents"], 0)
        self.assertEqual(report["outstanding_scope"], "all_time")

    def test_paid_session_cancel_refunds(self):
        s = self.student(plan=False)
        sess = self.session()
        booking = self.svc.book(sess["id"], s["id"],
                                use_credits=False)
        self.svc.record_payment(booking["invoice_id"], 2000)
        self.svc.cancel_session(sess["id"])
        self.assertEqual(
            self.svc.get_invoice(booking["invoice_id"])["status"],
            "refunded")
        self.assertEqual(self.svc.student_balance(s["id"]), 0)

    def test_credits_split_across_packs(self):
        pack1 = self.svc.add_plan("1 Pack", kind="pack", credits=1,
                                  price_cents=1000, valid_days=365)
        s = self.student(plan=False)
        self.svc.sell_membership(s["id"], pack1["id"],
                                 starts_on="2026-01-05")
        self.svc.sell_membership(s["id"], pack1["id"],
                                 starts_on="2026-01-05")
        ct = self.svc.add_class_type("Double Credit", "karate", 60,
                                     price_cents=4000, credit_cost=2)
        sess = self.session(class_type=ct)
        booking = self.svc.book(sess["id"], s["id"])
        self.assertEqual(booking["credits_used"], 2)
        self.assertEqual(self.svc.credit_balance(s["id"]), 0)
        self.svc.cancel_booking(booking["id"],
                                now="2026-02-02T09:00:00")
        self.assertEqual(self.svc.credit_balance(s["id"]), 2)
        balances = [m["credits_balance"]
                    for m in self.svc.list_memberships(
                        student_id=s["id"])]
        self.assertEqual(sorted(balances), [1, 1])

    def test_payroll_excludes_future_sessions(self):
        sess = self.session()  # 2026-02-03, clock is 2026-02-02
        self.svc.book(sess["id"], self.student()["id"])
        payroll = self.svc.instructor_payroll(
            self.akira["id"], "2026-02-01", "2026-02-28")
        self.assertEqual(payroll["sessions_taught"], 0)
        self.assertEqual(payroll["total_pay_cents"], 0)
        self.assertFalse(payroll["projected"])

    def test_huge_integers_clean_errors(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X", "X", 10 ** 30)
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(None, [("x", 10 ** 20, 10 ** 20)])
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["serve", "--port", "99999"])
        self.assertEqual(ctx.exception.code, 2)
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = run_cli(["--db", tmp, "init"])
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)


class TestGradingMajors(DojoTestCase):
    """M6, M7."""

    def _exam(self, **kwargs):
        kwargs.setdefault("fee_cents", 4000)
        kwargs.setdefault("min_classes", 3)
        kwargs.setdefault("min_days_in_grade", 30)
        return self.svc.create_grading_exam(
            "Spring Grading", "karate", self.akira["id"],
            "2026-03-01T10:00:00", area_id=self.tatami["id"], **kwargs)

    def _ready(self, **kwargs):
        kwargs.setdefault("last_grading_on", "2025-09-01")
        s = self.student(**kwargs)
        self.attend(s, 3)
        return s

    def test_suspended_cannot_register(self):
        exam = self._exam()
        s = self._ready()
        self.svc.update_student(s["id"], status="suspended")
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_result_before_exam_and_unpaid_fee_blocked(self):
        exam = self._exam()
        s = self._ready()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_grading_result(entry["id"], True)
        self.svc._clock = lambda: datetime(2026, 3, 1, 12, 0)
        with self.assertRaises(ConflictError):  # fee still unpaid
            self.svc.record_grading_result(entry["id"], True)
        self.svc.record_payment(entry["invoice_id"], 4000,
                                paid_on="2026-03-01")
        result = self.svc.record_grading_result(entry["id"], True)
        self.assertEqual(result["status"], "passed")

    def test_attendance_filters(self):
        # Seminar check-in does not count toward grading.
        s = self.student(last_grading_on="2025-09-01")
        seminar = self.svc.create_seminar(
            "Karate Seminar", self.akira["id"], self.tatami["id"],
            "2026-02-07T10:00:00", discipline="karate")
        ticket = self.svc.sell_seminar_ticket(seminar["id"], s["id"])
        self.svc.check_in(ticket["id"], now="2026-02-07T10:00:00")
        elig = self.svc.grading_eligibility(s["id"],
                                            on_date="2026-03-01")
        self.assertEqual(elig["classes_attended"], 0)
        # Class on the last grading day does not double-count.
        s2 = self.student(last_grading_on="2025-09-01")
        self.attend(s2, 1)  # 2026-02-03
        self.svc._clock = lambda: datetime(2026, 2, 11, 9, 0)
        self.svc.update_student(s2["id"],
                                last_grading_on="2026-02-03")
        elig = self.svc.grading_eligibility(s2["id"],
                                            on_date="2026-06-01")
        self.assertEqual(elig["classes_attended"], 0)

    def test_exam_conflicts_with_session_and_exam(self):
        self.session(starts_at="2026-03-01T10:00:00")
        with self.assertRaises(ConflictError):
            self._exam()
        exam = self.svc.create_grading_exam(
            "Other Grading", "karate", self.akira["id"],
            "2026-03-02T10:00:00", area_id=self.tatami["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_grading_exam(
                "Clash", "karate", self.akira["id"],
                "2026-03-02T11:00:00", area_id=self.mats["id"])
        with self.assertRaises(ConflictError):
            self.session(starts_at="2026-03-02T11:00:00")
        self.assertEqual(exam["status"], "scheduled")

    def test_cancel_exam_refunds_fee(self):
        exam = self._exam()
        s = self._ready()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self.svc.record_payment(entry["invoice_id"], 4000)
        self.svc.cancel_grading_exam(exam["id"])
        self.assertEqual(
            self.svc.get_invoice(entry["invoice_id"])["status"],
            "refunded")
        self.assertEqual(
            self.svc.list_grading_entries(exam_id=exam["id"])[0]
            ["status"], "cancelled")


class TestFreezeWaitlistUpdate(DojoTestCase):
    """M8, M14, M10."""

    def test_frozen_membership_expires_in_sweep(self):
        s = self.student(plan=self.monthly)  # 7 freeze days
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.svc.freeze_membership(m["id"], on_date="2026-02-02")
        expired = self.svc.expire_memberships(on_date="2026-03-01")
        self.assertIn(m["id"], expired)

    def test_unfreeze_capped_still_usable(self):
        s = self.student()  # pack20, 60 freeze days, long validity
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.svc.freeze_membership(m["id"], on_date="2026-02-02")
        result = self.svc.unfreeze_membership(m["id"],
                                              on_date="2026-06-01")
        self.assertEqual(result["status"], "active")
        self.assertEqual(result["frozen_days_used"], 60)

    def test_waitlist_promotes_all_spots(self):
        sess = self.session(capacity=2)
        waiting = [self.student(), self.student()]
        for s in waiting:
            self.svc.join_waitlist(sess["id"], s["id"])
        promoted = self.svc.promote_waitlist(sess["id"])
        self.assertEqual(len(promoted), 2)
        self.assertEqual(self.svc.get_session(sess["id"])["booked"], 2)
        with self.assertRaises(ValidationError):
            self.svc.set_setting("waitlist_promotion_hours", 12)

    def test_update_student_validation(self):
        s = self.student()
        for fields in ({"name": ""}, {"name": 123},
                       {"waiver_expires_on": "2025-01-01"},
                       {"phone": 123}, {"notes": None}):
            with self.assertRaises(ValidationError):
                self.svc.update_student(s["id"], **fields)
        # Documented admin rank override still works.
        updated = self.svc.update_student(s["id"], rank="black-5dan")
        self.assertEqual(updated["rank"], "black-5dan")

    def test_update_student_guardian_removal_blocked(self):
        kid = self.student(
            date_of_birth="2017-05-20", guardian_name="Parent",
            guardian_phone="050-0000000")
        with self.assertRaises(ValidationError):
            self.svc.update_student(kid["id"], guardian_name="",
                                    guardian_phone="")


class TestCsvAndMinors(DojoTestCase):
    """M12 + minor items."""

    def test_csv_formula_injection_neutralized(self):
        self.student(name="=2+5+cmd|' /C calc'!A0")
        text = export_table_csv(self.svc, "students")
        self.assertIn("'=2+5", text)
        self.assertNotIn(",=2+5", text)

    def test_csv_bom_duplicate_and_bool(self):
        text = ("\ufeffname,email,protective_gear\n"
                "Bom Person,bom@example.com,yes\n")
        result = import_students_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 1)
        again = import_students_csv(self.svc, text)
        self.assertEqual(len(again["created"]), 0)
        self.assertEqual(len(again["errors"]), 1)
        bad = import_students_csv(
            self.svc, "name,protective_gear\nMaybe Person,maybe\n")
        self.assertEqual(len(bad["created"]), 0)
        self.assertEqual(len(bad["errors"]), 1)

    def test_seminar_default_capacity_is_area(self):
        seminar = self.svc.create_seminar(
            "Seminar", self.maria["id"], self.mats["id"],
            "2026-02-07T10:00:00", discipline="bjj")
        self.assertEqual(seminar["capacity"], 20)

    def test_seed_relative_idempotent_atomic(self):
        fresh = DojoService(":memory:")
        try:
            with open(DEMO_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
            counts = seed_demo(fresh, copy.deepcopy(data))
            self.assertFalse(counts["already_seeded"])
            for sess in fresh.list_sessions():
                self.assertGreater(sess["starts_at"],
                                   datetime.now().isoformat())
            again = seed_demo(fresh, copy.deepcopy(data))
            self.assertTrue(again["already_seeded"])
            self.assertEqual(len(fresh.list_students()), 3)
        finally:
            fresh.close()
        partial = DojoService(":memory:")
        try:
            partial.add_area("Main Tatami", "tatami")
            with self.assertRaises(ConflictError):
                seed_demo(partial, copy.deepcopy(data))
            self.assertEqual(partial.list_instructors(), [])
            self.assertNotIn("Demo", partial.get_settings()
                             ["business_name"])
        finally:
            partial.close()

    def test_loose_ends(self):
        # adjust_credits on expired membership
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.monthly["id"],
                                     starts_on="2025-11-01")
        self.svc.expire_memberships(on_date="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(m["id"], 5)
        # equipment loan to suspended student
        equip = self.svc.add_equipment("Loaner", deposit_cents=3000)
        suspended = self.student()
        self.svc.update_student(suspended["id"], status="suspended")
        with self.assertRaises(ConflictError):
            self.svc.loan_equipment(equip["id"], suspended["id"])
        # future payment date
        inv = self.svc.create_invoice(s["id"], [("Fee", 1, 1000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000,
                                    paid_on="2030-01-01")
        # future joined_on and non-canonical dates
        with self.assertRaises(ValidationError):
            self.svc.add_student("Future", joined_on="2030-01-01")
        with self.assertRaises(ValidationError):
            self.svc.add_student("Compact",
                                 waiver_expires_on="20271231")
        # damage above deposit invoiced for the excess only
        active = self.student()
        loan = self.svc.loan_equipment(equip["id"], active["id"])
        returned = self.svc.return_equipment(loan["id"],
                                             damage_cents=5000)
        invoice = self.svc.get_invoice(
            returned["withheld_invoice_id"])
        self.assertEqual(invoice["total_cents"], 2000)
        self.assertEqual(returned["deposit_returned_cents"], 0)

    def test_update_session_conflicts(self):
        first = self.session()
        second = self.session(starts_at="2026-02-03T20:00:00")
        with self.assertRaises(ConflictError):
            self.svc.update_session(
                second["id"], starts_at="2026-02-03T18:30:00")
        self.svc.book(first["id"], self.student()["id"])
        self.svc.book(first["id"], self.student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_session(first["id"], capacity=1)


if __name__ == "__main__":
    unittest.main()
