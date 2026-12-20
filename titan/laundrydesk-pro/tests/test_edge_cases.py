"""Domain primitives, store durability, settings and invariants."""
import json
import os
import tempfile
import unittest

from helpers import ConflictError, LaundryTestCase, ValidationError

from laundrydesk import LaundryService
from laundrydesk import domain as d
from laundrydesk.store import Store, empty_data, validate_structure


class DomainTests(unittest.TestCase):
    def test_parse_money_forms(self):
        self.assertEqual(d.parse_money("12.50"), 1250)
        self.assertEqual(d.parse_money("1,234.56"), 123456)
        self.assertEqual(d.parse_money(".5"), 50)
        self.assertEqual(d.parse_money("5."), 500)
        self.assertEqual(d.parse_money("+5"), 500)
        self.assertEqual(d.parse_money("-3.25"), -325)
        self.assertEqual(d.parse_money(42), 42)

    def test_parse_money_rejects_european_decimal(self):
        with self.assertRaises(ValidationError):
            d.parse_money("12,34")

    def test_parse_money_rejects_garbage(self):
        for bad in ("", "abc", "1.234", "1,23,456", None, 1.5, True):
            with self.assertRaises(ValidationError):
                d.parse_money(bad)

    def test_parse_money_jpy_no_minor_unit(self):
        self.assertEqual(d.parse_money("500", currency="JPY"), 500)
        with self.assertRaises(ValidationError):
            d.parse_money("500.5", currency="JPY")

    def test_format_money(self):
        self.assertEqual(d.format_money(123456), "USD 1,234.56")
        self.assertEqual(d.format_money(-50), "-USD 0.50")
        self.assertEqual(d.format_money(500, "JPY"), "JPY 500")
        self.assertEqual(d.format_decimal(123456), "1234.56")

    def test_bps_and_percent_half_up(self):
        self.assertEqual(d.bps_of(1300, 5000), 650)
        self.assertEqual(d.bps_of(101, 5000), 51)  # 50.5 -> 51
        self.assertEqual(d.percent_of(101, 50), 51)

    def test_vat_split(self):
        self.assertEqual(d.vat_split(12000, 2000), (10000, 2000))
        self.assertEqual(d.vat_split(1000, 0), (1000, 0))

    def test_weight_charge(self):
        self.assertEqual(d.weight_charge_cents(6500, 350, 1200), 2275)
        self.assertEqual(d.weight_charge_cents(100, 350, 1200), 1200)

    def test_loads_compatible_rules(self):
        ok, _ = d.loads_compatible(
            [{"color_group": "whites", "fabric": "cotton"},
             {"color_group": "lights", "fabric": "cotton"}])
        self.assertTrue(ok)
        ok, reason = d.loads_compatible(
            [{"color_group": "whites", "fabric": "cotton"},
             {"color_group": "darks", "fabric": "cotton"}])
        self.assertFalse(ok)
        self.assertIn("whites", reason)

    def test_parse_date_validation(self):
        self.assertEqual(d.date_str("2026-02-02"), "2026-02-02")
        with self.assertRaises(ValidationError):
            d.parse_date("2026-13-40")
        with self.assertRaises(ValidationError):
            d.parse_date("tomorrow")

    def test_parse_timestamp_z_and_naive(self):
        parsed = d.parse_timestamp("2026-02-02T09:00:00Z")
        self.assertEqual(parsed.hour, 9)
        with self.assertRaises(ValidationError):
            d.parse_timestamp("not a time")

    def test_validate_currency(self):
        self.assertEqual(d.validate_currency("usd"), "USD")
        with self.assertRaises(ValidationError):
            d.validate_currency("XXX")

    def test_validate_timezone(self):
        self.assertEqual(d.validate_timezone("Europe/London"),
                         "Europe/London")
        self.assertEqual(d.validate_timezone(""), "")
        with self.assertRaises(ValidationError):
            d.validate_timezone("Mars/Olympus")


