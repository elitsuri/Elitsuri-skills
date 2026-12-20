import unittest
from datetime import date, datetime, timedelta

from helpers import future, make_customer, make_pet, make_service
from petdesk import domain as d
from petdesk.errors import ConflictError, NotFoundError, ValidationError


class MoneyTests(unittest.TestCase):
    def test_vat_split_known_values(self):
        self.assertEqual(d.vat_split(11800), (10000, 1800, 11800))
        self.assertEqual(d.vat_split(0), (0, 0, 0))
        self.assertEqual(d.vat_split(100), (85, 15, 100))

    def test_vat_split_always_sums(self):
        for gross in range(0, 5000, 37):
            net, vat, total = d.vat_split(gross)
            self.assertEqual(net + vat, total)
            self.assertEqual(total, gross)

    def test_vat_add(self):
        self.assertEqual(d.vat_add(10000), (10000, 1800, 11800))
        self.assertEqual(d.vat_add(1), (1, 0, 1))
        self.assertEqual(d.vat_add(3), (3, 1, 4))  # 0.54 rounds up

    def test_vat_rejects_negative_and_bool(self):
        with self.assertRaises(ValidationError):
            d.vat_split(-1)
        with self.assertRaises(ValidationError):
            d.vat_add(True)

    def test_round_half_up(self):
        self.assertEqual(d.round_half_up_div(5, 2), 3)
        self.assertEqual(d.round_half_up_div(3, 2), 2)
        self.assertEqual(d.round_half_up_div(-5, 2), -3)

    def test_percent_of(self):
        self.assertEqual(d.percent_of(10000, 30), 3000)
        self.assertEqual(d.percent_of(999, 50), 500)
        with self.assertRaises(ValidationError):
            d.percent_of(100, 101)

    def test_discount_gross(self):
        self.assertEqual(d.discount_gross(10000, 10), 9000)
        self.assertEqual(d.discount_gross(10000, 100), 0)

    def test_line_gross(self):
        self.assertEqual(d.line_gross_cents(3, 1000, 10), 2700)
        with self.assertRaises(ValidationError):
            d.line_gross_cents(0, 1000)

    def test_totals_from_lines(self):
        totals = d.totals_from_lines([(2, 11800, 0), (1, 10000, 10)],
                                     deposit_percent=30)
        self.assertEqual(totals["subtotal_cents"], 33600)
        self.assertEqual(totals["discount_cents"], 1000)
        self.assertEqual(totals["gross_cents"], 32600)
        self.assertEqual(totals["net_cents"] + totals["vat_cents"], 32600)
        self.assertEqual(totals["deposit_required_cents"], 9780)

    def test_format_cents(self):
        self.assertEqual(d.format_cents(12345), "123.45")
        self.assertEqual(d.format_cents(-50), "-0.50")
        self.assertEqual(d.format_cents(0), "0.00")

    def test_margin_and_suggested_price(self):
        self.assertEqual(d.margin_percent_x100(6000, 10000), 4000)
        self.assertEqual(d.margin_percent_x100(6000, 0), 0)
        self.assertEqual(d.suggested_gross_price_cents(6000, 40), 10000)
        with self.assertRaises(ValidationError):
            d.suggested_gross_price_cents(6000, 96)


class SizeAndAgeTests(unittest.TestCase):
    def test_size_boundaries(self):
        self.assertEqual(d.size_class_for_weight(1), "S")
        self.assertEqual(d.size_class_for_weight(9999), "S")
        self.assertEqual(d.size_class_for_weight(10000), "M")
        self.assertEqual(d.size_class_for_weight(24999), "M")
        self.assertEqual(d.size_class_for_weight(25000), "L")
        self.assertEqual(d.size_class_for_weight(39999), "L")
        self.assertEqual(d.size_class_for_weight(40000), "XL")
        self.assertEqual(d.size_class_for_weight(90000), "XL")

    def test_size_rejects_bad_weight(self):
        for bad in (0, -5, "10", 10.5, True, 10**9):
            with self.assertRaises(ValidationError):
                d.size_class_for_weight(bad)

    def test_pet_age(self):
        age = d.pet_age("2020-06-15", on=date(2026, 6, 14))
        self.assertEqual(age["age_years"], 5)
        self.assertEqual(age["age_months"], 71)
        age = d.pet_age("2020-06-15", on=date(2026, 6, 15))
        self.assertEqual(age["age_years"], 6)
        self.assertEqual(age["age_months"], 72)

    def test_pet_age_future_rejected(self):
        with self.assertRaises(ValidationError):
            d.pet_age(date.today() + timedelta(days=1))

    def test_service_duration_by_size(self):
        self.assertEqual(d.service_duration_minutes(60, 15, "S"), 60)
        self.assertEqual(d.service_duration_minutes(60, 15, "M"), 75)
        self.assertEqual(d.service_duration_minutes(60, 15, "L"), 90)
        self.assertEqual(d.service_duration_minutes(60, 15, "XL"), 105)
        with self.assertRaises(ValidationError):
            d.service_duration_minutes(4, 15, "S")


