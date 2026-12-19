"""StockDesk Pro services and io_csv tests (unittest, stdlib only)."""

import csv
import datetime
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stockdesk import io_csv, services
from stockdesk.errors import (
    ConflictError,
    InsufficientStockError,
    ValidationError,
)
from stockdesk.store import Store


class ServicesCsvTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = self.make_store("main.db")

    def make_store(self, filename):
        store = Store(str(Path(self._tmp.name) / filename))
        store.init_schema()
        self.addCleanup(store.close)
        return store

    def add_supplier(self, store=None, name="ספק בדיקה", lead=4):
        return (store or self.store).add_supplier(
            {
                "name": name,
                "contact_name": "איש קשר",
                "email": "supplier@example.co.il",
                "phone": "050-0000000",
                "lead_time_days": lead,
                "notes": "",
            }
        )

    def add_product(self, store=None, sku="SKU-001", supplier_id=None,
                    cost=100, price=250, reorder_point=5, reorder_qty=10,
                    opening=0, category="כללי", name=None):
        store = store or self.store
        product = store.add_product(
            {
                "sku": sku,
                "name": name or f"מוצר {sku}",
                "category": category,
                "supplier_id": supplier_id,
                "cost_agorot": cost,
                "price_agorot": price,
                "reorder_point": reorder_point,
                "reorder_qty": reorder_qty,
                "active": 1,
            }
        )
        if opening:
            store.add_movement(
                product["id"], "purchase", opening, unit_cost_agorot=cost
            )
        return product

    def make_sent_po(self, supplier, items):
        po = self.store.create_po(
            supplier["id"],
            [
                {
                    "product_id": product["id"],
                    "qty_ordered": qty,
                    "unit_cost_agorot": product["cost_agorot"],
                }
                for product, qty in items
            ],
        )
        self.store.set_po_status(po["id"], "sent")
        return self.store.get_po(po["id"])


