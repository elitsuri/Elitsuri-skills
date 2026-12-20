"""SQLite storage for ShoeDesk Pro.

One file, foreign keys on, WAL journal. All access is serialized
through one re-entrant lock so web threads and the CLI can share a
Store safely. Service mutations run inside BEGIN IMMEDIATE
transactions: if the body raises, everything rolls back.

Sequence numbers (ticket, item tag, invoice, gift-card code) come
from a ``counters`` high-water table that only ever moves forward,
so a number is never reissued — not after a void, a disposal, or a
restore of an older backup (restore merges the high-water marks and
remembers retired identifiers). A corrupt or non-SQLite file is
refused with a clear error instead of being silently replaced.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 2

TABLES = (
    "settings", "counters", "retired_identifiers", "customers",
    "staff", "service_catalog", "inventory_items", "stock_moves",
    "jobs", "job_items", "job_lines", "assignments", "shifts",
    "qc_records", "warnings", "payments", "refunds", "payouts",
    "invoices", "invoice_lines", "retail_sales", "retail_sale_lines",
    "gift_cards", "gift_card_ledger", "claims", "expenses",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS retired_identifiers (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL,
    UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'walk_in',
    credit_limit_cents INTEGER NOT NULL DEFAULT 0,
    account_balance_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'cobbler',
    email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    piece_rate_bps INTEGER NOT NULL DEFAULT 0,
    commission_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS service_catalog (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    unit TEXT NOT NULL DEFAULT 'pair',
    price_cents INTEGER NOT NULL DEFAULT 0,
    turnaround_days INTEGER NOT NULL DEFAULT 5,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    unit TEXT NOT NULL DEFAULT 'piece',
    quantity INTEGER NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    retail_price_cents INTEGER NOT NULL DEFAULT 0,
    supplier TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stock_moves (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES inventory_items(id),
    delta INTEGER NOT NULL, balance_after INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT 'adjust',
    job_id INTEGER REFERENCES jobs(id),
    retail_sale_id INTEGER REFERENCES retail_sales(id),
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    ticket_number TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL DEFAULT 'received',
    rush_level TEXT NOT NULL DEFAULT 'standard',
    currency TEXT NOT NULL DEFAULT 'USD',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    rush_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    discount_bps INTEGER NOT NULL DEFAULT 0,
    storage_fee_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 50,
    deposit_due_cents INTEGER NOT NULL DEFAULT 0,
    intake_on TEXT NOT NULL DEFAULT '',
    promised_on TEXT NOT NULL DEFAULT '',
    assessed_on TEXT NOT NULL DEFAULT '',
    ready_on TEXT NOT NULL DEFAULT '',
    picked_up_on TEXT NOT NULL DEFAULT '',
    cancelled_on TEXT NOT NULL DEFAULT '',
    disposed_on TEXT NOT NULL DEFAULT '',
    storage_assessed_through TEXT NOT NULL DEFAULT '',
    rework_count INTEGER NOT NULL DEFAULT 0,
    qc_passed INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS job_items (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    tag_code TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'pair',
    shoe_type TEXT NOT NULL DEFAULT 'other',
    brand TEXT NOT NULL DEFAULT '', size_label TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '', material TEXT NOT NULL DEFAULT 'other',
    condition TEXT NOT NULL DEFAULT 'good',
    condition_notes TEXT NOT NULL DEFAULT '',
    photo_note TEXT NOT NULL DEFAULT '',
    declared_value_cents INTEGER NOT NULL DEFAULT 0,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'received',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS job_lines (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    item_id INTEGER NOT NULL REFERENCES job_items(id),
    service_id INTEGER REFERENCES service_catalog(id),
    service_code TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    stage TEXT NOT NULL DEFAULT 'other',
    status TEXT NOT NULL DEFAULT 'assigned',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    piece_rate_bps INTEGER NOT NULL DEFAULT 0,
    piece_base_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    minutes INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS shifts (
    id INTEGER PRIMARY KEY,
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    minutes INTEGER NOT NULL DEFAULT 0,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS qc_records (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    staff_id INTEGER REFERENCES staff(id),
    result TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    method TEXT NOT NULL DEFAULT 'phone',
    notes TEXT NOT NULL DEFAULT '', warned_on TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    job_id INTEGER REFERENCES jobs(id),
    retail_sale_id INTEGER REFERENCES retail_sales(id),
    gift_card_id INTEGER REFERENCES gift_cards(id),
    staff_id INTEGER REFERENCES staff(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    paid_on TEXT NOT NULL DEFAULT '',
    commission_bps INTEGER NOT NULL DEFAULT -1,
    idempotency_key TEXT UNIQUE,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    job_id INTEGER REFERENCES jobs(id),
    retail_sale_id INTEGER REFERENCES retail_sales(id),
    gift_card_id INTEGER REFERENCES gift_cards(id),
    staff_id INTEGER REFERENCES staff(id),
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    reason TEXT NOT NULL DEFAULT '',
    commission_bps INTEGER NOT NULL DEFAULT -1,
    refunded_on TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payouts (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    kind TEXT NOT NULL, reference_id INTEGER,
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    paid_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'standard',
    job_id INTEGER REFERENCES jobs(id),
    retail_sale_id INTEGER REFERENCES retail_sales(id),
    customer_id INTEGER REFERENCES customers(id),
    issued_on TEXT NOT NULL, due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    currency TEXT NOT NULL DEFAULT 'USD',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    vat_bps INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    description TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS retail_sales (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    staff_id INTEGER REFERENCES staff(id),
    status TEXT NOT NULL DEFAULT 'completed',
    currency TEXT NOT NULL DEFAULT 'USD',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    refunded_cents INTEGER NOT NULL DEFAULT 0,
    sold_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS retail_sale_lines (
    id INTEGER PRIMARY KEY,
    sale_id INTEGER NOT NULL REFERENCES retail_sales(id),
    item_id INTEGER NOT NULL REFERENCES inventory_items(id),
    sku TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    returned_quantity INTEGER NOT NULL DEFAULT 0,
    unit_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    customer_id INTEGER REFERENCES customers(id),
    currency TEXT NOT NULL DEFAULT 'USD',
    initial_cents INTEGER NOT NULL DEFAULT 0,
    balance_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    issued_on TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_card_ledger (
    id INTEGER PRIMARY KEY,
    gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    kind TEXT NOT NULL, delta_cents INTEGER NOT NULL DEFAULT 0,
    balance_after_cents INTEGER NOT NULL DEFAULT 0,
    job_id INTEGER REFERENCES jobs(id),
    retail_sale_id INTEGER REFERENCES retail_sales(id),
    idempotency_key TEXT UNIQUE,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    item_id INTEGER REFERENCES job_items(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    kind TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    claimed_cents INTEGER NOT NULL DEFAULT 0,
    approved_cents INTEGER NOT NULL DEFAULT 0,
    paid_cents INTEGER NOT NULL DEFAULT 0,
    cap_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL DEFAULT 'open',
    opened_on TEXT NOT NULL DEFAULT '',
    resolved_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    vendor TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    method TEXT NOT NULL DEFAULT 'cash',
    spent_on TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
"""

