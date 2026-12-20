import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from cateringdesk import reports
from cateringdesk.cli import main as cli_main
from cateringdesk.errors import ValidationError
from cateringdesk.io_csv import (
    export_csv, export_snapshot, import_csv, import_snapshot,
)
from cateringdesk.services import CateringService
from cateringdesk.store import Store
from cateringdesk.web import make_server, render_page
from helpers import (
    confirmed_event, future, make_client, make_event, make_package,
    make_service, unique_phone,
)


def complete_past_event(service, days_ago=5, event_type="wedding"):
    client = make_client(service)
    start = future(-days_ago)
    event = service.create_event(
        client["id"], start, start + timedelta(hours=5),
        event_type=event_type, expected_guests=100, guaranteed_guests=80)
    package = make_package(service, price=10000)
    quote = service.create_quote(event["id"], package_id=package["id"])
    service.accept_quote(quote["id"],
                         deposit_cents=quote["deposit_required_cents"])
    service.start_production(event["id"])
    service.complete_event(event["id"])
    return service.get_event(event["id"]), quote


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_dashboard_counts(self):
        confirmed_event(self.svc, days=10)
        make_event(self.svc, days=12)
        data = reports.dashboard(self.svc)
        self.assertEqual(data["events_by_status"]["confirmed"], 1)
        self.assertEqual(data["events_by_status"]["inquiry"], 1)
        self.assertEqual(data["upcoming_confirmed_30d"], 1)
        self.assertGreater(data["unpaid_balance_cents"], 0)

    def test_revenue_by_month_completed_only(self):
        complete_past_event(self.svc, days_ago=5)
        confirmed_event(self.svc, days=10)  # not completed: excluded
        rows = reports.revenue_by_month(self.svc)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["events"], 1)
        self.assertEqual(rows[0]["net_cents"], 1_000_000)
        self.assertEqual(rows[0]["vat_cents"], 180_000)
        self.assertEqual(rows[0]["net_cents"] + rows[0]["vat_cents"],
                         rows[0]["gross_cents"])

    def test_revenue_by_month_include_confirmed(self):
        complete_past_event(self.svc, days_ago=5)
        confirmed_event(self.svc, days=10)
        rows = reports.revenue_by_month(self.svc, include_confirmed=True)
        self.assertEqual(sum(r["events"] for r in rows), 2)

    def test_revenue_by_event_type(self):
        complete_past_event(self.svc, event_type="wedding")
        complete_past_event(self.svc, event_type="corporate")
        rows = reports.revenue_by_event_type(self.svc)
        types = {r["event_type"] for r in rows}
        self.assertEqual(types, {"wedding", "corporate"})
        for row in rows:
            self.assertEqual(row["avg_net_per_event_cents"], 1_000_000)

    def test_upcoming_events(self):
        confirmed_event(self.svc, days=10)
        confirmed_event(self.svc, days=80)
        rows = reports.upcoming_events(self.svc, days=30)
        self.assertEqual(len(rows), 1)
        self.assertIn("balance_cents", rows[0])

    def test_unpaid_balances_and_aging(self):
        event, quote = complete_past_event(self.svc, days_ago=45)
        balances = reports.unpaid_balances(self.svc)
        self.assertEqual(len(balances), 1)
        self.assertEqual(balances[0]["days_since_event"], 45)
        aging = reports.arrears_aging(self.svc)
        self.assertEqual(aging["buckets_cents"]["31-60"],
                         balances[0]["balance_cents"])
        self.assertEqual(aging["total_arrears_cents"],
                         balances[0]["balance_cents"])

    def test_future_balance_not_arrears(self):
        confirmed_event(self.svc, days=20)
        aging = reports.arrears_aging(self.svc)
        self.assertEqual(aging["total_arrears_cents"], 0)
        self.assertGreater(aging["not_yet_due_cents"], 0)

    def test_staff_hours_report(self):
        event, _ = confirmed_event(self.svc, days=10)
        member = self.svc.add_staff("Chef", role="chef",
                                    phone=unique_phone(),
                                    hourly_rate_cents=12000)
        self.svc.assign_staff(event["id"], member["id"])
        rows = reports.staff_hours(self.svc)
        self.assertEqual(rows[0]["hours"], "5.00")
        self.assertEqual(rows[0]["cost_cents"], 60000)

    def test_equipment_utilization_report(self):
        event, _ = confirmed_event(self.svc, days=10)
        tables = self.svc.add_equipment("Table", quantity_total=10,
                                        replacement_cost_cents=1000)
        reservation = self.svc.reserve_equipment(event["id"],
                                                 tables["id"], 5)
        self.svc.update_reservation(reservation["id"], "damaged")
        rows = reports.equipment_utilization(self.svc)
        self.assertEqual(rows[0]["damage_charges_cents"], 5000)
        self.assertEqual(rows[0]["reservations"], 1)

    def test_quote_conversion_with_denominator(self):
        event, _ = confirmed_event(self.svc, days=10)
        other = make_event(self.svc, days=12)
        package = make_package(self.svc)
        quote = self.svc.create_quote(other["id"], package_id=package["id"])
        self.svc.reject_quote(quote["id"])
        conversion = reports.quote_conversion(self.svc)
        self.assertEqual(conversion["accepted"], 1)
        self.assertEqual(conversion["decided"], 2)
        self.assertEqual(conversion["conversion_rate_percent"], "50.0")

    def test_quote_conversion_no_decided(self):
        conversion = reports.quote_conversion(self.svc)
        self.assertIsNone(conversion["conversion_rate_percent"])

    def test_client_statement(self):
        event, quote = confirmed_event(self.svc, days=10)
        statement = reports.client_statement(self.svc, event["client_id"])
        self.assertEqual(statement["total_due_cents"], quote["gross_cents"])
        self.assertEqual(
            statement["total_balance_cents"],
            statement["total_due_cents"] - statement["total_paid_cents"])

    def test_vat_summary(self):
        complete_past_event(self.svc)
        summary = reports.vat_summary(self.svc)
        self.assertEqual(summary["completed_events"], 1)
        self.assertTrue(summary["net_plus_vat_equals_gross"])
        self.assertEqual(summary["vat_cents"], 180_000)


class CsvSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.svc.seed_demo()
        self.store = self.svc.store

    def test_export_csv_header_and_rows(self):
        text = export_csv(self.store, "clients")
        lines = text.strip().splitlines()
        self.assertTrue(lines[0].startswith("id,name,phone"))
        self.assertEqual(len(lines), 3)

    def test_csv_round_trip_into_empty_store(self):
        target = CateringService(Store(":memory:"))
        for table in ("clients", "venues", "menu_items", "menu_packages",
                      "package_items", "ingredients", "recipe_lines",
                      "events", "quotes", "quote_extras", "staff",
                      "staff_assignments", "equipment",
                      "equipment_reservations", "prep_tasks", "payments",
                      "settings"):
            import_csv(target.store, table, export_csv(self.store, table))
        self.assertEqual(target.store.counts(), self.store.counts())

    def test_import_bad_row_is_atomic(self):
        text = export_csv(self.store, "clients")
        bad = text + "99,,050-9999999,,,,,1,2027-01-01\n"
        target = CateringService(Store(":memory:"))
        # Empty name violates NOT NULL only via validation of required
        # text? name column is NOT NULL; empty string is allowed by
        # SQLite, so use a control-character row instead.
        bad = text.replace("Demo Client One", "Bad\x01Name")
        with self.assertRaises(ValidationError):
            import_csv(target.store, "clients", bad)
        self.assertEqual(target.store.counts()["clients"], 0)

    def test_import_wrong_columns_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "clients", "id,name\n1,X\n")

    def test_import_duplicate_header_rejected(self):
        text = export_csv(self.store, "clients")
        header, rest = text.split("\n", 1)
        dup = header + ",name\n" + rest
        with self.assertRaises(ValidationError):
            import_csv(self.store, "clients", dup)

    def test_import_tampered_quote_money_rejected(self):
        text = export_csv(self.store, "quotes")
        lines = text.splitlines()
        header = lines[0].split(",")
        gross_index = header.index("gross_cents")
        cells = lines[1].split(",")
        cells[gross_index] = str(int(cells[gross_index]) + 100)
        tampered = "\n".join([lines[0], ",".join(cells)]) + "\n"
        target = CateringService(Store(":memory:"))
        with self.assertRaises(ValidationError):
            import_csv(target.store, "quotes", tampered)
        self.assertEqual(target.store.counts()["quotes"], 0)

    def test_formula_injection_neutralized_and_round_trips(self):
        svc = make_service()
        client = svc.add_client("=SUM(A1:A2)", phone=unique_phone())
        text = export_csv(svc.store, "clients")
        self.assertIn("'=SUM(A1:A2)", text)
        target = CateringService(Store(":memory:"))
        import_csv(target.store, "clients", text)
        self.assertEqual(target.get_client(client["id"])["name"],
                         "=SUM(A1:A2)")

    def test_snapshot_round_trip(self):
        snapshot = export_snapshot(self.store)
        target = CateringService(Store(":memory:"))
        result = import_snapshot(target.store, snapshot)
        self.assertEqual(target.store.counts(), self.store.counts())
        self.assertEqual(result["rows"]["events"], 2)

    def test_snapshot_replaces_existing_data(self):
        snapshot = export_snapshot(self.store)
        other = make_service()
        make_client(other, "Someone Else")
        import_snapshot(other.store, snapshot)
        names = [c["name"] for c in other.list_clients()]
        self.assertNotIn("Someone Else", names)

    def test_partial_snapshot_rejected(self):
        data = json.loads(export_snapshot(self.store))
        del data["tables"]["payments"]
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(data))

    def test_snapshot_missing_column_rejected(self):
        data = json.loads(export_snapshot(self.store))
        del data["tables"]["clients"][0]["phone"]
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(data))

    def test_snapshot_not_json_rejected(self):
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, "not json {")

    def test_snapshot_dangling_reference_rejected_atomically(self):
        data = json.loads(export_snapshot(self.store))
        data["tables"]["events"][0]["client_id"] = 99999
        before = self.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(data))
        self.assertEqual(self.store.counts(), before)


