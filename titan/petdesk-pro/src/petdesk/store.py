"""SQLite storage for PetDesk Pro (single local file, stdlib only).

Writes run inside BEGIN IMMEDIATE so stock, overlap and balance checks
repeated inside the transaction cannot be doubled by a race between
the CLI and the web dashboard. Foreign keys are enforced.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import PetError

_NOW = "(strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))"

TABLES = (
    "settings", "suppliers", "products", "batches", "stock_movements",
    "waste_records", "purchase_orders", "purchase_order_lines",
    "customers", "pets", "vaccinations", "staff", "shifts", "stations",
    "grooming_services", "kennels", "appointments", "appointment_lines",
    "boarding_stays", "invoices", "invoice_lines", "invoice_line_batches",
    "payments", "loyalty_ledger",
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL DEFAULT 2,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, sku TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    brand TEXT NOT NULL DEFAULT '',
    species TEXT NOT NULL DEFAULT 'other',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    default_shelf_life_days INTEGER NOT NULL DEFAULT 365,
    low_stock_qty INTEGER NOT NULL DEFAULT 0,
    supplier_id INTEGER REFERENCES suppliers(id),
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS idx_products_sku
    ON products(sku) WHERE sku <> '';
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_received INTEGER NOT NULL, qty_remaining INTEGER NOT NULL,
    received_on TEXT NOT NULL, expires_on TEXT NOT NULL,
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    supplier_id INTEGER REFERENCES suppliers(id),
    purchase_order_id INTEGER REFERENCES purchase_orders(id),
    lot_code TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    batch_id INTEGER REFERENCES batches(id),
    delta_qty INTEGER NOT NULL, balance_after_qty INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'adjustment',
    reason TEXT NOT NULL DEFAULT '',
    ref_type TEXT NOT NULL DEFAULT '', ref_id INTEGER,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS waste_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    batch_id INTEGER REFERENCES batches(id),
    qty INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT 'damaged',
    cost_cents INTEGER NOT NULL DEFAULT 0,
    recorded_on TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS purchase_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL DEFAULT 'draft',
    ordered_on TEXT NOT NULL, expected_on TEXT,
    total_cost_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS purchase_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_ordered INTEGER NOT NULL, qty_received INTEGER NOT NULL DEFAULT 0,
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    shelf_life_days INTEGER,
    UNIQUE(purchase_order_id, product_id));
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
    discount_percent INTEGER NOT NULL DEFAULT 0,
    credit_limit_cents INTEGER NOT NULL DEFAULT 0,
    payment_terms_days INTEGER NOT NULL DEFAULT 0,
    loyalty_points INTEGER NOT NULL DEFAULT 0,
    no_show_count INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS pets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    name TEXT NOT NULL, species TEXT NOT NULL DEFAULT 'dog',
    breed TEXT NOT NULL DEFAULT '', sex TEXT NOT NULL DEFAULT '',
    birthdate TEXT, weight_grams INTEGER NOT NULL DEFAULT 5000,
    temperament TEXT NOT NULL DEFAULT 'unknown',
    allergies TEXT NOT NULL DEFAULT '', medical_notes TEXT NOT NULL DEFAULT '',
    handling_flags TEXT NOT NULL DEFAULT '',
    microchip TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS vaccinations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    kind TEXT NOT NULL DEFAULT 'rabies',
    given_on TEXT, expires_on TEXT NOT NULL,
    vet_name TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'groomer',
    phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    skills TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS shifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    work_date TEXT NOT NULL, start_time TEXT NOT NULL,
    end_time TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'assigned',
    notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    max_size_class TEXT NOT NULL DEFAULT 'XL',
    kind TEXT NOT NULL DEFAULT 'grooming_table',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS grooming_services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'other',
    is_addon INTEGER NOT NULL DEFAULT 0,
    base_minutes INTEGER NOT NULL DEFAULT 60,
    extra_minutes_per_size INTEGER NOT NULL DEFAULT 15,
    price_s_cents INTEGER NOT NULL DEFAULT 0,
    price_m_cents INTEGER NOT NULL DEFAULT 0,
    price_l_cents INTEGER NOT NULL DEFAULT 0,
    price_xl_cents INTEGER NOT NULL DEFAULT 0,
    required_skill TEXT NOT NULL DEFAULT '',
    species TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS kennels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    size_class TEXT NOT NULL DEFAULT 'M',
    nightly_rate_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    groomer_id INTEGER REFERENCES staff(id),
    station_id INTEGER REFERENCES stations(id),
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 60,
    status TEXT NOT NULL DEFAULT 'booked',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
    cancellation_fee_cents INTEGER NOT NULL DEFAULT 0,
    refund_due_cents INTEGER NOT NULL DEFAULT 0,
    vaccination_warning TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS appointment_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    service_id INTEGER NOT NULL REFERENCES grooming_services(id),
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS boarding_stays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    kennel_id INTEGER NOT NULL REFERENCES kennels(id),
    checkin_date TEXT NOT NULL, checkout_date TEXT NOT NULL,
    nights INTEGER NOT NULL DEFAULT 1,
    nightly_rate_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'booked',
    actual_checkin_date TEXT, actual_checkout_date TEXT,
    feeding_notes TEXT NOT NULL DEFAULT '',
    vaccination_warning TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER REFERENCES customers(id),
    kind TEXT NOT NULL DEFAULT 'retail',
    status TEXT NOT NULL DEFAULT 'open',
    issued_on TEXT NOT NULL, due_on TEXT,
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    loyalty_discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    paid_cents INTEGER NOT NULL DEFAULT 0,
    appointment_id INTEGER REFERENCES appointments(id),
    boarding_stay_id INTEGER REFERENCES boarding_stays(id),
    is_cancellation_fee INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'product',
    product_id INTEGER REFERENCES products(id),
    service_id INTEGER REFERENCES grooming_services(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    line_gross_cents INTEGER NOT NULL DEFAULT 0);
-- Which original batches a product invoice line was taken from, so
-- voiding an invoice can restock the original batches (original
-- expiry and cost) instead of inventing a fresh batch.
CREATE TABLE IF NOT EXISTS invoice_line_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_line_id INTEGER NOT NULL REFERENCES invoice_lines(id),
    batch_id INTEGER REFERENCES batches(id),
    qty INTEGER NOT NULL,
    expires_on TEXT NOT NULL,
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    lot_code TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER REFERENCES invoices(id),
    appointment_id INTEGER REFERENCES appointments(id),
    customer_id INTEGER REFERENCES customers(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL,
    paid_on TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS loyalty_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    delta_points INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    created_at TEXT NOT NULL DEFAULT {_NOW});
"""


