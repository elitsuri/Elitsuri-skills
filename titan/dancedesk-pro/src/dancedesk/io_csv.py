"""CSV import/export and JSON backup/restore for DanceDesk Pro.

Imports are all-or-nothing: every row is validated first and errors
are reported with their physical CSV row number (header is row 1,
blank rows count); if any row fails, nothing is imported. Exported
cells are neutralized against spreadsheet formula injection. Backups
are a versioned JSON snapshot of every table; restore validates
shape, value domains (enums, non-negative money, settings, credit
balances) and foreign keys before the live data is replaced, inside
one transaction.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3

from .domain import (
    ATTENDANCE_STATUSES, BOOKING_STATUSES, ENROLLMENT_STATUSES,
    FLOOR_TYPES, INVOICE_KINDS, INVOICE_STATUSES, LEVELS, LOAN_STATUSES,
    MAKEUP_STATUSES, PAYMENT_KINDS, PAYMENT_METHODS, PLAN_KINDS,
    SESSION_KINDS, SESSION_STATUSES, SETTINGS_KEYS, STUDENT_STATUSES,
    STYLES, TICKET_STATUSES, WAITLIST_STATUSES, parse_date,
    parse_datetime, validate_setting,
)
from .errors import DanceError, ValidationError
from .services import DanceService
from .store import SCHEMA_VERSION, TABLES

EXPORTS = {
    "students": ["id", "name", "email", "phone", "birthdate", "level",
                 "status", "styles", "guardian_name", "guardian_email",
                 "guardian_phone", "waiver_signed", "waiver_expires"],
    "instructors": ["id", "name", "email", "phone",
                    "hourly_rate_cents", "styles", "active"],
    "studios": ["id", "name", "capacity", "floor_type", "has_mirrors",
                "has_barre", "features", "active"],
    "plans": ["id", "name", "kind", "price_cents", "credits_included",
              "validity_days", "style_restriction",
              "level_restriction", "active"],
    "products": ["id", "sku", "name", "category", "price_cents",
                 "stock_qty", "low_stock_qty", "active"],
    "costumes": ["id", "name", "size", "color", "quantity",
                 "deposit_cents", "rental_cents", "condition",
                 "available_qty"],
    "enrollments": ["id", "student_id", "plan_id", "status",
                    "starts_on", "expires_on", "credits_total",
                    "credits_used", "credits_remaining"],
    "invoices": ["id", "student_id", "kind", "description",
                 "amount_cents", "paid_cents", "balance_cents",
                 "status", "issued_on", "due_on"],
    "sessions": ["id", "starts_at", "ends_at", "style", "title",
                 "instructor_id", "studio_id", "capacity",
                 "booked_count", "status"],
    "bookings": ["id", "session_id", "student_id", "credit_source",
                 "status", "attendance", "settlement"],
}

IMPORTABLE = ("students", "instructors", "studios", "plans",
              "products", "costumes")


def _csv_cell(value):
    """Neutralize spreadsheet formula injection: a text cell that a
    spreadsheet would evaluate as a formula is prefixed with a
    single quote so it displays as text."""
    if isinstance(value, str) and value.lstrip()[:1] in (
            "=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _csv_text(rows, fields):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields,
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: _csv_cell(row.get(field, ""))
                         for field in fields})
    return buffer.getvalue()


class CsvIO:
    def __init__(self, service):
        self.service = (service if isinstance(service, DanceService)
                        else DanceService(service))

    def export_csv(self, entity):
        if entity not in EXPORTS:
            raise ValidationError(
                f"Unknown export {entity!r}; choose from: "
                f"{', '.join(sorted(EXPORTS))}.")
        svc = self.service
        if entity == "students":
            rows = [{**r, "styles": ";".join(r["styles"])}
                    for r in svc.list_students()]
        elif entity == "instructors":
            rows = [{**r, "styles": ";".join(r["styles"])}
                    for r in svc.list_instructors()]
        elif entity == "studios":
            rows = svc.list_studios()
        elif entity == "plans":
            rows = svc.list_plans()
        elif entity == "products":
            rows = svc.list_products()
        elif entity == "costumes":
            rows = svc.list_costumes()
        elif entity == "enrollments":
            rows = svc.list_enrollments()
        elif entity == "invoices":
            rows = svc.list_invoices()
        elif entity == "sessions":
            rows = svc.list_sessions()
        else:
            rows = svc.list_bookings()
        return _csv_text(rows, EXPORTS[entity])

    # ---------------------------------------------------------------- import
    def import_csv(self, entity, text):
        if entity not in IMPORTABLE:
            raise ValidationError(
                f"Cannot import {entity!r}; importable: "
                f"{', '.join(IMPORTABLE)}.")
        if not isinstance(text, str) or not text.strip():
            raise ValidationError("CSV text is empty.")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValidationError("CSV has no header row.")
        errors = []
        parsed = []  # (physical_row_number, kwargs)
        for raw in reader:
            # line_num is the physical line just read, so blank
            # rows still count toward reported row numbers.
            row_number = reader.line_num
            row = {(k or "").strip(): (v.strip() if isinstance(v, str)
                                       else v)
                   for k, v in raw.items() if k}
            if not any(row.values()):
                continue
            try:
                parsed.append((row_number,
                               self._parse_row(entity, row)))
            except (DanceError, ValueError, KeyError) as exc:
                errors.append({"row": row_number, "error": str(exc)})
        if errors:
            return {"entity": entity, "imported": 0, "errors": errors}
        # Dry-run the whole import against a throwaway copy of the
        # database so every business rule (duplicates, guardians,
        # plan shapes) is checked before anything is written: the
        # import is all-or-nothing.
        probe = DanceService(":memory:")
        try:
            restore_json(probe, backup_json(self.service))
            probe_io = CsvIO(probe)
            for row_number, kwargs in parsed:
                try:
                    probe_io._apply_row(entity, kwargs)
                except DanceError as exc:
                    return {"entity": entity, "imported": 0,
                            "errors": [{"row": row_number,
                                        "error": str(exc)}]}
        finally:
            probe.close()
        created = [self._apply_row(entity, kwargs)
                   for _, kwargs in parsed]
        return {"entity": entity, "imported": len(created),
                "errors": [], "created_ids": [c["id"] for c in created]}

    @staticmethod
    def _int(row, field, default=0):
        value = row.get(field, "")
        if value in ("", None):
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ValidationError(
                f"{field} must be an integer, got {value!r}.") from None

    @staticmethod
    def _bool(row, field, default=False):
        value = str(row.get(field, "")).strip().lower()
        if value == "":
            return default
        if value in ("1", "true", "yes"):
            return True
        if value in ("0", "false", "no"):
            return False
        raise ValidationError(f"{field} must be true or false.")

    def _parse_row(self, entity, row):
        if entity == "students":
            if row.get("birthdate"):
                parse_date(row["birthdate"], "birthdate")
            return {
                "name": row.get("name", ""), "email": row.get("email", ""),
                "phone": row.get("phone", ""),
                "birthdate": row.get("birthdate", ""),
                "level": row.get("level") or "beginner",
                "styles": row.get("styles", ""),
                "status": row.get("status") or "active",
                "guardian_name": row.get("guardian_name", ""),
                "guardian_email": row.get("guardian_email", ""),
                "guardian_phone": row.get("guardian_phone", ""),
                "waiver_signed": self._bool(row, "waiver_signed"),
                "waiver_expires": row.get("waiver_expires", ""),
            }
        if entity == "instructors":
            return {
                "name": row.get("name", ""),
                "styles": row.get("styles", ""),
                "email": row.get("email", ""),
                "phone": row.get("phone", ""),
                "hourly_rate_cents": self._int(row,
                                               "hourly_rate_cents"),
                "active": self._bool(row, "active", True),
            }
        if entity == "studios":
            return {
                "name": row.get("name", ""),
                "capacity": self._int(row, "capacity"),
                "floor_type": row.get("floor_type") or "marley",
                "has_mirrors": self._bool(row, "has_mirrors"),
                "has_barre": self._bool(row, "has_barre"),
                "features": row.get("features", ""),
                "active": self._bool(row, "active", True),
            }
        if entity == "plans":
            return {
                "name": row.get("name", ""), "kind": row.get("kind", ""),
                "price_cents": self._int(row, "price_cents"),
                "credits_included": self._int(row, "credits_included"),
                "validity_days": self._int(row, "validity_days", 30),
                "style_restriction": row.get("style_restriction", ""),
                "level_restriction": row.get("level_restriction", ""),
                "active": self._bool(row, "active", True),
            }
        if entity == "products":
            return {
                "sku": row.get("sku", ""), "name": row.get("name", ""),
                "price_cents": self._int(row, "price_cents"),
                "stock_qty": self._int(row, "stock_qty"),
                "low_stock_qty": self._int(row, "low_stock_qty"),
                "category": row.get("category") or "dancewear",
            }
        return {  # costumes
            "name": row.get("name", ""), "size": row.get("size", ""),
            "color": row.get("color", ""),
            "quantity": self._int(row, "quantity", 1),
            "deposit_cents": self._int(row, "deposit_cents"),
            "rental_cents": self._int(row, "rental_cents"),
            "condition": row.get("condition") or "good",
        }

    def _apply_row(self, entity, kwargs):
        svc = self.service
        if entity == "students":
            return svc.add_student(**kwargs)
        if entity == "instructors":
            return svc.add_instructor(**kwargs)
        if entity == "studios":
            return svc.add_studio(**kwargs)
        if entity == "plans":
            return svc.add_plan(**kwargs)
        if entity == "products":
            return svc.add_product(**kwargs)
        return svc.add_costume(**kwargs)


# --------------------------------------------------------------- backup
def backup_json(service):
    store = service.store
    payload = {
        "format": "dancedesk-pro-backup",
        "schema_version": SCHEMA_VERSION,
        "tables": {table: store.table_rows(table) for table in TABLES},
    }
    return json.dumps(payload, indent=2, sort_keys=True)


# Value-domain rules for restored rows: a hand-edited backup must not
# be able to smuggle in negative money, bogus enums or settings that
# silently disable safety checks.
_ENUM_FIELDS = {
    ("students", "level"): LEVELS,
    ("students", "status"): STUDENT_STATUSES,
    ("studios", "floor_type"): FLOOR_TYPES,
    ("plans", "kind"): PLAN_KINDS,
    ("enrollments", "status"): ENROLLMENT_STATUSES,
    ("invoices", "kind"): INVOICE_KINDS,
    ("invoices", "status"): INVOICE_STATUSES,
    ("payments", "kind"): PAYMENT_KINDS,
    ("payments", "method"): PAYMENT_METHODS,
    ("class_sessions", "kind"): SESSION_KINDS,
    ("class_sessions", "status"): SESSION_STATUSES,
    ("class_sessions", "style"): STYLES,
    ("timetable_slots", "style"): STYLES,
    ("makeup_credits", "status"): MAKEUP_STATUSES,
    ("bookings", "status"): BOOKING_STATUSES,
    ("bookings", "attendance"): ATTENDANCE_STATUSES,
    ("bookings", "credit_source"): ("enrollment", "makeup",
                                    "unlimited"),
    ("waitlist", "status"): WAITLIST_STATUSES,
    ("costume_loans", "status"): LOAN_STATUSES,
    ("ticket_sales", "status"): TICKET_STATUSES,
    ("student_styles", "style"): STYLES,
    ("instructor_styles", "style"): STYLES,
}
# Integer columns that must never be negative (money, quantities,
# capacities, credit balances). credit_adjustments.delta and
# sale/ticket quantities are handled separately below.
_NONNEGATIVE_FIELDS = {
    "hourly_rate_cents", "capacity", "price_cents",
    "credits_included", "validity_days", "credits_total",
    "credits_used", "amount_cents", "duration_minutes",
    "ticket_price_cents", "ticket_capacity", "quantity",
    "deposit_cents", "rental_cents", "deposit_refunded_cents",
    "stock_qty", "low_stock_qty", "unit_price_cents", "total_cents",
    "age_min", "age_max", "weekday",
}
_POSITIVE_FIELDS = {("payments", "amount_cents"),
                    ("sale_items", "quantity"),
                    ("ticket_sales", "quantity"),
                    ("costume_loans", "quantity"),
                    ("costume_items", "quantity")}
_DATE_FIELDS = {"birthdate", "waiver_expires", "starts_on",
                "expires_on", "issued_on", "due_on", "paid_on",
                "effective_from", "effective_to", "issued_on",
                "loaned_on", "returned_on", "sold_on"}
_DATETIME_FIELDS = {"starts_at", "ends_at", "booked_at",
                    "cancelled_at", "expires_at"}


def _validate_backup_rows(tables, columns, col_types=None):
    """Validate every restored row against the domain rules before
    any live data is touched. Raises ValidationError."""
    total_rows = 0
    for table in TABLES:
        rows = tables[table]
        total_rows += len(rows)
        for row in rows:
            if set(row) != set(columns[table]):
                raise ValidationError(
                    f"Backup table {table} has a row with missing or "
                    "unknown columns; restore aborted.")
            for column, value in row.items():
                where = f"Backup {table}.{column}"
                if value is None:
                    if column not in ("age_min", "age_max", "slot_id",
                                      "enrollment_id", "makeup_id",
                                      "student_id", "invoice_id",
                                      "fee_invoice_id",
                                      "rental_invoice_id",
                                      "promoted_booking_id",
                                      "source_booking_id",
                                      "used_booking_id"):
                        raise ValidationError(
                            f"{where} must not be null.")
                    continue
                if isinstance(value, bool) or not isinstance(
                        value, (int, str)):
                    raise ValidationError(
                        f"{where} has an invalid value type.")
                declared = (col_types or {}).get(table, {}).get(column)
                if declared == "INTEGER" and not isinstance(value, int):
                    raise ValidationError(
                        f"{where} must be an integer.")
                if declared == "TEXT" and not isinstance(value, str):
                    raise ValidationError(f"{where} must be text.")
                choices = _ENUM_FIELDS.get((table, column))
                if choices is not None and value not in choices:
                    # level/style restrictions may be empty.
                    if not (value == "" and column in (
                            "level", "style_restriction",
                            "level_restriction")):
                        raise ValidationError(
                            f"{where} has invalid value {value!r}.")
                if column in ("style_restriction",) and value and \
                        value not in STYLES:
                    raise ValidationError(
                        f"{where} has invalid value {value!r}.")
                if column in ("level_restriction", "level") and \
                        value and value not in LEVELS:
                    raise ValidationError(
                        f"{where} has invalid value {value!r}.")
                if column in _NONNEGATIVE_FIELDS or \
                        (table, column) in _POSITIVE_FIELDS:
                    if not isinstance(value, int):
                        raise ValidationError(
                            f"{where} must be an integer.")
                    if value < 0:
                        raise ValidationError(
                            f"{where} must not be negative.")
                    if (table, column) in _POSITIVE_FIELDS and \
                            value == 0:
                        raise ValidationError(
                            f"{where} must be positive.")
                if column in _DATE_FIELDS and value:
                    parse_date(value, f"{table}.{column}")
                if column in _DATETIME_FIELDS and value:
                    parse_datetime(value, f"{table}.{column}")
            if table == "enrollments" and \
                    row["credits_used"] > row["credits_total"]:
                raise ValidationError(
                    "Backup enrollment has credits_used greater than "
                    "credits_total.")
            if table == "timetable_slots" and \
                    not 0 <= row["weekday"] <= 6:
                raise ValidationError(
                    "Backup timetable slot weekday is out of range.")
    if total_rows == 0:
        raise ValidationError(
            "Backup is empty; refusing to wipe live data with it.")
    # Settings get the full settings validation, so a tampered
    # waiver_required / free_cancel_hours cannot slip through.
    settings = {}
    for row in tables["settings"]:
        if row["key"] not in SETTINGS_KEYS:
            raise ValidationError(
                f"Backup has unknown setting {row['key']!r}.")
        key, value = validate_setting(row["key"], row["value"])
        settings[key] = value
    if not settings:
        raise ValidationError(
            "Backup has no settings; refusing to restore it.")
    from .domain import DEFAULT_SETTINGS, parse_time
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    if parse_time(merged["open_time"]) >= parse_time(
            merged["close_time"]):
        raise ValidationError(
            "Backup settings have open_time at or after close_time.")


def restore_json(service, text):
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError("Backup is not valid JSON.") from None
    if not isinstance(payload, dict) or \
            payload.get("format") != "dancedesk-pro-backup":
        raise ValidationError("Not a DanceDesk Pro backup file.")
    version = payload.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or \
            version != SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported backup schema version {version!r}.")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("Backup has no tables object.")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(
            f"Backup contains unknown tables: "
            f"{', '.join(sorted(unknown))}.")
    missing = set(TABLES) - set(tables)
    if missing:
        raise ValidationError(
            "Backup is missing tables (truncated backup?): "
            f"{', '.join(sorted(missing))}.")
    store = service.store
    columns = {}
    col_types = {}
    for table in TABLES:
        info = store.all(f"PRAGMA table_info({table})")
        columns[table] = [row["name"] for row in info]
        col_types[table] = {row["name"]: row["type"] for row in info}
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"Backup table {table} is not a list.")
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(
                    f"Backup table {table} has a non-object row.")
            extra = set(row) - set(columns[table])
            if extra:
                raise ValidationError(
                    f"Backup table {table} has unknown columns: "
                    f"{', '.join(sorted(extra))}.")
    _validate_backup_rows(tables, columns, col_types)
    counts = {}
    try:
        with store.write() as conn:
            conn.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(TABLES):
                conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                rows = tables[table]
                counts[table] = len(rows)
                for row in rows:
                    cols = columns[table]
                    placeholders = ", ".join("?" for _ in cols)
                    conn.execute(
                        f"INSERT INTO {table}({', '.join(cols)}) "
                        f"VALUES ({placeholders})",
                        [row[c] for c in cols])
            violations = [dict(r) for r in conn.execute(
                "PRAGMA foreign_key_check")]
            if violations:
                raise ValidationError(
                    "Backup fails foreign-key checks; restore "
                    "aborted, live data unchanged.")
    except sqlite3.Error as exc:
        raise ValidationError(
            f"Backup could not be restored ({exc}); live data "
            "unchanged.") from None
    return {"restored": counts}
