"""CSV import and export for InvoiceDesk Pro.

The format is deliberately small and strict:

* exact headers (a wrong header is a hard :class:`ValidationError`);
* at most 1 MiB of input and at most 5000 data rows per file;
* bad data rows are collected as row-numbered errors while good rows
  are imported, all inside one transaction (each row runs in a nested
  transaction / savepoint so one failing row cannot roll back the
  good rows around it);
* spreadsheet formula injection is neutralised on export by prefixing
  a single quote to any text cell whose first character is one of
  ``= + - @ | %`` or a tab / carriage return -- and also to a cell
  that already starts with a quote followed by one of those
  characters (one or more leading quotes), so a value like
  ``'=SUM(A1)`` keeps its quote through the round trip.  On import
  exactly one guard quote is stripped
  again, so values round-trip unchanged.  Numeric cells are never
  quote-prefixed.

All messages are English.  No personal data is involved; whatever the
caller stored is what is exported.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from .domain import CatalogItem, Client
from .errors import InvoiceDeskError, ValidationError

__all__ = [
    "ImportResult",
    "export_clients",
    "import_clients",
    "export_items",
    "import_items",
    "export_invoices_csv",
    "CLIENT_HEADER",
    "ITEM_HEADER",
    "INVOICE_HEADER",
    "MAX_CSV_BYTES",
    "MAX_CSV_ROWS",
]

MAX_CSV_BYTES = 1024 * 1024  # 1 MiB
MAX_CSV_ROWS = 5000

CLIENT_HEADER = [
    "name",
    "email",
    "phone",
    "address",
    "tax_id",
    "payment_terms_days",
    "notes",
]
ITEM_HEADER = ["sku", "name", "unit_price_cents", "tax_bps", "active"]
INVOICE_HEADER = [
    "number",
    "client_id",
    "client_name",
    "issue_date",
    "due_date",
    "status",
    "currency",
    "gross_cents",
    "paid_cents",
    "balance_cents",
]

# First characters that spreadsheet applications may interpret as the
# start of a formula (or, for tab/CR, as a way to smuggle one in).
_FORMULA_PREFIXES = frozenset("=+-@|%\t\r")

_INT_RE = re.compile(r"^-?\d+$")
_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})


@dataclass(frozen=True)
class ImportResult:
    """Outcome of a CSV import: how many rows landed, and row errors."""

    imported: int
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Formula-injection guard
# ---------------------------------------------------------------------------

def _quoted_formula(value: str) -> bool:
    """True if value is one or more quotes followed by a formula char."""
    stripped = value.lstrip("'")
    return (
        len(stripped) < len(value)
        and bool(stripped)
        and stripped[0] in _FORMULA_PREFIXES
    )


def _guard_cell(value: str) -> str:
    """Prefix a quote to a text cell that could be read as a formula.

    A value already starting with quote(s) followed by a formula
    character is guarded too (``'=x`` exports as ``''=x``); otherwise
    import would strip its real quote as if it were the guard.  With
    the matching one-quote strip on import this is exactly
    reversible for any number of leading quotes.
    """
    if value and value[0] in _FORMULA_PREFIXES:
        return "'" + value
    if _quoted_formula(value):
        return "'" + value
    return value


def _unguard_cell(value: str) -> str:
    """Strip exactly one export guard quote, restoring the original."""
    if _quoted_formula(value):
        return value[1:]
    return value


# ---------------------------------------------------------------------------
# Shared parsing helpers
# ---------------------------------------------------------------------------

def _check_bounds(text: str) -> None:
    if not isinstance(text, str):
        raise ValidationError("CSV input must be text.")
    if len(text.encode("utf-8")) > MAX_CSV_BYTES:
        raise ValidationError(
            f"CSV input exceeds the {MAX_CSV_BYTES} byte limit."
        )


def _read_rows(text: str, expected_header: list[str]) -> list[tuple[int, list[str]]]:
    """Validate bounds/header and return ``(row_number, cells)`` pairs.

    Row numbers are 1-based file line numbers (the header is row 1, so
    the first data row is row 2), matching what a user sees in an
    editor or spreadsheet.  Blank lines are ignored.
    """
    _check_bounds(text)
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise ValidationError("CSV input is empty; a header row is required.")
    try:
        raw_rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise ValidationError(f"CSV input could not be parsed: {exc}") from exc
    if not raw_rows:
        raise ValidationError("CSV input is empty; a header row is required.")
    header = raw_rows[0]
    if header != expected_header:
        raise ValidationError(
            "CSV header must be exactly: " + ",".join(expected_header)
        )
    rows: list[tuple[int, list[str]]] = []
    for index, cells in enumerate(raw_rows[1:], start=2):
        if not cells or all(cell.strip() == "" for cell in cells):
            continue
        rows.append((index, cells))
    if len(rows) > MAX_CSV_ROWS:
        raise ValidationError(
            f"CSV input exceeds the {MAX_CSV_ROWS} row limit."
        )
    return rows


#: Longest accepted integer literal.  Every numeric CSV field is far
#: below this; bounding the digit count turns an absurd literal (for
#: example 5000 digits, which Python's int parser rejects with a raw
#: ValueError) into an ordinary row error instead of aborting the
#: whole import.
_MAX_INT_DIGITS = 18


def _parse_int(value: str, field_name: str, *, default: int | None = None) -> int:
    text = value.strip()
    if text == "" and default is not None:
        return default
    if not _INT_RE.match(text):
        raise ValidationError(f"{field_name} must be a whole number.")
    if len(text.lstrip("-")) > _MAX_INT_DIGITS:
        raise ValidationError(f"{field_name} is out of range.")
    try:
        return int(text)
    except ValueError:
        raise ValidationError(
            f"{field_name} must be a whole number."
        ) from None


def _parse_bool(value: str, field_name: str, *, default: bool = True) -> bool:
    text = value.strip().lower()
    if text == "":
        return default
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ValidationError(f"{field_name} must be true or false.")


def _write_csv(header: list[str], rows: list[list[str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def _import_rows(store, parsed: list[tuple[int, object]], add) -> ImportResult:
    """Insert already-parsed records, collecting per-row failures.

    Everything runs inside one outer transaction; each row additionally
    runs in a nested transaction (savepoint) so a store-level failure
    on one row (for example a duplicate SKU) is reported for that row
    without discarding the good rows.
    """
    errors: list[str] = []
    imported = 0
    with store.transaction():
        for row_number, record in parsed:
            try:
                with store.transaction():
                    add(record)
            except InvoiceDeskError as exc:
                errors.append(f"Row {row_number}: {exc}")
            except Exception as exc:  # defensive: never abort the file
                errors.append(f"Row {row_number}: {exc}")
            else:
                imported += 1
    return ImportResult(imported=imported, errors=errors)


# ---------------------------------------------------------------------------
# Clients
# ---------------------------------------------------------------------------

def export_clients(store) -> str:
    """Export all clients as CSV text with the exact client header."""
    rows = [
        [
            _guard_cell(client.name),
            _guard_cell(client.email),
            _guard_cell(client.phone),
            _guard_cell(client.address),
            _guard_cell(client.tax_id),
            str(client.payment_terms_days),
            _guard_cell(client.notes),
        ]
        for client in store.list_clients()
    ]
    return _write_csv(CLIENT_HEADER, rows)


def import_clients(store, text: str) -> ImportResult:
    """Import clients from CSV text; bad rows are collected, not fatal."""
    rows = _read_rows(text, CLIENT_HEADER)
    parsed: list[tuple[int, object]] = []
    errors: list[str] = []
    for row_number, cells in rows:
        try:
            if len(cells) != len(CLIENT_HEADER):
                raise ValidationError(
                    f"expected {len(CLIENT_HEADER)} columns, got {len(cells)}."
                )
            name, email, phone, address, tax_id, terms, notes = (
                _unguard_cell(cell) for cell in cells
            )
            client = Client(
                id=None,
                name=name,
                email=email,
                phone=phone,
                address=address,
                tax_id=tax_id,
                payment_terms_days=_parse_int(
                    terms, "payment_terms_days", default=30
                ),
                notes=notes,
            )
        except ValidationError as exc:
            errors.append(f"Row {row_number}: {exc}")
        else:
            parsed.append((row_number, client))
    result = _import_rows(store, parsed, store.add_client)
    # Keep errors in file order regardless of which stage produced them.
    merged = sorted(
        errors + result.errors,
        key=lambda message: int(message.split(":", 1)[0].split()[1]),
    )
    return ImportResult(imported=result.imported, errors=merged)


# ---------------------------------------------------------------------------
# Catalog items
# ---------------------------------------------------------------------------

def export_items(store) -> str:
    """Export all catalog items as CSV text with the exact item header."""
    rows = [
        [
            _guard_cell(item.sku),
            _guard_cell(item.name),
            str(item.unit_price_cents),
            str(item.tax_bps),
            "true" if item.active else "false",
        ]
        for item in store.list_items()
    ]
    return _write_csv(ITEM_HEADER, rows)


def import_items(store, text: str) -> ImportResult:
    """Import catalog items from CSV text; bad rows are collected."""
    rows = _read_rows(text, ITEM_HEADER)
    parsed: list[tuple[int, object]] = []
    errors: list[str] = []
    for row_number, cells in rows:
        try:
            if len(cells) != len(ITEM_HEADER):
                raise ValidationError(
                    f"expected {len(ITEM_HEADER)} columns, got {len(cells)}."
                )
            sku, name, price, tax_bps, active = (
                _unguard_cell(cell) for cell in cells
            )
            item = CatalogItem(
                id=None,
                sku=sku.strip(),
                name=name,
                unit_price_cents=_parse_int(price, "unit_price_cents"),
                tax_bps=_parse_int(tax_bps, "tax_bps", default=0),
                active=_parse_bool(active, "active", default=True),
            )
        except ValidationError as exc:
            errors.append(f"Row {row_number}: {exc}")
        else:
            parsed.append((row_number, item))
    result = _import_rows(store, parsed, store.add_item)
    merged = sorted(
        errors + result.errors,
        key=lambda message: int(message.split(":", 1)[0].split()[1]),
    )
    return ImportResult(imported=result.imported, errors=merged)


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------

def export_invoices_csv(service, today: str) -> str:
    """One row per invoice: number, client, dates, status, amounts.

    Amounts are integer cents.  Status is the derived status (paid /
    partially_paid / overdue included) as of ``today``.
    """
    store = getattr(service, "store", None)
    if store is None:
        store = getattr(service, "_store", None)
    if store is None:
        raise ValidationError("Invoice service does not expose its store.")
    rows: list[list[str]] = []
    for document in store.list_documents(kind="invoice"):
        summary = service.summary(document.id, today)
        try:
            client_name = store.get_client(document.client_id).name
        except InvoiceDeskError:
            client_name = ""
        rows.append(
            [
                _guard_cell(document.number),
                str(document.client_id),
                _guard_cell(client_name),
                _guard_cell(document.issue_date),
                _guard_cell(document.due_date),
                _guard_cell(summary.derived_status),
                _guard_cell(document.currency),
                str(summary.gross_cents),
                str(summary.paid_cents),
                str(summary.balance_cents),
            ]
        )
    return _write_csv(INVOICE_HEADER, rows)
