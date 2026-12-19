"""SQLite persistence layer for PropertyDesk Pro.

The :class:`Store` owns all SQL.  Design rules (integration contract
v1.0.0):

- One SQLite file; WAL journal mode, ``foreign_keys=ON``, and a
  ``busy_timeout`` so brief writer contention waits instead of
  failing.  ``":memory:"`` is supported for tests.
- Every query is parameterized; the only dynamic SQL is fixed WHERE
  fragments chosen from a closed set, with values always bound.
- All writes run inside transactions, so a failure never leaves
  partial state behind.  :meth:`Store.transaction` exposes a
  re-entrant ``BEGIN IMMEDIATE`` transaction so the service layer
  can make a check-then-write sequence (for example the lease
  overlap check plus insert plus unit-status update) atomic against
  other connections and processes, not just other threads.
- CHECK constraints mirror the domain rules as a second line of
  defence, and ``units(property_id, label)`` is unique.  Indexes cover
  the foreign keys plus ``leases(unit_id, status)`` and
  ``payments(lease_id)``.
- Parent rows are checked before inserts, so a missing parent raises
  :class:`~propertydesk.errors.NotFoundError` with a precise message.
  Any ``sqlite3.IntegrityError`` that still occurs is translated --
  uniqueness to :class:`~propertydesk.errors.ConflictError`, foreign
  keys to ``NotFoundError``, CHECK failures to
  :class:`~propertydesk.errors.ValidationError` -- and lock contention
  (``OperationalError``) to ``ConflictError``.  Raw ``sqlite3`` errors
  never leak upward.
- A Store is safe to share between threads of one process (the local
  web UI does this): a re-entrant lock serializes access and the
  connection is opened with ``check_same_thread=False``.
- A new database file is pre-created owner-only (0600) before SQLite
  opens it, so it is never briefly world-readable under a permissive
  umask; an existing file is tightened to 0600 where the OS allows.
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
    LEASE_STATUSES,
    MAINTENANCE_STATUSES,
    PROPERTY_STATUSES,
    TENANT_STATUSES,
    UNIT_STATUSES,
    Expense,
    Lease,
    MaintenanceRequest,
    Payment,
    Property,
    Tenant,
    Unit,
    safe_repr,
    validate_choice,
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
_PERIOD_GLOB = "'[0-9][0-9][0-9][0-9]-[0-9][0-9]'"
_MAX_CENTS_SQL = 10**12

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    address TEXT NOT NULL CHECK (length(address) BETWEEN 1 AND 1000),
    city TEXT NOT NULL CHECK (length(city) BETWEEN 1 AND 200),
    kind TEXT NOT NULL
        CHECK (kind IN ('residential', 'commercial', 'mixed')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived')),
    created_on TEXT NOT NULL CHECK (created_on GLOB {_DATE_GLOB})
);

CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 200),
    bedrooms INTEGER NOT NULL CHECK (bedrooms BETWEEN 0 AND 50),
    bathrooms INTEGER NOT NULL CHECK (bathrooms BETWEEN 0 AND 50),
    area_sqm INTEGER NOT NULL CHECK (area_sqm BETWEEN 0 AND 100000),
    monthly_rent_cents INTEGER NOT NULL
        CHECK (monthly_rent_cents BETWEEN 0 AND {_MAX_CENTS_SQL}),
    status TEXT NOT NULL DEFAULT 'vacant'
        CHECK (status IN ('vacant', 'occupied', 'maintenance')),
    UNIQUE (property_id, label)
);

CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    email TEXT NOT NULL DEFAULT '' CHECK (length(email) <= 200),
    phone TEXT NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived'))
);

CREATE TABLE IF NOT EXISTS leases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id INTEGER NOT NULL REFERENCES units(id),
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    start_on TEXT NOT NULL CHECK (start_on GLOB {_DATE_GLOB}),
    end_on TEXT NOT NULL CHECK (end_on GLOB {_DATE_GLOB}),
    monthly_rent_cents INTEGER NOT NULL
        CHECK (monthly_rent_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    deposit_cents INTEGER NOT NULL DEFAULT 0
        CHECK (deposit_cents BETWEEN 0 AND {_MAX_CENTS_SQL}),
    rent_due_day INTEGER NOT NULL DEFAULT 1
        CHECK (rent_due_day BETWEEN 1 AND 28),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'ended', 'terminated')),
    CHECK (end_on >= start_on)
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lease_id INTEGER NOT NULL REFERENCES leases(id),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    paid_on TEXT NOT NULL CHECK (paid_on GLOB {_DATE_GLOB}),
    period TEXT NOT NULL CHECK (period GLOB {_PERIOD_GLOB}),
    method TEXT NOT NULL DEFAULT 'bank'
        CHECK (method IN ('bank', 'cash', 'card', 'cheque', 'other')),
    reference TEXT NOT NULL DEFAULT '' CHECK (length(reference) <= 200)
);

CREATE TABLE IF NOT EXISTS maintenance_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id INTEGER NOT NULL REFERENCES units(id),
    title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    description TEXT NOT NULL DEFAULT ''
        CHECK (length(description) <= 1000),
    priority TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'resolved', 'closed')),
    reported_on TEXT NOT NULL CHECK (reported_on GLOB {_DATE_GLOB}),
    resolved_on TEXT NOT NULL DEFAULT ''
        CHECK (resolved_on = '' OR resolved_on GLOB {_DATE_GLOB}),
    cost_cents INTEGER NOT NULL DEFAULT 0
        CHECK (cost_cents BETWEEN 0 AND {_MAX_CENTS_SQL}),
    vendor TEXT NOT NULL DEFAULT '' CHECK (length(vendor) <= 200),
    CHECK (resolved_on = '' OR resolved_on >= reported_on)
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    unit_id INTEGER REFERENCES units(id),
    category TEXT NOT NULL
        CHECK (category IN ('tax', 'insurance', 'utilities', 'repairs',
                            'management', 'mortgage', 'other')),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND {_MAX_CENTS_SQL}),
    incurred_on TEXT NOT NULL CHECK (incurred_on GLOB {_DATE_GLOB}),
    vendor TEXT NOT NULL DEFAULT '' CHECK (length(vendor) <= 200),
    note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 1000)
);

CREATE INDEX IF NOT EXISTS idx_units_property ON units(property_id);
CREATE INDEX IF NOT EXISTS idx_units_status ON units(status);
CREATE INDEX IF NOT EXISTS idx_leases_unit ON leases(unit_id);
CREATE INDEX IF NOT EXISTS idx_leases_tenant ON leases(tenant_id);
CREATE INDEX IF NOT EXISTS idx_leases_unit_status
    ON leases(unit_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_lease ON payments(lease_id);
CREATE INDEX IF NOT EXISTS idx_payments_period ON payments(period);
CREATE INDEX IF NOT EXISTS idx_maintenance_unit
    ON maintenance_requests(unit_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_status
    ON maintenance_requests(status);
CREATE INDEX IF NOT EXISTS idx_expenses_property ON expenses(property_id);
CREATE INDEX IF NOT EXISTS idx_expenses_unit ON expenses(unit_id);
"""

