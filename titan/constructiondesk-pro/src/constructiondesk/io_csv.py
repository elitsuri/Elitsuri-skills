"""CSV export/import for ConstructionDesk Pro (one file per table).

Export
------
``export_all(store, out_dir)`` writes ``<table>.csv`` for every
allow-listed table that exists in the database, with a header row
naming the exact database columns, and returns the list of file paths
written (in table order).  All tables are read inside one read
transaction, so the files are a consistent snapshot.  Each file is
written to a temporary file in the same directory and atomically moved
into place with ``os.replace``; writing through a symlink (the target
directory or any target file) is refused.

The whole export is staged in a private temporary subdirectory and
only moved into place once every file is written, so a failed export
leaves the previous backup intact.  A symlinked target directory, any
symlinked parent component of it, or a symlinked target file is
refused.

Text cells that a spreadsheet could read as a formula are prefixed
with a single quote.  Following OWASP guidance, detection strips
leading spaces/tabs/CR/LF first and then checks for ``=``, ``+``,
``-``, ``@``, ``|`` or ``%``.  Cells that already look like such a
guarded formula are prefixed once more so import can strip exactly
one quote and round-trip the original text losslessly.  Numbers are
written as numbers, never escaped (a negative change order stays a
number, not text).

Import
------
``import_csv(store, table, path)`` imports one table file and returns
the number of rows inserted.  ``import_all(store, directory,
replace=False)`` imports every ``<table>.csv`` present in a directory
and returns ``{table: count}``.  Both are all-or-nothing: every file
is read and validated first, then all inserts happen inside one
transaction with a final ``PRAGMA foreign_key_check``; any failure
leaves the database untouched.  Symlinked CSV files are refused.

* Only the thirteen allow-listed tables can be imported; anything
  else (including ``sqlite_sequence``) is refused by name.
* Headers must match the existing table columns exactly (names and
  order) -- a file from another schema version is refused, not
  guessed.
* Ids are preserved.  Importing rows whose ids already exist is a
  conflict (the transaction rolls back); ``import_all(replace=True)``
  clears all tables child-first inside the same transaction and
  requires every table file to be present, so a partial directory can
  never silently wipe data.
* Values are validated to the same domain rules as the service layer,
  never trusting SQLite type affinity: integers are plain integers;
  money is capped at ``domain.MAX_CENTS`` (change-order amounts may be
  negative but never zero; other amounts must be positive where the
  schema demands it); quantities are milli-units capped at
  ``domain.MAX_QTY_MILLI`` with ``used <= received``; dates are real
  ``YYYY-MM-DD`` dates in the domain year range (empty only where the
  column allows it); status/result enums match the schema CHECKs;
  emails are format-checked, trimmed and stored casefolded; invoice
  numbers are unique within the file; all text is trimmed,
  length-capped and free of control characters; whitespace-only
  required text is rejected.
* Cross-row checks mirror the schema: end dates not before start
  dates, invoice due not before issue, a task never depends on
  itself, voided expenses/invoices carry a reason (and only voided
  ones do), resolved safety checks are failed checks carrying a
  resolved date (unresolved ones must not), task status and progress
  agree (pending = 0, done = 100).
* Cross-table checks mirror the service layer, evaluated over the
  imported rows combined with the rows already in the database (for
  the projects/invoices/tasks the import touches), before anything is
  inserted: payments never exceed their invoice and invoice status
  matches the paid total exactly (void invoices have no payments and
  carry a reason); the revised contract (base plus approved change
  orders) is never negative and never below the invoiced total, and
  an approved change order's project is not cancelled; a task's
  dependency is in the same project, the dependency graph reachable
  from imported tasks is acyclic, and started tasks depend only on
  done tasks; an expense's budget line belongs to its project; a
  material's planned cost is within the service cap.  Invoice
  numbers must be ``INV-<1 to 12 digits>``.
* Importing ids (or invoice numbers) that already exist is a friendly
  conflict explaining the re-import-into-non-empty case, not a raw
  SQLite error.  Symlinked import directories/files (or symlinked
  parent components) are refused.
* The formula-escape quote added on export is stripped on import.
* Each file is capped at :data:`MAX_FILE_BYTES` and
  :data:`MAX_ROWS_PER_TABLE` data rows.  Invalid UTF-8 and malformed
  CSV are reported as clean validation errors with row numbers.

Only the Python standard library is used.
"""

