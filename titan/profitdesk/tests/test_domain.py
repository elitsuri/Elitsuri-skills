import unittest
from decimal import Decimal

from profitdesk.domain import (
    BusinessType, Product, Settings, TrafficLight, analyze,
    format_ils, format_percent, format_roas, parse_decimal, parse_money,
    parse_percent, quantize_money, traffic_light_for_margin,
)
from profitdesk.errors import ValidationError

D = Decimal


def product(**overrides):
    data = dict(
        sku="SKU-1", name="Widget", sale_price_incl_vat=D("118.00"),
        product_cost=D("59.00"), shipping_cost=D("11.80"),
        packaging_cost=D("5.90"), ad_cost_per_sale=D("11.80"),
    )
    data.update(overrides)
    return Product(**data)


AUTH = Settings(business_type=BusinessType.AUTHORIZED)
EXEMPT = Settings(business_type=BusinessType.EXEMPT)


class AuthorizedMathTests(unittest.TestCase):
    def test_net_revenue_extracts_18_percent_vat(self):
        self.assertEqual(analyze(product(), AUTH).net_revenue, D("100.00"))

    def test_product_cost_input_vat_reclaimed(self):
        a = analyze(product(), AUTH)
        self.assertEqual(a.expected_product_cost, D("50.00"))

    def test_shipping_and_packaging_reclaimed(self):
        a = analyze(product(), AUTH)
        self.assertEqual(a.shipping_cost, D("10.00"))
        self.assertEqual(a.packaging_cost, D("5.00"))

    def test_ad_cost_reclaimed(self):
        self.assertEqual(analyze(product(), AUTH).ad_cost, D("10.00"))

    def test_hand_verified_profit(self):
        # 100 - 50 - 10 - 5 - 10 = 25
        self.assertEqual(analyze(product(), AUTH).profit_per_order, D("25.00"))

    def test_hand_verified_margin(self):
        self.assertEqual(analyze(product(), AUTH).margin_percent, D("25.00"))

    def test_green_at_25_percent(self):
        self.assertIs(analyze(product(), AUTH).traffic_light, TrafficLight.GREEN)

    def test_max_ad_spend_grossed_up_by_vat(self):
        # Contribution before ads 35 ex-VAT -> 35 * 1.18 = 41.30 gross.
        self.assertEqual(analyze(product(), AUTH).max_ad_spend, D("41.30"))

    def test_min_roas(self):
        # 118 / 41.30 = 2.857142...
        self.assertEqual(analyze(product(), AUTH).min_roas, D("2.8571"))

    def test_actual_roas_gross_over_gross(self):
        self.assertEqual(analyze(product(), AUTH).actual_roas, D("10.0000"))

    def test_spending_exactly_max_ad_breaks_even(self):
        a = analyze(product(ad_cost_per_sale=D("41.30")), AUTH)
        self.assertEqual(a.profit_per_order, D("0.00"))

    def test_one_agora_over_max_ad_loses_money(self):
        a = analyze(product(ad_cost_per_sale=D("41.48")), AUTH)
        self.assertLess(a.profit_per_order, D("0"))

    def test_payment_fee_on_gross_then_reclaimed(self):
        # 10% of 118 = 11.80 gross -> 10.00 effective.
        a = analyze(product(payment_fee_percent=D("10")), AUTH)
        self.assertEqual(a.payment_fee, D("10.00"))
        self.assertEqual(a.profit_per_order, D("15.00"))

    def test_platform_fee_spread_and_reclaimed(self):
        settings = Settings(platform_monthly_fee=D("118.00"),
                            platform_monthly_orders=100)
        a = analyze(product(), settings)
        self.assertEqual(a.platform_fee_per_order, D("1.00"))
        self.assertEqual(a.profit_per_order, D("24.00"))

    def test_custom_vat_rate(self):
        settings = Settings(vat_rate_percent=D("10"))
        p = product(sale_price_incl_vat=D("110.00"), product_cost=D("0"),
                    shipping_cost=D("0"), packaging_cost=D("0"),
                    ad_cost_per_sale=D("0"))
        self.assertEqual(analyze(p, settings).net_revenue, D("100.00"))

    def test_zero_vat_rate_authorized_equals_gross(self):
        settings = Settings(vat_rate_percent=D("0"))
        self.assertEqual(analyze(product(), settings).net_revenue, D("118.00"))


