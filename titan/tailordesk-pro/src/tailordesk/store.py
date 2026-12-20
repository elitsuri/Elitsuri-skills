"""SQLite storage for TailorDesk Pro.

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
    "settings", "clients", "measurement_profiles", "tailors",
    "price_list", "garments", "jobs", "job_lines", "fittings",
    "payments", "invoices", "invoice_lines", "inventory_items",
    "inventory_moves", "job_assignments", "expenses",
    "damage_claims",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'walk-in',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS measurement_profiles (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    version INTEGER NOT NULL DEFAULT 1,
    label TEXT NOT NULL DEFAULT '',
    neck_mm INTEGER NOT NULL DEFAULT 0,
    shoulder_mm INTEGER NOT NULL DEFAULT 0,
    chest_mm INTEGER NOT NULL DEFAULT 0,
    waist_mm INTEGER NOT NULL DEFAULT 0,
    hips_mm INTEGER NOT NULL DEFAULT 0,
    sleeve_mm INTEGER NOT NULL DEFAULT 0,
    inseam_mm INTEGER NOT NULL DEFAULT 0,
    outseam_mm INTEGER NOT NULL DEFAULT 0,
    thigh_mm INTEGER NOT NULL DEFAULT 0,
    bicep_mm INTEGER NOT NULL DEFAULT 0,
    wrist_mm INTEGER NOT NULL DEFAULT 0,
    back_length_mm INTEGER NOT NULL DEFAULT 0,
    front_length_mm INTEGER NOT NULL DEFAULT 0,
    skirt_length_mm INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(client_id, version));
CREATE TABLE IF NOT EXISTS tailors (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'tailor',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    piece_rate_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS price_list (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    alteration_type TEXT NOT NULL DEFAULT 'other',
    garment_type TEXT NOT NULL DEFAULT 'other',
    base_cents INTEGER NOT NULL DEFAULT 0,
    turnaround_days INTEGER NOT NULL DEFAULT 7,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS garments (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    tag TEXT NOT NULL UNIQUE,
    garment_type TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    brand TEXT NOT NULL DEFAULT '', colour TEXT NOT NULL DEFAULT '',
    size_label TEXT NOT NULL DEFAULT '',
    condition TEXT NOT NULL DEFAULT 'good',
    declared_value_cents INTEGER NOT NULL DEFAULT 0,
    intake_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    garment_id INTEGER NOT NULL REFERENCES garments(id),
    measurement_profile_id INTEGER REFERENCES measurement_profiles(id),
    status TEXT NOT NULL DEFAULT 'intake',
    rush_tier TEXT NOT NULL DEFAULT 'none',
    rush_percent INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 50,
    intake_on TEXT NOT NULL DEFAULT '',
    promised_on TEXT NOT NULL DEFAULT '',
    ready_on TEXT NOT NULL DEFAULT '',
    picked_up_on TEXT NOT NULL DEFAULT '',
    disposed_on TEXT NOT NULL DEFAULT '',
    storage_assessed_through TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'USD',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS job_lines (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    price_list_id INTEGER REFERENCES price_list(id),
    alteration_type TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS fittings (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    tailor_id INTEGER REFERENCES tailors(id),
    kind TEXT NOT NULL DEFAULT 'first',
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    room TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled',
    outcome TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    label TEXT NOT NULL DEFAULT 'payment',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    due_on TEXT NOT NULL DEFAULT '', paid_on TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT 'card',
    invoice_id INTEGER REFERENCES invoices(id),
    is_charge INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE,
    job_id INTEGER REFERENCES jobs(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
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
CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'notions',
    unit TEXT NOT NULL DEFAULT 'piece',
    quantity_milli INTEGER NOT NULL DEFAULT 0,
    reorder_milli INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    supplier TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS inventory_moves (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES inventory_items(id),
    job_id INTEGER REFERENCES jobs(id),
    kind TEXT NOT NULL DEFAULT 'restock',
    quantity_milli INTEGER NOT NULL DEFAULT 0,
    balance_after_milli INTEGER NOT NULL DEFAULT 0,
    moved_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS job_assignments (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    tailor_id INTEGER NOT NULL REFERENCES tailors(id),
    stage TEXT NOT NULL DEFAULT 'sewing',
    status TEXT NOT NULL DEFAULT 'assigned',
    piece_cents INTEGER NOT NULL DEFAULT 0,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    hours_x100 INTEGER NOT NULL DEFAULT 0,
    completed_on TEXT NOT NULL DEFAULT '',
    paid_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    spent_on TEXT NOT NULL DEFAULT '',
    vendor TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS damage_claims (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs(id),
    garment_id INTEGER NOT NULL REFERENCES garments(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    claim_type TEXT NOT NULL DEFAULT 'damage',
    status TEXT NOT NULL DEFAULT 'open',
    claimed_cents INTEGER NOT NULL DEFAULT 0,
    settled_cents INTEGER NOT NULL DEFAULT 0,
    opened_on TEXT NOT NULL DEFAULT '',
    resolved_on TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
"""


class Store:
    def __init__(self, path="tailordesk.db"):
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
            self._migrate()
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value))
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()

    def _migrate(self):
        # Additive migrations for databases created by older builds.
        additions = {
            "jobs": (("deposit_percent",
                      "INTEGER NOT NULL DEFAULT 50"),
                     ("disposed_on", "TEXT NOT NULL DEFAULT ''")),
            "payments": (("is_charge",
                          "INTEGER NOT NULL DEFAULT 0"),),
            "job_assignments": (("hourly_rate_cents",
                                 "INTEGER NOT NULL DEFAULT 0"),),
        }
        for table, columns in additions.items():
            existing = {row[1] for row in self.conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                    if table == "payments" and name == "is_charge":
                        # Legacy semantics: every storage-fee row was
                        # counted as an amount due.
                        self.conn.execute(
                            "UPDATE payments SET is_charge = 1 "
                            "WHERE label = 'storage-fee'")
                    if table == "job_assignments":
                        self.conn.execute(
                            "UPDATE job_assignments SET "
                            "hourly_rate_cents = COALESCE((SELECT "
                            "hourly_rate_cents FROM tailors WHERE "
                            "tailors.id = job_assignments.tailor_id), 0)")
                    if table == "jobs" and name == "deposit_percent":
                        row = self.conn.execute(
                            "SELECT value FROM settings WHERE "
                            "key = 'deposit_percent'").fetchone()
                        if row:
                            try:
                                pct = max(0, min(100, int(row[0])))
                            except (TypeError, ValueError):
                                pct = 50
                            self.conn.execute(
                                "UPDATE jobs SET deposit_percent = ?",
                                (pct,))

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
                self.conn.execute(f"SAVEPOINT td_sp_{depth}")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if depth == 0:
                    self.conn.rollback()
                else:
                    self.conn.execute(
                        f"ROLLBACK TO SAVEPOINT td_sp_{depth}")
                    self.conn.execute(
                        f"RELEASE SAVEPOINT td_sp_{depth}")
                raise
            else:
                self._depth -= 1
                if depth == 0:
                    self.conn.commit()
                else:
                    self.conn.execute(
                        f"RELEASE SAVEPOINT td_sp_{depth}")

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
