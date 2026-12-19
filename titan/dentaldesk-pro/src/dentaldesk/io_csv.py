"""CSV export/import for DentalDesk Pro (one file per table).

Export
------
``export_all(store, directory)`` writes ``<table>.csv`` for every table
in the database (all twelve tables, including ``supply_movements``),
with a header row naming the exact database columns, and returns
``{table: rows_written}``.  All tables are read inside one read
transaction, so the files are a consistent snapshot.  Each file is
written to a temporary file in the same directory and atomically moved
into place with ``os.replace``; writing through a symlink (the target
directory or any target file) is refused.

Text cells that a spreadsheet could read as a formula are prefixed with
a single quote.  Following OWASP guidance, detection strips leading
spaces/tabs/CR/LF first and then checks for ``=``, ``+``, ``-``, ``@``,
``|`` or ``%``.  Cells that already look like such a guarded formula are
prefixed once more so import can strip exactly one quote and round-trip
the original text losslessly.  Numbers are written as numbers, never
escaped.

Import
------
``import_all(store, directory, replace=False)`` is all-or-nothing:
every file is read and validated first, then all inserts happen inside
one transaction; any failure leaves the database untouched.
Symlinked CSV files are refused.

* Headers must match the existing table columns exactly (names and
  order) -- a file from another schema version is refused, not guessed.
* Ids are preserved; parents are inserted before children (foreign-key
  order), and a final ``PRAGMA foreign_key_check`` must pass.
* Values are validated to the same domain rules as the service layer,
  never trusting SQLite type affinity: integers are plain integers;
  dates are real ``YYYY-MM-DD`` dates; datetimes are real, must include
  a time (date-only is rejected for datetime fields), accept a space
  separator but are normalized to ``YYYY-MM-DDTHH:MM:SS``; money is
  capped at ``domain.MAX_CENTS`` and quantities at
  ``domain.MAX_QUANTITY``; FDI teeth and surface codes are checked;
  emails are format-checked, trimmed and stored casefolded (duplicates
  after trim/casefold are rejected); all text is trimmed, length-capped
  and free of control characters; whitespace-only required text is
  rejected; status/recall-type enums are enforced (``no-show`` is
  accepted and stored as ``no_show``); ``birth_date`` cannot be in the
  future; supply movements need a non-zero delta and a reason.
* Cross-row checks: a charge's visit/plan item must belong to the same
  patient (and the two charge<->plan-item links must agree), a visit's
  appointment must belong to the same patient/dentist, completed
  recalls/plan items need a ``completed_date`` (pending ones must not
  have one), and there is at most one pending recall per patient+type.
* The formula-escape quote added on export is stripped on import.
* Importing into a non-empty table is refused (checked inside the
  write transaction) unless ``replace=True``, which clears the tables
  child-first inside the same transaction.  With ``replace=True``
  every table file must be present, so a partial directory can never
  silently wipe data.  Without ``replace``, missing table files are
  skipped (counted as 0) but at least one file must exist.
* Each file is capped at :data:`MAX_FILE_BYTES` and
  :data:`MAX_ROWS_PER_TABLE` data rows.  Invalid UTF-8 and malformed
  CSV are reported as clean validation errors.

Only the Python standard library is used.
"""

import csv
import math
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta

from dentaldesk import domain
from dentaldesk.errors import ConflictError, ValidationError

__all__ = [
    "TABLES",
    "MAX_FILE_BYTES",
    "MAX_ROWS_PER_TABLE",
    "export_all",
    "import_all",
    "escape_cell",
    "unescape_cell",
]

# Parent-first (foreign-key safe) insertion order.  plan_items comes
# after charges because a completed item may reference its charge, and
# charges reference plan_items; the pair is inserted with foreign keys
# checked at the end of the transaction (see import_all), so either
# order works as long as both land before the check.
# supply_movements after supplies.
TABLES = (
    "patients",
    "dentists",
    "supplies",
    "appointments",
    "treatment_plans",
    "visits",
    "lab_orders",
    "charges",
    "payments",
    "recalls",
    "plan_items",
    "supply_movements",
)

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS_PER_TABLE = 10_000

