"""Tests for pharmacydesk.cli and pharmacydesk.web.

Uses the real service/report/CSV layers against temporary databases.
Web tests bind loopback ephemeral ports only; no external network.
"""

import contextlib
import http.client
import io
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pharmacydesk import cli, web  # noqa: E402
from pharmacydesk.errors import ValidationError  # noqa: E402
from pharmacydesk.services import PharmacyService  # noqa: E402
from pharmacydesk.store import Store  # noqa: E402

TOKEN = "test-token-123456"


def run_cli(db, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--db", db, *args])
    return code, out.getvalue(), err.getvalue()


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "test.db")

    def ok(self, *args):
        code, out, err = run_cli(self.db, *args)
        self.assertEqual(code, 0, "args=%r err=%r out=%r" % (args, err, out))
        return out

    def seed_basic(self):
        """Supplier 1, product 1 (price 10.00), batch 1 (50 units), customer 1."""
        self.ok("supplier", "add", "--name", "Acme Supplies",
                "--email", "orders@example.com")
        self.ok("product", "add", "--sku", "SKU-1", "--name", "Widget Pills",
                "--price", "10.00", "--cost", "4.00", "--reorder-point", "5")
        self.ok("batch", "receive", "--product-id", "1", "--lot", "LOT-1",
                "--expiry-date", "2099-06-01", "--quantity", "50",
                "--supplier-id", "1")
        self.ok("customer", "add", "--full-name", "Jane Doe",
                "--email", "jane@example.com")


class ParseItemsTests(unittest.TestCase):
    def test_sale_items(self):
        self.assertEqual(cli.parse_items(["3:2", "4:1"], "sale"),
                         [{"product_id": 3, "quantity": 2},
                          {"product_id": 4, "quantity": 1}])

    def test_sale_items_keep_duplicates_for_service_merge(self):
        items = cli.parse_items(["3:2", "3:1"], "sale")
        self.assertEqual(len(items), 2)

    def test_prescription_items_with_refills(self):
        self.assertEqual(cli.parse_items(["5:30:2"], "prescription"),
                         [{"product_id": 5, "quantity": 30,
                           "refills_allowed": 2}])

    def test_prescription_items_default_refills_zero(self):
        self.assertEqual(cli.parse_items(["5:30"], "prescription")[0]
                         ["refills_allowed"], 0)

    def test_po_items_keep_cost_string(self):
        self.assertEqual(cli.parse_items(["3:100:4.25"], "po"),
                         [{"product_id": 3, "quantity": 100,
                           "unit_cost": "4.25"}])

    def test_sale_item_missing_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["3"], "sale")

    def test_sale_item_extra_part_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["3:2:1"], "sale")

    def test_zero_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["3:0"], "sale")

    def test_non_integer_product_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["x:2"], "sale")

    def test_po_item_missing_cost_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["3:100"], "po")

    def test_negative_refills_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items(["5:30:-1"], "prescription")

    def test_empty_items_rejected(self):
        with self.assertRaises(ValidationError):
            cli.parse_items([], "sale")


class CliBasicsTests(CliTestCase):
    def test_init_creates_database(self):
        out = self.ok("init")
        self.assertIn("Initialized database", out)
        self.assertTrue(os.path.exists(self.db))

    def test_demo_then_dashboard(self):
        self.ok("demo")
        out = self.ok("dashboard")
        self.assertIn("products_active", out)
        self.assertIn("sales_today_cents", out)

    def test_demo_twice_is_clean_error(self):
        self.ok("demo")
        code, out, err = run_cli(self.db, "demo")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))
        self.assertNotIn("Traceback", err)

    def test_help_exits_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_unknown_command_exits_two(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--db", self.db, "frobnicate"])
        self.assertEqual(ctx.exception.code, 2)

    def test_db_from_environment(self):
        env_db = os.path.join(self.tmp.name, "env.db")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"PHARMACYDESK_DB": env_db}):
            with contextlib.redirect_stdout(out):
                code = cli.main(["init"])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(env_db))

    def test_not_found_is_clean_error(self):
        self.ok("init")
        code, out, err = run_cli(self.db, "product", "show", "999")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))
        self.assertNotIn("Traceback", err)

    def test_settings_show_and_set(self):
        self.ok("init")
        self.assertIn("pharmacy_name", self.ok("settings", "show"))
        out = self.ok("settings", "set", "--pharmacy-name", "Test Pharmacy",
                      "--currency", "EUR", "--tax-bp", "1000",
                      "--expiry-warn-days", "30")
        self.assertIn("Test Pharmacy", out)
        self.assertIn("tax_bp: 1000", self.ok("settings", "show"))

    def test_settings_invalid_currency_is_error(self):
        self.ok("init")
        code, out, err = run_cli(self.db, "settings", "set",
                                 "--currency", "dollars")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))

    def test_dashboard_with_date(self):
        self.ok("demo")
        out = self.ok("dashboard", "--date", "2026-12-19")
        self.assertIn("products_active", out)


