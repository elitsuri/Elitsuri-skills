"""SQLite storage layer for PhysioDesk Pro.

A single SQLite file holds all data (local-first). ``Store(":memory:")``
gives an ephemeral database, which the tests use. Schema creation is
idempotent, so opening an existing file is always safe. No network
access of any kind is performed by this product.

Concurrency: several processes (for example the CLI and the web
dashboard, or two CLI invocations) may open the same database file.
Every write therefore runs inside ``BEGIN IMMEDIATE`` (see
:meth:`Store.transaction`), which takes SQLite's reserved write lock
up front, and state/balance checks are repeated inside that
transaction. A competing writer waits on ``busy_timeout`` instead of
acting on stale state, so charges, package/plan consumption,
payments, refunds and bookings cannot be doubled by a race.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import PhysioError

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    birth_year INTEGER,
    referring_doctor TEXT NOT NULL DEFAULT '',
    insurer TEXT NOT NULL DEFAULT '',
    contraindications TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS therapists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    license_no TEXT NOT NULL DEFAULT '',
    specialties TEXT NOT NULL DEFAULT '',
    working_hours TEXT NOT NULL DEFAULT '{}',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    equipment TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS treatment_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_agorot INTEGER NOT NULL,
    requires_room INTEGER NOT NULL DEFAULT 1,
    equipment TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    therapist_id INTEGER REFERENCES therapists(id),
    diagnosis TEXT NOT NULL,
    goals TEXT NOT NULL DEFAULT '',
    prescribed_sessions INTEGER NOT NULL,
    used_sessions INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    intake_pain INTEGER,
    goal_pain INTEGER,
    latest_pain INTEGER,
    intake_rom_deg INTEGER,
    goal_rom_deg INTEGER,
    latest_rom_deg INTEGER,
    started_on TEXT,
    expires_on TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    name TEXT NOT NULL,
    treatment_type_id INTEGER REFERENCES treatment_types(id),
    total_sessions INTEGER NOT NULL,
    used_sessions INTEGER NOT NULL DEFAULT 0,
    price_agorot INTEGER NOT NULL,
    purchased_on TEXT,
    expires_on TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    therapist_id INTEGER NOT NULL REFERENCES therapists(id),
    treatment_type_id INTEGER NOT NULL REFERENCES treatment_types(id),
    room_id INTEGER REFERENCES rooms(id),
    plan_id INTEGER REFERENCES plans(id),
    package_id INTEGER REFERENCES packages(id),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    price_agorot INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS session_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    subjective TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL DEFAULT '',
    assessment TEXT NOT NULL DEFAULT '',
    plan TEXT NOT NULL DEFAULT '',
    pain_before INTEGER,
    pain_after INTEGER,
    rom_deg INTEGER,
    exercises_prescribed TEXT NOT NULL DEFAULT '',
    adherence_pct INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS exercises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    body_area TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS home_programs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    plan_id INTEGER REFERENCES plans(id),
    name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS program_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_id INTEGER NOT NULL REFERENCES home_programs(id),
    exercise_id INTEGER NOT NULL REFERENCES exercises(id),
    sets INTEGER NOT NULL DEFAULT 3,
    reps INTEGER NOT NULL DEFAULT 10,
    frequency_per_week INTEGER NOT NULL DEFAULT 3,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS adherence_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    program_item_id INTEGER NOT NULL REFERENCES program_items(id),
    log_date TEXT NOT NULL,
    done_sessions INTEGER NOT NULL,
    prescribed_sessions INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    appointment_id INTEGER REFERENCES appointments(id),
    package_id INTEGER REFERENCES packages(id),
    description TEXT NOT NULL,
    gross_agorot INTEGER NOT NULL,
    net_agorot INTEGER NOT NULL,
    vat_agorot INTEGER NOT NULL,
    paid_agorot INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    due_on TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    charge_id INTEGER NOT NULL REFERENCES charges(id),
    amount_agorot INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL UNIQUE REFERENCES plans(id),
    insurer TEXT NOT NULL DEFAULT '',
    sessions_approved INTEGER NOT NULL,
    rate_agorot INTEGER NOT NULL DEFAULT 0,
    copay_agorot INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',
    reference TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    treatment_type_id INTEGER NOT NULL REFERENCES treatment_types(id),
    therapist_id INTEGER REFERENCES therapists(id),
    preferred_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_appointments_start ON appointments(start_at);
CREATE INDEX IF NOT EXISTS idx_appointments_therapist ON appointments(therapist_id, start_at);
CREATE INDEX IF NOT EXISTS idx_charges_patient ON charges(patient_id, status);
CREATE INDEX IF NOT EXISTS idx_plans_patient ON plans(patient_id, status);
"""

