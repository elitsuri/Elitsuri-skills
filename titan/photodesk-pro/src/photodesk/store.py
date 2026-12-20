"""SQLite storage for PhotoDesk Pro.

One file, foreign keys on, WAL journal. All access is serialized
through one re-entrant lock so web threads and CLI can share a Store
safely. Service mutations run inside BEGIN IMMEDIATE transactions
(with savepoints for nested units, e.g. one CSV row).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import NotFoundError, ValidationError

SCHEMA_VERSION = 1

TABLES = (
    "settings", "clients", "photographers", "time_off", "packages",
    "package_addons", "spaces", "gear", "bookings", "booking_addons",
    "booking_gear", "waitlist", "orders", "payments", "gift_cards",
    "gift_card_ledger", "packs", "pack_ledger", "invoices",
    "invoice_lines", "contracts", "booking_staff", "expenses",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    client_type TEXT NOT NULL DEFAULT 'family',
    source TEXT NOT NULL DEFAULT 'other',
    notes TEXT NOT NULL DEFAULT '', allergies TEXT NOT NULL DEFAULT '',
    has_pet INTEGER NOT NULL DEFAULT 0,
    is_minor INTEGER NOT NULL DEFAULT 0,
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_consent INTEGER NOT NULL DEFAULT 0,
    model_release TEXT NOT NULL DEFAULT 'pending',
    lead_status TEXT NOT NULL DEFAULT 'lead',
    next_followup_date TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS photographers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    specialties TEXT NOT NULL DEFAULT '',
    work_start_min INTEGER NOT NULL DEFAULT 540,
    work_end_min INTEGER NOT NULL DEFAULT 1080,
    work_days TEXT NOT NULL DEFAULT '0,1,2,3,4',
    commission_bps INTEGER NOT NULL DEFAULT 0,
    license_expires_on TEXT NOT NULL DEFAULT '',
    insurance_expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS time_off (
    id INTEGER PRIMARY KEY,
    photographer_id INTEGER NOT NULL REFERENCES photographers(id),
    start_date TEXT NOT NULL, end_date TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, session_type TEXT NOT NULL DEFAULT 'portrait',
    duration_min INTEGER NOT NULL DEFAULT 60,
    price_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    included_digitals INTEGER NOT NULL DEFAULT 0,
    included_prints INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 30,
    turnaround_days INTEGER NOT NULL DEFAULT 14,
    buffer_min INTEGER NOT NULL DEFAULT 15,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS package_addons (
    id INTEGER PRIMARY KEY,
    package_id INTEGER NOT NULL REFERENCES packages(id),
    name TEXT NOT NULL, price_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS spaces (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, space_type TEXT NOT NULL DEFAULT 'studio-room',
    capacity INTEGER NOT NULL DEFAULT 10,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gear (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
    serial TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'available',
    maintenance_until TEXT NOT NULL DEFAULT '',
    replacement_cents INTEGER NOT NULL DEFAULT 0,
    assigned_photographer_id INTEGER REFERENCES photographers(id),
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    photographer_id INTEGER REFERENCES photographers(id),
    package_id INTEGER REFERENCES packages(id),
    space_id INTEGER REFERENCES spaces(id),
    shoot_date TEXT NOT NULL DEFAULT '',
    start_min INTEGER NOT NULL DEFAULT 600,
    duration_min INTEGER NOT NULL DEFAULT 60,
    buffer_min INTEGER NOT NULL DEFAULT 15,
    travel_min INTEGER NOT NULL DEFAULT 0,
    travel_km INTEGER NOT NULL DEFAULT 0,
    travel_fee_cents INTEGER NOT NULL DEFAULT 0,
    location_type TEXT NOT NULL DEFAULT 'studio',
    location TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'inquiry',
    price_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    turnaround_days INTEGER NOT NULL DEFAULT 14,
    included_digitals INTEGER NOT NULL DEFAULT 0,
    contract_signed INTEGER NOT NULL DEFAULT 0,
    model_release_signed INTEGER NOT NULL DEFAULT 0,
    minor_consent_signed INTEGER NOT NULL DEFAULT 0,
    print_release_signed INTEGER NOT NULL DEFAULT 0,
    weather_hold INTEGER NOT NULL DEFAULT 0,
    series_id TEXT NOT NULL DEFAULT '',
    shot_date TEXT NOT NULL DEFAULT '',
    delivered_date TEXT NOT NULL DEFAULT '',
    stage_due_date TEXT NOT NULL DEFAULT '',
    proof_total INTEGER NOT NULL DEFAULT 0,
    proof_selected INTEGER NOT NULL DEFAULT 0,
    extra_images INTEGER NOT NULL DEFAULT 0,
    extra_image_cents INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancelled_on TEXT NOT NULL DEFAULT '',
    cancel_forfeit_percent INTEGER NOT NULL DEFAULT -1,
    cancel_forfeited_cents INTEGER NOT NULL DEFAULT -1,
    cancel_refund_due_cents INTEGER NOT NULL DEFAULT -1,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS booking_addons (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    name TEXT NOT NULL, price_cents INTEGER NOT NULL DEFAULT 0,
    quantity INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS booking_gear (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    gear_id INTEGER NOT NULL REFERENCES gear(id),
    status TEXT NOT NULL DEFAULT 'reserved',
    damage_fee_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    package_id INTEGER REFERENCES packages(id),
    photographer_id INTEGER REFERENCES photographers(id),
    space_id INTEGER REFERENCES spaces(id),
    preferred_date TEXT NOT NULL DEFAULT '',
    start_min INTEGER NOT NULL DEFAULT 600,
    status TEXT NOT NULL DEFAULT 'waiting',
    booking_id INTEGER REFERENCES bookings(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER REFERENCES bookings(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    product_type TEXT NOT NULL DEFAULT 'print',
    description TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    lab_cost_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL DEFAULT 'pending',
    vendor TEXT NOT NULL DEFAULT '', tracking TEXT NOT NULL DEFAULT '',
    ordered_date TEXT NOT NULL DEFAULT '',
    delivered_date TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER REFERENCES bookings(id),
    client_id INTEGER REFERENCES clients(id),
    order_id INTEGER REFERENCES orders(id),
    gift_card_id INTEGER REFERENCES gift_cards(id),
    pack_id INTEGER REFERENCES packs(id),
    invoice_id INTEGER REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'deposit',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    method TEXT NOT NULL DEFAULT 'card',
    status TEXT NOT NULL DEFAULT 'due',
    due_date TEXT NOT NULL DEFAULT '', paid_date TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    initial_cents INTEGER NOT NULL DEFAULT 0,
    balance_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL DEFAULT 'active',
    expires_date TEXT NOT NULL DEFAULT '',
    purchaser TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_card_ledger (
    id INTEGER PRIMARY KEY,
    gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    booking_id INTEGER REFERENCES bookings(id),
    delta_cents INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS packs (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    name TEXT NOT NULL DEFAULT 'Session pack',
    total_credits INTEGER NOT NULL DEFAULT 1,
    used_credits INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    expires_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS pack_ledger (
    id INTEGER PRIMARY KEY,
    pack_id INTEGER NOT NULL REFERENCES packs(id),
    booking_id INTEGER REFERENCES bookings(id),
    delta INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    booking_id INTEGER REFERENCES bookings(id),
    currency TEXT NOT NULL DEFAULT 'USD',
    issued_date TEXT NOT NULL, due_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    vat_bps INTEGER NOT NULL DEFAULT 0,
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    payment_id INTEGER REFERENCES payments(id),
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
CREATE TABLE IF NOT EXISTS contracts (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER REFERENCES bookings(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    kind TEXT NOT NULL DEFAULT 'contract',
    status TEXT NOT NULL DEFAULT 'pending',
    signed_date TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS booking_staff (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    photographer_id INTEGER NOT NULL REFERENCES photographers(id),
    role TEXT NOT NULL DEFAULT 'second-shooter',
    status TEXT NOT NULL DEFAULT 'assigned',
    flat_fee_cents INTEGER NOT NULL DEFAULT 0,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    hours_minutes INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER REFERENCES bookings(id),
    photographer_id INTEGER REFERENCES photographers(id),
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    vendor TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    expense_date TEXT NOT NULL DEFAULT '',
    receipt_ref TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
"""


