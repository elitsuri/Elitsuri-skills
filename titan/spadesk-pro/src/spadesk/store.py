"""SQLite storage for SpaDesk Pro.

One file, foreign keys on, WAL journal, and every write runs inside
``BEGIN IMMEDIATE`` so two terminals on the same database cannot
interleave a half-finished booking, credit spend, stock sale, or
payment. Validation reads happen inside that same transaction (see
``services.SpaService._mutating``), so the checks that make a write
valid are serialized with the write itself.

A Store may be shared between threads (the dashboard): the connection
is opened with ``check_same_thread=False`` and every access is
serialized through one re-entrant lock.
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
    "settings", "clients", "therapists", "therapist_specialties",
    "therapist_certs", "rooms", "services", "addons", "package_plans",
    "client_packages", "credit_ledger", "appointments",
    "appointment_addons", "waitlist", "products", "gift_cards",
    "gift_card_ledger", "invoices", "invoice_lines", "payments",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    health_flags TEXT NOT NULL DEFAULT '[]',
    allergies TEXT NOT NULL DEFAULT '[]',
    pregnant INTEGER NOT NULL DEFAULT 0,
    consent_signed_on TEXT NOT NULL DEFAULT '',
    consent_expires_on TEXT NOT NULL DEFAULT '',
    emergency_name TEXT NOT NULL DEFAULT '',
    emergency_phone TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS therapists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    availability TEXT NOT NULL DEFAULT '{}',
    per_treatment_fee_cents INTEGER NOT NULL DEFAULT 0,
    revenue_share_bps INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS therapist_specialties (
    therapist_id INTEGER NOT NULL
        REFERENCES therapists(id) ON DELETE CASCADE,
    specialty TEXT NOT NULL,
    PRIMARY KEY (therapist_id, specialty));
CREATE TABLE IF NOT EXISTS therapist_certs (
    id INTEGER PRIMARY KEY,
    therapist_id INTEGER NOT NULL
        REFERENCES therapists(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    cert_type TEXT NOT NULL DEFAULT '',
    issued_on TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    room_type TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    duration_minutes INTEGER NOT NULL,
    buffer_minutes INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    credit_cost INTEGER NOT NULL DEFAULT 1,
    required_specialty TEXT NOT NULL DEFAULT '',
    required_certification TEXT NOT NULL DEFAULT '',
    room_type TEXT NOT NULL DEFAULT '',
    contraindicated_flags TEXT NOT NULL DEFAULT '[]',
    is_couples INTEGER NOT NULL DEFAULT 0,
    is_prenatal INTEGER NOT NULL DEFAULT 0,
    is_heat INTEGER NOT NULL DEFAULT 0,
    is_deep_pressure INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS addons (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL DEFAULT 0,
    allergen_tags TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS package_plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    credits INTEGER NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    valid_days INTEGER NOT NULL DEFAULT 365,
    freeze_allowance_days INTEGER NOT NULL DEFAULT 0,
    intro_only INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS client_packages (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    plan_id INTEGER NOT NULL REFERENCES package_plans(id),
    credits_total INTEGER NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    starts_on TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    freeze_allowance_days INTEGER NOT NULL DEFAULT 0,
    frozen_days_used INTEGER NOT NULL DEFAULT 0,
    frozen_since TEXT NOT NULL DEFAULT '',
    invoice_id INTEGER REFERENCES invoices(id),
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY,
    client_package_id INTEGER NOT NULL
        REFERENCES client_packages(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    delta INTEGER NOT NULL,
    kind TEXT NOT NULL,
    appointment_id INTEGER REFERENCES appointments(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    partner_client_id INTEGER REFERENCES clients(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    therapist_id INTEGER NOT NULL REFERENCES therapists(id),
    therapist2_id INTEGER REFERENCES therapists(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    buffer_end_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',
    service_price_cents INTEGER NOT NULL DEFAULT 0,
    addons_cents INTEGER NOT NULL DEFAULT 0,
    credits_used INTEGER NOT NULL DEFAULT 0,
    invoice_id INTEGER REFERENCES invoices(id),
    therapist_fee_cents INTEGER,
    therapist_share_bps INTEGER,
    therapist2_fee_cents INTEGER,
    therapist2_share_bps INTEGER,
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancel_outcome TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS appointment_addons (
    appointment_id INTEGER NOT NULL
        REFERENCES appointments(id) ON DELETE CASCADE,
    addon_id INTEGER NOT NULL REFERENCES addons(id),
    price_cents INTEGER NOT NULL DEFAULT 0,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (appointment_id, addon_id));
CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    partner_client_id INTEGER REFERENCES clients(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    preferred_therapist_id INTEGER REFERENCES therapists(id),
    earliest_at TEXT NOT NULL,
    latest_at TEXT NOT NULL,
    use_credit INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'waiting',
    promoted_appointment_id INTEGER REFERENCES appointments(id),
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL DEFAULT 0,
    stock INTEGER NOT NULL DEFAULT 0,
    low_stock_threshold INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    initial_cents INTEGER NOT NULL,
    balance_cents INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    expires_on TEXT NOT NULL DEFAULT '',
    purchaser_client_id INTEGER REFERENCES clients(id),
    recipient_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS gift_card_ledger (
    id INTEGER PRIMARY KEY,
    gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    delta_cents INTEGER NOT NULL,
    kind TEXT NOT NULL,
    invoice_id INTEGER REFERENCES invoices(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    client_id INTEGER REFERENCES clients(id),
    kind TEXT NOT NULL DEFAULT 'other',
    ref_id INTEGER,
    net_cents INTEGER NOT NULL DEFAULT 0,
    tax_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    tax_rate_bps INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    issued_at TEXT NOT NULL DEFAULT '',
    due_on TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL
        REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    unit_net_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'cash',
    kind TEXT NOT NULL DEFAULT 'payment',
    gift_card_id INTEGER REFERENCES gift_cards(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_appt_start ON appointments(starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_therapist
    ON appointments(therapist_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_room
    ON appointments(room_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appt_client
    ON appointments(client_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_ledger_pkg
    ON credit_ledger(client_package_id);
CREATE INDEX IF NOT EXISTS idx_waitlist_status
    ON waitlist(status, id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice
    ON payments(invoice_id);
CREATE INDEX IF NOT EXISTS idx_invoices_client
    ON invoices(client_id, status);
"""

