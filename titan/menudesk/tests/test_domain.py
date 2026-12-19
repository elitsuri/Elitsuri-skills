import unittest
from decimal import Decimal

from menudesk.domain import (
    DEFAULT_TARGET_PERCENT, VAT_RATE, Dish, Ingredient, RecipeLine,
    food_cost_percent, money, percent1, price_ex_vat, price_incl_vat,
    recommended_price, to_decimal, vat_amount,
)
from menudesk.errors import ValidationError

D = Decimal


def ing(name="Rice", unit="kg", price="10", waste="0"):
    return Ingredient(name=name, unit=unit, price_per_unit=D(price),
                      waste_percent=D(waste))


def dish_with(cost_price="10", qty="1", sale="40", waste="0", target=None):
    ingredient = ing(price=cost_price, waste=waste)
    ingredient.id = 1
    return Dish(name="Plate", sale_price=D(sale), target_percent=target,
                lines=[RecipeLine(ingredient_id=1, quantity=D(qty),
                                  ingredient=ingredient)])


class TestDecimalBoundary(unittest.TestCase):
    def test_string_decimal(self):
        self.assertEqual(to_decimal("12.34", "x"), D("12.34"))

    def test_int_decimal(self):
        self.assertEqual(to_decimal(7, "x"), D(7))

    def test_decimal_passthrough(self):
        self.assertEqual(to_decimal(D("1.5"), "x"), D("1.5"))

    def test_float_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal(0.1, "x")

    def test_bool_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal(True, "x")

    def test_none_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal(None, "x")

    def test_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal("abc", "x")

    def test_empty_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal("  ", "x")

    def test_infinity_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal("Infinity", "x")

    def test_nan_rejected(self):
        with self.assertRaises(ValidationError):
            to_decimal("NaN", "x")

    def test_thousands_separator(self):
        self.assertEqual(to_decimal("1,234.50", "x"), D("1234.50"))

    def test_money_rounds_half_up(self):
        self.assertEqual(money(D("1.005")), D("1.01"))
        self.assertEqual(money(D("1.004")), D("1.00"))

    def test_percent_rounds_half_up(self):
        self.assertEqual(percent1(D("30.05")), D("30.1"))


class TestIngredientMath(unittest.TestCase):
    def test_no_waste_effective_equals_price(self):
        self.assertEqual(ing(price="38").effective_unit_cost, D("38"))

    def test_waste_20_percent(self):
        # 10 / 0.8 = 12.5 exactly
        self.assertEqual(ing(price="10", waste="20").effective_unit_cost, D("12.5"))

    def test_waste_50_percent_doubles(self):
        self.assertEqual(ing(price="10", waste="50").effective_unit_cost, D("20"))

    def test_waste_25_percent(self):
        self.assertEqual(ing(price="14", waste="25").effective_unit_cost,
                         D("14") / D("0.75"))

    def test_usable_fraction(self):
        self.assertEqual(ing(waste="12").usable_fraction, D("0.88"))

    def test_line_cost_kg(self):
        self.assertEqual(ing(price="40").line_cost(D("0.2")), D("8.0"))

    def test_line_cost_with_waste(self):
        # 0.15 kg potatoes at 4.80/kg, 20% waste -> 0.15 * 6.00 = 0.90
        self.assertEqual(ing(price="4.80", waste="20").line_cost(D("0.15")), D("0.90"))

    def test_line_cost_units(self):
        egg = ing(name="Egg", unit="unit", price="0.85")
        self.assertEqual(egg.line_cost(D("3")), D("2.55"))

    def test_line_cost_liters(self):
        milk = ing(name="Milk", unit="liter", price="6.40", waste="4")
        self.assertEqual(milk.line_cost(D("0.15")), D("0.15") * D("6.40") / D("0.96"))

    def test_zero_price_allowed(self):
        self.assertEqual(ing(price="0").effective_unit_cost, D("0"))

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            ing(price="-1")

    def test_waste_100_rejected(self):
        with self.assertRaises(ValidationError):
            ing(waste="100")

    def test_waste_over_100_rejected(self):
        with self.assertRaises(ValidationError):
            ing(waste="150")

    def test_negative_waste_rejected(self):
        with self.assertRaises(ValidationError):
            ing(waste="-5")

    def test_bad_unit_rejected(self):
        with self.assertRaises(ValidationError):
            ing(unit="gram")

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            ing(name="   ")

    def test_name_whitespace_normalized(self):
        self.assertEqual(ing(name="  Ground   beef ").name, "Ground beef")

    def test_zero_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            ing().line_cost(D("0"))

    def test_negative_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            RecipeLine(ingredient_id=1, quantity=D("-1"))


