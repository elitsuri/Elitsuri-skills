"""SQLite storage layer for ConstructionDesk Pro.

The store owns the database connection, schema creation and explicit
transactions. The connection runs in autocommit mode
(``isolation_level=None``) so that :meth:`Store.transaction` can issue
``BEGIN IMMEDIATE`` itself; single statements outside a transaction are
committed immediately by SQLite.

A re-entrant lock (:attr:`Store.lock`) serializes access from multiple
threads sharing one store, and is held for the whole transaction, so
read-check-write sequences in the service layer cannot interleave.
Nested ``transaction()`` blocks are supported through savepoints,
which lets service methods compose (for example ``seed_demo`` calling
other service methods) while the outermost block still takes the
write lock up front.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Union

from .errors import ConstructionDeskError

_CREATED = "TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))"

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS clients (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    contact    TEXT NOT NULL DEFAULT '',
    email      TEXT NOT NULL DEFAULT '',
    phone      TEXT NOT NULL DEFAULT '',
    address    TEXT NOT NULL DEFAULT '',
    created_at {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_clients_name ON clients (name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS projects (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id      INTEGER NOT NULL REFERENCES clients (id),
    name           TEXT NOT NULL,
    site_address   TEXT NOT NULL DEFAULT '',
    contract_cents INTEGER NOT NULL CHECK (contract_cents >= 0),
    start_date     TEXT NOT NULL DEFAULT '',
    end_date       TEXT NOT NULL DEFAULT '',
    manager        TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'planned'
                   CHECK (status IN ('planned', 'active', 'on_hold',
                                     'completed', 'cancelled')),
    created_at     {_CREATED},
    CHECK (start_date = '' OR end_date = '' OR end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_projects_client ON projects (client_id);
CREATE INDEX IF NOT EXISTS idx_projects_status ON projects (status);

CREATE TABLE IF NOT EXISTS budget_lines (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    INTEGER NOT NULL REFERENCES projects (id),
    category      TEXT NOT NULL,
    planned_cents INTEGER NOT NULL CHECK (planned_cents >= 0),
    notes         TEXT NOT NULL DEFAULT '',
    created_at    {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_budget_lines_project
    ON budget_lines (project_id);

CREATE TABLE IF NOT EXISTS tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES projects (id),
    title            TEXT NOT NULL,
    due_date         TEXT NOT NULL DEFAULT '',
    assignee         TEXT NOT NULL DEFAULT '',
    milestone        INTEGER NOT NULL DEFAULT 0 CHECK (milestone IN (0, 1)),
    depends_on_id    INTEGER REFERENCES tasks (id),
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'in_progress', 'done',
                                       'blocked', 'cancelled')),
    progress_percent INTEGER NOT NULL DEFAULT 0
                     CHECK (progress_percent BETWEEN 0 AND 100),
    created_at       {_CREATED},
    CHECK (depends_on_id IS NULL OR depends_on_id <> id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks (project_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_depends ON tasks (depends_on_id);

CREATE TABLE IF NOT EXISTS subcontractors (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    trade      TEXT NOT NULL DEFAULT '',
    contact    TEXT NOT NULL DEFAULT '',
    email      TEXT NOT NULL DEFAULT '',
    phone      TEXT NOT NULL DEFAULT '',
    created_at {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_subcontractors_name
    ON subcontractors (name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS subcontracts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES projects (id),
    subcontractor_id INTEGER NOT NULL REFERENCES subcontractors (id),
    trade            TEXT NOT NULL,
    agreed_cents     INTEGER NOT NULL CHECK (agreed_cents >= 0),
    start_date       TEXT NOT NULL DEFAULT '',
    end_date         TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'active', 'completed',
                                       'cancelled')),
    created_at       {_CREATED},
    CHECK (start_date = '' OR end_date = '' OR end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_subcontracts_project
    ON subcontracts (project_id, status);
CREATE INDEX IF NOT EXISTS idx_subcontracts_sub
    ON subcontracts (subcontractor_id);

CREATE TABLE IF NOT EXISTS materials (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id         INTEGER NOT NULL REFERENCES projects (id),
    name               TEXT NOT NULL,
    unit               TEXT NOT NULL,
    planned_qty_milli  INTEGER NOT NULL CHECK (planned_qty_milli > 0),
    received_qty_milli INTEGER NOT NULL DEFAULT 0
                       CHECK (received_qty_milli >= 0),
    used_qty_milli     INTEGER NOT NULL DEFAULT 0
                       CHECK (used_qty_milli >= 0),
    unit_cost_cents    INTEGER NOT NULL DEFAULT 0
                       CHECK (unit_cost_cents >= 0),
    supplier           TEXT NOT NULL DEFAULT '',
    created_at         {_CREATED},
    CHECK (used_qty_milli <= received_qty_milli)
);
CREATE INDEX IF NOT EXISTS idx_materials_project ON materials (project_id);

CREATE TABLE IF NOT EXISTS expenses (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id     INTEGER NOT NULL REFERENCES projects (id),
    budget_line_id INTEGER REFERENCES budget_lines (id),
    category       TEXT NOT NULL,
    amount_cents   INTEGER NOT NULL CHECK (amount_cents > 0),
    expense_date   TEXT NOT NULL,
    vendor         TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    voided         INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
    void_reason    TEXT NOT NULL DEFAULT '',
    created_at     {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_expenses_project
    ON expenses (project_id, voided);

CREATE TABLE IF NOT EXISTS change_orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects (id),
    title        TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    description  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft', 'submitted', 'approved',
                                   'rejected')),
    created_at   {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_change_orders_project
    ON change_orders (project_id, status);

CREATE TABLE IF NOT EXISTS invoices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects (id),
    number       TEXT NOT NULL UNIQUE,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    issue_date   TEXT NOT NULL,
    due_date     TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'unpaid'
                 CHECK (status IN ('unpaid', 'partially_paid', 'paid',
                                   'void')),
    void_reason  TEXT NOT NULL DEFAULT '',
    created_at   {_CREATED},
    CHECK (due_date >= issue_date)
);
CREATE INDEX IF NOT EXISTS idx_invoices_project
    ON invoices (project_id, status);

CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id   INTEGER NOT NULL REFERENCES invoices (id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    payment_date TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT '',
    created_at   {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments (invoice_id);

CREATE TABLE IF NOT EXISTS safety_checks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id     INTEGER NOT NULL REFERENCES projects (id),
    check_date     TEXT NOT NULL,
    inspector      TEXT NOT NULL,
    item           TEXT NOT NULL,
    result         TEXT NOT NULL CHECK (result IN ('pass', 'fail', 'na')),
    corrective_due TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    resolved       INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1)),
    resolved_date  TEXT NOT NULL DEFAULT '',
    created_at     {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_safety_checks_project
    ON safety_checks (project_id, result, resolved);

CREATE TABLE IF NOT EXISTS daily_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    log_date   TEXT NOT NULL,
    crew_count INTEGER NOT NULL DEFAULT 0 CHECK (crew_count >= 0),
    weather    TEXT NOT NULL DEFAULT '',
    work_done  TEXT NOT NULL DEFAULT '',
    delays     TEXT NOT NULL DEFAULT '',
    created_at {_CREATED}
);
CREATE INDEX IF NOT EXISTS idx_daily_logs_project
    ON daily_logs (project_id, log_date);
"""

