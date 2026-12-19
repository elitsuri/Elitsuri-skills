"""StockDesk Pro domain + store tests (unittest, demo data only)."""

import unittest

from stockdesk import domain
from stockdesk.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StockDeskError,
    ValidationError,
)
from stockdesk.store import Store


class TestErrors(unittest.TestCase):
    def test_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError,
                    InsufficientStockError):
            self.assertTrue(issubclass(cls, StockDeskError))


class TestDomainValidation(unittest.TestCase):
    def test_sku_normalizes_to_uppercase(self):
        self.assertEqual(domain.validate_sku(" abc-1_x "), "ABC-1_X")
        self.assertEqual(domain.validate_sku("A" * 32), "A" * 32)
        self.assertEqual(domain.validate_sku("123"), "123")

    def test_sku_rejects_bad(self):
        for bad in ("", "AB", "A" * 33, "-ABC", "_ABC", "AB C", "אבג", "AB.C",
                    None, 123, True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    domain.validate_sku(bad)

    def test_require_text(self):
        self.assertEqual(domain.require_text("  דמו — שם  ", "name"), "דמו — שם")
        for bad in ("", "   ", None, 5, "x" * 201):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    domain.require_text(bad, "name")
        self.assertEqual(domain.require_text("x" * 5, "name", max_len=5), "xxxxx")

    def test_require_int_rejects_bool_float_str(self):
        self.assertEqual(domain.require_int(3, "qty"), 3)
        self.assertEqual(domain.require_int(-3, "qty"), -3)
        for bad in (True, False, 3.0, 3.5, "3", None, [3]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    domain.require_int(bad, "qty")

    def test_require_int_bounds(self):
        with self.assertRaises(ValidationError):
            domain.require_int(0, "qty", min_value=1)
        with self.assertRaises(ValidationError):
            domain.require_int(11, "qty", max_value=10)
        self.assertEqual(domain.require_int(10, "qty", 1, 10), 10)

    def test_validate_agorot(self):
        self.assertEqual(domain.validate_agorot(0), 0)
        self.assertEqual(domain.validate_agorot(150), 150)
        with self.assertRaises(ValidationError):
            domain.validate_agorot(-1)
        with self.assertRaises(ValidationError):
            domain.validate_agorot(0, allow_zero=False)
        with self.assertRaises(ValidationError):
            domain.validate_agorot(True)
        with self.assertRaises(ValidationError):
            domain.validate_agorot(9.99)

    def test_format_ils(self):
        self.assertEqual(domain.format_ils(123456), "1,234.56 ₪")
        self.assertEqual(domain.format_ils(0), "0.00 ₪")
        self.assertEqual(domain.format_ils(5), "0.05 ₪")
        self.assertEqual(domain.format_ils(100), "1.00 ₪")
        self.assertEqual(domain.format_ils(-123456), "-1,234.56 ₪")
        self.assertEqual(domain.format_ils(-50), "-0.50 ₪")
        with self.assertRaises(ValidationError):
            domain.format_ils(1.5)

    def test_validate_date(self):
        self.assertEqual(domain.validate_date("2026-02-28", "d"), "2026-02-28")
        self.assertEqual(domain.validate_date("2024-02-29", "d"), "2024-02-29")
        for bad in ("2026-02-29", "2026-13-01", "2026-00-10", "28/02/2026",
                    "2026-2-8", "", None, 20260228):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    domain.validate_date(bad, "d")

    def test_validate_email(self):
        self.assertEqual(domain.validate_email(""), "")
        self.assertEqual(domain.validate_email("   "), "")
        self.assertEqual(domain.validate_email(None), "")
        self.assertEqual(
            domain.validate_email(" demo@example.co.il "), "demo@example.co.il"
        )
        for bad in ("no-at.example.com", "a@b", "a b@c.com", "a@@c.com",
                    "@c.com", "a@c..com", "a@.com", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    domain.validate_email(bad)


class TestDomainLogic(unittest.TestCase):
    def test_po_transitions_full_matrix(self):
        allowed = {
            ("draft", "sent"), ("draft", "cancelled"),
            ("sent", "partially_received"), ("sent", "received"),
            ("sent", "cancelled"),
            ("partially_received", "received"),
            ("partially_received", "cancelled"),
        }
        for old in domain.PO_STATUSES:
            for new in domain.PO_STATUSES:
                with self.subTest(old=old, new=new):
                    self.assertEqual(
                        domain.po_transition_allowed(old, new),
                        (old, new) in allowed,
                    )
        self.assertFalse(domain.po_transition_allowed("bogus", "sent"))
        self.assertFalse(domain.po_transition_allowed("draft", "bogus"))

    def test_reorder_quantity(self):
        self.assertEqual(domain.reorder_quantity(10, 5, 20), 0)
        self.assertEqual(domain.reorder_quantity(6, 5, 20), 0)
        self.assertEqual(domain.reorder_quantity(5, 5, 20), 20)
        self.assertEqual(domain.reorder_quantity(0, 5, 3), 6)
        self.assertEqual(domain.reorder_quantity(2, 5, 0), 4)
        with self.assertRaises(ValidationError):
            domain.reorder_quantity(True, 5, 5)

    def test_margin_pct(self):
        self.assertEqual(domain.margin_pct(10000, 15000), 50.0)
        self.assertEqual(domain.margin_pct(10000, 10000), 0.0)
        self.assertEqual(domain.margin_pct(10000, 5000), -50.0)
        self.assertIsNone(domain.margin_pct(0, 5000))
        self.assertIsNone(domain.margin_pct(-100, 5000))


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def add_supplier(self, name="דמו — ספק א"):
        return self.store.add_supplier({"name": name})

    def add_product(self, sku="DEMO-001", **overrides):
        data = {"sku": sku, "name": "דמו — מוצר", "cost_agorot": 1000,
                "price_agorot": 1500}
        data.update(overrides)
        return self.store.add_product(data)


class TestSuppliers(StoreTestCase):
    def test_add_get_list_defaults(self):
        supplier = self.store.add_supplier({
            "name": " דמו — ספק א ", "email": "demo@example.com",
            "lead_time_days": 3,
        })
        self.assertEqual(supplier["name"], "דמו — ספק א")
        self.assertEqual(supplier["contact_name"], "")
        self.assertEqual(supplier["phone"], "")
        self.assertEqual(supplier["lead_time_days"], 3)
        self.assertTrue(supplier["created_at"].endswith("+00:00"))
        self.assertEqual(self.store.get_supplier(supplier["id"]), supplier)
        self.assertEqual(self.store.list_suppliers(), [supplier])

    def test_default_lead_time(self):
        self.assertEqual(self.add_supplier()["lead_time_days"], 7)

    def test_duplicate_name_conflict(self):
        self.add_supplier()
        with self.assertRaises(ConflictError):
            self.add_supplier()

    def test_validation(self):
        for bad in ({}, {"name": ""}, {"name": "דמו — x", "email": "bad"},
                    {"name": "דמו — x", "lead_time_days": -1},
                    {"name": "דמו — x", "lead_time_days": True},
                    {"name": "דמו — x", "unknown_field": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.store.add_supplier(bad)
        self.assertEqual(self.store.list_suppliers(), [])

    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.store.get_supplier(999)
        with self.assertRaises(ValidationError):
            self.store.get_supplier(True)


class TestProducts(StoreTestCase):
    def test_add_get_by_sku_list(self):
        supplier = self.add_supplier()
        product = self.add_product(sku="demo-001", supplier_id=supplier["id"],
                                   category="דמו — קטגוריה", reorder_point=5,
                                   reorder_qty=10)
        self.assertEqual(product["sku"], "DEMO-001")
        self.assertEqual(product["active"], 1)
        self.assertEqual(self.store.get_product(product["id"]), product)
        self.assertEqual(self.store.get_product_by_sku("demo-001"), product)
        self.assertEqual(self.store.list_products(), [product])

    def test_duplicate_sku_conflict_case_insensitive(self):
        self.add_product(sku="DEMO-001")
        with self.assertRaises(ConflictError):
            self.add_product(sku="demo-001")

    def test_validation(self):
        for bad in ({}, {"sku": "DEMO-1"}, {"sku": "x", "name": "דמו — מ"},
                    {"sku": "DEMO-1", "name": "דמו — מ", "cost_agorot": -5},
                    {"sku": "DEMO-1", "name": "דמו — מ", "price_agorot": 1.5},
                    {"sku": "DEMO-1", "name": "דמו — מ", "reorder_point": True},
                    {"sku": "DEMO-1", "name": "דמו — מ", "active": 2},
                    {"sku": "DEMO-1", "name": "דמו — מ", "bogus": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.store.add_product(bad)
        self.assertEqual(self.store.list_products(), [])

    def test_missing_supplier_not_found(self):
        with self.assertRaises(NotFoundError):
            self.add_product(supplier_id=999)

    def test_update_product(self):
        product = self.add_product()
        updated = self.store.update_product(
            product["id"], {"price_agorot": 2000, "name": "דמו — שם חדש"})
        self.assertEqual(updated["price_agorot"], 2000)
        self.assertEqual(updated["name"], "דמו — שם חדש")
        self.assertEqual(updated["cost_agorot"], 1000)
        # Empty dictionary = no change
        self.assertEqual(self.store.update_product(product["id"], {}), updated)
        with self.assertRaises(ValidationError):
            self.store.update_product(product["id"], {"id": 5})
        with self.assertRaises(ValidationError):
            self.store.update_product(product["id"], {"price_agorot": -1})
        with self.assertRaises(NotFoundError):
            self.store.update_product(999, {"price_agorot": 1})

    def test_update_sku_conflict(self):
        self.add_product(sku="DEMO-001")
        other = self.add_product(sku="DEMO-002")
        with self.assertRaises(ConflictError):
            self.store.update_product(other["id"], {"sku": "demo-001"})

    def test_deactivate_and_active_only(self):
        product = self.add_product()
        deactivated = self.store.deactivate_product(product["id"])
        self.assertEqual(deactivated["active"], 0)
        self.assertEqual(self.store.list_products(active_only=True), [])
        self.assertEqual(len(self.store.list_products()), 1)
        with self.assertRaises(NotFoundError):
            self.store.deactivate_product(999)

    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.store.get_product(999)
        with self.assertRaises(NotFoundError):
            self.store.get_product_by_sku("DEMO-404")


class TestMovements(StoreTestCase):
    def test_on_hand_and_movements(self):
        product = self.add_product()
        self.assertEqual(self.store.on_hand(product["id"]), 0)
        movement = self.store.add_movement(
            product["id"], "purchase", 10, unit_cost_agorot=1000,
            ref="דמו — חשבונית", note="דמו — הערה")
        self.assertEqual(movement["qty_delta"], 10)
        self.store.add_movement(product["id"], "sale", -3)
        self.assertEqual(self.store.on_hand(product["id"]), 7)
        movements = self.store.list_movements(product["id"])
        self.assertEqual([m["kind"] for m in movements], ["sale", "purchase"])
        self.assertEqual(len(self.store.list_movements()), 2)
        self.assertEqual(len(self.store.list_movements(limit=1)), 1)

    def test_negative_stock_rejected_without_write(self):
        product = self.add_product()
        self.store.add_movement(product["id"], "purchase", 5)
        before = self.store.list_movements()
        with self.assertRaises(InsufficientStockError):
            self.store.add_movement(product["id"], "sale", -6)
        self.assertEqual(self.store.on_hand(product["id"]), 5)
        self.assertEqual(self.store.list_movements(), before)

    def test_movement_validation(self):
        product = self.add_product()
        cases = [
            (product["id"], "bogus", 1),
            (product["id"], "sale", 0),
            (product["id"], "sale", True),
            (product["id"], "sale", -1.0),
        ]
        for args in cases:
            with self.subTest(args=args):
                with self.assertRaises(ValidationError):
                    self.store.add_movement(*args)
        with self.assertRaises(ValidationError):
            self.store.add_movement(product["id"], "purchase", 1,
                                    unit_cost_agorot=-1)
        with self.assertRaises(NotFoundError):
            self.store.add_movement(999, "purchase", 1)
        with self.assertRaises(NotFoundError):
            self.store.on_hand(999)
        self.assertEqual(self.store.list_movements(), [])


class TestPurchaseOrders(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.supplier = self.add_supplier()
        self.p1 = self.add_product(sku="DEMO-001", cost_agorot=1000)
        self.p2 = self.add_product(sku="DEMO-002", cost_agorot=2500)

    def create_po(self, **kwargs):
        items = kwargs.pop("items", [
            {"product_id": self.p1["id"], "qty_ordered": 4,
             "unit_cost_agorot": 900},
            {"product_id": self.p2["id"], "qty_ordered": 2,
             "unit_cost_agorot": 2500},
        ])
        return self.store.create_po(self.supplier["id"], items, **kwargs)

    def test_create_get_total(self):
        po = self.create_po(expected_date="2026-12-25", note="דמו — הזמנה")
        self.assertEqual(po["status"], "draft")
        self.assertEqual(po["expected_date"], "2026-12-25")
        self.assertIsNone(po["received_at"])
        self.assertEqual(len(po["items"]), 2)
        self.assertEqual(po["items"][0]["qty_received"], 0)
        self.assertEqual(po["total_agorot"], 4 * 900 + 2 * 2500)
        self.assertEqual(self.store.get_po(po["id"]), po)
        self.assertEqual(self.store.list_pos(), [po])
        self.assertEqual(self.store.list_pos(status="draft"), [po])
        self.assertEqual(self.store.list_pos(status="sent"), [])

    def test_create_defaults_unit_cost_from_product(self):
        po = self.create_po(items=[{"product_id": self.p1["id"],
                                    "qty_ordered": 3}])
        self.assertEqual(po["items"][0]["unit_cost_agorot"], 1000)
        self.assertEqual(po["total_agorot"], 3000)
        self.assertIsNone(po["expected_date"])

    def test_create_validation_no_partial_write(self):
        bad_calls = [
            (999, [{"product_id": self.p1["id"], "qty_ordered": 1}]),
            (self.supplier["id"], []),
            (self.supplier["id"], [{"product_id": self.p1["id"],
                                    "qty_ordered": 0}]),
            (self.supplier["id"], [{"product_id": self.p1["id"],
                                    "qty_ordered": True}]),
            (self.supplier["id"], [{"product_id": 999, "qty_ordered": 1}]),
            (self.supplier["id"], [{"product_id": self.p1["id"],
                                    "qty_ordered": 1,
                                    "unit_cost_agorot": -1}]),
            # Product duplication in the same order
            (self.supplier["id"], [
                {"product_id": self.p1["id"], "qty_ordered": 1},
                {"product_id": self.p1["id"], "qty_ordered": 2},
            ]),
        ]
        for supplier_id, items in bad_calls:
            with self.subTest(items=items):
                with self.assertRaises(StockDeskError):
                    self.store.create_po(supplier_id, items)
        with self.assertRaises(ValidationError):
            self.create_po(expected_date="2026-02-30")
        self.assertEqual(self.store.list_pos(), [])

    def test_status_transitions_enforced(self):
        po = self.create_po()
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "received")
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "draft")
        with self.assertRaises(ValidationError):
            self.store.set_po_status(po["id"], "bogus")
        po = self.store.set_po_status(po["id"], "sent")
        self.assertEqual(po["status"], "sent")
        po = self.store.set_po_status(po["id"], "partially_received")
        # Auditor finding: closing to received without actual full receipt is rejected;
        # Closure is done only via services.receive_po (tested there).
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "received")
        self.store.conn.execute(
            "UPDATE purchase_order_items SET qty_received = qty_ordered"
            " WHERE po_id = ?", (po["id"],))
        po = self.store.set_po_status(po["id"], "received")
        self.assertIsNotNone(po["received_at"])
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "cancelled")

    def test_cancel_paths(self):
        po = self.create_po()
        self.assertEqual(
            self.store.set_po_status(po["id"], "cancelled")["status"],
            "cancelled")
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "sent")

    def test_get_missing_and_bad_status_filter(self):
        with self.assertRaises(NotFoundError):
            self.store.get_po(999)
        with self.assertRaises(ValidationError):
            self.store.list_pos(status="bogus")


class TestStoreInfrastructure(StoreTestCase):
    def test_init_schema_idempotent_and_foreign_keys(self):
        self.store.init_schema()
        self.store.init_schema()
        fk = self.store.conn.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(fk, 1)

    def test_context_manager_and_close_idempotent(self):
        with Store(":memory:") as store:
            store.add_supplier({"name": "דמו — ספק"})
        store.close()  # Safe double closure
        with self.assertRaises(StockDeskError):
            store.list_suppliers()

    def test_outer_transaction_rolls_back_inner_calls(self):
        product = self.add_product()
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_movement(product["id"], "purchase", 5)
                raise RuntimeError("דמו — כשל מדומה")
        self.assertEqual(self.store.on_hand(product["id"]), 0)
        self.assertEqual(self.store.list_movements(), [])


if __name__ == "__main__":
    unittest.main()
