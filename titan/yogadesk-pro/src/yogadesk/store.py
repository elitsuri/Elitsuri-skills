"""SQLite storage for YogaDesk Pro.

One file, foreign keys on, WAL journal, and every write runs inside
``BEGIN IMMEDIATE`` so two terminals on the same database cannot
interleave a half-finished booking, credit spend, or payment.
Validation reads happen inside that same transaction (see
``services._mutating``), so the checks that make a write valid are
serialized with the write itself.

A Store may be shared between threads (the dashboard): the connection
is opened with ``check_same_thread=False`` and every access is
serialized through one re-entrant lock.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS, PROP_KINDS
from .errors import ValidationError

SCHEMA_VERSION = 2

TABLES = (
    "settings", "members", "instructors", "instructor_specialties",
    "instructor_certs", "instructor_availability", "rooms", "plans",
    "memberships", "invoices", "payments", "credit_ledger",
    "timetable_slots", "class_sessions", "bookings", "waitlist",
    "private_sessions", "workshops", "workshop_tickets", "products",
    "sales", "sale_items", "prop_types", "rentals",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    birthdate TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'beginner',
    status TEXT NOT NULL DEFAULT 'active',
    health_flag INTEGER NOT NULL DEFAULT 0,
    health_notes TEXT NOT NULL DEFAULT '',
    waiver_signed INTEGER NOT NULL DEFAULT 0,
    waiver_expires TEXT NOT NULL DEFAULT '',
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_email TEXT NOT NULL DEFAULT '',
    guardian_phone TEXT NOT NULL DEFAULT '',
    emergency_name TEXT NOT NULL DEFAULT '',
    emergency_phone TEXT NOT NULL DEFAULT '',
    joined_on TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    pay_per_class_cents INTEGER NOT NULL DEFAULT 0,
    pay_percent_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructor_specialties (
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    specialty TEXT NOT NULL,
    PRIMARY KEY (instructor_id, specialty));
CREATE TABLE IF NOT EXISTS instructor_certs (
    id INTEGER PRIMARY KEY,
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    issued_on TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS instructor_availability (
    id INTEGER PRIMARY KEY,
    instructor_id INTEGER NOT NULL
        REFERENCES instructors(id) ON DELETE CASCADE,
    weekday INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL,
    mats INTEGER NOT NULL DEFAULT 0,
    reformers INTEGER NOT NULL DEFAULT 0,
    aerial_rigs INTEGER NOT NULL DEFAULT 0,
    heated INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    credits_included INTEGER NOT NULL DEFAULT 0,
    validity_days INTEGER NOT NULL DEFAULT 30,
    specialty_restriction TEXT NOT NULL DEFAULT '',
    level_restriction TEXT NOT NULL DEFAULT '',
    max_freeze_days INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    member_id INTEGER REFERENCES members(id),
    kind TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    subtotal_cents INTEGER NOT NULL,
    tax_rate_bps INTEGER NOT NULL DEFAULT 0,
    tax_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    issued_on TEXT NOT NULL,
    due_on TEXT NOT NULL DEFAULT '',
    membership_id INTEGER,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    status TEXT NOT NULL DEFAULT 'active',
    starts_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    credits_total INTEGER NOT NULL DEFAULT 0,
    credits_used INTEGER NOT NULL DEFAULT 0,
    invoice_id INTEGER REFERENCES invoices(id),
    freeze_started_on TEXT NOT NULL DEFAULT '',
    freeze_ends_on TEXT NOT NULL DEFAULT '',
    freeze_days_used INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    plan_kind TEXT NOT NULL DEFAULT '',
    plan_price_cents INTEGER NOT NULL DEFAULT 0,
    plan_credits_included INTEGER NOT NULL DEFAULT 0,
    plan_max_freeze_days INTEGER NOT NULL DEFAULT 0,
    plan_specialty_restriction TEXT NOT NULL DEFAULT '',
    plan_level_restriction TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL,
    paid_on TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY,
    membership_id INTEGER NOT NULL REFERENCES memberships(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    kind TEXT NOT NULL,
    delta INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    booking_id INTEGER,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS timetable_slots (
    id INTEGER PRIMARY KEY,
    weekday INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL,
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    class_type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'all_levels',
    capacity INTEGER NOT NULL,
    effective_from TEXT NOT NULL DEFAULT '',
    effective_to TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS class_sessions (
    id INTEGER PRIMARY KEY,
    slot_id INTEGER REFERENCES timetable_slots(id),
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    class_type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'all_levels',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    backfill INTEGER NOT NULL DEFAULT 0,
    pay_per_class_snapshot_cents INTEGER NOT NULL DEFAULT -1,
    pay_percent_snapshot_bps INTEGER NOT NULL DEFAULT -1,
    UNIQUE (slot_id, starts_at));
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    membership_id INTEGER REFERENCES memberships(id),
    credit_consumed INTEGER NOT NULL DEFAULT 0,
    value_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'booked',
    attendance TEXT NOT NULL DEFAULT 'pending',
    settlement TEXT NOT NULL DEFAULT '',
    fee_invoice_id INTEGER REFERENCES invoices(id),
    booked_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS bookings_one_active
    ON bookings(session_id, member_id) WHERE status = 'booked';
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    membership_id INTEGER REFERENCES memberships(id),
    status TEXT NOT NULL DEFAULT 'waiting',
    promoted_booking_id INTEGER REFERENCES bookings(id),
    created_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS waitlist_one_waiting
    ON waitlist(session_id, member_id) WHERE status = 'waiting';
CREATE TABLE IF NOT EXISTS private_sessions (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    focus TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    participants INTEGER NOT NULL DEFAULT 1,
    price_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'scheduled',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    backfill INTEGER NOT NULL DEFAULT 0,
    pay_per_class_snapshot_cents INTEGER NOT NULL DEFAULT -1,
    pay_percent_snapshot_bps INTEGER NOT NULL DEFAULT -1);
CREATE TABLE IF NOT EXISTS workshops (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    instructor_id INTEGER NOT NULL REFERENCES instructors(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    class_type TEXT NOT NULL DEFAULT 'hatha',
    level TEXT NOT NULL DEFAULT 'all_levels',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'scheduled',
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    backfill INTEGER NOT NULL DEFAULT 0,
    pay_per_class_snapshot_cents INTEGER NOT NULL DEFAULT -1,
    pay_percent_snapshot_bps INTEGER NOT NULL DEFAULT -1);
CREATE TABLE IF NOT EXISTS workshop_tickets (
    id INTEGER PRIMARY KEY,
    workshop_id INTEGER NOT NULL REFERENCES workshops(id),
    member_id INTEGER REFERENCES members(id),
    buyer_name TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    total_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'sold',
    invoice_id INTEGER REFERENCES invoices(id),
    sold_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    price_cents INTEGER NOT NULL,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    low_stock_qty INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY,
    member_id INTEGER REFERENCES members(id),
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
CREATE TABLE IF NOT EXISTS prop_types (
    kind TEXT PRIMARY KEY,
    total_qty INTEGER NOT NULL DEFAULT 0,
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    rental_cents INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS rentals (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    prop_kind TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    rented_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    returned_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    deposit_refunded_cents INTEGER NOT NULL DEFAULT 0,
    rental_invoice_id INTEGER REFERENCES invoices(id),
    fee_invoice_id INTEGER REFERENCES invoices(id),
    damage_notes TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_sessions_starts
    ON class_sessions(starts_at);
CREATE INDEX IF NOT EXISTS idx_bookings_member ON bookings(member_id);
CREATE INDEX IF NOT EXISTS idx_invoices_member ON invoices(member_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);
CREATE INDEX IF NOT EXISTS idx_ledger_membership
    ON credit_ledger(membership_id);
"""

