"""SQLite store for CleaningDesk Pro.

One :class:`Store` wraps one SQLite connection.  The schema is
created if absent (a new database file is chmod 600, best effort);
when the schema already exists, opening performs no writes and needs
no write lock.  Non-SQLite files and foreign SQLite databases are
refused with a clean error, and lock contention surfaces as
:class:`~cleaningdesk.errors.LockedError` after ``busy_timeout``.
Foreign keys are enforced and file databases use WAL journaling.
Writes are expected to run inside
:meth:`Store.transaction`, which nests via savepoints so service
functions can compose safely.

Table and column names used by :meth:`Store.insert` /
:meth:`Store.update` are validated against the :data:`TABLES`
whitelist before being interpolated into SQL; values are always
bound as parameters.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .domain import DEFAULT_TAX_RATE_BP, MAX_ID
from .errors import LockedError, NotFoundError, StateError, ValidationError

__all__ = ["Store", "TABLES", "now_iso"]

# Ordered table -> column names.  The CSV layer relies on this order
# for export headers and import header validation, so it must match
# the schema below exactly (a test asserts this against PRAGMA).
TABLES: dict[str, list[str]] = {
    "settings": ["key", "value"],
    "clients": [
        "id", "name", "email", "phone", "address", "notes", "active",
        "created_at", "updated_at",
    ],
    "sites": [
        "id", "client_id", "name", "address", "area_sqm", "access_notes",
        "active", "created_at", "updated_at",
    ],
    "cleaners": [
        "id", "name", "phone", "email", "hourly_rate_cents", "active",
        "max_daily_minutes", "created_at", "updated_at",
    ],
    "plans": [
        "id", "site_id", "name", "frequency_days", "start_date", "end_date",
        "start_time", "duration_minutes", "price_cents", "checklist",
        "active", "created_at", "updated_at",
    ],
    "jobs": [
        "id", "plan_id", "site_id", "cleaner_id", "scheduled_date",
        "start_time", "duration_minutes", "status", "price_cents", "notes",
        "completed_at", "created_at", "updated_at",
    ],
    "job_checklist": [
        "id", "job_id", "label", "done", "done_at", "sort_order",
        "created_at", "updated_at",
    ],
    "supplies": [
        "id", "name", "unit", "stock_qty", "reorder_level",
        "unit_cost_cents", "active", "created_at", "updated_at",
    ],
    "supply_movements": [
        "id", "supply_id", "job_id", "delta", "reason", "created_at",
    ],
    "inspections": [
        "id", "job_id", "inspector", "score", "notes",
        "created_at", "updated_at",
    ],
    "charges": [
        "id", "client_id", "job_id", "description", "net_cents",
        "discount_cents", "tax_rate_bp", "total_cents", "status",
        "issued_date", "due_date", "created_at", "updated_at",
    ],
    "payments": [
        "id", "charge_id", "amount_cents", "method", "paid_date",
        "reference", "created_at", "updated_at",
    ],
    "issues": [
        "id", "site_id", "job_id", "severity", "description", "status",
        "resolved_at", "created_at", "updated_at",
    ],
}

# Primary-key column per table (settings is key/value, the rest use id).
_PRIMARY_KEYS = {table: ("key" if table == "settings" else "id") for table in TABLES}

# Default settings seeded on first creation.  Values are stored as
# text; readers convert (e.g. int(store.get_setting("tax_rate_bp"))).
_SEED_SETTINGS = {
    "tax_rate_bp": str(DEFAULT_TAX_RATE_BP),
    "currency": "ILS",
    "company_name": "CleaningDesk Demo Co",
    "payment_terms_days": "30",
}

# SQL fragments reused across table definitions.  The timestamp
# default is a safety net for rows inserted by raw SQL; Store.insert
# always fills timestamps itself.
_TS = "TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'))"
_DATE = (
    "TEXT NOT NULL CHECK ({col} GLOB "
    "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]')"
)
_TIME = (
    "TEXT NOT NULL CHECK ({col} GLOB '[0-9][0-9]:[0-9][0-9]' "
    "AND CAST(substr({col}, 1, 2) AS INTEGER) BETWEEN 0 AND 23 "
    "AND CAST(substr({col}, 4, 2) AS INTEGER) BETWEEN 0 AND 59)"
)
_ACTIVE = "INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))"


def _date_col(name: str) -> str:
    return f"{name} " + _DATE.format(col=name)


def _time_col(name: str) -> str:
    return f"{name} " + _TIME.format(col=name)


_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY CHECK (length(trim(key)) > 0),
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active {_ACTIVE},
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    address TEXT NOT NULL DEFAULT '',
    area_sqm INTEGER NOT NULL DEFAULT 0 CHECK (area_sqm >= 0),
    access_notes TEXT NOT NULL DEFAULT '',
    active {_ACTIVE},
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS cleaners (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0 CHECK (hourly_rate_cents >= 0),
    active {_ACTIVE},
    max_daily_minutes INTEGER NOT NULL DEFAULT 600
        CHECK (max_daily_minutes > 0 AND max_daily_minutes <= 1440),
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE RESTRICT,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    frequency_days INTEGER NOT NULL CHECK (frequency_days >= 1),
    {_date_col("start_date")},
    end_date TEXT CHECK (end_date IS NULL OR end_date GLOB
        '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    {_time_col("start_time")},
    duration_minutes INTEGER NOT NULL
        CHECK (duration_minutes > 0 AND duration_minutes <= 1440),
    price_cents INTEGER NOT NULL DEFAULT 0 CHECK (price_cents >= 0),
    checklist TEXT NOT NULL DEFAULT '[]',
    active {_ACTIVE},
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    plan_id INTEGER REFERENCES plans(id) ON DELETE RESTRICT,
    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE RESTRICT,
    cleaner_id INTEGER REFERENCES cleaners(id) ON DELETE RESTRICT,
    {_date_col("scheduled_date")},
    {_time_col("start_time")},
    duration_minutes INTEGER NOT NULL
        CHECK (duration_minutes > 0 AND duration_minutes <= 1440),
    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN
        ('scheduled', 'in_progress', 'completed', 'cancelled', 'no_access')),
    price_cents INTEGER NOT NULL DEFAULT 0 CHECK (price_cents >= 0),
    notes TEXT NOT NULL DEFAULT '',
    completed_at TEXT,
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS job_checklist (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
    done_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0),
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS supplies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    unit TEXT NOT NULL DEFAULT 'pcs' CHECK (length(trim(unit)) > 0),
    stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    reorder_level INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
    unit_cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0),
    active {_ACTIVE},
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS supply_movements (
    id INTEGER PRIMARY KEY,
    supply_id INTEGER NOT NULL REFERENCES supplies(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    delta INTEGER NOT NULL CHECK (delta <> 0),
    reason TEXT NOT NULL DEFAULT '',
    created_at {_TS}
);

CREATE TABLE IF NOT EXISTS inspections (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
    inspector TEXT NOT NULL CHECK (length(trim(inspector)) > 0),
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    notes TEXT NOT NULL DEFAULT '',
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    net_cents INTEGER NOT NULL DEFAULT 0 CHECK (net_cents >= 0),
    discount_cents INTEGER NOT NULL DEFAULT 0
        CHECK (discount_cents >= 0 AND discount_cents <= net_cents),
    tax_rate_bp INTEGER NOT NULL DEFAULT {DEFAULT_TAX_RATE_BP}
        CHECK (tax_rate_bp BETWEEN 0 AND 10000),
    total_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN
        ('open', 'partial', 'paid', 'void')),
    {_date_col("issued_date")},
    {_date_col("due_date")},
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    charge_id INTEGER NOT NULL REFERENCES charges(id) ON DELETE RESTRICT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method TEXT NOT NULL DEFAULT 'transfer' CHECK (method IN
        ('cash', 'card', 'transfer', 'check', 'other')),
    {_date_col("paid_date")},
    reference TEXT NOT NULL DEFAULT '',
    created_at {_TS},
    updated_at {_TS}
);

CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY,
    site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    severity TEXT NOT NULL DEFAULT 'medium' CHECK (severity IN
        ('low', 'medium', 'high')),
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    resolved_at TEXT,
    created_at {_TS},
    updated_at {_TS}
);

-- One generated job per plan occurrence (idempotent generation).
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_plan_occurrence
    ON jobs (plan_id, scheduled_date, start_time)
    WHERE plan_id IS NOT NULL;

-- At most one non-void charge per job.
CREATE UNIQUE INDEX IF NOT EXISTS idx_charges_one_open_per_job
    ON charges (job_id)
    WHERE job_id IS NOT NULL AND status <> 'void';

CREATE INDEX IF NOT EXISTS idx_sites_client ON sites (client_id);
CREATE INDEX IF NOT EXISTS idx_plans_site ON plans (site_id);
CREATE INDEX IF NOT EXISTS idx_jobs_date ON jobs (scheduled_date);
CREATE INDEX IF NOT EXISTS idx_jobs_cleaner_date
    ON jobs (cleaner_id, scheduled_date);
CREATE INDEX IF NOT EXISTS idx_jobs_site_date ON jobs (site_id, scheduled_date);
CREATE INDEX IF NOT EXISTS idx_checklist_job ON job_checklist (job_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_movements_supply ON supply_movements (supply_id);
CREATE INDEX IF NOT EXISTS idx_movements_job ON supply_movements (job_id);
CREATE INDEX IF NOT EXISTS idx_inspections_job ON inspections (job_id);
CREATE INDEX IF NOT EXISTS idx_charges_client ON charges (client_id);
CREATE INDEX IF NOT EXISTS idx_charges_status_due ON charges (status, due_date);
CREATE INDEX IF NOT EXISTS idx_payments_charge ON payments (charge_id);
CREATE INDEX IF NOT EXISTS idx_issues_site_status ON issues (site_id, status);
"""


