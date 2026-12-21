"""SQLite storage for WatchDesk Pro.

One file, foreign keys on, WAL journal. Access is serialized through
one re-entrant lock; service mutations run inside BEGIN IMMEDIATE
transactions so a rejected operation rolls back completely.

Sequence numbers (claim ticket, item tag, invoice, gift-card code)
come from a ``counters`` high-water table that only moves forward,
so a number is never reissued -- not after a void, a disposal, or a
restore of an older backup (restore merges high-water marks and
retired identifiers). A corrupt or non-SQLite file is refused.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 1
APP_ID = "watchdesk-pro"

# Column spec: (name, kind) where kind is "int", "str", or the same
# with "?" for nullable. Every table also has an integer ``id``
# primary key except settings/counters (keyed by name).
TABLE_COLUMNS = {
    "settings": [("key", "str"), ("value", "str")],
    "counters": [("name", "str"), ("value", "int")],
    "retired_identifiers": [("kind", "str"), ("value", "str")],
    "customers": [
        ("name", "str"), ("phone", "str"), ("email", "str"),
        ("address", "str"), ("source", "str"),
        ("credit_limit_cents", "int"),
        ("account_balance_cents", "int"), ("notes", "str"),
        ("active", "int"), ("created_at", "str")],
    "staff": [
        ("name", "str"), ("role", "str"), ("email", "str"),
        ("phone", "str"), ("hourly_rate_cents", "int"),
        ("piece_rate_bps", "int"), ("commission_bps", "int"),
        ("notes", "str"), ("active", "int"), ("created_at", "str")],
    "service_catalog": [
        ("code", "str"), ("name", "str"), ("category", "str"),
        ("unit", "str"), ("price_cents", "int"),
        ("turnaround_days", "int"), ("warranty_days", "int"),
        ("notes", "str"), ("active", "int"), ("created_at", "str")],
    "watches": [
        ("customer_id", "int?"), ("tag_code", "str"),
        ("kind", "str"), ("brand", "str"), ("model", "str"),
        ("caliber", "str"), ("movement_type", "str"),
        ("serial", "str"), ("case_material", "str"),
        ("strap_type", "str"), ("condition", "str"),
        ("condition_notes", "str"), ("photo_notes", "str"),
        ("insurance_value_cents", "int"), ("fragile", "int"),
        ("high_value", "int"), ("acknowledged", "int"),
        ("status", "str"), ("notes", "str"), ("created_at", "str")],
    "inventory_items": [
        ("sku", "str"), ("name", "str"), ("category", "str"),
        ("unit", "str"), ("quantity", "int"),
        ("reorder_level", "int"), ("cost_cents", "int"),
        ("retail_price_cents", "int"), ("supplier", "str"),
        ("notes", "str"), ("active", "int"), ("created_at", "str")],
    "stock_moves": [
        ("item_id", "int"), ("delta", "int"),
        ("balance_after", "int"), ("reason", "str"),
        ("job_id", "int?"), ("retail_sale_id", "int?"),
        ("notes", "str"), ("created_at", "str")],
    "jobs": [
        ("claim_number", "str"), ("customer_id", "int"),
        ("status", "str"), ("rush_level", "str"),
        ("currency", "str"), ("subtotal_cents", "int"),
        ("rush_cents", "int"), ("discount_bps", "int"),
        ("discount_fixed_cents", "int"), ("discount_cents", "int"),
        ("storage_fee_cents", "int"), ("total_cents", "int"),
        ("deposit_percent", "int"), ("deposit_due_cents", "int"),
        ("intake_on", "str"), ("promised_on", "str"),
        ("assessed_on", "str"), ("estimate_approved_on", "str"),
        ("estimate_approved_by", "str"), ("ready_on", "str"),
        ("picked_up_on", "str"), ("cancelled_on", "str"),
        ("disposed_on", "str"), ("storage_assessed_through", "str"),
        ("rework_count", "int"), ("qc_passed", "int"),
        ("warranty_days", "int"), ("warranty_until", "str"),
        ("is_warranty_rework", "int"),
        ("warranty_of_job_id", "int?"), ("notes", "str"),
        ("created_at", "str")],
    "job_items": [
        ("job_id", "int"), ("watch_id", "int"),
        ("tag_code", "str"), ("status", "str"),
        ("picked_up_on", "str"), ("notes", "str"),
        ("created_at", "str")],
    "job_lines": [
        ("job_id", "int"), ("item_id", "int"),
        ("service_id", "int?"), ("service_code", "str"),
        ("category", "str"), ("description", "str"),
        ("quantity", "int"), ("unit_cents", "int"),
        ("line_total_cents", "int"), ("warranty_days", "int"),
        ("notes", "str"), ("created_at", "str")],
    "assignments": [
        ("job_id", "int"), ("staff_id", "int"), ("stage", "str"),
        ("status", "str"), ("hourly_rate_cents", "int"),
        ("piece_rate_bps", "int"), ("piece_base_cents", "int"),
        ("currency", "str"), ("started_at", "str"),
        ("finished_at", "str"), ("minutes", "int"),
        ("notes", "str"), ("created_at", "str")],
    "shifts": [
        ("staff_id", "int"), ("starts_at", "str"),
        ("ends_at", "str"), ("minutes", "int"),
        ("hourly_rate_cents", "int"), ("deleted_at", "str"),
        ("notes", "str"), ("created_at", "str")],
    "qc_records": [
        ("job_id", "int"), ("staff_id", "int?"), ("result", "str"),
        ("rate_seconds_per_day", "int"), ("amplitude_deg", "int"),
        ("beat_error_x10_ms", "int"), ("water_test", "str"),
        ("notes", "str"), ("created_at", "str")],
    "warnings": [
        ("job_id", "int"), ("method", "str"), ("notes", "str"),
        ("warned_on", "str"), ("created_at", "str")],
    "payments": [
        ("customer_id", "int?"), ("job_id", "int?"),
        ("retail_sale_id", "int?"), ("gift_card_id", "int?"),
        ("staff_id", "int?"), ("kind", "str"), ("method", "str"),
        ("amount_cents", "int"), ("currency", "str"),
        ("paid_on", "str"), ("commission_bps", "int"),
        ("idempotency_key", "str?"), ("notes", "str"),
        ("created_at", "str")],
    "refunds": [
        ("customer_id", "int?"), ("job_id", "int?"),
        ("retail_sale_id", "int?"), ("gift_card_id", "int?"),
        ("staff_id", "int?"), ("method", "str"),
        ("amount_cents", "int"), ("currency", "str"),
        ("reason", "str"), ("commission_bps", "int"),
        ("idempotency_key", "str?"), ("refunded_on", "str"),
        ("created_at", "str")],
    "payouts": [
        ("customer_id", "int?"), ("kind", "str"),
        ("reference_id", "int?"), ("method", "str"),
        ("amount_cents", "int"), ("currency", "str"),
        ("paid_on", "str"), ("notes", "str"), ("created_at", "str")],
    "invoices": [
        ("number", "str"), ("kind", "str"), ("job_id", "int?"),
        ("retail_sale_id", "int?"), ("customer_id", "int?"),
        ("currency", "str"), ("total_cents", "int"),
        ("net_cents", "int"), ("vat_cents", "int"),
        ("vat_bps", "int"), ("status", "str"),
        ("issued_on", "str"), ("due_on", "str"), ("notes", "str"),
        ("created_at", "str")],
    "invoice_lines": [
        ("invoice_id", "int"), ("description", "str"),
        ("quantity", "int"), ("unit_cents", "int"),
        ("line_total_cents", "int"), ("created_at", "str")],
    "retail_sales": [
        ("customer_id", "int?"), ("status", "str"),
        ("currency", "str"), ("subtotal_cents", "int"),
        ("discount_bps", "int"), ("discount_cents", "int"),
        ("total_cents", "int"), ("sold_on", "str"),
        ("notes", "str"), ("created_at", "str")],
    "retail_sale_lines": [
        ("sale_id", "int"), ("item_id", "int"), ("sku", "str"),
        ("name", "str"), ("quantity", "int"),
        ("unit_cents", "int"), ("line_total_cents", "int"),
        ("returned_quantity", "int"), ("refunded_cents", "int"),
        ("created_at", "str")],
    "gift_cards": [
        ("code", "str"), ("customer_id", "int?"),
        ("currency", "str"), ("initial_cents", "int"),
        ("balance_cents", "int"), ("status", "str"),
        ("issued_on", "str"), ("expires_on", "str"),
        ("notes", "str"), ("created_at", "str")],
    "gift_card_ledger": [
        ("gift_card_id", "int"), ("kind", "str"),
        ("delta_cents", "int"), ("balance_after", "int"),
        ("job_id", "int?"), ("retail_sale_id", "int?"),
        ("idempotency_key", "str?"), ("notes", "str"),
        ("created_at", "str")],
    "claims": [
        ("job_id", "int"), ("item_id", "int?"),
        ("customer_id", "int"), ("kind", "str"),
        ("description", "str"), ("claimed_cents", "int"),
        ("approved_cents", "int"), ("paid_cents", "int"),
        ("status", "str"), ("currency", "str"),
        ("opened_on", "str"), ("resolved_on", "str"),
        ("notes", "str"), ("created_at", "str")],
    "expenses": [
        ("category", "str"), ("amount_cents", "int"),
        ("currency", "str"), ("description", "str"),
        ("spent_on", "str"), ("deleted_at", "str"),
        ("created_at", "str")],
}
TABLES = tuple(TABLE_COLUMNS)
KEYED_TABLES = ("settings", "counters")
UNIQUE_COLUMNS = {
    "retired_identifiers": ("kind", "value"),
    "service_catalog": ("code",),
    "watches": ("tag_code",),
    "inventory_items": ("sku",),
    "jobs": ("claim_number",),
    "invoices": ("number",),
    "gift_cards": ("code",),
    "payments": ("idempotency_key",),
    "refunds": ("idempotency_key",),
    "gift_card_ledger": ("idempotency_key",),
}
# Foreign keys: table.column -> referenced table.
FOREIGN_KEYS = {
    ("watches", "customer_id"): "customers",
    ("stock_moves", "item_id"): "inventory_items",
    ("stock_moves", "job_id"): "jobs",
    ("stock_moves", "retail_sale_id"): "retail_sales",
    ("jobs", "customer_id"): "customers",
    ("jobs", "warranty_of_job_id"): "jobs",
    ("job_items", "job_id"): "jobs",
    ("job_items", "watch_id"): "watches",
    ("job_lines", "job_id"): "jobs",
    ("job_lines", "item_id"): "job_items",
    ("job_lines", "service_id"): "service_catalog",
    ("assignments", "job_id"): "jobs",
    ("assignments", "staff_id"): "staff",
    ("shifts", "staff_id"): "staff",
    ("qc_records", "job_id"): "jobs",
    ("qc_records", "staff_id"): "staff",
    ("warnings", "job_id"): "jobs",
    ("payments", "customer_id"): "customers",
    ("payments", "job_id"): "jobs",
    ("payments", "retail_sale_id"): "retail_sales",
    ("payments", "gift_card_id"): "gift_cards",
    ("payments", "staff_id"): "staff",
    ("refunds", "customer_id"): "customers",
    ("refunds", "job_id"): "jobs",
    ("refunds", "retail_sale_id"): "retail_sales",
    ("refunds", "gift_card_id"): "gift_cards",
    ("refunds", "staff_id"): "staff",
    ("payouts", "customer_id"): "customers",
    ("invoices", "job_id"): "jobs",
    ("invoices", "retail_sale_id"): "retail_sales",
    ("invoices", "customer_id"): "customers",
    ("invoice_lines", "invoice_id"): "invoices",
    ("retail_sales", "customer_id"): "customers",
    ("retail_sale_lines", "sale_id"): "retail_sales",
    ("retail_sale_lines", "item_id"): "inventory_items",
    ("gift_cards", "customer_id"): "customers",
    ("gift_card_ledger", "gift_card_id"): "gift_cards",
    ("gift_card_ledger", "job_id"): "jobs",
    ("gift_card_ledger", "retail_sale_id"): "retail_sales",
    ("claims", "job_id"): "jobs",
    ("claims", "item_id"): "job_items",
    ("claims", "customer_id"): "customers",
}


def _schema_sql():
    statements = []
    for table, columns in TABLE_COLUMNS.items():
        parts = []
        if table == "settings":
            parts.append("key TEXT PRIMARY KEY")
        elif table == "counters":
            parts.append("name TEXT PRIMARY KEY")
        else:
            parts.append("id INTEGER PRIMARY KEY")
        for name, kind in columns:
            if table in KEYED_TABLES and name in ("key", "name"):
                continue
            sql_type = "INTEGER" if kind.startswith("int") \
                else "TEXT"
            nullable = kind.endswith("?")
            default = "NULL" if nullable else (
                "0" if sql_type == "INTEGER" else "''")
            ref = FOREIGN_KEYS.get((table, name))
            ref_sql = f" REFERENCES {ref}(id)" if ref else ""
            parts.append(
                f"{name} {sql_type}"
                f"{'' if nullable else ' NOT NULL'}"
                f" DEFAULT {default}{ref_sql}")
        if table in UNIQUE_COLUMNS:
            cols = ", ".join(UNIQUE_COLUMNS[table])
            parts.append(f"UNIQUE({cols})")
        statements.append(
            f"CREATE TABLE IF NOT EXISTS {table} "
            f"({', '.join(parts)});")
    return "\n".join(statements)


class Store:
    def __init__(self, db_path="watchdesk.db"):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._depth = 0
        if db_path != ":memory:" and os.path.exists(db_path):
            if os.path.getsize(db_path) == 0:
                raise ValidationError(
                    f"{db_path} is an empty file, not a WatchDesk "
                    "database; refusing to initialise over it "
                    "(delete it or choose a new path)", "DB_FORMAT")
            with open(db_path, "rb") as handle:
                header = handle.read(16)
            if header != b"SQLite format 3\x00":
                raise ValidationError(
                    f"{db_path} is not a WatchDesk database file; "
                    "refusing to overwrite it", "DB_FORMAT")
        try:
            self.conn = sqlite3.connect(
                db_path, check_same_thread=False)
        except sqlite3.Error as exc:
            raise ValidationError(
                f"cannot open database {db_path}: {exc}",
                "DB_OPEN") from None
        self.conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                self.conn.execute("PRAGMA foreign_keys=ON")
                existing = {row[0] for row in self.conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table'")}
                existing.discard("sqlite_sequence")
                if existing:
                    # Verify ownership BEFORE creating tables,
                    # inserting defaults or switching journal mode:
                    # a foreign SQLite file (even one that happens
                    # to have a settings table) is refused untouched.
                    unknown = existing - set(TABLES)
                    marker = None
                    version = None
                    if "settings" in existing:
                        try:
                            found = dict(self.conn.execute(
                                "SELECT key, value FROM settings "
                                "WHERE key IN ('_app', "
                                "'_schema_version')"))
                        except sqlite3.DatabaseError:
                            found = {}
                        marker = found.get("_app")
                        version = found.get("_schema_version")
                    if unknown or marker != APP_ID \
                            or version != str(SCHEMA_VERSION):
                        raise ValidationError(
                            f"{db_path} is a SQLite file but not a "
                            "WatchDesk database; refusing to use "
                            "or modify it", "DB_FORMAT")
                if db_path != ":memory:":
                    self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.executescript(_schema_sql())
                for key, value in DEFAULT_SETTINGS.items():
                    self.conn.execute(
                        "INSERT OR IGNORE INTO settings(key, value) "
                        "VALUES (?, ?)", (key, value))
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES ('_app', ?)", (APP_ID,))
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) "
                    "VALUES ('_schema_version', ?)",
                    (str(SCHEMA_VERSION),))
                self.conn.commit()
                app = self.conn.execute(
                    "SELECT value FROM settings WHERE key='_app'"
                ).fetchone()
                if not app or app[0] != APP_ID:
                    raise ValidationError(
                        f"{db_path} is not a WatchDesk database",
                        "DB_FORMAT")
        except sqlite3.DatabaseError as exc:
            raise ValidationError(
                f"{db_path} is corrupt or not a WatchDesk "
                f"database: {exc}", "DB_FORMAT") from None

    def close(self):
        with self._lock:
            self.conn.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()
            finally:
                self._depth = 0

    def rows(self, table, where="", params=(), order="id"):
        if order == "id" and table in KEYED_TABLES:
            order = "key" if table == "settings" else "name"
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        if order:
            sql += f" ORDER BY {order}"
        with self._lock:
            return [dict(row) for row in
                    self.conn.execute(sql, params)]

    def row(self, table, row_id):
        found = self.rows(table, "id=?", (row_id,))
        return found[0] if found else None

    def one(self, table, where, params=()):
        found = self.rows(table, where, params)
        return found[0] if found else None

    def insert(self, table, values):
        names = list(values)
        sql = (f"INSERT INTO {table}({', '.join(names)}) "
               f"VALUES ({', '.join('?' for _ in names)})")
        with self._lock:
            cursor = self.conn.execute(
                sql, [values[name] for name in names])
            return cursor.lastrowid

    def update(self, table, row_id, values):
        if not values:
            return
        assignments = ", ".join(f"{name}=?" for name in values)
        with self._lock:
            self.conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id=?",
                [*values.values(), row_id])

    def delete(self, table, row_id):
        with self._lock:
            self.conn.execute(
                f"DELETE FROM {table} WHERE id=?", (row_id,))

    def next_counter(self, name):
        """Next sequence value; high-water only ever moves forward."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO counters(name, value) VALUES (?, 1) "
                "ON CONFLICT(name) DO UPDATE SET value=value+1",
                (name,))
            return self.conn.execute(
                "SELECT value FROM counters WHERE name=?",
                (name,)).fetchone()[0]

    def counter_value(self, name):
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM counters WHERE name=?",
                (name,)).fetchone()
            return row[0] if row else 0

    def raise_counter(self, name, value):
        value = max(0, min(int(value), 10 ** 12))
        with self._lock:
            self.conn.execute(
                "INSERT INTO counters(name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET "
                "value=MAX(value, excluded.value)", (name, value))

    def settings(self):
        return {row["key"]: row["value"]
                for row in self.rows("settings", order="key")}

    def set_setting(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
