"""CSV export/import for PharmacyDesk Pro tables.

Export
------
One table per file, header row with the canonical column names, rows
ordered by id (settings by key). Cells are guarded against spreadsheet
formula injection: a text cell starting with ``=``, ``+``, ``-``, ``@``,
tab or carriage return is prefixed with a single quote. Genuine negative
numbers stay numeric and are not prefixed.

Import
------
* The header must name exactly the table columns, in any order, except
  that ``id`` and ``created_at`` may be omitted (they are then assigned
  by the database). Empty ``id``/``created_at`` cells behave the same.
* Import is atomic: every row is validated first (types, ranges, enums,
  dates, email shape, foreign keys must already exist, unique keys must
  not duplicate rows in the file or the database, and cross-field rules
  such as ``valid_until >= issued_date``). If anything fails, a
  :class:`ValidationError` lists the row errors and nothing is written.
  Parent tables must therefore be imported before child tables.
* Settings import updates existing keys (upsert) instead of inserting.
* Importing sales/sale_items/payments does **not** deduct stock, change
  batches, or update prescription dispensed quantities; it loads records
  exactly as given. Use the service layer for live transactions.
* A leading ``'`` before a formula-trigger character (as produced by
  export) is stripped on import, so export/import round-trips. Formula
  guarding also covers leading spaces/BOM before a trigger and the
  pipe (``|``) DDE trigger.
* Category drives safety flags on product import, exactly as in the
  service layer. Importing an open recall marks its batch ``recalled``.
  Batch on-hand may not exceed quantity received, non-voided payments
  may not exceed their sale total, and a prescription may contain each
  product only once.
* Caps: 10 MB of text and 100,000 data rows per import.
"""

from __future__ import annotations

import contextlib
import csv
import datetime as _dt
import io
import re

try:  # pragma: no cover - exercised once the full package is assembled
    from .errors import ValidationError
except Exception:  # pragma: no cover - standalone fallback
    class ValidationError(Exception):
        """Raised when CSV data is invalid."""


try:  # pragma: no cover - exercised once the full package is assembled
    from .domain import (
        BATCH_STATUSES,
        CATEGORIES,
        COUNT_STATUSES,
        MAX_CENTS,
        MOVEMENT_TYPES,
        PAYMENT_METHODS,
        PO_STATUSES,
        PRESCRIPTION_STATUSES,
        RECALL_STATUSES,
        SALE_STATUSES,
        today_iso,
        validate_date,
    )
except Exception:  # pragma: no cover - standalone fallback
    MAX_CENTS = 10 ** 12
    BATCH_STATUSES = ("active", "quarantined", "recalled")
    PRESCRIPTION_STATUSES = (
        "active", "partially_dispensed", "dispensed", "expired", "cancelled")
    SALE_STATUSES = ("completed", "voided")
    PO_STATUSES = ("draft", "ordered", "partially_received", "received",
                   "cancelled")
    PAYMENT_METHODS = ("cash", "card", "transfer", "insurance", "other")
    MOVEMENT_TYPES = ("receive", "sale", "dispense", "adjustment", "return",
                      "recall", "quarantine", "count")
    RECALL_STATUSES = ("open", "closed")
    COUNT_STATUSES = ("draft", "completed")
    CATEGORIES = ("otc", "prescription", "controlled", "vitamin",
                  "personal_care", "device", "other")

    def validate_date(value, field="date"):
        if not isinstance(value, str) or not re.match(
                r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", value):
            raise ValidationError(f"{field} must be a YYYY-MM-DD date")
        try:
            parsed = _dt.date.fromisoformat(value)
        except ValueError:
            raise ValidationError(f"{field} must be a YYYY-MM-DD date") from None
        if parsed.isoformat() != value or not 2000 <= parsed.year <= 2100:
            raise ValidationError(f"{field} must be a YYYY-MM-DD date")
        return value

    def today_iso():
        return _dt.date.today().isoformat()


__all__ = ["TABLES", "COLUMNS", "export_csv", "import_csv",
           "guard_formula_cell", "ValidationError",
           "MAX_IMPORT_BYTES", "MAX_IMPORT_ROWS"]

TABLES = (
    "settings", "suppliers", "products", "batches", "customers",
    "prescriptions", "prescription_items", "sales", "sale_items",
    "payments", "purchase_orders", "po_items", "stock_movements",
    "recalls", "stock_counts", "count_items",
)

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 100000
_MAX_QTY = 10 ** 9
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# ASCII digits only: \d would also match non-ASCII decimal digits.
_INT_RE = re.compile(r"^-?[0-9]+$")
_NEGATIVE_NUMBER_RE = re.compile(r"^-[0-9]+(\.[0-9]+)?$")
_DATETIME_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$")
_DATE_ONLY_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_BIDI_CONTROLS = frozenset(
    chr(code) for code in (
        0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F),
        *range(0x2066, 0x206A)))
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "|")
_BOOL_VALUES = {"0": 0, "1": 1, "true": 1, "false": 0, "yes": 1, "no": 0}


