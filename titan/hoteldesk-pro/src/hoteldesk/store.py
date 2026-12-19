"""SQLite storage layer for HotelDesk Pro.

The store owns the database connection, schema creation, and transaction
management. It deliberately knows nothing about business rules; the
service layer composes reads and writes inside :meth:`Store.transaction`
so each mutation is atomic.

Threading model: one connection shared across threads
(``check_same_thread=False``) guarded by a re-entrant lock. A transaction
holds the lock for its whole duration, so concurrent writers serialize
instead of interleaving. Nested transactions use savepoints.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import domain
from .errors import HotelDeskError

SCHEMA_VERSION = 1

_DEFAULT_SETTINGS = (
    ("property_name", "My Hotel"),
    ("currency", "USD"),
    ("tax_bp", "0"),
)


def _check_in(column: str, choices) -> str:
    values = ", ".join("'" + choice.replace("'", "''") + "'" for choice in choices)
    return f"CHECK ({column} IN ({values}))"


_CREATED_AT = "created_at TEXT NOT NULL DEFAULT (datetime('now'))"

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS room_types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        capacity INTEGER NOT NULL CHECK (capacity > 0),
        base_rate_cents INTEGER NOT NULL CHECK (base_rate_cents >= 0),
        description TEXT NOT NULL DEFAULT '',
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_type_id INTEGER NOT NULL REFERENCES room_types(id),
        number TEXT NOT NULL COLLATE NOCASE UNIQUE,
        floor INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'clean' {_check_in("status", domain.ROOM_STATUSES)},
        notes TEXT NOT NULL DEFAULT '',
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS rate_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_type_id INTEGER NOT NULL REFERENCES room_types(id),
        name TEXT NOT NULL DEFAULT '',
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        nightly_rate_cents INTEGER NOT NULL CHECK (nightly_rate_cents >= 0),
        priority INTEGER NOT NULL DEFAULT 0,
        {_CREATED_AT},
        CHECK (end_date >= start_date)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS guests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        country TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guest_id INTEGER NOT NULL REFERENCES guests(id),
        room_id INTEGER NOT NULL REFERENCES rooms(id),
        check_in TEXT NOT NULL,
        check_out TEXT NOT NULL,
        adults INTEGER NOT NULL DEFAULT 1 CHECK (adults >= 1),
        children INTEGER NOT NULL DEFAULT 0 CHECK (children >= 0),
        status TEXT NOT NULL DEFAULT 'reserved'
            {_check_in("status", domain.RESERVATION_STATUSES)},
        channel TEXT NOT NULL DEFAULT 'direct'
            {_check_in("channel", domain.CHANNELS)},
        total_room_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_room_cents >= 0),
        tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
        deposit_cents INTEGER NOT NULL DEFAULT 0 CHECK (deposit_cents >= 0),
        cancellation_fee_cents INTEGER NOT NULL DEFAULT 0
            CHECK (cancellation_fee_cents >= 0),
        first_night_cents INTEGER NOT NULL DEFAULT 0
            CHECK (first_night_cents >= 0),
        notes TEXT NOT NULL DEFAULT '',
        {_CREATED_AT},
        CHECK (check_out > check_in)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS charges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reservation_id INTEGER NOT NULL REFERENCES reservations(id),
        kind TEXT NOT NULL {_check_in("kind", domain.CHARGE_KINDS)},
        description TEXT NOT NULL DEFAULT '',
        amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
        charge_date TEXT NOT NULL,
        voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reservation_id INTEGER NOT NULL REFERENCES reservations(id),
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        method TEXT NOT NULL DEFAULT 'card'
            {_check_in("method", domain.PAYMENT_METHODS)},
        paid_date TEXT NOT NULL,
        reference TEXT NOT NULL DEFAULT '',
        voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS housekeeping_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id INTEGER NOT NULL REFERENCES rooms(id),
        reservation_id INTEGER REFERENCES reservations(id),
        task_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            {_check_in("status", domain.HOUSEKEEPING_STATUSES)},
        assignee TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        {_CREATED_AT}
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS maintenance_tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id INTEGER NOT NULL REFERENCES rooms(id),
        title TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'normal'
            {_check_in("priority", domain.MAINTENANCE_PRIORITIES)},
        status TEXT NOT NULL DEFAULT 'open'
            {_check_in("status", domain.MAINTENANCE_STATUSES)},
        reported_date TEXT NOT NULL,
        resolved_date TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        {_CREATED_AT}
    )
    """,
    # Foreign-key and lookup indexes.
    "CREATE INDEX IF NOT EXISTS idx_rooms_room_type_id ON rooms(room_type_id)",
    "CREATE INDEX IF NOT EXISTS idx_rooms_status ON rooms(status)",
    "CREATE INDEX IF NOT EXISTS idx_rate_rules_room_type_id ON rate_rules(room_type_id)",
    "CREATE INDEX IF NOT EXISTS idx_rate_rules_dates ON rate_rules(start_date, end_date)",
    "CREATE INDEX IF NOT EXISTS idx_reservations_guest_id ON reservations(guest_id)",
    "CREATE INDEX IF NOT EXISTS idx_reservations_room_id ON reservations(room_id)",
    "CREATE INDEX IF NOT EXISTS idx_reservations_status ON reservations(status)",
    "CREATE INDEX IF NOT EXISTS idx_reservations_check_in ON reservations(check_in)",
    "CREATE INDEX IF NOT EXISTS idx_reservations_room_dates "
    "ON reservations(room_id, check_in, check_out)",
    "CREATE INDEX IF NOT EXISTS idx_charges_reservation_id ON charges(reservation_id)",
    "CREATE INDEX IF NOT EXISTS idx_payments_reservation_id ON payments(reservation_id)",
    "CREATE INDEX IF NOT EXISTS idx_housekeeping_room_id ON housekeeping_tasks(room_id)",
    "CREATE INDEX IF NOT EXISTS idx_housekeeping_reservation_id "
    "ON housekeeping_tasks(reservation_id)",
    "CREATE INDEX IF NOT EXISTS idx_housekeeping_status ON housekeeping_tasks(status)",
    "CREATE INDEX IF NOT EXISTS idx_housekeeping_task_date ON housekeeping_tasks(task_date)",
    "CREATE INDEX IF NOT EXISTS idx_maintenance_room_id ON maintenance_tickets(room_id)",
    "CREATE INDEX IF NOT EXISTS idx_maintenance_status ON maintenance_tickets(status)",
)


