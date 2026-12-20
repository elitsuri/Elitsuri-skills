"""SQLite storage layer for FloristDesk Pro.

A single SQLite file holds all data (local-first).
``Store(":memory:")`` gives an ephemeral database, which the tests
use. Schema creation is idempotent. No network access is performed.

Concurrency: several processes (CLI, web dashboard) may open the same
file. Every write runs inside ``BEGIN IMMEDIATE`` (see
:meth:`Store.transaction`), which takes SQLite's reserved write lock
up front, and stock/capacity/balance checks are repeated inside that
transaction, so stems, delivery slots and payments cannot be doubled
by a race. Foreign keys are enforced on every connection.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import FloristError

_NOW = "(strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS varieties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    stem_cost_cents INTEGER NOT NULL DEFAULT 0,
    default_shelf_life_days INTEGER NOT NULL DEFAULT 7,
    low_stock_stems INTEGER NOT NULL DEFAULT 0,
    supplier_id INTEGER REFERENCES suppliers(id),
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name, color)
);
CREATE TABLE IF NOT EXISTS flower_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variety_id INTEGER NOT NULL REFERENCES varieties(id),
    qty_received INTEGER NOT NULL,
    qty_remaining INTEGER NOT NULL,
    received_on TEXT NOT NULL,
    shelf_life_days INTEGER NOT NULL,
    expires_on TEXT NOT NULL,
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    supplier_id INTEGER REFERENCES suppliers(id),
    purchase_order_id INTEGER REFERENCES purchase_orders(id),
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variety_id INTEGER NOT NULL REFERENCES varieties(id),
    batch_id INTEGER REFERENCES flower_batches(id),
    delta_stems INTEGER NOT NULL,
    balance_after_stems INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'adjustment',
    reason TEXT NOT NULL DEFAULT '',
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id INTEGER,
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS waste_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variety_id INTEGER NOT NULL REFERENCES varieties(id),
    batch_id INTEGER REFERENCES flower_batches(id),
    stems INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT 'unsold',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    recorded_on TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL DEFAULT 'draft',
    ordered_on TEXT NOT NULL,
    expected_on TEXT,
    total_cost_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS purchase_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    variety_id INTEGER NOT NULL REFERENCES varieties(id),
    stems_ordered INTEGER NOT NULL,
    stems_received INTEGER NOT NULL DEFAULT 0,
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    shelf_life_days INTEGER,
    UNIQUE(purchase_order_id, variety_id)
);
CREATE TABLE IF NOT EXISTS addons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'other',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS arrangements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'bouquet',
    description TEXT NOT NULL DEFAULT '',
    price_cents INTEGER NOT NULL DEFAULT 0,
    prep_minutes INTEGER NOT NULL DEFAULT 30,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS recipe_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    arrangement_id INTEGER NOT NULL REFERENCES arrangements(id),
    variety_id INTEGER NOT NULL REFERENCES varieties(id),
    stems INTEGER NOT NULL,
    UNIQUE(arrangement_id, variety_id)
);
CREATE TABLE IF NOT EXISTS arrangement_addons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    arrangement_id INTEGER NOT NULL REFERENCES arrangements(id),
    addon_id INTEGER NOT NULL REFERENCES addons(id),
    qty INTEGER NOT NULL DEFAULT 1,
    UNIQUE(arrangement_id, addon_id)
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'retail',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    discount_percent INTEGER NOT NULL DEFAULT 0,
    credit_limit_cents INTEGER NOT NULL DEFAULT 0,
    payment_terms_days INTEGER NOT NULL DEFAULT 30,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS occasions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    kind TEXT NOT NULL DEFAULT 'birthday',
    recipient_name TEXT NOT NULL DEFAULT '',
    month INTEGER NOT NULL,
    day INTEGER NOT NULL,
    year INTEGER,
    remind_days_before INTEGER NOT NULL DEFAULT 7,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS delivery_zones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    fee_cents INTEGER NOT NULL DEFAULT 0,
    min_order_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS delivery_slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 10,
    UNIQUE(slot_date, start_time, end_time)
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'florist',
    phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    max_orders_per_day INTEGER NOT NULL DEFAULT 20,
    max_deliveries_per_slot INTEGER NOT NULL DEFAULT 8,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS shifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'assigned',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    arrangement_id INTEGER NOT NULL REFERENCES arrangements(id),
    qty INTEGER NOT NULL DEFAULT 1,
    frequency TEXT NOT NULL DEFAULT 'weekly',
    status TEXT NOT NULL DEFAULT 'active',
    start_on TEXT NOT NULL,
    next_due_on TEXT NOT NULL,
    end_on TEXT,
    fulfillment TEXT NOT NULL DEFAULT 'delivery',
    delivery_zone_id INTEGER REFERENCES delivery_zones(id),
    recipient_name TEXT NOT NULL DEFAULT '',
    recipient_address TEXT NOT NULL DEFAULT '',
    card_message TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    title TEXT NOT NULL DEFAULT '',
    event_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    guaranteed_minimum_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 30,
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    valid_until TEXT,
    converted_order_id INTEGER REFERENCES orders(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS quote_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id INTEGER NOT NULL REFERENCES quotes(id),
    arrangement_id INTEGER REFERENCES arrangements(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    kind TEXT NOT NULL DEFAULT 'standard',
    status TEXT NOT NULL DEFAULT 'draft',
    fulfillment TEXT NOT NULL DEFAULT 'pickup',
    scheduled_at TEXT NOT NULL,
    delivery_zone_id INTEGER REFERENCES delivery_zones(id),
    delivery_slot_id INTEGER REFERENCES delivery_slots(id),
    delivery_fee_cents INTEGER NOT NULL DEFAULT 0,
    recipient_name TEXT NOT NULL DEFAULT '',
    recipient_phone TEXT NOT NULL DEFAULT '',
    recipient_address TEXT NOT NULL DEFAULT '',
    card_message TEXT NOT NULL DEFAULT '',
    substitution_note TEXT NOT NULL DEFAULT '',
    florist_id INTEGER REFERENCES staff(id),
    driver_id INTEGER REFERENCES staff(id),
    quote_id INTEGER REFERENCES quotes(id),
    subscription_id INTEGER REFERENCES subscriptions(id),
    subscription_due_on TEXT,
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 0,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    stock_consumed INTEGER NOT NULL DEFAULT 0,
    cancellation_fee_cents INTEGER NOT NULL DEFAULT 0,
    cancellation_fee_percent INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW},
    updated_at TEXT NOT NULL DEFAULT {_NOW},
    UNIQUE(subscription_id, subscription_due_on)
);
CREATE TABLE IF NOT EXISTS order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    arrangement_id INTEGER REFERENCES arrangements(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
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
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS sale_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    arrangement_id INTEGER REFERENCES arrangements(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_id INTEGER REFERENCES orders(id),
    issued_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    arrangement_id INTEGER REFERENCES arrangements(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'payment',
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    paid_on TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW}
);
CREATE INDEX IF NOT EXISTS idx_batches_variety_expiry
    ON flower_batches(variety_id, expires_on);
CREATE INDEX IF NOT EXISTS idx_movements_variety
    ON stock_movements(variety_id, id);
CREATE INDEX IF NOT EXISTS idx_orders_scheduled
    ON orders(scheduled_at, status);
CREATE INDEX IF NOT EXISTS idx_orders_slot
    ON orders(delivery_slot_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_entity
    ON payments(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_shifts_staff
    ON shifts(staff_id, start_at);
"""

