"""CSV and JSON snapshot export/import for PhysioDesk Pro.

Import is all-or-nothing: every row is validated (including
cross-field rules such as ``net + vat == gross``) and inserted
inside one ``BEGIN IMMEDIATE`` transaction, so a bad file changes
nothing and a concurrent writer cannot interleave.

CSV formula (DDE) protection
----------------------------
Exported text cells that a spreadsheet could interpret as a formula
are prefixed with a single quote. That covers cells starting with
``=``, ``+``, ``-``, ``@``, ``|`` or ``%``, cells starting with a
tab/carriage return, and cells with leading whitespace before any of
those (spreadsheets trim leading whitespace). A leading ``+``/``-``
is exempt only when the whole cell is a plain number (``-5``,
``+3.25``, ``-1e3``); ``-2+3+cmd|...`` is protected.

Import removes the protective quote only when the remainder is a
value export would have protected. Round-tripping through
export -> import is therefore lossless, including for literal values
that already start with a quote: a stored ``'=name`` is exported as
``''=name`` and imported back as ``'=name``, while a stored
``'hello`` or ``'-5`` (not protected forms) is exported and imported
unchanged. Note the inherent ambiguity for third-party files: a
cell ``'=SUM(A1:A2)`` in an imported CSV is read as the protected
formula text ``=SUM(A1:A2)``.

Snapshots
---------
A snapshot must contain exactly the full set of tables, and each row
exactly the full set of columns. A partial or empty snapshot is
rejected rather than wiping the tables it omits.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date

from .domain import (
    MAX_AGOROT,
    format_datetime,
    now_local_iso,
    parse_datetime,
    validate_working_hours,
)
from .errors import ValidationError
from .store import TABLES

SNAPSHOT_FORMAT = "physiodesk-pro-snapshot"
SNAPSHOT_VERSION = 1

# Integer columns that must never be negative, per table. Money columns
# are additionally bounded by MAX_AGOROT. Payment amounts may be
# negative (refunds), so they are deliberately absent here; a charge's
# paid_agorot can never go negative because refunds are capped at the
# amount paid, so it is present and must satisfy 0 <= paid <= gross.
_NON_NEGATIVE = {
    "treatment_types": ("duration_min", "price_agorot"),
    "plans": ("prescribed_sessions", "used_sessions"),
    "packages": ("total_sessions", "used_sessions", "price_agorot"),
    "appointments": ("duration_min", "price_agorot"),
    "program_items": ("sets", "reps", "frequency_per_week"),
    "adherence_logs": ("done_sessions", "prescribed_sessions"),
    "charges": ("gross_agorot", "net_agorot", "vat_agorot", "paid_agorot"),
    "claims": ("sessions_approved", "rate_agorot", "copay_agorot"),
}
# Inclusive ranges matching the service layer's creation rules.
_RANGES = {
    ("treatment_types", "duration_min"): (1, 480),
    ("appointments", "duration_min"): (1, 480),
    ("plans", "prescribed_sessions"): (1, 1000),
    ("plans", "used_sessions"): (0, 1000),
    ("plans", "intake_pain"): (0, 10),
    ("plans", "goal_pain"): (0, 10),
    ("plans", "latest_pain"): (0, 10),
    ("plans", "intake_rom_deg"): (0, 360),
    ("plans", "goal_rom_deg"): (0, 360),
    ("plans", "latest_rom_deg"): (0, 360),
    ("packages", "total_sessions"): (1, 1000),
    ("packages", "used_sessions"): (0, 1000),
    ("session_notes", "pain_before"): (0, 10),
    ("session_notes", "pain_after"): (0, 10),
    ("session_notes", "rom_deg"): (0, 360),
    ("session_notes", "adherence_pct"): (0, 100),
    ("program_items", "sets"): (1, 50),
    ("program_items", "reps"): (1, 500),
    ("program_items", "frequency_per_week"): (1, 21),
    ("adherence_logs", "done_sessions"): (0, 1000),
    ("adherence_logs", "prescribed_sessions"): (1, 1000),
    ("claims", "sessions_approved"): (1, 1000),
}
_ENUMS = {
    ("plans", "status"): ("active", "completed", "cancelled"),
    ("appointments", "status"): (
        "booked", "checked_in", "completed", "no_show", "late_cancel",
        "cancelled"),
    ("charges", "status"): ("open", "partial", "paid", "void"),
    ("claims", "status"): ("draft", "submitted", "approved", "rejected",
                           "paid"),
    ("waitlist", "status"): ("waiting", "offered", "booked", "cancelled"),
    ("payments", "method"): (
        "cash", "card", "transfer", "check", "bit", "other"),
}
_DATE_COLUMNS = {
    "started_on", "expires_on", "purchased_on", "due_on", "log_date",
    "preferred_date",
}
_DATETIME_COLUMNS = {"start_at", "end_at", "created_at", "updated_at"}
# Text columns that must be non-blank.
_REQUIRED_TEXT = {
    ("patients", "name"), ("therapists", "name"), ("rooms", "name"),
    ("treatment_types", "name"), ("plans", "diagnosis"),
    ("packages", "name"), ("exercises", "name"),
    ("home_programs", "name"), ("charges", "description"),
}
# Single-line text: no control characters at all, not even tab/newline.
_SINGLE_LINE_COLUMNS = {
    "name", "diagnosis", "description", "license_no", "phone",
    "referring_doctor", "insurer", "reference", "method", "status",
    "working_hours",
}
_MAX_ID = 10**9
_MAX_INT = 10**12
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMERIC_RE = re.compile(
    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_FORMULA_CHARS = "=+-@|%"


def _check_table(table):
    if table not in TABLES:
        raise ValidationError(
            f"Unknown table {table!r}. Known tables: {', '.join(TABLES)}.")
    return table


# -- spreadsheet formula (DDE) protection ----------------------------

def _needs_protection(value: str, _depth: int = 0) -> bool:
    """True when a spreadsheet might read ``value`` as a formula."""
    if not value:
        return False
    if _depth > 50:
        # Pathological quote/whitespace alternation: protect rather
        # than recurse forever. Export/import stay consistent because
        # import strips exactly one protective quote.
        return True
    if value[0] in "\t\r":
        return True
    stripped = value.lstrip(" \t\r\n\f\v\ufeff")
    if stripped != value:
        # Leading whitespace is trimmed by spreadsheets, so a formula
        # (or an already-protected formula) after it is still live.
        return bool(stripped) and (
            stripped[0] in _FORMULA_CHARS
            or _is_protected_form(stripped, _depth + 1))
    if value[0] in "=@|%":
        return True
    if value[0] in "+-":
        # Exempt only a fully numeric cell: -5 and +3.25 are numbers,
        # -2+3+cmd|' /C calc'!A0 is a formula.
        return _NUMERIC_RE.fullmatch(value) is None
    return False


def _is_protected_form(value: str, _depth: int = 0) -> bool:
    """True when ``value`` is exactly what export would produce for
    ``value[1:]`` (a protective quote before a protected value)."""
    if len(value) < 2 or value[0] != "'":
        return False
    remainder = value[1:]
    return _needs_protection(remainder, _depth + 1) \
        or _is_protected_form(remainder, _depth + 1)


def _protect(value: str) -> str:
    """Neutralize spreadsheet formula injection in exported text.

    Also protects literal values that are themselves in protected
    form (``'=name``), so import can restore them losslessly.
    """
    if _needs_protection(value) or _is_protected_form(value):
        return "'" + value
    return value


def _unprotect(value: str) -> str:
    """Undo :func:`_protect`; leave non-protected literals untouched."""
    if _is_protected_form(value):
        return value[1:]
    return value


# -- value and row validation -----------------------------------------

def _validate_value(table, column, value, row_no):
    """Validate one coerced value; return its normalized form.

    Raises ValidationError with row context. Dates must be exact
    ``YYYY-MM-DD``; datetimes and therapist working hours are
    normalized to the storage format. Control characters are
    rejected (in names and other single-line fields, any control
    character at all; in long text, everything except tab/newline).
    """
    def fail(message):
        raise ValidationError(
            f"{table} row {row_no}: {column} {message} (got {value!r}).")

    if value is None:
        return None
    if isinstance(value, bool):
        fail("must not be a boolean")
    if isinstance(value, int):
        if column == "id" or column.endswith("_id"):
            if not 1 <= value <= _MAX_ID:
                fail(f"must be an id between 1 and {_MAX_ID}")
        elif abs(value) > _MAX_INT:
            fail("is out of range")
        if column in _NON_NEGATIVE.get(table, ()) and value < 0:
            fail("must not be negative")
        if column.endswith("_agorot") and abs(value) > MAX_AGOROT:
            fail("is out of range")
        if (table, column) == ("patients", "birth_year"):
            if not 1900 <= value <= date.today().year:
                fail(f"must be between 1900 and {date.today().year}")
        bounds = _RANGES.get((table, column))
        if bounds and not bounds[0] <= value <= bounds[1]:
            fail(f"must be between {bounds[0]} and {bounds[1]}")
        if column in ("active", "requires_room") and value not in (0, 1):
            fail("must be 0 or 1")
        return value
    if isinstance(value, str):
        if len(value) > 10000:
            fail("is too long")
        single_line = column in _SINGLE_LINE_COLUMNS \
            or column in _DATE_COLUMNS or column in _DATETIME_COLUMNS
        for char in value:
            code = ord(char)
            if code == 127 or 128 <= code <= 159 or (
                    code < 32 and (single_line or char not in "\t\n\r")):
                fail("must not contain control characters")
        if (table, column) in _REQUIRED_TEXT and not value.strip():
            fail("must not be empty")
        allowed = _ENUMS.get((table, column))
        if allowed and value not in allowed:
            fail(f"must be one of {allowed}")
        if column in _DATE_COLUMNS:
            if not _DATE_RE.match(value):
                fail("must be a YYYY-MM-DD date")
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                fail("must be a YYYY-MM-DD date")
        if column in _DATETIME_COLUMNS:
            try:
                return format_datetime(parse_datetime(value))
            except ValidationError:
                fail("must be an ISO datetime")
        if (table, column) == ("therapists", "working_hours"):
            try:
                hours = validate_working_hours(value)
            except ValidationError as exc:
                fail(f"is invalid: {exc}")
            return json.dumps(hours, sort_keys=True)
        return value
    fail("has an unsupported type")


def _validate_row(table, row, row_no):
    """Cross-field validation of one complete (effective) row dict."""
    def fail(message):
        raise ValidationError(f"{table} row {row_no}: {message}.")

    if table == "charges":
        if row["net_agorot"] + row["vat_agorot"] != row["gross_agorot"]:
            fail("net_agorot + vat_agorot must equal gross_agorot")
        if not 0 <= row["paid_agorot"] <= row["gross_agorot"]:
            fail("paid_agorot must be between 0 and gross_agorot")
        status, paid, gross = (
            row["status"], row["paid_agorot"], row["gross_agorot"])
        if status == "void" and paid != 0:
            fail("a void charge must have paid_agorot 0")
        if status == "paid" and paid != gross:
            fail("a paid charge must have paid_agorot == gross_agorot")
        if status == "partial" and not 0 < paid < gross:
            fail("a partial charge must have 0 < paid_agorot < gross_agorot")
        if status == "open" and paid != 0:
            fail("an open charge must have paid_agorot 0")
        if row["appointment_id"] is not None \
                and row["package_id"] is not None:
            fail("a charge cannot link both an appointment and a package")
    elif table == "plans":
        if row["used_sessions"] > row["prescribed_sessions"]:
            fail("used_sessions must not exceed prescribed_sessions")
        if row["started_on"] and row["expires_on"] \
                and row["expires_on"] < row["started_on"]:
            fail("expires_on must not be before started_on")
    elif table == "packages":
        if row["used_sessions"] > row["total_sessions"]:
            fail("used_sessions must not exceed total_sessions")
        if row["purchased_on"] and row["expires_on"] \
                and row["expires_on"] < row["purchased_on"]:
            fail("expires_on must not be before purchased_on")
    elif table == "appointments":
        start = parse_datetime(row["start_at"])
        end = parse_datetime(row["end_at"])
        if end <= start:
            fail("end_at must be after start_at")
        minutes = (end - start).total_seconds() / 60
        if minutes != row["duration_min"]:
            fail("duration_min must equal end_at - start_at in minutes")
    elif table == "adherence_logs":
        if row["done_sessions"] > row["prescribed_sessions"]:
            fail("done_sessions must not exceed prescribed_sessions")
    elif table == "payments":
        if row["amount_agorot"] == 0:
            fail("amount_agorot must not be 0")
    elif table == "therapists":
        # Structure already checked per-value; re-check so a row built
        # from defaults is covered too.
        try:
            validate_working_hours(row["working_hours"])
        except ValidationError as exc:
            fail(f"working_hours is invalid: {exc}")


def _default_value(column_meta):
    """Python value of a column's SQL default (for empty CSV cells
    and for columns omitted from a CSV header)."""
    default = column_meta["dflt_value"]
    if default is None:
        return None
    if column_meta["type"].upper().startswith("INT"):
        try:
            return int(str(default).strip("()"))
        except ValueError:
            return 0
    text = str(default)
    if "datetime(" in text:
        return now_local_iso()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text.strip("()")


def _coerce(table, column_meta, raw, row_no):
    """Coerce a CSV string cell to the column's type (or None)."""
    column = column_meta["name"]
    if raw == "":
        if column_meta["pk"]:
            return None  # auto-assigned id
        if column_meta["notnull"]:
            if column_meta["dflt_value"] is None:
                raise ValidationError(
                    f"{table} row {row_no}: {column} is required.")
            return _validate_value(
                table, column, _default_value(column_meta), row_no)
        return None
    if column_meta["type"].upper().startswith("INT"):
        try:
            # int() accepts underscores ("1_000") and surrounding
            # whitespace; require a plain integer spelling.
            text = raw.strip()
            if not re.fullmatch(r"[+-]?\d+", text):
                raise ValueError
            value = int(text)
        except ValueError:
            raise ValidationError(
                f"{table} row {row_no}: {column} must be an integer "
                f"(got {raw!r}).") from None
    else:
        value = _unprotect(raw)
    return _validate_value(table, column, value, row_no)


