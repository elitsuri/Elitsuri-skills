"""Reports, CSV import/export, backup/restore, CLI, web dashboard."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import TailorTestCase, ValidationError
from tailordesk import io_csv
from tailordesk.cli import build_parser, main, seed_demo
from tailordesk.web import make_server, render_dashboard, render_jobs


class ReportTests(TailorTestCase):
    def test_summary_empty(self):
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_total"], 0)
        self.assertEqual(summary["net_collected_cents"], 0)
        self.assertFalse(summary["mixed_currencies"])

    def test_summary_counts(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_open"], 1)
        self.assertEqual(summary["booked_cents"], 1800)
        self.assertEqual(summary["collected_cents"], 900)
        self.assertEqual(summary["outstanding_cents"], 900)
        self.assertEqual(summary["pipeline"]["intake"], 1)

    def test_summary_mixed_currencies_not_summed(self):
        self.make_job()
        self.make_job(currency="EUR")
        summary = self.reports.summary()
        self.assertTrue(summary["mixed_currencies"])
        self.assertEqual(summary["booked_cents"], 1800)  # USD only
        self.assertEqual(
            summary["by_currency"]["EUR"]["booked_cents"], 1800)

    def test_pipeline_report(self):
        self.make_job()
        self.ready_job()
        rows = {r["status"]: r for r in self.reports.pipeline()}
        self.assertEqual(rows["intake"]["jobs"], 1)
        self.assertEqual(rows["ready"]["jobs"], 1)

    def test_revenue_by_month(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 1800)
        self.svc.add_payment(job["id"], 300, label="refund")
        rows = self.reports.revenue_by_month()
        self.assertEqual(rows[0]["month"], "2026-02")
        self.assertEqual(rows[0]["collected_cents"], 1800)
        self.assertEqual(rows[0]["refunded_cents"], 300)
        self.assertEqual(rows[0]["net_cents"], 1500)

    def test_revenue_by_alteration(self):
        self.make_job()
        rows = self.reports.revenue_by_alteration()
        self.assertEqual(rows[0]["alteration_type"], "hem")
        self.assertEqual(rows[0]["value_cents"], 1800)

    def test_revenue_alteration_excludes_cancelled(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        self.assertEqual(self.reports.revenue_by_alteration(), [])

    def test_tailor_workload(self):
        job = self.make_job()
        self.svc.assign_tailor(job["id"], self.tailor["id"])
        rows = self.reports.tailor_workload()
        self.assertEqual(rows[0]["active_assignments"], 1)

    def test_client_balances_report(self):
        self.make_job()
        rows = self.reports.client_balances()
        self.assertEqual(rows[0]["balance_cents"], 1800)

    def test_expenses_by_category(self):
        self.svc.add_expense("rent", 120000)
        self.svc.add_expense("rent", 5000)
        self.svc.add_expense("supplies", 2000)
        rows = self.reports.expenses_by_category()
        self.assertEqual(rows[0]["category"], "rent")
        self.assertEqual(rows[0]["total_cents"], 125000)

    def test_profit_summary(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 1800)
        self.svc.add_expense("supplies", 500)
        profit = self.reports.profit_summary(month="2026-02")
        self.assertEqual(profit["net_collected_cents"], 1800)
        self.assertEqual(profit["expenses_cents"], 500)
        self.assertEqual(profit["net_cents"], 1300)

    def test_turnaround_empty_null(self):
        result = self.reports.turnaround()
        self.assertIsNone(result["average_days"])

    def test_turnaround(self):
        self.ready_job()
        result = self.reports.turnaround()
        self.assertEqual(result["jobs"], 1)
        self.assertEqual(result["average_days"], 0.0)

    def test_on_time_empty_null(self):
        result = self.reports.on_time_rate()
        self.assertIsNone(result["on_time_percent"])

    def test_on_time_rate(self):
        self.ready_job()  # promised 2026-02-10, ready 2026-02-02
        self.make_job(promised_on="2026-01-30", intake_on="2026-01-20")  # late, not ready
        result = self.reports.on_time_rate()
        self.assertEqual(result["eligible"], 2)
        self.assertEqual(result["on_time"], 1)
        self.assertEqual(result["on_time_percent"], 50)

    def test_overdue_report_shape(self):
        self.make_job(promised_on="2026-01-30", intake_on="2026-01-20")
        result = self.reports.overdue()
        self.assertEqual(len(result["jobs"]), 1)
        self.assertIn("payments", result)
        self.assertIn("ready", result)


class CsvTests(TailorTestCase):
    def test_export_import_clients_roundtrip(self):
        text = io_csv.export_clients(self.svc)
        other = type(self.svc)(":memory:")
        try:
            result = io_csv.import_clients(other, text)
            self.assertEqual(result["imported"], 1)
            self.assertEqual(result["errors"], [])
        finally:
            other.close()

    def test_import_clients_bad_row_reported(self):
        text = ("name,email,phone,source,notes\n"
                "Good,good@example.com,555-0101,walk-in,\n"
                "Bad,not-email,555-0102,walk-in,\n")
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_import_duplicate_warning_and_skip(self):
        text = io_csv.export_clients(self.svc)
        result = io_csv.import_clients(self.svc, text,
                                       skip_duplicates=True)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped_duplicates"], 1)
        self.assertEqual(len(result["warnings"]), 1)

    def test_import_bom_tolerated(self):
        text = "\ufeffname,email,phone,source,notes\n" \
               "Bom,bom@example.com,555-0109,walk-in,\n"
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 1)

    def test_import_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, "name,shoe\nX,42\n")

    def test_import_duplicate_header_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, "name,name\nX,Y\n")

    def test_import_extra_values_row_error(self):
        text = "name,email\nExtra,extra@example.com,surprise\n"
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_formula_injection_escaped(self):
        self.svc.add_client("=cmd|calc", email="evil@example.com")
        text = io_csv.export_clients(self.svc)
        self.assertIn("'=cmd|calc", text)
        other = type(self.svc)(":memory:")
        try:
            io_csv.import_clients(other, text)
            names = [c["name"] for c in other.list_clients()]
            self.assertIn("=cmd|calc", names)
        finally:
            other.close()

    def test_price_csv_roundtrip(self):
        text = io_csv.export_price_list(self.svc)
        self.assertIn("HEM-TROUSER", text)
        self.assertIn("18.00", text)
        other = type(self.svc)(":memory:")
        try:
            result = io_csv.import_price_list(other, text)
            self.assertEqual(result["imported"], 1)
            item = other.find_price_item("HEM-TROUSER")
            self.assertEqual(item["base_cents"], 1800)
        finally:
            other.close()

    def test_items_csv_roundtrip_quantities(self):
        self.svc.add_item("FAB-1", "Wool", category="fabric",
                          unit="metre", quantity_milli=12500,
                          reorder_milli=3000, cost_cents=4200)
        text = io_csv.export_items(self.svc)
        self.assertIn("12.5", text)
        other = type(self.svc)(":memory:")
        try:
            io_csv.import_items(other, text)
            item = other.list_items()[0]
            self.assertEqual(item["quantity_milli"], 12500)
        finally:
            other.close()

    def test_expenses_csv_roundtrip(self):
        self.svc.add_expense("rent", 120000, description="Rent")
        text = io_csv.export_expenses(self.svc)
        other = type(self.svc)(":memory:")
        try:
            result = io_csv.import_expenses(other, text)
            self.assertEqual(result["imported"], 1)
        finally:
            other.close()

    def test_import_empty_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, "")


class BackupTests(TailorTestCase):
    def populated(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        self.svc.invoice_for_job(job["id"])
        return job

    def test_backup_restore_roundtrip(self):
        self.populated()
        text = io_csv.backup(self.svc)
        other = type(self.svc)(":memory:")
        try:
            counts = io_csv.restore(other, text)
            self.assertEqual(counts["clients"], 1)
            self.assertEqual(counts["jobs"], 1)
            self.assertEqual(other.job_detail(1)["paid_cents"], 900)
        finally:
            other.close()

    def test_restore_wrong_app_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["app"] = "other-app"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_bad_json_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, "{not json")

    def test_restore_missing_table_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        del payload["tables"]["jobs"]
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_bad_enum_rejected(self):
        self.populated()
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][0]["status"] = "flying"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_bad_money_type_rejected(self):
        self.populated()
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["payments"][0]["amount_cents"] = "900"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_broken_reference_rejected(self):
        self.populated()
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][0]["garment_id"] = 9999
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_duplicate_tag_rejected(self):
        self.make_garment(tag="TD-1")
        self.make_garment(tag="TD-2")
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["garments"][1]["tag"] = "TD-1"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_invoice_math_checked(self):
        self.populated()
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["invoices"][0]["total_cents"] += 1
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_failed_restore_keeps_live_data(self):
        self.populated()
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][0]["status"] = "bogus"
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))
        self.assertEqual(len(self.svc.list_jobs()), 1)

    def test_empty_backup_over_live_needs_confirm(self):
        empty = type(self.svc)(":memory:")
        try:
            text = io_csv.backup(empty)
        finally:
            empty.close()
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, text)
        counts = io_csv.restore(self.svc, text, confirm_wipe=True)
        self.assertEqual(counts["clients"], 0)

    def test_restore_unknown_setting_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["settings"].append(
            {"key": "evil", "value": "1"})
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_command_count(self):
        parser = build_parser()
        sub = [a for a in parser._actions
               if a.dest == "command"][0]
        self.assertEqual(len(sub.choices), 97)

    def test_demo_and_summary(self):
        code, out, _ = self.cli("demo")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["seeded"])
        code, out, _ = self.cli("demo")
        self.assertFalse(json.loads(out)["seeded"])
        code, out, _ = self.cli("report", "summary")
        summary = json.loads(out)
        self.assertEqual(summary["clients"], 4)
        self.assertEqual(summary["jobs_total"], 6)

    def test_demo_refuses_nonempty(self):
        self.cli("client-add", "Real Person")
        code, _, err = self.cli("demo")
        self.assertEqual(code, 1)
        self.assertIn("DEMO", err)

    def test_full_flow(self):
        _, out, _ = self.cli("client-add", "Ada",
                             "--email", "ada@example.com")
        client_id = json.loads(out)["id"]
        _, out, _ = self.cli("price-add", "HEM", "Hem",
                             "--base", "18.00")
        _, out, _ = self.cli("garment-add", str(client_id), "TD-1",
                             "--type", "trousers")
        garment_id = json.loads(out)["id"]
        code, out, _ = self.cli(
            "job-create", str(client_id), str(garment_id),
            "--promised", "2099-01-01", "--line", "HEM")
        self.assertEqual(code, 0)
        job = json.loads(out)
        self.assertEqual(job["total_cents"], 1800)
        code, out, _ = self.cli("payment-add", str(job["id"]),
                                "18.00")
        self.assertEqual(code, 0)
        for stage in ("measured", "cutting", "sewing", "qc",
                      "ready", "picked-up"):
            code, _, err = self.cli("job-status", str(job["id"]),
                                    stage)
            self.assertEqual(code, 0, err)

    def test_domain_error_exit_1(self):
        code, _, err = self.cli("client-show", "9999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)

    def test_usage_error_exit_2(self):
        with self.assertRaises(SystemExit) as ctx:
            with redirect_stderr(io.StringIO()):
                main(["--db", self.db, "no-such-command"])
        self.assertEqual(ctx.exception.code, 2)

    def test_settings_roundtrip(self):
        code, out, _ = self.cli("set", "currency=EUR",
                                "vat_bps=2000")
        self.assertEqual(code, 0)
        settings = json.loads(out)
        self.assertEqual(settings["currency"], "EUR")

    def test_backup_restore_cli(self):
        self.cli("demo")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, _, _ = self.cli("backup", "--out", backup_path)
        self.assertEqual(code, 0)
        other_db = os.path.join(self.tmp.name, "other.db")
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--db", other_db, "restore", backup_path])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["clients"], 4)

    def test_export_import_cli(self):
        self.cli("demo")
        csv_path = os.path.join(self.tmp.name, "clients.csv")
        code, _, _ = self.cli("export-clients", "--out", csv_path)
        self.assertEqual(code, 0)
        with open(csv_path, encoding="utf-8") as handle:
            self.assertIn("Emma Wilson", handle.read())

    def test_seed_demo_function(self):
        from tailordesk import TailorService
        service = TailorService(":memory:")
        try:
            result = seed_demo(service)
            self.assertTrue(result["seeded"])
            self.assertEqual(result["counts"]["jobs"], 6)
        finally:
            service.close()


class WebTests(TailorTestCase):
    def test_dashboard_renders(self):
        self.make_job()
        html = render_dashboard(self.svc)
        self.assertIn("TailorDesk", html)
        self.assertIn("Overdue jobs", html)

    def test_dashboard_escapes_html(self):
        evil = self.svc.add_client("<script>alert(1)</script>",
                                   email="x@example.com")
        garment = self.make_garment(client=evil)
        self.svc.create_job(garment["client_id"], garment["id"],
                            promised_on="2026-01-01", intake_on="2025-12-20",
                            lines=[{"price_code": "HEM-TROUSER"}])
        html = render_dashboard(self.svc)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_jobs_page(self):
        self.make_job()
        html = render_jobs(self.svc)
        self.assertIn("intake", html)

    def test_non_local_host_bind_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.svc, host="0.0.0.0", port=0)

    def test_server_serves_and_rejects_bad_host(self):
        import http.client
        server = make_server(self.svc, host="127.0.0.1", port=0)
        port = server.server_address[1]
        import threading
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("GET", "/")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.putrequest("GET", "/", skip_host=True)
            conn.putheader("Host", "evil.example.com")
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("POST", "/")
            response = conn.getresponse()
            self.assertEqual(response.status, 405)
            response.read()
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("GET", "/nope")
            response = conn.getresponse()
            self.assertEqual(response.status, 404)
            response.read()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