import csv
import math
import os
import re
import secrets
import shutil
import sqlite3
from datetime import date, datetime

from constructiondesk import domain
from constructiondesk.errors import ConflictError, ValidationError

__all__ = [
    "TABLES",
    "MAX_FILE_BYTES",
    "MAX_ROWS_PER_TABLE",
    "export_all",
    "import_csv",
    "import_all",
    "escape_cell",
    "unescape_cell",
]

# Parent-first (foreign-key safe) insertion order.
TABLES = (
    "clients",
    "projects",
    "budget_lines",
    "tasks",
    "subcontractors",
    "subcontracts",
    "materials",
    "expenses",
    "change_orders",
    "invoices",
    "payments",
    "safety_checks",
    "daily_logs",
)

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS_PER_TABLE = 10_000

_FORMULA_LEADERS = frozenset("=+-@|%")
_FORMULA_STRIP = " \t\r\n"

# Text columns that must be non-empty even if the schema gives them a
# default: a nameless client or title-less task is corrupt data.
# Per-table, because e.g. a subcontractor's trade is optional while a
# subcontract's trade is required -- exactly as in the service layer.
_REQUIRED_TEXT = {
    "clients": frozenset({"name"}),
    "projects": frozenset({"name", "status"}),
    "budget_lines": frozenset({"category"}),
    "tasks": frozenset({"title", "status"}),
    "subcontractors": frozenset({"name"}),
    "subcontracts": frozenset({"trade", "status"}),
    "materials": frozenset({"name", "unit"}),
    "expenses": frozenset({"category"}),
    "change_orders": frozenset({"title", "status"}),
    "invoices": frozenset({"number", "status"}),
    "payments": frozenset(),
    "safety_checks": frozenset({"inspector", "item", "result"}),
    "daily_logs": frozenset(),
}

# Date columns that may be empty (schema default '').
_OPTIONAL_DATES = frozenset({
    "start_date", "end_date", "due_date", "corrective_due",
    "resolved_date",
})
# ...except tasks.due_date is optional while invoices.due_date is not;
# handled per-table below.
_REQUIRED_DATES = {
    "expenses": frozenset({"expense_date"}),
    "invoices": frozenset({"issue_date", "due_date"}),
    "payments": frozenset({"payment_date"}),
    "safety_checks": frozenset({"check_date"}),
    "daily_logs": frozenset({"log_date"}),
}

_BOOLEAN_COLUMNS = frozenset({
    "milestone", "voided", "is_voided", "void", "resolved", "active",
    "is_active", "archived",
})

# Status/result enums per table (stored spellings, mirroring CHECKs).
_STATUS_ENUMS = {
    "projects": frozenset(
        {"planned", "active", "on_hold", "completed", "cancelled"}),
    "tasks": frozenset(
        {"pending", "in_progress", "done", "blocked", "cancelled"}),
    "subcontracts": frozenset(
        {"draft", "active", "completed", "cancelled"}),
    "change_orders": frozenset(
        {"draft", "submitted", "approved", "rejected"}),
    "invoices": frozenset(
        {"unpaid", "partially_paid", "paid", "void"}),
}
_RESULT_ENUM = frozenset({"pass", "fail", "na"})

# Integer columns that must be strictly positive.
_POSITIVE_INTS = {
    ("materials", "planned_qty_milli"),
    ("expenses", "amount_cents"),
    ("invoices", "amount_cents"),
    ("payments", "amount_cents"),
}
# Integer columns that may be negative (but never zero).
_SIGNED_NONZERO = {("change_orders", "amount_cents")}

