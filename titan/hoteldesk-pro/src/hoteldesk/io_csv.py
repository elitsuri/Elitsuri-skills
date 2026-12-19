"""CSV export and atomic import for HotelDesk Pro tables.

Export writes the full column set for a table.  Text cells that could be
interpreted as spreadsheet formulas (starting with ``=``, ``+``, ``-``,
``@``, a tab, or a carriage return, optionally after leading spaces) are
guarded with a leading apostrophe; importing removes that guard again, so
an export/import round-trip preserves the original text.  Numeric cells
are never guarded, so negative adjustment amounts stay numeric.

Import is all-or-nothing: every row is validated (types, ranges,
choices, foreign keys, uniqueness, and for reservations also capacity,
out-of-order rooms, and overlap against both existing and earlier rows
in the same file).  Cross-row validation and insertion run inside one
``BEGIN IMMEDIATE`` transaction, so a concurrent booking cannot slip
between the overlap check and the insert.  If any error is found,
nothing is inserted and the result is
``{"inserted": 0, "skipped": <data rows>, "errors": [...]}``.
The header must contain every column except that ``id``, ``created_at``
and ``reservations.first_night_cents`` (legacy files) are optional;
column order in the file may differ from the table order.  Unknown or
duplicated header columns are errors.  Empty cells take the column
default where one exists, otherwise they are errors for required
columns.  Money columns hold integer cents, exactly as stored.
Explicit ids are capped at 1,000,000,000; rows without an id get a
simulated auto id that skips explicit ids in the same file.
Importing ``settings`` upserts by key, because the default settings
are always seeded, and only the known setting keys with values valid
for ``update_settings`` are accepted.  Live charges other than a
positive ``cancellation_fee`` are rejected on cancelled/no-show
reservations (voided historical charges round-trip).
"""

from __future__ import annotations

import csv
import io
import re
from contextlib import nullcontext
from datetime import date

try:  # Use the shared error type when the package is complete.
    from .errors import ValidationError
except Exception:  # pragma: no cover - standalone fallback
    class ValidationError(Exception):
        """Raised for invalid export/import arguments."""


try:  # Prefer the canonical constants from the domain module.
    from . import domain as _domain

    _ROOM_STATUSES = tuple(_domain.ROOM_STATUSES)
    _RESERVATION_STATUSES = tuple(_domain.RESERVATION_STATUSES)
    _CHANNELS = tuple(_domain.CHANNELS)
    _CHARGE_KINDS = tuple(_domain.CHARGE_KINDS)
    _PAYMENT_METHODS = tuple(_domain.PAYMENT_METHODS)
    _HOUSEKEEPING_STATUSES = tuple(_domain.HOUSEKEEPING_STATUSES)
    _MAINTENANCE_STATUSES = tuple(_domain.MAINTENANCE_STATUSES)
    _MAINTENANCE_PRIORITIES = tuple(_domain.MAINTENANCE_PRIORITIES)
    _MAX_CENTS = int(_domain.MAX_CENTS)
except Exception:  # pragma: no cover - standalone fallback
    _ROOM_STATUSES = ("clean", "dirty", "cleaning", "out_of_order")
    _RESERVATION_STATUSES = (
        "reserved", "checked_in", "checked_out", "cancelled", "no_show",
    )
    _CHANNELS = ("direct", "phone", "walk_in", "ota", "other")
    _CHARGE_KINDS = (
        "room", "breakfast", "minibar", "laundry", "parking", "other",
        "cancellation_fee", "tax",
    )
    _PAYMENT_METHODS = ("cash", "card", "transfer", "other")
    _HOUSEKEEPING_STATUSES = ("pending", "in_progress", "done")
    _MAINTENANCE_STATUSES = ("open", "in_progress", "resolved")
    _MAINTENANCE_PRIORITIES = ("low", "normal", "high", "urgent")
    _MAX_CENTS = 10 ** 12


# Exportable tables in foreign-key-safe import order.
TABLES = (
    "settings",
    "room_types",
    "rooms",
    "rate_rules",
    "guests",
    "reservations",
    "charges",
    "payments",
    "housekeeping_tasks",
    "maintenance_tickets",
)


