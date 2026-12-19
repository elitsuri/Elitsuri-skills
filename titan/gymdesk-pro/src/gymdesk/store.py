"""SQLite persistence layer for GymDesk Pro.

The :class:`Store` owns all SQL.  Design rules (integration contract
v1.0.0):

- One SQLite file; WAL journal mode, ``foreign_keys=ON``, and a
  ``busy_timeout`` so brief writer contention waits instead of failing.
  ``":memory:"`` is supported for tests.
- Every query is parameterized; the only dynamic SQL is fixed WHERE
  fragments chosen from a closed set, with values always bound.
- All writes run inside transactions, so a failure never leaves partial
  state behind.  :meth:`Store.transaction` exposes a re-entrant
  ``BEGIN IMMEDIATE`` transaction so the service layer can make a
  check-then-write sequence (booking a class seat, creating a
  subscription, checking in) atomic against other connections and
  processes, not just other threads: concurrent writers cannot
  double-book a class, double-subscribe a member, or double check-in.
- CHECK constraints mirror the domain rules as a second line of defence.
  ``plans(name)`` and ``checkins(member_id, checked_on)`` are unique;
  ``bookings(session_id, member_id)`` deliberately is not (cancelled rows
  may repeat -- the service enforces one non-cancelled booking).  Indexes
  cover the foreign keys plus ``subscriptions(member_id, status)``,
  ``bookings(session_id, status)``, ``checkins(member_id)``, and
  ``payments(subscription_id)``.
- Parent rows are checked before inserts, inside the same write
  transaction, so a missing parent raises
  :class:`~gymdesk.errors.NotFoundError` with a precise message.  Any
  ``sqlite3.IntegrityError`` that still occurs is translated --
  uniqueness to :class:`~gymdesk.errors.ConflictError`, foreign keys to
  ``NotFoundError``, CHECK failures to
  :class:`~gymdesk.errors.ValidationError` -- and lock contention
  (``OperationalError``) to ``ConflictError``.  Raw ``sqlite3`` errors
  never leak upward.
- A Store is safe to share between threads of one process (the local web
  UI does this): a re-entrant lock serializes access and the connection is
  opened with ``check_same_thread=False``.
- A new database file is pre-created owner-only (0600) before SQLite opens
  it, so it is never briefly world-readable under a permissive umask; an
  existing file is tightened to 0600 where the OS allows.
- ``init_schema()`` is idempotent and also runs on construction, so a
  fresh ``Store(path)`` is immediately usable.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional, Union

from .domain import (
    BOOKING_STATUSES,
    MEMBER_STATUSES,
    PLAN_STATUSES,
    SUBSCRIPTION_STATUSES,
    TRAINER_STATUSES,
    Booking,
    CheckIn,
    ClassSession,
    Member,
    Payment,
    Plan,
    Subscription,
    Trainer,
    safe_repr,
    validate_choice,
    validate_date,
    validate_id,
    validate_period,
)
from .errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = ["Store"]

_DATE_GLOB = "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"
_TIME_GLOB = "'[0-9][0-9]:[0-9][0-9]'"
_MAX_CENTS_SQL = 10**12

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    email TEXT NOT NULL DEFAULT '' CHECK (length(email) <= 200),
    phone TEXT NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived')),
    joined_on TEXT NOT NULL CHECK (joined_on GLOB {_DATE_GLOB})
);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 200),
    duration_days INTEGER NOT NULL CHECK (duration_days BETWEEN 1 AND 730),
    price_cents INTEGER NOT NULL
        CHECK (price_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    max_checkins INTEGER NOT NULL DEFAULT 0
        CHECK (max_checkins BETWEEN 0 AND 10000),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived'))
);

CREATE TABLE IF NOT EXISTS trainers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    specialty TEXT NOT NULL DEFAULT '' CHECK (length(specialty) <= 200),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived'))
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    start_on TEXT NOT NULL CHECK (start_on GLOB {_DATE_GLOB}),
    end_on TEXT NOT NULL CHECK (end_on GLOB {_DATE_GLOB}),
    price_cents INTEGER NOT NULL
        CHECK (price_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'frozen', 'expired', 'cancelled')),
    frozen_days_total INTEGER NOT NULL DEFAULT 0
        CHECK (frozen_days_total BETWEEN 0 AND 730),
    CHECK (end_on >= start_on)
);

CREATE TABLE IF NOT EXISTS class_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trainer_id INTEGER NOT NULL REFERENCES trainers(id),
    title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    session_on TEXT NOT NULL CHECK (session_on GLOB {_DATE_GLOB}),
    start_time TEXT NOT NULL CHECK (start_time GLOB {_TIME_GLOB}),
    duration_min INTEGER NOT NULL CHECK (duration_min BETWEEN 5 AND 480),
    capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 500),
    room TEXT NOT NULL DEFAULT '' CHECK (length(room) <= 200)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    status TEXT NOT NULL
        CHECK (status IN ('booked', 'waitlisted', 'cancelled',
                          'attended', 'no_show')),
    booked_on TEXT NOT NULL CHECK (booked_on GLOB {_DATE_GLOB})
);

CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    checked_on TEXT NOT NULL CHECK (checked_on GLOB {_DATE_GLOB}),
    method TEXT NOT NULL DEFAULT 'manual'
        CHECK (method IN ('manual', 'card', 'app', 'other')),
    UNIQUE (member_id, checked_on)
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    paid_on TEXT NOT NULL CHECK (paid_on GLOB {_DATE_GLOB}),
    method TEXT NOT NULL DEFAULT 'card'
        CHECK (method IN ('bank', 'cash', 'card', 'cheque', 'other')),
    reference TEXT NOT NULL DEFAULT '' CHECK (length(reference) <= 200)
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_member
    ON subscriptions(member_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_plan
    ON subscriptions(plan_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_member_status
    ON subscriptions(member_id, status);
CREATE INDEX IF NOT EXISTS idx_sessions_trainer
    ON class_sessions(trainer_id);
CREATE INDEX IF NOT EXISTS idx_sessions_date
    ON class_sessions(session_on);
CREATE INDEX IF NOT EXISTS idx_bookings_session ON bookings(session_id);
CREATE INDEX IF NOT EXISTS idx_bookings_member ON bookings(member_id);
CREATE INDEX IF NOT EXISTS idx_bookings_session_status
    ON bookings(session_id, status);
CREATE INDEX IF NOT EXISTS idx_checkins_member ON checkins(member_id);
CREATE INDEX IF NOT EXISTS idx_payments_subscription
    ON payments(subscription_id);
"""

