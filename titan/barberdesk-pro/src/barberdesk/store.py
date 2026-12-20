"""SQLite storage for BarberDesk Pro.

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

SCHEMA_VERSION = 2

TABLES = (
    "settings", "clients", "barbers", "barber_time_off", "chairs",
    "sanitation_logs", "services", "patch_tests", "recurring_series",
    "appointments", "appointment_addons", "walkins",
    "membership_plans", "memberships", "membership_ledger",
    "client_credit_ledger", "products", "stock_movements",
    "invoices", "invoice_lines", "payments", "refunds",
    "gift_cards", "gift_card_ledger", "deposit_ledger",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    date_of_birth TEXT NOT NULL DEFAULT '',
    preferred_barber_id INTEGER REFERENCES barbers(id),
    style_notes TEXT NOT NULL DEFAULT '',
    allergies TEXT NOT NULL DEFAULT '',
    is_minor INTEGER NOT NULL DEFAULT 0,
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_phone TEXT NOT NULL DEFAULT '',
    consent_signed_on TEXT NOT NULL DEFAULT '',
    consent_expires_on TEXT NOT NULL DEFAULT '',
    no_show_count INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS barbers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    specialties TEXT NOT NULL DEFAULT '',
    license_number TEXT NOT NULL DEFAULT '',
    license_expires_on TEXT NOT NULL DEFAULT '',
    commission_bps INTEGER NOT NULL DEFAULT 0,
    hourly_base_cents INTEGER NOT NULL DEFAULT 0,
    working_hours TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS barber_time_off (
    id INTEGER PRIMARY KEY,
    barber_id INTEGER NOT NULL REFERENCES barbers(id),
    starts_on TEXT NOT NULL, ends_on TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS chairs (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    chair_type TEXT NOT NULL DEFAULT 'standard',
    out_of_service INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sanitation_logs (
    id INTEGER PRIMARY KEY,
    chair_id INTEGER NOT NULL REFERENCES chairs(id),
    performed_at TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'disinfectant',
    performed_by TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'cut',
    duration_minutes INTEGER NOT NULL DEFAULT 30,
    buffer_minutes INTEGER NOT NULL DEFAULT 5,
    price_cents INTEGER NOT NULL DEFAULT 0,
    requires_chair_type TEXT NOT NULL DEFAULT '',
    chemical INTEGER NOT NULL DEFAULT 0,
    chemical_type TEXT NOT NULL DEFAULT '',
    required_specialty TEXT NOT NULL DEFAULT '',
    deposit_percent INTEGER,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS patch_tests (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    substance TEXT NOT NULL, tested_on TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT 'pending',
    expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS recurring_series (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    barber_id INTEGER NOT NULL REFERENCES barbers(id),
    chair_id INTEGER REFERENCES chairs(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    frequency TEXT NOT NULL DEFAULT 'weekly',
    occurrences INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    barber_id INTEGER NOT NULL REFERENCES barbers(id),
    chair_id INTEGER REFERENCES chairs(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    recurring_id INTEGER REFERENCES recurring_series(id),
    membership_id INTEGER REFERENCES memberships(id),
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    buffer_ends_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked',
    service_price_cents INTEGER NOT NULL DEFAULT 0,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
    forfeited_cents INTEGER NOT NULL DEFAULT 0,
    fee_cents INTEGER NOT NULL DEFAULT 0,
    checked_in_at TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointment_addons (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    price_cents INTEGER NOT NULL DEFAULT 0,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS walkins (
    id INTEGER PRIMARY KEY,
    client_id INTEGER REFERENCES clients(id),
    client_name TEXT NOT NULL DEFAULT '',
    service_id INTEGER NOT NULL REFERENCES services(id),
    barber_id INTEGER REFERENCES barbers(id),
    arrived_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    appointment_id INTEGER REFERENCES appointments(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS membership_plans (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    plan_type TEXT NOT NULL DEFAULT 'pack',
    price_cents INTEGER NOT NULL DEFAULT 0,
    credits INTEGER NOT NULL DEFAULT 0,
    fair_use_cap INTEGER NOT NULL DEFAULT 0,
    valid_days INTEGER NOT NULL DEFAULT 365,
    category TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    plan_id INTEGER NOT NULL REFERENCES membership_plans(id),
    starts_on TEXT NOT NULL, expires_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    credits_remaining INTEGER NOT NULL DEFAULT 0,
    used_in_period INTEGER NOT NULL DEFAULT 0,
    period_starts_on TEXT NOT NULL DEFAULT '',
    frozen_on TEXT NOT NULL DEFAULT '',
    family_client_ids TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS membership_ledger (
    id INTEGER PRIMARY KEY,
    membership_id INTEGER NOT NULL REFERENCES memberships(id),
    appointment_id INTEGER REFERENCES appointments(id),
    delta INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'redeem',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS client_credit_ledger (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    delta_cents INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'adjustment',
    ref TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
    price_cents INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    reorder_point INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    delta INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT 'adjustment',
    ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    client_id INTEGER REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    status TEXT NOT NULL DEFAULT 'open',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    issued_on TEXT NOT NULL DEFAULT '',
    due_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'service',
    ref_id INTEGER,
    barber_id INTEGER REFERENCES barbers(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    line_cents INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    tip_cents INTEGER NOT NULL DEFAULT 0,
    barber_id INTEGER REFERENCES barbers(id),
    gift_card_code TEXT NOT NULL DEFAULT '',
    refunded_cents INTEGER NOT NULL DEFAULT 0,
    tip_refunded_cents INTEGER NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    payment_id INTEGER NOT NULL REFERENCES payments(id),
    amount_cents INTEGER NOT NULL DEFAULT 0,
    tip_cents INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    initial_cents INTEGER NOT NULL DEFAULT 0,
    balance_cents INTEGER NOT NULL DEFAULT 0,
    expires_on TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_card_ledger (
    id INTEGER PRIMARY KEY,
    gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    delta_cents INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'issue',
    ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS deposit_ledger (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    delta_cents INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'paid',
    method TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
"""