class _Column:
    """Validation metadata for one table column."""

    __slots__ = (
        "name", "kind", "required", "default", "minimum", "maximum",
        "choices", "fk_table", "max_len", "nonzero", "header_optional",
    )

    def __init__(self, name, kind="text", *, required=True, default=None,
                 minimum=None, maximum=None, choices=None, fk_table=None,
                 max_len=500, nonzero=False, header_optional=False):
        self.name = name
        self.kind = kind  # text | int | date | email
        self.required = required
        self.default = default
        self.minimum = minimum
        self.maximum = maximum
        self.choices = choices
        self.fk_table = fk_table
        self.max_len = max_len
        self.nonzero = nonzero
        # Header may omit this column entirely (legacy files); the
        # default then applies to every row.
        self.header_optional = header_optional


# Explicit ids are capped so a single imported row cannot push the
# AUTOINCREMENT sequence near the SQLite integer limit and brick
# future inserts.
MAX_EXPLICIT_ID = 10 ** 9


def _id():
    return _Column("id", "int", required=False, minimum=1,
                   maximum=MAX_EXPLICIT_ID)


def _created():
    return _Column("created_at", "text", required=False, max_len=64)


def _money(name, minimum=0):
    return _Column(name, "int", minimum=minimum, maximum=_MAX_CENTS)


COLUMNS = {
    "settings": (
        _Column("key", "text", max_len=100),
        _Column("value", "text", required=False, default="", max_len=500),
    ),
    "room_types": (
        _id(),
        _Column("name", "text", max_len=200),
        _Column("capacity", "int", minimum=1, maximum=1000),
        _money("base_rate_cents"),
        _Column("description", "text", required=False, default=""),
        _created(),
    ),
    "rooms": (
        _id(),
        _Column("room_type_id", "int", minimum=1, fk_table="room_types"),
        _Column("number", "text", max_len=50),
        _Column("floor", "int", required=False, default=0,
                minimum=-100, maximum=1000),
        _Column("status", "text", required=False, default="clean",
                choices=_ROOM_STATUSES),
        _Column("notes", "text", required=False, default=""),
        _created(),
    ),
    "rate_rules": (
        _id(),
        _Column("room_type_id", "int", minimum=1, fk_table="room_types"),
        _Column("name", "text", required=False, default="", max_len=200),
        _Column("start_date", "date"),
        _Column("end_date", "date"),
        _money("nightly_rate_cents"),
        _Column("priority", "int", required=False, default=0,
                minimum=-100000, maximum=100000),
        _created(),
    ),
    "guests": (
        _id(),
        _Column("full_name", "text", max_len=200),
        _Column("email", "email", required=False, default="", max_len=254),
        _Column("phone", "text", required=False, default="", max_len=50),
        _Column("country", "text", required=False, default="", max_len=100),
        _Column("notes", "text", required=False, default=""),
        _created(),
    ),
    "reservations": (
        _id(),
        _Column("guest_id", "int", minimum=1, fk_table="guests"),
        _Column("room_id", "int", minimum=1, fk_table="rooms"),
        _Column("check_in", "date"),
        _Column("check_out", "date"),
        _Column("adults", "int", required=False, default=1,
                minimum=1, maximum=1000),
        _Column("children", "int", required=False, default=0,
                minimum=0, maximum=1000),
        _Column("status", "text", required=False, default="reserved",
                choices=_RESERVATION_STATUSES),
        _Column("channel", "text", required=False, default="direct",
                choices=_CHANNELS),
        _money("total_room_cents"),
        _money("tax_cents"),
        _money("deposit_cents"),
        _Column("cancellation_fee_cents", "int", required=False, default=0,
                minimum=0, maximum=_MAX_CENTS),
        # Booked first-night snapshot.  Optional in the header so
        # legacy exports (without the column) still import, with 0.
        _Column("first_night_cents", "int", required=False, default=0,
                minimum=0, maximum=_MAX_CENTS, header_optional=True),
        _Column("notes", "text", required=False, default=""),
        _created(),
    ),
    "charges": (
        _id(),
        _Column("reservation_id", "int", minimum=1, fk_table="reservations"),
        _Column("kind", "text", choices=_CHARGE_KINDS),
        _Column("description", "text", required=False, default=""),
        _Column("amount_cents", "int", minimum=-_MAX_CENTS,
                maximum=_MAX_CENTS, nonzero=True),
        _Column("charge_date", "date"),
        _Column("voided", "int", required=False, default=0,
                minimum=0, maximum=1),
        _created(),
    ),
    "payments": (
        _id(),
        _Column("reservation_id", "int", minimum=1, fk_table="reservations"),
        _Column("amount_cents", "int", minimum=1, maximum=_MAX_CENTS),
        _Column("method", "text", required=False, default="card",
                choices=_PAYMENT_METHODS),
        _Column("paid_date", "date"),
        _Column("reference", "text", required=False, default="", max_len=200),
        _Column("voided", "int", required=False, default=0,
                minimum=0, maximum=1),
        _created(),
    ),
    "housekeeping_tasks": (
        _id(),
        _Column("room_id", "int", minimum=1, fk_table="rooms"),
        _Column("reservation_id", "int", required=False, default=None,
                minimum=1, fk_table="reservations"),
        _Column("task_date", "date"),
        _Column("status", "text", required=False, default="pending",
                choices=_HOUSEKEEPING_STATUSES),
        _Column("assignee", "text", required=False, default="", max_len=200),
        _Column("notes", "text", required=False, default=""),
        _created(),
    ),
    "maintenance_tickets": (
        _id(),
        _Column("room_id", "int", minimum=1, fk_table="rooms"),
        _Column("title", "text", max_len=200),
        _Column("priority", "text", required=False, default="normal",
                choices=_MAINTENANCE_PRIORITIES),
        _Column("status", "text", required=False, default="open",
                choices=_MAINTENANCE_STATUSES),
        _Column("reported_date", "date"),
        _Column("resolved_date", "date", required=False, default=""),
        _Column("notes", "text", required=False, default=""),
        _created(),
    ),
}

