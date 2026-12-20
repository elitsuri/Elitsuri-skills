"""SQLite storage for DanceDesk Pro.

One file, foreign keys on, WAL journal, and every write runs inside
``BEGIN IMMEDIATE`` so two terminals on the same database cannot
interleave a half-finished booking, payment, or costume loan.
Validation reads happen inside that same transaction (see
``services._mutating``), so the checks that make a write valid are
serialized with the write itself.

A Store may be shared between threads (the dashboard): the
connection is opened with ``check_same_thread=False`` and every
access is serialized through one re-entrant lock, so a thread can
never observe or interleave another thread's half-finished
transaction on the shared connection.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 1

TABLES = (
    "settings", "students", "student_styles", "instructors",
    "instructor_styles", "studios", "plans", "enrollments", "invoices",
    "payments", "timetable_slots", "class_sessions", "makeup_credits",
    "bookings", "waitlist", "class_notes", "performances",
    "cast_assignments", "costume_items", "costume_loans",
    "costume_assignments", "products", "sales", "sale_items",
    "ticket_sales", "credit_adjustments",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    birthdate TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'beginner',
    status TEXT NOT NULL DEFAULT 'active',
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_email TEXT NOT NULL DEFAULT '',
    guardian_phone TEXT NOT NULL DEFAULT '',
    medical_notes TEXT NOT NULL DEFAULT '',
    waiver_signed INTEGER NOT NULL DEFAULT 0,
    waiver_expires TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS student_styles (
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    style TEXT NOT NULL,
    PRIMARY KEY (student_id, style));
CREATE TABLE IF NOT EXISTS instructors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructor_styles (
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    style TEXT NOT NULL,
    PRIMARY KEY (instructor_id, style));
CREATE TABLE IF NOT EXISTS studios (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL,
    floor_type TEXT NOT NULL DEFAULT 'marley',
    has_mirrors INTEGER NOT NULL DEFAULT 0,
    has_barre INTEGER NOT NULL DEFAULT 0,
    features TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    credits_included INTEGER NOT NULL DEFAULT 0,
    validity_days INTEGER NOT NULL DEFAULT 30,
    style_restriction TEXT NOT NULL DEFAULT '',
    level_restriction TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS enrollments (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    status TEXT NOT NULL DEFAULT 'active',
    starts_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    credits_total INTEGER NOT NULL DEFAULT 0,
    credits_used INTEGER NOT NULL DEFAULT 0,
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    student_id INTEGER REFERENCES students(id),
    kind TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    issued_on TEXT NOT NULL,
    due_on TEXT NOT NULL DEFAULT '',
    enrollment_id INTEGER REFERENCES enrollments(id),
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL,
    paid_on TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS timetable_slots (
    id INTEGER PRIMARY KEY,
    weekday INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL,
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    studio_id INTEGER NOT NULL REFERENCES studios(id),
    style TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT '',
    capacity INTEGER NOT NULL,
    is_pointe INTEGER NOT NULL DEFAULT 0,
    age_min INTEGER,
    age_max INTEGER,
    effective_from TEXT NOT NULL DEFAULT '',
    effective_to TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS class_sessions (
    id INTEGER PRIMARY KEY,
    slot_id INTEGER REFERENCES timetable_slots(id),
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    studio_id INTEGER NOT NULL REFERENCES studios(id),
    style TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'regular',
    level TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL,
    is_pointe INTEGER NOT NULL DEFAULT 0,
    age_min INTEGER,
    age_max INTEGER,
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '',
    choreography_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    UNIQUE (slot_id, starts_at));
CREATE TABLE IF NOT EXISTS makeup_credits (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    source_booking_id INTEGER,
    style_restriction TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'available',
    issued_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    used_booking_id INTEGER,
    reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    makeup_id INTEGER REFERENCES makeup_credits(id),
    credit_source TEXT NOT NULL DEFAULT 'enrollment',
    status TEXT NOT NULL DEFAULT 'booked',
    attendance TEXT NOT NULL DEFAULT 'pending',
    settlement TEXT NOT NULL DEFAULT '',
    fee_invoice_id INTEGER REFERENCES invoices(id),
    booked_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS bookings_one_active
    ON bookings(session_id, student_id) WHERE status = 'booked';
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    makeup_id INTEGER REFERENCES makeup_credits(id),
    status TEXT NOT NULL DEFAULT 'waiting',
    promoted_booking_id INTEGER REFERENCES bookings(id),
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS waitlist_one_waiting
    ON waitlist(session_id, student_id) WHERE status = 'waiting';
CREATE TABLE IF NOT EXISTS class_notes (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    student_id INTEGER REFERENCES students(id),
    note_type TEXT NOT NULL DEFAULT 'class',
    text TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS performances (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL,
    ticket_price_cents INTEGER NOT NULL DEFAULT 0,
    ticket_capacity INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS cast_assignments (
    id INTEGER PRIMARY KEY,
    performance_id INTEGER NOT NULL REFERENCES performances(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    role TEXT NOT NULL DEFAULT '',
    piece TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE (performance_id, student_id, piece));
CREATE TABLE IF NOT EXISTS costume_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    size TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1,
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    rental_cents INTEGER NOT NULL DEFAULT 0,
    condition TEXT NOT NULL DEFAULT 'good',
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS costume_loans (
    id INTEGER PRIMARY KEY,
    costume_id INTEGER NOT NULL REFERENCES costume_items(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    loaned_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    returned_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    deposit_refunded_cents INTEGER NOT NULL DEFAULT 0,
    rental_invoice_id INTEGER REFERENCES invoices(id),
    fee_invoice_id INTEGER REFERENCES invoices(id),
    damage_notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS costume_assignments (
    id INTEGER PRIMARY KEY,
    cast_assignment_id INTEGER NOT NULL
        REFERENCES cast_assignments(id) ON DELETE CASCADE,
    costume_id INTEGER NOT NULL REFERENCES costume_items(id),
    size TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE (cast_assignment_id, costume_id));
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'dancewear',
    price_cents INTEGER NOT NULL,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    low_stock_qty INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    student_id INTEGER REFERENCES students(id),
    buyer_name TEXT NOT NULL DEFAULT '',
    sold_on TEXT NOT NULL,
    total_cents INTEGER NOT NULL,
    invoice_id INTEGER REFERENCES invoices(id));
CREATE TABLE IF NOT EXISTS sale_items (
    id INTEGER PRIMARY KEY,
    sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ticket_sales (
    id INTEGER PRIMARY KEY,
    performance_id INTEGER NOT NULL REFERENCES performances(id),
    buyer_name TEXT NOT NULL DEFAULT '',
    student_id INTEGER REFERENCES students(id),
    quantity INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    total_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'sold',
    sold_on TEXT NOT NULL,
    invoice_id INTEGER REFERENCES invoices(id));
CREATE TABLE IF NOT EXISTS credit_adjustments (
    id INTEGER PRIMARY KEY,
    enrollment_id INTEGER NOT NULL REFERENCES enrollments(id),
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_sessions_starts
    ON class_sessions(starts_at);
CREATE INDEX IF NOT EXISTS idx_bookings_student ON bookings(student_id);
CREATE INDEX IF NOT EXISTS idx_invoices_student ON invoices(student_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);
"""


