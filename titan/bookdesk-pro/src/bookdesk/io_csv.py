"""CSV import and export for BookDesk Pro customers and services.

Formats (UTF-8 text, comma-separated, header row required)::

    customers: id,name,email,phone,notes
    services:  id,name,duration_minutes,price_cents,buffer_minutes,deposit_cents,active

The ``id`` column is written on export for reference.  On import the
header may be given with or without the leading ``id`` column; an id
value, when present, is validated but ignored because imported rows
always receive fresh ids from the store.  Any other header raises
:class:`~bookdesk.errors.ValidationError` before anything is imported.

``active`` is written as ``true``/``false`` (``1``/``0``/``yes``/``no``
are also accepted on import).  Money is integer cents and durations are
integer minutes, matching the domain conventions.

Safety rules:

- At most 5000 data rows per import, at most 1000 characters per cell,
  and a bounded total input size.  The reader is streamed and the
  import aborts as soon as a 5001st data row is seen, without
  materialising the rest of the file; echoed headers/values in error
  messages are truncated.
- Integers are parsed strictly (optional sign, digits only, bounded
  range) -- no floats, no thousands separators, no huge digit strings.
- Export guards against spreadsheet formula injection: a text cell
  whose value, after any leading single quotes, starts with ``=``,
  ``+``, ``-``, ``@``, ``|``, ``%`` (DDE-style payloads), tab, or
  carriage return is prefixed with one
  single quote.  Import removes exactly one such guard quote, so values
  such as ``=cmd``, ``'=cmd`` and ``''=cmd`` all round-trip exactly.
- Import is row by row: valid rows are imported, invalid rows are
  skipped and reported as ``"row N: <reason>"`` strings (the header is
  row 1).  Importing the same file twice creates duplicates; ids are
  never reused or overwritten.

Only the Python standard library is used.
"""

from __future__ import annotations

import csv
import io
import re

from .errors import BookDeskError, ValidationError

__all__ = [
    "CUSTOMER_HEADER",
    "SERVICE_HEADER",
    "MAX_IMPORT_ROWS",
    "MAX_CELL_CHARS",
    "export_customers",
    "import_customers",
    "export_services",
    "import_services",
]

MAX_IMPORT_ROWS = 5_000
MAX_CELL_CHARS = 1_000
_MAX_TEXT_CHARS = 10_000_000
_MAX_ID = 2_147_483_647
_MAX_CENTS = 100_000_000

CUSTOMER_HEADER = ["id", "name", "email", "phone", "notes"]
SERVICE_HEADER = [
    "id",
    "name",
    "duration_minutes",
    "price_cents",
    "buffer_minutes",
    "deposit_cents",
    "active",
]