_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT_RE = re.compile(r"^-?\d+$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SETTING_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MAX_IMPORT_ROWS = 100000


def _store_of(service_or_store):
    store = getattr(service_or_store, "store", None)
    if store is not None:
        return store
    if hasattr(service_or_store, "all") or hasattr(service_or_store, "execute"):
        return service_or_store
    raise ValidationError("expected a HotelService or Store instance")


def _rows(store, sql, params=()):
    if hasattr(store, "all"):
        result = store.all(sql, params)
    else:  # pragma: no cover - minimal store fallback
        result = store.execute(sql, params).fetchall()
    return [dict(row) for row in result]


def _check_table(table):
    if table not in TABLES:
        raise ValidationError(
            f"unknown table {table!r}; expected one of: {', '.join(TABLES)}"
        )


# --------------------------------------------------------------------------
# Formula-injection guard
# --------------------------------------------------------------------------

def _needs_guard(value: str) -> bool:
    """True when ``value`` must be apostrophe-guarded on export.

    Besides formula leaders (optionally after leading spaces), text
    that itself starts with an apostrophe followed by guardable text
    (``'=cmd``, ``''=cmd``, ``' =cmd``) also needs a guard.  Without
    that, import would strip the original apostrophe and corrupt the
    text; with it, guard/unguard are exact inverses for every string.
    """
    # Iterative (not recursive) so a cell with thousands of leading
    # apostrophes cannot exhaust the call stack.
    rest = value.lstrip("'")
    if not rest:
        return False
    if rest[0] in _FORMULA_LEADERS:
        return True
    if rest == value:
        stripped = value.lstrip(" ")
        return bool(
            stripped and stripped != value
            and stripped[0] in _FORMULA_LEADERS
        )
    # Leading apostrophes followed by spaces then a formula leader
    # (e.g. "' =cmd") also needs a guard for exact round-tripping.
    stripped = rest.lstrip(" ")
    return bool(
        stripped and stripped != rest and stripped[0] in _FORMULA_LEADERS
    )


def _guard_cell(value):
    """Prefix dangerous text cells with an apostrophe for spreadsheets."""
    if not isinstance(value, str) or value == "":
        return value
    if _needs_guard(value):
        return "'" + value
    return value


def _unguard_cell(value):
    """Remove one export guard apostrophe, restoring the original text."""
    if len(value) >= 2 and value[0] == "'" and _needs_guard(value[1:]):
        return value[1:]
    return value


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def export_table(store, table):
    """Return the whole table as CSV text with a header row.

    ``store`` may be a Store or a HotelService.  Rows are ordered by id
    (settings by key).  ``None`` values export as empty cells.
    """
    _check_table(table)
    real_store = _store_of(store)
    columns = [column.name for column in COLUMNS[table]]
    order = "key" if table == "settings" else "id"
    rows = _rows(
        real_store,
        f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}",
    )
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(
            ["" if row[name] is None else _guard_cell(row[name])
             for name in columns]
        )
    return buffer.getvalue()


