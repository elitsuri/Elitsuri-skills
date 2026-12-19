"""Tests for errors, domain helpers and the SQLite store."""

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from salondesk import SalonService, Store  # noqa: E402
from salondesk.domain import (  # noqa: E402
    DEFAULT_VAT_BP,
    format_datetime,
    overlaps,
    parse_date,
    parse_datetime,
    today_iso,
    validate_bp,
    validate_cents,
    validate_int,
    validate_name,
    vat_amount,
)
from salondesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    SalonError,
    ValidationError,
)


class TestErrors(unittest.TestCase):
    def test_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, SalonError))

    def test_distinct_types(self):
        self.assertFalse(issubclass(ValidationError, NotFoundError))
        self.assertFalse(issubclass(ConflictError, ValidationError))


class TestParseDateTime(unittest.TestCase):
    def test_iso_with_t(self):
        self.assertEqual(parse_datetime("2026-12-20T10:30:00"),
                         datetime(2026, 12, 20, 10, 30))

    def test_space_separator(self):
        self.assertEqual(parse_datetime("2026-12-20 10:30"),
                         datetime(2026, 12, 20, 10, 30))

    def test_date_only_is_midnight(self):
        self.assertEqual(parse_datetime("2026-12-20"), datetime(2026, 12, 20))

    def test_datetime_passthrough(self):
        value = datetime(2026, 1, 2, 3, 4)
        self.assertEqual(parse_datetime(value), value)

    def test_date_object(self):
        self.assertEqual(parse_datetime(date(2026, 1, 2)), datetime(2026, 1, 2))

    def test_utc_z_converted_to_local(self):
        from datetime import timezone
        expected = datetime(2026, 12, 20, 10, 0,
                            tzinfo=timezone.utc).astimezone().replace(
                                tzinfo=None)
        self.assertEqual(parse_datetime("2026-12-20T10:00:00Z"), expected)

    def test_offset_converted_to_local(self):
        from datetime import timedelta, timezone
        expected = datetime(
            2026, 12, 20, 12, 0,
            tzinfo=timezone(timedelta(hours=2))).astimezone().replace(
                tzinfo=None)
        self.assertEqual(parse_datetime("2026-12-20T12:00:00+02:00"),
                         expected)

    def test_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime("next tuesday-ish")

    def test_empty_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime("  ")

    def test_bad_month_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime("2026-13-01 10:00")

    def test_none_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime(None)

    def test_int_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime(20261220)


class TestParseDate(unittest.TestCase):
    def test_iso_date(self):
        self.assertEqual(parse_date("2026-12-20"), date(2026, 12, 20))

    def test_datetime_string(self):
        self.assertEqual(parse_date("2026-12-20 10:30"), date(2026, 12, 20))

    def test_date_passthrough(self):
        self.assertEqual(parse_date(date(2026, 5, 1)), date(2026, 5, 1))

    def test_datetime_object(self):
        self.assertEqual(parse_date(datetime(2026, 5, 1, 9, 0)), date(2026, 5, 1))

    def test_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            parse_date("20/12/2026")

    def test_today_iso(self):
        self.assertEqual(today_iso(), date.today().isoformat())

    def test_format_datetime_sortable(self):
        self.assertEqual(format_datetime(datetime(2026, 1, 2, 3, 4, 5, 999)),
                         "2026-01-02T03:04:05")


class TestMoneyHelpers(unittest.TestCase):
    def test_default_vat_bp(self):
        self.assertEqual(DEFAULT_VAT_BP, 1800)

    def test_vat_18_percent(self):
        self.assertEqual(vat_amount(10000), 1800)

    def test_vat_zero_rate(self):
        self.assertEqual(vat_amount(10000, 0), 0)

    def test_vat_rounds_half_up(self):
        self.assertEqual(vat_amount(25, 1800), 5)  # 4.5 -> 5

    def test_vat_rounds_down_below_half(self):
        self.assertEqual(vat_amount(24, 1800), 4)  # 4.32 -> 4

    def test_vat_rejects_negative(self):
        with self.assertRaises(ValidationError):
            vat_amount(-1)

    def test_vat_rejects_huge_bp(self):
        with self.assertRaises(ValidationError):
            vat_amount(100, 10001)

    def test_validate_cents_zero_allowed_by_default(self):
        self.assertEqual(validate_cents(0), 0)

    def test_validate_cents_zero_rejected_when_disallowed(self):
        with self.assertRaises(ValidationError):
            validate_cents(0, allow_zero=False)

    def test_validate_cents_rejects_float(self):
        with self.assertRaises(ValidationError):
            validate_cents(10.5)

    def test_validate_cents_rejects_bool(self):
        with self.assertRaises(ValidationError):
            validate_cents(True)

    def test_validate_cents_rejects_huge(self):
        with self.assertRaises(ValidationError):
            validate_cents(10**12 + 1)

    def test_validate_cents_accepts_max(self):
        self.assertEqual(validate_cents(10**12), 10**12)

    def test_validate_bp_bounds(self):
        self.assertEqual(validate_bp(0, "x"), 0)
        self.assertEqual(validate_bp(10000, "x"), 10000)
        with self.assertRaises(ValidationError):
            validate_bp(-1, "x")

    def test_validate_int_bounds(self):
        self.assertEqual(validate_int(5, "x", minimum=1, maximum=10), 5)
        with self.assertRaises(ValidationError):
            validate_int(11, "x", minimum=1, maximum=10)

    def test_validate_name_strips(self):
        self.assertEqual(validate_name("  Demo  "), "Demo")

    def test_validate_name_rejects_blank(self):
        with self.assertRaises(ValidationError):
            validate_name("   ")


