"""SQLite storage for DojoDesk Pro.

One file, foreign keys on, WAL journal. Every write runs inside
``BEGIN IMMEDIATE`` (see services._mutating) so two terminals cannot
interleave a half-finished booking, credit spend, stock sale or
payment. A Store may be shared between threads (the dashboard): the
connection uses check_same_thread=False and all access is serialized
through one re-entrant lock.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 2

TABLES = (
    "settings", "students", "instructors", "instructor_disciplines",
    "instructor_certs", "areas", "class_types", "plans",
    "memberships", "credit_ledger", "sessions", "bookings",
    "waitlist", "grading_exams", "grading_entries", "incidents",
    "products", "equipment", "equipment_loans", "invoices",
    "invoice_lines", "payments", "sales",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    date_of_birth TEXT NOT NULL DEFAULT '',
    discipline TEXT NOT NULL DEFAULT 'karate',
    rank TEXT NOT NULL DEFAULT 'white',
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_phone TEXT NOT NULL DEFAULT '',
    guardian_email TEXT NOT NULL DEFAULT '',
    medical_expires_on TEXT NOT NULL DEFAULT '',
    waiver_signed_on TEXT NOT NULL DEFAULT '',
    waiver_expires_on TEXT NOT NULL DEFAULT '',
    health_flags TEXT NOT NULL DEFAULT '[]',
    protective_gear INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    joined_on TEXT NOT NULL DEFAULT '',
    last_grading_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    rank TEXT NOT NULL DEFAULT 'black-1dan',
    status TEXT NOT NULL DEFAULT 'active',
    availability TEXT NOT NULL DEFAULT '{}',
    per_class_fee_cents INTEGER NOT NULL DEFAULT 0,
    revenue_share_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructor_disciplines (
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    discipline TEXT NOT NULL,
    PRIMARY KEY (instructor_id, discipline));
CREATE TABLE IF NOT EXISTS instructor_certs (
    id INTEGER PRIMARY KEY,
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    cert_type TEXT NOT NULL DEFAULT 'other',
    issued_on TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS areas (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    surface TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 20,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS class_types (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    discipline TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL,
    buffer_minutes INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    credit_cost INTEGER NOT NULL DEFAULT 1,
    min_rank TEXT NOT NULL DEFAULT '',
    min_age INTEGER NOT NULL DEFAULT 0,
    max_age INTEGER NOT NULL DEFAULT 0,
    required_certification TEXT NOT NULL DEFAULT '',
    is_sparring INTEGER NOT NULL DEFAULT 0,
    is_weapons INTEGER NOT NULL DEFAULT 0,
    is_throws INTEGER NOT NULL DEFAULT 0,
    is_grappling INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'pack',
    credits INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    valid_days INTEGER NOT NULL DEFAULT 365,
    freeze_allowance_days INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    student_id INTEGER REFERENCES students(id),
    issued_on TEXT NOT NULL DEFAULT '',
    due_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    subtotal_cents INTEGER NOT NULL DEFAULT 0,
    tax_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL
        REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'card',
    paid_on TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    credits_total INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    starts_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    freeze_allowance_days INTEGER NOT NULL DEFAULT 0,
    frozen_days_used INTEGER NOT NULL DEFAULT 0,
    frozen_since TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    class_type_id INTEGER REFERENCES class_types(id),
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'class',
    discipline TEXT NOT NULL DEFAULT '',
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    area_id INTEGER NOT NULL REFERENCES areas(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 20,
    price_cents INTEGER NOT NULL DEFAULT 0,
    credit_cost INTEGER NOT NULL DEFAULT 1,
    min_rank TEXT NOT NULL DEFAULT '',
    min_age INTEGER NOT NULL DEFAULT 0,
    max_age INTEGER NOT NULL DEFAULT 0,
    is_sparring INTEGER NOT NULL DEFAULT 0,
    is_weapons INTEGER NOT NULL DEFAULT 0,
    is_throws INTEGER NOT NULL DEFAULT 0,
    is_grappling INTEGER NOT NULL DEFAULT 0,
    required_certification TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    status TEXT NOT NULL DEFAULT 'confirmed',
    credits_used INTEGER NOT NULL DEFAULT 0,
    membership_id INTEGER REFERENCES memberships(id),
    invoice_id INTEGER REFERENCES invoices(id),
    checked_in_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS bookings_active_unique
    ON bookings(session_id, student_id)
    WHERE status IN ('confirmed', 'checked_in');
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY,
    membership_id INTEGER NOT NULL REFERENCES memberships(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    delta INTEGER NOT NULL,
    kind TEXT NOT NULL,
    booking_id INTEGER REFERENCES bookings(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    status TEXT NOT NULL DEFAULT 'waiting',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS grading_exams (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    discipline TEXT NOT NULL,
    target_rank TEXT NOT NULL DEFAULT '',
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    area_id INTEGER REFERENCES areas(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL DEFAULT '',
    duration_minutes INTEGER NOT NULL DEFAULT 120,
    fee_cents INTEGER NOT NULL DEFAULT 0,
    min_classes INTEGER NOT NULL DEFAULT 20,
    min_days_in_grade INTEGER NOT NULL DEFAULT 90,
    capacity INTEGER NOT NULL DEFAULT 30,
    status TEXT NOT NULL DEFAULT 'scheduled',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS grading_entries (
    id INTEGER PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES grading_exams(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    status TEXT NOT NULL DEFAULT 'registered',
    result TEXT NOT NULL DEFAULT '',
    from_rank TEXT NOT NULL DEFAULT '',
    to_rank TEXT NOT NULL DEFAULT '',
    certificate_no TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    created_at TEXT NOT NULL DEFAULT '',
    UNIQUE (exam_id, student_id));
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    student_id INTEGER REFERENCES students(id),
    session_id INTEGER REFERENCES sessions(id),
    occurred_at TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'minor',
    description TEXT NOT NULL,
    action_taken TEXT NOT NULL DEFAULT '',
    reported_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'gear',
    price_cents INTEGER NOT NULL DEFAULT 0,
    stock INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS equipment (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'gear',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'available',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS equipment_loans (
    id INTEGER PRIMARY KEY,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    loaned_on TEXT NOT NULL,
    due_on TEXT NOT NULL DEFAULT '',
    returned_on TEXT NOT NULL DEFAULT '',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    deposit_returned_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'on_loan',
    condition_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    student_id INTEGER REFERENCES students(id),
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'sold',
    created_at TEXT NOT NULL DEFAULT '');
"""


