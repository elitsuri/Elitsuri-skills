"""Domain rules, customers, service catalog, staff and shifts."""
import unittest

from shoedesk import domain as d
from shoedesk.errors import ConflictError, NotFoundError, \
    ValidationError

from helpers import make_service, seed_catalog, seed_customer, \
    seed_staff


class MoneyParsingTests(unittest.TestCase):
    CASES = [
        ("12", None, 1200), ("12.3", None, 1230),
        ("12.34", None, 1234), ("0.01", None, 1),
        ("0", None, 0), ("1,234.56", None, 123456),
        ("-5.00", None, -500), ("1200", "JPY", 1200),
        (" 7.50 ", None, 750), (250, None, 250),
    ]
    BAD = ["", "abc", "12.345", "1.2.3", "12.", ".5", "1e3",
           "12,34.56.7", None, 1.5, True]

    def test_parse_money_cases(self):
        for text, currency, expected in self.CASES:
            with self.subTest(text=text, currency=currency):
                self.assertEqual(
                    d.parse_money(text, currency=currency), expected)

    def test_parse_money_rejects_bad(self):
        for text in self.BAD:
            with self.subTest(text=text):
                with self.assertRaises(ValidationError):
                    d.parse_money(text)

    def test_parse_money_jpy_rejects_decimals(self):
        with self.assertRaises(ValidationError):
            d.parse_money("100.5", currency="JPY")

    def test_format_money(self):
        self.assertEqual(d.format_money(123456, "USD"),
                         "USD 1,234.56")
        self.assertEqual(d.format_money(-500, "EUR"), "-EUR 5.00")
        self.assertEqual(d.format_money(1200, "JPY"), "JPY 1,200")
        self.assertEqual(d.format_money(0), "USD 0.00")
        self.assertEqual(d.format_money(5), "USD 0.05")

    def test_percent_of_rounds_half_up(self):
        self.assertEqual(d.percent_of(10000, 5000), 5000)
        self.assertEqual(d.percent_of(333, 5000), 167)
        self.assertEqual(d.percent_of(1, 1), 0)
        self.assertEqual(d.percent_of(0, 10000), 0)

    def test_percent_of_rejects_negative(self):
        with self.assertRaises(ValidationError):
            d.percent_of(-1, 5000)

    def test_vat_split(self):
        self.assertEqual(d.vat_split(10000, 0), (10000, 0))
        net, vat = d.vat_split(11800, 1800)
        self.assertEqual((net, vat), (10000, 1800))
        net, vat = d.vat_split(100, 2000)
        self.assertEqual(net + vat, 100)
        self.assertEqual(net, 83)

    def test_require_money(self):
        self.assertEqual(d.require_money(1), 1)
        self.assertEqual(d.require_money(0, allow_zero=True), 0)
        for bad in (0, -1, 1.5, "10", True, None,
                    d.MAX_MONEY_CENTS + 1):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.require_money(bad)


