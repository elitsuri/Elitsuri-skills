"""CSV export/import and whole-database snapshots for CleaningDesk Pro.

Export format: one CSV document per table, header row exactly
``TABLES[table]`` from the store module, rows ordered by primary key
(``key`` for settings, ``id`` otherwise), ``\\n`` line endings, NULL as an
empty cell, integers in plain decimal.

Formula-injection guard: a text cell that a spreadsheet could read as
a formula is exported with a leading single quote, so spreadsheet
programs treat it as text.  That covers cells starting with ``=``,
``+``, ``-``, ``@``, ``|``, ``%``, tab or carriage return, and cells
where one of ``= + - @ | %`` follows leading spaces/tabs (spreadsheets
trim that whitespace before deciding).  Import strips exactly one
leading quote from such cells.  To keep the round trip byte-identical
even for values that already start with quotes before the dangerous
part (for example ``'+x``, ``''=x`` or ``'  =x``), export also quotes
those values, so stripping one quote on import always restores the
original exactly.  Integer cells are never quoted, so a negative
integer such as ``-5`` stays ``-5``.

Import is atomic: the whole document is inserted inside one transaction
and any bad row (wrong header, wrong column count, non-integer text in an
integer column, missing foreign key, duplicate id, CHECK violation, ...)
rolls everything back and raises ValidationError. Rows are inserted with
their explicit ids; import never replaces or deletes existing rows
(except settings inside a snapshot import, which are upserted).

Beyond structure, import validates semantics and rolls back on any
violation: real calendar dates in date columns, valid ``HH:MM`` times,
plan checklists that are JSON lists of at most 50 non-empty strings,
charge totals equal to ``(net - discount) + VAT(net - discount)``, and
charge status consistent with the payments recorded against it (paid
sum never exceeds the total; ``paid``/``partial``/``open``/``void``
exactly as the services layer maintains them; payments only on
non-void charges).  A snapshot is checked as a whole; a single-table
import checks the imported rows plus every charge the import touches
(imported charges, and charges referenced by imported payments), so
import ``charges`` with their final status before their ``payments``,
or prefer a whole snapshot.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date

from .domain import MAX_ABS_INT, MAX_ID, vat_cents
from .errors import StateError, ValidationError
from .store import TABLES

__all__ = [
    "export_csv",
    "export_all",
    "import_csv",
    "export_snapshot",
    "import_snapshot",
]

# Characters that can start a spreadsheet formula (or smuggle one in)
# once leading spaces/tabs are trimmed by the spreadsheet.
_FORMULA_CHARS = frozenset("=+-@|%\t\r")

# Integer columns beyond the id / *_id / *_cents / *_bp naming patterns.
_EXTRA_INT_COLUMNS = frozenset(
    {
        "active",
        "area_sqm",
        "max_daily_minutes",
        "frequency_days",
        "duration_minutes",
        "done",
        "sort_order",
        "stock_qty",
        "reorder_level",
        "delta",
        "score",
    }
)

# Columns that may legitimately be NULL; an empty cell imports as None.
# Every other column must carry a value (empty text stays empty text).
_NULLABLE_COLUMNS = frozenset(
    {
        ("plans", "end_date"),
        ("jobs", "plan_id"),
        ("jobs", "cleaner_id"),
        ("jobs", "completed_at"),
        ("job_checklist", "done_at"),
        ("supply_movements", "job_id"),
        ("charges", "job_id"),
        ("issues", "job_id"),
        ("issues", "resolved_at"),
    }
)

# FK-safe insertion order for snapshots: parents before children.
_SNAPSHOT_ORDER = (
    "settings",
    "clients",
    "sites",
    "cleaners",
    "plans",
    "jobs",
    "job_checklist",
    "supplies",
    "supply_movements",
    "inspections",
    "charges",
    "payments",
    "issues",
)

_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")


def _is_int_column(column: str) -> bool:
    return (
        column == "id"
        or column in _EXTRA_INT_COLUMNS
        or column.endswith("_id")
        or column.endswith("_cents")
        or column.endswith("_bp")
    )


def _check_table(table) -> list:
    if table not in TABLES:
        raise ValidationError(f"unknown table: {table!r}")
    return TABLES[table]


def _is_formula_like(text: str) -> bool:
    """True when a spreadsheet could read ``text`` as a formula.

    Leading quotes (our own guard, or ones already in the value),
    then leading spaces/tabs (which spreadsheets trim), then any
    further quotes are skipped before looking for a formula
    character: ``=2+2``, ``  =2+2``, ``'+x``, ``''=x``, ``'  =x``,
    ``|cmd`` and ``%cmd`` are all formula-like.  The predicate is
    invariant under prepending one quote, so quoting once on export
    and stripping one quote on import is an exact inverse for every
    value and the round trip is byte-identical.
    """
    unquoted = text.lstrip("'")
    if unquoted[:1] in ("\t", "\r"):
        return True
    core = unquoted.lstrip(" \t").lstrip("'")
    return bool(core) and core[0] in _FORMULA_CHARS


def _escape_cell(value) -> str:
    """Render one database value as a CSV cell string."""
    if value is None:
        return ""
    if isinstance(value, bool):  # defensive; SQLite returns ints for flags
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    text = str(value)
    if _is_formula_like(text):
        return "'" + text
    return text


def _unescape_cell(text: str) -> str:
    """Undo the formula-injection quote added by export."""
    if text[:1] == "'" and _is_formula_like(text):
        return text[1:]
    return text


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_csv(store, table) -> str:
    """Export one table as CSV text with a header row."""
    columns = _check_table(table)
    order_by = "key" if table == "settings" else "id"
    rows = store.all(f"SELECT * FROM {table} ORDER BY {order_by}")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_escape_cell(row.get(column)) for column in columns])
    return buffer.getvalue()


def export_all(store) -> dict:
    """Export every table; returns ``{table: csv_text}`` in TABLES order."""
    return {table: export_csv(store, table) for table in TABLES}


def export_snapshot(store) -> dict:
    """Export a restorable snapshot of the whole database."""
    return export_all(store)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def _parse_rows(table, text) -> list:
    """Parse and type-check CSV text into a list of field dicts.

    Raises ValidationError on any structural or typing problem; nothing
    is written to the database here.
    """
    columns = _check_table(table)
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{table}: empty CSV input")
    try:
        raw_rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise ValidationError(f"{table}: unreadable CSV: {exc}") from exc
    if not raw_rows:
        raise ValidationError(f"{table}: empty CSV input")
    header = raw_rows[0]
    if header != list(columns):
        raise ValidationError(
            f"{table}: header must be exactly {','.join(columns)}"
        )

    parsed = []
    for line_no, raw in enumerate(raw_rows[1:], start=2):
        if raw == []:  # tolerate blank lines, e.g. a trailing one
            continue
        if len(raw) != len(columns):
            raise ValidationError(
                f"{table} line {line_no}: expected {len(columns)} "
                f"columns, got {len(raw)}"
            )
        fields = {}
        for column, cell in zip(columns, raw):
            fields[column] = _parse_cell(table, column, cell, line_no)
        parsed.append(fields)
    return parsed


def _parse_cell(table, column, cell, line_no):
    """Convert one CSV cell to its database value, strictly typed."""
    if _is_int_column(column):
        if cell == "":
            if (table, column) in _NULLABLE_COLUMNS:
                return None
            raise ValidationError(
                f"{table} line {line_no}: {column} must not be empty"
            )
        if not _INT_RE.match(cell):
            raise ValidationError(
                f"{table} line {line_no}: {column} must be an integer, "
                f"got {cell!r}"
            )
        # Length first: a 5000-digit cell must raise ValidationError,
        # not ValueError from Python's int-conversion digit limit.
        if len(cell.lstrip("-")) > 19:
            raise ValidationError(
                f"{table} line {line_no}: {column} is out of range"
            )
        value = int(cell)
        limit = MAX_ID if column == "id" or column.endswith("_id") \
            else MAX_ABS_INT
        if abs(value) > limit:
            raise ValidationError(
                f"{table} line {line_no}: {column} is out of range"
            )
        return value
    if cell == "" and (table, column) in _NULLABLE_COLUMNS:
        return None
    return _unescape_cell(cell)


def _insert_rows(store, table, rows) -> int:
    """Insert parsed rows, converting database errors to ValidationError.

    The caller owns the transaction, so a failure here rolls back every
    row inserted so far.
    """
    for index, fields in enumerate(rows, start=2):
        try:
            store.insert(table, fields)
        except sqlite3.IntegrityError as exc:
            raise ValidationError(
                f"{table} line {index}: {exc}"
            ) from exc
        except sqlite3.Error as exc:
            raise ValidationError(
                f"{table} line {index}: {exc}"
            ) from exc
    return len(rows)


# Date/time columns validated semantically on import (the schema's
# GLOB checks only verify the shape, so 2026-02-30 would pass them).
_DATE_COLUMNS = {
    "plans": ("start_date", "end_date"),
    "jobs": ("scheduled_date",),
    "charges": ("issued_date", "due_date"),
    "payments": ("paid_date",),
}
_TIME_COLUMNS = {
    "plans": ("start_time",),
    "jobs": ("start_time",),
}
_TIME_RE = re.compile(r"^([0-9]{2}):([0-9]{2})$")
# Timestamp columns (created_at, completed_at, ...): an ISO date,
# optionally followed by a time.  The date must be a real calendar
# date and the time a real time of day.
_TIMESTAMP_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2})"
    r"(?:[T ]([0-9]{2}):([0-9]{2})"
    r"(?::([0-9]{2})(?:\.[0-9]+)?)?"
    r"(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?$"
)


def _validate_row_semantics(table, rows) -> None:
    """Per-row semantic checks on parsed import rows.

    Raises ValidationError on the first violation; called before any
    row is inserted (and the caller's transaction would roll back
    regardless).
    """
    for index, fields in enumerate(rows, start=2):
        where = f"{table} line {index}"
        for column in _DATE_COLUMNS.get(table, ()):
            value = fields.get(column)
            if value is None:
                continue
            try:
                parsed = date.fromisoformat(value)
            except (TypeError, ValueError):
                raise ValidationError(
                    f"{where}: {column} is not a real calendar date:"
                    f" {value!r}"
                ) from None
            if parsed.isoformat() != value:
                raise ValidationError(
                    f"{where}: {column} must be YYYY-MM-DD: {value!r}"
                )
        for column, value in fields.items():
            if not column.endswith("_at") or value is None:
                continue
            match = _TIMESTAMP_RE.match(value)
            valid = False
            if match:
                try:
                    date.fromisoformat(match.group(1))
                    valid = (
                        match.group(2) is None
                        or (int(match.group(2)) <= 23
                            and int(match.group(3)) <= 59
                            and (match.group(4) is None
                                 or int(match.group(4)) <= 60))
                    )
                except ValueError:
                    valid = False
            if not valid:
                raise ValidationError(
                    f"{where}: {column} is not a valid timestamp:"
                    f" {value!r}"
                )
        for column in _TIME_COLUMNS.get(table, ()):
            value = fields.get(column)
            match = _TIME_RE.match(value or "")
            if (not match or int(match.group(1)) > 23
                    or int(match.group(2)) > 59):
                raise ValidationError(
                    f"{where}: {column} must be HH:MM between 00:00"
                    f" and 23:59: {value!r}"
                )
        if table == "plans":
            if (fields.get("end_date") is not None
                    and fields["end_date"] < fields["start_date"]):
                raise ValidationError(
                    f"{where}: end_date must not be before start_date"
                )
            _validate_checklist_json(where, fields.get("checklist"))
        if table == "charges":
            if fields["due_date"] < fields["issued_date"]:
                raise ValidationError(
                    f"{where}: due_date must not be before issued_date"
                )
            taxable = fields["net_cents"] - fields["discount_cents"]
            expected = taxable + vat_cents(
                taxable, fields["tax_rate_bp"])
            if fields["total_cents"] != expected:
                raise ValidationError(
                    f"{where}: total_cents {fields['total_cents']} does"
                    f" not equal (net - discount) + VAT = {expected}"
                )


def _validate_checklist_json(where, raw) -> None:
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        raise ValidationError(
            f"{where}: checklist must be a JSON list of labels"
        ) from None
    if (not isinstance(decoded, list) or len(decoded) > 50
            or any(not isinstance(item, str) or not item.strip()
                   for item in decoded)):
        raise ValidationError(
            f"{where}: checklist must be a JSON list of at most 50"
            " non-empty strings"
        )


def _validate_charge_consistency(store, charge_ids=None) -> None:
    """Charge status must agree with recorded payments.

    ``charge_ids=None`` checks every charge (snapshot import);
    otherwise only the given charges (single-table import).  Runs
    inside the import transaction, so a violation rolls the whole
    import back.
    """
    sql = (
        "SELECT c.id AS id, c.total_cents AS total, c.status AS status,"
        " COALESCE(SUM(p.amount_cents), 0) AS paid,"
        " COUNT(p.id) AS payment_count"
        " FROM charges c LEFT JOIN payments p ON p.charge_id = c.id"
    )
    params = ()
    if charge_ids is not None:
        charge_ids = sorted(set(charge_ids))
        if not charge_ids:
            return
        sql += f" WHERE c.id IN ({', '.join('?' for _ in charge_ids)})"
        params = tuple(charge_ids)
    sql += " GROUP BY c.id, c.total_cents, c.status"
    for row in store.all(sql, params):
        total, paid, status = row["total"], row["paid"], row["status"]
        if status == "void":
            consistent = row["payment_count"] == 0
            expected = "void only with no payments"
        elif total == 0:
            consistent = status == "paid" and paid == 0
            expected = "paid (zero total)"
        elif paid == 0:
            consistent = status == "open"
            expected = "open (nothing paid)"
        elif paid < total:
            consistent = status == "partial"
            expected = "partial (partly paid)"
        elif paid == total:
            consistent = status == "paid"
            expected = "paid (fully paid)"
        else:  # paid > total: overpayment can never be consistent
            consistent = False
            expected = "payments not exceeding the total"
        if not consistent:
            raise ValidationError(
                f"charges id {row['id']}: status {status!r} is"
                f" inconsistent with total {total} and payments"
                f" {paid}; expected {expected}"
            )


def import_csv(store, table, text) -> int:
    """Import CSV text into one table atomically; returns rows imported.

    Rows keep their explicit ids and are added to whatever is already in
    the table. Any bad row rolls back the entire import.
    """
    _check_table(table)
    rows = _parse_rows(table, text)
    _validate_row_semantics(table, rows)
    with store.transaction():
        count = _insert_rows(store, table, rows)
        if table == "charges":
            _validate_charge_consistency(
                store, [row["id"] for row in rows])
        elif table == "payments":
            _validate_charge_consistency(
                store, [row["charge_id"] for row in rows])
        return count


def import_snapshot(store, data) -> dict:
    """Restore a snapshot into an empty database.

    Every table except settings must be empty, otherwise StateError is
    raised before anything is written. Settings rows are upserted over
    the seeded defaults. Tables are imported in foreign-key-safe order
    inside one transaction, so a bad snapshot changes nothing. Returns
    ``{table: rows_imported}``.
    """
    if not isinstance(data, dict):
        raise ValidationError("snapshot must be a dict of table -> CSV text")
    unknown = sorted(set(data) - set(TABLES))
    if unknown:
        raise ValidationError(f"unknown tables in snapshot: {unknown}")
    missing = sorted(set(TABLES) - set(data))
    if missing:
        raise ValidationError(f"snapshot is missing tables: {missing}")

    # Parse and semantically validate everything up front so errors
    # surface before writes; the charge/payment cross-check runs
    # inside the transaction below and rolls back on any violation.
    parsed = {table: _parse_rows(table, data[table]) for table in TABLES}
    for table in TABLES:
        _validate_row_semantics(table, parsed[table])

    with store.transaction():
        for table in TABLES:
            if table == "settings":
                continue
            row = store.one(f"SELECT COUNT(*) AS n FROM {table}")
            if row and row["n"]:
                raise StateError(
                    f"cannot import snapshot: table {table} is not empty"
                )
        counts = {}
        for table in _SNAPSHOT_ORDER:
            if table not in parsed:
                continue
            if table == "settings":
                for fields in parsed[table]:
                    store.set_setting(fields["key"], fields["value"])
                counts[table] = len(parsed[table])
            else:
                counts[table] = _insert_rows(store, table, parsed[table])
        # Any table the store defines beyond the known order goes last;
        # with the SPEC schema this never happens, but stay safe.
        for table in TABLES:
            if table not in counts:
                counts[table] = _insert_rows(store, table, parsed[table])
        _validate_charge_consistency(store)
    return counts
