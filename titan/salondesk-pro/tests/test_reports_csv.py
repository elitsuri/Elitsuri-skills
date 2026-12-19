"""Standalone tests for salondesk.reports and salondesk.io_csv.

The schema fixture below mirrors the module contract, so these tests do
not depend on the core/store modules.  If salondesk.errors does not exist
yet, a stub package is injected so the modules load from their files.
"""

import importlib
import json
import sqlite3
import sys
import threading
import types
import unittest
from pathlib import Path


def _load_modules():
    try:
        errors = importlib.import_module("salondesk.errors")
        reports = importlib.import_module("salondesk.reports")
        io_csv = importlib.import_module("salondesk.io_csv")
        return errors, reports, io_csv
    except Exception:
        for name in list(sys.modules):
            if name == "salondesk" or name.startswith("salondesk."):
                del sys.modules[name]
        package = types.ModuleType("salondesk")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "src" / "salondesk")
        ]
        errors = types.ModuleType("salondesk.errors")

        class SalonError(Exception):
            pass

        class ValidationError(SalonError):
            pass

        class NotFoundError(SalonError):
            pass

        class ConflictError(SalonError):
            pass

        errors.SalonError = SalonError
        errors.ValidationError = ValidationError
        errors.NotFoundError = NotFoundError
        errors.ConflictError = ConflictError
        sys.modules["salondesk"] = package
        sys.modules["salondesk.errors"] = errors
        reports = importlib.import_module("salondesk.reports")
        io_csv = importlib.import_module("salondesk.io_csv")
        return errors, reports, io_csv


errors, reports, io_csv = _load_modules()
ValidationError = errors.ValidationError
NotFoundError = errors.NotFoundError

SCHEMA = """
CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT, phone TEXT,
  email TEXT, notes TEXT, birthday TEXT, active INTEGER DEFAULT 1,
  created_at TEXT);
CREATE TABLE stylists (id INTEGER PRIMARY KEY, name TEXT, role TEXT,
  commission_bp INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE services (id INTEGER PRIMARY KEY, name TEXT,
  duration_min INTEGER, price_cents INTEGER, category TEXT,
  active INTEGER DEFAULT 1);
CREATE TABLE stations (id INTEGER PRIMARY KEY, name TEXT,
  active INTEGER DEFAULT 1);
CREATE TABLE packages (id INTEGER PRIMARY KEY,
  client_id INTEGER REFERENCES clients(id), name TEXT,
  total_sessions INTEGER, used_sessions INTEGER, price_cents INTEGER,
  expires_on TEXT, active INTEGER DEFAULT 1);
CREATE TABLE appointments (id INTEGER PRIMARY KEY,
  client_id INTEGER REFERENCES clients(id),
  stylist_id INTEGER REFERENCES stylists(id),
  service_id INTEGER REFERENCES services(id),
  station_id INTEGER REFERENCES stations(id),
  start_at TEXT, end_at TEXT, duration_min INTEGER, price_cents INTEGER,
  status TEXT, notes TEXT,
  package_id INTEGER REFERENCES packages(id), created_at TEXT);
CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT, name TEXT,
  stock INTEGER, cost_cents INTEGER, price_cents INTEGER,
  reorder_level INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE stock_movements (id INTEGER PRIMARY KEY,
  product_id INTEGER REFERENCES products(id), delta INTEGER,
  reason TEXT, created_at TEXT);
CREATE TABLE charges (id INTEGER PRIMARY KEY,
  client_id INTEGER REFERENCES clients(id),
  appointment_id INTEGER REFERENCES appointments(id), description TEXT,
  subtotal_cents INTEGER, discount_cents INTEGER, vat_cents INTEGER,
  total_cents INTEGER, paid_cents INTEGER, status TEXT, due_on TEXT,
  created_at TEXT);
CREATE TABLE payments (id INTEGER PRIMARY KEY,
  charge_id INTEGER REFERENCES charges(id), amount_cents INTEGER,
  method TEXT, created_at TEXT);
CREATE TABLE waitlist (id INTEGER PRIMARY KEY,
  client_id INTEGER REFERENCES clients(id),
  service_id INTEGER REFERENCES services(id), preferred_date TEXT,
  notes TEXT, status TEXT, created_at TEXT);
CREATE TABLE gift_cards (id INTEGER PRIMARY KEY, code TEXT,
  client_id INTEGER REFERENCES clients(id), balance_cents INTEGER,
  initial_cents INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE expenses (id INTEGER PRIMARY KEY, description TEXT,
  amount_cents INTEGER, category TEXT, spent_on TEXT);
"""