_FORMULA_LEADERS = frozenset("=+-@|%")
_FORMULA_STRIP = " \t\r\n"

# Text columns that must be non-empty even if the schema gives them a
# default: a nameless patient or title-less plan is corrupt data.
_REQUIRED_TEXT = frozenset({
    "name", "title", "procedure", "lab_name", "work_type",
    "description", "recall_type", "summary", "unit", "method",
    "status", "created_at",
})

# Integer columns that may legitimately be negative.
_NEGATIVE_OK = frozenset({"delta", "adjustment", "change"})

_BOOLEAN_COLUMNS = frozenset({
    "active", "is_active", "voided", "is_voided", "void", "archived",
    "done", "completed", "is_completed",
})

# Status enums per table (stored spellings).
_STATUS_ENUMS = {
    "appointments": frozenset(
        {"scheduled", "confirmed", "completed", "cancelled", "no_show"}),
    "treatment_plans": frozenset(
        {"draft", "approved", "completed", "cancelled"}),
    "plan_items": frozenset({"pending", "completed", "cancelled"}),
    "lab_orders": frozenset(
        {"ordered", "sent", "received", "fitted", "cancelled"}),
    "recalls": frozenset({"pending", "done"}),
}

_RECALL_TYPES = frozenset({"checkup", "hygiene"})

# Per-column text length caps, mirroring the service layer.
_TEXT_CAPS = {
    "name": 120, "phone": 40, "email": 254, "allergies": 500,
    "notes": 2000, "specialty": 120, "reason": 500, "title": 200,
    "procedure": 200, "surfaces": 8, "summary": 2000,
    "diagnosis": 2000, "lab_name": 120, "work_type": 200, "unit": 32,
    "description": 500, "method": 32, "recall_type": 120,
    "void_reason": 500, "status": 32,
}
_DEFAULT_TEXT_CAP = 2000

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")
_PHONE_RE = re.compile(r"^[+()\-. \d]+$")
_INT_RE = re.compile(r"^-?\d+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$")


# ---------------------------------------------------------------------------
# Formula-injection escaping
# ---------------------------------------------------------------------------

def _formula_like(text):
    """True when a spreadsheet could read ``text`` as a formula.

    Leading spaces/tabs/CR/LF are stripped for detection (OWASP), then
    the first remaining character is checked against ``= + - @ | %``.
    """
    stripped = text.lstrip(_FORMULA_STRIP)
    return stripped[:1] in _FORMULA_LEADERS


def _guarded_like(text):
    """True when ``text`` is formula-like or an already-guarded formula
    (one or more leading quotes in front of a formula-like remainder)."""
    if _formula_like(text):
        return True
    return text[:1] == "'" and _guarded_like(text[1:])


