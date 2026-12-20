"""SQLite storage layer for BakeryDesk Pro.

A single SQLite file holds all data (local-first). ``Store(":memory:")``
gives an ephemeral database, which the tests use. Schema creation is
idempotent, so opening an existing file is always safe. No network
access of any kind is performed by this product.

Concurrency: several processes (for example the CLI and the web
dashboard, or two CLI invocations) may open the same database file.
Every write therefore runs inside ``BEGIN IMMEDIATE`` (see
:meth:`Store.transaction`), which takes SQLite's reserved write lock
up front, and stock/conflict/balance checks are repeated inside that
transaction. A competing writer waits on ``busy_timeout`` instead of
acting on stale state, so ingredient stock, finished-goods stock,
station capacity and payments cannot be doubled by a race.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import BakeryError

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'kg',
    supplier TEXT NOT NULL DEFAULT '',
    cost_per_unit_cents INTEGER NOT NULL DEFAULT 0,
    stock_milli INTEGER NOT NULL DEFAULT 0,
    low_stock_milli INTEGER NOT NULL DEFAULT 0,
    expiry_date TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name, unit)
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
    delta_milli INTEGER NOT NULL,
    balance_after_milli INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'adjustment',
    reason TEXT NOT NULL DEFAULT '',
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'pastry',
    description TEXT NOT NULL DEFAULT '',
    yield_qty INTEGER NOT NULL DEFAULT 1,
    allergens TEXT NOT NULL DEFAULT '',
    shelf_life_hours INTEGER NOT NULL DEFAULT 24,
    sale_price_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name)
);
CREATE TABLE IF NOT EXISTS recipe_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
    qty_per_batch_milli INTEGER NOT NULL,
    UNIQUE(product_id, ingredient_id)
);
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'oven',
    capacity_qty INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name)
);
CREATE TABLE IF NOT EXISTS production_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    batches INTEGER NOT NULL DEFAULT 1,
    qty_planned INTEGER NOT NULL,
    station_id INTEGER REFERENCES stations(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    produced_qty INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS finished_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    production_id INTEGER REFERENCES production_orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_remaining INTEGER NOT NULL DEFAULT 0,
    produced_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waste_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    production_id INTEGER REFERENCES production_orders(id),
    finished_batch_id INTEGER REFERENCES finished_batches(id),
    qty INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'unsold',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    recorded_on TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'retail',
    tier TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    discount_percent INTEGER NOT NULL DEFAULT 0,
    credit_limit_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS cake_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    product_id INTEGER REFERENCES products(id),
    title TEXT NOT NULL DEFAULT '',
    flavor TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT 'medium',
    inscription TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    extras_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 50,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'inquiry',
    fulfillment TEXT NOT NULL DEFAULT 'pickup',
    pickup_at TEXT NOT NULL,
    delivery_address TEXT NOT NULL DEFAULT '',
    cancellation_fee_cents INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER REFERENCES customers(id),
    sold_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS sale_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sale_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_line_id INTEGER NOT NULL REFERENCES sale_lines(id),
    finished_batch_id INTEGER NOT NULL REFERENCES finished_batches(id),
    qty INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    issued_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS invoice_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_line_id INTEGER NOT NULL REFERENCES invoice_lines(id),
    finished_batch_id INTEGER NOT NULL REFERENCES finished_batches(id),
    qty INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER REFERENCES customers(id),
    cake_order_id INTEGER REFERENCES cake_orders(id),
    sale_id INTEGER REFERENCES sales(id),
    invoice_id INTEGER REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    paid_on TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'baker',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS shifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    station_id INTEGER REFERENCES stations(id),
    role TEXT NOT NULL DEFAULT 'baker',
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'assigned',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_movements_ingredient
    ON stock_movements(ingredient_id, id);
CREATE INDEX IF NOT EXISTS idx_recipe_product ON recipe_lines(product_id);
CREATE INDEX IF NOT EXISTS idx_production_start
    ON production_orders(start_at, status);
CREATE INDEX IF NOT EXISTS idx_production_station
    ON production_orders(station_id, status);
CREATE INDEX IF NOT EXISTS idx_finished_product
    ON finished_batches(product_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_cake_customer ON cake_orders(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_cake_pickup ON cake_orders(pickup_at, status);
CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(sold_on, status);
CREATE INDEX IF NOT EXISTS idx_sale_lines_sale ON sale_lines(sale_id);
CREATE INDEX IF NOT EXISTS idx_invoices_customer ON invoices(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_cake ON payments(cake_order_id);
CREATE INDEX IF NOT EXISTS idx_payments_sale ON payments(sale_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);
CREATE INDEX IF NOT EXISTS idx_shifts_staff ON shifts(staff_id, status);
CREATE INDEX IF NOT EXISTS idx_waste_date ON waste_records(recorded_on);
"""

# Dependency order for CSV/snapshot import (parents before children).
TABLES = (
    "settings", "ingredients", "stock_movements", "products",
    "recipe_lines", "stations", "production_orders", "finished_batches",
    "waste_records", "customers", "cake_orders", "sales", "sale_lines",
    "sale_allocations", "invoices", "invoice_lines",
    "invoice_allocations", "payments", "staff", "shifts",
)


class Store:
    """Owns the SQLite connection and the write-transaction discipline."""

    def __init__(self, path: str = "bakerydesk.db"):
        self.path = path
        self._lock = threading.RLock()
        self._txn_depth = 0
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._conn.execute("PRAGMA foreign_keys = ON")
                # Writers in other processes wait for the write lock
                # rather than failing (or, worse, reading stale state).
                self._conn.execute("PRAGMA busy_timeout = 10000")
                if path != ":memory:":
                    self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.executescript(SCHEMA)
        except BaseException:
            self._conn.close()
            raise

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @contextmanager
    def transaction(self):
        """Run a block atomically under SQLite's write lock.

        The outermost block issues ``BEGIN IMMEDIATE`` so the reserved
        write lock is held from the first read inside the block: no
        other process can change the rows being checked until COMMIT.
        Callers must therefore (re-)check state, conflicts and balances
        *inside* the block. Nested blocks use a savepoint, so an inner
        failure rolls back only the inner work. Commits on success,
        rolls back on any error.
        """
        with self._lock:
            if self._txn_depth:
                savepoint = f"bakerydesk_sp_{self._txn_depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                self._txn_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO {savepoint}")
                    self._conn.execute(f"RELEASE {savepoint}")
                    raise
                else:
                    self._conn.execute(f"RELEASE {savepoint}")
                finally:
                    self._txn_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._txn_depth = 1
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                try:
                    self._conn.execute("COMMIT")
                except BaseException:
                    # A deferred foreign-key violation surfaces at
                    # COMMIT with the transaction still active; roll
                    # it back so the connection is usable again.
                    self._conn.execute("ROLLBACK")
                    raise
            finally:
                self._txn_depth = 0

    def table_columns(self, table: str) -> list:
        """Return column metadata dicts for ``table`` (name/type/notnull/pk)."""
        if table not in TABLES:
            raise BakeryError(f"Unknown table: {table!r}")
        with self._lock:
            rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict:
        """Row count per table."""
        with self._lock:
            return {
                table: self._conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in TABLES
            }

    def close(self) -> None:
        with self._lock:
            if self.path != ":memory:":
                # Fold the write-ahead log back into the main file so
                # copying just the .db file after a clean shutdown
                # cannot silently lose recent commits. Best effort.
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
