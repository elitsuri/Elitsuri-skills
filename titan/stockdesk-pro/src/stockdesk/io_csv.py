"""StockDesk Pro CSV import and export.

Fixed headers in English. Products:
``sku,name,category,supplier_name,cost_agorot,price_agorot,
reorder_point,reorder_qty,active,on_hand`` (``on_hand`` for export only,
ignored on import). Suppliers:
``name,contact_name,email,phone,lead_time_days,notes``. Movements:
``id,product_id,sku,kind,qty_delta,unit_cost_agorot,ref,note,created_at``.

Formula injection protection: On export, any text cell starting with ``=``, ``+``, ``-``,
``@``, tab, or CR is prefixed with ``'`` so that a spreadsheet application does not execute
it as a formula. On import, the prefix is stripped only when it matches the exact pattern
added by the export (a cell starting with ``'`` followed by ``=``/``+``/``-``/``@``),
so a value like ``+972...`` returns in a roundtrip as it was, and other values
remain unchanged.

Import is an upsert (products by ``sku``, suppliers by ``name``). An invalid row
is logged to ``errors`` with the row number (header = row 1) and does not abort the
rest of the import. A column missing from the header does not touch the field on update and gets a default on creation; an existing column with an empty cell clears a text field. A non-existent ``supplier_name``
creates a new supplier with that name, so a full export-import works even
for an empty database without requiring a special order of operations.
"""

from __future__ import annotations

import csv
import io
import re

from .domain import require_int, require_text, validate_email, validate_sku
from .errors import NotFoundError, StockDeskError, ValidationError

__all__ = [
    "PRODUCT_COLUMNS",
    "SUPPLIER_COLUMNS",
    "MOVEMENT_COLUMNS",
    "export_products_csv",
    "export_suppliers_csv",
    "export_movements_csv",
    "import_products_csv",
    "import_suppliers_csv",
]

PRODUCT_COLUMNS = (
    "sku", "name", "category", "supplier_name", "cost_agorot",
    "price_agorot", "reorder_point", "reorder_qty", "active", "on_hand",
)
SUPPLIER_COLUMNS = (
    "name", "contact_name", "email", "phone", "lead_time_days", "notes",
)
MOVEMENT_COLUMNS = (
    "id", "product_id", "sku", "kind", "qty_delta",
    "unit_cost_agorot", "ref", "note", "created_at",
)

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_INT_RE = re.compile(r"^-?\d+$")
_TRUE_WORDS = {"1", "true", "yes", "כן"}
_FALSE_WORDS = {"0", "false", "no", "לא"}


def _escape_cell(value):
    """Protects a text cell against formula injection; numbers pass through as-is."""
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _unescape_cell(value: str) -> str:
    """Removes the formula-guard ``'`` prefix on import — only in the export format.

    Exact match: The cell starts with ``'`` and the next character is ``=``/``+``/``-``/``@``.
    Any other cell (including a ``'`` before a letter) is preserved as is.
    """
    if len(value) >= 2 and value[0] == "'" and value[1] in "=+-@":
        return value[1:]
    return value


def _text_cell(row, column: str) -> str:
    """Imported text cell: removal of formula-guard followed by strip."""
    return _unescape_cell(str(row.get(column, ""))).strip()


def _check_len(value: str, field: str, max_len: int) -> str:
    """Length limit as in Store.add_supplier/add_product."""
    if len(value) > max_len:
        raise ValidationError(
            f"השדה '{field}' ארוך מדי (מקסימום {max_len} תווים)"
        )
    return value


def _render(columns, rows) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_escape_cell(row.get(column, "")) for column in columns])
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_products_csv(store) -> str:
    """Exports all products (including inactive ones) with supplier name and current stock."""
    supplier_names = {int(s["id"]): s.get("name", "") for s in store.list_suppliers()}
    rows = []
    for product in store.list_products():
        supplier_id = product.get("supplier_id")
        rows.append(
            {
                "sku": product.get("sku", ""),
                "name": product.get("name", ""),
                "category": product.get("category", ""),
                "supplier_name": (
                    supplier_names.get(int(supplier_id), "")
                    if supplier_id is not None else ""
                ),
                "cost_agorot": int(product.get("cost_agorot") or 0),
                "price_agorot": int(product.get("price_agorot") or 0),
                "reorder_point": int(product.get("reorder_point") or 0),
                "reorder_qty": int(product.get("reorder_qty") or 0),
                "active": 1 if product.get("active") else 0,
                "on_hand": int(store.on_hand(product["id"])),
            }
        )
    return _render(PRODUCT_COLUMNS, rows)