#: Tables reported by :meth:`Store.counts`, in dependency order.
_TABLES = (
    "members",
    "plans",
    "trainers",
    "subscriptions",
    "class_sessions",
    "bookings",
    "checkins",
    "payments",
)


def _translate_integrity(exc: sqlite3.IntegrityError) -> Exception:
    """Map a sqlite integrity failure to a domain error (never leak it)."""
    message = str(exc).lower()
    if "unique" in message:
        return ConflictError(
            "the record conflicts with an existing record "
            "(duplicate unique value)"
        )
    if "foreign key" in message:
        return NotFoundError("a referenced record does not exist")
    return ValidationError("the record violates a database constraint")


def _translate_operational(exc: sqlite3.OperationalError) -> Exception:
    """Map lock contention to ConflictError, anything else to StateError."""
    message = str(exc).lower()
    if "locked" in message or "busy" in message:
        return ConflictError(
            "the database is locked by another process; try again"
        )
    return StateError(f"database operation failed: {exc}")


class Store:
    """SQLite-backed store for all GymDesk Pro records.

    ``path`` is a filesystem path (``str`` or :class:`pathlib.Path`) or
    ``":memory:"``.  Parent directories are created as needed.  The schema
    is initialized on construction; :meth:`init_schema` may be called
    again safely.  Use as a context manager or call :meth:`close` when
    done; using a closed store raises
    :class:`~gymdesk.errors.StateError`.
    """

    def __init__(self, path: Union[str, Path]) -> None:
        if isinstance(path, Path):
            path_str = str(path)
        elif isinstance(path, str):
            path_str = path.strip()
        else:
            raise ValidationError(
                f"database path must be a string, got {safe_repr(path)}"
            )
        if not path_str:
            raise ValidationError("database path must not be empty")
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in path_str):
            raise ValidationError(
                "database path must not contain lone surrogate characters"
            )
        if "\x00" in path_str:
            raise ValidationError(
                "database path must not contain NUL characters"
            )
        self._path = path_str
        self._lock = threading.RLock()
        self._closed = False
        self._txn_depth = 0
        if path_str != ":memory:":
            self._prepare_file(Path(path_str))
        try:
            self._conn = sqlite3.connect(
                path_str,
                check_same_thread=False,
                isolation_level=None,  # explicit BEGIN via transaction()
            )
        except sqlite3.Error as exc:
            raise StateError(
                f"cannot open database at {path_str!r}: {exc}"
            ) from None
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            # WAL is a no-op for :memory: (returns "memory").
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error as exc:
            self._conn.close()
            self._closed = True
            raise _translate_operational(exc) from None  # type: ignore[arg-type]
        self.init_schema()

    # -- lifecycle --------------------------------------------------------

    @staticmethod
    def _prepare_file(path: Path) -> None:
        """Create parent dirs; pre-create the DB file owner-only (0600)."""
        try:
            if str(path.parent) not in ("", "."):
                path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                # O_EXCL so we never truncate an existing database.
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            else:
                if path.is_dir():
                    raise ValidationError(
                        f"database path is a directory: {str(path)!r}"
                    )
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass  # best effort on exotic filesystems
        except ValidationError:
            raise
        except OSError as exc:
            raise StateError(
                f"cannot create database file {str(path)!r}: {exc}"
            ) from None

    def init_schema(self) -> None:
        """Create tables and indexes if missing.  Idempotent."""
        with self._lock:
            self._ensure_open()
            if self._txn_depth:
                # Already inside a transaction on this connection; the
                # schema necessarily exists.  executescript would
                # implicitly commit the outer transaction, so skip it.
                return
            try:
                # executescript manages its own transaction handling; the
                # DDL is idempotent (IF NOT EXISTS throughout).
                self._conn.executescript(_SCHEMA)
            except sqlite3.IntegrityError as exc:
                raise _translate_integrity(exc) from None
            except sqlite3.OperationalError as exc:
                raise _translate_operational(exc) from None

    def close(self) -> None:
        """Close the database connection.  Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> "Store":
        with self._lock:
            self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def path(self) -> str:
        """The database path this store was opened with."""
        return self._path

    def _ensure_open(self) -> None:
        if self._closed:
            raise StateError("the store is closed")

    # -- low-level helpers --------------------------------------------------

    @contextlib.contextmanager
    def transaction(self):
        """Re-entrant ``BEGIN IMMEDIATE`` transaction context manager.

        ``isolation_level=None`` puts sqlite3 in autocommit mode, so
        transactions are driven explicitly here.  ``BEGIN IMMEDIATE`` takes
        the database write lock up front, which (with ``busy_timeout``)
        serializes writers across connections and processes: a
        check-then-write sequence inside the block cannot interleave with
        another writer, so two concurrent bookings of the last class seat
        cannot both pass the capacity check.  Nested blocks on the same
        store join the outer transaction (only the outermost block commits
        or rolls back), and the store lock is held for the whole block so
        other threads sharing this store cannot interleave either.  Any
        exception rolls the whole block back; lock contention that
        outlasts ``busy_timeout`` raises
        :class:`~gymdesk.errors.ConflictError`.
        """
        self._lock.acquire()
        try:
            self._ensure_open()
            if self._txn_depth:
                self._txn_depth += 1
                try:
                    yield self
                finally:
                    self._txn_depth -= 1
                return
            try:
                self._conn.execute("BEGIN IMMEDIATE")
            except sqlite3.IntegrityError as exc:
                raise _translate_integrity(exc) from None
            except sqlite3.OperationalError as exc:
                raise _translate_operational(exc) from None
            self._txn_depth = 1
            try:
                yield self
            except BaseException:
                self._txn_depth = 0
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
                raise
            self._txn_depth = 0
            try:
                self._conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
                raise _translate_integrity(exc) from None
            except sqlite3.OperationalError as exc:
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
                raise _translate_operational(exc) from None
        finally:
            self._lock.release()

    def _execute_write(self, sql: str, params: tuple) -> sqlite3.Cursor:
        """Run one write statement inside a transaction, translating errors."""
        try:
            with self.transaction():
                return self._conn.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise _translate_integrity(exc) from None
        except sqlite3.OperationalError as exc:
            raise _translate_operational(exc) from None
        except UnicodeEncodeError:
            # Defence in depth: domain validation rejects lone surrogates
            # before this point, but never leak the raw encoding error if
            # one somehow reaches a bind parameter.
            raise ValidationError(
                "text must not contain lone surrogate characters"
            ) from None

    def _fetchone(self, sql: str, params: tuple) -> Optional[sqlite3.Row]:
        try:
            return self._conn.execute(sql, params).fetchone()
        except sqlite3.OperationalError as exc:
            raise _translate_operational(exc) from None

    def _fetchall(self, sql: str, params: tuple) -> List[sqlite3.Row]:
        try:
            return self._conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            raise _translate_operational(exc) from None

    def _exists(self, table: str, record_id: int) -> bool:
        # `table` only ever comes from the fixed literals below.
        row = self._fetchone(
            f"SELECT 1 FROM {table} WHERE id = ?", (record_id,)
        )
        return row is not None

    def _require_parent(self, table: str, record_id: int, field: str) -> None:
        if not self._exists(table, record_id):
            raise NotFoundError(f"{field} {record_id} does not exist")

    # -- row converters -----------------------------------------------------

    @staticmethod
    def _to_member(row: sqlite3.Row) -> Member:
        return Member(
            id=row["id"],
            name=row["name"],
            email=row["email"],
            phone=row["phone"],
            status=row["status"],
            joined_on=row["joined_on"],
        )

    @staticmethod
    def _to_plan(row: sqlite3.Row) -> Plan:
        return Plan(
            id=row["id"],
            name=row["name"],
            duration_days=row["duration_days"],
            price_cents=row["price_cents"],
            max_checkins=row["max_checkins"],
            status=row["status"],
        )

    @staticmethod
    def _to_trainer(row: sqlite3.Row) -> Trainer:
        return Trainer(
            id=row["id"],
            name=row["name"],
            specialty=row["specialty"],
            status=row["status"],
        )

    @staticmethod
    def _to_subscription(row: sqlite3.Row) -> Subscription:
        return Subscription(
            id=row["id"],
            member_id=row["member_id"],
            plan_id=row["plan_id"],
            start_on=row["start_on"],
            end_on=row["end_on"],
            price_cents=row["price_cents"],
            status=row["status"],
            frozen_days_total=row["frozen_days_total"],
        )

    @staticmethod
    def _to_session(row: sqlite3.Row) -> ClassSession:
        return ClassSession(
            id=row["id"],
            trainer_id=row["trainer_id"],
            title=row["title"],
            session_on=row["session_on"],
            start_time=row["start_time"],
            duration_min=row["duration_min"],
            capacity=row["capacity"],
            room=row["room"],
        )

    @staticmethod
    def _to_booking(row: sqlite3.Row) -> Booking:
        return Booking(
            id=row["id"],
            session_id=row["session_id"],
            member_id=row["member_id"],
            status=row["status"],
            booked_on=row["booked_on"],
        )

    @staticmethod
    def _to_checkin(row: sqlite3.Row) -> CheckIn:
        return CheckIn(
            id=row["id"],
            member_id=row["member_id"],
            checked_on=row["checked_on"],
            method=row["method"],
        )

    @staticmethod
    def _to_payment(row: sqlite3.Row) -> Payment:
        return Payment(
            id=row["id"],
            subscription_id=row["subscription_id"],
            amount_cents=row["amount_cents"],
            paid_on=row["paid_on"],
            method=row["method"],
            reference=row["reference"],
        )

    # -- members ------------------------------------------------------------

    def add_member(self, name, email="", phone="", joined_on=None) -> Member:
        """Insert a member (status ``active``) and return it.

        ``joined_on`` is required; it carries a ``None`` default only
        because the contract lists it after defaulted parameters, and
        omitting it raises :class:`ValidationError`.
        """
        if joined_on is None:
            raise ValidationError("joined_on is required")
        candidate = Member(
            id=0,
            name=name,
            email=email,
            phone=phone,
            status="active",
            joined_on=joined_on,
        )
        with self.transaction():
            cursor = self._execute_write(
                "INSERT INTO members"
                " (name, email, phone, status, joined_on)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    candidate.name,
                    candidate.email,
                    candidate.phone,
                    candidate.status,
                    candidate.joined_on,
                ),
            )
            return self.get_member(cursor.lastrowid)

    def get_member(self, id) -> Member:
        """Return the member with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "member id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM members WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"member {record_id} does not exist")
            return self._to_member(row)

    def list_members(self, status=None) -> List[Member]:
        """All members ordered by id, optionally filtered by status."""
        clauses, params = [], []
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", MEMBER_STATUSES))
        sql = "SELECT * FROM members"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_member(r) for r in self._fetchall(sql, tuple(params))
            ]

    def set_member_status(self, id, status) -> Member:
        """Set a member's status; return the updated member."""
        record_id = validate_id(id, "member id")
        new_status = validate_choice(status, "status", MEMBER_STATUSES)
        with self.transaction():
            self.get_member(record_id)  # NotFoundError if missing
            self._execute_write(
                "UPDATE members SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_member(record_id)

    # -- plans --------------------------------------------------------------

    def add_plan(
        self, name, duration_days, price_cents, max_checkins=0
    ) -> Plan:
        """Insert a plan (status ``active``); name must be unique."""
        candidate = Plan(
            id=0,
            name=name,
            duration_days=duration_days,
            price_cents=price_cents,
            max_checkins=max_checkins,
            status="active",
        )
        with self.transaction():
            cursor = self._execute_write(
                "INSERT INTO plans"
                " (name, duration_days, price_cents, max_checkins, status)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    candidate.name,
                    candidate.duration_days,
                    candidate.price_cents,
                    candidate.max_checkins,
                    candidate.status,
                ),
            )
            return self.get_plan(cursor.lastrowid)

    def get_plan(self, id) -> Plan:
        """Return the plan with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "plan id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM plans WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"plan {record_id} does not exist")
            return self._to_plan(row)

    def list_plans(self, status=None) -> List[Plan]:
        """All plans ordered by id, optionally filtered by status."""
        clauses, params = [], []
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", PLAN_STATUSES))
        sql = "SELECT * FROM plans"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_plan(r) for r in self._fetchall(sql, tuple(params))
            ]

    def set_plan_status(self, id, status) -> Plan:
        """Set a plan's status; return the updated plan."""
        record_id = validate_id(id, "plan id")
        new_status = validate_choice(status, "status", PLAN_STATUSES)
        with self.transaction():
            self.get_plan(record_id)
            self._execute_write(
                "UPDATE plans SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_plan(record_id)

    # -- trainers -------------------------------------------------------------

    def add_trainer(self, name, specialty="") -> Trainer:
        """Insert a trainer (status ``active``) and return it."""
        candidate = Trainer(
            id=0, name=name, specialty=specialty, status="active"
        )
        with self.transaction():
            cursor = self._execute_write(
                "INSERT INTO trainers (name, specialty, status)"
                " VALUES (?, ?, ?)",
                (candidate.name, candidate.specialty, candidate.status),
            )
            return self.get_trainer(cursor.lastrowid)

    def get_trainer(self, id) -> Trainer:
        """Return the trainer with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "trainer id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM trainers WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"trainer {record_id} does not exist")
            return self._to_trainer(row)

    def list_trainers(self, status=None) -> List[Trainer]:
        """All trainers ordered by id, optionally filtered by status."""
        clauses, params = [], []
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, "status", TRAINER_STATUSES)
            )
        sql = "SELECT * FROM trainers"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_trainer(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    def set_trainer_status(self, id, status) -> Trainer:
        """Set a trainer's status; return the updated trainer."""
        record_id = validate_id(id, "trainer id")
        new_status = validate_choice(status, "status", TRAINER_STATUSES)
        with self.transaction():
            self.get_trainer(record_id)
            self._execute_write(
                "UPDATE trainers SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_trainer(record_id)

    # -- subscriptions --------------------------------------------------------

    def add_subscription(
        self,
        member_id,
        plan_id,
        start_on,
        end_on,
        price_cents,
        status="active",
    ) -> Subscription:
        """Insert a subscription (no overlap rules here; see services)."""
        candidate = Subscription(
            id=0,
            member_id=member_id,
            plan_id=plan_id,
            start_on=start_on,
            end_on=end_on,
            price_cents=price_cents,
            status=status,
            frozen_days_total=0,
        )
        with self.transaction():
            self._require_parent("members", candidate.member_id, "member")
            self._require_parent("plans", candidate.plan_id, "plan")
            cursor = self._execute_write(
                "INSERT INTO subscriptions"
                " (member_id, plan_id, start_on, end_on, price_cents,"
                "  status, frozen_days_total)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.member_id,
                    candidate.plan_id,
                    candidate.start_on,
                    candidate.end_on,
                    candidate.price_cents,
                    candidate.status,
                    candidate.frozen_days_total,
                ),
            )
            return self.get_subscription(cursor.lastrowid)

    def get_subscription(self, id) -> Subscription:
        """Return the subscription with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "subscription id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM subscriptions WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(
                    f"subscription {record_id} does not exist"
                )
            return self._to_subscription(row)

    def list_subscriptions(
        self, member_id=None, status=None
    ) -> List[Subscription]:
        """Subscriptions ordered by id, optionally filtered."""
        clauses, params = [], []
        if member_id is not None:
            clauses.append("member_id = ?")
            params.append(validate_id(member_id, "member_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, "status", SUBSCRIPTION_STATUSES)
            )
        sql = "SELECT * FROM subscriptions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_subscription(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    def update_subscription(
        self, id, status=None, end_on=None, frozen_days_total=None
    ) -> Subscription:
        """Update selected fields of a subscription.

        ``None`` means "leave unchanged" for every field.  The merged
        record is re-validated as a whole (so ``end_on`` must not precede
        ``start_on``) and the updated subscription is returned.
        Transition rules (e.g. freeze caps) belong to the service layer.
        """
        record_id = validate_id(id, "subscription id")
        with self.transaction():
            current = self.get_subscription(record_id)
            merged = Subscription(
                id=current.id,
                member_id=current.member_id,
                plan_id=current.plan_id,
                start_on=current.start_on,
                end_on=current.end_on if end_on is None else end_on,
                price_cents=current.price_cents,
                status=current.status if status is None else status,
                frozen_days_total=(
                    current.frozen_days_total
                    if frozen_days_total is None
                    else frozen_days_total
                ),
            )
            self._execute_write(
                "UPDATE subscriptions"
                " SET status = ?, end_on = ?, frozen_days_total = ?"
                " WHERE id = ?",
                (
                    merged.status,
                    merged.end_on,
                    merged.frozen_days_total,
                    record_id,
                ),
            )
            return self.get_subscription(record_id)

    # -- class sessions ---------------------------------------------------------

    def add_session(
        self,
        trainer_id,
        title,
        session_on,
        start_time,
        duration_min,
        capacity,
        room="",
    ) -> ClassSession:
        """Insert a class session (no overlap rules here; see services)."""
        candidate = ClassSession(
            id=0,
            trainer_id=trainer_id,
            title=title,
            session_on=session_on,
            start_time=start_time,
            duration_min=duration_min,
            capacity=capacity,
            room=room,
        )
        with self.transaction():
            self._require_parent(
                "trainers", candidate.trainer_id, "trainer"
            )
            cursor = self._execute_write(
                "INSERT INTO class_sessions"
                " (trainer_id, title, session_on, start_time,"
                "  duration_min, capacity, room)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.trainer_id,
                    candidate.title,
                    candidate.session_on,
                    candidate.start_time,
                    candidate.duration_min,
                    candidate.capacity,
                    candidate.room,
                ),
            )
            return self.get_session(cursor.lastrowid)

    def get_session(self, id) -> ClassSession:
        """Return the class session with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "session id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM class_sessions WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"session {record_id} does not exist")
            return self._to_session(row)

    def list_sessions(
        self, trainer_id=None, session_on=None
    ) -> List[ClassSession]:
        """Class sessions ordered by id, optionally filtered."""
        clauses, params = [], []
        if trainer_id is not None:
            clauses.append("trainer_id = ?")
            params.append(validate_id(trainer_id, "trainer_id"))
        if session_on is not None:
            clauses.append("session_on = ?")
            params.append(validate_date(session_on, "session_on"))
        sql = "SELECT * FROM class_sessions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_session(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    # -- bookings ---------------------------------------------------------------

    def add_booking(
        self, session_id, member_id, status, booked_on
    ) -> Booking:
        """Insert a booking (capacity/waitlist rules live in services)."""
        candidate = Booking(
            id=0,
            session_id=session_id,
            member_id=member_id,
            status=status,
            booked_on=booked_on,
        )
        with self.transaction():
            self._require_parent(
                "class_sessions", candidate.session_id, "session"
            )
            self._require_parent("members", candidate.member_id, "member")
            cursor = self._execute_write(
                "INSERT INTO bookings"
                " (session_id, member_id, status, booked_on)"
                " VALUES (?, ?, ?, ?)",
                (
                    candidate.session_id,
                    candidate.member_id,
                    candidate.status,
                    candidate.booked_on,
                ),
            )
            return self.get_booking(cursor.lastrowid)

    def get_booking(self, id) -> Booking:
        """Return the booking with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "booking id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM bookings WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"booking {record_id} does not exist")
            return self._to_booking(row)

    def list_bookings(
        self, session_id=None, member_id=None, status=None
    ) -> List[Booking]:
        """Bookings ordered by id, optionally filtered."""
        clauses, params = [], []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(validate_id(session_id, "session_id"))
        if member_id is not None:
            clauses.append("member_id = ?")
            params.append(validate_id(member_id, "member_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", BOOKING_STATUSES))
        sql = "SELECT * FROM bookings"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_booking(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    def set_booking_status(self, id, status) -> Booking:
        """Set a booking's status; return the updated booking."""
        record_id = validate_id(id, "booking id")
        new_status = validate_choice(status, "status", BOOKING_STATUSES)
        with self.transaction():
            self.get_booking(record_id)
            self._execute_write(
                "UPDATE bookings SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_booking(record_id)

    # -- check-ins ---------------------------------------------------------------

    def add_checkin(
        self, member_id, checked_on, method="manual"
    ) -> CheckIn:
        """Insert a check-in; one per member per day (unique constraint)."""
        candidate = CheckIn(
            id=0, member_id=member_id, checked_on=checked_on, method=method
        )
        with self.transaction():
            self._require_parent("members", candidate.member_id, "member")
            cursor = self._execute_write(
                "INSERT INTO checkins (member_id, checked_on, method)"
                " VALUES (?, ?, ?)",
                (
                    candidate.member_id,
                    candidate.checked_on,
                    candidate.method,
                ),
            )
            return self.get_checkin(cursor.lastrowid)

    def get_checkin(self, id) -> CheckIn:
        """Return the check-in with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "check-in id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM checkins WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"check-in {record_id} does not exist")
            return self._to_checkin(row)

    def list_checkins(
        self, member_id=None, checked_on=None
    ) -> List[CheckIn]:
        """Check-ins ordered by id, optionally filtered."""
        clauses, params = [], []
        if member_id is not None:
            clauses.append("member_id = ?")
            params.append(validate_id(member_id, "member_id"))
        if checked_on is not None:
            clauses.append("checked_on = ?")
            params.append(validate_date(checked_on, "checked_on"))
        sql = "SELECT * FROM checkins"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_checkin(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    # -- payments ---------------------------------------------------------------

    def add_payment(
        self,
        subscription_id,
        amount_cents,
        paid_on,
        method="card",
        reference="",
    ) -> Payment:
        """Insert a payment against an existing subscription."""
        candidate = Payment(
            id=0,
            subscription_id=subscription_id,
            amount_cents=amount_cents,
            paid_on=paid_on,
            method=method,
            reference=reference,
        )
        with self.transaction():
            self._require_parent(
                "subscriptions", candidate.subscription_id, "subscription"
            )
            cursor = self._execute_write(
                "INSERT INTO payments"
                " (subscription_id, amount_cents, paid_on, method,"
                "  reference)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    candidate.subscription_id,
                    candidate.amount_cents,
                    candidate.paid_on,
                    candidate.method,
                    candidate.reference,
                ),
            )
            return self.get_payment(cursor.lastrowid)

    def get_payment(self, id) -> Payment:
        """Return the payment with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "payment id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM payments WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"payment {record_id} does not exist")
            return self._to_payment(row)

    def list_payments(
        self, subscription_id=None, period=None
    ) -> List[Payment]:
        """Payments ordered by id, optionally filtered.

        ``period`` (``YYYY-MM``) matches the month of ``paid_on``; payments
        carry no separate period column.
        """
        clauses, params = [], []
        if subscription_id is not None:
            clauses.append("subscription_id = ?")
            params.append(validate_id(subscription_id, "subscription_id"))
        if period is not None:
            clauses.append("substr(paid_on, 1, 7) = ?")
            params.append(validate_period(period, "period"))
        sql = "SELECT * FROM payments"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_payment(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    # -- aggregates -------------------------------------------------------------

    def counts(self) -> dict:
        """Row counts per table, keyed by table name."""
        with self._lock:
            self._ensure_open()
            result = {}
            for table in _TABLES:
                row = self._fetchone(
                    f"SELECT COUNT(*) AS n FROM {table}", ()
                )
                result[table] = int(row["n"])
            return result
