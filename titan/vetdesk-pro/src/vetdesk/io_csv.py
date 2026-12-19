"""CSV import and export for VetDesk Pro.

Export
------
``export_csv(store, entity, out)`` writes a header row plus one row per
record to the text stream ``out`` and returns the number of data rows.
Entities: owners, pets, staff, appointments, visits, vaccinations,
supplies, charges, payments.  Every cell passes through
:func:`vetdesk.domain.csv_safe_cell`, so spreadsheet formula injection
is neutralized, and ``None`` becomes an empty cell.  Money columns are
exported both as integer cents (``amount_cents`` / ``unit_price_cents``)
and as a plain decimal string (``amount`` / ``unit_price``) so an export
can be re-imported (subject to the duplicate rules below).

Import
------
``import_csv(store, entity, inp)`` imports owners, pets, vaccinations,
payments or supplies.  Input is bounded to 5 MB and 10,000 data rows
and is streamed row by row (never materialized in full).  For a
seekable stream the size/row bounds and header are pre-checked in a
first streaming pass, so an oversized file imports nothing; for a
non-seekable stream the bounds abort the import as soon as they are
exceeded, so rows already imported stay imported.  The header must
contain the required columns (extra columns, such as ``id`` from an
export, are ignored).  Rows are imported one at a time through the
service layer, each inside its own transaction, so one bad row never
aborts the rest and a failed row never persists partially; the import
as a whole is therefore per-row, not all-or-nothing.  The result is
``{"imported": n, "errors": [{"row": row_number, "error": message},
...]}`` where the header is row 1.

Owner ``archived`` and pet ``status`` columns are honored.  Duplicate
protection: a pet row whose microchip already exists is skipped as
an error row, and a payment row identical to an existing payment
(pet, amount, method, date, note) is skipped as an error row, so
re-importing the same file does not double-record pets or payments.

A leading single quote added by ``csv_safe_cell`` is stripped on import
for text fields, so formula-looking text round-trips exactly.

Only the Python standard library is used.
"""

from __future__ import annotations

import codecs
import contextlib
import csv
import os

from vetdesk import services
from vetdesk.domain import (
    add_months,
    csv_safe_cell,
    format_cents,
    parse_money_to_cents,
)
from vetdesk.errors import ValidationError, VetDeskError

__all__ = [
    "EXPORT_ENTITIES",
    "IMPORT_ENTITIES",
    "HEADERS",
    "REQUIRED_COLUMNS",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_ROWS",
    "export_csv",
    "import_csv",
    "export_all",
]

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000

EXPORT_ENTITIES = (
    "owners",
    "pets",
    "staff",
    "appointments",
    "visits",
    "vaccinations",
    "supplies",
    "charges",
    "payments",
)

IMPORT_ENTITIES = ("owners", "pets", "vaccinations", "payments", "supplies")

# Canonical export columns.  Any extra keys present in store rows are
# appended after these, so new fields are never silently dropped.
HEADERS = {
    "owners": ["id", "name", "phone", "email", "address", "notes", "archived"],
    "pets": [
        "id", "owner_id", "name", "species", "breed", "sex", "birth_date",
        "weight_kg", "microchip", "allergies", "notes", "status",
    ],
    "staff": ["id", "name", "role", "phone", "email", "active"],
    "appointments": [
        "id", "pet_id", "vet_id", "starts_at", "ends_at", "reason",
        "notes", "status",
    ],
    "visits": [
        "id", "pet_id", "visit_date", "diagnosis", "treatment", "vet_id",
        "appointment_id", "weight_kg", "notes",
    ],
    "vaccinations": [
        "id", "pet_id", "vaccine_type", "given_date", "validity_months",
        "due_date", "batch", "vet_id", "notes",
    ],
    "supplies": [
        "id", "name", "unit", "stock_qty", "reorder_level",
        "unit_price", "unit_price_cents",
    ],
    "charges": [
        "id", "pet_id", "description", "qty", "unit_price",
        "unit_price_cents", "charge_date", "visit_id", "voided",
    ],
    "payments": [
        "id", "pet_id", "amount", "amount_cents", "method", "paid_date",
        "note",
    ],
}

REQUIRED_COLUMNS = {
    "owners": ("name",),
    "pets": ("owner_id", "name", "species"),
    "vaccinations": ("pet_id", "vaccine_type", "given_date"),
    "payments": ("pet_id", "amount", "method", "paid_date"),
    "supplies": ("name",),
}

# Decimal-money column -> integer-cents source column, for export.
_DECIMAL_FROM_CENTS = {
    "amount": "amount_cents",
    "unit_price": "unit_price_cents",
}

