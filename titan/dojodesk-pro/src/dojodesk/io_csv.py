"""CSV import/export and JSON backup/restore for DojoDesk Pro.

Backup writes are atomic (temp file + os.replace). Restore validates
the whole payload -- schema version, exact table set, column types,
enum/date/money domains, duplicate primary keys and cross-field
consistency -- before touching the database, then replaces all rows
in one transaction. An invalid backup never wipes existing data.
Schema v1 backups are accepted and migrated (new columns/tables get
defaults); any other version is rejected.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, time, timedelta

from .domain import (CERT_TYPES, DISCIPLINES, MAX_CREDITS,
                     MAX_MONEY_CENTS, MAX_QTY, MAX_STOCK, RANKS,
                     SURFACES, next_rank, parse_date, parse_datetime,
                     validate_availability, validate_email)
from .errors import DojoError, ValidationError
from .store import SCHEMA_VERSION, TABLES

# Parent-first order for restore inserts.
_RESTORE_ORDER = (
    "settings", "students", "instructors", "instructor_disciplines",
    "instructor_certs", "areas", "class_types", "plans", "invoices",
    "invoice_lines", "payments", "memberships", "sessions",
    "bookings", "credit_ledger", "waitlist", "grading_exams",
    "grading_entries", "incidents", "products", "equipment",
    "equipment_loans", "sales",
)

STUDENT_COLUMNS = (
    "name", "email", "phone", "date_of_birth", "discipline", "rank",
    "guardian_name", "guardian_phone", "guardian_email",
    "medical_expires_on", "waiver_signed_on", "waiver_expires_on",
    "protective_gear", "joined_on", "notes",
)
PRODUCT_COLUMNS = ("sku", "name", "category", "price_cents", "stock")

# Columns added in schema v2 (filled with defaults for v1 backups).
_V2_COLUMNS = {
    "sessions": {"max_age": 0, "is_sparring": 0, "is_weapons": 0,
                 "is_throws": 0, "is_grappling": 0,
                 "required_certification": ""},
    "grading_exams": {"ends_at": "", "duration_minutes": 120},
}
_V1_TABLES = tuple(t for t in TABLES if t != "sales")

_ENUMS = {
    ("students", "discipline"): DISCIPLINES,
    ("students", "rank"): RANKS,
    ("students", "status"): ("active", "inactive", "suspended"),
    ("instructors", "rank"): RANKS,
    ("instructors", "status"): ("active", "inactive"),
    ("instructor_disciplines", "discipline"): DISCIPLINES,
    ("instructor_certs", "cert_type"): CERT_TYPES,
    ("areas", "surface"): SURFACES,
    ("class_types", "discipline"): DISCIPLINES,
    ("class_types", "min_rank"): ("",) + RANKS,
    ("class_types", "required_certification"): ("",) + CERT_TYPES,
    ("plans", "kind"): ("pack", "membership"),
    ("memberships", "status"): ("active", "frozen", "expired",
                                "cancelled"),
    ("sessions", "kind"): ("class", "private", "seminar"),
    ("sessions", "discipline"): ("",) + DISCIPLINES,
    ("sessions", "min_rank"): ("",) + RANKS,
    ("sessions", "required_certification"): ("",) + CERT_TYPES,
    ("sessions", "status"): ("scheduled", "cancelled"),
    ("bookings", "status"): ("confirmed", "checked_in", "cancelled",
                             "no_show"),
    ("credit_ledger", "kind"): ("grant", "spend", "refund", "adjust",
                                "void"),
    ("waitlist", "status"): ("waiting", "promoted", "cancelled"),
    ("grading_exams", "discipline"): DISCIPLINES,
    ("grading_exams", "target_rank"): ("",) + RANKS,
    ("grading_exams", "status"): ("scheduled", "cancelled"),
    ("grading_entries", "status"): ("registered", "passed",
                                    "failed", "cancelled"),
    ("grading_entries", "result"): ("", "pass", "fail"),
    ("grading_entries", "from_rank"): ("",) + RANKS,
    ("grading_entries", "to_rank"): ("",) + RANKS,
    ("incidents", "severity"): ("minor", "moderate", "serious",
                                "emergency"),
    ("products", "category"): ("gi", "uniform", "gloves", "gear",
                               "weapon", "book", "other"),
    ("equipment", "status"): ("available", "on_loan", "maintenance",
                              "retired"),
    ("equipment_loans", "status"): ("on_loan", "returned"),
    ("invoices", "status"): ("open", "partial", "paid", "void",
                             "refunded"),
    ("payments", "method"): ("card", "cash", "transfer",
                             "direct_debit", "other", "refund"),
    ("sales", "status"): ("sold", "returned"),
}
_DATE_COLS = {
    ("students", "date_of_birth"), ("students", "medical_expires_on"),
    ("students", "waiver_signed_on"), ("students", "waiver_expires_on"),
    ("students", "joined_on"), ("students", "last_grading_on"),
    ("instructor_certs", "issued_on"),
    ("instructor_certs", "expires_on"),
    ("invoices", "issued_on"), ("invoices", "due_on"),
    ("payments", "paid_on"),
    ("memberships", "starts_on"), ("memberships", "expires_on"),
    ("memberships", "frozen_since"),
    ("equipment_loans", "loaned_on"), ("equipment_loans", "due_on"),
    ("equipment_loans", "returned_on"),
}
# Date columns that must be non-empty when present.
_REQUIRED_DATE_COLS = {
    ("memberships", "starts_on"), ("memberships", "expires_on"),
    ("equipment_loans", "loaned_on"),
}
_DATETIME_COLS = {
    ("sessions", "starts_at"), ("sessions", "ends_at"),
    ("grading_exams", "starts_at"), ("grading_exams", "ends_at"),
    ("incidents", "occurred_at"), ("bookings", "checked_in_at"),
}
_REQUIRED_DATETIME_COLS = {
    ("sessions", "starts_at"), ("sessions", "ends_at"),
    ("grading_exams", "starts_at"), ("incidents", "occurred_at"),
}
_MONEY_COLS = {
    ("instructors", "per_class_fee_cents"),
    ("class_types", "price_cents"), ("plans", "price_cents"),
    ("invoices", "subtotal_cents"), ("invoices", "tax_cents"),
    ("invoices", "total_cents"),
    ("invoice_lines", "unit_price_cents"),
    ("invoice_lines", "line_total_cents"),
    ("memberships", "price_cents"), ("sessions", "price_cents"),
    ("grading_exams", "fee_cents"), ("products", "price_cents"),
    ("equipment", "deposit_cents"),
    ("equipment_loans", "deposit_cents"),
    ("equipment_loans", "deposit_returned_cents"),
}
# Integer column ranges (min, max).
_INT_RANGES = {
    ("students", "protective_gear"): (0, 1),
    ("instructors", "revenue_share_bps"): (0, 10000),
    ("areas", "capacity"): (1, 10000),
    ("areas", "active"): (0, 1),
    ("class_types", "duration_minutes"): (5, 720),
    ("class_types", "buffer_minutes"): (0, 240),
    ("class_types", "credit_cost"): (0, 100),
    ("class_types", "min_age"): (0, 120),
    ("class_types", "max_age"): (0, 120),
    ("class_types", "is_sparring"): (0, 1),
    ("class_types", "is_weapons"): (0, 1),
    ("class_types", "is_throws"): (0, 1),
    ("class_types", "is_grappling"): (0, 1),
    ("class_types", "active"): (0, 1),
    ("plans", "credits"): (0, MAX_CREDITS),
    ("plans", "valid_days"): (1, 3650),
    ("plans", "freeze_allowance_days"): (0, 3650),
    ("plans", "active"): (0, 1),
    ("invoice_lines", "qty"): (1, MAX_QTY),
    ("memberships", "credits_total"): (0, MAX_CREDITS),
    ("memberships", "freeze_allowance_days"): (0, 3650),
    ("memberships", "frozen_days_used"): (0, 3650),
    ("sessions", "capacity"): (1, 10000),
    ("sessions", "credit_cost"): (0, 100),
    ("sessions", "min_age"): (0, 120),
    ("sessions", "max_age"): (0, 120),
    ("sessions", "is_sparring"): (0, 1),
    ("sessions", "is_weapons"): (0, 1),
    ("sessions", "is_throws"): (0, 1),
    ("sessions", "is_grappling"): (0, 1),
    ("bookings", "credits_used"): (0, MAX_CREDITS),
    ("credit_ledger", "delta"): (-MAX_CREDITS, MAX_CREDITS),
    ("grading_exams", "duration_minutes"): (15, 1440),
    ("grading_exams", "min_classes"): (0, 100000),
    ("grading_exams", "min_days_in_grade"): (0, 36500),
    ("grading_exams", "capacity"): (1, 10000),
    ("products", "stock"): (0, MAX_STOCK),
    ("products", "active"): (0, 1),
    ("sales", "qty"): (1, MAX_QTY),
}
_UNIQUE_COLS = {
    "areas": ("name",), "class_types": ("name",), "plans": ("name",),
    "products": ("sku",),
}
_SETTING_KEYS = {
    "business_name", "currency", "vat_bps", "cancellation_hours",
    "late_cancel_credit_forfeit", "no_show_fee_cents",
    "grading_min_classes", "grading_min_days_in_grade", "minor_age",
    "schema_version",
}


def _csv_safe(value):
    """Neutralize spreadsheet formula injection in exported cells."""
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r\n")
        if stripped[:1] in ("=", "+", "@", "|", "%") or (
                stripped[:1] == "-"
                and not re.match(r"^-\d", stripped)):
            return "'" + value
    return value


def export_table_csv(service, table):
    if table not in TABLES:
        raise ValidationError(f"unknown table: {table!r}")
    with service.store.read() as conn:
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM {table} ORDER BY 1, 2")]
        columns = [d[0] for d in conn.execute(
            f"SELECT * FROM {table} LIMIT 0").description]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _csv_safe(v) for k, v in row.items()})
    return buf.getvalue()


def _read_csv(text, required):
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty")
    text = text.lstrip("\ufeff")  # Excel writes a UTF-8 BOM
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError("CSV has no header row")
    reader.fieldnames = [f.strip().lstrip("\ufeff")
                         for f in reader.fieldnames]
    missing = [c for c in required if c not in reader.fieldnames]
    if missing:
        raise ValidationError(f"CSV missing columns: {missing}")
    return list(reader)


_TRUE_WORDS = ("1", "true", "yes", "y", "t")
_FALSE_WORDS = ("0", "false", "no", "n", "f", "")


def import_students_csv(service, text):
    """Import students; per-row errors collected, good rows kept.

    Rows duplicating an existing student (same name+email, or same
    name+date_of_birth) are reported as errors, not re-created, so
    importing the same file twice is safe.
    """
    rows = _read_csv(text, ("name",))
    created, errors = [], []
    seen = set()
    for existing in service.list_students():
        if existing["email"]:
            seen.add(("email", existing["name"].lower(),
                      existing["email"].lower()))
        if existing["date_of_birth"]:
            seen.add(("dob", existing["name"].lower(),
                      existing["date_of_birth"]))
    for i, row in enumerate(rows, start=2):
        kwargs = {k: (row.get(k) or "").strip()
                  for k in STUDENT_COLUMNS if k in row}
        gear = kwargs.pop("protective_gear", "")
        if gear.lower() in _TRUE_WORDS:
            kwargs["protective_gear"] = True
        elif gear.lower() in _FALSE_WORDS:
            kwargs["protective_gear"] = False
        else:
            errors.append({"line": i, "error":
                           f"protective_gear must be true/false, "
                           f"got {gear!r}"})
            continue
        name_key = kwargs.get("name", "").lower()
        dup_keys = []
        if kwargs.get("email"):
            dup_keys.append(("email", name_key,
                             kwargs["email"].lower()))
        if kwargs.get("date_of_birth"):
            dup_keys.append(("dob", name_key, kwargs["date_of_birth"]))
        if any(k in seen for k in dup_keys):
            errors.append({"line": i, "error":
                           "duplicate student (same name and "
                           "email/date_of_birth already exists)"})
            continue
        kwargs = {k: v for k, v in kwargs.items()
                  if v != "" or k == "name"}
        try:
            student = service.add_student(**kwargs)
        except DojoError as exc:
            errors.append({"line": i, "error": str(exc)})
        else:
            created.append(student)
            seen.update(dup_keys)
    return {"created": created, "errors": errors}


def import_products_csv(service, text):
    rows = _read_csv(text, ("sku", "name", "price_cents"))
    created, errors = [], []
    for i, row in enumerate(rows, start=2):
        try:
            price = int((row.get("price_cents") or "").strip())
            stock = int((row.get("stock") or "0").strip() or 0)
        except ValueError:
            errors.append({"line": i,
                           "error": "price_cents/stock must be integers"})
            continue
        try:
            created.append(service.add_product(
                (row.get("sku") or "").strip(),
                (row.get("name") or "").strip(), price, stock=stock,
                category=(row.get("category") or "gear").strip()
                or "gear"))
        except DojoError as exc:
            errors.append({"line": i, "error": str(exc)})
    return {"created": created, "errors": errors}


def backup_dict(service):
    data = {"schema_version": SCHEMA_VERSION, "tables": {}}
    with service.store.read() as conn:
        for table in TABLES:
            data["tables"][table] = [dict(r) for r in conn.execute(
                f"SELECT * FROM {table}")]
    return data


def write_backup(service, path):
    """Atomically write a JSON backup to *path*."""
    payload = json.dumps(backup_dict(service), indent=2,
                         sort_keys=True)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _validate_backup(service, data):
    """Validate a backup payload; return normalized tables dict.

    Raises ValidationError on any problem. Nothing is written.
    """
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            raise ValidationError("backup is not valid JSON") from None
    if not isinstance(data, dict) or "tables" not in data:
        raise ValidationError("backup must be an object with 'tables'")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) \
            or version not in (1, SCHEMA_VERSION):
        raise ValidationError(
            f"unsupported backup schema_version: {version!r} "
            f"(expected {SCHEMA_VERSION})")
    tables = data["tables"]
    if not isinstance(tables, dict):
        raise ValidationError("backup 'tables' must be an object")
    expected = set(TABLES) if version == SCHEMA_VERSION \
        else set(_V1_TABLES)
    if set(tables) != expected:
        missing = sorted(expected - set(tables))
        unknown = sorted(set(tables) - expected)
        raise ValidationError(
            f"backup table set mismatch (missing: {missing}, "
            f"unknown: {unknown})")
    with service.store.read() as conn:
        schema = {}
        for table in TABLES:
            schema[table] = {r[1]: (r[2], r[3], r[5]) for r in
                             conn.execute(
                                 f"PRAGMA table_info({table})")}
    normalized = {}
    for table in TABLES:
        rows = tables.get(table, [])
        if not isinstance(rows, list) or not all(
                isinstance(r, dict) for r in rows):
            raise ValidationError(f"table {table} must be a list of rows")
        columns = schema[table]
        out_rows = []
        seen_ids = set()
        seen_unique = {c: set() for c in _UNIQUE_COLS.get(table, ())}
        seen_pairs = set()
        for row in rows:
            row = dict(row)
            if version == 1:
                for col, default in _V2_COLUMNS.get(table, {}).items():
                    row.setdefault(col, default)
            if set(row) != set(columns):
                raise ValidationError(
                    f"table {table} row columns mismatch "
                    f"(missing: {sorted(set(columns) - set(row))}, "
                    f"unknown: {sorted(set(row) - set(columns))})")
            for col, value in row.items():
                col_type, notnull, pk = columns[col]
                if value is None:
                    if notnull or pk:
                        raise ValidationError(
                            f"{table}.{col} must not be null")
                    continue
                if col_type == "INTEGER":
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        raise ValidationError(
                            f"{table}.{col} must be an integer")
                    if abs(value) > 2 ** 62:
                        raise ValidationError(
                            f"{table}.{col} is out of range")
                elif not isinstance(value, str):
                    raise ValidationError(
                        f"{table}.{col} must be a string")
                key = (table, col)
                if key in _ENUMS and value not in _ENUMS[key]:
                    raise ValidationError(
                        f"{table}.{col} has unknown value {value!r}")
                if key in _DATE_COLS:
                    if value == "" and key not in _REQUIRED_DATE_COLS:
                        pass
                    else:
                        parse_date(value, f"{table}.{col}")
                if key in _DATETIME_COLS:
                    if value == "" and \
                            key not in _REQUIRED_DATETIME_COLS:
                        pass
                    else:
                        parse_datetime(value, f"{table}.{col}")
                if key in _MONEY_COLS and not (
                        0 <= value <= MAX_MONEY_CENTS):
                    raise ValidationError(
                        f"{table}.{col} must be between 0 and "
                        f"{MAX_MONEY_CENTS} cents")
                if key in _INT_RANGES:
                    lo, hi = _INT_RANGES[key]
                    if not (lo <= value <= hi):
                        raise ValidationError(
                            f"{table}.{col} must be between {lo} "
                            f"and {hi}")
            if "id" in columns:
                if row["id"] < 1:
                    raise ValidationError(f"{table}.id must be >= 1")
                if row["id"] in seen_ids:
                    raise ValidationError(
                        f"duplicate {table}.id {row['id']} in backup")
                seen_ids.add(row["id"])
            for col in _UNIQUE_COLS.get(table, ()):
                if row[col] in seen_unique[col]:
                    raise ValidationError(
                        f"duplicate {table}.{col} {row[col]!r} "
                        "in backup")
                seen_unique[col].add(row[col])
            if table == "instructor_disciplines":
                pair = (row["instructor_id"], row["discipline"])
                if pair in seen_pairs:
                    raise ValidationError(
                        "duplicate instructor_disciplines row")
                seen_pairs.add(pair)
            if table == "grading_entries":
                pair = (row["exam_id"], row["student_id"])
                if pair in seen_pairs:
                    raise ValidationError(
                        "duplicate grading entry for exam/student")
                seen_pairs.add(pair)
            if table == "bookings" and row["status"] in (
                    "confirmed", "checked_in"):
                pair = (row["session_id"], row["student_id"])
                if pair in seen_pairs:
                    raise ValidationError(
                        "duplicate active booking for session/student")
                seen_pairs.add(pair)
            out_rows.append(row)
        normalized[table] = out_rows
    _validate_backup_rows(normalized, version)
    return normalized


def _validate_backup_rows(tables, version):
    # Settings: known keys, all defaults present, sane values.
    settings = {}
    for row in tables["settings"]:
        if row["key"] in settings:
            raise ValidationError(
                f"duplicate settings key {row['key']!r}")
        settings[row["key"]] = row["value"]
    allowed = _SETTING_KEYS | ({"waitlist_promotion_hours"}
                               if version == 1 else set())
    unknown = set(settings) - allowed
    if unknown:
        raise ValidationError(
            f"unknown settings in backup: {sorted(unknown)}")
    missing = (_SETTING_KEYS - {"schema_version"}) - set(settings)
    if missing:
        raise ValidationError(
            f"settings missing from backup: {sorted(missing)}")
    for key in ("vat_bps", "cancellation_hours",
                "late_cancel_credit_forfeit", "no_show_fee_cents",
                "grading_min_classes", "grading_min_days_in_grade",
                "minor_age"):
        if not re.fullmatch(r"\d+", settings[key] or ""):
            raise ValidationError(f"setting {key} must be an integer")
    if int(settings["vat_bps"]) > 10000:
        raise ValidationError("setting vat_bps out of range")
    if int(settings["no_show_fee_cents"]) > MAX_MONEY_CENTS:
        raise ValidationError("setting no_show_fee_cents out of range")
    # Per-row cross-field checks.
    for row in tables["students"]:
        if not row["name"].strip():
            raise ValidationError("students.name must not be empty")
        validate_email(row["email"])
        validate_email(row["guardian_email"], "guardian_email")
        if row["waiver_signed_on"] and row["waiver_expires_on"] and \
                row["waiver_expires_on"] < row["waiver_signed_on"]:
            raise ValidationError(
                "waiver_expires_on is before waiver_signed_on")
        try:
            flags = json.loads(row["health_flags"] or "[]")
        except ValueError:
            raise ValidationError(
                "students.health_flags is not valid JSON") from None
        if not isinstance(flags, list) or not all(
                isinstance(f, str) for f in flags):
            raise ValidationError(
                "students.health_flags must be a list of strings")
    for row in tables["instructors"]:
        if not row["name"].strip():
            raise ValidationError("instructors.name must not be empty")
        validate_email(row["email"])
        try:
            availability = json.loads(row["availability"] or "{}")
        except ValueError:
            raise ValidationError(
                "instructors.availability is not valid JSON") from None
        validate_availability(availability)
    for row in tables["instructor_certs"]:
        if row["issued_on"] and row["expires_on"] and \
                row["expires_on"] < row["issued_on"]:
            raise ValidationError("cert expires_on before issued_on")
    for row in tables["class_types"]:
        if row["max_age"] and row["max_age"] < row["min_age"]:
            raise ValidationError("class_types max_age below min_age")
    for row in tables["plans"]:
        if row["kind"] == "pack" and row["credits"] < 1:
            raise ValidationError("pack plan needs at least 1 credit")
        if row["kind"] == "membership" and row["credits"] != 0:
            raise ValidationError(
                "membership plan must have credits=0")
    for row in tables["invoices"]:
        if row["subtotal_cents"] + row["tax_cents"] != \
                row["total_cents"]:
            raise ValidationError(
                "invoice subtotal + tax does not equal total")
    for row in tables["invoice_lines"]:
        if row["qty"] * row["unit_price_cents"] != \
                row["line_total_cents"]:
            raise ValidationError(
                "invoice line qty x unit price does not equal "
                "line total")
    for row in tables["payments"]:
        if row["amount_cents"] == 0 or \
                abs(row["amount_cents"]) > MAX_MONEY_CENTS:
            raise ValidationError(
                "payments.amount_cents out of range")
        if row["amount_cents"] < 0 and row["method"] != "refund":
            raise ValidationError(
                "negative payments must use method 'refund'")
    for row in tables["memberships"]:
        if row["expires_on"] < row["starts_on"]:
            raise ValidationError(
                "membership expires_on before starts_on")
        if row["status"] == "frozen" and not row["frozen_since"]:
            raise ValidationError(
                "frozen membership needs frozen_since")
    for row in tables["sessions"]:
        if parse_datetime(row["ends_at"]) <= \
                parse_datetime(row["starts_at"]):
            raise ValidationError("session ends_at not after starts_at")
        if row["max_age"] and row["max_age"] < row["min_age"]:
            raise ValidationError("session max_age below min_age")
    for row in tables["grading_exams"]:
        if not row["ends_at"]:
            row["ends_at"] = (parse_datetime(row["starts_at"])
                              + timedelta(
                                  minutes=row["duration_minutes"])
                              ).isoformat()
        if parse_datetime(row["ends_at"]) <= \
                parse_datetime(row["starts_at"]):
            raise ValidationError("exam ends_at not after starts_at")
    for row in tables["grading_entries"]:
        if row["from_rank"] and row["to_rank"] and \
                next_rank(row["from_rank"]) != row["to_rank"]:
            raise ValidationError(
                "grading entry to_rank is not the next rank")
        if row["certificate_no"] and not re.fullmatch(
                r"CERT-\d{4}-\d{4}", row["certificate_no"]):
            raise ValidationError("bad certificate_no format")
    for row in tables["credit_ledger"]:
        if row["delta"] == 0:
            raise ValidationError("credit_ledger delta must not be 0")
    for row in tables["equipment_loans"]:
        if row["due_on"] and row["due_on"] < row["loaned_on"]:
            raise ValidationError("loan due_on before loaned_on")
        if row["returned_on"] and \
                row["returned_on"] < row["loaned_on"]:
            raise ValidationError("loan returned_on before loaned_on")
        if row["deposit_returned_cents"] > row["deposit_cents"]:
            raise ValidationError(
                "deposit returned exceeds deposit held")


def restore_backup(service, data):
    """Replace all data from a backup dict (fully validated first).

    The database is only touched after every check passes, and the
    replacement runs in one transaction, so a bad backup leaves the
    existing data intact.
    """
    tables = _validate_backup(service, data)
    try:
        with service.store.transaction() as conn:
            columns = {}
            for table in TABLES:
                columns[table] = [d[0] for d in conn.execute(
                    f"SELECT * FROM {table} LIMIT 0").description]
            conn.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(_RESTORE_ORDER):
                conn.execute(f"DELETE FROM {table}")
            for table in _RESTORE_ORDER:
                for row in tables.get(table, []):
                    if table == "settings":
                        if row["key"] == "waitlist_promotion_hours":
                            continue  # removed in schema v2
                        if row["key"] == "schema_version":
                            row = {**row,
                                   "value": str(SCHEMA_VERSION)}
                    cols = columns[table]
                    placeholders = ", ".join("?" for _ in cols)
                    conn.execute(
                        f"INSERT INTO {table}({', '.join(cols)}) "
                        f"VALUES ({placeholders})",
                        tuple(row[c] for c in cols))
            # Ensure schema_version row exists even if backup lacked it.
            conn.execute(
                "INSERT INTO settings(key, value) VALUES "
                "('schema_version', ?) ON CONFLICT(key) DO UPDATE "
                "SET value = excluded.value", (str(SCHEMA_VERSION),))
            violations = conn.execute(
                "PRAGMA foreign_key_check").fetchall()
            if violations:
                raise ValidationError(
                    f"backup violates foreign keys: "
                    f"{len(violations)} rows")
    except sqlite3.Error as exc:
        raise ValidationError(
            f"backup could not be restored: {exc}") from None
    except OverflowError:
        raise ValidationError(
            "backup contains an out-of-range integer") from None
    return {"restored_tables": sorted(tables),
            "rows": sum(len(r) for r in tables.values())}


def _relative_date(today, spec, absolute_key, ago_key=None,
                   in_key=None):
    if spec.get(absolute_key):
        return spec[absolute_key]
    if ago_key and spec.get(ago_key) is not None:
        return (today - timedelta(days=spec[ago_key])).isoformat()
    if in_key and spec.get(in_key) is not None:
        return (today + timedelta(days=spec[in_key])).isoformat()
    return ""


def seed_demo(service, data):
    """Seed from examples/demo-data.json structure. Returns counts.

    Demo dates are relative to today (sessions in the next days,
    memberships currently valid) so the demo is never stale.
    Seeding is atomic and idempotent: a second run returns the
    existing counts with already_seeded=True and changes nothing.
    """
    if not isinstance(data, dict):
        raise ValidationError("demo data must be an object")
    today = service.today()
    demo_areas = [a["name"] for a in data.get("areas", [])]
    existing_areas = {a["name"] for a in service.list_areas()}
    if demo_areas and set(demo_areas) <= existing_areas:
        return {"areas": len(demo_areas),
                "instructors": len(data.get("instructors", [])),
                "class_types": len(data.get("class_types", [])),
                "plans": len(data.get("plans", [])),
                "students": len(data.get("students", [])),
                "sessions": len(data.get("sessions", [])),
                "products": len(data.get("products", [])),
                "equipment": len(data.get("equipment", [])),
                "already_seeded": True}
    counts = {"already_seeded": False}
    with service.store.transaction():
        for key, value in (data.get("settings") or {}).items():
            service.set_setting(key, value)
        areas = {}
        for a in data.get("areas", []):
            areas[a["name"]] = service.add_area(
                a["name"], a["surface"], a.get("capacity", 20))["id"]
        counts["areas"] = len(areas)
        instructors = {}
        for ins in data.get("instructors", []):
            created = service.add_instructor(
                ins["name"], ins["disciplines"],
                email=ins.get("email", ""),
                rank=ins.get("rank", "black-1dan"),
                availability=ins.get("availability"),
                per_class_fee_cents=ins.get("per_class_fee_cents", 0),
                revenue_share_bps=ins.get("revenue_share_bps", 0))
            instructors[ins["name"]] = created["id"]
            for cert in ins.get("certifications", []):
                service.add_certification(
                    created["id"], cert["name"],
                    cert_type=cert.get("cert_type", "other"),
                    issued_on=_relative_date(
                        today, cert, "issued_on",
                        ago_key="issued_days_ago"),
                    expires_on=_relative_date(
                        today, cert, "expires_on",
                        in_key="expires_in_days"))
        counts["instructors"] = len(instructors)
        class_types = {}
        for ct in data.get("class_types", []):
            created = service.add_class_type(
                ct["name"], ct["discipline"], ct["duration_minutes"],
                price_cents=ct.get("price_cents", 0),
                buffer_minutes=ct.get("buffer_minutes", 0),
                credit_cost=ct.get("credit_cost", 1),
                min_rank=ct.get("min_rank", ""),
                min_age=ct.get("min_age", 0),
                max_age=ct.get("max_age", 0),
                required_certification=ct.get(
                    "required_certification", ""),
                is_sparring=ct.get("is_sparring", False),
                is_weapons=ct.get("is_weapons", False),
                is_throws=ct.get("is_throws", False),
                is_grappling=ct.get("is_grappling", False))
            class_types[ct["name"]] = created["id"]
        counts["class_types"] = len(class_types)
        plans = {}
        for p in data.get("plans", []):
            plans[p["name"]] = service.add_plan(
                p["name"], kind=p.get("kind", "pack"),
                credits=p.get("credits", 0),
                price_cents=p.get("price_cents", 0),
                valid_days=p.get("valid_days", 365),
                freeze_allowance_days=p.get(
                    "freeze_allowance_days", 0))["id"]
        counts["plans"] = len(plans)
        students = {}
        for stu in data.get("students", []):
            created = service.add_student(
                stu["name"], email=stu.get("email", ""),
                phone=stu.get("phone", ""),
                date_of_birth=stu.get("date_of_birth", ""),
                discipline=stu.get("discipline", "karate"),
                rank=stu.get("rank", "white"),
                guardian_name=stu.get("guardian_name", ""),
                guardian_phone=stu.get("guardian_phone", ""),
                guardian_email=stu.get("guardian_email", ""),
                medical_expires_on=_relative_date(
                    today, stu, "medical_expires_on",
                    in_key="medical_expires_in_days"),
                waiver_signed_on=_relative_date(
                    today, stu, "waiver_signed_on",
                    ago_key="waiver_signed_days_ago"),
                waiver_expires_on=_relative_date(
                    today, stu, "waiver_expires_on",
                    in_key="waiver_expires_in_days"),
                health_flags=stu.get("health_flags"),
                protective_gear=stu.get("protective_gear", False),
                joined_on=_relative_date(
                    today, stu, "joined_on", ago_key="joined_days_ago"),
                last_grading_on=_relative_date(
                    today, stu, "last_grading_on",
                    ago_key="last_grading_days_ago"))
            students[stu["name"]] = created["id"]
            if stu.get("plan"):
                service.sell_membership(
                    created["id"], plans[stu["plan"]],
                    starts_on=_relative_date(
                        today, stu, "plan_starts_on",
                        ago_key="plan_started_days_ago"))
        counts["students"] = len(students)
        sessions = 0
        for sess in data.get("sessions", []):
            if sess.get("starts_at"):
                starts_at = sess["starts_at"]
            else:
                day = today + timedelta(
                    days=sess.get("starts_in_days", 1))
                hh, mm = (sess.get("start_time", "18:00")
                          .split(":"))
                starts_at = datetime.combine(
                    day, time(int(hh), int(mm))).isoformat()
            service.create_session(
                class_types[sess["class_type"]],
                instructors[sess["instructor"]], areas[sess["area"]],
                starts_at, capacity=sess.get("capacity"))
            sessions += 1
        counts["sessions"] = sessions
        products = 0
        for prod in data.get("products", []):
            service.add_product(prod["sku"], prod["name"],
                                prod["price_cents"],
                                stock=prod.get("stock", 0),
                                category=prod.get("category", "gear"))
            products += 1
        counts["products"] = products
        equipment = 0
        for equip in data.get("equipment", []):
            service.add_equipment(equip["name"],
                                  equip.get("category", "gear"),
                                  equip.get("deposit_cents", 0))
            equipment += 1
        counts["equipment"] = equipment
    return counts