TABLES = (
    "clients",
    "projects",
    "budget_lines",
    "tasks",
    "subcontractors",
    "subcontracts",
    "materials",
    "expenses",
    "change_orders",
    "invoices",
    "payments",
    "safety_checks",
    "daily_logs",
)

# Columns added by idempotent migrations when an older database file
# predates them. Definitions carry defaults so ALTER TABLE ... ADD
# COLUMN is always legal; NOT NULL columns get a constant default.
_MIGRATION_COLUMNS: dict[str, dict[str, str]] = {
    "clients": {
        "contact": "TEXT NOT NULL DEFAULT ''",
        "email": "TEXT NOT NULL DEFAULT ''",
        "phone": "TEXT NOT NULL DEFAULT ''",
        "address": "TEXT NOT NULL DEFAULT ''",
    },
    "projects": {
        "site_address": "TEXT NOT NULL DEFAULT ''",
        "contract_cents": "INTEGER NOT NULL DEFAULT 0",
        "start_date": "TEXT NOT NULL DEFAULT ''",
        "end_date": "TEXT NOT NULL DEFAULT ''",
        "manager": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'planned'",
    },
    "budget_lines": {
        "category": "TEXT NOT NULL DEFAULT ''",
        "planned_cents": "INTEGER NOT NULL DEFAULT 0",
        "notes": "TEXT NOT NULL DEFAULT ''",
    },
    "tasks": {
        "due_date": "TEXT NOT NULL DEFAULT ''",
        "assignee": "TEXT NOT NULL DEFAULT ''",
        "milestone": "INTEGER NOT NULL DEFAULT 0",
        "depends_on_id": "INTEGER REFERENCES tasks (id)",
        "status": "TEXT NOT NULL DEFAULT 'pending'",
        "progress_percent": "INTEGER NOT NULL DEFAULT 0",
    },
    "subcontractors": {
        "trade": "TEXT NOT NULL DEFAULT ''",
        "contact": "TEXT NOT NULL DEFAULT ''",
        "email": "TEXT NOT NULL DEFAULT ''",
        "phone": "TEXT NOT NULL DEFAULT ''",
    },
    "subcontracts": {
        "trade": "TEXT NOT NULL DEFAULT ''",
        "agreed_cents": "INTEGER NOT NULL DEFAULT 0",
        "start_date": "TEXT NOT NULL DEFAULT ''",
        "end_date": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'draft'",
    },
    "materials": {
        "unit": "TEXT NOT NULL DEFAULT 'pcs'",
        "planned_qty_milli": "INTEGER NOT NULL DEFAULT 1000",
        "received_qty_milli": "INTEGER NOT NULL DEFAULT 0",
        "used_qty_milli": "INTEGER NOT NULL DEFAULT 0",
        "unit_cost_cents": "INTEGER NOT NULL DEFAULT 0",
        "supplier": "TEXT NOT NULL DEFAULT ''",
    },
    "expenses": {
        "budget_line_id": "INTEGER REFERENCES budget_lines (id)",
        "category": "TEXT NOT NULL DEFAULT ''",
        "amount_cents": "INTEGER NOT NULL DEFAULT 1",
        "expense_date": "TEXT NOT NULL DEFAULT ''",
        "vendor": "TEXT NOT NULL DEFAULT ''",
        "notes": "TEXT NOT NULL DEFAULT ''",
        "voided": "INTEGER NOT NULL DEFAULT 0",
        "void_reason": "TEXT NOT NULL DEFAULT ''",
    },
    "change_orders": {
        "title": "TEXT NOT NULL DEFAULT ''",
        "amount_cents": "INTEGER NOT NULL DEFAULT 1",
        "description": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'draft'",
    },
    "invoices": {
        "number": "TEXT NOT NULL DEFAULT ''",
        "amount_cents": "INTEGER NOT NULL DEFAULT 1",
        "issue_date": "TEXT NOT NULL DEFAULT ''",
        "due_date": "TEXT NOT NULL DEFAULT ''",
        "description": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'unpaid'",
        "void_reason": "TEXT NOT NULL DEFAULT ''",
    },
    "payments": {
        "amount_cents": "INTEGER NOT NULL DEFAULT 1",
        "payment_date": "TEXT NOT NULL DEFAULT ''",
        "method": "TEXT NOT NULL DEFAULT ''",
    },
    "safety_checks": {
        "check_date": "TEXT NOT NULL DEFAULT ''",
        "inspector": "TEXT NOT NULL DEFAULT ''",
        "item": "TEXT NOT NULL DEFAULT ''",
        "result": "TEXT NOT NULL DEFAULT 'na'",
        "corrective_due": "TEXT NOT NULL DEFAULT ''",
        "notes": "TEXT NOT NULL DEFAULT ''",
        "resolved": "INTEGER NOT NULL DEFAULT 0",
        "resolved_date": "TEXT NOT NULL DEFAULT ''",
    },
    "daily_logs": {
        "log_date": "TEXT NOT NULL DEFAULT ''",
        "crew_count": "INTEGER NOT NULL DEFAULT 0",
        "weather": "TEXT NOT NULL DEFAULT ''",
        "work_done": "TEXT NOT NULL DEFAULT ''",
        "delays": "TEXT NOT NULL DEFAULT ''",
    },
}

