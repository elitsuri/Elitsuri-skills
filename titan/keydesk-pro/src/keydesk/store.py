"""SQLite storage for KeyDesk Pro.

One file, foreign keys on, WAL journal. All access is serialized
through one re-entrant lock so web threads and the CLI can share a
Store safely. Service mutations run inside BEGIN IMMEDIATE
transactions: if the body raises, everything rolls back, so a
rejected operation never leaves half-written records and concurrent
payments can never over-collect a balance.

Sequence numbers (ticket, invoice, gift-card code, key-registry tag)
come from a ``counters`` high-water table that only ever moves
forward, so a number is never reissued — not after a void, a
cancellation, a disposal, or a restore of an older backup (restore
merges the high-water marks and remembers retired identifiers). A
corrupt or non-KeyDesk file is refused with a clear error instead of
being silently replaced.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 2
APP_MARKER = "keydesk-pro"

# Table -> column names (id first). Column types are inferred:
# *_cents / *_bps / *_id / known counters are INTEGER, the rest TEXT.
# Money is integer cents everywhere; flags are INTEGER 0/1.
TABLE_COLUMNS = {
    "settings": ("key", "value"),
    "counters": ("name", "value"),
    "retired_identifiers": ("id", "kind", "value"),
    "idempotency_keys": ("id", "key", "operation", "fingerprint",
                         "result_id", "created_at"),
    "customers": ("id", "name", "phone", "email", "address", "source",
                  "credit_limit_cents", "account_balance_cents",
                  "notes", "active", "created_at"),
    "staff": ("id", "name", "role", "email", "phone",
              "hourly_rate_cents", "piece_rate_bps", "commission_bps",
              "licence_number", "licence_expires_on",
              "insurance_expires_on", "notes", "active", "created_at"),
    "service_catalog": ("id", "code", "name", "category", "unit",
                        "price_cents", "turnaround_days", "notes",
                        "active", "created_at"),
    "inventory_items": ("id", "sku", "name", "category", "unit",
                        "keyway_profile", "restricted", "quantity",
                        "reorder_level", "cost_cents",
                        "retail_price_cents", "supplier", "notes",
                        "active", "created_at"),
    "stock_moves": ("id", "item_id", "delta", "balance_after",
                    "reason", "job_id", "retail_sale_id", "notes",
                    "created_at"),
    "master_systems": ("id", "code", "name", "customer_id",
                       "site_address", "levels", "restricted_blanks",
                       "notes", "active", "created_at"),
    "key_registry": ("id", "tag_code", "system_id", "level",
                     "key_code_ref", "holder_name", "holder_ref",
                     "status", "issued_on", "returned_on", "notes",
                     "created_at"),
    "jobs": ("id", "ticket_number", "customer_id", "kind", "status",
             "rush_level", "currency", "subtotal_cents",
             "surcharge_cents", "travel_fee_cents", "after_hours",
             "after_hours_cents", "after_hours_bps", "discount_cents", "discount_bps",
             "storage_fee_cents", "total_cents", "deposit_percent",
             "deposit_due_cents", "intake_on", "promised_on",
             "ready_on", "completed_on", "cancelled_on",
             "disposed_on", "storage_assessed_through", "rework_count",
             "qc_passed", "site_address", "key_type", "key_origin",
             "blank_sku", "lock_type", "cylinders_count",
             "master_system_id", "vin", "vehicle", "immobilizer_notes",
             "safe_type", "safe_opening_method", "callout_reason",
             "id_verified", "id_type", "id_last4",
             "authorization_note", "assigned_staff_id",
             "declared_value_cents", "notes", "created_at"),
    "job_lines": ("id", "job_id", "service_id", "service_code",
                  "category", "description", "unit", "quantity",
                  "unit_price_cents", "line_total_cents", "notes",
                  "created_at"),
    "code_records": ("id", "job_id", "key_type", "code_ref",
                     "code_value", "restricted", "notes",
                     "created_at"),
    "code_access_log": ("id", "code_record_id", "staff_id", "action",
                        "created_at"),
    "assignments": ("id", "job_id", "staff_id", "stage", "status",
                    "piece_rate_bps", "started_at", "finished_at",
                    "minutes", "notes", "created_at"),
    "shifts": ("id", "staff_id", "starts_at", "ends_at", "minutes",
               "hourly_rate_cents", "currency", "notes",
               "deleted_at", "created_at"),
    "qc_records": ("id", "job_id", "result", "staff_id", "notes",
                   "created_at"),
    "warnings": ("id", "job_id", "channel", "notes", "created_at"),
    "payments": ("id", "kind", "job_id", "retail_sale_id",
                 "customer_id", "gift_card_id", "amount_cents",
                 "method", "currency", "staff_id", "reference",
                 "idempotency_key", "commission_bps",
                 "created_at"),
    "refunds": ("id", "job_id", "retail_sale_id", "payment_id",
                "amount_cents", "method", "currency", "reason",
                "created_at"),
    "payouts": ("id", "kind", "claim_id", "gift_card_id",
                "amount_cents", "method", "currency", "reference",
                "created_at"),
    "invoices": ("id", "number", "kind", "job_id", "retail_sale_id",
                 "customer_id", "parent_invoice_id", "status",
                 "currency", "vat_bps", "net_cents", "vat_cents",
                 "gross_cents", "issued_on", "notes", "created_at"),
    "invoice_lines": ("id", "invoice_id", "description", "quantity",
                      "unit_price_cents", "line_total_cents"),
    "retail_sales": ("id", "customer_id", "status", "currency",
                     "subtotal_cents", "discount_cents",
                     "discount_bps", "total_cents", "staff_id",
                     "notes", "created_at"),
    "retail_sale_lines": ("id", "sale_id", "item_id", "description",
                          "quantity", "unit_price_cents",
                          "line_total_cents", "returned_quantity",
                          "refunded_cents"),
    "gift_cards": ("id", "code", "status", "currency",
                   "initial_cents", "balance_cents", "issued_on",
                   "expires_on", "notes", "created_at"),
    "gift_card_ledger": ("id", "gift_card_id", "kind", "delta_cents",
                         "balance_after_cents", "job_id",
                         "retail_sale_id", "notes", "created_at"),
    "claims": ("id", "job_id", "kind", "status", "currency",
               "claimed_cents", "approved_cents", "paid_cents",
               "cap_cents", "description", "created_at",
               "resolved_at"),
    "expenses": ("id", "category", "description", "amount_cents",
                 "currency", "spent_on", "notes", "deleted_at",
                 "created_at"),
}
TABLES = tuple(TABLE_COLUMNS)

_INT_COLUMNS = {"id", "value", "active", "quantity", "reorder_level",
                "delta", "balance_after", "levels", "restricted",
                "restricted_blanks", "deposit_percent", "rework_count",
                "qc_passed", "cylinders_count", "id_verified",
                "after_hours",
                "minutes", "result_id", "returned_quantity"}
_UNIQUE = {("service_catalog", "code"), ("inventory_items", "sku"),
           ("jobs", "ticket_number"), ("invoices", "number"),
           ("gift_cards", "code"), ("key_registry", "tag_code"),
           ("master_systems", "code"), ("settings", "key"),
           ("counters", "name"), ("idempotency_keys", "key")}
# Foreign keys: (table, column) -> referenced table (nullable).
_FOREIGN = {
    ("stock_moves", "item_id"): "inventory_items",
    ("stock_moves", "job_id"): "jobs",
    ("stock_moves", "retail_sale_id"): "retail_sales",
    ("master_systems", "customer_id"): "customers",
    ("key_registry", "system_id"): "master_systems",
    ("jobs", "customer_id"): "customers",
    ("jobs", "master_system_id"): "master_systems",
    ("jobs", "assigned_staff_id"): "staff",
    ("job_lines", "job_id"): "jobs",
    ("job_lines", "service_id"): "service_catalog",
    ("code_records", "job_id"): "jobs",
    ("code_access_log", "code_record_id"): "code_records",
    ("code_access_log", "staff_id"): "staff",
    ("assignments", "job_id"): "jobs",
    ("assignments", "staff_id"): "staff",
    ("shifts", "staff_id"): "staff",
    ("qc_records", "job_id"): "jobs",
    ("qc_records", "staff_id"): "staff",
    ("warnings", "job_id"): "jobs",
    ("payments", "job_id"): "jobs",
    ("payments", "retail_sale_id"): "retail_sales",
    ("payments", "customer_id"): "customers",
    ("payments", "gift_card_id"): "gift_cards",
    ("payments", "staff_id"): "staff",
    ("refunds", "job_id"): "jobs",
    ("refunds", "retail_sale_id"): "retail_sales",
    ("refunds", "payment_id"): "payments",
    ("payouts", "claim_id"): "claims",
    ("payouts", "gift_card_id"): "gift_cards",
    ("invoices", "job_id"): "jobs",
    ("invoices", "retail_sale_id"): "retail_sales",
    ("invoices", "customer_id"): "customers",
    ("invoices", "parent_invoice_id"): "invoices",
    ("invoice_lines", "invoice_id"): "invoices",
    ("retail_sales", "customer_id"): "customers",
    ("retail_sales", "staff_id"): "staff",
    ("retail_sale_lines", "sale_id"): "retail_sales",
    ("retail_sale_lines", "item_id"): "inventory_items",
    ("gift_card_ledger", "gift_card_id"): "gift_cards",
    ("gift_card_ledger", "job_id"): "jobs",
    ("gift_card_ledger", "retail_sale_id"): "retail_sales",
    ("claims", "job_id"): "jobs",
}


def _column_type(table, column):
    if column == "id":
        return "INTEGER PRIMARY KEY"
    if table == "settings" and column == "value":
        return "TEXT NOT NULL DEFAULT ''"
    if column in _INT_COLUMNS or column.endswith(
            ("_cents", "_bps", "_id", "_days")):
        base = "INTEGER NOT NULL DEFAULT 0"
    else:
        base = "TEXT NOT NULL DEFAULT ''"
    if (table, column) in _UNIQUE:
        base += " UNIQUE"
    ref = _FOREIGN.get((table, column))
    if ref:
        # Nullable reference: 0 means "none" in service dicts, so the
        # FK is enforced by the service layer / backup validation;
        # ON DELETE is never used (records are retired, not deleted).
        base = "INTEGER NOT NULL DEFAULT 0"
    return base


def _schema_sql():
    statements = []
    for table, columns in TABLE_COLUMNS.items():
        defs = ", ".join(f"{c} {_column_type(table, c)}"
                         for c in columns)
        extra = ""
        if table == "retired_identifiers":
            extra = ", UNIQUE(kind, value)"
        statements.append(
            f"CREATE TABLE IF NOT EXISTS {table} ({defs}{extra})")
    statements.append(
        "CREATE INDEX IF NOT EXISTS idx_jobs_customer "
        "ON jobs(customer_id)")
    statements.append(
        "CREATE INDEX IF NOT EXISTS idx_payments_job "
        "ON payments(job_id)")
    statements.append(
        "CREATE INDEX IF NOT EXISTS idx_ledger_card "
        "ON gift_card_ledger(gift_card_id)")
    return ";\n".join(statements) + ";"


class Store:
    """Serialized SQLite access with high-water sequence counters."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._depth = 0
        if path != ":memory:" and os.path.exists(path) \
                and os.path.getsize(path) > 0:
            self._check_existing(path)
        try:
            self._conn = sqlite3.connect(path, check_same_thread=False,
                                         isolation_level=None)
        except sqlite3.Error as exc:
            raise ValidationError(f"cannot open database: {exc}")
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_schema_sql())
            self._migrate()
            self._seed_settings()

    @staticmethod
    def _check_existing(path):
        with open(path, "rb") as handle:
            header = handle.read(16)
        if not header.startswith(b"SQLite format 3"):
            raise ValidationError(
                "database file is not a SQLite database; refusing to "
                "overwrite it")
        probe = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            names = {row[0] for row in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if names and "settings" not in names:
                raise ValidationError(
                    "database file is not a KeyDesk Pro database; "
                    "refusing to use it")
            if "settings" in names:
                row = probe.execute(
                    "SELECT value FROM settings WHERE key='app'"
                ).fetchone()
                if row is not None and row[0] != APP_MARKER:
                    raise ValidationError(
                        "database file belongs to another application; "
                        "refusing to use it")
        except sqlite3.DatabaseError as exc:
            raise ValidationError(f"database file is corrupt: {exc}")
        finally:
            probe.close()

    # Columns added after schema v1: (table, column, DDL default).
    # Legacy defaults: commission_bps -1 = "not snapshotted, fall
    # back to the staff member's current rate"; empty shift
    # currency = shop currency; empty deleted_at = not deleted.
    _ADDED_COLUMNS = (
        ("jobs", "after_hours_bps",
         "INTEGER NOT NULL DEFAULT 0"),
        ("payments", "commission_bps",
         "INTEGER NOT NULL DEFAULT -1"),
        ("shifts", "currency", "TEXT NOT NULL DEFAULT ''"),
        ("shifts", "deleted_at", "TEXT NOT NULL DEFAULT ''"),
        ("expenses", "deleted_at", "TEXT NOT NULL DEFAULT ''"),
    )

    def _migrate(self):
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key='schema_version'"
        ).fetchone()
        version = 0
        if row is not None:
            try:
                version = int(row[0])
            except (TypeError, ValueError):
                raise ValidationError(
                    "database schema_version is not a number; "
                    "refusing to use it")
        if version > SCHEMA_VERSION:
            raise ValidationError(
                "database was written by a newer version of "
                f"KeyDesk Pro (schema v{version}); refusing to "
                "use it")
        for table, column, ddl in self._ADDED_COLUMNS:
            existing = {r[1] for r in self._conn.execute(
                f"PRAGMA table_info({table})")}
            if column not in existing:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} "
                    f"{ddl}")
        if row is not None and version < SCHEMA_VERSION:
            self._conn.execute(
                "UPDATE settings SET value=? WHERE "
                "key='schema_version'", (str(SCHEMA_VERSION),))

    def _seed_settings(self):
        self._conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES "
            "('app', ?)", (APP_MARKER,))
        self._conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES "
            "('schema_version', ?)", (str(SCHEMA_VERSION),))
        for key, value in DEFAULT_SETTINGS.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) "
                "VALUES (?, ?)", (key, value))

    def close(self):
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE; nested calls join the outer transaction."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    # -- generic row access (table/column names are whitelisted) ------
    def insert(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
               f"({', '.join('?' * len(columns))})")
        cursor = self._conn.execute(
            sql, [values[c] for c in columns])
        return cursor.lastrowid

    def update(self, table, row_id, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        if not columns:
            return
        sql = (f"UPDATE {table} SET "
               + ", ".join(f"{c}=?" for c in columns)
               + " WHERE id=?")
        self._conn.execute(sql, [values[c] for c in columns]
                           + [row_id])

    def delete(self, table, row_id):
        self._conn.execute(f"DELETE FROM {table} WHERE id=?",
                           (row_id,))

    def get(self, table, row_id):
        row = self._conn.execute(
            f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        return dict(row) if row else None

    def find(self, table, **where):
        clauses, params = [], []
        for column, value in where.items():
            if column not in TABLE_COLUMNS[table]:
                raise ValidationError(f"unknown column {column}")
            clauses.append(f"{column}=?")
            params.append(value)
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY rowid"
        return [dict(r) for r in self._conn.execute(sql, params)]

    def find_one(self, table, **where):
        rows = self.find(table, **where)
        return rows[0] if rows else None

    def all(self, table):
        return self.find(table)

    def count(self, table):
        return self._conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # -- settings / counters / retired identifiers --------------------
    def setting(self, key, default=""):
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        self._conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)))

    def next_sequence(self, name):
        """Next high-water value; never reissued, even after restore."""
        self._conn.execute(
            "INSERT INTO counters(name, value) VALUES (?, 1) "
            "ON CONFLICT(name) DO UPDATE SET value=value+1", (name,))
        return self._conn.execute(
            "SELECT value FROM counters WHERE name=?",
            (name,)).fetchone()[0]

    def counter_value(self, name):
        row = self._conn.execute(
            "SELECT value FROM counters WHERE name=?",
            (name,)).fetchone()
        return row[0] if row else 0

    def raise_counter(self, name, value):
        self._conn.execute(
            "INSERT INTO counters(name, value) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET "
            "value=MAX(value, excluded.value)", (name, int(value)))

    def retire_identifier(self, kind, value):
        if value:
            self._conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers"
                "(kind, value) VALUES (?, ?)", (kind, str(value)))

    def is_retired(self, kind, value):
        return self._conn.execute(
            "SELECT 1 FROM retired_identifiers WHERE kind=? "
            "AND value=?", (kind, str(value))).fetchone() is not None

    def wipe(self):
        """Clear all business tables (used by validated restore)."""
        for table in reversed(TABLES):
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            self._conn.execute(f"DELETE FROM {table}")


_SEQUENCE_RE = re.compile(r"(\d+)$")


def sequence_suffix(value):
    match = _SEQUENCE_RE.search(str(value or ""))
    return int(match.group(1)) if match else 0
