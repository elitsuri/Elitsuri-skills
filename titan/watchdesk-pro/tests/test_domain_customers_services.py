import unittest

from helpers import make_service, seed_catalog, seed_customer
from watchdesk import ValidationError, ConflictError, NotFoundError
from watchdesk import domain as d


class DomainMoneyTests(unittest.TestCase):
    def test_parse_money_whole(self):
        self.assertEqual(d.parse_money("12"), 1200)
    def test_parse_money_cents(self):
        self.assertEqual(d.parse_money("12.34"), 1234)
    def test_parse_money_one_decimal(self):
        self.assertEqual(d.parse_money("12.3"), 1230)
    def test_parse_money_commas(self):
        self.assertEqual(d.parse_money("1,234.56"), 123456)
    def test_parse_money_negative(self):
        self.assertEqual(d.parse_money("-5.00"), -500)
    def test_parse_money_jpy(self):
        self.assertEqual(d.parse_money("1200", "JPY"), 1200)
    def test_parse_money_jpy_rejects_decimal(self):
        with self.assertRaises(ValidationError):
            d.parse_money("12.5", "JPY")
    def test_parse_money_rejects_three_decimals(self):
        with self.assertRaises(ValidationError):
            d.parse_money("1.234")
    def test_parse_money_rejects_text(self):
        with self.assertRaises(ValidationError):
            d.parse_money("abc")
    def test_parse_money_rejects_empty(self):
        with self.assertRaises(ValidationError):
            d.parse_money("")
    def test_parse_money_rejects_bool(self):
        with self.assertRaises(ValidationError):
            d.parse_money(True)
    def test_parse_money_int_passthrough(self):
        self.assertEqual(d.parse_money(500), 500)
    def test_format_money(self):
        self.assertEqual(d.format_money(123456), "USD 1,234.56")
    def test_format_money_negative(self):
        self.assertEqual(d.format_money(-500), "-USD 5.00")
    def test_format_money_jpy(self):
        self.assertEqual(d.format_money(1200, "JPY"), "JPY 1,200")
    def test_percent_of_half_up(self):
        self.assertEqual(d.percent_of(1005, 5000), 503)
    def test_percent_of_zero(self):
        self.assertEqual(d.percent_of(0, 5000), 0)
    def test_percent_of_full(self):
        self.assertEqual(d.percent_of(999, 10000), 999)
    def test_vat_split_zero(self):
        self.assertEqual(d.vat_split(10000, 0), (10000, 0))
    def test_vat_split_18(self):
        net, vat = d.vat_split(11800, 1800)
        self.assertEqual((net, vat), (10000, 1800))
    def test_vat_split_sums(self):
        for total in (1, 99, 12345, 999999):
            net, vat = d.vat_split(total, 1800)
            self.assertEqual(net + vat, total)
    def test_require_int_rejects_bool(self):
        with self.assertRaises(ValidationError):
            d.require_int(True, "x")
    def test_require_int_rejects_float(self):
        with self.assertRaises(ValidationError):
            d.require_int(1.5, "x")
    def test_require_money_rejects_zero(self):
        with self.assertRaises(ValidationError):
            d.require_money(0)
    def test_require_money_allows_zero(self):
        self.assertEqual(d.require_money(0, allow_zero=True), 0)
    def test_require_money_rejects_huge(self):
        with self.assertRaises(ValidationError):
            d.require_money(10 ** 13)
    def test_validate_currency_uppercases(self):
        self.assertEqual(d.validate_currency("eur"), "EUR")
    def test_validate_currency_rejects_long(self):
        with self.assertRaises(ValidationError):
            d.validate_currency("EURO")
    def test_validate_code_uppercases(self):
        self.assertEqual(d.validate_code("overhaul-1"), "OVERHAUL-1")
    def test_validate_code_rejects_space(self):
        with self.assertRaises(ValidationError):
            d.validate_code("bad code")
    def test_validate_serial_ok(self):
        self.assertEqual(d.validate_serial("AB-123/4"), "AB-123/4")
    def test_validate_serial_rejects_symbols(self):
        with self.assertRaises(ValidationError):
            d.validate_serial("AB@123")
    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_date("2026-13-01")
    def test_parse_timestamp_z(self):
        moment = d.parse_timestamp("2026-03-02T10:00:00Z")
        self.assertEqual(moment.hour, 10)
    def test_normalize_phone(self):
        self.assertEqual(d.normalize_phone("+1 (555) 020-1"),
                         "15550201")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "50")
    def test_update_business_name(self):
        self.svc.update_settings(business_name="Tick Tock Repair")
        self.assertEqual(self.svc.settings()["business_name"],
                         "Tick Tock Repair")
    def test_update_vat(self):
        self.svc.update_settings(vat_bps="1800")
        self.assertEqual(self.svc.settings()["vat_bps"], "1800")
    def test_reject_unknown_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(nope="1")
    def test_reject_internal_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(demo_seeded="1")
    def test_reject_vat_over_100(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps="10001")
    def test_reject_deposit_over_100(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(deposit_percent="101")
    def test_reject_bad_timezone(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(timezone="Mars/Olympus")
    def test_accept_timezone(self):
        self.svc.update_settings(timezone="Europe/London")
        self.assertEqual(self.svc.settings()["timezone"],
                         "Europe/London")
    def test_disposal_must_exceed_free_storage(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(storage_free_days="200",
                                     disposal_after_days="180")
    def test_currency_change_before_money(self):
        self.svc.update_settings(currency="EUR")
        self.assertEqual(self.svc.settings()["currency"], "EUR")
    def test_currency_locked_after_money(self):
        self.svc.add_expense("rent", 1000)
        with self.assertRaises(ConflictError):
            self.svc.update_settings(currency="EUR")
    def test_max_discount_setting(self):
        self.svc.update_settings(max_discount_bps="1000")
        self.assertEqual(self.svc.settings()["max_discount_bps"],
                         "1000")


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
    def test_add_customer(self):
        customer = seed_customer(self.svc)
        self.assertEqual(customer["name"], "Emma Wilson")
        self.assertEqual(customer["active"], 1)
    def test_requires_contact(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("No Contact")
    def test_phone_only_ok(self):
        customer = self.svc.add_customer("Phone Only",
                                         phone="555-1111")
        self.assertEqual(customer["email"], "")
    def test_email_only_ok(self):
        customer = self.svc.add_customer(
            "Email Only", email="only@example.com")
        self.assertEqual(customer["phone"], "")
    def test_bad_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Bad", email="not-an-email")
    def test_bad_phone(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Bad", phone="12")
    def test_duplicate_email(self):
        seed_customer(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="555-9999",
                                  email="EMMA@example.com")
    def test_duplicate_phone_format_insensitive(self):
        seed_customer(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="(555) 0201",
                                  email="other@example.com")
    def test_credit_limit_stored(self):
        customer = seed_customer(self.svc,
                                 credit_limit_cents=50000)
        self.assertEqual(customer["credit_limit_cents"], 50000)
    def test_negative_credit_rejected(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, credit_limit_cents=-1)
    def test_update_customer(self):
        customer = seed_customer(self.svc)
        updated = self.svc.update_customer(
            customer["id"], address="1 Main St")
        self.assertEqual(updated["address"], "1 Main St")
    def test_update_unknown_field(self):
        customer = seed_customer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_customer(customer["id"], hat_size="42")
    def test_update_cannot_drop_contact(self):
        customer = self.svc.add_customer("Phone Only",
                                         phone="555-1111")
        with self.assertRaises(ValidationError):
            self.svc.update_customer(customer["id"], phone="")
    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(999)
    def test_list_and_search(self):
        seed_customer(self.svc)
        self.svc.add_customer("Liam Carter", phone="555-0202")
        self.assertEqual(len(self.svc.list_customers()), 2)
        self.assertEqual(
            len(self.svc.list_customers(search="liam")), 1)
    def test_deactivate_and_reactivate(self):
        customer = seed_customer(self.svc)
        self.svc.deactivate_customer(customer["id"])
        self.assertEqual(len(self.svc.list_customers()), 0)
        self.assertEqual(
            len(self.svc.list_customers(
                include_inactive=True)), 1)
        self.svc.update_customer(customer["id"], reactivate=True)
        self.assertEqual(len(self.svc.list_customers()), 1)
    def test_deactivated_contact_can_be_reused(self):
        customer = seed_customer(self.svc)
        self.svc.deactivate_customer(customer["id"])
        other = self.svc.add_customer(
            "New Emma", phone="555-0201",
            email="emma@example.com")
        self.assertNotEqual(other["id"], customer["id"])
    def test_bad_source(self):
        with self.assertRaises(ValidationError):
            seed_customer(self.svc, source="carrier_pigeon")


class ServiceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
    def test_catalog_seeded(self):
        self.assertEqual(len(self.svc.list_services()), 8)
    def test_find_by_code_case_insensitive(self):
        self.assertEqual(
            self.svc.find_service("overhaul")["code"], "OVERHAUL")
    def test_duplicate_code(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("OVERHAUL", "Again")
    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", category="resole")
    def test_bad_unit(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", unit="pair")
    def test_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", price_cents=-5)
    def test_warranty_default_from_settings(self):
        service = self.svc.add_service("APPRAISE", "Appraisal",
                                       "appraisal", "item", 5000)
        self.assertEqual(service["warranty_days"], 365)
    def test_update_price(self):
        service = self.svc.find_service("BATTERY")
        updated = self.svc.update_service(service["id"],
                                          price_cents=3000)
        self.assertEqual(updated["price_cents"], 3000)
    def test_deactivate_hides_from_list(self):
        service = self.svc.find_service("BATTERY")
        self.svc.deactivate_service(service["id"])
        codes = [s["code"] for s in self.svc.list_services()]
        self.assertNotIn("BATTERY", codes)
        self.assertIn("BATTERY", [
            s["code"] for s in self.svc.list_services(
                include_inactive=True)])
    def test_list_by_category(self):
        rows = self.svc.list_services(category="overhaul")
        self.assertEqual(len(rows), 2)
    def test_find_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_service("NOPE")


class WatchRegistryTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
    def test_register_watch(self):
        watch = self.svc.add_watch(
            customer_id=self.customer["id"], brand="Generic",
            caliber="NH35", serial="ABC-1")
        self.assertTrue(watch["tag_code"].startswith("WD-"))
        self.assertEqual(watch["status"], "registered")
    def test_tag_sequence(self):
        first = self.svc.add_watch(serial="A1")
        second = self.svc.add_watch(serial="A2")
        self.assertNotEqual(first["tag_code"], second["tag_code"])
    def test_custom_tag(self):
        watch = self.svc.add_watch(tag_code="SHOP-9", serial="A1")
        self.assertEqual(watch["tag_code"], "SHOP-9")
    def test_duplicate_tag(self):
        self.svc.add_watch(tag_code="SHOP-9", serial="A1")
        with self.assertRaises(ConflictError):
            self.svc.add_watch(tag_code="SHOP-9", serial="A2")
    def test_duplicate_serial(self):
        self.svc.add_watch(serial="ABC-1")
        with self.assertRaises(ConflictError):
            self.svc.add_watch(serial="ABC-1")
    def test_empty_serials_coexist(self):
        self.svc.add_watch(brand="One")
        self.svc.add_watch(brand="Two")
        self.assertEqual(len(self.svc.list_watches()), 2)
    def test_fragile_needs_ack(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(condition="fragile", serial="F1")
    def test_fragile_with_ack(self):
        watch = self.svc.add_watch(condition="fragile",
                                   acknowledged=True, serial="F1")
        self.assertEqual(watch["fragile"], 1)
    def test_damaged_needs_ack(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(condition="damaged", serial="D1")
    def test_water_damaged_needs_ack(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(condition="water_damaged",
                               serial="W1")
    def test_high_value_needs_ack(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(serial="H1",
                               insurance_value_cents=500000)
    def test_high_value_flag(self):
        watch = self.svc.add_watch(serial="H1", acknowledged=True,
                                   insurance_value_cents=900000)
        self.assertEqual(watch["high_value"], 1)
    def test_below_threshold_no_ack(self):
        watch = self.svc.add_watch(serial="L1",
                                   insurance_value_cents=499999)
        self.assertEqual(watch["high_value"], 0)
    def test_bad_kind(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(kind="sundial")
    def test_bad_movement(self):
        with self.assertRaises(ValidationError):
            self.svc.add_watch(movement_type="steam")
    def test_find_by_serial(self):
        self.svc.add_watch(serial="ABC-1", brand="Generic")
        self.assertEqual(
            self.svc.find_watch_by_serial("ABC-1")["brand"],
            "Generic")
    def test_find_by_serial_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_watch_by_serial("NOPE")
    def test_find_by_tag(self):
        watch = self.svc.add_watch(serial="ABC-1")
        self.assertEqual(
            self.svc.find_watch_by_tag(watch["tag_code"])["id"],
            watch["id"])
    def test_update_watch(self):
        watch = self.svc.add_watch(serial="ABC-1")
        updated = self.svc.update_watch(watch["id"],
                                        strap_type="leather")
        self.assertEqual(updated["strap_type"], "leather")
    def test_update_serial_clash(self):
        self.svc.add_watch(serial="ABC-1")
        other = self.svc.add_watch(serial="ABC-2")
        with self.assertRaises(ConflictError):
            self.svc.update_watch(other["id"], serial="ABC-1")
    def test_list_search(self):
        self.svc.add_watch(brand="Heritage", serial="H-1")
        self.svc.add_watch(brand="Generic", serial="G-1")
        self.assertEqual(
            len(self.svc.list_watches(search="heritage")), 1)
    def test_photo_notes_stored(self):
        watch = self.svc.add_watch(
            serial="P1", photo_notes="folder/intake-1")
        self.assertEqual(watch["photo_notes"], "folder/intake-1")
    def test_history_empty_for_new_watch(self):
        watch = self.svc.add_watch(serial="ABC-1")
        history = self.svc.watch_service_history(
            serial="ABC-1")
        self.assertEqual(history["job_count"], 0)
        self.assertEqual(history["watch"]["id"], watch["id"])


if __name__ == "__main__":
    unittest.main()
