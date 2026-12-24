"""SQLite storage for BikeDesk Pro.

One file, WAL journal.  All access is serialized through one
re-entrant lock so web threads and the CLI can share a Store safely.
Service mutations run inside BEGIN IMMEDIATE transactions: if the
body raises, everything rolls back, so a rejected operation never
leaves half-written records and concurrent payments can never
over-collect a balance.

Sequence numbers (bike tag, job ticket, invoice, credit note,
gift-card code) come from a ``counters`` high-water table that only
ever moves forward, so a number is never reissued -- not after a
void, a cancellation, a disposal, or a restore of an older backup
(restore merges the high-water marks and remembers retired
identifiers).  A corrupt or foreign file is refused instead of
being silently replaced.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS, normalize_identifier
from .errors import ValidationError

SCHEMA_VERSION = 2
APP_MARKER = "bikedesk-pro"

TABLE_COLUMNS = {
    "settings": ("key", "value"),
    "counters": ("name", "value"),
    "retired_identifiers": ("id", "kind", "value"),
    "idempotency_keys": ("id", "key", "operation", "fingerprint",
                         "result_id", "created_at"),
    "customers": ("id", "name", "phone", "email", "address",
                  "credit_limit_cents", "currency", "notes", "active",
                  "created_at"),
    "staff": ("id", "name", "role", "email", "phone",
              "hourly_rate_cents", "piece_rate_cents", "commission_bps",
              "currency", "certification", "certification_expires_on",
              "notes", "active", "created_at"),
    "labor_catalog": ("id", "code", "name", "job_kind", "pricing",
                      "flat_cents", "hourly_cents", "default_minutes",
                      "currency", "notes", "active", "created_at"),
    "parts": ("id", "sku", "name", "category", "stock", "reorder_point",
              "cost_cents", "price_cents", "currency", "supplier",
              "notes", "active", "created_at"),
    "stock_moves": ("id", "part_id", "delta", "balance_after", "reason",
                    "ref_type", "ref_id", "notes", "created_at"),
    "bikes": ("id", "tag_code", "customer_id", "serial_number",
              "serial_norm", "brand", "model", "bike_type",
              "frame_size_cm_x10", "wheel_size", "color", "model_year",
              "declared_value_cents", "currency", "condition_grade",
              "condition_report", "photo_refs", "status",
              "next_service_due", "notes", "active", "created_at"),
    "jobs": ("id", "ticket_number", "customer_id", "bike_id", "kind",
             "status", "hold_from", "currency", "estimate_cents",
             "approved_cents", "estimate_approved", "deposit_percent",
             "deposit_due_cents", "labor_cents", "parts_cents",
             "storage_cents", "total_cents", "intake_on", "promised_on",
             "diagnosed_on", "ready_on", "delivered_on", "cancelled_on",
             "unclaimed_on", "disposed_on", "rework_count", "qc_epoch",
             "reached_repair", "write_off_cents",
             "frozen_declared_cents", "frozen_declared_currency",
             "claim_cap_multiplier_bps", "assigned_staff_id",
             "next_service_days", "free_storage_days",
             "disposal_notice_days", "disposal_min_warnings",
             "disposal_grace_days", "qc_min_checks",
             "estimate_approved_by", "notes", "created_at"),
    "job_lines": ("id", "job_id", "service_id", "service_code",
                  "description", "pricing", "quantity", "minutes",
                  "unit_price_cents", "line_total_cents", "notes",
                  "created_at"),
    "job_parts": ("id", "job_id", "part_id", "sku", "description",
                  "quantity", "unit_price_cents", "unit_cost_cents",
                  "line_total_cents", "returned_quantity", "notes",
                  "created_at"),
    "qc_checks": ("id", "job_id", "staff_id", "logged_on", "epoch",
                  "brakes_ok", "gears_ok", "wheels_ok", "torque_ok",
                  "test_ride_ok", "safety_score", "passed",
                  "threshold_min_score", "notes", "created_at"),
    "assignments": ("id", "job_id", "staff_id", "stage", "status",
                    "piece_rate_cents", "currency", "is_rework",
                    "started_on", "finished_on", "minutes", "notes",
                    "created_at"),
    "shifts": ("id", "staff_id", "work_date", "start_minute",
               "end_minute", "minutes", "hourly_rate_cents",
               "currency", "notes", "active", "created_at"),
    "payments": ("id", "kind", "target_type", "target_id",
                 "customer_id", "gift_card_id", "amount_cents",
                 "method", "currency", "staff_id", "commission_bps",
                 "reference", "idempotency_key", "created_on",
                 "created_at"),
    "gift_cards": ("id", "code", "code_norm", "status", "currency",
                   "initial_cents", "balance_cents", "issued_on",
                   "expires_on", "notes", "created_at"),
    "gift_ledger": ("id", "gift_card_id", "kind", "delta_cents",
                    "balance_after_cents", "target_type", "target_id",
                    "notes", "created_at"),
    "invoices": ("id", "number", "kind", "target_type", "target_id",
                 "customer_id", "parent_invoice_id", "status",
                 "currency", "vat_bps", "net_cents", "vat_cents",
                 "gross_cents", "issued_on", "notes", "created_at"),
    "sales": ("id", "customer_id", "status", "currency",
              "subtotal_cents", "discount_cents", "total_cents",
              "returned_cents", "staff_id", "notes", "created_on",
              "created_at"),
    "sale_lines": ("id", "sale_id", "part_id", "sku", "description",
                   "quantity", "unit_price_cents", "line_total_cents",
                   "net_cents", "returned_quantity", "returned_cents",
                   "created_at"),
    "claims": ("id", "job_id", "bike_id", "kind", "status", "currency",
               "claimed_cents", "approved_cents", "paid_cents",
               "cap_cents", "frozen_declared_cents", "multiplier_bps",
               "description", "created_at", "resolved_on"),
    "storage_fees": ("id", "job_id", "as_of", "days_charged",
                     "fee_cents_per_day", "amount_cents",
                     "created_at"),
    "warnings": ("id", "job_id", "channel", "warned_on", "notes",
                 "created_at"),
    "reminders": ("id", "bike_id", "customer_id", "kind", "due_date",
                  "status", "notes", "completed_on", "created_at"),
    "expenses": ("id", "category", "description", "amount_cents",
                 "currency", "spent_on", "vendor", "notes", "active",
                 "created_at"),
}
TABLES = tuple(TABLE_COLUMNS)

_INT_COLUMNS = {
    "id", "value", "active", "result_id", "stock", "reorder_point",
    "delta", "balance_after", "frame_size_cm_x10", "model_year",
    "estimate_approved", "deposit_percent", "rework_count", "qc_epoch",
    "reached_repair", "next_service_days", "quantity", "minutes",
    "returned_quantity", "epoch", "brakes_ok", "gears_ok", "wheels_ok",
    "torque_ok", "test_ride_ok", "safety_score", "passed",
    "threshold_min_score", "is_rework", "start_minute", "end_minute",
    "default_minutes", "days_charged", "fee_cents_per_day",
    "disposal_min_warnings", "qc_min_checks",
}
_UNIQUE = {("labor_catalog", "code"), ("parts", "sku"),
           ("jobs", "ticket_number"), ("invoices", "number"),
           ("gift_cards", "code"), ("bikes", "tag_code"),
           ("settings", "key"), ("counters", "name"),
           ("idempotency_keys", "key")}


def _column_type(table, column):
    if column == "id":
        return "INTEGER PRIMARY KEY"
    if table == "settings" and column == "value":
        return "TEXT NOT NULL DEFAULT ''"
    if is_int_column(table, column):
        base = "INTEGER NOT NULL DEFAULT 0"
    else:
        base = "TEXT NOT NULL DEFAULT ''"
    if (table, column) in _UNIQUE:
        base += " UNIQUE"
    return base


def is_int_column(table, column):
    if column == "id":
        return True
    if table in ("settings", "retired_identifiers"):
        return False
    return column in _INT_COLUMNS or column.endswith(
        ("_cents", "_bps", "_id", "_days"))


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
    return ";\n".join(statements) + ";"


def _index_sql():
    statements = []
    for idx, sql in (
            ("idx_jobs_customer", "jobs(customer_id)"),
            ("idx_jobs_bike", "jobs(bike_id)"),
            ("idx_bikes_customer", "bikes(customer_id)"),
            ("idx_payments_target", "payments(target_type, target_id)"),
            ("idx_ledger_card", "gift_ledger(gift_card_id)"),
            ("idx_qc_job", "qc_checks(job_id)"),
            ("idx_moves_part", "stock_moves(part_id)")):
        statements.append(
            f"CREATE INDEX IF NOT EXISTS {idx} ON {sql}")
    return ";\n".join(statements) + ";"


class Store:
    """Serialized SQLite access with high-water sequence counters."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._depth = 0
        if path != ":memory:":
            self._check_existing(path)
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(_schema_sql())
            self._migrate()
            self.conn.executescript(_index_sql())
            self._seed_settings()
            self.conn.execute(
                "UPDATE settings SET value = ? WHERE "
                "key = 'schema_version'", (str(SCHEMA_VERSION),))
            self.conn.commit()

    @staticmethod
    def _check_existing(path):
        """Refuse a corrupt or foreign file; never silently replace."""
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return
        try:
            probe = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
                names = {r[0] for r in rows}
                if names and "settings" not in names:
                    raise ValidationError(
                        "database file is not a BikeDesk Pro database")
                if "settings" in names:
                    marker = probe.execute(
                        "SELECT value FROM settings WHERE key='app_marker'"
                    ).fetchone()
                    if marker is not None and marker[0] != APP_MARKER:
                        raise ValidationError(
                            "database file belongs to another application")
            finally:
                probe.close()
        except sqlite3.DatabaseError:
            raise ValidationError(
                "database file is corrupt or not a SQLite database")

    def _migrate(self):
        """Bring an older database file up to the current schema.

        Schema 1 stored ``storage_fees.fee_cents_per_day`` in a TEXT
        column (so the rate came back as a string and backups would
        not restore) and had no frozen storage/disposal/QC policy or
        estimate approver on jobs; identifier normalization also
        folded only a purely numeric tail, so stored normalized
        forms may carry padding before a trailing letter.  All of
        that is repaired in place; frozen policy for pre-existing
        jobs is backfilled from the current settings, the best
        record available for them.
        """
        columns = {row[1]: row[2] for row in self.conn.execute(
            "PRAGMA table_info(jobs)")}
        defaults = {
            "free_storage_days": DEFAULT_SETTINGS["free_storage_days"],
            "disposal_notice_days":
                DEFAULT_SETTINGS["disposal_notice_days"],
            "disposal_min_warnings":
                DEFAULT_SETTINGS["disposal_min_warnings"],
            "disposal_grace_days":
                DEFAULT_SETTINGS["disposal_grace_days"],
            "qc_min_checks": DEFAULT_SETTINGS["qc_min_checks"],
        }
        settings = {}
        try:
            settings = {r[0]: r[1] for r in self.conn.execute(
                "SELECT key, value FROM settings")}
        except Exception:
            settings = {}
        legacy_jobs = any(column not in columns
                          for column in defaults)
        for column, fallback in defaults.items():
            if column not in columns:
                # The QC minimum in force when a legacy job became
                # ready is unrecorded; 1 cannot false-reject it.
                value = ("1" if column == "qc_min_checks"
                         else settings.get(column, fallback))
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    value = int(fallback)
                self.conn.execute(
                    f"ALTER TABLE jobs ADD COLUMN {column} "
                    f"INTEGER NOT NULL DEFAULT {value}")
        if "estimate_approved_by" not in columns:
            self.conn.execute(
                "ALTER TABLE jobs ADD COLUMN estimate_approved_by "
                "TEXT NOT NULL DEFAULT ''")
        fee_columns = {row[1]: row[2] for row in self.conn.execute(
            "PRAGMA table_info(storage_fees)")}
        if fee_columns.get("fee_cents_per_day", "").upper() != "INTEGER":
            self.conn.executescript(
                "CREATE TABLE storage_fees_new ("
                "id INTEGER PRIMARY KEY, "
                "job_id INTEGER NOT NULL DEFAULT 0, "
                "as_of TEXT NOT NULL DEFAULT '', "
                "days_charged INTEGER NOT NULL DEFAULT 0, "
                "fee_cents_per_day INTEGER NOT NULL DEFAULT 0, "
                "amount_cents INTEGER NOT NULL DEFAULT 0, "
                "created_at TEXT NOT NULL DEFAULT '');"
                "INSERT INTO storage_fees_new SELECT id, job_id, "
                "as_of, days_charged, CAST(fee_cents_per_day AS "
                "INTEGER), amount_cents, created_at FROM storage_fees;"
                "DROP TABLE storage_fees;"
                "ALTER TABLE storage_fees_new RENAME TO storage_fees;")
        if legacy_jobs:
            self._cap_legacy_policy()
        # Re-fold stored normalized identifiers under the current
        # normalization (every numeric run, not just a numeric tail).
        for row_id, serial in self.conn.execute(
                "SELECT id, serial_number FROM bikes").fetchall():
            self.conn.execute(
                "UPDATE bikes SET serial_norm = ? WHERE id = ?",
                (normalize_identifier(serial), row_id))
        for row_id, code in self.conn.execute(
                "SELECT id, code FROM gift_cards").fetchall():
            self.conn.execute(
                "UPDATE gift_cards SET code_norm = ? WHERE id = ?",
                (normalize_identifier(code), row_id))
        retired = self.conn.execute(
            "SELECT id, kind, value FROM retired_identifiers"
        ).fetchall()
        seen = set()
        for row_id, kind, value in retired:
            folded = normalize_identifier(value)
            if (kind, folded) in seen:
                self.conn.execute(
                    "DELETE FROM retired_identifiers WHERE id = ?",
                    (row_id,))
            else:
                seen.add((kind, folded))
                if folded != value:
                    self.conn.execute(
                        "UPDATE OR IGNORE retired_identifiers "
                        "SET value = ? WHERE id = ?", (folded, row_id))
                    # If the update was ignored (folded form already
                    # present under another row), drop the stale row.
                    self.conn.execute(
                        "DELETE FROM retired_identifiers WHERE "
                        "id = ? AND value != ?", (row_id, folded))

    def _cap_legacy_policy(self):
        """Cap backfilled frozen policy at what the legacy record
        evidences, so a migrated database's own backup restores
        even if settings changed after a job became ready or was
        disposed (the original policy was never recorded)."""
        from datetime import date, timedelta

        def parse(value):
            try:
                return date.fromisoformat(value)
            except (TypeError, ValueError):
                return None

        jobs = self.conn.execute(
            "SELECT id, status, ready_on, disposed_on, "
            "free_storage_days, disposal_notice_days, "
            "disposal_min_warnings, disposal_grace_days FROM jobs"
        ).fetchall()
        for (job_id, status, ready_on, disposed_on, free, notice,
             min_warnings, grace) in jobs:
            ready = parse(ready_on)
            if ready is None:
                continue
            fees = self.conn.execute(
                "SELECT as_of, days_charged FROM storage_fees "
                "WHERE job_id = ?", (job_id,)).fetchall()
            if fees:
                charged = sum(row[1] for row in fees)
                latest = max(parse(row[0]) for row in fees
                             if parse(row[0]))
                free = min(free, max(
                    0, (latest - ready).days - charged))
            if status == "disposed" and parse(disposed_on):
                disposed = parse(disposed_on)
                notice = min(notice, max(0, (disposed - ready).days))
                free_end = ready + timedelta(days=free)
                counting = [parse(row[0]) for row in self.conn.execute(
                    "SELECT warned_on FROM warnings WHERE job_id = ?",
                    (job_id,)).fetchall()
                    if parse(row[0]) and free_end < parse(row[0])
                    <= disposed]
                min_warnings = min(min_warnings, len(counting))
                grace = (min(grace, max(
                    0, (disposed - max(counting)).days))
                    if counting else 0)
            self.conn.execute(
                "UPDATE jobs SET free_storage_days = ?, "
                "disposal_notice_days = ?, "
                "disposal_min_warnings = ?, disposal_grace_days = ? "
                "WHERE id = ?",
                (free, notice, min_warnings, grace, job_id))

    def _seed_settings(self):
        for key, value in DEFAULT_SETTINGS.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (key, value))
        self.conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES "
            "('app_marker', ?)", (APP_MARKER,))
        self.conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES "
            "('schema_version', ?)", (str(SCHEMA_VERSION),))

    def close(self):
        with self.lock:
            self.conn.close()

    @contextmanager
    def transaction(self):
        """Re-entrant BEGIN IMMEDIATE transaction with rollback."""
        with self.lock:
            if self._depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self.conn.rollback()
                raise
            else:
                self._depth -= 1
                if self._depth == 0:
                    self.conn.commit()

    # -- generic row access (table/column names are internal only) --
    def insert(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table] if c in values]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) "
               f"VALUES ({', '.join('?' for _ in columns)})")
        cursor = self.conn.execute(sql, [values[c] for c in columns])
        return cursor.lastrowid

    def insert_with_id(self, table, values):
        columns = list(TABLE_COLUMNS[table])
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) "
               f"VALUES ({', '.join('?' for _ in columns)})")
        self.conn.execute(sql, [values.get(c, 0 if is_int_column(table, c)
                                     else "") for c in columns])

    def update(self, table, row_id, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        if not columns:
            return
        sql = (f"UPDATE {table} SET "
               + ", ".join(f"{c} = ?" for c in columns)
               + " WHERE id = ?")
        self.conn.execute(sql, [values[c] for c in columns] + [row_id])

    def delete(self, table, row_id):
        self.conn.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))

    def get(self, table, row_id):
        row = self.conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        return dict(row) if row else None

    def find(self, table, **where):
        clauses = " AND ".join(f"{k} = ?" for k in where)
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += f" WHERE {clauses}"
        sql += " ORDER BY id"
        return [dict(r) for r in
                self.conn.execute(sql, list(where.values()))]

    def find_one(self, table, **where):
        rows = self.find(table, **where)
        return rows[0] if rows else None

    def all(self, table):
        return [dict(r) for r in self.conn.execute(
            f"SELECT * FROM {table} ORDER BY "
            + ("key" if table == "settings"
               else "name" if table == "counters" else "id"))]

    def count(self, table):
        return self.conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # -- settings / counters / retired identifiers --
    def setting(self, key, default=""):
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)))

    def next_sequence(self, name):
        row = self.conn.execute(
            "SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
        value = (row[0] if row else 0) + 1
        self.conn.execute(
            "INSERT INTO counters(name, value) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
            (name, value))
        return value

    def counter_value(self, name):
        row = self.conn.execute(
            "SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
        return row[0] if row else 0

    def raise_counter(self, name, value):
        if value > self.counter_value(name):
            self.conn.execute(
                "INSERT INTO counters(name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (name, value))

    def retire_identifier(self, kind, value):
        normalized = normalize_identifier(value)
        if normalized:
            self.conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers(kind, value) "
                "VALUES (?, ?)", (kind, normalized))

    def is_retired(self, kind, value):
        row = self.conn.execute(
            "SELECT 1 FROM retired_identifiers WHERE kind = ? AND value = ?",
            (kind, normalize_identifier(value))).fetchone()
        return row is not None

    def clear_settings(self):
        self.conn.execute("DELETE FROM settings")

    def wipe(self):
        for table in TABLES:
            if table in ("counters", "retired_identifiers"):
                continue
            self.conn.execute(f"DELETE FROM {table}")


def sequence_suffix(value):
    """Numeric tail of a sequential identifier, or 0."""
    match = re.search(r"(\d+)$", str(value or ""))
    return int(match.group(1)) if match else 0