class Store:
    """Owns the SQLite connection and schema."""

    def __init__(self, path="dancedesk.db"):
        self.path = str(path)
        self._lock = threading.RLock()
        self._write_depth = 0
        if self.path != ":memory:":
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30.0,
                                    isolation_level=None,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def _init_schema(self):
        # executescript issues its own COMMIT first; schema DDL is
        # idempotent (IF NOT EXISTS), so that is safe here.
        self.conn.executescript(_SCHEMA)
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        with self.write():
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES (?, ?)", (key, value))

    @contextmanager
    def write(self):
        """A BEGIN IMMEDIATE write transaction.

        Re-entrant for the holding thread: a mutating service method
        that calls another mutating method joins the outer
        transaction instead of failing, and only the outermost exit
        commits (or rolls back on any exception). Other threads
        block on the lock until the transaction finishes; other
        connections block on SQLite's write lock (busy_timeout).
        """
        with self._lock:
            if self._write_depth:
                self._write_depth += 1
                try:
                    yield self.conn
                finally:
                    self._write_depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._write_depth = 1
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
            finally:
                self._write_depth = 0

    def close(self):
        with self._lock:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ------------------------------------------------------------ helpers
    def one(self, sql, params=()):
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def all(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def scalar(self, sql, params=(), default=0):
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            if row is None or row[0] is None:
                return default
            return row[0]

    def settings(self):
        out = dict(DEFAULT_SETTINGS)
        for row in self.all("SELECT key, value FROM settings"):
            out[row["key"]] = row["value"]
        return out

    def setting(self, key):
        return self.settings()[key]

    def table_rows(self, table):
        if table not in TABLES:
            raise ValidationError(f"Unknown table {table!r}.")
        return self.all(f"SELECT * FROM {table} ORDER BY rowid")

    def foreign_key_violations(self):
        return self.all("PRAGMA foreign_key_check")
