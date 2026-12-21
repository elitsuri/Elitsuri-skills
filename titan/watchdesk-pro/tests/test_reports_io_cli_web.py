import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     ready_paid_job, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from watchdesk import ConflictError, Reports, ValidationError
from watchdesk.cli import command_count, main
from watchdesk.demo import seed_demo
from watchdesk.io_csv import (escape_cell, export_backup,
                              export_csv, import_csv,
                              restore_backup, unescape_cell)
from watchdesk.web import Dashboard, make_handler


def rich_service():
    svc = make_service()
    seed_catalog(svc)
    customer = seed_customer(svc, credit_limit_cents=100000)
    seed_staff(svc)
    seed_inventory(svc)
    job = make_job(svc, customer["id"])
    svc.collect_deposit(job["id"], method="card")
    ready = ready_paid_job(svc, customer["id"], code="BATTERY")
    svc.create_retail_sale([{"sku": "STRAP-20", "quantity": 2}],
                           customer_id=customer["id"])
    svc.issue_gift_card(10000)
    svc.add_expense("rent", 120000)
    return svc, customer, job, ready


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, self.ready = \
            rich_service()
        self.reports = Reports(self.svc)
    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_total"], 2)
        self.assertEqual(summary["customers"], 1)
        self.assertEqual(summary["low_stock_items"], 1)
    def test_pipeline(self):
        pipeline = self.reports.pipeline()
        counts = {s["status"]: s["count"]
                  for s in pipeline["stages"]}
        self.assertEqual(counts["received"], 1)
        self.assertEqual(counts["ready"], 1)
    def test_overdue_report(self):
        self.svc.clock.advance_days(30)
        report = self.reports.overdue()
        self.assertGreaterEqual(len(report["overdue"]), 1)
    def test_revenue_by_service(self):
        report = self.reports.revenue_by_service()
        categories = {r["category"]: r["amount_cents"]
                      for r in report["by_category"]}
        self.assertEqual(categories["overhaul"], 28000)
        self.assertEqual(categories["battery"], 2500)
    def test_revenue_by_month(self):
        report = self.reports.revenue_by_month()
        self.assertEqual(len(report["by_month"]), 1)
        entry = report["by_month"][0]
        self.assertEqual(entry["month"], "2026-03")
        self.assertGreater(entry["net_cents"], 0)
    def test_customer_balances(self):
        report = self.reports.customer_balances()
        self.assertEqual(len(report["customers"]), 1)
    def test_profit_summary(self):
        report = self.reports.profit_summary()
        bucket = report["by_currency"][0]
        self.assertEqual(bucket["expenses_cents"], 120000)
        self.assertEqual(
            bucket["net_cents"],
            bucket["collected_cents"] - bucket["refunded_cents"]
            - bucket["payouts_cents"] - bucket["expenses_cents"])
    def test_turnaround(self):
        report = self.reports.turnaround()
        self.assertEqual(report["jobs_measured"], 1)
        self.assertEqual(report["average_days"], 0)
    def test_on_time(self):
        report = self.reports.on_time_rate()
        self.assertEqual(report["jobs_measured"], 1)
        self.assertEqual(report["rate_bps"], 10000)
    def test_staff_workload(self):
        report = self.reports.staff_workload()
        self.assertEqual(len(report["staff"]), 2)
    def test_expenses_by_category(self):
        report = self.reports.expenses_by_category()
        self.assertEqual(report["by_category"][0]
                         ["amount_cents"], 120000)
    def test_end_of_day(self):
        report = self.reports.end_of_day()
        methods = {r["method"] for r in report["by_method"]}
        self.assertIn("card", methods)
        self.assertIn("cash", methods)
    def test_low_stock_report(self):
        report = self.reports.low_stock()
        self.assertEqual(report["items"][0]["sku"], "CRY-30")
    def test_retail_summary(self):
        report = self.reports.retail_summary()
        bucket = report["by_currency"][0]
        self.assertEqual(bucket["gross_cents"], 9000)
        self.assertEqual(bucket["net_cents"], 9000)
    def test_gift_liability(self):
        report = self.reports.gift_card_liability()
        self.assertEqual(
            report["liability_by_currency"][0]["amount_cents"],
            10000)
    def test_warranty_expiring(self):
        self.svc.pickup_job(self.ready["id"])
        report = self.reports.warranty_expiring(within_days=400)
        self.assertEqual(len(report["jobs"]), 1)
        report = self.reports.warranty_expiring(within_days=30)
        self.assertEqual(len(report["jobs"]), 0)
    def test_claims_summary(self):
        self.svc.add_claim(self.job["id"], "damage", "Scratch",
                           5000)
        report = self.reports.claims_summary()
        self.assertEqual(report["by_status"][0]["count"], 1)
    def test_inventory_value(self):
        report = self.reports.inventory_value()
        self.assertGreater(report["total_cost_value_cents"], 0)
    def test_currency_grouping_never_mixed(self):
        eur_customer = self.svc.add_customer(
            "Euro Customer", phone="555-6000")
        eur_job = make_job(self.svc, eur_customer["id"],
                           code="BATTERY", currency="EUR")
        pay_in_full(self.svc, eur_job["id"])
        report = self.reports.revenue_by_month()
        currencies = {r["currency"] for r in report["by_month"]}
        self.assertEqual(currencies, {"USD", "EUR"})
    def test_customer_statement(self):
        statement = self.svc.customer_statement(
            self.customer["id"])
        self.assertEqual(len(statement["jobs"]), 2)
        self.assertEqual(statement["credit_limit_cents"], 100000)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, self.ready = \
            rich_service()
    def test_escape_formula(self):
        self.assertEqual(escape_cell("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(escape_cell("+1"), "'+1")
        self.assertEqual(escape_cell("-1"), "'-1")
        self.assertEqual(escape_cell("@x"), "'@x")
        self.assertEqual(escape_cell("plain"), "plain")
    def test_unescape_round_trip(self):
        for value in ("=SUM(A1)", "+cmd", "-x", "@y", "plain"):
            self.assertEqual(unescape_cell(escape_cell(value)),
                             value)
    def test_export_customers(self):
        text = export_csv(self.svc, "customers")
        self.assertIn("Emma Wilson", text)
        self.assertTrue(text.startswith("id,name,phone"))
    def test_export_formula_injection_escaped(self):
        self.svc.add_customer("=EVIL()", phone="555-0001")
        text = export_csv(self.svc, "customers")
        self.assertIn("'=EVIL()", text)
    def test_import_customers_round_trip(self):
        text = export_csv(self.svc, "customers")
        fresh = make_service()
        result = import_csv(fresh, "customers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"], [])
    def test_import_skip_duplicates(self):
        text = export_csv(self.svc, "customers")
        result = import_csv(self.svc, "customers", text,
                            skip_duplicates=True)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["imported"], 0)
    def test_import_services_round_trip(self):
        text = export_csv(self.svc, "services")
        fresh = make_service()
        result = import_csv(fresh, "services", text)
        self.assertEqual(result["imported"], 8)
    def test_import_inventory_round_trip(self):
        text = export_csv(self.svc, "inventory")
        fresh = make_service()
        result = import_csv(fresh, "inventory", text)
        self.assertEqual(result["imported"], 3)
        self.assertEqual(
            fresh.find_inventory_by_sku("BAT-377")["quantity"],
            40)
    def test_import_expenses_round_trip(self):
        text = export_csv(self.svc, "expenses")
        fresh = make_service()
        result = import_csv(fresh, "expenses", text)
        self.assertEqual(result["imported"], 1)
    def test_import_watches_round_trip(self):
        text = export_csv(self.svc, "watches")
        fresh = make_service()
        seed_customer(fresh)
        result = import_csv(fresh, "watches", text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 2)
    def test_import_duplicate_headers_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "customers",
                       "name,name,phone\nA,A,555-1\n")
    def test_import_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "customers",
                       "name,hat_size\nA,42\n")
    def test_import_per_line_errors(self):
        text = ("name,phone,email\n"
                "Good One,555-1000,good@example.com\n"
                "Bad Email,555-1001,not-an-email\n")
        result = import_csv(self.svc, "customers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["line"], 3)
    def test_export_jobs_not_importable(self):
        text = export_csv(self.svc, "jobs")
        self.assertIn("claim_number", text)
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "jobs", text)
    def test_export_unknown_entity(self):
        with self.assertRaises(ValidationError):
            export_csv(self.svc, "spaceships")


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, self.ready = \
            rich_service()
    def test_backup_round_trip(self):
        payload = export_backup(self.svc)
        fresh = make_service()
        result = restore_backup(fresh, payload)
        self.assertTrue(result["restored"])
        self.assertEqual(len(fresh.list_jobs()), 2)
        self.assertEqual(
            fresh.job_detail(self.job["id"])["claim_number"],
            self.job["claim_number"])
    def test_restore_refuses_wipe_without_confirm(self):
        payload = export_backup(self.svc)
        with self.assertRaises(ConflictError):
            restore_backup(self.svc, payload)
    def test_restore_with_confirm(self):
        payload = export_backup(self.svc)
        result = restore_backup(self.svc, payload, confirm=True)
        self.assertTrue(result["restored"])
    def test_tampered_checksum_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["customers"][0]["name"] = "Mallory"
        fresh = make_service()
        with self.assertRaises(ValidationError):
            restore_backup(fresh, payload)
    def test_semantic_tamper_rejected_despite_checksum(self):
        # Recompute a valid checksum over inconsistent data: the
        # semantic validator must still reject it.
        from watchdesk.io_csv import _checksum
        payload = export_backup(self.svc)
        payload["tables"]["jobs"][0]["total_cents"] += 100
        payload["checksum"] = _checksum({
            "format": payload["format"],
            "version": payload["version"],
            "tables": payload["tables"]})
        fresh = make_service()
        with self.assertRaises(ValidationError):
            restore_backup(fresh, payload)
    def test_float_rejected(self):
        from watchdesk.io_csv import _checksum
        payload = export_backup(self.svc)
        payload["tables"]["jobs"][0]["total_cents"] = 280.0
        payload["checksum"] = _checksum({
            "format": payload["format"],
            "version": payload["version"],
            "tables": payload["tables"]})
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), payload)
    def test_wrong_format_rejected(self):
        with self.assertRaises(ValidationError):
            restore_backup(make_service(),
                           {"format": "other", "version": 1,
                            "tables": {}})
    def test_numbers_never_reissued_after_restore(self):
        payload = export_backup(self.svc)
        # Advance the live shop, then restore the older backup.
        make_job(self.svc, self.customer["id"], code="BATTERY")
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        restore_backup(self.svc, payload, confirm=True)
        new_job = make_job(self.svc, self.customer["id"],
                           code="BATTERY")
        self.assertNotEqual(new_job["claim_number"], "T-000003")
        self.assertGreater(
            int(new_job["claim_number"].split("-")[1]), 3)
        new_invoice = self.svc.create_invoice(
            job_id=self.job["id"])
        self.assertNotEqual(new_invoice["number"], "INV-000001")