# --------------------------------------------------------------------------
# Import validation
# --------------------------------------------------------------------------

def _validate_value(column, raw):
    """Coerce one CSV cell; returns (value, error_message_or_None)."""
    if raw == "":
        if column.default is not None or not column.required:
            return column.default, None
        return None, f"{column.name} is required"
    if column.kind == "int":
        if not _INT_RE.match(raw.strip()) or raw.strip() != raw:
            return None, f"{column.name} must be an integer"
        # Length guard before int(): absurdly long digit strings must
        # be a validation error, not an uncaught ValueError from
        # Python's int-string conversion limit.
        if len(raw.lstrip("-")) > 18:
            return None, f"{column.name} must be an integer"
        value = int(raw)
        if column.nonzero and value == 0:
            return None, f"{column.name} must not be zero"
        if column.minimum is not None and value < column.minimum:
            return None, f"{column.name} must be at least {column.minimum}"
        if column.maximum is not None and value > column.maximum:
            return None, f"{column.name} must be at most {column.maximum}"
        return value, None
    # Text-like kinds: reject control characters (tab/newline included).
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        return None, f"{column.name} must not contain control characters"
    value = raw.strip()
    if column.required and value == "":
        return None, f"{column.name} is required"
    if len(value) > column.max_len:
        return None, f"{column.name} must be at most {column.max_len} characters"
    if column.kind == "date":
        if not _DATE_RE.match(value):
            return None, f"{column.name} must be an ISO date (YYYY-MM-DD)"
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            return None, f"{column.name} is not a real calendar date"
        if not 2000 <= parsed.year <= 2100:
            return None, f"{column.name} year must be between 2000 and 2100"
        return value, None
    if column.kind == "email" and value and not _EMAIL_RE.match(value):
        return None, f"{column.name} is not a valid email address"
    if column.choices is not None and value not in column.choices:
        return None, (
            f"{column.name} must be one of: {', '.join(column.choices)}"
        )
    return value, None


def _existing_ids(store, table):
    return {int(row["id"]) for row in _rows(store, f"SELECT id FROM {table}")}