class CliTests(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(self.db_path)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", self.db_path, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_demo_dashboard_and_reports(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("confirmed_event_id: 1", out)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("upcoming_confirmed_30d: 1", out)
        code, out, _ = self.run_cli("report", "quote-conversion")
        self.assertEqual(code, 0)
        self.assertIn("accepted: 1", out)
        code, out, _ = self.run_cli("shopping-list")
        self.assertEqual(code, 0)
        self.assertIn("Chicken breast", out)

    def test_full_cli_flow(self):
        code, out, _ = self.run_cli(
            "add-client", "--name", "CLI Client", "--phone", "050-1111111")
        self.assertEqual(code, 0)
        start = (date.today() + timedelta(days=20)).isoformat()
        code, out, _ = self.run_cli(
            "add-event", "--client-id", "1", "--start", f"{start} 18:00",
            "--end", f"{start} 23:00", "--expected-guests", "100",
            "--guaranteed-guests", "80", "--event-type", "wedding")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli(
            "create-quote", "1", "--per-guest-cents", "12000",
            "--extra", "transport:Truck:1:90000")
        self.assertEqual(code, 0)
        self.assertIn("gross_cents", out)
        # Deposit gate: accepting without deposit fails cleanly.
        code, _out, err = self.run_cli("accept-quote", "1")
        self.assertEqual(code, 1)
        self.assertIn("Deposit gate", err)
        code, out, _ = self.run_cli("show-quote", "1")
        deposit = [line for line in out.splitlines()
                   if "deposit_required_cents" in line][0]
        amount = int(deposit.rsplit("(", 1)[1].rstrip(")"))
        code, out, _ = self.run_cli(
            "accept-quote", "1", "--deposit-cents", str(amount))
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("event-balance", "1")
        self.assertEqual(code, 0)
        self.assertIn("balance_cents", out)

    def test_cli_error_exit_code(self):
        code, _out, err = self.run_cli("show-event", "9999")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)

    def test_cli_export_import_snapshot_files(self):
        self.run_cli("demo")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "snap.json")
            code, _out, _ = self.run_cli("export-snapshot", "--out", path)
            self.assertEqual(code, 0)
            self.assertTrue(os.path.getsize(path) > 100)
            code, out, _ = self.run_cli("export-csv", "clients")
            self.assertEqual(code, 0)
            self.assertIn("Demo Client One", out)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.svc.seed_demo()

    def test_render_all_pages(self):
        for path in ("/", "/events", "/clients", "/quotes", "/arrears",
                     "/equipment", "/staff"):
            status, body = render_page(self.svc, path)
            self.assertEqual(status, 200, path)
            self.assertIn(b"CateringDesk Pro", body)

    def test_render_unknown_page_404(self):
        status, _body = render_page(self.svc, "/nope")
        self.assertEqual(status, 404)

    def test_html_escaping(self):
        svc = make_service()
        svc.add_client("<script>alert(1)</script>", phone=unique_phone())
        _status, body = render_page(svc, "/clients")
        self.assertNotIn(b"<script>alert(1)</script>", body)
        self.assertIn(b"&lt;script&gt;", body)

    def test_http_token_auth_and_cookie(self):
        server = make_server(self.svc, host="127.0.0.1", port=0,
                             token="test-token-123456")
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/",
                                       timeout=5)
            self.assertEqual(ctx.exception.code, 401)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/?token=test-token-123456",
                    timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("no-store",
                              response.headers["Cache-Control"])
                self.assertIn(b"Dashboard", response.read())
        finally:
            server.shutdown()
            server.server_close()

    def test_short_token_non_loopback_rejected(self):
        with self.assertRaises(ValidationError):
            make_server(self.svc, host="0.0.0.0", port=0, token="short")


class DemoSeedTests(unittest.TestCase):
    def test_seed_demo_contents(self):
        svc = make_service()
        result = svc.seed_demo()
        self.assertEqual(result["events"], 2)
        event = svc.get_event(result["confirmed_event_id"])
        self.assertEqual(event["status"], "confirmed")
        balance = svc.event_balance(event["id"])
        self.assertGreater(balance["paid_cents"], 0)
        self.assertEqual(len(svc.list_prep_tasks(event["id"])), 9)

    def test_seed_demo_twice_rejected(self):
        svc = make_service()
        svc.seed_demo()
        with self.assertRaises(Exception):
            svc.seed_demo()


if __name__ == "__main__":
    unittest.main()
