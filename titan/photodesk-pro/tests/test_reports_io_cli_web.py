import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

from helpers import (MONDAY, add_booking, add_client, add_package,
                     add_photographer, make_service, shoot_booking)
from photodesk import io_csv
from photodesk.cli import build_parser, main, seed_demo
from photodesk.errors import ValidationError
from photodesk.reports import Reports
from photodesk.services import PhotoService
from photodesk.web import make_server, render_dashboard


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.reports = Reports(self.svc)

    def test_summary_empty(self):
        summary = self.reports.summary()
        self.assertEqual(summary["clients_total"], 0)
        self.assertEqual(summary["net_collected_cents"], 0)
        self.assertFalse(summary["mixed_currencies"])

    def test_summary_counts_and_money(self):
        booking = add_booking(self.svc, price_cents=10000)
        deposit = [p for p in self.svc.list_payments(
            booking_id=booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        summary = self.reports.summary()
        self.assertEqual(summary["bookings_by_status"]["booked"], 1)
        self.assertEqual(summary["net_collected_cents"], 3000)
        self.assertEqual(summary["outstanding_cents"], 7000)
        self.assertEqual(summary["upcoming_90d"], 1)

    def test_upcoming_window(self):
        add_booking(self.svc, shoot_date="2027-06-01")
        self.assertEqual(self.reports.upcoming(90), [])
        self.assertEqual(len(self.reports.upcoming(365)), 1)

    def test_pipeline_overdue(self):
        booking = add_booking(self.svc, shoot_date="2026-12-01",
                              turnaround_days=7, price_cents=10000)
        shoot_booking(self.svc, booking)
        overdue = self.reports.pipeline_overdue()
        self.assertEqual(len(overdue), 1)
        self.assertGreater(overdue[0]["days_overdue"], 0)

    def test_overdue_payments_exclude_cancelled(self):
        booking = add_booking(self.svc, price_cents=10000)
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        overdue = self.reports.overdue()
        self.assertEqual(overdue["payments"], [])

    def test_outstanding_balances(self):
        booking = add_booking(self.svc, price_cents=10000)
        balances = self.reports.outstanding_balances()
        self.assertEqual(balances["by_currency"]["USD"], 10000)
        self.assertEqual(balances["bookings"][0]["booking_id"],
                         booking["id"])

    def test_revenue_by_month(self):
        booking = add_booking(self.svc, price_cents=10000)
        for payment in self.svc.list_payments(
                booking_id=booking["id"]):
            self.svc.record_payment(payment["id"],
                                    paid_date="2026-12-21")
        months = self.reports.revenue_by_month()
        self.assertEqual(months[0]["month"], "2026-12")
        self.assertEqual(months[0]["net_cents"], 10000)

    def test_revenue_by_package(self):
        package = add_package(self.svc)
        add_booking(self.svc, package=package)
        rows = self.reports.revenue_by_package()
        self.assertEqual(rows[0]["package"], "Family Session")
        self.assertEqual(rows[0]["booked_value_cents"], 35000)

    def test_revenue_by_photographer(self):
        add_booking(self.svc, price_cents=10000)
        rows = self.reports.revenue_by_photographer()
        self.assertEqual(rows[0]["photographer"], "Maya Chen")
        self.assertEqual(rows[0]["bookings"], 1)

    def test_conversion_honest_denominators(self):
        empty = self.reports.conversion()
        self.assertIsNone(empty["conversion_rate"])
        add_booking(self.svc, status="inquiry")
        add_booking(self.svc, start="13:00")
        conversion = self.reports.conversion()
        self.assertEqual(conversion["conversion_rate"], 0.5)
        self.assertEqual(conversion["denominators"]["conversion"], 2)

    def test_turnaround_sla(self):
        booking = add_booking(self.svc, shoot_date="2026-12-01",
                              turnaround_days=7, price_cents=10000)
        shoot_booking(self.svc, booking)
        for status in ("culling", "editing", "proofing"):
            self.svc.set_booking_status(booking["id"], status)
        self.svc.set_booking_status(booking["id"], "delivered",
                                    on_date="2026-12-20")
        sla = self.reports.turnaround_sla()
        self.assertEqual(sla["delivered"], 1)
        self.assertEqual(sla["on_time"], 0)
        self.assertEqual(sla["compliance_rate"], 0.0)

    def test_utilization(self):
        person = add_photographer(self.svc)
        add_booking(self.svc, photographer=person, duration_min=120)
        result = self.reports.utilization(MONDAY, MONDAY)
        entry = result["photographers"][0]
        self.assertEqual(entry["booked_minutes"], 120)
        self.assertEqual(entry["working_minutes"], 720)
        self.assertAlmostEqual(entry["utilization_rate"], 120 / 720,
                               places=4)

    def test_orders_summary(self):
        client = add_client(self.svc)
        self.svc.add_order(client["id"], quantity=2,
                           unit_price_cents=10000, lab_cost_cents=4000)
        rows = self.reports.orders_summary()
        self.assertEqual(rows[0]["margin_cents"], 12000)

    def test_lead_pipeline_report(self):
        add_client(self.svc, "A", lead_status="quoted")
        add_client(self.svc, "B", email="b@example.com",
                   lead_status="lost")
        add_client(self.svc, "C", email="c@example.com",
                   lead_status="client")
        pipeline = self.reports.lead_pipeline()
        self.assertEqual(pipeline["total"], 3)
        self.assertEqual(pipeline["win_rate"], 0.5)

    def test_mixed_currencies_never_summed(self):
        booking = add_booking(self.svc, price_cents=10000,
                              currency="EUR")
        for payment in self.svc.list_payments(
                booking_id=booking["id"]):
            self.svc.record_payment(payment["id"])
        summary = self.reports.summary()
        self.assertEqual(summary["net_collected_cents"], 0)
        self.assertEqual(summary["by_currency"]["EUR"]["net_cents"],
                         10000)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_clients_round_trip(self):
        add_client(self.svc, "Emma Wilson", source="referral")
        text = io_csv.export_clients(self.svc)
        other = make_service()
        result = io_csv.import_clients(other, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.list_clients()[0]["source"], "referral")

    def test_import_bad_row_reported_good_rows_kept(self):
        text = ("name,email,client_type\n"
                "Good,good@example.com,family\n"
                "Bad,not-an-email,family\n"
                "Also Good,also@example.com,corporate\n")
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_import_duplicate_warning_and_skip(self):
        add_client(self.svc, "Emma Wilson")
        text = "name,email\nEmma Wilson,emma@example.com\n"
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(len(result["warnings"]), 1)
        result = io_csv.import_clients(self.svc, text,
                                       skip_duplicates=True)
        self.assertEqual(result["skipped_duplicates"], 1)

    def test_import_bom_and_blank_lines(self):
        text = "\ufeffname,email\n\nAva,ava@example.com\n"
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 1)

    def test_import_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, "name,nickname\nAva,Av\n")

    def test_import_duplicate_header_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, "name,name\nAva,Ava\n")

    def test_import_extra_values_row_error(self):
        result = io_csv.import_clients(
            self.svc, "name,email\nAva,ava@example.com,extra\n")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_export_formula_injection_escaped(self):
        add_client(self.svc, "=SUM(A1:A2)")
        text = io_csv.export_clients(self.svc)
        self.assertIn("'=SUM(A1:A2)", text)
        other = make_service()
        io_csv.import_clients(other, text)
        self.assertEqual(other.list_clients()[0]["name"], "=SUM(A1:A2)")

    def test_photographers_round_trip(self):
        add_photographer(self.svc, commission_bps=500)
        text = io_csv.export_photographers(self.svc)
        other = make_service()
        result = io_csv.import_photographers(other, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.list_photographers()[0]
                         ["commission_bps"], 500)

    def test_packages_round_trip_money(self):
        add_package(self.svc, price_cents=123456)
        text = io_csv.export_packages(self.svc)
        self.assertIn("1234.56", text)
        other = make_service()
        io_csv.import_packages(other, text)
        self.assertEqual(other.list_packages()[0]["price_cents"],
                         123456)

    def test_gear_round_trip(self):
        self.svc.add_gear("Lens", category="lens", serial="L1",
                          replacement_cents=99900)
        text = io_csv.export_gear(self.svc)
        other = make_service()
        io_csv.import_gear(other, text)
        self.assertEqual(other.list_gear()[0]["replacement_cents"],
                         99900)

    def test_bookings_round_trip(self):
        add_booking(self.svc, price_cents=10000)
        text = io_csv.export_bookings(self.svc)
        other = make_service()
        add_client(other)
        add_photographer(other)
        result = io_csv.import_bookings(other, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.list_bookings()[0]["price_cents"], 10000)

    def test_booking_import_unknown_client_row_error(self):
        text = ("client,shoot_date,start,status\n"
                "Ghost,2027-01-04,10:00,inquiry\n")
        result = io_csv.import_bookings(self.svc, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("unknown client", result["errors"][0]["error"])

    def test_expenses_round_trip(self):
        self.svc.add_expense("lab", 12345, description="Prints")
        text = io_csv.export_expenses(self.svc)
        other = make_service()
        io_csv.import_expenses(other, text)
        self.assertEqual(other.list_expenses()[0]["amount_cents"],
                         12345)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)
        self.svc.add_expense("lab", 1000)

    def test_backup_restore_round_trip(self):
        text = io_csv.backup(self.svc)
        other = make_service()
        counts = io_csv.restore(other, text)
        self.assertEqual(counts["bookings"], 1)
        self.assertEqual(counts["expenses"], 1)
        self.assertEqual(other.list_bookings()[0]["price_cents"], 10000)

    def test_restore_wrong_app_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["app"] = "other-app"
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_restore_bad_json_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), "{not json")

    def test_restore_missing_table_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        del payload["tables"]["bookings"]
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_restore_bad_enum_rejected_data_intact(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["bookings"][0]["status"] = "exploded"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))
        self.assertEqual(len(self.svc.list_bookings()), 1)

    def test_restore_bad_money_type_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["bookings"][0]["price_cents"] = 99.5
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_restore_broken_reference_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["bookings"][0]["client_id"] = 9999
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_restore_empty_over_live_needs_confirm(self):
        empty = io_csv.backup(make_service())
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, empty)
        counts = io_csv.restore(self.svc, empty, confirm_wipe=True)
        self.assertEqual(counts["bookings"], 0)
        self.assertEqual(self.svc.list_bookings(), [])

    def test_restore_unknown_setting_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["settings"].append(
            {"key": "evil", "value": "1"})
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_command_count(self):
        parser = build_parser()
        for action in parser._actions:
            if hasattr(action, "choices") and action.choices:
                self.assertGreaterEqual(len(action.choices), 120)

    def test_settings_and_set(self):
        code, out, _ = self.run_cli("set", "currency=EUR",
                                    "business_name=Northlight")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["currency"], "EUR")

    def test_client_booking_flow(self):
        code, out, _ = self.run_cli("client-add", "Emma Wilson",
                                    "--email", "emma@example.com")
        self.assertEqual(code, 0)
        client_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "photographer-add", "Maya Chen", "--work-days",
            "0,1,2,3,4,5,6")
        photographer_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "booking-add", str(client_id), "--photographer",
            str(photographer_id), "--date", MONDAY, "--start", "10:00",
            "--status", "booked", "--price", "350.00")
        self.assertEqual(code, 0, out)
        booking = json.loads(out)
        self.assertEqual(booking["price_cents"], 35000)
        self.assertEqual(booking["deposit_cents"], 10500)
        code, out, _ = self.run_cli("booking-balance",
                                    str(booking["id"]))
        self.assertEqual(json.loads(out)["balance_cents"], 35000)
        code, out, _ = self.run_cli("report", "summary")
        self.assertEqual(json.loads(out)["clients_total"], 1)

    def test_domain_error_exit_1_with_code(self):
        code, _, err = self.run_cli("client-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("error [NOT_FOUND]", err)

    def test_invoice_create_via_cli(self):
        _, out, _ = self.run_cli("client-add", "Emma")
        client_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "invoice-create", str(client_id), "--line",
            "Family session|1|350.00", "--line", "Prints|2|45.00")
        self.assertEqual(code, 0)
        invoice = json.loads(out)
        self.assertEqual(invoice["number"], "INV-0001")
        self.assertEqual(invoice["total_cents"], 44000)

    def test_demo_seed_idempotent_and_guarded(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["seeded"])
        code, out, _ = self.run_cli("demo")
        self.assertFalse(json.loads(out)["seeded"])
        code, out, _ = self.run_cli("report", "summary")
        summary = json.loads(out)
        self.assertGreaterEqual(summary["clients_total"], 5)

    def test_demo_refuses_live_database(self):
        self.run_cli("client-add", "Real Client")
        code, _, err = self.run_cli("demo")
        self.assertEqual(code, 1)
        self.assertIn("DEMO", err)

    def test_backup_restore_via_cli(self):
        self.run_cli("client-add", "Emma")
        backup_file = os.path.join(self.tmp.name, "backup.json")
        code, _, _ = self.run_cli("backup", "--out", backup_file)
        self.assertEqual(code, 0)
        self.run_cli("client-add", "Second")
        code, out, _ = self.run_cli("restore", backup_file)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("client-list")
        self.assertEqual(len(json.loads(out)), 1)

    def test_export_import_via_cli(self):
        self.run_cli("client-add", "Emma", "--email", "emma@example.com")
        csv_file = os.path.join(self.tmp.name, "clients.csv")
        code, _, _ = self.run_cli("export-clients", "--out", csv_file)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("import-clients", csv_file,
                                    "--skip-duplicates")
        self.assertEqual(json.loads(out)["skipped_duplicates"], 1)

    def test_seed_demo_function_counts(self):
        service = PhotoService(":memory:")
        result = seed_demo(service)
        self.assertTrue(result["seeded"])
        self.assertGreaterEqual(result["counts"]["bookings"], 5)
        service.close()


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        add_booking(self.svc, price_cents=10000)

    def test_dashboard_renders_and_escapes(self):
        add_client(self.svc, "<script>alert(1)</script>",
                   email="x@example.com", lead_status="contacted",
                   next_followup_date="2026-01-01")
        page = render_dashboard(self.svc)
        self.assertIn("PhotoDesk", page)
        self.assertNotIn("<script>alert(1)</script>", page)

    def test_server_pages_and_host_guard(self):
        server = make_server(self.svc, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            for path in ("/", "/bookings", "/clients", "/pipeline",
                         "/reports"):
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}",
                        timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn(b"PhotoDesk", response.read())
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(ctx.exception.code, 405)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/",
                headers={"Host": "evil.example.com"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()

    def test_non_local_bind_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.svc, "0.0.0.0", 0)


if __name__ == "__main__":
    unittest.main()
