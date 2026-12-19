"""SQLite storage for ChildcareDesk Pro.

A single :class:`Store` wraps one SQLite connection. The connection
uses autocommit mode (``isolation_level=None``) so transactions are
controlled explicitly through :meth:`Store.transaction`, which issues
``BEGIN IMMEDIATE`` for the outermost block and savepoints for nested
blocks. A re-entrant lock serializes access, so one store can be shared
by the threaded web server.

The table named ``groups`` is always quoted as ``"groups"`` in SQL.
Money columns are integer cents. Dates, times, and periods are stored
as ISO text exactly as validated by :mod:`childcaredesk.domain`.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .errors import ChildcareDeskError, ConflictError, ValidationError

SCHEMA_VERSION = 1

_DEFAULT_SETTINGS = (
    ("center_name", "My Childcare Center"),
    ("currency", "USD"),
    ("tax_bp", "0"),
    ("closing_time", "17:00"),
    ("late_grace_minutes", "10"),
    ("late_fee_per_15min_cents", "500"),
    ("document_warn_days", "30"),
)

# Column order in each CREATE TABLE follows the interface specification;
# CSV export/import relies on this order matching the table definition.
_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "groups" (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE,
        age_min_months INTEGER NOT NULL CHECK (age_min_months >= 0),
        age_max_months INTEGER NOT NULL
            CHECK (age_max_months >= age_min_months),
        capacity INTEGER NOT NULL CHECK (capacity > 0),
        ratio_children_per_staff INTEGER NOT NULL DEFAULT 8
            CHECK (ratio_children_per_staff > 0),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS staff (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'assistant'
            CHECK (role IN ('lead', 'assistant', 'cook', 'admin', 'other')),
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        certification_expiry TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS group_staff (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL REFERENCES "groups" (id),
        staff_id INTEGER NOT NULL REFERENCES staff (id),
        start_date TEXT NOT NULL DEFAULT '',
        end_date TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK (end_date = '' OR end_date >= start_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS guardians (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS children (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        first_name TEXT NOT NULL DEFAULT '',
        last_name TEXT NOT NULL DEFAULT '',
        date_of_birth TEXT NOT NULL DEFAULT '',
        group_id INTEGER REFERENCES "groups" (id),
        status TEXT NOT NULL DEFAULT 'waitlist'
            CHECK (status IN ('waitlist', 'enrolled', 'withdrawn', 'graduated')),
        enrollment_date TEXT NOT NULL DEFAULT '',
        allergies TEXT NOT NULL DEFAULT '',
        medical_notes TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS child_guardians (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        guardian_id INTEGER NOT NULL REFERENCES guardians (id),
        relationship TEXT NOT NULL DEFAULT '',
        is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
        can_pickup INTEGER NOT NULL DEFAULT 1 CHECK (can_pickup IN (0, 1)),
        emergency_order INTEGER NOT NULL DEFAULT 0
            CHECK (emergency_order >= 0),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (child_id, guardian_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tuition_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT COLLATE NOCASE NOT NULL UNIQUE,
        monthly_cents INTEGER NOT NULL CHECK (monthly_cents >= 0),
        registration_cents INTEGER NOT NULL DEFAULT 0
            CHECK (registration_cents >= 0),
        sibling_discount_bp INTEGER NOT NULL DEFAULT 0
            CHECK (sibling_discount_bp BETWEEN 0 AND 10000),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS child_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        plan_id INTEGER NOT NULL REFERENCES tuition_plans (id),
        start_date TEXT NOT NULL DEFAULT '',
        end_date TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK (end_date = '' OR end_date >= start_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        attendance_date TEXT NOT NULL DEFAULT '',
        check_in TEXT NOT NULL DEFAULT '',
        check_out TEXT NOT NULL DEFAULT '',
        picked_up_by_guardian_id INTEGER REFERENCES guardians (id),
        status TEXT NOT NULL DEFAULT 'present'
            CHECK (status IN
                ('present', 'checked_out', 'absent', 'sick', 'vacation')),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (child_id, attendance_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS charges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        period TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'other'
            CHECK (kind IN ('tuition', 'registration', 'late_fee',
                            'meal', 'activity', 'other')),
        description TEXT NOT NULL DEFAULT '',
        amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
        discount_cents INTEGER NOT NULL DEFAULT 0
            CHECK (discount_cents >= 0),
        tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
        total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
        paid_cents INTEGER NOT NULL DEFAULT 0 CHECK (paid_cents >= 0),
        due_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open'
            CHECK (status IN ('open', 'partially_paid', 'paid', 'voided')),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK (paid_cents <= total_cents)
    )
    """,
    # At most one live (non-voided) tuition charge per child and period.
    # Voiding a tuition charge frees the slot so it can be re-issued.
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_charges_tuition_unique
        ON charges (child_id, period)
        WHERE kind = 'tuition' AND period <> '' AND status <> 'voided'
    """,
    """
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        charge_id INTEGER NOT NULL REFERENCES charges (id),
        payment_date TEXT NOT NULL DEFAULT '',
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        method TEXT NOT NULL DEFAULT 'cash'
            CHECK (method IN ('cash', 'card', 'transfer', 'check', 'other')),
        reference TEXT NOT NULL DEFAULT '',
        voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS waitlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        desired_group_id INTEGER REFERENCES "groups" (id),
        applied_date TEXT NOT NULL DEFAULT '',
        priority INTEGER NOT NULL DEFAULT 0 CHECK (priority >= 0),
        status TEXT NOT NULL DEFAULT 'waiting'
            CHECK (status IN ('waiting', 'offered', 'accepted',
                              'declined', 'expired', 'withdrawn')),
        offer_expires TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        incident_date TEXT NOT NULL DEFAULT '',
        incident_time TEXT NOT NULL DEFAULT '',
        incident_type TEXT NOT NULL DEFAULT 'other'
            CHECK (incident_type IN ('injury', 'illness', 'behavior', 'other')),
        severity TEXT NOT NULL DEFAULT 'low'
            CHECK (severity IN ('low', 'medium', 'high')),
        description TEXT NOT NULL DEFAULT '',
        action_taken TEXT NOT NULL DEFAULT '',
        guardian_notified INTEGER NOT NULL DEFAULT 0
            CHECK (guardian_notified IN (0, 1)),
        reported_by_staff_id INTEGER REFERENCES staff (id),
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        document_type TEXT NOT NULL DEFAULT 'other'
            CHECK (document_type IN
                ('immunization', 'medical_form', 'consent', 'other')),
        title TEXT NOT NULL DEFAULT '',
        issued_date TEXT NOT NULL DEFAULT '',
        expiry_date TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        child_id INTEGER NOT NULL REFERENCES children (id),
        note_date TEXT NOT NULL DEFAULT '',
        nap_minutes INTEGER NOT NULL DEFAULT 0 CHECK (nap_minutes >= 0),
        meal_quality TEXT NOT NULL DEFAULT ''
            CHECK (meal_quality IN
                ('none', 'little', 'half', 'most', 'all', '')),
        mood TEXT NOT NULL DEFAULT ''
            CHECK (mood IN ('happy', 'calm', 'tired', 'upset', '')),
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (child_id, note_date)
    )
    """,
    # Lookup indexes for the common service/report queries.
    'CREATE INDEX IF NOT EXISTS idx_group_staff_group ON group_staff (group_id)',
    'CREATE INDEX IF NOT EXISTS idx_group_staff_staff ON group_staff (staff_id)',
    'CREATE INDEX IF NOT EXISTS idx_children_group ON children (group_id)',
    'CREATE INDEX IF NOT EXISTS idx_children_status ON children (status)',
    'CREATE INDEX IF NOT EXISTS idx_child_guardians_child '
    'ON child_guardians (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_child_guardians_guardian '
    'ON child_guardians (guardian_id)',
    'CREATE INDEX IF NOT EXISTS idx_child_plans_child ON child_plans (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_child_plans_plan ON child_plans (plan_id)',
    'CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance (attendance_date)',
    'CREATE INDEX IF NOT EXISTS idx_charges_child ON charges (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_charges_status_due '
    'ON charges (status, due_date)',
    'CREATE INDEX IF NOT EXISTS idx_charges_period ON charges (period)',
    'CREATE INDEX IF NOT EXISTS idx_payments_charge ON payments (charge_id)',
    'CREATE INDEX IF NOT EXISTS idx_payments_date ON payments (payment_date)',
    'CREATE INDEX IF NOT EXISTS idx_waitlist_status ON waitlist (status)',
    'CREATE INDEX IF NOT EXISTS idx_waitlist_child ON waitlist (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_incidents_child ON incidents (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_incidents_date ON incidents (incident_date)',
    'CREATE INDEX IF NOT EXISTS idx_documents_child ON documents (child_id)',
    'CREATE INDEX IF NOT EXISTS idx_documents_expiry ON documents (expiry_date)',
)


class Store:
    """One SQLite database connection with explicit transactions.

    ``path`` may be a filesystem path (``str`` or path-like) or
    ``":memory:"``. Parent directories of a file path are created.
    The schema is created and default settings are seeded on open;
    opening an existing database is idempotent and preserves data.
    """

    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(self, path):
        if path is None:
            raise ValidationError("database path is required")
        path_text = os.fspath(path)
        if isinstance(path_text, bytes):
            path_text = os.fsdecode(path_text)
        if not isinstance(path_text, str) or path_text.strip() == "":
            raise ValidationError("database path is required")
        self.path = path_text
        self.lock = threading.RLock()
        self._lock = self.lock
        self._transaction_depth = 0
        self._closed = False

        is_memory = path_text == ":memory:"
        if not is_memory:
            parent = os.path.dirname(os.path.abspath(path_text))
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(
            path_text,
            isolation_level=None,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        try:
            self._initialize(is_memory)
        except BaseException:
            self.conn.close()
            self._closed = True
            raise

    # -- setup -----------------------------------------------------------

    def _initialize(self, is_memory):
        with self.lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            if not is_memory:
                # WAL improves concurrent read/write behavior for the
                # threaded web server; it is unavailable for :memory:.
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = NORMAL")
            with self.transaction():
                for statement in _SCHEMA_STATEMENTS:
                    self.conn.execute(statement)
                self.conn.executemany(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    _DEFAULT_SETTINGS,
                )
                self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @property
    def connection(self):
        """The underlying sqlite3 connection (prefer the helpers)."""
        return self.conn

    # -- helpers -----------------------------------------------------------

    def _ensure_open(self):
        if self._closed:
            raise ChildcareDeskError("store is closed")

    def execute(self, sql, params=()):
        """Execute one statement and return the cursor.

        ``params`` may be a tuple/list for ``?`` placeholders or a dict
        for named placeholders. Use ``cursor.lastrowid`` after inserts.
        """
        with self.lock:
            self._ensure_open()
            return self.conn.execute(sql, params)

    def executemany(self, sql, seq_of_params):
        """Execute one statement for many parameter sets; return cursor."""
        with self.lock:
            self._ensure_open()
            return self.conn.executemany(sql, seq_of_params)

    def one(self, sql, params=()):
        """Return the first row as a plain dict, or ``None``."""
        with self.lock:
            self._ensure_open()
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def all(self, sql, params=()):
        """Return all rows as a list of plain dicts."""
        with self.lock:
            self._ensure_open()
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    # -- transactions ------------------------------------------------------

    @contextmanager
    def transaction(self):
        """Run the block in a transaction, rolling back on exception.

        The outermost block issues ``BEGIN IMMEDIATE`` and commits on
        success; nested blocks use savepoints, so an inner failure rolls
        back only the inner block when the outer block handles the
        exception and continues. The store lock is held for the whole
        block, serializing writers across threads.
        """
        with self.lock:
            self._ensure_open()
            depth = self._transaction_depth
            savepoint = None
            if depth == 0:
                try:
                    self.conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                        raise ConflictError(
                            "database is busy; please retry in a moment"
                        ) from exc
                    raise
            else:
                savepoint = f"childcaredesk_sp_{depth}"
                self.conn.execute(f"SAVEPOINT {savepoint}")
            self._transaction_depth = depth + 1
            try:
                yield self
            except BaseException:
                self._transaction_depth = depth
                if savepoint is None:
                    self.conn.execute("ROLLBACK")
                else:
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                self._transaction_depth = depth
                if savepoint is None:
                    self.conn.execute("COMMIT")
                else:
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")

    @contextmanager
    def read_snapshot(self):
        """Run reads against one consistent snapshot.

        Holds the store lock (serializing against in-process writers)
        and, at the outermost level, a deferred read transaction, so a
        concurrent writer in another process cannot tear multi-query
        totals. Inside an existing transaction this is a no-op wrapper.
        Read-only: do not write inside a snapshot (it ends in rollback).
        """
        with self.lock:
            self._ensure_open()
            if self._transaction_depth > 0:
                yield self
                return
            try:
                self.conn.execute("BEGIN")
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    raise ConflictError(
                        "database is busy; please retry in a moment"
                    ) from exc
                raise
            self._transaction_depth = 1
            try:
                yield self
            finally:
                self._transaction_depth = 0
                # Read-only: rollback ends the snapshot without writing.
                self.conn.execute("ROLLBACK")

    # -- lifecycle -----------------------------------------------------------

    def close(self):
        """Close the connection. Safe to call more than once."""
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self.conn.close()

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False