class CliCatalogTests(CliTestCase):
    def test_supplier_add_and_list(self):
        self.seed_basic()
        out = self.ok("supplier", "list")
        self.assertIn("Acme Supplies", out)
        self.assertIn("Acme Supplies",
                      self.ok("supplier", "list", "--active-only"))

    def test_product_add_list_search(self):
        self.seed_basic()
        self.assertIn("SKU-1", self.ok("product", "list"))
        self.assertIn("Widget", self.ok("product", "list",
                                        "--search", "Widget"))
        self.assertIn("No records",
                      self.ok("product", "list", "--search", "nonexistent"))

    def test_product_show_includes_stock_and_money_format(self):
        self.seed_basic()
        out = self.ok("product", "show", "1")
        self.assertIn("stock_on_hand: 50", out)
        self.assertIn("price_cents: 1000 (10.00)", out)

    def test_duplicate_sku_is_error(self):
        self.seed_basic()
        code, out, err = run_cli(self.db, "product", "add", "--sku", "sku-1",
                                 "--name", "Copy", "--price", "1.00")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))

    def test_controlled_product_requires_prescription(self):
        self.ok("init")
        out = self.ok("product", "add", "--sku", "CTRL-1", "--name", "Strong",
                      "--price", "5.00", "--category", "controlled",
                      "--controlled")
        self.assertIn("requires_prescription: 1", out)

    def test_batch_list_filters(self):
        self.seed_basic()
        self.assertIn("LOT-1", self.ok("batch", "list", "--product-id", "1"))
        self.assertIn("LOT-1", self.ok("batch", "list", "--status", "active"))
        self.assertIn("No records",
                      self.ok("batch", "list", "--status", "recalled"))

    def test_batch_quarantine_and_release(self):
        self.seed_basic()
        self.assertIn("quarantined",
                      self.ok("batch", "quarantine", "1",
                              "--reason", "Damaged packaging"))
        self.assertIn("active", self.ok("batch", "release", "1"))

    def test_customer_add_and_list_search(self):
        self.seed_basic()
        self.assertIn("Jane Doe", self.ok("customer", "list"))
        self.assertIn("Jane Doe",
                      self.ok("customer", "list", "--search", "Jane"))

    def test_adjust_stock(self):
        self.seed_basic()
        self.ok("adjust", "--batch-id", "1", "--delta", "-3",
                "--reason", "Broken units")
        self.assertIn("stock_on_hand: 47", self.ok("product", "show", "1"))

    def test_adjust_below_zero_is_error(self):
        self.seed_basic()
        code, out, err = run_cli(self.db, "adjust", "--batch-id", "1",
                                 "--delta", "-999", "--reason", "Too much")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))


