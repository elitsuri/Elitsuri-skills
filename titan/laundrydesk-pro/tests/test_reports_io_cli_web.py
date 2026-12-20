"""Reports, CSV import/export, backup/restore, CLI and dashboard."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

from helpers import ConflictError, LaundryTestCase, ValidationError

from laundrydesk import io_csv
from laundrydesk.cli import main, seed_demo
from laundrydesk.web import make_server, render_dashboard


class ReportTests(LaundryTestCase):
    def test_summary_counts(self):
        self.make_order()
        ready = self.make_ready_order()
        self.pay_full(ready["id"])
        summary = self.reports.summary()
        self.assertEqual(summary["orders_total"], 2)
        self.assertEqual(summary["orders_by_status"]["ready"], 1)
        self.assertEqual(summary["collected_cents"], 1300)
        self.assertEqual(summary["open_balance_cents"], 1300)

    def test_revenue_by_service(self):
        self.make_order()
        self.make_order(garments=[{
            "garment_type": "other", "service_type": "wash-fold",
            "weight_grams": 4000, "color_group": "mixed",
            "fabric": "mixed"}])
        rows = {r["service_type"]: r
                for r in self.reports.revenue_by_service()}
        self.assertEqual(rows["dry-clean"]["revenue_cents"], 1300)
        self.assertEqual(rows["dry-clean"]["pieces"], 2)
        self.assertEqual(rows["wash-fold"]["revenue_cents"], 1400)

    def test_revenue_by_service_excludes_cancelled(self):
        order = self.make_order()
        self.svc.cancel_order(order["id"])
        rows = {r["service_type"]: r
                for r in self.reports.revenue_by_service()}
        self.assertEqual(rows["dry-clean"]["revenue_cents"], 0)

    def test_revenue_by_day(self):
        order = self.make_order()
        self.pay_full(order["id"])
        rows = self.reports.revenue_by_day(days=7)
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[-1]["date"], "2026-02-02")
        self.assertEqual(rows[-1]["collected_cents"], 1300)
        self.assertEqual(rows[-1]["orders_in"], 1)

    def test_turnaround_on_time(self):
        order = self.make_ready_order()
        result = self.reports.turnaround()
        self.assertEqual(result["orders_measured"], 1)
        self.assertEqual(result["on_time_rate"], 1.0)
        self.assertIsNotNone(result["average_hours"])

    def test_turnaround_empty_is_none_not_zero(self):
        result = self.reports.turnaround()
        self.assertIsNone(result["average_hours"])
        self.assertIsNone(result["on_time_rate"])

    def test_turnaround_late(self):
        order = self.make_order()
        self.advance_clock(days=5)
        self.advance_to(order["id"], "ready")
        result = self.reports.turnaround()
        self.assertEqual(result["late"], 1)
        self.assertEqual(result["on_time_rate"], 0.0)

    def test_machine_utilization(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "wash",
            "quantity": 2}])
        self.advance_to(order["id"], "sorting")
        load = self.svc.create_load(self.washer["id"],
                                    [order["garments"][0]["id"]])
        self.svc.start_load(load["id"])
        self.svc.complete_load(load["id"])
        rows = {r["name"]: r
                for r in self.reports.machine_utilization()}
        self.assertEqual(rows["Washer 1"]["cycles"], 1)
        self.assertIsNotNone(rows["Washer 1"]["average_fill_rate"])
        self.assertIsNone(rows["Press 1"]["average_fill_rate"])

    def test_top_customers(self):
        order = self.make_order()
        self.pay_full(order["id"])
        rows = self.reports.top_customers(limit=5)
        self.assertEqual(rows[0]["customer_id"], self.customer["id"])
        self.assertEqual(rows[0]["spent_cents"], 1300)

    def test_claims_summary(self):
        order = self.make_order()
        claim = self.svc.add_claim(order["id"], "loss", "Shirt lost",
                                   4000)
        self.svc.set_claim_status(claim["id"], "approved",
                                  approved_cents=2000)
        self.svc.pay_claim(claim["id"], amount_cents=500)
        summary = self.reports.claims_summary()
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["approved_cents"], 2000)
        self.assertEqual(summary["paid_cents"], 500)

    def test_end_of_day_reconciliation(self):
        order = self.make_order()
        self.svc.add_payment(500, order_id=order["id"], method="cash")
        self.svc.add_payment(800, order_id=order["id"], method="card")
        self.svc.add_refund(order["id"], 100, method="cash")
        result = self.reports.end_of_day()
        self.assertEqual(result["by_method_cents"]["cash"], 500)
        self.assertEqual(result["by_method_cents"]["card"], 800)
        self.assertEqual(result["cash_expected_cents"], 400)
        self.assertEqual(result["net_collected_cents"], 1200)
        self.assertEqual(result["orders_in"], 1)

    def test_customer_statement(self):
        order = self.make_order()
        self.svc.add_payment(500, order_id=order["id"])
        statement = self.svc.customer_statement(self.customer["id"])
        self.assertEqual(statement["open_balance_cents"], 800)
        self.assertEqual(len(statement["payments"]), 1)

    def test_delivery_routes_grouping(self):
        order = self.make_order(delivery_requested=True)
        self.svc.schedule_delivery(
            order["id"], "delivery", "2026-02-03T10:00:00+00:00")
        groups = self.reports.delivery_routes(on_date="2026-02-03")
        self.assertEqual(groups[0]["zone"], "north")
        self.assertEqual(groups[0]["stops"], 1)


class CsvTests(LaundryTestCase):
    def test_export_import_customers_round_trip(self):
        self.make_customer(name="Round Trip")
        text = io_csv.export_customers(self.svc)
        other = type(self.svc)(":memory:")
        result = io_csv.import_customers(other, text)
        self.assertEqual(result["errors"], [])
        self.assertGreaterEqual(result["imported"], 2)
        names = [c["name"] for c in other.list_customers()]
        self.assertIn("Round Trip", names)

    def test_import_customers_bad_row_reported_with_line(self):
        text = ("name,phone,email,address,zone,starch,fragrance,"
                "allergy_notes,preferences,credit_limit_cents,notes\n"
                "Good,555-1000,,,,none,scented,,,0,\n"
                "Bad,555-1001,, ,moon,none,scented,,,0,\n")
        result = io_csv.import_customers(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("line 3", result["errors"][0])

    def test_import_customers_skip_duplicates(self):
        text = io_csv.export_customers(self.svc)
        result = io_csv.import_customers(self.svc, text,
                                         skip_duplicates=True)
        self.assertEqual(result["imported"], 0)
        self.assertGreaterEqual(result["skipped"], 1)

    def test_export_import_prices_round_trip(self):
        text = io_csv.export_prices(self.svc)
        other = type(self.svc)(":memory:")
        result = io_csv.import_prices(other, text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(other.list_price_items()), 7)

    def test_export_orders_one_row_per_garment(self):
        self.make_order(garments=[
            {"garment_type": "shirt", "service_type": "dry-clean"},
            {"garment_type": "shirt", "service_type": "pressing"}])
        text = io_csv.export_orders(self.svc)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)  # header + 2 garments
        self.assertIn("T-000001", text)

    def test_import_orders(self):
        text = ("customer_id,garment_type,service_type,quantity,"
                "weight_grams,color_group,fabric,unit_price_cents,"
                "rush,tag_code\n"
                f"{self.customer['id']},shirt,dry-clean,3,0,whites,"
                "cotton,,standard,IMP-1\n")
        result = io_csv.import_orders(self.svc, text)
        self.assertEqual(result["imported"], 1)
        order = self.svc.find_by_tag("IMP-1")["order"]
        self.assertEqual(order["total_cents"], 1950)

    def test_csv_formula_injection_escaped(self):
        self.make_customer(name="=2+5", phone="555-3131",
                           email="formula@example.com")
        text = io_csv.export_customers(self.svc)
        self.assertIn("'=2+5", text)
        other = type(self.svc)(":memory:")
        io_csv.import_customers(other, text)
        names = [c["name"] for c in other.list_customers()]
        self.assertIn("=2+5", names)

    def test_csv_missing_columns_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.svc, "name,phone\nX,555-1\n")

    def test_csv_duplicate_headers_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers(
                self.svc,
                "name,name,phone,email,address,zone,starch,fragrance,"
                "allergy_notes,preferences,credit_limit_cents,notes\n")

    def test_csv_bom_tolerated(self):
        text = "\ufeff" + io_csv.export_customers(self.svc)
        other = type(self.svc)(":memory:")
        result = io_csv.import_customers(other, text)
        self.assertEqual(result["errors"], [])


class BackupTests(LaundryTestCase):
    def test_backup_restore_round_trip(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        text = io_csv.backup(self.svc)
        other = type(self.svc)(":memory:")
        result = io_csv.restore(other, text)
        self.assertEqual(result["restored"]["orders"], 1)
        restored = other.get_order(order["id"])
        self.assertEqual(restored["status"], "ready")
        self.assertEqual(restored["balance_due_cents"], 0)

    def test_restore_corrupt_json_rejected_data_intact(self):
        self.make_order()
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, "{not json")
        self.assertEqual(len(self.svc.list_orders()), 1)

    def test_restore_bad_enum_rejected(self):
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["orders"][0]["status"] = "flying"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_float_money_rejected(self):
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["orders"][0]["total_cents"] = 13.5
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_dangling_reference_rejected(self):
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["orders"][0]["customer_id"] = 9999
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_duplicate_tag_rejected(self):
        self.make_order()
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["garments"][1]["tag_code"] = \
            payload["garments"][0]["tag_code"]
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_total_mismatch_rejected(self):
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["orders"][0]["total_cents"] += 1
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_unknown_field_rejected(self):
        self.make_order()
        payload = json.loads(io_csv.backup(self.svc))
        payload["orders"][0]["secret"] = "x"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_empty_over_live_needs_confirm(self):
        self.make_order()
        empty = io_csv.backup(type(self.svc)(":memory:"))
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, empty)
        result = io_csv.restore(self.svc, empty, confirm_wipe=True)
        self.assertEqual(result["restored"]["orders"], 0)

    def test_restore_claim_over_cap_rejected(self):
        order = self.make_order()
        claim = self.svc.add_claim(order["id"], "damage", "Torn",
                                   999999)
        payload = json.loads(io_csv.backup(self.svc))
        payload["claims"][0]["approved_cents"] = \
            payload["claims"][0]["cap_cents"] + 1
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "shop.json")

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_cli_demo_and_summary(self):
        code, out, _ = self.cli("demo")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["seeded"])
        code, out, _ = self.cli("demo")
        self.assertFalse(json.loads(out)["seeded"])
        code, out, _ = self.cli("report", "summary")
        summary = json.loads(out)
        self.assertEqual(summary["orders_total"], 4)
        self.assertEqual(summary["customers"], 4)

    def test_cli_full_flow(self):
        self.cli("demo")
        code, out, _ = self.cli(
            "customer-add", "Walk In", "--phone", "555-4242")
        self.assertEqual(code, 0)
        customer_id = json.loads(out)["id"]
        code, out, _ = self.cli(
            "order-create", str(customer_id),
            "--garment-type", "shirt", "--service", "dry-clean",
            "--quantity", "2")
        order = json.loads(out)
        self.assertEqual(order["total_cents"], 1300)
        for _ in range(4):
            code, out, _ = self.cli("order-advance", str(order["id"]))
            self.assertEqual(code, 0)
        code, out, _ = self.cli("order-qc", str(order["id"]), "pass")
        self.assertEqual(json.loads(out)["status"], "ready")
        code, out, err = self.cli("order-pickup", str(order["id"]))
        self.assertEqual(code, 1)  # unpaid
        code, out, _ = self.cli("payment-add", "13.00", "--order",
                                str(order["id"]))
        self.assertEqual(code, 0)
        code, out, _ = self.cli("order-pickup", str(order["id"]))
        self.assertEqual(json.loads(out)["status"], "picked-up")

    def test_cli_error_exit_code_and_message(self):
        code, out, err = self.cli("order-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)

    def test_cli_settings_and_money_parsing(self):
        code, out, _ = self.cli("settings-set", "vat_bps", "2000")
        self.assertEqual(code, 0)
        code, out, err = self.cli("settings-set", "vat_bps", "99999")
        self.assertEqual(code, 1)

    def test_cli_backup_restore_files(self):
        self.cli("demo")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, out, _ = self.cli("backup", "--out", backup_path)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(backup_path))
        other_db = os.path.join(self.tmp.name, "other.json")
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            code = main(["--db", other_db, "restore", backup_path])
        self.assertEqual(code, 0)

    def test_seed_demo_refuses_nonempty(self):
        from laundrydesk import LaundryService
        svc = LaundryService(":memory:")
        svc.add_customer("Real", phone="555-1111")
        with self.assertRaises(Exception):
            seed_demo(svc)


class WebTests(LaundryTestCase):
    def fetch(self, path, host=None):
        server = make_server(self.svc, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}")
            if host:
                request.add_header("Host", host)
            try:
                with urllib.request.urlopen(request, timeout=5) as resp:
                    return resp.status, resp.read().decode()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode()
        finally:
            server.shutdown()
            server.server_close()

    def test_dashboard_renders(self):
        self.make_order()
        status, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("LaundryDesk", body)
        self.assertIn("Orders in shop", body)

    def test_orders_page(self):
        self.make_order()
        status, body = self.fetch("/orders")
        self.assertEqual(status, 200)
        self.assertIn("T-000001", body)

    def test_customers_page_escapes_html(self):
        self.make_customer(name="<script>alert(1)</script>",
                           phone="555-6060",
                           email="xss@example.com")
        status, body = self.fetch("/customers")
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_machines_and_reports_pages(self):
        for path in ("/machines", "/reports"):
            status, body = self.fetch(path)
            self.assertEqual(status, 200, path)

    def test_health_and_404(self):
        status, body = self.fetch("/health")
        self.assertEqual((status, body), (200, "ok"))
        status, _ = self.fetch("/nope")
        self.assertEqual(status, 404)

    def test_nonlocal_host_rejected(self):
        status, _ = self.fetch("/", host="evil.example.com")
        self.assertEqual(status, 403)

    def test_render_dashboard_direct(self):
        self.make_ready_order()
        html = render_dashboard(self.svc)
        self.assertIn("Ready / unclaimed", html)
