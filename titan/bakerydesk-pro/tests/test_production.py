"""Production planning, station capacity, finished stock, waste."""

import unittest
from datetime import timedelta

from helpers import future, make_product, make_service, produce

from bakerydesk.errors import ConflictError, ValidationError


class ProductionPlanTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, yield_qty=10,
                                    qty_per_batch=2, stock=100)

    def plan(self, batches=2, days=1, hour=4, **kwargs):
        start = future(days, hour=hour)
        return self.service.create_production_order(
            self.product["id"], batches, start,
            start + timedelta(hours=2), **kwargs)

    def test_plan_qty_from_yield(self):
        order = self.plan(batches=3)
        self.assertEqual(order["qty_planned"], 30)
        self.assertEqual(order["status"], "planned")

    def test_plan_reserves_ingredients(self):
        self.plan(batches=2)
        ing = self.service.get_ingredient(self.product["ingredient_id"])
        self.assertEqual(ing["stock_milli"], 100000)
        self.assertEqual(ing["reserved_milli"], 4000)
        self.assertEqual(ing["available_milli"], 96000)

    def test_plan_beyond_availability_conflict(self):
        scarce = make_product(self.service, qty_per_batch=60, stock=100)
        start = future(1)
        self.service.create_production_order(
            scarce["id"], 1, start, start + timedelta(hours=2))
        with self.assertRaises(ConflictError):
            self.service.create_production_order(
                scarce["id"], 1, start + timedelta(hours=3),
                start + timedelta(hours=5))

    def test_plan_allow_shortage(self):
        scarce = make_product(self.service, qty_per_batch=60, stock=100)
        start = future(1)
        self.service.create_production_order(
            scarce["id"], 1, start, start + timedelta(hours=2))
        order = self.service.create_production_order(
            scarce["id"], 1, start + timedelta(hours=3),
            start + timedelta(hours=5), allow_shortage=True)
        self.assertEqual(order["status"], "planned")

    def test_plan_end_before_start(self):
        start = future(1)
        with self.assertRaises(ValidationError):
            self.service.create_production_order(
                self.product["id"], 1, start, start)

    def test_plan_inactive_product(self):
        self.service.update_product(self.product["id"], active=False)
        with self.assertRaises(ConflictError):
            self.plan()

    def test_requirements_scaled(self):
        rows = self.service.production_requirements(self.product["id"], 4)
        self.assertEqual(rows[0]["required_milli"], 8000)
        self.assertEqual(rows[0]["shortfall_milli"], 0)

    def test_requirements_shortfall(self):
        scarce = make_product(self.service, qty_per_batch=60, stock=100)
        rows = self.service.production_requirements(scarce["id"], 2)
        self.assertEqual(rows[0]["required_milli"], 120000)
        self.assertEqual(rows[0]["shortfall_milli"], 20000)


class StationCapacityTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, yield_qty=10, stock=1000)
        self.oven = self.service.add_station(
            "Deck oven", kind="oven", capacity_qty=25)

    def plan(self, batches, hour=4, station_id=None):
        start = future(1, hour=hour)
        return self.service.create_production_order(
            self.product["id"], batches, start,
            start + timedelta(hours=2),
            station_id=station_id if station_id is not None
            else self.oven["id"])

    def test_within_capacity(self):
        order = self.plan(2)
        self.assertEqual(order["qty_planned"], 20)

    def test_over_capacity_single_order(self):
        with self.assertRaises(ConflictError):
            self.plan(3)

    def test_overlapping_orders_sum_capacity(self):
        self.plan(2)
        with self.assertRaises(ConflictError):
            self.plan(1)

    def test_back_to_back_no_conflict(self):
        self.plan(2, hour=4)
        order = self.plan(2, hour=6)
        self.assertEqual(order["status"], "planned")

    def test_different_station_no_conflict(self):
        other = self.service.add_station("Second oven", capacity_qty=25)
        self.plan(2)
        order = self.plan(2, station_id=other["id"])
        self.assertEqual(order["status"], "planned")

    def test_cancelled_order_frees_capacity(self):
        first = self.plan(2)
        self.service.cancel_production(first["id"])
        order = self.plan(2)
        self.assertEqual(order["status"], "planned")

    def test_zero_capacity_means_unlimited(self):
        bench = self.service.add_station("Bench", kind="bench",
                                         capacity_qty=0)
        order = self.plan(10, station_id=bench["id"])
        self.assertEqual(order["qty_planned"], 100)

    def test_station_availability(self):
        self.plan(2)
        start = future(1, hour=4)
        avail = self.service.station_availability(
            self.oven["id"], start, start + timedelta(hours=2))
        self.assertEqual(avail["booked_qty"], 20)
        self.assertEqual(avail["free_qty"], 5)

    def test_duplicate_station_name(self):
        with self.assertRaises(ConflictError):
            self.service.add_station("Deck oven")


class ProductionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, yield_qty=10,
                                    qty_per_batch=2, stock=100)

    def plan(self, batches=2):
        start = future(1, hour=4)
        return self.service.create_production_order(
            self.product["id"], batches, start,
            start + timedelta(hours=2))

    def test_start_consumes_ingredients(self):
        order = self.plan()
        self.service.start_production(order["id"])
        ing = self.service.get_ingredient(self.product["ingredient_id"])
        self.assertEqual(ing["stock_milli"], 96000)
        self.assertEqual(ing["reserved_milli"], 0)

    def test_start_records_movement(self):
        order = self.plan()
        self.service.start_production(order["id"])
        moves = self.service.list_stock_movements(
            self.product["ingredient_id"])
        production_moves = [m for m in moves if m["kind"] == "production"]
        self.assertEqual(len(production_moves), 1)
        self.assertEqual(production_moves[0]["delta_milli"], -4000)
        self.assertEqual(production_moves[0]["ref_id"], order["id"])

    def test_start_twice_conflict(self):
        order = self.plan()
        self.service.start_production(order["id"])
        with self.assertRaises(ConflictError):
            self.service.start_production(order["id"])

    def test_start_without_stock_conflict(self):
        scarce = make_product(self.service, qty_per_batch=60, stock=100)
        start = future(1)
        first = self.service.create_production_order(
            scarce["id"], 1, start, start + timedelta(hours=2))
        second = self.service.create_production_order(
            scarce["id"], 1, start + timedelta(hours=3),
            start + timedelta(hours=5), allow_shortage=True)
        self.service.start_production(first["id"])
        with self.assertRaises(ConflictError):
            self.service.start_production(second["id"])
        # Nothing was consumed by the failed start.
        ing = self.service.get_ingredient(scarce["ingredient_id"])
        self.assertEqual(ing["stock_milli"], 40000)

    def test_complete_creates_finished_stock(self):
        order = self.plan()
        self.service.start_production(order["id"])
        done = self.service.complete_production(order["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["produced_qty"], 20)
        self.assertEqual(
            self.service.finished_qty(self.product["id"]), 20)

    def test_complete_with_variance(self):
        order = self.plan()
        self.service.start_production(order["id"])
        done = self.service.complete_production(order["id"],
                                                produced_qty=17)
        self.assertEqual(done["produced_qty"], 17)
        self.assertEqual(
            self.service.finished_qty(self.product["id"]), 17)

    def test_complete_zero_produced(self):
        order = self.plan()
        self.service.start_production(order["id"])
        done = self.service.complete_production(order["id"],
                                                produced_qty=0)
        self.assertIsNone(done["finished_batch_id"])
        self.assertEqual(self.service.finished_qty(self.product["id"]), 0)

    def test_complete_before_start_conflict(self):
        order = self.plan()
        with self.assertRaises(ConflictError):
            self.service.complete_production(order["id"])

    def test_finished_batch_expiry_from_shelf_life(self):
        product = make_product(self.service, shelf_life_hours=12)
        done = produce(self.service, product, days=1)
        batches = self.service.finished_stock(product["id"])
        self.assertEqual(batches[0]["expires_at"], done["expires_at"])
        self.assertGreater(batches[0]["expires_at"],
                           batches[0]["produced_at"])

    def test_cancel_planned_releases_reservation(self):
        order = self.plan()
        self.service.cancel_production(order["id"])
        ing = self.service.get_ingredient(self.product["ingredient_id"])
        self.assertEqual(ing["reserved_milli"], 0)
        self.assertEqual(ing["available_milli"], 100000)

    def test_cancel_in_production_keeps_consumption(self):
        order = self.plan()
        self.service.start_production(order["id"])
        cancelled = self.service.cancel_production(order["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        ing = self.service.get_ingredient(self.product["ingredient_id"])
        self.assertEqual(ing["stock_milli"], 96000)

    def test_cancel_done_conflict(self):
        done = produce(self.service, self.product)
        with self.assertRaises(ConflictError):
            self.service.cancel_production(done["id"])

    def test_transition_helper(self):
        order = self.plan()
        moved = self.service.transition_production(
            order["id"], "in_production")
        self.assertEqual(moved["status"], "in_production")
        moved = self.service.transition_production(order["id"], "done")
        self.assertEqual(moved["status"], "done")

    def test_transition_back_to_planned_conflict(self):
        order = self.plan()
        with self.assertRaises(ConflictError):
            self.service.transition_production(order["id"], "planned")

    def test_list_filter_status(self):
        self.plan()
        produce(self.service, self.product, days=2)
        planned = self.service.list_production_orders(status="planned")
        done = self.service.list_production_orders(status="done")
        self.assertEqual(len(planned), 1)
        self.assertEqual(len(done), 1)


class WasteTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, yield_qty=10)
        self.done = produce(self.service, self.product, batches=2)

    def test_record_waste_reduces_finished(self):
        record = self.service.record_waste(
            self.product["id"], 3, kind="unsold",
            production_id=self.done["id"])
        self.assertEqual(record["qty"], 3)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 17)

    def test_waste_cost_at_unit_cost(self):
        record = self.service.record_waste(self.product["id"], 3)
        unit = self.service.get_product(self.product["id"])[
            "unit_cost_cents"]
        self.assertEqual(record["cost_cents"], unit * 3)

    def test_waste_more_than_stock_conflict(self):
        with self.assertRaises(ConflictError):
            self.service.record_waste(self.product["id"], 21)

    def test_waste_percent_on_production(self):
        self.service.record_waste(self.product["id"], 2,
                                  production_id=self.done["id"])
        order = self.service.get_production_order(self.done["id"])
        self.assertEqual(order["wasted_qty"], 2)
        self.assertEqual(order["waste_percent_x100"], 1000)

    def test_waste_wrong_production_product(self):
        other = make_product(self.service)
        with self.assertRaises(ValidationError):
            self.service.record_waste(
                other["id"], 1, production_id=self.done["id"])

    def test_expire_finished_goods(self):
        result = self.service.expire_finished_goods(
            on_datetime=future(30))
        self.assertEqual(result["total_qty"], 20)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 0)
        waste = self.service.list_waste()
        self.assertEqual(waste[0]["kind"], "expired")

    def test_expire_nothing_when_fresh(self):
        result = self.service.expire_finished_goods(
            on_datetime=future(0, hour=0))
        self.assertEqual(result["total_qty"], 0)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 20)


class ShoppingListTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_shopping_list_shortfall(self):
        product = make_product(self.service, qty_per_batch=60, stock=100)
        start = future(1)
        self.service.create_production_order(
            product["id"], 2, start, start + timedelta(hours=2),
            allow_shortage=True)
        rows = self.service.shopping_list()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["required"], "120")
        self.assertEqual(rows[0]["stock"], "100")
        self.assertEqual(rows[0]["shortfall"], "20")
        self.assertEqual(rows[0]["estimated_cost_cents"], 20 * 500)

    def test_shopping_list_ignores_done(self):
        product = make_product(self.service)
        produce(self.service, product)
        self.assertEqual(self.service.shopping_list(), [])

    def test_shopping_list_no_shortfall(self):
        product = make_product(self.service, qty_per_batch=2, stock=100)
        start = future(1)
        self.service.create_production_order(
            product["id"], 1, start, start + timedelta(hours=2))
        rows = self.service.shopping_list()
        self.assertEqual(rows[0]["shortfall_milli"], 0)


if __name__ == "__main__":
    unittest.main()
