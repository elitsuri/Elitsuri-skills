"""StockDesk Pro CLI tests — via main() with a temporary database, no traceback to the user."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from stockdesk import __version__
from stockdesk.cli import main


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db = str(self.dir / "test.db")

    # -- Helpers -------------------------------------------------------------
    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *args])
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("Traceback", out.getvalue())
        return code, out.getvalue(), err.getvalue()

    def run_json(self, *args: str):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, f"{args} -> {code}: {err}\n{out}")
        return json.loads(out)

    def add_supplier(self, name: str = "ספק בדיקה") -> dict:
        return self.run_json(
            "add-supplier", "--json",
            json.dumps({"name": name, "lead_time_days": 3}, ensure_ascii=False))

    def add_product(self, sku: str = "TST-1", supplier_id=None,
                    reorder_point: int = 5, reorder_qty: int = 20) -> dict:
        data = {"sku": sku, "name": "מוצר בדיקה", "category": "בדיקות",
                "cost_agorot": 500, "price_agorot": 900,
                "reorder_point": reorder_point, "reorder_qty": reorder_qty}
        if supplier_id is not None:
            data["supplier_id"] = supplier_id
        return self.run_json("add-product", "--json",
                             json.dumps(data, ensure_ascii=False))

    def on_hand(self, product_id: int) -> int:
        return self.run_json("show", "product", str(product_id))["on_hand"]


class TestInitAndSeed(CliTestCase):
    def test_version(self):
        self.assertEqual(__version__, "1.0.0")

    def test_init_idempotent(self):
        first = self.run_json("init")
        second = self.run_json("init")
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(Path(self.db).exists())

    def test_seed_demo_idempotent_and_marked(self):
        self.run_json("init")
        first = self.run_json("seed-demo")
        self.assertTrue(first.get("seeded"))
        second = self.run_json("seed-demo")
        self.assertFalse(second.get("seeded"))

        products = self.run_json("list", "products", "--json")
        self.assertGreaterEqual(len(products), 6)
        for product in products:
            self.assertTrue(product["name"].startswith("דמו —"), product["name"])
        suppliers = self.run_json("list", "suppliers", "--json")
        self.assertGreaterEqual(len(suppliers), 2)
        for supplier in suppliers:
            self.assertTrue(supplier["name"].startswith("דמו —"), supplier["name"])
        pos = self.run_json("list", "pos", "--json")
        self.assertGreaterEqual(len(pos), 1)


class TestAddListShow(CliTestCase):
    def test_add_list_show_flow(self):
        supplier = self.add_supplier()
        product = self.add_product(supplier_id=supplier["id"])
        self.assertEqual(product["sku"], "TST-1")
        self.assertEqual(product["on_hand"], 0)

        code, out, _ = self.run_cli("list", "products")
        self.assertEqual(code, 0)
        self.assertIn("מוצר בדיקה", out)

        products = self.run_json("list", "products", "--json")
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["on_hand"], 0)

        shown = self.run_json("show", "product", str(product["id"]))
        self.assertEqual(shown["id"], product["id"])
        self.assertEqual(shown["cost_agorot"], 500)

        suppliers = self.run_json("list", "suppliers", "--json")
        self.assertEqual(suppliers[0]["name"], "ספק בדיקה")

    def test_duplicate_sku_is_code_1(self):
        self.add_product()
        code, _out, err = self.run_cli(
            "add-product", "--json",
            json.dumps({"sku": "TST-1", "name": "כפול"}, ensure_ascii=False))
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)

    def test_show_missing_is_code_1(self):
        code, _out, err = self.run_cli("show", "product", "9999")
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)


class TestPurchaseOrderFlow(CliTestCase):
    def test_create_send_receive_partial_then_full(self):
        supplier = self.add_supplier()
        product = self.add_product(supplier_id=supplier["id"])
        po = self.run_json("create-po", "--json", json.dumps({
            "supplier_id": supplier["id"],
            "items": [{"product_id": product["id"], "qty_ordered": 10,
                       "unit_cost_agorot": 500}],
            "expected_date": "2026-12-31",
        }))
        self.assertEqual(po["status"], "draft")
        self.assertEqual(po["total_agorot"], 5000)
        self.assertEqual(len(po["items"]), 1)

        # Cannot receive a draft that has not been sent yet
        code, _out, _err = self.run_cli("receive-po", str(po["id"]))
        self.assertEqual(code, 1)

        sent = self.run_json("send-po", str(po["id"]))
        self.assertEqual(sent["status"], "sent")

        partial = self.run_json(
            "receive-po", str(po["id"]), "--json",
            json.dumps({str(product["id"]): 4}))
        self.assertEqual(partial["status"], "partially_received")
        self.assertEqual(self.on_hand(product["id"]), 4)

        # Receiving in excess of the balance is rejected
        code, _out, _err = self.run_cli(
            "receive-po", str(po["id"]), "--json",
            json.dumps({str(product["id"]): 99}))
        self.assertEqual(code, 1)
        self.assertEqual(self.on_hand(product["id"]), 4)

        received = self.run_json("receive-po", str(po["id"]))
        self.assertEqual(received["status"], "received")
        self.assertEqual(self.on_hand(product["id"]), 10)

        shown = self.run_json("show", "po", str(po["id"]))
        self.assertEqual(shown["status"], "received")
        self.assertEqual(shown["total_agorot"], 5000)

        movements = self.run_json("list", "movements", "--json")
        purchases = [m for m in movements if m["kind"] == "purchase"]
        self.assertEqual(sum(m["qty_delta"] for m in purchases), 10)

    def test_cancel_po(self):
        supplier = self.add_supplier()
        product = self.add_product(supplier_id=supplier["id"])
        po = self.run_json("create-po", "--json", json.dumps({
            "supplier_id": supplier["id"],
            "items": [{"product_id": product["id"], "qty_ordered": 2,
                       "unit_cost_agorot": 500}],
        }))
        cancelled = self.run_json("cancel-po", str(po["id"]))
        self.assertEqual(cancelled["status"], "cancelled")
        # Further cancellation of a finalized order is rejected
        code, _out, _err = self.run_cli("cancel-po", str(po["id"]))
        self.assertEqual(code, 1)


class TestStockMovements(CliTestCase):
    def test_sale_adjust_move(self):
        product = self.add_product()
        pid = str(product["id"])

        self.run_json("move", "--product", pid, "--kind", "purchase",
                      "--qty", "20", "--unit-cost-agorot", "500")
        self.assertEqual(self.on_hand(product["id"]), 20)

        self.run_json("sale", "--product", pid, "--qty", "3")
        self.assertEqual(self.on_hand(product["id"]), 17)

        self.run_json("adjust", "--product", pid, "--to", "15",
                      "--note", "ספירה")
        self.assertEqual(self.on_hand(product["id"]), 15)

        same = self.run_json("adjust", "--product", pid, "--to", "15")
        self.assertFalse(same.get("adjusted", False) if isinstance(same, dict) else False)
        self.assertEqual(self.on_hand(product["id"]), 15)

        self.run_json("move", "--product", pid, "--kind", "damage",
                      "--qty", "-1", "--note", "נשבר")
        self.assertEqual(self.on_hand(product["id"]), 14)

        movements = self.run_json("list", "movements", "--json",
                                  "--product", pid)
        kinds = [m["kind"] for m in movements]
        self.assertIn("sale", kinds)
        self.assertIn("damage", kinds)

    def test_insufficient_stock_is_code_1_and_no_write(self):
        product = self.add_product()
        pid = str(product["id"])
        self.run_json("move", "--product", pid, "--kind", "purchase", "--qty", "2")
        code, _out, err = self.run_cli("sale", "--product", pid, "--qty", "5")
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)
        self.assertEqual(self.on_hand(product["id"]), 2)


class TestReports(CliTestCase):
    def setUp(self):
        super().setUp()
        self.supplier = self.add_supplier()
        self.product = self.add_product(supplier_id=self.supplier["id"],
                                        reorder_point=5, reorder_qty=20)
        self.run_json("move", "--product", str(self.product["id"]),
                      "--kind", "purchase", "--qty", "3",
                      "--unit-cost-agorot", "500")

    def test_low_stock_and_reorder_plan(self):
        low = self.run_json("low-stock")
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["on_hand"], 3)
        self.assertGreaterEqual(low[0]["suggested_qty"], 20)

        plan = self.run_json("reorder-plan")
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["supplier_id"], self.supplier["id"])
        self.assertGreater(plan[0]["est_total_agorot"], 0)
        self.assertEqual(len(plan[0]["items"]), 1)

    def test_valuation_and_dead_stock(self):
        valuation = self.run_json("valuation")
        self.assertEqual(valuation["total_cost_agorot"], 3 * 500)
        self.assertEqual(valuation["total_retail_agorot"], 3 * 900)
        self.assertEqual(valuation["units"], 3)
        self.assertEqual(valuation["product_count"], 1)

        dead = self.run_json("dead-stock", "--days", "90")
        self.assertEqual(len(dead), 1)
        self.assertEqual(dead[0]["id"], self.product["id"])

    def test_dashboard_stdout_and_file(self):
        code, out, _err = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("מוצר בדיקה", out)

        target = self.dir / "dashboard.md"
        summary = self.run_json("dashboard", "--out", str(target))
        self.assertTrue(summary["ok"])
        text = target.read_text(encoding="utf-8")
        self.assertIn("מוצר בדיקה", text)

    def test_po_doc_file(self):
        po = self.run_json("create-po", "--json", json.dumps({
            "supplier_id": self.supplier["id"],
            "items": [{"product_id": self.product["id"], "qty_ordered": 10,
                       "unit_cost_agorot": 500}],
        }))
        target = self.dir / "po.md"
        summary = self.run_json("po-doc", str(po["id"]), "--out", str(target))
        self.assertTrue(summary["ok"])
        text = target.read_text(encoding="utf-8")
        self.assertIn("מוצר בדיקה", text)

        code, out, _err = self.run_cli("po-doc", str(po["id"]))
        self.assertEqual(code, 0)
        self.assertIn("מוצר בדיקה", out)


class TestExportImport(CliTestCase):
    def test_export_then_import_into_fresh_db(self):
        supplier = self.add_supplier()
        product = self.add_product(supplier_id=supplier["id"])
        self.run_json("move", "--product", str(product["id"]),
                      "--kind", "purchase", "--qty", "7")

        products_csv = self.dir / "products.csv"
        suppliers_csv = self.dir / "suppliers.csv"
        movements_csv = self.dir / "movements.csv"
        for kind, target in (("products", products_csv),
                             ("suppliers", suppliers_csv),
                             ("movements", movements_csv)):
            summary = self.run_json("export", kind, "--out", str(target))
            self.assertTrue(summary["ok"])
            self.assertTrue(target.read_text(encoding="utf-8").strip())
        self.assertIn("sku", products_csv.read_text(encoding="utf-8").splitlines()[0])
        self.assertIn("TST-1", products_csv.read_text(encoding="utf-8"))

        code, out, _err = self.run_cli("export", "products")
        self.assertEqual(code, 0)
        self.assertIn("TST-1", out)

        # Import into a brand-new database
        self.db = str(self.dir / "fresh.db")
        self.run_json("init")
        sup_result = self.run_json("import", "suppliers", str(suppliers_csv))
        self.assertGreaterEqual(sup_result["created"], 1)
        prod_result = self.run_json("import", "products", str(products_csv))
        self.assertGreaterEqual(prod_result["created"], 1)
        self.assertEqual(prod_result["errors"], [])
        imported = self.run_json("list", "products", "--json")
        self.assertEqual([p["sku"] for p in imported], ["TST-1"])

        # Re-import is an upsert, not a duplicate
        again = self.run_json("import", "products", str(products_csv))
        self.assertEqual(again["created"], 0)
        self.assertEqual(len(self.run_json("list", "products", "--json")), 1)

    def test_import_missing_file_is_code_1(self):
        code, _out, err = self.run_cli(
            "import", "products", str(self.dir / "nope.csv"))
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)


class TestErrors(CliTestCase):
    def test_invalid_json_is_code_2(self):
        code, _out, err = self.run_cli("add-product", "--json", "{לא json")
        self.assertEqual(code, 2)
        self.assertIn("שגיאה", err)

    def test_non_object_json_is_code_2(self):
        code, _out, _err = self.run_cli("add-supplier", "--json", "[1,2]")
        self.assertEqual(code, 2)

    def test_create_po_missing_fields_is_code_2(self):
        code, _out, _err = self.run_cli("create-po", "--json", '{"items": []}')
        self.assertEqual(code, 2)

    def test_receive_po_bad_json_is_code_2(self):
        code, _out, _err = self.run_cli("receive-po", "1", "--json", "{oops")
        self.assertEqual(code, 2)

    def test_receive_po_non_int_qty_is_code_2(self):
        code, _out, _err = self.run_cli(
            "receive-po", "1", "--json", '{"1": "הרבה"}')
        self.assertEqual(code, 2)

    def test_validation_error_is_code_1(self):
        code, _out, err = self.run_cli(
            "add-product", "--json",
            json.dumps({"sku": "x", "name": "קצר מדי"}, ensure_ascii=False))
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)

    def test_unknown_command_is_code_2(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "פקודה-לא-קיימת"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertNotIn("Traceback", err.getvalue())

    def test_no_command_is_code_2(self):
        code, _out, _err = self.run_cli()
        self.assertEqual(code, 2)

    def test_serve_non_loopback_without_token_is_code_1(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"STOCKDESK_TOKEN": ""}):
            code, _out, err = self.run_cli(
                "serve", "--host", "0.0.0.0", "--port", "8799")
        self.assertEqual(code, 1)
        self.assertIn("טוקן", err)

    def test_help_exits_zero(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("stockdesk", out.getvalue())


if __name__ == "__main__":
    unittest.main()