def escape_cell(value):
    """Return ``value`` as a spreadsheet-safe CSV cell string.

    ``None`` becomes ``""``; numbers pass through unescaped; text that
    is formula-like (see :func:`_formula_like`) -- or that already
    looks like a guarded formula (``'=``, ``''=``, ``' =`` ...) -- gets
    one leading single quote, so :func:`unescape_cell` can strip
    exactly one quote and round-trip losslessly.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    text = value if isinstance(value, str) else str(value)
    if _guarded_like(text):
        return "'" + text
    return text


def unescape_cell(text):
    """Strip one formula-escape quote added by :func:`escape_cell`.

    Only a quote that guards a formula-looking remainder is stripped,
    so ordinary text starting with an apostrophe (``'tis``) survives.
    """
    if text[:1] == "'" and _guarded_like(text[1:]):
        return text[1:]
    return text


# ---------------------------------------------------------------------------
# Schema introspection
# ---------------------------------------------------------------------------

def _table_info(store, table):
    """List of dicts: name, type, notnull, default, pk (PRAGMA order)."""
    rows = store.conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [
        {
            "name": row[1],
            "type": (row[2] or "TEXT").upper(),
            "notnull": bool(row[3]),
            "default": row[4],
            "pk": bool(row[5]),
        }
        for row in rows
    ]


def _existing_tables(store):
    rows = store.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {row[0] for row in rows}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_all(store, directory):
    """Write one CSV per table into ``directory``; return row counts.

    The directory is created if needed.  Only tables that exist in the
    database are written (all of :data:`TABLES` in a normal install).
    All rows are read in one snapshot transaction; each file lands via
    a same-directory temp file plus ``os.replace``.  A symlinked
    directory or target file is refused.
    """
    directory = os.fspath(directory)
    if os.path.islink(directory):
        raise ValidationError(
            f"refusing to export through a symlinked directory: "
            f"{directory}")
    os.makedirs(directory, exist_ok=True)
    existing = _existing_tables(store)
    snapshot = {}
    with store.read_transaction():
        for table in TABLES:
            if table not in existing:
                continue
            columns = [c["name"] for c in _table_info(store, table)]
            order = " ORDER BY id" if "id" in columns else ""
            rows = store.conn.execute(
                f"SELECT * FROM {table}{order}").fetchall()
            snapshot[table] = (columns, [dict(row) for row in rows])
    counts = {}
    for table, (columns, rows) in snapshot.items():
        path = os.path.join(directory, f"{table}.csv")
        if os.path.islink(path):
            raise ValidationError(
                f"refusing to export through a symlinked file: {path}")
        if os.path.isdir(path):
            raise ValidationError(
                f"export target is a directory: {path}")
        tmp_path = os.path.join(
            directory,
            f".{table}.csv.tmp-{os.getpid()}-{secrets.token_hex(6)}")
        try:
            fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                         0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(columns)
                for row in rows:
                    writer.writerow(
                        [escape_cell(row[col]) for col in columns])
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        counts[table] = len(rows)
    return counts


# ---------------------------------------------------------------------------
# Import: per-cell validation
# ---------------------------------------------------------------------------

def _is_date_column(name):
    return name.endswith("_date") or name in ("birth_date", "due_date")


def _is_datetime_column(name):
    return (
        name.endswith("_at")
        or name in ("start", "end", "start_time", "end_time",
                    "created_at", "updated_at")
    )


def _fail(table, row_no, message):
    raise ValidationError(f"{table}.csv row {row_no}: {message}.")


def _validate_date_text(text, table, column, row_no):
    if not _DATE_RE.match(text):
        _fail(table, row_no,
              f"{column} must be a date (YYYY-MM-DD), got {text!r}")
    try:
        date.fromisoformat(text)
    except ValueError:
        _fail(table, row_no,
              f"{column} is not a real calendar date: {text!r}")
    return text


def _validate_datetime_text(text, table, column, row_no):
    """Validate and normalize to ``YYYY-MM-DDTHH:MM:SS``.

    A space separator is accepted and normalized to ``T``; a date-only
    value is rejected for a datetime field.
    """
    match = _DATETIME_RE.match(text)
    if match is None:
        _fail(table, row_no,
              f"{column} must be a datetime (YYYY-MM-DDTHH:MM), "
              f"got {text!r}")
    day, hour, minute, second = match.groups()
    try:
        parsed = datetime(
            int(day[0:4]), int(day[5:7]), int(day[8:10]),
            int(hour), int(minute), int(second or 0))
    except ValueError:
        _fail(table, row_no,
              f"{column} is not a real date and time: {text!r}")
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


def _convert_int(text, column, table, row_no):
    name = column["name"]
    if text.strip() == "":
        if column["notnull"] or column["pk"]:
            _fail(table, row_no, f"{name} is required")
        return None
    cleaned = text.strip()
    if not _INT_RE.match(cleaned) or len(cleaned.lstrip("-")) > 18:
        _fail(table, row_no,
              f"{name} must be a whole number, got {text!r}")
    number = int(cleaned)
    if name == "id" or name.endswith("_id"):
        if number <= 0:
            _fail(table, row_no, f"{name} must be greater than zero")
        return number
    if name in _BOOLEAN_COLUMNS:
        if number not in (0, 1):
            _fail(table, row_no, f"{name} must be 0 or 1")
        return number
    if name == "tooth":
        if number not in domain.VALID_TEETH:
            _fail(table, row_no,
                  f"tooth is not a valid FDI tooth number: {number}")
        return number
    if name in _NEGATIVE_OK:
        if number == 0:
            _fail(table, row_no, f"{name} must be non-zero")
        if abs(number) > domain.MAX_QUANTITY:
            _fail(table, row_no,
                  f"{name} exceeds the maximum of "
                  f"{domain.MAX_QUANTITY}")
        return number
    if number < 0:
        _fail(table, row_no, f"{name} must not be negative")
    if name.endswith("_cents"):
        if number > domain.MAX_CENTS:
            _fail(table, row_no,
                  f"{name} exceeds the maximum of "
                  f"{domain.MAX_CENTS} cents")
        if name == "amount_cents" and number == 0:
            _fail(table, row_no, f"{name} must be greater than zero")
    elif name in ("quantity", "reorder_level"):
        if number > domain.MAX_QUANTITY:
            _fail(table, row_no,
                  f"{name} exceeds the maximum of "
                  f"{domain.MAX_QUANTITY}")
    return number


def _convert_text(text, column, table, row_no):
    name = column["name"]
    trimmed = text.strip()
    if trimmed == "":
        required = (
            name in _REQUIRED_TEXT
            or (table == "supply_movements" and name == "reason")
            or (column["notnull"] and column["default"] is None
                and not column["pk"])
        )
        if required:
            _fail(table, row_no, f"{name} is required")
        return None if not column["notnull"] else ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed):
        _fail(table, row_no,
              f"{name} must not contain control characters")
    cap = _TEXT_CAPS.get(name, _DEFAULT_TEXT_CAP)
    if len(trimmed) > cap:
        _fail(table, row_no,
              f"{name} is too long ({len(trimmed)} characters, "
              f"max {cap})")
    if _is_datetime_column(name):
        return _validate_datetime_text(trimmed, table, name, row_no)
    if _is_date_column(name):
        value = _validate_date_text(trimmed, table, name, row_no)
        if name == "birth_date" and \
                date.fromisoformat(value) > date.today():
            _fail(table, row_no, "birth_date cannot be in the future")
        return value
    if name == "email":
        email = trimmed.casefold()
        if not _EMAIL_RE.match(email):
            _fail(table, row_no, f"invalid email address: {trimmed!r}")
        return email
    if name == "phone":
        if not _PHONE_RE.match(trimmed):
            _fail(table, row_no, f"invalid phone number: {trimmed!r}")
        return trimmed
    if name == "surfaces":
        surfaces = trimmed.upper()
        invalid = [ch for ch in surfaces
                   if ch not in domain.VALID_SURFACES]
        if invalid:
            _fail(table, row_no,
                  f"invalid surface code(s): {''.join(invalid)!r} "
                  "(allowed: M, O, D, B, L, I, V, F)")
        if len(set(surfaces)) != len(surfaces):
            _fail(table, row_no,
                  f"duplicate surface codes: {trimmed!r}")
        return surfaces
    if name == "status" and table in _STATUS_ENUMS:
        status = trimmed.lower().replace("-", "_")
        if status not in _STATUS_ENUMS[table]:
            _fail(table, row_no,
                  f"invalid status {trimmed!r} for {table} (expected "
                  f"one of {', '.join(sorted(_STATUS_ENUMS[table]))})")
        return status
    if name == "recall_type":
        recall_type = trimmed.lower()
        if recall_type not in _RECALL_TYPES:
            _fail(table, row_no,
                  f"invalid recall_type {trimmed!r} (expected checkup "
                  "or hygiene)")
        return recall_type
    if name == "method":
        return trimmed.lower()
    return trimmed


def _convert(value, column, table, row_no):
    """Validate one CSV cell against its column; return the DB value."""
    text = unescape_cell(value)
    if "INT" in column["type"]:
        return _convert_int(text, column, table, row_no)
    if any(tag in column["type"] for tag in ("REAL", "FLOA", "DOUB")):
        if text.strip() == "":
            if column["notnull"]:
                _fail(table, row_no, f"{column['name']} is required")
            return None
        try:
            number = float(text.strip())
        except ValueError:
            _fail(table, row_no,
                  f"{column['name']} must be a number, got {text!r}")
        if math.isnan(number) or math.isinf(number):
            _fail(table, row_no,
                  f"{column['name']} must be a finite number")
        return number
    return _convert_text(text, column, table, row_no)


def _read_table_file(store, directory, table):
    """Read+validate ``<table>.csv``; return (columns, value tuples)."""
    path = os.path.join(directory, f"{table}.csv")
    if os.path.islink(path):
        raise ValidationError(
            f"refusing to import a symlinked CSV file: {path}")
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        raise ValidationError(
            f"{table}.csv is too large ({size} bytes; "
            f"limit {MAX_FILE_BYTES}).")
    columns = _table_info(store, table)
    expected_header = [c["name"] for c in columns]
    if not expected_header:
        raise ValidationError(f"table {table} does not exist.")

    rows = []
    seen_ids = set()
    id_index = expected_header.index("id") if "id" in expected_header \
        else None
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            try:
                header = next(reader)
            except StopIteration:
                raise ValidationError(
                    f"{table}.csv is empty; expected a header row."
                ) from None
            if header != expected_header:
                raise ValidationError(
                    f"{table}.csv header does not match the {table} "
                    f"table columns. Expected: "
                    f"{','.join(expected_header)}. "
                    f"Got: {','.join(header)}.")
            for row_no, raw in enumerate(reader, start=2):
                if not raw or all(cell == "" for cell in raw):
                    continue  # tolerate blank lines
                if len(rows) >= MAX_ROWS_PER_TABLE:
                    raise ValidationError(
                        f"{table}.csv has more than "
                        f"{MAX_ROWS_PER_TABLE} data rows.")
                if len(raw) != len(columns):
                    raise ValidationError(
                        f"{table}.csv row {row_no}: expected "
                        f"{len(columns)} fields, got {len(raw)}.")
                converted = tuple(
                    _convert(cell, column, table, row_no)
                    for cell, column in zip(raw, columns)
                )
                if id_index is not None:
                    row_id = converted[id_index]
                    if row_id in seen_ids:
                        raise ValidationError(
                            f"{table}.csv row {row_no}: duplicate id "
                            f"{row_id}.")
                    seen_ids.add(row_id)
                rows.append(converted)
    except UnicodeDecodeError:
        raise ValidationError(
            f"{table}.csv is not valid UTF-8 text.") from None
    except csv.Error as exc:
        raise ValidationError(
            f"{table}.csv is not well-formed CSV: {exc}.") from None
    return columns, rows


# ---------------------------------------------------------------------------
# Import: cross-row checks
# ---------------------------------------------------------------------------

def _row_dicts(payload, table):
    if table not in payload:
        return []
    columns, rows = payload[table]
    names = [c["name"] for c in columns]
    return [dict(zip(names, row)) for row in rows]


def _lookup(store, payload, table, replace):
    """``{id: row}`` for cross-checks: the payload when the table is
    being imported (always, under replace), else existing DB rows."""
    if table in payload or replace:
        return {row["id"]: row for row in _row_dicts(payload, table)}
    return {row["id"]: dict(row) for row in
            store.conn.execute(f"SELECT * FROM {table}")}


def _cross_check(store, payload, replace):
    patients = _lookup(store, payload, "patients", replace)
    appointments = _lookup(store, payload, "appointments", replace)
    plans = _lookup(store, payload, "treatment_plans", replace)
    items = _lookup(store, payload, "plan_items", replace)
    visits = _lookup(store, payload, "visits", replace)
    charges = _lookup(store, payload, "charges", replace)

    # Duplicate patient emails (already trimmed + casefolded) and
    # duplicate supply names, case-insensitively.
    seen_emails = {}
    for row in _row_dicts(payload, "patients"):
        email = row.get("email") or ""
        if email:
            if email in seen_emails:
                raise ValidationError(
                    f"patients.csv: duplicate email {email!r} "
                    f"(patients {seen_emails[email]} and {row['id']}).")
            seen_emails[email] = row["id"]
    seen_supplies = set()
    for row in _row_dicts(payload, "supplies"):
        key = (row.get("name") or "").casefold()
        if key in seen_supplies:
            raise ValidationError(
                f"supplies.csv: duplicate supply name "
                f"{row.get('name')!r}.")
        seen_supplies.add(key)

    for row in _row_dicts(payload, "appointments"):
        start = datetime.fromisoformat(row["start_at"])
        end = datetime.fromisoformat(row["end_at"])
        if end <= start:
            raise ValidationError(
                f"appointments.csv: appointment {row['id']} must end "
                "after it starts.")
        if end - start > timedelta(hours=8):
            raise ValidationError(
                f"appointments.csv: appointment {row['id']} exceeds "
                "8 hours.")

    for row in _row_dicts(payload, "visits"):
        appointment_id = row.get("appointment_id")
        if appointment_id is not None and \
                appointment_id in appointments:
            appointment = appointments[appointment_id]
            if appointment["patient_id"] != row["patient_id"] or \
                    appointment["dentist_id"] != row["dentist_id"]:
                raise ValidationError(
                    f"visits.csv: visit {row['id']} appointment "
                    f"{appointment_id} belongs to a different "
                    "patient/dentist.")

    for row in _row_dicts(payload, "plan_items"):
        if row["status"] == "completed" and not row.get("completed_date"):
            raise ValidationError(
                f"plan_items.csv: completed item {row['id']} has no "
                "completed_date.")
        if row["status"] != "completed" and row.get("completed_date"):
            raise ValidationError(
                f"plan_items.csv: {row['status']} item {row['id']} "
                "must not have a completed_date.")
        charge_id = row.get("charge_id")
        if charge_id is not None and charge_id in charges:
            charge = charges[charge_id]
            plan = plans.get(row["plan_id"])
            if plan is not None and \
                    charge["patient_id"] != plan["patient_id"]:
                raise ValidationError(
                    f"plan_items.csv: item {row['id']} charge "
                    f"{charge_id} belongs to a different patient.")
            if charge.get("plan_item_id") not in (None, row["id"]):
                raise ValidationError(
                    f"plan_items.csv: item {row['id']} charge "
                    f"{charge_id} is linked to plan item "
                    f"{charge.get('plan_item_id')} instead.")

    for row in _row_dicts(payload, "charges"):
        visit_id = row.get("visit_id")
        if visit_id is not None and visit_id in visits and \
                visits[visit_id]["patient_id"] != row["patient_id"]:
            raise ValidationError(
                f"charges.csv: charge {row['id']} visit {visit_id} "
                "belongs to a different patient.")
        item_id = row.get("plan_item_id")
        if item_id is not None and item_id in items:
            item = items[item_id]
            plan = plans.get(item["plan_id"])
            if plan is not None and \
                    plan["patient_id"] != row["patient_id"]:
                raise ValidationError(
                    f"charges.csv: charge {row['id']} plan item "
                    f"{item_id} belongs to a different patient.")
            if item.get("charge_id") not in (None, row["id"]):
                raise ValidationError(
                    f"charges.csv: charge {row['id']} plan item "
                    f"{item_id} is linked to charge "
                    f"{item.get('charge_id')} instead.")

    pending_recalls = set()
    for row in _row_dicts(payload, "recalls"):
        if row["status"] == "done" and not row.get("completed_date"):
            raise ValidationError(
                f"recalls.csv: done recall {row['id']} has no "
                "completed_date.")
        if row["status"] == "pending" and row.get("completed_date"):
            raise ValidationError(
                f"recalls.csv: pending recall {row['id']} must not "
                "have a completed_date.")
        if row["status"] == "pending":
            key = (row["patient_id"], row["recall_type"])
            if key in pending_recalls:
                raise ValidationError(
                    f"recalls.csv: duplicate pending "
                    f"{row['recall_type']} recall for patient "
                    f"{row['patient_id']}.")
            pending_recalls.add(key)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def import_all(store, directory, replace=False):
    """Import CSV files from ``directory``; return ``{table: count}``.

    All-or-nothing: see the module docstring.  Without ``replace``,
    missing table files are skipped (counted as 0) but at least one
    file must exist, and every target table that has a file must be
    empty (checked inside the write transaction).  With
    ``replace=True`` all files must exist and existing rows are
    cleared child-first in the same transaction.
    """
    directory = os.fspath(directory)
    if not os.path.isdir(directory):
        raise ValidationError(f"import directory not found: {directory}")
    existing = _existing_tables(store)

    present = []
    for table in TABLES:
        path = os.path.join(directory, f"{table}.csv")
        if os.path.islink(path):
            raise ValidationError(
                f"refusing to import a symlinked CSV file: {path}")
        if os.path.isfile(path):
            if table not in existing:
                raise ValidationError(f"table {table} does not exist.")
            present.append(table)
    if not present:
        raise ValidationError(
            f"no DentalDesk CSV files found in {directory}.")
    if replace and len(present) != len(TABLES):
        missing = [t for t in TABLES if t not in present]
        raise ValidationError(
            "replace import requires every table file; missing: "
            + ", ".join(missing) + ".")

    # Validate every cell before touching the database.
    payload = {table: _read_table_file(store, directory, table)
               for table in present}

    counts = {table: 0 for table in TABLES}
    try:
        with store.transaction():
            # charges.plan_item_id and plan_items.charge_id reference
            # each other; defer FK enforcement to commit (the explicit
            # foreign_key_check below still verifies everything).
            store.conn.execute("PRAGMA defer_foreign_keys = ON")
            if not replace:
                for table in present:
                    count = store.conn.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if count:
                        raise ConflictError(
                            f"table {table} already has {count} "
                            f"row(s); refusing to import into a "
                            f"non-empty table (use replace to "
                            f"overwrite).")
            _cross_check(store, payload, replace)
            if replace:
                for table in reversed(TABLES):
                    store.conn.execute(f"DELETE FROM {table}")
            for table in TABLES:  # parents first
                if table not in payload:
                    continue
                columns, rows = payload[table]
                names = [c["name"] for c in columns]
                placeholders = ", ".join("?" for _ in names)
                sql = (f"INSERT INTO {table} ({', '.join(names)}) "
                       f"VALUES ({placeholders})")
                store.conn.executemany(sql, rows)
                counts[table] = len(rows)
            violations = store.conn.execute(
                "PRAGMA foreign_key_check").fetchall()
            if violations:
                raise ValidationError(
                    "import would break foreign keys: "
                    + "; ".join(
                        f"{v[0]} row {v[1]} references missing {v[2]}"
                        for v in violations[:5])
                    + ".")
    except sqlite3.IntegrityError as exc:
        raise ConflictError(f"import failed: {exc}") from None
    except sqlite3.Error as exc:
        raise ValidationError(f"import failed: {exc}") from None
    return counts