def export_suppliers_csv(store) -> str:
    """Exports all suppliers."""
    rows = [
        {
            "name": supplier.get("name", ""),
            "contact_name": supplier.get("contact_name", ""),
            "email": supplier.get("email", ""),
            "phone": supplier.get("phone", ""),
            "lead_time_days": int(supplier.get("lead_time_days") or 0),
            "notes": supplier.get("notes", ""),
        }
        for supplier in store.list_suppliers()
    ]
    return _render(SUPPLIER_COLUMNS, rows)


def export_movements_csv(store) -> str:
    """Exports all inventory movements in chronological order (by ascending id)."""
    sku_by_id = {int(p["id"]): p.get("sku", "") for p in store.list_products()}
    conn = getattr(store, "conn", None)
    if conn is not None:
        movements = [
            dict(row)
            for row in conn.execute(
                "SELECT id, product_id, kind, qty_delta, unit_cost_agorot,"
                " ref, note, created_at FROM stock_movements ORDER BY id"
            )
        ]
    else:  # Interface backup without conn (unexpected according to specification)
        movements = sorted(
            store.list_movements(limit=100000), key=lambda m: int(m["id"])
        )
    rows = [
        {
            "id": int(m["id"]),
            "product_id": int(m["product_id"]),
            "sku": sku_by_id.get(int(m["product_id"]), ""),
            "kind": m.get("kind", ""),
            "qty_delta": int(m["qty_delta"]),
            "unit_cost_agorot": int(m.get("unit_cost_agorot") or 0),
            "ref": m.get("ref", ""),
            "note": m.get("note", ""),
            "created_at": m.get("created_at", ""),
        }
        for m in movements
    ]
    return _render(MOVEMENT_COLUMNS, rows)


# ---------------------------------------------------------------------------
# Import — helpers
# ---------------------------------------------------------------------------

def _read_rows(text, required_columns):
    """Parses CSV and returns (numbered rows, header error, or None).

    Row number is the file line number: header = 1, first data row = 2.
    Completely empty rows are skipped silently.
    """
    if not isinstance(text, str):
        raise ValidationError("תוכן ה־CSV חייב להיות טקסט")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return [], {"row": 1, "error": "קובץ CSV ריק: חסרה שורת כותרת"}
    headers = {(name or "").strip() for name in reader.fieldnames}
    missing = [c for c in required_columns if c not in headers]
    if missing:
        return [], {
            "row": 1,
            "error": "חסרות עמודות חובה בכותרת: " + ", ".join(missing),
        }
    rows = []
    for row_number, raw in enumerate(reader, start=2):
        row = {
            (key or "").strip(): (value if value is not None else "")
            for key, value in raw.items()
            if key is not None
        }
        if all(not str(value).strip() for value in row.values()):
            continue
        rows.append((row_number, row, headers))
    return rows, None


def _parse_int_cell(row, column, field_label) -> int:
    """Numeric cell: non-negative integer only; empty or non-numeric is a row error."""
    raw = str(row.get(column, "")).strip()
    if not _INT_RE.match(raw):
        raise ValidationError(f"השדה '{field_label}' חייב להיות מספר שלם (התקבל: {raw!r})")
    digits = raw.lstrip("-").lstrip("0") or "0"
    if len(digits) > 13:
        # Huge number is a row error, not an import crash (also int() limit).
        raise ValidationError(f"השדה '{field_label}' גדול מדי (התקבל: {raw[:20]}…)")
    return require_int(int(raw), field_label, min_value=0)


def _parse_active_cell(row) -> int:
    raw = str(row.get("active", "")).strip().lower()
    if raw in _TRUE_WORDS:
        return 1
    if raw in _FALSE_WORDS:
        return 0
    raise ValidationError(f"השדה 'active' חייב להיות 0 או 1 (התקבל: {raw!r})")


# ---------------------------------------------------------------------------
# Product import
# ---------------------------------------------------------------------------

