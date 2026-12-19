"""SQLite storage layer for GarageDesk Pro.

The :class:`Store` wraps one ``sqlite3`` connection in autocommit mode
so that transaction boundaries are explicit:

* ``transaction()`` issues ``BEGIN IMMEDIATE`` for the outermost block
  and a ``SAVEPOINT`` for nested blocks, so service functions can
  compose without breaking atomicity.
* ``read_snapshot()`` opens a deferred read transaction so a series of
  reads sees one consistent snapshot; it is truly read-only (always
  rolled back, and ``transaction()`` inside it raises StateError).

Rows are always returned as plain ``dict`` objects.  The schema is
created idempotently and settings are seeded with ``INSERT OR
IGNORE``, so reopening an existing database never wipes data.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .errors import StateError

from .domain import (
    APPOINTMENT_STATUSES,
    BAY_KINDS,
    CHARGE_KINDS,
    CHARGE_STATUSES,
    CUSTOMER_KINDS,
    ESTIMATE_STATUSES,
    LINE_KINDS,
    MECHANIC_ROLES,
    PAYMENT_METHODS,
    SERVICE_KINDS,
    WARRANTY_STATUSES,
    WORK_ORDER_STATUSES,
)

__all__ = ["Store", "SEEDED_SETTINGS"]


SEEDED_SETTINGS = {
    "business_name": "GarageDesk Workshop",
    "currency": "ILS",
    "tax_rate_bps": "1800",
    "labor_rate_cents": "25000",
    "warranty_days": "90",
    "warranty_km": "5000",
    "service_reminder_days": "30",
    "low_stock_threshold": "5",
}


def _check_in(column: str, choices: tuple[str, ...]) -> str:
    values = ", ".join("'" + choice.replace("'", "''") + "'" for choice in choices)
    return f"CHECK ({column} IN ({values}))"


_CREATED_AT = "created_at TEXT NOT NULL DEFAULT (datetime('now'))"

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'private' {_check_in("kind", CUSTOMER_KINDS)},
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    tax_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    plate TEXT NOT NULL UNIQUE,
    make TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    year INTEGER CHECK (year IS NULL OR (year >= 1950 AND year <= 2100)),
    vin TEXT NOT NULL DEFAULT '',
    fuel TEXT NOT NULL DEFAULT '',
    odometer_km INTEGER NOT NULL DEFAULT 0 CHECK (odometer_km >= 0),
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS mechanics (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'mechanic' {_check_in("role", MECHANIC_ROLES)},
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0 CHECK (hourly_rate_cents >= 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS bays (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'lift' {_check_in("kind", BAY_KINDS)},
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS parts (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    unit_cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0),
    unit_price_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_price_cents >= 0),
    stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    reorder_level INTEGER NOT NULL DEFAULT 5 CHECK (reorder_level >= 0),
    supplier TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    mechanic_id INTEGER REFERENCES mechanics(id),
    bay_id INTEGER REFERENCES bays(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    service_kind TEXT NOT NULL DEFAULT 'other' {_check_in("service_kind", SERVICE_KINDS)},
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked' {_check_in("status", APPOINTMENT_STATUSES)},
    notes TEXT NOT NULL DEFAULT '',
    {_CREATED_AT},
    CHECK (ends_at > starts_at)
);

CREATE TABLE IF NOT EXISTS work_orders (
    id INTEGER PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    appointment_id INTEGER REFERENCES appointments(id),
    mechanic_id INTEGER REFERENCES mechanics(id),
    bay_id INTEGER REFERENCES bays(id),
    status TEXT NOT NULL DEFAULT 'open' {_check_in("status", WORK_ORDER_STATUSES)},
    complaint TEXT NOT NULL DEFAULT '',
    diagnosis TEXT NOT NULL DEFAULT '',
    odometer_in_km INTEGER NOT NULL DEFAULT 0 CHECK (odometer_in_km >= 0),
    odometer_out_km INTEGER CHECK (odometer_out_km IS NULL OR odometer_out_km >= 0),
    opened_on TEXT NOT NULL DEFAULT (date('now')),
    promised_on TEXT,
    completed_on TEXT,
    delivered_on TEXT,
    approved_discount_bps INTEGER NOT NULL DEFAULT 0
        CHECK (approved_discount_bps >= 0 AND approved_discount_bps <= 10000),
    notes TEXT NOT NULL DEFAULT '',
    {_CREATED_AT},
    CHECK (odometer_out_km IS NULL OR odometer_out_km >= odometer_in_km)
);

CREATE TABLE IF NOT EXISTS estimates (
    id INTEGER PRIMARY KEY,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    status TEXT NOT NULL DEFAULT 'draft' {_check_in("status", ESTIMATE_STATUSES)},
    valid_until TEXT,
    discount_bps INTEGER NOT NULL DEFAULT 0 CHECK (discount_bps >= 0 AND discount_bps <= 10000),
    notes TEXT NOT NULL DEFAULT '',
    decided_on TEXT,
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS estimate_lines (
    id INTEGER PRIMARY KEY,
    estimate_id INTEGER NOT NULL REFERENCES estimates(id),
    kind TEXT NOT NULL {_check_in("kind", LINE_KINDS)},
    description TEXT NOT NULL,
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    unit_price_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_price_cents >= 0),
    part_id INTEGER REFERENCES parts(id),
    warranty_eligible INTEGER NOT NULL DEFAULT 1 CHECK (warranty_eligible IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS work_order_lines (
    id INTEGER PRIMARY KEY,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    kind TEXT NOT NULL {_check_in("kind", LINE_KINDS)},
    description TEXT NOT NULL,
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    unit_price_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_price_cents >= 0),
    part_id INTEGER REFERENCES parts(id),
    mechanic_id INTEGER REFERENCES mechanics(id),
    warranty_eligible INTEGER NOT NULL DEFAULT 1 CHECK (warranty_eligible IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY,
    part_id INTEGER NOT NULL REFERENCES parts(id),
    delta_qty INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    work_order_id INTEGER REFERENCES work_orders(id),
    moved_on TEXT NOT NULL DEFAULT (date('now')),
    notes TEXT NOT NULL DEFAULT '',
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    work_order_id INTEGER REFERENCES work_orders(id),
    kind TEXT NOT NULL {_check_in("kind", CHARGE_KINDS)},
    description TEXT NOT NULL DEFAULT '',
    subtotal_cents INTEGER NOT NULL DEFAULT 0 CHECK (subtotal_cents >= 0),
    discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
    total_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
    tax_rate_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_rate_bps >= 0 AND tax_rate_bps <= 10000),
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unpaid' {_check_in("status", CHARGE_STATUSES)},
    period TEXT NOT NULL DEFAULT '',
    {_CREATED_AT},
    CHECK (discount_cents <= subtotal_cents)
);

-- One non-void charge per work order.  NULL work_order_id values are
-- distinct in SQLite unique indexes, so manual charges are unaffected.
CREATE UNIQUE INDEX IF NOT EXISTS idx_charges_work_order_non_void
    ON charges (work_order_id)
    WHERE status <> 'void';

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    charge_id INTEGER NOT NULL REFERENCES charges(id),
    payment_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method TEXT NOT NULL DEFAULT 'cash' {_check_in("method", PAYMENT_METHODS)},
    reference TEXT NOT NULL DEFAULT '',
    voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
    {_CREATED_AT}
);

CREATE TABLE IF NOT EXISTS warranties (
    id INTEGER PRIMARY KEY,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    description TEXT NOT NULL DEFAULT '',
    starts_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    odometer_limit_km INTEGER CHECK (odometer_limit_km IS NULL OR odometer_limit_km >= 0),
    status TEXT NOT NULL DEFAULT 'active' {_check_in("status", WARRANTY_STATUSES)},
    claim_notes TEXT NOT NULL DEFAULT '',
    {_CREATED_AT},
    CHECK (expires_on >= starts_on)
);

CREATE TABLE IF NOT EXISTS service_records (
    id INTEGER PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    work_order_id INTEGER REFERENCES work_orders(id),
    service_kind TEXT NOT NULL {_check_in("service_kind", SERVICE_KINDS)},
    performed_on TEXT NOT NULL,
    odometer_km INTEGER NOT NULL DEFAULT 0 CHECK (odometer_km >= 0),
    next_due_on TEXT,
    next_due_km INTEGER CHECK (next_due_km IS NULL OR next_due_km >= 0),
    notes TEXT NOT NULL DEFAULT '',
    {_CREATED_AT}
);

CREATE INDEX IF NOT EXISTS idx_vehicles_customer_id ON vehicles (customer_id);
CREATE INDEX IF NOT EXISTS idx_vehicles_plate ON vehicles (plate);
CREATE INDEX IF NOT EXISTS idx_appointments_vehicle_id ON appointments (vehicle_id);
CREATE INDEX IF NOT EXISTS idx_appointments_mechanic_id ON appointments (mechanic_id);
CREATE INDEX IF NOT EXISTS idx_appointments_bay_id ON appointments (bay_id);
CREATE INDEX IF NOT EXISTS idx_appointments_starts_at ON appointments (starts_at);
CREATE INDEX IF NOT EXISTS idx_work_orders_vehicle_id ON work_orders (vehicle_id);
CREATE INDEX IF NOT EXISTS idx_work_orders_appointment_id ON work_orders (appointment_id);
CREATE INDEX IF NOT EXISTS idx_work_orders_mechanic_id ON work_orders (mechanic_id);
CREATE INDEX IF NOT EXISTS idx_work_orders_bay_id ON work_orders (bay_id);
CREATE INDEX IF NOT EXISTS idx_work_orders_status ON work_orders (status);
CREATE INDEX IF NOT EXISTS idx_estimates_work_order_id ON estimates (work_order_id);
CREATE INDEX IF NOT EXISTS idx_estimate_lines_estimate_id ON estimate_lines (estimate_id);
CREATE INDEX IF NOT EXISTS idx_estimate_lines_part_id ON estimate_lines (part_id);
CREATE INDEX IF NOT EXISTS idx_work_order_lines_work_order_id ON work_order_lines (work_order_id);
CREATE INDEX IF NOT EXISTS idx_work_order_lines_part_id ON work_order_lines (part_id);
CREATE INDEX IF NOT EXISTS idx_work_order_lines_mechanic_id ON work_order_lines (mechanic_id);
CREATE INDEX IF NOT EXISTS idx_stock_movements_part_id ON stock_movements (part_id);
CREATE INDEX IF NOT EXISTS idx_stock_movements_work_order_id ON stock_movements (work_order_id);
CREATE INDEX IF NOT EXISTS idx_charges_customer_id ON charges (customer_id);
CREATE INDEX IF NOT EXISTS idx_charges_work_order_id ON charges (work_order_id);
CREATE INDEX IF NOT EXISTS idx_charges_due_date ON charges (due_date);
CREATE INDEX IF NOT EXISTS idx_charges_status ON charges (status);
CREATE INDEX IF NOT EXISTS idx_payments_charge_id ON payments (charge_id);
CREATE INDEX IF NOT EXISTS idx_warranties_work_order_id ON warranties (work_order_id);
CREATE INDEX IF NOT EXISTS idx_warranties_vehicle_id ON warranties (vehicle_id);
CREATE INDEX IF NOT EXISTS idx_warranties_status ON warranties (status);
CREATE INDEX IF NOT EXISTS idx_service_records_vehicle_id ON service_records (vehicle_id);
CREATE INDEX IF NOT EXISTS idx_service_records_work_order_id ON service_records (work_order_id);
"""