class ExemptMathTests(unittest.TestCase):
    def test_no_vat_extraction(self):
        self.assertEqual(analyze(product(), EXEMPT).net_revenue, D("118.00"))

    def test_costs_at_face_value(self):
        a = analyze(product(), EXEMPT)
        self.assertEqual(a.expected_product_cost, D("59.00"))
        self.assertEqual(a.shipping_cost, D("11.80"))

    def test_hand_verified_profit(self):
        # 118 - 59 - 11.80 - 5.90 - 11.80 = 29.50
        self.assertEqual(analyze(product(), EXEMPT).profit_per_order, D("29.50"))

    def test_margin_on_full_price(self):
        self.assertEqual(analyze(product(), EXEMPT).margin_percent, D("25.00"))

    def test_max_ad_spend_not_grossed_up(self):
        self.assertEqual(analyze(product(), EXEMPT).max_ad_spend, D("41.30"))

    def test_payment_fee_at_face_value(self):
        p = product(sale_price_incl_vat=D("100.00"),
                    payment_fee_percent=D("2.5"))
        self.assertEqual(analyze(p, EXEMPT).payment_fee, D("2.50"))

    def test_platform_fee_at_face_value(self):
        settings = Settings(business_type=BusinessType.EXEMPT,
                            platform_monthly_fee=D("118.00"),
                            platform_monthly_orders=100)
        a = analyze(product(), settings)
        self.assertEqual(a.platform_fee_per_order, D("1.18"))

    def test_exempt_keeps_more_when_costs_carry_no_vat_share(self):
        # With zero costs, exempt keeps the whole price.
        p = product(product_cost=D("0"), shipping_cost=D("0"),
                    packaging_cost=D("0"), ad_cost_per_sale=D("0"))
        self.assertGreater(analyze(p, EXEMPT).profit_per_order,
                           analyze(p, AUTH).profit_per_order)


class ReturnsTests(unittest.TestCase):
    def simple(self, **kw):
        data = dict(sale_price_incl_vat=D("100.00"), product_cost=D("40.00"),
                    shipping_cost=D("10.00"), packaging_cost=D("0"),
                    ad_cost_per_sale=D("0"), returns_percent=D("10"))
        data.update(kw)
        return product(**data)

    def test_expected_revenue_after_returns(self):
        self.assertEqual(analyze(self.simple(), EXEMPT).expected_revenue,
                         D("90.00"))

    def test_returned_product_cost_recovered(self):
        self.assertEqual(analyze(self.simple(), EXEMPT).expected_product_cost,
                         D("36.00"))

    def test_shipping_is_sunk_on_returns(self):
        a = analyze(self.simple(), EXEMPT)
        self.assertEqual(a.shipping_cost, D("10.00"))
        self.assertEqual(a.profit_per_order, D("44.00"))  # 90-36-10

    def test_zero_returns_full_revenue(self):
        a = analyze(self.simple(returns_percent=D("0")), EXEMPT)
        self.assertEqual(a.expected_revenue, D("100.00"))

    def test_high_returns_can_turn_profit_negative(self):
        a = analyze(self.simple(returns_percent=D("90")), EXEMPT)
        self.assertLess(a.profit_per_order, D("0"))

    def test_returns_100_rejected(self):
        with self.assertRaises(ValidationError):
            self.simple(returns_percent=D("100"))

    def test_returns_over_100_rejected(self):
        with self.assertRaises(ValidationError):
            self.simple(returns_percent=D("150"))