SCHEMA_VERSION = 1


class Store:
    """A SQLite-backed store for one contractor database file.

    ``path`` may be a filesystem path (parent directories are created)
    or ``":memory:"`` for a transient database.
    """

    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        self.path = str(path)
        self.lock = threading.RLock()
        if self.path != ":memory:":
            expanded = Path(self.path).expanduser()
            if os.path.islink(expanded):
                # Never follow a symlink to the database: it could
                # point at another application's file, and the
                # owner-only permission tightening below would then
                # chmod that file too.
                raise ConstructionDeskError(
                    f"refusing to open a symlinked database path: "
                    f"{expanded}")
            parent = expanded.parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
            try:
                # Create the file owner-only before SQLite opens it, so
                # business data is never briefly world-readable.
                fd = os.open(expanded,
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                if expanded.is_dir():
                    raise ConstructionDeskError(
                        f"database path is a directory: {expanded}"
                    ) from None
                # Tighten permissions BEFORE SQLite writes anything
                # (journal/WAL creation, migrations), not after.
                for suffix in ("", "-wal", "-shm"):
                    candidate = str(expanded) + suffix
                    if os.path.islink(candidate):
                        continue
                    try:
                        os.chmod(candidate, 0o600)
                    except OSError:
                        pass
            self.path = str(expanded)
        self.conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self.conn.row_factory = sqlite3.Row
        self._tx_depth = 0
        self._closed = False
        # WAL gives concurrent readers plus one writer for file
        # databases; for ":memory:" SQLite reports "memory".
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        # Migrate first so indexes in the schema script never
        # reference a column an older database file does not have
        # yet; migrate again afterwards for any table the schema
        # script just created. Both passes are idempotent.
        self._migrate()
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self._restrict_permissions()

    # -- migrations ----------------------------------------------------

    def _restrict_permissions(self) -> None:
        """Owner-only permissions on the DB file and its WAL/SHM."""
        if self.path == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            if os.path.islink(self.path + suffix):
                continue
            try:
                os.chmod(self.path + suffix, 0o600)
            except OSError:
                pass

    def _columns(self, table: str) -> list:
        return [row[1] for row in
                self.conn.execute(f"PRAGMA table_info({table})")]

    def _migrate(self) -> None:
        """Bring an older database up to the current schema.

        Idempotent and data-preserving: any column from
        :data:`_MIGRATION_COLUMNS` that an older file lacks is added
        with a safe default, missing ``created_at`` columns are
        backfilled, and ``PRAGMA user_version`` records the schema
        version. Running it on a current database is a no-op.
        """
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for table, columns in _MIGRATION_COLUMNS.items():
                    existing = set(self._columns(table))
                    if not existing:
                        continue
                    for column, definition in columns.items():
                        if column not in existing:
                            self.conn.execute(
                                f"ALTER TABLE {table} ADD COLUMN "
                                f"{column} {definition}"
                            )
                    if "created_at" not in existing:
                        self.conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN created_at "
                            "TEXT NOT NULL DEFAULT ''"
                        )
                self.conn.execute(
                    f"PRAGMA user_version = {SCHEMA_VERSION}"
                )
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    # -- lifecycle -----------------------------------------------------

    def close(self) -> None:
        """Close the connection. Safe to call more than once."""
        with self.lock:
            if not self._closed:
                self._closed = True
                self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConstructionDeskError("store is closed")

    # -- transactions --------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run the block inside a write transaction.

        The outermost block issues ``BEGIN IMMEDIATE`` so writers are
        serialized before any read-check-write sequence. Nested blocks
        use savepoints. The store lock is held throughout; any
        exception rolls back the block's changes.
        """
        with self.lock:
            self._ensure_open()
            if self._tx_depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
                self._tx_depth = 1
                try:
                    yield self.conn
                except BaseException:
                    self.conn.execute("ROLLBACK")
                    raise
                else:
                    self.conn.execute("COMMIT")
                finally:
                    self._tx_depth = 0
            else:
                self._tx_depth += 1
                savepoint = f"constructiondesk_sp_{self._tx_depth}"
                self.conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield self.conn
                except BaseException:
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                    raise
                else:
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                finally:
                    self._tx_depth -= 1

    @contextmanager
    def read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Run the block inside one read snapshot (deferred BEGIN).

        All SELECTs in the block see the same committed state. Inside
        an existing write transaction this is a no-op wrapper.
        """
        with self.lock:
            self._ensure_open()
            if self._tx_depth > 0:
                yield self.conn
                return
            self.conn.execute("BEGIN")
            self._tx_depth = 1
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
            finally:
                self._tx_depth = 0