_DEFAULT_PROPS = {
    "mat": (20, 2000, 500), "towel": (30, 1000, 300),
    "bolster": (10, 3000, 500), "blanket": (15, 2000, 300),
    "strap": (15, 1000, 200), "blocks": (20, 1500, 200),
    "wheel": (5, 3000, 500),
}


class Store:
    """Owns the SQLite connection and schema."""

    def __init__(self, path="yogadesk.db"):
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

    # Columns added after schema v1; migrated in place so an existing
    # studio database keeps working (and is never silently downgraded).
    _MIGRATIONS = {
        "memberships": (
            ("plan_kind", "TEXT NOT NULL DEFAULT ''"),
            ("plan_price_cents", "INTEGER NOT NULL DEFAULT 0"),
            ("plan_credits_included", "INTEGER NOT NULL DEFAULT 0"),
            ("plan_max_freeze_days", "INTEGER NOT NULL DEFAULT 0"),
            ("plan_specialty_restriction", "TEXT NOT NULL DEFAULT ''"),
            ("plan_level_restriction", "TEXT NOT NULL DEFAULT ''"),
        ),
        "class_sessions": (
            ("backfill", "INTEGER NOT NULL DEFAULT 0"),
            ("pay_per_class_snapshot_cents",
             "INTEGER NOT NULL DEFAULT -1"),
            ("pay_percent_snapshot_bps", "INTEGER NOT NULL DEFAULT -1"),
        ),
        "private_sessions": (
            ("backfill", "INTEGER NOT NULL DEFAULT 0"),
            ("pay_per_class_snapshot_cents",
             "INTEGER NOT NULL DEFAULT -1"),
            ("pay_percent_snapshot_bps", "INTEGER NOT NULL DEFAULT -1"),
        ),
        "workshops": (
            ("backfill", "INTEGER NOT NULL DEFAULT 0"),
            ("pay_per_class_snapshot_cents",
             "INTEGER NOT NULL DEFAULT -1"),
            ("pay_percent_snapshot_bps", "INTEGER NOT NULL DEFAULT -1"),
        ),
    }

    def _init_schema(self):
        try:
            version = self.conn.execute(
                "PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise ValidationError(
                f"Database file is corrupt or not a database: {exc}")
        if version > SCHEMA_VERSION:
            raise ValidationError(
                f"Database schema version {version} is newer than "
                f"this program supports ({SCHEMA_VERSION}); refusing "
                "to open (and downgrade) it.")
        try:
            self.conn.executescript(_SCHEMA)
            for table, columns in self._MIGRATIONS.items():
                existing = {r[1] for r in self.conn.execute(
                    f"PRAGMA table_info({table})")}
                for name, decl in columns:
                    if name not in existing:
                        self.conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN "
                            f"{name} {decl}")
            # Backfill enrollment-time plan snapshots for v1 rows.
            self.conn.execute(
                "UPDATE memberships SET "
                "plan_kind = (SELECT kind FROM plans "
                "WHERE plans.id = memberships.plan_id), "
                "plan_price_cents = (SELECT price_cents FROM plans "
                "WHERE plans.id = memberships.plan_id), "
                "plan_credits_included = (SELECT credits_included "
                "FROM plans WHERE plans.id = memberships.plan_id), "
                "plan_max_freeze_days = (SELECT max_freeze_days "
                "FROM plans WHERE plans.id = memberships.plan_id), "
                "plan_specialty_restriction = "
                "(SELECT specialty_restriction FROM plans "
                "WHERE plans.id = memberships.plan_id), "
                "plan_level_restriction = "
                "(SELECT level_restriction FROM plans "
                "WHERE plans.id = memberships.plan_id) "
                "WHERE plan_kind = ''")
            if version < SCHEMA_VERSION:
                self.conn.execute(
                    f"PRAGMA user_version = {SCHEMA_VERSION}")
        except sqlite3.DatabaseError as exc:
            raise ValidationError(
                f"Database file is corrupt or not a database: {exc}")
        with self.write():
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES (?, ?)", (key, value))
            for kind in PROP_KINDS:
                qty, deposit, rental = _DEFAULT_PROPS[kind]
                self.conn.execute(
                    "INSERT OR IGNORE INTO prop_types"
                    "(kind, total_qty, deposit_cents, rental_cents) "
                    "VALUES (?, ?, ?, ?)", (kind, qty, deposit, rental))

    @contextmanager
    def write(self):
        """A re-entrant BEGIN IMMEDIATE write transaction."""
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

    def table_columns(self, table):
        if table not in TABLES:
            raise ValidationError(f"Unknown table {table!r}.")
        return [r["name"] for r in
                self.all(f"PRAGMA table_info({table})")]

    def table_schema(self, table):
        """Column metadata: name, declared type, notnull, pk."""
        if table not in TABLES:
            raise ValidationError(f"Unknown table {table!r}.")
        return self.all(f"PRAGMA table_info({table})")

    def foreign_key_violations(self):
        return self.all("PRAGMA foreign_key_check")

    def integrity(self):
        with self._lock:
            rows = [r[0] for r in
                    self.conn.execute("PRAGMA integrity_check")]
        with self._lock:
            version = self.conn.execute(
                "PRAGMA user_version").fetchone()[0]
        return {"integrity_check": rows,
                "foreign_key_violations": self.foreign_key_violations(),
                "schema_version": version,
                "ok": rows == ["ok"] and
                not self.foreign_key_violations()}

    def replace_all(self, tables):
        """Replace every table's contents (backup restore).

        Caller validates shape/domains first. Foreign keys are
        switched off for the swap (the pragma is a no-op inside a
        transaction, so it is set before BEGIN), then checked inside
        the transaction; any violation rolls everything back.
        """
        with self._lock:
            self.conn.execute("PRAGMA foreign_keys = OFF")
            try:
                with self.write() as conn:
                    for table in reversed(TABLES):
                        conn.execute(f"DELETE FROM {table}")
                    for table in TABLES:
                        rows = tables.get(table, [])
                        if not rows:
                            continue
                        columns = self.table_columns(table)
                        placeholders = ", ".join("?" for _ in columns)
                        conn.executemany(
                            f"INSERT INTO {table} "
                            f"({', '.join(columns)}) "
                            f"VALUES ({placeholders})",
                            [[row.get(c) for c in columns]
                             for row in rows])
                    violations = [dict(r) for r in conn.execute(
                        "PRAGMA foreign_key_check")]
                    if violations:
                        raise ValidationError(
                            "Backup has broken references: "
                            f"{violations[:3]}")
            except sqlite3.IntegrityError as exc:
                raise ValidationError(
                    f"Backup violates database constraints: {exc}")
            finally:
                self.conn.execute("PRAGMA foreign_keys = ON")
