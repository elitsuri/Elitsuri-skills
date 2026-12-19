"""Tests for the core layer: errors, domain helpers, and the store."""

import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, time
from decimal import Decimal

from cleaningdesk import domain
from cleaningdesk.domain import (
    format_money,
    minutes_to_time,
    optional_text,
    overlaps,
    parse_date,
    parse_money,
    parse_time,
    require_int,
    require_text,
    time_to_minutes,
    validate_email,
    validate_phone,
    vat_cents,
)
from cleaningdesk.errors import (
    AuthError,
    CleaningDeskError,
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from cleaningdesk.store import TABLES, Store, now_iso


class ErrorHierarchyTests(unittest.TestCase):
    def test_subclasses(self):
        for cls in (ValidationError, NotFoundError, ConflictError,
                    StateError, AuthError):
            self.assertTrue(issubclass(cls, CleaningDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_catchable_as_base(self):
        with self.assertRaises(CleaningDeskError):
            raise ValidationError("bad input")


class ParseMoneyTests(unittest.TestCase):
    def test_int_means_whole_units(self):
        self.assertEqual(parse_money(0), 0)
        self.assertEqual(parse_money(12), 1200)
        self.assertEqual(parse_money(123456), 12345600)

    def test_strings(self):
        self.assertEqual(parse_money("12"), 1200)
        self.assertEqual(parse_money("12.3"), 1230)
        self.assertEqual(parse_money("12.34"), 1234)
        self.assertEqual(parse_money("0.05"), 5)
        self.assertEqual(parse_money("0"), 0)
        self.assertEqual(parse_money("  12.34  "), 1234)
        self.assertEqual(parse_money("007.50"), 750)

    def test_floats_via_decimal_str(self):
        self.assertEqual(parse_money(12.34), 1234)
        self.assertEqual(parse_money(0.1), 10)
        self.assertEqual(parse_money(12.0), 1200)
        self.assertEqual(parse_money(19.99), 1999)

    def test_decimal_input(self):
        self.assertEqual(parse_money(Decimal("3.21")), 321)
        self.assertEqual(parse_money(Decimal("3")), 300)

    def test_rejects_bool(self):
        for bad in (True, False):
            with self.assertRaises(ValidationError):
                parse_money(bad)

    def test_rejects_negatives(self):
        for bad in (-1, -0.01, "-5", "-0.01", Decimal("-1")):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_money(bad)

    def test_rejects_more_than_two_decimals(self):
        for bad in ("12.345", "12.340", "0.001", 1.005, Decimal("1.005")):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_money(bad)

    def test_rejects_separators_and_scientific(self):
        for bad in ("1,000", "1,000.00", "1e3", "1E3", "1.2e2", "1_000",
                    "1 000", "1.000,00"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_money(bad)

    def test_rejects_empty_and_non_numeric(self):
        for bad in ("", "   ", "abc", "12a", "a12", ".5", "12.", "+12",
                    "$12", "12$", "1.2.3", None, [], {}, object()):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_money(bad)

    def test_rejects_non_finite_floats(self):
        for bad in (float("inf"), float("-inf"), float("nan")):
            with self.assertRaises(ValidationError):
                parse_money(bad)


class FormatMoneyTests(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(format_money(1234), "12.34")
        self.assertEqual(format_money(5), "0.05")
        self.assertEqual(format_money(0), "0.00")
        self.assertEqual(format_money(100), "1.00")
        self.assertEqual(format_money(123456789), "1234567.89")

    def test_negative_keeps_sign(self):
        self.assertEqual(format_money(-123), "-1.23")
        self.assertEqual(format_money(-5), "-0.05")

    def test_round_trip(self):
        for cents in (0, 1, 99, 100, 101, 999999):
            self.assertEqual(parse_money(format_money(cents)), cents)

    def test_rejects_non_int(self):
        for bad in (12.34, "1234", True, None, Decimal("1.00")):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                format_money(bad)


class DateTimeTests(unittest.TestCase):
    def test_parse_date_strings(self):
        self.assertEqual(parse_date("2026-12-19"), "2026-12-19")
        self.assertEqual(parse_date("2024-02-29"), "2024-02-29")  # leap year
        self.assertEqual(parse_date(" 2026-01-01 "), "2026-01-01")

    def test_parse_date_objects(self):
        self.assertEqual(parse_date(date(2026, 12, 19)), "2026-12-19")
        self.assertEqual(
            parse_date(datetime(2026, 12, 19, 23, 59)), "2026-12-19")

    def test_parse_date_rejects(self):
        for bad in ("2023-02-29", "2026-13-01", "2026-00-10", "2026-04-31",
                    "19-12-2026", "2026/12/19", "2026-2-3", "20261219",
                    "", "today", None, 20261219, 2026.1219):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_date(bad)

    def test_parse_time(self):
        self.assertEqual(parse_time("00:00"), "00:00")
        self.assertEqual(parse_time("23:59"), "23:59")
        self.assertEqual(parse_time(" 09:30 "), "09:30")
        self.assertEqual(parse_time(time(9, 5)), "09:05")

    def test_parse_time_rejects(self):
        for bad in ("24:00", "24:01", "23:60", "9:30", "09:5", "09:30:00",
                    "0930", "", "noon", None, 930, time(9, 30, 15)):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_time(bad)

    def test_time_to_minutes(self):
        self.assertEqual(time_to_minutes("00:00"), 0)
        self.assertEqual(time_to_minutes("01:30"), 90)
        self.assertEqual(time_to_minutes("23:59"), 1439)
        self.assertEqual(time_to_minutes("24:00"), 1440)  # end time
        for bad in ("24:01", "25:00", "12:60", ""):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                time_to_minutes(bad)

    def test_minutes_to_time(self):
        self.assertEqual(minutes_to_time(0), "00:00")
        self.assertEqual(minutes_to_time(90), "01:30")
        self.assertEqual(minutes_to_time(1439), "23:59")
        self.assertEqual(minutes_to_time(1440), "24:00")
        for bad in (-1, 1441, 10000, "90", 90.5, True, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                minutes_to_time(bad)

    def test_minutes_round_trip(self):
        for minutes in range(0, 1441, 37):
            self.assertEqual(time_to_minutes(minutes_to_time(minutes)), minutes)


class TextValidationTests(unittest.TestCase):
    def test_require_text_strips(self):
        self.assertEqual(require_text("  hello  ", "name"), "hello")
        self.assertEqual(require_text("x" * 500, "name"), "x" * 500)

    def test_require_text_rejects(self):
        for bad in ("", "   ", None, 42, ["x"]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                require_text(bad, "name")
        with self.assertRaises(ValidationError) as ctx:
            require_text("x" * 501, "name")
        self.assertIn("name", str(ctx.exception))
        with self.assertRaises(ValidationError):
            require_text("abcd", "code", max_len=3)

    def test_optional_text(self):
        self.assertEqual(optional_text(None), "")
        self.assertEqual(optional_text(""), "")
        self.assertEqual(optional_text("  note "), "note")
        with self.assertRaises(ValidationError):
            optional_text(42)
        with self.assertRaises(ValidationError):
            optional_text("x" * 1001)

    def test_validate_email(self):
        self.assertEqual(validate_email(""), "")
        self.assertEqual(validate_email(None), "")
        self.assertEqual(validate_email("  a@b.co "), "a@b.co")
        self.assertEqual(
            validate_email("First.Last+tag@sub.example.com"),
            "First.Last+tag@sub.example.com")

    def test_validate_email_rejects(self):
        for bad in ("plain", "a@b", "a@b.c", "a@@b.com", "a b@c.com",
                    "@b.com", "a@", "a@.com", "a@b..com", ".a@b.com",
                    "a.@b.com", "a@b-.com", "a@-b.com", 42):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_email(bad)

    def test_validate_phone(self):
        self.assertEqual(validate_phone(""), "")
        self.assertEqual(validate_phone(None), "")
        self.assertEqual(validate_phone("12345"), "12345")
        self.assertEqual(validate_phone("+972-50-123-4567"), "+972-50-123-4567")
        self.assertEqual(validate_phone("(02) 123 4567"), "(02) 123 4567")

    def test_validate_phone_rejects(self):
        for bad in ("1234", "1" * 31, "call-me", "050-abc-4567",
                    "++972501234567", "972+501234567", "+-- ()", 501234567):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_phone(bad)


class RequireIntTests(unittest.TestCase):
    def test_accepts(self):
        self.assertEqual(require_int(42, "n"), 42)
        self.assertEqual(require_int(-7, "n"), -7)
        self.assertEqual(require_int(3.0, "n"), 3)
        self.assertEqual(require_int("42", "n"), 42)
        self.assertEqual(require_int(" -7 ", "n"), -7)
        self.assertEqual(require_int(Decimal("5"), "n"), 5)

    def test_rejects(self):
        for bad in (True, False, 3.5, "3.0", "1e3", "", "  ", "4a",
                    None, float("inf"), float("nan"), Decimal("1.5")):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                require_int(bad, "n")

    def test_bounds(self):
        self.assertEqual(require_int(5, "n", minimum=5, maximum=5), 5)
        with self.assertRaises(ValidationError):
            require_int(4, "n", minimum=5)
        with self.assertRaises(ValidationError):
            require_int(6, "n", maximum=5)


class OverlapAndVatTests(unittest.TestCase):
    def test_overlaps(self):
        self.assertTrue(overlaps(540, 60, 570, 60))    # partial
        self.assertTrue(overlaps(540, 120, 570, 30))   # contained
        self.assertTrue(overlaps(570, 30, 540, 120))   # containing
        self.assertTrue(overlaps(540, 60, 540, 60))    # identical
        self.assertTrue(overlaps(540, 60, 599, 60))    # one minute

    def test_half_open_adjacency(self):
        self.assertFalse(overlaps(540, 60, 600, 60))   # ends == starts
        self.assertFalse(overlaps(600, 60, 540, 60))
        self.assertFalse(overlaps(540, 60, 660, 60))   # disjoint

    def test_zero_duration_never_overlaps(self):
        self.assertFalse(overlaps(570, 0, 540, 120))
        self.assertFalse(overlaps(540, 120, 570, 0))
        self.assertFalse(overlaps(540, 0, 540, 0))

    def test_overlaps_rejects_bad_input(self):
        for args in ((-1, 60, 0, 60), (0, -60, 0, 60), (0, 60, 1441, 60),
                     (0, 1441, 0, 60), (True, 60, 0, 60), (0.5, 60, 0, 60)):
            with self.assertRaises(ValidationError, msg=repr(args)):
                overlaps(*args)

    def test_vat_rounding_half_up(self):
        self.assertEqual(vat_cents(10000, 1800), 1800)   # 100.00 at 18%
        self.assertEqual(vat_cents(0, 1800), 0)
        self.assertEqual(vat_cents(10000, 0), 0)
        # 2.50 net at 18% = 0.45 exactly.
        self.assertEqual(vat_cents(250, 1800), 45)
        # Half-cent cases round up: 0.25 * 18% = 0.045 -> 0.05.
        self.assertEqual(vat_cents(25, 1800), 5)
        # Just below half rounds down: 0.24 * 18% = 0.0432 -> 0.04.
        self.assertEqual(vat_cents(24, 1800), 4)
        # 1 cent at 50% = 0.5 cent -> 1.
        self.assertEqual(vat_cents(1, 5000), 1)
        self.assertEqual(vat_cents(999, 1800), 180)  # 179.82 -> 180

    def test_vat_rejects(self):
        for args in ((-1, 1800), (100, -1), (100, 10001), (10.5, 1800),
                     (100, True)):
            with self.assertRaises(ValidationError, msg=repr(args)):
                vat_cents(*args)

    def test_constants(self):
        self.assertEqual(domain.JOB_STATUSES,
                         ("scheduled", "in_progress", "completed",
                          "cancelled", "no_access"))
        self.assertEqual(domain.CHARGE_STATUSES,
                         ("open", "partial", "paid", "void"))
        self.assertEqual(domain.PAYMENT_METHODS,
                         ("cash", "card", "transfer", "check", "other"))
        self.assertEqual(domain.ISSUE_SEVERITIES, ("low", "medium", "high"))
        self.assertEqual(domain.ISSUE_STATUSES, ("open", "resolved"))
        self.assertEqual(domain.DEFAULT_TAX_RATE_BP, 1800)


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def make_client(self, name="Demo Client"):
        return self.store.insert("clients", {"name": name})

    def make_site(self, client_id=None):
        if client_id is None:
            client_id = self.make_client()
        return self.store.insert(
            "sites", {"client_id": client_id, "name": "Demo Site"})


class StoreSchemaTests(StoreTestCase):
    def test_tables_match_schema(self):
        for table, columns in TABLES.items():
            rows = self.store.all(f"PRAGMA table_info({table})")
            self.assertEqual([r["name"] for r in rows], columns, table)

    def test_expected_tables_present(self):
        self.assertEqual(
            list(TABLES),
            ["settings", "clients", "sites", "cleaners", "plans", "jobs",
             "job_checklist", "supplies", "supply_movements", "inspections",
             "charges", "payments", "issues"])

    def test_foreign_keys_enabled(self):
        row = self.store.one("PRAGMA foreign_keys")
        self.assertEqual(list(row.values())[0], 1)

    def test_settings_seeded(self):
        self.assertEqual(self.store.get_setting("tax_rate_bp"), "1800")
        self.assertEqual(self.store.get_setting("currency"), "ILS")
        self.assertEqual(self.store.get_setting("company_name"),
                         "CleaningDesk Demo Co")
        self.assertEqual(self.store.get_setting("payment_terms_days"), "30")
        self.assertIsNone(self.store.get_setting("nope"))
        self.assertEqual(self.store.get_setting("nope", "fallback"), "fallback")

    def test_settings_not_reseeded_over_user_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "app.db")
            with Store(path) as store:
                store.set_setting("currency", "USD")
            with Store(path) as store:  # reopen: parent dir + WAL file
                self.assertEqual(store.get_setting("currency"), "USD")
                mode = store.one("PRAGMA journal_mode")
                self.assertEqual(list(mode.values())[0], "wal")

    def test_set_setting_upsert_and_types(self):
        self.store.set_setting("tax_rate_bp", 1700)
        self.assertEqual(self.store.get_setting("tax_rate_bp"), "1700")
        self.store.set_setting("custom", "value")
        self.store.set_setting("custom", "other")
        self.assertEqual(self.store.get_setting("custom"), "other")
        rows = self.store.all(
            "SELECT * FROM settings WHERE key = 'custom'")
        self.assertEqual(len(rows), 1)
        with self.assertRaises(ValidationError):
            self.store.set_setting("", "x")
        with self.assertRaises(ValidationError):
            self.store.set_setting("k", None)

    def test_now_iso_shape(self):
        stamp = now_iso()
        parsed = datetime.fromisoformat(stamp)
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(len(stamp), len("2026-12-19T17:00:00+00:00"))


class StoreCrudTests(StoreTestCase):
    def test_insert_fills_timestamps_and_defaults(self):
        client_id = self.make_client()
        row = self.store.one("SELECT * FROM clients WHERE id = ?", (client_id,))
        self.assertEqual(row["name"], "Demo Client")
        self.assertEqual(row["email"], "")
        self.assertEqual(row["active"], 1)
        self.assertTrue(row["created_at"])
        self.assertEqual(row["created_at"], row["updated_at"])

    def test_insert_keeps_explicit_id_and_timestamps(self):
        self.store.insert("clients", {
            "id": 77, "name": "Imported",
            "created_at": "2020-01-01T00:00:00+00:00",
            "updated_at": "2020-01-02T00:00:00+00:00",
        })
        row = self.store.one("SELECT * FROM clients WHERE id = 77")
        self.assertEqual(row["created_at"], "2020-01-01T00:00:00+00:00")
        self.assertEqual(row["updated_at"], "2020-01-02T00:00:00+00:00")

    def test_insert_whitelist(self):
        with self.assertRaises(ValidationError):
            self.store.insert("no_such_table", {"name": "x"})
        with self.assertRaises(ValidationError):
            self.store.insert("clients", {"name": "x", "password": "y"})
        with self.assertRaises(ValidationError):
            self.store.insert("clients", {})
        with self.assertRaises(ValidationError):
            self.store.insert("clients; DROP TABLE clients", {"name": "x"})
        # Nothing was written by the rejected inserts.
        self.assertEqual(self.store.all("SELECT * FROM clients"), [])

    def test_update_whitelist_and_updated_at(self):
        client_id = self.make_client()
        self.store.execute(
            "UPDATE clients SET updated_at = '2000-01-01T00:00:00+00:00' "
            "WHERE id = ?", (client_id,))
        self.store.update("clients", client_id, {"name": "Renamed"})
        row = self.store.one("SELECT * FROM clients WHERE id = ?", (client_id,))
        self.assertEqual(row["name"], "Renamed")
        self.assertNotEqual(row["updated_at"], "2000-01-01T00:00:00+00:00")

    def test_update_rejects(self):
        client_id = self.make_client()
        with self.assertRaises(ValidationError):
            self.store.update("clients", client_id, {"nope": 1})
        with self.assertRaises(ValidationError):
            self.store.update("clients", client_id, {"id": 99})
        with self.assertRaises(ValidationError):
            self.store.update("clients", client_id, {})
        with self.assertRaises(ValidationError):
            self.store.update("clients", "1", {"name": "x"})
        with self.assertRaises(NotFoundError):
            self.store.update("clients", 999999, {"name": "x"})

    def test_update_settings_by_key(self):
        self.store.update("settings", "currency", {"value": "EUR"})
        self.assertEqual(self.store.get_setting("currency"), "EUR")
        with self.assertRaises(NotFoundError):
            self.store.update("settings", "missing", {"value": "x"})

    def test_one_and_all(self):
        self.assertIsNone(self.store.one("SELECT * FROM clients"))
        self.make_client("A")
        self.make_client("B")
        names = [r["name"] for r in
                 self.store.all("SELECT name FROM clients ORDER BY id")]
        self.assertEqual(names, ["A", "B"])

    def test_close_is_idempotent_and_blocks_use(self):
        store = Store(":memory:")
        store.close()
        store.close()
        with self.assertRaises(StateError):
            store.all("SELECT 1")
        with self.assertRaises(StateError):
            with store.transaction():
                pass

    def test_context_manager(self):
        with Store(":memory:") as store:
            store.insert("clients", {"name": "Ctx"})
            self.assertEqual(len(store.all("SELECT * FROM clients")), 1)
        with self.assertRaises(StateError):
            store.all("SELECT 1")


class StoreConstraintTests(StoreTestCase):
    def test_foreign_key_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert(
                "sites", {"client_id": 999999, "name": "Orphan"})

    def test_foreign_key_delete_restricted(self):
        client_id = self.make_client()
        self.make_site(client_id)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute("DELETE FROM clients WHERE id = ?", (client_id,))

    def test_enum_checks(self):
        site_id = self.make_site()
        base = {"site_id": site_id, "scheduled_date": "2026-12-20",
                "start_time": "09:00", "duration_minutes": 60}
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("jobs", {**base, "status": "bogus"})
        client_id = self.store.one("SELECT client_id FROM sites")["client_id"]
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("charges", {
                "client_id": client_id, "description": "x",
                "status": "bogus",
                "issued_date": "2026-12-20", "due_date": "2027-01-19"})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("issues", {
                "site_id": site_id, "description": "x", "severity": "urgent"})

    def test_non_negative_and_range_checks(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("cleaners", {"name": "C", "hourly_rate_cents": -1})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("supplies", {"name": "Soap", "stock_qty": -1})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("clients", {"name": "X", "active": 2})
        site_id = self.make_site()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("plans", {
                "site_id": site_id, "name": "P", "frequency_days": 0,
                "start_date": "2026-12-20", "start_time": "09:00",
                "duration_minutes": 60})
        job_id = self.store.insert("jobs", {
            "site_id": site_id, "scheduled_date": "2026-12-20",
            "start_time": "09:00", "duration_minutes": 60})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("inspections", {
                "job_id": job_id, "inspector": "I", "score": 101})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("inspections", {
                "job_id": job_id, "inspector": "I", "score": -1})

    def test_date_and_time_format_checks(self):
        site_id = self.make_site()
        base = {"site_id": site_id, "duration_minutes": 60}
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("jobs", {**base, "scheduled_date": "20/12/2026",
                                       "start_time": "09:00"})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("jobs", {**base, "scheduled_date": "2026-12-20",
                                       "start_time": "25:00"})

    def test_supply_name_unique(self):
        self.store.insert("supplies", {"name": "Soap"})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("supplies", {"name": "Soap"})

    def test_plan_occurrence_partial_unique(self):
        site_id = self.make_site()
        plan_id = self.store.insert("plans", {
            "site_id": site_id, "name": "Weekly", "frequency_days": 7,
            "start_date": "2026-12-20", "start_time": "09:00",
            "duration_minutes": 60})
        job = {"plan_id": plan_id, "site_id": site_id,
               "scheduled_date": "2026-12-20", "start_time": "09:00",
               "duration_minutes": 60}
        self.store.insert("jobs", job)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("jobs", job)
        # Same date/time is fine for a different plan and for ad-hoc jobs.
        self.store.insert("jobs", {**job, "plan_id": None})
        self.store.insert("jobs", {**job, "plan_id": None})

    def test_one_non_void_charge_per_job(self):
        client_id = self.make_client()
        site_id = self.make_site(client_id)
        job_id = self.store.insert("jobs", {
            "site_id": site_id, "scheduled_date": "2026-12-20",
            "start_time": "09:00", "duration_minutes": 60,
            "status": "completed"})
        charge = {"client_id": client_id, "job_id": job_id,
                  "description": "Cleaning", "net_cents": 10000,
                  "total_cents": 11800,
                  "issued_date": "2026-12-20", "due_date": "2027-01-19"}
        first = self.store.insert("charges", charge)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("charges", charge)
        # Voiding the first charge frees the job for a new charge, and
        # job-less charges are unrestricted.
        self.store.update("charges", first, {"status": "void"})
        self.store.insert("charges", charge)
        self.store.insert("charges", {**charge, "job_id": None})
        self.store.insert("charges", {**charge, "job_id": None})

    def test_discount_cannot_exceed_net(self):
        client_id = self.make_client()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("charges", {
                "client_id": client_id, "description": "x",
                "net_cents": 100, "discount_cents": 101,
                "issued_date": "2026-12-20", "due_date": "2027-01-19"})

    def test_supply_movements_has_no_updated_at(self):
        self.assertNotIn("updated_at", TABLES["supply_movements"])
        supply_id = self.store.insert("supplies", {"name": "Soap"})
        movement_id = self.store.insert("supply_movements", {
            "supply_id": supply_id, "delta": 5, "reason": "restock"})
        row = self.store.one(
            "SELECT * FROM supply_movements WHERE id = ?", (movement_id,))
        self.assertTrue(row["created_at"])
        self.assertIsNone(row["job_id"])


class StoreTransactionTests(StoreTestCase):
    def client_names(self):
        return [r["name"] for r in
                self.store.all("SELECT name FROM clients ORDER BY id")]

    def test_commit(self):
        with self.store.transaction():
            self.make_client("A")
        self.assertEqual(self.client_names(), ["A"])

    def test_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.make_client("A")
                raise RuntimeError("boom")
        self.assertEqual(self.client_names(), [])
        # Store is usable afterwards.
        with self.store.transaction():
            self.make_client("B")
        self.assertEqual(self.client_names(), ["B"])

    def test_nested_commit(self):
        with self.store.transaction():
            self.make_client("Outer")
            with self.store.transaction():
                self.make_client("Inner")
        self.assertEqual(self.client_names(), ["Outer", "Inner"])

    def test_nested_savepoint_rollback_only_inner(self):
        with self.store.transaction():
            self.make_client("Outer")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.make_client("Inner")
                    raise RuntimeError("inner boom")
            # Outer transaction is still alive and can keep writing.
            self.make_client("After")
        self.assertEqual(self.client_names(), ["Outer", "After"])

    def test_outer_rollback_discards_inner_commit(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.make_client("Inner")
                raise RuntimeError("outer boom")
        self.assertEqual(self.client_names(), [])

    def test_deeply_nested_savepoints(self):
        with self.store.transaction():
            self.make_client("L1")
            with self.store.transaction():
                self.make_client("L2")
                with self.assertRaises(ValueError):
                    with self.store.transaction():
                        self.make_client("L3")
                        raise ValueError("nope")
                self.make_client("L2b")
        self.assertEqual(self.client_names(), ["L1", "L2", "L2b"])

    def test_integrity_error_rolls_back(self):
        self.store.insert("supplies", {"name": "Soap"})
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction():
                self.make_client("A")
                self.store.insert("supplies", {"name": "Soap"})
        self.assertEqual(self.client_names(), [])


if __name__ == "__main__":
    unittest.main()
