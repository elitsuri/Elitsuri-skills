"""SQLite persistence layer for ShiftDesk Pro.

The Store owns all SQL. Every query is parameterized; dynamic SQL is
limited to fixed WHERE fragments and placeholder counts. Skills are
stored as JSON text. Foreign keys are enforced, and multi-statement
writes run inside explicit transactions (``BEGIN IMMEDIATE``) so a
failure never leaves partial state behind.

A Store is safe to share between threads of one process (the local web
UI does this): a re-entrant lock serializes access.  Nested
``transaction()`` blocks run under a SAVEPOINT, so an inner failure rolls
back only the inner block; only the outermost block commits.  SQLite
lock contention (``OperationalError``) is mapped to a clean
:class:`~shiftdesk.errors.ConflictError`, never a raw traceback.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Iterator, Sequence

from .domain import (
    ASSIGNMENT_STATUSES,
    MAX_ID,
    SHIFT_STATUSES,
    SWAP_STATUSES,
    TIME_OFF_STATUSES,
    Assignment,
    Availability,
    Employee,
    Shift,
    ShiftTemplate,
    SwapRequest,
    TimeOff,
    parse_date,
    validate_status,
    week_start_of,
)
from .errors import ConflictError, NotFoundError, ValidationError

__all__ = ["Store"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    skills TEXT NOT NULL DEFAULT '[]',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0
        CHECK (hourly_rate_cents BETWEEN 0 AND 1000000),
    max_weekly_minutes INTEGER NOT NULL DEFAULT 2400
        CHECK (max_weekly_minutes BETWEEN 0 AND 10080),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS availability (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1440),
    end_min INTEGER NOT NULL CHECK (end_min BETWEEN 0 AND 1440),
    CHECK (end_min > start_min),
    PRIMARY KEY (employee_id, weekday, start_min, end_min)
);

CREATE TABLE IF NOT EXISTS time_off (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    CHECK (end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS shift_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1440),
    end_min INTEGER NOT NULL CHECK (end_min BETWEEN 0 AND 1440),
    headcount INTEGER NOT NULL DEFAULT 1 CHECK (headcount BETWEEN 1 AND 100),
    required_skill TEXT,
    CHECK (end_min > start_min)
);

CREATE TABLE IF NOT EXISTS shifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    template_id INTEGER REFERENCES shift_templates(id) ON DELETE SET NULL,
    role TEXT NOT NULL,
    start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1440),
    end_min INTEGER NOT NULL CHECK (end_min BETWEEN 0 AND 1440),
    headcount INTEGER NOT NULL DEFAULT 1 CHECK (headcount BETWEEN 1 AND 100),
    required_skill TEXT,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'published', 'cancelled')),
    CHECK (end_min > start_min)
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shift_id INTEGER NOT NULL REFERENCES shifts(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'assigned'
        CHECK (status IN ('assigned', 'confirmed', 'declined')),
    UNIQUE (shift_id, employee_id)
);

CREATE TABLE IF NOT EXISTS swap_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    from_employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    to_employee_id INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled'))
);

CREATE INDEX IF NOT EXISTS idx_availability_employee ON availability(employee_id);
CREATE INDEX IF NOT EXISTS idx_time_off_employee ON time_off(employee_id);
CREATE INDEX IF NOT EXISTS idx_shifts_date ON shifts(date);
CREATE INDEX IF NOT EXISTS idx_shifts_template_date ON shifts(template_id, date);
CREATE INDEX IF NOT EXISTS idx_assignments_shift ON assignments(shift_id);
CREATE INDEX IF NOT EXISTS idx_assignments_employee ON assignments(employee_id);
CREATE INDEX IF NOT EXISTS idx_swaps_status ON swap_requests(status);
"""


