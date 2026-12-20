"""SQLite storage for WeddingDesk Pro.

One file, foreign keys on, WAL journal. All access is serialized
through one re-entrant lock so web threads and CLI can share a Store
safely. Service mutations run inside BEGIN IMMEDIATE transactions.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 1

TABLES = (
    "settings", "weddings", "vendors", "vendor_bookings", "budget_lines",
    "seating_tables", "guests", "tasks", "timeline_events", "payments",
    "invoices", "invoice_lines", "refunds", "staff", "assignments",
    "inventory_items", "reservations",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS weddings (
    id INTEGER PRIMARY KEY,
    partner1_name TEXT NOT NULL, partner2_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    wedding_date TEXT NOT NULL DEFAULT '',
    venue_name TEXT NOT NULL DEFAULT '',
    venue_capacity INTEGER,
    guest_estimate INTEGER NOT NULL DEFAULT 0,
    package_tier TEXT NOT NULL DEFAULT 'full',
    package_price_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL DEFAULT 'lead',
    source TEXT NOT NULL DEFAULT 'other',
    contingency_percent INTEGER NOT NULL DEFAULT 10,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    contact_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    insurance_expires_on TEXT NOT NULL DEFAULT '',
    license_expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS vendor_bookings (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    vendor_id INTEGER NOT NULL REFERENCES vendors(id),
    contract_status TEXT NOT NULL DEFAULT 'inquiry',
    total_cents INTEGER NOT NULL DEFAULT 0,
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    deposit_due_on TEXT NOT NULL DEFAULT '',
    balance_due_on TEXT NOT NULL DEFAULT '',
    arrival_time TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(wedding_id, vendor_id));
CREATE TABLE IF NOT EXISTS budget_lines (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    category TEXT NOT NULL DEFAULT 'misc',
    description TEXT NOT NULL DEFAULT '',
    planned_cents INTEGER NOT NULL DEFAULT 0,
    actual_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0,
    vendor_booking_id INTEGER REFERENCES vendor_bookings(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS seating_tables (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    name TEXT NOT NULL, capacity INTEGER NOT NULL DEFAULT 10,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(wedding_id, name));
CREATE TABLE IF NOT EXISTS guests (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    name TEXT NOT NULL, household TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    side TEXT NOT NULL DEFAULT 'both',
    rsvp_status TEXT NOT NULL DEFAULT 'invited',
    plus_one INTEGER NOT NULL DEFAULT 0,
    plus_one_name TEXT NOT NULL DEFAULT '',
    meal TEXT NOT NULL DEFAULT '',
    dietary TEXT NOT NULL DEFAULT '', allergies TEXT NOT NULL DEFAULT '',
    table_id INTEGER REFERENCES seating_tables(id),
    checked_in INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    title TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '',
    due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    template_key TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS timeline_events (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'other',
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL DEFAULT '',
    vendor_booking_id INTEGER REFERENCES vendor_bookings(id),
    location TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    vendor_booking_id INTEGER REFERENCES vendor_bookings(id),
    kind TEXT NOT NULL DEFAULT 'client',
    label TEXT NOT NULL DEFAULT 'installment',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    due_on TEXT NOT NULL DEFAULT '', paid_on TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT 'bank-transfer',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    issued_on TEXT NOT NULL, due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    currency TEXT NOT NULL DEFAULT 'USD',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    description TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    line_vat_cents INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    amount_cents INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    days_before INTEGER NOT NULL DEFAULT 0,
    percent INTEGER NOT NULL DEFAULT 0,
    paid_on TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT 'bank-transfer',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'coordinator',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    commission_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    role TEXT NOT NULL DEFAULT 'coordinator',
    shift_starts_at TEXT NOT NULL DEFAULT '',
    shift_ends_at TEXT NOT NULL DEFAULT '',
    hours_x100 INTEGER NOT NULL DEFAULT 0,
    commission_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'decor',
    quantity INTEGER NOT NULL DEFAULT 0,
    replacement_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY,
    wedding_id INTEGER NOT NULL REFERENCES weddings(id),
    item_id INTEGER NOT NULL REFERENCES inventory_items(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    reserved_on TEXT NOT NULL DEFAULT '',
    returned_qty INTEGER NOT NULL DEFAULT 0,
    damaged_qty INTEGER NOT NULL DEFAULT 0,
    lost_qty INTEGER NOT NULL DEFAULT 0,
    damage_fee_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'reserved',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
"""


