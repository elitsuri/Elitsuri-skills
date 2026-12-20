"""Reports, CSV, backup/restore, CLI, web dashboard."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from http.server import ThreadingHTTPServer

from helpers import ValidationError, YogaTestCase
from yogadesk import io_csv
from yogadesk.cli import main as cli_main
from yogadesk.web import make_handler, render_members, render_overview


class ReportTests(YogaTestCase):
    def _activity(self):
        session = self.session(capacity=10)
        for _ in range(4):
            member, membership = self.enrolled()
            self.svc.record_payment(membership["invoice_id"], 45000,
                                    paid_on="2026-02-01")
            booking = self.svc.book(session["id"], member["id"])
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 18, 5))
        member, _m = self.enrolled()
        booking = self.svc.book(session["id"], member["id"])
        self.svc.mark_attendance(booking["id"], "no_show",
                                 now=datetime(2026, 2, 3, 19, 0))
        self.svc.complete_session(session["id"],
                                  now=datetime(2026, 2, 3, 19, 0))
        return session

    def test_summary(self):
        self._activity()
        summary = self.reports.summary()
        self.assertEqual(summary["members_active"], 5)
        self.assertEqual(summary["memberships_active"], 5)
        self.assertEqual(summary["credits_outstanding"], 45)
        self.assertEqual(summary["outstanding_cents"], 45000)

    def test_revenue_by_month_and_kind(self):
        self._activity()
        revenue = self.reports.revenue()
        self.assertEqual(revenue["by_month"], {"2026-02": 180000})
        self.assertEqual(revenue["by_kind"], {"membership": 180000})
        self.assertEqual(revenue["total_cents"], 180000)
        ranged = self.reports.revenue(date_from="2026-03-01")
        self.assertEqual(ranged["total_cents"], 0)

    def test_revenue_excludes_deposits(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "mat",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        self.svc.return_prop(rental["id"], returned_on="2026-02-05",
                             damage_fee_cents=1000)
        revenue = self.reports.revenue()
        self.assertEqual(revenue["total_cents"], 0)
        self.assertGreater(revenue["deposit_applied_cents"], 0)

    def test_arrears_buckets(self):
        member = self.member()
        self.svc.create_invoice(member["id"], 1000,
                                issued_on="2026-01-15",
                                due_on="2026-01-20")
        self.svc.create_invoice(member["id"], 2000,
                                issued_on="2025-10-01",
                                due_on="2025-10-05")
        arrears = self.reports.arrears(today="2026-02-02")
        self.assertEqual(arrears["buckets_cents"]["1_30"], 1000)
        self.assertEqual(arrears["buckets_cents"]["over_90"], 2000)
        self.assertEqual(arrears["total_cents"], 3000)

    def test_utilization_and_attendance(self):
        self._activity()
        utilization = self.reports.utilization()
        self.assertEqual(utilization["sessions"], 1)
        self.assertEqual(utilization["booked"], 5)
        self.assertEqual(utilization["utilization_percent_x100"], 5000)
        self.assertEqual(
            utilization["by_class_type"]["vinyasa"]["booked"], 5)
        attendance = self.reports.attendance()
        self.assertEqual(attendance["attended"], 4)
        self.assertEqual(attendance["no_shows"], 1)
        self.assertEqual(attendance["attendance_percent_x100"], 8000)
        self.assertEqual(attendance["no_show_percent_x100"], 2000)

    def test_instructor_load(self):
        self._activity()
        load = self.reports.instructor_load()
        maya = [r for r in load["instructors"]
                if r["instructor_name"] == "Maya Levi"][0]
        self.assertEqual(maya["sessions"], 1)
        self.assertEqual(maya["teaching_minutes"], 60)
        self.assertEqual(maya["students_booked"], 5)

    def test_membership_health(self):
        member, membership = self.enrolled()
        self.svc.adjust_credits(membership["id"], -9)
        soon = self.svc.enroll(member["id"], self.intro["id"],
                               starts_on="2026-01-20")
        health = self.reports.membership_health(
            today="2026-02-02", expiring_within_days=90)
        self.assertIn(membership["id"],
                      [m["id"] for m in health["low_credit_memberships"]])
        self.assertIn(soon["id"],
                      [m["id"] for m in health["expiring_memberships"]])
        self.assertGreater(health["credit_liability_cents"], 0)

    def test_retail_report(self):
        product = self.svc.add_product(
            "MAT-1", "Mat", 10000, category="mat", stock_qty=5,
            low_stock_qty=1)
        self.svc.sell_products([(product["id"], 2)],
                               buyer_name="Walk In",
                               sold_on="2026-02-01")
        retail = self.reports.retail()
        self.assertEqual(retail["units_sold"], 2)
        self.assertEqual(retail["by_category"]["mat"]["revenue_cents"],
                         20000)
        self.assertEqual(retail["inventory_value_cents"], 30000)

    def test_expiries_report(self):
        self.member(waiver_expires="2026-02-20")
        self.member(waiver_signed=False, waiver_expires="")
        expiries = self.reports.expiries(today="2026-02-02",
                                         within_days=60)
        self.assertEqual(len(expiries["waivers_expiring_or_expired"]), 1)
        self.assertEqual(len(expiries["members_without_waiver"]), 1)


class CsvTests(YogaTestCase):
    def test_export_members_and_formula_neutralization(self):
        self.member("=HYPERLINK(evil)")
        text = io_csv.export_csv(self.svc, "members")
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("name", text.splitlines()[0])

    def test_export_instructors_includes_specialties(self):
        text = io_csv.export_csv(self.svc, "instructors")
        self.assertIn("specialties", text.splitlines()[0])
        self.assertIn("vinyasa", text)

    def test_export_unknown_entity(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.svc, "secrets")

    def test_import_members_roundtrip(self):
        text = ("name,email,phone,level,waiver_signed,waiver_expires\n"
                "Dana Levi,dana@example.com,050-1112223,advanced,1,"
                "2028-12-31\n"
                "Yossi Bar,yossi@example.com,050-1112224,beginner,1,"
                "2028-12-31\n")
        result = io_csv.import_csv(self.svc, "members", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(len(self.svc.list_members()), 2)

    def test_import_all_or_nothing_with_row_numbers(self):
        text = ("name,email,level\n"
                "Good One,good@example.com,beginner\n"
                "Bad One,not-an-email,beginner\n")
        with self.assertRaises(ValidationError) as ctx:
            io_csv.import_csv(self.svc, "members", text)
        self.assertIn("row 3", str(ctx.exception))
        self.assertEqual(self.svc.list_members(), [])

    def test_import_rooms_plans_products_instructors(self):
        io_csv.import_csv(
            self.svc, "rooms",
            "name,capacity,reformers,heated\nNew Room,9,9,0\n")
        io_csv.import_csv(
            self.svc, "plans",
            "name,kind,price_cents,credits_included,validity_days\n"
            "5 Pack,pack,25000,5,90\n")
        io_csv.import_csv(
            self.svc, "products",
            "sku,name,price_cents,category,stock_qty\n"
            "TEE-1,Tee,9900,apparel,7\n")
        io_csv.import_csv(
            self.svc, "instructors",
            "name,specialties,pay_per_class_cents\n"
            "Sara Kim,\"yin,meditation\",12000\n")
        self.assertTrue(any(r["name"] == "New Room"
                            for r in self.svc.list_rooms()))
        self.assertTrue(any(p["name"] == "5 Pack"
                            for p in self.svc.list_plans()))
        sara = [i for i in self.svc.list_instructors()
                if i["name"] == "Sara Kim"][0]
        self.assertEqual(sara["specialties"], ["meditation", "yin"])

    def test_import_rejects_bad_header_and_entity(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "members", "email\na@b.com\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "bookings", "name\nX\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "members", "  ")


class BackupTests(YogaTestCase):
    def test_backup_restore_roundtrip(self):
        member, membership = self.enrolled()
        self.svc.book(self.session()["id"], member["id"])
        backup = io_csv.backup_json(self.svc)
        # Mutate live data, then restore.
        self.member("Extra Person")
        self.assertEqual(len(self.svc.list_members()), 2)
        result = io_csv.restore_backup(self.svc, backup)
        self.assertTrue(result["restored"])
        self.assertEqual(len(self.svc.list_members()), 1)
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 9)
        self.assertTrue(self.svc.store.integrity()["ok"])

    def test_restore_rejects_garbage(self):
        for bad in ("not json", "{}", '{"format": "other"}'):
            with self.assertRaises(ValidationError):
                io_csv.restore_backup(self.svc, bad)

    def test_restore_rejects_truncated_and_tampered(self):
        self.enrolled()
        data = io_csv.backup_dict(self.svc)
        truncated = json.loads(json.dumps(data))
        del truncated["tables"]["bookings"]
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, truncated)
        tampered = json.loads(json.dumps(data))
        tampered["tables"]["members"][0]["level"] = "grandmaster"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, tampered)
        tampered = json.loads(json.dumps(data))
        tampered["tables"]["invoices"][0]["total_cents"] += 1
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, tampered)
        tampered = json.loads(json.dumps(data))
        tampered["tables"]["memberships"][0]["credits_used"] = 99
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, tampered)
        # Live data untouched by all failures.
        self.assertEqual(len(self.svc.list_members()), 1)

    def test_restore_rejects_broken_foreign_keys(self):
        self.enrolled()
        data = io_csv.backup_dict(self.svc)
        data["tables"]["memberships"][0]["member_id"] = 424242
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, data)
        self.assertEqual(len(self.svc.list_members()), 1)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "cli.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", self.db, "--now",
                             "2026-02-02T09:00", *args])
        self.assertEqual(code, expect, err.getvalue())
        text = out.getvalue().strip()
        return json.loads(text) if text.startswith(("{", "[")) else text

    def test_full_workflow(self):
        room = self.run_cli("add-room", "Sun Room", "20", "--heated",
                            "--mats", "20")
        instructor = self.run_cli(
            "add-instructor", "Maya Levi", "--specialties",
            "vinyasa,hot", "--pay-per-class-cents", "15000")
        member = self.run_cli(
            "add-member", "Dana Levi", "--email", "dana@example.com",
            "--level", "intermediate", "--waiver-signed",
            "--waiver-expires", "2028-12-31")
        plan = self.run_cli("add-plan", "10 Pack", "pack", "45000",
                            "--credits", "10", "--validity-days", "365")
        membership = self.run_cli("enroll", str(member["id"]),
                                  str(plan["id"]),
                                  "--starts-on", "2026-01-01")
        slot = self.run_cli("add-slot", "tuesday", "18:00",
                            str(instructor["id"]), str(room["id"]),
                            "vinyasa", "--capacity", "15")
        self.assertTrue(slot["id"])
        generated = self.run_cli("generate-sessions", "2026-02-02",
                                 "2026-02-23")
        self.assertEqual(generated["created_count"], 3)
        sessions = self.run_cli("list-sessions")
        booking = self.run_cli("book", str(sessions[0]["id"]),
                               str(member["id"]))
        self.assertEqual(booking["credit_consumed"], 1)
        paid = self.run_cli("pay", str(membership["invoice_id"]),
                            "45000", "--method", "card")
        self.assertEqual(paid["invoice"]["status"], "paid")
        summary = self.run_cli("summary")
        self.assertEqual(summary["members_active"], 1)
        report = self.run_cli("report", "revenue")
        self.assertEqual(report["total_cents"], 45000)
        roster = self.run_cli("roster", str(sessions[0]["id"]))
        self.assertEqual(len(roster["roster"]), 1)

    def test_cli_error_json_and_exit_code(self):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = cli_main(["--db", self.db, "show-member", "999"])
        self.assertEqual(code, 1)
        self.assertIn("error", json.loads(err.getvalue()))

    def test_cli_export_backup_restore_seed(self):
        seed = self.run_cli("seed")
        self.assertTrue(seed["seeded"])
        again = self.run_cli("seed")
        self.assertFalse(again["seeded"])
        exported = self.run_cli("export", "members")
        self.assertIn("Dana Levi", exported)
        backup_path = os.path.join(self.tmp.name, "backup.json")
        self.run_cli("backup", "--out", backup_path)
        self.run_cli("add-member", "Extra", "--email", "e@example.com")
        restored = self.run_cli("restore", backup_path)
        self.assertTrue(restored["restored"])
        members = self.run_cli("list-members")
        self.assertEqual(len(members), 3)

    def test_cli_settings_and_tax(self):
        self.run_cli("set-setting", "tax_rate_bps", "1700")
        settings = self.run_cli("settings")
        self.assertEqual(settings["tax_rate_bps"], "1700")
        member = self.run_cli("add-member", "Dana", "--email",
                              "d@example.com")
        invoice = self.run_cli("add-invoice", str(member["id"]), "10000")
        self.assertEqual(invoice["total_cents"], 11700)


class WebTests(YogaTestCase):
    def test_overview_escapes_html(self):
        self.svc.update_settings(
            {"studio_name": "<script>alert(1)</script>"})
        page = render_overview(self.svc)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_members_page_escapes(self):
        self.member("<img src=x onerror=alert(1)>")
        page = render_members(self.svc)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;img", page)

    def test_real_http_dashboard(self):
        member, _m = self.enrolled()
        self.svc.book(self.session()["id"], member["id"])
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(lambda: self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                body = resp.read().decode()
            self.assertIn("YogaDesk Studio", body)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/summary",
                    timeout=5) as resp:
                summary = json.loads(resp.read().decode())
            self.assertEqual(summary["members_active"], 1)
            with self.assertRaises(Exception):
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/", data=b"x", method="POST")
            with self.assertRaises(Exception):
                urllib.request.urlopen(request, timeout=5)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
