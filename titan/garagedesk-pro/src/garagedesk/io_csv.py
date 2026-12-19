"""CSV export/import for every GarageDesk Pro table.

``TABLES`` lists all tables in foreign-key-safe order (parents before
children, ``settings`` first), so ``import_all`` can restore a full
snapshot exported by ``export_all`` into a fresh database and
reproduce the data exactly, ids included.

Format rules:

* UTF-8 text, header row with the table's column names (as created in
  the database, including ``created_at`` where present), one row per
  record ordered by primary key, CRLF line endings (RFC 4180, which
  also makes the writer quote cells containing CR/LF), standard CSV
  quoting.
* Empty string <-> NULL for nullable columns.  For non-nullable text
  columns an empty cell stays an empty string.
* Spreadsheet formula-injection guard, fully reversible: on export a
  text cell starting with ``=``, ``+``, ``-``, ``@``, tab, or carriage
  return -- or whose stripped form starts with one of those leaders,
  e.g. ``" =2+2"`` -- is prefixed with a single quote; a cell already
  looking guarded gets one more quote, so no information is lost.  On
  import exactly one such prefix quote is stripped.  Numeric cells
  are never prefixed (a negative stock movement exports as ``-3``),
  but a prefixed numeric cell such as ``'-3`` is accepted on import.
* Import is atomic: a single table import runs in one transaction and
  ``import_all`` in one transaction across all tables; any failure
  leaves the database untouched.  ``settings`` rows upsert by key (a
  fresh database is already seeded), every other table inserts, so
  importing over existing ids/unique keys raises ``ConflictError``.
* Import validates: unknown or duplicate header columns, ragged rows,
  missing required columns, enum values, dates/datetimes, integer and
  money ranges, email/phone/plate formats, control characters in text
  cells, empty required names, duplicate unique keys (within the file
  and against the database; SKU/bay-name case-insensitively), foreign
  keys, and cross-table invariants checked against the merged
  file+database state: charge arithmetic
  (total = subtotal - discount + tax, discount <= subtotal),
  payments per charge not exceeding its total with a status
  consistent with those payments, appointment overlaps for the same
  mechanic/bay/vehicle, and warranty vehicle matching its work
  order.  Validation failures raise ``ValidationError``; uniqueness
  and overlap failures raise ``ConflictError``.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from datetime import datetime

from .domain import (
    APPOINTMENT_STATUSES,
    BAY_KINDS,
    CHARGE_KINDS,
    CHARGE_STATUSES,
    CUSTOMER_KINDS,
    ESTIMATE_STATUSES,
    LINE_KINDS,
    MECHANIC_ROLES,
    PAYMENT_METHODS,
    SERVICE_KINDS,
    WARRANTY_STATUSES,
    WORK_ORDER_STATUSES,
    parse_date,
    parse_datetime,
    validate_choice,
    validate_email,
    validate_phone,
    validate_plate,
)
from .errors import ConflictError, ValidationError

__all__ = ["TABLES", "export_csv", "export_all", "import_csv", "import_all"]

TABLES = (
    "settings",
    "customers",
    "mechanics",
    "bays",
    "parts",
    "vehicles",
    "appointments",
    "work_orders",
    "estimates",
    "estimate_lines",
    "work_order_lines",
    "stock_movements",
    "charges",
    "payments",
    "warranties",
    "service_records",
)

# ---------------------------------------------------------------------------
# Column specifications used for import validation.
#
# Each entry maps a column name to a tuple:
#   (kind, choices_or_None, minimum_or_None, maximum_or_None, required)
# kind is one of: text, int, bool, money (int cents >= 0), bps
# (0..10000), enum, date, datetime, timestamp, email, phone, plate.
# "required" means an empty cell is rejected even if the column is
# nullable in the schema.  Columns present in the database but not
# listed here (for example created_at) are handled by declared type.
# ---------------------------------------------------------------------------

def _spec(kind, choices=None, minimum=None, maximum=None, required=False):
    return (kind, choices, minimum, maximum, required)


_ID = _spec("int", minimum=1, maximum=10**12)
_FK = _spec("int", minimum=1, maximum=10**12)
_BOOL = _spec("bool")
_MONEY = _spec("money", minimum=0, maximum=10**12)
_BPS = _spec("bps", minimum=0, maximum=10000)
_TEXT = _spec("text")
_REQUIRED_TEXT = _spec("text", required=True)
_DATE = _spec("date")
_DATETIME = _spec("datetime")
_QTY_MILLI = _spec("int", minimum=1, maximum=10**9)
_ODOMETER = _spec("int", minimum=0, maximum=10**7)

_COLUMN_SPECS = {
    "settings": {
        "key": _REQUIRED_TEXT,
        "value": _TEXT,
    },
    "customers": {
        "id": _ID,
        "full_name": _REQUIRED_TEXT,
        "kind": _spec("enum", CUSTOMER_KINDS, required=True),
        "email": _spec("email"),
        "phone": _spec("phone"),
        "address": _TEXT,
        "tax_id": _TEXT,
        "notes": _TEXT,
        "active": _BOOL,
    },
    "mechanics": {
        "id": _ID,
        "full_name": _REQUIRED_TEXT,
        "role": _spec("enum", MECHANIC_ROLES, required=True),
        "email": _spec("email"),
        "phone": _spec("phone"),
        "hourly_rate_cents": _MONEY,
        "active": _BOOL,
    },
    "bays": {
        "id": _ID,
        "name": _REQUIRED_TEXT,
        "kind": _spec("enum", BAY_KINDS, required=True),
        "active": _BOOL,
    },
    "parts": {
        "id": _ID,
        "sku": _REQUIRED_TEXT,
        "name": _REQUIRED_TEXT,
        "category": _TEXT,
        "unit_cost_cents": _MONEY,
        "unit_price_cents": _MONEY,
        "stock_qty": _spec("int", minimum=0, maximum=10**9),
        "reorder_level": _spec("int", minimum=0, maximum=10**9),
        "supplier": _TEXT,
        "active": _BOOL,
    },
    "vehicles": {
        "id": _ID,
        "customer_id": _FK,
        "plate": _spec("plate", required=True),
        "make": _TEXT,
        "model": _TEXT,
        "year": _spec("int", minimum=1950, maximum=2100),
        "vin": _TEXT,
        "fuel": _TEXT,
        "odometer_km": _ODOMETER,
        "notes": _TEXT,
        "active": _BOOL,
    },
    "appointments": {
        "id": _ID,
        "vehicle_id": _FK,
        "mechanic_id": _FK,
        "bay_id": _FK,
        "starts_at": _spec("datetime", required=True),
        "ends_at": _spec("datetime", required=True),
        "service_kind": _spec("enum", SERVICE_KINDS, required=True),
        "description": _TEXT,
        "status": _spec("enum", APPOINTMENT_STATUSES, required=True),
        "notes": _TEXT,
    },
    "work_orders": {
        "id": _ID,
        "vehicle_id": _FK,
        "appointment_id": _FK,
        "mechanic_id": _FK,
        "bay_id": _FK,
        "status": _spec("enum", WORK_ORDER_STATUSES, required=True),
        "complaint": _TEXT,
        "diagnosis": _TEXT,
        "odometer_in_km": _ODOMETER,
        "odometer_out_km": _ODOMETER,
        "opened_on": _spec("date", required=True),
        "promised_on": _DATE,
        "completed_on": _DATE,
        "delivered_on": _DATE,
        "approved_discount_bps": _BPS,
        "notes": _TEXT,
    },
    "estimates": {
        "id": _ID,
        "work_order_id": _FK,
        "status": _spec("enum", ESTIMATE_STATUSES, required=True),
        "valid_until": _DATE,
        "discount_bps": _BPS,
        "notes": _TEXT,
        "decided_on": _DATE,
    },
    "estimate_lines": {
        "id": _ID,
        "estimate_id": _FK,
        "kind": _spec("enum", LINE_KINDS, required=True),
        "description": _REQUIRED_TEXT,
        "qty_milli": _QTY_MILLI,
        "unit_price_cents": _MONEY,
        "part_id": _FK,
        "warranty_eligible": _BOOL,
    },
    "work_order_lines": {
        "id": _ID,
        "work_order_id": _FK,
        "kind": _spec("enum", LINE_KINDS, required=True),
        "description": _REQUIRED_TEXT,
        "qty_milli": _QTY_MILLI,
        "unit_price_cents": _MONEY,
        "part_id": _FK,
        "mechanic_id": _FK,
        "warranty_eligible": _BOOL,
    },
    "stock_movements": {
        "id": _ID,
        "part_id": _FK,
        "delta_qty": _spec("int", minimum=-10**9, maximum=10**9),
        "reason": _REQUIRED_TEXT,
        "work_order_id": _FK,
        "moved_on": _spec("date", required=True),
        "notes": _TEXT,
    },
    "charges": {
        "id": _ID,
        "customer_id": _FK,
        "work_order_id": _FK,
        "kind": _spec("enum", CHARGE_KINDS, required=True),
        "description": _REQUIRED_TEXT,
        "subtotal_cents": _MONEY,
        "discount_cents": _MONEY,
        "tax_cents": _MONEY,
        "total_cents": _MONEY,
        "tax_rate_bps": _BPS,
        "due_date": _spec("date", required=True),
        "status": _spec("enum", CHARGE_STATUSES, required=True),
        "period": _TEXT,
    },
    "payments": {
        "id": _ID,
        "charge_id": _FK,
        "payment_date": _spec("date", required=True),
        "amount_cents": _spec("money", minimum=1, maximum=10**12),
        "method": _spec("enum", PAYMENT_METHODS, required=True),
        "reference": _TEXT,
        "voided": _BOOL,
    },
    "warranties": {
        "id": _ID,
        "work_order_id": _FK,
        "vehicle_id": _FK,
        "description": _REQUIRED_TEXT,
        "starts_on": _spec("date", required=True),
        "expires_on": _spec("date", required=True),
        "odometer_limit_km": _ODOMETER,
        "status": _spec("enum", WARRANTY_STATUSES, required=True),
        "claim_notes": _TEXT,
    },
    "service_records": {
        "id": _ID,
        "vehicle_id": _FK,
        "work_order_id": _FK,
        "service_kind": _spec("enum", SERVICE_KINDS, required=True),
        "performed_on": _spec("date", required=True),
        "odometer_km": _ODOMETER,
        "next_due_on": _DATE,
        "next_due_km": _ODOMETER,
        "notes": _TEXT,
    },
}

# Columns that must be unique (checked within the file and against the
# database before inserting, so failures are clean ConflictErrors).
_UNIQUE_COLUMNS = {
    "settings": ("key",),
    "vehicles": ("plate",),
    "bays": ("name",),
    "parts": ("sku",),
}

# Settings keys whose values get extra validation on import, mirroring
# services.update_setting.  Unknown keys are accepted as plain text so
# snapshots with extra settings still restore.
_SETTING_INT_RANGES = {
    "tax_rate_bps": (0, 10000),
    "labor_rate_cents": (0, 10**12),
    "warranty_days": (0, 36500),
    "warranty_km": (0, 10**7),
    "service_reminder_days": (0, 365),
    "low_stock_threshold": (0, 10**9),
}

_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")
_INT_RE = re.compile(r"^[+-]?\d+$")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$")


# ---------------------------------------------------------------------------
# Schema introspection
# ---------------------------------------------------------------------------

def _check_table(table) -> str:
    if not isinstance(table, str) or table not in TABLES:
        raise ValidationError(f"unknown table: {table!r}")
    return table


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _schema(store, table: str) -> list:
    """Column metadata for ``table`` in declaration order.

    Each entry: dict(name, declared_type, notnull, default, pk).
    """
    rows = store.all(f"PRAGMA table_info({_quote(table)})")
    if not rows:
        raise ValidationError(f"table {table!r} does not exist in database")
    return [
        {
            "name": row["name"],
            "declared_type": (row["type"] or "").upper(),
            "notnull": bool(row["notnull"]),
            "default": row["dflt_value"],
            "pk": int(row["pk"] or 0),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Formula-injection guard
# ---------------------------------------------------------------------------

def _looks_guarded(text: str) -> bool:
    """True when _unguard_cell would strip a prefix from ``text``."""
    if text[:1] != "'":
        return False
    rest = text[1:]
    return (rest[:1] in _FORMULA_LEADERS
            or rest.lstrip()[:1] in _FORMULA_LEADERS
            or _looks_guarded(rest))


def _guard_cell(text: str) -> str:
    """Prefix a quote so spreadsheets never evaluate the cell.

    Guards cells starting with a formula leader (``= + - @`` tab CR)
    and cells whose stripped form starts with one, including
    whitespace-prefixed leaders such as ``" =2+2"`` that some
    spreadsheets still evaluate.  A cell that already looks guarded
    gets one more quote, so import stripping exactly one prefix
    reproduces the original value.
    """
    if text[:1] in _FORMULA_LEADERS or text.lstrip()[:1] in _FORMULA_LEADERS:
        return "'" + text
    if _looks_guarded(text):
        return "'" + text
    return text


def _unguard_cell(text: str) -> str:
    """Strip exactly one guard prefix, if present (inverse of guard)."""
    if _looks_guarded(text):
        return text[1:]
    return text


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_csv(store, table) -> str:
    """Export one table as CSV text (header plus rows, PK order)."""
    table = _check_table(table)
    columns = _schema(store, table)
    names = [c["name"] for c in columns]
    pk_names = [c["name"] for c in sorted(
        (c for c in columns if c["pk"]), key=lambda c: c["pk"])]
    order_by = ", ".join(_quote(n) for n in pk_names) if pk_names else "rowid"
    rows = store.all(
        f"SELECT {', '.join(_quote(n) for n in names)} "
        f"FROM {_quote(table)} ORDER BY {order_by}")

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(names)
    for row in rows:
        cells = []
        for name in names:
            value = row[name]
            if value is None:
                cells.append("")
            elif isinstance(value, str):
                cells.append(_guard_cell(value))
            elif isinstance(value, bool):
                cells.append(str(int(value)))
            elif isinstance(value, (int, float)):
                cells.append(repr(value) if isinstance(value, float)
                             else str(value))
            else:
                cells.append(_guard_cell(str(value)))
        writer.writerow(cells)
    return buffer.getvalue()


def export_all(store) -> dict:
    """Export every table; returns ``{table: csv_text}`` in TABLES order."""
    return {table: export_csv(store, table) for table in TABLES}


# ---------------------------------------------------------------------------
# Import: parsing and validation
# ---------------------------------------------------------------------------

def _convert_cell(table, column, raw, nullable):
    """Validate/convert one CSV cell to a database value."""
    kind, choices, minimum, maximum, required = _COLUMN_SPECS.get(
        table, {}).get(column["name"]) or _fallback_spec(column)
    value = _unguard_cell(raw)

    # Text cells follow validate_text: no control characters anywhere
    # (tab/newline included), so imported data cannot smuggle values
    # the services layer would reject.
    for char in value:
        if ord(char) < 32 or ord(char) == 127:
            raise ValidationError(
                f"{table}.{column['name']}: must not contain "
                "control characters")
    if required and value.strip() == "":
        raise ValidationError(
            f"{table}.{column['name']}: value is required")
    if value == "":
        if required:
            raise ValidationError(
                f"{table}.{column['name']}: value is required")
        if nullable or column["name"] == "id":
            # Empty <-> NULL; an empty id lets SQLite assign one.
            return None
        if kind in ("text", "email", "phone"):
            return ""
        raise ValidationError(
            f"{table}.{column['name']}: value is required")

    if kind in ("int", "bool", "money", "bps"):
        text = value.strip()
        if not _INT_RE.match(text):
            raise ValidationError(
                f"{table}.{column['name']}: expected an integer, "
                f"got {raw!r}")
        if len(text.lstrip("+-").lstrip("0")) > 19:
            raise ValidationError(
                f"{table}.{column['name']}: value is too large")
        number = int(text)
        if abs(number) > 10**12:
            raise ValidationError(
                f"{table}.{column['name']}: value is too large")
        if kind == "bool" and number not in (0, 1):
            raise ValidationError(
                f"{table}.{column['name']}: expected 0 or 1, got {number}")
        if minimum is not None and number < minimum:
            raise ValidationError(
                f"{table}.{column['name']}: must be at least {minimum}, "
                f"got {number}")
        if maximum is not None and number > maximum:
            raise ValidationError(
                f"{table}.{column['name']}: must be at most {maximum}, "
                f"got {number}")
        return number
    if kind == "enum":
        return validate_choice(value, choices, column["name"])
    if kind == "date":
        return parse_date(value, column["name"])
    if kind == "datetime":
        return parse_datetime(value, column["name"])
    if kind == "timestamp":
        return _parse_timestamp(table, column["name"], value)
    if kind == "email":
        return validate_email(value, column["name"])
    if kind == "phone":
        return validate_phone(value, column["name"])
    if kind == "plate":
        return validate_plate(value)
    return value  # plain text, preserved exactly


def _fallback_spec(column):
    """Spec for columns not listed explicitly (e.g. created_at)."""
    name = column["name"]
    if name.endswith("_at") or name in ("created_at", "updated_at"):
        return _spec("timestamp")
    if "INT" in column["declared_type"]:
        return _spec("int")
    if any(token in column["declared_type"]
           for token in ("REAL", "FLOA", "DOUB")):
        return _spec("text")
    return _spec("text")


def _parse_timestamp(table, field, value):
    text = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt.endswith("%S"):
            return parsed.strftime("%Y-%m-%d %H:%M:%S")
        return parsed.strftime("%Y-%m-%d %H:%M")
    raise ValidationError(
        f"{table}.{field}: expected a timestamp "
        f"'YYYY-MM-DD HH:MM[:SS]', got {value!r}")


def _validate_settings_row(row):
    key, value = row.get("key"), row.get("value")
    if key is None or str(key).strip() == "":
        raise ValidationError("settings.key: value is required")
    if value is None:
        raise ValidationError("settings.value: value is required")
    if key in _SETTING_INT_RANGES:
        text = str(value).strip()
        if not _INT_RE.match(text):
            raise ValidationError(
                f"settings.{key}: expected an integer, got {value!r}")
        number = int(text)
        low, high = _SETTING_INT_RANGES[key]
        if number < low or (high is not None and number > high):
            raise ValidationError(
                f"settings.{key}: value {number} out of range")
    elif key == "currency":
        if not _CURRENCY_RE.match(str(value).strip()):
            raise ValidationError(
                "settings.currency: expected a 3-letter currency code")
        row["value"] = str(value).strip().upper()
    elif key == "business_name":
        if str(value).strip() == "":
            raise ValidationError("settings.business_name: must not be empty")


def _validate_row_cross_fields(table, row):
    if table == "settings":
        _validate_settings_row(row)
    elif table == "appointments":
        if row.get("starts_at") and row.get("ends_at") \
                and not row["ends_at"] > row["starts_at"]:
            raise ValidationError(
                "appointments: ends_at must be after starts_at")
    elif table == "work_orders":
        odometer_in = row.get("odometer_in_km")
        odometer_out = row.get("odometer_out_km")
        if odometer_in is not None and odometer_out is not None \
                and odometer_out < odometer_in:
            raise ValidationError(
                "work_orders: odometer_out_km must not be less than "
                "odometer_in_km")
    elif table == "charges":
        # Arithmetic invariant (missing money columns default to 0).
        subtotal = row.get("subtotal_cents") or 0
        discount = row.get("discount_cents") or 0
        tax = row.get("tax_cents") or 0
        total = row.get("total_cents") or 0
        if min(subtotal, discount, tax, total) < 0:
            raise ValidationError("charges: amounts must not be negative")
        if discount > subtotal:
            raise ValidationError(
                "charges: discount_cents must not exceed subtotal_cents")
        if total != subtotal - discount + tax:
            raise ValidationError(
                "charges: total_cents must equal "
                "subtotal_cents - discount_cents + tax_cents")
        period = row.get("period") or ""
        if period and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
            raise ValidationError(
                "charges.period: expected YYYY-MM or empty")
        kind = row.get("kind")
        if kind == "work_order" and row.get("work_order_id") is None:
            raise ValidationError(
                "charges: kind 'work_order' requires work_order_id")
        if kind in ("service", "other") \
                and row.get("work_order_id") is not None:
            raise ValidationError(
                "charges: manual kinds must not link a work order")
    elif table == "warranties":
        if row.get("starts_on") and row.get("expires_on") \
                and row["expires_on"] < row["starts_on"]:
            raise ValidationError(
                "warranties: expires_on must not be before starts_on")


def _parse_import(store, table, text):
    """Parse and fully validate CSV text; return (header, row dicts)."""
    if not isinstance(text, str):
        raise ValidationError(f"{table}: CSV input must be text")
    columns = _schema(store, table)
    by_name = {c["name"]: c for c in columns}

    try:
        raw_rows = list(csv.reader(io.StringIO(text, newline=""),
                                   strict=True))
    except csv.Error as exc:
        raise ValidationError(f"{table}: invalid CSV: {exc}") from exc
    # Blank lines carry no data; ignore them wherever they appear.
    raw_rows = [r for r in raw_rows if r != []]
    if not raw_rows:
        raise ValidationError(f"{table}: CSV input is empty")

    header = [name.strip().lstrip("\ufeff") for name in raw_rows[0]]
    if not header or any(name == "" for name in header):
        raise ValidationError(f"{table}: CSV header has an empty column name")
    if len(set(header)) != len(header):
        raise ValidationError(f"{table}: CSV header has duplicate columns")
    unknown = [name for name in header if name not in by_name]
    if unknown:
        raise ValidationError(
            f"{table}: unknown column(s): {', '.join(unknown)}")
    missing_required = [
        c["name"] for c in columns
        if c["notnull"] and c["default"] is None and not c["pk"]
        and c["name"] not in header
    ]
    if missing_required:
        raise ValidationError(
            f"{table}: missing required column(s): "
            f"{', '.join(missing_required)}")

    rows = []
    for index, raw in enumerate(raw_rows[1:], start=2):
        if len(raw) != len(header):
            raise ValidationError(
                f"{table}: row {index} has {len(raw)} field(s), "
                f"expected {len(header)}")
        row = {}
        for name, cell in zip(header, raw):
            column = by_name[name]
            nullable = not column["notnull"] and not column["pk"]
            row[name] = _convert_cell(table, column, cell, nullable)
        _validate_row_cross_fields(table, row)
        rows.append(row)

    _check_duplicates_in_file(table, rows)
    return header, rows


def _unique_keys_for_row(table, row):
    """Yield (column_label, value) unique keys present in a row."""
    if row.get("id") is not None:
        yield "id", row["id"]
    for column in _UNIQUE_COLUMNS.get(table, ()):
        if row.get(column) is not None:
            yield column, row[column]
    if table == "charges" and row.get("work_order_id") is not None \
            and row.get("status") != "void":
        # One non-void charge per work order (partial unique index).
        yield "work_order_id (non-void charge)", row["work_order_id"]


def _check_duplicates_in_file(table, rows):
    seen = {}
    for row in rows:
        for label, value in _unique_keys_for_row(table, row):
            key = (label, value)
            if key in seen:
                raise ConflictError(
                    f"{table}: duplicate {label} value {value!r} in import")
            seen[key] = True


def _check_duplicates_against_db(store, table, rows):
    if table == "settings":
        return  # settings upsert by key instead of conflicting
    for row in rows:
        for label, value in _unique_keys_for_row(table, row):
            if label.startswith("work_order_id"):
                existing = store.one(
                    "SELECT id FROM charges WHERE work_order_id = ? "
                    "AND status != 'void'", (value,))
            else:
                existing = store.one(
                    f"SELECT {_quote(label)} FROM {_quote(table)} "
                    f"WHERE {_quote(label)} = ?", (value,))
            if existing is not None:
                raise ConflictError(
                    f"{table}: {label} value {value!r} already exists")


# ---------------------------------------------------------------------------
# Import: cross-row / cross-table invariants
# ---------------------------------------------------------------------------

def _merged(store, table, incoming):
    """(row, is_incoming) pairs: existing DB rows plus incoming rows."""
    existing = [dict(row) for row in store.all(
        f"SELECT * FROM {_quote(table)}")]
    return [(row, False) for row in existing] + \
        [(row, True) for row in incoming.get(table, [])]


def _validate_import_invariants(store, incoming) -> None:
    """Validate invariants spanning rows/tables, within the incoming
    files and against the existing database.  Runs inside the import
    transaction before any insert, so a failure writes nothing.

    Only relationships touched by an incoming row are checked, so
    pre-existing legacy data does not block an unrelated import.
    """
    # Case-insensitive duplicates for part SKU and bay name (plate is
    # already normalized to uppercase on import).
    for table, column in (("parts", "sku"), ("bays", "name"),
                          ("vehicles", "plate")):
        if not incoming.get(table):
            continue
        seen = {}
        for row, is_incoming in _merged(store, table, incoming):
            value = row.get(column)
            if value is None:
                continue
            key = str(value).strip().casefold()
            if key in seen and (is_incoming or seen[key]):
                raise ConflictError(
                    f"{table}: duplicate {column} value {value!r} "
                    "(case-insensitive)")
            seen.setdefault(key, is_incoming)

    # Charges vs payments: sums and status consistency.
    if incoming.get("charges") or incoming.get("payments"):
        charges = _merged(store, "charges", incoming)
        payments = _merged(store, "payments", incoming)
        paid_by_charge = {}
        touched_charge_ids = set()
        for payment, is_incoming in payments:
            if payment.get("voided"):
                continue
            charge_id = payment.get("charge_id")
            paid_by_charge[charge_id] = (
                paid_by_charge.get(charge_id, 0)
                + (payment.get("amount_cents") or 0))
            if is_incoming:
                touched_charge_ids.add(charge_id)
        for charge, is_incoming in charges:
            if not is_incoming and charge.get("id") not in touched_charge_ids:
                continue
            total = charge.get("total_cents") or 0
            status = charge.get("status") or "unpaid"
            paid = paid_by_charge.get(charge.get("id"), 0) \
                if charge.get("id") is not None else 0
            if paid > total:
                raise ValidationError(
                    f"payments for charge {charge.get('id')} total "
                    f"{paid} cents, exceeding its total of {total} cents")
            if status == "void":
                if paid > 0:
                    raise ValidationError(
                        f"charge {charge.get('id')} is void but has "
                        "non-void payments")
                continue
            expected = ("paid" if paid >= total
                        else "partial" if paid > 0 else "unpaid")
            if status != expected:
                raise ValidationError(
                    f"charge {charge.get('id')} status {status!r} is "
                    f"inconsistent with payments ({paid} of {total} "
                    f"cents paid; expected {expected!r})")

    # Appointment overlaps (same mechanic/bay/vehicle, half-open).
    if incoming.get("appointments"):
        appointments = _merged(store, "appointments", incoming)
        active = [(row, inc) for row, inc in appointments
                  if (row.get("status") or "booked")
                  not in ("cancelled", "no_show")]
        for i, (first, first_incoming) in enumerate(active):
            for second, second_incoming in active[i + 1:]:
                if not (first_incoming or second_incoming):
                    continue
                if not (first["starts_at"] < second["ends_at"]
                        and second["starts_at"] < first["ends_at"]):
                    continue
                shared = (
                    first.get("vehicle_id") == second.get("vehicle_id")
                    or (first.get("mechanic_id") is not None
                        and first.get("mechanic_id")
                        == second.get("mechanic_id"))
                    or (first.get("bay_id") is not None
                        and first.get("bay_id") == second.get("bay_id")))
                if shared:
                    raise ConflictError(
                        "appointments: overlapping appointments share a "
                        f"mechanic, bay, or vehicle "
                        f"({first['starts_at']}..{first['ends_at']} vs "
                        f"{second['starts_at']}..{second['ends_at']})")

    # Warranty vehicle must match its work order's vehicle.
    if incoming.get("warranties"):
        work_orders = {
            row["id"]: row
            for row, _inc in _merged(store, "work_orders", incoming)
            if row.get("id") is not None
        }
        for warranty in incoming["warranties"]:
            work_order = work_orders.get(warranty.get("work_order_id"))
            if work_order is not None and \
                    work_order.get("vehicle_id") != warranty.get("vehicle_id"):
                raise ValidationError(
                    "warranties: vehicle_id does not match the work "
                    "order's vehicle")


# ---------------------------------------------------------------------------
# Import: writing
# ---------------------------------------------------------------------------

def _insert_rows(store, table, header, rows):
    _check_duplicates_against_db(store, table, rows)
    if not rows:
        return 0
    column_sql = ", ".join(_quote(name) for name in header)
    placeholders = ", ".join("?" for _ in header)
    if table == "settings" and "key" in header and "value" in header:
        sql = (f"INSERT INTO {_quote(table)} ({column_sql}) "
               f"VALUES ({placeholders}) "
               f"ON CONFLICT({_quote('key')}) DO UPDATE SET "
               f"{_quote('value')} = excluded.{_quote('value')}")
    else:
        sql = (f"INSERT INTO {_quote(table)} ({column_sql}) "
               f"VALUES ({placeholders})")
    try:
        store.executemany(sql, [tuple(row[name] for name in header)
                                for row in rows])
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "UNIQUE" in message.upper():
            raise ConflictError(f"{table}: {message}") from exc
        raise ValidationError(f"{table}: {message}") from exc
    except sqlite3.Error as exc:
        raise ValidationError(f"{table}: {exc}") from exc
    return len(rows)


def import_csv(store, table, text) -> int:
    """Import CSV text into one table atomically; return rows imported.

    Existing rows are kept (``settings`` upserts by key); duplicate
    ids/unique keys raise ``ConflictError`` and nothing is written.
    """
    table = _check_table(table)
    header, rows = _parse_import(store, table, text)
    with store.transaction():
        _validate_import_invariants(store, {table: rows})
        return _insert_rows(store, table, header, rows)


def import_all(store, mapping) -> dict:
    """Import several tables atomically, in FK-safe ``TABLES`` order.

    ``mapping`` maps table names to CSV text (as produced by
    ``export_all``); tables may be omitted for a partial import.
    Returns ``{table: rows_imported}``.  Any failure rolls back every
    table.
    """
    if not isinstance(mapping, dict):
        raise ValidationError("import_all expects a dict of table -> CSV text")
    for table in mapping:
        _check_table(table)
    # Parse and validate everything before writing anything.
    parsed = {}
    for table in TABLES:
        if table in mapping:
            parsed[table] = _parse_import(store, table, mapping[table])
    counts = {}
    with store.transaction():
        _validate_import_invariants(
            store, {table: rows for table, (_header, rows)
                    in parsed.items()})
        for table in TABLES:
            if table in parsed:
                header, rows = parsed[table]
                counts[table] = _insert_rows(store, table, header, rows)
    return counts
