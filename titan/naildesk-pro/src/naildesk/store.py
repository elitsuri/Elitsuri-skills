"""SQLite storage for NailDesk Pro.

One file, foreign keys on, WAL journal. All access is serialized
through one re-entrant lock so the web dashboard threads and CLI can
share a Store safely. Mutations in services run inside BEGIN IMMEDIATE.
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
    "settings", "clients", "technicians", "stations", "services",
    "appointments", "waitlist", "memberships", "membership_ledger",
    "products", "stock_movements", "invoices", "invoice_lines",
    "payments", "gift_cards", "deposit_ledger", "sterilization_logs",
    "maintenance_logs", "incidents",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    date_of_birth TEXT NOT NULL DEFAULT '',
    allergies TEXT NOT NULL DEFAULT '',
    medical_flags TEXT NOT NULL DEFAULT '',
    medical_clearance INTEGER NOT NULL DEFAULT 0,
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_consent INTEGER NOT NULL DEFAULT 0,
    consent_signed_on TEXT NOT NULL DEFAULT '',
    consent_expires_on TEXT NOT NULL DEFAULT '',
    preferred_shape TEXT NOT NULL DEFAULT '',
    preferred_colors TEXT NOT NULL DEFAULT '',
    preferred_technician_id INTEGER REFERENCES technicians(id),
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS technicians (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    skills TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    commission_bps INTEGER NOT NULL DEFAULT 0,
    license_expires_on TEXT NOT NULL DEFAULT '',
    hygiene_cert_expires_on TEXT NOT NULL DEFAULT '',
    availability TEXT NOT NULL DEFAULT '{}',
    days_off TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    station_type TEXT NOT NULL DEFAULT 'manicure-table',
    sterilization_required INTEGER NOT NULL DEFAULT 1,
    lamp_bulb_hours INTEGER NOT NULL DEFAULT 0,
    lamp_bulb_max_hours INTEGER NOT NULL DEFAULT 0,
    bulb_installed_on TEXT NOT NULL DEFAULT '',
    maintenance_due_on TEXT NOT NULL DEFAULT '',
    filter_due_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 60,
    buffer_minutes INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER,
    deposit_required INTEGER NOT NULL DEFAULT 1,
    requires_consent INTEGER NOT NULL DEFAULT 1,
    required_skill TEXT NOT NULL DEFAULT '',
    station_type TEXT NOT NULL DEFAULT '',
    chemicals TEXT NOT NULL DEFAULT '',
    fill_cycle_weeks INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    name TEXT NOT NULL, total_credits INTEGER NOT NULL,
    remaining_credits INTEGER NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    credit_value_cents INTEGER NOT NULL DEFAULT 0,
    service_kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    starts_on TEXT NOT NULL DEFAULT '', expires_on TEXT NOT NULL DEFAULT '',
    frozen_until TEXT NOT NULL DEFAULT '',
    frozen_since TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    technician_id INTEGER NOT NULL REFERENCES technicians(id),
    station_id INTEGER REFERENCES stations(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    membership_id INTEGER REFERENCES memberships(id),
    membership_redeemed INTEGER NOT NULL DEFAULT 0,
    recurrence_group TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 60,
    status TEXT NOT NULL DEFAULT 'scheduled',
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
    forfeited_cents INTEGER NOT NULL DEFAULT 0,
    single_use_confirmed INTEGER NOT NULL DEFAULT 0,
    chemical_lots TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    technician_id INTEGER REFERENCES technicians(id),
    desired_on TEXT NOT NULL, window_start TEXT NOT NULL DEFAULT '',
    window_end TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'waiting',
    appointment_id INTEGER REFERENCES appointments(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS membership_ledger (
    id INTEGER PRIMARY KEY,
    membership_id INTEGER NOT NULL REFERENCES memberships(id),
    appointment_id INTEGER REFERENCES appointments(id),
    delta INTEGER NOT NULL, kind TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    brand TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '',
    lot TEXT NOT NULL DEFAULT '', expires_on TEXT NOT NULL DEFAULT '',
    single_use INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    low_stock_threshold INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    delta INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    membership_id INTEGER REFERENCES memberships(id),
    issued_on TEXT NOT NULL DEFAULT '', due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'issued',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0, vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    deposit_applied_cents INTEGER NOT NULL DEFAULT 0,
    membership_applied_cents INTEGER NOT NULL DEFAULT 0,
    extras_only INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    product_id INTEGER REFERENCES products(id),
    technician_id INTEGER REFERENCES technicians(id));
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER REFERENCES invoices(id),
    client_id INTEGER REFERENCES clients(id),
    gift_card_id INTEGER REFERENCES gift_cards(id),
    appointment_id INTEGER REFERENCES appointments(id),
    membership_id INTEGER REFERENCES memberships(id),
    amount_cents INTEGER NOT NULL, method TEXT NOT NULL DEFAULT 'cash',
    kind TEXT NOT NULL DEFAULT 'payment',
    paid_on TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    refund_of_payment_id INTEGER REFERENCES payments(id),
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    initial_cents INTEGER NOT NULL, balance_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    expires_on TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS deposit_ledger (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    amount_cents INTEGER NOT NULL, kind TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sterilization_logs (
    id INTEGER PRIMARY KEY,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    performed_on TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'autoclave',
    result TEXT NOT NULL DEFAULT 'pass',
    cycle_id TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS maintenance_logs (
    id INTEGER PRIMARY KEY,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    kind TEXT NOT NULL DEFAULT 'general',
    performed_on TEXT NOT NULL, next_due_on TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    occurred_on TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'minor',
    description TEXT NOT NULL, action_taken TEXT NOT NULL DEFAULT '',
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_appt_tech ON appointments(technician_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_station ON appointments(station_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_client ON appointments(client_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_lines_invoice ON invoice_lines(invoice_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);
CREATE INDEX IF NOT EXISTS idx_mledger ON membership_ledger(membership_id);
"""