class TestVatAndRecommended(unittest.TestCase):
    def test_vat_rate_is_18_percent(self):
        self.assertEqual(VAT_RATE, D("0.18"))

    def test_price_incl_vat(self):
        self.assertEqual(price_incl_vat(D("100")), D("118.00"))

    def test_price_ex_vat(self):
        self.assertEqual(price_ex_vat(D("118")), D("100"))

    def test_vat_round_trip(self):
        self.assertEqual(price_ex_vat(price_incl_vat(D("52"))), D("52"))

    def test_vat_amount(self):
        self.assertEqual(vat_amount(D("50")), D("9.00"))

    def test_recommended_at_30(self):
        self.assertEqual(recommended_price(D("9"), D("30")), D("30"))

    def test_recommended_at_25(self):
        self.assertEqual(recommended_price(D("10"), D("25")), D("40"))

    def test_recommended_at_35(self):
        self.assertEqual(recommended_price(D("7"), D("35")), D("20"))

    def test_recommended_zero_cost(self):
        self.assertEqual(recommended_price(D("0"), D("30")), D("0"))

    def test_recommended_bad_target_zero(self):
        with self.assertRaises(ValidationError):
            recommended_price(D("9"), D("0"))

    def test_recommended_bad_target_100(self):
        with self.assertRaises(ValidationError):
            recommended_price(D("9"), D("100"))

    def test_default_target_is_30(self):
        self.assertEqual(DEFAULT_TARGET_PERCENT, D("30"))


class TestDishMath(unittest.TestCase):
    def test_dish_cost_sums_lines(self):
        a, b = ing(name="A", price="40"), ing(name="B", price="10")
        a.id, b.id = 1, 2
        dish = Dish(name="X", sale_price=D("50"), lines=[
            RecipeLine(1, D("0.2"), a), RecipeLine(2, D("0.3"), b)])
        self.assertEqual(dish.cost, D("11.0"))

    def test_empty_dish_cost_zero(self):
        self.assertEqual(Dish(name="X", sale_price=D("10")).cost, D("0"))

    def test_food_cost_percent(self):
        self.assertEqual(dish_with("9", "1", "30").food_cost_percent, D("30"))

    def test_food_cost_function(self):
        self.assertEqual(food_cost_percent(D("12"), D("40")), D("30"))

    def test_food_cost_free_dish_none(self):
        self.assertIsNone(dish_with("9", "1", "0").food_cost_percent)
        self.assertIsNone(food_cost_percent(D("9"), D("0")))

    def test_exactly_on_target_not_over(self):
        self.assertFalse(dish_with("9", "1", "30").is_over_target(D("30")))

    def test_just_over_target(self):
        self.assertTrue(dish_with("9.01", "1", "30").is_over_target(D("30")))

    def test_under_target_not_over(self):
        self.assertFalse(dish_with("6", "1", "30").is_over_target(D("30")))

    def test_free_dish_with_cost_is_over(self):
        self.assertTrue(dish_with("5", "1", "0").is_over_target(D("30")))

    def test_free_dish_no_cost_not_over(self):
        dish = Dish(name="Water", sale_price=D("0"))
        self.assertFalse(dish.is_over_target(D("30")))

    def test_per_dish_target_overrides_global(self):
        dish = dish_with("12", "1", "40", target=D("35"))  # 30% food cost
        self.assertFalse(dish.is_over_target(D("25")))
        self.assertEqual(dish.effective_target(D("25")), D("35"))

    def test_gross_profit(self):
        self.assertEqual(dish_with("10", "1", "40").gross_profit, D("30"))

    def test_negative_profit(self):
        self.assertEqual(dish_with("50", "1", "40").gross_profit, D("-10"))

    def test_margin_percent(self):
        self.assertEqual(dish_with("10", "1", "40").margin_percent, D("75"))

    def test_margin_free_dish_none(self):
        self.assertIsNone(dish_with("10", "1", "0").margin_percent)

    def test_sale_price_incl_vat(self):
        self.assertEqual(dish_with(sale="50").sale_price_incl_vat, D("59.00"))

    def test_recommended_prices(self):
        dish = dish_with("9", "1", "20")
        self.assertEqual(dish.recommended_price(D("30")), D("30"))
        self.assertEqual(dish.recommended_price_incl_vat(D("30")), D("35.40"))

    def test_recommended_uses_dish_target(self):
        dish = dish_with("10", "1", "20", target=D("25"))
        self.assertEqual(dish.recommended_price(D("30")), D("40"))

    def test_waste_flows_into_dish_cost(self):
        # 0.2 kg at 38/kg with 12% waste
        dish = dish_with("38", "0.2", "52", waste="12")
        self.assertEqual(dish.cost, D("0.2") * D("38") / D("0.88"))

    def test_negative_sale_price_rejected(self):
        with self.assertRaises(ValidationError):
            Dish(name="X", sale_price=D("-1"))

    def test_bad_dish_target_rejected(self):
        with self.assertRaises(ValidationError):
            Dish(name="X", sale_price=D("10"), target_percent=D("0"))

    def test_line_without_ingredient_raises(self):
        line = RecipeLine(ingredient_id=1, quantity=D("1"))
        with self.assertRaises(ValidationError):
            _ = line.cost

    def test_exact_decimal_no_float_noise(self):
        # 0.1 * 3 in Decimal is exactly 0.3
        dish = dish_with("0.1", "3", "1")
        self.assertEqual(dish.cost, D("0.3"))


if __name__ == "__main__":
    unittest.main()