class Store:
    """SQLite-backed repository returning domain objects."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._tx_depth = 0
        is_file = self.db_path != ":memory:"
        existed = is_file and os.path.exists(self.db_path)
        self._conn = sqlite3.connect(
            self.db_path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if is_file:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        self.init_schema()
        if is_file and not existed:
            # The roster is sensitive: a freshly created database (and
            # its WAL sidecars, if present) is owner-only, best-effort.
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.chmod(self.db_path + suffix, 0o600)
                except OSError:
                    pass

    # -- lifecycle ---------------------------------------------------------

    def init_schema(self) -> None:
        """Create tables and indexes if missing. Safe to call repeatedly."""
        with self._lock:
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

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

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the block in one ``BEGIN IMMEDIATE`` transaction.

        Nested blocks run under a SAVEPOINT: an exception rolls back to
        that savepoint (undoing only the inner block) and re-raises, so
        the outer block may recover and still commit its own work.  Only
        the outermost block commits.  ``_tx_depth`` is always reset, even
        if COMMIT itself fails, so the store never wedges.
        """
        with self._lock:
            if self._tx_depth > 0:
                savepoint = f"sd_sp_{self._tx_depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                self._tx_depth += 1
                try:
                    yield
                except BaseException:
                    self._tx_depth -= 1
                    try:
                        self._conn.execute(
                            f"ROLLBACK TO SAVEPOINT {savepoint}")
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                    except sqlite3.Error:
                        pass
                    raise
                self._tx_depth -= 1
                self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                return
            try:
                self._conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise self._map_operational(exc) from exc
            self._tx_depth = 1
            try:
                yield
            except sqlite3.OperationalError as exc:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise self._map_operational(exc) from exc
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._tx_depth = 0
            try:
                self._conn.execute("COMMIT")
            except sqlite3.OperationalError as exc:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise self._map_operational(exc) from exc

    # -- row mapping -------------------------------------------------------

    @staticmethod
    def _employee(row: sqlite3.Row) -> Employee:
        return Employee(
            id=row["id"],
            name=row["name"],
            role=row["role"],
            skills=tuple(json.loads(row["skills"])),
            hourly_rate_cents=row["hourly_rate_cents"],
            max_weekly_minutes=row["max_weekly_minutes"],
            active=bool(row["active"]),
        )

    @staticmethod
    def _availability(row: sqlite3.Row) -> Availability:
        return Availability(
            employee_id=row["employee_id"],
            weekday=row["weekday"],
            start_min=row["start_min"],
            end_min=row["end_min"],
        )

    @staticmethod
    def _time_off(row: sqlite3.Row) -> TimeOff:
        return TimeOff(
            id=row["id"],
            employee_id=row["employee_id"],
            start_date=row["start_date"],
            end_date=row["end_date"],
            reason=row["reason"],
            status=row["status"],
        )

    @staticmethod
    def _template(row: sqlite3.Row) -> ShiftTemplate:
        return ShiftTemplate(
            id=row["id"],
            name=row["name"],
            role=row["role"],
            weekday=row["weekday"],
            start_min=row["start_min"],
            end_min=row["end_min"],
            headcount=row["headcount"],
            required_skill=row["required_skill"],
        )

    @staticmethod
    def _shift(row: sqlite3.Row, prefix: str = "") -> Shift:
        return Shift(
            id=row[prefix + "id"],
            date=row[prefix + "date"],
            template_id=row[prefix + "template_id"],
            role=row[prefix + "role"],
            start_min=row[prefix + "start_min"],
            end_min=row[prefix + "end_min"],
            headcount=row[prefix + "headcount"],
            required_skill=row[prefix + "required_skill"],
            status=row[prefix + "status"],
        )

    @staticmethod
    def _assignment(row: sqlite3.Row, prefix: str = "") -> Assignment:
        return Assignment(
            id=row[prefix + "id"],
            shift_id=row[prefix + "shift_id"],
            employee_id=row[prefix + "employee_id"],
            status=row[prefix + "status"],
        )

    @staticmethod
    def _swap(row: sqlite3.Row) -> SwapRequest:
        return SwapRequest(
            id=row["id"],
            assignment_id=row["assignment_id"],
            from_employee_id=row["from_employee_id"],
            to_employee_id=row["to_employee_id"],
            status=row["status"],
        )

    # -- existence helpers -------------------------------------------------

    @staticmethod
    def _check_id(row_id: object, label: str = "id") -> int:
        """Bound an id to SQLite's int64 range before binding it.

        A huge id (e.g. from a form field) would otherwise raise a raw
        ``OverflowError`` from the sqlite3 binder instead of a clean
        domain error.
        """
        if (isinstance(row_id, bool) or not isinstance(row_id, int)
                or row_id <= 0 or row_id > MAX_ID):
            raise ValidationError(
                f"{label} must be a positive integer no larger than "
                f"{MAX_ID}, got {row_id!r}"
            )
        return row_id

    def _exists(self, table: str, row_id: int) -> bool:
        # `table` is always an internal literal, never caller input.
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE id = ?", (row_id,)
        ).fetchone()
        return row is not None

    def _require(self, table: str, row_id: int, label: str) -> None:
        self._check_id(row_id, f"{label} id")
        if not self._exists(table, row_id):
            raise NotFoundError(f"{label} {row_id} not found")

    # -- employees ---------------------------------------------------------

    def add_employee(self, emp: Employee | None = None, **kwargs) -> Employee:
        """Insert an employee (object or keyword fields); return it with id."""
        if emp is None:
            emp = Employee(id=None, **kwargs)
        elif kwargs:
            raise ValidationError("pass either an Employee or keyword fields, not both")
        if not isinstance(emp, Employee):
            raise ValidationError(f"expected Employee, got {type(emp).__name__}")
        with self.transaction():
            cur = self._conn.execute(
                "INSERT INTO employees"
                " (name, role, skills, hourly_rate_cents, max_weekly_minutes, active)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    emp.name,
                    emp.role,
                    json.dumps(list(emp.skills)),
                    emp.hourly_rate_cents,
                    emp.max_weekly_minutes,
                    int(emp.active),
                ),
            )
            return self.get_employee(cur.lastrowid)

    def get_employee(self, employee_id: int) -> Employee:
        self._check_id(employee_id, "employee id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM employees WHERE id = ?", (employee_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"employee {employee_id} not found")
        return self._employee(row)

    def list_employees(self, active_only: bool = False) -> list[Employee]:
        sql = "SELECT * FROM employees"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [self._employee(r) for r in rows]

    def update_employee(self, emp: Employee) -> Employee:
        if emp.id is None:
            raise ValidationError("update_employee requires an employee id")
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE employees SET name = ?, role = ?, skills = ?,"
                " hourly_rate_cents = ?, max_weekly_minutes = ?, active = ?"
                " WHERE id = ?",
                (
                    emp.name,
                    emp.role,
                    json.dumps(list(emp.skills)),
                    emp.hourly_rate_cents,
                    emp.max_weekly_minutes,
                    int(emp.active),
                    emp.id,
                ),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"employee {emp.id} not found")
            return self.get_employee(emp.id)

    def set_employee_active(self, employee_id: int, active: bool) -> Employee:
        self._check_id(employee_id, "employee id")
        if not isinstance(active, bool):
            raise ValidationError(f"active must be a boolean, got {active!r}")
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE employees SET active = ? WHERE id = ?",
                (int(active), employee_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"employee {employee_id} not found")
            return self.get_employee(employee_id)

    # -- availability ------------------------------------------------------

    def set_availability(
        self, employee_id: int, windows: Sequence[Availability]
    ) -> list[Availability]:
        """Replace an employee's whole availability set atomically."""
        self._check_id(employee_id, "employee id")
        windows = list(windows)
        for window in windows:
            if not isinstance(window, Availability):
                raise ValidationError(
                    f"expected Availability, got {type(window).__name__}"
                )
            if window.employee_id != employee_id:
                raise ValidationError(
                    f"availability employee_id {window.employee_id} does not "
                    f"match {employee_id}"
                )
        with self.transaction():
            self._require("employees", employee_id, "employee")
            self._conn.execute(
                "DELETE FROM availability WHERE employee_id = ?", (employee_id,)
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO availability"
                " (employee_id, weekday, start_min, end_min) VALUES (?, ?, ?, ?)",
                [
                    (w.employee_id, w.weekday, w.start_min, w.end_min)
                    for w in windows
                ],
            )
            return self.list_availability(employee_id)

    def list_availability(
        self, employee_id: int | None = None
    ) -> list[Availability]:
        if employee_id is not None:
            self._check_id(employee_id, "employee id")
        sql = "SELECT * FROM availability"
        params: tuple = ()
        if employee_id is not None:
            sql += " WHERE employee_id = ?"
            params = (employee_id,)
        sql += " ORDER BY employee_id, weekday, start_min, end_min"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._availability(r) for r in rows]

    # -- time off ----------------------------------------------------------

    def add_time_off(self, entry: TimeOff | None = None, **kwargs) -> TimeOff:
        """Insert a time-off request (object or keyword fields)."""
        if entry is None:
            entry = TimeOff(id=None, **kwargs)
        elif kwargs:
            raise ValidationError("pass either a TimeOff or keyword fields, not both")
        if not isinstance(entry, TimeOff):
            raise ValidationError(f"expected TimeOff, got {type(entry).__name__}")
        with self.transaction():
            self._require("employees", entry.employee_id, "employee")
            cur = self._conn.execute(
                "INSERT INTO time_off"
                " (employee_id, start_date, end_date, reason, status)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    entry.employee_id,
                    entry.start_date,
                    entry.end_date,
                    entry.reason,
                    entry.status,
                ),
            )
            return self.get_time_off(cur.lastrowid)

    def get_time_off(self, time_off_id: int) -> TimeOff:
        self._check_id(time_off_id, "time_off id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM time_off WHERE id = ?", (time_off_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"time_off {time_off_id} not found")
        return self._time_off(row)

    def list_time_off(
        self, employee_id: int | None = None, status: str | None = None
    ) -> list[TimeOff]:
        if employee_id is not None:
            self._check_id(employee_id, "employee id")
        clauses, params = [], []
        if employee_id is not None:
            clauses.append("employee_id = ?")
            params.append(employee_id)
        if status is not None:
            validate_status(status, TIME_OFF_STATUSES)
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM time_off"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY start_date, id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._time_off(r) for r in rows]

    def set_time_off_status(self, time_off_id: int, status: str) -> TimeOff:
        self._check_id(time_off_id, "time_off id")
        validate_status(status, TIME_OFF_STATUSES)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE time_off SET status = ? WHERE id = ?",
                (status, time_off_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"time_off {time_off_id} not found")
            return self.get_time_off(time_off_id)

    # -- shift templates ---------------------------------------------------

    def add_template(
        self, template: ShiftTemplate | None = None, **kwargs
    ) -> ShiftTemplate:
        if template is None:
            template = ShiftTemplate(id=None, **kwargs)
        elif kwargs:
            raise ValidationError(
                "pass either a ShiftTemplate or keyword fields, not both"
            )
        if not isinstance(template, ShiftTemplate):
            raise ValidationError(
                f"expected ShiftTemplate, got {type(template).__name__}"
            )
        with self.transaction():
            cur = self._conn.execute(
                "INSERT INTO shift_templates"
                " (name, role, weekday, start_min, end_min, headcount, required_skill)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    template.name,
                    template.role,
                    template.weekday,
                    template.start_min,
                    template.end_min,
                    template.headcount,
                    template.required_skill,
                ),
            )
            return self.get_template(cur.lastrowid)

    def get_template(self, template_id: int) -> ShiftTemplate:
        self._check_id(template_id, "shift_template id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM shift_templates WHERE id = ?", (template_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"shift_template {template_id} not found")
        return self._template(row)

    def list_templates(self) -> list[ShiftTemplate]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM shift_templates ORDER BY weekday, start_min, id"
            ).fetchall()
        return [self._template(r) for r in rows]

    # -- shifts ------------------------------------------------------------

    def add_shift(self, shift: Shift | None = None, **kwargs) -> Shift:
        if shift is None:
            shift = Shift(id=None, **kwargs)
        elif kwargs:
            raise ValidationError("pass either a Shift or keyword fields, not both")
        if not isinstance(shift, Shift):
            raise ValidationError(f"expected Shift, got {type(shift).__name__}")
        with self.transaction():
            if shift.template_id is not None:
                self._require("shift_templates", shift.template_id, "shift_template")
            cur = self._conn.execute(
                "INSERT INTO shifts"
                " (date, template_id, role, start_min, end_min, headcount,"
                "  required_skill, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    shift.date,
                    shift.template_id,
                    shift.role,
                    shift.start_min,
                    shift.end_min,
                    shift.headcount,
                    shift.required_skill,
                    shift.status,
                ),
            )
            return self.get_shift(cur.lastrowid)

    def get_shift(self, shift_id: int) -> Shift:
        self._check_id(shift_id, "shift id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM shifts WHERE id = ?", (shift_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"shift {shift_id} not found")
        return self._shift(row)

    def list_shifts(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        status: str | None = None,
    ) -> list[Shift]:
        clauses, params = [], []
        if date_from is not None:
            clauses.append("date >= ?")
            params.append(parse_date(date_from, "date_from").isoformat())
        if date_to is not None:
            clauses.append("date <= ?")
            params.append(parse_date(date_to, "date_to").isoformat())
        if status is not None:
            validate_status(status, SHIFT_STATUSES)
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM shifts"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY date, start_min, id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._shift(r) for r in rows]

    def set_shift_status(self, shift_id: int, status: str) -> Shift:
        self._check_id(shift_id, "shift id")
        validate_status(status, SHIFT_STATUSES)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE shifts SET status = ? WHERE id = ?", (status, shift_id)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"shift {shift_id} not found")
            return self.get_shift(shift_id)

    def find_shift_by_template_date(
        self, template_id: int, date: str
    ) -> Shift | None:
        """Return the shift generated from a template on a date, if any."""
        self._check_id(template_id, "shift_template id")
        iso = parse_date(date).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM shifts WHERE template_id = ? AND date = ?"
                " ORDER BY id LIMIT 1",
                (template_id, iso),
            ).fetchone()
        return self._shift(row) if row is not None else None

    # -- assignments -------------------------------------------------------

    def add_assignment(
        self, shift_id: int, employee_id: int, status: str = "assigned"
    ) -> Assignment:
        validate_status(status, ASSIGNMENT_STATUSES)
        self._check_id(shift_id, "shift id")
        self._check_id(employee_id, "employee id")
        with self.transaction():
            self._require("shifts", shift_id, "shift")
            self._require("employees", employee_id, "employee")
            existing = self._conn.execute(
                "SELECT id FROM assignments WHERE shift_id = ? AND employee_id = ?",
                (shift_id, employee_id),
            ).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"employee {employee_id} is already assigned to shift {shift_id}"
                )
            try:
                cur = self._conn.execute(
                    "INSERT INTO assignments (shift_id, employee_id, status)"
                    " VALUES (?, ?, ?)",
                    (shift_id, employee_id, status),
                )
            except sqlite3.IntegrityError as exc:  # race on UNIQUE constraint
                raise ConflictError(
                    f"employee {employee_id} is already assigned to shift {shift_id}"
                ) from exc
            return self.get_assignment(cur.lastrowid)

    def get_assignment(self, assignment_id: int) -> Assignment:
        self._check_id(assignment_id, "assignment id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"assignment {assignment_id} not found")
        return self._assignment(row)

    def list_assignments(
        self, shift_id: int | None = None, employee_id: int | None = None
    ) -> list[Assignment]:
        if shift_id is not None:
            self._check_id(shift_id, "shift id")
        if employee_id is not None:
            self._check_id(employee_id, "employee id")
        clauses, params = [], []
        if shift_id is not None:
            clauses.append("shift_id = ?")
            params.append(shift_id)
        if employee_id is not None:
            clauses.append("employee_id = ?")
            params.append(employee_id)
        sql = "SELECT * FROM assignments"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._assignment(r) for r in rows]

    def set_assignment_status(self, assignment_id: int, status: str) -> Assignment:
        self._check_id(assignment_id, "assignment id")
        validate_status(status, ASSIGNMENT_STATUSES)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE assignments SET status = ? WHERE id = ?",
                (status, assignment_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"assignment {assignment_id} not found")
            return self.get_assignment(assignment_id)

    def delete_assignment(self, assignment_id: int) -> bool:
        self._check_id(assignment_id, "assignment id")
        with self.transaction():
            cur = self._conn.execute(
                "DELETE FROM assignments WHERE id = ?", (assignment_id,)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"assignment {assignment_id} not found")
            return True

    def count_assignments(
        self,
        shift_id: int,
        statuses: Sequence[str] = ("assigned", "confirmed"),
    ) -> int:
        self._check_id(shift_id, "shift id")
        statuses = tuple(statuses)
        for status in statuses:
            validate_status(status, ASSIGNMENT_STATUSES)
        if not statuses:
            return 0
        placeholders = ", ".join("?" for _ in statuses)
        with self._lock:
            row = self._conn.execute(
                f"SELECT COUNT(*) AS n FROM assignments"
                f" WHERE shift_id = ? AND status IN ({placeholders})",
                (shift_id, *statuses),
            ).fetchone()
        return int(row["n"])

    # -- swap requests -----------------------------------------------------

    def add_swap(self, swap: SwapRequest | None = None, **kwargs) -> SwapRequest:
        """Insert a swap request (object or keyword fields)."""
        if swap is None:
            swap = SwapRequest(id=None, **kwargs)
        elif kwargs:
            raise ValidationError(
                "pass either a SwapRequest or keyword fields, not both"
            )
        if not isinstance(swap, SwapRequest):
            raise ValidationError(f"expected SwapRequest, got {type(swap).__name__}")
        with self.transaction():
            self._require("assignments", swap.assignment_id, "assignment")
            self._require("employees", swap.from_employee_id, "employee")
            if swap.to_employee_id is not None:
                self._require("employees", swap.to_employee_id, "employee")
            cur = self._conn.execute(
                "INSERT INTO swap_requests"
                " (assignment_id, from_employee_id, to_employee_id, status)"
                " VALUES (?, ?, ?, ?)",
                (
                    swap.assignment_id,
                    swap.from_employee_id,
                    swap.to_employee_id,
                    swap.status,
                ),
            )
            return self.get_swap(cur.lastrowid)

    def get_swap(self, swap_id: int) -> SwapRequest:
        self._check_id(swap_id, "swap_request id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM swap_requests WHERE id = ?", (swap_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"swap_request {swap_id} not found")
        return self._swap(row)

    def list_swaps(self, status: str | None = None) -> list[SwapRequest]:
        sql = "SELECT * FROM swap_requests"
        params: tuple = ()
        if status is not None:
            validate_status(status, SWAP_STATUSES)
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._swap(r) for r in rows]

    def set_swap_status(self, swap_id: int, status: str) -> SwapRequest:
        self._check_id(swap_id, "swap_request id")
        validate_status(status, SWAP_STATUSES)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE swap_requests SET status = ? WHERE id = ?",
                (status, swap_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"swap_request {swap_id} not found")
            return self.get_swap(swap_id)

    # -- schedule queries --------------------------------------------------

    def employee_shifts(
        self, employee_id: int, date_from: str, date_to: str
    ) -> list[tuple[Shift, Assignment]]:
        """(Shift, Assignment) pairs for assigned/confirmed work in range."""
        self._check_id(employee_id, "employee id")
        start = parse_date(date_from, "date_from").isoformat()
        end = parse_date(date_to, "date_to").isoformat()
        if end < start:
            raise ValidationError("date_to must not be before date_from")
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.id AS s_id, s.date AS s_date,"
                " s.template_id AS s_template_id, s.role AS s_role,"
                " s.start_min AS s_start_min, s.end_min AS s_end_min,"
                " s.headcount AS s_headcount,"
                " s.required_skill AS s_required_skill, s.status AS s_status,"
                " a.id AS a_id, a.shift_id AS a_shift_id,"
                " a.employee_id AS a_employee_id, a.status AS a_status"
                " FROM assignments a JOIN shifts s ON s.id = a.shift_id"
                " WHERE a.employee_id = ? AND s.date BETWEEN ? AND ?"
                " AND a.status IN ('assigned', 'confirmed')"
                " ORDER BY s.date, s.start_min, a.id",
                (employee_id, start, end),
            ).fetchall()
        return [
            (self._shift(r, "s_"), self._assignment(r, "a_")) for r in rows
        ]

    def weekly_assigned_minutes(
        self, employee_id: int, week_start_date_str: str
    ) -> int:
        """Assigned/confirmed minutes in the Mon-Sun week of the given date.

        ``week_start_date_str`` may be any date in the week; it is
        normalized to that week's Monday.
        """
        self._check_id(employee_id, "employee id")
        monday = parse_date(week_start_of(week_start_date_str))
        # Clamp at the calendar edge instead of overflowing past 9999-12-31.
        sunday = monday + timedelta(days=min(6, (parse_date("9999-12-31") - monday).days))
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(s.end_min - s.start_min), 0) AS total"
                " FROM assignments a JOIN shifts s ON s.id = a.shift_id"
                " WHERE a.employee_id = ? AND s.date BETWEEN ? AND ?"
                " AND a.status IN ('assigned', 'confirmed')"
                " AND s.status != 'cancelled'",
                (employee_id, monday.isoformat(), sunday.isoformat()),
            ).fetchone()
        return int(row["total"])
