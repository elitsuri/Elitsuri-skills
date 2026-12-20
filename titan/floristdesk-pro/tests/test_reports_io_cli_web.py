import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from helpers import (future, make_arrangement, make_corporate,
                     make_customer, make_order, make_service, make_slot,
                     make_staff, make_variety, make_zone)
from floristdesk import reports
from floristdesk.cli import main, seed_demo
from floristdesk.errors import FloristError, ValidationError
from floristdesk.io_csv import (export_csv, export_snapshot,
                                export_snapshot_json, import_csv,
                                import_snapshot)
from floristdesk.services import FloristService
from floristdesk.store import Store
from floristdesk.web import handle_post, make_server, render_page, \
    validate_host, validate_token

TODAY = date.today()


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_sales_report(self):
        arrangement = make_arrangement(self.s, price=11800)
        self.s.create_sale([{"arrangement_id": arrangement["id"],
                             "qty": 1}], sold_on=TODAY)
        report = reports.sales_report(self.s, since=TODAY, until=TODAY)
        self.assertEqual(report["gross_cents"], 11800)
        self.assertEqual(report["net_cents"], 10000)
        self.assertEqual(report["sales_count"], 1)

    def test_sales_report_counts_delivered_orders(self):
        order = make_order(self.s, days=0,
                           arrangement=make_arrangement(self.s, price=10000))
        for status in ("confirmed", "in_production", "ready", "picked_up"):
            self.s.transition_order(order["id"], status)
        report = reports.sales_report(self.s, since=TODAY, until=TODAY)
        self.assertEqual(report["orders_count"], 1)
        self.assertEqual(report["gross_cents"], 10000)

    def test_sales_report_bad_period(self):
        with self.assertRaises(ValidationError):
            reports.sales_report(self.s, since=TODAY,
                                 until=TODAY - timedelta(days=1))

    def test_daily_report(self):
        report = reports.daily_report(self.s, on=TODAY)
        self.assertEqual(report["date"], TODAY.isoformat())
        self.assertIn("alerts", report)

    def test_waste_report_percent(self):
        variety = make_variety(self.s, stock=200, cost=100)
        self.s.record_waste(variety["id"], 20, reason="wilted",
                            recorded_on=TODAY)
        report = reports.waste_report(self.s, since=TODAY, until=TODAY)
        self.assertEqual(report["wasted_stems"], 20)
        self.assertEqual(report["received_stems"], 200)
        self.assertEqual(report["waste_percent_x100"], 1000)
        self.assertEqual(report["by_reason"][0]["reason"], "wilted")

    def test_expiry_risk_report(self):
        variety = make_variety(self.s, stock=0, cost=200)
        self.s.receive_batch(variety["id"], 10, received_on=TODAY,
                             shelf_life_days=1, unit_cost_cents=200)
        self.s.receive_batch(variety["id"], 10, received_on=TODAY,
                             shelf_life_days=30, unit_cost_cents=200)
        report = reports.expiry_risk_report(self.s, within_days=2)
        self.assertEqual(report["stems_at_risk"], 10)
        self.assertEqual(report["value_at_risk_cents"], 2000)

    def test_delivery_load_report(self):
        zone = make_zone(self.s)
        slot = make_slot(self.s, days=0, capacity=5)
        driver = make_staff(self.s, role="driver")
        order = make_order(self.s, days=0, fulfillment="delivery",
                           delivery_zone_id=zone["id"],
                           delivery_slot_id=slot["id"],
                           recipient_address="1 Main St",
                           driver_id=driver["id"])
        self.s.transition_order(order["id"], "confirmed")
        report = reports.delivery_load_report(self.s, on=TODAY)
        self.assertEqual(report["total_booked"], 1)
        self.assertEqual(report["by_driver"][0]["deliveries"], 1)
        self.assertEqual(report["unassigned"], 0)

    def test_production_sheet_needs(self):
        arrangement = make_arrangement(self.s, stems=12, stock=100)
        order = make_order(self.s, days=0, arrangement=arrangement, qty=2)
        self.s.transition_order(order["id"], "confirmed")
        sheet = reports.production_sheet(self.s, on=TODAY)
        self.assertEqual(sheet["stem_needs"][0]["needed_stems"], 24)
        self.assertFalse(sheet["has_shortfall"])

    def test_top_arrangements(self):
        arrangement = make_arrangement(self.s, price=10000)
        self.s.create_sale([{"arrangement_id": arrangement["id"],
                             "qty": 3}], sold_on=TODAY)
        top = reports.top_arrangements(self.s, since=TODAY, until=TODAY)
        self.assertEqual(top[0]["qty"], 3)

    def test_arrears_aging_report(self):
        corp = make_corporate(self.s)
        self.s.create_invoice(corp["id"], [{
            "description": "A", "qty": 1, "unit_price_cents": 10000}],
            issued_on=TODAY - timedelta(days=40),
            due_on=TODAY - timedelta(days=10))
        report = reports.arrears_aging_report(self.s, on=TODAY)
        self.assertEqual(report["total_balance_cents"], 10000)
        bucket = [b for b in report["buckets"] if b["bucket"] == "1_30"][0]
        self.assertEqual(bucket["balance_cents"], 10000)

    def test_subscription_due_report(self):
        customer = make_customer(self.s)
        arrangement = make_arrangement(self.s)
        self.s.add_subscription(customer["id"], arrangement["id"],
                                fulfillment="pickup", start_on=TODAY)
        report = reports.subscription_due_report(self.s, on=TODAY)
        self.assertEqual(report["due_count"], 1)

    def test_staff_hours_report(self):
        florist = make_staff(self.s, role="florist",
                             hourly_rate_cents=5000)
        self.s.add_shift(florist["id"], future(0, hour=8),
                         future(0, hour=16))
        report = reports.staff_hours_report(self.s, since=TODAY,
                                            until=TODAY)
        self.assertEqual(report["total_labor_cost_cents"], 40000)

    def test_dashboard_shape(self):
        data = reports.dashboard(self.s, on=TODAY)
        for key in ("today", "production", "delivery_load", "low_stock",
                    "arrears_total_cents", "subscriptions_due"):
            self.assertIn(key, data)


class CsvSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_demo(self.s)

    def test_export_csv_customers(self):
        text = export_csv(self.s.store, "customers")
        self.assertIn("Demo Customer", text)
        self.assertTrue(text.startswith("id,name,kind"))

    def test_csv_round_trip(self):
        text = export_csv(self.s.store, "varieties")
        other = FloristService(Store(":memory:"))
        import_csv(other.store, "suppliers",
                   export_csv(self.s.store, "suppliers"))
        result = import_csv(other.store, "varieties", text)
        self.assertEqual(result["imported"], 3)
        self.assertEqual(len(other.list_varieties()), 3)

    def test_csv_import_unknown_column(self):
        with self.assertRaises(ValidationError):
            import_csv(self.s.store, "customers", "id,nope\n1,x\n")

    def test_csv_import_bad_int_atomic(self):
        before = len(self.s.list_customers())
        with self.assertRaises(FloristError):
            import_csv(self.s.store, "customers",
                       "name,kind,credit_limit_cents\nX,retail,abc\n")
        self.assertEqual(len(self.s.list_customers()), before)

    def test_csv_import_fk_violation_atomic(self):
        with self.assertRaises(FloristError):
            import_csv(self.s.store, "occasions",
                       "customer_id,kind,month,day\n9999,birthday,1,1\n")

    def test_csv_replace(self):
        text = export_csv(self.s.store, "delivery_zones")
        other = FloristService(Store(":memory:"))
        import_csv(other.store, "delivery_zones", text)
        result = import_csv(other.store, "delivery_zones", text,
                            replace=True)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(other.list_delivery_zones()), 1)

    def test_snapshot_round_trip(self):
        payload = export_snapshot_json(self.s.store)
        other = FloristService(Store(":memory:"))
        result = import_snapshot(other.store, payload)
        self.assertGreater(result["total_rows"], 0)
        self.assertEqual(len(other.list_customers()), 2)
        self.assertEqual(len(other.list_orders()), 1)

    def test_snapshot_replace_existing(self):
        payload = export_snapshot(self.s.store)
        import_snapshot(self.s.store, payload)
        self.assertEqual(len(self.s.list_customers()), 2)

    def test_snapshot_bad_format(self):
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, {"format": "nope", "tables": {}})

    def test_snapshot_bad_json(self):
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, "{not json")

    def test_snapshot_unknown_table(self):
        payload = export_snapshot(self.s.store)
        payload["tables"]["evil"] = []
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)

    def test_snapshot_fk_violation_atomic(self):
        payload = export_snapshot(self.s.store)
        payload["tables"]["occasions"][0]["customer_id"] = 9999
        with self.assertRaises(FloristError):
            import_snapshot(self.s.store, payload)
        self.assertEqual(len(self.s.list_customers()), 2)

    def test_snapshot_bool_rejected(self):
        payload = export_snapshot(self.s.store)
        payload["tables"]["customers"][0]["active"] = True
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)


class CliTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        handle, self.db = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        os.unlink(self.db)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)

    def test_help_exits_zero(self):
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_seed_demo_and_dashboard_json(self):
        code, _out, _err = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        code, out, _err = self.run_cli("--json", "dashboard")
        self.assertEqual(code, 0)
        self.assertIn('"date"', out)

    def test_seed_demo_refuses_nonempty(self):
        self.run_cli("seed-demo")
        code, _out, err = self.run_cli("seed-demo")
        self.assertEqual(code, 1)
        self.assertIn("empty", err)

    def test_end_to_end_flow(self):
        steps = [
            ("supplier-add", "Market"),
            ("variety-add", "Rose", "--color", "red",
             "--stem-cost-cents", "300", "--supplier-id", "1"),
            ("batch-receive", "1", "200"),
            ("arrangement-add", "Bouquet", "--price-cents", "20000"),
            ("recipe-set", "1", "1", "12"),
            ("customer-add", "Customer A", "--phone", "050-1234567"),
            ("zone-add", "Center", "--fee-cents", "3000"),
            ("order-create", "1", "--line", "1:1",
             "--scheduled-at", f"{(TODAY + timedelta(days=2)).isoformat()} 10:00",
             "--fulfillment", "delivery", "--delivery-zone-id", "1",
             "--recipient-address", "1 Main St",
             "--card-message", "Happy birthday"),
            ("order-transition", "1", "confirmed"),
            ("order-transition", "1", "in_production"),
            ("order-transition", "1", "ready"),
            ("staff-add", "Driver A", "--role", "driver"),
            ("order-assign-driver", "1", "1"),
            ("order-transition", "1", "out_for_delivery"),
            ("order-transition", "1", "delivered"),
            ("order-pay", "1", "23000"),
            ("report", "sales", "--since", TODAY.isoformat(),
             "--until", (TODAY + timedelta(days=3)).isoformat()),
            ("stock-alerts",),
            ("arrangement-list",),
        ]
        for argv in steps:
            code, _out, err = self.run_cli(*argv)
            self.assertEqual(code, 0, f"{argv} failed: {err}")

    def test_cli_error_returns_one(self):
        code, _out, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_backup_restore_cli(self):
        self.run_cli("seed-demo")
        backup = self.db + ".json"
        try:
            code, _out, err = self.run_cli("backup", "--out", backup)
            self.assertEqual(code, 0, err)
            code, _out, err = self.run_cli("restore", backup)
            self.assertEqual(code, 0, err)
        finally:
            if os.path.exists(backup):
                os.unlink(backup)

    def test_export_import_csv_cli(self):
        self.run_cli("seed-demo")
        path = self.db + ".csv"
        try:
            code, _out, err = self.run_cli("export-csv", "customers",
                                           "--out", path)
            self.assertEqual(code, 0, err)
            with open(path, encoding="utf-8") as handle:
                self.assertIn("Demo Customer", handle.read())
        finally:
            if os.path.exists(path):
                os.unlink(path)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_demo(self.s)

    def test_all_pages_render(self):
        for path in ("/", "/production", "/inventory", "/arrangements",
                     "/orders", "/deliveries", "/arrears",
                     "/subscriptions", "/occasions", "/customers"):
            status, body = render_page(self.s, path)
            self.assertEqual(status, 200, path)
            self.assertIn(b"FloristDesk Pro", body)

    def test_unknown_page_404(self):
        status, _body = render_page(self.s, "/nope")
        self.assertEqual(status, 404)

    def test_html_escaped(self):
        self.s.add_customer("<script>alert(1)</script>",
                            phone="050-9999999")
        _status, body = render_page(self.s, "/customers")
        self.assertNotIn(b"<script>alert(1)</script>", body)
        self.assertIn(b"&lt;script&gt;", body)

    def test_post_add_customer(self):
        status, target = handle_post(self.s, "/customers/add", {
            "name": ["Web Customer"], "kind": ["retail"],
            "phone": ["050-8888888"], "email": [""],
            "credit_limit_cents": ["0"]})
        self.assertEqual((status, target), (303, "/customers"))
        names = [c["name"] for c in self.s.list_customers()]
        self.assertIn("Web Customer", names)

    def test_post_add_variety_and_waste(self):
        status, _ = handle_post(self.s, "/varieties/add", {
            "name": ["Daisy"], "color": ["white"],
            "stem_cost_cents": ["100"], "default_shelf_life_days": ["5"],
            "low_stock_stems": ["10"]})
        self.assertEqual(status, 303)
        variety = [v for v in self.s.list_varieties()
                   if v["name"] == "Daisy"][0]
        self.s.receive_batch(variety["id"], 20)
        status, _ = handle_post(self.s, "/waste/add", {
            "variety_id": [str(variety["id"])], "stems": ["5"],
            "reason": ["wilted"]})
        self.assertEqual(status, 303)
        self.assertEqual(self.s.stock_stems(variety["id"]), 15)

    def test_post_order_transition(self):
        order = self.s.list_orders()[0]
        status, _ = handle_post(self.s, "/orders/transition", {
            "order_id": [str(order["id"])], "status": ["in_production"]})
        self.assertEqual(status, 303)
        self.assertEqual(self.s.get_order(order["id"])["status"],
                         "in_production")

    def test_token_validation(self):
        self.assertEqual(validate_token("a" * 16), "a" * 16)
        with self.assertRaises(ValidationError):
            validate_token("short")
        with self.assertRaises(ValidationError):
            validate_token("has spaces in it ok!!")

    def test_host_validation(self):
        self.assertEqual(validate_host("127.0.0.1"), "127.0.0.1")
        with self.assertRaises(ValidationError):
            validate_host("")
        with self.assertRaises(ValidationError):
            validate_host("example.com")

    def test_server_requires_token(self):
        import http.client
        server = make_server(self.s, host="127.0.0.1", port=0,
                             token="test-token-123456")
        port = server.server_address[1]
        import threading
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/")
            self.assertEqual(conn.getresponse().status, 401)
            conn.request("GET", "/?token=test-token-123456")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn(b"FloristDesk", response.read())
            conn.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