def _is_locked(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _map_open_error(path, exc: sqlite3.Error) -> Exception:
    """Map a sqlite failure while opening to a clean domain error."""
    if _is_locked(exc):
        return LockedError(
            f"database {path!r} is locked by another process;"
            " try again in a moment"
        )
    message = str(exc).lower()
    if ("not a database" in message or "malformed" in message
            or "encrypted" in message):
        return ValidationError(
            f"{path!r} is not a SQLite database file"
        )
    return ValidationError(f"cannot open database {path!r}: {exc}")


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    """SQLite-backed store; ``path`` may be ``":memory:"``.

    The connection is usable from multiple threads (the web layer is
    threaded): all access is serialized through a re-entrant lock, and
    a transaction holds the lock for its whole duration.
    """

    TABLES = TABLES

    def __init__(self, path, busy_timeout_ms: int = 5000):
        self.path = os.fspath(path)
        self._lock = threading.RLock()
        self._closed = False
        self._txn_depth = 0
        self._savepoint_seq = 0
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(parent, exist_ok=True)
        # Autocommit mode: transactions are driven explicitly by
        # transaction() so nesting/savepoint behavior is exact.
        try:
            self.conn = sqlite3.connect(
                self.path, isolation_level=None, check_same_thread=False,
                timeout=max(0, busy_timeout_ms) / 1000.0,
            )
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database {self.path!r}: {exc}"
            ) from exc
        self.conn.row_factory = sqlite3.Row
        try:
            self._open(int(busy_timeout_ms))
        except BaseException:
            self.conn.close()
            self._closed = True
            raise

    def _open(self, busy_timeout_ms: int) -> None:
        """Initialise the connection, creating the schema if absent.

        When the full CleaningDesk schema already exists, opening is
        read-only: no DDL and no seed writes, so it never needs the
        write lock and succeeds while another connection holds
        ``BEGIN IMMEDIATE``.  A file that is not SQLite, or a foreign
        SQLite database (user tables exist but the CleaningDesk
        schema does not), is refused with a clean ValidationError
        instead of being silently adopted.  A new/empty file is
        initialised (auto-init on first use).
        """
        # Connection-local pragmas; neither takes a database lock.
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        try:
            existing = {
                row[0]
                for row in self.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND name NOT LIKE 'sqlite_%'"
                )
            }
        except sqlite3.DatabaseError as exc:
            raise _map_open_error(self.path, exc) from exc
        if existing and not {"settings", "jobs"} <= existing:
            raise ValidationError(
                f"{self.path!r} is not a CleaningDesk database"
                " (it contains unrelated tables); refusing to open it"
            )
        # Any CleaningDesk table that is present must have exactly the
        # expected columns; a same-named foreign table is refused.
        for table in existing & set(TABLES):
            columns = [
                row[1]
                for row in self.conn.execute(f'PRAGMA table_info("{table}")')
            ]
            if columns != TABLES[table]:
                raise ValidationError(
                    f"{self.path!r} is not a CleaningDesk database"
                    f" (table {table} has unexpected columns);"
                    " refusing to open it"
                )
        schema_present = set(TABLES) <= existing
        if self.path != ":memory:":
            self.conn.execute("PRAGMA synchronous = NORMAL")
            try:
                mode = self.conn.execute(
                    "PRAGMA journal_mode").fetchone()[0]
                if str(mode).lower() != "wal":
                    self.conn.execute(
                        "PRAGMA journal_mode = WAL").fetchone()
            except sqlite3.OperationalError as exc:
                if not schema_present or not _is_locked(exc):
                    raise _map_open_error(self.path, exc) from exc
                # Schema exists and another writer holds the lock:
                # proceed in the current journal mode; reads still
                # work and writes surface LockedError if they time out.
        if schema_present:
            return
        try:
            self.conn.executescript(_SCHEMA)
            for key, value in _SEED_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value)"
                    " VALUES (?, ?)",
                    (key, value),
                )
        except sqlite3.Error as exc:
            raise _map_open_error(self.path, exc) from exc
        if self.path != ":memory:":
            # The database holds the whole business; keep it private.
            # Best effort: filesystems without POSIX modes just skip.
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.chmod(self.path + suffix, 0o600)
                except OSError:
                    pass

    # -- lifecycle ---------------------------------------------------

    def __enter__(self) -> "Store":
        self._require_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection.  Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self.conn.close()

    def _require_open(self) -> None:
        if self._closed:
            raise StateError("store is closed")

    # -- transactions ------------------------------------------------

    @contextmanager
    def transaction(self):
        """Run the block in a write transaction.

        The outermost block issues ``BEGIN IMMEDIATE`` and commits on
        success / rolls back on any exception.  Nested blocks use a
        savepoint: an inner failure rolls back only the inner block,
        and the outer block may catch the exception and continue.
        """
        self._require_open()
        with self._lock:
            outermost = self._txn_depth == 0 and not self.conn.in_transaction
            savepoint = None
            if outermost:
                try:
                    self.conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if _is_locked(exc):
                        raise LockedError(
                            "database is locked by another process;"
                            " try again in a moment"
                        ) from exc
                    raise
            else:
                self._savepoint_seq += 1
                savepoint = f"cd_sp_{self._savepoint_seq}"
                self.conn.execute(f"SAVEPOINT {savepoint}")
            self._txn_depth += 1
            try:
                yield self
            except BaseException:
                self._txn_depth -= 1
                if outermost:
                    if self.conn.in_transaction:
                        self.conn.execute("ROLLBACK")
                else:
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                self._txn_depth -= 1
                if outermost:
                    try:
                        self.conn.execute("COMMIT")
                    except sqlite3.OperationalError as exc:
                        if self.conn.in_transaction:
                            self.conn.execute("ROLLBACK")
                        if _is_locked(exc):
                            raise LockedError(
                                "database is locked by another process;"
                                " try again in a moment"
                            ) from exc
                        raise
                else:
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")

    # -- raw access --------------------------------------------------

    def execute(self, sql, params=()) -> sqlite3.Cursor:
        """Execute SQL with bound parameters and return the cursor."""
        self._require_open()
        if not isinstance(sql, str) or not sql.strip():
            raise ValidationError("sql must be a non-empty string")
        params = tuple(params)
        for param in params:
            if (isinstance(param, int) and not isinstance(param, bool)
                    and abs(param) > MAX_ID):
                raise ValidationError("integer parameter out of range")
        with self._lock:
            try:
                return self.conn.execute(sql, params)
            except sqlite3.OperationalError as exc:
                if _is_locked(exc):
                    raise LockedError(
                        "database is locked by another process;"
                        " try again in a moment"
                    ) from exc
                raise

    def one(self, sql, params=()) -> dict | None:
        """Return the first row as a dict, or ``None``."""
        with self._lock:
            row = self.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def all(self, sql, params=()) -> list[dict]:
        """Return all rows as a list of dicts."""
        with self._lock:
            return [dict(row) for row in self.execute(sql, params).fetchall()]

    # -- whitelisted writes ------------------------------------------

    @staticmethod
    def _validate_fields(table, fields) -> list[str]:
        if table not in TABLES:
            raise ValidationError(f"unknown table: {table!r}")
        if not isinstance(fields, dict) or not fields:
            raise ValidationError("fields must be a non-empty dict")
        unknown = [name for name in fields if name not in TABLES[table]]
        if unknown:
            raise ValidationError(
                f"unknown column(s) for {table}: {', '.join(map(str, unknown))}"
            )
        return list(fields)

    def insert(self, table, fields: dict) -> int:
        """Insert a row and return its id (rowid for settings).

        Table/column names are checked against :data:`TABLES`.
        ``created_at``/``updated_at`` are filled with :func:`now_iso`
        when the table has them and the caller did not supply them
        (explicit values, e.g. from CSV import, are kept as given).
        """
        columns = self._validate_fields(table, fields)
        values = dict(fields)
        stamp = now_iso()
        for ts_col in ("created_at", "updated_at"):
            if ts_col in TABLES[table] and ts_col not in values:
                values[ts_col] = stamp
                columns.append(ts_col)
        sql = (
            f'INSERT INTO "{table}" ({", ".join(chr(34) + c + chr(34) for c in columns)}) '
            f'VALUES ({", ".join("?" for _ in columns)})'
        )
        with self._lock:
            cursor = self.execute(sql, [values[c] for c in columns])
            return int(cursor.lastrowid)

    def update(self, table, row_id, fields: dict) -> None:
        """Update one row by primary key.

        Column names are checked against :data:`TABLES`; the primary
        key itself cannot be updated.  ``updated_at`` is set to now
        when the table has it.  A missing row raises
        :class:`NotFoundError`.  For ``settings`` the ``row_id`` is
        the setting key.
        """
        columns = self._validate_fields(table, fields)
        pk = _PRIMARY_KEYS[table]
        if pk in fields:
            raise ValidationError(f"cannot update primary key {pk!r} of {table}")
        if pk == "id" and (isinstance(row_id, bool)
                           or not isinstance(row_id, int)
                           or abs(row_id) > MAX_ID):
            raise ValidationError("row_id must be an integer in range")
        values = dict(fields)
        if "updated_at" in TABLES[table]:
            values["updated_at"] = now_iso()
            if "updated_at" not in columns:
                columns.append("updated_at")
        assignments = ", ".join(f'"{c}" = ?' for c in columns)
        sql = f'UPDATE "{table}" SET {assignments} WHERE "{pk}" = ?'
        with self._lock:
            cursor = self.execute(sql, [values[c] for c in columns] + [row_id])
            if cursor.rowcount == 0:
                raise NotFoundError(f"{table} row not found: {row_id!r}")

    # -- settings ----------------------------------------------------

    def get_setting(self, key, default=None):
        """Return a setting value (text) or ``default`` if absent."""
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row is not None else default

    def set_setting(self, key, value) -> None:
        """Upsert a setting.  Values are stored as text."""
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("setting key must be non-empty text")
        if value is None:
            raise ValidationError("setting value must not be None")
        with self._lock:
            self.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key.strip(), str(value)),
            )
