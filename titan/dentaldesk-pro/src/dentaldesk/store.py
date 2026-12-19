"""SQLite storage layer for DentalDesk Pro.

The store owns the database connection, schema creation and explicit
transactions. The connection runs in autocommit mode
(``isolation_level=None``) so that :meth:`Store.transaction` can issue
``BEGIN IMMEDIATE`` itself; single statements outside a transaction are
committed immediately by SQLite.

Nested ``transaction()`` blocks are supported through savepoints, which
lets service methods compose (for example ``seed_demo`` calling other
service methods) while the outermost block still takes the write lock
up front.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Union

_SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    phone       TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    birth_date  TEXT,
    allergies   TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
-- One patient per non-empty email address, case-insensitively.
CREATE UNIQUE INDEX IF NOT EXISTS idx_patients_email_unique
    ON patients (lower(email)) WHERE email <> '';

CREATE TABLE IF NOT EXISTS dentists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    specialty   TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS appointments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id  INTEGER NOT NULL REFERENCES patients (id),
    dentist_id  INTEGER NOT NULL REFERENCES dentists (id),
    start_at    TEXT NOT NULL,
    end_at      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'confirmed', 'completed',
                                  'cancelled', 'no_show')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    CHECK (end_at > start_at)
);
CREATE INDEX IF NOT EXISTS idx_appointments_dentist_start
    ON appointments (dentist_id, start_at);
CREATE INDEX IF NOT EXISTS idx_appointments_patient_start
    ON appointments (patient_id, start_at);

CREATE TABLE IF NOT EXISTS treatment_plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id  INTEGER NOT NULL REFERENCES patients (id),
    dentist_id  INTEGER NOT NULL REFERENCES dentists (id),
    title       TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'approved',
                                  'completed', 'cancelled')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS plan_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id        INTEGER NOT NULL REFERENCES treatment_plans (id),
    tooth          INTEGER NOT NULL,
    surfaces       TEXT NOT NULL DEFAULT '',
    procedure      TEXT NOT NULL,
    price_cents    INTEGER NOT NULL CHECK (price_cents >= 0),
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'completed', 'cancelled')),
    completed_date TEXT,
    charge_id      INTEGER REFERENCES charges (id)
);
CREATE INDEX IF NOT EXISTS idx_plan_items_plan ON plan_items (plan_id);

CREATE TABLE IF NOT EXISTS visits (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id     INTEGER NOT NULL REFERENCES patients (id),
    dentist_id     INTEGER NOT NULL REFERENCES dentists (id),
    appointment_id INTEGER REFERENCES appointments (id),
    visit_date     TEXT NOT NULL,
    summary        TEXT NOT NULL,
    diagnosis      TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_visits_patient ON visits (patient_id, visit_date);

CREATE TABLE IF NOT EXISTS lab_orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id  INTEGER NOT NULL REFERENCES patients (id),
    lab_name    TEXT NOT NULL,
    work_type   TEXT NOT NULL,
    tooth       INTEGER,
    due_date    TEXT NOT NULL,
    cost_cents  INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
    status      TEXT NOT NULL DEFAULT 'ordered'
                CHECK (status IN ('ordered', 'sent', 'received',
                                  'fitted', 'cancelled')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS supplies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    unit            TEXT NOT NULL DEFAULT 'pcs',
    quantity        INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    reorder_level   INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
    unit_cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
-- Supply names are unique case-insensitively.
CREATE UNIQUE INDEX IF NOT EXISTS idx_supplies_name_unique
    ON supplies (lower(name));

CREATE TABLE IF NOT EXISTS supply_movements (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    supply_id  INTEGER NOT NULL REFERENCES supplies (id),
    delta      INTEGER NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_supply_movements_supply
    ON supply_movements (supply_id);

CREATE TABLE IF NOT EXISTS charges (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients (id),
    visit_id     INTEGER REFERENCES visits (id),
    plan_item_id INTEGER REFERENCES plan_items (id),
    description  TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    charge_date  TEXT NOT NULL,
    voided       INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
    void_reason  TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_charges_patient ON charges (patient_id);

CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients (id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    payment_date TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT 'card',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_payments_patient ON payments (patient_id);

CREATE TABLE IF NOT EXISTS recalls (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id     INTEGER NOT NULL REFERENCES patients (id),
    recall_type    TEXT NOT NULL,
    due_date       TEXT NOT NULL,
    completed_date TEXT,
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'done')),
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_recalls_due ON recalls (due_date, status);
"""

# Note: plan_items references charges before charges is created above.
# SQLite permits forward references between tables, and foreign keys are
# enforced at write time, by which point the full schema exists.

TABLES = (
    "patients",
    "dentists",
    "appointments",
    "treatment_plans",
    "plan_items",
    "visits",
    "lab_orders",
    "supplies",
    "supply_movements",
    "charges",
    "payments",
    "recalls",
)


