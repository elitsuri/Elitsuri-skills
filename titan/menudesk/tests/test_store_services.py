import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from menudesk.domain import Dish, Ingredient, RecipeLine
from menudesk.errors import ConflictError, NotFoundError, ValidationError
from menudesk.reports import alerts, dashboard, menu_report
from menudesk.services import change_ingredient_price, seed_demo
from menudesk.store import Store

D = Decimal


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.db")
        self.store = Store(self.db)
        self.store.init()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def add_ing(self, name="Rice", unit="kg", price="10", waste="0"):
        return self.store.add_ingredient(Ingredient(
            name=name, unit=unit, price_per_unit=D(price), waste_percent=D(waste)))

    def add_dish(self, name="Plate", price="40", lines=(), category="Mains",
                 target=None):
        return self.store.add_dish(Dish(
            name=name, category=category, sale_price=D(price),
            target_percent=target,
            lines=[RecipeLine(ingredient_id=i.id, quantity=D(q)) for i, q in lines]))


class TestStoreBasics(StoreCase):
    def test_init_idempotent(self):
        self.store.init()
        self.store.init()
        self.assertEqual(self.store.counts()["ingredients"], 0)

    def test_default_target(self):
        self.assertEqual(self.store.get_target(), D("30"))

    def test_set_target_persists(self):
        self.store.set_target("28")
        self.assertEqual(self.store.get_target(), D("28"))

    def test_set_target_invalid(self):
        with self.assertRaises(ValidationError):
            self.store.set_target("100")

    def test_add_and_get_ingredient_by_id(self):
        ing = self.add_ing()
        self.assertEqual(self.store.get_ingredient(ing.id).name, "Rice")

    def test_get_ingredient_by_name_case_insensitive(self):
        self.add_ing("Ground Beef")
        self.assertEqual(self.store.get_ingredient("ground beef").name, "Ground Beef")

    def test_get_ingredient_missing(self):
        with self.assertRaises(NotFoundError):
            self.store.get_ingredient("Nope")

    def test_duplicate_ingredient_rejected(self):
        self.add_ing("Rice")
        with self.assertRaises(ConflictError):
            self.add_ing("rice")

    def test_decimal_stored_exactly(self):
        ing = self.add_ing(price="38.125", waste="12.5")
        loaded = self.store.get_ingredient(ing.id)
        self.assertEqual(loaded.price_per_unit, D("38.125"))
        self.assertEqual(loaded.waste_percent, D("12.5"))

    def test_list_ingredients_sorted(self):
        self.add_ing("Zucchini")
        self.add_ing("Apple")
        self.assertEqual([i.name for i in self.store.list_ingredients()],
                         ["Apple", "Zucchini"])

    def test_update_ingredient(self):
        ing = self.add_ing()
        ing.price_per_unit = D("12")
        self.store.update_ingredient(ing)
        self.assertEqual(self.store.get_ingredient(ing.id).price_per_unit, D("12"))

    def test_delete_unused_ingredient(self):
        ing = self.add_ing()
        self.store.delete_ingredient(ing.id)
        self.assertEqual(self.store.counts()["ingredients"], 0)

    def test_delete_used_ingredient_blocked(self):
        ing = self.add_ing()
        self.add_dish(lines=[(ing, "0.2")])
        with self.assertRaises(ConflictError):
            self.store.delete_ingredient(ing.id)

    def test_ingredient_usage(self):
        ing = self.add_ing()
        self.add_dish("B dish", lines=[(ing, "1")])
        self.add_dish("A dish", lines=[(ing, "2")])
        self.assertEqual(self.store.ingredient_usage(ing.id), ["A dish", "B dish"])

    def test_add_dish_with_recipe(self):
        rice = self.add_ing()
        dish = self.add_dish(lines=[(rice, "0.5")])
        self.assertEqual(dish.cost, D("5.0"))
        self.assertEqual(len(dish.lines), 1)
        self.assertEqual(dish.lines[0].ingredient.name, "Rice")

    def test_duplicate_dish_rejected(self):
        self.add_dish("Soup")
        with self.assertRaises(ConflictError):
            self.add_dish("soup")

    def test_get_dish_missing(self):
        with self.assertRaises(NotFoundError):
            self.store.get_dish("Nope")

    def test_set_recipe_line_replaces_quantity(self):
        rice = self.add_ing()
        dish = self.add_dish(lines=[(rice, "0.5")])
        updated = self.store.set_recipe_line(dish.id, rice.id, "1")
        self.assertEqual(len(updated.lines), 1)
        self.assertEqual(updated.cost, D("10"))

    def test_remove_recipe_line(self):
        rice = self.add_ing()
        dish = self.add_dish(lines=[(rice, "0.5")])
        updated = self.store.remove_recipe_line(dish.id, rice.id)
        self.assertEqual(updated.cost, D("0"))

    def test_remove_missing_line_raises(self):
        rice = self.add_ing()
        dish = self.add_dish()
        with self.assertRaises(NotFoundError):
            self.store.remove_recipe_line(dish.id, rice.id)

    def test_delete_dish_cascades_lines(self):
        rice = self.add_ing()
        dish = self.add_dish(lines=[(rice, "0.5")])
        self.store.delete_dish(dish.id)
        self.assertEqual(self.store.counts()["recipe_lines"], 0)
        # Ingredient is free to delete afterwards.
        self.store.delete_ingredient(rice.id)

    def test_update_dish_price(self):
        dish = self.add_dish(price="40")
        dish.sale_price = D("45")
        self.assertEqual(self.store.update_dish(dish).sale_price, D("45"))

    def test_persistence_across_reopen(self):
        self.add_ing("Rice", price="7.5")
        self.store.close()
        self.store = Store(self.db)
        self.store.init()
        self.assertEqual(self.store.get_ingredient("Rice").price_per_unit, D("7.5"))


