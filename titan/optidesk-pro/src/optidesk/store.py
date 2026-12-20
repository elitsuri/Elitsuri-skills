"""SQLite storage layer for OptiDesk Pro.

A single SQLite file holds all data (local-first). ``Store(":memory:")``
gives an ephemeral database, which the tests use. Schema creation is
idempotent, so opening an existing file is always safe. No network
access of any kind is performed by this product.

Concurrency: several processes (for example the CLI and the web
dashboard, or two CLI invocations) may open the same database file.
Every write therefore runs inside ``BEGIN IMMEDIATE`` (see
:meth:`Store.transaction`), which takes SQLite's reserved write lock
up front, and state/balance/stock checks are repeated inside that
transaction. A competing writer waits on ``busy_timeout`` instead of
acting on stale state, so frame reservations, stock movements,
payments and bookings cannot be doubled by a race.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import OptiError

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    birth_year INTEGER,
    address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS optometrists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    license_no TEXT NOT NULL DEFAULT '',
    specialties TEXT NOT NULL DEFAULT '',
    working_hours TEXT NOT NULL DEFAULT '{}',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    equipment TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS exam_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_agorot INTEGER NOT NULL,
    requires_room INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'lab',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS prescriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    prescriber TEXT NOT NULL DEFAULT '',
    issued_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    r_sph_q INTEGER NOT NULL,
    r_cyl_q INTEGER NOT NULL DEFAULT 0,
    r_axis INTEGER,
    r_add_q INTEGER NOT NULL DEFAULT 0,
    l_sph_q INTEGER NOT NULL,
    l_cyl_q INTEGER NOT NULL DEFAULT 0,
    l_axis INTEGER,
    l_add_q INTEGER NOT NULL DEFAULT 0,
    pd_tenths INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    brand TEXT NOT NULL,
    model TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    sku TEXT NOT NULL DEFAULT '',
    supplier_id INTEGER REFERENCES suppliers(id),
    cost_agorot INTEGER NOT NULL DEFAULT 0,
    price_agorot INTEGER NOT NULL,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS lenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    lens_type TEXT NOT NULL DEFAULT 'single',
    refractive_index TEXT NOT NULL DEFAULT '1.50',
    coatings TEXT NOT NULL DEFAULT '',
    supplier_id INTEGER REFERENCES suppliers(id),
    cost_agorot INTEGER NOT NULL DEFAULT 0,
    price_agorot INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    prescription_id INTEGER REFERENCES prescriptions(id),
    frame_id INTEGER REFERENCES frames(id),
    lens_id INTEGER REFERENCES lenses(id),
    lens_qty INTEGER NOT NULL DEFAULT 2,
    frame_price_agorot INTEGER NOT NULL DEFAULT 0,
    lens_price_agorot INTEGER NOT NULL DEFAULT 0,
    extras_agorot INTEGER NOT NULL DEFAULT 0,
    discount_agorot INTEGER NOT NULL DEFAULT 0,
    vat_inclusive INTEGER NOT NULL DEFAULT 1,
    gross_agorot INTEGER NOT NULL DEFAULT 0,
    net_agorot INTEGER NOT NULL DEFAULT 0,
    vat_agorot INTEGER NOT NULL DEFAULT 0,
    paid_agorot INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',
    promised_on TEXT,
    due_on TEXT,
    delivered_on TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS order_extras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    description TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_agorot INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    frame_id INTEGER NOT NULL REFERENCES frames(id),
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    order_id INTEGER REFERENCES orders(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS lab_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    reference TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    sent_on TEXT,
    expected_on TEXT,
    received_on TEXT,
    cost_agorot INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    amount_agorot INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS warranties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    starts_on TEXT NOT NULL,
    frame_months INTEGER NOT NULL DEFAULT 12,
    lens_months INTEGER NOT NULL DEFAULT 24,
    frame_expires_on TEXT NOT NULL,
    lens_expires_on TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS warranty_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    warranty_id INTEGER NOT NULL REFERENCES warranties(id),
    component TEXT NOT NULL DEFAULT 'frame',
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    opened_on TEXT NOT NULL,
    resolved_on TEXT,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    optometrist_id INTEGER NOT NULL REFERENCES optometrists(id),
    exam_type_id INTEGER NOT NULL REFERENCES exam_types(id),
    room_id INTEGER REFERENCES rooms(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_agorot INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    exam_type_id INTEGER NOT NULL REFERENCES exam_types(id),
    optometrist_id INTEGER REFERENCES optometrists(id),
    preferred_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_prescriptions_customer
    ON prescriptions(customer_id, issued_on);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, created_at);
CREATE INDEX IF NOT EXISTS idx_appointments_start ON appointments(start_at);
CREATE INDEX IF NOT EXISTS idx_appointments_optometrist
    ON appointments(optometrist_id, start_at);
CREATE INDEX IF NOT EXISTS idx_stock_frame ON stock_movements(frame_id);
CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id);
"""

# All user-data tables, in foreign-key-safe insertion order (parents
# before children) for snapshot import.
TABLES = [
    "customers",
    "optometrists",
    "rooms",
    "exam_types",
    "suppliers",
    "prescriptions",
    "frames",
    "lenses",
    "orders",
    "order_extras",
    "stock_movements",
    "lab_orders",
    "payments",
    "warranties",
    "warranty_claims",
    "appointments",
    "waitlist",
]


class Store:
    """Owns one SQLite connection; safe to share across web threads."""

    def __init__(self, path: str = "optidesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        try:
            # isolation_level=None: autocommit mode, so transaction()
            # controls BEGIN IMMEDIATE / COMMIT / ROLLBACK explicitly
            # instead of sqlite3's implicit deferred BEGIN.
            self._conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None,
                timeout=10.0)
        except sqlite3.Error as exc:
            raise OptiError(f"Cannot open database {path!r}: {exc}") from exc
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._txn_depth = 0
        try:
            with self._lock:
                self._conn.execute("PRAGMA foreign_keys = ON")
                # Writers in other processes wait for the write lock
                # rather than failing (or, worse, reading stale state).
                self._conn.execute("PRAGMA busy_timeout = 10000")
                if path != ":memory:":
                    self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.executescript(SCHEMA)
                # Migration for databases created before the UNIQUE
                # constraint on warranties.order_id (one warranty per
                # order). Existing duplicates make this fail; surface
                # that clearly instead of silently keeping them.
                try:
                    self._conn.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS"
                        " idx_warranties_order_unique ON warranties(order_id)")
                except sqlite3.IntegrityError as exc:
                    raise OptiError(
                        "This database contains more than one warranty "
                        "for the same order, which OptiDesk Pro does "
                        "not allow (one warranty per order). Remove "
                        "the duplicate warranty rows (keep one per "
                        "order_id) and open the database again. "
                        f"SQLite said: {exc}") from exc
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
        Callers must therefore (re-)check state, balances and stock
        *inside* the block. Nested blocks use a savepoint, so an inner
        failure rolls back only the inner work. Commits on success,
        rolls back on any error.
        """
        with self._lock:
            if self._txn_depth:
                savepoint = f"optidesk_sp_{self._txn_depth}"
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
            raise OptiError(f"Unknown table: {table!r}")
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
                # that copying just the .db file after a clean shutdown
                # cannot silently lose the most recent commits that
                # still lived only in the -wal sidecar. Best effort:
                # if another connection is still open the checkpoint
                # simply does less, and closing must not fail for it.
                try:
                    self._conn.execute(
                        "PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
