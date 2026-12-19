"""Tests for pharmacydesk.errors, domain and store. Fictional data only."""

import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import date

from pharmacydesk.domain import (
    BATCH_STATUSES,
    CATEGORIES,
    COUNT_STATUSES,
    MAX_CENTS,
    MAX_YEAR,
    MIN_YEAR,
    MOVEMENT_TYPES,
    PAYMENT_METHODS,
    PO_STATUSES,
    PRESCRIPTION_STATUSES,
    RECALL_STATUSES,
    SALE_STATUSES,
    add_days,
    days_between,
    expiry_state,
    format_cents,
    parse_money_to_cents,
    percent_of_cents,
    today_iso,
    validate_bool,
    validate_choice,
    validate_date,
    validate_email,
    validate_int,
    validate_text,
)
from pharmacydesk.errors import (
    ConflictError,
    NotFoundError,
    PharmacyDeskError,
    ValidationError,
)
from pharmacydesk.store import SCHEMA_VERSION, Store


class ErrorTests(unittest.TestCase):
    def test_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, PharmacyDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_constants(self):
        self.assertEqual(MAX_CENTS, 10 ** 12)
        self.assertEqual((MIN_YEAR, MAX_YEAR), (2000, 2100))
        self.assertEqual(BATCH_STATUSES, ("active", "quarantined", "recalled"))
        self.assertIn("partially_dispensed", PRESCRIPTION_STATUSES)
        self.assertEqual(SALE_STATUSES, ("completed", "voided"))
        self.assertIn("partially_received", PO_STATUSES)
        self.assertIn("insurance", PAYMENT_METHODS)
        self.assertIn("dispense", MOVEMENT_TYPES)
        self.assertEqual(RECALL_STATUSES, ("open", "closed"))
        self.assertEqual(COUNT_STATUSES, ("draft", "completed"))
        self.assertIn("controlled", CATEGORIES)


class MoneyTests(unittest.TestCase):
    def test_parse_whole(self):
        self.assertEqual(parse_money_to_cents("12"), 1200)

    def test_parse_one_decimal(self):
        self.assertEqual(parse_money_to_cents("12.3"), 1230)

    def test_parse_two_decimals(self):
        self.assertEqual(parse_money_to_cents("12.34"), 1234)

    def test_parse_zero_and_cents(self):
        self.assertEqual(parse_money_to_cents("0"), 0)
        self.assertEqual(parse_money_to_cents("0.01"), 1)
        self.assertEqual(parse_money_to_cents("0.10"), 10)

    def test_parse_leading_zeros_and_space(self):
        self.assertEqual(parse_money_to_cents(" 007.05 "), 705)

    def test_parse_negative_allowed(self):
        self.assertEqual(parse_money_to_cents("-2.50", allow_negative=True), -250)

    def test_parse_negative_rejected_by_default(self):
        with self.assertRaises(ValidationError):
            parse_money_to_cents("-1")

    def test_parse_rejects_non_strings(self):
        for value in (12, 12.5, True, None, b"1.00"):
            with self.assertRaises(ValidationError):
                parse_money_to_cents(value)

    def test_parse_rejects_separators_and_exponent(self):
        for value in ("1,000", "1_000", "1e3", "1E3", "1 000"):
            with self.assertRaises(ValidationError):
                parse_money_to_cents(value)

    def test_parse_rejects_three_decimals(self):
        with self.assertRaises(ValidationError):
            parse_money_to_cents("1.234")

    def test_parse_rejects_malformed(self):
        for value in ("", " ", ".5", "5.", "+5", "abc", "-", "1.2.3", "$5"):
            with self.assertRaises(ValidationError):
                parse_money_to_cents(value)

    def test_parse_cap(self):
        self.assertEqual(parse_money_to_cents("10000000000.00"), MAX_CENTS)
        with self.assertRaises(ValidationError):
            parse_money_to_cents("10000000000.01")
        with self.assertRaises(ValidationError):
            parse_money_to_cents("99999999999999999999")

    def test_format(self):
        self.assertEqual(format_cents(0), "0.00")
        self.assertEqual(format_cents(5), "0.05")
        self.assertEqual(format_cents(1234), "12.34")
        self.assertEqual(format_cents(-123), "-1.23")
        self.assertEqual(format_cents(-5), "-0.05")
        self.assertEqual(format_cents(100000), "1000.00")

    def test_format_rejects_non_int(self):
        for value in (True, 1.5, "123", None):
            with self.assertRaises(ValidationError):
                format_cents(value)

    def test_round_trip(self):
        for text in ("0.00", "19.99", "49.00", "1000.01"):
            self.assertEqual(format_cents(parse_money_to_cents(text)), text)