class TestPropagation(StoreCase):
    def test_price_change_updates_all_dishes(self):
        beef = self.add_ing("Beef", price="60")
        rice = self.add_ing("Rice", price="10")
        self.add_dish("Burger", price="50", lines=[(beef, "0.2")])
        self.add_dish("Meatballs", price="50", lines=[(beef, "0.3"), (rice, "0.1")])
        self.add_dish("Rice bowl", price="30", lines=[(rice, "0.2")])
        result = change_ingredient_price(self.store, "Beef", "90")
        self.assertEqual([a["dish"] for a in result["affected"]],
                         ["Burger", "Meatballs"])
        self.assertEqual(self.store.get_dish("Burger").cost, D("18.0"))
        self.assertEqual(self.store.get_dish("Meatballs").cost, D("28.0"))
        self.assertEqual(self.store.get_dish("Rice bowl").cost, D("2.0"))

    def test_price_change_reports_before_after(self):
        beef = self.add_ing("Beef", price="60")
        self.add_dish("Burger", price="40", lines=[(beef, "0.2")])
        result = change_ingredient_price(self.store, beef.id, "80")
        item = result["affected"][0]
        self.assertEqual(item["old_cost"], D("12.0"))
        self.assertEqual(item["new_cost"], D("16.0"))
        self.assertEqual(item["old_food_cost_percent"], D("30"))
        self.assertEqual(item["new_food_cost_percent"], D("40"))
        self.assertTrue(item["over_target"])

    def test_price_drop_can_clear_alert(self):
        beef = self.add_ing("Beef", price="100")
        self.add_dish("Burger", price="40", lines=[(beef, "0.2")])
        self.assertEqual(len(alerts(self.store)), 1)
        change_ingredient_price(self.store, "Beef", "50")
        self.assertEqual(alerts(self.store), [])

    def test_price_change_unused_ingredient(self):
        self.add_ing("Saffron", price="900")
        result = change_ingredient_price(self.store, "Saffron", "950")
        self.assertEqual(result["affected"], [])

    def test_price_change_invalid_price(self):
        self.add_ing("Beef", price="60")
        with self.assertRaises(ValidationError):
            change_ingredient_price(self.store, "Beef", "-5")