# Length caps are exactly the service layer's clean_text maxima, so
# anything the service can store re-imports from its own export, and
# import cannot create a record the service would have refused.
_TEXT_CAPS = {
    ("clients", "name"): 160, ("clients", "contact"): 160,
    ("clients", "address"): 300,
    ("projects", "name"): 200, ("projects", "site_address"): 300,
    ("projects", "manager"): 160,
    ("budget_lines", "category"): 120, ("budget_lines", "notes"): 1000,
    ("tasks", "title"): 240, ("tasks", "assignee"): 160,
    ("subcontractors", "name"): 160, ("subcontractors", "trade"): 120,
    ("subcontractors", "contact"): 160,
    ("subcontracts", "trade"): 120,
    ("materials", "name"): 200, ("materials", "unit"): 40,
    ("materials", "supplier"): 160,
    ("expenses", "category"): 120, ("expenses", "vendor"): 160,
    ("expenses", "notes"): 1000, ("expenses", "void_reason"): 500,
    ("change_orders", "title"): 240,
    ("change_orders", "description"): 2000,
    ("invoices", "number"): 16, ("invoices", "description"): 1000,
    ("invoices", "void_reason"): 500,
    ("payments", "method"): 60,
    ("safety_checks", "inspector"): 160, ("safety_checks", "item"): 300,
    ("safety_checks", "notes"): 1000,
    ("daily_logs", "weather"): 200, ("daily_logs", "work_done"): 2000,
    ("daily_logs", "delays"): 2000,
}
_GENERIC_TEXT_CAPS = {
    "email": 254, "phone": 40, "status": 32, "result": 32,
    "created_at": 32,
}
_DEFAULT_TEXT_CAP = 2000

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_INVOICE_NUMBER_RE = re.compile(r"^INV-(\d{1,12})$")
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
    (one or more leading quotes in front of a formula-like remainder).

    Iterative: a cell of a million leading quotes must not exhaust
    the Python call stack.
    """
    index = 0
    while index < len(text) and text[index] == "'":
        index += 1
    return _formula_like(text[index:])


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


def _check_table_name(table):
    if table not in TABLES:
        raise ValidationError(
            f"table {table!r} cannot be imported or exported "
            f"(allowed: {', '.join(TABLES)}).")
    return table


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _refuse_symlink_components(path, what):
    """Refuse ``path`` if it or any parent component is a symlink.

    Checking only the final component is not enough: exporting into
    ``link/subdir`` where ``link`` is a symlink writes wherever the
    link points.  Every accumulated prefix of the path is checked
    (the filesystem root / drive anchor itself is skipped).
    """
    text = os.fspath(path)
    drive, tail = os.path.splitdrive(text)
    parts = [part for part in tail.replace("\\", "/").split("/")
             if part not in ("", ".")]
    prefix = drive + (os.sep if tail.startswith(("/", "\\")) else "")
    for part in parts:
        prefix = os.path.join(prefix, part) if prefix else part
        if os.path.islink(prefix):
            raise ValidationError(
                f"refusing to {what} through a symlinked path "
                f"component: {prefix} (in {text})")


def export_all(store, out_dir):
    """Write one CSV per table into ``out_dir``; return the paths.

    The directory is created if needed.  Only allow-listed tables that
    exist in the database are written (all thirteen in a normal
    install).  All rows are read in one snapshot transaction.  Every
    file is first written (0600, fsynced) into a private staging
    subdirectory inside ``out_dir``; only when all files are complete
    are they moved into place, with the previous files kept aside
    until the swap succeeds -- a failed export leaves the previous
    backup intact.  A symlinked directory, any symlinked parent
    component, or a symlinked target file is refused.
    """
    directory = os.fspath(out_dir)
    _refuse_symlink_components(directory, "export")
    os.makedirs(directory, exist_ok=True)
    _refuse_symlink_components(directory, "export")
    if not os.path.isdir(directory):
        raise ValidationError(
            f"export target is not a directory: {directory}")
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
    # Refuse bad targets before writing anything at all.
    for table in TABLES:
        if table not in snapshot:
            continue
        path = os.path.join(directory, f"{table}.csv")
        if os.path.islink(path):
            raise ValidationError(
                f"refusing to export through a symlinked file: {path}")
        if os.path.isdir(path):
            raise ValidationError(
                f"export target is a directory: {path}")
    staging = os.path.join(
        directory,
        f".constructiondesk-export-{os.getpid()}-{secrets.token_hex(6)}")
    os.mkdir(staging, 0o700)
    try:
        staged = {}
        for table in TABLES:
            if table not in snapshot:
                continue
            columns, rows = snapshot[table]
            tmp_path = os.path.join(staging, f"{table}.csv")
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
            staged[table] = tmp_path
        # Swap phase: keep each previous file aside until every new
        # file is in place; roll back on any failure.
        placed = []   # tables whose new file is live
        backups = {}  # table -> previous file kept in staging
        try:
            for table, tmp_path in staged.items():
                path = os.path.join(directory, f"{table}.csv")
                if os.path.islink(path):
                    raise ValidationError(
                        "refusing to export through a symlinked "
                        f"file: {path}")
                if os.path.lexists(path):
                    backup = os.path.join(staging, f"{table}.csv.prev")
                    os.replace(path, backup)
                    backups[table] = backup
                os.replace(tmp_path, path)
                placed.append(table)
        except BaseException:
            for table in placed:
                try:
                    os.unlink(os.path.join(directory, f"{table}.csv"))
                except OSError:
                    pass
            for table, backup in backups.items():
                try:
                    os.replace(
                        backup, os.path.join(directory, f"{table}.csv"))
                except OSError:
                    pass
            raise
        try:  # best-effort durability of the renames themselves
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return [os.path.join(directory, f"{table}.csv")
            for table in TABLES if table in snapshot]


# ---------------------------------------------------------------------------
# Import: per-cell validation
# ---------------------------------------------------------------------------

def _is_date_column(name):
    return name.endswith("_date") or name in ("corrective_due",)


def _is_datetime_column(name):
    return name.endswith("_at")


def _fail(table, row_no, message):
    raise ValidationError(f"{table}.csv row {row_no}: {message}.")


def _validate_date_text(text, table, column, row_no):
    if not _DATE_RE.match(text):
        _fail(table, row_no,
              f"{column} must be a date (YYYY-MM-DD), got {text!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        _fail(table, row_no,
              f"{column} is not a real calendar date: {text!r}")
    if not domain.MIN_YEAR <= parsed.year <= domain.MAX_YEAR:
        _fail(table, row_no,
              f"{column} year must be between {domain.MIN_YEAR} and "
              f"{domain.MAX_YEAR}: {text!r}")
    return text


def _validate_datetime_text(text, table, column, row_no):
    """Validate and normalize to ``YYYY-MM-DDTHH:MM:SS``."""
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
    if name == "progress_percent":
        if not 0 <= number <= 100:
            _fail(table, row_no,
                  f"progress_percent must be between 0 and 100, "
                  f"got {number}")
        return number
    if (table, name) in _SIGNED_NONZERO:
        if number == 0:
            _fail(table, row_no, f"{name} must not be zero")
        if abs(number) > domain.MAX_CENTS:
            _fail(table, row_no,
                  f"{name} exceeds the maximum of "
                  f"{domain.MAX_CENTS} cents")
        return number
    if number < 0:
        _fail(table, row_no, f"{name} must not be negative")
    if (table, name) in _POSITIVE_INTS and number == 0:
        _fail(table, row_no, f"{name} must be greater than zero")
    if name.endswith("_cents") and number > domain.MAX_CENTS:
        _fail(table, row_no,
              f"{name} exceeds the maximum of {domain.MAX_CENTS} cents")
    if name.endswith("_milli") and number > domain.MAX_QTY_MILLI:
        _fail(table, row_no,
              f"{name} exceeds the maximum of "
              f"{domain.MAX_QTY_MILLI} milli-units")
    if name == "crew_count" and number > 10_000:
        _fail(table, row_no, f"crew_count is implausibly large: {number}")
    return number


def _convert_text(text, column, table, row_no):
    name = column["name"]
    trimmed = text.strip()
    if trimmed == "":
        if _is_date_column(name) and name in _OPTIONAL_DATES \
                and name not in _REQUIRED_DATES.get(table, frozenset()):
            return None if not column["notnull"] else ""
        required = (
            name in _REQUIRED_TEXT.get(table, frozenset())
            or name in _REQUIRED_DATES.get(table, frozenset())
            or (column["notnull"] and column["default"] is None
                and not column["pk"])
        )
        if required:
            _fail(table, row_no, f"{name} is required")
        return None if not column["notnull"] else ""
    if domain.has_control_chars(trimmed):
        _fail(table, row_no,
              f"{name} must not contain control characters")
    cap = _TEXT_CAPS.get(
        (table, name),
        _GENERIC_TEXT_CAPS.get(name, _DEFAULT_TEXT_CAP))
    if len(trimmed) > cap:
        _fail(table, row_no,
              f"{name} is too long ({len(trimmed)} characters, "
              f"max {cap})")
    if _is_datetime_column(name):
        return _validate_datetime_text(trimmed, table, name, row_no)
    if _is_date_column(name):
        return _validate_date_text(trimmed, table, name, row_no)
    if name == "email":
        email = trimmed.casefold()
        if not _EMAIL_RE.match(email):
            _fail(table, row_no, f"invalid email address: {trimmed!r}")
        return email
    if name == "phone":
        if not _PHONE_RE.match(trimmed):
            _fail(table, row_no, f"invalid phone number: {trimmed!r}")
        return trimmed
    if name == "status" and table in _STATUS_ENUMS:
        status = trimmed.lower().replace("-", "_").replace(" ", "_")
        if status not in _STATUS_ENUMS[table]:
            _fail(table, row_no,
                  f"invalid status {trimmed!r} for {table} (expected "
                  f"one of {', '.join(sorted(_STATUS_ENUMS[table]))})")
        return status
    if name == "result":
        result = trimmed.lower().replace("-", "_").replace(" ", "_")
        if result in ("n_a", "not_applicable"):
            result = "na"
        if result not in _RESULT_ENUM:
            _fail(table, row_no,
                  f"invalid result {trimmed!r} (expected pass, fail "
                  "or na)")
        return result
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


def _read_table_file(store, table, path):
    """Read+validate one CSV file; return (columns, value tuples)."""
    _refuse_symlink_components(path, "import")
    if not os.path.isfile(path):
        raise ValidationError(f"import file not found: {path}")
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
                rows.append((row_no, converted))
    except UnicodeDecodeError:
        raise ValidationError(
            f"{table}.csv is not valid UTF-8 text.") from None
    except csv.Error as exc:
        raise ValidationError(
            f"{table}.csv is not well-formed CSV: {exc}.") from None
    _cross_check_rows(table, columns, rows)
    return columns, [values for _row_no, values in rows]


def _cross_check_rows(table, columns, numbered_rows):
    """Row-level rules spanning several columns of one record."""
    names = [c["name"] for c in columns]
    seen_numbers = {}
    for row_no, values in numbered_rows:
        row = dict(zip(names, values))
        start = row.get("start_date") or ""
        end = row.get("end_date") or ""
        if start and end and end < start:
            _fail(table, row_no, "end_date must not be before start_date")
        if table == "invoices":
            if row.get("due_date") and row.get("issue_date") \
                    and row["due_date"] < row["issue_date"]:
                _fail(table, row_no,
                      "due_date must not be before issue_date")
            number = row.get("number") or ""
            if number in seen_numbers:
                _fail(table, row_no,
                      f"duplicate invoice number {number!r} "
                      f"(first seen on row {seen_numbers[number]})")
            seen_numbers[number] = row_no
            match = _INVOICE_NUMBER_RE.match(number)
            if match is None or int(match.group(1)) < 1:
                _fail(table, row_no,
                      f"invoice number {number!r} must look like "
                      "INV-<1 to 12 digits>")
            if row.get("status") == "void" \
                    and not (row.get("void_reason") or ""):
                _fail(table, row_no,
                      "void invoices must carry a void_reason")
            if row.get("status") != "void" \
                    and (row.get("void_reason") or ""):
                _fail(table, row_no,
                      "only void invoices may carry a void_reason")
        if table == "expenses":
            if row.get("voided") and not (row.get("void_reason") or ""):
                _fail(table, row_no,
                      "voided expenses must carry a void_reason")
            if not row.get("voided") and (row.get("void_reason") or ""):
                _fail(table, row_no,
                      "only voided expenses may carry a void_reason")
        if table == "tasks":
            if row.get("depends_on_id") is not None \
                    and row["depends_on_id"] == row.get("id"):
                _fail(table, row_no, "a task cannot depend on itself")
            status = row.get("status")
            progress = row.get("progress_percent") or 0
            if status == "done" and progress != 100:
                _fail(table, row_no,
                      "a done task must have progress_percent 100")
            if status == "pending" and progress != 0:
                _fail(table, row_no,
                      "a pending task must have progress_percent 0")
            if status in ("in_progress", "blocked") and progress >= 100:
                _fail(table, row_no,
                      f"a {status} task must have progress_percent "
                      "below 100 (100 means done)")
        if table == "materials":
            used = row.get("used_qty_milli") or 0
            received = row.get("received_qty_milli") or 0
            if used > received:
                _fail(table, row_no,
                      "used_qty_milli must not exceed "
                      "received_qty_milli")
        if table == "safety_checks":
            if row.get("corrective_due") and row.get("check_date") \
                    and row["corrective_due"] < row["check_date"]:
                _fail(table, row_no,
                      "corrective_due must not be before check_date")
            resolved = bool(row.get("resolved"))
            if resolved and row.get("result") != "fail":
                _fail(table, row_no,
                      "only a failed safety check can be resolved")
            resolved_date = row.get("resolved_date") or ""
            if resolved and not resolved_date:
                _fail(table, row_no,
                      "resolved safety checks must carry a "
                      "resolved_date")
            if resolved_date and not resolved:
                _fail(table, row_no,
                      "unresolved safety checks must not carry a "
                      "resolved_date")
            if resolved_date and row.get("check_date") \
                    and resolved_date < row["check_date"]:
                _fail(table, row_no,
                      "resolved_date must not be before check_date")


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Import: cross-table invariants (mirror the service layer)
# ---------------------------------------------------------------------------

def _payload_dicts(payload):
    """{table: [row dicts]} for a validated import payload."""
    result = {}
    for table, (columns, rows) in payload.items():
        names = [c["name"] for c in columns]
        result[table] = [dict(zip(names, row)) for row in rows]
    return result


def _existing_dicts(store):
    """{table: [row dicts]} for the rows already in the database."""
    existing = _existing_tables(store)
    result = {}
    for table in TABLES:
        if table in existing:
            result[table] = [dict(row) for row in store.conn.execute(
                f"SELECT * FROM {table}")]
        else:
            result[table] = []
    return result


def _check_existing_conflicts(existing, imported):
    """Friendly conflict for re-importing into a non-empty database.

    Without this, re-importing your own export into the same database
    surfaced as a raw SQLite UNIQUE error (or, worse, a confusing
    cross-table complaint about doubled payments).
    """
    for table in TABLES:
        if not imported.get(table):
            continue
        existing_ids = {row.get("id") for row in existing[table]}
        clash = [row.get("id") for row in imported[table]
                 if row.get("id") in existing_ids]
        if clash:
            raise ConflictError(
                f"import failed: {table} row id {clash[0]} already "
                "exists in this database, so nothing was imported. "
                "Re-importing an export into a non-empty database "
                "needs the replace option (which overwrites all "
                "data), or import into an empty database instead.")
    existing_numbers = {row.get("number")
                        for row in existing["invoices"]}
    for row in imported.get("invoices", []):
        if row.get("number") in existing_numbers:
            raise ConflictError(
                f"import failed: invoice number {row.get('number')!r} "
                "already exists in this database, so nothing was "
                "imported. Use the replace option to overwrite all "
                "data, or import into an empty database instead.")


def _validate_cross_table(existing, imported):
    """Service-layer invariants spanning tables, before any insert.

    Evaluated over imported rows combined with existing rows, scoped
    to the projects/invoices/tasks the import touches (so a legacy
    inconsistency elsewhere does not block an unrelated import, while
    the import itself can never create one).  References to missing
    rows are left for the foreign-key check in the insert
    transaction, which reports them precisely.
    """
    combined = {
        table: existing[table] + imported.get(table, [])
        for table in TABLES
    }
    by_id = {
        table: {row.get("id"): row for row in combined[table]}
        for table in TABLES
    }
    imported_ids = {
        table: {row.get("id") for row in imported.get(table, [])}
        for table in TABLES
    }

    def fail(message):
        raise ValidationError(f"import would break a rule: {message}.")

    # -- invoices and payments -------------------------------------------
    paid_by_invoice = {}
    for payment in combined["payments"]:
        paid_by_invoice[payment.get("invoice_id")] = (
            paid_by_invoice.get(payment.get("invoice_id"), 0)
            + (payment.get("amount_cents") or 0))
    touched_invoices = set(imported_ids["invoices"]) | {
        row.get("invoice_id") for row in imported.get("payments", [])}
    for invoice_id in touched_invoices:
        invoice = by_id["invoices"].get(invoice_id)
        if invoice is None:
            continue  # foreign-key check reports the missing invoice
        paid = paid_by_invoice.get(invoice_id, 0)
        amount = invoice.get("amount_cents") or 0
        status = invoice.get("status")
        label = f"invoice {invoice.get('number')!r}"
        if paid > amount:
            fail(f"payments against {label} total {paid} cents, more "
                 f"than its amount of {amount} cents")
        if status == "void":
            if paid:
                fail(f"void {label} must not have payments")
            if not (invoice.get("void_reason") or ""):
                fail(f"void {label} must carry a void_reason")
            continue
        expected = ("unpaid" if paid == 0
                    else "paid" if paid == amount
                    else "partially_paid")
        if status != expected:
            fail(f"{label} has status {status!r} but payments total "
                 f"{paid} of {amount} cents (expected {expected!r})")

    # -- projects: revised contract vs approved COs and invoicing ------
    touched_projects = (
        set(imported_ids["projects"])
        | {row.get("project_id")
           for row in imported.get("change_orders", [])}
        | {row.get("project_id")
           for row in imported.get("invoices", [])})
    for project_id in touched_projects:
        project = by_id["projects"].get(project_id)
        if project is None:
            continue
        approved = [row for row in combined["change_orders"]
                    if row.get("project_id") == project_id
                    and row.get("status") == "approved"]
        if approved and project.get("status") == "cancelled":
            fail(f"project {project_id} is cancelled but has an "
                 "approved change order")
        revised = (project.get("contract_cents") or 0) + sum(
            row.get("amount_cents") or 0 for row in approved)
        if revised < 0:
            fail(f"approved change orders make the revised contract "
                 f"of project {project_id} negative ({revised} cents)")
        invoiced = sum(
            row.get("amount_cents") or 0
            for row in combined["invoices"]
            if row.get("project_id") == project_id
            and row.get("status") != "void")
        if invoiced > revised:
            fail(f"invoices against project {project_id} total "
                 f"{invoiced} cents, more than its revised contract "
                 f"of {revised} cents")

    # -- tasks: dependency project, cycles, started-task gating --------
    tasks = by_id["tasks"]
    # Imported tasks, plus existing tasks depending on an imported one.
    checked_tasks = [row for row in imported.get("tasks", [])]
    checked_tasks += [
        row for row in existing["tasks"]
        if row.get("depends_on_id") in imported_ids["tasks"]]
    for task in checked_tasks:
        dependency_id = task.get("depends_on_id")
        if dependency_id is None:
            continue
        dependency = tasks.get(dependency_id)
        if dependency is None:
            continue  # foreign-key check reports it
        if dependency.get("project_id") != task.get("project_id"):
            fail(f"task {task.get('id')} depends on task "
                 f"{dependency_id} from a different project")
        started = task.get("status") in ("in_progress", "done") or (
            task.get("status") == "blocked"
            and (task.get("progress_percent") or 0) > 0)
        if started and dependency.get("status") != "done":
            fail(f"task {task.get('id')} is {task.get('status')!r} "
                 f"but its dependency task {dependency_id} is "
                 f"{dependency.get('status')!r}, not 'done'")
    for task in imported.get("tasks", []):
        seen = set()
        cursor = task.get("id")
        while cursor is not None:
            if cursor in seen:
                fail(f"task dependency cycle involving task {cursor}")
            seen.add(cursor)
            row = tasks.get(cursor)
            if row is None:
                break
            cursor = row.get("depends_on_id")

    # -- expenses: budget line belongs to the same project -------------
    for expense in imported.get("expenses", []):
        line_id = expense.get("budget_line_id")
        if line_id is None:
            continue
        line = by_id["budget_lines"].get(line_id)
        if line is None:
            continue
        if line.get("project_id") != expense.get("project_id"):
            fail(f"expense {expense.get('id')} uses budget line "
                 f"{line_id} from a different project")

    # -- materials: planned-cost cap, as in the service layer ----------
    for material in imported.get("materials", []):
        planned_cost = ((material.get("planned_qty_milli") or 0)
                        * (material.get("unit_cost_cents") or 0))
        if planned_cost > domain.MAX_CENTS * 1000:
            fail(f"material {material.get('id')} planned cost "
                 "exceeds the maximum amount")


def _insert_payload(store, payload, replace):
    """Insert validated payload in one transaction; return counts.

    Cross-table invariants and existing-id conflicts are checked
    first, under the store lock, so validation and insertion cannot
    be interleaved by another writer.
    """
    with store.lock:
        return _insert_payload_locked(store, payload, replace)


def _insert_payload_locked(store, payload, replace):
    counts = {table: 0 for table in TABLES}
    imported = _payload_dicts(payload)
    existing = ({table: [] for table in TABLES} if replace
                else _existing_dicts(store))
    if not replace:
        _check_existing_conflicts(existing, imported)
    _validate_cross_table(existing, imported)
    try:
        with store.transaction():
            # Tasks may depend on tasks inserted in the same file;
            # defer FK enforcement to commit (the explicit
            # foreign_key_check below still verifies everything).
            store.conn.execute("PRAGMA defer_foreign_keys = ON")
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
        if "UNIQUE constraint" in str(exc):
            raise ConflictError(
                "import failed: a row id or invoice number already "
                "exists in this database, so nothing was imported. "
                "Re-importing an export into a non-empty database "
                "needs the replace option (which overwrites all "
                f"data). Details: {exc}") from None
        raise ConflictError(f"import failed: {exc}") from None
    except sqlite3.Error as exc:
        raise ValidationError(f"import failed: {exc}") from None
    return counts


def import_csv(store, table, path):
    """Import one table CSV file; return the number of rows inserted.

    All-or-nothing: the file is fully validated before the database is
    touched, and the inserts run in one transaction.  Ids are
    preserved, so importing ids that already exist is a conflict and
    nothing is inserted.
    """
    _check_table_name(table)
    if table not in _existing_tables(store):
        raise ValidationError(f"table {table} does not exist.")
    payload = {table: _read_table_file(store, table, os.fspath(path))}
    counts = _insert_payload(store, payload, replace=False)
    return counts[table]


def import_all(store, directory, replace=False):
    """Import CSV files from ``directory``; return ``{table: count}``.

    Without ``replace``, missing table files are skipped (counted as
    0) but at least one file must exist.  With ``replace=True`` all
    thirteen files must exist and existing rows are cleared
    child-first in the same transaction.
    """
    directory = os.fspath(directory)
    _refuse_symlink_components(directory, "import")
    if not os.path.isdir(directory):
        raise ValidationError(f"import directory not found: {directory}")
    existing = _existing_tables(store)

    present = []
    for table in TABLES:
        path = os.path.join(directory, f"{table}.csv")
        if os.path.islink(path):
            raise ValidationError(
                f"refusing to import a symlinked CSV file: {path}")
        _refuse_symlink_components(path, "import")
        if os.path.isfile(path):
            if table not in existing:
                raise ValidationError(f"table {table} does not exist.")
            present.append(table)
    if not present:
        raise ValidationError(
            f"no ConstructionDesk CSV files found in {directory}.")
    if replace and len(present) != len(TABLES):
        missing = [t for t in TABLES if t not in present]
        raise ValidationError(
            "replace import requires every table file; missing: "
            + ", ".join(missing) + ".")

    payload = {
        table: _read_table_file(
            store, table, os.path.join(directory, f"{table}.csv"))
        for table in present
    }
    return _insert_payload(store, payload, replace=replace)