class DateTests(unittest.TestCase):
    def test_valid_date(self):
        self.assertEqual(validate_date("2026-12-19"), "2026-12-19")
        self.assertEqual(validate_date("2024-02-29"), "2024-02-29")

    def test_rejects_bad_format(self):
        for value in ("2026-2-9", "19/12/2026", "20261219", "", None, 20261219):
            with self.assertRaises(ValidationError):
                validate_date(value)

    def test_rejects_impossible_date(self):
        for value in ("2026-02-29", "2026-13-01", "2026-00-10", "2026-04-31"):
            with self.assertRaises(ValidationError):
                validate_date(value)

    def test_year_range(self):
        self.assertEqual(validate_date("2000-01-01"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31"), "2100-12-31")
        with self.assertRaises(ValidationError):
            validate_date("1999-12-31")
        with self.assertRaises(ValidationError):
            validate_date("2101-01-01")

    def test_field_name_in_message(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_date("bad", field="expiry_date")
        self.assertIn("expiry_date", str(ctx.exception))

    def test_days_between(self):
        self.assertEqual(days_between("2026-01-01", "2026-01-11"), 10)
        self.assertEqual(days_between("2026-01-11", "2026-01-01"), -10)
        self.assertEqual(days_between("2026-01-01", "2026-01-01"), 0)

    def test_add_days(self):
        self.assertEqual(add_days("2026-01-31", 1), "2026-02-01")
        self.assertEqual(add_days("2026-03-01", -1), "2026-02-28")
        self.assertEqual(add_days("2026-01-01", 365), "2027-01-01")

    def test_add_days_rejects_bad_input(self):
        with self.assertRaises(ValidationError):
            add_days("2026-01-01", True)
        with self.assertRaises(ValidationError):
            add_days("2026-01-01", 1.5)
        with self.assertRaises(ValidationError):
            add_days("2100-12-31", 1)

    def test_expiry_expired(self):
        self.assertEqual(expiry_state("2026-01-01", "2026-01-02"), "expired")

    def test_expiry_on_day_is_expiring_not_expired(self):
        self.assertEqual(expiry_state("2026-01-02", "2026-01-02"), "expiring")

    def test_expiry_warn_boundary(self):
        self.assertEqual(expiry_state("2026-04-02", "2026-01-02", 90), "expiring")
        self.assertEqual(expiry_state("2026-04-03", "2026-01-02", 90), "ok")

    def test_expiry_warn_zero(self):
        self.assertEqual(expiry_state("2026-01-03", "2026-01-02", 0), "ok")
        with self.assertRaises(ValidationError):
            expiry_state("2026-01-03", "2026-01-02", -1)

    def test_today_iso(self):
        self.assertEqual(today_iso(), date.today().isoformat())
        self.assertEqual(validate_date(today_iso()), today_iso())


class TextValidationTests(unittest.TestCase):
    def test_text_strips(self):
        self.assertEqual(validate_text("  hello  ", "name"), "hello")

    def test_text_required(self):
        with self.assertRaises(ValidationError):
            validate_text("   ", "name")
        self.assertEqual(validate_text("", "notes", required=False), "")
        self.assertEqual(validate_text(None, "notes", required=False), "")

    def test_text_max_len(self):
        self.assertEqual(validate_text("abc", "name", max_len=3), "abc")
        with self.assertRaises(ValidationError):
            validate_text("abcd", "name", max_len=3)

    def test_text_control_chars(self):
        for value in ("a\tb", "a\nb", "a\x00b", "a\x7fb"):
            with self.assertRaises(ValidationError):
                validate_text(value, "name")

    def test_text_non_string(self):
        with self.assertRaises(ValidationError):
            validate_text(5, "name")

    def test_email_empty_allowed(self):
        self.assertEqual(validate_email(""), "")
        self.assertEqual(validate_email("  "), "")

    def test_email_valid(self):
        self.assertEqual(validate_email(" a@b.example "), "a@b.example")
        self.assertEqual(
            validate_email("first.last+tag@sub.example.co"), 
            "first.last+tag@sub.example.co",
        )

    def test_email_invalid(self):
        for value in ("plain", "a@b", "a@@b.co", "@b.co", "a@.co",
                      "a b@c.co", "a@b.c", "a..b@c.co"):
            with self.assertRaises(ValidationError):
                validate_email(value)

    def test_validate_int_values(self):
        self.assertEqual(validate_int(5, "qty", minimum=0, maximum=10), 5)
        self.assertEqual(validate_int("5", "qty", minimum=0, maximum=10), 5)
        self.assertEqual(validate_int(" -3 ", "delta", minimum=-5, maximum=5), -3)

    def test_validate_int_range(self):
        with self.assertRaises(ValidationError):
            validate_int(11, "qty", minimum=0, maximum=10)
        with self.assertRaises(ValidationError):
            validate_int(-1, "qty", minimum=0, maximum=10)
        with self.assertRaises(ValidationError):
            validate_int("-1", "qty", minimum=0, maximum=10)

    def test_validate_int_rejects_bad_types(self):
        for value in (True, 1.0, "1.0", "+1", "", None, "1e2"):
            with self.assertRaises(ValidationError):
                validate_int(value, "qty", minimum=-10, maximum=10)

    def test_validate_bool(self):
        for value in (True, 1, "1", "true", "TRUE", "yes"):
            self.assertEqual(validate_bool(value, "flag"), 1)
        for value in (False, 0, "0", "false", "No"):
            self.assertEqual(validate_bool(value, "flag"), 0)

    def test_validate_bool_rejects(self):
        for value in (2, -1, 1.0, "maybe", "", None):
            with self.assertRaises(ValidationError):
                validate_bool(value, "flag")

    def test_validate_choice(self):
        self.assertEqual(validate_choice("active", BATCH_STATUSES, "status"), "active")
        with self.assertRaises(ValidationError):
            validate_choice("ACTIVE", BATCH_STATUSES, "status")
        with self.assertRaises(ValidationError):
            validate_choice(None, BATCH_STATUSES, "status")

    def test_percent_of_cents(self):
        self.assertEqual(percent_of_cents(10000, 0), 0)
        self.assertEqual(percent_of_cents(10000, 10000), 10000)
        self.assertEqual(percent_of_cents(10000, 825), 825)

    def test_percent_rounds_half_up(self):
        self.assertEqual(percent_of_cents(1, 5000), 1)      # 0.5 -> 1
        self.assertEqual(percent_of_cents(3, 5000), 2)      # 1.5 -> 2
        self.assertEqual(percent_of_cents(1, 4999), 0)      # just under half
        self.assertEqual(percent_of_cents(999, 1000), 100)  # 99.9 -> 100

    def test_percent_rejects_bad_input(self):
        for cents, bp in ((-1, 100), (100, -1), (100, 10001), (True, 100), (100, True)):
            with self.assertRaises(ValidationError):
                percent_of_cents(cents, bp)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def _product(self, sku="SKU-1"):
        cur = self.store.execute(
            "INSERT INTO products(sku, name, price_cents) VALUES (?, ?, ?)",
            (sku, "Fictional Vitamins", 1999),
        )
        return cur.lastrowid

    def test_seeded_settings(self):
        rows = {r["key"]: r["value"] for r in self.store.all("SELECT * FROM settings")}
        self.assertEqual(rows, {
            "pharmacy_name": "My Pharmacy",
            "currency": "USD",
            "tax_bp": "0",
            "expiry_warn_days": "90",
        })

    def test_schema_version(self):
        self.assertEqual(SCHEMA_VERSION, 2)
        version = self.store.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 2)

    def test_all_tables_exist(self):
        names = {r["name"] for r in self.store.all(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("settings", "suppliers", "products", "batches", "customers",
                      "prescriptions", "prescription_items", "sales", "sale_items",
                      "payments", "purchase_orders", "po_items", "stock_movements",
                      "recalls", "stock_counts", "count_items"):
            self.assertIn(table, names)

    def test_indexes_exist(self):
        names = {r["name"] for r in self.store.all(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        for index in ("idx_batches_product_expiry_status", "idx_sales_date_status",
                      "idx_prescriptions_customer_status",
                      "idx_movements_product_date"):
            self.assertIn(index, names)

    def test_one_and_all_return_dicts(self):
        pid = self._product()
        row = self.store.one("SELECT * FROM products WHERE id = ?", (pid,))
        self.assertIsInstance(row, dict)
        self.assertEqual(row["sku"], "SKU-1")
        self.assertEqual(row["category"], "otc")
        self.assertEqual(row["active"], 1)
        self.assertTrue(row["created_at"])
        self.assertEqual(len(self.store.all("SELECT * FROM products")), 1)
        self.assertIsNone(self.store.one("SELECT * FROM products WHERE id = 999"))

    def test_foreign_keys_on(self):
        self.assertEqual(
            self.store.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO batches(product_id, lot, expiry_date, received_date,"
                " quantity_received, quantity_on_hand)"
                " VALUES (999, 'L1', '2027-01-01', '2026-01-01', 5, 5)")

    def test_sku_unique_case_insensitive(self):
        self._product("ABC-1")
        with self.assertRaises(sqlite3.IntegrityError):
            self._product("abc-1")

    def test_batch_unique_product_lot_expiry(self):
        pid = self._product()
        sql = ("INSERT INTO batches(product_id, lot, expiry_date, received_date,"
               " quantity_received, quantity_on_hand)"
               " VALUES (?, 'L1', '2027-01-01', '2026-01-01', 5, 5)")
        self.store.execute(sql, (pid,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(sql, (pid,))

    def test_check_constraints(self):
        pid = self._product()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO products(sku, name, category) VALUES ('X', 'Y', 'bad')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO batches(product_id, lot, expiry_date, received_date,"
                " quantity_received, quantity_on_hand, status)"
                " VALUES (?, 'L', '2027-01-01', '2026-01-01', 1, -1, 'active')",
                (pid,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO suppliers(name, active) VALUES ('S', 2)")

    def test_prescription_date_check(self):
        cur = self.store.execute(
            "INSERT INTO customers(full_name) VALUES ('Fictional Person')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO prescriptions(customer_id, issued_date, valid_until)"
                " VALUES (?, '2026-02-01', '2026-01-01')", (cur.lastrowid,))

    def test_po_item_unique(self):
        pid = self._product()
        sup = self.store.execute(
            "INSERT INTO suppliers(name) VALUES ('Fictional Supply')").lastrowid
        po = self.store.execute(
            "INSERT INTO purchase_orders(supplier_id, order_date)"
            " VALUES (?, '2026-01-01')", (sup,)).lastrowid
        sql = ("INSERT INTO po_items(po_id, product_id, quantity_ordered)"
               " VALUES (?, ?, 3)")
        self.store.execute(sql, (po, pid))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(sql, (po, pid))

    def test_transaction_commits(self):
        with self.store.transaction():
            self._product()
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM products")["n"], 1)

    def test_transaction_rolls_back(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self._product()
                raise RuntimeError("boom")
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM products")["n"], 0)

    def test_nested_transaction_inner_rollback_only(self):
        with self.store.transaction():
            self._product("OUTER-1")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self._product("INNER-1")
                    raise RuntimeError("boom")
            self._product("OUTER-2")
        skus = [r["sku"] for r in self.store.all(
            "SELECT sku FROM products ORDER BY sku")]
        self.assertEqual(skus, ["OUTER-1", "OUTER-2"])

    def test_nested_transaction_outer_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self._product()
                raise RuntimeError("boom")
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM products")["n"], 0)

    def test_defaults(self):
        sup = self.store.execute(
            "INSERT INTO suppliers(name) VALUES ('Fictional Supply')").lastrowid
        row = self.store.one("SELECT * FROM suppliers WHERE id = ?", (sup,))
        self.assertEqual((row["lead_days"], row["active"], row["email"]), (3, 1, ""))
        cust = self.store.execute(
            "INSERT INTO customers(full_name) VALUES ('Fictional Person')").lastrowid
        row = self.store.one("SELECT * FROM customers WHERE id = ?", (cust,))
        self.assertEqual(row["date_of_birth"], "")

    def test_close_is_idempotent_and_blocks_use(self):
        store = Store(":memory:")
        store.close()
        store.close()
        with self.assertRaises(PharmacyDeskError):
            store.one("SELECT 1")
        with self.assertRaises(PharmacyDeskError):
            with store.transaction():
                pass

    def test_context_manager(self):
        with Store(":memory:") as store:
            self.assertIsNotNone(store.one("SELECT * FROM settings LIMIT 1"))
        with self.assertRaises(PharmacyDeskError):
            store.one("SELECT 1")

    def test_executemany(self):
        self.store.executemany(
            "INSERT INTO suppliers(name) VALUES (?)",
            [("Supplier A",), ("Supplier B",)])
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM suppliers")["n"], 2)

    def test_concurrent_writes_serialized(self):
        errors = []

        def worker(n):
            try:
                with self.store.transaction():
                    self.store.execute(
                        "INSERT INTO suppliers(name) VALUES (?)",
                        ("Supplier %d" % n,))
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM suppliers")["n"], 10)

    def test_file_db_wal_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "pharmacy.db")
            with Store(path) as store:
                mode = store.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")
                store.execute(
                    "INSERT INTO suppliers(name) VALUES ('Fictional Supply')")
                store.execute(
                    "UPDATE settings SET value = 'Fictional Pharmacy'"
                    " WHERE key = 'pharmacy_name'")
            with Store(path) as reopened:
                self.assertEqual(
                    reopened.one("SELECT COUNT(*) AS n FROM suppliers")["n"], 1)
                # Reopening must not overwrite existing settings.
                self.assertEqual(
                    reopened.one(
                        "SELECT value FROM settings WHERE key = 'pharmacy_name'"
                    )["value"],
                    "Fictional Pharmacy",
                )


if __name__ == "__main__":
    unittest.main()