class DomainValidationTests(unittest.TestCase):
    def test_require_text(self):
        self.assertEqual(d.require_text("  hi ", "x"), "hi")
        for bad in ("", "   ", None, 5, "x" * 501):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.require_text(bad, "x")

    def test_optional_text(self):
        self.assertEqual(d.optional_text(None, "x"), "")
        self.assertEqual(d.optional_text(" a ", "x"), "a")
        with self.assertRaises(ValidationError):
            d.optional_text(5, "x")

    def test_email_validation(self):
        self.assertEqual(d.validate_email("A@B.COM"), "a@b.com")
        self.assertEqual(d.validate_email(""), "")
        for bad in ("no-at", "a@b", "a b@c.com", "@x.com"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.validate_email(bad)

    def test_phone_validation_and_normalization(self):
        self.assertEqual(d.validate_phone("+1 (555) 020-1"),
                         "+1 (555) 020-1")
        self.assertEqual(d.normalize_phone("+1 (555) 020-1"),
                         "15550201")
        with self.assertRaises(ValidationError):
            d.validate_phone("12")

    def test_currency_validation(self):
        self.assertEqual(d.validate_currency("usd"), "USD")
        for bad in ("US", "USDD", "U1D", "", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.validate_currency(bad)

    def test_code_and_tag_validation(self):
        self.assertEqual(d.validate_code("resole-1"), "RESOLE-1")
        self.assertEqual(d.validate_tag("sd-0001"), "SD-0001")
        for bad in ("", "-x", "has space", "x" * 41, "a/b"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.validate_code(bad)
        with self.assertRaises(ValidationError):
            d.validate_tag("bad_tag")

    def test_size_validation(self):
        self.assertEqual(d.validate_size("42.5"), "42.5")
        self.assertEqual(d.validate_size("US 9"), "US 9")
        with self.assertRaises(ValidationError):
            d.validate_size("42;drop")

    def test_parse_date(self):
        self.assertEqual(d.parse_date("2026-03-02").isoformat(),
                         "2026-03-02")
        self.assertIsNone(d.parse_date("", allow_empty=True))
        for bad in ("2026-13-01", "02/03/2026", "", 20260302):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    d.parse_date(bad)

    def test_parse_timestamp(self):
        moment = d.parse_timestamp("2026-03-02T10:00:00Z")
        self.assertEqual(moment.hour, 10)
        moment = d.parse_timestamp("2026-03-02T12:00:00+02:00")
        self.assertEqual(moment.hour, 10)
        with self.assertRaises(ValidationError):
            d.parse_timestamp("not a time")

    def test_settings_validation(self):
        cleaned = d.validate_settings({"vat_bps": "1800",
                                       "currency": "ils"})
        self.assertEqual(cleaned, {"vat_bps": "1800",
                                   "currency": "ILS"})
        bad_updates = [
            {"vat_bps": "10001"}, {"vat_bps": "-1"},
            {"deposit_percent": "101"}, {"unknown_key": "1"},
            {"demo_seeded": "1"}, {"currency": "XX"},
            {"timezone": "Nowhere/Special"},
            {"business_name": ""}, {"vat_bps": "abc"},
            {"disposal_after_days": "7"},
        ]
        for update in bad_updates:
            with self.subTest(update=update):
                with self.assertRaises(ValidationError):
                    d.validate_settings(update)


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_and_get(self):
        customer = seed_customer(self.svc)
        self.assertEqual(customer["name"], "Emma Wilson")
        self.assertEqual(customer["active"], 1)
        self.assertEqual(self.svc.get_customer(customer["id"]),
                         customer)

    def test_requires_phone_or_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("No Contact")

    def test_duplicate_email_rejected_case_insensitive(self):
        seed_customer(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", email="EMMA@example.com")

    def test_duplicate_phone_rejected_format_insensitive(self):
        seed_customer(self.svc, phone="(555) 0201")
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="5550201")

    def test_bad_source_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("X", phone="555-0101",
                                  source="carrier-pigeon")

    def test_update_customer(self):
        customer = seed_customer(self.svc)
        updated = self.svc.update_customer(
            customer["id"], address="1 Main St",
            credit_limit_cents=5000)
        self.assertEqual(updated["address"], "1 Main St")
        self.assertEqual(updated["credit_limit_cents"], 5000)

    def test_update_unknown_field_rejected(self):
        customer = seed_customer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_customer(customer["id"],
                                     account_balance_cents=5)

    def test_update_to_duplicate_email_rejected(self):
        seed_customer(self.svc)
        other = self.svc.add_customer("Liam", phone="555-0202")
        with self.assertRaises(ConflictError):
            self.svc.update_customer(other["id"],
                                     email="emma@example.com")

    def test_list_search(self):
        seed_customer(self.svc)
        self.svc.add_customer("Liam Carter", phone="555-0202")
        self.assertEqual(len(self.svc.list_customers()), 2)
        self.assertEqual(
            len(self.svc.list_customers(search="liam")), 1)
        self.assertEqual(
            len(self.svc.list_customers(search="0201")), 1)
        self.assertEqual(
            len(self.svc.list_customers(search="nobody")), 0)

    def test_deactivate(self):
        customer = seed_customer(self.svc)
        self.svc.deactivate_customer(customer["id"])
        self.assertEqual(self.svc.list_customers(), [])
        self.assertEqual(
            len(self.svc.list_customers(include_inactive=True)), 1)
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(customer["id"])

    def test_deactivated_contact_can_be_reused(self):
        customer = seed_customer(self.svc)
        self.svc.deactivate_customer(customer["id"])
        again = self.svc.add_customer("Emma Again",
                                      email="emma@example.com")
        self.assertNotEqual(again["id"], customer["id"])

    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(999)


class ServiceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())

    def test_catalog_seeded(self):
        self.assertEqual(len(self.svc.list_services()), 9)
        self.assertEqual(self.svc.find_service("resole")["price_cents"],
                         8000)

    def test_duplicate_code_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("RESOLE", "Again", "resole",
                                 "pair", 1)

    def test_bad_category_and_unit(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X1", "X", "magic", "pair", 100)
        with self.assertRaises(ValidationError):
            self.svc.add_service("X2", "X", "resole", "dozen", 100)

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X3", "X", "resole", "pair", -1)

    def test_update_and_deactivate(self):
        service = self.svc.find_service("HEEL")
        self.svc.update_service(service["id"], price_cents=3500)
        self.assertEqual(
            self.svc.find_service("HEEL")["price_cents"], 3500)
        self.svc.deactivate_service(service["id"])
        codes = [s["code"] for s in self.svc.list_services()]
        self.assertNotIn("HEEL", codes)
        self.assertIn("HEEL", [s["code"] for s in
                               self.svc.list_services(
                                   include_inactive=True)])

    def test_list_by_category(self):
        heels = self.svc.list_services(category="heel")
        self.assertEqual(len(heels), 2)
        with self.assertRaises(ValidationError):
            self.svc.list_services(category="nope")

    def test_find_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_service("NOPE")


class StaffShiftTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.cobbler, self.counter = seed_staff(self.svc)

    def test_add_staff_defaults(self):
        member = self.svc.add_staff("Tom Okafor")
        self.assertEqual(member["role"], "cobbler")
        self.assertEqual(member["hourly_rate_cents"], 0)

    def test_bad_role_and_rates(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="wizard")
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", piece_rate_bps=10001)
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", hourly_rate_cents=-1)

    def test_shift_recorded_with_rate_snapshot(self):
        shift = self.svc.add_shift(self.cobbler["id"],
                                   "2026-03-02T09:00:00Z",
                                   "2026-03-02T17:00:00Z")
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["hourly_rate_cents"], 3000)

    def test_shift_overlap_rejected(self):
        self.svc.add_shift(self.cobbler["id"],
                           "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.cobbler["id"],
                               "2026-03-02T16:00:00Z",
                               "2026-03-02T18:00:00Z")
        # Touching shifts are fine, other staff are fine.
        self.svc.add_shift(self.cobbler["id"],
                           "2026-03-02T17:00:00Z",
                           "2026-03-02T18:00:00Z")
        self.svc.add_shift(self.counter["id"],
                           "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")

    def test_shift_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.cobbler["id"],
                               "2026-03-02T17:00:00Z",
                               "2026-03-02T09:00:00Z")
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.cobbler["id"],
                               "2026-03-02T09:00:00Z",
                               "2026-03-04T09:00:00Z")

    def test_shift_for_inactive_staff_rejected(self):
        self.svc.deactivate_staff(self.counter["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.counter["id"],
                               "2026-03-02T09:00:00Z",
                               "2026-03-02T10:00:00Z")

    def test_list_and_delete_shifts(self):
        shift = self.svc.add_shift(self.cobbler["id"],
                                   "2026-03-02T09:00:00Z",
                                   "2026-03-02T10:00:00Z")
        self.assertEqual(len(self.svc.list_shifts()), 1)
        self.assertEqual(
            len(self.svc.list_shifts(since="2026-03-03")), 0)
        self.svc.delete_shift(shift["id"])
        self.assertEqual(self.svc.list_shifts(), [])
        with self.assertRaises(NotFoundError):
            self.svc.delete_shift(shift["id"])


class SettingsServiceTests(unittest.TestCase):
    def test_update_settings(self):
        svc = make_service()
        svc.update_settings(vat_bps="1800", currency="ILS",
                            business_name="Demo Repairs")
        settings = svc.settings()
        self.assertEqual(settings["vat_bps"], "1800")
        self.assertEqual(settings["currency"], "ILS")

    def test_empty_update_rejected(self):
        with self.assertRaises(ValidationError):
            make_service().update_settings()


if __name__ == "__main__":
    unittest.main()
