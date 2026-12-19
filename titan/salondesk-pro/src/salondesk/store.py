"""SQLite storage layer for SalonDesk Pro.

A single SQLite file holds all data (local-first). ``Store(":memory:")``
gives an ephemeral database, which the tests use. Schema creation is
idempotent, so opening an existing file is always safe.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import SalonError

# Columns added after the first release. Existing databases gain them
# through an idempotent migration in Store._create_schema, so a charge
# can be linked to the package or product sale it came from (voiding
# such a charge then reverses the package/stock effect).
_CHARGE_ADDED_COLUMNS = {
    "package_id": "INTEGER REFERENCES packages(id)",
    "product_id": "INTEGER REFERENCES products(id)",
    "qty": "INTEGER",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    birthday TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS stylists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'stylist',
    commission_bp INTEGER NOT NULL DEFAULT 3000,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_cents INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    name TEXT NOT NULL,
    total_sessions INTEGER NOT NULL,
    used_sessions INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL,
    expires_on TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    stylist_id INTEGER NOT NULL REFERENCES stylists(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    station_id INTEGER NOT NULL REFERENCES stations(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '',
    package_id INTEGER REFERENCES packages(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 5,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    description TEXT NOT NULL,
    subtotal_cents INTEGER NOT NULL,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL,
    paid_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    due_on TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    package_id INTEGER REFERENCES packages(id),
    product_id INTEGER REFERENCES products(id),
    qty INTEGER
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    charge_id INTEGER NOT NULL REFERENCES charges(id),
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    preferred_date TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'waiting',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    client_id INTEGER REFERENCES clients(id),
    balance_cents INTEGER NOT NULL,
    initial_cents INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    spent_on TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_appointments_start ON appointments(start_at);
CREATE INDEX IF NOT EXISTS idx_appointments_stylist ON appointments(stylist_id, start_at);
CREATE INDEX IF NOT EXISTS idx_appointments_station ON appointments(station_id, start_at);
CREATE INDEX IF NOT EXISTS idx_charges_client ON charges(client_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_charge ON payments(charge_id);
CREATE INDEX IF NOT EXISTS idx_waitlist_status ON waitlist(status, preferred_date);
"""


class Store:
    """Owns the SQLite connection, its lock and the schema.

    The connection runs in autocommit mode; multi-step operations use
    :meth:`transaction`, which takes the store lock and issues
    ``BEGIN IMMEDIATE`` so check-then-write sequences (booking,
    completing, paying) cannot race, even across connections to the
    same file.
    """

    def __init__(self, path: str = ":memory:"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self.lock = threading.RLock()
        self._tx_depth = 0
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.isolation_level = None  # autocommit; explicit transactions
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            self._create_schema()

    def _create_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        existing = {
            row[1]
            for row in self.conn.execute("PRAGMA table_info(charges)").fetchall()
        }
        for column, declaration in _CHARGE_ADDED_COLUMNS.items():
            if column not in existing:
                self.conn.execute(
                    f"ALTER TABLE charges ADD COLUMN {column} {declaration}"
                )

    @contextmanager
    def transaction(self):
        """Run the wrapped block atomically under the store lock.

        Re-entrant: a nested block runs under a SAVEPOINT, so if the
        inner block fails and the caller catches the error, only the
        inner block's writes are rolled back and the outer transaction
        can continue. An uncaught failure rolls back everything.
        ``sqlite3.OperationalError`` (locked database, I/O error, ...)
        is re-raised as :class:`SalonError` so callers see one error
        family instead of raw sqlite exceptions.
        """
        with self.lock:
            if self._tx_depth > 0:
                savepoint = f"salondesk_sp_{self._tx_depth}"
                self.conn.execute(f"SAVEPOINT {savepoint}")
                self._tx_depth += 1
                try:
                    yield self.conn
                except BaseException as exc:
                    self._tx_depth -= 1
                    self.conn.execute(f"ROLLBACK TO {savepoint}")
                    self.conn.execute(f"RELEASE {savepoint}")
                    if isinstance(exc, sqlite3.OperationalError):
                        raise SalonError(f"Database error: {exc}") from exc
                    raise
                else:
                    self._tx_depth -= 1
                    self.conn.execute(f"RELEASE {savepoint}")
                return
            try:
                self.conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise SalonError(f"Database error: {exc}") from exc
            self._tx_depth = 1
            try:
                yield self.conn
            except BaseException as exc:
                self._tx_depth = 0
                try:
                    self.conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.OperationalError):
                    raise SalonError(f"Database error: {exc}") from exc
                raise
            else:
                self._tx_depth = 0
                try:
                    self.conn.execute("COMMIT")
                except sqlite3.OperationalError as exc:
                    try:
                        self.conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise SalonError(f"Database error: {exc}") from exc

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
