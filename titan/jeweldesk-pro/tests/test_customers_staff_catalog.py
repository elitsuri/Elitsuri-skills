import unittest

from helpers import (make_service, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from jeweldesk.errors import ConflictError, NotFoundError, ValidationError


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_customer(self):
        c = seed_customer(self.svc)
        self.assertEqual(c["name"], "Eleanor Hart")
        self.assertEqual(c["account_balance_cents"], 0)
        self.assertTrue(c["active"])

    def test_name_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("  ", phone="555-0100")

    def test_contact_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("No Contact")

    def test_email_only_ok(self):
        c = self.svc.add_customer("Mail Only", email="a@example.com")
        self.assertEqual(c["email"], "a@example.com")

    def test_phone_only_ok(self):
        c = self.svc.add_customer("Phone Only", phone="555-0100")
        self.assertEqual(c["phone"], "555-0100")

    def test_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("X", email="not-an-email")

    def test_bad_phone_letters_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("X", phone="call-me-now")

    def test_short_phone_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("X", phone="123")

    def test_duplicate_email_conflict(self):
        seed_customer(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="555-9999",
                                  email="ELEANOR@example.com")

    def test_duplicate_phone_conflict(self):
        seed_customer(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="555-0141",
                                  email="other@example.com")

    def test_bad_source_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, source="carrier_pigeon")

    def test_negative_credit_limit_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, credit_limit_cents=-1)

    def test_float_credit_limit_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, credit_limit_cents=10.5)

    def test_bool_credit_limit_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, credit_limit_cents=True)

    def test_nan_credit_limit_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, credit_limit_cents=float("nan"))

    def test_update_customer(self):
        c = seed_customer(self.svc)
        updated = self.svc.update_customer(c["id"], name="E. Hart",
                                           credit_limit_cents=5000)
        self.assertEqual(updated["name"], "E. Hart")
        self.assertEqual(updated["credit_limit_cents"], 5000)

    def test_update_unknown_field_rejected(self):
        c = seed_customer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_customer(c["id"], nickname="El")

    def test_update_removing_all_contact_rejected(self):
        c = seed_customer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_customer(c["id"], phone="", email="")

    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(999)

    def test_list_and_search(self):
        seed_customer(self.svc)
        seed_customer(self.svc, name="Marcus Webb",
                      phone="555-0163", email="marcus@example.com")
        self.assertEqual(len(self.svc.list_customers()), 2)
        self.assertEqual(
            len(self.svc.list_customers(search="marcus")), 1)
        self.assertEqual(
            len(self.svc.list_customers(search="555-0141")), 1)

    def test_deactivate_and_reactivate(self):
        c = seed_customer(self.svc)
        self.svc.deactivate_customer(c["id"])
        self.assertEqual(self.svc.list_customers(), [])
        self.assertEqual(
            len(self.svc.list_customers(active_only=False)), 1)
        self.svc.reactivate_customer(c["id"])
        self.assertEqual(len(self.svc.list_customers()), 1)

    def test_deactivated_contact_can_be_reused(self):
        c = seed_customer(self.svc)
        self.svc.deactivate_customer(c["id"])
        other = seed_customer(self.svc, name="New Eleanor")
        self.assertNotEqual(other["id"], c["id"])

    def test_statement_shape(self):
        c = seed_customer(self.svc, credit_limit_cents=10000)
        statement = self.svc.customer_statement(c["id"])
        self.assertEqual(statement["credit_available_cents"], 10000)
        self.assertEqual(statement["jobs"], [])


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.master, self.tech, self.counter = seed_staff(self.svc)

    def test_seed_staff(self):
        self.assertEqual(len(self.svc.list_staff()), 3)
        self.assertEqual(self.master["role"], "master_jeweller")

    def test_bad_role_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="wizard")

    def test_piece_rate_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", piece_rate_bps=10001)
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", piece_rate_bps=-1)

    def test_commission_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", commission_bps=10001)

    def test_negative_hourly_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", hourly_rate_cents=-100)

    def test_bad_expiry_date_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", insurance_expires_on="31-12-2026")

    def test_update_staff_rates(self):
        updated = self.svc.update_staff(self.tech["id"],
                                        hourly_rate_cents=3500)
        self.assertEqual(updated["hourly_rate_cents"], 3500)

    def test_update_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_staff(self.tech["id"], salary=1)

    def test_expiry_warnings_include_soon(self):
        warnings = self.svc.staff_expiry_warnings()
        names = {w["staff_name"] for w in warnings}
        self.assertIn("Tom Ellery", names)  # expires 2026-03-20

    def test_expiry_warnings_expired_flag(self):
        self.svc.clock.advance_days(60)
        warnings = self.svc.staff_expiry_warnings()
        tom = [w for w in warnings
               if w["staff_name"] == "Tom Ellery"][0]
        self.assertTrue(tom["expired"])
        self.assertLess(tom["days_remaining"], 0)

    def test_deactivate_staff(self):
        self.svc.deactivate_staff(self.counter["id"])
        self.assertEqual(len(self.svc.list_staff()), 2)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)

    def test_catalog_seeded(self):
        self.assertEqual(len(self.svc.list_services()), 10)

    def test_get_by_code(self):
        self.assertEqual(
            self.svc.get_service_by_code("COMMISSION")["price_cents"],
            85000)

    def test_missing_code(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_service_by_code("NOPE")

    def test_duplicate_code_conflict(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("COMMISSION", "Again")

    def test_bad_code_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("bad code!", "X")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", category="magic")

    def test_bad_unit_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", unit="fortnight")

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", price_cents=-5)

    def test_update_price(self):
        svc = self.svc.get_service_by_code("RESIZE")
        updated = self.svc.update_service(svc["id"],
                                          price_cents=34000)
        self.assertEqual(updated["price_cents"], 34000)

    def test_deactivate_service(self):
        svc = self.svc.get_service_by_code("ENGRAVE")
        self.svc.deactivate_service(svc["id"])
        self.assertEqual(len(self.svc.list_services()), 9)
        self.assertEqual(
            len(self.svc.list_services(active_only=False)), 10)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        (self.spring, self.bushings, self.glass,
         self.hands) = seed_inventory(self.svc)

    def test_opening_stock_move_logged(self):
        moves = self.svc.list_stock_moves(item_id=self.spring["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["balance_after"], 24)

    def test_duplicate_sku_conflict(self):
        with self.assertRaises(ConflictError):
            self.svc.add_inventory_item("AU18-WIRE", "Again")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_inventory_item("X1", "X", category="food")

    def test_negative_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_inventory_item("X1", "X", quantity=-1)

    def test_receive_stock(self):
        self.svc.receive_stock(self.glass["id"], 10)
        self.assertEqual(
            self.svc.get_inventory_item(self.glass["id"])["quantity"],
            13)

    def test_receive_idempotent(self):
        self.svc.receive_stock(self.glass["id"], 10,
                               idempotency_key="recv-1")
        self.svc.receive_stock(self.glass["id"], 10,
                               idempotency_key="recv-1")
        self.assertEqual(
            self.svc.get_inventory_item(self.glass["id"])["quantity"],
            13)

    def test_idempotency_key_reuse_different_amount_conflicts(self):
        self.svc.receive_stock(self.glass["id"], 10,
                               idempotency_key="recv-2")
        with self.assertRaises(ConflictError):
            self.svc.receive_stock(self.glass["id"], 5,
                                   idempotency_key="recv-2")

    def test_adjust_below_zero_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.glass["id"], -99)

    def test_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(self.glass["id"], 0)

    def test_bad_reason_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(self.glass["id"], 1,
                                  reason="shrinkage-ish")

    def test_low_stock(self):
        low = self.svc.low_stock()
        self.assertEqual([i["sku"] for i in low], ["AU-SOLDER"])

    def test_list_by_category(self):
        rows = self.svc.list_inventory(category="metal_wire")
        self.assertEqual(len(rows), 1)

    def test_stock_count_adjusts(self):
        result = self.svc.stock_count(self.spring["id"], 20)
        self.assertEqual(result["delta"], -4)
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])["quantity"],
            20)

    def test_stock_count_no_change(self):
        result = self.svc.stock_count(self.spring["id"], 24)
        self.assertEqual(result["delta"], 0)

    def test_deactivate_with_stock_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.deactivate_inventory_item(self.spring["id"])

    def test_deactivate_empty_ok(self):
        item = self.svc.add_inventory_item("EMPTY-1", "Empty")
        self.svc.deactivate_inventory_item(item["id"])
        self.assertFalse(
            self.svc.get_inventory_item(item["id"])["active"])

    def test_get_by_sku_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_inventory_by_sku("NOPE")

    def test_update_reorder_level(self):
        updated = self.svc.update_inventory_item(
            self.glass["id"], reorder_level=2)
        self.assertEqual(updated["reorder_level"], 2)
        self.assertEqual(self.svc.low_stock(), [])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "50")
        self.assertEqual(settings["qc_min_checks"], "1")

    def test_update_settings(self):
        self.svc.update_settings(shop_name="Heritage Pieces",
                                 vat_bps=1000)
        self.assertEqual(self.svc.settings()["shop_name"],
                         "Heritage Pieces")
        self.assertEqual(self.svc.settings()["vat_bps"], "1000")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(favourite_colour="green")

    def test_setting_out_of_bounds_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(deposit_percent=101)
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps=-1)

    def test_bad_currency_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(currency="DOLLARS")

    def test_bad_timezone_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(timezone="Mars/Olympus")

    def test_bool_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps=True)


if __name__ == "__main__":
    unittest.main()