_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")


def _row_to_dict(row):
    """Convert a store row (dict / sqlite3.Row / object) to a dict."""
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    keys = getattr(row, "keys", None)
    if callable(keys):
        return {key: row[key] for key in keys()}
    if hasattr(row, "__dict__"):
        return dict(vars(row))
    raise ValidationError(f"unsupported record type: {type(row).__name__}")


def _fetch_rows(store, entity):
    """Return all records for ``entity`` as a list of dicts."""
    if entity == "owners":
        rows = store.list_owners(include_archived=True)
    elif entity == "pets":
        rows = store.list_pets()
    elif entity == "staff":
        rows = store.list_staff(active_only=False)
    elif entity == "appointments":
        rows = store.list_appointments()
    elif entity == "visits":
        rows = store.list_visits()
    elif entity == "vaccinations":
        rows = store.list_vaccinations()
    elif entity == "supplies":
        rows = store.list_supplies()
    elif entity == "charges":
        rows = store.list_charges(include_voided=True)
    elif entity == "payments":
        rows = store.list_payments()
    else:  # pragma: no cover - guarded by caller
        raise ValidationError(f"unknown entity: {entity!r}")
    return [_row_to_dict(row) for row in rows]


def _cell_value(row, column):
    """Raw cell value for ``column``, deriving decimal money if needed."""
    if column in row and row[column] is not None:
        return row[column]
    cents_column = _DECIMAL_FROM_CENTS.get(column)
    if cents_column and isinstance(row.get(cents_column), int):
        return format_cents(row[cents_column])
    if column == "validity_months":
        # The store keeps due_date; recover the validity in whole months
        # so an exported vaccination re-imports with the same due date.
        given, due = row.get("given_date"), row.get("due_date")
        if given and due:
            try:
                gy, gm = int(given[:4]), int(given[5:7])
                dy, dm = int(due[:4]), int(due[5:7])
                months = (dy - gy) * 12 + (dm - gm)
                if months > 0 and add_months(given, months) == due:
                    return months
            except (ValueError, IndexError):
                pass
    return row.get(column)


def export_csv(store, entity, out):
    """Write ``entity`` records as CSV to text stream ``out``.

    Returns the number of data rows written.  Raises
    :class:`ValidationError` for an unknown entity.
    """
    if entity not in EXPORT_ENTITIES:
        raise ValidationError(
            f"unknown entity: {entity!r} "
            f"(expected one of: {', '.join(EXPORT_ENTITIES)})"
        )
    rows = _fetch_rows(store, entity)
    columns = list(HEADERS[entity])
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([csv_safe_cell(column) for column in columns])
    for row in rows:
        writer.writerow(
            [csv_safe_cell(_cell_value(row, column)) for column in columns]
        )
    return len(rows)


