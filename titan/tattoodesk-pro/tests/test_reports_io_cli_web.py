"""Reports, CSV, backup/restore, CLI and web dashboard."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import TattooTestCase
from tattoodesk import TattooService
from tattoodesk.cli import main as cli_main, seed_demo
from tattoodesk.errors import ValidationError
from tattoodesk.io_csv import (backup_data, export_csv, import_clients_csv,
                               import_products_csv, restore_backup,
                               write_backup)
from tattoodesk.web import (render_appointments, render_clients,
                            render_compliance, render_dashboard,
                            render_inventory, render_reports)


class ReportTests(TattooTestCase):
    def seed_money(self):
        appt = self.ready_appointment()
        self.complete(appt)
        inv = self.svc.create_invoice(
            self.client["id"],
            [dict(description="Flash", qty=1, unit_price_cents=10000,
                  artist_id=self.maya["id"])],
            appointment_id=appt["id"], apply_deposit=True)
        self.svc.record_payment(inv["id"], 7000)
        return appt, inv
    def test_summary_counts(self):
        self.seed_money()
        s = self.reports.summary()
        self.assertEqual(s["appointments_completed"], 1)
        self.assertEqual(s["collected_cents"], 10000)
        self.assertEqual(s["outstanding_cents"], 0)
    def test_revenue(self):
        self.seed_money()
        r = self.reports.revenue()
        self.assertEqual(r["invoiced_cents"], 10000)
        self.assertEqual(r["collected_by_method"]["deposit"], 3000)
    def test_revenue_range_filter(self):
        self.seed_money()
        r = self.reports.revenue("2027-01-01", "2027-12-31")
        self.assertEqual(r["invoice_count"], 0)
    def test_revenue_bad_range(self):
        with self.assertRaises(ValidationError):
            self.reports.revenue("2027-01-01", "2026-01-01")
    def test_utilization(self):
        self.seed_money()
        rows = {r["name"]: r for r in self.reports.artist_utilization()["artists"]}
        self.assertEqual(rows["Maya Ink"]["booked_minutes"], 60)
        self.assertEqual(rows["Maya Ink"]["completed"], 1)
    def test_no_show_rate_honest_denominator(self):
        self.seed_money()
        # seed_money completed on 2026-02-03 (M3), so book later that day.
        appt = self.book(starts="2026-02-03 12:00", client=self.make_client())
        from datetime import datetime
        self._now = datetime(2026, 2, 3, 13)
        self.svc.mark_no_show(appt["id"])
        rate = self.reports.no_show_rate()["no_show"]
        self.assertEqual((rate["n"], rate["N"]), (1, 2))
        self.assertEqual(rate["percent"], 50.0)
    def test_no_show_rate_empty(self):
        rate = self.reports.no_show_rate()["no_show"]
        self.assertEqual(rate["N"], 0); self.assertIsNone(rate["percent"])
    def test_forfeitures_report(self):
        appt = self.ready_appointment()
        self.svc.cancel_appointment(appt["id"])  # late: forfeits 3000
        report = self.reports.deposit_forfeitures()
        self.assertEqual(report["forfeited_cents"], 3000)
        self.assertEqual(report["held_cents"], 0)
    def test_service_mix(self):
        self.seed_money()
        mix = self.reports.service_mix()
        self.assertEqual(mix["by_kind"], {"tattoo_flat": 1})
    def test_commission_payroll(self):
        self.seed_money()  # Maya 50% of 10000 collected
        payroll = self.reports.commission_payroll()
        maya = [r for r in payroll["artists"] if r["name"] == "Maya Ink"][0]
        self.assertEqual(maya["commission_cents"], 5000)
    def test_commission_unpaid_pays_nothing(self):
        self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=10000,
            artist_id=self.maya["id"])])
        payroll = self.reports.commission_payroll()
        maya = [r for r in payroll["artists"] if r["name"] == "Maya Ink"][0]
        self.assertEqual(maya["commission_cents"], 0)
    def test_compliance_report(self):
        report = self.reports.compliance()
        self.assertEqual(report["blocked_stations"], [])
        types = {i["type"] for i in report["expired_or_missing"]}
        self.assertNotIn("artist_license", types)
    def test_compliance_flags_expired_consent(self):
        self.make_client(consent_signed_on="2024-01-01")
        report = self.reports.compliance()
        self.assertTrue(any(i["type"] == "client_consent"
                            for i in report["expired_or_missing"]))
    def test_followups_due(self):
        self.complete()
        report = self.reports.followups_due(within_days=30)
        self.assertEqual(len(report["due"]), 1)  # 14-day one only
        self.assertEqual(report["overdue_count"], 0)
    def test_inventory_report(self):
        report = self.reports.inventory()
        self.assertGreater(report["stock_value_cents"], 0)
        self.assertGreater(report["retail_value_cents"],
                           report["stock_value_cents"])
    def test_client_balances(self):
        self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=5000)])
        balances = self.reports.client_balances()
        self.assertEqual(balances["total_balance_cents"], 5000)


class CsvTests(TattooTestCase):
    def test_export_clients(self):
        text = export_csv(self.svc, "clients")
        self.assertIn("Alex Adult", text)
        self.assertTrue(text.startswith("id,name,"))
    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError): export_csv(self.svc, "bogus")
    def test_export_appointments(self):
        self.book()
        self.assertIn("scheduled", export_csv(self.svc, "appointments"))
    def test_import_clients(self):
        text = ("name,email,date_of_birth,id_verified,consent_signed_on\n"
                "Imported One,one@example.com,1990-01-01,yes,2026-01-01\n"
                "Imported Two,two@example.com,1992-01-01,no,\n")
        result = import_clients_csv(self.svc, text)
        self.assertEqual(result["imported"], 2); self.assertEqual(result["errors"], [])
    def test_import_clients_row_errors(self):
        text = ("name,email\nGood,good@example.com\nBad,not-an-email\n")
        result = import_clients_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"][0]["line"], 3)
    def test_import_clients_missing_header(self):
        with self.assertRaises(ValidationError):
            import_clients_csv(self.svc, "foo,bar\n1,2\n")
    def test_import_products(self):
        text = ("sku,name,category,price_cents,stock_qty,material,sterilized\n"
                "JWL-AU,Gold Ring,jewelry,12000,4,gold-14k,yes\n"
                "INK-BLUE,Blue Ink,ink,1800,9,,no\n")
        result = import_products_csv(self.svc, text)
        self.assertEqual(result["imported"], 2)
    def test_import_products_row_errors(self):
        text = "sku,name,category\nX-1,Thing,furniture\n"
        result = import_products_csv(self.svc, text)
        self.assertEqual(result["imported"], 0); self.assertEqual(len(result["errors"]), 1)


class BackupTests(TattooTestCase):
    def test_backup_roundtrip(self):
        self.complete()
        data = backup_data(self.svc)
        other = TattooService(":memory:")
        result = restore_backup(other, data)
        self.assertGreater(result["total_rows"], 0)
        self.assertEqual(len(other.list_clients()), 1)
        self.assertEqual(len(other.list_appointments()), 1)
        other.close()
    def test_restore_replaces_data(self):
        data = backup_data(self.svc)
        self.make_client("Extra Person")
        restore_backup(self.svc, data)
        self.assertEqual(len(self.svc.list_clients()), 1)
    def test_restore_rejects_foreign_backup(self):
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, {"app": "other", "tables": {}})
    def test_restore_rejects_unknown_table(self):
        data = backup_data(self.svc)
        data["tables"]["bogus"] = []
        with self.assertRaises(ValidationError): restore_backup(self.svc, data)
    def test_restore_rejects_bad_fk(self):
        data = backup_data(self.svc)
        data["tables"]["appointments"].append(
            {"id": 99, "client_id": 999, "artist_id": 1, "service_id": 1,
             "starts_at": "2026-02-03 10:00", "ends_at": "2026-02-03 11:00"})
        with self.assertRaises(ValidationError): restore_backup(self.svc, data)
    def test_restore_rejects_duplicate_ids(self):
        data = backup_data(self.svc)
        data["tables"]["clients"].append(dict(data["tables"]["clients"][0]))
        with self.assertRaises(ValidationError): restore_backup(self.svc, data)
    def test_write_backup_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "backup.json")
            result = write_backup(self.svc, path)
            self.assertTrue(os.path.exists(path))
            self.assertGreater(result["bytes"], 0)
            with open(path) as fh:
                self.assertEqual(json.load(fh)["app"], "tattoodesk-pro")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
    def tearDown(self):
        self.tmp.cleanup()
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()
    def test_init_and_seed_and_report(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["already_seeded"])
        code, out, _ = self.run_cli("seed-demo")
        self.assertTrue(json.loads(out)["already_seeded"])
        code, out, _ = self.run_cli("report", "summary")
        summary = json.loads(out)
        self.assertEqual(summary["clients"], 3)
        self.assertEqual(summary["appointments_scheduled"], 3)
    def test_cli_add_and_list_client(self):
        code, out, _ = self.run_cli(
            "add-client", "Cli Person", "--date-of-birth", "1990-01-01",
            "--id-verified", "--consent-signed-on", "2026-01-01")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("list-clients")
        self.assertIn("Cli Person", out)
    def test_cli_error_exit_code(self):
        code, _, err = self.run_cli("add-client", "Bad", "--email", "nope")
        self.assertEqual(code, 1); self.assertIn("error:", err)
    def test_cli_export_csv(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("export", "clients")
        self.assertEqual(code, 0); self.assertIn("Alex Demo", out)
    def test_cli_backup_restore(self):
        self.run_cli("seed-demo")
        backup = os.path.join(self.tmp.name, "b.json")
        code, _, _ = self.run_cli("backup", backup)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("restore", backup)
        self.assertEqual(code, 0)
        self.assertGreater(json.loads(out)["total_rows"], 0)
    def test_seed_demo_direct(self):
        svc = TattooService(":memory:")
        result = seed_demo(svc)
        self.assertEqual(result["artists"], 3)
        self.assertEqual(seed_demo(svc), {"already_seeded": True})
        svc.close()


class WebTests(TattooTestCase):
    def test_dashboard_renders(self):
        html = render_dashboard(self.svc)
        self.assertIn("TattooDesk", html); self.assertIn("Clients", html)
    def test_clients_page_escapes_html(self):
        self.svc.add_client("<script>alert(1)</script>")
        html = render_clients(self.svc)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
    def test_appointments_page(self):
        self.book()
        self.assertIn("Alex Adult", render_appointments(self.svc))
    def test_inventory_page(self):
        self.assertIn("Titanium Labret", render_inventory(self.svc))
    def test_compliance_page(self):
        self.assertIn("Station 1", render_compliance(self.svc))
    def test_reports_page(self):
        self.assertIn("summary", render_reports(self.svc))
    def test_no_external_assets(self):
        for html in (render_dashboard(self.svc), render_clients(self.svc)):
            self.assertNotIn("http://", html.replace("http://127", ""))
            self.assertNotIn("https://", html)


if __name__ == "__main__":
    unittest.main()
