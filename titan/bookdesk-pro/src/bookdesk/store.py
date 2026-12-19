"""SQLite persistence layer for BookDesk Pro.

The Store owns all SQL. Every query is parameterized; dynamic SQL is
limited to fixed WHERE fragments chosen from a closed set. Foreign keys
are enforced, CHECK constraints mirror the domain rules as a second
line of defense, and multi-statement writes run inside explicit
transactions (``BEGIN IMMEDIATE``) so a failure never leaves partial
state behind.

A Store is safe to share between threads of one process (the local web
UI does this): a re-entrant lock serializes access. Nested
``transaction()`` blocks run under a SAVEPOINT, so an inner failure
rolls back only the inner block; only the outermost block commits.
SQLite lock contention (``OperationalError``) is mapped to a clean
:class:`~bookdesk.errors.ConflictError`, and foreign-key violations to
:class:`~bookdesk.errors.NotFoundError` -- never a raw traceback.

The store performs no business rules beyond validation and referential
integrity (overlap checks, status transitions, waitlist promotion live
in the service layer); it is a faithful, validated repository.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .domain import (
    BOOKING_STATUSES,
    WAITLIST_STATUSES,
    Block,
    Booking,
    Customer,
    LedgerEntry,
    Resource,
    Service,
    WaitlistEntry,
    WorkingHours,
    validate_date,
    validate_minutes,
)
from .errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = ["Store"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    email TEXT NOT NULL DEFAULT '' CHECK (length(email) <= 254),
    phone TEXT NOT NULL DEFAULT '' CHECK (length(phone) <= 32),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    duration_minutes INTEGER NOT NULL
        CHECK (duration_minutes BETWEEN 5 AND 480),
    price_cents INTEGER NOT NULL
        CHECK (price_cents BETWEEN 0 AND 100000000),
    buffer_minutes INTEGER NOT NULL DEFAULT 0
        CHECK (buffer_minutes BETWEEN 0 AND 120),
    deposit_cents INTEGER NOT NULL DEFAULT 0
        CHECK (deposit_cents BETWEEN 0 AND 100000000),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    CHECK (deposit_cents <= price_cents)
);

CREATE TABLE IF NOT EXISTS resources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    kind TEXT NOT NULL DEFAULT 'staff'
        CHECK (kind IN ('staff', 'room', 'equipment')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS working_hours (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id INTEGER NOT NULL REFERENCES resources(id),
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_minute INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1440),
    end_minute INTEGER NOT NULL CHECK (end_minute BETWEEN 0 AND 1440),
    CHECK (end_minute > start_minute),
    UNIQUE (resource_id, weekday)
);

CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id INTEGER NOT NULL REFERENCES resources(id),
    date TEXT NOT NULL CHECK (length(date) = 10),
    start_minute INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1440),
    end_minute INTEGER NOT NULL CHECK (end_minute BETWEEN 0 AND 1440),
    reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    CHECK (end_minute > start_minute)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    resource_id INTEGER NOT NULL REFERENCES resources(id),
    date TEXT NOT NULL CHECK (length(date) = 10),
    start_minute INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1440),
    end_minute INTEGER NOT NULL CHECK (end_minute BETWEEN 0 AND 1440),
    status TEXT NOT NULL DEFAULT 'confirmed'
        CHECK (status IN ('confirmed', 'completed', 'cancelled', 'no_show')),
    price_cents INTEGER NOT NULL DEFAULT 0
        CHECK (price_cents BETWEEN 0 AND 100000000),
    deposit_cents INTEGER NOT NULL DEFAULT 0
        CHECK (deposit_cents BETWEEN 0 AND 100000000),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT '',
    CHECK (end_minute > start_minute),
    CHECK (deposit_cents <= price_cents)
);

CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    resource_id INTEGER REFERENCES resources(id),
    date TEXT NOT NULL CHECK (length(date) = 10),
    earliest_minute INTEGER NOT NULL
        CHECK (earliest_minute BETWEEN 0 AND 1440),
    latest_minute INTEGER NOT NULL CHECK (latest_minute BETWEEN 0 AND 1440),
    status TEXT NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting', 'offered', 'booked', 'expired',
                          'cancelled')),
    created_at TEXT NOT NULL DEFAULT '',
    CHECK (latest_minute > earliest_minute)
);

CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    booking_id INTEGER REFERENCES bookings(id),
    kind TEXT NOT NULL
        CHECK (kind IN ('deposit_paid', 'deposit_refunded', 'no_show_fee',
                        'payment', 'refund')),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND 100000000),
    note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_working_hours_resource
    ON working_hours(resource_id);
CREATE INDEX IF NOT EXISTS idx_blocks_resource_date
    ON blocks(resource_id, date);
CREATE INDEX IF NOT EXISTS idx_bookings_date ON bookings(date);
CREATE INDEX IF NOT EXISTS idx_bookings_resource_date
    ON bookings(resource_id, date);
CREATE INDEX IF NOT EXISTS idx_bookings_customer ON bookings(customer_id);
CREATE INDEX IF NOT EXISTS idx_waitlist_date_status
    ON waitlist(date, status);
CREATE INDEX IF NOT EXISTS idx_ledger_customer ON ledger(customer_id);
CREATE INDEX IF NOT EXISTS idx_ledger_booking ON ledger(booking_id);
"""


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string (second precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_id(value: object, field: str = "id") -> int:
    """Validate a required record id argument (bool is not an int)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}")
    if value <= 0 or value > 2**63 - 1:
        raise ValidationError(f"{field} must be a positive integer, got {value}")
    return value


def _optional_id(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _require_id(value, field)


def _require_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {value!r}")
    return value


def _require_choice(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {value!r}"
        )
    return value


class Store:
    """SQLite-backed repository returning domain objects."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if isinstance(path, Path):
            path = str(path)
        if not isinstance(path, str) or not path:
            raise ValidationError(f"database path must be a non-empty string, got {path!r}")
        self.path = path
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        is_file = path != ":memory:"
        existed = is_file and os.path.exists(path)
        try:
            self._conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )
        except sqlite3.Error as exc:
            raise ValidationError(f"cannot open database at {path!r}: {exc}") from None
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            if is_file:
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            self.init_schema()
        except sqlite3.Error as exc:
            self._conn.close()
            raise ValidationError(f"cannot initialize database at {path!r}: {exc}") from None
        if is_file and not existed:
            # Booking data is sensitive: a freshly created database (and
            # its WAL sidecars, if present) is owner-only, best-effort.
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.chmod(path + suffix, 0o600)
                except OSError:
                    pass

    # -- lifecycle ---------------------------------------------------------

    def init_schema(self) -> None:
        """Create tables and indexes if missing. Safe to call repeatedly."""
        with self._lock:
            self._check_open()
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        """Close the database. Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise StateError("store is closed")

    # -- error mapping -----------------------------------------------------

    @staticmethod
    def _map_operational(exc: sqlite3.OperationalError) -> ConflictError:
        """Map SQLite lock/IO contention to a clean, retryable conflict."""
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            return ConflictError(
                "database is busy (another process holds the write lock); "
                "please retry"
            )
        return ConflictError(f"database error: {exc}")

    @staticmethod
    def _map_integrity(exc: sqlite3.IntegrityError) -> Exception:
        """Map constraint failures: a dangling reference is NotFound,
        anything else (a CHECK the domain layer should have caught
        first) is a ValidationError."""
        if "foreign key" in str(exc).lower():
            return NotFoundError("a referenced record does not exist")
        return ValidationError(f"constraint violation: {exc}")

    def _execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        """Run one parameterized statement with error mapping."""
        self._check_open()
        try:
            return self._conn.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise self._map_integrity(exc) from None
        except sqlite3.OperationalError as exc:
            raise self._map_operational(exc) from None

    def _fetchone(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        return self._execute(sql, params).fetchone()

    def _fetchall(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self._execute(sql, params).fetchall()

    # -- transactions ------------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the block in one ``BEGIN IMMEDIATE`` transaction.

        Nested blocks run under a SAVEPOINT: an exception rolls back to
        that savepoint (undoing only the inner block) and re-raises, so
        the outer block may recover and still commit its own work. Only
        the outermost block commits. The store lock is held for the
        whole transaction, serializing writers within this process;
        ``BEGIN IMMEDIATE`` takes the SQLite write lock up front, so
        concurrent processes cannot both pass a check-then-insert.
        ``_tx_depth`` is always restored, even if COMMIT itself fails,
        so the store never wedges.
        """
        with self._lock:
            self._check_open()
            depth = self._tx_depth
            savepoint = f"bookdesk_sp_{depth}"
            try:
                if depth == 0:
                    self._execute("BEGIN IMMEDIATE")
                else:
                    self._execute(f"SAVEPOINT {savepoint}")
            except BaseException:
                raise
            self._tx_depth = depth + 1
            try:
                yield
            except BaseException:
                self._tx_depth = depth
                try:
                    if depth == 0:
                        self._conn.execute("ROLLBACK")
                    else:
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                except sqlite3.Error:
                    pass  # original exception is the one that matters
                raise
            self._tx_depth = depth
            try:
                if depth == 0:
                    self._execute("COMMIT")
                else:
                    self._execute(f"RELEASE SAVEPOINT {savepoint}")
            except BaseException:
                if depth == 0:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise

    # -- row mapping -------------------------------------------------------

    @staticmethod
    def _customer(row: sqlite3.Row) -> Customer:
        return Customer(
            id=row["id"], name=row["name"], email=row["email"],
            phone=row["phone"], notes=row["notes"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _service(row: sqlite3.Row) -> Service:
        return Service(
            id=row["id"], name=row["name"],
            duration_minutes=row["duration_minutes"],
            price_cents=row["price_cents"],
            buffer_minutes=row["buffer_minutes"],
            deposit_cents=row["deposit_cents"],
            active=bool(row["active"]),
        )

    @staticmethod
    def _resource(row: sqlite3.Row) -> Resource:
        return Resource(
            id=row["id"], name=row["name"], kind=row["kind"],
            active=bool(row["active"]),
        )

    @staticmethod
    def _working_hours(row: sqlite3.Row) -> WorkingHours:
        return WorkingHours(
            id=row["id"], resource_id=row["resource_id"],
            weekday=row["weekday"], start_minute=row["start_minute"],
            end_minute=row["end_minute"],
        )

    @staticmethod
    def _block(row: sqlite3.Row) -> Block:
        return Block(
            id=row["id"], resource_id=row["resource_id"], date=row["date"],
            start_minute=row["start_minute"], end_minute=row["end_minute"],
            reason=row["reason"],
        )

    @staticmethod
    def _booking(row: sqlite3.Row) -> Booking:
        return Booking(
            id=row["id"], customer_id=row["customer_id"],
            service_id=row["service_id"], resource_id=row["resource_id"],
            date=row["date"], start_minute=row["start_minute"],
            end_minute=row["end_minute"], status=row["status"],
            price_cents=row["price_cents"],
            deposit_cents=row["deposit_cents"], notes=row["notes"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _waitlist(row: sqlite3.Row) -> WaitlistEntry:
        return WaitlistEntry(
            id=row["id"], customer_id=row["customer_id"],
            service_id=row["service_id"], resource_id=row["resource_id"],
            date=row["date"], earliest_minute=row["earliest_minute"],
            latest_minute=row["latest_minute"], status=row["status"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _ledger(row: sqlite3.Row) -> LedgerEntry:
        return LedgerEntry(
            id=row["id"], customer_id=row["customer_id"],
            booking_id=row["booking_id"], kind=row["kind"],
            amount_cents=row["amount_cents"], note=row["note"],
            created_at=row["created_at"],
        )

    def _get_one(self, table: str, record_id: object, label: str) -> sqlite3.Row:
        record_id = _require_id(record_id)
        row = self._fetchone(f"SELECT * FROM {table} WHERE id = ?", (record_id,))
        if row is None:
            raise NotFoundError(f"{label} {record_id} does not exist")
        return row

    # -- customers ---------------------------------------------------------

    def add_customer(
        self, name: str, email: str = "", phone: str = "", notes: str = ""
    ) -> Customer:
        draft = Customer(id=None, name=name, email=email, phone=phone, notes=notes)
        created_at = _now_iso()
        with self._lock:
            cursor = self._execute(
                "INSERT INTO customers (name, email, phone, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (draft.name, draft.email, draft.phone, draft.notes, created_at),
            )
            return self.get_customer(cursor.lastrowid)

    def get_customer(self, customer_id: int) -> Customer:
        with self._lock:
            return self._customer(self._get_one("customers", customer_id, "customer"))

    def list_customers(self) -> list[Customer]:
        """All customers, ordered by name then id."""
        with self._lock:
            rows = self._fetchall("SELECT * FROM customers ORDER BY name, id")
            return [self._customer(row) for row in rows]

    # -- services ----------------------------------------------------------

    def add_service(
        self,
        name: str,
        duration_minutes: int,
        price_cents: int,
        buffer_minutes: int = 0,
        deposit_cents: int = 0,
    ) -> Service:
        draft = Service(
            id=None, name=name, duration_minutes=duration_minutes,
            price_cents=price_cents, buffer_minutes=buffer_minutes,
            deposit_cents=deposit_cents,
        )
        with self._lock:
            cursor = self._execute(
                "INSERT INTO services (name, duration_minutes, price_cents, "
                "buffer_minutes, deposit_cents, active) VALUES (?, ?, ?, ?, ?, 1)",
                (draft.name, draft.duration_minutes, draft.price_cents,
                 draft.buffer_minutes, draft.deposit_cents),
            )
            return self.get_service(cursor.lastrowid)

    def get_service(self, service_id: int) -> Service:
        with self._lock:
            return self._service(self._get_one("services", service_id, "service"))

    def list_services(self) -> list[Service]:
        """All services (active and inactive), ordered by id."""
        with self._lock:
            rows = self._fetchall("SELECT * FROM services ORDER BY id")
            return [self._service(row) for row in rows]

    def set_service_active(self, service_id: int, active: bool) -> Service:
        active = _require_bool(active, "active")
        with self._lock:
            self.get_service(service_id)  # raises NotFoundError / ValidationError
            self._execute(
                "UPDATE services SET active = ? WHERE id = ?",
                (1 if active else 0, service_id),
            )
            return self.get_service(service_id)

    # -- resources ---------------------------------------------------------

    def add_resource(self, name: str, kind: str = "staff") -> Resource:
        draft = Resource(id=None, name=name, kind=kind)
        with self._lock:
            cursor = self._execute(
                "INSERT INTO resources (name, kind, active) VALUES (?, ?, 1)",
                (draft.name, draft.kind),
            )
            return self.get_resource(cursor.lastrowid)

    def get_resource(self, resource_id: int) -> Resource:
        with self._lock:
            return self._resource(self._get_one("resources", resource_id, "resource"))

    def list_resources(self) -> list[Resource]:
        """All resources (active and inactive), ordered by id."""
        with self._lock:
            rows = self._fetchall("SELECT * FROM resources ORDER BY id")
            return [self._resource(row) for row in rows]

    def set_resource_active(self, resource_id: int, active: bool) -> Resource:
        active = _require_bool(active, "active")
        with self._lock:
            self.get_resource(resource_id)
            self._execute(
                "UPDATE resources SET active = ? WHERE id = ?",
                (1 if active else 0, resource_id),
            )
            return self.get_resource(resource_id)

    # -- working hours -----------------------------------------------------

    def set_working_hours(
        self, resource_id: int, weekday: int, start_minute: int, end_minute: int
    ) -> WorkingHours:
        """Set the hours for one resource+weekday, replacing any existing
        row for that pair (the row id is preserved on replace)."""
        draft = WorkingHours(
            id=None, resource_id=resource_id, weekday=weekday,
            start_minute=start_minute, end_minute=end_minute,
        )
        with self._lock:
            self._execute(
                "INSERT INTO working_hours "
                "(resource_id, weekday, start_minute, end_minute) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (resource_id, weekday) DO UPDATE SET "
                "start_minute = excluded.start_minute, "
                "end_minute = excluded.end_minute",
                (draft.resource_id, draft.weekday,
                 draft.start_minute, draft.end_minute),
            )
            result = self.working_hours_for(draft.resource_id, draft.weekday)
            assert result is not None  # just upserted
            return result

    def list_working_hours(
        self, resource_id: int | None = None
    ) -> list[WorkingHours]:
        """Working hours ordered by resource then weekday, optionally
        filtered to one resource."""
        resource_id = _optional_id(resource_id, "resource_id")
        with self._lock:
            if resource_id is None:
                rows = self._fetchall(
                    "SELECT * FROM working_hours ORDER BY resource_id, weekday"
                )
            else:
                rows = self._fetchall(
                    "SELECT * FROM working_hours WHERE resource_id = ? "
                    "ORDER BY resource_id, weekday",
                    (resource_id,),
                )
            return [self._working_hours(row) for row in rows]

    def working_hours_for(
        self, resource_id: int, weekday: int
    ) -> WorkingHours | None:
        """The hours for one resource on one weekday, or None when the
        resource does not work that day (or does not exist)."""
        draft = WorkingHours(
            id=None, resource_id=resource_id, weekday=weekday,
            start_minute=0, end_minute=1,
        )
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM working_hours "
                "WHERE resource_id = ? AND weekday = ?",
                (draft.resource_id, draft.weekday),
            )
            return self._working_hours(row) if row is not None else None

    # -- blocks ------------------------------------------------------------

    def add_block(
        self,
        resource_id: int,
        date: str,
        start_minute: int,
        end_minute: int,
        reason: str = "",
    ) -> Block:
        draft = Block(
            id=None, resource_id=resource_id, date=date,
            start_minute=start_minute, end_minute=end_minute, reason=reason,
        )
        with self._lock:
            cursor = self._execute(
                "INSERT INTO blocks "
                "(resource_id, date, start_minute, end_minute, reason) "
                "VALUES (?, ?, ?, ?, ?)",
                (draft.resource_id, draft.date, draft.start_minute,
                 draft.end_minute, draft.reason),
            )
            row = self._get_one("blocks", cursor.lastrowid, "block")
            return self._block(row)

    def list_blocks(
        self, resource_id: int | None = None, date: str | None = None
    ) -> list[Block]:
        """Blocks ordered by date, start, id; optionally filtered."""
        resource_id = _optional_id(resource_id, "resource_id")
        if date is not None:
            date = validate_date(date)
        clauses: list[str] = []
        params: list[object] = []
        if resource_id is not None:
            clauses.append("resource_id = ?")
            params.append(resource_id)
        if date is not None:
            clauses.append("date = ?")
            params.append(date)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM blocks {where}ORDER BY date, start_minute, id",
                tuple(params),
            )
            return [self._block(row) for row in rows]

    def delete_block(self, block_id: int) -> None:
        with self._lock:
            self._get_one("blocks", block_id, "block")  # NotFoundError if absent
            self._execute("DELETE FROM blocks WHERE id = ?", (block_id,))

    # -- bookings ----------------------------------------------------------

    def add_booking(
        self,
        customer_id: int,
        service_id: int,
        resource_id: int,
        date: str,
        start_minute: int,
        end_minute: int,
        price_cents: int,
        deposit_cents: int,
        notes: str = "",
    ) -> Booking:
        """Insert a confirmed booking. Overlap rules are the service
        layer's job; referential integrity is enforced here."""
        draft = Booking(
            id=None, customer_id=customer_id, service_id=service_id,
            resource_id=resource_id, date=date, start_minute=start_minute,
            end_minute=end_minute, price_cents=price_cents,
            deposit_cents=deposit_cents, notes=notes,
        )
        created_at = _now_iso()
        with self._lock:
            cursor = self._execute(
                "INSERT INTO bookings (customer_id, service_id, resource_id, "
                "date, start_minute, end_minute, status, price_cents, "
                "deposit_cents, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?)",
                (draft.customer_id, draft.service_id, draft.resource_id,
                 draft.date, draft.start_minute, draft.end_minute,
                 draft.price_cents, draft.deposit_cents, draft.notes,
                 created_at),
            )
            return self.get_booking(cursor.lastrowid)

    def get_booking(self, booking_id: int) -> Booking:
        with self._lock:
            return self._booking(self._get_one("bookings", booking_id, "booking"))

    def list_bookings(
        self,
        date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        resource_id: int | None = None,
        customer_id: int | None = None,
        status: str | None = None,
    ) -> list[Booking]:
        """Bookings matching every given filter, ordered by date, start,
        id. ``date`` is an exact day; ``start_date``/``end_date`` form an
        inclusive range; both may be combined (all filters apply)."""
        if date is not None:
            date = validate_date(date)
        if start_date is not None:
            start_date = validate_date(start_date)
        if end_date is not None:
            end_date = validate_date(end_date)
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValidationError(
                f"start_date ({start_date}) must not be after end_date ({end_date})"
            )
        resource_id = _optional_id(resource_id, "resource_id")
        customer_id = _optional_id(customer_id, "customer_id")
        if status is not None:
            status = _require_choice(status, "status", BOOKING_STATUSES)
        clauses: list[str] = []
        params: list[object] = []
        if date is not None:
            clauses.append("date = ?")
            params.append(date)
        if start_date is not None:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("date <= ?")
            params.append(end_date)
        if resource_id is not None:
            clauses.append("resource_id = ?")
            params.append(resource_id)
        if customer_id is not None:
            clauses.append("customer_id = ?")
            params.append(customer_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM bookings {where}"
                "ORDER BY date, start_minute, id",
                tuple(params),
            )
            return [self._booking(row) for row in rows]

    def set_booking_status(self, booking_id: int, status: str) -> Booking:
        """Set a booking's status. Which transitions are legal is the
        service layer's rule; the store validates the value only."""
        status = _require_choice(status, "status", BOOKING_STATUSES)
        with self._lock:
            self.get_booking(booking_id)
            self._execute(
                "UPDATE bookings SET status = ? WHERE id = ?",
                (status, booking_id),
            )
            return self.get_booking(booking_id)

    def update_booking_time(
        self,
        booking_id: int,
        resource_id: int,
        date: str,
        start_minute: int,
        end_minute: int,
    ) -> Booking:
        """Move a booking to a new resource/date/time in one statement."""
        resource_id = _require_id(resource_id, "resource_id")
        date = validate_date(date)
        start_minute = validate_minutes(start_minute, "start_minute")
        end_minute = validate_minutes(end_minute, "end_minute")
        if start_minute >= end_minute:
            raise ValidationError(
                f"start_minute ({start_minute}) must be before "
                f"end_minute ({end_minute})"
            )
        with self._lock:
            self.get_booking(booking_id)
            self._execute(
                "UPDATE bookings SET resource_id = ?, date = ?, "
                "start_minute = ?, end_minute = ? WHERE id = ?",
                (resource_id, date, start_minute, end_minute, booking_id),
            )
            return self.get_booking(booking_id)

    # -- waitlist ----------------------------------------------------------

    def add_waitlist(
        self,
        customer_id: int,
        service_id: int,
        resource_id: int | None,
        date: str,
        earliest_minute: int,
        latest_minute: int,
    ) -> WaitlistEntry:
        """Add a waiting entry; ``resource_id=None`` means any resource."""
        draft = WaitlistEntry(
            id=None, customer_id=customer_id, service_id=service_id,
            resource_id=resource_id, date=date,
            earliest_minute=earliest_minute, latest_minute=latest_minute,
        )
        created_at = _now_iso()
        with self._lock:
            cursor = self._execute(
                "INSERT INTO waitlist (customer_id, service_id, resource_id, "
                "date, earliest_minute, latest_minute, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'waiting', ?)",
                (draft.customer_id, draft.service_id, draft.resource_id,
                 draft.date, draft.earliest_minute, draft.latest_minute,
                 created_at),
            )
            return self.get_waitlist(cursor.lastrowid)

    def get_waitlist(self, entry_id: int) -> WaitlistEntry:
        with self._lock:
            return self._waitlist(
                self._get_one("waitlist", entry_id, "waitlist entry")
            )

    def list_waitlist(
        self, date: str | None = None, status: str | None = None
    ) -> list[WaitlistEntry]:
        """Waitlist entries in creation order (created_at, then id),
        optionally filtered by date and/or status."""
        if date is not None:
            date = validate_date(date)
        if status is not None:
            status = _require_choice(status, "status", WAITLIST_STATUSES)
        clauses: list[str] = []
        params: list[object] = []
        if date is not None:
            clauses.append("date = ?")
            params.append(date)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM waitlist {where}ORDER BY created_at, id",
                tuple(params),
            )
            return [self._waitlist(row) for row in rows]

    def set_waitlist_status(self, entry_id: int, status: str) -> WaitlistEntry:
        status = _require_choice(status, "status", WAITLIST_STATUSES)
        with self._lock:
            self.get_waitlist(entry_id)
            self._execute(
                "UPDATE waitlist SET status = ? WHERE id = ?",
                (status, entry_id),
            )
            return self.get_waitlist(entry_id)

    # -- ledger ------------------------------------------------------------

    def add_ledger(
        self,
        customer_id: int,
        booking_id: int | None,
        kind: str,
        amount_cents: int,
        note: str = "",
    ) -> LedgerEntry:
        """Record one money movement; ``booking_id=None`` when the
        movement is not tied to a booking."""
        draft = LedgerEntry(
            id=None, customer_id=customer_id, booking_id=booking_id,
            kind=kind, amount_cents=amount_cents, note=note,
        )
        created_at = _now_iso()
        with self._lock:
            cursor = self._execute(
                "INSERT INTO ledger (customer_id, booking_id, kind, "
                "amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (draft.customer_id, draft.booking_id, draft.kind,
                 draft.amount_cents, draft.note, created_at),
            )
            row = self._get_one("ledger", cursor.lastrowid, "ledger entry")
            return self._ledger(row)

    def list_ledger(
        self,
        customer_id: int | None = None,
        booking_id: int | None = None,
    ) -> list[LedgerEntry]:
        """Ledger entries in insertion order, optionally filtered."""
        customer_id = _optional_id(customer_id, "customer_id")
        booking_id = _optional_id(booking_id, "booking_id")
        clauses: list[str] = []
        params: list[object] = []
        if customer_id is not None:
            clauses.append("customer_id = ?")
            params.append(customer_id)
        if booking_id is not None:
            clauses.append("booking_id = ?")
            params.append(booking_id)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM ledger {where}ORDER BY id", tuple(params)
            )
            return [self._ledger(row) for row in rows]

    # -- counts ------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        """Headline counts: customers, services, resources, bookings,
        and currently-waiting waitlist entries."""
        with self._lock:
            row = self._fetchone(
                "SELECT "
                "(SELECT COUNT(*) FROM customers) AS customers, "
                "(SELECT COUNT(*) FROM services) AS services, "
                "(SELECT COUNT(*) FROM resources) AS resources, "
                "(SELECT COUNT(*) FROM bookings) AS bookings, "
                "(SELECT COUNT(*) FROM waitlist WHERE status = 'waiting') "
                "AS waitlist_waiting"
            )
            assert row is not None
            return {
                "customers": row["customers"],
                "services": row["services"],
                "resources": row["resources"],
                "bookings": row["bookings"],
                "waitlist_waiting": row["waitlist_waiting"],
            }