class CliSalesPrescriptionTests(CliTestCase):
    def test_sale_create_with_payment_and_show(self):
        self.seed_basic()
        out = self.ok("sale", "create", "--item", "1:2", "--customer-id", "1",
                      "--payment-amount", "10.00")
        self.assertIn("total_cents: 2000 (20.00)", out)
        shown = self.ok("sale", "show", "1")
        self.assertIn("balance_cents: 1000 (10.00)", shown)
        self.assertIn("stock_on_hand: 48", self.ok("product", "show", "1"))

    def test_sale_list_status_filter(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:1")
        self.assertIn("completed",
                      self.ok("sale", "list", "--status", "completed"))
        self.assertIn("No records",
                      self.ok("sale", "list", "--status", "voided"))

    def test_sale_insufficient_stock_is_error(self):
        self.seed_basic()
        code, out, err = run_cli(self.db, "sale", "create", "--item", "1:999")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))
        self.assertIn("stock_on_hand: 50", self.ok("product", "show", "1"))

    def test_sale_bad_item_syntax_is_error(self):
        self.seed_basic()
        code, out, err = run_cli(self.db, "sale", "create", "--item", "1")
        self.assertEqual(code, 1)
        self.assertIn("--item", err)

    def test_payment_add_and_void(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:1")
        self.ok("payment", "add", "--sale-id", "1", "--amount", "10.00",
                "--method", "card", "--reference", "AUTH-1")
        self.assertIn("balance_cents: 0 (0.00)", self.ok("sale", "show", "1"))
        self.ok("payment", "void", "1")
        self.assertIn("balance_cents: 1000 (10.00)", self.ok("sale", "show", "1"))

    def test_overpayment_is_error(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:1")
        code, out, err = run_cli(self.db, "payment", "add", "--sale-id", "1",
                                 "--amount", "99.00")
        self.assertEqual(code, 1)

    def test_sale_void_restores_stock(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:5")
        self.ok("sale", "void", "1", "--reason", "Customer return")
        self.assertIn("stock_on_hand: 50", self.ok("product", "show", "1"))
        self.assertIn("voided", self.ok("sale", "list", "--status", "voided"))

    def _seed_prescription(self, quantity=10, refills=1):
        self.seed_basic()
        self.ok("product", "add", "--sku", "RX-1", "--name", "Rx Medicine",
                "--price", "12.00", "--category", "prescription",
                "--requires-prescription")
        self.ok("batch", "receive", "--product-id", "2", "--lot", "RX-LOT",
                "--expiry-date", "2099-06-01", "--quantity", "100")
        self.ok("prescription", "create", "--customer-id", "1",
                "--prescriber", "Dr. Example", "--issued-date", "2026-01-01",
                "--valid-until", "2099-01-01",
                "--item", "2:%d:%d" % (quantity, refills))

    def test_prescription_create_show_list(self):
        self._seed_prescription()
        shown = self.ok("prescription", "show", "1")
        self.assertIn("Dr. Example", shown)
        self.assertIn("items:", shown)
        self.assertIn("active", self.ok("prescription", "list",
                                        "--customer-id", "1"))

    def test_prescription_sale_dispenses(self):
        self._seed_prescription()
        self.ok("sale", "create", "--item", "2:4", "--customer-id", "1",
                "--prescription-id", "1")
        shown = self.ok("prescription", "show", "1")
        self.assertIn("partially_dispensed", shown)
        self.assertIn("quantity_dispensed=4", shown)

    def test_prescription_product_without_prescription_is_error(self):
        self._seed_prescription()
        code, out, err = run_cli(self.db, "sale", "create", "--item", "2:1",
                                 "--customer-id", "1")
        self.assertEqual(code, 1)

    def test_prescription_cancel(self):
        self._seed_prescription()
        self.ok("prescription", "cancel", "1")
        self.assertIn("cancelled", self.ok("prescription", "list",
                                           "--status", "cancelled"))

    def test_prescription_refill(self):
        self._seed_prescription(quantity=10, refills=1)
        self.ok("sale", "create", "--item", "2:10", "--customer-id", "1",
                "--prescription-id", "1")
        self.assertIn("dispensed", self.ok("prescription", "show", "1"))
        self.ok("prescription", "refill", "1")
        shown = self.ok("prescription", "show", "1")
        self.assertIn("status: active", shown)
        self.assertIn("quantity_dispensed=0", shown)

    def test_prescription_expire(self):
        self.seed_basic()
        self.ok("prescription", "create", "--customer-id", "1",
                "--prescriber", "Dr. Example", "--issued-date", "2026-01-01",
                "--valid-until", "2026-06-01", "--item", "1:5:0")
        out = self.ok("prescription", "expire", "--date", "2026-06-02")
        self.assertIn("Expired prescriptions: 1", out)
        self.assertIn("expired", self.ok("prescription", "list",
                                         "--status", "expired"))


class CliOperationsTests(CliTestCase):
    def test_po_create_show_list(self):
        self.seed_basic()
        out = self.ok("po", "create", "--supplier-id", "1",
                      "--item", "1:100:3.50")
        self.assertIn("total_cents: 35000 (350.00)", out)
        self.assertIn("items:", self.ok("po", "show", "1"))
        self.assertIn("draft", self.ok("po", "list", "--status", "draft"))

    def test_po_order_and_receive_positional(self):
        self.seed_basic()
        self.ok("po", "create", "--supplier-id", "1", "--item", "1:100:3.50")
        self.ok("po", "order", "1")
        self.ok("po", "receive", "1", "--product-id", "1", "--quantity", "100",
                "--lot", "LOT-2", "--expiry-date", "2099-09-01")
        self.assertIn("status: received", self.ok("po", "show", "1"))
        self.assertIn("stock_on_hand: 150", self.ok("product", "show", "1"))

    def test_po_receive_with_po_id_option(self):
        self.seed_basic()
        self.ok("po", "create", "--supplier-id", "1", "--item", "1:10:3.50")
        self.ok("po", "order", "1")
        self.ok("po", "receive", "--po-id", "1", "--product-id", "1",
                "--quantity", "10", "--lot", "LOT-3",
                "--expiry-date", "2099-09-01")
        self.assertIn("status: received", self.ok("po", "show", "1"))

    def test_po_cancel_draft(self):
        self.seed_basic()
        self.ok("po", "create", "--supplier-id", "1", "--item", "1:10:3.50")
        self.ok("po", "cancel", "1")
        self.assertIn("cancelled", self.ok("po", "list",
                                           "--status", "cancelled"))

    def test_recall_create_list_close(self):
        self.seed_basic()
        self.ok("recall", "create", "--batch-id", "1",
                "--reason", "Manufacturer recall notice")
        self.assertIn("open", self.ok("recall", "list", "--status", "open"))
        self.assertIn("stock_on_hand: 0", self.ok("product", "show", "1"))
        self.ok("recall", "close", "1")
        self.assertIn("closed", self.ok("recall", "list",
                                        "--status", "closed"))

    def test_stock_count_flow(self):
        self.seed_basic()
        self.ok("count", "start")
        self.ok("count", "record", "--count-id", "1", "--batch-id", "1",
                "--counted-quantity", "47")
        self.ok("count", "complete", "1")
        self.assertIn("completed", self.ok("count", "show", "1"))
        self.assertIn("stock_on_hand: 47", self.ok("product", "show", "1"))

    def test_second_draft_count_is_error(self):
        self.seed_basic()
        self.ok("count", "start")
        code, out, err = run_cli(self.db, "count", "start")
        self.assertEqual(code, 1)

    def test_report_low_stock(self):
        self.seed_basic()
        self.ok("adjust", "--batch-id", "1", "--delta", "-48",
                "--reason", "Shelf check")
        self.assertIn("SKU-1", self.ok("report", "low-stock"))

    def test_report_expiry(self):
        self.seed_basic()
        self.ok("batch", "receive", "--product-id", "1", "--lot", "OLD",
                "--expiry-date", "2020-01-01", "--quantity", "5",
                "--received-date", "2019-06-01")
        out = self.ok("report", "expiry", "--date", "2026-12-19")
        self.assertIn("OLD", out)

    def test_report_sales(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:2",
                "--payment-amount", "20.00")
        out = self.ok("report", "sales", "--from-date", "2000-01-01",
                      "--to-date", "2100-01-01")
        self.assertIn("total_cents: 2000 (20.00)", out)

    def test_report_arrears(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:1", "--customer-id", "1")
        out = self.ok("report", "arrears")
        self.assertIn("balance", out)

    def test_report_prescriptions_suppliers_movements(self):
        self.seed_basic()
        self.ok("sale", "create", "--item", "1:1")
        self.assertTrue(self.ok("report", "prescriptions").strip())
        self.assertIn("Acme Supplies", self.ok("report", "suppliers"))
        out = self.ok("report", "movements", "--from-date", "2000-01-01",
                      "--to-date", "2100-01-01")
        self.assertIn("sale", out)

    def test_export_to_stdout(self):
        self.seed_basic()
        out = self.ok("export", "products")
        self.assertIn("sku", out.splitlines()[0])
        self.assertIn("SKU-1", out)

    def test_export_to_file_and_import_round_trip(self):
        self.seed_basic()
        csv_path = os.path.join(self.tmp.name, "products.csv")
        self.ok("export", "products", "--out", csv_path)
        other_db = os.path.join(self.tmp.name, "other.db")
        code, out, err = run_cli(other_db, "init")
        self.assertEqual(code, 0, err)
        code, out, err = run_cli(other_db, "import", "products", csv_path)
        self.assertEqual(code, 0, err)
        self.assertIn("Imported 1 rows", out)
        code, out, err = run_cli(other_db, "product", "list")
        self.assertIn("SKU-1", out)

    def test_export_unknown_table_is_error(self):
        self.ok("init")
        code, out, err = run_cli(self.db, "export", "nope")
        self.assertEqual(code, 1)
        self.assertIn("Unknown table", err)

    def test_import_missing_file_is_error(self):
        self.ok("init")
        code, out, err = run_cli(self.db, "import", "products",
                                 os.path.join(self.tmp.name, "missing.csv"))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error:"))
        self.assertNotIn("Traceback", err)

    def test_serve_passes_host_port_and_env_token(self):
        self.ok("init")
        captured = {}

        def fake_serve(store, host, port, token=None):
            captured.update(host=host, port=port, token=token)

        with mock.patch.object(cli, "web_serve", fake_serve):
            with mock.patch.dict(os.environ,
                                 {"PHARMACYDESK_TOKEN": "env-token"}):
                code, out, err = run_cli(self.db, "serve", "--host",
                                         "127.0.0.1", "--port", "9999")
        self.assertEqual(code, 0, err)
        self.assertEqual(captured, {"host": "127.0.0.1", "port": 9999,
                                    "token": "env-token"})

    def test_serve_non_localhost_without_token_refused(self):
        self.ok("init")
        env = {k: v for k, v in os.environ.items()
               if k != "PHARMACYDESK_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = run_cli(self.db, "serve", "--host", "0.0.0.0",
                                     "--port", "0")
        self.assertEqual(code, 1)
        self.assertIn("without a token", err)


class WebTestCase(unittest.TestCase):
    token = TOKEN

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "web.db"))
        self.addCleanup(self.store.close)
        service = PharmacyService(self.store)
        self.product = service.add_product("SKU-1", "Widget Pills", "10.00",
                                           cost="4.00")
        self.batch = service.receive_batch(self.product["id"], "LOT-1",
                                           "2099-06-01", 50)
        self.customer = service.add_customer("Jane Doe")
        self.server = web.make_server(self.store, "127.0.0.1", 0,
                                      token=self.token)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port,
                                          timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read().decode("utf-8", "replace")
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def bearer(self):
        return {"Authorization": "Bearer " + TOKEN}

    def cookie_header(self):
        status, headers, body = self.request("GET", "/?token=" + TOKEN)
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        return headers["Set-Cookie"].split(";")[0]

    def csrf_from(self, path="/products", headers=None):
        if headers is None:
            headers = {"Cookie": self.cookie_header()}
        status, hdrs, body = self.request("GET", path, headers=headers)
        self.assertEqual(status, 200)
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', body)
        self.assertIsNotNone(match, body)
        return match.group(1)

    def post_form(self, path, fields, headers):
        merged = {"Content-Type": "application/x-www-form-urlencoded"}
        merged.update(headers)
        return self.request("POST", path, body=urlencode(fields),
                            headers=merged)


class WebAuthTests(WebTestCase):
    def test_dashboard_requires_token(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertNotIn("Traceback", body)

    def test_wrong_bearer_rejected(self):
        status, headers, body = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)

    def test_bearer_dashboard_ok(self):
        status, headers, body = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        self.assertIn("products_active", body)

    def test_query_token_sets_hardened_cookie(self):
        status, headers, body = self.request("GET", "/?token=" + TOKEN)
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertNotIn("token", headers.get("Location", ""))
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)

    def test_cookie_auth_ok(self):
        status, headers, body = self.request(
            "GET", "/", headers={"Cookie": self.cookie_header()})
        self.assertEqual(status, 200)

    def test_wrong_cookie_rejected(self):
        status, headers, body = self.request(
            "GET", "/", headers={"Cookie": "pharmacydesk_token=wrong"})
        self.assertEqual(status, 401)

    def test_wrong_query_token_rejected(self):
        status, headers, body = self.request("GET", "/?token=wrong")
        self.assertEqual(status, 401)
        self.assertNotIn("Set-Cookie", headers)

    def test_security_headers_present(self):
        status, headers, body = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(headers.get("Content-Security-Policy"),
                         "default-src 'self'")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_bad_host_rejected_even_with_bearer(self):
        headers = self.bearer()
        headers["Host"] = "evil.example.com"
        status, hdrs, body = self.request("GET", "/", headers=headers)
        self.assertEqual(status, 403)

    def test_localhost_host_allowed(self):
        headers = self.bearer()
        headers["Host"] = "localhost:%d" % self.port
        status, hdrs, body = self.request("GET", "/", headers=headers)
        self.assertEqual(status, 200)

    def test_unknown_path_404(self):
        status, headers, body = self.request("GET", "/nope",
                                             headers=self.bearer())
        self.assertEqual(status, 404)

    def test_put_method_not_allowed(self):
        status, headers, body = self.request("PUT", "/", headers=self.bearer())
        self.assertEqual(status, 405)

    def test_style_sheet_served(self):
        status, headers, body = self.request("GET", "/style.css",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))


