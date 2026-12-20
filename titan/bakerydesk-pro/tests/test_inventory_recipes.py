"""Ingredients, stock movements, expiry, recipes, repricing."""

import unittest
from datetime import date, timedelta

from helpers import make_ingredient, make_product, make_service

from bakerydesk.errors import ConflictError, NotFoundError, ValidationError


class IngredientTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_add_ingredient(self):
        ing = self.service.add_ingredient("Flour", stock=10)
        self.assertEqual(ing["stock_milli"], 10000)
        self.assertEqual(ing["stock"], "10")

    def test_opening_stock_movement_audited(self):
        ing = self.service.add_ingredient("Flour", stock=10)
        moves = self.service.list_stock_movements(ing["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["kind"], "receipt")
        self.assertEqual(moves[0]["balance_after_milli"], 10000)

    def test_zero_opening_stock_no_movement(self):
        ing = self.service.add_ingredient("Flour")
        self.assertEqual(self.service.list_stock_movements(ing["id"]), [])

    def test_duplicate_name_unit_conflict(self):
        self.service.add_ingredient("Flour", unit="kg")
        with self.assertRaises(ConflictError):
            self.service.add_ingredient("Flour", unit="kg")

    def test_same_name_different_unit_ok(self):
        self.service.add_ingredient("Eggs", unit="pcs")
        ing = self.service.add_ingredient("Eggs", unit="box")
        self.assertEqual(ing["unit"], "box")

    def test_invalid_unit(self):
        with self.assertRaises(ValidationError):
            self.service.add_ingredient("Flour", unit="sacks")

    def test_empty_name(self):
        with self.assertRaises(ValidationError):
            self.service.add_ingredient("  ")

    def test_negative_cost_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.add_ingredient("Flour", cost_per_unit_cents=-1)

    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.service.get_ingredient(999)

    def test_low_stock_flag(self):
        ing = self.service.add_ingredient("Yeast", stock=0.5, low_stock=1)
        self.assertTrue(ing["is_low_stock"])

    def test_not_low_stock(self):
        ing = self.service.add_ingredient("Yeast", stock=5, low_stock=1)
        self.assertFalse(ing["is_low_stock"])

    def test_stock_value(self):
        ing = self.service.add_ingredient(
            "Butter", stock=2.5, cost_per_unit_cents=4000)
        self.assertEqual(ing["stock_value_cents"], 10000)

    def test_list_search(self):
        self.service.add_ingredient("Bread flour", supplier="Mill A")
        self.service.add_ingredient("Sugar", supplier="Mill B")
        rows = self.service.list_ingredients(search="mill a")
        self.assertEqual([r["name"] for r in rows], ["Bread flour"])

    def test_list_low_stock_only(self):
        self.service.add_ingredient("A", stock=0, low_stock=1)
        self.service.add_ingredient("B", stock=10, low_stock=1)
        rows = self.service.list_ingredients(low_stock_only=True)
        self.assertEqual([r["name"] for r in rows], ["A"])

    def test_update_ingredient(self):
        ing = self.service.add_ingredient("Flour")
        updated = self.service.update_ingredient(
            ing["id"], supplier="New Mill", low_stock=3)
        self.assertEqual(updated["supplier"], "New Mill")
        self.assertEqual(updated["low_stock_milli"], 3000)

    def test_update_unknown_field(self):
        ing = self.service.add_ingredient("Flour")
        with self.assertRaises(ValidationError):
            self.service.update_ingredient(ing["id"], stock_milli=5)


class StockMovementTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.ing = make_ingredient(self.service, stock=10)

    def test_receive_stock(self):
        result = self.service.receive_stock(self.ing["id"], 5)
        self.assertEqual(result["ingredient"]["stock_milli"], 15000)

    def test_receive_updates_expiry_and_cost(self):
        expiry = (date.today() + timedelta(days=30)).isoformat()
        result = self.service.receive_stock(
            self.ing["id"], 1, expiry_date=expiry,
            cost_per_unit_cents=600)
        self.assertEqual(result["ingredient"]["expiry_date"], expiry)
        self.assertEqual(result["ingredient"]["cost_per_unit_cents"], 600)

    def test_receive_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.receive_stock(self.ing["id"], 0)

    def test_adjust_up(self):
        result = self.service.adjust_stock(self.ing["id"], 2.5)
        self.assertEqual(result["ingredient"]["stock"], "12.5")

    def test_adjust_down_string(self):
        result = self.service.adjust_stock(self.ing["id"], "-1.5",
                                           kind="waste")
        self.assertEqual(result["ingredient"]["stock"], "8.5")
        self.assertEqual(result["movement"]["delta_milli"], -1500)

    def test_adjust_down_number(self):
        result = self.service.adjust_stock(self.ing["id"], -2)
        self.assertEqual(result["ingredient"]["stock"], "8")

    def test_adjust_below_zero_conflict(self):
        with self.assertRaises(ConflictError):
            self.service.adjust_stock(self.ing["id"], -11)

    def test_stock_unchanged_after_failed_adjust(self):
        with self.assertRaises(ConflictError):
            self.service.adjust_stock(self.ing["id"], -11)
        self.assertEqual(
            self.service.get_ingredient(self.ing["id"])["stock"], "10")

    def test_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.adjust_stock(self.ing["id"], 0)

    def test_adjust_exact_balance_ok(self):
        result = self.service.adjust_stock(self.ing["id"], -10)
        self.assertEqual(result["ingredient"]["stock_milli"], 0)

    def test_movement_balance_chain(self):
        self.service.receive_stock(self.ing["id"], 5)
        self.service.adjust_stock(self.ing["id"], -3)
        moves = self.service.list_stock_movements(self.ing["id"])
        balances = [m["balance_after_milli"] for m in reversed(moves)]
        self.assertEqual(balances, [10000, 15000, 12000])

    def test_invalid_movement_kind(self):
        with self.assertRaises(ValidationError):
            self.service.adjust_stock(self.ing["id"], 1, kind="magic")


class ExpiryTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_expiring_soon_alert(self):
        soon = (date.today() + timedelta(days=3)).isoformat()
        self.service.add_ingredient("Yeast", stock=2, expiry_date=soon)
        alerts = self.service.expiry_alerts(within_days=7)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["days_left"], 3)
        self.assertFalse(alerts[0]["expired"])

    def test_expired_alert(self):
        past = (date.today() - timedelta(days=2)).isoformat()
        self.service.add_ingredient("Milk", unit="l", stock=5,
                                    expiry_date=past)
        alerts = self.service.expiry_alerts(within_days=7)
        self.assertTrue(alerts[0]["expired"])
        self.assertEqual(alerts[0]["days_left"], -2)

    def test_far_expiry_no_alert(self):
        far = (date.today() + timedelta(days=90)).isoformat()
        self.service.add_ingredient("Flour", stock=5, expiry_date=far)
        self.assertEqual(self.service.expiry_alerts(within_days=7), [])

    def test_zero_stock_no_alert(self):
        soon = (date.today() + timedelta(days=1)).isoformat()
        self.service.add_ingredient("Yeast", stock=0, expiry_date=soon)
        self.assertEqual(self.service.expiry_alerts(within_days=7), [])

    def test_fefo_order(self):
        later = (date.today() + timedelta(days=5)).isoformat()
        sooner = (date.today() + timedelta(days=1)).isoformat()
        self.service.add_ingredient("Later", stock=1, expiry_date=later)
        self.service.add_ingredient("Sooner", stock=1, expiry_date=sooner)
        alerts = self.service.expiry_alerts(within_days=7)
        self.assertEqual([a["name"] for a in alerts], ["Sooner", "Later"])


class ProductRecipeTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_add_product(self):
        product = self.service.add_product(
            "Sourdough", category="bread", yield_qty=10,
            sale_price_cents=2400)
        self.assertEqual(product["yield_qty"], 10)
        self.assertEqual(product["finished_stock_qty"], 0)

    def test_duplicate_product_name_conflict(self):
        self.service.add_product("Loaf")
        with self.assertRaises(ConflictError):
            self.service.add_product("Loaf")

    def test_invalid_category(self):
        with self.assertRaises(ValidationError):
            self.service.add_product("Loaf", category="pizza")

    def test_yield_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self.service.add_product("Loaf", yield_qty=0)

    def test_recipe_cost_and_food_cost(self):
        product = make_product(self.service, price=1180, yield_qty=10,
                               qty_per_batch=6)
        # 6 kg flour at 500c = 3000c batch, 300c unit, net price 1000c
        self.assertEqual(product["batch_cost_cents"], 3000)
        self.assertEqual(product["unit_cost_cents"], 300)
        self.assertEqual(product["food_cost_percent_x100"], 3000)
        self.assertEqual(product["margin_cents"], 700)

    def test_recipe_line_replace(self):
        product = make_product(self.service)
        updated = self.service.set_recipe_line(
            product["id"], product["ingredient_id"], 5)
        self.assertEqual(updated["batch_cost_cents"], 2500)

    def test_recipe_line_zero_rejected(self):
        product = make_product(self.service, with_recipe=False)
        ing = make_ingredient(self.service)
        with self.assertRaises(ValidationError):
            self.service.set_recipe_line(product["id"], ing["id"], 0)

    def test_remove_recipe_line(self):
        product = make_product(self.service)
        updated = self.service.remove_recipe_line(
            product["id"], product["ingredient_id"])
        self.assertEqual(updated["batch_cost_cents"], 0)

    def test_remove_missing_recipe_line(self):
        product = make_product(self.service, with_recipe=False)
        ing = make_ingredient(self.service)
        with self.assertRaises(NotFoundError):
            self.service.remove_recipe_line(product["id"], ing["id"])

    def test_list_recipe(self):
        product = make_product(self.service, qty_per_batch=2.5)
        lines = self.service.list_recipe(product["id"])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["qty_per_batch"], "2.5")
        self.assertEqual(lines[0]["line_cost_cents"], 1250)

    def test_update_product_price(self):
        product = make_product(self.service)
        updated = self.service.update_product(
            product["id"], sale_price_cents=3000)
        self.assertEqual(updated["sale_price_cents"], 3000)

    def test_list_products_filter_category(self):
        self.service.add_product("Loaf", category="bread")
        self.service.add_product("Tart", category="tart")
        rows = self.service.list_products(category="tart")
        self.assertEqual([r["name"] for r in rows], ["Tart"])


class RepricingTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=1180, yield_qty=10,
                                    qty_per_batch=6)

    def test_cost_change_reports_affected(self):
        result = self.service.update_ingredient_cost(
            self.product["ingredient_id"], 1000)
        self.assertEqual(len(result["affected_products"]), 1)
        affected = result["affected_products"][0]
        self.assertEqual(affected["old_unit_cost_cents"], 300)
        self.assertEqual(affected["new_unit_cost_cents"], 600)
        self.assertEqual(affected["new_food_cost_percent_x100"], 6000)

    def test_cost_change_suggests_price(self):
        result = self.service.update_ingredient_cost(
            self.product["ingredient_id"], 1000)
        suggested = result["affected_products"][0][
            "suggested_sale_price_cents"]
        # unit cost 600 at 30% target -> net 2000 -> gross 2360
        self.assertEqual(suggested, 2360)

    def test_cost_change_does_not_change_price(self):
        self.service.update_ingredient_cost(
            self.product["ingredient_id"], 1000)
        product = self.service.get_product(self.product["id"])
        self.assertEqual(product["sale_price_cents"], 1180)

    def test_reprice_suggest_only(self):
        rows = self.service.reprice_products(target_food_cost_percent=30)
        self.assertEqual(rows[0]["suggested_sale_price_cents"], 1180)
        self.assertFalse(rows[0]["applied"])

    def test_reprice_apply(self):
        self.service.update_ingredient_cost(
            self.product["ingredient_id"], 1000)
        rows = self.service.reprice_products(
            target_food_cost_percent=30, apply=True)
        self.assertTrue(rows[0]["applied"])
        product = self.service.get_product(self.product["id"])
        self.assertEqual(product["sale_price_cents"], 2360)
        self.assertLessEqual(product["food_cost_percent_x100"], 3000)

    def test_reprice_uses_setting_target(self):
        self.service.set_setting("target_food_cost_percent", "25")
        rows = self.service.reprice_products()
        # unit cost 300 at 25% -> net 1200 -> gross 1416
        self.assertEqual(rows[0]["suggested_sale_price_cents"], 1416)


if __name__ == "__main__":
    unittest.main()