class Store:
    def __init__(self, path="weddingdesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if not os.path.isdir(directory):
                # A typo'd --db path must not silently create a fresh
                # empty database that looks like "all my data is gone".
                raise ValidationError(
                    f"database directory does not exist: {directory}",
                    "DB")
        self._lock = threading.RLock()
        self._depth = 0
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.executescript(_SCHEMA)
            self._migrate_drop_pair_uniques()
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value))
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()

    @staticmethod
    def _friendly(exc):
        message = str(exc)
        if "UNIQUE constraint failed" in message:
            return ValidationError(
                "a record with that unique value already exists",
                "DUPLICATE")
        if "FOREIGN KEY constraint failed" in message:
            return ValidationError(
                "referenced record does not exist", "REFERENCE")
        return ValidationError(message, "STORE")

    # Tables whose early schema forbade a second row per wedding
    # (second staff shift / re-reserving after a return). Rebuild
    # them without that UNIQUE, preserving every row.
    _PAIR_UNIQUE_TABLES = ("assignments", "reservations")

    def _migrate_drop_pair_uniques(self):
        for table in self._PAIR_UNIQUE_TABLES:
            row = self.conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' "
                "AND name = ?", (table,)).fetchone()
            if not row or "UNIQUE(wedding_id" not in (row[0] or ""):
                continue
            columns = [r[1] for r in self.conn.execute(
                f"PRAGMA table_info({table})")]
            create = [stmt for stmt in _SCHEMA.split(";")
                      if f"CREATE TABLE IF NOT EXISTS {table} " in stmt]
            if not create:
                continue
            cols = ", ".join(columns)
            self.conn.execute("PRAGMA foreign_keys = OFF")
            try:
                self.conn.execute(
                    f"ALTER TABLE {table} RENAME TO {table}_old_mig")
                self.conn.execute(create[0].replace(
                    "CREATE TABLE IF NOT EXISTS",
                    "CREATE TABLE", 1))
                self.conn.execute(
                    f"INSERT INTO {table} ({cols}) "
                    f"SELECT {cols} FROM {table}_old_mig")
                self.conn.execute(f"DROP TABLE {table}_old_mig")
            finally:
                self.conn.execute("PRAGMA foreign_keys = ON")

    def close(self):
        with self._lock:
            self.conn.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            depth = self._depth
            if depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            else:
                self.conn.execute(f"SAVEPOINT wd_sp_{depth}")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if depth == 0:
                    self.conn.rollback()
                else:
                    self.conn.execute(
                        f"ROLLBACK TO SAVEPOINT wd_sp_{depth}")
                    self.conn.execute(
                        f"RELEASE SAVEPOINT wd_sp_{depth}")
                raise
            else:
                self._depth -= 1
                if depth == 0:
                    self.conn.commit()
                else:
                    self.conn.execute(
                        f"RELEASE SAVEPOINT wd_sp_{depth}")

    def columns(self, table):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}", "TABLE")
        with self._lock:
            return [row[1] for row in
                    self.conn.execute(f"PRAGMA table_info({table})")]

    def insert(self, table, values):
        cols = [c for c in values if c in self.columns(table)]
        unknown = set(values) - set(cols)
        if unknown:
            raise ValidationError(
                f"unknown {table} fields: {', '.join(sorted(unknown))}",
                "FIELD")
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) "
               f"VALUES ({', '.join('?' for _ in cols)})")
        with self._lock:
            try:
                cursor = self.conn.execute(sql, [values[c] for c in cols])
            except (sqlite3.Error, OverflowError) as exc:
                raise self._friendly(exc) from None
            if self._depth == 0:
                self.conn.commit()
            return cursor.lastrowid

    def update(self, table, row_id, values):
        cols = [c for c in values if c in self.columns(table) and c != "id"]
        unknown = set(values) - set(cols) - {"id"}
        if unknown:
            raise ValidationError(
                f"unknown {table} fields: {', '.join(sorted(unknown))}",
                "FIELD")
        if not cols:
            return
        sql = (f"UPDATE {table} SET "
               f"{', '.join(f'{c} = ?' for c in cols)} WHERE id = ?")
        with self._lock:
            try:
                self.conn.execute(sql, [values[c] for c in cols] + [row_id])
            except (sqlite3.Error, OverflowError) as exc:
                raise self._friendly(exc) from None
            if self._depth == 0:
                self.conn.commit()

    def get(self, table, row_id):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}", "TABLE")
        with self._lock:
            row = self.conn.execute(
                f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        return dict(row) if row else None

    def find(self, table, column, value):
        if column not in self.columns(table):
            raise ValidationError(f"unknown {table} field: {column}",
                                  "FIELD")
        with self._lock:
            row = self.conn.execute(
                f"SELECT * FROM {table} WHERE {column} = ?",
                (value,)).fetchone()
        return dict(row) if row else None

    def all(self, table, where="", params=(), order=None):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}", "TABLE")
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        default = "key" if table == "settings" else "id"
        sql += f" ORDER BY {order or default}"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def execute(self, sql, params=()):
        with self._lock:
            try:
                cursor = self.conn.execute(sql, params)
            except (sqlite3.Error, OverflowError) as exc:
                raise self._friendly(exc) from None
            if self._depth == 0:
                self.conn.commit()
            return cursor

    def delete(self, table, row_id):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}", "TABLE")
        with self._lock:
            try:
                cursor = self.conn.execute(
                    f"DELETE FROM {table} WHERE id = ?", (row_id,))
            except (sqlite3.Error, OverflowError) as exc:
                raise self._friendly(exc) from None
            if self._depth == 0:
                self.conn.commit()
            return cursor.rowcount

    def settings(self):
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM settings")
            stored = {r[0]: r[1] for r in rows
                      if r[0] in DEFAULT_SETTINGS}
        merged = dict(DEFAULT_SETTINGS)
        merged.update(stored)
        return merged

    def set_setting(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
            if self._depth == 0:
                self.conn.commit()
