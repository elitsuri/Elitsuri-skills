"""Reports, CSV/snapshot round-trips, CLI and web dashboard."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from helpers import (
    confirmed_cake_order,
    future,
    make_customer,
    make_product,
    make_service,
    produce,
)

from bakerydesk import reports
from bakerydesk.cli import main as cli_main
from bakerydesk.errors import ConflictError, ValidationError
from bakerydesk.io_csv import (
    export_csv,
    export_snapshot,
    import_csv,
    import_snapshot,
)
from bakerydesk.services import BakeryService
from bakerydesk.store import TABLES, Store
from bakerydesk.web import fmt_cents, make_server, render_page


def seeded_service():
    service = make_service()
    service.seed_demo()
    return service


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=2000, yield_qty=10)
        produce(self.service, self.product, batches=2)

    def test_dashboard_counts(self):
        self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 5}])
        data = reports.dashboard(self.service)
        self.assertEqual(data["sales_today_count"], 1)
        self.assertEqual(data["sales_today_gross_cents"], 10000)
        self.assertEqual(data["finished_stock_qty"], 15)

    def test_daily_production_sheet(self):
        product = make_product(self.service)
        start = future(0, hour=4)
        # Plan for today (may already be past; planning allows it).
        self.service.create_production_order(
            product["id"], 1, start, start + timedelta(hours=2))
        sheet = reports.daily_production_sheet(self.service)
        self.assertEqual(len(sheet["production_orders"]), 1)
        self.assertEqual(sheet["total_qty_planned"], 10)
        self.assertEqual(len(sheet["ingredient_requirements"]), 1)

    def test_waste_report(self):
        self.service.record_waste(self.product["id"], 2, kind="unsold")
        report = reports.waste_report(self.service)
        self.assertEqual(report["total_wasted_qty"], 2)
        self.assertEqual(report["total_produced_qty"], 20)
        self.assertEqual(report["waste_percent_x100"], 1000)
        self.assertEqual(report["by_kind"][0]["kind"], "unsold")

    def test_best_sellers(self):
        other = make_product(self.service, price=1000, yield_qty=10)
        produce(self.service, other, batches=1, days=2)
        self.service.create_sale([
            {"product_id": self.product["id"], "qty": 3},
            {"product_id": other["id"], "qty": 7}])
        rows = reports.best_sellers(self.service)
        self.assertEqual(rows[0]["product_id"], other["id"])
        self.assertEqual(rows[0]["qty_sold"], 7)

    def test_revenue_vat_split(self):
        cafe = make_customer(self.service, kind="wholesale", tier="gold")
        self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 5}])
        self.service.create_invoice(
            cafe["id"], [{"product_id": self.product["id"], "qty": 5}])
        confirmed_cake_order(self.service, days=0)
        split = reports.revenue_vat_split(self.service)
        total = split["total"]
        self.assertEqual(total["net_cents"] + total["vat_cents"],
                         total["gross_cents"])
        self.assertEqual(split["sales"]["gross_cents"], 10000)
        self.assertEqual(split["invoices"]["gross_cents"], 8000)
        self.assertEqual(split["cake_orders"]["count"], 1)

    def test_revenue_excludes_inquiry_cakes(self):
        from helpers import make_cake_order
        make_cake_order(self.service, days=0)
        split = reports.revenue_vat_split(self.service)
        self.assertEqual(split["cake_orders"]["count"], 0)

    def test_revenue_by_month(self):
        self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 1}],
            sold_on="2027-03-15")
        rows = reports.revenue_by_month(self.service)
        self.assertEqual(rows[0]["month"], "2027-03")
        self.assertEqual(rows[0]["gross_cents"], 2000)

    def test_food_cost_report_over_target(self):
        pricey = make_product(self.service, price=1180, yield_qty=10,
                              qty_per_batch=12)
        rows = reports.food_cost_report(self.service, target_percent=30)
        row = [r for r in rows if r["product_id"] == pricey["id"]][0]
        self.assertTrue(row["over_target"])

    def test_customer_statement(self):
        cafe = make_customer(self.service, kind="wholesale", tier="gold")
        invoice = self.service.create_invoice(
            cafe["id"], [{"product_id": self.product["id"], "qty": 5}])
        self.service.record_invoice_payment(invoice["id"], 3000)
        statement = reports.customer_statement(self.service, cafe["id"])
        self.assertEqual(statement["total_paid_cents"], 3000)
        self.assertEqual(statement["outstanding_cents"], 5000)

    def test_expiry_report_finished(self):
        report = reports.expiry_report(self.service, within_days=365)
        self.assertEqual(report["finished_qty_at_risk"], 20)

    def test_upcoming_cake_orders(self):
        confirmed_cake_order(self.service, days=3)
        rows = reports.upcoming_cake_orders(self.service, days=7)
        self.assertEqual(len(rows), 1)
        rows = reports.upcoming_cake_orders(self.service, days=1)
        self.assertEqual(len(rows), 0)


class SnapshotCsvTests(unittest.TestCase):
    def test_snapshot_round_trip(self):
        service = seeded_service()
        snapshot = export_snapshot(service.store)
        other = BakeryService(Store(":memory:"))
        result = import_snapshot(other.store, snapshot)
        self.assertEqual(result["imported_tables"], len(TABLES))
        self.assertEqual(other.store.counts(), service.store.counts())
        self.assertEqual(len(other.list_products()), 3)

    def test_snapshot_replaces_existing(self):
        service = seeded_service()
        snapshot = export_snapshot(service.store)
        other = make_service()
        make_product(other)
        import_snapshot(other.store, snapshot)
        self.assertEqual(len(other.list_products()), 3)

    def test_snapshot_invalid_json(self):
        service = make_service()
        with self.assertRaises(ValidationError):
            import_snapshot(service.store, "{not json")

    def test_snapshot_wrong_format(self):
        service = make_service()
        with self.assertRaises(ValidationError):
            import_snapshot(service.store,
                            json.dumps({"format": "other", "version": 1,
                                        "tables": {}}))

    def test_snapshot_missing_table_rejected(self):
        service = seeded_service()
        data = json.loads(export_snapshot(service.store))
        del data["tables"]["payments"]
        with self.assertRaises(ValidationError):
            import_snapshot(make_service().store, json.dumps(data))

    def test_snapshot_tampered_money_rejected(self):
        service = seeded_service()
        data = json.loads(export_snapshot(service.store))
        data["tables"]["cake_orders"][0]["gross_cents"] += 100
        with self.assertRaises(ValidationError):
            import_snapshot(make_service().store, json.dumps(data))

    def test_snapshot_negative_stock_rejected(self):
        service = seeded_service()
        data = json.loads(export_snapshot(service.store))
        data["tables"]["ingredients"][0]["stock_milli"] = -5
        with self.assertRaises(ValidationError):
            import_snapshot(make_service().store, json.dumps(data))

    def test_snapshot_bad_status_rejected(self):
        service = seeded_service()
        data = json.loads(export_snapshot(service.store))
        data["tables"]["production_orders"][0]["status"] = "flying"
        with self.assertRaises(ValidationError):
            import_snapshot(make_service().store, json.dumps(data))

    def test_snapshot_dangling_reference_rejected(self):
        service = seeded_service()
        data = json.loads(export_snapshot(service.store))
        data["tables"]["recipe_lines"][0]["ingredient_id"] = 99999
        with self.assertRaises(ValidationError):
            import_snapshot(make_service().store, json.dumps(data))

    def test_csv_export_import_round_trip(self):
        service = seeded_service()
        other = make_service()
        for table in TABLES:
            import_csv(other.store, table, export_csv(service.store, table))
        self.assertEqual(other.store.counts(), service.store.counts())

    def test_csv_formula_protection_round_trip(self):
        service = make_service()
        service.add_customer("=2+2 Bakery", phone="050-9999999")
        text = export_csv(service.store, "customers")
        self.assertIn("'=2+2", text)
        other = make_service()
        import_csv(other.store, "customers", text)
        self.assertEqual(other.list_customers()[0]["name"], "=2+2 Bakery")

    def test_csv_missing_column_rejected(self):
        service = make_service()
        with self.assertRaises(ValidationError):
            import_csv(service.store, "customers", "id,name\n1,X\n")

    def test_csv_unknown_table_rejected(self):
        service = make_service()
        with self.assertRaises(ValidationError):
            export_csv(service.store, "secrets")

    def test_csv_import_all_or_nothing(self):
        service = seeded_service()
        text = export_csv(service.store, "ingredients")
        lines = text.strip().split("\n")
        bad = "\n".join([lines[0], lines[1].replace(",kg,", ",sacks,")])
        other = make_service()
        with self.assertRaises(ValidationError):
            import_csv(other.store, "ingredients", bad + "\n")
        self.assertEqual(other.store.counts()["ingredients"], 0)

    def test_demo_seed_refuses_non_empty(self):
        service = seeded_service()
        with self.assertRaises(ConflictError):
            service.seed_demo()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_demo_and_dashboard(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("products: 3", out)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("Demo Bakery", out)

    def test_full_flow(self):
        self.assertEqual(self.run_cli(
            "ingredient-add", "--name", "Flour", "--stock", "50",
            "--cost-per-unit-cents", "500")[0], 0)
        self.assertEqual(self.run_cli(
            "product-add", "--name", "Loaf", "--category", "bread",
            "--yield-qty", "10", "--sale-price-cents", "2000")[0], 0)
        self.assertEqual(self.run_cli(
            "recipe-set", "--product-id", "1", "--ingredient-id", "1",
            "--qty-per-batch", "2")[0], 0)
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertEqual(self.run_cli(
            "production-plan", "--product-id", "1", "--batches", "1",
            "--start", f"{tomorrow} 04:00",
            "--end", f"{tomorrow} 06:00")[0], 0)
        self.assertEqual(self.run_cli("production-start", "1")[0], 0)
        self.assertEqual(self.run_cli("production-complete", "1")[0], 0)
        code, out, _ = self.run_cli("sale-add", "--line", "1:3")
        self.assertEqual(code, 0)
        self.assertIn("gross_cents", out)
        code, out, _ = self.run_cli("best-sellers")
        self.assertIn("Loaf", out)

    def test_cli_error_exit_code(self):
        code, _out, err = self.run_cli("ingredient-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("Error", err)

    def test_cli_snapshot_export_import(self):
        self.run_cli("demo")
        snapshot_path = os.path.join(self.tmp.name, "snap.json")
        code, _out, _err = self.run_cli("export-snapshot",
                                        "--out", snapshot_path)
        self.assertEqual(code, 0)
        self.db = os.path.join(self.tmp.name, "second.db")
        code, out, _err = self.run_cli("import-snapshot", snapshot_path)
        self.assertEqual(code, 0)
        code, out, _err = self.run_cli("product-list")
        self.assertIn("Sourdough", out)

    def test_cli_csv_export(self):
        self.run_cli("demo")
        code, out, _err = self.run_cli("export-csv", "products")
        self.assertEqual(code, 0)
        self.assertIn("Sourdough loaf", out)

    def test_cli_setting_round_trip(self):
        self.run_cli("setting", "business_name", "My Bakery")
        code, out, _err = self.run_cli("setting", "business_name")
        self.assertEqual(out.strip(), "My Bakery")

    def test_cli_cake_flow(self):
        self.run_cli("customer-add", "--name", "Dana",
                     "--phone", "050-2222222")
        pickup = (date.today() + timedelta(days=5)).isoformat()
        code, out, _err = self.run_cli(
            "cake-add", "--customer-id", "1",
            "--pickup-at", f"{pickup} 10:00",
            "--unit-price-cents", "20000", "--title", "Cake")
        self.assertEqual(code, 0)
        code, _out, err = self.run_cli("cake-transition", "1", "confirmed")
        self.assertEqual(code, 1)  # deposit gate
        code, out, _err = self.run_cli(
            "cake-transition", "1", "confirmed",
            "--deposit-cents", "10000")
        self.assertEqual(code, 0)
        self.assertIn("confirmed", out)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.service = seeded_service()

    def test_dashboard_page(self):
        status, body = render_page(self.service, "/")
        self.assertEqual(status, 200)
        self.assertIn(b"BakeryDesk Pro", body)

    def test_all_pages_render(self):
        for path in ("/", "/production", "/products", "/inventory",
                     "/cakes", "/arrears", "/staff"):
            status, _body = render_page(self.service, path)
            self.assertEqual(status, 200, path)

    def test_unknown_page_404(self):
        status, _body = render_page(self.service, "/nope")
        self.assertEqual(status, 404)

    def test_html_escaping(self):
        customer = self.service.add_customer(
            "<script>alert(1)</script>", kind="wholesale", tier="gold",
            phone="050-3333333")
        product = make_product(self.service)
        produce(self.service, product)
        self.service.create_invoice(
            customer["id"], [{"product_id": product["id"], "qty": 1}],
            issued_on=date.today() - timedelta(days=40),
            due_on=date.today() - timedelta(days=1))
        _status, body = render_page(self.service, "/arrears")
        self.assertNotIn(b"<script>alert(1)</script>", body)
        self.assertIn(b"&lt;script&gt;", body)

    def test_fmt_cents(self):
        self.assertEqual(fmt_cents(123456), "1,234.56 NIS")
        self.assertEqual(fmt_cents(-50), "-0.50 NIS")
        self.assertEqual(fmt_cents(None), "-")

    def test_server_requires_token_length_off_loopback(self):
        with self.assertRaises(ValidationError):
            make_server(self.service, host="0.0.0.0", port=0, token="short")

    def test_server_binds_loopback_ephemeral(self):
        server = make_server(self.service, host="127.0.0.1", port=0,
                             token="x" * 24)
        try:
            self.assertGreater(server.server_address[1], 0)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
