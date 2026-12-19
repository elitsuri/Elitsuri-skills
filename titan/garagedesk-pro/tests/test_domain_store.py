"""Tests for garagedesk.errors, garagedesk.domain, and garagedesk.store."""

import math
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal

from garagedesk import domain
from garagedesk.domain import (
    add_days,
    days_between,
    format_money,
    parse_date,
    parse_datetime,
    parse_money,
    tax_cents,
    validate_choice,
    validate_email,
    validate_int,
    validate_phone,
    validate_plate,
    validate_text,
)
from garagedesk.errors import (
    ConflictError,
    GarageError,
    NotFoundError,
    StateError,
    ValidationError,
)
from garagedesk.store import SEEDED_SETTINGS, Store


class ErrorTests(unittest.TestCase):
    def test_error_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError, StateError):
            self.assertTrue(issubclass(cls, GarageError))
            self.assertTrue(issubclass(cls, Exception))

    def test_errors_are_distinct(self):
        self.assertEqual(
            len({ValidationError, NotFoundError, ConflictError, StateError}), 4
        )


class ParseMoneyTests(unittest.TestCase):
    def test_parse_money_string(self):
        self.assertEqual(parse_money("120.50"), 12050)
        self.assertEqual(parse_money("120.5"), 12050)
        self.assertEqual(parse_money("120"), 12000)
        self.assertEqual(parse_money("0.01"), 1)
        self.assertEqual(parse_money("0.10"), 10)

    def test_parse_money_int_is_major_units(self):
        self.assertEqual(parse_money(120), 12000)
        self.assertEqual(parse_money(0), 0)
        self.assertEqual(parse_money(1), 100)

    def test_parse_money_float(self):
        self.assertEqual(parse_money(120.5), 12050)
        self.assertEqual(parse_money(0.1), 10)
        self.assertEqual(parse_money(19.99), 1999)

    def test_parse_money_negative_allowed(self):
        self.assertEqual(parse_money("-5.00"), -500)
        self.assertEqual(parse_money(-5), -500)
        self.assertEqual(parse_money(-5.25), -525)
        self.assertEqual(parse_money("+5.00"), 500)

    def test_parse_money_zero_variants(self):
        for value in ("0", "0.00", "-0.00", 0, 0.0, ".00"):
            self.assertEqual(parse_money(value), 0, value)

    def test_parse_money_whitespace_and_bare_fraction(self):
        self.assertEqual(parse_money("  120.50  "), 12050)
        self.assertEqual(parse_money(".50"), 50)
        self.assertEqual(parse_money("-.05"), -5)

    def test_parse_money_decimal(self):
        self.assertEqual(parse_money(Decimal("12.34")), 1234)

    def test_parse_money_rejects_bool_and_none(self):
        for value in (True, False, None):
            with self.assertRaises(ValidationError):
                parse_money(value)

    def test_parse_money_rejects_more_than_two_decimal_places(self):
        for value in ("1.005", "0.001", 1.005, Decimal("1.234")):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_money(value)

    def test_parse_money_rejects_nan_and_inf(self):
        for value in (math.nan, math.inf, -math.inf, Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_money(value)

    def test_parse_money_rejects_garbage(self):
        for value in ("", "abc", "1,000.00", "12.34.56", "$5", "5 ILS", "1e3", "--5", "5."):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_money(value)

    def test_parse_money_rejects_other_types(self):
        for value in ([1], {"a": 1}, object()):
            with self.assertRaises(ValidationError):
                parse_money(value)

    def test_parse_money_magnitude_limit(self):
        # Exactly 10**12 cents is allowed; one cent more is not.
        self.assertEqual(parse_money("10000000000.00"), 10**12)
        self.assertEqual(parse_money("-10000000000.00"), -10**12)
        for value in ("10000000000.01", "-10000000000.01", 10**11):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_money(value)

    def test_parse_money_field_name_in_message(self):
        with self.assertRaises(ValidationError) as ctx:
            parse_money("nope", field="unit_price")
        self.assertIn("unit_price", str(ctx.exception))


class FormatMoneyTests(unittest.TestCase):
    def test_format_money_positive(self):
        self.assertEqual(format_money(12050), "120.50")
        self.assertEqual(format_money(12000), "120.00")
        self.assertEqual(format_money(100), "1.00")

    def test_format_money_small_and_zero(self):
        self.assertEqual(format_money(0), "0.00")
        self.assertEqual(format_money(1), "0.01")
        self.assertEqual(format_money(10), "0.10")
        self.assertEqual(format_money(99), "0.99")

    def test_format_money_negative(self):
        self.assertEqual(format_money(-500), "-5.00")
        self.assertEqual(format_money(-1), "-0.01")
        self.assertEqual(format_money(-12050), "-120.50")

    def test_format_money_rejects_non_int(self):
        for value in (12.5, "120.50", True, None):
            with self.assertRaises(ValidationError, msg=repr(value)):
                format_money(value)

    def test_money_round_trip(self):
        for cents in (0, 1, 99, 100, 12050, -500, 999999999):
            self.assertEqual(parse_money(format_money(cents)), cents)


class DateTests(unittest.TestCase):
    def test_parse_date_valid(self):
        self.assertEqual(parse_date("2026-12-19", "due_date"), "2026-12-19")
        self.assertEqual(parse_date("2024-02-29", "d"), "2024-02-29")
        self.assertEqual(parse_date(" 2026-01-01 ", "d"), "2026-01-01")

    def test_parse_date_invalid_calendar(self):
        for value in ("2026-02-29", "2026-13-01", "2026-00-10", "2026-04-31"):
            with self.assertRaises(ValidationError, msg=value):
                parse_date(value, "d")

    def test_parse_date_invalid_format(self):
        for value in ("19/12/2026", "2026-1-1", "20261219", "", "2026-12-19 10:00", None, 20261219):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_date(value, "d")

    def test_parse_date_accepts_date_rejects_datetime(self):
        self.assertEqual(parse_date(date(2026, 5, 4), "d"), "2026-05-04")
        with self.assertRaises(ValidationError):
            parse_date(datetime(2026, 5, 4, 10, 0), "d")

    def test_parse_datetime_space_and_t(self):
        self.assertEqual(parse_datetime("2026-12-19 09:30", "starts_at"), "2026-12-19 09:30")
        self.assertEqual(parse_datetime("2026-12-19T09:30", "starts_at"), "2026-12-19 09:30")
        self.assertEqual(parse_datetime("2026-12-19 00:00", "s"), "2026-12-19 00:00")
        self.assertEqual(parse_datetime("2026-12-19 23:59", "s"), "2026-12-19 23:59")

    def test_parse_datetime_invalid(self):
        for value in (
            "2026-12-19 24:00",
            "2026-12-19 09:60",
            "2026-12-19",
            "2026-12-19 9:30",
            "2026-02-30 09:00",
            "2026-12-19 09:30:00",
            "",
            None,
        ):
            with self.assertRaises(ValidationError, msg=repr(value)):
                parse_datetime(value, "starts_at")

    def test_parse_datetime_accepts_datetime_object(self):
        self.assertEqual(
            parse_datetime(datetime(2026, 5, 4, 9, 5), "s"), "2026-05-04 09:05"
        )
        with self.assertRaises(ValidationError):
            parse_datetime(datetime(2026, 5, 4, 9, 5, 30), "s")

    def test_add_days(self):
        self.assertEqual(add_days("2026-12-19", 1), "2026-12-20")
        self.assertEqual(add_days("2026-12-31", 1), "2027-01-01")
        self.assertEqual(add_days("2024-02-28", 1), "2024-02-29")
        self.assertEqual(add_days("2026-01-01", -1), "2025-12-31")
        self.assertEqual(add_days("2026-12-19", 0), "2026-12-19")
        self.assertEqual(add_days("2026-12-19", 90), "2027-03-19")

    def test_add_days_rejects_bad_input(self):
        with self.assertRaises(ValidationError):
            add_days("not-a-date", 1)
        with self.assertRaises(ValidationError):
            add_days("2026-12-19", 1.5)
        with self.assertRaises(ValidationError):
            add_days("2026-12-19", True)

    def test_days_between(self):
        self.assertEqual(days_between("2026-12-19", "2026-12-20"), 1)
        self.assertEqual(days_between("2026-12-20", "2026-12-19"), -1)
        self.assertEqual(days_between("2026-12-19", "2026-12-19"), 0)
        self.assertEqual(days_between("2025-12-19", "2026-12-19"), 365)

    def test_days_between_consistent_with_add_days(self):
        self.assertEqual(days_between("2026-01-01", add_days("2026-01-01", 45)), 45)


class TextValidatorTests(unittest.TestCase):
    def test_validate_text_strips(self):
        self.assertEqual(validate_text("  Dana Levi  ", "full_name"), "Dana Levi")
        self.assertEqual(validate_text("", "notes", required=False), "")
        self.assertEqual(validate_text("   ", "notes", required=False), "")

    def test_validate_text_required(self):
        for value in ("", "   "):
            with self.assertRaises(ValidationError):
                validate_text(value, "full_name")

    def test_validate_text_rejects_control_characters(self):
        for value in ("a\tb", "a\nb", "a\rb", "a\x00b", "a\x7fb", "a\x1bb"):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_text(value, "notes", required=False, max_len=500)

    def test_validate_text_rejects_non_str_and_too_long(self):
        for value in (None, 42, ["x"]):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_text(value, "full_name", required=False)
        with self.assertRaises(ValidationError):
            validate_text("x" * 201, "full_name")
        self.assertEqual(validate_text("x" * 200, "full_name"), "x" * 200)
        with self.assertRaises(ValidationError):
            validate_text("abcd", "code", max_len=3)

    def test_validate_email_valid_and_empty(self):
        self.assertEqual(validate_email("dana@example.com"), "dana@example.com")
        self.assertEqual(validate_email("  dana.levi+tag@sub.example.co.il "), "dana.levi+tag@sub.example.co.il")
        self.assertEqual(validate_email(""), "")
        self.assertEqual(validate_email("   "), "")
        self.assertEqual(validate_email(None), "")

    def test_validate_email_invalid(self):
        for value in ("dana", "dana@", "@example.com", "dana@example", "a b@example.com", "a@@example.com", ".a@example.com", "a..b@example.com", 42):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_email(value)

    def test_validate_phone_valid_and_empty(self):
        self.assertEqual(validate_phone("050-1234567"), "050-1234567")
        self.assertEqual(validate_phone("+972 50 123 4567"), "+972 50 123 4567")
        self.assertEqual(validate_phone("(03) 555 1234"), "(03) 555 1234")
        self.assertEqual(validate_phone(""), "")
        self.assertEqual(validate_phone(None), "")

    def test_validate_phone_invalid(self):
        for value in ("123", "call-me-now", "050/1234567", "+++++", "0" * 26, "050+1234567", 501234567):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_phone(value)

    def test_validate_plate_normalizes(self):
        self.assertEqual(validate_plate("12-345-67"), "12-345-67")
        self.assertEqual(validate_plate("ab 123 cd"), "AB123CD")
        self.assertEqual(validate_plate(" xyz-9 "), "XYZ-9")
        self.assertEqual(validate_plate("AB"), "AB")

    def test_validate_plate_invalid(self):
        for value in ("A", "", "   ", "AB CD!", "-ABC", "ABC-", "A" * 16, "AB\tCD", None, 12345):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_plate(value)

    def test_validate_int_accepts(self):
        self.assertEqual(validate_int(42, "qty"), 42)
        self.assertEqual(validate_int("42", "qty"), 42)
        self.assertEqual(validate_int(" -7 ", "qty"), -7)
        self.assertEqual(validate_int("+7", "qty"), 7)
        self.assertEqual(validate_int(42.0, "qty"), 42)
        self.assertEqual(validate_int(Decimal("42"), "qty"), 42)

    def test_validate_int_rejects(self):
        for value in (True, False, None, 4.5, "4.5", "abc", "", "1e3", math.nan, [1]):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_int(value, "qty")

    def test_validate_int_bounds_inclusive(self):
        self.assertEqual(validate_int(0, "bps", minimum=0, maximum=10000), 0)
        self.assertEqual(validate_int(10000, "bps", minimum=0, maximum=10000), 10000)
        with self.assertRaises(ValidationError):
            validate_int(-1, "bps", minimum=0)
        with self.assertRaises(ValidationError):
            validate_int(10001, "bps", maximum=10000)

    def test_validate_choice(self):
        self.assertEqual(validate_choice("private", domain.CUSTOMER_KINDS, "kind"), "private")
        self.assertEqual(validate_choice(" fleet ", domain.CUSTOMER_KINDS, "kind"), "fleet")

    def test_validate_choice_invalid(self):
        for value in ("Private", "unknown", "", None, 3):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_choice(value, domain.CUSTOMER_KINDS, "kind")


class TaxAndEnumTests(unittest.TestCase):
    def test_tax_cents_basic(self):
        self.assertEqual(tax_cents(10000, 1800), 1800)
        self.assertEqual(tax_cents(0, 1800), 0)
        self.assertEqual(tax_cents(10000, 0), 0)
        self.assertEqual(tax_cents(10000, 10000), 10000)

    def test_tax_cents_rounds_half_up(self):
        # 25 cents at 18% = 4.5 cents of tax -> 5.
        self.assertEqual(tax_cents(25, 1800), 5)
        # 75 cents at 18% = 13.5 -> 14.
        self.assertEqual(tax_cents(75, 1800), 14)
        # Just below half rounds down: 24 * 18% = 4.32 -> 4.
        self.assertEqual(tax_cents(24, 1800), 4)
        # Exact half at 100%: 1 * 50% = 0.5 -> 1.
        self.assertEqual(tax_cents(1, 5000), 1)

    def test_tax_cents_rejects_negative_rate_and_bool(self):
        with self.assertRaises(ValidationError):
            tax_cents(10000, -1)
        with self.assertRaises(ValidationError):
            tax_cents(True, 1800)

    def test_enum_tuples_exact(self):
        self.assertEqual(domain.CUSTOMER_KINDS, ("private", "business", "fleet"))
        self.assertEqual(
            domain.MECHANIC_ROLES,
            ("mechanic", "senior", "electrician", "diagnostician", "apprentice"),
        )
        self.assertEqual(domain.BAY_KINDS, ("lift", "pit", "flat", "alignment", "diagnostics"))
        self.assertEqual(
            domain.APPOINTMENT_STATUSES,
            ("booked", "checked_in", "cancelled", "no_show", "completed"),
        )
        self.assertEqual(
            domain.WORK_ORDER_STATUSES,
            (
                "open",
                "diagnosing",
                "awaiting_approval",
                "approved",
                "in_progress",
                "quality_check",
                "ready",
                "delivered",
                "cancelled",
            ),
        )
        self.assertEqual(domain.ESTIMATE_STATUSES, ("draft", "sent", "approved", "rejected", "expired"))
        self.assertEqual(domain.LINE_KINDS, ("labor", "part", "service", "other"))
        self.assertEqual(domain.CHARGE_KINDS, ("work_order", "service", "other"))
        self.assertEqual(domain.CHARGE_STATUSES, ("unpaid", "partial", "paid", "void"))
        self.assertEqual(domain.PAYMENT_METHODS, ("cash", "card", "transfer", "check", "other"))
        self.assertEqual(domain.WARRANTY_STATUSES, ("active", "claimed", "expired", "void"))
        self.assertEqual(
            domain.SERVICE_KINDS,
            ("oil", "brakes", "tires", "battery", "inspection", "timing", "coolant", "other"),
        )

    def test_work_order_transitions_exact(self):
        self.assertEqual(
            domain.WORK_ORDER_TRANSITIONS,
            {
                "open": ("diagnosing", "awaiting_approval", "approved", "cancelled"),
                "diagnosing": ("awaiting_approval", "approved", "in_progress", "cancelled"),
                "awaiting_approval": ("approved", "diagnosing", "cancelled"),
                "approved": ("in_progress", "awaiting_approval", "cancelled"),
                "in_progress": ("quality_check", "awaiting_approval", "cancelled"),
                "quality_check": ("ready", "in_progress", "cancelled"),
                "ready": ("delivered", "quality_check"),
                "delivered": (),
                "cancelled": (),
            },
        )

    def test_appointment_transitions_exact(self):
        self.assertEqual(
            domain.APPOINTMENT_TRANSITIONS,
            {
                "booked": ("checked_in", "cancelled", "no_show"),
                "checked_in": ("completed", "cancelled"),
                "cancelled": (),
                "no_show": (),
                "completed": (),
            },
        )

    def test_estimate_transitions_exact(self):
        self.assertEqual(
            domain.ESTIMATE_TRANSITIONS,
            {
                "draft": ("sent", "approved", "rejected"),
                "sent": ("approved", "rejected", "expired"),
                "approved": (),
                "rejected": (),
                "expired": (),
            },
        )

    def test_transition_targets_are_valid_statuses(self):
        for transitions, statuses in (
            (domain.WORK_ORDER_TRANSITIONS, domain.WORK_ORDER_STATUSES),
            (domain.APPOINTMENT_TRANSITIONS, domain.APPOINTMENT_STATUSES),
            (domain.ESTIMATE_TRANSITIONS, domain.ESTIMATE_STATUSES),
        ):
            self.assertEqual(set(transitions), set(statuses))
            for source, targets in transitions.items():
                self.assertNotIn(source, targets)
                for target in targets:
                    self.assertIn(target, statuses)


EXPECTED_TABLES = {
    "settings",
    "customers",
    "vehicles",
    "mechanics",
    "bays",
    "parts",
    "appointments",
    "work_orders",
    "estimates",
    "estimate_lines",
    "work_order_lines",
    "stock_movements",
    "charges",
    "payments",
    "warranties",
    "service_records",
}


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def insert_customer(self, name="Dana Levi", kind="private"):
        cursor = self.store.execute(
            "INSERT INTO customers (full_name, kind) VALUES (?, ?)", (name, kind)
        )
        return cursor.lastrowid

    def insert_vehicle(self, customer_id=None, plate="12-345-67"):
        if customer_id is None:
            customer_id = self.insert_customer()
        cursor = self.store.execute(
            "INSERT INTO vehicles (customer_id, plate) VALUES (?, ?)",
            (customer_id, plate),
        )
        return cursor.lastrowid

    def insert_work_order(self, vehicle_id=None):
        if vehicle_id is None:
            vehicle_id = self.insert_vehicle()
        cursor = self.store.execute(
            "INSERT INTO work_orders (vehicle_id) VALUES (?)", (vehicle_id,)
        )
        return cursor.lastrowid


class StoreSchemaTests(StoreTestCase):
    def test_settings_seeded(self):
        rows = self.store.all("SELECT key, value FROM settings")
        settings = {row["key"]: row["value"] for row in rows}
        self.assertEqual(settings, SEEDED_SETTINGS)
        self.assertEqual(settings["business_name"], "GarageDesk Workshop")
        self.assertEqual(settings["currency"], "ILS")
        self.assertEqual(settings["tax_rate_bps"], "1800")
        self.assertEqual(settings["labor_rate_cents"], "25000")
        self.assertEqual(settings["warranty_days"], "90")
        self.assertEqual(settings["warranty_km"], "5000")
        self.assertEqual(settings["service_reminder_days"], "30")
        self.assertEqual(settings["low_stock_threshold"], "5")

    def test_all_tables_exist(self):
        rows = self.store.all(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
        self.assertEqual({row["name"] for row in rows}, EXPECTED_TABLES)

    def test_one_and_all_return_dicts(self):
        customer_id = self.insert_customer()
        row = self.store.one("SELECT * FROM customers WHERE id = ?", (customer_id,))
        self.assertIsInstance(row, dict)
        self.assertEqual(row["full_name"], "Dana Levi")
        rows = self.store.all("SELECT * FROM customers")
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0], dict)

    def test_one_returns_none_when_missing(self):
        self.assertIsNone(self.store.one("SELECT * FROM customers WHERE id = ?", (999,)))
        self.assertEqual(self.store.all("SELECT * FROM customers"), [])

    def test_customer_defaults(self):
        customer_id = self.insert_customer()
        row = self.store.one("SELECT * FROM customers WHERE id = ?", (customer_id,))
        self.assertEqual(row["kind"], "private")
        self.assertEqual(row["email"], "")
        self.assertEqual(row["phone"], "")
        self.assertEqual(row["active"], 1)
        self.assertTrue(row["created_at"])

    def test_vehicle_and_work_order_defaults(self):
        vehicle_id = self.insert_vehicle()
        vehicle = self.store.one("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,))
        self.assertEqual(vehicle["odometer_km"], 0)
        self.assertEqual(vehicle["active"], 1)
        self.assertIsNone(vehicle["year"])
        work_order_id = self.insert_work_order(vehicle_id)
        order = self.store.one("SELECT * FROM work_orders WHERE id = ?", (work_order_id,))
        self.assertEqual(order["status"], "open")
        self.assertTrue(order["opened_on"])
        self.assertIsNone(order["odometer_out_km"])
        self.assertIsNone(order["promised_on"])

    def test_foreign_keys_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO vehicles (customer_id, plate) VALUES (?, ?)",
                (9999, "99-999-99"),
            )

    def test_enum_check_constraints(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_customer(kind="corporate")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO mechanics (full_name, role) VALUES ('Noam Bar', 'manager')"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute("INSERT INTO bays (name, kind) VALUES ('Bay 1', 'roof')")
        vehicle_id = self.insert_vehicle()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO work_orders (vehicle_id, status) VALUES (?, 'flying')",
                (vehicle_id,),
            )

    def test_non_negative_checks(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO parts (sku, name, stock_qty) VALUES ('P-1', 'Filter', -1)"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO parts (sku, name, unit_price_cents) VALUES ('P-2', 'Filter', -100)"
            )
        customer_id = self.insert_customer()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO vehicles (customer_id, plate, odometer_km) VALUES (?, '11-111-11', -5)",
                (customer_id,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO mechanics (full_name, hourly_rate_cents) VALUES ('Noam Bar', -1)"
            )

    def test_active_flag_check(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO customers (full_name, active) VALUES ('Dana Levi', 2)"
            )

    def test_vehicle_year_check(self):
        customer_id = self.insert_customer()
        for year in (1949, 2101):
            with self.assertRaises(sqlite3.IntegrityError, msg=str(year)):
                self.store.execute(
                    "INSERT INTO vehicles (customer_id, plate, year) VALUES (?, ?, ?)",
                    (customer_id, f"Y{year}", year),
                )
        self.store.execute(
            "INSERT INTO vehicles (customer_id, plate, year) VALUES (?, 'Y2020', 2020)",
            (customer_id,),
        )

    def test_appointment_ends_after_starts_check(self):
        vehicle_id = self.insert_vehicle()
        for starts, ends in (
            ("2026-12-20 10:00", "2026-12-20 10:00"),
            ("2026-12-20 11:00", "2026-12-20 10:00"),
        ):
            with self.assertRaises(sqlite3.IntegrityError, msg=f"{starts}..{ends}"):
                self.store.execute(
                    "INSERT INTO appointments (vehicle_id, starts_at, ends_at) VALUES (?, ?, ?)",
                    (vehicle_id, starts, ends),
                )
        self.store.execute(
            "INSERT INTO appointments (vehicle_id, starts_at, ends_at) VALUES (?, ?, ?)",
            (vehicle_id, "2026-12-20 10:00", "2026-12-20 11:00"),
        )

    def test_unique_plate_sku_and_bay_name(self):
        self.insert_vehicle(plate="12-345-67")
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_vehicle(plate="12-345-67")
        self.store.execute("INSERT INTO parts (sku, name) VALUES ('P-1', 'Filter')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute("INSERT INTO parts (sku, name) VALUES ('P-1', 'Other')")
        self.store.execute("INSERT INTO bays (name) VALUES ('Bay 1')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute("INSERT INTO bays (name) VALUES ('Bay 1')")

    def _insert_charge(self, customer_id, work_order_id, status="unpaid"):
        return self.store.execute(
            "INSERT INTO charges (customer_id, work_order_id, kind, due_date, status) "
            "VALUES (?, ?, 'work_order', '2027-01-15', ?)",
            (customer_id, work_order_id, status),
        ).lastrowid

    def test_partial_unique_index_one_non_void_charge_per_work_order(self):
        customer_id = self.insert_customer()
        vehicle_id = self.insert_vehicle(customer_id)
        work_order_id = self.insert_work_order(vehicle_id)
        self._insert_charge(customer_id, work_order_id)
        with self.assertRaises(sqlite3.IntegrityError):
            self._insert_charge(customer_id, work_order_id)

    def test_void_charge_frees_work_order_for_new_charge(self):
        customer_id = self.insert_customer()
        vehicle_id = self.insert_vehicle(customer_id)
        work_order_id = self.insert_work_order(vehicle_id)
        charge_id = self._insert_charge(customer_id, work_order_id)
        self.store.execute("UPDATE charges SET status = 'void' WHERE id = ?", (charge_id,))
        # A second void charge and a fresh non-void charge both fit.
        self._insert_charge(customer_id, work_order_id, status="void")
        self._insert_charge(customer_id, work_order_id)
        rows = self.store.all(
            "SELECT status FROM charges WHERE work_order_id = ? ORDER BY id",
            (work_order_id,),
        )
        self.assertEqual([row["status"] for row in rows], ["void", "void", "unpaid"])

    def test_manual_charges_without_work_order_are_unlimited(self):
        customer_id = self.insert_customer()
        for _ in range(3):
            self.store.execute(
                "INSERT INTO charges (customer_id, work_order_id, kind, due_date) "
                "VALUES (?, NULL, 'other', '2027-01-15')",
                (customer_id,),
            )
        self.assertEqual(len(self.store.all("SELECT id FROM charges")), 3)

    def test_partial_index_sql_matches_spec(self):
        row = self.store.one(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
            ("idx_charges_work_order_non_void",),
        )
        self.assertIsNotNone(row)
        self.assertIn("WHERE status <> 'void'", row["sql"])

    def test_indexes_exist(self):
        rows = self.store.all("SELECT name FROM sqlite_master WHERE type = 'index'")
        names = {row["name"] for row in rows}
        for expected in (
            "idx_vehicles_plate",
            "idx_appointments_starts_at",
            "idx_charges_due_date",
            "idx_charges_status",
            "idx_work_orders_vehicle_id",
            "idx_payments_charge_id",
        ):
            self.assertIn(expected, names)

    def test_line_and_payment_amount_checks(self):
        work_order_id = self.insert_work_order()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO work_order_lines (work_order_id, kind, description, qty_milli) "
                "VALUES (?, 'labor', 'Work', 0)",
                (work_order_id,),
            )
        customer_id = self.insert_customer()
        charge_id = self._insert_charge(customer_id, None)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO payments (charge_id, payment_date, amount_cents) "
                "VALUES (?, '2026-12-20', 0)",
                (charge_id,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO payments (charge_id, payment_date, amount_cents, method) "
                "VALUES (?, '2026-12-20', 100, 'barter')",
                (charge_id,),
            )

    def test_discount_and_odometer_and_warranty_checks(self):
        customer_id = self.insert_customer()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO charges (customer_id, kind, due_date, subtotal_cents, discount_cents) "
                "VALUES (?, 'other', '2027-01-15', 1000, 1001)",
                (customer_id,),
            )
        vehicle_id = self.insert_vehicle(customer_id)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO work_orders (vehicle_id, odometer_in_km, odometer_out_km) "
                "VALUES (?, 100000, 99999)",
                (vehicle_id,),
            )
        work_order_id = self.insert_work_order(vehicle_id)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO warranties (work_order_id, vehicle_id, starts_on, expires_on) "
                "VALUES (?, ?, '2026-12-20', '2026-12-19')",
                (work_order_id, vehicle_id),
            )

    def test_estimate_discount_bps_check(self):
        work_order_id = self.insert_work_order()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO estimates (work_order_id, discount_bps) VALUES (?, 10001)",
                (work_order_id,),
            )
        self.store.execute(
            "INSERT INTO estimates (work_order_id, discount_bps) VALUES (?, 10000)",
            (work_order_id,),
        )

    def test_executemany(self):
        self.store.executemany(
            "INSERT INTO bays (name, kind) VALUES (?, ?)",
            [("Bay 1", "lift"), ("Bay 2", "pit"), ("Bay 3", "flat")],
        )
        self.assertEqual(len(self.store.all("SELECT id FROM bays")), 3)

    def test_close_is_idempotent_and_context_manager(self):
        with Store(":memory:") as store:
            store.execute("INSERT INTO bays (name) VALUES ('Bay 1')")
            self.assertEqual(len(store.all("SELECT id FROM bays")), 1)
        store.close()  # second close must not raise


class StoreFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "nested", "garage.db")

    def test_file_db_created_with_wal(self):
        with Store(self.path) as store:
            mode = store.one("PRAGMA journal_mode")["journal_mode"]
            self.assertEqual(mode.lower(), "wal")
            fk = store.one("PRAGMA foreign_keys")["foreign_keys"]
            self.assertEqual(fk, 1)
            timeout = store.one("PRAGMA busy_timeout")["timeout"]
            self.assertGreater(timeout, 0)
        self.assertTrue(os.path.exists(self.path))

    def test_reopening_preserves_data_and_settings(self):
        with Store(self.path) as store:
            store.execute("INSERT INTO customers (full_name) VALUES ('Dana Levi')")
            store.execute(
                "UPDATE settings SET value = 'Custom Garage' WHERE key = 'business_name'"
            )
        with Store(self.path) as store:
            rows = store.all("SELECT full_name FROM customers")
            self.assertEqual([row["full_name"] for row in rows], ["Dana Levi"])
            setting = store.one(
                "SELECT value FROM settings WHERE key = 'business_name'"
            )
            self.assertEqual(setting["value"], "Custom Garage")
            self.assertEqual(len(store.all("SELECT key FROM settings")), len(SEEDED_SETTINGS))

    def test_autocommit_outside_transaction_persists(self):
        with Store(self.path) as store:
            store.execute("INSERT INTO bays (name) VALUES ('Bay 1')")
        with Store(self.path) as store:
            self.assertEqual(len(store.all("SELECT id FROM bays")), 1)