# Snapshot/CSV table order respects foreign keys (parents first).
TABLES = (
    "settings", "suppliers", "varieties", "addons", "arrangements",
    "recipe_lines", "arrangement_addons", "customers", "occasions",
    "delivery_zones", "delivery_slots", "staff", "shifts",
    "purchase_orders", "purchase_order_lines", "flower_batches",
    "stock_movements", "waste_records", "subscriptions", "orders",
    "order_lines", "quotes", "quote_lines", "sales", "sale_lines",
    "invoices", "invoice_lines", "payments",
)


class Store:
    """Owns one SQLite connection; all writes go through transaction()."""

    def __init__(self, path: str = "floristdesk.db"):
        if not isinstance(path, str) or not path.strip():
            raise FloristError(
                "Database path must not be empty; pass a file path "
                "such as 'floristdesk.db'.")
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        try:
            self._conn = sqlite3.connect(path, timeout=30.0,
                                         isolation_level=None,
                                         check_same_thread=False)
        except sqlite3.Error as exc:
            raise FloristError(f"Cannot open database {path!r}: {exc}") from None
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 30000")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(SCHEMA)

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE write transaction; nested calls join it.

        Any exception rolls the whole unit back, so multi-step
        operations (production consuming FEFO stock, receiving a
        purchase order, converting a quote) never half-apply.
        """
        with self._lock:
            if self._depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._conn
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if self._depth == 0:
                    self._conn.execute("COMMIT")

    def query(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params)]

    def query_one(self, sql: str, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def columns(self, table: str) -> list[dict]:
        if table not in TABLES:
            raise FloristError(f"Unknown table: {table!r}.")
        return self.query(f"PRAGMA table_info({table})")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
