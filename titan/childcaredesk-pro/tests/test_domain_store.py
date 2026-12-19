"""Unit tests for errors, domain validation, and the SQLite store.

All fixture data is fictional. These tests import only the errors,
domain, and store modules.
"""

import os
import sqlite3
import tempfile
import unittest
from datetime import date

from childcaredesk import domain
from childcaredesk.domain import (
    MAX_CENTS,
    add_days,
    age_months,
    days_between,
    expiry_state,
    format_cents,
    minutes_between,
    parse_money_to_cents,
    percent_of_cents,
    period_bounds,
    time_to_minutes,
    today_iso,
    validate_bool,
    validate_choice,
    validate_date,
    validate_email,
    validate_int,
    validate_period,
    validate_text,
    validate_time,
)
from childcaredesk.errors import (
    ChildcareDeskError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from childcaredesk.store import SCHEMA_VERSION, Store


class ErrorTests(unittest.TestCase):
    def test_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, ChildcareDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_message_preserved(self):
        err = ValidationError("name is required")
        self.assertEqual(str(err), "name is required")


class ConstantTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(domain.MAX_CENTS, 10**12)
        self.assertEqual(domain.MIN_YEAR, 2000)
        self.assertEqual(domain.MAX_YEAR, 2100)
        self.assertEqual(
            domain.CHILD_STATUSES,
            ("waitlist", "enrolled", "withdrawn", "graduated"),
        )
        self.assertEqual(
            domain.STAFF_ROLES, ("lead", "assistant", "cook", "admin", "other")
        )
        self.assertEqual(
            domain.ATTENDANCE_STATUSES,
            ("present", "checked_out", "absent", "sick", "vacation"),
        )
        self.assertEqual(
            domain.CHARGE_KINDS,
            ("tuition", "registration", "late_fee", "meal", "activity", "other"),
        )
        self.assertEqual(
            domain.CHARGE_STATUSES,
            ("open", "partially_paid", "paid", "voided"),
        )
        self.assertEqual(
            domain.PAYMENT_METHODS, ("cash", "card", "transfer", "check", "other")
        )
        self.assertEqual(
            domain.WAITLIST_STATUSES,
            ("waiting", "offered", "accepted", "declined", "expired", "withdrawn"),
        )
        self.assertEqual(
            domain.INCIDENT_TYPES, ("injury", "illness", "behavior", "other")
        )
        self.assertEqual(domain.SEVERITIES, ("low", "medium", "high"))
        self.assertEqual(
            domain.DOCUMENT_TYPES,
            ("immunization", "medical_form", "consent", "other"),
        )
        self.assertEqual(
            domain.MEAL_QUALITIES, ("none", "little", "half", "most", "all", "")
        )
        self.assertEqual(domain.MOODS, ("happy", "calm", "tired", "upset", ""))


class MoneyTests(unittest.TestCase):
    def test_parse_valid(self):
        cases = {
            "0": 0,
            "0.00": 0,
            "0.01": 1,
            "0.1": 10,
            "12": 1200,
            "12.3": 1230,
            "12.34": 1234,
            "0007.05": 705,
            " 12.34 ": 1234,
            "9999999999.99": 999999999999,
            "10000000000.00": MAX_CENTS,
        }
        for text, cents in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_money_to_cents(text), cents)

    def test_parse_negative(self):
        self.assertEqual(parse_money_to_cents("-1.23", allow_negative=True), -123)
        self.assertEqual(parse_money_to_cents("-0.00", allow_negative=True), 0)
        with self.assertRaises(ValidationError):
            parse_money_to_cents("-1.23")
        with self.assertRaises(ValidationError):
            parse_money_to_cents("-0.01")

    def test_parse_rejects_bad_types(self):
        for value in (12, 12.34, 0, True, False, None, b"12.00", ["12"]):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    parse_money_to_cents(value)

    def test_parse_rejects_bad_shapes(self):
        bad = [
            "",
            " ",
            "abc",
            "12.345",
            "1,000.00",
            "1 000",
            "1e3",
            "1E3",
            "+12.00",
            ".5",
            "5.",
            "-",
            "--5",
            "12..34",
            "$12.00",
            "12.34.5",
            "1_000",
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(ValidationError):
                    parse_money_to_cents(text, allow_negative=True)

    def test_parse_cap(self):
        with self.assertRaises(ValidationError):
            parse_money_to_cents("10000000000.01")
        with self.assertRaises(ValidationError):
            parse_money_to_cents("-10000000000.01", allow_negative=True)

    def test_format_cents(self):
        cases = {
            0: "0.00",
            1: "0.01",
            10: "0.10",
            99: "0.99",
            100: "1.00",
            1234: "12.34",
            -1: "-0.01",
            -123: "-1.23",
            MAX_CENTS: "10000000000.00",
        }
        for cents, text in cases.items():
            with self.subTest(cents=cents):
                self.assertEqual(format_cents(cents), text)

    def test_format_rejects_non_int(self):
        for value in (True, False, 12.0, "1234", None):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    format_cents(value)

    def test_money_round_trip(self):
        for cents in (0, 5, 50, 123456, -98765):
            self.assertEqual(
                parse_money_to_cents(format_cents(cents), allow_negative=True),
                cents,
            )

    def test_percent_of_cents(self):
        self.assertEqual(percent_of_cents(10000, 0), 0)
        self.assertEqual(percent_of_cents(10000, 10000), 10000)
        self.assertEqual(percent_of_cents(10000, 825), 825)
        self.assertEqual(percent_of_cents(0, 5000), 0)
        # Round half up: 0.5 cent rounds to 1, 1.5 cents round to 2.
        self.assertEqual(percent_of_cents(1, 5000), 1)
        self.assertEqual(percent_of_cents(3, 5000), 2)
        self.assertEqual(percent_of_cents(1, 4999), 0)
        self.assertEqual(percent_of_cents(999, 1000), 100)

    def test_percent_rejects(self):
        for cents, bp in ((-1, 100), (100, -1), (100, 10001), (True, 100),
                          (100, True), (10.0, 100), (100, 10.0)):
            with self.subTest(cents=cents, bp=bp):
                with self.assertRaises(ValidationError):
                    percent_of_cents(cents, bp)


class DateTimeTests(unittest.TestCase):
    def test_validate_date_valid(self):
        self.assertEqual(validate_date("2026-02-28"), "2026-02-28")
        self.assertEqual(validate_date("2024-02-29"), "2024-02-29")  # leap year
        self.assertEqual(validate_date("2000-01-01"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31"), "2100-12-31")

    def test_validate_date_rejects(self):
        bad = [
            "2026-2-28",
            "2026/02/28",
            "28-02-2026",
            "2026-02-30",
            "2023-02-29",  # not a leap year
            "2026-13-01",
            "2026-00-10",
            "2026-01-00",
            "1999-12-31",
            "2101-01-01",
            "",
            "2026-01-01T00:00:00",
            None,
            20260101,
            True,
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_date(value)

    def test_validate_date_field_in_message(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_date("nope", field="date_of_birth")
        self.assertIn("date_of_birth", str(ctx.exception))

    def test_validate_period(self):
        self.assertEqual(validate_period("2026-01"), "2026-01")
        self.assertEqual(validate_period("2026-12"), "2026-12")
        for value in ("2026-00", "2026-13", "2026-1", "26-01", "2026/01",
                      "1999-12", "2101-01", "", None, 202601):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_period(value)

    def test_validate_time(self):
        self.assertEqual(validate_time("00:00"), "00:00")
        self.assertEqual(validate_time("23:59"), "23:59")
        self.assertEqual(validate_time("17:00"), "17:00")
        for value in ("24:00", "23:60", "7:00", "07:0", "07:00:00",
                      "07-00", "", None, 700):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_time(value)

    def test_validate_time_allow_empty(self):
        self.assertEqual(validate_time("", allow_empty=True), "")
        self.assertEqual(validate_time("08:30", allow_empty=True), "08:30")
        with self.assertRaises(ValidationError):
            validate_time("", allow_empty=False)
        with self.assertRaises(ValidationError):
            validate_time("25:00", allow_empty=True)

    def test_time_to_minutes_and_between(self):
        self.assertEqual(time_to_minutes("00:00"), 0)
        self.assertEqual(time_to_minutes("01:30"), 90)
        self.assertEqual(time_to_minutes("23:59"), 1439)
        self.assertEqual(minutes_between("08:00", "09:15"), 75)
        self.assertEqual(minutes_between("09:15", "08:00"), -75)
        self.assertEqual(minutes_between("08:00", "08:00"), 0)
        with self.assertRaises(ValidationError):
            time_to_minutes("")
        with self.assertRaises(ValidationError):
            minutes_between("08:00", "bad")

    def test_days_between_and_add_days(self):
        self.assertEqual(days_between("2026-01-01", "2026-01-31"), 30)
        self.assertEqual(days_between("2026-01-31", "2026-01-01"), -30)
        self.assertEqual(days_between("2026-01-01", "2026-01-01"), 0)
        self.assertEqual(add_days("2026-01-31", 1), "2026-02-01")
        self.assertEqual(add_days("2026-03-01", -1), "2026-02-28")
        self.assertEqual(add_days("2024-02-28", 1), "2024-02-29")
        self.assertEqual(add_days("2026-06-15", 0), "2026-06-15")
        with self.assertRaises(ValidationError):
            add_days("2026-06-15", True)
        with self.assertRaises(ValidationError):
            add_days("2026-06-15", 1.5)
        with self.assertRaises(ValidationError):
            add_days("2100-12-31", 1)
        with self.assertRaises(ValidationError):
            days_between("bad", "2026-01-01")

    def test_today_iso(self):
        self.assertEqual(today_iso(), date.today().isoformat())
        self.assertEqual(validate_date(today_iso()), today_iso())

    def test_age_months(self):
        self.assertEqual(age_months("2023-01-15", "2023-01-15"), 0)
        self.assertEqual(age_months("2023-01-15", "2023-02-14"), 0)
        self.assertEqual(age_months("2023-01-15", "2023-02-15"), 1)
        self.assertEqual(age_months("2023-01-15", "2024-01-14"), 11)
        self.assertEqual(age_months("2023-01-15", "2024-01-15"), 12)
        self.assertEqual(age_months("2020-06-30", "2026-06-29"), 71)
        self.assertEqual(age_months("2020-06-30", "2026-06-30"), 72)
        with self.assertRaises(ValidationError):
            age_months("2023-01-15", "2023-01-14")
        with self.assertRaises(ValidationError):
            age_months("bad", "2026-01-01")

    def test_period_bounds(self):
        self.assertEqual(period_bounds("2026-01"), ("2026-01-01", "2026-01-31"))
        self.assertEqual(period_bounds("2026-02"), ("2026-02-01", "2026-02-28"))
        self.assertEqual(period_bounds("2024-02"), ("2024-02-01", "2024-02-29"))
        self.assertEqual(period_bounds("2026-04"), ("2026-04-01", "2026-04-30"))
        self.assertEqual(period_bounds("2026-12"), ("2026-12-01", "2026-12-31"))
        with self.assertRaises(ValidationError):
            period_bounds("2026-13")

    def test_expiry_state(self):
        on = "2026-06-15"
        self.assertEqual(expiry_state("", on), "ok")
        self.assertEqual(expiry_state("2026-06-14", on), "expired")
        self.assertEqual(expiry_state("2026-06-15", on), "expiring")
        self.assertEqual(expiry_state("2026-07-15", on), "expiring")  # +30 days
        self.assertEqual(expiry_state("2026-07-16", on), "ok")
        self.assertEqual(expiry_state("2026-06-20", on, warn_days=0), "ok")
        self.assertEqual(expiry_state("2026-06-15", on, warn_days=0), "expiring")
        self.assertEqual(expiry_state("2027-06-15", on, warn_days=365), "expiring")
        with self.assertRaises(ValidationError):
            expiry_state("2026-06-15", on, warn_days=-1)
        with self.assertRaises(ValidationError):
            expiry_state("bad", on)
        with self.assertRaises(ValidationError):
            expiry_state("2026-06-15", "bad")


class TextAndScalarTests(unittest.TestCase):
    def test_validate_text(self):
        self.assertEqual(validate_text("  Sunny Room  ", "name"), "Sunny Room")
        self.assertEqual(validate_text("", "notes", required=False), "")
        self.assertEqual(validate_text("   ", "notes", required=False), "")
        self.assertEqual(validate_text("x" * 200, "name"), "x" * 200)
        with self.assertRaises(ValidationError):
            validate_text("", "name")
        with self.assertRaises(ValidationError):
            validate_text("   ", "name")
        with self.assertRaises(ValidationError):
            validate_text("x" * 201, "name")
        self.assertEqual(
            validate_text("x" * 201, "notes", max_len=500), "x" * 201
        )
        for value in (None, 42, True, ["x"]):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_text(value, "name", required=False)

    def test_validate_text_rejects_control_characters(self):
        for value in ("a\tb", "a\nb", "a\rb", "a\x00b", "a\x7fb", "\t"):
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValidationError):
                    validate_text(value, "notes", required=False)

    def test_validate_email(self):
        self.assertEqual(validate_email(""), "")
        self.assertEqual(validate_email("  "), "")
        self.assertEqual(
            validate_email(" guardian@example.com "), "guardian@example.com"
        )
        self.assertEqual(validate_email("a.b+tag@sub.example.co"), "a.b+tag@sub.example.co")
        bad = [
            "plain",
            "a@b",
            "a@@example.com",
            "a b@example.com",
            "@example.com",
            "a@",
            "a@.example.com",
            "a@example.com.",
            ".a@example.com",
            "a.@example.com",
            "a..b@example.com",
            None,
            42,
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_email(value)

    def test_validate_int(self):
        self.assertEqual(validate_int(5, "capacity", minimum=1, maximum=10), 5)
        self.assertEqual(validate_int("5", "capacity", minimum=1, maximum=10), 5)
        self.assertEqual(validate_int(" 05 ", "capacity", minimum=1, maximum=10), 5)
        self.assertEqual(validate_int(0, "priority", minimum=0, maximum=10), 0)
        self.assertEqual(validate_int(-3, "offset", minimum=-5, maximum=5), -3)
        self.assertEqual(validate_int("-3", "offset", minimum=-5, maximum=5), -3)
        bad = [
            (0, 1, 10),
            (11, 1, 10),
            ("-1", 0, 10),   # leading minus only when minimum < 0
            ("-0", 0, 10),
            ("+5", 0, 10),
            ("5.0", 0, 10),
            ("five", 0, 10),
            ("", 0, 10),
            (True, 0, 10),
            (False, 0, 10),
            (5.0, 0, 10),
            (None, 0, 10),
        ]
        for value, minimum, maximum in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_int(value, "field", minimum=minimum, maximum=maximum)

    def test_validate_bool(self):
        for value in (True, 1, "1", "true", "True", "TRUE", "yes", " Yes "):
            with self.subTest(value=value):
                self.assertEqual(validate_bool(value, "active"), 1)
        for value in (False, 0, "0", "false", "False", "no", " NO "):
            with self.subTest(value=value):
                self.assertEqual(validate_bool(value, "active"), 0)
        for value in (2, -1, 1.0, "y", "on", "", None):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_bool(value, "active")

    def test_validate_choice(self):
        self.assertEqual(
            validate_choice("enrolled", domain.CHILD_STATUSES, "status"),
            "enrolled",
        )
        self.assertEqual(validate_choice("", domain.MOODS, "mood"), "")
        self.assertEqual(
            validate_choice(" happy ", domain.MOODS, "mood"), "happy"
        )
        for value in ("Enrolled", "unknown", "", None, 1):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    validate_choice(value, domain.CHILD_STATUSES, "status")


EXPECTED_TABLES = {
    "settings", "groups", "staff", "group_staff", "guardians", "children",
    "child_guardians", "tuition_plans", "child_plans", "attendance",
    "charges", "payments", "waitlist", "incidents", "documents",
    "daily_notes",
}

EXPECTED_COLUMNS = {
    "settings": ["key", "value"],
    "groups": ["id", "name", "age_min_months", "age_max_months", "capacity",
               "ratio_children_per_staff", "active", "notes", "created_at"],
    "staff": ["id", "full_name", "role", "email", "phone",
              "certification_expiry", "active", "notes", "created_at"],
    "group_staff": ["id", "group_id", "staff_id", "start_date", "end_date",
                    "created_at"],
    "guardians": ["id", "full_name", "email", "phone", "notes", "created_at"],
    "children": ["id", "first_name", "last_name", "date_of_birth", "group_id",
                 "status", "enrollment_date", "allergies", "medical_notes",
                 "notes", "created_at"],
    "child_guardians": ["id", "child_id", "guardian_id", "relationship",
                        "is_primary", "can_pickup", "emergency_order",
                        "created_at"],
    "tuition_plans": ["id", "name", "monthly_cents", "registration_cents",
                      "sibling_discount_bp", "active", "notes", "created_at"],
    "child_plans": ["id", "child_id", "plan_id", "start_date", "end_date",
                    "created_at"],
    "attendance": ["id", "child_id", "attendance_date", "check_in",
                   "check_out", "picked_up_by_guardian_id", "status",
                   "notes", "created_at"],
    "charges": ["id", "child_id", "period", "kind", "description",
                "amount_cents", "discount_cents", "tax_cents", "total_cents",
                "paid_cents", "due_date", "status", "created_at"],
    "payments": ["id", "charge_id", "payment_date", "amount_cents", "method",
                 "reference", "voided", "notes", "created_at"],
    "waitlist": ["id", "child_id", "desired_group_id", "applied_date",
                 "priority", "status", "offer_expires", "notes", "created_at"],
    "incidents": ["id", "child_id", "incident_date", "incident_time",
                  "incident_type", "severity", "description", "action_taken",
                  "guardian_notified", "reported_by_staff_id", "created_at"],
    "documents": ["id", "child_id", "document_type", "title", "issued_date",
                  "expiry_date", "notes", "created_at"],
    "daily_notes": ["id", "child_id", "note_date", "nap_minutes",
                    "meal_quality", "mood", "note", "created_at"],
}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def insert_group(self, name="Sunny Room", **overrides):
        values = {
            "name": name,
            "age_min_months": 24,
            "age_max_months": 47,
            "capacity": 16,
        }
        values.update(overrides)
        cursor = self.store.execute(
            'INSERT INTO "groups" (name, age_min_months, age_max_months, '
            "capacity) VALUES (?, ?, ?, ?)",
            (values["name"], values["age_min_months"],
             values["age_max_months"], values["capacity"]),
        )
        return cursor.lastrowid

    def insert_child(self, first_name="Maya"):
        cursor = self.store.execute(
            "INSERT INTO children (first_name, last_name, date_of_birth) "
            "VALUES (?, ?, ?)",
            (first_name, "Example", "2023-03-10"),
        )
        return cursor.lastrowid

    def test_schema_version_and_tables(self):
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertEqual(Store.SCHEMA_VERSION, 1)
        rows = self.store.all(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
        self.assertEqual({row["name"] for row in rows}, EXPECTED_TABLES)
        version = self.store.one("PRAGMA user_version")
        self.assertEqual(list(version.values())[0], 1)

    def test_column_order(self):
        for table, expected in EXPECTED_COLUMNS.items():
            with self.subTest(table=table):
                rows = self.store.all(f'PRAGMA table_info("{table}")')
                self.assertEqual([row["name"] for row in rows], expected)

    def test_seeded_settings(self):
        rows = self.store.all("SELECT key, value FROM settings ORDER BY key")
        settings = {row["key"]: row["value"] for row in rows}
        self.assertEqual(
            settings,
            {
                "center_name": "My Childcare Center",
                "currency": "USD",
                "tax_bp": "0",
                "closing_time": "17:00",
                "late_grace_minutes": "10",
                "late_fee_per_15min_cents": "500",
                "document_warn_days": "30",
            },
        )

    def test_defaults(self):
        group_id = self.insert_group()
        group = self.store.one('SELECT * FROM "groups" WHERE id = ?', (group_id,))
        self.assertEqual(group["ratio_children_per_staff"], 8)
        self.assertEqual(group["active"], 1)
        self.assertEqual(group["notes"], "")
        self.assertTrue(group["created_at"])

        child_id = self.insert_child()
        child = self.store.one("SELECT * FROM children WHERE id = ?", (child_id,))
        self.assertEqual(child["status"], "waitlist")
        self.assertIsNone(child["group_id"])
        self.assertEqual(child["enrollment_date"], "")

        cursor = self.store.execute(
            "INSERT INTO staff (full_name) VALUES (?)", ("Robin Example",)
        )
        staff = self.store.one(
            "SELECT * FROM staff WHERE id = ?", (cursor.lastrowid,)
        )
        self.assertEqual(staff["role"], "assistant")
        self.assertEqual(staff["active"], 1)
        self.assertEqual(staff["certification_expiry"], "")

    def test_one_and_all_return_dicts(self):
        self.insert_group("Room A")
        self.insert_group("Room B")
        rows = self.store.all('SELECT id, name FROM "groups" ORDER BY id')
        self.assertEqual([row["name"] for row in rows], ["Room A", "Room B"])
        self.assertIsInstance(rows[0], dict)
        self.assertIsNone(
            self.store.one('SELECT * FROM "groups" WHERE id = ?', (9999,))
        )
        self.assertEqual(
            self.store.all('SELECT * FROM "groups" WHERE id = ?', (9999,)), []
        )

    def test_group_name_unique_case_insensitive(self):
        self.insert_group("Sunny Room")
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_group("sunny room")

    def test_plan_name_unique_case_insensitive(self):
        self.store.execute(
            "INSERT INTO tuition_plans (name, monthly_cents) VALUES (?, ?)",
            ("Full Time", 90000),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO tuition_plans (name, monthly_cents) VALUES (?, ?)",
                ("full time", 80000),
            )

    def test_check_constraints(self):
        bad_statements = [
            # age_max below age_min
            ('INSERT INTO "groups" (name, age_min_months, age_max_months, '
             "capacity) VALUES ('X', 40, 30, 10)", ()),
            # capacity must be positive
            ('INSERT INTO "groups" (name, age_min_months, age_max_months, '
             "capacity) VALUES ('X', 1, 30, 0)", ()),
            # ratio must be positive
            ('INSERT INTO "groups" (name, age_min_months, age_max_months, '
             "capacity, ratio_children_per_staff) VALUES ('X', 1, 30, 10, 0)",
             ()),
            # active must be 0/1
            ('INSERT INTO "groups" (name, age_min_months, age_max_months, '
             "capacity, active) VALUES ('X', 1, 30, 10, 2)", ()),
            # unknown staff role
            ("INSERT INTO staff (full_name, role) VALUES ('X', 'boss')", ()),
            # unknown child status
            ("INSERT INTO children (first_name, status) VALUES ('X', 'lost')",
             ()),
            # sibling discount above 10000 bp
            ("INSERT INTO tuition_plans (name, monthly_cents, "
             "sibling_discount_bp) VALUES ('X', 100, 10001)", ()),
            # negative monthly cents
            ("INSERT INTO tuition_plans (name, monthly_cents) VALUES ('X', -1)",
             ()),
            # assignment end before start
            ("INSERT INTO group_staff (group_id, staff_id, start_date, "
             "end_date) VALUES (1, 1, '2026-02-01', '2026-01-01')", ()),
        ]
        for sql, params in bad_statements:
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.store.execute(sql, params)

    def test_foreign_keys_enforced(self):
        enabled = self.store.one("PRAGMA foreign_keys")
        self.assertEqual(list(enabled.values())[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO children (first_name, group_id) VALUES (?, ?)",
                ("Maya", 9999),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO attendance (child_id, attendance_date) "
                "VALUES (?, ?)",
                (9999, "2026-06-15"),
            )

    def test_unique_constraints(self):
        child_id = self.insert_child()
        guardian_id = self.store.execute(
            "INSERT INTO guardians (full_name) VALUES (?)", ("Sam Example",)
        ).lastrowid
        self.store.execute(
            "INSERT INTO child_guardians (child_id, guardian_id) VALUES (?, ?)",
            (child_id, guardian_id),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO child_guardians (child_id, guardian_id) "
                "VALUES (?, ?)",
                (child_id, guardian_id),
            )
        self.store.execute(
            "INSERT INTO attendance (child_id, attendance_date) VALUES (?, ?)",
            (child_id, "2026-06-15"),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO attendance (child_id, attendance_date) "
                "VALUES (?, ?)",
                (child_id, "2026-06-15"),
            )
        self.store.execute(
            "INSERT INTO daily_notes (child_id, note_date) VALUES (?, ?)",
            (child_id, "2026-06-15"),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO daily_notes (child_id, note_date) VALUES (?, ?)",
                (child_id, "2026-06-15"),
            )

    def test_tuition_partial_unique_index(self):
        child_id = self.insert_child()
        insert = (
            "INSERT INTO charges (child_id, period, kind, amount_cents, "
            "total_cents, due_date, status) VALUES (?, ?, ?, ?, ?, ?, ?)"
        )
        self.store.execute(
            insert, (child_id, "2026-06", "tuition", 90000, 90000,
                     "2026-06-05", "open")
        )
        # A second live tuition charge for the same child+period conflicts.
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                insert, (child_id, "2026-06", "tuition", 90000, 90000,
                         "2026-06-05", "paid")
            )
        # Other kinds, other periods, and empty periods are unaffected.
        self.store.execute(
            insert, (child_id, "2026-06", "meal", 1000, 1000,
                     "2026-06-05", "open")
        )
        self.store.execute(
            insert, (child_id, "2026-07", "tuition", 90000, 90000,
                     "2026-07-05", "open")
        )
        self.store.execute(
            insert, (child_id, "", "tuition", 1000, 1000,
                     "2026-06-05", "open")
        )
        self.store.execute(
            insert, (child_id, "", "tuition", 1000, 1000,
                     "2026-06-05", "open")
        )
        # Voiding the live tuition charge frees the slot for re-issue.
        self.store.execute(
            "UPDATE charges SET status = 'voided' "
            "WHERE child_id = ? AND period = '2026-06' AND kind = 'tuition'",
            (child_id,),
        )
        self.store.execute(
            insert, (child_id, "2026-06", "tuition", 90000, 90000,
                     "2026-06-05", "open")
        )

    def test_charge_paid_not_above_total(self):
        child_id = self.insert_child()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO charges (child_id, amount_cents, total_cents, "
                "paid_cents) VALUES (?, ?, ?, ?)",
                (child_id, 1000, 1000, 1001),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO payments (charge_id, amount_cents) VALUES (?, ?)",
                (1, 0),
            )

    def test_transaction_commit(self):
        with self.store.transaction() as store:
            self.assertIs(store, self.store)
            self.insert_group("Committed Room")
        rows = self.store.all('SELECT name FROM "groups"')
        self.assertEqual([row["name"] for row in rows], ["Committed Room"])

    def test_transaction_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.insert_group("Rolled Back Room")
                raise RuntimeError("boom")
        self.assertEqual(self.store.all('SELECT * FROM "groups"'), [])
        # The store stays usable after a rollback.
        self.insert_group("After Rollback")
        self.assertEqual(len(self.store.all('SELECT * FROM "groups"')), 1)

    def test_nested_transaction_inner_rollback_only(self):
        with self.store.transaction():
            self.insert_group("Outer Room")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.insert_group("Inner Room")
                    raise RuntimeError("inner boom")
            # Outer block continues and commits its own work.
            self.insert_group("Outer Room Two")
        names = [row["name"] for row in self.store.all(
            'SELECT name FROM "groups" ORDER BY id')]
        self.assertEqual(names, ["Outer Room", "Outer Room Two"])

    def test_nested_transaction_outer_rollback_discards_inner(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.insert_group("Inner Room")
                raise RuntimeError("outer boom")
        self.assertEqual(self.store.all('SELECT * FROM "groups"'), [])

    def test_lock_is_reentrant(self):
        with self.store.lock:
            with self.store.lock:
                self.insert_group("Locked Room")
        self.assertEqual(len(self.store.all('SELECT * FROM "groups"')), 1)

    def test_context_manager_and_close_idempotent(self):
        with Store(":memory:") as store:
            store.execute(
                'INSERT INTO "groups" (name, age_min_months, age_max_months, '
                "capacity) VALUES ('Room', 1, 30, 10)"
            )
            self.assertEqual(len(store.all('SELECT * FROM "groups"')), 1)
        store.close()  # second close is a no-op
        with self.assertRaises(ChildcareDeskError):
            store.all('SELECT * FROM "groups"')
        with self.assertRaises(ChildcareDeskError):
            with store.transaction():
                pass

    def test_invalid_path(self):
        for path in (None, "", "   "):
            with self.subTest(path=path):
                with self.assertRaises(ValidationError):
                    Store(path)


class FileStoreTests(unittest.TestCase):
    def test_file_db_wal_persistence_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "center.db")
            with Store(path) as store:
                mode = store.one("PRAGMA journal_mode")
                self.assertEqual(list(mode.values())[0].lower(), "wal")
                store.execute(
                    'INSERT INTO "groups" (name, age_min_months, '
                    "age_max_months, capacity) VALUES ('Room', 1, 30, 10)"
                )
                store.execute(
                    "UPDATE settings SET value = 'Sunny Days' "
                    "WHERE key = 'center_name'"
                )
            self.assertTrue(os.path.exists(path))
            # Reopening preserves data and does not reset seeded settings.
            with Store(path) as reopened:
                self.assertEqual(
                    len(reopened.all('SELECT * FROM "groups"')), 1
                )
                row = reopened.one(
                    "SELECT value FROM settings WHERE key = 'center_name'"
                )
                self.assertEqual(row["value"], "Sunny Days")
                count = reopened.one("SELECT COUNT(*) AS n FROM settings")
                self.assertEqual(count["n"], 7)


if __name__ == "__main__":
    unittest.main()