class TestReports(StoreCase):
    def seed_three(self):
        rice = self.add_ing("Rice", price="10")
        beef = self.add_ing("Beef", price="60")
        self.add_dish("Cheap", price="30", lines=[(rice, "0.3")])     # cost 3, profit 27
        self.add_dish("Pricey", price="80", lines=[(beef, "0.5")])    # cost 30, profit 50
        self.add_dish("Loss", price="20", lines=[(beef, "0.5")])      # cost 30, profit -10

    def test_report_sorted_by_profit_desc(self):
        self.seed_three()
        names = [r["name"] for r in menu_report(self.store)]
        self.assertEqual(names, ["Pricey", "Cheap", "Loss"])

    def test_report_sorted_by_margin(self):
        self.seed_three()
        names = [r["name"] for r in menu_report(self.store, sort="margin")]
        self.assertEqual(names[0], "Cheap")   # 90% margin
        self.assertEqual(names[-1], "Loss")

    def test_report_sorted_by_food_cost(self):
        self.seed_three()
        names = [r["name"] for r in menu_report(self.store, sort="food-cost")]
        self.assertEqual(names, ["Cheap", "Pricey", "Loss"])

    def test_report_sorted_by_name(self):
        self.seed_three()
        names = [r["name"] for r in menu_report(self.store, sort="name")]
        self.assertEqual(names, ["Cheap", "Loss", "Pricey"])

    def test_report_bad_sort(self):
        with self.assertRaises(ValidationError):
            menu_report(self.store, sort="random")

    def test_report_row_fields(self):
        rice = self.add_ing("Rice", price="10")
        self.add_dish("Bowl", price="30", lines=[(rice, "0.9")])  # cost 9 = 30%
        row = menu_report(self.store)[0]
        self.assertEqual(row["cost"], D("9.0"))
        self.assertEqual(row["food_cost_percent"], D("30"))
        self.assertEqual(row["sale_price_incl_vat"], D("35.40"))
        self.assertEqual(row["recommended_price"], D("30"))
        self.assertEqual(row["recommended_price_incl_vat"], D("35.40"))
        self.assertFalse(row["over_target"])

    def test_alerts_only_over_target(self):
        self.seed_three()
        names = [r["name"] for r in alerts(self.store)]
        self.assertEqual(names, ["Loss", "Pricey"])  # 150% then 37.5%

    def test_alerts_respect_per_dish_target(self):
        beef = self.add_ing("Beef", price="60")
        self.add_dish("Steak", price="100", lines=[(beef, "0.6")],
                      target=D("40"))  # 36% food cost, target 40 -> ok
        self.assertEqual(alerts(self.store), [])

    def test_alerts_respect_global_target_change(self):
        rice = self.add_ing("Rice", price="10")
        self.add_dish("Bowl", price="30", lines=[(rice, "0.96")])  # 32%
        self.assertEqual(len(alerts(self.store)), 1)
        self.store.set_target("35")
        self.assertEqual(alerts(self.store), [])

    def test_dashboard_counts_and_extremes(self):
        self.seed_three()
        data = dashboard(self.store)
        self.assertEqual(data["ingredient_count"], 2)
        self.assertEqual(data["dish_count"], 3)
        self.assertEqual(data["alert_count"], 2)
        self.assertEqual(data["most_profitable"]["name"], "Pricey")
        self.assertEqual(data["least_profitable"]["name"], "Loss")

    def test_dashboard_empty(self):
        data = dashboard(self.store)
        self.assertEqual(data["dish_count"], 0)
        self.assertIsNone(data["most_profitable"])
        self.assertIsNone(data["average_food_cost_percent"])

    def test_dashboard_average_food_cost(self):
        rice = self.add_ing("Rice", price="10")
        self.add_dish("A", price="100", lines=[(rice, "1")])  # 10%
        self.add_dish("B", price="100", lines=[(rice, "3")])  # 30%
        self.assertEqual(dashboard(self.store)["average_food_cost_percent"], D("20"))

    def test_dashboard_empty_dishes_listed(self):
        self.add_dish("Mystery", price="10")
        self.assertEqual(dashboard(self.store)["empty_dishes"], ["Mystery"])


class TestSeedDemo(StoreCase):
    def test_seed_demo_counts(self):
        counts = seed_demo(self.store)
        self.assertEqual(counts["ingredients"], 16)
        self.assertEqual(counts["dishes"], 8)
        self.assertGreater(counts["recipe_lines"], 20)

    def test_seed_demo_has_one_alert(self):
        seed_demo(self.store)
        names = [r["name"] for r in alerts(self.store)]
        self.assertEqual(names, ["Classic burger"])

    def test_seed_demo_twice_refused(self):
        seed_demo(self.store)
        with self.assertRaises(ConflictError):
            seed_demo(self.store)

    def test_seed_demo_dish_costs_positive(self):
        seed_demo(self.store)
        for dish in self.store.list_dishes():
            self.assertGreater(dish.cost, D("0"), dish.name)
            self.assertGreater(dish.sale_price, dish.cost, dish.name)


if __name__ == "__main__":
    unittest.main()
