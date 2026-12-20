import unittest
from datetime import date, timedelta

from helpers import make_arrangement, make_customer, make_service, make_variety
from floristdesk.errors import ConflictError, NotFoundError, ValidationError

TODAY = date.today()


class SupplierTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_list(self):
        sup = self.s.add_supplier("Market", phone="050-1111111")
        self.assertEqual([x["id"] for x in self.s.list_suppliers()],
                         [sup["id"]])

    def test_duplicate_name_conflict(self):
        self.s.add_supplier("Market")
        with self.assertRaises(ConflictError):
            self.s.add_supplier("Market")

    def test_bad_email(self):
        with self.assertRaises(ValidationError):
            self.s.add_supplier("Market", email="nope")

    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.s.get_supplier(999)

    def test_deactivate(self):
        sup = self.s.add_supplier("Market")
        self.s.deactivate_supplier(sup["id"])
        self.assertEqual(self.s.list_suppliers(active_only=True), [])


class VarietyBatchTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_receive_creates_batch_with_expiry(self):
        v = make_variety(self.s, stock=0, default_shelf_life_days=7)
        batch = self.s.receive_batch(v["id"], 50, received_on=TODAY)
        self.assertEqual(batch["expires_on"],
                         (TODAY + timedelta(days=7)).isoformat())
        self.assertEqual(batch["qty_remaining"], 50)

    def test_stock_and_usable(self):
        v = make_variety(self.s, stock=80)
        got = self.s.get_variety(v["id"])
        self.assertEqual(got["stock_stems"], 80)
        self.assertEqual(got["usable_stems"], 80)

    def test_expired_not_usable(self):
        v = make_variety(self.s, stock=0)
        self.s.receive_batch(v["id"], 30,
                             received_on=TODAY - timedelta(days=30),
                             shelf_life_days=7)
        got = self.s.get_variety(v["id"])
        self.assertEqual(got["stock_stems"], 30)
        self.assertEqual(got["usable_stems"], 0)

    def test_expiry_day_itself_usable(self):
        v = make_variety(self.s, stock=0)
        self.s.receive_batch(v["id"], 10,
                             received_on=TODAY - timedelta(days=7),
                             shelf_life_days=7)
        self.assertEqual(self.s.usable_stems(v["id"], on=TODAY), 10)

    def test_day_after_expiry_not_usable(self):
        v = make_variety(self.s, stock=0)
        self.s.receive_batch(v["id"], 10,
                             received_on=TODAY - timedelta(days=8),
                             shelf_life_days=7)
        self.assertEqual(self.s.usable_stems(v["id"], on=TODAY), 0)

    def test_receive_zero_rejected(self):
        v = make_variety(self.s, stock=0)
        with self.assertRaises(ValidationError):
            self.s.receive_batch(v["id"], 0)

    def test_receive_missing_variety(self):
        with self.assertRaises(NotFoundError):
            self.s.receive_batch(999, 10)

    def test_duplicate_variety_color_conflict(self):
        self.s.add_variety("Rose", color="red")
        with self.assertRaises(ConflictError):
            self.s.add_variety("Rose", color="red")

    def test_same_name_different_color_ok(self):
        self.s.add_variety("Rose", color="red")
        self.s.add_variety("Rose", color="white")
        self.assertEqual(len(self.s.list_varieties()), 2)

    def test_update_variety(self):
        v = make_variety(self.s, stock=0)
        updated = self.s.update_variety(v["id"], stem_cost_cents=999,
                                        low_stock_stems=5)
        self.assertEqual(updated["stem_cost_cents"], 999)
        self.assertEqual(updated["low_stock_stems"], 5)

    def test_update_unknown_field(self):
        v = make_variety(self.s, stock=0)
        with self.assertRaises(ValidationError):
            self.s.update_variety(v["id"], name="New")

    def test_batch_list_fefo_order(self):
        v = make_variety(self.s, stock=0)
        late = self.s.receive_batch(v["id"], 10, received_on=TODAY,
                                    shelf_life_days=10)
        early = self.s.receive_batch(v["id"], 10, received_on=TODAY,
                                     shelf_life_days=3)
        batches = self.s.list_batches(variety_id=v["id"])
        self.assertEqual([b["id"] for b in batches],
                         [early["id"], late["id"]])

    def test_batch_list_expiring_window(self):
        v = make_variety(self.s, stock=0)
        self.s.receive_batch(v["id"], 10, received_on=TODAY,
                             shelf_life_days=2)
        self.s.receive_batch(v["id"], 10, received_on=TODAY,
                             shelf_life_days=20)
        soon = self.s.list_batches(expiring_within_days=3)
        self.assertEqual(len(soon), 1)


class FefoTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.v = make_variety(self.s, stock=0)
        self.early = self.s.receive_batch(
            self.v["id"], 10, received_on=TODAY - timedelta(days=2),
            shelf_life_days=5)
        self.late = self.s.receive_batch(
            self.v["id"], 10, received_on=TODAY, shelf_life_days=9)

    def test_consume_takes_earliest_expiry_first(self):
        result = self.s.consume_stems(self.v["id"], 12)
        self.assertEqual(result["allocations"][0]["batch_id"],
                         self.early["id"])
        self.assertEqual(result["allocations"][0]["stems"], 10)
        self.assertEqual(result["allocations"][1]["stems"], 2)
        self.assertEqual(self.s.get_batch(self.late["id"])["qty_remaining"],
                         8)

    def test_consume_exact_stock(self):
        self.s.consume_stems(self.v["id"], 20)
        self.assertEqual(self.s.stock_stems(self.v["id"]), 0)

    def test_consume_too_much_conflict_and_no_write(self):
        with self.assertRaises(ConflictError):
            self.s.consume_stems(self.v["id"], 21)
        self.assertEqual(self.s.stock_stems(self.v["id"]), 20)

    def test_consume_skips_expired(self):
        s = make_service()
        v = make_variety(s, stock=0)
        s.receive_batch(v["id"], 10, received_on=TODAY - timedelta(days=30),
                        shelf_life_days=7)
        fresh = s.receive_batch(v["id"], 10, received_on=TODAY)
        result = s.consume_stems(v["id"], 5)
        self.assertEqual(result["allocations"][0]["batch_id"], fresh["id"])

    def test_consume_only_expired_fails(self):
        s = make_service()
        v = make_variety(s, stock=0)
        s.receive_batch(v["id"], 10, received_on=TODAY - timedelta(days=30),
                        shelf_life_days=7)
        with self.assertRaises(ConflictError):
            s.consume_stems(v["id"], 1)

    def test_movements_audited_with_balance(self):
        self.s.consume_stems(self.v["id"], 12, reason="test")
        movements = self.s.list_movements(variety_id=self.v["id"])
        deltas = sorted(m["delta_stems"] for m in movements)
        self.assertEqual(deltas, [-10, -2, 10, 10])
        latest = movements[0]
        self.assertEqual(latest["balance_after_stems"], 8)

    def test_adjust_batch_up_and_down(self):
        batch = self.s.adjust_batch(self.early["id"], -3, reason="count")
        self.assertEqual(batch["qty_remaining"], 7)
        batch = self.s.adjust_batch(self.early["id"], 2, reason="found")
        self.assertEqual(batch["qty_remaining"], 9)

    def test_adjust_below_zero_conflict(self):
        with self.assertRaises(ConflictError):
            self.s.adjust_batch(self.early["id"], -11)

    def test_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.s.adjust_batch(self.early["id"], 0)


class WasteAlertTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.v = make_variety(self.s, stock=100, cost=200,
                              low_stock_stems=20)

    def test_record_waste_fefo_cost(self):
        waste = self.s.record_waste(self.v["id"], 10, reason="wilted")
        self.assertEqual(waste["cost_cents"], 2000)
        self.assertEqual(self.s.stock_stems(self.v["id"]), 90)

    def test_waste_specific_batch(self):
        batches = self.s.list_batches(variety_id=self.v["id"])
        waste = self.s.record_waste(self.v["id"], 5, reason="damaged",
                                    batch_id=batches[0]["id"])
        self.assertEqual(waste["batch_id"], batches[0]["id"])

    def test_waste_wrong_variety_batch(self):
        other = make_variety(self.s, stock=10)
        batch = self.s.list_batches(variety_id=other["id"])[0]
        with self.assertRaises(ValidationError):
            self.s.record_waste(self.v["id"], 1, batch_id=batch["id"])

    def test_waste_more_than_stock(self):
        with self.assertRaises(ConflictError):
            self.s.record_waste(self.v["id"], 101)

    def test_waste_bad_reason(self):
        with self.assertRaises(ValidationError):
            self.s.record_waste(self.v["id"], 1, reason="stolen")

    def test_waste_expired_batch_allowed(self):
        s = make_service()
        v = make_variety(s, stock=0)
        s.receive_batch(v["id"], 10, received_on=TODAY - timedelta(days=30),
                        shelf_life_days=7)
        waste = s.record_waste(v["id"], 10, reason="expired")
        self.assertEqual(waste["stems"], 10)
        self.assertEqual(s.stock_stems(v["id"]), 0)

    def test_low_stock_alert(self):
        self.s.consume_stems(self.v["id"], 85)
        alerts = self.s.stock_alerts()
        self.assertEqual([a["variety_id"] for a in alerts["low_stock"]],
                         [self.v["id"]])

    def test_no_low_stock_alert_when_healthy(self):
        self.assertEqual(self.s.stock_alerts()["low_stock"], [])

    def test_expiring_soon_alert(self):
        s = make_service()
        v = make_variety(s, stock=0)
        s.receive_batch(v["id"], 10, received_on=TODAY, shelf_life_days=1)
        alerts = s.stock_alerts(expiring_within_days=2)
        self.assertEqual(len(alerts["expiring_soon"]), 1)
        self.assertGreater(alerts["expiring_soon"][0]["value_at_risk_cents"],
                           0)

    def test_expired_alert(self):
        s = make_service()
        v = make_variety(s, stock=0)
        s.receive_batch(v["id"], 10, received_on=TODAY - timedelta(days=30),
                        shelf_life_days=7)
        self.assertEqual(len(s.stock_alerts()["expired"]), 1)


class PurchaseOrderTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.supplier = self.s.add_supplier("Market")
        self.v1 = make_variety(self.s, stock=0, cost=300)
        self.v2 = make_variety(self.s, stock=0, cost=500)

    def make_po(self):
        return self.s.create_purchase_order(self.supplier["id"], [
            {"variety_id": self.v1["id"], "stems": 100},
            {"variety_id": self.v2["id"], "stems": 40,
             "unit_cost_cents": 450}])

    def test_create_totals(self):
        po = self.make_po()
        self.assertEqual(po["total_cost_cents"], 100 * 300 + 40 * 450)
        self.assertEqual(po["status"], "draft")

    def test_create_no_lines(self):
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(self.supplier["id"], [])

    def test_create_duplicate_variety(self):
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(self.supplier["id"], [
                {"variety_id": self.v1["id"], "stems": 1},
                {"variety_id": self.v1["id"], "stems": 2}])

    def test_receive_all_creates_batches(self):
        po = self.make_po()
        result = self.s.receive_purchase_order(po["id"])
        self.assertEqual(result["status"], "received")
        self.assertEqual(len(result["created_batch_ids"]), 2)
        self.assertEqual(self.s.stock_stems(self.v1["id"]), 100)
        batch = self.s.get_batch(result["created_batch_ids"][0])
        self.assertEqual(batch["purchase_order_id"], po["id"])

    def test_partial_receive_then_rest(self):
        po = self.make_po()
        result = self.s.receive_purchase_order(
            po["id"], {self.v1["id"]: 60})
        self.assertEqual(result["status"], "partially_received")
        result = self.s.receive_purchase_order(po["id"])
        self.assertEqual(result["status"], "received")
        self.assertEqual(self.s.stock_stems(self.v1["id"]), 100)

    def test_receive_too_much(self):
        po = self.make_po()
        with self.assertRaises(ConflictError):
            self.s.receive_purchase_order(po["id"], {self.v1["id"]: 101})
        self.assertEqual(self.s.stock_stems(self.v1["id"]), 0)

    def test_receive_variety_not_on_po(self):
        po = self.make_po()
        other = make_variety(self.s, stock=0)
        with self.assertRaises(ValidationError):
            self.s.receive_purchase_order(po["id"], {other["id"]: 1})

    def test_receive_twice_conflict(self):
        po = self.make_po()
        self.s.receive_purchase_order(po["id"])
        with self.assertRaises(ConflictError):
            self.s.receive_purchase_order(po["id"])

    def test_mark_ordered_then_receive(self):
        po = self.make_po()
        self.assertEqual(self.s.mark_purchase_order_ordered(po["id"])
                         ["status"], "ordered")
        self.assertEqual(self.s.receive_purchase_order(po["id"])["status"],
                         "received")

    def test_cancel_draft(self):
        po = self.make_po()
        self.assertEqual(self.s.cancel_purchase_order(po["id"])["status"],
                         "cancelled")

    def test_cancel_after_partial_receive_conflict(self):
        po = self.make_po()
        self.s.receive_purchase_order(po["id"], {self.v1["id"]: 1})
        with self.assertRaises(ConflictError):
            self.s.cancel_purchase_order(po["id"])


class ArrangementTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_cost_and_margin(self):
        arrangement = make_arrangement(self.s, price=11800, stems=10,
                                       stock=100)
        # variety cost defaults to 300/stem in helper
        self.assertEqual(arrangement["cost_cents"], 3000)
        self.assertEqual(arrangement["net_price_cents"], 10000)
        self.assertEqual(arrangement["margin_percent_x100"], 7000)

    def test_addon_in_cost(self):
        arrangement = make_arrangement(self.s, price=20000, stems=10)
        vase = self.s.add_addon("Vase", kind="vase", cost_cents=1200,
                                price_cents=3900)
        updated = self.s.set_arrangement_addon(arrangement["id"],
                                               vase["id"], 1)
        self.assertEqual(updated["cost_cents"], 3000 + 1200)

    def test_recipe_replace_and_remove(self):
        arrangement = make_arrangement(self.s, stems=10)
        updated = self.s.set_recipe_line(arrangement["id"],
                                         arrangement["variety_id"], 5)
        self.assertEqual(updated["recipe"][0]["stems"], 5)
        updated = self.s.set_recipe_line(arrangement["id"],
                                         arrangement["variety_id"], 0)
        self.assertEqual(updated["recipe"], [])

    def test_availability(self):
        arrangement = make_arrangement(self.s, stems=12, stock=100)
        availability = self.s.arrangement_availability(arrangement["id"])
        self.assertEqual(availability["makeable"], 8)

    def test_availability_no_recipe(self):
        arrangement = make_arrangement(self.s, with_recipe=False)
        availability = self.s.arrangement_availability(arrangement["id"])
        self.assertFalse(availability["has_recipe"])
        self.assertEqual(availability["makeable"], 0)

    def test_price_update(self):
        arrangement = make_arrangement(self.s, price=10000)
        updated = self.s.update_arrangement_price(arrangement["id"], 15000)
        self.assertEqual(updated["price_cents"], 15000)

    def test_duplicate_name_conflict(self):
        self.s.add_arrangement("Bouquet", price_cents=1000)
        with self.assertRaises(ConflictError):
            self.s.add_arrangement("Bouquet", price_cents=1000)

    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.s.add_arrangement("X", category="spaceship")


class CustomerOccasionTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_retail_credit_limit_rejected(self):
        with self.assertRaises(ValidationError):
            make_customer(self.s, credit_limit_cents=1000)

    def test_duplicate_phone_conflict(self):
        make_customer(self.s, phone="050-1234567")
        with self.assertRaises(ConflictError):
            make_customer(self.s, "Other", phone="0501234567")

    def test_corporate_customer(self):
        corp = make_customer(self.s, kind="corporate",
                             credit_limit_cents=500000)
        self.assertEqual(corp["outstanding_cents"], 0)

    def test_update_customer(self):
        customer = make_customer(self.s)
        updated = self.s.update_customer(customer["id"],
                                         discount_percent=10)
        self.assertEqual(updated["discount_percent"], 10)

    def test_occasion_upcoming(self):
        customer = make_customer(self.s)
        soon = TODAY + timedelta(days=5)
        self.s.add_occasion(customer["id"], kind="birthday",
                            recipient_name="Mom", month=soon.month,
                            day=soon.day, remind_days_before=7)
        upcoming = self.s.upcoming_occasions(within_days=14)
        self.assertEqual(len(upcoming), 1)
        self.assertEqual(upcoming[0]["days_until"], 5)
        self.assertTrue(upcoming[0]["reminder_due"])

    def test_occasion_outside_window(self):
        customer = make_customer(self.s)
        far = TODAY + timedelta(days=60)
        self.s.add_occasion(customer["id"], month=far.month, day=far.day)
        self.assertEqual(self.s.upcoming_occasions(within_days=14), [])

    def test_occasion_invalid_date(self):
        customer = make_customer(self.s)
        with self.assertRaises(ValidationError):
            self.s.add_occasion(customer["id"], month=2, day=30)

    def test_occasion_feb29_allowed(self):
        customer = make_customer(self.s)
        occasion = self.s.add_occasion(customer["id"], month=2, day=29)
        self.assertEqual(occasion["day"], 29)

    def test_occasion_wraps_year(self):
        customer = make_customer(self.s)
        self.s.add_occasion(customer["id"], month=1, day=5)
        upcoming = self.s.upcoming_occasions(
            within_days=30, on=date(TODAY.year, 12, 20))
        self.assertEqual(upcoming[0]["next_on"],
                         f"{TODAY.year + 1}-01-05")


if __name__ == "__main__":
    unittest.main()