class Store:
    """A SQLite-backed store for one dental practice database file.

    ``path`` may be a filesystem path (parent directories are created)
    or ``":memory:"`` for a transient database.
    """

    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            expanded = Path(self.path).expanduser()
            parent = expanded.parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
            if not expanded.exists():
                # Create the file owner-only before SQLite opens it, so
                # patient data is never briefly world-readable.
                fd = os.open(expanded, os.O_CREAT | os.O_WRONLY, 0o600)
                os.close(fd)
        self.conn = sqlite3.connect(self.path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._tx_depth = 0
        self._closed = False
        # WAL gives concurrent readers plus one writer for file databases;
        # for ":memory:" SQLite reports "memory" and carries on.
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self._restrict_permissions()

    # -- migrations -----------------------------------------------------

    def _restrict_permissions(self) -> None:
        """Owner-only permissions on the DB file and its WAL/SHM."""
        if self.path == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self.path + suffix, 0o600)
            except OSError:
                pass

    def _columns(self, table: str) -> list:
        return [row[1] for row in
                self.conn.execute(f"PRAGMA table_info({table})")]

    def _migrate(self) -> None:
        """Bring an older database up to the current schema.

        Idempotent and data-preserving: adds the charge audit columns,
        rebuilds ``appointments`` when its CHECK constraint predates the
        ``confirmed`` status, and de-duplicates pending recalls (keeping
        the latest due date per patient+type) before adding the partial
        unique index that enforces one pending recall per patient+type.
        """
        charge_cols = self._columns("charges")
        if "plan_item_id" not in charge_cols:
            self.conn.execute(
                "ALTER TABLE charges ADD COLUMN plan_item_id"
                " INTEGER REFERENCES plan_items (id)")
        if "void_reason" not in charge_cols:
            self.conn.execute(
                "ALTER TABLE charges ADD COLUMN void_reason"
                " TEXT NOT NULL DEFAULT ''")

        row = self.conn.execute(
            "SELECT sql FROM sqlite_master"
            " WHERE type = 'table' AND name = 'appointments'"
        ).fetchone()
        if row is not None and "'confirmed'" not in (row[0] or ""):
            self._rebuild_appointments()

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.execute(
                "UPDATE recalls SET recall_type = lower(recall_type)"
                " WHERE lower(recall_type) IN ('checkup', 'hygiene')"
                "   AND recall_type <> lower(recall_type)")
            self.conn.execute(
                "DELETE FROM recalls WHERE status = 'pending' AND id"
                " NOT IN (SELECT id FROM ("
                "   SELECT id, ROW_NUMBER() OVER ("
                "     PARTITION BY patient_id, recall_type"
                "     ORDER BY due_date DESC, id DESC) AS rn"
                "   FROM recalls WHERE status = 'pending')"
                "  WHERE rn = 1)")
            self.conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS"
                " idx_recalls_pending_unique"
                " ON recalls (patient_id, recall_type)"
                " WHERE status = 'pending'")
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def _rebuild_appointments(self) -> None:
        """Rebuild appointments with the current status CHECK.

        Data is copied column-for-column inside one transaction with
        foreign keys off (visits reference appointments), then verified
        with ``foreign_key_check`` before committing.
        """
        columns = self._columns("appointments")
        column_list = ", ".join(columns)
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    "CREATE TABLE appointments_new ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " patient_id INTEGER NOT NULL"
                    "   REFERENCES patients (id),"
                    " dentist_id INTEGER NOT NULL"
                    "   REFERENCES dentists (id),"
                    " start_at TEXT NOT NULL,"
                    " end_at TEXT NOT NULL,"
                    " reason TEXT NOT NULL DEFAULT '',"
                    " status TEXT NOT NULL DEFAULT 'scheduled'"
                    "   CHECK (status IN ('scheduled', 'confirmed',"
                    "     'completed', 'cancelled', 'no_show')),"
                    " created_at TEXT NOT NULL"
                    "   DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),"
                    " CHECK (end_at > start_at))")
                self.conn.execute(
                    f"INSERT INTO appointments_new ({column_list})"
                    f" SELECT {column_list} FROM appointments")
                self.conn.execute("DROP TABLE appointments")
                self.conn.execute(
                    "ALTER TABLE appointments_new"
                    " RENAME TO appointments")
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS"
                    " idx_appointments_dentist_start"
                    " ON appointments (dentist_id, start_at)")
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS"
                    " idx_appointments_patient_start"
                    " ON appointments (patient_id, start_at)")
                violations = self.conn.execute(
                    "PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise sqlite3.IntegrityError(
                        "appointments migration would break foreign"
                        f" keys: {violations!r}")
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
        finally:
            self.conn.execute("PRAGMA legacy_alter_table = OFF")
            self.conn.execute("PRAGMA foreign_keys = ON")

    # -- lifecycle -----------------------------------------------------

    def close(self) -> None:
        """Close the connection. Safe to call more than once."""
        if not self._closed:
            self._closed = True
            self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- transactions --------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run the block inside a write transaction.

        The outermost block issues ``BEGIN IMMEDIATE`` so writers are
        serialized before any read-check-write sequence (this is what
        makes appointment booking conflict-safe). Nested blocks use
        savepoints. Any exception rolls back the block's changes.
        """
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
            savepoint = f"dentaldesk_sp_{self._tx_depth}"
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

        All SELECTs in the block see the same committed state, which
        is what CSV export uses so tables cannot be torn across a
        concurrent write. Inside an existing write transaction this is
        a no-op wrapper.
        """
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
