"""Reports, CSV, backup/restore, CLI and the web dashboard."""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from shoedesk import io_csv
from shoedesk.cli import command_names, main, seed_demo
from shoedesk.errors import ValidationError
from shoedesk.reports import Reports
from shoedesk.web import _host_is_local, make_server, \
    render_customers, render_dashboard

from helpers import advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer, seed_inventory, \
    seed_staff


def rich_service():
    svc = seed_catalog(make_service())
    customer = seed_customer(svc)
    seed_staff(svc)
    seed_inventory(svc)
    job = make_job(svc, customer["id"])
    advance_to(svc, job["id"], "ready")
    pay_in_full(svc, job["id"], method="card")
    svc.create_invoice(job_id=job["id"])
    open_job = make_job(svc, customer["id"], code="HEEL")
    svc.collect_deposit(open_job["id"])
    svc.create_retail_sale([{"sku": "POLISH-BLK", "quantity": 1}],
                           customer_id=customer["id"])
    svc.add_expense("rent", 95000)
    return svc, customer, job, open_job


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, self.open_job = \
            rich_service()
        self.reports = Reports(self.svc)

    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_total"], 2)
        self.assertEqual(summary["jobs_open"], 2)
        self.assertEqual(summary["ready_jobs"], 1)
        self.assertEqual(summary["low_stock_items"], 1)
        # 8000 job + 1500 deposit + 950 retail, no refunds.
        self.assertEqual(summary["net_collected_cents"], 10450)
        self.assertEqual(summary["outstanding_cents"], 1500)

    def test_pipeline(self):
        pipeline = self.reports.pipeline()
        self.assertEqual(pipeline["counts"]["ready"], 1)
        self.assertEqual(pipeline["counts"]["received"], 1)
        self.assertEqual(pipeline["value_cents"]["ready"], 8000)

    def test_revenue_by_service(self):
        rows = {r["category"]: r for r in
                self.reports.revenue_by_service()["rows"]}
        self.assertEqual(rows["resole"]["revenue_cents"], 8000)
        self.assertEqual(rows["heel"]["revenue_cents"], 3000)

    def test_revenue_by_month(self):
        rows = self.reports.revenue_by_month()["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["month"], "2026-03")
        self.assertEqual(rows[0]["net_cents"], 10450)

    def test_customer_balances(self):
        report = self.reports.customer_balances()
        self.assertEqual(report["totals_by_currency"],
                         {"USD": 1500})
        self.assertEqual(report["rows"][0]["customer_name"],
                         "Emma Wilson")

    def test_profit_summary(self):
        rows = self.reports.profit_summary()["rows"]
        self.assertEqual(rows[0]["collected_cents"], 10450)
        self.assertEqual(rows[0]["expenses_cents"], 95000)
        self.assertEqual(rows[0]["profit_cents"], 10450 - 95000)

    def test_turnaround_and_on_time(self):
        turnaround = self.reports.turnaround()
        self.assertEqual(turnaround["jobs"], 1)
        self.assertEqual(turnaround["average_days"], 0)
        on_time = self.reports.on_time_rate()
        self.assertEqual(on_time["on_time_rate"], 1.0)

    def test_end_of_day(self):
        report = self.reports.end_of_day()
        by_method = {r["method"]: r for r in report["rows"]}
        self.assertEqual(by_method["card"]["collected_cents"], 8000)
        self.assertEqual(by_method["cash"]["collected_cents"],
                         1500 + 950)

    def test_staff_workload_and_retail_summary(self):
        workload = self.reports.staff_workload()
        self.assertEqual(len(workload["rows"]), 2)
        retail = self.reports.retail_summary()
        self.assertEqual(retail["rows"][0]["net_cents"], 950)

    def test_overdue_report(self):
        self.svc.clock.advance_days(30)
        report = self.reports.overdue()
        self.assertEqual(len(report["jobs"]), 1)
        self.assertEqual(len(report["ready"]), 1)

    def test_customer_statement(self):
        statement = self.svc.customer_statement(self.customer["id"])
        self.assertEqual(statement["by_currency"]["USD"]
                         ["balance_cents"], 1500)
        self.assertEqual(len(statement["jobs"]), 2)
        self.assertEqual(len(statement["invoices"]), 1)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, _, _ = rich_service()

    def test_customers_round_trip(self):
        text = io_csv.export_customers(self.svc)
        fresh = make_service()
        result = io_csv.import_customers(fresh, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"], [])
        self.assertEqual(fresh.list_customers()[0]["email"],
                         "emma@example.com")

    def test_import_duplicate_reporting_and_skip(self):
        text = io_csv.export_customers(self.svc)
        result = io_csv.import_customers(self.svc, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        skipped = io_csv.import_customers(self.svc, text,
                                          skip_duplicates=True)
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["errors"], [])

    def test_services_and_items_round_trip(self):
        fresh = make_service()
        result = io_csv.import_services(
            fresh, io_csv.export_services(self.svc))
        self.assertEqual(result["imported"], 9)
        result = io_csv.import_items(
            fresh, io_csv.export_items(self.svc))
        self.assertEqual(result["imported"], 3)
        soles = [i for i in fresh.list_inventory()
                 if i["sku"] == "SOLE-42"][0]
        self.assertEqual(soles["quantity"], 10)

    def test_expenses_round_trip(self):
        fresh = make_service()
        result = io_csv.import_expenses(
            fresh, io_csv.export_expenses(self.svc))
        self.assertEqual(result["imported"], 1)

    def test_jobs_export(self):
        text = io_csv.export_jobs(self.svc)
        self.assertIn("T-000001", text)
        self.assertIn("ticket_number", text.splitlines()[0])

    def test_formula_injection_escaped(self):
        self.svc.add_customer("=2+2", phone="555-7777")
        text = io_csv.export_customers(self.svc)
        self.assertIn("'=2+2", text)
        fresh = make_service()
        io_csv.import_customers(fresh, text)
        names = [c["name"] for c in
                 fresh.list_customers(include_inactive=True)]
        self.assertIn("=2+2", names)

    def test_bad_csv_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.svc, "")
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.svc, "name,phone\nX,1\n")
        with self.assertRaises(ValidationError):
            io_csv.import_customers(
                self.svc,
                "name,phone,email,address,source,"
                "credit_limit_cents,notes,active,surprise\n"
                "X,555-1,,,,0,,1,z\n")


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, self.job, _ = rich_service()

    def test_backup_restore_round_trip(self):
        text = io_csv.backup(self.svc)
        fresh = make_service()
        result = io_csv.restore(fresh, text)
        self.assertEqual(result["restored"]["jobs"], 2)
        self.assertEqual(fresh.job_detail(self.job["id"])
                         ["total_cents"], 8000)
        self.assertEqual(fresh.list_customers()[0]["name"],
                         "Emma Wilson")

    def test_restore_refuses_to_wipe_without_confirm(self):
        text = io_csv.backup(self.svc)
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, text)
        result = io_csv.restore(self.svc, text, confirm_wipe=True)
        self.assertEqual(result["restored"]["jobs"], 2)

    def test_restore_never_reissues_numbers(self):
        old_backup = io_csv.backup(self.svc)
        later = make_job(self.svc, self.customer["id"])
        self.svc.create_invoice(job_id=later["id"])
        card = self.svc.issue_gift_card(1000)
        io_csv.restore(self.svc, old_backup, confirm_wipe=True)
        fresh_job = make_job(self.svc, self.customer["id"])
        self.assertNotEqual(fresh_job["ticket_number"],
                            later["ticket_number"])
        self.assertGreater(
            int(fresh_job["ticket_number"].split("-")[1]),
            int(later["ticket_number"].split("-")[1]))
        invoice = self.svc.create_invoice(job_id=fresh_job["id"])
        self.assertEqual(invoice["number"], "INV-000003")
        new_card = self.svc.issue_gift_card(500)
        self.assertNotEqual(new_card["code"], card["code"])

    def test_tampered_backup_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][0]["total_cents"] += 1
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_float_money_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["payments"][0]["amount_cents"] = 10.5
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_dangling_reference_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][0]["customer_id"] = 999
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_duplicate_ticket_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["jobs"][1]["ticket_number"] = \
            payload["tables"]["jobs"][0]["ticket_number"]
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_wrong_app_and_bad_json_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), "not json")
        payload = json.loads(io_csv.backup(self.svc))
        payload["app"] = "other-app"
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_gift_ledger_tamper_rejected(self):
        self.svc.issue_gift_card(5000)
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["gift_cards"][0]["balance_cents"] = 9999
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "shop.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_command_count_over_100(self):
        names = command_names()
        self.assertGreaterEqual(len(names), 100)
        self.assertEqual(len(names), len(set(names)))

    def test_demo_and_report_flow(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["seeded"])
        code, out, _ = self.run_cli("demo")
        self.assertFalse(json.loads(out)["seeded"])
        code, out, _ = self.run_cli("report-summary")
        summary = json.loads(out)
        self.assertEqual(summary["jobs_total"], 6)
        code, out, _ = self.run_cli("job-list", "--ready")
        self.assertEqual(len(json.loads(out)), 1)

    def test_full_counter_flow(self):
        self.run_cli("init")
        code, out, _ = self.run_cli(
            "customer-add", "--name", "Emma Wilson",
            "--phone", "555-0201")
        customer_id = json.loads(out)["id"]
        self.run_cli("service-add", "--code", "RESOLE",
                     "--name", "Full resole", "--category",
                     "resole", "--price", "80.00")
        code, out, _ = self.run_cli(
            "job-create", "--customer", str(customer_id),
            "--service", "RESOLE", "--shoe-type", "boots",
            "--brand", "Generic", "--size", "42")
        job = json.loads(out)
        self.assertEqual(job["total_cents"], 8000)
        job_id = str(job["id"])
        code, out, _ = self.run_cli("deposit-collect", "--job",
                                    job_id)
        self.assertEqual(json.loads(out)["amount_cents"], 4000)
        for _ in range(3):
            code, _, err = self.run_cli("job-advance", job_id)
            self.assertEqual(code, 0, err)
        self.run_cli("job-qc", job_id, "--result", "pass")
        code, out, err = self.run_cli("job-pickup", job_id)
        self.assertEqual(code, 1)  # balance still due
        self.run_cli("payment-add", "--job", job_id,
                     "--amount", "40.00", "--method", "card")
        code, out, _ = self.run_cli("job-pickup", job_id)
        self.assertEqual(json.loads(out)["status"], "picked_up")
        code, out, _ = self.run_cli("invoice-create", "--job",
                                    job_id)
        self.assertEqual(json.loads(out)["number"], "INV-000001")

    def test_cli_error_exit_code(self):
        code, _, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)

    def test_cli_export_backup_restore_files(self):
        self.run_cli("demo")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, _, _ = self.run_cli("backup", "--out", backup_path)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(backup_path))
        code, _, err = self.run_cli("restore", backup_path)
        self.assertEqual(code, 1)  # needs --confirm-wipe
        code, out, _ = self.run_cli("restore", backup_path,
                                    "--confirm-wipe")
        self.assertEqual(code, 0)
        csv_path = os.path.join(self.tmp.name, "customers.csv")
        code, _, _ = self.run_cli("export-customers", "--out",
                                  csv_path)
        self.assertEqual(code, 0)
        with open(csv_path, encoding="utf-8") as handle:
            self.assertIn("Emma Wilson", handle.read())

    def test_cli_refuses_to_overwrite_database(self):
        self.run_cli("demo")
        code, _, err = self.run_cli("backup", "--out", self.db)
        self.assertEqual(code, 1)
        self.assertIn("refusing", err)

    def test_seed_demo_refuses_nonempty(self):
        svc = make_service()
        seed_customer(svc)
        with self.assertRaises(Exception):
            seed_demo(svc)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.customer, _, _ = rich_service()

    def test_host_validation(self):
        for good in ("127.0.0.1", "127.0.0.1:8773", "localhost",
                     "localhost:80", "[::1]", "[::1]:8773",
                     "LOCALHOST"):
            with self.subTest(host=good):
                self.assertTrue(_host_is_local(good))
        for bad in ("", "example.com", "127.0.0.1.evil.com",
                    "evil127.0.0.1", "127.0.0.1:99999",
                    "127.0.0.1:abc", "0.0.0.0", "[::2]",
                    "localhost.evil.com", "user@127.0.0.1"):
            with self.subTest(host=bad):
                self.assertFalse(_host_is_local(bad))

    def test_render_escapes_html(self):
        self.svc.add_customer("<script>alert(1)</script>",
                              phone="555-6666")
        page = render_customers(self.svc)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_dashboard_renders(self):
        page = render_dashboard(self.svc)
        self.assertIn("Dashboard", page)
        self.assertIn("Open jobs", page)

    def test_http_server_routes_and_host_guard(self):
        server = make_server(self.svc, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            def get(path, host=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                headers = {"Host": host} if host else {}
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                body = response.read().decode("utf-8")
                conn.close()
                return response.status, body

            self.assertEqual(get("/")[0], 200)
            self.assertEqual(get("/jobs")[0], 200)
            self.assertEqual(get("/customers")[0], 200)
            self.assertEqual(get("/inventory")[0], 200)
            self.assertEqual(get("/reports")[0], 200)
            status, body = get("/health")
            self.assertEqual(status, 200)
            self.assertIn('"ok"', body)
            self.assertEqual(get("/nope")[0], 404)
            self.assertEqual(get("/", host="evil.example.com")[0],
                             403)
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("POST", "/")
            self.assertEqual(conn.getresponse().status, 405)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_non_loopback_bind_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.svc, "0.0.0.0", 0)


if __name__ == "__main__":
    unittest.main()