class TestOverlaps(unittest.TestCase):
    def test_overlapping(self):
        self.assertTrue(overlaps("2026-01-01 10:00", "2026-01-01 11:00",
                                 "2026-01-01 10:30", "2026-01-01 11:30"))

    def test_touching_endpoints_do_not_overlap(self):
        self.assertFalse(overlaps("2026-01-01 10:00", "2026-01-01 11:00",
                                  "2026-01-01 11:00", "2026-01-01 12:00"))

    def test_disjoint(self):
        self.assertFalse(overlaps("2026-01-01 10:00", "2026-01-01 11:00",
                                  "2026-01-01 12:00", "2026-01-01 13:00"))

    def test_contained(self):
        self.assertTrue(overlaps("2026-01-01 10:00", "2026-01-01 12:00",
                                 "2026-01-01 10:30", "2026-01-01 11:00"))

    def test_identical(self):
        self.assertTrue(overlaps("2026-01-01 10:00", "2026-01-01 11:00",
                                 "2026-01-01 10:00", "2026-01-01 11:00"))


EXPECTED_COLUMNS = {
    "clients": ["id", "name", "phone", "email", "notes", "birthday",
                "active", "created_at"],
    "stylists": ["id", "name", "role", "commission_bp", "active"],
    "services": ["id", "name", "duration_min", "price_cents", "category",
                 "active"],
    "stations": ["id", "name", "active"],
    "appointments": ["id", "client_id", "stylist_id", "service_id",
                     "station_id", "start_at", "end_at", "duration_min",
                     "price_cents", "status", "notes", "package_id",
                     "created_at"],
    "packages": ["id", "client_id", "name", "total_sessions",
                 "used_sessions", "price_cents", "expires_on", "active"],
    "products": ["id", "sku", "name", "stock", "cost_cents", "price_cents",
                 "reorder_level", "active"],
    "stock_movements": ["id", "product_id", "delta", "reason", "created_at"],
    "charges": ["id", "client_id", "appointment_id", "description",
                "subtotal_cents", "discount_cents", "vat_cents",
                "total_cents", "paid_cents", "status", "due_on",
                "created_at", "package_id", "product_id", "qty"],
    "payments": ["id", "charge_id", "amount_cents", "method", "created_at"],
    "waitlist": ["id", "client_id", "service_id", "preferred_date", "notes",
                 "status", "created_at"],
    "gift_cards": ["id", "code", "client_id", "balance_cents",
                   "initial_cents", "active"],
    "expenses": ["id", "description", "amount_cents", "category", "spent_on"],
}


class TestStore(unittest.TestCase):
    def setUp(self):
        self.store = Store()

    def tearDown(self):
        self.store.close()

    def test_memory_store(self):
        self.assertEqual(self.store.path, ":memory:")

    def test_row_factory(self):
        row = self.store.conn.execute("SELECT 1 AS one").fetchone()
        self.assertIsInstance(row, sqlite3.Row)
        self.assertEqual(row["one"], 1)

    def test_foreign_keys_on(self):
        value = self.store.conn.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(value, 1)

    def test_lock_is_rlock(self):
        self.assertIsInstance(self.store.lock, type(threading.RLock()))
        with self.store.lock:
            with self.store.lock:  # re-entrant
                pass

    def test_schema_tables_and_columns(self):
        for table, columns in EXPECTED_COLUMNS.items():
            actual = [r[1] for r in self.store.conn.execute(
                f"PRAGMA table_info({table})").fetchall()]
            self.assertEqual(actual, columns, table)

    def test_schema_idempotent(self):
        self.store._create_schema()
        self.store._create_schema()

    def test_context_manager_closes(self):
        with Store() as store:
            store.conn.execute("SELECT 1")
        with self.assertRaises(sqlite3.ProgrammingError):
            store.conn.execute("SELECT 1")

    def test_transaction_commits(self):
        svc = SalonService(self.store)
        client_id = svc.add_client("Demo Commit")
        self.assertEqual(svc.get_client(client_id)["name"], "Demo Commit")

    def test_transaction_rolls_back_on_error(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.conn.execute(
                    "INSERT INTO clients (name) VALUES ('Demo Rollback')")
                raise RuntimeError("boom")
        count = self.store.conn.execute(
            "SELECT COUNT(*) FROM clients").fetchone()[0]
        self.assertEqual(count, 0)

    def test_nested_transaction_joins_outer(self):
        with self.store.transaction():
            with self.store.transaction():
                self.store.conn.execute(
                    "INSERT INTO clients (name) VALUES ('Demo Nested')")
        count = self.store.conn.execute(
            "SELECT COUNT(*) FROM clients").fetchone()[0]
        self.assertEqual(count, 1)

    def test_file_store_persists_and_creates_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "salon.db")
            with Store(path) as store:
                SalonService(store).add_client("Demo Persist")
            with Store(path) as store:
                clients = SalonService(store).list_clients()
            self.assertEqual([c["name"] for c in clients], ["Demo Persist"])

    def test_unique_sku_enforced_by_schema(self):
        self.store.conn.execute(
            "INSERT INTO products (sku, name) VALUES ('A', 'One')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.conn.execute(
                "INSERT INTO products (sku, name) VALUES ('A', 'Two')")


if __name__ == "__main__":
    unittest.main()