class RoasAndTrafficTests(unittest.TestCase):
    def test_min_roas_none_when_losing_before_ads(self):
        p = product(sale_price_incl_vat=D("10.00"), product_cost=D("50.00"),
                    shipping_cost=D("0"), packaging_cost=D("0"),
                    ad_cost_per_sale=D("0"))
        a = analyze(p, EXEMPT)
        self.assertLess(a.max_ad_spend, D("0"))
        self.assertIsNone(a.min_roas)

    def test_actual_roas_none_without_ad_spend(self):
        a = analyze(product(ad_cost_per_sale=D("0")), AUTH)
        self.assertIsNone(a.actual_roas)

    def test_actual_above_min_means_profitable(self):
        a = analyze(product(), AUTH)
        self.assertGreater(a.actual_roas, a.min_roas)
        self.assertGreater(a.profit_per_order, D("0"))

    def test_actual_below_min_means_losing(self):
        a = analyze(product(ad_cost_per_sale=D("59.00")), AUTH)
        self.assertLess(a.actual_roas, a.min_roas)
        self.assertLess(a.profit_per_order, D("0"))

    def test_traffic_green_boundary(self):
        self.assertIs(traffic_light_for_margin(D("20.00")), TrafficLight.GREEN)

    def test_traffic_just_below_green_is_yellow(self):
        self.assertIs(traffic_light_for_margin(D("19.99")), TrafficLight.YELLOW)

    def test_traffic_yellow_boundary(self):
        self.assertIs(traffic_light_for_margin(D("5.00")), TrafficLight.YELLOW)

    def test_traffic_just_below_yellow_is_red(self):
        self.assertIs(traffic_light_for_margin(D("4.99")), TrafficLight.RED)

    def test_traffic_zero_and_negative_are_red(self):
        self.assertIs(traffic_light_for_margin(D("0")), TrafficLight.RED)
        self.assertIs(traffic_light_for_margin(D("-30")), TrafficLight.RED)

    def test_contribution_before_ads(self):
        a = analyze(product(), AUTH)
        self.assertEqual(a.contribution_before_ads, D("35.00"))


class RoundingTests(unittest.TestCase):
    def test_quantize_half_up(self):
        self.assertEqual(quantize_money(D("1.005")), D("1.01"))
        self.assertEqual(quantize_money(D("1.004")), D("1.00"))

    def test_parse_money_half_up_from_text(self):
        self.assertEqual(parse_money("10.005", "x"), D("10.01"))

    def test_component_rounding_agorot(self):
        # 100 / 1.18 = 84.7457... -> 84.75
        p = product(sale_price_incl_vat=D("100.00"), product_cost=D("0"),
                    shipping_cost=D("0"), packaging_cost=D("0"),
                    ad_cost_per_sale=D("0"))
        self.assertEqual(analyze(p, AUTH).net_revenue, D("84.75"))

    def test_breakdown_always_adds_up(self):
        cases = [
            product(),
            product(sale_price_incl_vat=D("89.90"), product_cost=D("31.33"),
                    payment_fee_percent=D("2.9"), returns_percent=D("7.5"),
                    ad_cost_per_sale=D("13.37")),
            product(sale_price_incl_vat=D("29.00"), product_cost=D("5.90"),
                    returns_percent=D("1"), payment_fee_percent=D("3.5")),
        ]
        settings = Settings(platform_monthly_fee=D("99.00"),
                            platform_monthly_orders=37)
        for p in cases:
            for s in (AUTH, EXEMPT, settings):
                a = analyze(p, s)
                self.assertEqual(
                    a.expected_revenue - a.total_costs, a.profit_per_order)

    def test_projected_monthly(self):
        a = analyze(product(monthly_units=10), AUTH)
        self.assertEqual(a.projected_monthly_profit, D("250.00"))
        self.assertEqual(a.projected_monthly_revenue, D("1000.00"))

    def test_projected_monthly_zero_units(self):
        a = analyze(product(monthly_units=0), AUTH)
        self.assertEqual(a.projected_monthly_profit, D("0.00"))


