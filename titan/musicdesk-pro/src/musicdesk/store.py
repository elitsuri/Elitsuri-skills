"""SQLite storage for MusicDesk Pro (single local file, stdlib only).

Writes run inside BEGIN IMMEDIATE so overlap, credit, stock and
balance checks repeated inside the transaction cannot be doubled by
a race between the CLI and the web dashboard. Foreign keys enforced.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import (ATTENDANCE_STATUSES, ENROLLMENT_STATUSES,
                     INSTRUMENT_STATUSES, INVOICE_KINDS,
                     INVOICE_STATUSES, LESSON_KINDS, LESSON_STATUSES,
                     LEVELS, MAKEUP_STATUSES, PAYMENT_KINDS,
                     PAYMENT_METHODS, PLAN_KINDS, RENTAL_STATUSES,
                     SETTLEMENTS, STUDENT_STATUSES, parse_date,
                     parse_datetime, parse_time)
from .errors import MusicError, ValidationError

_NOW = "(strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))"

TABLES = (
    "settings", "students", "teachers", "rooms", "plans", "enrollments",
    "invoices", "payments", "recurring_slots", "recurring_slot_students",
    "lessons", "lesson_students", "makeup_credits", "credit_ledger",
    "practice_logs", "rental_instruments", "rentals", "products",
    "sales", "sale_lines",
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    guardian_name TEXT NOT NULL DEFAULT '',
    guardian_phone TEXT NOT NULL DEFAULT '',
    guardian_email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    instrument TEXT NOT NULL DEFAULT 'piano',
    level TEXT NOT NULL DEFAULT 'beginner',
    status TEXT NOT NULL DEFAULT 'active',
    birthdate TEXT, started_on TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS teachers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
    instruments TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    bio TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL DEFAULT 1,
    has_piano INTEGER NOT NULL DEFAULT 0,
    has_drums INTEGER NOT NULL DEFAULT 0,
    features TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'pack',
    instrument TEXT NOT NULL DEFAULT '',
    lessons_included INTEGER NOT NULL DEFAULT 4,
    lesson_minutes INTEGER NOT NULL DEFAULT 45,
    price_cents INTEGER NOT NULL DEFAULT 0,
    validity_days INTEGER NOT NULL DEFAULT 90,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS enrollments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    starts_on TEXT NOT NULL, expires_on TEXT NOT NULL,
    credits_total INTEGER NOT NULL, credits_remaining INTEGER NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    due_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    kind TEXT NOT NULL DEFAULT 'tuition',
    status TEXT NOT NULL DEFAULT 'open',
    issued_on TEXT NOT NULL, due_on TEXT NOT NULL,
    total_cents INTEGER NOT NULL DEFAULT 0,
    paid_cents INTEGER NOT NULL DEFAULT 0,
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER REFERENCES invoices(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    student_id INTEGER REFERENCES students(id),
    kind TEXT NOT NULL DEFAULT 'payment',
    method TEXT NOT NULL DEFAULT 'cash',
    amount_cents INTEGER NOT NULL,
    paid_on TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS recurring_slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    room_id INTEGER REFERENCES rooms(id),
    instrument TEXT NOT NULL DEFAULT 'piano',
    weekday INTEGER NOT NULL,
    start_time TEXT NOT NULL, end_time TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'private',
    capacity INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS recurring_slot_students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id INTEGER NOT NULL REFERENCES recurring_slots(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    UNIQUE(slot_id, student_id));
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    room_id INTEGER REFERENCES rooms(id),
    recurring_slot_id INTEGER REFERENCES recurring_slots(id),
    instrument TEXT NOT NULL DEFAULT 'piano',
    kind TEXT NOT NULL DEFAULT 'private',
    title TEXT NOT NULL DEFAULT '',
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '',
    practice_assignment TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT, cancelled_by TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancellation_fee_cents INTEGER NOT NULL DEFAULT 0,
    payroll_rate_cents INTEGER,
    cancellation_timely INTEGER,
    free_cancel_hours_snapshot INTEGER,
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS lesson_students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id INTEGER NOT NULL REFERENCES lessons(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    makeup_credit_id INTEGER REFERENCES makeup_credits(id),
    attendance TEXT NOT NULL DEFAULT 'pending',
    credit_consumed INTEGER NOT NULL DEFAULT 0,
    settlement TEXT NOT NULL DEFAULT '',
    settlement_makeup_credit_id INTEGER
        REFERENCES makeup_credits(id),
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(lesson_id, student_id));
CREATE TABLE IF NOT EXISTS makeup_credits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id),
    enrollment_id INTEGER REFERENCES enrollments(id),
    source_lesson_id INTEGER REFERENCES lessons(id),
    used_lesson_id INTEGER REFERENCES lessons(id),
    reason TEXT NOT NULL DEFAULT '',
    granted_on TEXT NOT NULL, expires_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'available',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id INTEGER REFERENCES enrollments(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    delta INTEGER NOT NULL, balance_after INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    lesson_id INTEGER REFERENCES lessons(id),
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS practice_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id),
    practiced_on TEXT NOT NULL,
    instrument TEXT NOT NULL DEFAULT 'piano',
    minutes INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW},
    UNIQUE(student_id, practiced_on, instrument));
CREATE TABLE IF NOT EXISTS rental_instruments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    instrument TEXT NOT NULL DEFAULT 'violin',
    serial TEXT NOT NULL DEFAULT '',
    condition TEXT NOT NULL DEFAULT 'good',
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    rent_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'available',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE UNIQUE INDEX IF NOT EXISTS idx_rental_serial
    ON rental_instruments(serial) WHERE serial <> '';
CREATE TABLE IF NOT EXISTS rentals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES rental_instruments(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    rented_on TEXT NOT NULL, due_on TEXT NOT NULL,
    returned_on TEXT,
    deposit_cents INTEGER NOT NULL DEFAULT 0,
    rent_cents INTEGER NOT NULL DEFAULT 0,
    late_fee_cents INTEGER NOT NULL DEFAULT 0,
    damage_fee_cents INTEGER NOT NULL DEFAULT 0,
    deposit_refund_cents INTEGER,
    deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
    deposit_applied_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    condition_out TEXT NOT NULL DEFAULT '',
    condition_in TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, sku TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'accessory',
    price_cents INTEGER NOT NULL DEFAULT 0,
    cost_cents INTEGER NOT NULL DEFAULT 0,
    stock_qty INTEGER NOT NULL DEFAULT 0,
    low_stock_qty INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS idx_products_sku
    ON products(sku) WHERE sku <> '';
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER REFERENCES students(id),
    sold_on TEXT NOT NULL,
    total_cents INTEGER NOT NULL DEFAULT 0,
    invoice_id INTEGER REFERENCES invoices(id),
    restocked INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT {_NOW});
CREATE TABLE IF NOT EXISTS sale_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL DEFAULT 0,
    line_total_cents INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_lessons_time ON lessons(starts_at, ends_at);
CREATE INDEX IF NOT EXISTS idx_lesson_students_student
    ON lesson_students(student_id);
CREATE INDEX IF NOT EXISTS idx_payments_paid_on ON payments(paid_on);
CREATE INDEX IF NOT EXISTS idx_practice_student
    ON practice_logs(student_id, practiced_on);
"""


