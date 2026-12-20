"""Edge cases and validation matrix (each case is its own test)."""
import unittest
from datetime import date, timedelta

from helpers import (future, future_date, make_appointment, make_customer,
                     make_groom_service, make_groomer, make_pet,
                     make_product, make_service, make_station)
from petdesk import domain as d
from petdesk.errors import ConflictError, NotFoundError, ValidationError


class ExtraFlowTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_inactive_pet_cannot_book(self):
        pet = make_pet(self.s)
        self.s.update_pet(pet["id"], active=False)
        svc = make_groom_service(self.s)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(3))

    def test_inactive_service_cannot_book(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        self.s.update_service(svc["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(3))

    def test_inactive_groomer_cannot_book(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        groomer = make_groomer(self.s)
        self.s.update_staff(groomer["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(3),
                                    groomer_id=groomer["id"])

    def test_inactive_station_cannot_book(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        station = make_station(self.s)
        self.s.update_station(station["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(3),
                                    station_id=station["id"])

    def test_quantity_of_addons(self):
        pet = make_pet(self.s)
        main = make_groom_service(self.s, price=10000, minutes=60)
        addon = make_groom_service(self.s, price=1000, minutes=5, extra=0,
                                   is_addon=True)
        appt = self.s.book_appointment(
            pet["id"], [main["id"], {"service_id": addon["id"], "qty": 3}],
            future(3))
        self.assertEqual(appt["gross_cents"], 13000)
        self.assertEqual(appt["duration_minutes"], 75)

    def test_deposit_threshold_setting(self):
        self.s.set_setting("deposit_threshold_cents", "10000")
        self.s.set_setting("deposit_percent", "50")
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(3))
        self.assertEqual(appt["status"], "pending_deposit")
        self.assertEqual(appt["deposit_required_cents"], 5000)

    def test_checkout_discount_preserved(self):
        customer = make_customer(self.s, discount_percent=20,
                                 credit_limit_cents=100000)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(3))
        for status in ("checked_in", "in_progress", "done"):
            self.s.transition_appointment(appt["id"], status)
        result = self.s.checkout_appointment(appt["id"])
        self.assertEqual(result["invoice"]["gross_cents"], 8000)
        self.assertEqual(result["invoice"]["discount_cents"], 2000)

    def test_backdated_sale_rejected(self):
        # A backdated sale must not sell stock that is expired today.
        p = make_product(self.s, stock=0, price=10000)
        self.s.receive_batch(p["id"], 5,
                             received_on=(date.today() -
                                          timedelta(days=20)).isoformat(),
                             expires_on=(date.today() -
                                         timedelta(days=1)).isoformat())
        with self.assertRaises(ValidationError):
            self.s.pos_sale(
                [{"product_id": p["id"], "qty": 2}],
                sold_on=(date.today() - timedelta(days=5)).isoformat())
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 2}])

    def test_multiple_vaccination_kinds(self):
        pet = make_pet(self.s)
        self.s.add_vaccination(pet["id"], "bordetella",
                               expires_on=future_date(90).isoformat())
        self.assertEqual(
            self.s.vaccination_status(pet["id"], "bordetella")["status"],
            "valid")
        self.assertEqual(
            self.s.vaccination_status(pet["id"], "lepto")["status"],
            "missing")

    def test_customer_open_balance_excludes_void(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                              customer_id=customer["id"], payment_cents=0)
        self.assertEqual(self.s.customer_open_balance(customer["id"]),
                         10000)
        self.s.void_invoice(inv["id"])
        self.assertEqual(self.s.customer_open_balance(customer["id"]), 0)

    def test_boarding_loyalty_redeem(self):
        customer = make_customer(self.s)
        self.s.adjust_loyalty(customer["id"], 100)
        pet = make_pet(self.s, customer=customer)
        kennel = self.s.add_kennel("K", size_class="XL",
                                   nightly_rate_cents=10000)
        stay = self.s.book_boarding(pet["id"], kennel["id"], future_date(0),
                                    future_date(1))
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          loyalty_points_redeem=20,
                                          checkout_on=future_date(1))
        self.assertEqual(result["invoice"]["gross_cents"], 8000)

    def test_appointment_notes_and_warning_stored(self):
        pet = make_pet(self.s, rabies_days=15)
        svc = make_groom_service(self.s)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(3),
                                       notes="Muzzle if needed")
        self.assertEqual(appt["notes"], "Muzzle if needed")
        self.assertIn("expires", appt["vaccination_warning"])


# --- Generated validation matrix: one test method per bad input. ---