def export_all(store, directory):
    """Export every entity to ``<directory>/<entity>.csv``.

    Creates ``directory`` if needed and returns a dict mapping each
    entity name to the path written.
    """
    os.makedirs(directory, exist_ok=True)
    paths = {}
    for entity in EXPORT_ENTITIES:
        path = os.path.join(str(directory), f"{entity}.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            export_csv(store, entity, handle)
        paths[entity] = path
    return paths


# --------------------------------------------------------------------------
# Import helpers
# --------------------------------------------------------------------------

def _iter_lines(inp):
    """Yield text lines from ``inp`` streaming, enforcing the byte cap.

    Accepts text or binary streams (or any iterable of lines). Bytes
    read are counted as they arrive and exceeding MAX_IMPORT_BYTES
    raises ValidationError immediately, without reading the rest.
    Invalid UTF-8 also raises ValidationError, never UnicodeDecodeError.
    """
    total = 0
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    first = True
    try:
        iterator = iter(inp)
    except TypeError:
        iterator = None
    if iterator is None:
        read = getattr(inp, "read", None)
        if not callable(read):
            raise ValidationError("import input is not a readable stream.")

        def chunks():
            buffer = ""
            while True:
                chunk = read(8192)
                if not chunk:
                    break
                if isinstance(chunk, bytes):
                    yield chunk
                else:
                    buffer += chunk
                    lines = buffer.splitlines(keepends=True)
                    if lines and not lines[-1].endswith(("\n", "\r")):
                        buffer = lines.pop()
                    else:
                        buffer = ""
                    yield from lines
            if buffer:
                yield buffer

        iterator = chunks()
    try:
        for raw in iterator:
            if isinstance(raw, bytes):
                total += len(raw)
                if total > MAX_IMPORT_BYTES:
                    raise ValidationError("import file is larger than 5 MB.")
                try:
                    line = decoder.decode(raw)
                except UnicodeDecodeError:
                    raise ValidationError(
                        "import file is not valid UTF-8.") from None
            else:
                line = raw
                total += len(line.encode("utf-8", "surrogatepass"))
                if total > MAX_IMPORT_BYTES:
                    raise ValidationError("import file is larger than 5 MB.")
                if first and line.startswith("\ufeff"):
                    line = line[1:]
            first = False
            yield line
    except UnicodeDecodeError:
        raise ValidationError("import file is not valid UTF-8.") from None


def _validate_header(reader, entity):
    if not reader.fieldnames or all(
            not (name or "").strip() for name in reader.fieldnames):
        raise ValidationError("import file is empty or has no header row.")
    header = [(name or "").strip() for name in reader.fieldnames]
    missing = [c for c in REQUIRED_COLUMNS[entity] if c not in header]
    # Payments may carry integer cents instead of a decimal amount.
    if entity == "payments" and missing == ["amount"] \
            and "amount_cents" in header:
        missing = []
    if missing:
        raise ValidationError(
            "import header is missing required column(s): "
            + ", ".join(missing)
        )
    return header


def _precheck_seekable(inp, entity):
    """Streaming size/row/header pre-check; True if ``inp`` is seekable.

    Nothing is imported during the pre-check, so an oversized seekable
    file imports nothing at all. The stream is rewound afterwards.
    """
    try:
        if not inp.seekable():
            return False
        position = inp.tell()
    except (AttributeError, OSError, ValueError):
        return False
    try:
        reader = csv.DictReader(_iter_lines(inp))
        _validate_header(reader, entity)
        count = 0
        for _row in reader:
            count += 1
            if count > MAX_IMPORT_ROWS:
                raise ValidationError(
                    f"import file has more than {MAX_IMPORT_ROWS} rows.")
    except csv.Error as exc:
        raise ValidationError(f"import file is not valid CSV: {exc}") \
            from None
    finally:
        try:
            inp.seek(position)
        except (OSError, ValueError):
            pass
    return True


def _unescape(text):
    """Strip one csv_safe_cell guard quote from a text field."""
    if (
        isinstance(text, str)
        and len(text) >= 2
        and text[0] == "'"
        and text[1:].lstrip("'")[:1] in _FORMULA_LEADERS
    ):
        return text[1:]
    return text


def _text(row, column, default=""):
    value = row.get(column)
    if value is None:
        return default
    return _unescape(value).strip()


def _optional_text(row, column):
    value = _text(row, column)
    return value or None


def _int_field(row, column, required=False, default=None):
    raw = (row.get(column) or "").strip()
    if not raw:
        if required:
            raise ValidationError(f"{column} is required.")
        return default
    try:
        return int(raw, 10)
    except ValueError:
        raise ValidationError(f"{column} must be a whole number.") from None


def _bool_field(row, column, default=False):
    raw = (row.get(column) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "y", "t"):
        return True
    if raw in ("0", "false", "no", "n", "f"):
        return False
    raise ValidationError(f"{column} must be true or false.")


def _float_field(row, column, default=None):
    raw = (row.get(column) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValidationError(f"{column} must be a number.") from None


def _money_field(row, column, cents_column=None, default=None):
    """Parse a decimal money cell (or fall back to a cents cell)."""
    raw = (row.get(column) or "").strip()
    if raw:
        return parse_money_to_cents(raw)
    if cents_column:
        cents = _int_field(row, cents_column)
        if cents is not None:
            return cents
    if default is not None:
        return default
    raise ValidationError(f"{column} is required.")


@contextlib.contextmanager
def _row_transaction(store):
    """Per-row transaction/savepoint so partial row writes never persist."""
    transaction = getattr(store, "transaction", None)
    if callable(transaction):
        with transaction():
            yield
    else:  # pragma: no cover - contract guarantees transaction()
        yield


def _import_owner(store, row):
    services.add_owner(
        store,
        name=_text(row, "name"),
        phone=_text(row, "phone"),
        email=_text(row, "email"),
        address=_text(row, "address"),
        notes=_text(row, "notes"),
        archived=_bool_field(row, "archived"),
    )


def _import_pet(store, row):
    microchip = _text(row, "microchip")
    if microchip and any(
            (pet.get("microchip") or "") == microchip
            for pet in store.list_pets()):
        raise ValidationError(
            f"duplicate microchip {microchip} skipped: "
            "a pet with this microchip already exists.")
    services.add_pet(
        store,
        owner_id=_int_field(row, "owner_id", required=True),
        name=_text(row, "name"),
        species=_text(row, "species").lower(),
        breed=_text(row, "breed"),
        sex=(_text(row, "sex").lower() or "unknown"),
        birth_date=_optional_text(row, "birth_date"),
        weight_kg=_float_field(row, "weight_kg"),
        microchip=microchip,
        allergies=_text(row, "allergies"),
        notes=_text(row, "notes"),
        status=(_text(row, "status").lower() or "active"),
        allow_archived_owner=True,
    )


def _import_vaccination(store, row):
    services.record_vaccination(
        store,
        pet_id=_int_field(row, "pet_id", required=True),
        vaccine_type=_text(row, "vaccine_type").lower(),
        given_date=_text(row, "given_date"),
        validity_months=_int_field(row, "validity_months"),
        batch=_text(row, "batch"),
        vet_id=_int_field(row, "vet_id"),
        notes=_text(row, "notes"),
    )


def _import_payment(store, row):
    pet_id = _int_field(row, "pet_id", required=True)
    amount_cents = _money_field(row, "amount", cents_column="amount_cents")
    method = _text(row, "method").lower()
    paid_date = _text(row, "paid_date")
    note = _text(row, "note")
    for existing in store.list_payments(pet_id=pet_id):
        if (existing["amount_cents"] == amount_cents
                and existing["method"] == method
                and existing["paid_date"] == paid_date
                and (existing.get("note") or "") == note):
            raise ValidationError(
                "duplicate payment skipped: an identical payment "
                "(pet, amount, method, date, note) already exists.")
    services.record_payment(
        store,
        pet_id=pet_id,
        amount_cents=amount_cents,
        method=method,
        paid_date=paid_date,
        note=note,
    )


def _import_supply(store, row):
    services.add_supply(
        store,
        name=_text(row, "name"),
        unit=(_text(row, "unit") or "unit"),
        stock_qty=_int_field(row, "stock_qty", default=0),
        reorder_level=_int_field(row, "reorder_level", default=0),
        unit_price_cents=_money_field(
            row, "unit_price", cents_column="unit_price_cents", default=0
        ),
    )


_IMPORTERS = {
    "owners": _import_owner,
    "pets": _import_pet,
    "vaccinations": _import_vaccination,
    "payments": _import_payment,
    "supplies": _import_supply,
}


def import_csv(store, entity, inp):
    """Import ``entity`` records from CSV stream ``inp``, streaming.

    Returns ``{"imported": n, "errors": [{"row": n, "error": msg}]}``.
    Raises :class:`ValidationError` when the entity is unknown, the
    header lacks a required column, the input is not valid UTF-8/CSV,
    or the size/row bounds are exceeded. Seekable streams are
    pre-checked before anything is imported; non-seekable streams
    abort as soon as a bound is exceeded (rows already imported stay).
    Individual bad rows are collected as errors, not raised.
    """
    if entity not in IMPORT_ENTITIES:
        raise ValidationError(
            f"cannot import entity: {entity!r} "
            f"(expected one of: {', '.join(IMPORT_ENTITIES)})"
        )
    _precheck_seekable(inp, entity)
    reader = csv.DictReader(_iter_lines(inp))
    try:
        _validate_header(reader, entity)
    except csv.Error as exc:
        raise ValidationError(f"import file is not valid CSV: {exc}") \
            from None
    importer = _IMPORTERS[entity]
    imported = 0
    errors = []
    count = 0
    try:
        for raw_row in reader:
            count += 1
            if count > MAX_IMPORT_ROWS:
                raise ValidationError(
                    f"import file has more than {MAX_IMPORT_ROWS} rows.")
            row_number = count + 1  # header is row 1
            row = {
                (key or "").strip(): value
                for key, value in raw_row.items()
                if key is not None
            }
            if all(not (value or "").strip() for value in row.values()):
                continue  # skip blank lines
            if None in raw_row and raw_row[None]:
                errors.append(
                    {"row": row_number, "error": "row has too many columns."}
                )
                continue
            try:
                with _row_transaction(store):
                    importer(store, row)
            except VetDeskError as exc:
                errors.append({"row": row_number, "error": str(exc)})
            except Exception as exc:  # never let one row abort the import
                errors.append(
                    {"row": row_number, "error": str(exc) or repr(exc)})
            else:
                imported += 1
    except csv.Error as exc:
        raise ValidationError(f"import file is not valid CSV: {exc}") \
            from None
    except UnicodeDecodeError:
        raise ValidationError("import file is not valid UTF-8.") from None
    return {"imported": imported, "errors": errors}