class Store:
    def __init__(self, path="musicdesk.db"):
        self.path = path
        self._lock = threading.RLock()
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        try:
            self.conn = sqlite3.connect(path, check_same_thread=False,
                                        isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.executescript(SCHEMA)
            self._migrate()
        except sqlite3.Error as exc:
            raise MusicError(
                f"Cannot open database {path!r}: {exc}") from exc

    def _migrate(self):
        """Add columns introduced after v1 to an existing database."""
        additions = {
            "lessons": [
                ("payroll_rate_cents", "INTEGER"),
                ("cancellation_timely", "INTEGER"),
                ("free_cancel_hours_snapshot", "INTEGER")],
            "lesson_students": [
                ("settlement", "TEXT NOT NULL DEFAULT ''"),
                ("settlement_makeup_credit_id",
                 "INTEGER REFERENCES makeup_credits(id)")],
            "invoices": [
                ("deposit_cents", "INTEGER NOT NULL DEFAULT 0")],
            "rentals": [
                ("deposit_paid_cents",
                 "INTEGER NOT NULL DEFAULT 0"),
                ("deposit_applied_cents",
                 "INTEGER NOT NULL DEFAULT 0")],
            "sales": [("restocked", "INTEGER NOT NULL DEFAULT 0")],
        }
        for table, columns in additions.items():
            existing = {r[1] for r in self.conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @contextmanager
    def transaction(self):
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def query_one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql, params=()):
        with self.transaction() as conn:
            cur = conn.execute(sql, params)
            return cur.lastrowid

    def close(self):
        with self._lock:
            self.conn.close()

    def table_rows(self, table):
        if table not in TABLES:
            raise MusicError(f"Unknown table: {table}")
        if table == "settings":
            return self.query("SELECT * FROM settings ORDER BY key")
        return self.query(f"SELECT * FROM {table} ORDER BY id")

    def dump_all(self):
        """Dump every table inside one read transaction, so a
        concurrent write cannot produce a cross-table snapshot that
        mixes two moments (and then fails its own FK check)."""
        with self._lock:
            self.conn.execute("BEGIN")
            try:
                result = {}
                for table in TABLES:
                    order = "key" if table == "settings" else "id"
                    result[table] = [dict(r) for r in self.conn.execute(
                        f"SELECT * FROM {table} ORDER BY {order}")]
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")
            return result

    # ------------------------------------------------------ restore
    _ENUMS = {
        ("students", "status"): STUDENT_STATUSES,
        ("students", "level"): LEVELS,
        ("plans", "kind"): PLAN_KINDS,
        ("enrollments", "status"): ENROLLMENT_STATUSES,
        ("invoices", "kind"): INVOICE_KINDS,
        ("invoices", "status"): INVOICE_STATUSES,
        ("payments", "kind"): PAYMENT_KINDS,
        ("payments", "method"): PAYMENT_METHODS,
        ("lessons", "kind"): LESSON_KINDS,
        ("lessons", "status"): LESSON_STATUSES,
        ("recurring_slots", "kind"): LESSON_KINDS,
        ("lesson_students", "attendance"): ATTENDANCE_STATUSES,
        ("lesson_students", "settlement"): SETTLEMENTS,
        ("makeup_credits", "status"): MAKEUP_STATUSES,
        ("rental_instruments", "status"): INSTRUMENT_STATUSES,
        ("rentals", "status"): RENTAL_STATUSES,
        ("lessons", "cancelled_by"): ("", "student", "teacher",
                                      "school"),
    }
    _BOOL_COLS = {"active", "has_piano", "has_drums",
                  "credit_consumed", "restocked",
                  "cancellation_timely"}
    _DATE_COLS = {"birthdate", "started_on", "starts_on",
                  "expires_on", "due_on", "issued_on", "paid_on",
                  "granted_on", "practiced_on", "rented_on",
                  "returned_on"}
    _DATETIME_COLS = {"starts_at", "ends_at", "cancelled_at",
                      "created_at"}
    _TIME_COLS = {"start_time", "end_time"}
    # (min, max) for integer columns; None = unbounded on that side.
    _INT_RANGES = {
        "capacity": (1, 10000), "weekday": (0, 6),
        "credits_total": (1, None), "credits_remaining": (0, None),
        "lessons_included": (1, None), "lesson_minutes": (1, 480),
        "validity_days": (1, None), "minutes": (1, 1440),
        "qty": (1, None), "balance_after": (0, None),
        "free_cancel_hours_snapshot": (0, None),
    }

    def _validate_snapshot_row(self, table, row, columns):
        """Type/range/enum validation for one snapshot row.

        ``columns`` maps name -> (declared type, notnull, has default).
        Raises MusicError with a clean message on any problem.
        """
        def fail(msg):
            raise MusicError(
                f"Snapshot table {table}: {msg} (row {row!r:.200})")
        for col, (decl, notnull, has_default) in columns.items():
            if col not in row:
                if notnull and not has_default:
                    fail(f"missing required column {col!r}")
                continue
            value = row[col]
            if value is None:
                if notnull:
                    fail(f"column {col!r} must not be null")
                continue
            if decl == "INTEGER":
                if isinstance(value, bool) or not isinstance(value, int):
                    fail(f"column {col!r} must be an integer, "
                         f"got {value!r}")
                if col in self._BOOL_COLS and value not in (0, 1):
                    fail(f"column {col!r} must be 0 or 1")
                low, high = self._INT_RANGES.get(col, (None, None))
                if col.endswith("_cents") and col != "amount_cents":
                    low = 0 if low is None else low
                if col in ("hourly_rate_cents", "stock_qty",
                           "low_stock_qty", "payroll_rate_cents"):
                    low = 0
                if col == "id" or col.endswith("_id"):
                    low = 1
                if low is not None and value < low:
                    fail(f"column {col!r} must be at least {low}, "
                         f"got {value}")
                if high is not None and value > high:
                    fail(f"column {col!r} must be at most {high}, "
                         f"got {value}")
            else:  # TEXT
                if not isinstance(value, str):
                    fail(f"column {col!r} must be text, got {value!r}")
                if len(value) > 10000:
                    fail(f"column {col!r} is unreasonably long")
                enum = self._ENUMS.get((table, col))
                if enum is not None and value not in enum:
                    fail(f"column {col!r} must be one of "
                         f"{', '.join(repr(e) for e in enum)}, "
                         f"got {value!r}")
                if value and col in self._DATE_COLS:
                    try:
                        parse_date(value, col)
                    except ValidationError:
                        fail(f"column {col!r} is not an ISO date: "
                             f"{value!r}")
                if value and col in self._DATETIME_COLS:
                    try:
                        parse_datetime(value, col)
                    except ValidationError:
                        fail(f"column {col!r} is not an ISO datetime: "
                             f"{value!r}")
                if value and col in self._TIME_COLS:
                    try:
                        parse_time(value, col)
                    except ValidationError:
                        fail(f"column {col!r} is not HH:MM: {value!r}")
        # Cross-field invariants a corrupt snapshot must not break.
        if table == "enrollments":
            if row.get("credits_remaining", 0) > \
                    row.get("credits_total", 0):
                fail("credits_remaining exceeds credits_total")
            if row.get("expires_on", "") < row.get("starts_on", ""):
                fail("expires_on is before starts_on")
        if table == "invoices":
            if row.get("paid_cents", 0) > row.get("total_cents", 0):
                fail("paid_cents exceeds total_cents")
            if row.get("deposit_cents", 0) > row.get("total_cents", 0):
                fail("deposit_cents exceeds total_cents")
        if table == "payments":
            kind, amount = row.get("kind"), row.get("amount_cents", 0)
            if kind in ("refund", "deposit_refund") and amount > 0:
                fail(f"{kind} amount must not be positive")
            if kind in ("payment", "deposit_received",
                        "deposit_applied") and amount < 0:
                fail(f"{kind} amount must not be negative")
            if amount == 0:
                fail("payment amount must not be zero")
        if table == "lessons" and row.get("starts_at") and \
                row.get("ends_at"):
            minutes = (parse_datetime(row["ends_at"])
                       - parse_datetime(row["starts_at"])
                       ).total_seconds() / 60
            if not 10 <= minutes <= 480:
                fail("lesson duration must be 10-480 minutes")
        if table == "recurring_slots" and row.get("start_time") \
                and row.get("end_time"):
            start = parse_time(row["start_time"])
            end = parse_time(row["end_time"])
            minutes = (end.hour * 60 + end.minute) - \
                (start.hour * 60 + start.minute)
            if not 10 <= minutes <= 480:
                fail("slot duration must be 10-480 minutes")
            if row.get("kind") == "makeup":
                fail("a recurring slot cannot be kind 'makeup'")
        if table == "lesson_students" and row.get("enrollment_id") \
                and row.get("makeup_credit_id"):
            fail("a place cannot be funded by both an enrollment "
                 "and a make-up credit")
        if table == "rentals":
            if row.get("due_on", "") < row.get("rented_on", ""):
                fail("due_on is before rented_on")
            if row.get("returned_on") and \
                    row["returned_on"] < row.get("rented_on", ""):
                fail("returned_on is before rented_on")
            if "deposit_paid_cents" in row and \
                    (row.get("deposit_applied_cents") or 0) > \
                    (row.get("deposit_paid_cents") or 0):
                fail("deposit_applied exceeds deposit paid")
            refund = row.get("deposit_refund_cents")
            if refund is not None and "deposit_paid_cents" in row \
                    and refund > (row.get("deposit_paid_cents") or 0):
                fail("deposit refund exceeds deposit paid")
        if table == "makeup_credits" and \
                row.get("expires_on", "") < row.get("granted_on", ""):
            fail("expires_on is before granted_on")
        if table == "settings":
            from .domain import DEFAULT_SETTINGS
            if row.get("key") not in DEFAULT_SETTINGS:
                fail(f"unknown setting {row.get('key')!r}")

    def replace_all(self, data):
        """Replace every table's contents (snapshot restore), atomically.

        The snapshot must be complete (every table present), every
        value is type/range/enum validated before anything is
        deleted, column names are checked against the live schema so
        a hostile snapshot cannot inject SQL, foreign keys are
        checked before commit, and any sqlite error is wrapped in
        MusicError with the original data left intact.
        """
        if not isinstance(data, dict):
            raise MusicError("Snapshot 'tables' must be a JSON object.")
        unknown = set(data) - set(TABLES)
        if unknown:
            raise MusicError(
                f"Snapshot has unknown tables: {sorted(unknown)}")
        missing = set(TABLES) - set(data)
        if missing:
            raise MusicError(
                "Snapshot is incomplete; missing tables: "
                f"{sorted(missing)}. Refusing a partial restore "
                "that would delete the rest of the data.")
        schema = {}
        with self._lock:
            for table in TABLES:
                schema[table] = {
                    r[1]: ((r[2] or "TEXT").upper(), bool(r[3]),
                           r[4] is not None)
                    for r in self.conn.execute(
                        f"PRAGMA table_info({table})")}
        for table in TABLES:
            rows = data[table]
            if not isinstance(rows, list):
                raise MusicError(
                    f"Snapshot table {table} must be a list of rows.")
            for row in rows:
                if not isinstance(row, dict) or not row:
                    raise MusicError(
                        f"Snapshot table {table} has an empty row.")
                bad = [c for c in row if c not in schema[table]]
                if bad:
                    raise MusicError(
                        f"Snapshot table {table} has unknown "
                        f"columns: {bad}")
                self._validate_snapshot_row(table, row, schema[table])
        try:
            with self.transaction() as conn:
                conn.execute("PRAGMA defer_foreign_keys = ON")
                for table in reversed(TABLES):
                    conn.execute(f"DELETE FROM {table}")
                for table in TABLES:
                    for row in data[table]:
                        cols = list(row.keys())
                        placeholders = ",".join("?" * len(cols))
                        conn.execute(
                            f"INSERT INTO {table} ({','.join(cols)}) "
                            f"VALUES ({placeholders})",
                            [row[c] for c in cols])
                violations = conn.execute(
                    "PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise MusicError(
                        "Snapshot has broken references; "
                        "restore aborted.")
        except MusicError:
            raise
        except sqlite3.Error as exc:
            raise MusicError(
                f"Snapshot could not be restored ({exc}); "
                "existing data was left unchanged.") from exc