def import_products_csv(store, text) -> dict:
    """Imports products as an upsert by ``sku``.

    Returns ``{created, updated, errors: [{row, error}]}``. ``on_hand``
    is ignored — stock changes only via movements. An empty ``supplier_name``
    disconnects a supplier; an unknown name creates a new supplier. An invalid row does not stop the rest.
    """
    rows, header_error = _read_rows(text, ("sku", "name"))
    result = {"created": 0, "updated": 0, "errors": []}
    if header_error is not None:
        result["errors"].append(header_error)
        return result

    suppliers_by_name = {s.get("name"): s for s in store.list_suppliers()}

    def supplier_id_for(name: str):
        if not name:
            return None
        found = suppliers_by_name.get(name)
        if found is None:
            found = store.add_supplier({"name": name})
            suppliers_by_name[found.get("name")] = found
        return int(found["id"])

    numeric_columns = ("cost_agorot", "price_agorot", "reorder_point", "reorder_qty")
    for row_number, row, headers in rows:
        try:
            # Full row validation before any write — especially before creating
            # a new supplier, so that an erroneous row does not leave an orphaned supplier.
            sku = validate_sku(_text_cell(row, "sku"))
            data: dict = {
                "name": require_text(_text_cell(row, "name"), "name")
            }
            if "category" in headers:
                data["category"] = _check_len(
                    _text_cell(row, "category"), "category", 500
                )
            supplier_name = None
            if "supplier_name" in headers:
                supplier_name = _check_len(
                    _text_cell(row, "supplier_name"), "supplier_name", 200
                )
            for column in numeric_columns:
                if column in headers:
                    data[column] = _parse_int_cell(row, column, column)
            if "active" in headers:
                data["active"] = _parse_active_cell(row)
            if supplier_name is not None:
                data["supplier_id"] = supplier_id_for(supplier_name)

            try:
                existing = store.get_product_by_sku(sku)
            except NotFoundError:
                existing = None
            if existing is None:
                store.add_product({"sku": sku, **data})
                result["created"] += 1
            else:
                store.update_product(int(existing["id"]), data)
                result["updated"] += 1
        except StockDeskError as exc:
            result["errors"].append({"row": row_number, "error": str(exc)})
    return result


# ---------------------------------------------------------------------------
# Supplier import
# ---------------------------------------------------------------------------

def import_suppliers_csv(store, text) -> dict:
    """Imports suppliers as an upsert by ``name``.

    Returns ``{created, updated, errors: [{row, error}]}``. Store has no
    ``update_supplier`` in the spec, so updating an existing supplier is done via direct SQL
    through ``store.conn`` on allowed columns only, after domain validation.
    """
    rows, header_error = _read_rows(text, ("name",))
    result = {"created": 0, "updated": 0, "errors": []}
    if header_error is not None:
        result["errors"].append(header_error)
        return result

    suppliers_by_name = {s.get("name"): s for s in store.list_suppliers()}
    # Length limits identical to Store.add_supplier, also in the direct update path.
    text_columns = {"contact_name": 500, "phone": 50, "notes": 1000}

    for row_number, row, headers in rows:
        try:
            name = require_text(_text_cell(row, "name"), "name")
            data: dict = {"name": name}
            for column, max_len in text_columns.items():
                if column in headers:
                    data[column] = _check_len(
                        _text_cell(row, column), column, max_len
                    )
            if "email" in headers:
                data["email"] = validate_email(_text_cell(row, "email"))
            if "lead_time_days" in headers:
                data["lead_time_days"] = _parse_int_cell(
                    row, "lead_time_days", "lead_time_days"
                )

            existing = suppliers_by_name.get(name)
            if existing is None:
                created = store.add_supplier(data)
                suppliers_by_name[created.get("name")] = created
                result["created"] += 1
            else:
                updates = {k: v for k, v in data.items() if k != "name"}
                if updates:
                    assignments = ", ".join(f"{column} = ?" for column in updates)
                    # Without commit: If the caller wrapped it in an external transaction, the update is part of it (an external rollback cancels it too); without a transaction, the connection is in autocommit and the statement stands on its own.
                    # part of it (an external rollback cancels it too); without
                    # a transaction, the connection is in autocommit and the statement stands on its own.
                    store.conn.execute(
                        f"UPDATE suppliers SET {assignments} WHERE id = ?",
                        (*updates.values(), int(existing["id"])),
                    )
                    existing.update(updates)
                result["updated"] += 1
        except StockDeskError as exc:
            result["errors"].append({"row": row_number, "error": str(exc)})
    return result