class ReceivePoTests(ServicesCsvTestCase):
    def test_partial_then_full_receive(self):
        supplier = self.add_supplier()
        a = self.add_product(sku="AAA-001", supplier_id=supplier["id"])
        b = self.add_product(sku="BBB-001", supplier_id=supplier["id"])
        po = self.make_sent_po(supplier, [(a, 10), (b, 4)])

        updated = services.receive_po(self.store, po["id"], {a["id"]: 6})
        self.assertEqual(updated["status"], "partially_received")
        self.assertIsNone(updated["received_at"])
        self.assertEqual(self.store.on_hand(a["id"]), 6)
        self.assertEqual(self.store.on_hand(b["id"]), 0)
        received = {i["product_id"]: i["qty_received"] for i in updated["items"]}
        self.assertEqual(received, {a["id"]: 6, b["id"]: 0})

        # String keys (like JSON) are also accepted.
        updated = services.receive_po(
            self.store, po["id"], {str(a["id"]): 4, str(b["id"]): 4}
        )
        self.assertEqual(updated["status"], "received")
        self.assertIsNotNone(updated["received_at"])
        self.assertEqual(self.store.on_hand(a["id"]), 10)
        self.assertEqual(self.store.on_hand(b["id"]), 4)
        purchases = [
            m for m in self.store.list_movements(limit=100)
            if m["kind"] == "purchase"
        ]
        self.assertEqual(sum(m["qty_delta"] for m in purchases), 14)
        self.assertTrue(all(m["ref"] == f"PO-{po['id']}" for m in purchases))

    def test_receive_none_takes_all_remaining(self):
        supplier = self.add_supplier()
        a = self.add_product(supplier_id=supplier["id"])
        po = self.make_sent_po(supplier, [(a, 7)])
        services.receive_po(self.store, po["id"], {a["id"]: 2})
        updated = services.receive_po(self.store, po["id"])
        self.assertEqual(updated["status"], "received")
        self.assertEqual(self.store.on_hand(a["id"]), 7)

    def test_over_receive_rejected_without_writes(self):
        supplier = self.add_supplier()
        a = self.add_product(sku="AAA-001", supplier_id=supplier["id"])
        b = self.add_product(sku="BBB-001", supplier_id=supplier["id"])
        po = self.make_sent_po(supplier, [(a, 5), (b, 5)])
        with self.assertRaises(ValidationError):
            services.receive_po(self.store, po["id"], {a["id"]: 5, b["id"]: 6})
        # Even the valid item was not written.
        self.assertEqual(self.store.on_hand(a["id"]), 0)
        self.assertEqual(self.store.on_hand(b["id"]), 0)
        fresh = self.store.get_po(po["id"])
        self.assertEqual(fresh["status"], "sent")
        self.assertTrue(all(i["qty_received"] == 0 for i in fresh["items"]))

    def test_receive_wrong_status_and_bad_receipts(self):
        supplier = self.add_supplier()
        a = self.add_product(supplier_id=supplier["id"])
        other = self.add_product(sku="ZZZ-001")
        draft = self.store.create_po(
            supplier["id"],
            [{"product_id": a["id"], "qty_ordered": 3, "unit_cost_agorot": 100}],
        )
        with self.assertRaises(ConflictError):
            services.receive_po(self.store, draft["id"])
        self.store.set_po_status(draft["id"], "sent")
        for bad in ({}, {a["id"]: 0}, {a["id"]: -1}, {a["id"]: True},
                    {a["id"]: 1.5}, {other["id"]: 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    services.receive_po(self.store, draft["id"], bad)
        self.assertEqual(self.store.on_hand(a["id"]), 0)
        services.receive_po(self.store, draft["id"])
        with self.assertRaises(ConflictError):  # Already fully received
            services.receive_po(self.store, draft["id"])

    def test_mid_write_failure_rolls_back_everything(self):
        supplier = self.add_supplier()
        a = self.add_product(sku="AAA-001", supplier_id=supplier["id"])
        b = self.add_product(sku="BBB-001", supplier_id=supplier["id"])
        po = self.make_sent_po(supplier, [(a, 5), (b, 5)])
        # Real failure mid-write: a trigger that crashes the second product movement.
        self.store.conn.execute(
            "CREATE TRIGGER fail_second_receive BEFORE INSERT ON stock_movements"
            f" WHEN NEW.product_id = {int(b['id'])}"
            " BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
        self.store.conn.commit()
        try:
            with self.assertRaises(sqlite3.Error):
                services.receive_po(
                    self.store, po["id"], {a["id"]: 5, b["id"]: 5}
                )
        finally:
            self.store.conn.execute("DROP TRIGGER fail_second_receive")
            self.store.conn.commit()
        self.assertEqual(self.store.on_hand(a["id"]), 0)
        self.assertEqual(self.store.on_hand(b["id"]), 0)
        fresh = self.store.get_po(po["id"])
        self.assertEqual(fresh["status"], "sent")
        self.assertTrue(all(i["qty_received"] == 0 for i in fresh["items"]))
        # And after removing the failure, receiving works normally.
        updated = services.receive_po(self.store, po["id"])
        self.assertEqual(updated["status"], "received")


class SaleAndAdjustTests(ServicesCsvTestCase):
    def test_record_sale(self):
        product = self.add_product(opening=10, cost=123)
        movement = services.record_sale(self.store, product["id"], 3, ref="חשבונית 1")
        self.assertEqual(movement["kind"], "sale")
        self.assertEqual(movement["qty_delta"], -3)
        self.assertEqual(movement["unit_cost_agorot"], 123)
        self.assertEqual(movement["ref"], "חשבונית 1")
        self.assertEqual(self.store.on_hand(product["id"]), 7)

    def test_record_sale_rejections(self):
        product = self.add_product(opening=2)
        with self.assertRaises(InsufficientStockError):
            services.record_sale(self.store, product["id"], 3)
        for bad_qty in (0, -1, True, 1.0, "1"):
            with self.subTest(bad_qty=bad_qty):
                with self.assertRaises(ValidationError):
                    services.record_sale(self.store, product["id"], bad_qty)
        self.assertEqual(self.store.on_hand(product["id"]), 2)

    def test_adjust_stock(self):
        product = self.add_product(opening=10)
        self.assertIsNone(services.adjust_stock(self.store, product["id"], 10))
        down = services.adjust_stock(self.store, product["id"], 4, note="ספירה")
        self.assertEqual((down["kind"], down["qty_delta"]), ("count", -6))
        up = services.adjust_stock(self.store, product["id"], 9)
        self.assertEqual(up["qty_delta"], 5)
        self.assertEqual(self.store.on_hand(product["id"]), 9)
        with self.assertRaises(ValidationError):
            services.adjust_stock(self.store, product["id"], -1)


class AnalysisTests(ServicesCsvTestCase):
    def test_low_stock_order_and_suggestion(self):
        supplier = self.add_supplier()
        self.add_product(sku="LOW-001", supplier_id=supplier["id"],
                         reorder_point=10, reorder_qty=20, opening=3)
        self.add_product(sku="LOW-002", supplier_id=supplier["id"],
                         reorder_point=10, reorder_qty=4, opening=10)
        self.add_product(sku="OKK-001", supplier_id=supplier["id"],
                         reorder_point=10, reorder_qty=4, opening=11)
        inactive = self.add_product(sku="OFF-001", reorder_point=10, opening=0)
        self.store.deactivate_product(inactive["id"])

        rows = services.low_stock(self.store)
        self.assertEqual([r["sku"] for r in rows], ["LOW-001", "LOW-002"])
        self.assertEqual(rows[0]["on_hand"], 3)
        self.assertEqual(rows[0]["suggested_qty"], 20)  # max(20, 10-3+1)
        self.assertEqual(rows[1]["suggested_qty"], 4)   # max(4, 10-10+1)

    def test_reorder_plan_groups_and_estimate(self):
        supplier = self.add_supplier(name="ספק א", lead=6)
        self.add_product(sku="GRP-001", supplier_id=supplier["id"], cost=200,
                         reorder_point=10, reorder_qty=10, opening=0)
        self.add_product(sku="GRP-002", supplier_id=supplier["id"], cost=50,
                         reorder_point=5, reorder_qty=8, opening=5)
        self.add_product(sku="GRP-003", supplier_id=None, cost=100,
                         reorder_point=5, reorder_qty=5, opening=0)

        plan = services.reorder_plan(self.store)
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0]["supplier_name"], "ספק א")
        self.assertEqual(plan[0]["lead_time_days"], 6)
        self.assertEqual(len(plan[0]["items"]), 2)
        # GRP-001: max(10, 10-0+1)=11 units; GRP-002: max(8, 5-5+1)=8
        # 11*200 + 8*50
        self.assertEqual(plan[0]["est_total_agorot"], 2600)
        self.assertIsNone(plan[1]["supplier_id"])  # Undoubtedly always last
        self.assertEqual(plan[1]["supplier_name"], "ללא ספק")
        # GRP-003: max(5, 5-0+1)=6 units * 100
        self.assertEqual(plan[1]["est_total_agorot"], 600)

    def test_valuation(self):
        self.add_product(sku="VAL-001", category="משקאות", cost=100,
                         price=250, opening=10)
        self.add_product(sku="VAL-002", category="משקאות", cost=200,
                         price=300, opening=5)
        self.add_product(sku="VAL-003", category="חטיפים", cost=50,
                         price=90, opening=0)  # Out of stock — not counted
        inactive = self.add_product(sku="VAL-004", category="חטיפים",
                                    cost=999, price=999, opening=7)
        self.store.deactivate_product(inactive["id"])

        result = services.valuation(self.store)
        self.assertEqual(result["total_cost_agorot"], 10 * 100 + 5 * 200)
        self.assertEqual(result["total_retail_agorot"], 10 * 250 + 5 * 300)
        self.assertEqual(result["product_count"], 2)
        self.assertEqual(result["units"], 15)
        self.assertEqual(
            result["by_category"]["משקאות"],
            {"units": 15, "cost_agorot": 2000, "retail_agorot": 4000},
        )
        self.assertNotIn("חטיפים", result["by_category"])

    def test_dead_stock(self):
        today = datetime.date(2026, 4, 1)
        never = self.add_product(sku="DED-001", opening=5)
        boundary = self.add_product(sku="DED-002", opening=5)
        recent = self.add_product(sku="DED-003", opening=5)
        empty = self.add_product(sku="DED-004", opening=0)
        services.record_sale(self.store, boundary["id"], 1)
        services.record_sale(self.store, recent["id"], 1)
        # 2026-01-01 is exactly 90 days before 2026-04-01.
        self.store.conn.execute(
            "UPDATE stock_movements SET created_at = '2026-01-01T10:00:00+00:00'"
            " WHERE product_id = ? AND kind = 'sale'", (boundary["id"],),
        )
        self.store.conn.execute(
            "UPDATE stock_movements SET created_at = '2026-03-30T10:00:00+00:00'"
            " WHERE product_id = ? AND kind = 'sale'", (recent["id"],),
        )
        self.store.conn.commit()

        rows = services.dead_stock(self.store, days=90, today=today)
        self.assertEqual([r["sku"] for r in rows], ["DED-001"])
        self.assertIsNone(rows[0]["last_sale_at"])
        self.assertIsNone(rows[0]["days_since_sale"])
        self.assertEqual(rows[0]["on_hand"], 5)

        rows = services.dead_stock(self.store, days=89, today="2026-04-01")
        self.assertEqual([r["sku"] for r in rows], ["DED-001", "DED-002"])
        self.assertEqual(rows[1]["days_since_sale"], 90)
        self.assertNotIn(empty["sku"], [r["sku"] for r in rows])

    def test_po_totals(self):
        supplier = self.add_supplier()
        a = self.add_product(sku="POT-001", supplier_id=supplier["id"], cost=100)
        b = self.add_product(sku="POT-002", supplier_id=supplier["id"], cost=200)
        self.store.create_po(
            supplier["id"],
            [{"product_id": a["id"], "qty_ordered": 2, "unit_cost_agorot": 100}],
        )
        sent = self.make_sent_po(supplier, [(a, 3), (b, 1)])  # 3*100+1*200
        self.assertEqual(sent["total_agorot"], 500)

        totals = services.po_totals(self.store)
        self.assertEqual(totals["draft"], {"count": 1, "total_agorot": 200})
        self.assertEqual(totals["sent"], {"count": 1, "total_agorot": 500})
        self.assertEqual(totals["received"], {"count": 0, "total_agorot": 0})
        self.assertEqual(totals["cancelled"], {"count": 0, "total_agorot": 0})


class SeedDemoTests(ServicesCsvTestCase):
    def test_seed_demo_idempotent_and_marked(self):
        result = services.seed_demo(self.store)
        self.assertTrue(result["seeded"])
        self.assertEqual(result["suppliers"], 2)
        self.assertEqual(result["products"], 6)
        self.assertEqual(result["purchase_orders"], 1)

        suppliers = self.store.list_suppliers()
        products = self.store.list_products()
        self.assertEqual(len(suppliers), 2)
        self.assertEqual(len(products), 6)
        self.assertTrue(all(s["name"].startswith("דמו —") for s in suppliers))
        self.assertTrue(all(p["name"].startswith("דמו —") for p in products))
        po = self.store.get_po(result["po_id"])
        self.assertEqual(po["status"], "sent")
        self.assertTrue(services.low_stock(self.store))  # There is something to show in the demo

        again = services.seed_demo(self.store)
        self.assertFalse(again["seeded"])
        self.assertEqual(len(self.store.list_suppliers()), 2)
        self.assertEqual(len(self.store.list_products()), 6)
        self.assertEqual(len(self.store.list_pos()), 1)

    def test_seed_demo_refuses_non_empty_store(self):
        self.add_product()
        result = services.seed_demo(self.store)
        self.assertFalse(result["seeded"])
        self.assertEqual(len(self.store.list_products()), 1)
        self.assertEqual(len(self.store.list_suppliers()), 0)


class CsvTests(ServicesCsvTestCase):
    def test_products_suppliers_roundtrip(self):
        supplier = self.add_supplier(name="ספק מקור", lead=9)
        self.add_product(sku="RT-001", supplier_id=supplier["id"],
                         category="משקאות", cost=111, price=222,
                         reorder_point=3, reorder_qty=12, opening=8,
                         name="מוצר ראשון")
        inactive = self.add_product(sku="RT-002", category="חטיפים",
                                    cost=50, price=90, name="מוצר מושבת")
        self.store.deactivate_product(inactive["id"])

        suppliers_csv = io_csv.export_suppliers_csv(self.store)
        products_csv = io_csv.export_products_csv(self.store)
        self.assertTrue(products_csv.startswith(
            "sku,name,category,supplier_name,cost_agorot,price_agorot,"
            "reorder_point,reorder_qty,active,on_hand\n"
        ))

        other = self.make_store("other.db")
        self.assertEqual(
            io_csv.import_suppliers_csv(other, suppliers_csv),
            {"created": 1, "updated": 0, "errors": []},
        )
        self.assertEqual(
            io_csv.import_products_csv(other, products_csv),
            {"created": 2, "updated": 0, "errors": []},
        )
        imported = other.get_product_by_sku("RT-001")
        self.assertEqual(imported["name"], "מוצר ראשון")
        self.assertEqual(imported["category"], "משקאות")
        self.assertEqual(imported["cost_agorot"], 111)
        self.assertEqual(imported["price_agorot"], 222)
        self.assertEqual(imported["reorder_point"], 3)
        self.assertEqual(imported["reorder_qty"], 12)
        self.assertEqual(
            other.get_supplier(imported["supplier_id"])["name"], "ספק מקור"
        )
        # on_hand is exported as read-only — not imported as inventory.
        self.assertEqual(other.on_hand(imported["id"]), 0)
        self.assertFalse(other.get_product_by_sku("RT-002")["active"])

        # Re-import = update, not duplication.
        self.assertEqual(
            io_csv.import_products_csv(other, products_csv),
            {"created": 0, "updated": 2, "errors": []},
        )
        self.assertEqual(len(other.list_products()), 2)

    def test_import_products_creates_missing_supplier_and_updates(self):
        text = (
            "sku,name,category,supplier_name,cost_agorot,price_agorot,"
            "reorder_point,reorder_qty,active,on_hand\n"
            "NEW-001,מוצר חדש,כללי,ספק שלא היה,100,200,5,10,1,999\n"
        )
        result = io_csv.import_products_csv(self.store, text)
        self.assertEqual(result, {"created": 1, "updated": 0, "errors": []})
        product = self.store.get_product_by_sku("NEW-001")
        self.assertEqual(
            self.store.get_supplier(product["supplier_id"])["name"],
            "ספק שלא היה",
        )
        self.assertEqual(self.store.on_hand(product["id"]), 0)  # 999 ignored

        updated_text = text.replace(",200,", ",260,")
        result = io_csv.import_products_csv(self.store, updated_text)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(
            self.store.get_product_by_sku("NEW-001")["price_agorot"], 260
        )
        self.assertEqual(len(self.store.list_suppliers()), 1)

    def test_import_bad_rows_do_not_stop_import(self):
        text = (
            "sku,name,cost_agorot,price_agorot\n"
            "GOOD-001,תקין,100,200\n"          # Row 2
            "x,מקט קצר,100,200\n"              # Row 3 — invalid sku
            "BAD-001,מחיר שבור,abc,200\n"      # Row 4 — not a number
            "BAD-002,,100,200\n"               # Row 5 — empty name
            "BAD-003,שלילי,-5,200\n"           # Row 6 — negative agorot
            "GOOD-002,תקין שני,100,200\n"      # Line 7
        )
        result = io_csv.import_products_csv(self.store, text)
        self.assertEqual(result["created"], 2)
        self.assertEqual(result["updated"], 0)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4, 5, 6])
        self.assertTrue(all(e["error"] for e in result["errors"]))
        self.assertEqual(
            sorted(p["sku"] for p in self.store.list_products()),
            ["GOOD-001", "GOOD-002"],
        )

    def test_import_suppliers_upsert_and_bad_rows(self):
        text = (
            "name,contact_name,email,phone,lead_time_days,notes\n"
            "ספק אחד,איש,one@example.co.il,050-1111111,3,הערה\n"
            "ספק שבור,איש,not-an-email,050-2222222,3,\n"
            "ספק שני,איש,,050-3333333,7,\n"
        )
        result = io_csv.import_suppliers_csv(self.store, text)
        self.assertEqual(result["created"], 2)
        self.assertEqual([e["row"] for e in result["errors"]], [3])

        changed = text.replace("050-1111111", "050-9999999")
        result = io_csv.import_suppliers_csv(self.store, changed)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["updated"], 2)
        by_name = {s["name"]: s for s in self.store.list_suppliers()}
        self.assertEqual(by_name["ספק אחד"]["phone"], "050-9999999")
        self.assertEqual(by_name["ספק אחד"]["lead_time_days"], 3)
        self.assertEqual(len(by_name), 2)

    def test_import_missing_header(self):
        result = io_csv.import_products_csv(self.store, "foo,bar\n1,2\n")
        self.assertEqual(result["created"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 1)
        result = io_csv.import_suppliers_csv(self.store, "")
        self.assertEqual(result["errors"][0]["row"], 1)

    def test_formula_injection_escaped_on_export(self):
        supplier = self.add_supplier(name="@ספק מסוכן")
        self.add_product(sku="EVL-001", supplier_id=supplier["id"],
                         name="=2+2", category="+קטגוריה", opening=1)
        self.add_product(sku="EVL-002", name="-מוצר", category="@קטגוריה")
        self.store.add_movement(
            self.store.get_product_by_sku("EVL-001")["id"],
            "adjustment", 1, note="=cmd|calc",
        )

        products_csv = io_csv.export_products_csv(self.store)
        self.assertIn("'=2+2", products_csv)
        self.assertIn("'+קטגוריה", products_csv)
        self.assertIn("'-מוצר", products_csv)
        self.assertIn("'@קטגוריה", products_csv)
        self.assertIn("'@ספק מסוכן", products_csv)
        # No cell starts with a bare formula character.
        for row in csv.reader(io.StringIO(products_csv)):
            for cell in row:
                self.assertFalse(cell[:1] in ("=", "+", "@"), cell)

        movements_csv = io_csv.export_movements_csv(self.store)
        self.assertIn("'=cmd|calc", movements_csv)

    def test_import_preserves_legit_values(self):
        # A legitimate value starting with a formula character is kept as-is on import,
        # and protection is applied to it again on export.
        text = "sku,name\nLEG-001,=שם מוזר אבל לגיטימי\n"
        result = io_csv.import_products_csv(self.store, text)
        self.assertEqual(result["created"], 1)
        self.assertEqual(
            self.store.get_product_by_sku("LEG-001")["name"],
            "=שם מוזר אבל לגיטימי",
        )
        self.assertIn("'=שם מוזר", io_csv.export_products_csv(self.store))

    def test_export_movements(self):
        product = self.add_product(opening=10)
        services.record_sale(self.store, product["id"], 2, ref="מכירה 1")
        text = io_csv.export_movements_csv(self.store)
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sku"], "SKU-001")
        self.assertEqual(rows[0]["kind"], "purchase")
        self.assertEqual(rows[0]["qty_delta"], "10")
        self.assertEqual(rows[1]["kind"], "sale")
        self.assertEqual(rows[1]["qty_delta"], "-2")  # Number, not a formula
        self.assertEqual(rows[1]["ref"], "מכירה 1")


if __name__ == "__main__":
    unittest.main()