class Store:
    def __init__(self, path="barberdesk.db"):
        self.path = path
        if path != ":memory:":
            if os.path.isdir(path):
                raise ValidationError(
                    f"database path {path!r} is a directory, not a file")
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.RLock()
        try:
            self._conn = sqlite3.connect(path, check_same_thread=False,
                                         isolation_level=None)
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database {path!r}: {exc}") from None
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._migrate()
            for key, value in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value))

    def _migrate(self):
        """Additive migrations for databases created by older versions."""
        columns = [row["name"] for row in self._conn.execute(
            "PRAGMA table_info(appointments)")]
        if "service_price_cents" not in columns:
            self._conn.execute(
                "ALTER TABLE appointments ADD COLUMN "
                "service_price_cents INTEGER NOT NULL DEFAULT 0")
            # Snapshot the current service price for pre-existing
            # bookings (the best available record of what was quoted).
            self._conn.execute(
                "UPDATE appointments SET service_price_cents = COALESCE("
                "(SELECT price_cents FROM services "
                "WHERE services.id = appointments.service_id), 0)")

    @staticmethod
    def _friendly_integrity_error(exc):
        message = str(exc)
        if message.startswith("UNIQUE constraint failed:"):
            column = message.split(":", 1)[1].strip()
            return ValidationError(
                f"duplicate value: {column} already exists")
        if "FOREIGN KEY constraint failed" in message:
            return ValidationError("referenced record does not exist")
        if "NOT NULL constraint failed" in message:
            column = message.split(":", 1)[1].strip()
            return ValidationError(f"{column} is required")
        return ValidationError("database constraint violated")

    def close(self):
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self):
        # Re-entrant: nested calls join the outer transaction so a
        # service method can compose others atomically.
        with self._lock:
            depth = getattr(self, "_tx_depth", 0)
            if depth:
                self._tx_depth = depth + 1
                try:
                    yield self._conn
                finally:
                    self._tx_depth = depth
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self._conn
            except BaseException:
                self._tx_depth = 0
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._tx_depth = 0
                self._conn.execute("COMMIT")

    def columns(self, table):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}")
        with self._lock:
            rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [row["name"] for row in rows]

    def insert(self, table, values):
        cols = [c for c in values if c in self.columns(table)]
        if not cols:
            raise ValidationError(f"nothing to insert into {table}")
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) "
               f"VALUES ({', '.join('?' for _ in cols)})")
        with self._lock:
            try:
                cur = self._conn.execute(sql, [values[c] for c in cols])
            except sqlite3.IntegrityError as exc:
                raise self._friendly_integrity_error(exc) from None
            return cur.lastrowid

    def update(self, table, row_id, values):
        cols = [c for c in values if c in self.columns(table) and c != "id"]
        if not cols:
            return
        sql = (f"UPDATE {table} SET {', '.join(c + '=?' for c in cols)} "
               f"WHERE id=?")
        with self._lock:
            try:
                self._conn.execute(sql, [values[c] for c in cols] + [row_id])
            except sqlite3.IntegrityError as exc:
                raise self._friendly_integrity_error(exc) from None

    def get(self, table, row_id):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}")
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        return dict(row) if row else None

    def find(self, table, column, value):
        if column not in self.columns(table):
            raise ValidationError(f"unknown column {column!r}")
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM {table} WHERE {column}=?", (value,)).fetchone()
        return dict(row) if row else None

    def all(self, table, where="", params=(), order=None):
        if order is None:
            order = "key" if table == "settings" else "id"
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}")
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {order}"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def query(self, sql, params=()):
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def execute(self, sql, params=()):
        with self._lock:
            return self._conn.execute(sql, params)

    def settings(self):
        return {row["key"]: row["value"] for row in self.all("settings")}

    def set_setting(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
