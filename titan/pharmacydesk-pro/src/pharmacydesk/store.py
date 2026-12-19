"""SQLite storage layer for PharmacyDesk Pro.

A single connection guarded by a re-entrant lock. Mutations should run
inside :meth:`Store.transaction`, which uses ``BEGIN IMMEDIATE`` for the
outermost block and savepoints for nested blocks.
"""

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import (
    BATCH_STATUSES,
    CATEGORIES,
    COUNT_STATUSES,
    MOVEMENT_TYPES,
    PAYMENT_METHODS,
    PO_STATUSES,
    PRESCRIPTION_STATUSES,
    RECALL_STATUSES,
    SALE_STATUSES,
)
from .errors import PharmacyDeskError

SCHEMA_VERSION = 2

_CREATED = "created_at TEXT NOT NULL DEFAULT (datetime('now'))"


def _check_in(column, values):
    listed = ", ".join("'%s'" % value for value in values)
    return "CHECK (%s IN (%s))" % (column, listed)


_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        lead_days INTEGER NOT NULL DEFAULT 3 CHECK (lead_days >= 0),
        notes TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        %s
    )
    """ % _CREATED,
    """
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'otc' %s,
        manufacturer TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT 'unit',
        price_cents INTEGER NOT NULL DEFAULT 0 CHECK (price_cents >= 0),
        cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
        taxable INTEGER NOT NULL DEFAULT 1 CHECK (taxable IN (0, 1)),
        requires_prescription INTEGER NOT NULL DEFAULT 0
            CHECK (requires_prescription IN (0, 1)),
        controlled INTEGER NOT NULL DEFAULT 0 CHECK (controlled IN (0, 1)),
        reorder_point INTEGER NOT NULL DEFAULT 0 CHECK (reorder_point >= 0),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        notes TEXT NOT NULL DEFAULT '',
        %s,
        CHECK (controlled = 0 OR requires_prescription = 1),
        CHECK (category <> 'controlled'
               OR (controlled = 1 AND requires_prescription = 1)),
        CHECK (category <> 'prescription' OR requires_prescription = 1)
    )
    """ % (_check_in("category", CATEGORIES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL REFERENCES products(id),
        supplier_id INTEGER REFERENCES suppliers(id),
        lot TEXT NOT NULL,
        expiry_date TEXT NOT NULL,
        received_date TEXT NOT NULL,
        quantity_received INTEGER NOT NULL CHECK (quantity_received > 0),
        quantity_on_hand INTEGER NOT NULL CHECK (quantity_on_hand >= 0),
        cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
        status TEXT NOT NULL DEFAULT 'active' %s,
        %s,
        UNIQUE (product_id, lot, expiry_date)
    )
    """ % (_check_in("status", BATCH_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        date_of_birth TEXT NOT NULL DEFAULT '',
        allergies TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        %s
    )
    """ % _CREATED,
    """
    CREATE TABLE IF NOT EXISTS prescriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        prescriber TEXT NOT NULL DEFAULT '',
        issued_date TEXT NOT NULL,
        valid_until TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' %s,
        notes TEXT NOT NULL DEFAULT '',
        %s,
        CHECK (valid_until >= issued_date)
    )
    """ % (_check_in("status", PRESCRIPTION_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS prescription_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        prescription_id INTEGER NOT NULL REFERENCES prescriptions(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        quantity_prescribed INTEGER NOT NULL CHECK (quantity_prescribed > 0),
        quantity_dispensed INTEGER NOT NULL DEFAULT 0
            CHECK (quantity_dispensed >= 0),
        dosage_instructions TEXT NOT NULL DEFAULT '',
        refills_allowed INTEGER NOT NULL DEFAULT 0 CHECK (refills_allowed >= 0),
        refills_used INTEGER NOT NULL DEFAULT 0 CHECK (refills_used >= 0),
        refill_cycle INTEGER NOT NULL DEFAULT 0 CHECK (refill_cycle >= 0),
        %s,
        UNIQUE (prescription_id, product_id)
    )
    """ % _CREATED,
    """
    CREATE TABLE IF NOT EXISTS sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER REFERENCES customers(id),
        prescription_id INTEGER REFERENCES prescriptions(id),
        sale_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'completed' %s,
        subtotal_cents INTEGER NOT NULL DEFAULT 0 CHECK (subtotal_cents >= 0),
        tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
        total_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
        notes TEXT NOT NULL DEFAULT '',
        %s
    )
    """ % (_check_in("status", SALE_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS sale_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sale_id INTEGER NOT NULL REFERENCES sales(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        batch_id INTEGER NOT NULL REFERENCES batches(id),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents INTEGER NOT NULL DEFAULT 0
            CHECK (unit_price_cents >= 0),
        line_total_cents INTEGER NOT NULL DEFAULT 0
            CHECK (line_total_cents >= 0),
        rx_cycle INTEGER CHECK (rx_cycle IS NULL OR rx_cycle >= 0),
        %s
    )
    """ % _CREATED,
    """
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sale_id INTEGER NOT NULL REFERENCES sales(id),
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        method TEXT NOT NULL DEFAULT 'cash' %s,
        paid_date TEXT NOT NULL,
        reference TEXT NOT NULL DEFAULT '',
        voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
        %s
    )
    """ % (_check_in("method", PAYMENT_METHODS), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS purchase_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
        order_date TEXT NOT NULL,
        expected_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'draft' %s,
        total_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
        notes TEXT NOT NULL DEFAULT '',
        %s
    )
    """ % (_check_in("status", PO_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS po_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        po_id INTEGER NOT NULL REFERENCES purchase_orders(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        quantity_ordered INTEGER NOT NULL CHECK (quantity_ordered > 0),
        quantity_received INTEGER NOT NULL DEFAULT 0
            CHECK (quantity_received >= 0),
        unit_cost_cents INTEGER NOT NULL DEFAULT 0
            CHECK (unit_cost_cents >= 0),
        %s,
        UNIQUE (po_id, product_id)
    )
    """ % _CREATED,
    """
    CREATE TABLE IF NOT EXISTS stock_movements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL REFERENCES products(id),
        batch_id INTEGER REFERENCES batches(id),
        movement_type TEXT NOT NULL %s,
        quantity_delta INTEGER NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        ref_type TEXT NOT NULL DEFAULT '',
        ref_id INTEGER,
        movement_date TEXT NOT NULL,
        %s
    )
    """ % (_check_in("movement_type", MOVEMENT_TYPES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS recalls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER NOT NULL REFERENCES batches(id),
        reason TEXT NOT NULL DEFAULT '',
        announced_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open' %s,
        affected_quantity INTEGER NOT NULL DEFAULT 0
            CHECK (affected_quantity >= 0),
        closed_date TEXT NOT NULL DEFAULT '',
        %s
    )
    """ % (_check_in("status", RECALL_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS stock_counts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        count_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft' %s,
        notes TEXT NOT NULL DEFAULT '',
        %s
    )
    """ % (_check_in("status", COUNT_STATUSES), _CREATED),
    """
    CREATE TABLE IF NOT EXISTS count_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        count_id INTEGER NOT NULL REFERENCES stock_counts(id),
        batch_id INTEGER NOT NULL REFERENCES batches(id),
        expected_quantity INTEGER NOT NULL CHECK (expected_quantity >= 0),
        counted_quantity INTEGER NOT NULL DEFAULT 0
            CHECK (counted_quantity >= 0),
        variance INTEGER NOT NULL DEFAULT 0,
        %s,
        UNIQUE (count_id, batch_id)
    )
    """ % _CREATED,
]

_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_batches_product ON batches(product_id)",
    "CREATE INDEX IF NOT EXISTS idx_batches_supplier ON batches(supplier_id)",
    "CREATE INDEX IF NOT EXISTS idx_batches_product_expiry_status "
    "ON batches(product_id, expiry_date, status)",
    "CREATE INDEX IF NOT EXISTS idx_prescriptions_customer "
    "ON prescriptions(customer_id)",
    "CREATE INDEX IF NOT EXISTS idx_prescriptions_customer_status "
    "ON prescriptions(customer_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_prescription_items_prescription "
    "ON prescription_items(prescription_id)",
    "CREATE INDEX IF NOT EXISTS idx_prescription_items_product "
    "ON prescription_items(product_id)",
    "CREATE INDEX IF NOT EXISTS idx_sales_customer ON sales(customer_id)",
    "CREATE INDEX IF NOT EXISTS idx_sales_prescription ON sales(prescription_id)",
    "CREATE INDEX IF NOT EXISTS idx_sales_date_status ON sales(sale_date, status)",
    "CREATE INDEX IF NOT EXISTS idx_sale_items_sale ON sale_items(sale_id)",
    "CREATE INDEX IF NOT EXISTS idx_sale_items_product ON sale_items(product_id)",
    "CREATE INDEX IF NOT EXISTS idx_sale_items_batch ON sale_items(batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_payments_sale ON payments(sale_id)",
    "CREATE INDEX IF NOT EXISTS idx_purchase_orders_supplier "
    "ON purchase_orders(supplier_id)",
    "CREATE INDEX IF NOT EXISTS idx_po_items_po ON po_items(po_id)",
    "CREATE INDEX IF NOT EXISTS idx_po_items_product ON po_items(product_id)",
    "CREATE INDEX IF NOT EXISTS idx_movements_product "
    "ON stock_movements(product_id)",
    "CREATE INDEX IF NOT EXISTS idx_movements_batch ON stock_movements(batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_movements_product_date "
    "ON stock_movements(product_id, movement_date)",
    "CREATE INDEX IF NOT EXISTS idx_recalls_batch ON recalls(batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_count_items_count ON count_items(count_id)",
    "CREATE INDEX IF NOT EXISTS idx_count_items_batch ON count_items(batch_id)",
]

_SEED_SETTINGS = (
    ("pharmacy_name", "My Pharmacy"),
    ("currency", "USD"),
    ("tax_bp", "0"),
    ("expiry_warn_days", "90"),
)


# Additive migrations for databases created by older schema versions.
# Each entry is (table, column, column definition); a column is added only
# when missing, so opening an existing database never loses data.
_ADDITIVE_COLUMNS = (
    ("prescription_items", "refill_cycle",
     "INTEGER NOT NULL DEFAULT 0 CHECK (refill_cycle >= 0)"),
    ("sale_items", "rx_cycle",
     "INTEGER CHECK (rx_cycle IS NULL OR rx_cycle >= 0)"),
)


class Store:
    """Thread-safe SQLite store with nested transaction support."""

    def __init__(self, path):
        self.path = os.fspath(path) if not isinstance(path, str) else path
        self.lock = threading.RLock()
        self._depth = 0
        self._closed = False
        is_memory = self.path in (":memory:", "")
        if not is_memory:
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(
            self.path,
            isolation_level=None,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            if not is_memory:
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = NORMAL")
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise PharmacyDeskError(
                    "database schema version %d is newer than supported %d"
                    % (version, SCHEMA_VERSION)
                )
            with self.transaction():
                for statement in _SCHEMA:
                    self.conn.execute(statement)
                for table, column, definition in _ADDITIVE_COLUMNS:
                    existing = {
                        row[1]
                        for row in self.conn.execute(
                            "PRAGMA table_info(%s)" % table)
                    }
                    if existing and column not in existing:
                        self.conn.execute(
                            "ALTER TABLE %s ADD COLUMN %s %s"
                            % (table, column, definition))
                for statement in _INDEXES:
                    self.conn.execute(statement)
                self.conn.executemany(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    _SEED_SETTINGS,
                )
            if version != SCHEMA_VERSION:
                self.conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        except BaseException:
            self.conn.close()
            self._closed = True
            raise

    @property
    def connection(self):
        """Alias for the underlying sqlite3 connection."""
        return self.conn

    def _ensure_open(self):
        if self._closed:
            raise PharmacyDeskError("store is closed")

    @contextmanager
    def transaction(self):
        """Run a block atomically; nested blocks use savepoints.

        Any exception rolls back the current (sub)transaction and is
        re-raised. The store lock is held for the whole block, so a
        transaction is never interleaved with another thread's work.
        """
        with self.lock:
            self._ensure_open()
            if self._depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
                self._depth = 1
                try:
                    yield self
                except BaseException:
                    self._depth = 0
                    self.conn.execute("ROLLBACK")
                    raise
                else:
                    self._depth = 0
                    self.conn.execute("COMMIT")
            else:
                savepoint = "sp_%d" % self._depth
                self.conn.execute("SAVEPOINT %s" % savepoint)
                self._depth += 1
                try:
                    yield self
                except BaseException:
                    self._depth -= 1
                    self.conn.execute("ROLLBACK TO SAVEPOINT %s" % savepoint)
                    self.conn.execute("RELEASE SAVEPOINT %s" % savepoint)
                    raise
                else:
                    self._depth -= 1
                    self.conn.execute("RELEASE SAVEPOINT %s" % savepoint)

    def execute(self, sql, params=()):
        """Execute a statement and return the cursor."""
        with self.lock:
            self._ensure_open()
            return self.conn.execute(sql, params)

    def executemany(self, sql, seq_of_params):
        """Execute a statement for each parameter set; return the cursor."""
        with self.lock:
            self._ensure_open()
            return self.conn.executemany(sql, seq_of_params)

    def one(self, sql, params=()):
        """Return the first row as a dict, or ``None``."""
        with self.lock:
            self._ensure_open()
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def all(self, sql, params=()):
        """Return all rows as a list of dicts."""
        with self.lock:
            self._ensure_open()
            return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def close(self):
        """Close the connection. Safe to call more than once."""
        with self.lock:
            if not self._closed:
                self._closed = True
                self.conn.close()

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
