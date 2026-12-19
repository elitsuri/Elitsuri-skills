"""SQLite persistence layer for FleetDesk Pro.

The Store owns all SQL. Every query is parameterized; dynamic SQL is
limited to fixed WHERE fragments chosen from a closed set. Foreign
keys are enforced, CHECK constraints mirror the domain rules as a
second line of defence, and multi-statement writes run inside explicit
transactions (``BEGIN IMMEDIATE``) so a failure never leaves partial
state behind.

A Store is safe to share between threads of one process (the local web
UI does this): a re-entrant lock serializes access. Nested
``transaction()`` blocks run under a SAVEPOINT, so an inner failure
rolls back only the inner block; only the outermost block commits.
SQLite lock contention (``OperationalError``) is mapped to a clean
:class:`~fleetdesk.errors.ConflictError`, foreign-key violations to
:class:`~fleetdesk.errors.NotFoundError`, and uniqueness violations
to :class:`~fleetdesk.errors.ConflictError` -- never a raw traceback.

Odometer monotonicity is enforced here, at the lowest layer: any
record carrying an odometer reading (assignment start/end, maintenance
record, fuel log) below the vehicle's current odometer raises
:class:`~fleetdesk.errors.StateError`; a higher reading advances the
vehicle's odometer inside the same transaction. Maintenance-plan
baselines (``last_done_km``) are exempt: a historical baseline below
the current odometer is exactly what due-date calculation needs. The
one other exception is
:meth:`Store.reconcile_odometer_for_import`, used only by CSV history
import to restore exported fuel/maintenance rows into a vehicle that
has no records of that kind yet; the importer restores the odometer
to at least its pre-import value afterwards.

An audit log records table, record id, and action for every insert
and update -- never field values. A new database file is pre-created
owner-only (0600) before SQLite opens it, so it is never briefly
world-readable under a permissive umask; an existing file (and WAL
sidecars present at open) is tightened to 0600 where the OS allows.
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
    EXPENSE_CATEGORIES,
    VEHICLE_STATUSES,
    Assignment,
    Driver,
    Expense,
    FuelLog,
    MaintenancePlan,
    MaintenanceRecord,
    Vehicle,
    normalize_plate,
    safe_repr,
    validate_date,
)
from .errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = ["Store"]

_DATE_GLOB = "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate TEXT NOT NULL UNIQUE CHECK (length(plate) BETWEEN 2 AND 20),
    make TEXT NOT NULL CHECK (length(make) BETWEEN 1 AND 120),
    model TEXT NOT NULL CHECK (length(model) BETWEEN 1 AND 120),
    year INTEGER NOT NULL CHECK (year BETWEEN 1950 AND 2100),
    fuel_type TEXT NOT NULL DEFAULT 'petrol'
        CHECK (fuel_type IN ('petrol', 'diesel', 'electric', 'hybrid',
                             'lpg', 'other')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'maintenance', 'retired')),
    odometer_km INTEGER NOT NULL DEFAULT 0
        CHECK (odometer_km BETWEEN 0 AND 10000000),
    purchase_date TEXT NOT NULL DEFAULT ''
        CHECK (purchase_date = '' OR purchase_date GLOB {_DATE_GLOB}),
    purchase_cents INTEGER NOT NULL DEFAULT 0
        CHECK (purchase_cents BETWEEN 0 AND 100000000),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    licence_number TEXT NOT NULL DEFAULT ''
        CHECK (length(licence_number) <= 32),
    licence_category TEXT NOT NULL DEFAULT ''
        CHECK (length(licence_category) <= 10),
    licence_expiry TEXT NOT NULL DEFAULT ''
        CHECK (licence_expiry = '' OR licence_expiry GLOB {_DATE_GLOB}),
    email TEXT NOT NULL DEFAULT '' CHECK (length(email) <= 254),
    phone TEXT NOT NULL DEFAULT '' CHECK (length(phone) <= 32),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    driver_id INTEGER NOT NULL REFERENCES drivers(id),
    start_date TEXT NOT NULL CHECK (start_date GLOB {_DATE_GLOB}),
    end_date TEXT NOT NULL DEFAULT ''
        CHECK (end_date = '' OR end_date GLOB {_DATE_GLOB}),
    odometer_start_km INTEGER NOT NULL DEFAULT 0
        CHECK (odometer_start_km BETWEEN 0 AND 10000000),
    odometer_end_km INTEGER
        CHECK (odometer_end_km IS NULL
               OR odometer_end_km BETWEEN 0 AND 10000000),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT '',
    CHECK (end_date = '' OR end_date >= start_date),
    CHECK (odometer_end_km IS NULL
           OR odometer_end_km >= odometer_start_km)
);

CREATE TABLE IF NOT EXISTS maintenance_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 60),
    interval_km INTEGER
        CHECK (interval_km IS NULL OR interval_km BETWEEN 1 AND 1000000),
    interval_days INTEGER
        CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 3650),
    last_done_date TEXT NOT NULL DEFAULT ''
        CHECK (last_done_date = '' OR last_done_date GLOB {_DATE_GLOB}),
    last_done_km INTEGER
        CHECK (last_done_km IS NULL OR last_done_km BETWEEN 0 AND 10000000),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT '',
    CHECK (interval_km IS NOT NULL OR interval_days IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS maintenance_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    plan_id INTEGER REFERENCES maintenance_plans(id),
    date TEXT NOT NULL CHECK (date GLOB {_DATE_GLOB}),
    odometer_km INTEGER NOT NULL CHECK (odometer_km BETWEEN 0 AND 10000000),
    kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 60),
    cost_cents INTEGER NOT NULL CHECK (cost_cents BETWEEN 0 AND 100000000),
    vendor TEXT NOT NULL DEFAULT '' CHECK (length(vendor) <= 120),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS fuel_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    driver_id INTEGER REFERENCES drivers(id),
    date TEXT NOT NULL CHECK (date GLOB {_DATE_GLOB}),
    odometer_km INTEGER NOT NULL CHECK (odometer_km BETWEEN 0 AND 10000000),
    volume_ml INTEGER NOT NULL CHECK (volume_ml BETWEEN 1 AND 1000000),
    cost_cents INTEGER NOT NULL CHECK (cost_cents BETWEEN 1 AND 100000000),
    full_tank INTEGER NOT NULL DEFAULT 0 CHECK (full_tank IN (0, 1)),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    date TEXT NOT NULL CHECK (date GLOB {_DATE_GLOB}),
    category TEXT NOT NULL
        CHECK (category IN ('insurance', 'tax', 'toll', 'parking',
                            'repair', 'tyres', 'cleaning', 'fine', 'other')),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND 100000000),
    vendor TEXT NOT NULL DEFAULT '' CHECK (length(vendor) <= 120),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    record_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('insert', 'update'))
);

CREATE INDEX IF NOT EXISTS idx_assignments_vehicle ON assignments(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_assignments_driver ON assignments(driver_id);
CREATE INDEX IF NOT EXISTS idx_plans_vehicle ON maintenance_plans(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_vehicle
    ON maintenance_records(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_plan ON maintenance_records(plan_id);
CREATE INDEX IF NOT EXISTS idx_fuel_vehicle ON fuel_logs(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_fuel_driver ON fuel_logs(driver_id);
CREATE INDEX IF NOT EXISTS idx_expenses_vehicle ON expenses(vehicle_id);
"""


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string (second precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_id(value: object, field: str = "id") -> int:
    """Validate a required record id argument (bool is not an int)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {safe_repr(value)}")
    if value <= 0 or value > 2**63 - 1:
        raise ValidationError(
            f"{field} must be a positive integer, got {safe_repr(value)}")
    return value


def _optional_id(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _require_id(value, field)


def _require_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {safe_repr(value)}")
    return value


def _require_choice(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {safe_repr(value)}"
        )
    return value


class Store:
    """SQLite-backed repository returning domain objects."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if isinstance(path, Path):
            path = str(path)
        if not isinstance(path, str) or not path:
            raise ValidationError(
                f"database path must be a non-empty string, got {safe_repr(path)}"
            )
        self.path = path
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        is_file = path != ":memory:"
        if is_file:
            # Pre-create owner-only so the file is never briefly
            # readable by others between SQLite creating it and a
            # later chmod; tighten an existing file before opening.
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                             0o600)
            except FileExistsError:
                if os.path.isfile(path):
                    try:
                        os.chmod(path, 0o600)
                    except OSError:
                        pass
            except OSError as exc:
                raise ValidationError(
                    f"cannot open database at {safe_repr(path)}: {exc}"
                ) from None
            else:
                os.close(fd)
        try:
            self._conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database at {safe_repr(path)}: {exc}"
            ) from None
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
            raise ValidationError(
                f"cannot initialize database at {safe_repr(path)}: {exc}"
            ) from None
        if is_file:
            # Fleet data is sensitive: the database (and its WAL
            # sidecars, if present) is owner-only, best-effort.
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
        """Map constraint failures: a dangling reference is NotFound, a
        uniqueness clash is Conflict, anything else (a CHECK the domain
        layer should have caught first) is a ValidationError."""
        message = str(exc).lower()
        if "foreign key" in message:
            return NotFoundError("a referenced record does not exist")
        if "unique" in message:
            return ConflictError("a record with the same unique value exists")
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

    def _audit(self, table_name: str, record_id: int, action: str) -> None:
        """Append an audit entry: table, record, action only."""
        self._execute(
            "INSERT INTO audit_log (table_name, record_id, action) "
            "VALUES (?, ?, ?)",
            (table_name, record_id, action),
        )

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
            savepoint = f"fleetdesk_sp_{depth}"
            if depth == 0:
                self._execute("BEGIN IMMEDIATE")
            else:
                self._execute(f"SAVEPOINT {savepoint}")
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
    def _vehicle(row: sqlite3.Row) -> Vehicle:
        return Vehicle(
            id=row["id"], plate=row["plate"], make=row["make"],
            model=row["model"], year=row["year"], fuel_type=row["fuel_type"],
            status=row["status"], odometer_km=row["odometer_km"],
            purchase_date=row["purchase_date"],
            purchase_cents=row["purchase_cents"], notes=row["notes"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _driver(row: sqlite3.Row) -> Driver:
        return Driver(
            id=row["id"], name=row["name"],
            licence_number=row["licence_number"],
            licence_category=row["licence_category"],
            licence_expiry=row["licence_expiry"], email=row["email"],
            phone=row["phone"], active=bool(row["active"]),
            notes=row["notes"], created_at=row["created_at"],
        )

    @staticmethod
    def _assignment(row: sqlite3.Row) -> Assignment:
        return Assignment(
            id=row["id"], vehicle_id=row["vehicle_id"],
            driver_id=row["driver_id"], start_date=row["start_date"],
            end_date=row["end_date"],
            odometer_start_km=row["odometer_start_km"],
            odometer_end_km=row["odometer_end_km"], notes=row["notes"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _plan(row: sqlite3.Row) -> MaintenancePlan:
        return MaintenancePlan(
            id=row["id"], vehicle_id=row["vehicle_id"], kind=row["kind"],
            interval_km=row["interval_km"], interval_days=row["interval_days"],
            last_done_date=row["last_done_date"],
            last_done_km=row["last_done_km"], active=bool(row["active"]),
            notes=row["notes"], created_at=row["created_at"],
        )

    @staticmethod
    def _maintenance(row: sqlite3.Row) -> MaintenanceRecord:
        return MaintenanceRecord(
            id=row["id"], vehicle_id=row["vehicle_id"], plan_id=row["plan_id"],
            date=row["date"], odometer_km=row["odometer_km"],
            kind=row["kind"], cost_cents=row["cost_cents"],
            vendor=row["vendor"], notes=row["notes"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _fuel(row: sqlite3.Row) -> FuelLog:
        return FuelLog(
            id=row["id"], vehicle_id=row["vehicle_id"],
            driver_id=row["driver_id"], date=row["date"],
            odometer_km=row["odometer_km"], volume_ml=row["volume_ml"],
            cost_cents=row["cost_cents"], full_tank=bool(row["full_tank"]),
            notes=row["notes"], created_at=row["created_at"],
        )

    @staticmethod
    def _expense(row: sqlite3.Row) -> Expense:
        return Expense(
            id=row["id"], vehicle_id=row["vehicle_id"], date=row["date"],
            category=row["category"], amount_cents=row["amount_cents"],
            vendor=row["vendor"], notes=row["notes"],
            created_at=row["created_at"],
        )

    def _get_one(self, table: str, record_id: object, label: str) -> sqlite3.Row:
        record_id = _require_id(record_id)
        row = self._fetchone(f"SELECT * FROM {table} WHERE id = ?", (record_id,))
        if row is None:
            raise NotFoundError(f"{label} {record_id} does not exist")
        return row

    def _advance_odometer_locked(self, vehicle: Vehicle, km: int) -> None:
        """Enforce monotonicity and advance; caller holds a transaction."""
        if km < vehicle.odometer_km:
            raise StateError(
                f"odometer reading {km} km is below the vehicle's current "
                f"odometer {vehicle.odometer_km} km"
            )
        if km > vehicle.odometer_km:
            self._execute(
                "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
                (km, vehicle.id),
            )
            self._audit("vehicles", vehicle.id, "update")  # type: ignore[arg-type]

    # -- vehicles ----------------------------------------------------------

    def add_vehicle(
        self,
        plate: str,
        make: str,
        model: str,
        year: int,
        fuel_type: str = "petrol",
        odometer_km: int = 0,
        purchase_date: str = "",
        purchase_cents: int = 0,
        notes: str = "",
    ) -> Vehicle:
        draft = Vehicle(
            id=None, plate=plate, make=make, model=model, year=year,
            fuel_type=fuel_type, odometer_km=odometer_km,
            purchase_date=purchase_date, purchase_cents=purchase_cents,
            notes=notes,
        )
        with self._lock, self.transaction():
            existing = self._fetchone(
                "SELECT id FROM vehicles WHERE plate = ?", (draft.plate,)
            )
            if existing is not None:
                raise ConflictError(
                    f"a vehicle with plate {draft.plate} already exists"
                )
            cursor = self._execute(
                "INSERT INTO vehicles (plate, make, model, year, fuel_type, "
                "status, odometer_km, purchase_date, purchase_cents, notes, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.plate, draft.make, draft.model, draft.year,
                    draft.fuel_type, draft.status, draft.odometer_km,
                    draft.purchase_date, draft.purchase_cents, draft.notes,
                    _now_iso(),
                ),
            )
            self._audit("vehicles", cursor.lastrowid, "insert")
            return self.get_vehicle(cursor.lastrowid)

    def get_vehicle(self, vehicle_id: int) -> Vehicle:
        with self._lock:
            return self._vehicle(self._get_one("vehicles", vehicle_id, "vehicle"))

    def get_vehicle_by_plate(self, plate: str) -> Vehicle:
        normalized = normalize_plate(plate)
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM vehicles WHERE plate = ?", (normalized,)
            )
            if row is None:
                raise NotFoundError(
                    f"vehicle with plate {normalized} does not exist"
                )
            return self._vehicle(row)

    def list_vehicles(self, status: str | None = None) -> list[Vehicle]:
        with self._lock:
            if status is None:
                rows = self._fetchall("SELECT * FROM vehicles ORDER BY id")
            else:
                _require_choice(status, "status", VEHICLE_STATUSES)
                rows = self._fetchall(
                    "SELECT * FROM vehicles WHERE status = ? ORDER BY id",
                    (status,),
                )
            return [self._vehicle(row) for row in rows]

    def set_vehicle_status(self, vehicle_id: int, status: str) -> Vehicle:
        _require_choice(status, "status", VEHICLE_STATUSES)
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(vehicle_id)
            self._execute(
                "UPDATE vehicles SET status = ? WHERE id = ?",
                (status, vehicle.id),
            )
            self._audit("vehicles", vehicle.id, "update")  # type: ignore[arg-type]
            return self.get_vehicle(vehicle.id)  # type: ignore[arg-type]

    def advance_odometer(self, vehicle_id: int, km: int) -> Vehicle:
        """Advance a vehicle's odometer; ``StateError`` if it would drop."""
        if isinstance(km, bool) or not isinstance(km, int):
            raise ValidationError(f"km must be an integer, got {safe_repr(km)}")
        if km < 0 or km > 10_000_000:
            raise ValidationError(
                f"km must be between 0 and 10000000, got {safe_repr(km)}"
            )
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(vehicle_id)
            self._advance_odometer_locked(vehicle, km)
            return self.get_vehicle(vehicle.id)  # type: ignore[arg-type]

    def reconcile_odometer_for_import(
        self, vehicle_id: int, km: int
    ) -> Vehicle:
        """Set a vehicle's odometer exactly, possibly lowering it.

        CSV history import only: restoring exported fuel/maintenance
        rows into a vehicle that has no records of that kind yet
        requires temporarily lowering the odometer (exported vehicles
        carry their final reading, history rows are below it) so the
        monotonicity rule can then advance it through the imported
        rows.  The importer restores the odometer to at least its
        pre-import value when done.  Never use this for live entry.
        """
        if isinstance(km, bool) or not isinstance(km, int):
            raise ValidationError(f"km must be an integer, got {safe_repr(km)}")
        if km < 0 or km > 10_000_000:
            raise ValidationError(
                f"km must be between 0 and 10000000, got {safe_repr(km)}"
            )
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(vehicle_id)
            if km != vehicle.odometer_km:
                self._execute(
                    "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
                    (km, vehicle.id),
                )
                self._audit("vehicles", vehicle.id, "update")  # type: ignore[arg-type]
            return self.get_vehicle(vehicle.id)  # type: ignore[arg-type]

    # -- drivers -----------------------------------------------------------

    def add_driver(
        self,
        name: str,
        licence_number: str = "",
        licence_category: str = "",
        licence_expiry: str = "",
        email: str = "",
        phone: str = "",
        notes: str = "",
    ) -> Driver:
        draft = Driver(
            id=None, name=name, licence_number=licence_number,
            licence_category=licence_category,
            licence_expiry=licence_expiry, email=email, phone=phone,
            notes=notes,
        )
        with self._lock, self.transaction():
            cursor = self._execute(
                "INSERT INTO drivers (name, licence_number, "
                "licence_category, licence_expiry, email, phone, active, "
                "notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.name, draft.licence_number, draft.licence_category,
                    draft.licence_expiry, draft.email, draft.phone,
                    int(draft.active), draft.notes, _now_iso(),
                ),
            )
            self._audit("drivers", cursor.lastrowid, "insert")
            return self.get_driver(cursor.lastrowid)

    def get_driver(self, driver_id: int) -> Driver:
        with self._lock:
            return self._driver(self._get_one("drivers", driver_id, "driver"))

    def list_drivers(self, active_only: bool = False) -> list[Driver]:
        _require_bool(active_only, "active_only")
        with self._lock:
            if active_only:
                rows = self._fetchall(
                    "SELECT * FROM drivers WHERE active = 1 ORDER BY id"
                )
            else:
                rows = self._fetchall("SELECT * FROM drivers ORDER BY id")
            return [self._driver(row) for row in rows]

    def set_driver_active(self, driver_id: int, active: bool) -> Driver:
        _require_bool(active, "active")
        with self._lock, self.transaction():
            driver = self.get_driver(driver_id)
            self._execute(
                "UPDATE drivers SET active = ? WHERE id = ?",
                (int(active), driver.id),
            )
            self._audit("drivers", driver.id, "update")  # type: ignore[arg-type]
            return self.get_driver(driver.id)  # type: ignore[arg-type]

    # -- assignments -------------------------------------------------------

    def add_assignment(
        self,
        vehicle_id: int,
        driver_id: int,
        start_date: str,
        end_date: str = "",
        odometer_start_km: int = 0,
        notes: str = "",
    ) -> Assignment:
        draft = Assignment(
            id=None, vehicle_id=vehicle_id, driver_id=driver_id,
            start_date=start_date, end_date=end_date,
            odometer_start_km=odometer_start_km, notes=notes,
        )
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(draft.vehicle_id)
            self.get_driver(draft.driver_id)  # NotFound if missing
            if draft.odometer_start_km < vehicle.odometer_km:
                raise StateError(
                    f"odometer_start_km {draft.odometer_start_km} is below "
                    f"the vehicle's current odometer "
                    f"{vehicle.odometer_km} km"
                )
            cursor = self._execute(
                "INSERT INTO assignments (vehicle_id, driver_id, "
                "start_date, end_date, odometer_start_km, "
                "odometer_end_km, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.vehicle_id, draft.driver_id, draft.start_date,
                    draft.end_date, draft.odometer_start_km,
                    draft.odometer_end_km, draft.notes, _now_iso(),
                ),
            )
            self._audit("assignments", cursor.lastrowid, "insert")
            self._advance_odometer_locked(vehicle, draft.odometer_start_km)
            return self.get_assignment(cursor.lastrowid)

    def get_assignment(self, assignment_id: int) -> Assignment:
        with self._lock:
            return self._assignment(
                self._get_one("assignments", assignment_id, "assignment")
            )

    def list_assignments(
        self,
        vehicle_id: int | None = None,
        driver_id: int | None = None,
    ) -> list[Assignment]:
        vehicle_id = _optional_id(vehicle_id, "vehicle_id")
        driver_id = _optional_id(driver_id, "driver_id")
        clauses: list[str] = []
        params: list[int] = []
        if vehicle_id is not None:
            clauses.append("vehicle_id = ?")
            params.append(vehicle_id)
        if driver_id is not None:
            clauses.append("driver_id = ?")
            params.append(driver_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM assignments{where} ORDER BY start_date, id",
                tuple(params),
            )
            return [self._assignment(row) for row in rows]

    def close_assignment(
        self, assignment_id: int, end_date: str, odometer_end_km: int
    ) -> Assignment:
        validate_date(end_date)
        with self._lock, self.transaction():
            current = self.get_assignment(assignment_id)
            if current.end_date:
                raise StateError(
                    f"assignment {current.id} is already closed"
                )
            # Constructing the closed object re-validates the end date
            # and odometer against the start values.
            closed = Assignment(
                id=current.id, vehicle_id=current.vehicle_id,
                driver_id=current.driver_id, start_date=current.start_date,
                end_date=end_date,
                odometer_start_km=current.odometer_start_km,
                odometer_end_km=odometer_end_km, notes=current.notes,
                created_at=current.created_at,
            )
            vehicle = self.get_vehicle(closed.vehicle_id)
            if closed.odometer_end_km < vehicle.odometer_km:  # type: ignore[operator]
                raise StateError(
                    f"odometer_end_km {closed.odometer_end_km} is below "
                    f"the vehicle's current odometer "
                    f"{vehicle.odometer_km} km"
                )
            self._execute(
                "UPDATE assignments SET end_date = ?, "
                "odometer_end_km = ? WHERE id = ?",
                (closed.end_date, closed.odometer_end_km, closed.id),
            )
            self._audit("assignments", closed.id, "update")  # type: ignore[arg-type]
            self._advance_odometer_locked(vehicle, closed.odometer_end_km)  # type: ignore[arg-type]
            return self.get_assignment(closed.id)  # type: ignore[arg-type]

    # -- maintenance plans -------------------------------------------------

    def add_plan(
        self,
        vehicle_id: int,
        kind: str,
        interval_km: int | None = None,
        interval_days: int | None = None,
        last_done_date: str = "",
        last_done_km: int | None = None,
        notes: str = "",
    ) -> MaintenancePlan:
        draft = MaintenancePlan(
            id=None, vehicle_id=vehicle_id, kind=kind,
            interval_km=interval_km, interval_days=interval_days,
            last_done_date=last_done_date, last_done_km=last_done_km,
            notes=notes,
        )
        with self._lock, self.transaction():
            self.get_vehicle(draft.vehicle_id)  # NotFound if missing
            cursor = self._execute(
                "INSERT INTO maintenance_plans (vehicle_id, kind, "
                "interval_km, interval_days, last_done_date, "
                "last_done_km, active, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.vehicle_id, draft.kind, draft.interval_km,
                    draft.interval_days, draft.last_done_date,
                    draft.last_done_km, int(draft.active), draft.notes,
                    _now_iso(),
                ),
            )
            self._audit("maintenance_plans", cursor.lastrowid, "insert")
            return self.get_plan(cursor.lastrowid)

    def get_plan(self, plan_id: int) -> MaintenancePlan:
        with self._lock:
            return self._plan(
                self._get_one("maintenance_plans", plan_id, "maintenance plan")
            )

    def list_plans(
        self,
        vehicle_id: int | None = None,
        active_only: bool = False,
    ) -> list[MaintenancePlan]:
        vehicle_id = _optional_id(vehicle_id, "vehicle_id")
        _require_bool(active_only, "active_only")
        clauses: list[str] = []
        params: list[int] = []
        if vehicle_id is not None:
            clauses.append("vehicle_id = ?")
            params.append(vehicle_id)
        if active_only:
            clauses.append("active = 1")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM maintenance_plans{where} ORDER BY id",
                tuple(params),
            )
            return [self._plan(row) for row in rows]

    def set_plan_active(self, plan_id: int, active: bool) -> MaintenancePlan:
        _require_bool(active, "active")
        with self._lock, self.transaction():
            plan = self.get_plan(plan_id)
            self._execute(
                "UPDATE maintenance_plans SET active = ? WHERE id = ?",
                (int(active), plan.id),
            )
            self._audit("maintenance_plans", plan.id, "update")  # type: ignore[arg-type]
            return self.get_plan(plan.id)  # type: ignore[arg-type]

    def update_plan_done(
        self, plan_id: int, date: str, km: int
    ) -> MaintenancePlan:
        """Set a plan's last-done baseline (date and odometer).

        A plain setter: historical baselines below the vehicle's
        current odometer are legitimate, so no monotonicity check
        against the vehicle is applied here. Callers that must never
        move a baseline backwards compare before calling.
        """
        validate_date(date)
        if isinstance(km, bool) or not isinstance(km, int):
            raise ValidationError(f"km must be an integer, got {safe_repr(km)}")
        if km < 0 or km > 10_000_000:
            raise ValidationError(f"km must be between 0 and 10000000, got {safe_repr(km)}")
        with self._lock, self.transaction():
            plan = self.get_plan(plan_id)
            self._execute(
                "UPDATE maintenance_plans SET last_done_date = ?, "
                "last_done_km = ? WHERE id = ?",
                (date, km, plan.id),
            )
            self._audit("maintenance_plans", plan.id, "update")  # type: ignore[arg-type]
            return self.get_plan(plan.id)  # type: ignore[arg-type]

    # -- maintenance records -----------------------------------------------

    def add_maintenance(
        self,
        vehicle_id: int,
        plan_id: int | None,
        date: str,
        odometer_km: int,
        kind: str,
        cost_cents: int,
        vendor: str = "",
        notes: str = "",
    ) -> MaintenanceRecord:
        draft = MaintenanceRecord(
            id=None, vehicle_id=vehicle_id, plan_id=plan_id, date=date,
            odometer_km=odometer_km, kind=kind, cost_cents=cost_cents,
            vendor=vendor, notes=notes,
        )
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(draft.vehicle_id)
            if draft.plan_id is not None:
                self.get_plan(draft.plan_id)  # NotFound if missing
            if draft.odometer_km < vehicle.odometer_km:
                raise StateError(
                    f"odometer_km {draft.odometer_km} is below the "
                    f"vehicle's current odometer {vehicle.odometer_km} km"
                )
            cursor = self._execute(
                "INSERT INTO maintenance_records (vehicle_id, plan_id, "
                "date, odometer_km, kind, cost_cents, vendor, notes, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.vehicle_id, draft.plan_id, draft.date,
                    draft.odometer_km, draft.kind, draft.cost_cents,
                    draft.vendor, draft.notes, _now_iso(),
                ),
            )
            self._audit("maintenance_records", cursor.lastrowid, "insert")
            self._advance_odometer_locked(vehicle, draft.odometer_km)
            row = self._get_one(
                "maintenance_records", cursor.lastrowid, "maintenance record"
            )
            return self._maintenance(row)

    def list_maintenance(
        self, vehicle_id: int | None = None
    ) -> list[MaintenanceRecord]:
        vehicle_id = _optional_id(vehicle_id, "vehicle_id")
        with self._lock:
            if vehicle_id is None:
                rows = self._fetchall(
                    "SELECT * FROM maintenance_records ORDER BY date, id"
                )
            else:
                rows = self._fetchall(
                    "SELECT * FROM maintenance_records "
                    "WHERE vehicle_id = ? ORDER BY date, id",
                    (vehicle_id,),
                )
            return [self._maintenance(row) for row in rows]

    # -- fuel logs ---------------------------------------------------------

    def add_fuel(
        self,
        vehicle_id: int,
        driver_id: int | None,
        date: str,
        odometer_km: int,
        volume_ml: int,
        cost_cents: int,
        full_tank: bool = False,
        notes: str = "",
    ) -> FuelLog:
        draft = FuelLog(
            id=None, vehicle_id=vehicle_id, driver_id=driver_id, date=date,
            odometer_km=odometer_km, volume_ml=volume_ml,
            cost_cents=cost_cents, full_tank=full_tank, notes=notes,
        )
        with self._lock, self.transaction():
            vehicle = self.get_vehicle(draft.vehicle_id)
            if draft.driver_id is not None:
                self.get_driver(draft.driver_id)  # NotFound if missing
            if draft.odometer_km < vehicle.odometer_km:
                raise StateError(
                    f"odometer_km {draft.odometer_km} is below the "
                    f"vehicle's current odometer {vehicle.odometer_km} km"
                )
            cursor = self._execute(
                "INSERT INTO fuel_logs (vehicle_id, driver_id, date, "
                "odometer_km, volume_ml, cost_cents, full_tank, notes, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.vehicle_id, draft.driver_id, draft.date,
                    draft.odometer_km, draft.volume_ml, draft.cost_cents,
                    int(draft.full_tank), draft.notes, _now_iso(),
                ),
            )
            self._audit("fuel_logs", cursor.lastrowid, "insert")
            self._advance_odometer_locked(vehicle, draft.odometer_km)
            row = self._get_one("fuel_logs", cursor.lastrowid, "fuel log")
            return self._fuel(row)

    def list_fuel(
        self,
        vehicle_id: int | None = None,
        driver_id: int | None = None,
    ) -> list[FuelLog]:
        vehicle_id = _optional_id(vehicle_id, "vehicle_id")
        driver_id = _optional_id(driver_id, "driver_id")
        clauses: list[str] = []
        params: list[int] = []
        if vehicle_id is not None:
            clauses.append("vehicle_id = ?")
            params.append(vehicle_id)
        if driver_id is not None:
            clauses.append("driver_id = ?")
            params.append(driver_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM fuel_logs{where} ORDER BY date, id",
                tuple(params),
            )
            return [self._fuel(row) for row in rows]

    # -- expenses ----------------------------------------------------------

    def add_expense(
        self,
        vehicle_id: int,
        date: str,
        category: str,
        amount_cents: int,
        vendor: str = "",
        notes: str = "",
    ) -> Expense:
        draft = Expense(
            id=None, vehicle_id=vehicle_id, date=date, category=category,
            amount_cents=amount_cents, vendor=vendor, notes=notes,
        )
        with self._lock, self.transaction():
            self.get_vehicle(draft.vehicle_id)  # NotFound if missing
            cursor = self._execute(
                "INSERT INTO expenses (vehicle_id, date, category, "
                "amount_cents, vendor, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.vehicle_id, draft.date, draft.category,
                    draft.amount_cents, draft.vendor, draft.notes,
                    _now_iso(),
                ),
            )
            self._audit("expenses", cursor.lastrowid, "insert")
            row = self._get_one("expenses", cursor.lastrowid, "expense")
            return self._expense(row)

    def list_expenses(
        self,
        vehicle_id: int | None = None,
        category: str | None = None,
    ) -> list[Expense]:
        vehicle_id = _optional_id(vehicle_id, "vehicle_id")
        clauses: list[str] = []
        params: list[object] = []
        if vehicle_id is not None:
            clauses.append("vehicle_id = ?")
            params.append(vehicle_id)
        if category is not None:
            _require_choice(category, "category", EXPENSE_CATEGORIES)
            clauses.append("category = ?")
            params.append(category)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._fetchall(
                f"SELECT * FROM expenses{where} ORDER BY date, id",
                tuple(params),
            )
            return [self._expense(row) for row in rows]

    # -- counts ------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        """Headline counts for dashboards."""
        with self._lock:
            row = self._fetchone(
                "SELECT "
                "(SELECT COUNT(*) FROM vehicles) AS vehicles, "
                "(SELECT COUNT(*) FROM vehicles WHERE status = 'active') "
                "AS vehicles_active, "
                "(SELECT COUNT(*) FROM drivers) AS drivers, "
                "(SELECT COUNT(*) FROM drivers WHERE active = 1) "
                "AS drivers_active, "
                "(SELECT COUNT(*) FROM assignments WHERE end_date = '') "
                "AS assignments_open, "
                "(SELECT COUNT(*) FROM maintenance_plans WHERE active = 1) "
                "AS plans_active"
            )
            assert row is not None
            return {
                "vehicles": int(row["vehicles"]),
                "vehicles_active": int(row["vehicles_active"]),
                "drivers": int(row["drivers"]),
                "drivers_active": int(row["drivers_active"]),
                "assignments_open": int(row["assignments_open"]),
                "plans_active": int(row["plans_active"]),
            }