def _check_duplicate_ids(table, ids):
    seen = set()
    for value in ids:
        if value is None:
            continue
        if value in seen:
            raise ValidationError(
                f"{table}: duplicate id {value} in import.")
        seen.add(value)


def _check_duplicate_claim_plans(plan_ids):
    seen = set()
    for plan_id in plan_ids:
        if plan_id in seen:
            raise ValidationError(
                f"claims: more than one claim for plan {plan_id}; "
                "only one claim per plan is allowed.")
        seen.add(plan_id)


# -- CSV ---------------------------------------------------------------

def export_csv(store, table) -> str:
    """Export one table as CSV text (header row plus all rows)."""
    _check_table(table)
    columns = [meta["name"] for meta in store.table_columns(table)]
    with store.lock:
        rows = store.conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([
            "" if row[i] is None
            else _protect(row[i]) if isinstance(row[i], str) else row[i]
            for i in range(len(columns))
        ])
    return output.getvalue()


def import_csv(store, table, text) -> int:
    """Import CSV text into one table. All-or-nothing; returns row count.

    Rows carry explicit ids, so importing into a non-empty table with
    clashing ids fails cleanly and changes nothing. A UTF-8 BOM is
    accepted. Duplicate header names, rows with extra or missing
    fields, and headers omitting a required column are rejected.
    Cross-field rules are checked against the effective row (omitted
    columns take their defaults), so a charges CSV must carry a
    consistent gross/net/VAT/paid set.
    """
    _check_table(table)
    if not isinstance(text, str) or not text.strip("\ufeff \t\r\n"):
        raise ValidationError("CSV input is empty.")
    text = text.lstrip("\ufeff")
    metas = store.table_columns(table)
    by_name = {meta["name"]: meta for meta in metas}
    reader = csv.DictReader(io.StringIO(text))
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:
        raise ValidationError(f"CSV input is malformed: {exc}") from exc
    if not fieldnames:
        raise ValidationError("CSV input has no header row.")
    fieldnames = [name.lstrip("\ufeff") if name else name
                  for name in fieldnames]
    if any(not name for name in fieldnames):
        raise ValidationError("CSV header contains an empty column name.")
    duplicates = sorted(
        {name for name in fieldnames if fieldnames.count(name) > 1})
    if duplicates:
        raise ValidationError(
            f"CSV header has duplicate column(s): {', '.join(duplicates)}.")
    unknown = [name for name in fieldnames if name not in by_name]
    if unknown:
        raise ValidationError(
            f"Unknown column(s) for {table}: {', '.join(unknown)}.")
    columns = fieldnames
    missing_required = [
        meta["name"] for meta in metas
        if meta["name"] not in columns and meta["notnull"]
        and meta["dflt_value"] is None and not meta["pk"]]
    if missing_required:
        raise ValidationError(
            f"CSV for {table} is missing required column(s): "
            f"{', '.join(missing_required)}.")
    rows = []
    effective_rows = []
    try:
        for row_no, raw_row in enumerate(reader, start=2):
            if None in raw_row:
                raise ValidationError(
                    f"{table} row {row_no}: row has extra field(s) "
                    "beyond the header.")
            # DictReader keys are the original fieldnames; a BOM on
            # the first header was stripped above for validation, so
            # remap that one key if needed.
            if set(raw_row) != set(columns):
                raw_row = {
                    (key.lstrip("\ufeff") if key else key): value
                    for key, value in raw_row.items()}
            if any(raw_row.get(column) is None for column in columns):
                raise ValidationError(
                    f"{table} row {row_no}: row has fewer fields "
                    "than the header.")
            values = {
                column: _coerce(table, by_name[column],
                                raw_row[column], row_no)
                for column in columns}
            effective = {
                meta["name"]: values.get(
                    meta["name"],
                    None if meta["pk"] or not meta["notnull"]
                    else _default_value(meta))
                for meta in metas}
            _validate_row(table, effective, row_no)
            rows.append(tuple(values[column] for column in columns))
            effective_rows.append(effective)
    except csv.Error as exc:
        raise ValidationError(f"CSV input is malformed: {exc}") from exc
    _check_duplicate_ids(table, [row["id"] for row in effective_rows])
    if table == "claims":
        _check_duplicate_claim_plans(
            [row["plan_id"] for row in effective_rows])
    placeholders = ", ".join("?" * len(columns))
    try:
        with store.transaction() as conn:
            if table == "claims" and effective_rows:
                existing = {
                    row[0] for row in conn.execute(
                        "SELECT plan_id FROM claims").fetchall()}
                clash = existing & {
                    row["plan_id"] for row in effective_rows}
                if clash:
                    raise ValidationError(
                        "claims: plan(s) "
                        f"{', '.join(str(p) for p in sorted(clash))} "
                        "already have a claim; only one claim per plan "
                        "is allowed.")
            conn.executemany(
                f"INSERT INTO {table} ({', '.join(columns)})"
                f" VALUES ({placeholders})", rows)
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Import into {table} failed and was rolled back: {exc}") from exc
    except OverflowError as exc:
        raise ValidationError(
            f"Import into {table} failed and was rolled back: "
            f"value out of range ({exc}).") from exc
    return len(rows)


