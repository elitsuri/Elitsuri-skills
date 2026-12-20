import unittest
from datetime import date, timedelta

from helpers import future_date, make_product, make_service
from petdesk.errors import ConflictError, NotFoundError, ValidationError


def iso(days):
    return (date.today() + timedelta(days=days)).isoformat()


class SupplierProductTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_supplier_crud_and_unique(self):
        sup = self.s.add_supplier("PetSupply Ltd", lead_time_days=3)
        self.assertEqual(sup["lead_time_days"], 3)
        with self.assertRaises(ConflictError):
            self.s.add_supplier("PetSupply Ltd")
        updated = self.s.update_supplier(sup["id"], phone="03-5551234")
        self.assertEqual(updated["phone"], "03-5551234")
        self.assertEqual(len(self.s.list_suppliers(active_only=True)), 1)

    def test_product_defaults_and_margin(self):
        p = make_product(self.s, stock=0, price=10000, cost=6000)
        self.assertEqual(p["stock_qty"], 0)
        self.assertEqual(p["margin_percent_x100"], 4000)

    def test_product_sku_unique(self):
        make_product(self.s, sku="DF-12", stock=0)
        with self.assertRaises(ConflictError):
            make_product(self.s, sku="DF-12", stock=0)
        # Empty SKUs may repeat.
        make_product(self.s, sku="", stock=0)
        make_product(self.s, sku="", stock=0)

    def test_product_validation(self):
        with self.assertRaises(ValidationError):
            self.s.add_product("X", category="spaceships")
        with self.assertRaises(ValidationError):
            self.s.add_product("X", price_cents=-5)
        with self.assertRaises(ValidationError):
            self.s.add_product("X", sku="bad sku!")
        with self.assertRaises(NotFoundError):
            self.s.add_product("X", supplier_id=999)

    def test_product_update(self):
        p = make_product(self.s, stock=0)
        updated = self.s.update_product(p["id"], price_cents=12000)
        self.assertEqual(updated["price_cents"], 12000)
        with self.assertRaises(ValidationError):
            self.s.update_product(p["id"], color="red")

    def test_list_products_category_filter(self):
        make_product(self.s, category="dry_food", stock=0)
        make_product(self.s, category="toys", stock=0)
        self.assertEqual(len(self.s.list_products(category="toys")), 1)


class BatchFefoTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.p = make_product(self.s, stock=0, low_stock_qty=5)

    def test_receive_batch_expiry_default(self):
        batch = self.s.receive_batch(self.p["id"], 10)
        self.assertEqual(batch["qty_remaining"], 10)
        product = self.s.get_product(self.p["id"])
        self.assertEqual(product["sellable_qty"], 10)
        self.assertIsNotNone(product["next_expiry"])

    def test_receive_validation(self):
        with self.assertRaises(ValidationError):
            self.s.receive_batch(self.p["id"], 0)
        with self.assertRaises(ValidationError):
            self.s.receive_batch(self.p["id"], 5, received_on=iso(10),
                                 expires_on=iso(5))

    def test_fefo_consumption_order(self):
        late = self.s.receive_batch(self.p["id"], 10, expires_on=iso(90),
                                    lot_code="LATE")
        early = self.s.receive_batch(self.p["id"], 10, expires_on=iso(10),
                                     lot_code="EARLY")
        self.s.pos_sale([{"product_id": self.p["id"], "qty": 12}])
        batches = {b["id"]: b for b in
                   self.s.list_batches(self.p["id"], include_empty=True)}
        self.assertEqual(batches[early["id"]]["qty_remaining"], 0)
        self.assertEqual(batches[late["id"]]["qty_remaining"], 8)

    def test_expired_stock_not_sellable(self):
        self.s.receive_batch(self.p["id"], 5, received_on=iso(-100),
                             expires_on=iso(-1))
        product = self.s.get_product(self.p["id"])
        self.assertEqual(product["expired_qty"], 5)
        self.assertEqual(product["sellable_qty"], 0)
        with self.assertRaises(ConflictError) as ctx:
            self.s.pos_sale([{"product_id": self.p["id"], "qty": 1}])
        self.assertIn("expired", str(ctx.exception))

    def test_expiry_day_itself_sellable(self):
        self.s.receive_batch(self.p["id"], 3, expires_on=iso(0))
        inv = self.s.pos_sale([{"product_id": self.p["id"], "qty": 3}])
        self.assertEqual(inv["status"], "paid")

    def test_insufficient_stock_rolls_back(self):
        self.s.receive_batch(self.p["id"], 2, expires_on=iso(30))
        other = make_product(self.s, stock=10)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": other["id"], "qty": 1},
                             {"product_id": self.p["id"], "qty": 5}])
        # Nothing was consumed or invoiced.
        self.assertEqual(self.s.get_product(other["id"])["stock_qty"], 10)
        self.assertEqual(self.s.list_invoices(), [])

    def test_movements_audited(self):
        self.s.receive_batch(self.p["id"], 10, expires_on=iso(30))
        self.s.pos_sale([{"product_id": self.p["id"], "qty": 4}])
        moves = self.s.list_movements(self.p["id"])
        kinds = [m["kind"] for m in moves]
        self.assertIn("receipt", kinds)
        self.assertIn("sale", kinds)
        sale_move = [m for m in moves if m["kind"] == "sale"][0]
        self.assertEqual(sale_move["delta_qty"], -4)
        self.assertEqual(sale_move["balance_after_qty"], 6)
        self.assertIsNotNone(sale_move["ref_id"])

    def test_waste_specific_batch(self):
        batch = self.s.receive_batch(self.p["id"], 10, expires_on=iso(30),
                                     unit_cost_cents=500)
        records = self.s.record_waste(self.p["id"], 3, reason="damaged",
                                      batch_id=batch["id"])
        self.assertEqual(records[0]["cost_cents"], 1500)
        self.assertEqual(self.s.get_product(self.p["id"])["stock_qty"], 7)

    def test_waste_fefo_including_expired(self):
        self.s.receive_batch(self.p["id"], 4, received_on=iso(-50),
                             expires_on=iso(-1))
        self.s.receive_batch(self.p["id"], 10, expires_on=iso(30))
        self.s.record_waste(self.p["id"], 5, reason="expired")
        product = self.s.get_product(self.p["id"])
        self.assertEqual(product["expired_qty"], 0)
        self.assertEqual(product["sellable_qty"], 9)

    def test_waste_validation(self):
        self.s.receive_batch(self.p["id"], 2)
        with self.assertRaises(ConflictError):
            self.s.record_waste(self.p["id"], 5)
        with self.assertRaises(ValidationError):
            self.s.record_waste(self.p["id"], 1, reason="aliens")
        other = make_product(self.s, stock=5)
        batch = self.s.list_batches(other["id"])[0]
        with self.assertRaises(ValidationError):
            self.s.record_waste(self.p["id"], 1, batch_id=batch["id"])

    def test_write_off_expired(self):
        self.s.receive_batch(self.p["id"], 4, received_on=iso(-50),
                             expires_on=iso(-2))
        self.s.receive_batch(self.p["id"], 6, expires_on=iso(30))
        written = self.s.write_off_expired()
        self.assertEqual(sum(w["qty"] for w in written), 4)
        self.assertEqual(self.s.get_product(self.p["id"])["stock_qty"], 6)
        self.assertEqual(self.s.write_off_expired(), [])

    def test_adjust_stock(self):
        self.s.adjust_stock(self.p["id"], 7, reason="count found")
        self.assertEqual(self.s.get_product(self.p["id"])["stock_qty"], 7)
        self.s.adjust_stock(self.p["id"], -2, reason="shrinkage")
        self.assertEqual(self.s.get_product(self.p["id"])["stock_qty"], 5)
        with self.assertRaises(ValidationError):
            self.s.adjust_stock(self.p["id"], 0)
        with self.assertRaises(ConflictError):
            self.s.adjust_stock(self.p["id"], -99)

    def test_low_stock_and_expiring(self):
        self.s.receive_batch(self.p["id"], 5, expires_on=iso(10))
        self.assertIn(self.p["id"],
                      [p["id"] for p in self.s.low_stock()])
        expiring = self.s.expiring_batches(30)
        self.assertEqual(len(expiring), 1)
        self.assertEqual(expiring[0]["product_name"], self.p["name"])
        self.assertEqual(self.s.expiring_batches(5), [])
        self.assertEqual(self.s.expired_batches(), [])


class PurchaseOrderTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.sup = self.s.add_supplier("Supplier A", lead_time_days=4)
        self.p1 = make_product(self.s, stock=0, cost=5000)
        self.p2 = make_product(self.s, stock=0, cost=3000)

    def make_po(self):
        return self.s.create_purchase_order(
            self.sup["id"],
            [{"product_id": self.p1["id"], "qty": 10},
             {"product_id": self.p2["id"], "qty": 5,
              "unit_cost_cents": 2800}])

    def test_create_po_totals_and_expected(self):
        po = self.make_po()
        self.assertEqual(po["status"], "draft")
        self.assertEqual(po["total_cost_cents"], 10 * 5000 + 5 * 2800)
        self.assertEqual(po["expected_on"],
                         (date.today() + timedelta(days=4)).isoformat())
        self.assertEqual(len(po["lines"]), 2)

    def test_po_validation(self):
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(self.sup["id"], [])
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(
                self.sup["id"],
                [{"product_id": self.p1["id"], "qty": 1},
                 {"product_id": self.p1["id"], "qty": 2}])
        with self.assertRaises(NotFoundError):
            self.s.create_purchase_order(999,
                                         [{"product_id": self.p1["id"],
                                           "qty": 1}])

    def test_po_lifecycle_partial_then_full(self):
        po = self.make_po()
        with self.assertRaises(ConflictError):
            self.s.receive_purchase_order(
                po["id"], [{"product_id": self.p1["id"], "qty": 1}])
        po = self.s.order_purchase_order(po["id"])
        self.assertEqual(po["status"], "ordered")
        po = self.s.receive_purchase_order(
            po["id"], [{"product_id": self.p1["id"], "qty": 4}])
        self.assertEqual(po["status"], "partially_received")
        self.assertEqual(self.s.get_product(self.p1["id"])["stock_qty"], 4)
        po = self.s.receive_purchase_order(
            po["id"], [{"product_id": self.p1["id"], "qty": 6},
                       {"product_id": self.p2["id"], "qty": 5}])
        self.assertEqual(po["status"], "received")
        self.assertEqual(po["received_cost_cents"], po["total_cost_cents"])
        with self.assertRaises(ConflictError):
            self.s.receive_purchase_order(
                po["id"], [{"product_id": self.p1["id"], "qty": 1}])

    def test_po_over_receipt_blocked(self):
        po = self.s.order_purchase_order(self.make_po()["id"])
        with self.assertRaises(ConflictError):
            self.s.receive_purchase_order(
                po["id"], [{"product_id": self.p1["id"], "qty": 11}])
        with self.assertRaises(ValidationError):
            other = make_product(self.s, stock=0)
            self.s.receive_purchase_order(
                po["id"], [{"product_id": other["id"], "qty": 1}])

    def test_po_cancel(self):
        po = self.make_po()
        po = self.s.cancel_purchase_order(po["id"])
        self.assertEqual(po["status"], "cancelled")
        with self.assertRaises(ConflictError):
            self.s.order_purchase_order(po["id"])

    def test_po_received_batch_cost_and_expiry(self):
        po = self.s.order_purchase_order(self.make_po()["id"])
        self.s.receive_purchase_order(
            po["id"], [{"product_id": self.p2["id"], "qty": 5,
                        "expires_on": iso(60), "lot_code": "L9"}])
        batch = self.s.list_batches(self.p2["id"])[0]
        self.assertEqual(batch["unit_cost_cents"], 2800)
        self.assertEqual(batch["expires_on"], iso(60))
        self.assertEqual(batch["lot_code"], "L9")
        self.assertEqual(batch["purchase_order_id"], po["id"])

    def test_list_purchase_orders_filter(self):
        self.make_po()
        self.assertEqual(len(self.s.list_purchase_orders(status="draft")), 1)
        self.assertEqual(len(self.s.list_purchase_orders(status="ordered")),
                         0)


if __name__ == "__main__":
    unittest.main()