class Store:
    """A SQLite-backed store with serialized, nestable transactions."""

    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(self, path):
        """Open (creating if needed) the database at ``path``.

        ``path`` may be a string, a :class:`pathlib.Path`, or
        ``":memory:"`` for a private in-memory database. Parent
        directories of a file path are created automatically.
        """
        self.lock = threading.RLock()
        self._depth = 0
        self._savepoint_counter = 0
        self._closed = False
        if isinstance(path, Path):
            path = str(path)
        if not isinstance(path, str) or not path:
            raise HotelDeskError("database path must be a non-empty string or Path")
        self.path = path
        if path != ":memory:":
            parent = Path(path).expanduser().parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
            path = str(Path(path).expanduser())
            self.path = path
        self.conn = sqlite3.connect(
            path,
            isolation_level=None,  # autocommit; transactions are explicit
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        try:
            self._configure()
            self._create_schema()
        except BaseException:
            self.conn.close()
            self._closed = True
            raise

    # -- setup ---------------------------------------------------------

    def _configure(self) -> None:
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            # WAL lets readers proceed while a writer holds the database.
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA synchronous = NORMAL")

    def _create_schema(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise HotelDeskError(
                f"database schema version {version} is newer than "
                f"supported version {SCHEMA_VERSION}"
            )
        with self.transaction():
            for statement in _SCHEMA_STATEMENTS:
                self.conn.execute(statement)
            self._migrate_reservations_first_night()
            for key, value in _DEFAULT_SETTINGS:
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value),
                )
            # PRAGMA user_version participates in the transaction.
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")

    def _migrate_reservations_first_night(self) -> None:
        """Add ``first_night_cents`` to pre-existing reservation tables.

        The first-night rate is snapshotted at booking time so later
        rate-rule changes cannot inflate a cancellation/no-show fee.
        Legacy rows default to 0 (their booked first-night rate is
        unknown); the fee is additionally capped at the booked room
        total in the service layer.  Additive and idempotent, so the
        schema version stays 1.
        """
        columns = {
            row[1]
            for row in self.conn.execute("PRAGMA table_info(reservations)")
        }
        if columns and "first_night_cents" not in columns:
            self.conn.execute(
                "ALTER TABLE reservations ADD COLUMN "
                "first_night_cents INTEGER NOT NULL DEFAULT 0 "
                "CHECK (first_night_cents >= 0)"
            )

    # -- helpers -------------------------------------------------------

    @property
    def connection(self) -> sqlite3.Connection:
        """Alias for :attr:`conn`."""
        return self.conn

    def _ensure_open(self) -> None:
        if self._closed:
            raise HotelDeskError("store is closed")

    def execute(self, sql, params=()) -> sqlite3.Cursor:
        """Execute ``sql`` with ``params`` and return the cursor."""
        with self.lock:
            self._ensure_open()
            return self.conn.execute(sql, params)

    def one(self, sql, params=()):
        """Return the first row matching ``sql`` as a sqlite3.Row, or None."""
        with self.lock:
            self._ensure_open()
            return self.conn.execute(sql, params).fetchone()

    def all(self, sql, params=()) -> list:
        """Return all rows matching ``sql`` as a list of sqlite3.Row."""
        with self.lock:
            self._ensure_open()
            return self.conn.execute(sql, params).fetchall()

    # -- transactions --------------------------------------------------

    @contextmanager
    def transaction(self):
        """Run the block inside a transaction.

        The outermost block issues ``BEGIN IMMEDIATE`` and commits on
        success or rolls back on any exception. Nested blocks use
        savepoints: an inner failure rolls back only the inner block,
        and the exception still propagates so the caller decides whether
        the outer transaction may continue. The store lock is held for
        the whole transaction, serializing writers across threads.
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
                    self._rollback_quietly()
                    raise
                else:
                    self._depth = 0
                    try:
                        self.conn.execute("COMMIT")
                    except BaseException:
                        self._rollback_quietly()
                        raise
            else:
                self._savepoint_counter += 1
                name = f"hoteldesk_sp_{self._savepoint_counter:d}"
                self.conn.execute(f"SAVEPOINT {name}")
                self._depth += 1
                try:
                    yield self
                except BaseException:
                    self._depth -= 1
                    # ROLLBACK TO keeps the savepoint; RELEASE removes it.
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                    self.conn.execute(f"RELEASE SAVEPOINT {name}")
                    raise
                else:
                    self._depth -= 1
                    self.conn.execute(f"RELEASE SAVEPOINT {name}")

    def _rollback_quietly(self) -> None:
        try:
            self.conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    # -- lifecycle -----------------------------------------------------

    def close(self) -> None:
        """Close the database connection. Safe to call more than once."""
        with self.lock:
            if self._closed:
                return
            if self._depth > 0:
                raise HotelDeskError("cannot close the store inside a transaction")
            self._closed = True
            self.conn.close()

    def __enter__(self) -> "Store":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


__all__ = ["Store", "SCHEMA_VERSION"]
