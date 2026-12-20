import unittest

from cateringdesk.errors import ConflictError, NotFoundError, ValidationError
from helpers import make_client, make_service, unique_phone


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_and_get_client(self):
        client = make_client(self.svc, dietary_notes="Kosher",
                             allergy_notes="Peanuts")
        fetched = self.svc.get_client(client["id"])
        self.assertEqual(fetched["dietary_notes"], "Kosher")
        self.assertEqual(fetched["allergy_notes"], "Peanuts")
        self.assertEqual(fetched["active"], 1)

    def test_client_requires_contact(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("No Contact")

    def test_client_email_only_ok(self):
        client = self.svc.add_client("Mail Only", email="a@example.invalid")
        self.assertEqual(client["phone"], "")

    def test_duplicate_phone_rejected_despite_formatting(self):
        self.svc.add_client("One", phone="050-1234567")
        with self.assertRaises(ConflictError):
            self.svc.add_client("Two", phone="0501234567")

    def test_duplicate_email_rejected_case_insensitive(self):
        self.svc.add_client("One", phone=unique_phone(),
                            email="A@Example.invalid")
        with self.assertRaises(ConflictError):
            self.svc.add_client("Two", phone=unique_phone(),
                                email="a@example.invalid")

    def test_blank_phone_email_do_not_collide(self):
        self.svc.add_client("One", email="one@example.invalid")
        self.svc.add_client("Two", email="two@example.invalid")
        self.assertEqual(len(self.svc.list_clients()), 2)

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("  ", phone=unique_phone())

    def test_bad_phone_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", phone="abc")

    def test_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", phone=unique_phone(), email="nope")

    def test_search_clients(self):
        make_client(self.svc, "Alpha Weddings")
        make_client(self.svc, "Beta Corp")
        self.assertEqual(len(self.svc.list_clients(search="Alpha")), 1)
        self.assertEqual(len(self.svc.list_clients(search="Corp")), 1)

    def test_update_client(self):
        client = make_client(self.svc)
        updated = self.svc.update_client(client["id"],
                                         allergy_notes="Sesame")
        self.assertEqual(updated["allergy_notes"], "Sesame")

    def test_update_client_duplicate_phone_rejected(self):
        one = make_client(self.svc, "One")
        two = make_client(self.svc, "Two")
        with self.assertRaises(ConflictError):
            self.svc.update_client(two["id"], phone=one["phone"])

    def test_update_client_unknown_field(self):
        client = make_client(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_client(client["id"], nickname="x")

    def test_get_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(9999)

    def test_deactivate_client(self):
        client = make_client(self.svc)
        self.svc.update_client(client["id"], active=0)
        self.assertEqual(self.svc.list_clients(active_only=True), [])


class VenueTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_venue(self):
        venue = self.svc.add_venue("Hall", capacity=300,
                                   address="1 Street")
        self.assertEqual(venue["capacity"], 300)

    def test_negative_capacity_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_venue("Hall", capacity=-1)

    def test_list_venues_sorted(self):
        self.svc.add_venue("Zulu Hall")
        self.svc.add_venue("Alpha Hall")
        names = [v["name"] for v in self.svc.list_venues()]
        self.assertEqual(names, ["Alpha Hall", "Zulu Hall"])


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_menu_item(self):
        item = self.svc.add_menu_item(
            "Salad", category="salad", price_per_guest_cents=1800,
            allergens="sesame", dietary_tags="vegan")
        self.assertEqual(item["allergens"], "sesame")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_menu_item("X", category="brunch")

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_menu_item("X", price_per_guest_cents=-5)

    def test_float_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_menu_item("X", price_per_guest_cents=10.5)

    def test_package_price_defaults_to_item_sum(self):
        a = self.svc.add_menu_item("A", price_per_guest_cents=1000)
        b = self.svc.add_menu_item("B", price_per_guest_cents=2500)
        package = self.svc.add_menu_package("Pkg", item_ids=[a["id"], b["id"]])
        self.assertEqual(package["price_per_guest_cents"], 3500)
        self.assertEqual(len(package["items"]), 2)

    def test_package_explicit_price_wins(self):
        a = self.svc.add_menu_item("A", price_per_guest_cents=1000)
        package = self.svc.add_menu_package(
            "Pkg", price_per_guest_cents=900, item_ids=[a["id"]])
        self.assertEqual(package["price_per_guest_cents"], 900)

    def test_package_unknown_item_rejected(self):
        with self.assertRaises(NotFoundError):
            self.svc.add_menu_package("Pkg", item_ids=[4242])

    def test_package_duplicate_items_rejected(self):
        a = self.svc.add_menu_item("A")
        with self.assertRaises(ValidationError):
            self.svc.add_menu_package("Pkg", item_ids=[a["id"], a["id"]])

    def test_add_package_item_with_portions(self):
        a = self.svc.add_menu_item("A")
        package = self.svc.add_menu_package("Pkg")
        row = self.svc.add_package_item(package["id"], a["id"],
                                        qty_per_guest=0.5)
        self.assertEqual(row["qty_per_guest_milli"], 500)

    def test_add_same_package_item_twice_conflicts(self):
        a = self.svc.add_menu_item("A")
        package = self.svc.add_menu_package("Pkg", item_ids=[a["id"]])
        with self.assertRaises(ConflictError):
            self.svc.add_package_item(package["id"], a["id"])

    def test_remove_package_item(self):
        a = self.svc.add_menu_item("A")
        package = self.svc.add_menu_package("Pkg", item_ids=[a["id"]])
        self.svc.remove_package_item(package["id"], a["id"])
        self.assertEqual(self.svc.get_package(package["id"])["items"], [])

    def test_remove_missing_package_item(self):
        a = self.svc.add_menu_item("A")
        package = self.svc.add_menu_package("Pkg")
        with self.assertRaises(NotFoundError):
            self.svc.remove_package_item(package["id"], a["id"])

    def test_zero_portions_rejected(self):
        a = self.svc.add_menu_item("A")
        package = self.svc.add_menu_package("Pkg")
        with self.assertRaises(ValidationError):
            self.svc.add_package_item(package["id"], a["id"], qty_per_guest=0)


class IngredientRecipeTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.item = self.svc.add_menu_item("Chicken dish")

    def test_add_ingredient(self):
        ing = self.svc.add_ingredient("Chicken", unit="kg",
                                      supplier="Meats",
                                      unit_cost_cents=4200)
        self.assertEqual(ing["supplier"], "Meats")

    def test_duplicate_ingredient_rejected(self):
        self.svc.add_ingredient("Chicken", unit="kg")
        with self.assertRaises(ConflictError):
            self.svc.add_ingredient("Chicken", unit="kg")

    def test_same_name_different_unit_ok(self):
        self.svc.add_ingredient("Milk", unit="liter")
        self.svc.add_ingredient("Milk", unit="carton")
        self.assertEqual(len(self.svc.list_ingredients()), 2)

    def test_recipe_line(self):
        ing = self.svc.add_ingredient("Chicken", unit="kg")
        row = self.svc.add_recipe_line(self.item["id"], ing["id"], 0.25)
        self.assertEqual(row["qty_per_guest_milli"], 250)
        self.assertEqual(row["qty_per_guest"], "0.25")

    def test_duplicate_recipe_line_rejected(self):
        ing = self.svc.add_ingredient("Chicken", unit="kg")
        self.svc.add_recipe_line(self.item["id"], ing["id"], 0.25)
        with self.assertRaises(ConflictError):
            self.svc.add_recipe_line(self.item["id"], ing["id"], 0.3)

    def test_recipe_zero_qty_rejected(self):
        ing = self.svc.add_ingredient("Chicken", unit="kg")
        with self.assertRaises(ValidationError):
            self.svc.add_recipe_line(self.item["id"], ing["id"], 0)

    def test_list_recipe(self):
        ing = self.svc.add_ingredient("Chicken", unit="kg", supplier="M")
        self.svc.add_recipe_line(self.item["id"], ing["id"], "0.25")
        rows = self.svc.list_recipe(self.item["id"])
        self.assertEqual(rows[0]["ingredient_name"], "Chicken")
        self.assertEqual(rows[0]["supplier"], "M")


if __name__ == "__main__":
    unittest.main()