class DemoTests(unittest.TestCase):
    def test_seed_demo_idempotent(self):
        svc = make_service()
        first = seed_demo(svc)
        self.assertFalse(first["already_seeded"])
        self.assertEqual(first["customers"], 4)
        self.assertEqual(len(first["jobs"]), 4)
        second = seed_demo(svc)
        self.assertTrue(second["already_seeded"])
        self.assertEqual(len(svc.list_jobs()), 4)
    def test_demo_stages(self):
        svc = make_service()
        seed_demo(svc)
        statuses = {job["status"] for job in svc.list_jobs()}
        self.assertEqual(
            statuses,
            {"received", "assessed", "in_progress", "ready"})


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "shop.db")
    def tearDown(self):
        self.tmp.cleanup()
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()
    def test_command_count_over_100(self):
        self.assertGreaterEqual(command_count(), 100)
    def test_init_and_demo(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("business_name", out)
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("T-000001", out)
    def test_job_flow_via_cli(self):
        self.run_cli("demo")
        code, out, _ = self.run_cli(
            "customer-add", "--name", "CLI Customer",
            "--phone", "555-1212", "--credit-limit", "500.00")
        self.assertEqual(code, 0)
        customer_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "job-create", "--customer", str(customer_id),
            "--service", "BATTERY", "--brand", "Generic",
            "--serial", "CLI-1", "--deposit")
        self.assertEqual(code, 0)
        job = json.loads(out)
        self.assertEqual(job["deposit_outstanding_cents"], 0)
        for args in (("job-advance", str(job["id"])),
                     ("job-approve-estimate", str(job["id"])),
                     ("job-advance", str(job["id"])),
                     ("job-advance", str(job["id"])),
                     ("job-qc", str(job["id"]), "--result", "pass",
                      "--water-test", "pass"),
                     ("payment-add", "--job", str(job["id"]),
                      "--amount", "12.50", "--method", "card"),
                     ("invoice-create", "--job", str(job["id"])),
                     ("job-pickup", str(job["id"]))):
            code, out, err = self.run_cli(*args)
            self.assertEqual(code, 0, f"{args}: {err}")
        code, out, _ = self.run_cli("job-show", str(job["id"]))
        self.assertEqual(json.loads(out)["status"], "picked_up")
    def test_cli_error_json_and_code(self):
        code, _out, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)
    def test_backup_restore_via_cli(self):
        self.run_cli("demo")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, _out, _ = self.run_cli("backup", "--out",
                                     backup_path)
        self.assertEqual(code, 0)
        code, _out, err = self.run_cli(
            "restore", "--file", backup_path)
        self.assertEqual(code, 1)  # needs --confirm
        code, out, _ = self.run_cli(
            "restore", "--file", backup_path, "--confirm")
        self.assertEqual(code, 0)
    def test_csv_via_cli(self):
        self.run_cli("demo")
        csv_path = os.path.join(self.tmp.name, "customers.csv")
        code, _out, _ = self.run_cli(
            "export-csv", "--entity", "customers",
            "--out", csv_path)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli(
            "import-csv", "--entity", "customers",
            "--file", csv_path, "--skip-duplicates")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["skipped"], 4)
    def test_report_commands(self):
        self.run_cli("demo")
        for command in ("report-summary", "report-pipeline",
                        "report-profit", "report-end-of-day",
                        "report-gift-liability"):
            code, out, err = self.run_cli(command)
            self.assertEqual(code, 0, f"{command}: {err}")
            json.loads(out)
    def test_version(self):
        code, out, _ = self.run_cli("version")
        self.assertEqual(code, 0)
        self.assertIn("1.0.0", out)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, self.ready = \
            rich_service()
        self.dashboard = Dashboard(self.svc)
    def test_overview_renders(self):
        status, _ct, body = self.dashboard.render("/")
        self.assertEqual(status, 200)
        self.assertIn(b"WatchDesk", body)
    def test_jobs_page(self):
        status, _ct, body = self.dashboard.render("/jobs")
        self.assertEqual(status, 200)
        self.assertIn(b"T-000001", body)
    def test_customers_page_escapes(self):
        self.svc.add_customer("<script>alert(1)</script>",
                              phone="555-9999")
        _status, _ct, body = self.dashboard.render("/customers")
        self.assertNotIn(b"<script>alert(1)</script>", body)
        self.assertIn(b"&lt;script&gt;", body)
    def test_inventory_and_reports_pages(self):
        for path in ("/inventory", "/reports"):
            status, _ct, _body = self.dashboard.render(path)
            self.assertEqual(status, 200)
    def test_api_summary_json(self):
        status, content_type, body = self.dashboard.render(
            "/api/summary")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json")
        self.assertEqual(json.loads(body)["jobs_total"], 2)
    def test_unknown_path_404(self):
        status, _ct, _body = self.dashboard.render("/nope")
        self.assertEqual(status, 404)
    def test_handler_host_and_method_guards(self):
        handler_class = make_handler(self.svc, 8774)

        class FakeHandler(handler_class):
            def __init__(self, command, host):
                self.command = command
                self.path = "/"
                self.headers = {"Host": host}
                self.wfile = io.BytesIO()
                self._status = None
                self._headers = {}
            def send_response(self, status):
                self._status = status
            def send_header(self, key, value):
                self._headers[key] = value
            def end_headers(self):
                pass

        ok = FakeHandler("GET", "127.0.0.1:8774")
        ok._handle()
        self.assertEqual(ok._status, 200)
        evil = FakeHandler("GET", "evil.example.com")
        evil._handle()
        self.assertEqual(evil._status, 403)
        post = FakeHandler("POST", "localhost:8774")
        post._handle()
        self.assertEqual(post._status, 405)
        post_evil = FakeHandler("POST", "evil.example.com")
        post_evil._handle()
        self.assertEqual(post_evil._status, 403)
        head = FakeHandler("HEAD", "127.0.0.1")
        head._handle(send_body=False)
        self.assertEqual(head._status, 200)
        self.assertEqual(head.wfile.getvalue(), b"")


if __name__ == "__main__":
    unittest.main()
