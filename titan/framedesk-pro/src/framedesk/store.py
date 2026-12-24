"""SQLite storage for FrameDesk Pro.

One file, WAL journal. All access is serialized through one
re-entrant lock so web threads and the CLI can share a Store safely.
Service mutations run inside BEGIN IMMEDIATE transactions: if the
body raises, everything rolls back, so a rejected operation never
leaves half-written records and concurrent payments can never
over-collect a balance.

Sequence numbers (ticket, invoice, gift-card code, artwork tag) come
from a ``counters`` high-water table that only ever moves forward,
so a number is never reissued - not after a void, a cancellation, a
disposal, or a restore of an older backup (restore merges the
high-water marks and remembers retired identifiers). A corrupt or
foreign file is refused instead of being silently replaced.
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
APP_MARKER = "framedesk-pro"

TABLE_COLUMNS = {
    "settings": ("key", "value"),
    "counters": ("name", "value"),
    "retired_identifiers": ("id", "kind", "value"),
    "idempotency_keys": ("id", "key", "operation", "fingerprint",
                         "result_id", "created_at"),
    "customers": ("id", "name", "phone", "email", "address", "source",
                  "credit_limit_cents", "account_balance_cents",
                  "notes", "active", "created_at",
                  "account_currency"),
    "staff": ("id", "name", "role", "email", "phone",
              "hourly_rate_cents", "piece_rate_bps", "commission_bps",
              "certification", "certification_expires_on",
              "insurance_expires_on", "notes", "active", "created_at"),
    "service_catalog": ("id", "code", "name", "category", "unit",
                        "price_cents", "turnaround_days", "notes",
                        "active", "created_at"),
    "inventory_items": ("id", "sku", "name", "category", "unit",
                        "price_basis", "quantity", "reorder_level",
                        "cost_cents", "retail_price_cents",
                        "profile_width_mm", "sheet_width_mm",
                        "sheet_height_mm", "supplier", "notes",
                        "active", "created_at"),
    "stock_moves": ("id", "item_id", "delta", "balance_after",
                    "reason", "job_id", "retail_sale_id", "notes",
                    "created_at"),
    "artworks": ("id", "tag_code", "customer_id", "title", "artist",
                 "medium", "year_created", "width_mm", "height_mm",
                 "depth_mm", "declared_value_cents", "currency",
                 "condition_grade", "condition_report",
                 "provenance_notes", "photo_refs", "status",
                 "insurance_expires_on", "notes", "active",
                 "created_at"),
    "jobs": ("id", "ticket_number", "customer_id", "artwork_id",
             "kind", "status", "hold_from", "currency",
             "mat_border_mm", "moulding_width_mm", "mat_overlap_mm",
             "glass_clearance_mm", "glass_type", "mat_type",
             "mount_type", "moulding_item_id", "mat_item_id",
             "glass_item_id", "backing_item_id", "materials_cents",
             "subtotal_cents", "discount_cents", "discount_bps",
             "storage_fee_cents", "total_cents", "estimate_cents",
             "approved_estimate_cents", "estimate_approved",
             "deposit_percent", "deposit_due_cents", "intake_on",
             "promised_on", "ready_on", "delivered_on", "cancelled_on",
             "disposed_on", "storage_assessed_through", "rework_count",
             "site_address", "assigned_staff_id",
             "declared_value_cents", "notes", "created_at",
             "supplementary_cents", "claim_cap_cents",
             "declared_currency", "claim_cap_basis_cents",
             "claim_cap_multiplier", "kerf_mm", "waste_bps"),
    "job_lines": ("id", "job_id", "service_id", "service_code",
                  "category", "description", "unit", "quantity",
                  "unit_price_cents", "line_total_cents", "item_id",
                  "notes", "created_at"),
    "cut_records": ("id", "job_id", "item_id", "material_kind",
                    "required_mm", "required_area_mm2", "sheets",
                    "waste_mm", "waste_area_mm2", "utilization_bps",
                    "pieces", "notes", "created_at"),
    "qc_logs": ("id", "job_id", "staff_id", "logged_on",
                "diagonal_diff_mm", "corners_ok", "glass_clean",
                "mat_aligned", "backing_sealed", "hardware_fitted",
                "passed", "notes", "created_at", "rework_count"),
    "assignments": ("id", "job_id", "staff_id", "stage", "status",
                    "piece_rate_bps", "started_at", "finished_at",
                    "minutes", "notes", "created_at", "piece_cents",
                    "rework"),
    "shifts": ("id", "staff_id", "starts_at", "ends_at", "minutes",
               "hourly_rate_cents", "currency", "notes",
               "deleted_at", "created_at"),
    "warnings": ("id", "job_id", "channel", "notes", "created_at"),
    "payments": ("id", "kind", "job_id", "retail_sale_id",
                 "customer_id", "gift_card_id", "amount_cents",
                 "method", "currency", "staff_id", "reference",
                 "idempotency_key", "commission_bps", "created_at"),
    "refunds": ("id", "job_id", "retail_sale_id", "payment_id",
                "amount_cents", "method", "currency", "reason",
                "created_at"),
    "payouts": ("id", "kind", "claim_id", "gift_card_id",
                "amount_cents", "method", "currency", "reference",
                "created_at"),
    "invoices": ("id", "number", "kind", "job_id", "retail_sale_id",
                 "customer_id", "parent_invoice_id", "status",
                 "currency", "vat_bps", "net_cents", "vat_cents",
                 "gross_cents", "issued_on", "notes", "created_at",
                 "total_delta_cents"),
    "invoice_lines": ("id", "invoice_id", "description", "quantity",
                      "unit_price_cents", "line_total_cents"),
    "retail_sales": ("id", "customer_id", "status", "currency",
                     "subtotal_cents", "discount_cents",
                     "discount_bps", "total_cents", "staff_id",
                     "notes", "created_at", "supplementary_cents"),
    "retail_sale_lines": ("id", "sale_id", "item_id", "artwork_id",
                          "description", "quantity",
                          "unit_price_cents", "line_total_cents",
                          "returned_quantity", "refunded_cents"),
    "gift_cards": ("id", "code", "status", "currency",
                   "initial_cents", "balance_cents", "issued_on",
                   "expires_on", "notes", "created_at"),
    "gift_card_ledger": ("id", "gift_card_id", "kind", "delta_cents",
                         "balance_after_cents", "job_id",
                         "retail_sale_id", "notes", "created_at"),
    "claims": ("id", "job_id", "artwork_id", "kind", "status",
               "currency", "claimed_cents", "approved_cents",
               "paid_cents", "cap_cents", "frozen_declared_cents",
               "description", "created_at", "resolved_at"),
    "expenses": ("id", "category", "description", "amount_cents",
                 "currency", "spent_on", "notes", "deleted_at",
                 "created_at"),
}
TABLES = tuple(TABLE_COLUMNS)

_INT_COLUMNS = {"id", "value", "active", "quantity", "reorder_level",
                "delta", "balance_after", "year_created",
                "estimate_approved", "deposit_percent", "rework_count",
                "minutes", "result_id", "returned_quantity",
                "sheets", "turnaround_days", "rework", "corners_ok",
                "claim_cap_multiplier", "kerf_mm", "waste_bps",
                "glass_clean", "mat_aligned", "backing_sealed",
                "hardware_fitted", "passed"}
_INT_SUFFIXES = ("_cents", "_bps", "_id", "_days", "_mm", "_mm2")
_UNIQUE = {("service_catalog", "code"), ("inventory_items", "sku"),
           ("jobs", "ticket_number"), ("invoices", "number"),
           ("gift_cards", "code"), ("artworks", "tag_code"),
           ("settings", "key"), ("counters", "name"),
           ("idempotency_keys", "key")}


def canonical_identifier(value):
    """Identity form of a code/number: surrounding whitespace
    and case are not part of the identity, so " inv-000001 ",
    "INV-000001" and "inv-000001" are one identifier everywhere
    (retired checks, uniqueness, clash and sequence merges)."""
    return str(value or "").strip().casefold()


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
    return column in _INT_COLUMNS or column.endswith(_INT_SUFFIXES)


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
            ("idx_jobs_artwork", "jobs(artwork_id)"),
            ("idx_artworks_customer", "artworks(customer_id)"),
            ("idx_payments_job", "payments(job_id)"),
            ("idx_ledger_card", "gift_card_ledger(gift_card_id)"),
            ("idx_cuts_job", "cut_records(job_id)"),
            ("idx_qc_job", "qc_logs(job_id)")):
        statements.append(
            f"CREATE INDEX IF NOT EXISTS {idx} ON {sql}")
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
            self._conn.executescript(_index_sql())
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
                    "database file is not a FrameDesk Pro database; "
                    "refusing to use it")
            if "settings" in names:
                row = probe.execute(
                    "SELECT value FROM settings WHERE key='app'"
                ).fetchone()
                if row is None:
                    raise ValidationError(
                        "database file has no FrameDesk Pro marker; "
                        "refusing to use it")
                if row[0] != APP_MARKER:
                    raise ValidationError(
                        "database file belongs to another application; "
                        "refusing to use it")
        except sqlite3.DatabaseError as exc:
            raise ValidationError(f"database file is corrupt: {exc}")
        finally:
            probe.close()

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
                f"FrameDesk Pro (schema v{version}); refusing to "
                "use it")
        for table, columns in TABLE_COLUMNS.items():
            existing = {r[1] for r in self._conn.execute(
                f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in existing:
                    col_type = _column_type(
                        table, column).replace(" UNIQUE", "")
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} "
                        f"{col_type}")
        if row is not None and 0 < version < SCHEMA_VERSION:
            self._backfill_v2()
        if row is not None and version < SCHEMA_VERSION:
            self._conn.execute(
                "UPDATE settings SET value=? WHERE "
                "key='schema_version'", (str(SCHEMA_VERSION),))

    def _backfill_v2(self):
        """Freeze the v2 fields for rows written by schema v1.

        The claim-cap basis/multiplier, declared currency and
        kerf/waste plan were not stored in v1; the closest honest
        reconstruction is the job's own estimate/total, its
        currency, and the shop settings at upgrade time. The
        stored cap itself is kept, and claim_cap() never
        recomputes it from live settings again.
        """
        def setting(key):
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key=?",
                (key,)).fetchone()
            return row[0] if row else DEFAULT_SETTINGS[key]

        try:
            multiplier = int(setting("claim_cap_multiplier"))
            kerf = int(setting("default_kerf_mm"))
            waste = int(setting("default_waste_bps"))
        except (TypeError, ValueError):
            multiplier, kerf, waste = 10, 3, 1000
        self._conn.execute(
            "UPDATE customers SET account_currency=? WHERE "
            "account_balance_cents != 0 AND account_currency=''",
            (setting("currency"),))
        self._conn.execute(
            "UPDATE jobs SET declared_currency=currency, "
            "claim_cap_basis_cents=MAX(total_cents, "
            "estimate_cents, approved_estimate_cents), "
            "claim_cap_multiplier=?, kerf_mm=?, waste_bps=?",
            (multiplier, kerf, waste))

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

    def insert(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
               f"({', '.join('?' * len(columns))})")
        try:
            cursor = self._conn.execute(
                sql, [values[c] for c in columns])
        except OverflowError:
            raise ValidationError(
                "amount exceeds the maximum supported amount")
        return cursor.lastrowid

    def insert_with_id(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table] if c in values]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
               f"({', '.join('?' * len(columns))})")
        try:
            self._conn.execute(sql, [values[c] for c in columns])
        except OverflowError:
            raise ValidationError(
                "amount exceeds the maximum supported amount")

    def update(self, table, row_id, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        if not columns:
            return
        sql = (f"UPDATE {table} SET "
               + ", ".join(f"{c}=?" for c in columns)
               + " WHERE id=?")
        try:
            self._conn.execute(sql, [values[c] for c in columns]
                               + [row_id])
        except OverflowError:
            raise ValidationError(
                "amount exceeds the maximum supported amount")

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
        # Store the stripped form and never keep two rows that
        # differ only by padding/case: they are one identity.
        cleaned = str(value or "").strip()
        if cleaned and not self.is_retired(kind, cleaned):
            self._conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers"
                "(kind, value) VALUES (?, ?)", (kind, cleaned))

    def is_retired(self, kind, value):
        # Identifiers are padding- and case-insensitive
        # identities: retiring " inv-000001 " also retires
        # INV-000001, and vice versa.
        folded = canonical_identifier(value)
        return bool(folded) and any(
            canonical_identifier(row[0]) == folded
            for row in self._conn.execute(
                "SELECT value FROM retired_identifiers "
                "WHERE kind=?", (kind,)))

    def wipe(self):
        for table in reversed(TABLES):
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            self._conn.execute(f"DELETE FROM {table}")


def sequence_suffix(value, prefix):
    """High-water number carried by a system identifier.

    Only identifiers in the system's own ``PREFIX-<digits>``
    shape count: a padded/lowercase " inv-000001 " still carries
    suffix 1, but a custom gift-card code such as "PROMO9" (or a
    live "SALE2026") is not part of the GC sequence and must not
    advance it. Custom codes are protected from reuse by the
    retired-identifier and live-code checks, not by the counter.
    """
    match = re.fullmatch(
        re.escape(prefix) + r"-(\d+)",
        str(value or "").strip(), re.IGNORECASE)
    return int(match.group(1)) if match else 0