def _validate_cross_row(store, table, records, errors):
    """Uniqueness, foreign keys, and reservation safety checks.

    ``records`` is a list of ``(row_number, values_dict)`` that already
    passed per-cell validation.
    """
    columns = {column.name: column for column in COLUMNS[table]}

    # Id uniqueness against the database and within the file, with
    # auto-allocation simulated for rows without an explicit id.
    # Simulated ids skip every explicit id in the file and are written
    # back into the record, so a mixed explicit/auto file inserts
    # cleanly instead of failing with a spurious UNIQUE error when an
    # auto-assigned id collides with a later explicit one.  This runs
    # inside the import transaction, so the simulation cannot race a
    # concurrent writer.
    if "id" in columns:
        existing = _existing_ids(store, table)
        explicit_ids = {
            values["id"] for _n, values in records if values.get("id") is not None
        }
        sequence = 0
        try:
            seq_rows = _rows(
                store,
                "SELECT seq FROM sqlite_sequence WHERE name = ?",
                (table,),
            )
            if seq_rows:
                sequence = int(seq_rows[0]["seq"])
        except Exception:
            sequence = 0  # no sqlite_sequence yet (nothing inserted)
        next_auto = max([sequence, *existing], default=0) + 1
        seen = set()
        for row_number, values in records:
            explicit = values.get("id")
            if explicit is not None:
                if explicit in existing:
                    errors.append(
                        f"row {row_number}: id {explicit} already exists")
                elif explicit in seen:
                    errors.append(
                        f"row {row_number}: duplicate id {explicit} in file")
                seen.add(explicit)
                if explicit >= next_auto:
                    next_auto = explicit + 1
                continue
            while next_auto in existing or next_auto in explicit_ids \
                    or next_auto in seen:
                next_auto += 1
            if next_auto > MAX_EXPLICIT_ID:
                errors.append(
                    f"row {row_number}: no id available at or below "
                    f"{MAX_EXPLICIT_ID}")
                continue
            values["id"] = next_auto
            seen.add(next_auto)
            next_auto += 1

    # Foreign keys must reference existing rows.  (Import parent tables
    # first; TABLES is ordered for that.)
    fk_cache = {}
    for column in COLUMNS[table]:
        if column.fk_table is None:
            continue
        if column.fk_table not in fk_cache:
            fk_cache[column.fk_table] = _existing_ids(store, column.fk_table)
        valid_ids = fk_cache[column.fk_table]
        for row_number, values in records:
            target = values.get(column.name)
            if target is not None and target not in valid_ids:
                errors.append(
                    f"row {row_number}: {column.name} {target} "
                    f"does not exist in {column.fk_table}"
                )

    if table == "settings":
        # Same rules as HotelService.update_settings: only the three
        # known keys, each with a validated value.  Arbitrary keys or
        # values must not smuggle state past the service layer.
        seen_keys = set()
        for row_number, values in records:
            key = values.get("key", "")
            value = values.get("value", "") or ""
            if key not in ("property_name", "currency", "tax_bp"):
                errors.append(
                    f"row {row_number}: unknown setting key {key!r}; "
                    "expected property_name, currency, or tax_bp")
            if key in seen_keys:
                errors.append(f"row {row_number}: duplicate setting key {key!r}")
            seen_keys.add(key)
            if key == "property_name":
                if not value or len(value) > 200:
                    errors.append(
                        f"row {row_number}: property_name must be "
                        "1-200 characters")
            elif key == "currency":
                code = value.upper()
                if not code or len(code) > 10 or not code.isalpha():
                    errors.append(
                        f"row {row_number}: currency must contain "
                        "letters only (at most 10)")
                else:
                    values["value"] = code
            elif key == "tax_bp":
                if (
                    not _INT_RE.match(value)
                    or len(value.lstrip("-")) > 18
                    or not 0 <= int(value) <= 10000
                ):
                    errors.append(
                        f"row {row_number}: tax_bp must be an integer "
                        "between 0 and 10000"
                    )

    if table == "room_types":
        existing_names = {
            row["name"].lower()
            for row in _rows(store, "SELECT name FROM room_types")
        }
        seen_names = set()
        for row_number, values in records:
            name = (values.get("name") or "").lower()
            if name in existing_names or name in seen_names:
                errors.append(
                    f"row {row_number}: room type name "
                    f"{values.get('name')!r} already exists"
                )
            seen_names.add(name)

    if table == "rooms":
        existing_numbers = {
            row["number"].lower() for row in _rows(store, "SELECT number FROM rooms")
        }
        seen_numbers = set()
        for row_number, values in records:
            number = (values.get("number") or "").lower()
            if number in existing_numbers or number in seen_numbers:
                errors.append(
                    f"row {row_number}: room number "
                    f"{values.get('number')!r} already exists"
                )
            seen_numbers.add(number)

    if table == "rate_rules":
        for row_number, values in records:
            if values.get("end_date", "") < values.get("start_date", ""):
                errors.append(f"row {row_number}: end_date is before start_date")

    if table == "maintenance_tickets":
        for row_number, values in records:
            resolved = values.get("resolved_date") or ""
            if values.get("status") == "resolved" and not resolved:
                errors.append(
                    f"row {row_number}: resolved ticket needs a resolved_date"
                )
            if resolved and resolved < (values.get("reported_date") or ""):
                errors.append(
                    f"row {row_number}: resolved_date is before reported_date"
                )

    if table == "charges":
        statuses = {
            int(row["id"]): row["status"]
            for row in _rows(store, "SELECT id, status FROM reservations")
        }
        for row_number, values in records:
            if values.get("kind") == "cancellation_fee" \
                    and (values.get("amount_cents") or 0) <= 0:
                errors.append(
                    f"row {row_number}: cancellation_fee amount must "
                    "be positive")
            status = statuses.get(values.get("reservation_id"))
            # Voided historical charges (the room/tax lines voided by
            # a cancellation) round-trip legitimately; live charges
            # other than the cancellation fee do not belong on a
            # cancelled/no-show folio.
            if status in ("cancelled", "no_show") \
                    and values.get("kind") != "cancellation_fee" \
                    and not values.get("voided"):
                errors.append(
                    f"row {row_number}: cannot add a "
                    f"{values.get('kind')} charge to a {status} reservation")

    if table == "reservations":
        for row_number, values in records:
            deposit = values.get("deposit_cents") or 0
            grand_total = (values.get("total_room_cents") or 0) \
                + (values.get("tax_cents") or 0)
            if deposit > grand_total:
                errors.append(
                    f"row {row_number}: deposit_cents exceeds the "
                    "room total plus tax")
        _validate_reservations(store, records, errors)


