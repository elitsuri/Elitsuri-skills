"""CSV and JSON snapshot import/export for SalonDesk Pro.

Safety rules
------------
* Only whitelisted tables/columns (``TABLES``) can be read or written;
  identifiers in SQL always come from this module, never from input.
  Columns that a given database does not have yet (added by a later
  migration) are skipped on export and rejected on import.
* CSV export neutralises spreadsheet formula injection: any text cell
  whose first non-whitespace character is one of ``= + - @ |`` (or
  which starts with a tab/carriage return) is prefixed with a single
  quote.  CSV import strips that protective quote again, so an
  export -> import round-trip restores the original value.  A genuine
  value that itself starts with e.g. ``'=`` therefore loses its
  leading quote on import; this is documented, accepted behaviour.
* An empty CSV cell becomes ``''`` (or the column default) for
  NOT NULL columns and ``None`` only for nullable columns, derived
  from the actual database schema, so exporting a table with empty
  optional text and importing it back always works.
* Imports validate every row against the domain invariants (money and
  basis-point ranges, status enums, cross-field rules such as
  discount <= subtotal and balance <= initial, parseable local dates,
  text length/control-character limits) before writing anything, and
  are transactional (all-or-nothing via a savepoint).  A rejection
  names the table, row and field.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import json
import re
import sqlite3

try:  # Normal package import.
    from .domain import MAX_BP, MAX_CENTS, MAX_QUANTITY, now_local_iso
    from .errors import ValidationError
except Exception:  # pragma: no cover - standalone loading fallback
    try:
        from salondesk.domain import (  # type: ignore
            MAX_BP, MAX_CENTS, MAX_QUANTITY, now_local_iso,
        )
        from salondesk.errors import ValidationError  # type: ignore
    except Exception:  # pragma: no cover

        class ValidationError(Exception):
            """Raised when caller-supplied input is invalid."""

        MAX_BP = 10000
        MAX_CENTS = 10**12
        MAX_QUANTITY = 10**6

        def now_local_iso():
            return _dt.datetime.now().replace(microsecond=0).isoformat(
                timespec="seconds")


# Whitelist: table -> columns, in schema order.
TABLES = {
    "clients": (
        "id", "name", "phone", "email", "notes", "birthday",
        "active", "created_at",
    ),
    "stylists": ("id", "name", "role", "commission_bp", "active"),
    "services": (
        "id", "name", "duration_min", "price_cents", "category", "active",
    ),
    "stations": ("id", "name", "active"),
    "appointments": (
        "id", "client_id", "stylist_id", "service_id", "station_id",
        "start_at", "end_at", "duration_min", "price_cents", "status",
        "notes", "package_id", "created_at",
    ),
    "packages": (
        "id", "client_id", "name", "total_sessions", "used_sessions",
        "price_cents", "expires_on", "active",
    ),
    "products": (
        "id", "sku", "name", "stock", "cost_cents", "price_cents",
        "reorder_level", "active",
    ),
    "stock_movements": (
        "id", "product_id", "delta", "reason", "created_at",
    ),
    "charges": (
        "id", "client_id", "appointment_id", "description",
        "subtotal_cents", "discount_cents", "vat_cents", "total_cents",
        "paid_cents", "status", "due_on", "created_at",
        "package_id", "product_id", "qty",
    ),
    "payments": ("id", "charge_id", "amount_cents", "method", "created_at"),
    "waitlist": (
        "id", "client_id", "service_id", "preferred_date", "notes",
        "status", "created_at",
    ),
    "gift_cards": (
        "id", "code", "client_id", "balance_cents", "initial_cents",
        "active",
    ),
    "expenses": ("id", "description", "amount_cents", "category", "spent_on"),
}

# Parents before children, so foreign keys hold during snapshot import.
# Deletion uses the reverse order.
_INSERT_ORDER = (
    "clients", "stylists", "services", "stations", "products",
    "packages", "appointments", "charges", "payments",
    "stock_movements", "waitlist", "gift_cards", "expenses",
)

_INTEGER_COLUMNS = {
    "id", "client_id", "stylist_id", "service_id", "station_id",
    "package_id", "product_id", "appointment_id", "charge_id",
    "active", "duration_min", "price_cents", "commission_bp",
    "total_sessions", "used_sessions", "stock", "cost_cents",
    "reorder_level", "delta", "subtotal_cents", "discount_cents",
    "vat_cents", "total_cents", "paid_cents", "amount_cents",
    "balance_cents", "initial_cents", "qty",
}

# Fallback schema metadata (NOT NULL columns and defaults), used only
# when the target database cannot be introspected.  Normally the real
# schema is read with PRAGMA table_info.
_NOT_NULL = {
    "clients": {"name", "phone", "email", "notes", "active", "created_at"},
    "stylists": {"name", "role", "commission_bp", "active"},
    "services": {"name", "duration_min", "price_cents", "category", "active"},
    "stations": {"name", "active"},
    "appointments": {"client_id", "stylist_id", "service_id", "station_id",
                     "start_at", "end_at", "duration_min", "price_cents",
                     "status", "notes", "created_at"},
    "packages": {"client_id", "name", "total_sessions", "used_sessions",
                 "price_cents", "active"},
    "products": {"sku", "name", "stock", "cost_cents", "price_cents",
                 "reorder_level", "active"},
    "stock_movements": {"product_id", "delta", "reason", "created_at"},
    "charges": {"client_id", "description", "subtotal_cents",
                "discount_cents", "vat_cents", "total_cents", "paid_cents",
                "status", "created_at"},
    "payments": {"charge_id", "amount_cents", "method", "created_at"},
    "waitlist": {"client_id", "service_id", "preferred_date", "notes",
                 "status", "created_at"},
    "gift_cards": {"code", "balance_cents", "initial_cents", "active"},
    "expenses": {"description", "amount_cents", "category", "spent_on"},
}
_DEFAULTS = {
    ("clients", "phone"): "", ("clients", "email"): "",
    ("clients", "notes"): "", ("clients", "active"): 1,
    ("stylists", "role"): "stylist", ("stylists", "commission_bp"): 3000,
    ("stylists", "active"): 1,
    ("services", "category"): "", ("services", "active"): 1,
    ("stations", "active"): 1,
    ("appointments", "status"): "scheduled", ("appointments", "notes"): "",
    ("packages", "used_sessions"): 0, ("packages", "active"): 1,
    ("products", "stock"): 0, ("products", "cost_cents"): 0,
    ("products", "price_cents"): 0, ("products", "reorder_level"): 5,
    ("products", "active"): 1,
    ("stock_movements", "reason"): "",
    ("charges", "discount_cents"): 0, ("charges", "vat_cents"): 0,
    ("charges", "paid_cents"): 0, ("charges", "status"): "open",
    ("payments", "method"): "cash",
    ("waitlist", "notes"): "", ("waitlist", "status"): "waiting",
    ("gift_cards", "active"): 1,
    ("expenses", "category"): "",
}

_CENTS_COLUMNS = {
    "price_cents", "cost_cents", "subtotal_cents", "discount_cents",
    "vat_cents", "total_cents", "paid_cents", "amount_cents",
    "balance_cents", "initial_cents",
}
_ID_COLUMNS = {
    "id", "client_id", "stylist_id", "service_id", "station_id",
    "package_id", "product_id", "appointment_id", "charge_id",
}
_STATUS_ENUMS = {
    "appointments": ("scheduled", "confirmed", "completed", "cancelled",
                     "no_show"),
    "charges": ("open", "partial", "paid", "void"),
    "waitlist": ("waiting", "offered", "booked", "cancelled", "expired",
                 "done"),
}
# Imported payments may legitimately be gift-card redemptions, even
# though that method cannot be recorded manually.
_PAYMENT_METHODS = ("cash", "card", "transfer", "gift_card", "other")
_DATE_COLUMNS = {"birthday", "expires_on", "due_on", "preferred_date",
                 "spent_on"}
_DATETIME_COLUMNS = {"start_at", "end_at", "created_at"}
_REQUIRED_TEXT = {"name", "sku", "code", "description", "status", "method",
                  "start_at", "end_at", "preferred_date", "spent_on"}
_TEXT_LIMITS = {"name": 200, "sku": 200, "code": 200, "role": 200,
                "category": 200, "description": 500, "phone": 50,
                "email": 254, "notes": 2000, "reason": 2000}
_NAME_LIKE = {"name", "sku", "code", "role"}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_OFFSET_RE = re.compile(r"(?:[zZ]|[+-]\d{2}:?\d{2})$")

_FORMULA_LEADERS = ("=", "+", "-", "@", "|")
_MAX_CSV_ROWS = 10_000
_MAX_SNAPSHOT_ROWS = 100_000
_MAX_CELL_LENGTH = 10_000
_MAX_IMPORT_CHARS = 20 * 1024 * 1024
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_INT_RE = re.compile(r"^-?\d+$")


def _check_table(table):
    if not isinstance(table, str) or table not in TABLES:
        raise ValidationError(f"unknown table: {table!r}")
    return table


def _table_meta(store, table):
    """Return {column: (notnull, default)} from the real schema.

    Falls back to the static metadata when the table does not exist in
    the target database (or cannot be introspected).
    """
    try:
        with store.lock:
            rows = store.conn.execute(
                f"PRAGMA table_info({table})").fetchall()
    except Exception:
        rows = []
    if not rows:
        return {
            col: (col in _NOT_NULL.get(table, set()),
                  _DEFAULTS.get((table, col)))
            for col in TABLES[table]
        }
    meta = {}
    for row in rows:
        name, notnull, default = row[1], bool(row[3]), row[4]
        if isinstance(default, str):
            text = default.strip()
            if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
                default = text[1:-1].replace("''", "'")
            elif _INT_RE.match(text):
                default = int(text)
            else:  # expression default, e.g. datetime('now','localtime')
                default = None
        meta[name] = (notnull, default)
    return meta


def _available_columns(store, table):
    """Whitelisted columns that exist in this database, in order."""
    meta = _table_meta(store, table)
    columns = [col for col in TABLES[table] if col in meta]
    return columns or list(TABLES[table]), meta


def _empty_value(table, column, meta):
    """Value for an empty cell / explicit null in ``column``."""
    notnull, default = meta.get(
        column, (column in _NOT_NULL.get(table, set()),
                 _DEFAULTS.get((table, column))))
    if not notnull:
        return None
    if default is not None:
        return default
    if column == "created_at":
        return now_local_iso()
    if column not in _INTEGER_COLUMNS:
        return ""
    raise ValidationError(f"field {column} is required and must not be empty")


def _needs_protection(value):
    if not isinstance(value, str) or not value:
        return False
    if value[:1] in ("\t", "\r"):
        return True
    stripped = value.lstrip(" \t\r\n\f\v")
    return bool(stripped) and stripped[0] in _FORMULA_LEADERS


def _protect(value):
    if _needs_protection(value):
        return "'" + value
    return value


def _unprotect(value):
    if (
        isinstance(value, str)
        and len(value) >= 2
        and value[0] == "'"
        and _needs_protection(value[1:])
    ):
        return value[1:]
    return value


def _parse_int(column, text):
    stripped = text.strip()
    if not _INT_RE.match(stripped):
        raise ValidationError(f"field {column} must be an integer")
    digits = stripped.lstrip("-").lstrip("0") or "0"
    if len(digits) > 19:
        raise ValidationError(f"field {column} is out of range")
    value = int(stripped)
    if value < _INT64_MIN or value > _INT64_MAX:
        raise ValidationError(f"field {column} is out of range")
    return value


def _coerce_csv(table, column, raw, meta):
    """Convert one CSV cell to a DB value."""
    if raw is None:
        raise ValidationError("row has fewer fields than the header")
    if len(raw) > _MAX_CELL_LENGTH:
        raise ValidationError(f"field {column} exceeds maximum length")
    value = _unprotect(raw)
    if value == "":
        return _empty_value(table, column, meta)
    if column in _INTEGER_COLUMNS:
        return _parse_int(column, value)
    return value


def _validate_snapshot_value(column, value):
    if value is None:
        return None
    if column in _INTEGER_COLUMNS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"field {column} must be an integer")
        if value < _INT64_MIN or value > _INT64_MAX:
            raise ValidationError(f"field {column} is out of range")
        return value
    if not isinstance(value, str):
        raise ValidationError(f"field {column} must be text")
    if len(value) > _MAX_CELL_LENGTH:
        raise ValidationError(f"field {column} exceeds maximum length")
    return value


def _parse_local_datetime(text):
    """Parse a stored local datetime; reject UTC-offset forms."""
    candidate = text.strip()
    if len(candidate) > 10 and _OFFSET_RE.search(candidate):
        raise ValueError("offset not allowed")
    try:
        return _dt.datetime.fromisoformat(candidate)
    except ValueError:
        return _dt.datetime.combine(
            _dt.date.fromisoformat(candidate), _dt.time.min)


def _validate_row(table, row, row_no):
    """Validate one prepared row dict against the domain invariants.

    Only fields present in the row are checked (CSV headers and
    snapshot rows may be partial); cross-field rules apply when all
    fields they involve are present and non-null.
    """
    def fail(field, message):
        raise ValidationError(
            f"{table} row {row_no}: field {field}: {message}")

    def present(field):
        return row.get(field) is not None

    def check_range(field, minimum, maximum):
        if present(field) and not minimum <= row[field] <= maximum:
            fail(field, f"must be between {minimum} and {maximum}, "
                        f"got {row[field]}")

    for field, value in row.items():
        if value is None:
            continue
        if field in _INTEGER_COLUMNS:
            if field in _ID_COLUMNS:
                check_range(field, 1, 10**12)
            elif field in _CENTS_COLUMNS:
                check_range(field, 0, MAX_CENTS)
            elif field == "commission_bp":
                check_range(field, 0, MAX_BP)
            elif field == "duration_min":
                check_range(field, 1, 1440)
            elif field == "active":
                check_range(field, 0, 1)
            elif field == "stock" or field == "reorder_level":
                check_range(field, 0, 10**9)
            elif field == "total_sessions":
                check_range(field, 1, 10000)
            elif field == "used_sessions":
                check_range(field, 0, 10000)
            elif field == "qty":
                check_range(field, 1, MAX_QUANTITY)
            elif field == "delta":
                check_range(field, -(10**9), 10**9)
        elif isinstance(value, str):
            limit = _TEXT_LIMITS.get(field, 2000)
            if len(value) > limit:
                fail(field, f"must be at most {limit} characters")
            for char in value:
                code = ord(char)
                if code == 127 or (code < 32 and char not in "\t\n\r"):
                    fail(field, "must not contain control characters")
                # Tab is allowed here so a protected formula-like
                # value ("\t|pipe") round-trips; the service layer
                # still refuses control characters in new names.
                if field in _NAME_LIKE and code < 32 and char != "\t":
                    fail(field, "must not contain control characters")
            if field in _REQUIRED_TEXT and not value.strip():
                fail(field, "must not be empty")
            if field == "email" and value and not _EMAIL_RE.match(value):
                fail(field, "must be a valid email address")
            if field in _DATE_COLUMNS:
                try:
                    _dt.date.fromisoformat(value.strip())
                except ValueError:
                    fail(field, "must be a valid YYYY-MM-DD date")
            if field in _DATETIME_COLUMNS:
                try:
                    _parse_local_datetime(value)
                except ValueError:
                    fail(field, "must be a local ISO datetime "
                                "(YYYY-MM-DDTHH:MM:SS, no UTC offset)")

    if table in _STATUS_ENUMS and present("status"):
        if row["status"] not in _STATUS_ENUMS[table]:
            fail("status", "must be one of "
                           + ", ".join(_STATUS_ENUMS[table]))
    if table == "payments" and present("method"):
        if row["method"] not in _PAYMENT_METHODS:
            fail("method", "must be one of " + ", ".join(_PAYMENT_METHODS))

    if table == "charges":
        if present("discount_cents") and present("subtotal_cents") \
                and row["discount_cents"] > row["subtotal_cents"]:
            fail("discount_cents", "must not exceed subtotal_cents")
        if present("paid_cents") and present("total_cents") \
                and row["paid_cents"] > row["total_cents"]:
            fail("paid_cents", "must not exceed total_cents")
        if all(present(f) for f in ("subtotal_cents", "discount_cents",
                                    "vat_cents", "total_cents")):
            expected = (row["subtotal_cents"] - row["discount_cents"]
                        + row["vat_cents"])
            if row["total_cents"] != expected:
                fail("total_cents",
                     "must equal subtotal_cents - discount_cents + vat_cents")
        if row.get("status") == "void" and present("paid_cents") \
                and row["paid_cents"] != 0:
            fail("paid_cents", "a void charge must have no payments")
    elif table == "gift_cards":
        if present("balance_cents") and present("initial_cents") \
                and row["balance_cents"] > row["initial_cents"]:
            fail("balance_cents", "must not exceed initial_cents")
    elif table == "packages":
        if present("used_sessions") and present("total_sessions") \
                and row["used_sessions"] > row["total_sessions"]:
            fail("used_sessions", "must not exceed total_sessions")
    elif table == "appointments":
        if present("start_at") and present("end_at"):
            try:
                start = _parse_local_datetime(row["start_at"])
                end = _parse_local_datetime(row["end_at"])
            except ValueError:
                start = end = None
            if start is not None and end <= start:
                fail("end_at", "must be after start_at")


class _Transaction:
    """Savepoint wrapper: commit on success, roll back fully on error."""

    _counter = 0

    def __init__(self, store):
        self.store = store
        _Transaction._counter += 1
        self.savepoint = f"salondesk_io_{_Transaction._counter}"

    def __enter__(self):
        self.store.lock.acquire()
        self.store.conn.execute(f"SAVEPOINT {self.savepoint}")
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.store.conn.execute(f"RELEASE {self.savepoint}")
                # Only commit when not nested inside a Store transaction;
                # committing would otherwise end the caller's transaction.
                if not getattr(self.store, "_tx_depth", 0):
                    self.store.conn.commit()
            else:
                self.store.conn.execute(f"ROLLBACK TO {self.savepoint}")
                self.store.conn.execute(f"RELEASE {self.savepoint}")
        finally:
            self.store.lock.release()
        return False


def export_csv(store, table):
    """Return the whole table as CSV text (header + rows, by id)."""
    _check_table(table)
    columns, _meta = _available_columns(store, table)
    with store.lock:
        rows = store.conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
        ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(
            ["" if row[col] is None else _protect(row[col]) for col in columns]
        )
    return buffer.getvalue()


def import_csv(store, table, text):
    """Import CSV text into ``table``; returns rows imported.

    The header must be a non-empty subset of the table's columns with
    no duplicates.  Every row is validated before any row is written;
    all rows are inserted or none are.
    """
    _check_table(table)
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty")
    if len(text) > _MAX_IMPORT_CHARS:
        raise ValidationError("CSV text exceeds the 20 MB import limit")
    available, meta = _available_columns(store, table)
    try:
        reader = csv.reader(io.StringIO(text))
        records = [row for row in reader if row and any(cell != "" for cell in row)]
    except csv.Error as exc:
        raise ValidationError(f"invalid CSV: {exc}") from exc
    if not records:
        raise ValidationError("CSV text is empty")
    header = [name.strip() for name in records[0]]
    if not header or any(not name for name in header):
        raise ValidationError("CSV header is empty")
    if len(set(header)) != len(header):
        raise ValidationError("CSV header has duplicate columns")
    unknown = [name for name in header if name not in TABLES[table]]
    if unknown:
        raise ValidationError(f"unknown column(s): {', '.join(unknown)}")
    unavailable = [name for name in header if name not in available]
    if unavailable:
        raise ValidationError(
            f"column(s) not present in this database: "
            f"{', '.join(unavailable)}")
    body = records[1:]
    if len(body) > _MAX_CSV_ROWS:
        raise ValidationError(f"too many rows (max {_MAX_CSV_ROWS})")
    prepared = []
    for line_no, record in enumerate(body, start=2):
        if len(record) != len(header):
            raise ValidationError(
                f"{table} row {line_no}: has {len(record)} fields, "
                f"expected {len(header)}"
            )
        row = {}
        for col, raw in zip(header, record):
            try:
                row[col] = _coerce_csv(table, col, raw, meta)
            except ValidationError as exc:
                raise ValidationError(
                    f"{table} row {line_no}: {exc}") from exc
        _validate_row(table, row, line_no)
        prepared.append(tuple(row[col] for col in header))
    placeholders = ", ".join("?" for _ in header)
    sql = f"INSERT INTO {table} ({', '.join(header)}) VALUES ({placeholders})"
    try:
        with _Transaction(store):
            store.conn.executemany(sql, prepared)
    except (sqlite3.Error, OverflowError) as exc:
        raise ValidationError(f"import failed, nothing written: {exc}") from exc
    return len(prepared)


def export_snapshot(store):
    """Return a JSON snapshot string: ``{table: [row, ...]}``."""
    snapshot = {}
    with store.lock:
        for table in _INSERT_ORDER:
            columns, _meta = _available_columns(store, table)
            rows = store.conn.execute(
                f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
            ).fetchall()
            snapshot[table] = [
                {col: row[col] for col in columns} for row in rows
            ]
    return json.dumps(snapshot, ensure_ascii=False, indent=2)


def import_snapshot(store, text):
    """Replace all data with a JSON snapshot; returns per-table counts.

    Tables absent from the snapshot are emptied.  Every row is
    validated before anything is written.  Deletion and insertion
    follow foreign-key-safe order, and a foreign-key check runs
    before commit; any failure leaves the database untouched.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("snapshot text is empty")
    if len(text) > _MAX_IMPORT_CHARS:
        raise ValidationError("snapshot exceeds the 20 MB import limit")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValidationError(f"invalid snapshot JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("snapshot must be a JSON object")
    unknown_tables = [name for name in data if name not in TABLES]
    if unknown_tables:
        raise ValidationError(
            f"unknown table(s): {', '.join(sorted(unknown_tables))}"
        )
    prepared = {}
    total = 0
    for table, rows in data.items():
        if not isinstance(rows, list):
            raise ValidationError(f"snapshot table {table} must be a list")
        total += len(rows)
        if total > _MAX_SNAPSHOT_ROWS:
            raise ValidationError(
                f"snapshot too large (max {_MAX_SNAPSHOT_ROWS} rows)"
            )
        available, meta = _available_columns(store, table)
        cleaned = []
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise ValidationError(f"snapshot row in {table} must be an object")
            unknown = [name for name in row if name not in TABLES[table]]
            if unknown:
                raise ValidationError(
                    f"unknown column(s) in {table}: {', '.join(sorted(unknown))}"
                )
            unavailable = [name for name in row if name not in available]
            if unavailable:
                raise ValidationError(
                    f"{table} row {index}: column(s) not present in this "
                    f"database: {', '.join(sorted(unavailable))}")
            cleaned_row = {}
            for col, value in row.items():
                try:
                    coerced = _validate_snapshot_value(col, value)
                    if coerced is None:
                        coerced = _empty_value(table, col, meta)
                except ValidationError as exc:
                    raise ValidationError(
                        f"{table} row {index}: {exc}") from exc
                cleaned_row[col] = coerced
            _validate_row(table, cleaned_row, index)
            cleaned.append(cleaned_row)
        prepared[table] = cleaned
    counts = {}
    try:
        with _Transaction(store):
            for table in reversed(_INSERT_ORDER):
                store.conn.execute(f"DELETE FROM {table}")
            for table in _INSERT_ORDER:
                rows = prepared.get(table, [])
                counts[table] = len(rows)
                for row in rows:
                    if not row:
                        store.conn.execute(f"INSERT INTO {table} DEFAULT VALUES")
                        continue
                    columns = list(row)
                    placeholders = ", ".join("?" for _ in columns)
                    store.conn.execute(
                        f"INSERT INTO {table} ({', '.join(columns)}) "
                        f"VALUES ({placeholders})",
                        [row[col] for col in columns],
                    )
            violations = store.conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()
            if violations:
                raise ValidationError(
                    "snapshot violates foreign keys, nothing written"
                )
    except (sqlite3.Error, OverflowError) as exc:
        raise ValidationError(f"snapshot import failed, nothing written: {exc}") from exc
    return counts