class ValidationTests(unittest.TestCase):
    def test_float_money_rejected(self):
        with self.assertRaises(ValidationError):
            parse_decimal(1.5, "x")

    def test_bool_rejected(self):
        with self.assertRaises(ValidationError):
            parse_decimal(True, "x")

    def test_negative_money_rejected(self):
        with self.assertRaises(ValidationError):
            product(product_cost=D("-1"))

    def test_zero_price_rejected(self):
        with self.assertRaises(ValidationError):
            product(sale_price_incl_vat=D("0"))

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            product(sale_price_incl_vat=D("-5"))

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            product(name="  ")

    def test_long_name_rejected(self):
        with self.assertRaises(ValidationError):
            product(name="x" * 201)

    def test_bad_sku_rejected(self):
        for sku in ("", "has space", "slash/sku", "-leading", "x" * 65):
            with self.assertRaises(ValidationError):
                product(sku=sku)

    def test_good_sku_forms(self):
        for sku in ("A", "SKU-1", "a.b_c-2", "123"):
            self.assertEqual(product(sku=sku).sku, sku)

    def test_hebrew_name_accepted(self):
        self.assertEqual(product(name="ספל קרמיקה").name, "ספל קרמיקה")

    def test_payment_fee_over_100_rejected(self):
        with self.assertRaises(ValidationError):
            product(payment_fee_percent=D("101"))

    def test_negative_percent_rejected(self):
        with self.assertRaises(ValidationError):
            parse_percent("-1", "x")

    def test_garbage_number_rejected(self):
        with self.assertRaises(ValidationError):
            parse_decimal("abc", "x")

    def test_empty_number_rejected(self):
        with self.assertRaises(ValidationError):
            parse_decimal(" ", "x")

    def test_nan_and_infinity_rejected(self):
        for text in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(ValidationError):
                parse_decimal(text, "x")

    def test_money_with_shekel_sign_and_commas(self):
        self.assertEqual(parse_money("1,234.50 ₪", "x"), D("1234.50"))

    def test_percent_sign_suffix(self):
        self.assertEqual(parse_percent("2.5%", "x"), D("2.5000"))

    def test_platform_fee_without_orders_rejected(self):
        with self.assertRaises(ValidationError):
            Settings(platform_monthly_fee=D("100.00"),
                     platform_monthly_orders=0)

    def test_platform_zero_fee_zero_orders_ok(self):
        self.assertEqual(Settings().platform_fee_per_order_gross(), D("0.00"))

    def test_business_type_aliases(self):
        self.assertIs(BusinessType.parse("osek-murshe"),
                      BusinessType.AUTHORIZED)
        self.assertIs(BusinessType.parse("patur"), BusinessType.EXEMPT)
        self.assertIs(BusinessType.parse(" EXEMPT "), BusinessType.EXEMPT)

    def test_business_type_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            BusinessType.parse("company")

    def test_monthly_units_must_be_whole(self):
        with self.assertRaises(ValidationError):
            product(monthly_units="2.5")

    def test_monthly_units_negative_rejected(self):
        with self.assertRaises(ValidationError):
            product(monthly_units=-1)

    def test_with_changes_unknown_field(self):
        with self.assertRaises(ValidationError):
            product().with_changes(color="red")

    def test_with_changes_keeps_original(self):
        original = product()
        changed = original.with_changes(sale_price_incl_vat=D("200.00"))
        self.assertEqual(original.sale_price_incl_vat, D("118.00"))
        self.assertEqual(changed.sale_price_incl_vat, D("200.00"))

    def test_product_dict_round_trip(self):
        p = product(payment_fee_percent=D("2.9"), monthly_units=7)
        self.assertEqual(Product.from_dict(p.to_dict()), p)

    def test_settings_dict_round_trip(self):
        s = Settings(business_type=BusinessType.EXEMPT,
                     platform_monthly_fee=D("59.00"),
                     platform_monthly_orders=25)
        self.assertEqual(Settings.from_dict(s.to_dict()), s)

    def test_formatting(self):
        self.assertEqual(format_ils(D("1234.5")), "1,234.50 ₪")
        self.assertEqual(format_percent(D("25")), "25.00%")
        self.assertEqual(format_roas(D("2.8571")), "2.86x")
        self.assertEqual(format_roas(None), "-")


if __name__ == "__main__":
    unittest.main()