class Store:
    """Thread-safe SQLite store with immediate write transactions."""

    def __init__(self, path="dojodesk.db"):
        if not isinstance(path, str) or not path:
            raise ValidationError("database path must be a string")
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.RLock()
        self._txn_depth = 0
        try:
            self._conn = sqlite3.connect(path, check_same_thread=False,
                                         isolation_level=None)
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database at {path!r}: {exc}") from None
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            try:
                self._conn.executescript(_SCHEMA)
                self._migrate()
            except sqlite3.Error as exc:
                raise ValidationError(
                    f"cannot open database at {path!r}: {exc}"
                ) from None
            for key, value in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES (?, ?)", (key, value))
            self._conn.execute(
                "INSERT INTO settings(key, value) "
                "VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value", (str(SCHEMA_VERSION),))
            # Removed in schema v2 (was never wired to any behavior).
            self._conn.execute(
                "DELETE FROM settings WHERE key = "
                "'waitlist_promotion_hours'")

    def _migrate(self):
        """Add v2 columns to a v1 database in place (idempotent)."""
        additions = {
            "sessions": (
                ("max_age", "INTEGER NOT NULL DEFAULT 0"),
                ("is_sparring", "INTEGER NOT NULL DEFAULT 0"),
                ("is_weapons", "INTEGER NOT NULL DEFAULT 0"),
                ("is_throws", "INTEGER NOT NULL DEFAULT 0"),
                ("is_grappling", "INTEGER NOT NULL DEFAULT 0"),
                ("required_certification",
                 "TEXT NOT NULL DEFAULT ''"),
            ),
            "grading_exams": (
                ("ends_at", "TEXT NOT NULL DEFAULT ''"),
                ("duration_minutes",
                 "INTEGER NOT NULL DEFAULT 120"),
            ),
        }
        for table, cols in additions.items():
            existing = {r[1] for r in self._conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in cols:
                if name not in existing:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        # Backfill exam end times from the default duration.
        self._conn.execute(
            "UPDATE grading_exams SET ends_at = strftime("
            "'%Y-%m-%dT%H:%M:%S', starts_at, '+' || "
            "duration_minutes || ' minutes') WHERE ends_at = ''")

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE write transaction; rollback on error.

        Nested transactions (same thread) use a SAVEPOINT so composed
        operations such as demo seeding stay atomic: an inner failure
        rolls back only the inner writes, an outer failure everything.
        """
        with self._lock:
            if self._txn_depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
                self._txn_depth = 1
                try:
                    yield self._conn
                except BaseException:
                    self._txn_depth = 0
                    self._conn.execute("ROLLBACK")
                    raise
                else:
                    self._txn_depth = 0
                    self._conn.execute("COMMIT")
            else:
                name = f"nested_{self._txn_depth}"
                self._conn.execute(f"SAVEPOINT {name}")
                self._txn_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._txn_depth -= 1
                    self._conn.execute(f"ROLLBACK TO {name}")
                    self._conn.execute(f"RELEASE {name}")
                    raise
                else:
                    self._txn_depth -= 1
                    self._conn.execute(f"RELEASE {name}")

    @contextmanager
    def read(self):
        with self._lock:
            yield self._conn

    def close(self):
        with self._lock:
            self._conn.close()