class Store:
    """A SQLite-backed store.  ``path`` may be ``":memory:"``."""

    # Columns added after the first release; existing databases gain
    # them via ALTER TABLE so old files keep working (migration-safe).
    _ADDED_COLUMNS = (
        ("work_orders", "approved_discount_bps",
         "INTEGER NOT NULL DEFAULT 0 "
         "CHECK (approved_discount_bps >= 0 AND approved_discount_bps <= 10000)"),
        ("estimate_lines", "warranty_eligible",
         "INTEGER NOT NULL DEFAULT 1 CHECK (warranty_eligible IN (0, 1))"),
    )
    _EXPECTED_TABLES = frozenset({
        "settings", "customers", "vehicles", "mechanics", "bays", "parts",
        "appointments", "work_orders", "estimates", "estimate_lines",
        "work_order_lines", "stock_movements", "charges", "payments",
        "warranties", "service_records",
    })

    def __init__(self, path):
        self.path = str(path)
        created_file = False
        if self.path != ":memory:":
            parent = Path(self.path).expanduser().parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
            created_file = not Path(self.path).expanduser().exists()
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._snapshot_depth = 0
        self._savepoint_counter = 0
        self._closed = False
        # isolation_level=None puts sqlite3 in autocommit mode; this
        # class issues BEGIN/COMMIT itself.  check_same_thread=False
        # plus the re-entrant lock makes a shared store (for example
        # behind the web server) safe to use from several threads.
        self.conn = sqlite3.connect(
            self.path,
            isolation_level=None,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            if self.path != ":memory:":
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = NORMAL")
            # Cheap idempotent init: only run the DDL script when a
            # table is actually missing (the web layer opens a fresh
            # Store per request), and only seed settings that are absent.
            existing = {
                row[0] for row in self.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if not self._EXPECTED_TABLES.issubset(existing):
                self.conn.executescript(_SCHEMA)
            for table, column, declaration in self._ADDED_COLUMNS:
                columns = {
                    row[1] for row in self.conn.execute(
                        f"PRAGMA table_info({table})")
                }
                if column not in columns:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            seeded = {
                row[0] for row in self.conn.execute("SELECT key FROM settings")
            }
            missing = [(k, v) for k, v in sorted(SEEDED_SETTINGS.items())
                       if k not in seeded]
            if missing:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    missing,
                )
            if created_file:
                # The database holds customer data; keep a freshly
                # created file owner-only (best effort, e.g. no-op on
                # filesystems without POSIX permissions).
                for suffix in ("", "-wal", "-shm"):
                    try:
                        os.chmod(self.path + suffix, 0o600)
                    except OSError:
                        pass

    # -- connection access -------------------------------------------------

    @property
    def connection(self) -> sqlite3.Connection:
        """Alias for :attr:`conn`."""
        return self.conn

    # -- basic queries ------------------------------------------------------

    def execute(self, sql, params=()):
        """Execute one statement and return the cursor.

        Outside an explicit transaction the statement commits
        immediately (autocommit mode).
        """
        with self._lock:
            return self.conn.execute(sql, params)

    def executemany(self, sql, seq_of_params):
        """Execute a statement for each parameter set; return the cursor."""
        with self._lock:
            return self.conn.executemany(sql, seq_of_params)

    def one(self, sql, params=()):
        """Return the first row as a ``dict``, or ``None``."""
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def all(self, sql, params=()):
        """Return all rows as a list of ``dict`` objects."""
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    # -- transactions --------------------------------------------------------

    @contextmanager
    def transaction(self):
        """Run the block in a write transaction.

        The outermost block issues ``BEGIN IMMEDIATE`` (taking the
        write lock up front, so conflict checks inside the block cannot
        race another writer) and commits on success or rolls back on
        any exception.  Nested blocks use savepoints: an inner failure
        rolls back only the inner block, and the outer block may catch
        the exception and continue.
        """
        with self._lock:
            if self._snapshot_depth > 0 and self._tx_depth == 0:
                # A read snapshot is truly read-only: writing inside it
                # would silently vanish on the snapshot rollback.
                raise StateError(
                    "cannot start a write transaction inside a read snapshot")
            if self._tx_depth == 0 and self._snapshot_depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
                self._tx_depth = 1
                try:
                    yield self
                except BaseException:
                    self.conn.execute("ROLLBACK")
                    raise
                else:
                    self.conn.execute("COMMIT")
                finally:
                    self._tx_depth = 0
            else:
                # Nested inside a transaction (or a read snapshot):
                # guard this block with a savepoint.
                self._savepoint_counter += 1
                name = f"garagedesk_sp_{self._savepoint_counter}"
                self.conn.execute(f"SAVEPOINT {name}")
                self._tx_depth += 1
                try:
                    yield self
                except BaseException:
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                    self.conn.execute(f"RELEASE SAVEPOINT {name}")
                    raise
                else:
                    self.conn.execute(f"RELEASE SAVEPOINT {name}")
                finally:
                    self._tx_depth -= 1

    @contextmanager
    def read_snapshot(self):
        """Run the block against one consistent read snapshot.

        The outermost block opens a deferred transaction; nested blocks
        (and blocks inside a write transaction) simply reuse the
        surrounding snapshot.
        """
        with self._lock:
            if self._tx_depth > 0 or self._snapshot_depth > 0:
                self._snapshot_depth += 1
                try:
                    yield self
                finally:
                    self._snapshot_depth -= 1
            else:
                self.conn.execute("BEGIN")
                self._snapshot_depth = 1
                try:
                    yield self
                finally:
                    # Truly read-only: always roll back, so any write
                    # a caller sneaks in through execute() is discarded
                    # instead of being committed.
                    self.conn.execute("ROLLBACK")
                    self._snapshot_depth = 0

    @property
    def in_transaction(self) -> bool:
        """Whether a write transaction or read snapshot is open."""
        return self._tx_depth > 0 or self._snapshot_depth > 0

    # -- lifecycle -----------------------------------------------------------

    def close(self) -> None:
        """Close the connection.  Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        self.close()
        return False