class StoreTransactionTests(StoreTestCase):
    def test_transaction_commits(self):
        with self.store.transaction():
            self.insert_customer()
            self.insert_customer("Noam Bar")
        self.assertEqual(len(self.store.all("SELECT id FROM customers")), 2)

    def test_transaction_rolls_back_on_exception(self):
        self.insert_customer()
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.insert_customer("Noam Bar")
                raise RuntimeError("boom")
        rows = self.store.all("SELECT full_name FROM customers")
        self.assertEqual([row["full_name"] for row in rows], ["Dana Levi"])

    def test_nested_transaction_inner_rollback_outer_commits(self):
        with self.store.transaction():
            self.insert_customer("Outer One")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.insert_customer("Inner Lost")
                    raise RuntimeError("boom")
            self.insert_customer("Outer Two")
        names = [row["full_name"] for row in self.store.all("SELECT full_name FROM customers ORDER BY id")]
        self.assertEqual(names, ["Outer One", "Outer Two"])

    def test_nested_transaction_success(self):
        with self.store.transaction():
            self.insert_customer("Outer")
            with self.store.transaction():
                self.insert_customer("Inner")
                with self.store.transaction():
                    self.insert_customer("Innermost")
        self.assertEqual(len(self.store.all("SELECT id FROM customers")), 3)

    def test_outer_rollback_discards_inner_commits(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.insert_customer("Inner")
                raise RuntimeError("boom")
        self.assertEqual(self.store.all("SELECT id FROM customers"), [])

    def test_in_transaction_flag(self):
        self.assertFalse(self.store.in_transaction)
        with self.store.transaction():
            self.assertTrue(self.store.in_transaction)
            with self.store.transaction():
                self.assertTrue(self.store.in_transaction)
            self.assertTrue(self.store.in_transaction)
        self.assertFalse(self.store.in_transaction)

    def test_read_snapshot_reads_and_nests(self):
        self.insert_customer()
        with self.store.read_snapshot():
            self.assertTrue(self.store.in_transaction)
            self.assertEqual(len(self.store.all("SELECT id FROM customers")), 1)
            with self.store.read_snapshot():
                self.assertEqual(len(self.store.all("SELECT id FROM customers")), 1)
        self.assertFalse(self.store.in_transaction)

    def test_read_snapshot_exception_rolls_back(self):
        self.insert_customer()
        with self.assertRaises(RuntimeError):
            with self.store.read_snapshot():
                raise RuntimeError("boom")
        self.assertFalse(self.store.in_transaction)
        self.assertEqual(len(self.store.all("SELECT id FROM customers")), 1)


class ReadSnapshotIsolationTests(unittest.TestCase):
    def test_snapshot_does_not_see_concurrent_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "garage.db")
            with Store(path) as store:
                store.execute("INSERT INTO customers (full_name) VALUES ('Dana Levi')")
                with store.read_snapshot():
                    self.assertEqual(len(store.all("SELECT id FROM customers")), 1)
                    # A second connection commits while the snapshot is open.
                    other = sqlite3.connect(path, isolation_level=None)
                    try:
                        other.execute(
                            "INSERT INTO customers (full_name) VALUES ('Noam Bar')"
                        )
                    finally:
                        other.close()
                    self.assertEqual(len(store.all("SELECT id FROM customers")), 1)
                self.assertEqual(len(store.all("SELECT id FROM customers")), 2)


if __name__ == "__main__":
    unittest.main()