class Store:
    def __init__(self, path="naildesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.RLock()
        self._txn_depth = 0
        self.conn = sqlite3.connect(path, check_same_thread=False,
                                    isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA foreign_keys=ON")
            # Concurrent connections (web dashboard + CLI on one file)
            # must wait for the write lock instead of erroring out;
            # BEGIN IMMEDIATE then serializes check-then-write flows.
            self.conn.execute("PRAGMA busy_timeout=10000")
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(_SCHEMA)
            # In-place migrations for databases created by older
            # versions (CREATE TABLE IF NOT EXISTS adds nothing).
            membership_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(memberships)")}
            if "frozen_since" not in membership_cols:
                self.conn.execute(
                    "ALTER TABLE memberships ADD COLUMN frozen_since "
                    "TEXT NOT NULL DEFAULT ''")
            invoice_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(invoices)")}
            if "extras_only" not in invoice_cols:
                self.conn.execute(
                    "ALTER TABLE invoices ADD COLUMN extras_only "
                    "INTEGER NOT NULL DEFAULT 0")
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                    (key, value))
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self):
        with self._lock:
            self.conn.close()

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE write transaction; nested calls use savepoints."""
        with self._lock:
            if self._txn_depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
                self._txn_depth = 1
                try:
                    yield
                except BaseException:
                    self.conn.execute("ROLLBACK")
                    raise
                else:
                    self.conn.execute("COMMIT")
                finally:
                    self._txn_depth = 0
            else:
                name = f"sp_{self._txn_depth}"
                self.conn.execute(f"SAVEPOINT {name}")
                self._txn_depth += 1
                try:
                    yield
                except BaseException:
                    self.conn.execute(f"ROLLBACK TO {name}")
                    self.conn.execute(f"RELEASE {name}")
                    raise
                else:
                    self.conn.execute(f"RELEASE {name}")
                finally:
                    self._txn_depth -= 1

    def _check_table(self, table):
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table}")

    def insert(self, table, values):
        self._check_table(table)
        cols = list(values)
        sql = (f"INSERT INTO {table} ({','.join(cols)}) "
               f"VALUES ({','.join('?' * len(cols))})")
        with self._lock:
            cur = self.conn.execute(sql, [values[c] for c in cols])
            return cur.lastrowid

    def update(self, table, row_id, values):
        self._check_table(table)
        if not values:
            return
        cols = list(values)
        sql = (f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} "
               f"WHERE id=?")
        with self._lock:
            self.conn.execute(sql, [values[c] for c in cols] + [row_id])

    def get(self, table, row_id):
        self._check_table(table)
        with self._lock:
            row = self.conn.execute(
                f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        return dict(row) if row else None

    def all(self, table, where="", params=(), order="id"):
        self._check_table(table)
        if order == "id" and table == "settings":
            order = "key"
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {order}"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def columns(self, table):
        self._check_table(table)
        with self._lock:
            return [r[1] for r in
                    self.conn.execute(f"PRAGMA table_info({table})")]

    def get_setting(self, key, default=""):
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
