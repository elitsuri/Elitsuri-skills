"""Tests for hoteldesk.reports and hoteldesk.io_csv.

A small in-memory fake store/service implements the SPEC interfaces so
these tests run standalone; one guarded integration test exercises the
real store/services modules when they are present.  All expected report
figures below were computed by hand from the seed data.
"""

import csv
import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoteldesk import io_csv, reports  # noqa: E402


SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE room_types (id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE COLLATE NOCASE, capacity INTEGER, base_rate_cents INTEGER,
    description TEXT DEFAULT '', created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, room_type_id INTEGER,
    number TEXT UNIQUE COLLATE NOCASE, floor INTEGER DEFAULT 0,
    status TEXT DEFAULT 'clean', notes TEXT DEFAULT '',
    created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE rate_rules (id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_type_id INTEGER, name TEXT, start_date TEXT, end_date TEXT,
    nightly_rate_cents INTEGER, priority INTEGER DEFAULT 0,
    created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE guests (id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT,
    email TEXT DEFAULT '', phone TEXT DEFAULT '', country TEXT DEFAULT '',
    notes TEXT DEFAULT '', created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE reservations (id INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_id INTEGER, room_id INTEGER, check_in TEXT, check_out TEXT,
    adults INTEGER DEFAULT 1, children INTEGER DEFAULT 0,
    status TEXT DEFAULT 'reserved', channel TEXT DEFAULT 'direct',
    total_room_cents INTEGER DEFAULT 0, tax_cents INTEGER DEFAULT 0,
    deposit_cents INTEGER DEFAULT 0, cancellation_fee_cents INTEGER DEFAULT 0,
    first_night_cents INTEGER DEFAULT 0,
    notes TEXT DEFAULT '', created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE charges (id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER, kind TEXT, description TEXT DEFAULT '',
    amount_cents INTEGER, charge_date TEXT, voided INTEGER DEFAULT 0,
    created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER, amount_cents INTEGER, method TEXT,
    paid_date TEXT, reference TEXT DEFAULT '', voided INTEGER DEFAULT 0,
    created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE housekeeping_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER, reservation_id INTEGER, task_date TEXT,
    status TEXT DEFAULT 'pending', assignee TEXT DEFAULT '',
    notes TEXT DEFAULT '', created_at TEXT DEFAULT '2026-01-01 00:00:00');
CREATE TABLE maintenance_tickets (id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER, title TEXT, priority TEXT DEFAULT 'normal',
    status TEXT DEFAULT 'open', reported_date TEXT,
    resolved_date TEXT DEFAULT '', notes TEXT DEFAULT '',
    created_at TEXT DEFAULT '2026-01-01 00:00:00');
"""


class FakeStore:
    """Minimal Store stand-in: all/one/execute/transaction."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.isolation_level = None
        self.conn.executescript(SCHEMA)
        self._depth = 0
        for key, value in (("property_name", "My Hotel"),
                           ("currency", "USD"), ("tax_bp", "0")):
            self.execute("INSERT INTO settings VALUES (?, ?)", (key, value))

    def all(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    @contextmanager
    def transaction(self):
        self._depth += 1
        if self._depth == 1:
            self.conn.execute("BEGIN IMMEDIATE")
        else:
            self.conn.execute(f"SAVEPOINT sp{self._depth}")
        try:
            yield
        except Exception:
            if self._depth == 1:
                self.conn.execute("ROLLBACK")
            else:
                self.conn.execute(f"ROLLBACK TO sp{self._depth}")
            raise
        else:
            if self._depth == 1:
                self.conn.execute("COMMIT")
            else:
                self.conn.execute(f"RELEASE sp{self._depth}")
        finally:
            self._depth -= 1

    def close(self):
        self.conn.close()


class FakeService:
    """Minimal HotelService stand-in with SPEC nightly-rate semantics."""

    def __init__(self, store):
        self.store = store

    def nightly_rate_cents(self, room_type_id, night_date):
        row = self.store.one(
            "SELECT nightly_rate_cents FROM rate_rules WHERE room_type_id = ? "
            "AND start_date <= ? AND end_date >= ? "
            "ORDER BY priority DESC, id DESC LIMIT 1",
            (room_type_id, night_date, night_date),
        )
        if row is not None:
            return int(row["nightly_rate_cents"])
        row = self.store.one(
            "SELECT base_rate_cents FROM room_types WHERE id = ?", (room_type_id,)
        )
        return int(row["base_rate_cents"])


def seed(store):
    """Hand-checked scenario, January 2026.

    Room types: Standard 100.00/night, Deluxe 200.00/night with a
    low-priority January rule at 210.00 and a high-priority rule for
    2026-01-03 only at 250.00.  Rooms 101/102 Standard, 201/202 Deluxe.
    """
    ex = store.execute
    ex("INSERT INTO room_types (id, name, capacity, base_rate_cents) "
       "VALUES (1, 'Standard', 2, 10000)")
    ex("INSERT INTO room_types (id, name, capacity, base_rate_cents) "
       "VALUES (2, 'Deluxe', 3, 20000)")
    ex("INSERT INTO rate_rules (id, room_type_id, name, start_date, end_date,"
       " nightly_rate_cents, priority) VALUES "
       "(1, 2, 'January', '2026-01-01', '2026-01-31', 21000, 1)")
    ex("INSERT INTO rate_rules (id, room_type_id, name, start_date, end_date,"
       " nightly_rate_cents, priority) VALUES "
       "(2, 2, 'Peak day', '2026-01-03', '2026-01-03', 25000, 10)")
    for room_id, type_id, number, status in (
        (1, 1, "101", "clean"), (2, 1, "102", "dirty"),
        (3, 2, "201", "clean"), (4, 2, "202", "cleaning"),
    ):
        ex("INSERT INTO rooms (id, room_type_id, number, floor, status) "
           "VALUES (?, ?, ?, 1, ?)", (room_id, type_id, number, status))
    for guest_id, name in enumerate(
        ("Alice", "Bob", "Carol", "Dave", "Eve", "Frank", "Grace"), start=1
    ):
        ex("INSERT INTO guests (id, full_name) VALUES (?, ?)", (guest_id, name))
    reservations = (
        # id, guest, room, in, out, status, channel, total_room
        (1, 1, 1, "2026-01-01", "2026-01-03", "checked_out", "direct", 20000),
        (2, 2, 3, "2026-01-02", "2026-01-04", "checked_in", "ota", 46000),
        (3, 3, 2, "2026-01-03", "2026-01-05", "reserved", "direct", 20000),
        (4, 5, 2, "2026-01-01", "2026-01-02", "cancelled", "direct", 10000),
        (5, 6, 1, "2026-01-02", "2026-01-03", "no_show", "phone", 10000),
        (6, 4, 4, "2026-01-02", "2026-01-03", "checked_in", "phone", 21000),
        (7, 7, 1, "2025-12-28", "2025-12-30", "checked_out", "direct", 20000),
        (8, 5, 2, "2025-12-20", "2025-12-21", "checked_out", "ota", 10000),
    )
    for row in reservations:
        ex("INSERT INTO reservations (id, guest_id, room_id, check_in, "
           "check_out, status, channel, total_room_cents) "
           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    charges = (
        (1, 1, "room", 20000, "2026-01-01", 0),
        (2, 1, "tax", 2000, "2026-01-01", 0),
        (3, 1, "minibar", 5000, "2026-01-02", 1),   # voided: ignored
        (4, 7, "room", 12000, "2025-12-28", 0),
        (5, 8, "room", 10000, "2025-12-20", 0),
    )
    for row in charges:
        ex("INSERT INTO charges (id, reservation_id, kind, amount_cents, "
           "charge_date, voided) VALUES (?, ?, ?, ?, ?, ?)", row)
    payments = (
        (1, 1, 15000, "card", "2026-01-03", 0),
        (2, 1, 7000, "card", "2026-01-03", 1),      # voided: ignored
        (3, 2, 5000, "card", "2026-01-02", 0),
        (4, 7, 6000, "cash", "2025-12-30", 0),
        (5, 3, 9999, "transfer", "2026-01-20", 0),  # after dashboard date
        (6, 8, 12000, "card", "2025-12-21", 0),     # overpaid stay
    )
    for row in payments:
        ex("INSERT INTO payments (id, reservation_id, amount_cents, method, "
           "paid_date, voided) VALUES (?, ?, ?, ?, ?, ?)", row)
    for task_id, room_id, task_date, status in (
        (1, 2, "2026-01-03", "pending"),
        (2, 1, "2026-01-02", "pending"),   # overdue on Jan 3
        (3, 3, "2026-01-04", "pending"),   # future
        (4, 4, "2026-01-03", "done"),
        (5, 1, "2026-01-03", "in_progress"),
    ):
        ex("INSERT INTO housekeeping_tasks (id, room_id, task_date, status) "
           "VALUES (?, ?, ?, ?)", (task_id, room_id, task_date, status))
    for ticket_id, status in ((1, "open"), (2, "in_progress"), (3, "resolved")):
        ex("INSERT INTO maintenance_tickets (id, room_id, title, status, "
           "reported_date, resolved_date) VALUES (?, 1, 'Fix tap', ?, "
           "'2026-01-01', ?)",
           (ticket_id, status, "2026-01-02" if status == "resolved" else ""))


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        seed(self.store)
        self.service = FakeService(self.store)

    def tearDown(self):
        self.store.close()

    # -- dashboard ------------------------------------------------------
    def test_dashboard_counts(self):
        dash = reports.dashboard(self.service, "2026-01-03")
        self.assertEqual(dash["date"], "2026-01-03")
        self.assertEqual(dash["total_rooms"], 4)
        # Bob (checked in) + Carol (reserved) cover Jan 3; Dave leaves.
        self.assertEqual(dash["occupied_tonight"], 2)
        self.assertEqual(dash["arrivals"], 1)
        self.assertEqual(dash["departures"], 1)
        self.assertEqual(dash["dirty_rooms"], 1)
        self.assertEqual(dash["open_maintenance"], 2)  # open + in_progress
        self.assertEqual(dash["pending_housekeeping"], 3)

    def test_dashboard_money(self):
        dash = reports.dashboard(self.service, "2026-01-03")
        # Jan payments to date: 15000 (Jan 3) + 5000 (Jan 2); the voided
        # 7000, December payments, and Jan 20 payment are excluded.
        self.assertEqual(dash["revenue_mtd_cents"], 20000)
        # Alice owes 22000-15000=7000, Grace 12000-6000=6000; Eve overpaid.
        self.assertEqual(dash["arrears_cents"], 13000)

    def test_dashboard_lists(self):
        dash = reports.dashboard(self.service, "2026-01-03")
        self.assertEqual([r["guest_name"] for r in dash["arrivals_list"]],
                         ["Carol"])
        self.assertEqual(dash["arrivals_list"][0]["room_number"], "102")
        self.assertEqual([r["guest_name"] for r in dash["departures_list"]],
                         ["Dave"])
        self.assertEqual(dash["departures_list"][0]["room_number"], "202")

    def test_dashboard_checkout_day_not_occupied(self):
        # Jan 5: Carol checks out that day, so nobody covers the night.
        dash = reports.dashboard(self.service, "2026-01-05")
        self.assertEqual(dash["occupied_tonight"], 0)
        self.assertEqual(dash["arrivals"], 0)

    def test_dashboard_default_date_is_today(self):
        dash = reports.dashboard(self.service)
        self.assertEqual(dash["date"], date.today().isoformat())

    def test_dashboard_empty_property(self):
        empty = FakeService(FakeStore())
        dash = reports.dashboard(empty, "2026-01-03")
        self.assertEqual(dash["total_rooms"], 0)
        self.assertEqual(dash["occupied_tonight"], 0)
        self.assertEqual(dash["revenue_mtd_cents"], 0)
        self.assertEqual(dash["arrears_cents"], 0)
        self.assertEqual(dash["arrivals_list"], [])

    def test_dashboard_bad_date(self):
        with self.assertRaises(reports.ValidationError):
            reports.dashboard(self.service, "03/01/2026")
        with self.assertRaises(reports.ValidationError):
            reports.dashboard(self.service, "2026-02-30")

    # -- occupancy --------------------------------------------------------
    def test_occupancy_per_day(self):
        report = reports.occupancy_report(
            self.service, "2026-01-01", "2026-01-03")
        days = report["days"]
        self.assertEqual([d["date"] for d in days],
                         ["2026-01-01", "2026-01-02", "2026-01-03"])
        # Jan 1: Alice only. Jan 2: Alice+Bob+Dave (no-show Frank and
        # cancelled Eve excluded). Jan 3: Bob+Carol.
        self.assertEqual([d["rooms_sold"] for d in days], [1, 3, 2])
        self.assertEqual([d["rooms_total"] for d in days], [4, 4, 4])
        self.assertEqual([d["occupancy_bp"] for d in days],
                         [2500, 7500, 5000])
        # Revenue recomputed nightly: Jan1 10000; Jan2 10000+21000+21000;
        # Jan3 peak Deluxe 25000 + Standard 10000.
        self.assertEqual([d["room_revenue_cents"] for d in days],
                         [10000, 52000, 35000])

    def test_occupancy_totals_adr_revpar(self):
        report = reports.occupancy_report(
            self.service, "2026-01-01", "2026-01-03")
        totals = report["totals"]
        self.assertEqual(totals["room_nights_sold"], 6)
        self.assertEqual(totals["room_nights_available"], 12)
        self.assertEqual(totals["occupancy_bp"], 5000)
        self.assertEqual(totals["room_revenue_cents"], 97000)
        self.assertEqual(totals["adr_cents"], 16167)     # 97000/6, half up
        self.assertEqual(totals["revpar_cents"], 8083)   # 97000/12, half up
        # Flattened mirrors for CLI/web consumers.
        self.assertEqual(report["adr_cents"], 16167)
        self.assertEqual(report["rows"], report["days"])

    def test_occupancy_single_day(self):
        report = reports.occupancy_report(
            self.service, "2026-01-03", "2026-01-03")
        self.assertEqual(len(report["days"]), 1)
        self.assertEqual(report["totals"]["adr_cents"], 17500)   # 35000/2
        self.assertEqual(report["totals"]["revpar_cents"], 8750)  # 35000/4

    def test_occupancy_no_sales(self):
        report = reports.occupancy_report(
            self.service, "2026-03-01", "2026-03-02")
        self.assertEqual(report["totals"]["room_nights_sold"], 0)
        self.assertEqual(report["totals"]["adr_cents"], 0)
        self.assertEqual(report["totals"]["revpar_cents"], 0)
        self.assertEqual(report["totals"]["occupancy_bp"], 0)

    def test_occupancy_empty_property_no_division_by_zero(self):
        empty = FakeService(FakeStore())
        report = reports.occupancy_report(empty, "2026-01-01", "2026-01-02")
        self.assertEqual(report["totals"]["room_nights_available"], 0)
        self.assertEqual(report["totals"]["occupancy_bp"], 0)
        self.assertEqual(report["totals"]["revpar_cents"], 0)

    def test_occupancy_range_validation(self):
        with self.assertRaises(reports.ValidationError):
            reports.occupancy_report(self.service, "2026-01-03", "2026-01-01")
        with self.assertRaises(reports.ValidationError):
            reports.occupancy_report(self.service, "2026-01-01", "2027-01-02")
        with self.assertRaises(reports.ValidationError):
            reports.occupancy_report(self.service, "not-a-date", "2026-01-01")

    def test_occupancy_max_range_366_days_allowed(self):
        report = reports.occupancy_report(
            self.service, "2024-01-01", "2024-12-31")  # leap year
        self.assertEqual(len(report["days"]), 366)

    def test_occupancy_clips_stay_to_range(self):
        # Bob stays Jan 2-4; a Jan 4-only report sees his last night at
        # the January Deluxe rate of 21000, Carol's second night 10000.
        report = reports.occupancy_report(
            self.service, "2026-01-04", "2026-01-04")
        self.assertEqual(report["days"][0]["rooms_sold"], 1)  # Carol only
        self.assertEqual(report["days"][0]["room_revenue_cents"], 10000)

    def test_reports_accept_bare_store(self):
        # Without a service, nightly rates come from direct SQL with the
        # same priority rules, so totals must match the service path.
        report = reports.occupancy_report(self.store, "2026-01-01", "2026-01-03")
        self.assertEqual(report["totals"]["room_revenue_cents"], 97000)
        dash = reports.dashboard(self.store, "2026-01-03")
        self.assertEqual(dash["occupied_tonight"], 2)

    # -- revenue by room type / channel mix -------------------------------
    def test_revenue_by_room_type(self):
        rows = reports.revenue_by_room_type(
            self.service, "2026-01-01", "2026-01-03")
        self.assertEqual(rows, [
            {"room_type_id": 2, "name": "Deluxe", "room_nights": 3,
             "revenue_cents": 67000},   # Bob 21000+25000, Dave 21000
            {"room_type_id": 1, "name": "Standard", "room_nights": 3,
             "revenue_cents": 30000},   # Alice x2, Carol x1
        ])

    def test_revenue_by_room_type_includes_zero_types(self):
        rows = reports.revenue_by_room_type(
            self.service, "2026-03-01", "2026-03-31")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["revenue_cents"] == 0 for r in rows))
        self.assertTrue(all(r["room_nights"] == 0 for r in rows))

    def test_channel_mix(self):
        rows = reports.channel_mix(self.service, "2026-01-01", "2026-01-03")
        self.assertEqual(rows, [
            {"channel": "direct", "reservations": 2,
             "room_revenue_cents": 40000},  # Alice + Carol
            {"channel": "ota", "reservations": 1,
             "room_revenue_cents": 46000},  # Bob
            {"channel": "phone", "reservations": 1,
             "room_revenue_cents": 21000},  # Dave; no-show Frank excluded
        ])

    def test_channel_mix_empty_range(self):
        self.assertEqual(
            reports.channel_mix(self.service, "2026-03-01", "2026-03-31"), [])

    def test_channel_mix_range_validation(self):
        with self.assertRaises(reports.ValidationError):
            reports.channel_mix(self.service, "2026-01-02", "2026-01-01")

    # -- arrears / housekeeping -------------------------------------------
    def test_arrears_sorted_desc(self):
        self.assertEqual(reports.arrears(self.service), [
            {"reservation_id": 1, "guest_name": "Alice", "room_number": "101",
             "check_out": "2026-01-03", "balance_cents": 7000},
            {"reservation_id": 7, "guest_name": "Grace", "room_number": "101",
             "check_out": "2025-12-30", "balance_cents": 6000},
        ])

    def test_arrears_excludes_overpaid_and_active(self):
        ids = [row["reservation_id"] for row in reports.arrears(self.service)]
        self.assertNotIn(8, ids)  # overpaid checked-out stay
        self.assertNotIn(2, ids)  # checked in, not checked out

    def test_housekeeping_board(self):
        board = reports.housekeeping_board(self.service, "2026-01-03")
        self.assertEqual([r["room_number"] for r in board],
                         ["101", "102", "201", "202"])
        by_number = {r["room_number"]: r for r in board}
        self.assertEqual(by_number["102"]["status"], "dirty")
        # Overdue Jan 2 task still shows on Jan 3; future Jan 4 does not;
        # done and in-progress tasks are not pending.
        self.assertEqual(by_number["101"]["pending_task_count"], 1)
        self.assertEqual(by_number["101"]["pending_tasks"][0]["task_date"],
                         "2026-01-02")
        self.assertEqual(by_number["102"]["pending_task_count"], 1)
        self.assertEqual(by_number["201"]["pending_task_count"], 0)
        self.assertEqual(by_number["202"]["pending_task_count"], 0)

    def test_housekeeping_board_bad_date(self):
        with self.assertRaises(reports.ValidationError):
            reports.housekeeping_board(self.service, "2026-13-01")


class CsvExportTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        seed(self.store)
        self.service = FakeService(self.store)

    def tearDown(self):
        self.store.close()

    def test_export_header_and_rows(self):
        text = io_csv.export_table(self.store, "room_types")
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["id", "name", "capacity",
                                   "base_rate_cents", "description",
                                   "created_at"])
        self.assertEqual(rows[1][:4], ["1", "Standard", "2", "10000"])
        self.assertEqual(len(rows), 3)

    def test_export_settings_ordered_by_key(self):
        rows = list(csv.reader(io.StringIO(
            io_csv.export_table(self.store, "settings"))))
        self.assertEqual([r[0] for r in rows[1:]],
                         ["currency", "property_name", "tax_bp"])

    def test_export_accepts_service(self):
        self.assertEqual(io_csv.export_table(self.service, "guests"),
                         io_csv.export_table(self.store, "guests"))

    def test_export_unknown_table(self):
        with self.assertRaises(io_csv.ValidationError):
            io_csv.export_table(self.store, "sqlite_master")
        with self.assertRaises(io_csv.ValidationError):
            io_csv.export_table(self.store, "guests; DROP TABLE guests")

    def test_formula_injection_guard(self):
        dangerous = ["=2+2", "+cmd", "-cmd", "@cmd", "\t=cmd", "\r=cmd",
                     " =cmd"]
        for index, notes in enumerate(dangerous):
            self.store.execute(
                "INSERT INTO guests (full_name, notes) VALUES (?, ?)",
                (f"Guest {index}", notes))
        text = io_csv.export_table(self.store, "guests")
        for notes in dangerous:
            self.assertIn("'" + notes, text)
        # A normal note is untouched.
        self.store.execute(
            "INSERT INTO guests (full_name, notes) VALUES ('Zoe', 'late arrival')")
        self.assertIn("late arrival", io_csv.export_table(self.store, "guests"))
        self.assertNotIn("'late arrival",
                         io_csv.export_table(self.store, "guests"))

    def test_negative_amount_not_guarded(self):
        self.store.execute(
            "INSERT INTO charges (reservation_id, kind, amount_cents, "
            "charge_date) VALUES (1, 'other', -500, '2026-01-02')")
        text = io_csv.export_table(self.store, "charges")
        self.assertIn(",-500,", text)
        self.assertNotIn("'-500", text)

    def test_export_none_as_empty(self):
        text = io_csv.export_table(self.store, "housekeeping_tasks")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(rows[0]["reservation_id"], "")


class CsvImportTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        seed(self.store)
        self.service = FakeService(self.store)

    def tearDown(self):
        self.store.close()

    def count(self, table):
        return self.store.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]

    def test_round_trip_all_tables(self):
        exported = {table: io_csv.export_table(self.store, table)
                    for table in io_csv.TABLES}
        fresh = FakeStore()
        try:
            for table in io_csv.TABLES:
                result = io_csv.import_table(FakeService(fresh), table,
                                             exported[table])
                self.assertEqual(result["errors"], [], table)
                self.assertGreater(result["inserted"], 0, table)
            for table in io_csv.TABLES:
                self.assertEqual(io_csv.export_table(fresh, table),
                                 exported[table], table)
        finally:
            fresh.close()

    def test_formula_round_trip(self):
        self.store.execute(
            "INSERT INTO guests (full_name, notes) VALUES ('Mallory', '=SUM(A1:A2)')")
        text = io_csv.export_table(self.store, "guests")
        self.assertIn("'=SUM(A1:A2)", text)
        fresh = FakeStore()
        try:
            result = io_csv.import_table(fresh, "guests", text)
            self.assertEqual(result["errors"], [])
            row = fresh.one(
                "SELECT notes FROM guests WHERE full_name = 'Mallory'")
            self.assertEqual(row["notes"], "=SUM(A1:A2)")
        finally:
            fresh.close()

    def test_apostrophe_name_preserved(self):
        text = ("full_name,email,phone,country,notes\n"
                "O'Brien,,,,\n")
        result = io_csv.import_table(self.service, "guests", text)
        self.assertEqual(result["inserted"], 1)
        row = self.store.one(
            "SELECT full_name FROM guests WHERE full_name LIKE 'O%'")
        self.assertEqual(row["full_name"], "O'Brien")

    def test_atomic_failure_inserts_nothing(self):
        before = self.count("guests")
        text = ("full_name,email,phone,country,notes\n"
                "Good One,good@example.com,,,\n"
                "Bad One,not-an-email,,,\n"
                "Good Two,good2@example.com,,,\n")
        result = io_csv.import_table(self.service, "guests", text)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped"], 3)
        self.assertTrue(any("row 3" in e for e in result["errors"]))
        self.assertEqual(self.count("guests"), before)

    def test_header_missing_unknown_duplicate(self):
        missing = io_csv.import_table(self.service, "guests", "full_name\nZoe\n")
        self.assertEqual(missing["inserted"], 0)
        self.assertTrue(any("missing" in e for e in missing["errors"]))
        unknown = io_csv.import_table(
            self.service, "guests",
            "full_name,email,phone,country,notes,password\nZoe,,,,,x\n")
        self.assertTrue(any("unknown" in e for e in unknown["errors"]))
        duplicate = io_csv.import_table(
            self.service, "guests",
            "full_name,full_name,email,phone,country,notes\nZoe,Zoe,,,,\n")
        self.assertTrue(any("duplicate" in e for e in duplicate["errors"]))

    def test_empty_file_and_wrong_field_count(self):
        self.assertTrue(io_csv.import_table(self.service, "guests", "")["errors"])
        result = io_csv.import_table(
            self.service, "guests",
            "full_name,email,phone,country,notes\nOnly,Two\n")
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("fields" in e for e in result["errors"]))

    def test_defaults_and_shuffled_header(self):
        text = ("notes,status,floor,number,room_type_id\n"
                ",,,301,1\n")
        result = io_csv.import_table(self.service, "rooms", text)
        self.assertEqual(result["errors"], [])
        row = self.store.one("SELECT * FROM rooms WHERE number = '301'")
        self.assertEqual(row["floor"], 0)
        self.assertEqual(row["status"], "clean")

    def test_bom_and_blank_lines(self):
        text = ("\ufefffull_name,email,phone,country,notes\n"
                "\nZoe,,,,\n\n")
        result = io_csv.import_table(self.service, "guests", text)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["skipped"], 2)

    def test_bad_values_rejected(self):
        cases = [
            ("room_types", "name,capacity,base_rate_cents,description\n"
                           "Tiny,0,1000,\n"),                      # capacity
            ("room_types", "name,capacity,base_rate_cents,description\n"
                           "Tiny,1,-5,\n"),                        # negative rate
            ("room_types", "name,capacity,base_rate_cents,description\n"
                           "Tiny,1,10.50,\n"),                     # float cents
            ("rooms", "room_type_id,number,floor,status,notes\n"
                      "1,999,0,sparkling,\n"),                     # bad choice
            ("guests", "full_name,email,phone,country,notes\n"
                       ",,,, \n"),                                 # required name
            ("charges", "reservation_id,kind,description,amount_cents,"
                        "charge_date,voided\n1,room,,0,2026-01-01,0\n"),
            ("payments", "reservation_id,amount_cents,method,paid_date,"
                         "reference,voided\n1,-100,card,2026-01-01,,0\n"),
            ("rate_rules", "room_type_id,name,start_date,end_date,"
                           "nightly_rate_cents,priority\n"
                           "1,Bad,2026-02-30,2026-03-01,1000,0\n"),
        ]
        for table, text in cases:
            with self.subTest(table=table, text=text.splitlines()[1]):
                before = self.count(table)
                result = io_csv.import_table(self.service, table, text)
                self.assertEqual(result["inserted"], 0)
                self.assertTrue(result["errors"])
                self.assertEqual(self.count(table), before)

    def test_duplicate_room_number_case_insensitive(self):
        text = ("room_type_id,number,floor,status,notes\n"
                "1,101,0,clean,\n")
        result = io_csv.import_table(self.service, "rooms", text)
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("already exists" in e for e in result["errors"]))

    def test_duplicate_explicit_id(self):
        text = ("id,full_name,email,phone,country,notes\n"
                "1,Copy,,,,\n")
        result = io_csv.import_table(self.service, "guests", text)
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("already exists" in e for e in result["errors"]))

    def test_missing_foreign_key(self):
        text = ("room_type_id,number,floor,status,notes\n"
                "999,401,0,clean,\n")
        result = io_csv.import_table(self.service, "rooms", text)
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("does not exist" in e for e in result["errors"]))

    def reservation_csv(self, rows):
        header = ("guest_id,room_id,check_in,check_out,adults,children,"
                  "status,channel,total_room_cents,tax_cents,deposit_cents,"
                  "cancellation_fee_cents,notes\n")
        return header + "".join(rows)

    def test_reservation_overlap_existing_rejected(self):
        # Bob occupies room 201 (id 3) Jan 2-4.
        text = self.reservation_csv(
            ["1,3,2026-01-03,2026-01-05,1,0,reserved,direct,20000,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", text)
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("overlaps" in e for e in result["errors"]))

    def test_reservation_overlap_within_file_atomic(self):
        before = self.count("reservations")
        text = self.reservation_csv([
            "1,1,2026-02-01,2026-02-03,1,0,reserved,direct,20000,0,0,0,\n",
            "2,1,2026-02-02,2026-02-04,1,0,reserved,direct,20000,0,0,0,\n",
        ])
        result = io_csv.import_table(self.service, "reservations", text)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(self.count("reservations"), before)

    def test_reservation_back_to_back_allowed(self):
        # Bob checks out Jan 4; a Jan 4 check-in in the same room is fine.
        text = self.reservation_csv(
            ["1,3,2026-01-04,2026-01-06,1,0,reserved,direct,42000,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["inserted"], 1)

    def test_reservation_cancelled_overlap_allowed(self):
        text = self.reservation_csv(
            ["1,3,2026-01-03,2026-01-05,1,0,cancelled,direct,20000,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", text)
        self.assertEqual(result["inserted"], 1)

    def test_reservation_capacity_and_dates(self):
        too_many = self.reservation_csv(
            ["1,1,2026-02-01,2026-02-02,2,1,reserved,direct,10000,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", too_many)
        self.assertTrue(any("capacity" in e for e in result["errors"]))
        backwards = self.reservation_csv(
            ["1,1,2026-02-02,2026-02-02,1,0,reserved,direct,0,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", backwards)
        self.assertTrue(any("check_out" in e for e in result["errors"]))

    def test_reservation_out_of_order_room(self):
        self.store.execute(
            "INSERT INTO rooms (id, room_type_id, number, status) "
            "VALUES (9, 1, '109', 'out_of_order')")
        text = self.reservation_csv(
            ["1,9,2026-02-01,2026-02-02,1,0,reserved,direct,10000,0,0,0,\n"])
        result = io_csv.import_table(self.service, "reservations", text)
        self.assertEqual(result["inserted"], 0)
        self.assertTrue(any("out of order" in e for e in result["errors"]))

    def test_settings_upsert_and_tax_validation(self):
        result = io_csv.import_table(
            self.service, "settings",
            "key,value\nproperty_name,Seaside Inn\ntax_bp,1700\n")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["inserted"], 2)
        row = self.store.one(
            "SELECT value FROM settings WHERE key = 'property_name'")
        self.assertEqual(row["value"], "Seaside Inn")
        bad = io_csv.import_table(self.service, "settings",
                                  "key,value\ntax_bp,99999\n")
        self.assertEqual(bad["inserted"], 0)
        row = self.store.one("SELECT value FROM settings WHERE key = 'tax_bp'")
        self.assertEqual(row["value"], "1700")  # unchanged after failure

    def test_rate_rule_and_maintenance_cross_checks(self):
        result = io_csv.import_table(
            self.service, "rate_rules",
            "room_type_id,name,start_date,end_date,nightly_rate_cents,priority\n"
            "1,Backwards,2026-02-10,2026-02-01,1000,0\n")
        self.assertTrue(any("end_date" in e for e in result["errors"]))
        result = io_csv.import_table(
            self.service, "maintenance_tickets",
            "room_id,title,priority,status,reported_date,resolved_date,notes\n"
            "1,Leak,high,resolved,2026-01-01,,\n")
        self.assertTrue(any("resolved_date" in e for e in result["errors"]))

    def test_import_unknown_table_raises(self):
        with self.assertRaises(io_csv.ValidationError):
            io_csv.import_table(self.service, "users", "id\n1\n")

    def test_import_non_string_raises(self):
        with self.assertRaises(io_csv.ValidationError):
            io_csv.import_table(self.service, "guests", None)


class RealIntegrationTest(unittest.TestCase):
    """Exercise the real store/services when those modules exist."""

    def test_real_service_round_trip(self):
        try:
            from hoteldesk.services import HotelService
            from hoteldesk.store import Store
        except Exception:
            self.skipTest("real store/services modules not present yet")
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(str(Path(tmp) / "hotel.db"))
            try:
                service = HotelService(store)
                room_type = service.add_room_type("Standard", 2, "100.00")
                room = service.add_room(room_type["id"], "101")
                guest = service.add_guest("Alice Example")
                check_in = date.today() + timedelta(days=7)
                check_out = check_in + timedelta(days=2)
                service.create_reservation(
                    guest["id"], room["id"],
                    check_in.isoformat(), check_out.isoformat())
                dash = reports.dashboard(service, check_in.isoformat())
                self.assertEqual(dash["arrivals"], 1)
                self.assertEqual(dash["occupied_tonight"], 1)
                report = reports.occupancy_report(
                    service, check_in.isoformat(),
                    (check_out - timedelta(days=1)).isoformat())
                self.assertEqual(report["totals"]["room_nights_sold"], 2)
                self.assertEqual(report["totals"]["room_revenue_cents"], 20000)
                self.assertIn("Alice Example",
                              io_csv.export_table(store, "guests"))
                result = io_csv.import_table(
                    service, "guests",
                    "full_name,email,phone,country,notes\nBob Example,,,,\n")
                self.assertEqual(result["inserted"], 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