class Store:
    def __init__(self, path="photodesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if not os.path.isdir(directory):
                raise ValidationError(
                    f"database directory does not exist: {directory}",
                    "DB")
        self._lock = threading.RLock()
        self._depth = 0
        try:
            self.conn = sqlite3.connect(path, check_same_thread=False)
        except sqlite3.Error as exc:
            raise ValidationError(f"cannot open database: {exc}",
                                  "DB") from None
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self.conn.execute("PRAGMA foreign_keys = ON")
                if path != ":memory:":
                    self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.executescript(_SCHEMA)
                self._migrate()
                for key, value in DEFAULT_SETTINGS.items():
                    self.conn.execute(
                        "INSERT OR IGNORE INTO settings(key, value) "
                        "VALUES (?, ?)", (key, value))
                self.conn.execute(
                    f"PRAGMA user_version = {SCHEMA_VERSION}")
                self.conn.commit()
            except sqlite3.Error as exc:
                raise ValidationError(
                    f"database is not a PhotoDesk database: {exc}",
                    "DB") from None

    def _migrate(self):
        """Add columns introduced after the first schema to old files."""
        additions = {
            "clients": (("lead_status",
                         "TEXT NOT NULL DEFAULT 'lead'"),
                        ("next_followup_date",
                         "TEXT NOT NULL DEFAULT ''")),
            "bookings": (("travel_km", "INTEGER NOT NULL DEFAULT 0"),
                         ("travel_fee_cents",
                          "INTEGER NOT NULL DEFAULT 0"),
                         # Cancellation-policy snapshot fixed at cancel
                         # time; -1 / '' means "not cancelled (or a
                         # legacy row cancelled before snapshots)".
                         ("cancelled_on", "TEXT NOT NULL DEFAULT ''"),
                         ("cancel_forfeit_percent",
                          "INTEGER NOT NULL DEFAULT -1"),
                         ("cancel_forfeited_cents",
                          "INTEGER NOT NULL DEFAULT -1"),
                         ("cancel_refund_due_cents",
                          "INTEGER NOT NULL DEFAULT -1")),
        }
        for table, columns in additions.items():
            existing = {row[1] for row in self.conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def close(self):
        with self._lock:
            self.conn.close()

    @contextmanager
    def transaction(self):
        """Re-entrant BEGIN IMMEDIATE; nested units use savepoints."""
        with self._lock:
            depth = self._depth
            if depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            else:
                self.conn.execute(f"SAVEPOINT sp_{depth}")
            self._depth = depth + 1
            try:
                yield
            except BaseException:
                self._depth = depth
                if depth == 0:
                    self.conn.rollback()
                else:
                    self.conn.execute(f"ROLLBACK TO sp_{depth}")
                    self.conn.execute(f"RELEASE sp_{depth}")
                raise
            else:
                self._depth = depth
                if depth == 0:
                    self.conn.commit()
                else:
                    self.conn.execute(f"RELEASE sp_{depth}")

    # -- generic row helpers -------------------------------------------
    def _check_table(self, table):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}", "DB")

    def insert(self, table, values):
        self._check_table(table)
        columns = list(values)
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) "
               f"VALUES ({', '.join('?' for _ in columns)})")
        try:
            cursor = self.conn.execute(sql, [values[c] for c in columns])
        except (sqlite3.IntegrityError, OverflowError) as exc:
            raise ValidationError(self._friendly(exc), "CONSTRAINT") \
                from None
        return cursor.lastrowid

    def update(self, table, row_id, values):
        self._check_table(table)
        if not values:
            return
        assignments = ", ".join(f"{c} = ?" for c in values)
        try:
            self.conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",
                [*values.values(), row_id])
        except (sqlite3.IntegrityError, OverflowError) as exc:
            raise ValidationError(self._friendly(exc), "CONSTRAINT") \
                from None

    def delete(self, table, row_id):
        self._check_table(table)
        try:
            self.conn.execute(f"DELETE FROM {table} WHERE id = ?",
                              (row_id,))
        except sqlite3.IntegrityError as exc:
            raise ValidationError(
                "record is referenced by other records; deactivate "
                f"it instead ({exc})", "CONSTRAINT") from None

    @staticmethod
    def _friendly(exc):
        text = str(exc)
        if "UNIQUE" in text:
            return f"duplicate value: {text}"
        if "FOREIGN KEY" in text:
            return "referenced record does not exist"
        if "too large" in text or isinstance(exc, OverflowError):
            return "number is too large"
        return text

    def get(self, table, row_id):
        self._check_table(table)
        if isinstance(row_id, bool) or not isinstance(row_id, int):
            raise ValidationError("id must be an integer", "TYPE")
        row = self.conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        return dict(row) if row else None

    def require(self, table, row_id, label=None):
        row = self.get(table, row_id)
        if row is None:
            raise NotFoundError(
                f"{label or table[:-1]} {row_id} not found")
        return row

    def all(self, table, where="", params=(), order=None):
        self._check_table(table)
        if order is None:
            order = "key" if table == "settings" else "id"
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {order}"
        return [dict(r) for r in self.conn.execute(sql, params)]

    def query(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params)]

    def scalar(self, sql, params=()):
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row else None

    # -- settings --------------------------------------------------------
    def settings(self):
        values = dict(DEFAULT_SETTINGS)
        for row in self.all("settings"):
            values[row["key"]] = row["value"]
        return values

    def set_setting(self, key, value):
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)))

    def is_empty(self):
        for table in TABLES:
            if table == "settings":
                continue
            if self.scalar(f"SELECT COUNT(*) FROM {table}"):
                return False
        return True