class Store:
    def __init__(self, path="petdesk.db"):
        self.path = path
        self._lock = threading.RLock()
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False,
                                    isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Add columns introduced after the first release to existing
        database files (CREATE TABLE IF NOT EXISTS cannot do that)."""
        additions = {
            "boarding_stays": (
                ("discount_percent",
                 "INTEGER NOT NULL DEFAULT 0"),
                ("actual_checkin_date", "TEXT"),
                ("actual_checkout_date", "TEXT"),
            ),
            "invoices": (
                ("is_cancellation_fee", "INTEGER NOT NULL DEFAULT 0"),
            ),
        }
        for table, columns in additions.items():
            existing = {r[1] for r in self.conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @contextmanager
    def transaction(self):
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def query_one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql, params=()):
        with self.transaction() as conn:
            cur = conn.execute(sql, params)
            return cur.lastrowid

    def close(self):
        with self._lock:
            self.conn.close()

    def table_rows(self, table):
        if table not in TABLES:
            raise PetError(f"Unknown table: {table}")
        return self.query(f"SELECT * FROM {table} ORDER BY id"
                          if table != "settings"
                          else "SELECT * FROM settings ORDER BY key")

    def dump_all(self):
        return {t: self.table_rows(t) for t in TABLES}

    def replace_all(self, data):
        """Replace every table's contents (snapshot restore), atomically."""
        with self.transaction() as conn:
            conn.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(TABLES):
                conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                for row in data.get(table, []):
                    if not row:
                        raise PetError(
                            f"Snapshot table {table} has an empty row.")
                    cols = list(row.keys())
                    placeholders = ",".join("?" * len(cols))
                    conn.execute(
                        f"INSERT INTO {table} ({','.join(cols)}) "
                        f"VALUES ({placeholders})",
                        [row[c] for c in cols])
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise PetError("Snapshot has broken references; restore "
                               "aborted.")
