"""CSV import/export and JSON snapshot backup/restore.

CSV: one table per file, header row = column names. Import is
atomic (one transaction), validates columns, types, domain ranges,
enums, date/datetime formats and foreign keys, and preserves ids
when supplied. Export writes every column of the table and escapes
spreadsheet formula injection (cells starting with =, +, - or @ are
prefixed with an apostrophe).

Snapshot: a single JSON document with every table's rows. Restore
requires the format marker, an exact integer version, and *all*
tables present (an empty or partial snapshot is rejected rather
than wiping data), validates every row against the same domain
rules as CSV import, and replaces all data atomically inside one
transaction with foreign keys checked before commit; a bad
snapshot changes nothing.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date

from . import domain as d
from .errors import FloristError, ValidationError
from .store import TABLES, Store

SNAPSHOT_FORMAT = "floristdesk-pro-snapshot"
SNAPSHOT_VERSION = 1

# Tables safe/useful to move by CSV. All tables are exportable; the
# CLI exposes the main entities, the API accepts any table.
CSV_ENTITIES = (
    "suppliers", "varieties", "flower_batches", "addons", "arrangements",
    "recipe_lines", "arrangement_addons", "customers", "occasions",
    "delivery_zones", "delivery_slots", "staff", "shifts",
    "purchase_orders", "purchase_order_lines", "subscriptions",
    "orders", "order_lines", "quotes", "quote_lines", "sales",
    "sale_lines", "invoices", "invoice_lines", "payments",
    "stock_movements", "waste_records", "settings",
)

# Domain validation for imported rows. Import must not smuggle in
# values the service layer would never create (bogus enums, a 500%
# discount, negative credit/quantities, garbage dates).
_ENUMS = {
    ("customers", "kind"): d.CUSTOMER_KINDS,
    ("arrangements", "category"): d.ARRANGEMENT_CATEGORIES,
    ("addons", "kind"): d.ADDON_KINDS,
    ("occasions", "kind"): d.OCCASION_KINDS,
    ("subscriptions", "frequency"): d.SUBSCRIPTION_FREQUENCIES,
    ("subscriptions", "status"): d.SUBSCRIPTION_STATUSES,
    ("subscriptions", "fulfillment"): d.FULFILLMENT_KINDS,
    ("orders", "kind"): d.ORDER_KINDS,
    ("orders", "status"): d.ORDER_STATUSES,
    ("orders", "fulfillment"): d.FULFILLMENT_KINDS,
    ("quotes", "status"): d.QUOTE_STATUSES,
    ("purchase_orders", "status"): d.PO_STATUSES,
    ("sales", "status"): d.SALE_STATUSES,
    ("invoices", "status"): d.INVOICE_STATUSES,
    ("staff", "role"): d.STAFF_ROLES,
    ("shifts", "status"): d.SHIFT_STATUSES,
    ("payments", "entity_type"): ("order", "invoice", "quote", "sale"),
    ("payments", "kind"): d.PAYMENT_KINDS,
    ("payments", "method"): d.PAYMENT_METHODS,
    ("stock_movements", "kind"): d.MOVEMENT_KINDS,
    ("stock_movements", "ref_type"): (
        "", "flower_batch", "order", "sale", "waste"),
    ("waste_records", "reason"): d.WASTE_REASONS,
}
_DATE_COLUMNS = {
    "received_on", "expires_on", "recorded_on", "ordered_on",
    "expected_on", "slot_date", "start_on", "next_due_on", "end_on",
    "valid_until", "subscription_due_on", "sold_on", "issued_on",
    "due_on", "paid_on",
}
_DATETIME_COLUMNS = {
    "created_at", "updated_at", "start_at", "end_at", "event_at",
    "scheduled_at", "cancelled_at",
}
_TIME_COLUMNS = {"start_time", "end_time"}
# (minimum, maximum) overrides by column name; generic rules below
# cover *_cents, *_percent, ids and flags.
_INT_RANGES = {
    "qty": (1, d.MAX_QUANTITY),
    "qty_received": (0, d.MAX_QUANTITY * 1000),
    "qty_remaining": (0, d.MAX_QUANTITY * 1000),
    "stems": (1, d.MAX_QUANTITY),
    "stems_ordered": (1, d.MAX_QUANTITY),
    "stems_received": (0, d.MAX_QUANTITY),
    "delta_stems": (-(10 ** 9), 10 ** 9),
    "balance_after_stems": (0, 10 ** 9),
    "capacity": (1, d.MAX_QUANTITY),
    "max_orders_per_day": (1, d.MAX_QUANTITY),
    "max_deliveries_per_slot": (1, d.MAX_QUANTITY),
    "prep_minutes": (0, 100000),
    "lead_time_days": (0, 365),
    "shelf_life_days": (0, 3650),
    "default_shelf_life_days": (0, 3650),
    "low_stock_stems": (0, d.MAX_QUANTITY),
    "payment_terms_days": (0, 365),
    "remind_days_before": (0, 365),
    "month": (1, 12),
    "day": (1, 31),
    "year": (1900, 9999),
    "amount_cents": (1, d.MAX_CENTS),
}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _int_range(table: str, name: str):
    if name in _INT_RANGES:
        return _INT_RANGES[name]
    if name == "id" or name.endswith("_id"):
        return (1, d.MAX_ID)
    if name in ("active", "stock_consumed"):
        return (0, 1)
    if name.endswith("_percent"):
        return (0, 100)
    if name.endswith("_cents"):
        return (0, d.MAX_CENTS)
    return (-(2 ** 63), 2 ** 63 - 1)


def _validate_row(table: str, values: dict, columns: dict,
                  where: str) -> None:
    """Validate one coerced row against domain rules (no DB access)."""
    for name, value in values.items():
        column = columns[name]
        label = f"{where}: {table}.{name}"
        if value is None:
            if column["notnull"] and not column["pk"]:
                raise ValidationError(f"{label} must not be empty.")
            continue
        if "INT" in (column["type"] or "").upper():
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"{label} must be an integer.")
            low, high = _int_range(table, name)
            if not low <= value <= high:
                raise ValidationError(
                    f"{label} must be between {low} and {high}, "
                    f"got {value}.")
            continue
        if not isinstance(value, str):
            raise ValidationError(f"{label} must be text.")
        if name == "name" or (table == "settings" and name == "key"):
            d.validate_name(value, f"{table}.{name}")
        else:
            d.validate_text(value, f"{table}.{name}")
        choices = _ENUMS.get((table, name))
        if choices is not None and value not in choices:
            raise ValidationError(
                f"{label} must be one of {', '.join(choices)}, "
                f"got {value!r}.")
        if name in _DATE_COLUMNS:
            if not _DATE_RE.match(value):
                raise ValidationError(
                    f"{label} must be a YYYY-MM-DD date, got {value!r}.")
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ValidationError(
                    f"{label} is not a real date: {value!r}.") from None
        elif name in _DATETIME_COLUMNS:
            parsed = d.parse_datetime(value)  # raises ValidationError
            if "T" not in value and " " not in value.strip():
                raise ValidationError(
                    f"{label} must be a datetime, got {value!r}.")
            del parsed
        elif name in _TIME_COLUMNS:
            d.parse_time_of_day(value, f"{table}.{name}")
        elif name == "email":
            d.validate_email(value)
        elif name in ("phone", "recipient_phone"):
            d.validate_phone(value)
    # Cross-field rules the service layer also enforces.
    if table == "customers" and values.get("kind") == "retail" \
            and values.get("credit_limit_cents"):
        raise ValidationError(
            f"{where}: retail customers cannot have a credit limit.")
    if table == "flower_batches":
        received, remaining = (values.get("qty_received"),
                               values.get("qty_remaining"))
        if received is not None and remaining is not None \
                and remaining > received:
            raise ValidationError(
                f"{where}: qty_remaining exceeds qty_received.")
        if values.get("received_on") and values.get("expires_on") \
                and values["expires_on"] < values["received_on"]:
            raise ValidationError(
                f"{where}: expires_on is before received_on.")
    if table == "purchase_order_lines":
        ordered, received = (values.get("stems_ordered"),
                             values.get("stems_received"))
        if ordered is not None and received is not None \
                and received > ordered:
            raise ValidationError(
                f"{where}: stems_received exceeds stems_ordered.")
    if table == "delivery_slots" and values.get("start_time") \
            and values.get("end_time") \
            and values["end_time"] <= values["start_time"]:
        raise ValidationError(
            f"{where}: slot end_time must be after start_time.")
    if table == "occasions" and values.get("month") and values.get("day"):
        try:
            date(2024, values["month"], values["day"])
        except ValueError:
            raise ValidationError(
                f"{where}: invalid occasion month/day.") from None
    if table == "invoices" and values.get("issued_on") \
            and values.get("due_on") \
            and values["due_on"] < values["issued_on"]:
        raise ValidationError(f"{where}: due_on is before issued_on.")
    if table == "subscriptions" and values.get("start_on") \
            and values.get("end_on") \
            and values["end_on"] < values["start_on"]:
        raise ValidationError(f"{where}: end_on is before start_on.")
    if table == "shifts" and values.get("start_at") \
            and values.get("end_at") \
            and d.parse_datetime(values["end_at"]) \
            <= d.parse_datetime(values["start_at"]):
        raise ValidationError(f"{where}: shift must end after it starts.")


def _check_table(table: str) -> str:
    if table not in TABLES:
        raise ValidationError(
            f"Unknown table {table!r}. Known: {', '.join(TABLES)}.")
    return table


def _escape_cell(value):
    """Neutralize spreadsheet formula injection in exported text."""
    if isinstance(value, str) and value:
        stripped = value.lstrip(" \t\r")
        if stripped[:1] in ("=", "+", "-", "@"):
            return "'" + value
    return value


def export_csv(store: Store, table: str) -> str:
    _check_table(table)
    columns = [col["name"] for col in store.columns(table)]
    rows = store.query(f"SELECT * FROM {table} ORDER BY "
                       f"{'key' if table == 'settings' else 'id'}")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({col: ("" if row[col] is None
                               else _escape_cell(row[col]))
                         for col in columns})
    return buffer.getvalue()


def _coerce(value: str, column: dict, table: str):
    if value == "":
        if "INT" in (column["type"] or "").upper():
            if column["notnull"] and column["dflt_value"] is None \
                    and not column["pk"]:
                raise ValidationError(
                    f"Missing required value for {table}.{column['name']}.")
            return None
        # Empty text stays empty text for NOT NULL columns; nullable
        # text columns keep NULL so round-trips are faithful.
        return "" if column["notnull"] else None
    if "INT" in (column["type"] or "").upper():
        try:
            return int(value)
        except ValueError:
            raise ValidationError(
                f"{table}.{column['name']} must be an integer, "
                f"got {value!r}.") from None
    return value


def import_csv(store: Store, table: str, text: str, *,
               replace: bool = False) -> dict:
    """Import CSV rows into one table atomically.

    With ``replace=True`` the table is emptied first (foreign keys
    still apply, so replacing a parent table with children present
    fails cleanly). Rows with an id that already exists fail unless
    replacing. Rows with extra or missing fields, and values the
    service layer would reject (enums, ranges, dates), fail the
    whole import - nothing is written.
    """
    _check_table(table)
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV input is empty.")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV input has no header row.")
    if len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValidationError("CSV header has duplicate columns.")
    columns = {col["name"]: col for col in store.columns(table)}
    unknown = [name for name in reader.fieldnames if name not in columns]
    if unknown:
        raise ValidationError(
            f"Unknown columns for {table}: {', '.join(unknown)}.")
    rows = list(reader)
    imported = 0
    with store.transaction():
        if replace:
            try:
                store.conn.execute(f"DELETE FROM {table}")
            except sqlite3.IntegrityError as exc:
                raise FloristError(
                    f"Cannot replace {table}: {exc}") from None
        for index, raw in enumerate(rows, start=2):
            if raw is None or all(
                    (value or "").strip() == "" for value in raw.values()
                    if value is not None):
                continue
            if raw.get(None):
                raise ValidationError(
                    f"CSV row {index} has extra fields beyond the "
                    f"{len(reader.fieldnames)} header columns; "
                    "nothing imported.")
            if any(raw.get(name) is None for name in reader.fieldnames):
                raise ValidationError(
                    f"CSV row {index} is missing fields; "
                    "nothing imported.")
            values = {}
            for name in reader.fieldnames:
                coerced = _coerce((raw.get(name) or "").strip()
                                  if name not in ("notes", "description",
                                                  "card_message",
                                                  "substitution_note")
                                  else (raw.get(name) or ""),
                                  columns[name], table)
                if coerced is not None or name in raw:
                    values[name] = coerced
            # Drop empty id so SQLite assigns one.
            if values.get("id") is None:
                values.pop("id", None)
            _validate_row(table, values, columns, f"CSV row {index}")
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            try:
                store.conn.execute(
                    f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                    tuple(values.values()))
            except sqlite3.IntegrityError as exc:
                raise FloristError(
                    f"CSV row {index} rejected: {exc}") from None
            except OverflowError:
                raise ValidationError(
                    f"CSV row {index} has an integer out of range; "
                    "nothing imported.") from None
            imported += 1
        violations = store.query("PRAGMA foreign_key_check")
        if violations:
            raise FloristError(
                "CSV import would break foreign keys; nothing imported.")
    return {"table": table, "imported": imported, "replaced": replace}


def export_snapshot(store: Store) -> dict:
    tables = {}
    for table in TABLES:
        order = "key" if table == "settings" else "id"
        tables[table] = store.query(f"SELECT * FROM {table} ORDER BY {order}")
    return {"format": SNAPSHOT_FORMAT, "version": SNAPSHOT_VERSION,
            "tables": tables}


def export_snapshot_json(store: Store) -> str:
    return json.dumps(export_snapshot(store), ensure_ascii=False,
                      indent=2, sort_keys=True) + "\n"


def import_snapshot(store: Store, payload, *, replace: bool = True) -> dict:
    """Restore a snapshot. ``payload`` is a dict or JSON text.

    Only full replace is supported (a backup restore); merging
    snapshots would silently corrupt id relationships. The snapshot
    must contain every table (empty/partial snapshots are rejected,
    never treated as "wipe everything"), an exact integer version,
    and domain-valid rows; anything else changes nothing.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Snapshot is not valid JSON: {exc}") \
                from None
    if not isinstance(payload, dict):
        raise ValidationError("Snapshot must be a JSON object.")
    if payload.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError(
            f"Snapshot format must be {SNAPSHOT_FORMAT!r}.")
    version = payload.get("version")
    if type(version) is not int or version != SNAPSHOT_VERSION:
        raise ValidationError(
            f"Unsupported snapshot version: {version!r}.")
    tables = payload.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValidationError(
            "Snapshot has no tables; refusing to restore an empty "
            "snapshot over existing data.")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(
            f"Snapshot has unknown tables: {', '.join(sorted(unknown))}.")
    missing = set(TABLES) - set(tables)
    if missing:
        raise ValidationError(
            "Snapshot is missing tables "
            f"({', '.join(sorted(missing))}); only complete "
            "snapshots can be restored, nothing changed.")
    if not replace:
        raise ValidationError(
            "Snapshot restore always replaces all data (replace=True).")
    # Validate everything before touching the database.
    prepared = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"Snapshot table {table} is not a list.")
        columns = {col["name"]: col for col in store.columns(table)}
        for index, row in enumerate(rows):
            where = f"Snapshot {table} row {index}"
            if not isinstance(row, dict) or not row:
                raise ValidationError(f"{where} is not an object.")
            bad = set(row) - set(columns)
            if bad:
                raise ValidationError(
                    f"{where} has unknown columns: "
                    f"{', '.join(sorted(bad))}.")
            for name, value in row.items():
                if value is not None and not isinstance(value, (str, int)):
                    raise ValidationError(
                        f"Snapshot {table}.{name} must be text, "
                        "integer or null.")
                if isinstance(value, bool):
                    raise ValidationError(
                        f"Snapshot {table}.{name} must not be boolean.")
                if "INT" in (columns[name]["type"] or "").upper() \
                        and value is not None \
                        and not isinstance(value, int):
                    raise ValidationError(
                        f"Snapshot {table}.{name} must be an integer.")
                if "INT" not in (columns[name]["type"] or "").upper() \
                        and value is not None \
                        and not isinstance(value, str):
                    raise ValidationError(
                        f"Snapshot {table}.{name} must be text.")
            _validate_row(table, row, columns, where)
        prepared[table] = rows
    counts = {}
    with store.transaction():
        store.conn.execute("PRAGMA defer_foreign_keys = ON")
        for table in reversed(TABLES):
            store.conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            rows = prepared[table]
            for index, row in enumerate(rows):
                cols = ", ".join(row)
                marks = ", ".join("?" for _ in row)
                try:
                    store.conn.execute(
                        f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                        tuple(row.values()))
                except sqlite3.IntegrityError as exc:
                    raise FloristError(
                        f"Snapshot {table} row {index} rejected: {exc}"
                    ) from None
                except OverflowError:
                    raise ValidationError(
                        f"Snapshot {table} row {index} has an integer "
                        "out of range; nothing restored.") from None
            counts[table] = len(rows)
        violations = store.query("PRAGMA foreign_key_check")
        if violations:
            raise FloristError(
                "Snapshot would break foreign keys; nothing restored.")
    return {"restored": counts,
            "total_rows": sum(counts.values())}