# All user-data tables, in foreign-key-safe insertion order (parents
# before children) for snapshot import.
TABLES = [
    "patients",
    "therapists",
    "rooms",
    "treatment_types",
    "plans",
    "packages",
    "appointments",
    "session_notes",
    "exercises",
    "home_programs",
    "program_items",
    "adherence_logs",
    "charges",
    "payments",
    "claims",
    "waitlist",
]


class Store:
    """Owns one SQLite connection; safe to share across web threads."""

    def __init__(self, path: str = "physiodesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        try:
            # isolation_level=None: autocommit mode, so transaction()
            # controls BEGIN IMMEDIATE / COMMIT / ROLLBACK explicitly
            # instead of sqlite3's implicit deferred BEGIN.
            self._conn = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None,
                timeout=10.0)
        except sqlite3.Error as exc:
            raise PhysioError(f"Cannot open database {path!r}: {exc}") from exc
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._txn_depth = 0
        try:
            with self._lock:
                self._conn.execute("PRAGMA foreign_keys = ON")
                # Writers in other processes wait for the write lock
                # rather than failing (or, worse, reading stale state).
                self._conn.execute("PRAGMA busy_timeout = 10000")
                if path != ":memory:":
                    self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.executescript(SCHEMA)
                # Migration for databases created before the UNIQUE
                # constraint on claims.plan_id (one claim per plan).
                # Existing duplicates make this fail; surface that
                # clearly instead of silently keeping the duplicates.
                try:
                    self._conn.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS"
                        " idx_claims_plan_unique ON claims(plan_id)")
                except sqlite3.IntegrityError as exc:
                    raise PhysioError(
                        "This database contains more than one insurer "
                        "claim for the same treatment plan, which "
                        "PhysioDesk Pro does not allow (one claim per "
                        "plan). Remove the duplicate claim rows "
                        "(keep one per plan_id) and open the database "
                        f"again. SQLite said: {exc}") from exc
        except BaseException:
            self._conn.close()
            raise

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @contextmanager
    def transaction(self):
        """Run a block atomically under SQLite's write lock.

        The outermost block issues ``BEGIN IMMEDIATE`` so the reserved
        write lock is held from the first read inside the block: no
        other process can change the rows being checked until COMMIT.
        Callers must therefore (re-)check state and balances *inside*
        the block. Nested blocks use a savepoint, so an inner failure
        rolls back only the inner work. Commits on success, rolls
        back on any error.
        """
        with self._lock:
            if self._txn_depth:
                savepoint = f"physiodesk_sp_{self._txn_depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                self._txn_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO {savepoint}")
                    self._conn.execute(f"RELEASE {savepoint}")
                    raise
                else:
                    self._conn.execute(f"RELEASE {savepoint}")
                finally:
                    self._txn_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._txn_depth = 1
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                try:
                    self._conn.execute("COMMIT")
                except BaseException:
                    # A deferred foreign-key violation surfaces at
                    # COMMIT with the transaction still active; roll
                    # it back so the connection is usable again.
                    self._conn.execute("ROLLBACK")
                    raise
            finally:
                self._txn_depth = 0

    def table_columns(self, table: str) -> list:
        """Return column metadata dicts for ``table`` (name/type/notnull/pk)."""
        if table not in TABLES:
            raise PhysioError(f"Unknown table: {table!r}")
        with self._lock:
            rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict:
        """Row count per table."""
        with self._lock:
            return {
                table: self._conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in TABLES
            }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