def _validate_reservations(store, records, errors):
    """Capacity, out-of-order, date-order, and overlap checks."""
    rooms = {
        int(row["id"]): row
        for row in _rows(
            store,
            "SELECT rm.id, rm.status, rt.capacity FROM rooms rm "
            "JOIN room_types rt ON rt.id = rm.room_type_id",
        )
    }
    # Active stays already in the database, grouped by room.
    active = {}
    for row in _rows(
        store,
        "SELECT room_id, check_in, check_out FROM reservations "
        "WHERE status IN ('reserved', 'checked_in')",
    ):
        active.setdefault(int(row["room_id"]), []).append(
            (row["check_in"], row["check_out"])
        )
    for row_number, values in records:
        check_in, check_out = values.get("check_in"), values.get("check_out")
        if check_in and check_out and check_out <= check_in:
            errors.append(f"row {row_number}: check_out must be after check_in")
            continue
        room = rooms.get(values.get("room_id"))
        if room is None:
            continue  # Foreign-key error already reported.
        party = (values.get("adults") or 0) + (values.get("children") or 0)
        if party > int(room["capacity"]):
            errors.append(
                f"row {row_number}: party of {party} exceeds room "
                f"capacity {room['capacity']}"
            )
        if values.get("status") not in ("reserved", "checked_in"):
            continue  # Historical/cancelled stays do not block a room.
        if room["status"] == "out_of_order":
            errors.append(f"row {row_number}: room is out of order")
        for other_in, other_out in active.get(int(values["room_id"]), []):
            if check_in < other_out and other_in < check_out:
                errors.append(
                    f"row {row_number}: overlaps an existing reservation "
                    f"for room {values['room_id']}"
                )
                break
        # Earlier rows in this file block later rows too.
        active.setdefault(int(values["room_id"]), []).append((check_in, check_out))


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

