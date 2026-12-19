"""Tests for pharmacydesk.reports and pharmacydesk.io_csv.

Uses a minimal in-memory store implementing the Store contract from
docs/SPEC.md (transaction/all/one/execute/lock) so these tests do not
depend on the services layer. All data is fictional.
"""

import contextlib
import os
import sqlite3
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src"))

from pharmacydesk import io_csv  # noqa: E402
from pharmacydesk.io_csv import TABLES, export_csv, guard_formula_cell, import_csv  # noqa: E402
from pharmacydesk.reports import Reports, ValidationError  # noqa: E402

ON = "2026-06-15"

SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE suppliers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
  email TEXT DEFAULT '', phone TEXT DEFAULT '', lead_days INTEGER DEFAULT 3,
  notes TEXT DEFAULT '', active INTEGER DEFAULT 1,
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE products (id INTEGER PRIMARY KEY AUTOINCREMENT,
  sku TEXT UNIQUE COLLATE NOCASE, name TEXT, category TEXT DEFAULT 'otc',
  manufacturer TEXT DEFAULT '', unit TEXT DEFAULT 'unit',
  price_cents INTEGER, cost_cents INTEGER DEFAULT 0,
  taxable INTEGER DEFAULT 1, requires_prescription INTEGER DEFAULT 0,
  controlled INTEGER DEFAULT 0, reorder_point INTEGER DEFAULT 0,
  active INTEGER DEFAULT 1, notes TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE batches (id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER REFERENCES products(id),
  supplier_id INTEGER REFERENCES suppliers(id), lot TEXT, expiry_date TEXT,
  received_date TEXT, quantity_received INTEGER, quantity_on_hand INTEGER,
  cost_cents INTEGER DEFAULT 0, status TEXT DEFAULT 'active',
  created_at TEXT DEFAULT (datetime('now')),
  UNIQUE(product_id, lot, expiry_date));
CREATE TABLE customers (id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT, email TEXT DEFAULT '', phone TEXT DEFAULT '',
  date_of_birth TEXT DEFAULT '', allergies TEXT DEFAULT '',
  notes TEXT DEFAULT '', created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE prescriptions (id INTEGER PRIMARY KEY AUTOINCREMENT,
  customer_id INTEGER REFERENCES customers(id), prescriber TEXT,
  issued_date TEXT, valid_until TEXT, status TEXT DEFAULT 'active',
  notes TEXT DEFAULT '', created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE prescription_items (id INTEGER PRIMARY KEY AUTOINCREMENT,
  prescription_id INTEGER REFERENCES prescriptions(id),
  product_id INTEGER REFERENCES products(id), quantity_prescribed INTEGER,
  quantity_dispensed INTEGER DEFAULT 0, dosage_instructions TEXT DEFAULT '',
  refills_allowed INTEGER DEFAULT 0, refills_used INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE sales (id INTEGER PRIMARY KEY AUTOINCREMENT,
  customer_id INTEGER REFERENCES customers(id),
  prescription_id INTEGER REFERENCES prescriptions(id), sale_date TEXT,
  status TEXT DEFAULT 'completed', subtotal_cents INTEGER,
  tax_cents INTEGER, total_cents INTEGER, notes TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE sale_items (id INTEGER PRIMARY KEY AUTOINCREMENT,
  sale_id INTEGER REFERENCES sales(id),
  product_id INTEGER REFERENCES products(id),
  batch_id INTEGER REFERENCES batches(id), quantity INTEGER,
  unit_price_cents INTEGER, line_total_cents INTEGER,
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT,
  sale_id INTEGER REFERENCES sales(id), amount_cents INTEGER, method TEXT,
  paid_date TEXT, reference TEXT DEFAULT '', voided INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE purchase_orders (id INTEGER PRIMARY KEY AUTOINCREMENT,
  supplier_id INTEGER REFERENCES suppliers(id), order_date TEXT,
  expected_date TEXT DEFAULT '', status TEXT DEFAULT 'draft',
  total_cents INTEGER DEFAULT 0, notes TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE po_items (id INTEGER PRIMARY KEY AUTOINCREMENT,
  po_id INTEGER REFERENCES purchase_orders(id),
  product_id INTEGER REFERENCES products(id), quantity_ordered INTEGER,
  quantity_received INTEGER DEFAULT 0, unit_cost_cents INTEGER,
  created_at TEXT DEFAULT (datetime('now')), UNIQUE(po_id, product_id));
CREATE TABLE stock_movements (id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER REFERENCES products(id),
  batch_id INTEGER REFERENCES batches(id), movement_type TEXT,
  quantity_delta INTEGER, reason TEXT DEFAULT '', ref_type TEXT DEFAULT '',
  ref_id INTEGER, movement_date TEXT,
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE recalls (id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER REFERENCES batches(id), reason TEXT,
  announced_date TEXT, status TEXT DEFAULT 'open',
  affected_quantity INTEGER DEFAULT 0, closed_date TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE stock_counts (id INTEGER PRIMARY KEY AUTOINCREMENT,
  count_date TEXT, status TEXT DEFAULT 'draft', notes TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE count_items (id INTEGER PRIMARY KEY AUTOINCREMENT,
  count_id INTEGER REFERENCES stock_counts(id),
  batch_id INTEGER REFERENCES batches(id), expected_quantity INTEGER,
  counted_quantity INTEGER, variance INTEGER,
  created_at TEXT DEFAULT (datetime('now')), UNIQUE(count_id, batch_id));
"""


class FakeStore:
    """Store-contract double: lock, transaction, one/all/execute."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()
        self._depth = 0
        for key, value in (("pharmacy_name", "Demo Pharmacy"),
                           ("currency", "USD"), ("tax_bp", "0"),
                           ("expiry_warn_days", "90")):
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                (key, value))

    @contextlib.contextmanager
    def transaction(self):
        with self.lock:
            if self._depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            else:
                self.conn.execute(f"SAVEPOINT sp{self._depth}")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self.conn.execute("ROLLBACK")
                else:
                    self.conn.execute(f"ROLLBACK TO sp{self._depth}")
                raise
            else:
                self._depth -= 1
                if self._depth == 0:
                    self.conn.execute("COMMIT")
                else:
                    self.conn.execute(f"RELEASE sp{self._depth}")

    def one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def all(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def insert(self, table, **fields):
        columns = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        cursor = self.conn.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})",
            tuple(fields.values()))
        return cursor.lastrowid

    def count(self, table):
        return self.conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.reports = Reports(self.store)
        self._sku = 0

    def product(self, **kw):
        self._sku += 1
        fields = dict(sku=f"SKU-{self._sku}", name=f"Product {self._sku}",
                      category="otc", manufacturer="Acme", unit="box",
                      price_cents=1000, cost_cents=400)
        fields.update(kw)
        return self.store.insert("products", **fields)

    def batch(self, product_id, **kw):
        fields = dict(product_id=product_id, lot=f"LOT-{product_id}-{id(kw)}",
                      expiry_date="2027-01-01", received_date="2026-01-01",
                      quantity_received=100, quantity_on_hand=50,
                      cost_cents=300, status="active")
        fields.update(kw)
        return self.store.insert("batches", **fields)

    def customer(self, **kw):
        fields = dict(full_name="Demo Customer")
        fields.update(kw)
        return self.store.insert("customers", **fields)

    def supplier(self, **kw):
        fields = dict(name="Demo Supplier")
        fields.update(kw)
        return self.store.insert("suppliers", **fields)

    def sale(self, **kw):
        fields = dict(sale_date=ON, status="completed", subtotal_cents=1000,
                       tax_cents=0, total_cents=1000)
        fields.update(kw)
        return self.store.insert("sales", **fields)

    def payment(self, sale_id, **kw):
        fields = dict(sale_id=sale_id, amount_cents=1000, method="cash",
                      paid_date=ON)
        fields.update(kw)
        return self.store.insert("payments", **fields)


class DashboardTests(Base):
    def test_dashboard_keys(self):
        dash = self.reports.dashboard(ON)
        for key in ("products_active", "sellable_units",
                    "inventory_value_cents", "low_stock_count",
                    "expiring_soon_count", "expired_batches", "open_recalls",
                    "prescriptions_active", "sales_today_cents",
                    "sales_month_cents", "arrears_cents", "open_pos"):
            self.assertIn(key, dash)

    def test_sellable_excludes_expired_quarantined_inactive(self):
        pid = self.product()
        self.batch(pid, lot="A", quantity_on_hand=10)
        self.batch(pid, lot="B", quantity_on_hand=20,
                   expiry_date="2026-06-14")  # expired yesterday
        self.batch(pid, lot="C", quantity_on_hand=30, status="quarantined")
        self.batch(pid, lot="D", quantity_on_hand=40, status="recalled")
        inactive = self.product(active=0)
        self.batch(inactive, lot="E", quantity_on_hand=50)
        dash = self.reports.dashboard(ON)
        self.assertEqual(dash["sellable_units"], 10)
        self.assertEqual(dash["products_active"], 1)

    def test_expiring_today_is_sellable(self):
        pid = self.product()
        self.batch(pid, expiry_date=ON, quantity_on_hand=7)
        dash = self.reports.dashboard(ON)
        self.assertEqual(dash["sellable_units"], 7)
        self.assertEqual(dash["expiring_soon_count"], 1)
        self.assertEqual(dash["expired_batches"], 0)

    def test_inventory_value_batch_cost_with_product_fallback(self):
        pid = self.product(cost_cents=400)
        self.batch(pid, lot="A", quantity_on_hand=10, cost_cents=300)
        self.batch(pid, lot="B", quantity_on_hand=5, cost_cents=0)
        dash = self.reports.dashboard(ON)
        self.assertEqual(dash["inventory_value_cents"], 10 * 300 + 5 * 400)

    def test_sales_today_and_month_exclude_voided(self):
        self.sale(sale_date=ON, total_cents=1000, subtotal_cents=1000)
        self.sale(sale_date="2026-06-01", total_cents=2000,
                  subtotal_cents=2000)
        self.sale(sale_date="2026-05-31", total_cents=4000,
                  subtotal_cents=4000)
        self.sale(sale_date=ON, total_cents=8000, subtotal_cents=8000,
                  status="voided")
        dash = self.reports.dashboard(ON)
        self.assertEqual(dash["sales_today_cents"], 1000)
        self.assertEqual(dash["sales_month_cents"], 3000)

    def test_arrears_open_counts(self):
        cid = self.customer()
        sale_id = self.sale(customer_id=cid, total_cents=1000)
        self.payment(sale_id, amount_cents=250)
        paid = self.sale(total_cents=500, subtotal_cents=500)
        self.payment(paid, amount_cents=500)
        pid = self.product()
        batch_id = self.batch(pid, status="recalled")
        self.store.insert("recalls", batch_id=batch_id, reason="demo",
                          announced_date=ON, status="open")
        self.store.insert("recalls", batch_id=batch_id, reason="demo",
                          announced_date=ON, status="closed",
                          closed_date=ON)
        sid = self.supplier()
        for status in ("draft", "ordered", "partially_received",
                       "received", "cancelled"):
            self.store.insert("purchase_orders", supplier_id=sid,
                              order_date=ON, status=status)
        for status in ("active", "partially_dispensed", "dispensed",
                       "expired", "cancelled"):
            self.store.insert("prescriptions", customer_id=cid,
                              prescriber="Dr Demo", issued_date="2026-06-01",
                              valid_until="2026-12-01", status=status)
        dash = self.reports.dashboard(ON)
        self.assertEqual(dash["arrears_cents"], 750)
        self.assertEqual(dash["open_recalls"], 1)
        self.assertEqual(dash["open_pos"], 3)
        self.assertEqual(dash["prescriptions_active"], 2)

    def test_dashboard_invalid_date(self):
        with self.assertRaises(ValidationError):
            self.reports.dashboard("15/06/2026")


class LowStockExpiryTests(Base):
    def test_low_stock_suggested_order(self):
        pid = self.product(reorder_point=10)
        self.batch(pid, quantity_on_hand=4)
        rows = self.reports.low_stock(ON)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sellable"], 4)
        self.assertEqual(rows[0]["suggested_order"], 16)

    def test_low_stock_at_reorder_point_included(self):
        pid = self.product(reorder_point=10)
        self.batch(pid, quantity_on_hand=10)
        rows = self.reports.low_stock(ON)
        self.assertEqual(rows[0]["suggested_order"], 10)

    def test_low_stock_excludes_zero_reorder_inactive_and_stocked(self):
        p1 = self.product(reorder_point=0)
        p2 = self.product(reorder_point=10, active=0)
        p3 = self.product(reorder_point=10)
        self.batch(p3, quantity_on_hand=11)
        self.assertEqual(self.reports.low_stock(ON), [])
        self.assertEqual((p1, p2), (p1, p2))  # ids exist, no rows

    def test_low_stock_ignores_expired_stock(self):
        pid = self.product(reorder_point=5)
        self.batch(pid, quantity_on_hand=100, expiry_date="2026-01-01")
        rows = self.reports.low_stock(ON)
        self.assertEqual(rows[0]["sellable"], 0)

    def test_expiry_report_states_order_and_value(self):
        pid = self.product(cost_cents=400)
        self.batch(pid, lot="LATE", expiry_date="2026-08-01",
                   quantity_on_hand=2, cost_cents=0)
        self.batch(pid, lot="OLD", expiry_date="2026-06-01",
                   quantity_on_hand=3, cost_cents=100)
        self.batch(pid, lot="FAR", expiry_date="2027-06-01",
                   quantity_on_hand=9)
        rows = self.reports.expiry_report(ON)
        self.assertEqual([r["lot"] for r in rows], ["OLD", "LATE"])
        self.assertEqual(rows[0]["state"], "expired")
        self.assertEqual(rows[0]["value_cents"], 300)
        self.assertEqual(rows[0]["days_until_expiry"], -14)
        self.assertEqual(rows[1]["state"], "expiring")
        self.assertEqual(rows[1]["value_cents"], 800)  # product cost

    def test_expiry_report_warn_days_parameter(self):
        pid = self.product()
        self.batch(pid, expiry_date="2026-07-15", quantity_on_hand=1)
        self.assertEqual(self.reports.expiry_report(ON, warn_days=10), [])
        self.assertEqual(
            len(self.reports.expiry_report(ON, warn_days=30)), 1)

    def test_expiry_report_uses_settings_warn_days(self):
        self.store.execute(
            "UPDATE settings SET value = '10' "
            "WHERE key = 'expiry_warn_days'")
        pid = self.product()
        self.batch(pid, expiry_date="2026-07-15", quantity_on_hand=1)
        self.assertEqual(self.reports.expiry_report(ON), [])

    def test_expiry_report_excludes_recalled_and_empty(self):
        pid = self.product()
        self.batch(pid, lot="R", expiry_date="2026-06-01",
                   quantity_on_hand=5, status="recalled")
        self.batch(pid, lot="E", expiry_date="2026-06-01",
                   quantity_on_hand=0)
        self.batch(pid, lot="Q", expiry_date="2026-06-01",
                   quantity_on_hand=5, status="quarantined")
        rows = self.reports.expiry_report(ON)
        self.assertEqual([r["lot"] for r in rows], ["Q"])

    def test_expiry_report_invalid_warn_days(self):
        with self.assertRaises(ValidationError):
            self.reports.expiry_report(ON, warn_days=-1)
        with self.assertRaises(ValidationError):
            self.reports.expiry_report(ON, warn_days=True)


class SalesArrearsTests(Base):
    def _seed_sales(self):
        cid = self.customer(full_name="Demo Buyer")
        p1 = self.product(category="otc", sku="AAA")
        p2 = self.product(category="vitamin", sku="BBB")
        b1, b2 = self.batch(p1), self.batch(p2)
        s1 = self.sale(customer_id=cid, sale_date="2026-06-10",
                       subtotal_cents=2000, tax_cents=200, total_cents=2200)
        self.store.insert("sale_items", sale_id=s1, product_id=p1,
                          batch_id=b1, quantity=2, unit_price_cents=1000,
                          line_total_cents=2000)
        s2 = self.sale(sale_date="2026-06-12", subtotal_cents=500,
                       tax_cents=0, total_cents=500)
        self.store.insert("sale_items", sale_id=s2, product_id=p2,
                          batch_id=b2, quantity=5, unit_price_cents=100,
                          line_total_cents=500)
        voided = self.sale(sale_date="2026-06-12", subtotal_cents=9000,
                           total_cents=9000, status="voided")
        self.store.insert("sale_items", sale_id=voided, product_id=p1,
                          batch_id=b1, quantity=9, unit_price_cents=1000,
                          line_total_cents=9000)
        self.payment(s1, amount_cents=1000, paid_date="2026-06-11")
        self.payment(s1, amount_cents=1200, paid_date="2026-06-20")
        self.payment(s2, amount_cents=500, paid_date="2026-06-12",
                     voided=1)
        self.payment(voided, amount_cents=9000, paid_date="2026-06-12")
        return cid, s1, s2

    def test_sales_report_totals(self):
        self._seed_sales()
        report = self.reports.sales_report("2026-06-01", "2026-06-30")
        self.assertEqual(report["count"], 2)
        self.assertEqual(report["subtotal_cents"], 2500)
        self.assertEqual(report["tax_cents"], 200)
        self.assertEqual(report["total_cents"], 2700)

    def test_sales_report_payments_collected_in_range(self):
        self._seed_sales()
        report = self.reports.sales_report("2026-06-01", "2026-06-15")
        # 1000 in range; 1200 paid after range; voided payment and
        # voided-sale payment excluded.
        self.assertEqual(report["payments_collected_cents"], 1000)

    def test_sales_report_by_category_and_top_products(self):
        self._seed_sales()
        report = self.reports.sales_report("2026-06-01", "2026-06-30")
        cats = {r["category"]: r for r in report["by_category"]}
        self.assertEqual(cats["otc"]["revenue_cents"], 2000)
        self.assertEqual(cats["vitamin"]["quantity"], 5)
        top = report["top_products"]
        self.assertEqual(top[0]["sku"], "BBB")  # highest quantity
        self.assertEqual(top[0]["qty"], 5)
        self.assertEqual(top[1]["revenue_cents"], 2000)

    def test_sales_report_inclusive_bounds_and_empty(self):
        self._seed_sales()
        report = self.reports.sales_report("2026-06-10", "2026-06-10")
        self.assertEqual(report["count"], 1)
        empty = self.reports.sales_report("2026-01-01", "2026-01-31")
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["by_category"], [])

    def test_sales_report_invalid_range(self):
        with self.assertRaises(ValidationError):
            self.reports.sales_report("2026-06-30", "2026-06-01")
        with self.assertRaises(ValidationError):
            self.reports.sales_report("nope", "2026-06-01")

    def test_arrears_rows_age_and_order(self):
        cid, s1, s2 = self._seed_sales()
        rows = self.reports.arrears(ON)
        # s1 paid 1000 + 1200 = fully paid, so only s2 remains:
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sale_id"], s2)
        self.assertEqual(rows[0]["balance_cents"], 500)
        self.assertEqual(rows[0]["age_days"], 3)
        self.assertEqual(rows[0]["customer"], "")  # anonymous sale

    def test_arrears_excludes_voided_and_paid(self):
        paid = self.sale(total_cents=100, subtotal_cents=100)
        self.payment(paid, amount_cents=100)
        self.sale(total_cents=100, subtotal_cents=100, status="voided")
        self.assertEqual(self.reports.arrears(ON), [])


class PrescriptionSupplierMovementTests(Base):
    def test_prescription_report_counts_zero_filled(self):
        cid = self.customer()
        self.store.insert("prescriptions", customer_id=cid,
                          prescriber="Dr Demo", issued_date="2026-06-01",
                          valid_until="2026-12-01", status="active")
        report = self.reports.prescription_report(ON)
        self.assertEqual(report["counts_by_status"]["active"], 1)
        self.assertEqual(report["counts_by_status"]["cancelled"], 0)
        self.assertEqual(report["total"], 1)

    def test_prescription_expiring_within_30_days(self):
        cid = self.customer()
        soon = self.store.insert(
            "prescriptions", customer_id=cid, prescriber="Dr Demo",
            issued_date="2026-06-01", valid_until="2026-07-15",
            status="partially_dispensed")
        self.store.insert(
            "prescriptions", customer_id=cid, prescriber="Dr Demo",
            issued_date="2026-06-01", valid_until="2026-07-16",
            status="active")
        self.store.insert(
            "prescriptions", customer_id=cid, prescriber="Dr Demo",
            issued_date="2026-06-01", valid_until="2026-06-20",
            status="dispensed")
        report = self.reports.prescription_report(ON)
        rows = report["expiring_within_30_days"]
        self.assertEqual([r["prescription_id"] for r in rows], [soon])
        self.assertEqual(rows[0]["days_until_expiry"], 30)

    def test_prescription_refillable(self):
        cid = self.customer()
        pid = self.product()
        rx = self.store.insert(
            "prescriptions", customer_id=cid, prescriber="Dr Demo",
            issued_date="2026-05-01", valid_until="2026-12-01",
            status="dispensed")
        self.store.insert("prescription_items", prescription_id=rx,
                          product_id=pid, quantity_prescribed=10,
                          quantity_dispensed=10, refills_allowed=3,
                          refills_used=1)
        rx2 = self.store.insert(
            "prescriptions", customer_id=cid, prescriber="Dr Demo",
            issued_date="2026-05-01", valid_until="2026-12-01",
            status="dispensed")
        self.store.insert("prescription_items", prescription_id=rx2,
                          product_id=pid, quantity_prescribed=10,
                          quantity_dispensed=10, refills_allowed=1,
                          refills_used=1)
        report = self.reports.prescription_report(ON)
        self.assertEqual(len(report["refillable"]), 1)
        self.assertEqual(report["refillable"][0]["refills_remaining"], 2)

    def test_supplier_report(self):
        sid = self.supplier(name="Alpha Supply")
        other = self.supplier(name="Beta Supply")
        pid = self.product()
        po = self.store.insert("purchase_orders", supplier_id=sid,
                               order_date=ON, status="received",
                               total_cents=5000)
        self.store.insert("po_items", po_id=po, product_id=pid,
                          quantity_ordered=10, quantity_received=10,
                          unit_cost_cents=500)
        self.store.insert("purchase_orders", supplier_id=sid,
                          order_date=ON, status="draft", total_cents=9999)
        self.store.insert("purchase_orders", supplier_id=sid,
                          order_date=ON, status="cancelled",
                          total_cents=8888)
        rows = {r["supplier_id"]: r
                for r in self.reports.supplier_report()}
        self.assertEqual(rows[sid]["po_count"], 3)
        self.assertEqual(rows[sid]["ordered_value_cents"], 5000)
        self.assertEqual(rows[sid]["received_units"], 10)
        self.assertEqual(rows[other]["po_count"], 0)
        self.assertEqual(rows[other]["ordered_value_cents"], 0)

    def test_movement_report_totals_and_zero_fill(self):
        pid = self.product()
        for mtype, delta, date in (("receive", 100, "2026-06-01"),
                                   ("sale", -3, "2026-06-02"),
                                   ("sale", -2, "2026-06-03"),
                                   ("adjustment", -1, "2026-05-01")):
            self.store.insert("stock_movements", product_id=pid,
                              movement_type=mtype, quantity_delta=delta,
                              movement_date=date)
        report = self.reports.movement_report("2026-06-01", "2026-06-30")
        self.assertEqual(report["totals"]["receive"], 100)
        self.assertEqual(report["totals"]["sale"], -5)
        self.assertEqual(report["totals"]["recall"], 0)
        self.assertEqual(report["total_movements"], 3)
        self.assertEqual(len(report["by_type"]), 8)

    def test_movement_report_invalid_range(self):
        with self.assertRaises(ValidationError):
            self.reports.movement_report("2026-06-30", "2026-06-01")


class ExportTests(Base):
    def test_tables_constant(self):
        self.assertEqual(TABLES[0], "settings")
        self.assertEqual(len(TABLES), 16)
        self.assertIn("count_items", TABLES)

    def test_export_header_and_order(self):
        self.product(sku="B-2")
        self.product(sku="A-1")
        text = export_csv(self.store, "products")
        lines = text.strip().split("\n")
        self.assertTrue(lines[0].startswith("id,sku,name,category"))
        self.assertIn("B-2", lines[1])  # ordered by id, not sku
        self.assertIn("A-1", lines[2])

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            export_csv(self.store, "users; DROP TABLE products")

    def test_guard_formula_triggers(self):
        for cell in ("=SUM(A1)", "+cmd", "-cmd", "@cmd", "\tcmd", "\rcmd"):
            self.assertEqual(guard_formula_cell(cell), "'" + cell)

    def test_guard_negative_numbers_stay_numeric(self):
        self.assertEqual(guard_formula_cell("-12"), "-12")
        self.assertEqual(guard_formula_cell("-1.50"), "-1.50")
        self.assertEqual(guard_formula_cell(-12), -12)
        self.assertEqual(guard_formula_cell("plain"), "plain")
        self.assertEqual(guard_formula_cell(""), "")

    def test_export_guards_formula_names_and_nulls(self):
        pid = self.product(name="=HYPERLINK(evil)", manufacturer="@acme")
        self.batch(pid, supplier_id=None)
        products = export_csv(self.store, "products")
        self.assertIn("'=HYPERLINK(evil)", products)
        self.assertIn("'@acme", products)
        batches = export_csv(self.store, "batches")
        self.assertIn(f"{pid},,", batches)  # null supplier -> empty cell

    def test_export_settings_sorted_by_key(self):
        lines = export_csv(self.store, "settings").strip().split("\n")
        self.assertEqual(lines[0], "key,value")
        self.assertTrue(lines[1].startswith("currency,"))


PRODUCT_HEADER = ("sku,name,category,manufacturer,unit,price_cents,"
                  "cost_cents,taxable,requires_prescription,controlled,"
                  "reorder_point,active,notes")


def product_row(sku="IMP-1", name="Imported", price="1500", **over):
    cells = dict(sku=sku, name=name, category="otc", manufacturer="Acme",
                 unit="box", price_cents=price, cost_cents="700",
                 taxable="1", requires_prescription="0", controlled="0",
                 reorder_point="5", active="1", notes="")
    cells.update(over)
    order = PRODUCT_HEADER.split(",")
    return ",".join(cells[k] for k in order)


class ImportTests(Base):
    def test_import_products_without_id(self):
        text = PRODUCT_HEADER + "\n" + product_row() + "\n" \
            + product_row(sku="IMP-2") + "\n"
        self.assertEqual(import_csv(self.store, "products", text), 2)
        row = self.store.one("SELECT * FROM products WHERE sku = 'IMP-1'")
        self.assertEqual(row["price_cents"], 1500)
        self.assertIsNotNone(row["created_at"])

    def test_import_reordered_header(self):
        text = "name,sku,price_cents,category,manufacturer,unit," \
               "cost_cents,taxable,requires_prescription,controlled," \
               "reorder_point,active,notes\n" \
               "Reordered,RE-1,900,otc,Acme,box,100,1,0,0,0,1,\n"
        self.assertEqual(import_csv(self.store, "products", text), 1)

    def test_import_header_errors(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", "sku,name\nX,Y\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + ",bogus\n" + product_row() + ",x\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", "sku,sku\nX,X\n")

    def test_import_empty_and_header_only(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", "  \n")
        self.assertEqual(
            import_csv(self.store, "products", PRODUCT_HEADER + "\n"), 0)

    def test_import_bom_and_blank_lines(self):
        text = "\ufeff" + PRODUCT_HEADER + "\n\n" + product_row() + "\n\n"
        self.assertEqual(import_csv(self.store, "products", text), 1)

    def test_import_atomic_on_bad_row(self):
        text = PRODUCT_HEADER + "\n" + product_row(sku="GOOD") + "\n" \
            + product_row(sku="BAD", price="not-a-number") + "\n"
        with self.assertRaises(ValidationError) as ctx:
            import_csv(self.store, "products", text)
        self.assertIn("row 3", str(ctx.exception))
        self.assertEqual(self.store.count("products"), 0)

    def test_import_lists_multiple_row_errors(self):
        text = PRODUCT_HEADER + "\n" \
            + product_row(sku="A", category="bogus") + "\n" \
            + product_row(sku="B", price="-5") + "\n"
        with self.assertRaises(ValidationError) as ctx:
            import_csv(self.store, "products", text)
        message = str(ctx.exception)
        self.assertIn("row 2", message)
        self.assertIn("row 3", message)

    def test_import_duplicate_sku_in_file_case_insensitive(self):
        text = PRODUCT_HEADER + "\n" + product_row(sku="DUP") + "\n" \
            + product_row(sku="dup") + "\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", text)
        self.assertEqual(self.store.count("products"), 0)

    def test_import_duplicate_sku_against_db(self):
        self.product(sku="EXISTS")
        text = PRODUCT_HEADER + "\n" + product_row(sku="exists") + "\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", text)

    def test_import_duplicate_id(self):
        pid = self.product()
        header = "id," + PRODUCT_HEADER
        text = header + f"\n{pid}," + product_row(sku="NEW") + "\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", text)

    def test_import_defaults_for_empty_cells(self):
        text = PRODUCT_HEADER + "\n" + product_row(
            category="", unit="", cost_cents="", taxable="", active="",
            reorder_point="") + "\n"
        import_csv(self.store, "products", text)
        row = self.store.one("SELECT * FROM products")
        self.assertEqual(row["category"], "otc")
        self.assertEqual(row["unit"], "unit")
        self.assertEqual(row["taxable"], 1)
        self.assertEqual(row["active"], 1)

    def test_import_bool_words_and_controlled_implies_prescription(self):
        text = PRODUCT_HEADER + "\n" + product_row(
            taxable="yes", controlled="true",
            requires_prescription="no") + "\n"
        import_csv(self.store, "products", text)
        row = self.store.one("SELECT * FROM products")
        self.assertEqual(row["taxable"], 1)
        self.assertEqual(row["controlled"], 1)
        self.assertEqual(row["requires_prescription"], 1)

    def test_import_invalid_bool_and_float_int(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + "\n"
                       + product_row(taxable="maybe") + "\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + "\n"
                       + product_row(price="12.50") + "\n")

    def test_import_required_and_control_chars(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + "\n" + product_row(name="") + "\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + "\n"
                       + product_row(name="bad\x01name") + "\n")

    def test_import_field_count_mismatch(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products",
                       PRODUCT_HEADER + "\nONLY,TWO\n")

    def test_import_settings_upsert(self):
        text = "key,value\npharmacy_name,New Demo\ntax_bp,850\n"
        self.assertEqual(import_csv(self.store, "settings", text), 2)
        row = self.store.one(
            "SELECT value FROM settings WHERE key = 'pharmacy_name'")
        self.assertEqual(row["value"], "New Demo")
        self.assertEqual(self.store.count("settings"), 4)

    def test_import_settings_validation(self):
        for text in ("key,value\nbogus_key,1\n",
                     "key,value\ncurrency,usd\n",
                     "key,value\ntax_bp,10001\n",
                     "key,value\nexpiry_warn_days,-1\n",
                     "key,value\ntax_bp,1\ntax_bp,2\n"):
            with self.assertRaises(ValidationError, msg=text):
                import_csv(self.store, "settings", text)

    def test_import_fk_must_exist(self):
        text = ("product_id,supplier_id,lot,expiry_date,received_date,"
                "quantity_received,quantity_on_hand,cost_cents,status\n"
                "999,,L1,2027-01-01,2026-01-01,10,10,100,active\n")
        with self.assertRaises(ValidationError) as ctx:
            import_csv(self.store, "batches", text)
        self.assertIn("does not exist", str(ctx.exception))

    def test_import_batch_rules(self):
        pid = self.product()
        header = ("product_id,supplier_id,lot,expiry_date,received_date,"
                  "quantity_received,quantity_on_hand,cost_cents,status\n")
        with self.assertRaises(ValidationError):  # expiry before received
            import_csv(self.store, "batches", header
                       + f"{pid},,L1,2026-01-01,2026-02-01,10,10,100,active\n")
        with self.assertRaises(ValidationError):  # bad status
            import_csv(self.store, "batches", header
                       + f"{pid},,L1,2027-01-01,2026-01-01,10,10,100,lost\n")
        ok = header + f"{pid},,L1,2027-01-01,2026-01-01,10,10,100,active\n"
        self.assertEqual(import_csv(self.store, "batches", ok), 1)
        with self.assertRaises(ValidationError):  # duplicate unique tuple
            import_csv(self.store, "batches", ok)

    def test_import_customer_email_and_dob(self):
        header = "full_name,email,phone,date_of_birth,allergies,notes\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "customers",
                       header + "Demo,not-an-email,,,,\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "customers",
                       header + "Demo,,,2099-01-01,,\n")
        self.assertEqual(import_csv(
            self.store, "customers",
            header + "Demo,demo@example.com,,1990-05-01,,\n"), 1)

    def test_import_prescription_date_order(self):
        cid = self.customer()
        text = ("customer_id,prescriber,issued_date,valid_until,status,"
                "notes\n"
                f"{cid},Dr Demo,2026-06-10,2026-06-01,active,\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "prescriptions", text)

    def test_import_sale_total_mismatch_and_no_stock_deduction(self):
        pid = self.product()
        batch_id = self.batch(pid, quantity_on_hand=10)
        header = ("customer_id,prescription_id,sale_date,status,"
                  "subtotal_cents,tax_cents,total_cents,notes\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "sales",
                       header + f",,{ON},completed,1000,100,999,\n")
        self.assertEqual(import_csv(
            self.store, "sales",
            header + f",,{ON},completed,1000,100,1100,\n"), 1)
        sale_id = self.store.one("SELECT id FROM sales")["id"]
        items = ("sale_id,product_id,batch_id,quantity,unit_price_cents,"
                 "line_total_cents\n"
                 f"{sale_id},{pid},{batch_id},2,500,1000\n")
        self.assertEqual(import_csv(self.store, "sale_items", items), 1)
        on_hand = self.store.one(
            "SELECT quantity_on_hand FROM batches WHERE id = ?",
            (batch_id,))["quantity_on_hand"]
        self.assertEqual(on_hand, 10)  # import does not deduct stock

    def test_import_sale_item_mismatches(self):
        pid, other = self.product(), self.product()
        batch_id = self.batch(pid)
        sale_id = self.sale()
        header = ("sale_id,product_id,batch_id,quantity,unit_price_cents,"
                  "line_total_cents\n")
        with self.assertRaises(ValidationError):  # line total wrong
            import_csv(self.store, "sale_items", header
                       + f"{sale_id},{pid},{batch_id},2,500,999\n")
        with self.assertRaises(ValidationError):  # batch of other product
            import_csv(self.store, "sale_items", header
                       + f"{sale_id},{other},{batch_id},1,500,500\n")

    def test_import_payment_method_enum(self):
        sale_id = self.sale()
        text = ("sale_id,amount_cents,method,paid_date,reference,voided\n"
                f"{sale_id},100,barter,{ON},,0\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "payments", text)

    def test_import_po_item_received_exceeds_ordered(self):
        sid = self.supplier()
        pid = self.product()
        po = self.store.insert("purchase_orders", supplier_id=sid,
                               order_date=ON, status="ordered")
        text = ("po_id,product_id,quantity_ordered,quantity_received,"
                f"unit_cost_cents\n{po},{pid},5,6,100\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "po_items", text)

    def test_import_count_variance_and_single_draft(self):
        pid = self.product()
        batch_id = self.batch(pid)
        count_id = self.store.insert("stock_counts", count_date=ON,
                                     status="draft")
        text = ("count_id,batch_id,expected_quantity,counted_quantity,"
                f"variance\n{count_id},{batch_id},10,8,-1\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "count_items", text)
        with self.assertRaises(ValidationError):  # second draft
            import_csv(self.store, "stock_counts",
                       f"count_date,status,notes\n{ON},draft,\n")

    def test_import_duplicate_open_recall(self):
        pid = self.product()
        batch_id = self.batch(pid, status="recalled")
        header = ("batch_id,reason,announced_date,status,"
                  "affected_quantity,closed_date\n")
        row = f"{batch_id},demo recall,{ON},open,5,\n"
        self.assertEqual(import_csv(self.store, "recalls",
                                    header + row), 1)
        with self.assertRaises(ValidationError):
            import_csv(self.store, "recalls", header + row)

    def test_import_movement_negative_delta_and_empty_ref(self):
        pid = self.product()
        text = ("product_id,batch_id,movement_type,quantity_delta,reason,"
                f"ref_type,ref_id,movement_date\n{pid},,adjustment,-3,"
                f"demo count,,,{ON}\n")
        self.assertEqual(import_csv(self.store, "stock_movements", text), 1)
        row = self.store.one("SELECT * FROM stock_movements")
        self.assertEqual(row["quantity_delta"], -3)
        self.assertIsNone(row["ref_id"])

    def test_import_created_at_preserved_and_validated(self):
        header = "id," + PRODUCT_HEADER + ",created_at"
        text = header + "\n42," + product_row(sku="OLD") \
            + ",2025-01-02 03:04:05\n"
        import_csv(self.store, "products", text)
        row = self.store.one("SELECT * FROM products WHERE id = 42")
        self.assertEqual(row["created_at"], "2025-01-02 03:04:05")
        bad = header + "\n43," + product_row(sku="OLD2") + ",yesterday\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", bad)

    def test_import_caps(self):
        text = PRODUCT_HEADER + "\n" + product_row() + "\n" \
            + product_row(sku="IMP-2") + "\n"
        with mock.patch.object(io_csv, "MAX_IMPORT_ROWS", 1):
            with self.assertRaises(ValidationError):
                import_csv(self.store, "products", text)
        with mock.patch.object(io_csv, "MAX_IMPORT_BYTES", 10):
            with self.assertRaises(ValidationError):
                import_csv(self.store, "products", text)

    def test_import_non_text_and_unknown_table(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", b"sku,name\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "nope", "a,b\n1,2\n")

    def test_formula_name_round_trip(self):
        self.product(sku="EVIL", name="=SUM(A1:A9)")
        text = export_csv(self.store, "products")
        self.assertIn("'=SUM(A1:A9)", text)
        other = FakeStore()
        import_csv(other, "products", text)
        row = other.one("SELECT name FROM products WHERE sku = 'EVIL'")
        self.assertEqual(row["name"], "=SUM(A1:A9)")

    def test_full_round_trip_all_tables(self):
        sid = self.supplier()
        pid = self.product(reorder_point=5)
        batch_id = self.batch(pid, supplier_id=sid, quantity_on_hand=8)
        cid = self.customer()
        rx = self.store.insert("prescriptions", customer_id=cid,
                               prescriber="Dr Demo", issued_date="2026-06-01",
                               valid_until="2026-12-01", status="active")
        self.store.insert("prescription_items", prescription_id=rx,
                          product_id=pid, quantity_prescribed=10)
        sale_id = self.sale(customer_id=cid, prescription_id=rx)
        self.store.insert("sale_items", sale_id=sale_id, product_id=pid,
                          batch_id=batch_id, quantity=1,
                          unit_price_cents=1000, line_total_cents=1000)
        self.payment(sale_id)
        po = self.store.insert("purchase_orders", supplier_id=sid,
                               order_date=ON, status="ordered",
                               total_cents=500)
        self.store.insert("po_items", po_id=po, product_id=pid,
                          quantity_ordered=5, unit_cost_cents=100)
        self.store.insert("stock_movements", product_id=pid,
                          batch_id=batch_id, movement_type="receive",
                          quantity_delta=50, movement_date="2026-01-01")
        count_id = self.store.insert("stock_counts", count_date=ON,
                                     status="completed")
        self.store.insert("count_items", count_id=count_id,
                          batch_id=batch_id, expected_quantity=8,
                          counted_quantity=8, variance=0)
        other = FakeStore()
        for table in TABLES:
            import_csv(other, table, export_csv(self.store, table))
            self.assertEqual(other.count(table), self.store.count(table),
                             table)
        self.assertEqual(Reports(other).dashboard(ON)["sellable_units"], 8)


if __name__ == "__main__":
    unittest.main()