# Tables whose rows reference invoices/appointments; schema creation
# order above is fine for SQLite (FK targets need not pre-exist).


class Store:
    def __init__(self, path="spadesk.db"):
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.RLock()
        try:
            self.conn = sqlite3.connect(path, check_same_thread=False,
                                        timeout=30.0,
                                        isolation_level=None)
        except sqlite3.Error as exc:
            raise ValidationError(
                f"Cannot open database {path!r}: {exc}") from exc
        self.conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                self.conn.execute("PRAGMA foreign_keys=ON")
                self.conn.execute("PRAGMA busy_timeout=30000")
                if path != ":memory:":
                    self.conn.execute("PRAGMA journal_mode=WAL")
                self._init_schema()
        except ValidationError:
            self.conn.close()
            raise
        except sqlite3.Error as exc:
            self.conn.close()
            raise ValidationError(
                f"Database {path!r} is corrupt or not a SpaDesk "
                f"database: {exc}") from exc

    def _init_schema(self):
        row = self.conn.execute("PRAGMA user_version").fetchone()
        version = row[0] if row else 0
        if version > SCHEMA_VERSION:
            raise ValidationError(
                f"Database schema version {version} is newer than this "
                f"software supports ({SCHEMA_VERSION}).")
        self.conn.executescript(_SCHEMA)
        self._migrate_columns()
        for key, value in DEFAULT_SETTINGS.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (key, value))
        self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    # Columns added after schema v1; existing databases are upgraded
    # in place, fresh ones already have them from _SCHEMA.
    _ADDED_COLUMNS = {
        "therapist_certs": (
            ("cert_type", "TEXT NOT NULL DEFAULT ''"),),
        "package_plans": (
            ("intro_only", "INTEGER NOT NULL DEFAULT 0"),),
        "appointments": (
            ("therapist_fee_cents", "INTEGER"),
            ("therapist_share_bps", "INTEGER"),
            ("therapist2_fee_cents", "INTEGER"),
            ("therapist2_share_bps", "INTEGER")),
        "waitlist": (
            ("partner_client_id",
             "INTEGER REFERENCES clients(id)"),),
    }

    def _migrate_columns(self):
        for table, columns in self._ADDED_COLUMNS.items():
            existing = {r[1] for r in self.conn.execute(
                f"PRAGMA table_info({table})").fetchall()}
            for name, decl in columns:
                if name not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE ... COMMIT, rolling back on any error."""
        with self._lock:
            if self.conn.in_transaction:
                # Nested use joins the outer transaction; the service
                # layer never relies on partial commit.
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    @contextmanager
    def read(self):
        with self._lock:
            yield self.conn

    def integrity_check(self):
        with self._lock:
            rows = self.conn.execute("PRAGMA integrity_check").fetchall()
            fk = self.conn.execute("PRAGMA foreign_key_check").fetchall()
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        messages = [r[0] for r in rows]
        return {
            "ok": messages == ["ok"] and not fk,
            "integrity": messages,
            "foreign_key_violations": [list(r) for r in fk],
            "schema_version": version,
        }

    def table_columns(self, conn, table):
        if table not in TABLES:
            raise ValidationError(f"Unknown table {table!r}.")
        return [r[1] for r in conn.execute(
            f"PRAGMA table_info({table})").fetchall()]

    def close(self):
        with self._lock:
            self.conn.close()