class SettingsTests(LaundryTestCase):
    def test_update_settings(self):
        updated = self.svc.update_settings(business_name="New Name",
                                           vat_bps="1000")
        self.assertEqual(updated["business_name"], "New Name")
        self.assertEqual(updated["vat_bps"], "1000")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(favourite_colour="blue")

    def test_internal_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(demo_seeded="1")

    def test_setting_out_of_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(claim_cap_multiple="0")
        with self.assertRaises(ValidationError):
            self.svc.update_settings(storage_free_days="-1")

    def test_setting_non_integer_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps="lots")
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps="10.5")

    def test_storage_settings_drive_fees(self):
        self.svc.update_settings(storage_free_days="0",
                                 storage_fee_cents_per_day="250")
        order = self.make_ready_order()
        self.advance_clock(days=2)
        rows = self.svc.unclaimed_orders()
        self.assertEqual(rows[0]["storage_fee_due_cents"], 500)

    def test_claim_cap_setting(self):
        self.svc.update_settings(claim_cap_multiple="3")
        order = self.make_order()
        claim = self.svc.add_claim(order["id"], "damage", "Torn",
                                   99999)
        self.assertEqual(claim["cap_cents"], 3900)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "shop.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_file_created_and_reloaded(self):
        svc = LaundryService(self.path)
        svc.add_customer("Persisted", phone="555-1212")
        svc.close()
        again = LaundryService(self.path)
        self.assertEqual(again.list_customers()[0]["name"],
                         "Persisted")

    def test_corrupt_file_refused_not_overwritten(self):
        with open(self.path, "w") as handle:
            handle.write("{corrupt")
        with self.assertRaises(ValidationError):
            LaundryService(self.path)
        with open(self.path) as handle:
            self.assertEqual(handle.read(), "{corrupt")

    def test_empty_file_refused(self):
        with open(self.path, "w") as handle:
            handle.write("")
        with self.assertRaises(ValidationError):
            LaundryService(self.path)

    def test_missing_directory_refused(self):
        with self.assertRaises(ValidationError):
            LaundryService(os.path.join(self.tmp.name, "nope",
                                        "shop.json"))

    def test_no_temp_files_left_behind(self):
        svc = LaundryService(self.path)
        svc.add_customer("Tidy", phone="555-3434")
        leftovers = [name for name in os.listdir(self.tmp.name)
                     if name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_transaction_rollback_on_error(self):
        svc = LaundryService(self.path)
        customer = svc.add_customer("First", phone="555-5656")
        # Duplicate email raises inside the transaction; the earlier
        # insert in the same call must not survive either.
        with self.assertRaises(ConflictError):
            with svc.store.transaction():
                svc.store.insert("customers", {"name": "Ghost"})
                raise ConflictError("boom")
        names = [c["name"] for c in svc.list_customers()]
        self.assertEqual(names, ["First"])

    def test_failed_order_leaves_nothing(self):
        svc = LaundryService(":memory:")
        customer = svc.add_customer("A", phone="555-7878")
        with self.assertRaises(ValidationError):
            svc.create_order(customer["id"], [{
                "garment_type": "dress", "service_type": "dry-clean",
                "fabric": "silk"}])  # no ack, and no price either
        self.assertEqual(svc.list_orders(), [])
        self.assertEqual(svc.list_garments(), [])

    def test_validate_structure_rejects_float(self):
        payload = empty_data()
        payload["customers"].append({"id": 1, "balance": 1.5})
        with self.assertRaises(ValidationError):
            validate_structure(payload)

    def test_validate_structure_rejects_duplicate_ids(self):
        payload = empty_data()
        payload["customers"] = [{"id": 1}, {"id": 1}]
        with self.assertRaises(ValidationError):
            validate_structure(payload)

    def test_validate_structure_rejects_wrong_version(self):
        payload = empty_data()
        payload["schema_version"] = 99
        with self.assertRaises(ValidationError):
            validate_structure(payload)

    def test_ids_never_reused_after_delete(self):
        store = Store(":memory:")
        first = store.insert("customers", {"name": "A"})
        store.delete("customers", first["id"])
        second = store.insert("customers", {"name": "B"})
        self.assertEqual(second["id"], first["id"] + 1)

    def test_saved_file_is_valid_json(self):
        svc = LaundryService(self.path)
        svc.add_customer("Json", phone="555-9090")
        with open(self.path) as handle:
            payload = json.load(handle)
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(len(payload["customers"]), 1)


class InvariantTests(LaundryTestCase):
    def test_balance_never_negative_through_mixed_settlement(self):
        self.svc.adjust_loyalty(self.customer["id"], 300, "promo")
        package = self.svc.sell_package(self.customer["id"], 5000,
                                        price_paid_cents=5000)
        order = self.make_order()
        self.svc.redeem_loyalty(order["id"], 300)
        self.svc.apply_package(package["id"], order["id"],
                               amount_cents=500)
        self.svc.add_payment(500, order_id=order["id"])
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1, order_id=order["id"])

    def test_cancel_frees_planned_load_garments(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "wash"}])
        self.svc.advance_order(order["id"])  # sorting
        load = self.svc.create_load(self.washer["id"],
                                    [order["garments"][0]["id"]])
        self.svc.cancel_order(order["id"])
        self.assertEqual(self.svc.get_load(load["id"])["garment_ids"],
                         [])

    def test_machine_out_of_service_with_running_load_blocked(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "wash"}])
        self.advance_to(order["id"], "sorting")
        load = self.svc.create_load(self.washer["id"],
                                    [order["garments"][0]["id"]])
        self.svc.start_load(load["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_machine_out_of_service(self.washer["id"])

    def test_statement_open_balance_excludes_cancelled(self):
        order = self.make_order()
        self.svc.cancel_order(order["id"])
        statement = self.svc.customer_statement(self.customer["id"])
        self.assertEqual(statement["open_balance_cents"], 0)

    def test_deactivate_customer_with_account_balance_blocked(self):
        order = self.make_ready_order()
        self.svc.pickup_order(order["id"], allow_balance=True)
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])
