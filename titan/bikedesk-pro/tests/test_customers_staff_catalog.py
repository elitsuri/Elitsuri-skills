import unittest

from helpers import (make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk.errors import BikeDeskError


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_get(self):
        c = seed_customer(self.s)
        self.assertEqual(c["name"], "Maya Chen")
        self.assertEqual(c["account_balance_cents"], 0)

    def test_phone_or_email_required(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("No Contact")

    def test_email_only_ok(self):
        c = self.s.add_customer("Mail Only", email="m@example.com")
        self.assertEqual(c["phone"], "")

    def test_bad_email_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("X", email="not-an-email")

    def test_bad_phone_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("X", phone="call-me")

    def test_duplicate_email_rejected(self):
        seed_customer(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("Other", phone="555-9999",
                                email="MAYA@example.com")

    def test_duplicate_phone_format_insensitive(self):
        seed_customer(self.s, phone="+1 555 555 0111")
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("Other", phone="5555550111",
                                email="o@example.com")

    def test_negative_credit_limit_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_customer(self.s, credit_limit_cents=-1)

    def test_float_credit_limit_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_customer(self.s, credit_limit_cents=10.5)

    def test_bool_credit_limit_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_customer(self.s, credit_limit_cents=True)

    def test_bad_currency_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_customer(self.s, currency="usd")

    def test_list_search(self):
        seed_customer(self.s)
        seed_customer(self.s, name="Jonas Weber", phone="555-0122",
                      email="jonas@example.com")
        self.assertEqual(len(self.s.list_customers(search="jonas")), 1)
        self.assertEqual(len(self.s.list_customers()), 2)

    def test_update_customer(self):
        c = seed_customer(self.s)
        updated = self.s.update_customer(c["id"], name="Maya C.")
        self.assertEqual(updated["name"], "Maya C.")

    def test_update_unknown_field_rejected(self):
        c = seed_customer(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.update_customer(c["id"], nickname="M")

    def test_update_to_duplicate_email_rejected(self):
        seed_customer(self.s)
        other = seed_customer(self.s, name="Jonas", phone="555-0122",
                              email="jonas@example.com")
        with self.assertRaises(BikeDeskError):
            self.s.update_customer(other["id"],
                                   email="maya@example.com")

    def test_deactivate_and_reactivate(self):
        c = seed_customer(self.s)
        self.s.deactivate_customer(c["id"])
        self.assertEqual(self.s.list_customers(), [])
        self.s.reactivate_customer(c["id"])
        self.assertEqual(len(self.s.list_customers()), 1)

    def test_get_missing_customer(self):
        with self.assertRaises(BikeDeskError):
            self.s.get_customer(999)

    def test_statement_shape(self):
        c = seed_customer(self.s)
        statement = self.s.customer_statement(c["id"])
        self.assertEqual(statement["jobs"], [])
        self.assertEqual(statement["account_balance_cents"], 0)


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_seed_staff_roles(self):
        senior, mechanic, sales = seed_staff(self.s)
        self.assertEqual(senior["role"], "senior_mechanic")
        self.assertEqual(len(self.s.list_staff()), 3)

    def test_bad_role_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_staff("X", role="owner")

    def test_commission_over_100_percent_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_staff("X", commission_bps=10001)

    def test_negative_rate_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_staff("X", hourly_rate_cents=-5)

    def test_duplicate_staff_email(self):
        seed_staff(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.add_staff("Copy", email="sam@example.com")

    def test_update_rates(self):
        senior, _, _ = seed_staff(self.s)
        updated = self.s.update_staff(senior["id"],
                                      hourly_rate_cents=4000)
        self.assertEqual(updated["hourly_rate_cents"], 4000)

    def test_deactivate_staff(self):
        senior, _, _ = seed_staff(self.s)
        self.s.deactivate_staff(senior["id"])
        self.assertEqual(len(self.s.list_staff()), 2)
        self.assertEqual(len(self.s.list_staff(active_only=False)), 3)

    def test_expiry_warnings(self):
        seed_staff(self.s)
        warnings = self.s.staff_expiry_warnings(within_days=30)
        self.assertEqual([w["name"] for w in warnings], ["Lee Park"])

    def test_expiry_warnings_future_as_of_rejected(self):
        seed_staff(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.staff_expiry_warnings(as_of="2027-01-01")

    def test_bad_certification_date(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_staff("X", certification_expires_on="2026-13-01")


class LaborTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)

    def test_catalog_seeded(self):
        self.assertEqual(len(self.s.list_labor()), 8)

    def test_get_by_code(self):
        self.assertEqual(self.s.get_labor_by_code("TUNE")["flat_cents"],
                         8500)

    def test_duplicate_code_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("TUNE", "Copy", flat_cents=100)

    def test_duplicate_code_padded_variant_rejected(self):
        self.s.add_labor("LAB-7", "Seven", flat_cents=100)
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("lab 007", "Seven again", flat_cents=100)

    def test_flat_needs_positive_price(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("FREE", "Free", flat_cents=0)

    def test_hourly_needs_positive_rate(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("HRLY", "Hourly", pricing="hourly",
                             hourly_cents=0)

    def test_bad_job_kind_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("X1", "X", job_kind="painting",
                             flat_cents=100)

    def test_deactivate_retires_code(self):
        tune = self.s.get_labor_by_code("TUNE")
        self.s.deactivate_labor(tune["id"])
        with self.assertRaises(BikeDeskError):
            self.s.add_labor("tune", "Tune again", flat_cents=100)

    def test_update_labor_price(self):
        tune = self.s.get_labor_by_code("TUNE")
        updated = self.s.update_labor(tune["id"], flat_cents=9000)
        self.assertEqual(updated["flat_cents"], 9000)

    def test_update_to_zero_flat_rejected(self):
        tune = self.s.get_labor_by_code("TUNE")
        with self.assertRaises(BikeDeskError):
            self.s.update_labor(tune["id"], flat_cents=0)


class PartTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_opening_stock_and_move(self):
        chain, _, _, _ = seed_parts(self.s)
        self.assertEqual(chain["stock"], 24)
        moves = self.s.stock_moves(chain["id"])
        self.assertEqual([(m["delta"], m["balance_after"])
                          for m in moves], [(24, 24)])

    def test_duplicate_sku_rejected(self):
        seed_parts(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.add_part("CHAIN-11S", "Copy")

    def test_duplicate_sku_variant_rejected(self):
        self.s.add_part("SKU-7", "Seven")
        with self.assertRaises(BikeDeskError):
            self.s.add_part("sku 007", "Seven again")

    def test_negative_stock_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_part("X-1", "X", stock=-1)

    def test_receive_stock(self):
        chain, _, _, _ = seed_parts(self.s)
        part = self.s.receive_stock(chain["id"], 6)
        self.assertEqual(part["stock"], 30)

    def test_receive_idempotent(self):
        chain, _, _, _ = seed_parts(self.s)
        self.s.receive_stock(chain["id"], 6, idempotency_key="r1")
        part = self.s.receive_stock(chain["id"], 6,
                                    idempotency_key="r1")
        self.assertEqual(part["stock"], 30)

    def test_receive_key_reuse_conflict(self):
        chain, _, _, _ = seed_parts(self.s)
        self.s.receive_stock(chain["id"], 6, idempotency_key="r1")
        with self.assertRaises(BikeDeskError):
            self.s.receive_stock(chain["id"], 7, idempotency_key="r1")

    def test_adjust_stock_down(self):
        chain, _, _, _ = seed_parts(self.s)
        self.assertEqual(self.s.adjust_stock(chain["id"], -4)["stock"],
                         20)

    def test_adjust_below_zero_rejected(self):
        chain, _, _, _ = seed_parts(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.adjust_stock(chain["id"], -25)
        self.assertEqual(self.s.get_part(chain["id"])["stock"], 24)

    def test_waste_must_reduce(self):
        chain, _, _, _ = seed_parts(self.s)
        with self.assertRaises(BikeDeskError):
            self.s.adjust_stock(chain["id"], 1, reason="waste")

    def test_low_stock(self):
        chain, _, _, _ = seed_parts(self.s)
        self.s.adjust_stock(chain["id"], -20)
        self.assertIn(chain["id"],
                      [p["id"] for p in self.s.low_stock()])

    def test_deactivate_retires_sku(self):
        chain, _, _, _ = seed_parts(self.s)
        self.s.deactivate_part(chain["id"])
        with self.assertRaises(BikeDeskError):
            self.s.add_part("chain-11s", "Chain again")

    def test_bad_category_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_part("X-2", "X", category="paint")


class BikeTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)

    def test_register_bike_tag_sequence(self):
        bike = seed_bike(self.s, self.customer["id"])
        self.assertEqual(bike["tag_code"], "BIK-000001")
        other = seed_bike(self.s, self.customer["id"], serial="XYZ9")
        self.assertEqual(other["tag_code"], "BIK-000002")

    def test_duplicate_serial_rejected(self):
        seed_bike(self.s, self.customer["id"])
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      serial="wtu 123456a")

    def test_serial_required(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_bike(customer_id=self.customer["id"],
                            serial_number="")

    def test_active_bike_needs_owner(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_bike(serial_number="ABC1")

    def test_for_sale_bike_has_no_owner(self):
        bike = self.s.add_bike(serial_number="SHOP1", status="for_sale")
        self.assertEqual(bike["customer_id"], 0)
        with self.assertRaises(BikeDeskError):
            self.s.add_bike(customer_id=self.customer["id"],
                            serial_number="SHOP2", status="for_sale")

    def test_bad_bike_type_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"], bike_type="unicycle")

    def test_implausible_model_year(self):
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"], model_year=1800)

    def test_photo_refs_must_be_bare_filenames(self):
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      photo_refs="https://example.com/bike.jpg")
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      photo_refs="../bike.jpg")
        bike = seed_bike(self.s, self.customer["id"],
                         photo_refs="front.jpg, side.jpg")
        self.assertEqual(bike["photo_refs"], "front.jpg,side.jpg")

    def test_get_by_serial_normalized(self):
        seed_bike(self.s, self.customer["id"])
        bike = self.s.get_bike_by_serial("wtu-123456a")
        self.assertEqual(bike["brand"], "Trek")

    def test_update_bike(self):
        bike = seed_bike(self.s, self.customer["id"])
        updated = self.s.update_bike(bike["id"], color="red")
        self.assertEqual(updated["color"], "red")

    def test_deactivate_retires_serial(self):
        bike = seed_bike(self.s, self.customer["id"])
        self.s.deactivate_bike(bike["id"])
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      serial="WTU123456A")

    def test_bike_history(self):
        bike = seed_bike(self.s, self.customer["id"])
        history = self.s.bike_history(bike["id"])
        self.assertEqual(history["jobs"], [])

    def test_negative_declared_value_rejected(self):
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      declared_value_cents=-1)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_defaults(self):
        settings = self.s.settings()
        self.assertEqual(settings["deposit_percent"], "30")
        self.assertEqual(settings["currency"], "USD")

    def test_update_settings(self):
        updated = self.s.update_settings(deposit_percent=50,
                                         shop_name="Loop Cycles")
        self.assertEqual(updated["deposit_percent"], "50")
        self.assertEqual(updated["shop_name"], "Loop Cycles")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(logo="x")

    def test_setting_out_of_range(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(deposit_percent=101)

    def test_setting_bool_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(deposit_percent=True)

    def test_setting_float_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(vat_bps=20.5)

    def test_bad_timezone_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(timezone="Mars/Olympus")

    def test_bad_currency_setting(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_settings(currency="US")


if __name__ == "__main__":
    unittest.main()