# -- JSON snapshot ------------------------------------------------------

def export_snapshot(store) -> str:
    """Export the whole database as one JSON snapshot string."""
    data = {}
    with store.lock:
        for table in TABLES:
            columns = [meta["name"] for meta in store.table_columns(table)]
            data[table] = [
                dict(zip(columns, row))
                for row in store.conn.execute(
                    f"SELECT {', '.join(columns)} FROM {table} ORDER BY id")
            ]
    return json.dumps(
        {"format": SNAPSHOT_FORMAT, "version": SNAPSHOT_VERSION,
         "tables": data},
        ensure_ascii=False, indent=2, sort_keys=True)


def import_snapshot(store, text) -> dict:
    """Replace the database contents with a JSON snapshot.

    The snapshot must contain exactly the full table set and, per
    row, exactly the full column set: a partial or empty snapshot is
    rejected instead of wiping omitted tables. Validates format,
    tables, columns, values and cross-field rules first; the swap
    itself is one transaction, so a bad snapshot changes nothing.
    Returns the imported row counts.
    """
    if not isinstance(text, str) or not text.strip("\ufeff \t\r\n"):
        raise ValidationError("Snapshot input is empty.")
    try:
        payload = json.loads(text.lstrip("\ufeff"))
    except ValueError:
        raise ValidationError("Snapshot is not valid JSON.") from None
    if not isinstance(payload, dict) \
            or payload.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError("Not a PhysioDesk Pro snapshot file.")
    if set(payload) != {"format", "version", "tables"}:
        raise ValidationError(
            "Snapshot must contain exactly 'format', 'version' and "
            "'tables'.")
    if payload.get("version") != SNAPSHOT_VERSION \
            or isinstance(payload.get("version"), bool):
        raise ValidationError(
            f"Unsupported snapshot version: {payload.get('version')!r}.")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("Snapshot has no tables object.")
    missing = [name for name in TABLES if name not in tables]
    unknown = [name for name in tables if name not in TABLES]
    if missing or unknown:
        parts = []
        if missing:
            parts.append(f"missing table(s): {', '.join(missing)}")
        if unknown:
            parts.append(f"unknown table(s): {', '.join(unknown)}")
        raise ValidationError(
            "Snapshot must contain exactly the full table set ("
            + "; ".join(parts) + "). Refusing a partial snapshot, "
            "which would wipe the omitted tables.")

    prepared = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"Snapshot table {table} is not a list.")
        metas = store.table_columns(table)
        by_name = {meta["name"]: meta for meta in metas}
        columns = [meta["name"] for meta in metas]
        values = []
        effective_rows = []
        for row_no, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise ValidationError(f"{table} row {row_no} is not an object.")
            if set(row) != set(columns):
                extra = [name for name in row if name not in by_name]
                absent = [name for name in columns if name not in row]
                parts = []
                if absent:
                    parts.append(f"missing column(s): {', '.join(absent)}")
                if extra:
                    parts.append(f"unknown column(s): {', '.join(extra)}")
                raise ValidationError(
                    f"{table} row {row_no} must contain exactly the "
                    f"full column set ({'; '.join(parts)}).")
            coerced = {}
            for column in columns:
                value = row[column]
                meta = by_name[column]
                if value is None:
                    if meta["notnull"] or meta["pk"]:
                        raise ValidationError(
                            f"{table} row {row_no}: {column} is required.")
                    coerced[column] = None
                    continue
                if meta["type"].upper().startswith("INT"):
                    if isinstance(value, bool) or not isinstance(value, int):
                        raise ValidationError(
                            f"{table} row {row_no}: {column} must be an "
                            f"integer (got {value!r}).")
                elif not isinstance(value, str):
                    raise ValidationError(
                        f"{table} row {row_no}: {column} must be text "
                        f"(got {value!r}).")
                coerced[column] = _validate_value(
                    table, column, value, row_no)
            _validate_row(table, coerced, row_no)
            effective_rows.append(coerced)
            values.append(tuple(coerced[column] for column in columns))
        _check_duplicate_ids(
            table, [row["id"] for row in effective_rows])
        if table == "claims":
            _check_duplicate_claim_plans(
                [row["plan_id"] for row in effective_rows])
        prepared[table] = (columns, values)

    try:
        with store.transaction() as conn:
            conn.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(TABLES):
                conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                columns, values = prepared[table]
                placeholders = ", ".join("?" * len(columns))
                conn.executemany(
                    f"INSERT INTO {table} ({', '.join(columns)})"
                    f" VALUES ({placeholders})", values)
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Snapshot import failed and was rolled back: {exc}") from exc
    except OverflowError as exc:
        raise ValidationError(
            "Snapshot import failed and was rolled back: "
            f"value out of range ({exc}).") from exc
    return {table: len(prepared[table][1]) for table in TABLES}