def _col(name, kind, **options):
    spec = {"name": name, "kind": kind}
    spec.update(options)
    return spec


# Column contracts mirroring docs/SPEC.md. ``default`` is used when the
# cell is empty; ``required`` text/int/date cells must be non-empty.
_SCHEMAS = {
    "settings": [
        _col("key", "text", required=True, max_len=100),
        _col("value", "text", required=True, max_len=500),
    ],
    "suppliers": [
        _col("id", "id"), _col("name", "text", required=True),
        _col("email", "email"), _col("phone", "text", max_len=50),
        _col("lead_days", "int", minimum=0, maximum=3650, default=3),
        _col("notes", "text", max_len=1000),
        _col("active", "bool", default=1), _col("created_at", "datetime"),
    ],
    "products": [
        _col("id", "id"), _col("sku", "text", required=True, max_len=100),
        _col("name", "text", required=True),
        _col("category", "enum", choices=CATEGORIES, default="otc"),
        _col("manufacturer", "text"), _col("unit", "text", default="unit",
             max_len=50),
        _col("price_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("cost_cents", "int", minimum=0, maximum=MAX_CENTS, default=0),
        _col("taxable", "bool", default=1),
        _col("requires_prescription", "bool", default=0),
        _col("controlled", "bool", default=0),
        _col("reorder_point", "int", minimum=0, maximum=_MAX_QTY, default=0),
        _col("active", "bool", default=1),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "batches": [
        _col("id", "id"),
        _col("product_id", "fk", ref="products", required=True),
        _col("supplier_id", "fk", ref="suppliers"),
        _col("lot", "text", required=True, max_len=100),
        _col("expiry_date", "date", required=True),
        _col("received_date", "date", required=True),
        _col("quantity_received", "int", minimum=1, maximum=_MAX_QTY,
             required=True),
        _col("quantity_on_hand", "int", minimum=0, maximum=_MAX_QTY,
             required=True),
        _col("cost_cents", "int", minimum=0, maximum=MAX_CENTS, default=0),
        _col("status", "enum", choices=BATCH_STATUSES, default="active"),
        _col("created_at", "datetime"),
    ],
    "customers": [
        _col("id", "id"), _col("full_name", "text", required=True),
        _col("email", "email"), _col("phone", "text", max_len=50),
        _col("date_of_birth", "date", empty=""),
        _col("allergies", "text", max_len=1000),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "prescriptions": [
        _col("id", "id"),
        _col("customer_id", "fk", ref="customers", required=True),
        _col("prescriber", "text", required=True),
        _col("issued_date", "date", required=True),
        _col("valid_until", "date", required=True),
        _col("status", "enum", choices=PRESCRIPTION_STATUSES,
             default="active"),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "prescription_items": [
        _col("id", "id"),
        _col("prescription_id", "fk", ref="prescriptions", required=True),
        _col("product_id", "fk", ref="products", required=True),
        _col("quantity_prescribed", "int", minimum=1, maximum=_MAX_QTY,
             required=True),
        _col("quantity_dispensed", "int", minimum=0, maximum=_MAX_QTY,
             default=0),
        _col("dosage_instructions", "text", max_len=1000),
        _col("refills_allowed", "int", minimum=0, maximum=10000, default=0),
        _col("refills_used", "int", minimum=0, maximum=10000, default=0),
        _col("refill_cycle", "int", minimum=0, maximum=10000, default=0),
        _col("created_at", "datetime"),
    ],
    "sales": [
        _col("id", "id"), _col("customer_id", "fk", ref="customers"),
        _col("prescription_id", "fk", ref="prescriptions"),
        _col("sale_date", "date", required=True),
        _col("status", "enum", choices=SALE_STATUSES, default="completed"),
        _col("subtotal_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("tax_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("total_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "sale_items": [
        _col("id", "id"), _col("sale_id", "fk", ref="sales", required=True),
        _col("product_id", "fk", ref="products", required=True),
        _col("batch_id", "fk", ref="batches", required=True),
        _col("quantity", "int", minimum=1, maximum=_MAX_QTY, required=True),
        _col("unit_price_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("line_total_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("rx_cycle", "int", minimum=0, maximum=10000, default=None),
        _col("created_at", "datetime"),
    ],
    "payments": [
        _col("id", "id"), _col("sale_id", "fk", ref="sales", required=True),
        _col("amount_cents", "int", minimum=1, maximum=MAX_CENTS,
             required=True),
        _col("method", "enum", choices=PAYMENT_METHODS, required=True),
        _col("paid_date", "date", required=True),
        _col("reference", "text", max_len=200),
        _col("voided", "bool", default=0), _col("created_at", "datetime"),
    ],
    "purchase_orders": [
        _col("id", "id"),
        _col("supplier_id", "fk", ref="suppliers", required=True),
        _col("order_date", "date", required=True),
        _col("expected_date", "date", empty=""),
        _col("status", "enum", choices=PO_STATUSES, default="draft"),
        _col("total_cents", "int", minimum=0, maximum=MAX_CENTS, default=0),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "po_items": [
        _col("id", "id"),
        _col("po_id", "fk", ref="purchase_orders", required=True),
        _col("product_id", "fk", ref="products", required=True),
        _col("quantity_ordered", "int", minimum=1, maximum=_MAX_QTY,
             required=True),
        _col("quantity_received", "int", minimum=0, maximum=_MAX_QTY,
             default=0),
        _col("unit_cost_cents", "int", minimum=0, maximum=MAX_CENTS,
             required=True),
        _col("created_at", "datetime"),
    ],
    "stock_movements": [
        _col("id", "id"),
        _col("product_id", "fk", ref="products", required=True),
        _col("batch_id", "fk", ref="batches"),
        _col("movement_type", "enum", choices=MOVEMENT_TYPES, required=True),
        _col("quantity_delta", "int", minimum=-_MAX_QTY, maximum=_MAX_QTY,
             required=True),
        _col("reason", "text", max_len=1000),
        _col("ref_type", "text", max_len=50),
        _col("ref_id", "int", minimum=1, maximum=_MAX_QTY),
        _col("movement_date", "date", required=True),
        _col("created_at", "datetime"),
    ],
    "recalls": [
        _col("id", "id"), _col("batch_id", "fk", ref="batches",
             required=True),
        _col("reason", "text", required=True, max_len=1000),
        _col("announced_date", "date", required=True),
        _col("status", "enum", choices=RECALL_STATUSES, default="open"),
        _col("affected_quantity", "int", minimum=0, maximum=_MAX_QTY,
             default=0),
        _col("closed_date", "date", empty=""),
        _col("created_at", "datetime"),
    ],
    "stock_counts": [
        _col("id", "id"), _col("count_date", "date", required=True),
        _col("status", "enum", choices=COUNT_STATUSES, default="draft"),
        _col("notes", "text", max_len=1000), _col("created_at", "datetime"),
    ],
    "count_items": [
        _col("id", "id"),
        _col("count_id", "fk", ref="stock_counts", required=True),
        _col("batch_id", "fk", ref="batches", required=True),
        _col("expected_quantity", "int", minimum=0, maximum=_MAX_QTY,
             required=True),
        _col("counted_quantity", "int", minimum=0, maximum=_MAX_QTY,
             required=True),
        _col("variance", "int", minimum=-_MAX_QTY, maximum=_MAX_QTY,
             required=True),
        _col("created_at", "datetime"),
    ],
}

COLUMNS = {table: tuple(c["name"] for c in cols)
           for table, cols in _SCHEMAS.items()}

_SETTINGS_KEYS = ("pharmacy_name", "currency", "tax_bp", "expiry_warn_days")


# -- store adapter --------------------------------------------------------
def _row_to_dict(row, columns):
    if isinstance(row, dict):
        return dict(row)
    try:
        return dict(row)
    except (TypeError, ValueError):
        return dict(zip(columns, row))


def _query(store, sql, params, columns):
    all_fn = getattr(store, "all", None)
    if callable(all_fn):
        try:
            rows = all_fn(sql, params)
        except TypeError:
            rows = all_fn(sql)
        return [_row_to_dict(r, columns) for r in rows]
    conn = getattr(store, "conn", None) or getattr(store, "connection", None)
    if conn is None:
        raise ValidationError("store does not provide a query interface")
    return [_row_to_dict(r, columns)
            for r in conn.execute(sql, params).fetchall()]


def _execute(store, sql, params):
    execute_fn = getattr(store, "execute", None)
    if callable(execute_fn):
        return execute_fn(sql, params)
    conn = getattr(store, "conn", None) or getattr(store, "connection", None)
    if conn is None:
        raise ValidationError("store does not provide an execute interface")
    return conn.execute(sql, params)


def _transaction(store):
    txn = getattr(store, "transaction", None)
    if callable(txn):
        return txn()
    conn = getattr(store, "conn", None) or getattr(store, "connection", None)
    if conn is None:
        raise ValidationError("store does not provide a transaction interface")

    @contextlib.contextmanager
    def _fallback():
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    return _fallback()


def _check_table(table):
    if table not in TABLES:
        raise ValidationError(
            f"unknown table {table!r}; expected one of: {', '.join(TABLES)}")
    return table


def _actual_columns(store, table):
    """Column names present in the live table (older databases may lag)."""
    try:
        rows = _query(store, f"PRAGMA table_info({table})", (),
                      ("cid", "name", "type", "notnull", "dflt_value", "pk"))
    except Exception:
        return None
    names = {row.get("name") for row in rows}
    return names or None


# -- export ----------------------------------------------------------------
def guard_formula_cell(value):
    """Prefix a spreadsheet-formula-looking text cell with a quote.

    Negative numbers (``-12``, ``-1.50``) stay numeric. Leading spaces
    or a byte-order mark before a trigger character, and the pipe DDE
    trigger, are guarded too because spreadsheet apps strip/ignore
    those prefixes. Non-strings are returned unchanged.
    """
    if not isinstance(value, str) or not value:
        return value
    stripped = value.lstrip(" \ufeff")
    if (stripped and stripped[0] in _FORMULA_TRIGGERS
            and not _NEGATIVE_NUMBER_RE.match(stripped)):
        return "'" + value
    return value


def export_csv(store, table):
    """Export one table as CSV text with formula-injection guarding."""
    _check_table(table)
    columns = COLUMNS[table]
    order = "key" if table == "settings" else "id"
    lock = getattr(store, "lock", None) or contextlib.nullcontext()
    with lock:
        actual = _actual_columns(store, table)
        present = [c for c in columns if actual is None or c in actual]
        rows = _query(
            store,
            f"SELECT {', '.join(present)} FROM {table} ORDER BY {order}",
            (), tuple(present))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        cells = []
        for column in columns:
            value = row.get(column)
            if value is None:
                cells.append("")
            elif isinstance(value, str):
                cells.append(guard_formula_cell(value))
            else:
                cells.append(value)
        writer.writerow(cells)
    return buffer.getvalue()


# -- import: value validation ----------------------------------------------
def _unescape(cell):
    if len(cell) >= 2 and cell[0] == "'":
        rest = cell[1:].lstrip(" \ufeff")
        if rest and rest[0] in _FORMULA_TRIGGERS:
            return cell[1:]
    return cell


def _validate_text(raw, spec):
    value = raw.strip()
    if not value:
        if spec.get("required"):
            raise ValidationError(f"{spec['name']} is required")
        return spec.get("default", "")
    max_len = spec.get("max_len", 200)
    if len(value) > max_len:
        raise ValidationError(f"{spec['name']} exceeds {max_len} characters")
    for ch in value:
        code = ord(ch)
        if ((code < 32 and ch not in ("\n", "\r", "\t"))
                or 127 <= code <= 159 or ch in _BIDI_CONTROLS):
            raise ValidationError(f"{spec['name']} contains control characters")
    return value


def _validate_int(raw, spec):
    value = raw.strip()
    if not value:
        if "default" in spec:
            return spec["default"]
        if spec.get("required"):
            raise ValidationError(f"{spec['name']} is required")
        return None
    if not _INT_RE.match(value):
        raise ValidationError(f"{spec['name']} must be an integer")
    number = int(value)
    minimum, maximum = spec.get("minimum"), spec.get("maximum")
    if minimum is not None and number < minimum:
        raise ValidationError(f"{spec['name']} must be at least {minimum}")
    if maximum is not None and number > maximum:
        raise ValidationError(f"{spec['name']} must be at most {maximum}")
    return number


def _validate_datetime(raw, spec):
    """Strict ``created_at``: exactly ``YYYY-MM-DD HH:MM:SS`` (ASCII)."""
    value = raw.strip()
    if not value:
        return None
    if not _DATETIME_RE.match(value):
        raise ValidationError(
            f"{spec['name']} must be YYYY-MM-DD HH:MM:SS")
    try:
        validate_date(value[:10], spec["name"])
        _dt.datetime(
            int(value[0:4]), int(value[5:7]), int(value[8:10]),
            int(value[11:13]), int(value[14:16]), int(value[17:19]))
    except (ValidationError, ValueError):
        raise ValidationError(
            f"{spec['name']} must be YYYY-MM-DD HH:MM:SS") from None
    return value


def _validate_value(raw, spec):
    kind = spec["kind"]
    if kind == "text":
        return _validate_text(raw, spec)
    if kind == "email":
        value = _validate_text(raw, {**spec, "max_len": 200})
        if value and not _EMAIL_RE.match(value):
            raise ValidationError(f"{spec['name']} is not a valid email")
        return value
    if kind in ("int", "fk", "id"):
        merged = dict(spec)
        if kind in ("fk", "id"):
            merged.setdefault("minimum", 1)
            merged.setdefault("maximum", _MAX_QTY)
        return _validate_int(raw, merged)
    if kind == "bool":
        value = raw.strip().lower()
        if not value:
            return spec.get("default", 0)
        if value not in _BOOL_VALUES:
            raise ValidationError(f"{spec['name']} must be 0 or 1")
        return _BOOL_VALUES[value]
    if kind == "enum":
        value = raw.strip()
        if not value:
            if "default" in spec:
                return spec["default"]
            raise ValidationError(f"{spec['name']} is required")
        if value not in spec["choices"]:
            raise ValidationError(
                f"{spec['name']} must be one of: {', '.join(spec['choices'])}")
        return value
    if kind == "date":
        value = raw.strip()
        if not value:
            if spec.get("required"):
                raise ValidationError(f"{spec['name']} is required")
            return spec.get("empty", "")
        if spec["name"] == "date_of_birth":
            # Birth dates legitimately predate the operational date range.
            if not _DATE_ONLY_RE.match(value):
                raise ValidationError(
                    "date_of_birth must be a YYYY-MM-DD date")
            try:
                parsed = _dt.date.fromisoformat(value)
            except ValueError:
                raise ValidationError(
                    "date_of_birth must be a YYYY-MM-DD date") from None
            if parsed.isoformat() != value or not 1900 <= parsed.year <= 2100:
                raise ValidationError(
                    "date_of_birth must be a YYYY-MM-DD date")
            return value
        return validate_date(value, spec["name"])
    if kind == "datetime":
        return _validate_datetime(raw, spec)
    raise AssertionError(f"unknown column kind {kind!r}")  # pragma: no cover


def _validate_settings_row(values, errors, row_no):
    key, value = values.get("key"), values.get("value")
    if key not in _SETTINGS_KEYS:
        errors.append(
            f"row {row_no}: unknown settings key {key!r}; "
            f"expected one of: {', '.join(_SETTINGS_KEYS)}")
        return
    if key == "currency" and not _CURRENCY_RE.match(value or ""):
        errors.append(f"row {row_no}: currency must be 3 uppercase letters")
    elif key in ("tax_bp", "expiry_warn_days"):
        limit = 10000 if key == "tax_bp" else 3650
        if not _INT_RE.match(value or "") or not 0 <= int(value) <= limit:
            errors.append(
                f"row {row_no}: {key} must be an integer 0..{limit}")
    elif key == "pharmacy_name" and not (value or "").strip():
        errors.append(f"row {row_no}: pharmacy_name is required")


def _cross_field_checks(table, values, row_no, errors):
    def err(message):
        errors.append(f"row {row_no}: {message}")

    if table == "products":
        # Category drives the safety flags (service rule).
        if values.get("category") == "controlled":
            values["controlled"] = 1
        if values.get("category") in ("controlled", "prescription"):
            values["requires_prescription"] = 1
        if values.get("controlled"):
            values["requires_prescription"] = 1
    if table == "batches":
        if (values.get("expiry_date") and values.get("received_date")
                and values["expiry_date"] < values["received_date"]):
            err("expiry_date must not be before received_date")
        if (values.get("quantity_on_hand") is not None
                and values.get("quantity_received") is not None
                and values["quantity_on_hand"]
                > values["quantity_received"]):
            err("quantity_on_hand must not exceed quantity_received")
    if table == "customers":
        dob = values.get("date_of_birth")
        if dob and dob > today_iso():
            err("date_of_birth must not be in the future")
    if table == "prescriptions":
        if (values.get("valid_until") and values.get("issued_date")
                and values["valid_until"] < values["issued_date"]):
            err("valid_until must not be before issued_date")
    if table == "prescription_items":
        if (values.get("quantity_dispensed") is not None
                and values.get("quantity_prescribed") is not None
                and values["quantity_dispensed"]
                > values["quantity_prescribed"]):
            err("quantity_dispensed must not exceed quantity_prescribed")
        if (values.get("refills_used") is not None
                and values.get("refills_allowed") is not None
                and values["refills_used"] > values["refills_allowed"]):
            err("refills_used must not exceed refills_allowed")
    if table == "sales":
        parts = [values.get(k) for k in
                 ("subtotal_cents", "tax_cents", "total_cents")]
        if None not in parts and parts[0] + parts[1] != parts[2]:
            err("total_cents must equal subtotal_cents + tax_cents")
    if table == "sale_items":
        parts = [values.get(k) for k in
                 ("quantity", "unit_price_cents", "line_total_cents")]
        if None not in parts and parts[0] * parts[1] != parts[2]:
            err("line_total_cents must equal quantity * unit_price_cents")
    if table == "po_items":
        if (values.get("quantity_received") is not None
                and values.get("quantity_ordered") is not None
                and values["quantity_received"]
                > values["quantity_ordered"]):
            err("quantity_received must not exceed quantity_ordered")
    if table == "count_items":
        parts = [values.get(k) for k in
                 ("expected_quantity", "counted_quantity", "variance")]
        if None not in parts and parts[1] - parts[0] != parts[2]:
            err("variance must equal counted_quantity - expected_quantity")
    if table == "recalls":
        if values.get("status") == "closed" and not values.get("closed_date"):
            err("closed_date is required for a closed recall")
        if (values.get("closed_date") and values.get("announced_date")
                and values["closed_date"] < values["announced_date"]):
            err("closed_date must not be before announced_date")


# -- import: database-aware checks ------------------------------------------
def _id_set(store, table):
    rows = _query(store, f"SELECT id FROM {table}", (), ("id",))
    return {row["id"] for row in rows}


def _db_checks(store, table, parsed_rows, errors):
    """FK existence, unique keys and cross-table consistency."""
    specs = {c["name"]: c for c in _SCHEMAS[table]}
    fk_ids = {}
    for name, spec in specs.items():
        if spec["kind"] == "fk":
            fk_ids[name] = _id_set(store, spec["ref"])

    existing_ids = _id_set(store, table) if table != "settings" else set()
    seen_ids, seen_keys = set(), set()
    existing_unique, unique_of = set(), None
    if table == "products":
        existing_unique = {
            r["sku"].lower() for r in _query(
                store, "SELECT sku FROM products", (), ("sku",))}
        unique_of = lambda v: v.get("sku", "").lower()  # noqa: E731
    elif table == "batches":
        existing_unique = {
            (r["product_id"], r["lot"], r["expiry_date"]) for r in _query(
                store,
                "SELECT product_id, lot, expiry_date FROM batches", (),
                ("product_id", "lot", "expiry_date"))}
        unique_of = lambda v: (v.get("product_id"), v.get("lot"),  # noqa: E731
                               v.get("expiry_date"))
    elif table == "po_items":
        existing_unique = {
            (r["po_id"], r["product_id"]) for r in _query(
                store, "SELECT po_id, product_id FROM po_items", (),
                ("po_id", "product_id"))}
        unique_of = lambda v: (v.get("po_id"), v.get("product_id"))  # noqa: E731
    elif table == "prescription_items":
        existing_unique = {
            (r["prescription_id"], r["product_id"]) for r in _query(
                store,
                "SELECT prescription_id, product_id"
                " FROM prescription_items", (),
                ("prescription_id", "product_id"))}
        unique_of = lambda v: (v.get("prescription_id"),  # noqa: E731
                               v.get("product_id"))
    elif table == "count_items":
        existing_unique = {
            (r["count_id"], r["batch_id"]) for r in _query(
                store, "SELECT count_id, batch_id FROM count_items", (),
                ("count_id", "batch_id"))}
        unique_of = lambda v: (v.get("count_id"), v.get("batch_id"))  # noqa: E731
    elif table == "settings":
        unique_of = lambda v: v.get("key")  # noqa: E731

    batch_product, prescription_customer = {}, {}
    if table in ("sale_items", "stock_movements"):
        batch_product = {r["id"]: r["product_id"] for r in _query(
            store, "SELECT id, product_id FROM batches", (),
            ("id", "product_id"))}
    if table == "sales":
        prescription_customer = {r["id"]: r["customer_id"] for r in _query(
            store, "SELECT id, customer_id FROM prescriptions", (),
            ("id", "customer_id"))}
    open_recall_batches = set()
    if table == "recalls":
        open_recall_batches = {r["batch_id"] for r in _query(
            store, "SELECT batch_id FROM recalls WHERE status = 'open'",
            (), ("batch_id",))}
    sale_totals, paid_by_sale = {}, {}
    if table == "payments":
        sale_totals = {r["id"]: r["total_cents"] for r in _query(
            store, "SELECT id, total_cents FROM sales", (),
            ("id", "total_cents"))}
        for r in _query(
                store,
                "SELECT sale_id, COALESCE(SUM(amount_cents), 0) AS paid"
                " FROM payments WHERE voided = 0 GROUP BY sale_id", (),
                ("sale_id", "paid")):
            paid_by_sale[r["sale_id"]] = int(r["paid"])
    draft_counts = 0
    if table == "stock_counts":
        rows = _query(
            store,
            "SELECT COUNT(*) AS n FROM stock_counts WHERE status = 'draft'",
            (), ("n",))
        draft_counts = int(rows[0]["n"]) if rows else 0

    for row_no, values in parsed_rows:
        row_id = values.get("id")
        if row_id is not None:
            if row_id in existing_ids or row_id in seen_ids:
                errors.append(f"row {row_no}: duplicate id {row_id}")
            seen_ids.add(row_id)
        for name, valid_ids in fk_ids.items():
            ref = values.get(name)
            if ref is not None and ref not in valid_ids:
                errors.append(
                    f"row {row_no}: {name} {ref} does not exist in "
                    f"{specs[name]['ref']}")
        if unique_of is not None:
            key = unique_of(values)
            if key in seen_keys:
                errors.append(f"row {row_no}: duplicate unique key {key!r}")
            elif table != "settings" and key in existing_unique:
                errors.append(
                    f"row {row_no}: unique key {key!r} already exists")
            seen_keys.add(key)
        if table in ("sale_items", "stock_movements"):
            batch_id = values.get("batch_id")
            if (batch_id in batch_product
                    and values.get("product_id") is not None
                    and batch_product[batch_id] != values["product_id"]):
                errors.append(
                    f"row {row_no}: batch {batch_id} belongs to product "
                    f"{batch_product[batch_id]}, not {values['product_id']}")
        if table == "sales":
            rx_id, customer_id = (values.get("prescription_id"),
                                  values.get("customer_id"))
            if (rx_id in prescription_customer and customer_id is not None
                    and prescription_customer[rx_id] != customer_id):
                errors.append(
                    f"row {row_no}: prescription {rx_id} belongs to "
                    f"customer {prescription_customer[rx_id]}, "
                    f"not {customer_id}")
        if table == "recalls" and values.get("status") == "open":
            if values.get("batch_id") in open_recall_batches:
                errors.append(
                    f"row {row_no}: batch {values.get('batch_id')} already "
                    "has an open recall")
            open_recall_batches.add(values.get("batch_id"))
        if table == "payments" and not values.get("voided"):
            sale_id = values.get("sale_id")
            amount = values.get("amount_cents")
            if sale_id in sale_totals and amount is not None:
                paid_by_sale[sale_id] = paid_by_sale.get(sale_id, 0) + amount
                if paid_by_sale[sale_id] > sale_totals[sale_id]:
                    errors.append(
                        f"row {row_no}: non-voided payments for sale "
                        f"{sale_id} exceed the sale total "
                        f"({sale_totals[sale_id]} cents)")
        if table == "stock_counts" and values.get("status") == "draft":
            draft_counts += 1
            if draft_counts > 1:
                errors.append(
                    f"row {row_no}: only one draft stock count may exist")


# -- import: main entry point ------------------------------------------------
def import_csv(store, table, text):
    """Import CSV ``text`` into ``table`` atomically; return row count.

    See the module docstring for the validation contract. Importing
    sales does not deduct stock.
    """
    _check_table(table)
    if not isinstance(text, str):
        raise ValidationError("CSV input must be text")
    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ValidationError("CSV input exceeds the 10 MB limit")
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise ValidationError("CSV input is empty; a header row is required")

    try:
        raw_rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ValidationError(f"could not parse CSV: {exc}") from None
    if not raw_rows:
        raise ValidationError("CSV input is empty; a header row is required")

    columns = COLUMNS[table]
    header = [cell.strip() for cell in raw_rows[0]]
    optional = {"id", "created_at", "refill_cycle", "rx_cycle"} & set(columns)
    required_columns = [c for c in columns if c not in optional]
    if len(set(header)) != len(header):
        raise ValidationError("CSV header contains duplicate columns")
    missing = [c for c in required_columns if c not in header]
    unknown = [c for c in header if c not in columns]
    if missing or unknown:
        problems = []
        if missing:
            problems.append(f"missing columns: {', '.join(missing)}")
        if unknown:
            problems.append(f"unknown columns: {', '.join(unknown)}")
        raise ValidationError(
            "CSV header does not match table columns ("
            + "; ".join(problems) + ")")

    data_rows = [(index + 2, row) for index, row in enumerate(raw_rows[1:])
                 if row and any(cell.strip() for cell in row)]
    if len(data_rows) > MAX_IMPORT_ROWS:
        raise ValidationError(
            f"CSV input exceeds the {MAX_IMPORT_ROWS} row limit")

    specs = {c["name"]: c for c in _SCHEMAS[table]}
    errors, parsed_rows = [], []
    for row_no, row in data_rows:
        if len(row) != len(header):
            errors.append(
                f"row {row_no}: expected {len(header)} fields, "
                f"got {len(row)}")
            continue
        raw = {name: _unescape(cell) for name, cell in zip(header, row)}
        values = {}
        for name in columns:
            if name not in raw:
                values[name] = None  # omitted id/created_at: DB assigns
                continue
            try:
                values[name] = _validate_value(raw[name], specs[name])
            except ValidationError as exc:
                errors.append(f"row {row_no}: {exc}")
                values[name] = None
        if table == "settings":
            _validate_settings_row(values, errors, row_no)
        else:
            _cross_field_checks(table, values, row_no, errors)
        parsed_rows.append((row_no, values))

    lock = getattr(store, "lock", None) or contextlib.nullcontext()
    with lock:
        # Database-aware checks run even when some rows already failed,
        # so the caller gets the full error list in one pass.
        _db_checks(store, table, parsed_rows, errors)
        if errors:
            shown = errors[:50]
            message = "CSV import rejected; no rows were written:\n" + \
                "\n".join(shown)
            if len(errors) > len(shown):
                message += f"\n... and {len(errors) - len(shown)} more errors"
            raise ValidationError(message)
        try:
            with _transaction(store):
                for _row_no, values in parsed_rows:
                    _insert_row(store, table, values)
        except ValidationError:
            raise
        except Exception as exc:  # sqlite3.IntegrityError and friends
            raise ValidationError(
                f"CSV import rejected; no rows were written: {exc}"
            ) from None
    return len(parsed_rows)


def _insert_row(store, table, values):
    if table == "settings":
        _execute(store, """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (values["key"], values["value"]))
        return
    actual = _actual_columns(store, table)
    columns = [c for c in COLUMNS[table]
               if not (c in ("id", "created_at", "refill_cycle", "rx_cycle")
                       and values.get(c) is None)
               and (actual is None or c in actual)]
    placeholders = ", ".join("?" for _ in columns)
    _execute(
        store,
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"VALUES ({placeholders})",
        tuple(values[c] for c in columns))
    if table == "recalls" and values.get("status") == "open":
        # An open recall means the batch is recalled stock, whatever
        # status the batch row currently carries.
        _execute(store,
                 "UPDATE batches SET status = 'recalled' WHERE id = ?",
                 (values["batch_id"],))
