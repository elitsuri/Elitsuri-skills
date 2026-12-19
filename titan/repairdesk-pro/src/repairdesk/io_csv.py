"""CSV import/export for RepairDesk Pro.

Kinds: ``customers``, ``technicians``, ``parts``, ``payments``.
Money columns are integer cents (``unit_price_cents``,
``amount_cents``); on import the decimal spellings ``unit_price`` and
``amount`` (e.g. ``49.90``) are also accepted.

Export guards against spreadsheet formula injection: any cell whose
text starts with ``=``, ``+``, ``-``, ``@``, tab, or carriage return is
prefixed with a single quote. Import reverses that exact prefix, so an
export/import round trip preserves values.

Import validates the header up front (unknown or missing columns abort
with :class:`ValidationError`), then processes rows one by one through
the service layer so every business rule (duplicates, bounds,
archived flags) applies. Row-level failures are collected, not fatal:
the result is ``{"imported": n, "skipped": n, "errors": [{"row": line,
"error": message}, ...]}`` where ``row`` is the 1-based line number in
the file (the header is line 1). Exact-duplicate payments (same ticket,
amount, date, method, and note) are skipped and reported rather than
double-recorded. Input is bounded to 1,000,000 characters and 10,000
data rows. Imports are not all-or-nothing: each good row commits.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from . import domain, services
from .errors import RepairDeskError, ValidationError

__all__ = ["export_csv", "import_csv", "KINDS"]

KINDS = ("customers", "technicians", "parts", "payments")

MAX_IMPORT_CHARS = 1_000_000
MAX_IMPORT_ROWS = 10_000

_EXPORT_HEADERS: dict[str, list[str]] = {
    "customers": ["id", "name", "email", "phone", "archived"],
    "technicians": ["id", "name", "specialty", "max_open_tickets", "archived"],
    "parts": [
        "id", "sku", "name", "unit_price_cents", "stock_qty",
        "reorder_level", "archived",
    ],
    "payments": ["id", "ticket_id", "amount_cents", "paid_on", "method", "note"],
}

# Columns accepted on import, and the subset that must be present.
_IMPORT_COLUMNS: dict[str, set[str]] = {
    "customers": {"id", "name", "email", "phone", "archived"},
    "technicians": {"id", "name", "specialty", "max_open_tickets", "archived"},
    "parts": {
        "id", "sku", "name", "unit_price_cents", "unit_price",
        "stock_qty", "reorder_level", "archived",
    },
    "payments": {
        "id", "ticket_id", "amount_cents", "amount", "paid_on",
        "method", "note",
    },
}
_IMPORT_REQUIRED: dict[str, set[str]] = {
    "customers": {"name"},
    "technicians": {"name"},
    "parts": {"sku", "name"},
    "payments": {"ticket_id"},
}

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_INT_RE = re.compile(r"^[+-]?\d+$")


def _check_kind(kind: Any) -> str:
    kind = domain.clean_text(kind, "kind", required=True, max_length=30).lower()
    if kind not in KINDS:
        raise ValidationError(
            f"kind must be one of: {', '.join(KINDS)}", field="kind"
        )
    return kind


def _guard_cell(value: Any) -> Any:
    """Prefix formula-looking text cells with a single quote.

    Cells that already start with a quote followed by a formula prefix
    (``'=...``) are guarded too, so the import-side unguard can tell a
    literal leading quote from the guard itself and the round trip
    preserves the original value exactly.
    """
    if isinstance(value, str) and _formula_like(value):
        return "'" + value
    return value


def _formula_like(value: str) -> bool:
    """True for formula prefixes, optionally behind leading quotes."""
    stripped = value.lstrip("'")
    return stripped[:1] in _FORMULA_PREFIXES


def _unguard_cell(value: str) -> str:
    """Reverse the export formula guard for one cell."""
    if value[:1] == "'" and _formula_like(value[1:]):
        return value[1:]
    return value


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_csv(store: Any, kind: str) -> str:
    """Export one kind as CSV text (header row plus one row per record).

    Archived records are included with ``archived`` 1 so a round trip
    preserves them.
    """
    kind = _check_kind(kind)
    if kind == "customers":
        rows = store.list_customers(include_archived=True)
    elif kind == "technicians":
        rows = store.list_technicians(include_archived=True)
    elif kind == "parts":
        rows = store.list_parts(include_archived=True)
    else:
        rows = store.list_payments()
    headers = _EXPORT_HEADERS[kind]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_guard_cell(row.get(header, "")) for header in headers])
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Import helpers
# ---------------------------------------------------------------------------

def _parse_int(value: str, field: str) -> int:
    text = value.strip()
    if not _INT_RE.match(text):
        raise ValidationError(f"{field} must be a whole number", field=field)
    digits = text.lstrip("+-").lstrip("0") or "0"
    if len(digits) > 19:
        raise ValidationError(f"{field} is too large", field=field)
    return int(text)


def _parse_int_or(value: str, field: str, default: int) -> int:
    return default if not value.strip() else _parse_int(value, field)


def _parse_flag(value: str, field: str = "archived") -> bool:
    text = value.strip().lower()
    if text in ("", "0", "false", "no"):
        return False
    if text in ("1", "true", "yes"):
        return True
    raise ValidationError(f"{field} must be 0 or 1", field=field)


def _money_cents(row: dict[str, str], cents_field: str, decimal_field: str) -> int:
    cents_text = (row.get(cents_field) or "").strip()
    decimal_text = (row.get(decimal_field) or "").strip()
    if cents_text and decimal_text:
        raise ValidationError(
            f"give only one of {cents_field} and {decimal_field}",
            field=cents_field,
        )
    if cents_text:
        return domain.validate_money_cents(
            _parse_int(cents_text, cents_field), cents_field
        )
    if decimal_text:
        return domain.parse_money(decimal_text, decimal_field)
    raise ValidationError(
        f"{cents_field} (or {decimal_field}) is required", field=cents_field
    )


def _import_customer(store: Any, row: dict[str, str]) -> None:
    # Validate the whole row (including the archived flag) before
    # creating anything: an invalid row creates no record.
    name = domain.clean_text(
        row.get("name", ""), "name", required=True,
        max_length=domain.MAX_NAME_LENGTH)
    email = domain.clean_email(row.get("email", ""))
    phone = domain.clean_phone(row.get("phone", ""))
    archived = _parse_flag(row.get("archived", ""))
    with store.transaction():
        created = services.add_customer(
            store, name=name, email=email, phone=phone)
        if archived:
            services.archive_customer(store, created["id"])


def _import_technician(store: Any, row: dict[str, str]) -> None:
    name = domain.clean_text(
        row.get("name", ""), "name", required=True,
        max_length=domain.MAX_NAME_LENGTH)
    specialty = domain.clean_text(
        row.get("specialty", ""), "specialty",
        max_length=domain.MAX_NAME_LENGTH)
    max_open_tickets = domain.validate_int(
        _parse_int_or(
            row.get("max_open_tickets", ""),
            "max_open_tickets",
            domain.DEFAULT_MAX_OPEN_TICKETS,
        ),
        "max_open_tickets",
        min_value=domain.MIN_MAX_OPEN_TICKETS,
        max_value=domain.MAX_MAX_OPEN_TICKETS,
    )
    archived = _parse_flag(row.get("archived", ""))
    with store.transaction():
        created = services.add_technician(
            store, name=name, specialty=specialty,
            max_open_tickets=max_open_tickets)
        if archived:
            services.archive_technician(store, created["id"])


def _import_part(store: Any, row: dict[str, str]) -> None:
    sku = domain.clean_text(
        row.get("sku", ""), "sku", required=True,
        max_length=domain.MAX_SKU_LENGTH)
    name = domain.clean_text(
        row.get("name", ""), "name", required=True,
        max_length=domain.MAX_NAME_LENGTH)
    unit_price_cents = _money_cents(row, "unit_price_cents", "unit_price")
    stock_qty = domain.validate_int(
        _parse_int_or(row.get("stock_qty", ""), "stock_qty", 0),
        "stock_qty", min_value=0, max_value=domain.MAX_STOCK_QTY)
    reorder_level = domain.validate_int(
        _parse_int_or(row.get("reorder_level", ""), "reorder_level", 0),
        "reorder_level", min_value=0, max_value=domain.MAX_STOCK_QTY)
    archived = _parse_flag(row.get("archived", ""))
    with store.transaction():
        created = services.add_part(
            store, sku=sku, name=name,
            unit_price_cents=unit_price_cents, stock_qty=stock_qty,
            reorder_level=reorder_level)
        if archived:
            services.archive_part(store, created["id"])


def _import_payment(store: Any, row: dict[str, str]) -> str | None:
    """Import one payment; returns a skip reason for exact duplicates."""
    ticket_id = domain.validate_int(
        _parse_int(row.get("ticket_id", ""), "ticket_id"),
        "ticket_id", min_value=1, max_value=domain.MAX_ID)
    amount_cents = _money_cents(row, "amount_cents", "amount")
    if amount_cents <= 0:
        raise ValidationError(
            "amount_cents must be greater than zero", field="amount_cents"
        )
    paid_on = (row.get("paid_on") or "").strip() or domain.today_iso()
    paid_on = domain.validate_date(paid_on, "paid_on")
    method = domain.validate_payment_method(
        (row.get("method") or "").strip() or "cash"
    )
    note = domain.clean_text(
        row.get("note", ""), "note", max_length=domain.MAX_NOTE_LENGTH
    )
    # Dedupe check and recording happen in one transaction, so two
    # concurrent imports of the same payment record it exactly once.
    with store.transaction():
        duplicate = store.find_payment(
            ticket_id, amount_cents, paid_on, method, note)
        if duplicate is not None:
            return (
                f"duplicate payment skipped (already recorded as "
                f"payment {duplicate['id']})"
            )
        services.record_payment(
            store,
            ticket_id=ticket_id,
            amount_cents=amount_cents,
            paid_on=paid_on,
            method=method,
            note=note,
        )
    return None


_IMPORTERS = {
    "customers": _import_customer,
    "technicians": _import_technician,
    "parts": _import_part,
    "payments": _import_payment,
}


def import_csv(store: Any, kind: str, text: str) -> dict:
    """Import CSV text of one kind; see the module docstring for rules."""
    kind = _check_kind(kind)
    if not isinstance(text, str):
        raise ValidationError("import data must be CSV text", field="text")
    if len(text) > MAX_IMPORT_CHARS:
        raise ValidationError(
            f"import file is too large (over {MAX_IMPORT_CHARS} characters)",
            field="text",
        )
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise ValidationError("import file is empty", field="text")

    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        raw_rows = list(reader)
    except csv.Error as exc:
        raise ValidationError(f"invalid CSV: {exc}", field="text") from exc
    if not raw_rows:
        raise ValidationError("import file is empty", field="text")

    headers = [h.strip().lower() for h in raw_rows[0]]
    if not headers or any(not h for h in headers):
        raise ValidationError("import header has an empty column name",
                              field="text")
    if len(set(headers)) != len(headers):
        raise ValidationError("import header has duplicate columns",
                              field="text")
    unknown = sorted(set(headers) - _IMPORT_COLUMNS[kind])
    if unknown:
        raise ValidationError(
            f"unknown {kind} column(s): {', '.join(unknown)}", field="text"
        )
    missing = sorted(_IMPORT_REQUIRED[kind] - set(headers))
    if missing:
        raise ValidationError(
            f"missing required {kind} column(s): {', '.join(missing)}",
            field="text",
        )
    if kind == "parts" and not ({"unit_price_cents", "unit_price"} & set(headers)):
        raise ValidationError(
            "missing required parts column: unit_price_cents (or unit_price)",
            field="text",
        )
    if kind == "payments" and not ({"amount_cents", "amount"} & set(headers)):
        raise ValidationError(
            "missing required payments column: amount_cents (or amount)",
            field="text",
        )

    data_rows = raw_rows[1:]
    if len(data_rows) > MAX_IMPORT_ROWS:
        raise ValidationError(
            f"import file has too many rows (over {MAX_IMPORT_ROWS})",
            field="text",
        )

    imported = 0
    skipped = 0
    errors: list[dict[str, Any]] = []
    importer = _IMPORTERS[kind]
    for index, raw in enumerate(data_rows):
        line_number = index + 2  # header is line 1
        if not raw or all(not cell.strip() for cell in raw):
            continue  # blank lines are ignored, not errors
        if len(raw) != len(headers):
            skipped += 1
            errors.append(
                {
                    "row": line_number,
                    "error": (
                        f"expected {len(headers)} field(s), "
                        f"got {len(raw)}"
                    ),
                }
            )
            continue
        row = {
            header: _unguard_cell(cell) for header, cell in zip(headers, raw)
        }
        try:
            skip_reason = importer(store, row)
        except RepairDeskError as exc:
            skipped += 1
            errors.append({"row": line_number, "error": str(exc)})
            continue
        if skip_reason:
            skipped += 1
            errors.append({"row": line_number, "error": skip_reason})
        else:
            imported += 1
    return {"imported": imported, "skipped": skipped, "errors": errors}