def _bad_customer_cases():
    return {
        "empty_name": lambda s: s.add_customer(""),
        "bad_phone": lambda s: s.add_customer("X", phone="call me"),
        "bad_email": lambda s: s.add_customer("X", email="x@"),
        "discount_over": lambda s: s.add_customer("X", discount_percent=101),
        "discount_negative": lambda s: s.add_customer("X",
                                                      discount_percent=-1),
        "credit_negative": lambda s: s.add_customer(
            "X", credit_limit_cents=-100),
        "terms_negative": lambda s: s.add_customer(
            "X", payment_terms_days=-1),
        "name_too_long": lambda s: s.add_customer("x" * 201),
        "name_not_text": lambda s: s.add_customer(42),
    }


def _bad_pet_cases():
    def with_customer(fn):
        def run(s):
            return fn(s, make_customer(s))
        return run
    return {
        "bad_species": with_customer(
            lambda s, c: s.add_pet(c["id"], "Rex", species="dragon")),
        "bad_temperament": with_customer(
            lambda s, c: s.add_pet(c["id"], "Rex", temperament="wild")),
        "zero_weight": with_customer(
            lambda s, c: s.add_pet(c["id"], "Rex", weight_grams=0)),
        "huge_weight": with_customer(
            lambda s, c: s.add_pet(c["id"], "Rex", weight_grams=10**7)),
        "bad_sex": with_customer(
            lambda s, c: s.add_pet(c["id"], "Rex", sex="unknown-x")),
        "empty_name": with_customer(lambda s, c: s.add_pet(c["id"], "")),
    }


def _bad_product_cases():
    return {
        "bad_category": lambda s: s.add_product("X", category="cars"),
        "bad_species": lambda s: s.add_product("X", species="dragon"),
        "negative_cost": lambda s: s.add_product("X", cost_cents=-1),
        "negative_price": lambda s: s.add_product("X", price_cents=-1),
        "zero_shelf_life": lambda s: s.add_product(
            "X", default_shelf_life_days=0),
        "bad_sku": lambda s: s.add_product("X", sku="has space"),
        "float_price": lambda s: s.add_product("X", price_cents=10.5),
    }


def _bad_service_cases():
    return {
        "bad_category": lambda s: s.add_service("X", category="spa-day"),
        "too_short": lambda s: s.add_service("X", base_minutes=4),
        "too_long": lambda s: s.add_service("X", base_minutes=721),
        "negative_extra": lambda s: s.add_service(
            "X", extra_minutes_per_size=-1),
        "bad_skill": lambda s: s.add_service("X", required_skill="magic"),
        "bad_species": lambda s: s.add_service("X", species="dragon"),
        "negative_price": lambda s: s.add_service("X", price_s_cents=-1),
    }


def _bad_domain_cases():
    return {
        "vat_split_bool": lambda s: d.vat_split(True),
        "percent_over": lambda s: d.percent_of(100, 101),
        "size_zero": lambda s: d.size_class_for_weight(0),
        "age_future": lambda s: d.pet_age(
            (date.today() + timedelta(days=1)).isoformat()),
        "duration_short": lambda s: d.service_duration_minutes(1, 0, "S"),
        "bad_time": lambda s: d.parse_time_of_day("9:99"),
        "bad_date": lambda s: d.parse_date("2026-13-01"),
        "bad_choice": lambda s: d.validate_choice("x", "f", ("a", "b")),
        "bad_skill": lambda s: d.validate_skills(["x"]),
        "earn_negative": lambda s: d.loyalty_points_earned(-5),
    }


def _install(cases, prefix):
    for name, fn in cases.items():
        def make_test(fn=fn):
            def test(self):
                with self.assertRaises(ValidationError):
                    fn(make_service())
            return test
        setattr(ValidationMatrixTests, f"test_{prefix}_{name}", make_test())


class ValidationMatrixTests(unittest.TestCase):
    pass


_install(_bad_customer_cases(), "customer")
_install(_bad_pet_cases(), "pet")
_install(_bad_product_cases(), "product")
_install(_bad_service_cases(), "service")
_install(_bad_domain_cases(), "domain")


class NotFoundMatrixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_missing_records(self):
        calls = [
            lambda: self.s.get_customer(999),
            lambda: self.s.get_pet(999),
            lambda: self.s.get_product(999),
            lambda: self.s.get_supplier(999),
            lambda: self.s.get_staff(999),
            lambda: self.s.get_service(999),
            lambda: self.s.get_appointment(999),
            lambda: self.s.get_invoice(999),
            lambda: self.s.get_purchase_order(999),
            lambda: self.s.get_boarding(999),
            lambda: self.s.record_payment(999, 100),
            lambda: self.s.cancel_appointment(999),
        ]
        for call in calls:
            with self.assertRaises(NotFoundError):
                call()

    def test_bad_ids(self):
        for bad in (0, -1, "x", 1.5, True, None):
            with self.assertRaises(ValidationError):
                self.s.get_customer(bad)


if __name__ == "__main__":
    unittest.main()
