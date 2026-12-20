"""SQLite storage layer for CateringDesk Pro.

A single SQLite file holds all data (local-first). ``Store(":memory:")``
gives an ephemeral database, which the tests use. Schema creation is
idempotent, so opening an existing file is always safe. No network
access of any kind is performed by this product.

Concurrency: several processes (for example the CLI and the web
dashboard, or two CLI invocations) may open the same database file.
Every write therefore runs inside ``BEGIN IMMEDIATE`` (see
:meth:`Store.transaction`), which takes SQLite's reserved write lock
up front, and conflict/balance checks are repeated inside that
transaction. A competing writer waits on ``busy_timeout`` instead of
acting on stale state, so venue bookings, staff assignments,
equipment reservations and payments cannot be doubled by a race.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import CateringError

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    dietary_notes TEXT NOT NULL DEFAULT '',
    allergy_notes TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS venues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    capacity INTEGER NOT NULL DEFAULT 0,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS menu_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'main',
    description TEXT NOT NULL DEFAULT '',
    price_per_guest_cents INTEGER NOT NULL DEFAULT 0,
    min_guests INTEGER NOT NULL DEFAULT 1,
    allergens TEXT NOT NULL DEFAULT '',
    dietary_tags TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS menu_packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_per_guest_cents INTEGER NOT NULL DEFAULT 0,
    min_guests INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS package_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL REFERENCES menu_packages(id),
    menu_item_id INTEGER NOT NULL REFERENCES menu_items(id),
    qty_per_guest_milli INTEGER NOT NULL DEFAULT 1000,
    UNIQUE(package_id, menu_item_id)
);
CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'kg',
    supplier TEXT NOT NULL DEFAULT '',
    unit_cost_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name, unit)
);
CREATE TABLE IF NOT EXISTS recipe_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    menu_item_id INTEGER NOT NULL REFERENCES menu_items(id),
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
    qty_per_guest_milli INTEGER NOT NULL,
    UNIQUE(menu_item_id, ingredient_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    venue_id INTEGER REFERENCES venues(id),
    title TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'other',
    status TEXT NOT NULL DEFAULT 'inquiry',
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    expected_guests INTEGER NOT NULL DEFAULT 50,
    guaranteed_guests INTEGER NOT NULL DEFAULT 0,
    final_guests INTEGER,
    cancellation_fee_cents INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    package_id INTEGER REFERENCES menu_packages(id),
    status TEXT NOT NULL DEFAULT 'draft',
    billable_guests INTEGER NOT NULL,
    per_guest_cents INTEGER NOT NULL DEFAULT 0,
    food_cents INTEGER NOT NULL DEFAULT 0,
    extras_cents INTEGER NOT NULL DEFAULT 0,
    discount_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    gross_cents INTEGER NOT NULL DEFAULT 0,
    deposit_percent INTEGER NOT NULL DEFAULT 30,
    deposit_required_cents INTEGER NOT NULL DEFAULT 0,
    valid_until TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    accepted_at TEXT
);
CREATE TABLE IF NOT EXISTS quote_extras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id INTEGER NOT NULL REFERENCES quotes(id),
    kind TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'waiter',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS staff_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    role TEXT NOT NULL DEFAULT 'waiter',
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'assigned',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS equipment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    quantity_total INTEGER NOT NULL DEFAULT 0,
    rental_price_cents INTEGER NOT NULL DEFAULT 0,
    replacement_cost_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS equipment_reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    equipment_id INTEGER NOT NULL REFERENCES equipment(id),
    qty INTEGER NOT NULL DEFAULT 1,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved',
    damage_charge_cents INTEGER NOT NULL DEFAULT 0,
    damage_recorded INTEGER NOT NULL DEFAULT 0,
    out_of_service INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS prep_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'prep',
    due_at TEXT NOT NULL,
    offset_minutes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    completed_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    quote_id INTEGER REFERENCES quotes(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'bank_transfer',
    paid_on TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_at);
CREATE INDEX IF NOT EXISTS idx_events_venue ON events(venue_id, status);
CREATE INDEX IF NOT EXISTS idx_quotes_event ON quotes(event_id, status);
CREATE INDEX IF NOT EXISTS idx_assign_staff ON staff_assignments(staff_id, status);
CREATE INDEX IF NOT EXISTS idx_reserv_equip ON equipment_reservations(equipment_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_event ON payments(event_id);
CREATE INDEX IF NOT EXISTS idx_prep_event ON prep_tasks(event_id, due_at);
"""

# Dependency order for CSV/snapshot import (parents before children).
TABLES = (
    "settings", "clients", "venues", "menu_items", "menu_packages",
    "package_items", "ingredients", "recipe_lines", "events",
    "quotes", "quote_extras", "staff", "staff_assignments",
    "equipment", "equipment_reservations", "prep_tasks", "payments",
)


class Store:
    """Owns the SQLite connection and the write-transaction discipline."""

    def __init__(self, path: str = "cateringdesk.db"):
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
                self._migrate_reservation_damage_columns()
        except BaseException:
            self._conn.close()
            raise

    def _migrate_reservation_damage_columns(self) -> None:
        """Add damage-tracking columns to pre-existing databases.

        ``damage_recorded`` marks that a damage/loss charge was
        recorded (even an explicit 0), so returning damaged units can
        never erase the charge; ``out_of_service`` keeps damaged
        units out of availability until they are repaired. Legacy
        damaged/lost rows, and returned rows still carrying a charge,
        are backfilled as recorded and out of service.
        """
        columns = {row[1] for row in self._conn.execute(
            "PRAGMA table_info(equipment_reservations)")}
        added = False
        for column in ("damage_recorded", "out_of_service"):
            if column not in columns:
                self._conn.execute(
                    f"ALTER TABLE equipment_reservations ADD COLUMN "
                    f"{column} INTEGER NOT NULL DEFAULT 0")
                added = True
        if added:
            self._conn.execute(
                "UPDATE equipment_reservations SET damage_recorded = 1, "
                "out_of_service = 1 WHERE status IN ('damaged', 'lost') "
                "OR (status = 'returned' AND damage_charge_cents > 0)")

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
                savepoint = f"cateringdesk_sp_{self._txn_depth}"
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
            raise CateringError(f"Unknown table: {table!r}")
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