def import_table(service, table, text):
    """Atomically import CSV ``text`` into ``table``.

    ``service`` may be a HotelService or a bare Store.  Returns
    ``{"inserted": int, "skipped": int, "errors": [str]}``.  Any error
    rolls the whole import back: ``inserted`` is 0 and ``skipped`` is
    the number of data rows in the file.  Blank lines are ignored and
    counted as skipped on success.
    """
    _check_table(table)
    store = _store_of(service)
    if not isinstance(text, str):
        raise ValidationError("import text must be a string")
    if text.startswith("\ufeff"):
        text = text[1:]
    try:
        raw_rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        return {"inserted": 0, "skipped": 0, "errors": [f"CSV parse error: {exc}"]}
    if not raw_rows:
        return {"inserted": 0, "skipped": 0, "errors": ["file is empty: no header row"]}

    header = [cell.strip() for cell in raw_rows[0]]
    columns = COLUMNS[table]
    known = {column.name for column in columns}
    required_header = {
        column.name for column in columns
        if column.name not in ("id", "created_at")
        and not column.header_optional
    }
    errors = []
    if len(set(header)) != len(header):
        errors.append("header contains duplicate columns")
    unknown = [name for name in header if name not in known]
    if unknown:
        errors.append(f"unknown header column(s): {', '.join(unknown)}")
    missing = sorted(required_header - set(header))
    if missing:
        errors.append(f"missing header column(s): {', '.join(missing)}")

    data_rows = raw_rows[1:]
    blank_lines = sum(1 for row in data_rows if not row or all(c == "" for c in row))
    data_rows = [row for row in data_rows if row and any(c != "" for c in row)]
    if len(data_rows) > _MAX_IMPORT_ROWS:
        errors.append(f"too many rows: maximum {_MAX_IMPORT_ROWS} per import")
    if errors:
        return {"inserted": 0, "skipped": len(data_rows), "errors": errors}

    by_name = {column.name: column for column in columns}
    records = []
    # Row numbers count the header as row 1 and ignore blank lines,
    # matching what a user sees after removing empty lines.
    for index, raw_row in enumerate(data_rows):
        row_number = index + 2
        if len(raw_row) != len(header):
            errors.append(
                f"row {row_number}: expected {len(header)} fields, "
                f"got {len(raw_row)}"
            )
            continue
        values = {}
        row_ok = True
        for name, cell in zip(header, raw_row):
            column = by_name[name]
            if column.kind not in ("int",):
                cell = _unguard_cell(cell)
            value, error = _validate_value(column, cell)
            if error:
                errors.append(f"row {row_number}: {error}")
                row_ok = False
            else:
                values[name] = value
        # Optional columns absent from the header take their defaults;
        # id/created_at stay absent so the database assigns them.
        for column in columns:
            if column.name not in values and column.name not in ("id", "created_at"):
                values[column.name] = column.default
        if row_ok:
            records.append((row_number, values))

    if errors:
        return {"inserted": 0, "skipped": len(data_rows), "errors": errors}

    # Cross-row validation (foreign keys, uniqueness, reservation
    # overlap, id simulation) and the inserts run inside ONE
    # BEGIN IMMEDIATE transaction.  Validating first and inserting
    # afterwards would let a concurrent booking slip in between the
    # overlap check and the insert and double-book a room.
    try:
        transaction = store.transaction() if hasattr(store, "transaction") else nullcontext()
        with transaction:
            _validate_cross_row(store, table, records, errors)
            if errors:
                return {
                    "inserted": 0,
                    "skipped": len(data_rows),
                    "errors": errors,
                }
            for _row_number, values in records:
                _insert_record(store, table, values)
    except Exception as exc:  # Database rejected something validation missed.
        return {
            "inserted": 0,
            "skipped": len(data_rows),
            "errors": [f"database error, import rolled back: {exc}"],
        }
    return {"inserted": len(records), "skipped": blank_lines, "errors": []}


def _insert_record(store, table, values):
    items = [
        (name, value) for name, value in values.items()
        if not (name in ("id", "created_at") and value is None)
        and not (name == "created_at" and value == "")
    ]
    names = [name for name, _value in items]
    placeholders = ", ".join("?" for _ in names)
    sql = f"INSERT INTO {table} ({', '.join(names)}) VALUES ({placeholders})"
    if table == "settings":
        sql += " ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    params = tuple(value for _name, value in items)
    if hasattr(store, "execute"):
        store.execute(sql, params)
    else:  # pragma: no cover - minimal store fallback
        store.all(sql, params)
