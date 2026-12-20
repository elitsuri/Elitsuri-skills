"""SQLite storage for TattooDesk Pro.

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

SCHEMA_VERSION = 1

TABLES = (
    "settings", "clients", "artists", "stations", "services", "series",
    "appointments", "patch_tests", "sterilization_logs", "session_records",
    "followups", "incidents", "products", "stock_movements", "quotes",
    "invoices", "invoice_lines", "payments", "gift_cards", "deposit_ledger",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    date_of_birth TEXT NOT NULL DEFAULT '',
    allergies TEXT NOT NULL DEFAULT '', medical_flags TEXT NOT NULL DEFAULT '',
    id_verified INTEGER NOT NULL DEFAULT 0,
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_consent INTEGER NOT NULL DEFAULT 0,
    consent_signed_on TEXT NOT NULL DEFAULT '',
    consent_expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS artists (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'artist',
    specialties TEXT NOT NULL DEFAULT '', piercing_types TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    commission_bps INTEGER NOT NULL DEFAULT 0,
    license_expires_on TEXT NOT NULL DEFAULT '',
    bloodborne_expires_on TEXT NOT NULL DEFAULT '',
    first_aid_expires_on TEXT NOT NULL DEFAULT '',
    availability TEXT NOT NULL DEFAULT '{}',
    portfolio_tags TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    station_type TEXT NOT NULL DEFAULT 'tattoo',
    sterilization_required INTEGER NOT NULL DEFAULT 1,
    autoclave_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 60,
    price_cents INTEGER NOT NULL DEFAULT 0,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    min_charge_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER,
    deposit_required INTEGER NOT NULL DEFAULT 1,
    requires_design INTEGER NOT NULL DEFAULT 0,
    requires_consent INTEGER NOT NULL DEFAULT 1,
    jewelry_product_id INTEGER REFERENCES products(id),
    style TEXT NOT NULL DEFAULT '', piercing_type TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS series (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    artist_id INTEGER NOT NULL REFERENCES artists(id),
    service_id INTEGER REFERENCES services(id),
    title TEXT NOT NULL, total_sessions INTEGER NOT NULL DEFAULT 1,
    progress_percent INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    artist_id INTEGER NOT NULL REFERENCES artists(id),
    station_id INTEGER REFERENCES stations(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    series_id INTEGER REFERENCES series(id),
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    design_status TEXT NOT NULL DEFAULT 'not_required',
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
    forfeited_cents INTEGER NOT NULL DEFAULT 0,
    session_number INTEGER NOT NULL DEFAULT 1,
    progress_percent INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS patch_tests (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    substance TEXT NOT NULL, tested_on TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT 'pending',
    expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sterilization_logs (
    id INTEGER PRIMARY KEY,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    performed_on TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'autoclave',
    result TEXT NOT NULL DEFAULT 'pass',
    next_due_on TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS session_records (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL UNIQUE REFERENCES appointments(id),
    needle_lot TEXT NOT NULL DEFAULT '', ink_lots TEXT NOT NULL DEFAULT '',
    jewelry_product_id INTEGER REFERENCES products(id),
    aftercare_issued INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS followups (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    due_on TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'healing',
    status TEXT NOT NULL DEFAULT 'pending',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    occurred_on TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'minor',
    description TEXT NOT NULL, action_taken TEXT NOT NULL DEFAULT '',
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    material TEXT NOT NULL DEFAULT '', gauge TEXT NOT NULL DEFAULT '',
    sterilized INTEGER NOT NULL DEFAULT 0,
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
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    artist_id INTEGER REFERENCES artists(id),
    service_id INTEGER REFERENCES services(id),
    description TEXT NOT NULL DEFAULT '',
    size_cm2 INTEGER NOT NULL DEFAULT 0,
    estimated_minutes INTEGER NOT NULL DEFAULT 0,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    low_cents INTEGER NOT NULL DEFAULT 0, high_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    issued_on TEXT NOT NULL DEFAULT '', due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'issued',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0, vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    deposit_applied_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    product_id INTEGER REFERENCES products(id),
    artist_id INTEGER REFERENCES artists(id));
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER REFERENCES invoices(id),
    client_id INTEGER REFERENCES clients(id),
    gift_card_id INTEGER REFERENCES gift_cards(id),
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
CREATE INDEX IF NOT EXISTS idx_appt_artist ON appointments(artist_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_station ON appointments(station_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_client ON appointments(client_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_lines_invoice ON invoice_lines(invoice_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);
"""

# products must exist before services FK is enforced at insert time only;
# SQLite allows forward references in CREATE TABLE, so order is fine.


class Store:
    def __init__(self, path="tattoodesk.db"):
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
            # Migration for databases created before refund tracking.
            payment_cols = [r[1] for r in
                            self.conn.execute("PRAGMA table_info(payments)")]
            if "refund_of_payment_id" not in payment_cols:
                self.conn.execute(
                    "ALTER TABLE payments ADD COLUMN "
                    "refund_of_payment_id INTEGER REFERENCES payments(id)")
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
        """BEGIN IMMEDIATE write transaction; nested calls use savepoints.

        Nesting lets composite operations (retail sale = invoice +
        payment, demo seed = many inserts) run as one atomic unit
        while each step keeps its own transaction block. The store
        lock is held for the whole outer transaction, so depth is
        only ever mutated by the owning thread.
        """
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

    # -- generic helpers (table names are internal constants only) --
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