#: Tables reported by :meth:`Store.counts`, in dependency order.
_TABLES = (
    "properties",
    "units",
    "tenants",
    "leases",
    "payments",
    "maintenance_requests",
    "expenses",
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
    """SQLite-backed store for all PropertyDesk Pro records.

    ``path`` is a filesystem path (``str`` or :class:`pathlib.Path`)
    or ``":memory:"``.  Parent directories are created as needed.
    The schema is initialized on construction; :meth:`init_schema`
    may be called again safely.  Use as a context manager or call
    :meth:`close` when done; using a closed store raises
    :class:`~propertydesk.errors.StateError`.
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
                "database path must not contain lone surrogate "
                "characters"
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
                isolation_level=None,  # explicit BEGIN via `with` below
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
                # Already inside a transaction on this connection;
                # the schema necessarily exists.  executescript would
                # implicitly commit the outer transaction, so skip it.
                return
            try:
                # executescript manages its own transaction handling;
                # the DDL is idempotent (IF NOT EXISTS throughout).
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
        transactions are driven explicitly here.  ``BEGIN IMMEDIATE``
        takes the database write lock up front, which (with
        ``busy_timeout``) serializes writers across connections and
        processes: a check-then-write sequence inside the block
        cannot interleave with another writer, so two concurrent
        lease activations on one unit cannot both pass the overlap
        check.  Nested blocks on the same store join the outer
        transaction (only the outermost block commits or rolls
        back), and the store lock is held for the whole block so
        other threads sharing this store cannot interleave either.
        Any exception rolls the whole block back; lock contention
        that outlasts ``busy_timeout`` raises
        :class:`~propertydesk.errors.ConflictError`.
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

    def _write_txn(self):
        """One write statement's transaction (joins any outer block)."""
        return self.transaction()

    def _execute_write(self, sql: str, params: tuple) -> sqlite3.Cursor:
        """Run one write statement inside a transaction, translating errors."""
        try:
            with self._write_txn():
                return self._conn.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise _translate_integrity(exc) from None
        except sqlite3.OperationalError as exc:
            raise _translate_operational(exc) from None
        except UnicodeEncodeError:
            # Defence in depth: domain validation rejects lone
            # surrogates before this point, but never leak the raw
            # encoding error if one somehow reaches a bind parameter.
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
    def _to_property(row: sqlite3.Row) -> Property:
        return Property(
            id=row["id"],
            name=row["name"],
            address=row["address"],
            city=row["city"],
            kind=row["kind"],
            status=row["status"],
            created_on=row["created_on"],
        )

    @staticmethod
    def _to_unit(row: sqlite3.Row) -> Unit:
        return Unit(
            id=row["id"],
            property_id=row["property_id"],
            label=row["label"],
            bedrooms=row["bedrooms"],
            bathrooms=row["bathrooms"],
            area_sqm=row["area_sqm"],
            monthly_rent_cents=row["monthly_rent_cents"],
            status=row["status"],
        )

    @staticmethod
    def _to_tenant(row: sqlite3.Row) -> Tenant:
        return Tenant(
            id=row["id"],
            name=row["name"],
            email=row["email"],
            phone=row["phone"],
            status=row["status"],
        )

    @staticmethod
    def _to_lease(row: sqlite3.Row) -> Lease:
        return Lease(
            id=row["id"],
            unit_id=row["unit_id"],
            tenant_id=row["tenant_id"],
            start_on=row["start_on"],
            end_on=row["end_on"],
            monthly_rent_cents=row["monthly_rent_cents"],
            deposit_cents=row["deposit_cents"],
            rent_due_day=row["rent_due_day"],
            status=row["status"],
        )

    @staticmethod
    def _to_payment(row: sqlite3.Row) -> Payment:
        return Payment(
            id=row["id"],
            lease_id=row["lease_id"],
            amount_cents=row["amount_cents"],
            paid_on=row["paid_on"],
            period=row["period"],
            method=row["method"],
            reference=row["reference"],
        )

    @staticmethod
    def _to_maintenance(row: sqlite3.Row) -> MaintenanceRequest:
        return MaintenanceRequest(
            id=row["id"],
            unit_id=row["unit_id"],
            title=row["title"],
            description=row["description"],
            priority=row["priority"],
            status=row["status"],
            reported_on=row["reported_on"],
            resolved_on=row["resolved_on"],
            cost_cents=row["cost_cents"],
            vendor=row["vendor"],
        )

    @staticmethod
    def _to_expense(row: sqlite3.Row) -> Expense:
        return Expense(
            id=row["id"],
            property_id=row["property_id"],
            unit_id=row["unit_id"],
            category=row["category"],
            amount_cents=row["amount_cents"],
            incurred_on=row["incurred_on"],
            vendor=row["vendor"],
            note=row["note"],
        )

    # -- properties ---------------------------------------------------------

    def add_property(
        self, name, address, city, kind, created_on
    ) -> Property:
        """Insert a property (status ``active``) and return it."""
        candidate = Property(
            id=0,
            name=name,
            address=address,
            city=city,
            kind=kind,
            status="active",
            created_on=created_on,
        )
        with self._lock:
            self._ensure_open()
            cursor = self._execute_write(
                "INSERT INTO properties"
                " (name, address, city, kind, status, created_on)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    candidate.name,
                    candidate.address,
                    candidate.city,
                    candidate.kind,
                    candidate.status,
                    candidate.created_on,
                ),
            )
            return self.get_property(cursor.lastrowid)

    def get_property(self, id) -> Property:
        """Return the property with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "property id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM properties WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"property {record_id} does not exist")
            return self._to_property(row)

    def list_properties(self, status=None) -> List[Property]:
        """All properties ordered by id, optionally filtered by status."""
        clauses, params = [], []
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, "status", PROPERTY_STATUSES)
            )
        sql = "SELECT * FROM properties"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [self._to_property(r) for r in self._fetchall(sql, tuple(params))]

    def set_property_status(self, id, status) -> Property:
        """Set a property's status; return the updated property."""
        record_id = validate_id(id, "property id")
        new_status = validate_choice(status, "status", PROPERTY_STATUSES)
        with self._lock:
            self._ensure_open()
            self.get_property(record_id)  # NotFoundError if missing
            self._execute_write(
                "UPDATE properties SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_property(record_id)

    # -- units --------------------------------------------------------------

    def add_unit(
        self,
        property_id,
        label,
        bedrooms,
        bathrooms,
        area_sqm,
        monthly_rent_cents,
        status="vacant",
    ) -> Unit:
        """Insert a unit; label must be unique within its property."""
        candidate = Unit(
            id=0,
            property_id=property_id,
            label=label,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            area_sqm=area_sqm,
            monthly_rent_cents=monthly_rent_cents,
            status=status,
        )
        with self._lock:
            self._ensure_open()
            self._require_parent(
                "properties", candidate.property_id, "property"
            )
            cursor = self._execute_write(
                "INSERT INTO units"
                " (property_id, label, bedrooms, bathrooms, area_sqm,"
                "  monthly_rent_cents, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.property_id,
                    candidate.label,
                    candidate.bedrooms,
                    candidate.bathrooms,
                    candidate.area_sqm,
                    candidate.monthly_rent_cents,
                    candidate.status,
                ),
            )
            return self.get_unit(cursor.lastrowid)

    def get_unit(self, id) -> Unit:
        """Return the unit with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "unit id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM units WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"unit {record_id} does not exist")
            return self._to_unit(row)

    def list_units(self, property_id=None, status=None) -> List[Unit]:
        """Units ordered by id, optionally filtered by property/status."""
        clauses, params = [], []
        if property_id is not None:
            clauses.append("property_id = ?")
            params.append(validate_id(property_id, "property_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", UNIT_STATUSES))
        sql = "SELECT * FROM units"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [self._to_unit(r) for r in self._fetchall(sql, tuple(params))]

    def set_unit_status(self, id, status) -> Unit:
        """Set a unit's status; return the updated unit."""
        record_id = validate_id(id, "unit id")
        new_status = validate_choice(status, "status", UNIT_STATUSES)
        with self._lock:
            self._ensure_open()
            self.get_unit(record_id)
            self._execute_write(
                "UPDATE units SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_unit(record_id)

    # -- tenants --------------------------------------------------------------

    def add_tenant(self, name, email="", phone="") -> Tenant:
        """Insert a tenant (status ``active``) and return it."""
        candidate = Tenant(
            id=0, name=name, email=email, phone=phone, status="active"
        )
        with self._lock:
            self._ensure_open()
            cursor = self._execute_write(
                "INSERT INTO tenants (name, email, phone, status)"
                " VALUES (?, ?, ?, ?)",
                (
                    candidate.name,
                    candidate.email,
                    candidate.phone,
                    candidate.status,
                ),
            )
            return self.get_tenant(cursor.lastrowid)

    def get_tenant(self, id) -> Tenant:
        """Return the tenant with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "tenant id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM tenants WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"tenant {record_id} does not exist")
            return self._to_tenant(row)

    def list_tenants(self, status=None) -> List[Tenant]:
        """All tenants ordered by id, optionally filtered by status."""
        clauses, params = [], []
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", TENANT_STATUSES))
        sql = "SELECT * FROM tenants"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [self._to_tenant(r) for r in self._fetchall(sql, tuple(params))]

    def set_tenant_status(self, id, status) -> Tenant:
        """Set a tenant's status; return the updated tenant."""
        record_id = validate_id(id, "tenant id")
        new_status = validate_choice(status, "status", TENANT_STATUSES)
        with self._lock:
            self._ensure_open()
            self.get_tenant(record_id)
            self._execute_write(
                "UPDATE tenants SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_tenant(record_id)

    # -- leases ---------------------------------------------------------------

    def add_lease(
        self,
        unit_id,
        tenant_id,
        start_on,
        end_on,
        monthly_rent_cents,
        deposit_cents=0,
        rent_due_day=1,
        status="draft",
    ) -> Lease:
        """Insert a lease (no overlap rules here; see the service layer)."""
        candidate = Lease(
            id=0,
            unit_id=unit_id,
            tenant_id=tenant_id,
            start_on=start_on,
            end_on=end_on,
            monthly_rent_cents=monthly_rent_cents,
            deposit_cents=deposit_cents,
            rent_due_day=rent_due_day,
            status=status,
        )
        with self._lock:
            self._ensure_open()
            self._require_parent("units", candidate.unit_id, "unit")
            self._require_parent("tenants", candidate.tenant_id, "tenant")
            cursor = self._execute_write(
                "INSERT INTO leases"
                " (unit_id, tenant_id, start_on, end_on,"
                "  monthly_rent_cents, deposit_cents, rent_due_day, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.unit_id,
                    candidate.tenant_id,
                    candidate.start_on,
                    candidate.end_on,
                    candidate.monthly_rent_cents,
                    candidate.deposit_cents,
                    candidate.rent_due_day,
                    candidate.status,
                ),
            )
            return self.get_lease(cursor.lastrowid)

    def get_lease(self, id) -> Lease:
        """Return the lease with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "lease id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM leases WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"lease {record_id} does not exist")
            return self._to_lease(row)

    def list_leases(
        self, unit_id=None, tenant_id=None, status=None
    ) -> List[Lease]:
        """Leases ordered by id, optionally filtered."""
        clauses, params = [], []
        if unit_id is not None:
            clauses.append("unit_id = ?")
            params.append(validate_id(unit_id, "unit_id"))
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(validate_id(tenant_id, "tenant_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, "status", LEASE_STATUSES))
        sql = "SELECT * FROM leases"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [self._to_lease(r) for r in self._fetchall(sql, tuple(params))]

    def set_lease_status(self, id, status) -> Lease:
        """Set a lease's status; return the updated lease."""
        record_id = validate_id(id, "lease id")
        new_status = validate_choice(status, "status", LEASE_STATUSES)
        with self._lock:
            self._ensure_open()
            self.get_lease(record_id)
            self._execute_write(
                "UPDATE leases SET status = ? WHERE id = ?",
                (new_status, record_id),
            )
            return self.get_lease(record_id)

    # -- payments -------------------------------------------------------------

    def add_payment(
        self,
        lease_id,
        amount_cents,
        paid_on,
        period,
        method="bank",
        reference="",
    ) -> Payment:
        """Insert a payment against an existing lease."""
        candidate = Payment(
            id=0,
            lease_id=lease_id,
            amount_cents=amount_cents,
            paid_on=paid_on,
            period=period,
            method=method,
            reference=reference,
        )
        with self._lock:
            self._ensure_open()
            self._require_parent("leases", candidate.lease_id, "lease")
            cursor = self._execute_write(
                "INSERT INTO payments"
                " (lease_id, amount_cents, paid_on, period, method,"
                "  reference)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    candidate.lease_id,
                    candidate.amount_cents,
                    candidate.paid_on,
                    candidate.period,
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

    def list_payments(self, lease_id=None, period=None) -> List[Payment]:
        """Payments ordered by id, optionally filtered by lease/period."""
        clauses, params = [], []
        if lease_id is not None:
            clauses.append("lease_id = ?")
            params.append(validate_id(lease_id, "lease_id"))
        if period is not None:
            clauses.append("period = ?")
            params.append(validate_period(period, "period"))
        sql = "SELECT * FROM payments"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_payment(r) for r in self._fetchall(sql, tuple(params))
            ]

    # -- maintenance ------------------------------------------------------------

    def add_maintenance(
        self,
        unit_id,
        title,
        description="",
        priority="normal",
        reported_on=None,
        vendor="",
    ) -> MaintenanceRequest:
        """Insert a maintenance request (status ``open``).

        ``reported_on`` is required; it carries a ``None`` default only
        because the contract lists it after defaulted parameters, and
        omitting it raises :class:`ValidationError`.
        """
        if reported_on is None:
            raise ValidationError("reported_on is required")
        candidate = MaintenanceRequest(
            id=0,
            unit_id=unit_id,
            title=title,
            description=description,
            priority=priority,
            status="open",
            reported_on=reported_on,
            resolved_on="",
            cost_cents=0,
            vendor=vendor,
        )
        with self._lock:
            self._ensure_open()
            self._require_parent("units", candidate.unit_id, "unit")
            cursor = self._execute_write(
                "INSERT INTO maintenance_requests"
                " (unit_id, title, description, priority, status,"
                "  reported_on, resolved_on, cost_cents, vendor)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.unit_id,
                    candidate.title,
                    candidate.description,
                    candidate.priority,
                    candidate.status,
                    candidate.reported_on,
                    candidate.resolved_on,
                    candidate.cost_cents,
                    candidate.vendor,
                ),
            )
            return self.get_maintenance(cursor.lastrowid)

    def get_maintenance(self, id) -> MaintenanceRequest:
        """Return the maintenance request with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "maintenance request id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM maintenance_requests WHERE id = ?",
                (record_id,),
            )
            if row is None:
                raise NotFoundError(
                    f"maintenance request {record_id} does not exist"
                )
            return self._to_maintenance(row)

    def list_maintenance(
        self, unit_id=None, status=None
    ) -> List[MaintenanceRequest]:
        """Maintenance requests ordered by id, optionally filtered."""
        clauses, params = [], []
        if unit_id is not None:
            clauses.append("unit_id = ?")
            params.append(validate_id(unit_id, "unit_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, "status", MAINTENANCE_STATUSES)
            )
        sql = "SELECT * FROM maintenance_requests"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_maintenance(r)
                for r in self._fetchall(sql, tuple(params))
            ]

    def update_maintenance(
        self,
        id,
        status=None,
        resolved_on=None,
        cost_cents=None,
        vendor=None,
    ) -> MaintenanceRequest:
        """Update selected fields of a maintenance request.

        ``None`` means "leave unchanged" for every field; pass
        ``resolved_on=""`` or ``vendor=""`` to clear those fields.
        The merged record is re-validated as a whole (so
        ``resolved_on`` must not precede ``reported_on``) and the
        updated request is returned.  Transition rules (e.g. closed
        is terminal) belong to the service layer.
        """
        record_id = validate_id(id, "maintenance request id")
        with self._lock:
            self._ensure_open()
            current = self.get_maintenance(record_id)
            merged = MaintenanceRequest(
                id=current.id,
                unit_id=current.unit_id,
                title=current.title,
                description=current.description,
                priority=current.priority,
                status=current.status if status is None else status,
                reported_on=current.reported_on,
                resolved_on=(
                    current.resolved_on if resolved_on is None else resolved_on
                ),
                cost_cents=(
                    current.cost_cents if cost_cents is None else cost_cents
                ),
                vendor=current.vendor if vendor is None else vendor,
            )
            self._execute_write(
                "UPDATE maintenance_requests"
                " SET status = ?, resolved_on = ?, cost_cents = ?,"
                "     vendor = ?"
                " WHERE id = ?",
                (
                    merged.status,
                    merged.resolved_on,
                    merged.cost_cents,
                    merged.vendor,
                    record_id,
                ),
            )
            return self.get_maintenance(record_id)

    # -- expenses ---------------------------------------------------------------

    def add_expense(
        self,
        property_id,
        category,
        amount_cents,
        incurred_on,
        unit_id=None,
        vendor="",
        note="",
    ) -> Expense:
        """Insert an expense; ``unit_id`` may be None (property-level)."""
        candidate = Expense(
            id=0,
            property_id=property_id,
            unit_id=unit_id,
            category=category,
            amount_cents=amount_cents,
            incurred_on=incurred_on,
            vendor=vendor,
            note=note,
        )
        with self._lock:
            self._ensure_open()
            self._require_parent(
                "properties", candidate.property_id, "property"
            )
            if candidate.unit_id is not None:
                self._require_parent("units", candidate.unit_id, "unit")
            cursor = self._execute_write(
                "INSERT INTO expenses"
                " (property_id, unit_id, category, amount_cents,"
                "  incurred_on, vendor, note)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.property_id,
                    candidate.unit_id,
                    candidate.category,
                    candidate.amount_cents,
                    candidate.incurred_on,
                    candidate.vendor,
                    candidate.note,
                ),
            )
            return self.get_expense(cursor.lastrowid)

    def get_expense(self, id) -> Expense:
        """Return the expense with ``id`` or raise NotFoundError."""
        record_id = validate_id(id, "expense id")
        with self._lock:
            self._ensure_open()
            row = self._fetchone(
                "SELECT * FROM expenses WHERE id = ?", (record_id,)
            )
            if row is None:
                raise NotFoundError(f"expense {record_id} does not exist")
            return self._to_expense(row)

    def list_expenses(
        self, property_id=None, unit_id=None
    ) -> List[Expense]:
        """Expenses ordered by id, optionally filtered."""
        clauses, params = [], []
        if property_id is not None:
            clauses.append("property_id = ?")
            params.append(validate_id(property_id, "property_id"))
        if unit_id is not None:
            clauses.append("unit_id = ?")
            params.append(validate_id(unit_id, "unit_id"))
        sql = "SELECT * FROM expenses"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            self._ensure_open()
            return [
                self._to_expense(r) for r in self._fetchall(sql, tuple(params))
            ]

    # -- aggregates -------------------------------------------------------------

    def counts(self) -> dict:
        """Row counts per table, keyed by table name."""
        with self._lock:
            self._ensure_open()
            result = {}
            for table in _TABLES:
                row = self._fetchone(f"SELECT COUNT(*) AS n FROM {table}", ())
                result[table] = int(row["n"])
            return result