class CancellationTierTests(unittest.TestCase):
    def fee(self, hours_before):
        start = datetime(2027, 1, 10, 10, 0)
        return d.cancellation_fee(10000, start,
                                  start - timedelta(hours=hours_before))

    def test_tiers(self):
        self.assertEqual(self.fee(100), (0, 0, 100))
        self.assertEqual(self.fee(48)[1], 0)
        self.assertEqual(self.fee(47), (2500, 25, 47))
        self.assertEqual(self.fee(24)[1], 25)
        self.assertEqual(self.fee(23), (5000, 50, 23))
        self.assertEqual(self.fee(4)[1], 50)
        self.assertEqual(self.fee(3), (10000, 100, 3))
        self.assertEqual(self.fee(0)[1], 100)
        self.assertEqual(self.fee(-2)[1], 100)


class LoyaltyMathTests(unittest.TestCase):
    def test_earn(self):
        self.assertEqual(d.loyalty_points_earned(0), 0)
        self.assertEqual(d.loyalty_points_earned(999), 0)
        self.assertEqual(d.loyalty_points_earned(1000), 1)
        self.assertEqual(d.loyalty_points_earned(25900), 25)

    def test_redeem_cap(self):
        # 20% of 10000 = 2000 cents = 20 points max.
        self.assertEqual(d.loyalty_max_redeem_points(100, 10000), 20)
        self.assertEqual(d.loyalty_max_redeem_points(5, 10000), 5)
        self.assertEqual(d.loyalty_max_redeem_points(100, 400), 0)


class ValidationTests(unittest.TestCase):
    def test_parse_date_and_datetime(self):
        self.assertEqual(d.parse_date("2026-01-02"), date(2026, 1, 2))
        self.assertEqual(d.parse_datetime("2026-01-02 10:30"),
                         datetime(2026, 1, 2, 10, 30))
        with self.assertRaises(ValidationError):
            d.parse_date("not a date")
        with self.assertRaises(ValidationError):
            d.parse_datetime("")

    def test_phone_email_choice(self):
        self.assertEqual(d.validate_phone("050-1234567"), "050-1234567")
        with self.assertRaises(ValidationError):
            d.validate_phone("abc")
        with self.assertRaises(ValidationError):
            d.validate_email("no-at-sign")
        with self.assertRaises(ValidationError):
            d.validate_choice("wolf", "species", d.SPECIES)

    def test_skills(self):
        self.assertEqual(d.validate_skills("bathing, nails"),
                         ["bathing", "nails"])
        self.assertEqual(d.validate_skills(["bathing", "bathing"]),
                         ["bathing"])
        with self.assertRaises(ValidationError):
            d.validate_skills(["telepathy"])

    def test_time_of_day(self):
        self.assertEqual(d.parse_time_of_day("09:30"), "09:30")
        with self.assertRaises(ValidationError):
            d.parse_time_of_day("24:00")
        self.assertEqual(d.time_to_minutes("01:30"), 90)

    def test_overlaps_half_open(self):
        self.assertTrue(d.overlaps(0, 10, 9, 20))
        self.assertFalse(d.overlaps(0, 10, 10, 20))
        self.assertFalse(d.overlaps(10, 20, 0, 10))

    def test_add_months_clamps(self):
        self.assertEqual(d.add_months(date(2026, 1, 31), 1),
                         date(2026, 2, 28))


class CustomerPetTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_get_customer(self):
        c = make_customer(self.s, credit_limit_cents=50000)
        self.assertEqual(c["open_balance_cents"], 0)
        self.assertEqual(c["pet_count"], 0)
        self.assertEqual(c["loyalty_points"], 0)

    def test_customer_validation(self):
        with self.assertRaises(ValidationError):
            self.s.add_customer("")
        with self.assertRaises(ValidationError):
            self.s.add_customer("X", discount_percent=101)
        with self.assertRaises(ValidationError):
            self.s.add_customer("X", email="bad")
        with self.assertRaises(ValidationError):
            self.s.add_customer("X", credit_limit_cents=-1)

    def test_customer_not_found(self):
        with self.assertRaises(NotFoundError):
            self.s.get_customer(999)

    def test_customer_search_and_update(self):
        c = make_customer(self.s, name="Dana Levi")
        self.assertEqual(len(self.s.list_customers(search="Dana")), 1)
        self.assertEqual(len(self.s.list_customers(search="zzz")), 0)
        updated = self.s.update_customer(c["id"], discount_percent=15)
        self.assertEqual(updated["discount_percent"], 15)
        with self.assertRaises(ValidationError):
            self.s.update_customer(c["id"], nickname="D")

    def test_add_pet_size_and_age(self):
        pet = make_pet(self.s, weight_grams=32000, birthdate="2021-03-01",
                       breed="Labrador", temperament="friendly",
                       allergies="chicken")
        self.assertEqual(pet["size_class"], "L")
        self.assertGreaterEqual(pet["age_years"], 4)
        self.assertEqual(pet["rabies"]["status"], "valid")

    def test_pet_validation(self):
        c = make_customer(self.s)
        with self.assertRaises(ValidationError):
            self.s.add_pet(c["id"], "Rex", species="dragon")
        with self.assertRaises(ValidationError):
            self.s.add_pet(c["id"], "Rex", weight_grams=0)
        with self.assertRaises(ValidationError):
            self.s.add_pet(c["id"], "Rex",
                           birthdate=(date.today() +
                                      timedelta(days=5)).isoformat())
        with self.assertRaises(NotFoundError):
            self.s.add_pet(999, "Rex")

    def test_pet_for_inactive_customer_blocked(self):
        c = make_customer(self.s)
        self.s.update_customer(c["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.add_pet(c["id"], "Rex")

    def test_update_pet_weight_changes_size(self):
        pet = make_pet(self.s, weight_grams=8000)
        self.assertEqual(pet["size_class"], "S")
        updated = self.s.update_pet(pet["id"], weight_grams=45000)
        self.assertEqual(updated["size_class"], "XL")

    def test_list_pets_filters(self):
        c = make_customer(self.s)
        make_pet(self.s, customer=c, species="dog")
        make_pet(self.s, customer=c, species="cat")
        self.assertEqual(len(self.s.list_pets(customer_id=c["id"])), 2)
        self.assertEqual(len(self.s.list_pets(species="cat")), 1)


class VaccinationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_missing_rabies_status(self):
        pet = make_pet(self.s, vaccinated=False)
        self.assertEqual(pet["rabies"]["status"], "missing")

    def test_expired_and_expiring_status(self):
        pet = make_pet(self.s, vaccinated=False)
        self.s.add_vaccination(
            pet["id"], expires_on=(date.today() -
                                   timedelta(days=1)).isoformat())
        self.assertEqual(self.s.vaccination_status(pet["id"])["status"],
                         "expired")
        pet2 = make_pet(self.s, rabies_days=10)
        self.assertEqual(self.s.vaccination_status(pet2["id"])["status"],
                         "expiring_soon")
        self.assertEqual(self.s.vaccination_status(pet2["id"])["days_left"],
                         10)

    def test_latest_vaccination_wins(self):
        pet = make_pet(self.s, vaccinated=False)
        self.s.add_vaccination(pet["id"], expires_on="2020-01-01")
        self.s.add_vaccination(
            pet["id"],
            expires_on=(date.today() + timedelta(days=365)).isoformat())
        self.assertEqual(self.s.vaccination_status(pet["id"])["status"],
                         "valid")

    def test_vaccination_validation(self):
        pet = make_pet(self.s)
        with self.assertRaises(ValidationError):
            self.s.add_vaccination(pet["id"], kind="magic",
                                   expires_on="2030-01-01")
        with self.assertRaises(ValidationError):
            self.s.add_vaccination(pet["id"])
        with self.assertRaises(ValidationError):
            self.s.add_vaccination(pet["id"], expires_on="2030-01-01",
                                   given_on="2031-01-01")

    def test_expiring_vaccinations_report(self):
        make_pet(self.s, rabies_days=5)
        make_pet(self.s, rabies_days=-3)
        make_pet(self.s, rabies_days=300)
        rows = self.s.expiring_vaccinations(30)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["overdue"])
        self.assertIn("customer_phone", rows[0])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_defaults(self):
        settings = self.s.settings()
        self.assertEqual(settings["rabies_policy"], "block")
        self.assertEqual(settings["deposit_percent"], "30")

    def test_set_and_validate(self):
        self.s.set_setting("rabies_policy", "warn")
        self.assertEqual(self.s.get_setting("rabies_policy"), "warn")
        with self.assertRaises(ValidationError):
            self.s.set_setting("rabies_policy", "ignore")
        with self.assertRaises(ValidationError):
            self.s.set_setting("unknown_key", "1")
        with self.assertRaises(ValidationError):
            self.s.set_setting("deposit_percent", "150")
        with self.assertRaises(NotFoundError):
            self.s.get_setting("nope")


if __name__ == "__main__":
    unittest.main()