class WebPageTests(WebTestCase):
    def test_products_page_lists_and_has_csrf_form(self):
        status, headers, body = self.request("GET", "/products",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("SKU-1", body)
        self.assertIn('name="csrf_token"', body)
        self.assertIn('action="/products"', body)

    def test_batches_page(self):
        status, headers, body = self.request("GET", "/batches",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("LOT-1", body)
        self.assertIn('action="/batches/quarantine"', body)

    def test_prescriptions_page_lists_customers(self):
        status, headers, body = self.request("GET", "/prescriptions",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("Jane Doe", body)
        self.assertIn('action="/customers"', body)

    def test_sales_page_forms(self):
        status, headers, body = self.request("GET", "/sales",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn('action="/sales"', body)
        self.assertIn('action="/payments"', body)

    def test_reports_page(self):
        status, headers, body = self.request("GET", "/reports",
                                             headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("Low stock", body)
        self.assertIn("Arrears", body)


class WebFormTests(WebTestCase):
    def test_add_product_with_cookie_and_csrf_redirects(self):
        cookie = self.cookie_header()
        csrf = self.csrf_from(headers={"Cookie": cookie})
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-1", "name": "Web Product", "price": "3.50",
            "category": "otc", "unit": "unit", "cost": "1.00",
            "reorder_point": "0", "taxable": "on", "csrf_token": csrf,
        }, {"Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/products")
        status, headers, body = self.request("GET", "/products",
                                             headers=self.bearer())
        self.assertIn("WEB-1", body)

    def test_add_product_cookie_without_csrf_forbidden(self):
        cookie = self.cookie_header()
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-2", "name": "No CSRF", "price": "1.00",
        }, {"Cookie": cookie})
        self.assertEqual(status, 403)

    def test_add_product_bearer_exempt_from_csrf(self):
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-3", "name": "Bearer Product", "price": "1.00",
            "category": "otc", "taxable": "on",
        }, self.bearer())
        self.assertEqual(status, 303)

    def test_add_product_invalid_is_400_without_traceback(self):
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-4", "name": "Missing price",
        }, self.bearer())
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_add_product_duplicate_sku_is_400(self):
        status, headers, body = self.post_form("/products", {
            "sku": "SKU-1", "name": "Duplicate", "price": "1.00",
        }, self.bearer())
        self.assertEqual(status, 400)

    def test_product_name_is_html_escaped(self):
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-5", "name": "<script>alert(1)</script>",
            "price": "1.00", "category": "otc",
        }, self.bearer())
        self.assertEqual(status, 303)
        status, headers, body = self.request("GET", "/products",
                                             headers=self.bearer())
        self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_receive_batch_form(self):
        status, headers, body = self.post_form("/batches", {
            "product_id": str(self.product["id"]), "lot": "LOT-2",
            "expiry_date": "2099-09-01", "quantity": "25",
        }, self.bearer())
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/batches")
        status, headers, body = self.request("GET", "/batches",
                                             headers=self.bearer())
        self.assertIn("LOT-2", body)

    def test_quarantine_batch_form(self):
        cookie = self.cookie_header()
        csrf = self.csrf_from("/batches", headers={"Cookie": cookie})
        status, headers, body = self.post_form("/batches/quarantine", {
            "batch_id": str(self.batch["id"]), "reason": "Damaged",
            "csrf_token": csrf,
        }, {"Cookie": cookie})
        self.assertEqual(status, 303)
        status, headers, body = self.request("GET", "/batches",
                                             headers=self.bearer())
        self.assertIn("quarantined", body)

    def test_add_customer_form(self):
        status, headers, body = self.post_form("/customers", {
            "full_name": "John Roe", "email": "john@example.com",
        }, self.bearer())
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/prescriptions")
        status, headers, body = self.request("GET", "/prescriptions",
                                             headers=self.bearer())
        self.assertIn("John Roe", body)

    def test_create_sale_form(self):
        status, headers, body = self.post_form("/sales", {
            "product_id": str(self.product["id"]), "quantity": "2",
            "customer_id": str(self.customer["id"]),
            "payment_amount": "20.00", "payment_method": "cash",
        }, self.bearer())
        self.assertEqual(status, 303)
        status, headers, body = self.request("GET", "/sales",
                                             headers=self.bearer())
        self.assertIn("completed", body)
        self.assertIn("20.00", body)

    def test_create_sale_insufficient_stock_is_400(self):
        status, headers, body = self.post_form("/sales", {
            "product_id": str(self.product["id"]), "quantity": "9999",
        }, self.bearer())
        self.assertEqual(status, 400)

    def test_add_payment_form(self):
        service = PharmacyService(self.store)
        sale = service.create_sale(
            [{"product_id": self.product["id"], "quantity": 1}])
        status, headers, body = self.post_form("/payments", {
            "sale_id": str(sale["id"]), "amount": "10.00", "method": "card",
            "reference": "AUTH-9",
        }, self.bearer())
        self.assertEqual(status, 303)
        self.assertEqual(service.sale_balance_cents(sale["id"]), 0)

    def test_unknown_post_path_404(self):
        status, headers, body = self.post_form("/nope", {}, self.bearer())
        self.assertEqual(status, 404)

    def test_unsupported_content_type_415(self):
        status, headers, body = self.request(
            "POST", "/products", body="{}",
            headers={**self.bearer(), "Content-Type": "application/json"})
        self.assertEqual(status, 415)

    def test_oversized_body_413(self):
        raw = (
            "POST /products HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Authorization: Bearer %s\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\n"
            "Content-Length: %d\r\nConnection: close\r\n\r\n"
            % (TOKEN, web.MAX_BODY_BYTES + 1)
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(raw)
            response = b""
            while b"\r\n\r\n" not in response:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        self.assertIn(b" 413 ", response.split(b"\r\n", 1)[0] + b" ")


class WebServerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "policy.db"))
        self.addCleanup(self.store.close)

    def test_non_localhost_without_token_refused(self):
        with self.assertRaises(ValueError):
            web.make_server(self.store, "0.0.0.0", 0)
        with self.assertRaises(ValueError):
            web.make_server(self.store, "192.168.1.10", 0, token="")

    def test_invalid_port_refused(self):
        with self.assertRaises(ValueError):
            web.make_server(self.store, "127.0.0.1", 70000)
        with self.assertRaises(ValueError):
            web.make_server(self.store, "127.0.0.1", "8771")

    def test_wildcard_bind_with_token_accepts_lan_host(self):
        server = web.make_server(self.store, "0.0.0.0", 0, token=TOKEN)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/", headers={
                "Authorization": "Bearer " + TOKEN,
                "Host": "192.168.1.10:%d" % port,
            })
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class WebNoTokenTests(WebTestCase):
    token = None

    def test_localhost_without_token_open_but_csrf_still_required(self):
        status, headers, body = self.request("GET", "/products")
        self.assertEqual(status, 200)
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-6", "name": "No CSRF", "price": "1.00",
        }, {})
        self.assertEqual(status, 403)
        csrf = self.csrf_from(headers={})
        status, headers, body = self.post_form("/products", {
            "sku": "WEB-6", "name": "With CSRF", "price": "1.00",
            "category": "otc", "csrf_token": csrf,
        }, {})
        self.assertEqual(status, 303)


if __name__ == "__main__":
    unittest.main()