# Named sequences and where their issued values live, so a counter
# that lags the records can never reissue a number.
_COUNTER_SOURCES = {
    "ticket": ("jobs", "ticket_number", re.compile(r"^T-(\d+)$")),
    "tag": ("job_items", "tag_code", re.compile(r"^SD-(\d+)$", re.I)),
    "invoice": ("invoices", "number", re.compile(r"^INV-(\d+)$", re.I)),
    "gift_card": ("gift_cards", "code",
                  re.compile(r"^GC-(\d+)$", re.I)),
}
COUNTER_NAMES = tuple(_COUNTER_SOURCES)


def counter_floor_rows(tables, name):
    """Highest sequence value already issued in backup ``tables``."""
    source = _COUNTER_SOURCES.get(name)
    if source is None:
        return 0
    table, field, pattern = source
    highest = 0
    for row in tables.get(table, []) or []:
        if isinstance(row, dict):
            match = pattern.match(str(row.get(field, "")))
            if match:
                highest = max(highest, int(match.group(1)))
    return highest


class Store:
    """One SQLite file (or ``:memory:`` for tests)."""

    def __init__(self, path="shoedesk.db"):
        self.path = path or "shoedesk.db"
        self._lock = threading.RLock()
        self._depth = 0
        if self.path != ":memory:":
            directory = os.path.dirname(os.path.abspath(self.path))
            if directory and not os.path.isdir(directory):
                raise ValidationError(
                    f"database directory does not exist: {directory}",
                    "STORE")
            if os.path.isdir(self.path):
                raise ValidationError(
                    f"database path is a directory: {self.path}",
                    "STORE")
            if os.path.exists(self.path) \
                    and os.path.getsize(self.path) == 0:
                raise ValidationError(
                    "database file is empty (0 bytes); refusing to "
                    "treat it as a new shop — delete it explicitly "
                    "if that is intended", "STORE")
        try:
            self._conn = sqlite3.connect(
                self.path, check_same_thread=False,
                isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._migrate()
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database {self.path!r}: "
                f"{self._friendly(exc)}", "STORE") from None

    @staticmethod
    def _friendly(exc):
        text = str(exc)
        if "not a database" in text or "malformed" in text:
            return ("file is not a valid ShoeDesk database "
                    "(corrupt or wrong file)")
        return text

    def _migrate(self):
        with self._lock:
            version = self._conn.execute(
                "PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValidationError(
                    f"database schema v{version} is newer than this "
                    f"version of ShoeDesk Pro (v{SCHEMA_VERSION})",
                    "STORE")
            self._conn.executescript(_SCHEMA)
            # Additive v2 columns: older database files gain them
            # with defaults that preserve the old semantics
            # (commission_bps -1 = "not snapshotted, use the staff
            # member's current rate"; empty currency/deleted_at).
            for table, column, ddl in (
                    ("assignments", "currency",
                     "TEXT NOT NULL DEFAULT ''"),
                    ("shifts", "deleted_at",
                     "TEXT NOT NULL DEFAULT ''"),
                    ("payments", "commission_bps",
                     "INTEGER NOT NULL DEFAULT -1"),
                    ("refunds", "commission_bps",
                     "INTEGER NOT NULL DEFAULT -1"),
                    ("expenses", "deleted_at",
                     "TEXT NOT NULL DEFAULT ''")):
                existing = {row[1] for row in self._conn.execute(
                    f"PRAGMA table_info({table})")}
                if column not in existing:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN "
                        f"{column} {ddl}")
            for key, value in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES (?, ?)", (key, value))
            for name in COUNTER_NAMES:
                self._conn.execute(
                    "INSERT OR IGNORE INTO counters(name, value) "
                    "VALUES (?, 0)", (name,))
            # Repair any counter that lags the records it issued.
            for name in COUNTER_NAMES:
                table, field, pattern = _COUNTER_SOURCES[name]
                highest = 0
                for (value,) in self._conn.execute(
                        f"SELECT {field} FROM {table}"):
                    match = pattern.match(str(value or ""))
                    if match:
                        highest = max(highest, int(match.group(1)))
                if highest:
                    self._conn.execute(
                        "UPDATE counters SET value = MAX(value, ?) "
                        "WHERE name = ?", (highest, name))
            self._conn.execute(
                f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    @contextmanager
    def transaction(self):
        """Re-entrant write transaction; nested calls join the outer."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    def columns(self, table):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        with self._lock:
            return [row[1] for row in self._conn.execute(
                f"PRAGMA table_info({table})")]

    def insert(self, table, values):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        cols = [c for c in values if c != "id"]
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) "
               f"VALUES ({', '.join('?' for _ in cols)})")
        with self._lock:
            try:
                cursor = self._conn.execute(
                    sql, [values[c] for c in cols])
            except sqlite3.IntegrityError as exc:
                raise ValidationError(
                    f"{table}: {self._friendly(exc)}",
                    "STORE") from None
            return cursor.lastrowid

    def update(self, table, row_id, values):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        cols = [c for c in values if c != "id"]
        if not cols:
            return self.get(table, row_id)
        sql = (f"UPDATE {table} SET "
               + ", ".join(f"{c} = ?" for c in cols)
               + " WHERE id = ?")
        with self._lock:
            try:
                self._conn.execute(
                    sql, [values[c] for c in cols] + [row_id])
            except sqlite3.IntegrityError as exc:
                raise ValidationError(
                    f"{table}: {self._friendly(exc)}",
                    "STORE") from None
            return self.get(table, row_id)

    def get(self, table, row_id):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM {table} WHERE id = ?",
                (row_id,)).fetchone()
            return dict(row) if row else None

    def find(self, table, column, value):
        if table not in TABLES or column not in self.columns(table):
            raise ValidationError(
                f"unknown column {table}.{column}", "STORE")
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM {table} WHERE {column} = ?",
                (value,)).fetchone()
            return dict(row) if row else None

    def all(self, table, where="", params=(), order="id"):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        if order:
            sql += f" ORDER BY {order}"
        with self._lock:
            return [dict(row) for row in
                    self._conn.execute(sql, params)]

    def query(self, sql, params=()):
        with self._lock:
            return [dict(row) for row in
                    self._conn.execute(sql, params)]

    def execute(self, sql, params=()):
        with self._lock:
            return self._conn.execute(sql, params)

    def delete(self, table, row_id):
        if table not in TABLES:
            raise ValidationError(f"unknown table {table!r}", "STORE")
        with self._lock:
            cursor = self._conn.execute(
                f"DELETE FROM {table} WHERE id = ?", (row_id,))
            return cursor.rowcount > 0

    # --- settings / counters / retired identifiers ---------------------
    def settings(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        merged.update({row[0]: row[1] for row in rows})
        return merged

    def set_setting(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)))

    def counter_value(self, name):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM counters WHERE name = ?",
                (name,)).fetchone()
            return int(row[0]) if row else 0

    def next_counter(self, name):
        """Next sequence value; high-water only ever moves forward."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO counters(name, value) VALUES (?, 1) "
                "ON CONFLICT(name) DO UPDATE SET value = value + 1",
                (name,))
            return self.counter_value(name)

    def raise_counter(self, name, floor):
        with self._lock:
            self._conn.execute(
                "INSERT INTO counters(name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET "
                "value = MAX(value, excluded.value)", (name, floor))

    def retire_identifier(self, kind, value):
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers"
                "(kind, value) VALUES (?, ?)", (kind, str(value)))

    def is_retired(self, kind, value):
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM retired_identifiers "
                "WHERE kind = ? AND value = ?",
                (kind, str(value))).fetchone()
            return row is not None

    def dump_tables(self):
        """Every table as {name: [row, ...]} for backup."""
        return {table: self.all(table, order=None)
                if table in ("settings", "counters")
                else self.all(table) for table in TABLES}
