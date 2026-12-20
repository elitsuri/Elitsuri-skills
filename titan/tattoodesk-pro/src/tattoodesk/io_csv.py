"""CSV export/import and atomic JSON backup/restore.

Backup is written to a temp file in the same directory and renamed,
so a crash never leaves a half-written backup. Restore validates the
whole payload before touching data and applies it in one
transaction: every table must be present, every row must carry all
columns with correctly typed, in-range values (statuses, dates,
money, stock), settings must be the full known key set with valid
values, and foreign keys must resolve. A partial or garbage payload
is rejected with ValidationError and existing data is untouched —
in particular a restore can never silently wipe policy settings
such as the minimum age. CSV export neutralizes spreadsheet formula
injection in text cells.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import tempfile

from .domain import (ARTIST_ROLES, DEFAULT_SETTINGS, JEWELRY_MATERIALS,
                     MEDICAL_FLAGS, PAYMENT_METHODS, PIERCING_TYPES,
                     PRODUCT_CATEGORIES, SERVICE_KINDS,
                     SETTING_INT_RANGES, SETTING_TEXT_KEYS, STATION_TYPES,
                     TATTOO_STYLES, parse_date, parse_datetime,
                     validate_availability, validate_email)
from .errors import TattooError, ValidationError
from .store import TABLES

# FK map: table -> {column: referenced table}
_FOREIGN_KEYS = {
    "services": {"jewelry_product_id": "products"},
    "series": {"client_id": "clients", "artist_id": "artists",
               "service_id": "services"},
    "appointments": {"client_id": "clients", "artist_id": "artists",
                     "station_id": "stations", "service_id": "services",
                     "series_id": "series"},
    "patch_tests": {"client_id": "clients"},
    "sterilization_logs": {"station_id": "stations"},
    "session_records": {"appointment_id": "appointments",
                        "jewelry_product_id": "products"},
    "followups": {"client_id": "clients", "appointment_id": "appointments"},
    "incidents": {"client_id": "clients", "appointment_id": "appointments"},
    "stock_movements": {"product_id": "products"},
    "quotes": {"client_id": "clients", "artist_id": "artists",
               "service_id": "services"},
    "invoices": {"client_id": "clients", "appointment_id": "appointments"},
    "invoice_lines": {"invoice_id": "invoices", "product_id": "products",
                      "artist_id": "artists"},
    "payments": {"invoice_id": "invoices", "client_id": "clients",
                 "gift_card_id": "gift_cards",
                 "refund_of_payment_id": "payments"},
    "deposit_ledger": {"appointment_id": "appointments",
                       "client_id": "clients"},
}
# Insert order respects FKs (products before services, gift_cards
# before payments).
_RESTORE_ORDER = (
    "settings", "clients", "artists", "stations", "products", "services",
    "series", "appointments", "patch_tests", "sterilization_logs",
    "session_records", "followups", "incidents", "stock_movements",
    "quotes", "gift_cards", "invoices", "invoice_lines", "payments",
    "deposit_ledger")

_MONEY = (0, 100_000_000_00)
_BOOL = (0, 1)
_ID = (1, 10**12)
# table -> {column: (min, max)} for integer columns. Nullable integer
# columns are listed in _NULLABLE; everything else must be present
# and non-null.
_INT_RULES = {
    "clients": {"id_verified": _BOOL, "guardian_consent": _BOOL,
                "active": _BOOL},
    "artists": {"hourly_rate_cents": _MONEY, "commission_bps": (0, 10000),
                "active": _BOOL},
    "stations": {"sterilization_required": _BOOL, "active": _BOOL},
    "services": {"duration_minutes": (5, 12 * 60), "price_cents": _MONEY,
                 "hourly_rate_cents": _MONEY, "min_charge_cents": _MONEY,
                 "deposit_percent": (0, 100), "deposit_required": _BOOL,
                 "requires_design": _BOOL, "requires_consent": _BOOL,
                 "jewelry_product_id": _ID, "active": _BOOL},
    "series": {"client_id": _ID, "artist_id": _ID, "service_id": _ID,
               "total_sessions": (1, 100), "progress_percent": (0, 100)},
    "appointments": {"client_id": _ID, "artist_id": _ID,
                     "station_id": _ID, "service_id": _ID,
                     "series_id": _ID,
                     "deposit_required_cents": _MONEY,
                     "deposit_paid_cents": _MONEY,
                     "forfeited_cents": _MONEY,
                     "session_number": (1, 1000),
                     "progress_percent": (0, 100)},
    "patch_tests": {"client_id": _ID},
    "sterilization_logs": {"station_id": _ID},
    "session_records": {"appointment_id": _ID,
                        "jewelry_product_id": _ID,
                        "aftercare_issued": _BOOL},
    "followups": {"client_id": _ID, "appointment_id": _ID},
    "incidents": {"client_id": _ID, "appointment_id": _ID,
                  "resolved": _BOOL},
    "products": {"sterilized": _BOOL, "price_cents": _MONEY,
                 "cost_cents": _MONEY, "stock_qty": (0, 10**7),
                 "low_stock_threshold": (0, 10**7), "active": _BOOL},
    "stock_movements": {"product_id": _ID, "delta": (-10**7, 10**7)},
    "quotes": {"client_id": _ID, "artist_id": _ID, "service_id": _ID,
               "size_cm2": (0, 100000),
               "estimated_minutes": (0, 100 * 60),
               "hourly_rate_cents": _MONEY, "low_cents": _MONEY,
               "high_cents": _MONEY},
    "invoices": {"client_id": _ID, "appointment_id": _ID,
                 "subtotal_cents": _MONEY, "vat_bps": (0, 10000),
                 "vat_cents": _MONEY, "total_cents": _MONEY,
                 "deposit_applied_cents": _MONEY},
    "invoice_lines": {"invoice_id": _ID, "qty": (1, 10000),
                      "unit_price_cents": _MONEY,
                      "line_total_cents": _MONEY,
                      "product_id": _ID, "artist_id": _ID},
    "payments": {"invoice_id": _ID, "client_id": _ID,
                 "gift_card_id": _ID,
                 "amount_cents": (-100_000_000_00, 100_000_000_00),
                 "refund_of_payment_id": _ID},
    "gift_cards": {"initial_cents": (1, 100_000_000_00),
                   "balance_cents": _MONEY},
    "deposit_ledger": {"appointment_id": _ID, "client_id": _ID,
                       "amount_cents": (-100_000_000_00, 100_000_000_00)},
}
_NULLABLE = {
    "services": {"deposit_percent", "jewelry_product_id"},
    "series": {"service_id"},
    "appointments": {"station_id", "series_id"},
    "session_records": {"jewelry_product_id"},
    "followups": {"appointment_id"},
    "incidents": {"appointment_id"},
    "quotes": {"artist_id", "service_id"},
    "invoices": {"appointment_id"},
    "invoice_lines": {"product_id", "artist_id"},
    "payments": {"invoice_id", "client_id", "gift_card_id",
                 "refund_of_payment_id"},
}
# table -> {column: (choices, empty_allowed)}
_ENUM_RULES = {
    "artists": {"role": (ARTIST_ROLES, False)},
    "stations": {"station_type": (STATION_TYPES, False)},
    "services": {"kind": (SERVICE_KINDS, False),
                 "style": (TATTOO_STYLES, True),
                 "piercing_type": (PIERCING_TYPES, True)},
    "series": {"status": (("active", "completed", "cancelled"), False)},
    "appointments": {
        "status": (("scheduled", "completed", "cancelled", "no_show"),
                   False),
        "design_status": (("not_required", "sketch", "revision",
                           "approved"), False)},
    "patch_tests": {"result": (("pending", "negative", "positive"), False)},
    "sterilization_logs": {
        "method": (("autoclave", "spore_test", "chemical"), False),
        "result": (("pass", "fail"), False)},
    "followups": {"status": (("pending", "done"), False)},
    "incidents": {"severity": (("minor", "moderate", "severe"), False)},
    "products": {"category": (PRODUCT_CATEGORIES, False),
                 "material": (JEWELRY_MATERIALS, True)},
    "quotes": {"status": (("open", "accepted", "declined", "expired"),
                          False)},
    "invoices": {"status": (("issued", "paid", "void"), False)},
    "payments": {"method": (PAYMENT_METHODS, False),
                 "kind": (("payment", "deposit", "refund"), False)},
    "gift_cards": {"status": (("active", "redeemed"), False)},
    "deposit_ledger": {"kind": (("paid", "applied", "forfeited",
                                 "refunded", "restored"), False)},
}
# Date columns: required ones must be a valid YYYY-MM-DD; the rest may
# be empty but must parse when present.
_DATE_REQUIRED = {
    "patch_tests": {"tested_on"},
    "sterilization_logs": {"performed_on"},
    "followups": {"due_on"},
    "incidents": {"occurred_on"},
    "invoices": {"issued_on"},
    "payments": {"paid_on"},
}
_DATE_OPTIONAL = {
    "clients": {"date_of_birth", "consent_signed_on", "consent_expires_on"},
    "artists": {"license_expires_on", "bloodborne_expires_on",
                "first_aid_expires_on"},
    "patch_tests": {"expires_on"},
    "sterilization_logs": {"next_due_on"},
    "invoices": {"due_on"},
    "gift_cards": {"expires_on"},
}
_DATETIME_REQUIRED = {"appointments": {"starts_at", "ends_at"}}
_DATETIME_OPTIONAL = {"appointments": {"cancelled_at"},
                      "session_records": {"completed_at"}}
# Text columns that must be non-empty.
_TEXT_REQUIRED = {
    "clients": {"name"}, "artists": {"name"}, "stations": {"name"},
    "services": {"name"}, "series": {"title"},
    "patch_tests": {"substance"}, "incidents": {"description"},
    "products": {"sku", "name"}, "invoice_lines": {"description"},
    "gift_cards": {"code"},
}
# Columns holding a comma list drawn from a fixed vocabulary.
_CSV_CHOICE_RULES = {
    "clients": {"medical_flags": MEDICAL_FLAGS},
    "artists": {"specialties": TATTOO_STYLES,
                "piercing_types": PIERCING_TYPES},
}
# Unique text columns (mirrors schema UNIQUE constraints).
_UNIQUE_COLUMNS = {"stations": ("name",), "services": ("name",),
                   "products": ("sku",), "gift_cards": ("code",),
                   "session_records": ("appointment_id",)}
# Settings added after the first release: an older backup may lack
# them and gets the safe default instead of being rejected.
_SETTINGS_OPTIONAL = {"guardian_min_age", "demo_seeded"}


def _csv_safe(value):
    """Neutralize spreadsheet formula injection in exported text."""
    if isinstance(value, str) and value:
        stripped = value.lstrip(" \t")
        if stripped[:1] in ("=", "+", "-", "@", "\t", "\r", "|", "%"):
            return "'" + value
    return value


def export_csv(service, table):
    if table not in TABLES:
        raise ValidationError(f"unknown table: {table}")
    columns = service.store.columns(table)
    rows = service.store.all(table)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: ("" if row.get(c) is None
                             else _csv_safe(row.get(c)))
                         for c in columns})
    return buffer.getvalue()


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "y")


def import_clients_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or "name" not in reader.fieldnames:
        raise ValidationError("clients CSV needs a header with at least 'name'")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            service.add_client(
                row.get("name", ""), email=row.get("email", ""),
                phone=row.get("phone", ""),
                date_of_birth=row.get("date_of_birth", ""),
                allergies=row.get("allergies", ""),
                medical_flags=row.get("medical_flags", ""),
                id_verified=_truthy(row.get("id_verified", "")),
                guardian_name=row.get("guardian_name", ""),
                guardian_consent=_truthy(row.get("guardian_consent", "")),
                consent_signed_on=row.get("consent_signed_on", ""),
                notes=row.get("notes", ""))
            imported += 1
        except TattooError as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def import_products_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or not {"sku", "name"} <= set(reader.fieldnames):
        raise ValidationError("products CSV needs 'sku' and 'name' columns")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            def cents(field):
                raw = (row.get(field) or "").strip()
                return int(raw) if raw else 0
            service.add_product(
                row.get("sku", ""), row.get("name", ""),
                category=(row.get("category") or "other").strip(),
                price_cents=cents("price_cents"),
                cost_cents=cents("cost_cents"),
                stock_qty=cents("stock_qty"),
                low_stock_threshold=cents("low_stock_threshold"),
                material=(row.get("material") or "").strip(),
                gauge=row.get("gauge", ""),
                sterilized=_truthy(row.get("sterilized", "")))
            imported += 1
        except (TattooError, ValueError) as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def backup_data(service):
    return {"app": "tattoodesk-pro", "version": 1,
            "tables": {table: service.store.all(table) for table in TABLES}}


def write_backup(service, path):
    data = json.dumps(backup_data(service), indent=1, ensure_ascii=False)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return {"path": path, "bytes": len(data.encode("utf-8")),
            "rows": sum(len(v) for v in backup_data(service)["tables"].values())}


def _validate_settings(rows):
    seen = {}
    for row in rows:
        if set(row) != {"key", "value"}:
            raise ValidationError("settings rows must have key and value")
        key, value = row["key"], row["value"]
        if key not in DEFAULT_SETTINGS:
            raise ValidationError(f"unknown setting in backup: {key}")
        if key in seen:
            raise ValidationError(f"duplicate setting in backup: {key}")
        if not isinstance(value, str):
            raise ValidationError(f"setting {key} must be text")
        if key in SETTING_INT_RANGES:
            try:
                number = int(value)
            except ValueError:
                raise ValidationError(
                    f"setting {key} is not an integer") from None
            lo, hi = SETTING_INT_RANGES[key]
            if not lo <= number <= hi:
                raise ValidationError(f"setting {key} out of range")
        elif key in SETTING_TEXT_KEYS and not value.strip():
            raise ValidationError(f"setting {key} must not be empty")
        seen[key] = value
    missing = set(DEFAULT_SETTINGS) - set(seen) - _SETTINGS_OPTIONAL
    if missing:
        raise ValidationError(
            "backup settings are incomplete (missing "
            + ", ".join(sorted(missing))
            + "); refusing to restore over policy settings")
    for key in _SETTINGS_OPTIONAL - set(seen):
        rows.append({"key": key, "value": DEFAULT_SETTINGS[key]})
    return rows


def _validate_row(table, row, columns):
    int_rules = _INT_RULES.get(table, {})
    nullable = _NULLABLE.get(table, set())
    for column in columns:
        if column == "id":
            continue
        value = row[column]
        where = f"{table}.{column}"
        if column in int_rules:
            if value is None and column in nullable:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"{where} must be an integer")
            lo, hi = int_rules[column]
            if not lo <= value <= hi:
                raise ValidationError(f"{where}={value} out of range")
            continue
        if not isinstance(value, str):
            raise ValidationError(f"{where} must be text")
        if column in _TEXT_REQUIRED.get(table, set()) and not value.strip():
            raise ValidationError(f"{where} must not be empty")
        if column in _ENUM_RULES.get(table, {}):
            choices, empty_ok = _ENUM_RULES[table][column]
            if not (empty_ok and value == "") and value not in choices:
                raise ValidationError(f"{where}={value!r} is not valid")
        if column in _DATE_REQUIRED.get(table, set()):
            parse_date(value, where, required=True)
        elif column in _DATE_OPTIONAL.get(table, set()) and value:
            parse_date(value, where)
        if column in _DATETIME_REQUIRED.get(table, set()):
            parse_datetime(value, where)
        elif column in _DATETIME_OPTIONAL.get(table, set()) and value:
            parse_datetime(value, where)
        if column == "created_at" and value:
            parse_datetime(value, where)
        if column in _CSV_CHOICE_RULES.get(table, {}):
            choices = _CSV_CHOICE_RULES[table][column]
            for item in [p.strip() for p in value.split(",") if p.strip()]:
                if item not in choices:
                    raise ValidationError(f"{where} contains {item!r}")
    _validate_row_cross(table, row)


def _validate_row_cross(table, row):
    if table == "artists":
        validate_email(row["email"])
        try:
            availability = json.loads(row["availability"] or "{}")
        except (ValueError, TypeError):
            raise ValidationError(
                "artists.availability is not valid JSON") from None
        validate_availability(availability)
    elif table == "services":
        if row["kind"] == "piercing" and not row["piercing_type"]:
            raise ValidationError("piercing service needs a piercing_type")
    elif table == "appointments":
        if parse_datetime(row["ends_at"]) <= parse_datetime(row["starts_at"]):
            raise ValidationError("appointment ends_at must follow starts_at")
        if row["forfeited_cents"] > row["deposit_paid_cents"]:
            raise ValidationError("forfeited exceeds deposit paid")
    elif table == "products":
        if row["category"] == "jewelry" and not row["material"]:
            raise ValidationError("jewelry product needs a material")
    elif table == "quotes":
        if row["low_cents"] > row["high_cents"]:
            raise ValidationError("quote low exceeds high")
    elif table == "invoices":
        if row["subtotal_cents"] + row["vat_cents"] != row["total_cents"]:
            raise ValidationError("invoice total != subtotal + VAT")
        if row["deposit_applied_cents"] > row["total_cents"]:
            raise ValidationError("deposit applied exceeds invoice total")
        if row["due_on"] and row["due_on"] < row["issued_on"]:
            raise ValidationError("invoice due_on before issued_on")
    elif table == "invoice_lines":
        if row["line_total_cents"] != row["qty"] * row["unit_price_cents"]:
            raise ValidationError("invoice line total mismatch")
    elif table == "payments":
        if row["amount_cents"] == 0:
            raise ValidationError("payment amount cannot be zero")
        if row["kind"] == "refund" and row["amount_cents"] > 0:
            raise ValidationError("refund payment must be negative")
        if row["kind"] != "refund" and row["amount_cents"] < 0:
            raise ValidationError("payment must be positive")
        if row["kind"] == "deposit" and row["method"] != "deposit":
            raise ValidationError("deposit payment must use deposit method")
        if row["method"] == "gift_card" and not row["gift_card_id"]:
            raise ValidationError("gift-card payment needs a gift card")
        if row["method"] != "gift_card" and row["gift_card_id"]:
            raise ValidationError("gift_card_id only for gift-card payments")
    elif table == "gift_cards":
        if row["balance_cents"] > row["initial_cents"]:
            raise ValidationError("gift card balance exceeds initial value")
    elif table == "deposit_ledger":
        if row["kind"] in ("paid", "restored") and row["amount_cents"] <= 0:
            raise ValidationError("deposit credit must be positive")
        if row["kind"] in ("applied", "forfeited", "refunded") \
                and row["amount_cents"] >= 0:
            raise ValidationError("deposit debit must be negative")
    elif table == "clients":
        validate_email(row["email"])
        signed, expires = row["consent_signed_on"], row["consent_expires_on"]
        if signed and expires and expires < signed:
            raise ValidationError("consent expires before it was signed")


def _validate_backup(service, payload):
    if not isinstance(payload, dict) or payload.get("app") != "tattoodesk-pro":
        raise ValidationError("not a TattooDesk Pro backup")
    if payload.get("version") != 1:
        raise ValidationError("unsupported backup version")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("backup has no tables object")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(f"unknown tables: {', '.join(sorted(unknown))}")
    missing = set(TABLES) - set(tables)
    if missing:
        raise ValidationError(
            f"backup is missing tables: {', '.join(sorted(missing))}")
    ids = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"table {table} must be a list")
        columns = service.store.columns(table)
        if table == "settings":
            tables[table] = _validate_settings(rows)
            ids[table] = set()
            continue
        seen = set()
        unique_seen = {c: set() for c in _UNIQUE_COLUMNS.get(table, ())}
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(f"table {table} rows must be objects")
            extra = set(row) - set(columns)
            if extra:
                raise ValidationError(
                    f"table {table} has unknown columns: {sorted(extra)}")
            # Older backups predate payments.refund_of_payment_id.
            absent = set(columns) - set(row) - {"refund_of_payment_id"}
            if absent:
                raise ValidationError(
                    f"table {table} row is missing columns: "
                    f"{sorted(absent)}")
            row.setdefault("refund_of_payment_id", None) \
                if table == "payments" else None
            if not isinstance(row.get("id"), int) \
                    or isinstance(row.get("id"), bool) or row["id"] < 1:
                raise ValidationError(f"table {table} row has bad id")
            if row["id"] in seen:
                raise ValidationError(f"table {table} duplicate id {row['id']}")
            seen.add(row["id"])
            for column, values in unique_seen.items():
                if row[column] in values:
                    raise ValidationError(
                        f"table {table} duplicate {column} {row[column]!r}")
                values.add(row[column])
            _validate_row(table, row, columns)
        ids[table] = seen
    for table, fks in _FOREIGN_KEYS.items():
        for row in tables[table]:
            for column, ref_table in fks.items():
                value = row.get(column)
                if value is not None and value not in ids[ref_table]:
                    raise ValidationError(
                        f"{table}.{column}={value} references missing "
                        f"{ref_table} row")
    return tables


def restore_backup(service, payload):
    tables = _validate_backup(service, payload)
    counts = {}
    try:
        with service.store.transaction():
            conn = service.store.conn
            conn.execute("PRAGMA defer_foreign_keys=ON")
            for table in reversed(_RESTORE_ORDER):
                conn.execute(f"DELETE FROM {table}")
            for table in _RESTORE_ORDER:
                rows = tables[table]
                for row in rows:
                    service.store.insert(table, row)
                counts[table] = len(rows)
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise ValidationError("backup failed foreign-key check")
    except sqlite3.Error as exc:
        # Transaction already rolled back; surface a clean error,
        # never a raw sqlite traceback.
        raise ValidationError(f"backup restore failed: {exc}") from None
    return {"restored": counts, "total_rows": sum(counts.values())}


def read_backup_file(path):
    with open(path, encoding="utf-8") as handle:
        try:
            return json.load(handle)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"backup is not valid JSON: {exc}") from None