class FakeStore:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.lock = threading.RLock()
        self.conn.executescript(SCHEMA)

    def seed(self):
        c = self.conn
        c.executemany(
            "INSERT INTO clients VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, "Alice", "050-1", "a@example.com", None, "1990-01-01", 1, "2026-01-01"),
                (2, "Bob", "050-2", "b@example.com", None, None, 1, "2026-01-02"),
                (3, "Carol", "050-3", "c@example.com", None, None, 1, "2026-01-03"),
            ],
        )
        c.executemany(
            "INSERT INTO stylists VALUES (?,?,?,?,?)",
            [
                (1, "Dana", "senior", 2500, 1),
                (2, "Sam", "stylist", 3333, 1),
                (3, "Noa", "stylist", 1000, 0),
            ],
        )
        c.executemany(
            "INSERT INTO services VALUES (?,?,?,?,?,?)",
            [(1, "Cut", 60, 10000, "hair", 1), (2, "Color", 90, 12000, "hair", 1)],
        )
        c.executemany(
            "INSERT INTO stations VALUES (?,?,?)", [(1, "Chair 1", 1), (2, "Chair 2", 1)]
        )
        c.executemany(
            "INSERT INTO packages VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, 1, "Ten cuts", 10, 3, 90000, "2999-01-01", 1),
                (2, 1, "Old pack", 5, 5, 40000, "2000-01-01", 1),
                (3, 2, "Bob pack", 4, 1, 30000, None, 1),
            ],
        )
        c.executemany(
            "INSERT INTO appointments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, 1, 1, 1, 1, "2026-12-19 09:00", "2026-12-19 10:00", 60, 10000, "completed", None, None, "2026-12-01"),
                (2, 2, 1, 1, 1, "2026-12-19 10:00", "2026-12-19 10:30", 30, 5000, "cancelled", None, None, "2026-12-01"),
                (3, 1, 2, 1, 2, "2026-12-19 11:00", "2026-12-19 11:45", 45, 8000, "no_show", None, None, "2026-12-01"),
                (4, 3, 2, 2, 2, "2026-12-19 12:00", "2026-12-19 13:30", 90, 12000, "scheduled", None, None, "2026-12-01"),
                (5, 1, 1, 1, 1, "2026-12-18 09:00", "2026-12-18 10:00", 60, 10005, "completed", None, None, "2026-12-01"),
                (6, 2, 2, 1, 2, "2026-12-10 09:00", "2026-12-10 09:30", 30, 9999, "completed", None, None, "2026-12-01"),
                (7, 2, 3, 1, 1, "2026-11-05 09:00", "2026-11-05 10:00", 60, 10005, "completed", None, None, "2026-11-01"),
            ],
        )
        c.executemany(
            "INSERT INTO products VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, "SKU1", "Shampoo", 2, 1000, 2500, 5, 1),
                (2, "SKU2", "Gel", 10, 500, 1500, 5, 1),
                (3, "SKU3", "Spray", 0, 700, 1800, 0, 1),
                (4, "SKU4", "Old wax", 0, 300, 900, 5, 0),
            ],
        )
        c.executemany(
            "INSERT INTO charges VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, 1, 1, "Cut", 10000, 0, 1800, 11800, 11800, "paid", "2026-12-19", "2026-12-19"),
                (2, 2, None, "Color", 5000, 0, 900, 5900, 2000, "partial", "2026-11-19", "2026-11-01"),
                (3, 1, None, "Package", 10000, 0, 0, 10000, 0, "open", "2026-10-19", "2026-10-01"),
                (4, 3, None, "Cut", 5932, 0, 1068, 7000, 0, "open", None, "2026-12-01"),
                (5, 1, None, "Voided", 90000, 0, 9999, 99999, 0, "void", "2026-12-01", "2026-12-02"),
                (6, 2, None, "Trim", 2542, 0, 458, 3000, 0, "open", "2026-12-25", "2026-12-05"),
                (7, 3, None, "Old debt", 4000, 0, 0, 4000, 0, "open", "2026-08-01", "2026-07-20"),
                (8, 2, None, "Extra", 2000, 0, 0, 2000, 0, "open", "2026-11-18", "2026-11-18"),
            ],
        )
        c.executemany(
            "INSERT INTO payments VALUES (?,?,?,?,?)",
            [
                (1, 1, 11800, "card", "2026-12-19"),
                (2, 2, 2000, "cash", "2026-11-02"),
            ],
        )
        c.executemany(
            "INSERT INTO waitlist VALUES (?,?,?,?,?,?,?)",
            [
                (1, 1, 1, "2026-12-20", None, "waiting", "2026-12-19"),
                (2, 2, 2, "2026-12-21", None, "waiting", "2026-12-19"),
                (3, 3, 1, "2026-12-22", None, "offered", "2026-12-19"),
            ],
        )
        c.executemany(
            "INSERT INTO gift_cards VALUES (?,?,?,?,?,?)",
            [
                (1, "GC1", 1, 5000, 5000, 1),
                (2, "GC2", None, 2500, 10000, 1),
                (3, "GC3", 2, 9999, 9999, 0),
            ],
        )
        c.executemany(
            "INSERT INTO expenses VALUES (?,?,?,?,?)",
            [
                (1, "Supplies", 3000, "stock", "2026-12-03"),
                (2, "Rent part", 1000, "rent", "2026-11-15"),
            ],
        )
        c.commit()
        return self


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore().seed()

    def test_dashboard_hand_checked(self):
        d = reports.dashboard(self.store, "2026-12-19")
        self.assertEqual(
            d,
            {
                "date": "2026-12-19",
                "appointments_today": 4,
                "completed_today": 1,
                "cancelled_today": 1,
                "no_shows_today": 1,
                "revenue_today_cents": 11800,
                "outstanding_cents": 29900,
                "clients": 3,
                "active_stylists": 2,
                "low_stock_count": 2,
                "waitlist_waiting": 2,
                "gift_card_liability_cents": 7500,
            },
        )

    def test_dashboard_empty_day(self):
        d = reports.dashboard(self.store, "2026-12-25")
        self.assertEqual(d["appointments_today"], 0)
        self.assertEqual(d["revenue_today_cents"], 0)

    def test_dashboard_bad_date(self):
        with self.assertRaises(ValidationError):
            reports.dashboard(self.store, "19/12/2026")

    def test_dashboard_impossible_date(self):
        with self.assertRaises(ValidationError):
            reports.dashboard(self.store, "2026-02-30")

    def test_schedule_joined_and_ordered(self):
        rows = reports.schedule(self.store, "2026-12-18", "2026-12-19")
        self.assertEqual([r["id"] for r in rows], [5, 1, 2, 3, 4])
        self.assertEqual(rows[1]["client_name"], "Alice")
        self.assertEqual(rows[1]["stylist_name"], "Dana")
        self.assertEqual(rows[1]["service_name"], "Cut")
        self.assertEqual(rows[1]["station_name"], "Chair 1")

    def test_schedule_reversed_range(self):
        with self.assertRaises(ValidationError):
            reports.schedule(self.store, "2026-12-19", "2026-12-18")

    def test_schedule_missing_date(self):
        with self.assertRaises(ValidationError):
            reports.schedule(self.store, None, "2026-12-18")

    def test_arrears_buckets_and_balances(self):
        rows = reports.arrears(self.store, today="2026-12-19")
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(set(by_id), {2, 3, 4, 6, 7, 8})
        self.assertEqual(by_id[2]["balance_cents"], 3900)
        self.assertEqual((by_id[2]["days_overdue"], by_id[2]["bucket"]), (30, "1-30"))
        self.assertEqual((by_id[8]["days_overdue"], by_id[8]["bucket"]), (31, "31-60"))
        self.assertEqual((by_id[3]["days_overdue"], by_id[3]["bucket"]), (61, "61-90"))
        self.assertEqual(by_id[7]["bucket"], "90+")
        self.assertEqual((by_id[6]["days_overdue"], by_id[6]["bucket"]), (0, "current"))
        self.assertEqual((by_id[4]["days_overdue"], by_id[4]["bucket"]), (0, "current"))
        self.assertEqual(by_id[2]["client_name"], "Bob")

    def test_arrears_order_oldest_due_first_null_last(self):
        rows = reports.arrears(self.store, today="2026-12-19")
        self.assertEqual([r["id"] for r in rows], [7, 3, 8, 2, 6, 4])

    def test_commissions_december_hand_checked(self):
        rows = {
            r["stylist_name"]: r
            for r in reports.stylist_commissions(
                self.store, "2026-12-01", "2026-12-31"
            )
        }
        self.assertEqual(rows["Dana"]["completed_appointments"], 2)
        self.assertEqual(rows["Dana"]["service_revenue_cents"], 20005)
        self.assertEqual(rows["Dana"]["commission_cents"], 5001)  # 25% of 20005
        self.assertEqual(rows["Sam"]["service_revenue_cents"], 9999)
        self.assertEqual(rows["Sam"]["commission_cents"], 3333)  # 33.33%
        self.assertEqual(rows["Noa"]["commission_cents"], 0)

    def test_commission_half_up_rounding(self):
        rows = {
            r["stylist_name"]: r
            for r in reports.stylist_commissions(self.store)
        }
        # 10% of 10005 = 1000.5 -> 1001 (half-up money rounding).
        self.assertEqual(rows["Noa"]["commission_cents"], 1001)

    def test_commissions_reversed_range(self):
        with self.assertRaises(ValidationError):
            reports.stylist_commissions(self.store, "2026-12-31", "2026-12-01")

    def test_revenue_by_month_hand_checked(self):
        rows = {r["month"]: r for r in reports.revenue_by_month(self.store)}
        self.assertEqual(rows["2026-12"]["charges_cents"], 21800)  # void excluded
        self.assertEqual(rows["2026-12"]["payments_cents"], 11800)
        self.assertEqual(rows["2026-12"]["expenses_cents"], 3000)
        self.assertEqual(rows["2026-12"]["net_cents"], 8800)
        self.assertEqual(rows["2026-11"]["charges_cents"], 7900)
        self.assertEqual(rows["2026-11"]["net_cents"], 1000)
        self.assertEqual(rows["2026-10"]["charges_cents"], 10000)
        self.assertEqual(rows["2026-07"]["charges_cents"], 4000)
        self.assertEqual(
            [r["month"] for r in reports.revenue_by_month(self.store)],
            sorted(rows),
        )

    def test_client_statement_hand_checked(self):
        st = reports.client_statement(self.store, 1)
        self.assertEqual(st["client"]["name"], "Alice")
        self.assertEqual(st["total_charged_cents"], 21800)  # void excluded
        self.assertEqual(st["total_paid_cents"], 11800)
        self.assertEqual(st["balance_cents"], 10000)
        balances = {c["id"]: c["balance_cents"] for c in st["charges"]}
        self.assertEqual(balances[1], 0)
        self.assertEqual(balances[3], 10000)
        self.assertEqual(len(st["appointments"]), 3)
        self.assertEqual(len(st["payments"]), 1)

    def test_client_statement_missing(self):
        with self.assertRaises(NotFoundError):
            reports.client_statement(self.store, 999)

    def test_client_statement_bad_id_type(self):
        with self.assertRaises(ValidationError):
            reports.client_statement(self.store, "1")

    def test_low_stock(self):
        rows = reports.low_stock(self.store)
        self.assertEqual([r["sku"] for r in rows], ["SKU3", "SKU1"])

    def test_package_balances_all(self):
        rows = {r["id"]: r for r in reports.package_balances(self.store)}
        self.assertEqual(rows[1]["remaining_sessions"], 7)
        self.assertFalse(rows[1]["expired"])
        self.assertEqual(rows[2]["remaining_sessions"], 0)
        self.assertTrue(rows[2]["expired"])
        self.assertFalse(rows[3]["expired"])  # no expiry date

    def test_package_balances_filtered(self):
        rows = reports.package_balances(self.store, client_id=1)
        self.assertEqual({r["id"] for r in rows}, {1, 2})
        self.assertEqual(rows[0]["client_name"], "Alice")

    def test_no_show_report(self):
        rows = {r["client_name"]: r for r in reports.no_show_report(self.store)}
        self.assertEqual(rows["Alice"]["no_show_count"], 1)
        self.assertEqual(rows["Alice"]["completed_count"], 2)
        self.assertAlmostEqual(rows["Alice"]["no_show_rate"], 1 / 3, places=3)
        self.assertEqual(rows["Bob"]["cancelled_count"], 1)
        self.assertEqual(rows["Bob"]["no_show_rate"], 0.0)
        self.assertEqual(rows["Carol"]["no_show_rate"], 0.0)
        self.assertEqual(reports.no_show_report(self.store)[0]["client_name"], "Alice")

    def test_utilization_december(self):
        rows = {
            r["stylist_name"]: r
            for r in reports.utilization(self.store, "2026-12-01", "2026-12-31")
        }
        self.assertEqual(rows["Dana"]["booked_minutes"], 120)  # cancelled excluded
        self.assertEqual(rows["Dana"]["completed_count"], 2)
        self.assertEqual(rows["Sam"]["booked_minutes"], 120)  # 90 scheduled + 30 done
        self.assertEqual(rows["Sam"]["completed_count"], 1)
        self.assertEqual(rows["Noa"]["booked_minutes"], 0)

    def test_utilization_bad_range(self):
        with self.assertRaises(ValidationError):
            reports.utilization(self.store, "2026-12-31", "2026-12-01")

    def test_profit_summary_december(self):
        p = reports.profit_summary(self.store, "2026-12-01", "2026-12-31")
        self.assertEqual(p["payments_cents"], 11800)
        self.assertEqual(p["expenses_cents"], 3000)
        self.assertEqual(p["net_cents"], 8800)
        self.assertEqual(p["vat_collected_cents"], 3326)  # 1800+1068+458, void out

    def test_profit_summary_all_time(self):
        p = reports.profit_summary(self.store)
        self.assertEqual(p["payments_cents"], 13800)
        self.assertEqual(p["expenses_cents"], 4000)
        self.assertEqual(p["net_cents"], 9800)

    def test_profit_summary_bad_date(self):
        with self.assertRaises(ValidationError):
            reports.profit_summary(self.store, "Dec 2026", None)

    def test_reports_on_empty_database(self):
        empty = FakeStore()
        d = reports.dashboard(empty, "2026-12-19")
        self.assertEqual(d["clients"], 0)
        self.assertEqual(d["outstanding_cents"], 0)
        self.assertEqual(reports.revenue_by_month(empty), [])
        self.assertEqual(reports.arrears(empty), [])
        self.assertEqual(reports.low_stock(empty), [])


class CsvTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore().seed()

    def test_export_header_and_rows(self):
        text = io_csv.export_csv(self.store, "clients")
        lines = text.strip().split("\n")
        self.assertEqual(lines[0], "id,name,phone,email,notes,birthday,active,created_at")
        self.assertEqual(len(lines), 4)
        self.assertIn("Alice", lines[1])

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.store, "clients; DROP TABLE clients")

    def test_export_formula_injection_protection(self):
        self.store.conn.execute(
            "INSERT INTO clients VALUES (9,'=2+5','-123','@evil','+cmd',NULL,1,NULL)"
        )
        self.store.conn.execute(
            "INSERT INTO clients VALUES (10,?,NULL,NULL,NULL,NULL,1,NULL)",
            ("\t=cmd",),
        )
        self.store.conn.commit()
        text = io_csv.export_csv(self.store, "clients")
        self.assertIn("'=2+5", text)
        self.assertIn("'-123", text)
        self.assertIn("'@evil", text)
        self.assertIn("'+cmd", text)
        self.assertIn("'\t=cmd", text)

    def test_export_negative_integer_not_prefixed(self):
        text = io_csv.export_csv(self.store, "stock_movements")
        self.store.conn.execute(
            "INSERT INTO stock_movements VALUES (1,1,-5,'sale','2026-12-19')"
        )
        self.store.conn.commit()
        text = io_csv.export_csv(self.store, "stock_movements")
        self.assertIn(",-5,", text)
        self.assertNotIn("'-5", text)

    def test_export_null_is_empty_cell(self):
        text = io_csv.export_csv(self.store, "clients")
        bob = [line for line in text.splitlines() if "Bob" in line][0]
        self.assertIn(",,", bob)  # notes/birthday nulls

    def test_import_basic_and_types(self):
        count = io_csv.import_csv(
            self.store, "expenses",
            "description,amount_cents,category,spent_on\n"
            "Towels,1500,supplies,2026-12-20\n",
        )
        self.assertEqual(count, 1)
        row = self.store.conn.execute(
            "SELECT amount_cents FROM expenses WHERE description='Towels'"
        ).fetchone()
        self.assertEqual(row[0], 1500)

    def test_import_subset_header_and_empty_is_null(self):
        io_csv.import_csv(self.store, "stations", "name,active\nChair 9,\n")
        row = self.store.conn.execute(
            "SELECT active FROM stations WHERE name='Chair 9'"
        ).fetchone()
        self.assertIsNone(row[0])

    def test_import_strips_formula_protection_round_trip(self):
        io_csv.import_csv(
            self.store, "clients", "id,name,notes\n50,'=2+5,'+cmd\n"
        )
        row = self.store.conn.execute(
            "SELECT name, notes FROM clients WHERE id=50"
        ).fetchone()
        self.assertEqual(tuple(row), ("=2+5", "+cmd"))

    def test_import_unknown_table(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "secrets", "id\n1\n")

    def test_import_unknown_column(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", "id,password\n1,x\n")

    def test_import_duplicate_header(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", "id,id\n1,2\n")

    def test_import_ragged_row(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", "id,name\n1\n")

    def test_import_bad_integer(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "products", "id,stock\n9,many\n")

    def test_import_empty_text(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", "  \n")

    def test_import_rollback_on_duplicate_pk(self):
        before = self.store.conn.execute(
            "SELECT COUNT(*) FROM stations"
        ).fetchone()[0]
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "stations", "id,name\n50,New chair\n1,Duplicate\n"
            )
        after = self.store.conn.execute(
            "SELECT COUNT(*) FROM stations"
        ).fetchone()[0]
        self.assertEqual(before, after)

    def test_import_row_bound(self):
        text = "name\n" + "\n".join(f"Chair {i}" for i in range(10001)) + "\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "stations", text)

    def test_import_cell_length_bound(self):
        text = "name\n" + ("x" * 10001) + "\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "stations", text)

    def test_csv_export_import_round_trip(self):
        text = io_csv.export_csv(self.store, "products")
        other = FakeStore()
        count = io_csv.import_csv(other, "products", text)
        self.assertEqual(count, 4)
        self.assertEqual(io_csv.export_csv(other, "products"), text)


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore().seed()

    def test_snapshot_round_trip(self):
        text = io_csv.export_snapshot(self.store)
        other = FakeStore()
        counts = io_csv.import_snapshot(other, text)
        self.assertEqual(counts["clients"], 3)
        self.assertEqual(counts["appointments"], 7)
        self.assertEqual(counts["charges"], 8)
        self.assertEqual(
            reports.dashboard(other, "2026-12-19"),
            reports.dashboard(self.store, "2026-12-19"),
        )
        self.assertEqual(io_csv.export_snapshot(other), text)

    def test_snapshot_replaces_existing_data(self):
        self.store.conn.execute(
            "INSERT INTO stations VALUES (99,'Extra chair',1)"
        )
        self.store.conn.commit()
        counts = io_csv.import_snapshot(
            self.store, json.dumps({"stations": [{"id": 1, "name": "Only", "active": 1}]})
        )
        self.assertEqual(counts["stations"], 1)
        self.assertEqual(counts["clients"], 0)  # absent table emptied
        names = [
            r[0] for r in self.store.conn.execute("SELECT name FROM stations")
        ]
        self.assertEqual(names, ["Only"])

    def test_snapshot_unknown_table_rolls_back(self):
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, json.dumps({"secrets": []}))
        count = self.store.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        self.assertEqual(count, 3)

    def test_snapshot_unknown_column_rolls_back(self):
        bad = json.dumps({"clients": [{"id": 1, "name": "X", "password": "y"}]})
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, bad)
        count = self.store.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        self.assertEqual(count, 3)

    def test_snapshot_fk_violation_rolls_back(self):
        bad = json.dumps(
            {
                "appointments": [
                    {"id": 1, "client_id": 999, "status": "scheduled"}
                ]
            }
        )
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, bad)
        count = self.store.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        self.assertEqual(count, 3)

    def test_snapshot_invalid_json(self):
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, "{not json")

    def test_snapshot_not_an_object(self):
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, json.dumps([1, 2, 3]))

    def test_snapshot_bool_is_not_an_integer(self):
        bad = json.dumps({"stations": [{"id": 1, "name": "X", "active": True}]})
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, bad)

    def test_snapshot_text_column_rejects_number(self):
        bad = json.dumps({"stations": [{"id": 1, "name": 42, "active": 1}]})
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.store, bad)

    def test_snapshot_preserves_nulls_and_ints(self):
        data = json.loads(io_csv.export_snapshot(self.store))
        bob = [c for c in data["clients"] if c["name"] == "Bob"][0]
        self.assertIsNone(bob["birthday"])
        self.assertIsInstance(bob["active"], int)


if __name__ == "__main__":
    unittest.main()
