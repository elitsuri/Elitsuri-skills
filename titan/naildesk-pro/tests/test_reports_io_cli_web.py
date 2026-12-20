"""Reports, CSV import/export, backup/restore, CLI and web dashboard."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer

from helpers import NailTestCase
from naildesk import cli as cli_module
from naildesk.errors import ValidationError
from naildesk.io_csv import (backup_data, export_csv,
                             import_clients_csv, import_products_csv,
                             import_services_csv, import_technicians_csv,
                             read_backup_file, restore_backup,
                             write_backup)
from naildesk.web import (make_handler, render_appointments,
                          render_clients, render_compliance,
                          render_dashboard, render_inventory,
                          render_reports, render_technicians)


class ReportTests(NailTestCase):
    def completed_gel_visit(self, pay=True):
        appt = self.ready_appointment()
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        if pay and invoice["balance_cents"]:
            self.svc.record_payment(invoice["id"],
                                    invoice["balance_cents"],
                                    method="card")
        return appt, invoice

    def test_summary_counts(self):
        summary = self.reports.summary()
        self.assertEqual(summary["clients"], 1)
        self.assertEqual(summary["technicians"], 2)
        self.assertEqual(summary["services"], 8)

    def test_revenue_counts_cash_once(self):
        # Deposit 900 (cash at booking) + 3600 card = 4500 total.
        self.completed_gel_visit()
        revenue = self.reports.revenue()
        self.assertEqual(revenue["collected_cents"], 4500)
        self.assertEqual(revenue["invoiced_cents"], 4500)

    def test_revenue_gift_card_not_double_counted(self):
        self.svc.create_gift_card("GIFT-1", 10000)  # +10000 cash
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel", "qty": 1, "unit_price_cents": 4500}])
        self.svc.record_payment(invoice["id"], 4500, method="gift-card",
                                gift_card_code="GIFT-1")
        self.assertEqual(self.reports.revenue()["collected_cents"], 10000)

    def test_revenue_membership_not_double_counted(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)  # +16000 cash
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        # Deposit 900 cash at booking; credit covers the rest.
        self.assertEqual(invoice["balance_cents"], 0)
        revenue = self.reports.revenue()
        self.assertEqual(revenue["collected_cents"], 16000 + 900)
        self.assertEqual(revenue["membership_credit_applied_cents"], 3600)

    def test_revenue_date_range(self):
        self.completed_gel_visit()
        revenue = self.reports.revenue("2026-03-01", "2026-03-31")
        self.assertEqual(revenue["collected_cents"], 0)

    def test_revenue_bad_range(self):
        with self.assertRaises(ValidationError):
            self.reports.revenue("2026-03-31", "2026-03-01")

    def test_utilization(self):
        self.completed_gel_visit()
        result = self.reports.technician_utilization("2026-02-03",
                                                     "2026-02-03")
        mia = [r for r in result["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        self.assertEqual(mia["available_minutes"], 13 * 60)
        self.assertEqual(mia["completed_minutes"], 60)
        self.assertEqual(mia["utilization"]["n"], 60)

    def test_no_show_rate(self):
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 10, 30)
        self.svc.mark_no_show(appt["id"])
        result = self.reports.no_show_rate()
        self.assertEqual(result["no_show"], {"n": 1, "N": 1,
                                             "percent": 100.0})

    def test_no_show_rate_empty_is_honest(self):
        result = self.reports.no_show_rate()
        self.assertEqual(result["no_show"]["N"], 0)
        self.assertIsNone(result["no_show"]["percent"])

    def test_membership_liability(self):
        self.svc.purchase_membership(self.client["id"], "Gel Pack", 4,
                                     16000)
        liability = self.reports.membership_liability()
        self.assertEqual(liability["liability_cents"], 16000)

    def test_membership_liability_after_redeem(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        liability = self.reports.membership_liability()
        self.assertEqual(liability["liability_cents"], 12000)

    def test_retail_sales_report(self):
        self.svc.sell_product(self.client["id"], self.oil["id"], qty=3)
        result = self.reports.retail_sales()
        self.assertEqual(result["retail_revenue_cents"], 3600)
        self.assertEqual(result["units"], 3)

    def test_rebooking_rate(self):
        self.completed_gel_visit()
        result = self.reports.rebooking_rate()
        self.assertEqual(result["rebooked"]["n"], 0)
        self.book(starts="2026-02-17 10:00", service=self.fill)
        result = self.reports.rebooking_rate()
        self.assertEqual(result["rebooked"]["n"], 1)
        self.assertEqual(result["rebooked"]["N"], 1)

    def test_service_mix(self):
        self.completed_gel_visit()
        mix = self.reports.service_mix()
        self.assertEqual(mix["by_kind"][0]["kind"], "gel-polish")
        self.assertEqual(mix["by_kind"][0]["visits"], 1)

    def test_payroll_commission_on_collected(self):
        self.completed_gel_visit()
        payroll = self.reports.commission_payroll()
        mia = [r for r in payroll["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        # Collected 4500 (900 deposit + 3600 card); 20% commission.
        self.assertEqual(mia["collected_base_cents"], 4500)
        self.assertEqual(mia["commission_cents"], 900)
        # Hourly: 1800/h for 60 completed minutes.
        self.assertEqual(mia["hourly_pay_cents"], 1800)
        self.assertEqual(mia["total_pay_cents"], 2700)

    def test_payroll_membership_portion_earns_no_commission(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(invoice["membership_applied_cents"], 3600)
        payroll = self.reports.commission_payroll()
        mia = [r for r in payroll["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        # Only the 900 deposit is collected money on this invoice;
        # the 3600 membership portion must not earn commission.
        self.assertEqual(mia["collected_base_cents"], 900)
        self.assertEqual(mia["commission_cents"], 180)

    def test_payroll_partial_payment_partial_commission(self):
        appt, invoice = self.completed_gel_visit(pay=False)
        self.svc.record_payment(invoice["id"], 1800, method="cash")
        payroll = self.reports.commission_payroll()
        mia = [r for r in payroll["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        # Collected 900 deposit + 1800 = 2700 of 4500.
        self.assertEqual(mia["collected_base_cents"], 2700)
        self.assertEqual(mia["commission_cents"], 540)

    def test_payroll_refund_claws_back_commission(self):
        appt, invoice = self.completed_gel_visit()
        payments = self.svc.store.all("payments", "invoice_id=?",
                                      (invoice["id"],))
        card = [p for p in payments if p["method"] == "card"][0]
        self.svc.refund_payment(card["id"])
        payroll = self.reports.commission_payroll()
        mia = [r for r in payroll["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        self.assertEqual(mia["collected_base_cents"], 900)
        self.assertEqual(mia["commission_cents"], 180)

    def test_compliance_report(self):
        self.svc.add_station("Table Broken", "manicure-table")
        self.svc.add_product("GEL-OLD", "Old", category="gel-polish",
                             expires_on="2026-01-01", stock_qty=1)
        data = self.reports.compliance(30)
        names = [s["name"] for s in data["blocked_stations"]]
        self.assertIn("Table Broken", names)
        self.assertEqual(len(data["expired_products"]), 1)

    def test_inventory_report(self):
        result = self.reports.inventory()
        self.assertEqual(result["products"], 3)
        self.assertGreater(result["stock_value_cost_cents"], 0)

    def test_client_balances(self):
        self.completed_gel_visit(pay=False)
        balances = self.reports.client_balances()
        self.assertEqual(balances["total_outstanding_cents"], 3600)


class CsvBackupTests(NailTestCase):
    def test_export_clients_csv(self):
        text = export_csv(self.svc, "clients")
        self.assertIn("Alex Adult", text)
        self.assertTrue(text.startswith("id,name,"))

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            export_csv(self.svc, "secrets")

    def test_export_neutralizes_formula_injection(self):
        self.svc.add_client("=cmd|evil", email="evil@example.com")
        text = export_csv(self.svc, "clients")
        self.assertIn("'=cmd|evil", text)

    def test_import_clients_with_row_errors(self):
        text = ("name,email,date_of_birth,allergies,consent_signed_on\n"
                "Good One,good@example.com,1990-01-01,,2026-01-01\n"
                "Bad Email,not-an-email,1990-01-01,,2026-01-01\n"
                "Bad Allergy,bad@example.com,1990-01-01,peanuts,"
                "2026-01-01\n")
        result = import_clients_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(result["errors"][0]["line"], 3)

    def test_import_clients_needs_header(self):
        with self.assertRaises(ValidationError):
            import_clients_csv(self.svc, "foo,bar\n1,2\n")

    def test_import_products(self):
        text = ("sku,name,category,brand,color,lot,expires_on,"
                "price_cents,cost_cents,stock_qty,low_stock_threshold\n"
                "GEL-BLU,Gel Blue,gel-polish,DemoGel,Blue,L9,"
                "2027-01-01,1400,600,10,2\n"
                "GEL-BAD,Bad,food,,,,,100,50,1,0\n")
        result = import_products_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_import_technicians(self):
        text = ("name,skills,hourly_rate_cents,commission_bps,"
                "license_expires_on,hygiene_cert_expires_on\n"
                "New Tech,gel,1500,2000,2027-01-01,2027-01-01\n")
        result = import_technicians_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)

    def test_import_services(self):
        text = ("name,kind,duration_minutes,buffer_minutes,price_cents\n"
                "Express Mani,manicure,30,5,2500\n")
        result = import_services_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)

    def test_backup_round_trip(self):
        self.book()
        payload = backup_data(self.svc)
        other = type(self.svc)(":memory:", clock=lambda: self._now)
        try:
            result = restore_backup(other, payload)
            self.assertGreater(result["restored_rows"], 0)
            self.assertEqual(len(other.list_clients()),
                             len(self.svc.list_clients()))
            self.assertEqual(len(other.list_appointments()), 1)
        finally:
            other.close()

    def test_backup_write_and_read_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "backup.json")
            written = write_backup(self.svc, path)
            self.assertGreater(written["bytes"], 0)
            payload = read_backup_file(path)
            self.assertEqual(payload["app"], "naildesk-pro")

    def test_restore_wrong_app_rejected(self):
        payload = backup_data(self.svc)
        payload["app"] = "other-app"
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)

    def test_restore_bad_setting_rejected_atomically(self):
        payload = backup_data(self.svc)
        for row in payload["tables"]["settings"]:
            if row["key"] == "vat_bps":
                row["value"] = "99999"
        before = len(self.svc.list_clients())
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)
        self.assertEqual(len(self.svc.list_clients()), before)

    def test_restore_broken_reference_rejected_atomically(self):
        payload = backup_data(self.svc)
        payload["tables"]["appointments"].append({
            "id": 999, "client_id": 4242,
            "technician_id": self.mia["id"], "station_id": None,
            "service_id": self.gel["id"], "membership_id": None,
            "membership_redeemed": 0, "recurrence_group": "",
            "starts_at": "2026-02-03 10:00",
            "ends_at": "2026-02-03 11:10", "duration_minutes": 60,
            "status": "scheduled", "deposit_required_cents": 0,
            "deposit_paid_cents": 0, "forfeited_cents": 0,
            "single_use_confirmed": 0, "chemical_lots": "",
            "cancelled_at": "", "completed_at": "", "notes": "",
            "created_at": "2026-02-02 09:00"})
        before = len(self.svc.list_clients())
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)
        self.assertEqual(len(self.svc.list_clients()), before)

    def test_restore_duplicate_sku_rejected(self):
        payload = backup_data(self.svc)
        duplicate = dict(payload["tables"]["products"][0])
        duplicate["id"] = 999
        payload["tables"]["products"].append(duplicate)
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)

    def test_read_backup_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.json")
            with open(path, "w") as handle:
                handle.write("{not json")
            with self.assertRaises(ValidationError):
                read_backup_file(path)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_module.main(["--db", self.db, *args])
        text = out.getvalue()
        return code, json.loads(text) if text.strip() else None

    def test_init_and_seed_demo_idempotent(self):
        code, result = self.run_cli("init")
        self.assertEqual(code, 0)
        code, result = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        self.assertFalse(result["already_seeded"])
        code, result = self.run_cli("seed-demo")
        self.assertTrue(result["already_seeded"])

    def test_seed_demo_then_report(self):
        self.run_cli("seed-demo")
        code, summary = self.run_cli("report", "summary")
        self.assertEqual(code, 0)
        self.assertEqual(summary["clients"], 3)
        self.assertEqual(summary["appointments_scheduled"], 3)

    def test_cli_client_add_and_list(self):
        code, client = self.run_cli(
            "client", "add", "Pat Demo", "--email", "pat@example.com",
            "--dob", "1990-01-01", "--consent-signed-on", "2026-01-01")
        self.assertEqual(code, 0)
        code, clients = self.run_cli("client", "list")
        self.assertEqual(len(clients), 1)

    def test_cli_error_exit_code(self):
        code, _ = self.run_cli("client", "consent", "9999")
        self.assertEqual(code, 1)

    def test_cli_settings(self):
        code, result = self.run_cli("settings", "--set", "vat_bps", "1800")
        self.assertEqual(result, {"vat_bps": "1800"})
        code, settings = self.run_cli("settings")
        self.assertEqual(settings["vat_bps"], "1800")

    def test_cli_full_booking_flow(self):
        self.run_cli("seed-demo")
        code, appts = self.run_cli("appointment", "list")
        self.assertEqual(len(appts), 3)
        code, report = self.run_cli("report", "payroll")
        self.assertEqual(code, 0)
        self.assertIn("technicians", report)

    def test_cli_backup_restore(self):
        self.run_cli("seed-demo")
        path = os.path.join(self.tmp.name, "backup.json")
        code, result = self.run_cli("backup", path)
        self.assertEqual(code, 0)
        code, result = self.run_cli("restore", path)
        self.assertEqual(code, 0)
        self.assertGreater(result["restored_rows"], 0)

    def test_cli_export_csv(self):
        self.run_cli("seed-demo")
        path = os.path.join(self.tmp.name, "clients.csv")
        code, result = self.run_cli("export-csv", "clients",
                                    "--out", path)
        self.assertEqual(code, 0)
        with open(path) as handle:
            self.assertIn("Alex Demo", handle.read())


class WebTests(NailTestCase):
    def test_render_dashboard(self):
        html = render_dashboard(self.svc)
        self.assertIn("NailDesk Salon", html)
        self.assertIn("Clients", html)

    def test_render_pages(self):
        self.assertIn("Alex Adult", render_clients(self.svc))
        self.assertIn("Mia Polish", render_technicians(self.svc))
        self.assertIn("Appointments", render_appointments(self.svc))
        self.assertIn("GEL-RED-15", render_inventory(self.svc))
        self.assertIn("Compliance", render_compliance(self.svc))
        self.assertIn("Reports", render_reports(self.svc))

    def test_render_escapes_html(self):
        self.svc.add_client("<script>alert(1)</script>",
                            email="x@example.com")
        html = render_clients(self.svc)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def _serve_once(self):
        handler = make_handler(self.svc)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        return server, handler.csrf_token

    def test_http_get_and_csrf_post(self):
        server, token = self._serve_once()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/") as response:
                self.assertEqual(response.status, 200)
            # POST without CSRF token is refused.
            data = urllib.parse.urlencode({"name": "No Token"}).encode()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + "/clients", data=data)
            self.assertEqual(ctx.exception.code, 403)
            # POST with token succeeds (303 redirect to /clients).
            data = urllib.parse.urlencode(
                {"name": "Web Client", "csrf_token": token}).encode()
            with urllib.request.urlopen(base + "/clients",
                                        data=data) as response:
                self.assertEqual(response.status, 200)
            names = [c["name"] for c in self.svc.list_clients()]
            self.assertIn("Web Client", names)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + "/nope")
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
