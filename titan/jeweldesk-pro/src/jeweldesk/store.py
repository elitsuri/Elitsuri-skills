"""SQLite storage for JewelDesk Pro.

One file, WAL journal. All access is serialized through one
re-entrant lock so web threads and the CLI can share a Store safely.
Service mutations run inside BEGIN IMMEDIATE transactions: if the
body raises, everything rolls back, so a rejected operation never
leaves half-written records and concurrent payments can never
over-collect a balance.

Sequence numbers (ticket, invoice, gift-card code, piece tag) come
from a ``counters`` high-water table that only ever moves forward,
so a number is never reissued — not after a void, a cancellation, a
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

SCHEMA_VERSION = 5
APP_MARKER = "jeweldesk-pro"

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
              "certification", "certification_expires_on",
              "insurance_expires_on", "notes", "active", "created_at"),
    "service_catalog": ("id", "code", "name", "category", "unit",
                        "price_cents", "turnaround_days", "notes",
                        "active", "created_at"),
    "inventory_items": ("id", "sku", "name", "category", "unit",
                        "quantity", "reorder_level", "cost_cents",
                        "retail_price_cents", "supplier", "notes",
                        "active", "created_at", "metal_type",
                        "purity", "stone_type",
                        "carat_hundredths"),
    "stock_moves": ("id", "item_id", "delta", "balance_after",
                    "reason", "job_id", "retail_sale_id", "notes",
                    "created_at"),
    "pieces": ("id", "tag_code", "customer_id", "piece_type", "brand",
               "hallmark_year", "metal_type", "identifying_marks",
               "provenance_notes", "declared_value_cents", "currency",
               "condition_grade", "condition_report", "photo_refs",
               "status", "insurance_expires_on", "notes", "active",
               "created_at", "purity", "weight_mg",
               "ring_size_us_x2", "hallmark"),
    "stones": ("id", "piece_id", "stone_type", "carat_hundredths",
               "count", "setting", "colour", "clarity", "notes",
               "active", "created_at"),
    "appraisals": ("id", "piece_id", "customer_id", "purpose",
                   "appraised_value_cents", "currency", "appraiser",
                   "appraised_on", "expires_on", "basis_notes",
                   "job_id", "created_at"),
    "jobs": ("id", "ticket_number", "customer_id", "piece_id", "kind",
             "status", "hold_from", "currency", "subtotal_cents",
             "discount_cents", "discount_bps", "storage_fee_cents",
             "total_cents", "estimate_cents", "approved_estimate_cents",
             "estimate_approved", "deposit_percent", "deposit_due_cents",
             "intake_on", "promised_on", "ready_on", "collected_on",
             "cancelled_on", "disposed_on", "storage_assessed_through",
             "rework_count", "site_address", "assigned_staff_id",
             "declared_value_cents", "notes", "created_at",
             "supplementary_cents", "claim_cap_cents",
             "qc_started_on", "declared_currency",
             "claim_cap_basis_cents", "claim_cap_multiplier",
             "write_off_cents", "frozen_qc_checks",
             "frozen_weight_tolerance_mg",
             "frozen_max_stone_variance",
             "frozen_min_finish_score",
             "frozen_disposal_after_days",
             "frozen_free_storage_days",
             "frozen_disposal_min_warnings", "qc_epoch",
             "intake_weight_mg", "intake_stone_count"),
    "job_lines": ("id", "job_id", "service_id", "service_code",
                  "category", "description", "unit", "quantity",
                  "unit_price_cents", "line_total_cents", "item_id",
                  "notes", "created_at"),
    "qc_logs": ("id", "job_id", "staff_id", "logged_on",
                        "weight_variance_mg", "finish_score",
                        "stone_variance", "notes", "created_at",
                        "epoch", "sizing_ok", "passed",
                        "threshold_weight_tolerance_mg",
                        "threshold_max_stone_variance",
                        "threshold_min_finish_score"),
    "assignments": ("id", "job_id", "staff_id", "stage", "status",
                    "piece_rate_bps", "started_at", "finished_at",
                    "minutes", "notes", "created_at",
                    "piece_cents", "rework"),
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
    "retail_sale_lines": ("id", "sale_id", "item_id", "piece_id",
                          "description", "quantity",
                          "unit_price_cents", "line_total_cents",
                          "returned_quantity", "refunded_cents"),
    "gift_cards": ("id", "code", "status", "currency",
                   "initial_cents", "balance_cents", "issued_on",
                   "expires_on", "notes", "created_at"),
    "gift_card_ledger": ("id", "gift_card_id", "kind", "delta_cents",
                         "balance_after_cents", "job_id",
                         "retail_sale_id", "notes", "created_at"),
    "claims": ("id", "job_id", "piece_id", "kind", "status",
               "currency", "claimed_cents", "approved_cents",
               "paid_cents", "cap_cents", "frozen_declared_cents",
               "description", "created_at", "resolved_at"),
    "expenses": ("id", "category", "description", "amount_cents",
                 "currency", "spent_on", "notes", "deleted_at",
                 "created_at"),
}
TABLES = tuple(TABLE_COLUMNS)

_INT_COLUMNS = {"id", "value", "active", "quantity", "reorder_level",
                "delta", "balance_after", "hallmark_year",
                "estimate_approved", "deposit_percent", "rework_count",
                "minutes", "result_id", "returned_quantity",
                "weight_variance_mg", "finish_score", "stone_variance",
                "turnaround_days", "rework", "claim_cap_multiplier",
                "frozen_qc_checks",
                "frozen_weight_tolerance_mg",
                "frozen_max_stone_variance",
                "frozen_min_finish_score",
                "frozen_disposal_after_days",
                "frozen_free_storage_days",
                "frozen_disposal_min_warnings", "weight_mg",
                "ring_size_us_x2", "carat_hundredths", "count",
                "qc_epoch", "intake_weight_mg",
                "intake_stone_count", "epoch", "sizing_ok",
                "passed", "threshold_weight_tolerance_mg",
                "threshold_max_stone_variance",
                "threshold_min_finish_score"}
_UNIQUE = {("service_catalog", "code"), ("inventory_items", "sku"),
           ("jobs", "ticket_number"), ("invoices", "number"),
           ("gift_cards", "code"), ("pieces", "tag_code"),
           ("settings", "key"), ("counters", "name"),
           ("idempotency_keys", "key")}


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
            ("idx_jobs_piece", "jobs(piece_id)"),
            ("idx_pieces_customer", "pieces(customer_id)"),
            ("idx_payments_job", "payments(job_id)"),
            ("idx_ledger_card", "gift_card_ledger(gift_card_id)"),
            ("idx_qc_job", "qc_logs(job_id)"),
            ("idx_stones_piece", "stones(piece_id)")):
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
                    "database file is not a JewelDesk Pro database; "
                    "refusing to use it")
            if "settings" in names:
                row = probe.execute(
                    "SELECT value FROM settings WHERE key='app'"
                ).fetchone()
                if row is None:
                    # A settings table with no app marker is some
                    # other application's database (or a tampered
                    # one); never silently adopt and convert it.
                    raise ValidationError(
                        "database file has no JewelDesk Pro marker; "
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
                f"JewelDesk Pro (schema v{version}); refusing to "
                "use it")
        # Schema v2 added frozen/snapshot columns. Add any missing
        # column to a v1 database in place, then backfill the two
        # frozen values from the best evidence a v1 row carries
        # (current declared value/total for the claim cap, current
        # job total for finished piece work) so upgrading never
        # silently zeroes them.
        added = set()
        for table, columns in TABLE_COLUMNS.items():
            existing = {r[1] for r in self._conn.execute(
                f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in existing:
                    # SQLite cannot ADD a UNIQUE column; the
                    # uniqueness of migrated columns is enforced
                    # by the service/backup validation layers.
                    col_type = _column_type(
                        table, column).replace(" UNIQUE", "")
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} "
                        f"{col_type}")
                    added.add((table, column))
        if ("jobs", "claim_cap_cents") in added:
            mult_row = self._conn.execute(
                "SELECT value FROM settings WHERE "
                "key='claim_cap_multiplier'").fetchone()
            try:
                multiplier = int(mult_row[0]) if mult_row else 10
            except (TypeError, ValueError):
                multiplier = 10
            for job in self._conn.execute(
                    "SELECT id, total_cents, declared_value_cents "
                    "FROM jobs").fetchall():
                by_total = job[1] * multiplier
                declared = job[2]
                # A zero multiplier (or zero basis) is a zero
                # cap, never the full declared value.
                cap = min(declared, by_total) if declared \
                    else by_total
                self._conn.execute(
                    "UPDATE jobs SET claim_cap_cents=? WHERE id=?",
                    (cap, job[0]))
        # Schema v3 froze the claim-cap basis/multiplier and the
        # declared-value currency, tracks when quality_check started,
        # and records disposal write-offs. Backfill from the
        # best evidence an older row carries: the current
        # lines-net total for the basis, the shop multiplier,
        # the job currency for the declared value, and the
        # unpaid balance of an already-disposed job as its
        # write-off. qc_started_on stays empty (unknown)
        # for migrated jobs; the qc gate then falls
        # back to the intake date.
        if ("jobs", "claim_cap_basis_cents") in added:
            mult_row = self._conn.execute(
                "SELECT value FROM settings WHERE "
                "key='claim_cap_multiplier'").fetchone()
            try:
                multiplier = int(mult_row[0]) if mult_row else 10
            except (TypeError, ValueError):
                multiplier = 10
            self._conn.execute(
                "UPDATE jobs SET claim_cap_basis_cents = MAX(0, "
                "total_cents - storage_fee_cents - "
                "supplementary_cents), claim_cap_multiplier = ?, "
                "declared_currency = currency", (multiplier,))
            self._conn.execute(
                "UPDATE jobs SET frozen_qc_checks = -1")
            self._conn.execute(
                "UPDATE jobs SET write_off_cents = MAX(0, "
                "total_cents - COALESCE((SELECT SUM(amount_cents) "
                "FROM payments WHERE payments.job_id = jobs.id), "
                "0) + COALESCE((SELECT SUM(amount_cents) FROM "
                "refunds WHERE refunds.job_id = jobs.id), 0)) "
                "WHERE status = 'disposed'")
        # Schema v4 freezes the disposal parameters on the
        # job at disposal, so raising disposal_after_days /
        # free_storage_days / disposal_min_warnings afterwards
        # can never make a disposed job's own backup fail
        # validation. -1 means "not frozen" (job not disposed
        # yet); an already-disposed job is frozen from the
        # settings in force at upgrade, the best evidence an
        # older row carries. The same repair fills frozen
        # qc thresholds for ready-or-later jobs an
        # older schema left unfrozen (-1), from current
        # settings; a frozen value of -2 records an explicit
        # zero-day quality_check requirement, distinct from both
        # "not frozen" and any tampered 0.
        def _setting(key):
            found = self._conn.execute(
                "SELECT value FROM settings WHERE key=?",
                (key,)).fetchone()
            try:
                return int(found[0]) if found else int(
                    DEFAULT_SETTINGS[key])
            except (TypeError, ValueError):
                return int(DEFAULT_SETTINGS[key])
        if ("jobs", "frozen_disposal_after_days") in added:
            self._conn.execute(
                "UPDATE jobs SET frozen_disposal_after_days = -1, "
                "frozen_free_storage_days = -1, "
                "frozen_disposal_min_warnings = -1")
            self._conn.execute(
                "UPDATE jobs SET frozen_disposal_after_days = ?, "
                "frozen_free_storage_days = ?, "
                "frozen_disposal_min_warnings = ? "
                "WHERE status = 'disposed'",
                (_setting("disposal_after_days"),
                 _setting("free_storage_days"),
                 _setting("disposal_min_warnings")))
        self._conn.execute(
            "UPDATE jobs SET frozen_disposal_after_days = ?, "
            "frozen_free_storage_days = ?, "
            "frozen_disposal_min_warnings = ? "
            "WHERE status = 'disposed' AND "
            "frozen_disposal_after_days = -1",
            (_setting("disposal_after_days"),
             _setting("free_storage_days"),
             _setting("disposal_min_warnings")))
        self._conn.execute(
            "UPDATE jobs SET frozen_qc_checks = ?, "
            "frozen_weight_tolerance_mg = ?, "
            "frozen_max_stone_variance = ?, "
            "frozen_min_finish_score = ? "
            "WHERE frozen_qc_checks = -1 AND status IN "
            "('ready', 'unclaimed', 'collected', 'disposed')",
            (_setting("qc_min_checks") or -2,
             _setting("qc_weight_tolerance_mg"),
             _setting("qc_max_stone_variance"),
             _setting("qc_min_finish_score")))
        # Schema v5 freezes the QC thresholds in force when
        # each check was logged, so the verdict on the row is
        # verifiable and later setting changes can neither
        # retro-pass nor retro-fail it. An older row carries
        # no thresholds: fill them from the settings in force
        # at upgrade and recompute the verdict under them
        # (exactly what the old gate did), so a migrated
        # database's own backup still reconciles.
        if ("qc_logs", "threshold_weight_tolerance_mg") in added:
            weight_tol = _setting("qc_weight_tolerance_mg")
            max_stone = _setting("qc_max_stone_variance")
            min_finish = _setting("qc_min_finish_score")
            for log in self._conn.execute(
                    "SELECT id, weight_variance_mg, "
                    "finish_score, stone_variance, sizing_ok "
                    "FROM qc_logs").fetchall():
                passed = 1 if (
                    log[1] <= weight_tol
                    and abs(log[3]) <= max_stone
                    and log[2] >= min_finish
                    and log[4]) else 0
                self._conn.execute(
                    "UPDATE qc_logs SET "
                    "threshold_weight_tolerance_mg = ?, "
                    "threshold_max_stone_variance = ?, "
                    "threshold_min_finish_score = ?, "
                    "passed = ? WHERE id = ?",
                    (weight_tol, max_stone, min_finish, passed,
                     log[0]))
        if ("assignments", "piece_cents") in added:
            self._conn.execute(
                "UPDATE assignments SET piece_cents = ("
                "SELECT (jobs.total_cents * "
                "assignments.piece_rate_bps + 5000) / 10000 "
                "FROM jobs WHERE jobs.id = assignments.job_id) "
                "WHERE status='done'")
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

    def insert(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table]
                   if c in values and c != "id"]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
               f"({', '.join('?' * len(columns))})")
        cursor = self._conn.execute(
            sql, [values[c] for c in columns])
        return cursor.lastrowid

    def insert_with_id(self, table, values):
        columns = [c for c in TABLE_COLUMNS[table] if c in values]
        sql = (f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
               f"({', '.join('?' * len(columns))})")
        self._conn.execute(sql, [values[c] for c in columns])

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
        if value:
            self._conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers"
                "(kind, value) VALUES (?, ?)", (kind, str(value)))

    def is_retired(self, kind, value):
        return self._conn.execute(
            "SELECT 1 FROM retired_identifiers WHERE kind=? "
            "AND value=?", (kind, str(value))).fetchone() is not None

    def clear_settings(self):
        """Drop every setting row (restore replaces settings
        wholesale; the caller re-seeds app/schema markers and
        the backup's complete settings set)."""
        self._conn.execute("DELETE FROM settings")

    def wipe(self):
        for table in reversed(TABLES):
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            self._conn.execute(f"DELETE FROM {table}")


_SEQUENCE_RE = re.compile(r"(\d+)$")


def sequence_suffix(value):
    match = _SEQUENCE_RE.search(str(value or ""))
    return int(match.group(1)) if match else 0
