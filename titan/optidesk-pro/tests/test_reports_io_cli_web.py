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

from optidesk import reports
from optidesk.cli import main as cli_main
from optidesk.errors import ConflictError, ValidationError
from optidesk.io_csv import (
    export_csv,
    export_snapshot,
    import_csv,
    import_snapshot,
)
from optidesk.services import OptiService
from optidesk.store import TABLES, Store
from optidesk.web import make_server


class ReportsTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)
        self.svc.seed_demo()

    def tearDown(self):
        self.store.close()

    def test_dashboard_shape(self):
        data = reports.dashboard(self.store)
        self.assertEqual(data["active_customers"], 4)
        self.assertEqual(data["orders_ready"], 0)
        self.assertGreaterEqual(data["orders_in_pipeline"], 2)

    def test_sales_recognized_on_delivery(self):
        data = reports.sales(self.store)
        self.assertEqual(data["orders_delivered"], 1)
        self.assertEqual(data["net_agorot"] + data["vat_agorot"],
                         data["gross_agorot"])
        self.assertGreater(data["cash_collected_agorot"],
                           data["gross_agorot"])  # deposit on open order

    def test_sales_period_filter(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        data = reports.sales(self.store, date_to=yesterday)
        self.assertEqual(data["orders_delivered"], 0)

    def test_sales_by_month(self):
        rows = reports.sales_by_month(self.store)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["orders_delivered"], 1)

    def test_best_selling_frames(self):
        rows = reports.best_selling_frames(self.store)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["orders"] == 1 for r in rows))

    def test_order_pipeline(self):
        data = reports.order_pipeline(self.store)
        self.assertEqual(data["counts_by_status"]["delivered"], 1)
        self.assertEqual(data["counts_by_status"]["sent_to_lab"], 1)
        self.assertEqual(data["open_orders"], 2)
        self.assertGreater(data["open_balance_agorot"], 0)

    def test_arrears_aging_buckets(self):
        store = Store(":memory:")
        svc = OptiService(store)
        customer = svc.add_customer("Alice Example")
        frame = svc.add_frame("B", "M", 11800, stock_qty=5)
        today = date.today()
        for days_ago in (10, 45, 75, 120):
            svc.create_order(
                customer, frame_id=frame, lens_qty=0,
                due_on=(today - timedelta(days=days_ago)).isoformat())
        # Not yet due: excluded.
        svc.create_order(
            customer, frame_id=frame, lens_qty=0,
            due_on=(today + timedelta(days=10)).isoformat())
        data = reports.arrears(store)
        self.assertEqual(data["total_agorot"], 4 * 11800)
        for bucket in ("0_30", "31_60", "61_90", "over_90"):
            self.assertEqual(data["buckets_agorot"][bucket], 11800)
        store.close()

    def test_low_stock_and_inventory(self):
        rows = reports.low_stock(self.store)
        self.assertTrue(rows)
        self.assertTrue(all(r["shortfall"] >= 1 for r in rows))
        inv = reports.inventory_value(self.store)
        self.assertEqual(inv["frame_models"], 3)
        self.assertGreater(inv["retail_agorot"], inv["cost_agorot"])

    def test_lab_overdue(self):
        rows = reports.lab_overdue(
            self.store, today=date.today() + timedelta(days=30))
        self.assertEqual(len(rows), 1)  # one received, one still out
        self.assertGreater(rows[0]["days_overdue"], 0)

    def test_appointment_outcomes_denominator(self):
        data = reports.appointment_outcomes(self.store)
        self.assertEqual(data["denominator"],
                         data["completed"] + data["no_show"])
        self.assertIsNone(data["no_show_rate_pct"])

    def test_warranty_summary(self):
        data = reports.warranty_summary(self.store)
        self.assertEqual(data["warranties_total"], 1)
        self.assertEqual(data["frame_warranties_active"], 1)
        self.assertEqual(data["claims_by_status"]["open"], 0)

    def test_customer_statement(self):
        data = reports.customer_statement(self.store, 1)
        self.assertEqual(data["balance_agorot"], 0)
        self.assertIsNotNone(data["latest_prescription"])

    def test_recall_report(self):
        rows = reports.recall_list(self.store, within_days=60)
        self.assertEqual(len(rows), 1)

    def test_seed_demo_twice_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.seed_demo()


class CsvSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)
        self.svc.seed_demo()

    def tearDown(self):
        self.store.close()

    def test_csv_round_trip_all_tables(self):
        other = Store(":memory:")
        for table in TABLES:
            count = import_csv(other, table, export_csv(self.store, table))
            self.assertEqual(count, self.store.counts()[table], table)
        self.assertEqual(other.counts(), self.store.counts())
        other.close()

    def test_snapshot_round_trip(self):
        other = Store(":memory:")
        counts = import_snapshot(other, export_snapshot(self.store))
        self.assertEqual(counts, self.store.counts())
        other.close()

    def test_snapshot_replaces_existing(self):
        other = Store(":memory:")
        OptiService(other).add_customer("Extra Person")
        import_snapshot(other, export_snapshot(self.store))
        self.assertEqual(other.counts(), self.store.counts())
        other.close()

    def test_partial_snapshot_rejected_and_unchanged(self):
        payload = json.loads(export_snapshot(self.store))
        del payload["tables"]["orders"]
        before = self.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(payload))
        self.assertEqual(self.store.counts(), before)

    def test_snapshot_wrong_format_rejected(self):
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, '{"format": "other"}')
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, "not json")

    def test_snapshot_bad_row_rejected_atomically(self):
        payload = json.loads(export_snapshot(self.store))
        payload["tables"]["orders"][0]["gross_agorot"] += 1
        before = self.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(payload))
        self.assertEqual(self.store.counts(), before)

    def test_snapshot_prescription_axis_rule(self):
        payload = json.loads(export_snapshot(self.store))
        rx = payload["tables"]["prescriptions"][0]
        rx["r_axis"] = None  # cyl is non-zero: axis required
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(payload))

    def test_csv_formula_injection_neutralized_and_round_trips(self):
        store = Store(":memory:")
        svc = OptiService(store)
        svc.add_customer("=SUM(A1:A2)")
        svc.add_customer("'=literal")
        svc.add_customer("-5")
        text = export_csv(store, "customers")
        self.assertIn("'=SUM(A1:A2)", text)
        self.assertIn("''=literal", text)
        other = Store(":memory:")
        import_csv(other, "customers", text)
        names = [r["name"] for r in OptiService(other).list_customers()]
        self.assertIn("=SUM(A1:A2)", names)
        self.assertIn("'=literal", names)
        self.assertIn("-5", names)
        store.close()
        other.close()

    def test_csv_bad_header_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "customers", "id,unknown\n1,x\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "customers", "id,id\n1,2\n")

    def test_csv_missing_required_column(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "prescriptions",
                       "id,customer_id\n1,1\n")

    def test_csv_import_all_or_nothing(self):
        other = Store(":memory:")
        text = ("id,name,phone,email,birth_year,address,notes,active,"
                "created_at\n"
                "1,Good,,,,,,1,2026-01-01 00:00:00\n"
                "2,,,,,,,1,2026-01-01 00:00:00\n")
        with self.assertRaises(ValidationError):
            import_csv(other, "customers", text)
        self.assertEqual(other.counts()["customers"], 0)
        other.close()

    def test_csv_unknown_table(self):
        with self.assertRaises(ValidationError):
            export_csv(self.store, "secrets")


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

    def test_demo_dashboard_reports(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("Demo data seeded", out)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("active_customers", out)
        for name in ("sales", "pipeline", "arrears", "recall",
                     "low-stock", "inventory", "lab-overdue",
                     "appointments", "warranties", "best-frames",
                     "sales-by-month"):
            code, _out, err = self.run_cli("report", name)
            self.assertEqual(code, 0, f"{name}: {err}")

    def test_full_order_flow_via_cli(self):
        self.assertEqual(self.run_cli(
            "add-customer", "--name", "Alice Example")[0], 0)
        code, out, _ = self.run_cli(
            "add-prescription", "--customer-id", "1", "--r-sph", "-2.50",
            "--r-cyl", "-0.75", "--r-axis", "180", "--l-sph", "-2.75",
            "--pd-mm", "63.5")
        self.assertEqual(code, 0, out)
        self.run_cli("add-frame", "--brand", "Brand", "--model", "Model",
                     "--price-agorot", "54900", "--stock-qty", "2")
        self.run_cli("add-lens", "--name", "Single 1.60",
                     "--price-agorot", "39900")
        code, out, err = self.run_cli(
            "create-order", "--customer-id", "1", "--prescription-id", "1",
            "--frame-id", "1", "--lens-id", "1",
            "--deposit-agorot", "50000")
        self.assertEqual(code, 0, err)
        self.assertIn("gross_agorot", out)
        for status in ("sent_to_lab", "in_production", "ready",
                       "delivered"):
            code, _out, err = self.run_cli(
                "order-status", "--order-id", "1", "--status", status)
            self.assertEqual(code, 0, err)
        code, out, _ = self.run_cli("show-warranty", "--order-id", "1")
        self.assertEqual(code, 0)
        self.assertIn("frame_months", out)

    def test_cli_error_returns_1(self):
        code, _out, err = self.run_cli(
            "add-prescription", "--customer-id", "99", "--r-sph", "-2.30",
            "--l-sph", "0")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)

    def test_cli_illegal_transition_returns_1(self):
        self.run_cli("demo")
        code, _out, err = self.run_cli(
            "order-status", "--order-id", "3", "--status", "delivered")
        self.assertEqual(code, 1)
        self.assertIn("cannot move", err)

    def test_cli_export_import_snapshot(self):
        self.run_cli("demo")
        snap = os.path.join(self.tmp.name, "snap.json")
        code, _out, _ = self.run_cli("export-snapshot", "--out", snap)
        self.assertEqual(code, 0)
        other_db = os.path.join(self.tmp.name, "other.db")
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["--db", other_db, "import-snapshot",
                             "--file", snap])
        self.assertEqual(code, 0)
        self.assertIn("Snapshot imported", out.getvalue())


class WebTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        OptiService(self.store).seed_demo()
        self.server = make_server(self.store, port=0,
                                  token="test-token-123456")
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def fetch(self, path):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8"), \
                    response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), exc.headers

    def test_requires_token(self):
        status, _body, _headers = self.fetch("/")
        self.assertEqual(status, 401)

    def test_dashboard_with_token(self):
        status, body, headers = self.fetch("/?token=test-token-123456")
        self.assertEqual(status, 200)
        self.assertIn("OptiDesk Pro", body)
        self.assertIn("Orders in pipeline", body)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_pages_render(self):
        for path in ("/customers", "/orders", "/appointments",
                     "/recalls", "/low-stock", "/arrears"):
            status, body, _ = self.fetch(f"{path}?token=test-token-123456")
            self.assertEqual(status, 200, path)
            self.assertIn("OptiDesk Pro", body)

    def test_unknown_page_404(self):
        status, _body, _ = self.fetch("/nope?token=test-token-123456")
        self.assertEqual(status, 404)

    def test_post_is_405(self):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/?token=test-token-123456",
            data=b"x=1", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(ctx.exception.code, 405)

    def test_non_loopback_short_token_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.store, host="0.0.0.0", port=0, token="short")

    def test_bad_port_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.store, port=70000, token="test-token-123456")


if __name__ == "__main__":
    unittest.main()