_INT_RE = re.compile(r"^[+-]?\d+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "|", "%", "\t", "\r")
_MAX_ECHO_CHARS = 200



def _echo(value: str) -> str:
    """Truncated repr of user input for error messages (max ~200 chars)."""
    text = repr(value)
    if len(text) > _MAX_ECHO_CHARS:
        text = text[:_MAX_ECHO_CHARS] + "...(truncated)"
    return text


# ---------------------------------------------------------------------------
# Cell helpers
# ---------------------------------------------------------------------------

def _guard(cell: str) -> str:
    """Neutralise spreadsheet formula injection in an exported text cell.

    One quote is added when the cell is a run of zero or more quotes
    followed by a formula character; :func:`_unguard` removes exactly
    one quote in that situation, so the pair round-trips any value.
    """
    if cell.lstrip("'").startswith(_FORMULA_PREFIXES):
        return "'" + cell
    return cell


def _unguard(cell: str) -> str:
    """Undo :func:`_guard` so a round trip preserves the original value."""
    if cell.startswith("'") and cell[1:].lstrip("'").startswith(
        _FORMULA_PREFIXES
    ):
        return cell[1:]
    return cell


def _parse_int(value: str, field: str, minimum: int, maximum: int) -> int:
    """Parse a bounded integer strictly; reject floats and huge values."""
    text = value.strip()
    if not _INT_RE.match(text) or len(text.lstrip("+-")) > 10:
        raise ValidationError(f"{field} must be an integer, got {_echo(value)}")
    number = int(text)
    if not minimum <= number <= maximum:
        raise ValidationError(
            f"{field} must be between {minimum} and {maximum}, got {number}"
        )
    return number


def _parse_text(
    value: str,
    field: str,
    maximum: int,
    *,
    required: bool = True,
    strip: bool = True,
) -> str:
    """Unguard and validate a text cell.

    The cell-length cap is enforced separately on the raw cell; here the
    domain length limit for the field is checked so an over-long value
    is reported as a row error instead of reaching the store.
    """
    text = _unguard(value)
    if strip:
        text = text.strip()
    if required and not text.strip():
        raise ValidationError(f"{field} must not be empty")
    if len(text) > maximum:
        raise ValidationError(
            f"{field} must be at most {maximum} characters, got {len(text)}"
        )
    if "\x00" in text:
        raise ValidationError(f"{field} must not contain NUL characters")
    return text


def _parse_bool(value: str, field: str) -> bool:
    text = value.strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ValidationError(f"{field} must be true or false, got {_echo(value)}")


def _check_cells(row: list[str]) -> None:
    for cell in row:
        if len(cell) > MAX_CELL_CHARS:
            raise ValidationError(
                f"cell exceeds {MAX_CELL_CHARS} characters ({len(cell)})"
            )
        if "\x00" in cell:
            raise ValidationError("cell must not contain NUL characters")


def _read_rows(
    text: str, header: list[str], kind: str
) -> list[tuple[int, list[str] | str]]:
    """Validate the header and return ``(line_number, cells)`` data rows.

    A row with the wrong number of columns is returned with an error
    string in place of its cells so the caller can report it per row
    instead of rejecting the whole file.  A wrong header, an empty
    file, or more than :data:`MAX_IMPORT_ROWS` data rows raises
    :class:`ValidationError` before anything is imported.

    The CSV reader is consumed as a stream: rows are examined one at
    a time and the scan aborts as soon as a (MAX_IMPORT_ROWS + 1)th
    data row is seen, so an oversized file is never materialised as
    a list of all its rows (at most MAX_IMPORT_ROWS rows are kept).
    """
    if not isinstance(text, str):
        raise ValidationError(
            f"{kind} CSV input must be text, got {type(text).__name__}"
        )
    if len(text) > _MAX_TEXT_CHARS:
        raise ValidationError(
            f"{kind} CSV input is too large (over {_MAX_TEXT_CHARS} characters)"
        )
    # Tolerate a single leading UTF-8 BOM from spreadsheet programs.
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header_row = next(reader, None)
    except csv.Error as exc:
        raise ValidationError(
            f"{kind} CSV is malformed: {str(exc)[:_MAX_ECHO_CHARS]}"
        ) from exc
    if header_row is None:
        raise ValidationError(f"{kind} CSV is empty; expected a header row")
    found = [cell.strip() for cell in header_row]
    without_id = header[1:]
    if found == header:
        has_id = True
    elif found == without_id:
        has_id = False
    else:
        echoed = ",".join(found)
        if len(echoed) > _MAX_ECHO_CHARS:
            echoed = echoed[:_MAX_ECHO_CHARS] + "...(truncated)"
        raise ValidationError(
            f"{kind} CSV header must be {','.join(header)} "
            f"(id column optional), got {echoed}"
        )
    data: list[tuple[int, list[str]]] = []
    try:
        for line_number, row in enumerate(reader, start=2):
            if not row or not any(cell.strip() for cell in row):
                continue  # blank lines do not count as data rows
            if len(data) >= MAX_IMPORT_ROWS:
                raise ValidationError(
                    f"{kind} CSV has more than {MAX_IMPORT_ROWS} data "
                    f"rows; at most {MAX_IMPORT_ROWS} may be imported "
                    "at once"
                )
            data.append((line_number, row))
    except csv.Error as exc:
        raise ValidationError(
            f"{kind} CSV is malformed: {str(exc)[:_MAX_ECHO_CHARS]}"
        ) from exc
    width = len(header) if has_id else len(without_id)
    checked: list[tuple[int, list[str] | str]] = []
    for line_number, row in data:
        if len(row) != width:
            checked.append(
                (line_number, f"expected {width} columns, got {len(row)}")
            )
            continue
        # Normalise to the full header width so row parsers can always
        # unpack an id cell (blank when the column was omitted).
        checked.append((line_number, row if has_id else [""] + row))
    return checked


def _write_csv(header: list[str], rows: list[list[str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def _validate_id_cell(value: str) -> None:
    """An exported id is reference-only on import, but must be sane."""
    if value.strip():
        _parse_int(value, "id", 1, _MAX_ID)


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------

def export_customers(store) -> str:
    """Export all customers as CSV text, ordered by id."""
    rows = []
    for customer in sorted(store.list_customers(), key=lambda c: c.id or 0):
        rows.append(
            [
                str(customer.id),
                _guard(customer.name),
                _guard(customer.email or ""),
                _guard(customer.phone or ""),
                _guard(customer.notes or ""),
            ]
        )
    return _write_csv(CUSTOMER_HEADER, rows)


def _customer_fields(row: list[str]) -> dict:
    _check_cells(row)
    customer_id, name, email, phone, notes = row
    _validate_id_cell(customer_id)
    return {
        "name": _parse_text(name, "name", 120),
        "email": _parse_text(email, "email", 254, required=False),
        "phone": _parse_text(phone, "phone", 32, required=False),
        # Notes keep their exact spacing; only the guard quote is undone.
        "notes": _parse_text(notes, "notes", 500, required=False,
                              strip=False),
    }


def import_customers(store, text: str) -> tuple[int, list[str]]:
    """Import customers from CSV text, row by row.

    Returns ``(imported_count, row_errors)`` where each error is a
    ``"row N: <reason>"`` string.  A bad header or an over-long file
    raises :class:`ValidationError` before anything is imported.
    """
    imported = 0
    errors: list[str] = []
    for line_number, row in _read_rows(text, CUSTOMER_HEADER, "customers"):
        if isinstance(row, str):
            errors.append(f"row {line_number}: {row}")
            continue
        try:
            fields = _customer_fields(row)
            store.add_customer(**fields)
        except BookDeskError as exc:
            errors.append(f"row {line_number}: {exc}")
        else:
            imported += 1
    return imported, errors


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------

def export_services(store) -> str:
    """Export all services (active and inactive) as CSV text, by id."""
    rows = []
    for service in sorted(store.list_services(), key=lambda s: s.id or 0):
        rows.append(
            [
                str(service.id),
                _guard(service.name),
                str(service.duration_minutes),
                str(service.price_cents),
                str(service.buffer_minutes),
                str(service.deposit_cents),
                "true" if service.active else "false",
            ]
        )
    return _write_csv(SERVICE_HEADER, rows)


def _service_fields(row: list[str]) -> tuple[dict, bool]:
    _check_cells(row)
    service_id, name, duration, price, buffer_minutes, deposit, active = row
    _validate_id_cell(service_id)
    fields = {
        "name": _parse_text(name, "name", 120),
        "duration_minutes": _parse_int(duration, "duration_minutes", 5, 480),
        "price_cents": _parse_int(price, "price_cents", 0, _MAX_CENTS),
        "buffer_minutes": _parse_int(buffer_minutes, "buffer_minutes", 0, 120),
        "deposit_cents": _parse_int(deposit, "deposit_cents", 0, _MAX_CENTS),
    }
    if fields["deposit_cents"] > fields["price_cents"]:
        raise ValidationError("deposit_cents must not exceed price_cents")
    return fields, _parse_bool(active, "active")


def import_services(store, text: str) -> tuple[int, list[str]]:
    """Import services from CSV text, row by row.

    Returns ``(imported_count, row_errors)``; see
    :func:`import_customers` for the error policy.  A row marked
    inactive is created and then deactivated, so a round trip preserves
    the active flag.
    """
    imported = 0
    errors: list[str] = []
    for line_number, row in _read_rows(text, SERVICE_HEADER, "services"):
        if isinstance(row, str):
            errors.append(f"row {line_number}: {row}")
            continue
        try:
            fields, active = _service_fields(row)
            created = store.add_service(**fields)
            if not active:
                store.set_service_active(created.id, False)
        except BookDeskError as exc:
            errors.append(f"row {line_number}: {exc}")
        else:
            imported += 1
    return imported, errors
