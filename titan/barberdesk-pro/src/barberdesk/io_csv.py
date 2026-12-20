"""CSV import/export and JSON backup/restore for BarberDesk Pro.

CSV import is strict and row-level: valid rows import, bad rows are
reported with their 1-based row number (header is row 1) and nothing
is silently coerced. Exported CSV re-imports cleanly (UTF-8 BOM
tolerated): rows are matched by natural key (client email, barber
email/name, service name, product SKU, appointment
client+barber+service+start) and updated in place instead of
duplicated, so importing the same file twice is a no-op the second
time. Appointment CSV round-trips booked appointments; historical
statuses (completed/cancelled/no-show) are report-only and are
reported as row errors when they do not already exist. Backup
restore validates the whole payload -- structure, types, numeric
ranges, dates/timestamps, JSON fields, enum values, cross-field
invariants and foreign keys -- fail-closed, before touching the
database, then replaces data atomically.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3

from .domain import (
    APPOINTMENT_STATUSES, CHAIR_TYPES, MEMBERSHIP_STATUSES,
    PATCH_RESULTS, PAYMENT_METHODS, PLAN_TYPES, PRODUCT_CATEGORIES,
    SANITATION_METHODS, SERVICE_CATEGORIES, SETTING_INT_RANGES,
    SETTING_TEXT_KEYS, SPECIALTIES, csv_items, parse_date,
    parse_datetime, valid_email, validate_working_hours,
)
from .errors import ValidationError
from .store import SCHEMA_VERSION, TABLES

EXPORT_TABLES = {
    "clients": "clients",
    "barbers": "barbers",
    "services": "services",
    "appointments": "appointments",
    "inventory": "products",
    "products": "products",
    "chairs": "chairs",
    "memberships": "memberships",
    "invoices": "invoices",
}

_INT_SUFFIXES = ("_cents", "_id", "_bps", "_minutes", "_percent",
                 "_count", "_qty", "_days")
_INT_COLUMNS = {"id", "qty", "delta", "credits", "credits_remaining",
                "used_in_period", "fair_use_cap", "valid_days",
                "stock_qty", "reorder_point", "occurrences",
                "is_minor", "active", "chemical", "out_of_service",
                "deposit_percent"}
_ENUM_COLUMNS = {
    "appointments.status": APPOINTMENT_STATUSES,
    "chairs.chair_type": CHAIR_TYPES,
    "memberships.status": MEMBERSHIP_STATUSES,
    "walkins.status": ("waiting", "called", "in_service", "done", "left"),
    "invoices.status": ("open", "paid", "void"),
    "services.category": SERVICE_CATEGORIES,
    "products.category": PRODUCT_CATEGORIES,
    "membership_plans.plan_type": PLAN_TYPES,
    "payments.method": PAYMENT_METHODS,
    "patch_tests.result": PATCH_RESULTS,
    "sanitation_logs.method": SANITATION_METHODS,
    "recurring_series.frequency": ("weekly", "biweekly"),
    "recurring_series.status": ("active", "cancelled"),
    "invoice_lines.kind": ("service", "addon", "product", "fee",
                           "membership", "membership_credit", "other"),
    "membership_ledger.kind": ("issue", "redeem", "restore", "top_up",
                               "void"),
    "client_credit_ledger.kind": ("top_up", "spend", "refund",
                                  "deposit_refund", "adjustment"),
    "gift_card_ledger.kind": ("issue", "redeem", "refund"),
    "stock_movements.reason": ("opening", "sale", "return", "purchase",
                               "adjustment", "waste"),
    "deposit_ledger.kind": ("paid", "applied", "forfeited",
                            "to_client_credit", "refunded"),
}
# Optional enum columns: empty string means "not set".
_OPTIONAL_ENUM_COLUMNS = {
    "services.requires_chair_type": CHAIR_TYPES,
    "services.required_specialty": SPECIALTIES,
    "membership_plans.category": SERVICE_CATEGORIES,
    "deposit_ledger.method": ("cash", "card", "other"),
}
_BOOL_COLUMNS = {"is_minor", "active", "chemical", "out_of_service"}
_NULLABLE_INT_COLUMNS = {
    "preferred_barber_id", "chair_id", "recurring_id", "membership_id",
    "appointment_id", "client_id", "barber_id", "ref_id",
    "deposit_percent",
}
# table.column -> (min, max); None = unbounded on that side. Columns
# not listed here but integer-typed must still be >= 0 unless they are
# signed ledger deltas / membership-credit line amounts.
_INT_RANGES = {
    "barbers.commission_bps": (0, 10000),
    "invoices.vat_bps": (0, 10000),
    "invoices.discount_percent": (0, 100),
    "services.deposit_percent": (0, 100),
    "services.duration_minutes": (5, 12 * 60),
    "services.buffer_minutes": (0, 240),
    "appointment_addons.duration_minutes": (0, 12 * 60),
    "invoice_lines.qty": (1, 10000),
    "membership_plans.credits": (0, 10000),
    "membership_plans.fair_use_cap": (0, 10000),
    "membership_plans.valid_days": (1, 3650),
    "recurring_series.occurrences": (1, 52),
}
_SIGNED_INT_COLUMNS = {"delta", "delta_cents", "unit_cents", "line_cents"}
_DATE_COLUMNS = {
    "date_of_birth", "consent_signed_on", "consent_expires_on",
    "license_expires_on", "starts_on", "ends_on", "tested_on",
    "expires_on", "period_starts_on", "frozen_on", "issued_on", "due_on",
}
_TIMESTAMP_COLUMNS = {
    "created_at", "performed_at", "starts_at", "ends_at",
    "buffer_ends_at", "checked_in_at", "started_at", "completed_at",
    "cancelled_at", "arrived_at", "received_at",
}
_REQUIRED_TEXT = {
    ("appointments", "starts_at"), ("appointments", "ends_at"),
    ("sanitation_logs", "performed_at"), ("walkins", "arrived_at"),
    ("memberships", "starts_on"), ("memberships", "expires_on"),
    ("barber_time_off", "starts_on"), ("barber_time_off", "ends_on"),
    ("patch_tests", "tested_on"), ("patch_tests", "substance"),
    ("clients", "name"), ("barbers", "name"), ("chairs", "name"),
    ("services", "name"), ("products", "sku"), ("products", "name"),
    ("membership_plans", "name"), ("gift_cards", "code"),
}
_UNIQUE_COLUMNS = {
    "settings": ("key",), "chairs": ("name",), "services": ("name",),
    "membership_plans": ("name",), "products": ("sku",),
    "gift_cards": ("code",),
}
# table -> {column: referenced table}
_FOREIGN_KEYS = {
    "clients": {"preferred_barber_id": "barbers"},
    "barber_time_off": {"barber_id": "barbers"},
    "sanitation_logs": {"chair_id": "chairs"},
    "patch_tests": {"client_id": "clients"},
    "recurring_series": {"client_id": "clients", "barber_id": "barbers",
                         "chair_id": "chairs", "service_id": "services"},
    "appointments": {"client_id": "clients", "barber_id": "barbers",
                     "chair_id": "chairs", "service_id": "services",
                     "recurring_id": "recurring_series",
                     "membership_id": "memberships"},
    "appointment_addons": {"appointment_id": "appointments",
                           "service_id": "services"},
    "walkins": {"client_id": "clients", "service_id": "services",
                "barber_id": "barbers", "appointment_id": "appointments"},
    "memberships": {"client_id": "clients", "plan_id": "membership_plans"},
    "membership_ledger": {"membership_id": "memberships",
                          "appointment_id": "appointments"},
    "client_credit_ledger": {"client_id": "clients"},
    "stock_movements": {"product_id": "products"},
    "invoices": {"client_id": "clients",
                 "appointment_id": "appointments"},
    "invoice_lines": {"invoice_id": "invoices", "barber_id": "barbers"},
    "payments": {"invoice_id": "invoices", "barber_id": "barbers"},
    "refunds": {"payment_id": "payments"},
    "gift_card_ledger": {"gift_card_id": "gift_cards"},
    "deposit_ledger": {"appointment_id": "appointments"},
}


def _csv_safe(value):
    # Numbers export as numbers (a negative amount is not a formula).
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    text = "" if value is None else str(value)
    # Guard spreadsheet formulas, including after leading blanks.
    if text.lstrip(" \t")[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def export_csv(service, table):
    if table not in EXPORT_TABLES:
        raise ValidationError(
            f"cannot export {table!r}; choose from {sorted(EXPORT_TABLES)}")
    real = EXPORT_TABLES[table]
    columns = service.store.columns(real)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in service.store.all(real):
        writer.writerow([_csv_safe(row[column]) for column in columns])
    return buffer.getvalue()


def _rows(text):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty")
    text = text.lstrip("\ufeff")  # tolerate Excel UTF-8 BOM
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV needs a header row")
    headers = [h.strip().lstrip("\ufeff") for h in reader.fieldnames if h]
    return headers, list(reader)


def _require_headers(headers, required):
    missing = [h for h in required if h not in headers]
    if missing:
        raise ValidationError(f"CSV missing columns: {', '.join(missing)}")


def _int_field(row, field, default=0):
    raw = (row.get(field) or "").strip()
    if raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{field} must be an integer") from None


def _bool_field(row, field):
    raw = (row.get(field) or "").strip().lower()
    if raw in ("", "0", "false", "no"):
        return False
    if raw in ("1", "true", "yes"):
        return True
    raise ValidationError(f"{field} must be true/false")


def _import(service, text, required, handler):
    headers, rows = _rows(text)
    _require_headers(headers, required)
    imported, errors = 0, []
    for index, row in enumerate(rows, start=2):
        if row is None or all(not (v or "").strip()
                               for v in row.values() if v is not None):
            continue
        if None in row and row[None]:
            errors.append({"row": index,
                           "error": "too many columns"})
            continue
        clean = {k.strip().lstrip("\ufeff"): (v or "").strip()
                 for k, v in row.items() if k}
        try:
            # Each row is atomic: a row that fails halfway leaves
            # nothing behind.
            with service.store.transaction():
                handler(clean)
            imported += 1
        except Exception as exc:  # row-level: keep importing others
            errors.append({"row": index, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def _find_by(service, table, column, value):
    if not value:
        return None
    matches = [r for r in service.store.all(table)
               if str(r[column]).lower() == str(value).lower()]
    return matches[0] if len(matches) == 1 else None


def import_clients_csv(service, text):
    def handler(row):
        # Natural-key match: email, then exported id+name, then
        # name+phone / name+date_of_birth. A match updates in place
        # instead of duplicating the client on re-import.
        existing = _find_by(service, "clients", "email",
                            row.get("email", ""))
        if existing is None and row.get("id"):
            by_id = service.store.get("clients", _int_field(row, "id"))
            if by_id and by_id["name"].lower() == row["name"].lower():
                existing = by_id
        if existing is None and row.get("phone"):
            for candidate in service.store.all("clients"):
                if candidate["name"].lower() == row["name"].lower() \
                        and candidate["phone"] == row["phone"]:
                    existing = candidate
                    break
        fields = {
            "name": row["name"], "email": row.get("email", ""),
            "phone": row.get("phone", ""),
            "date_of_birth": row.get("date_of_birth", ""),
            "style_notes": row.get("style_notes", ""),
            "allergies": row.get("allergies", ""),
            "is_minor": _bool_field(row, "is_minor"),
            "guardian_name": row.get("guardian_name", ""),
            "guardian_phone": row.get("guardian_phone", ""),
            "notes": row.get("notes", ""),
        }
        if existing is not None:
            service.update_client(existing["id"], **fields)
            client_id = existing["id"]
        else:
            client = service.add_client(
                consent_signed_on=row.get("consent_signed_on", ""),
                **fields)
            client_id = client["id"]
        # Exported fields the add/update API does not carry:
        # consent dates exactly as exported, no-show count, active
        # flag and preferred barber (when that barber exists here).
        extra = {}
        signed = row.get("consent_signed_on", "")
        expires = row.get("consent_expires_on", "")
        if signed:
            signed_date = parse_date(signed, "consent_signed_on")
            if signed_date > service.today():
                raise ValidationError(
                    "consent cannot be signed in the future")
            extra["consent_signed_on"] = signed
            if expires:
                if parse_date(expires, "consent_expires_on") < signed_date:
                    raise ValidationError(
                        "consent_expires_on is before signing")
                extra["consent_expires_on"] = expires
        if row.get("no_show_count"):
            extra["no_show_count"] = _int_field(row, "no_show_count")
            if extra["no_show_count"] < 0:
                raise ValidationError("no_show_count cannot be negative")
        if row.get("active"):
            extra["active"] = 1 if _bool_field(row, "active") else 0
        if row.get("preferred_barber_id"):
            barber_id = _int_field(row, "preferred_barber_id")
            if service.store.get("barbers", barber_id):
                extra["preferred_barber_id"] = barber_id
        if extra:
            service.store.update("clients", client_id, extra)
    return _import(service, text, ["name"], handler)


def import_barbers_csv(service, text):
    def handler(row):
        hours = {}
        raw_hours = row.get("working_hours", "")
        if raw_hours:
            try:
                hours = json.loads(raw_hours)
            except ValueError:
                raise ValidationError(
                    "working_hours must be JSON") from None
        fields = {
            "name": row["name"], "email": row.get("email", ""),
            "phone": row.get("phone", ""),
            "specialties": row.get("specialties", ""),
            "license_number": row.get("license_number", ""),
            "license_expires_on": row.get("license_expires_on", ""),
            "commission_bps": _int_field(row, "commission_bps"),
            "hourly_base_cents": _int_field(row, "hourly_base_cents"),
            "working_hours": hours, "notes": row.get("notes", ""),
        }
        existing = _find_by(service, "barbers", "email",
                            row.get("email", ""))
        if existing is None:
            existing = _find_by(service, "barbers", "name", row["name"])
        if existing is not None:
            barber = service.update_barber(existing["id"], **fields)
        else:
            barber = service.add_barber(**fields)
        if row.get("active"):
            service.update_barber(
                barber["id"], active=_bool_field(row, "active"))
    return _import(service, text, ["name"], handler)


def import_services_csv(service, text):
    def handler(row):
        deposit = row.get("deposit_percent", "")
        fields = {
            "name": row["name"],
            "category": row.get("category") or "cut",
            "duration_minutes": _int_field(row, "duration_minutes", 30),
            "buffer_minutes": _int_field(row, "buffer_minutes", 5),
            "price_cents": _int_field(row, "price_cents"),
            "requires_chair_type": row.get("requires_chair_type", ""),
            "chemical": _bool_field(row, "chemical"),
            "chemical_type": row.get("chemical_type", ""),
            "required_specialty": row.get("required_specialty", ""),
            "deposit_percent": int(deposit) if deposit else None,
            "notes": row.get("notes", ""),
        }
        existing = _find_by(service, "services", "name", row["name"])
        if existing is not None:
            # update_service refuses chemical=False on a color
            # service; an exported color row carries chemical=1.
            service_row = service.update_service(existing["id"], **fields)
        else:
            service_row = service.add_service(**fields)
        if row.get("active"):
            service.update_service(
                service_row["id"], active=_bool_field(row, "active"))
    return _import(service, text, ["name"], handler)


def import_inventory_csv(service, text):
    def handler(row):
        fields = {
            "name": row["name"],
            "category": row.get("category") or "other",
            "price_cents": _int_field(row, "price_cents"),
            "cost_cents": _int_field(row, "cost_cents"),
            "reorder_point": _int_field(row, "reorder_point"),
            "notes": row.get("notes", ""),
        }
        stock = _int_field(row, "stock_qty")
        existing = _find_by(service, "products", "sku", row["sku"])
        if existing is not None:
            product = service.update_product(existing["id"], **fields)
            # Set stock to the imported level (not add to it), so
            # re-importing an export does not inflate inventory.
            delta = stock - product["stock_qty"]
            if delta:
                service.adjust_stock(product["id"], delta, "adjustment")
        else:
            product = service.add_product(row["sku"], stock_qty=stock,
                                          **fields)
        if row.get("active"):
            service.update_product(
                product["id"], active=_bool_field(row, "active"))
    return _import(service, text, ["sku", "name"], handler)


def import_appointments_csv(service, text):
    """Two accepted shapes: name-based (client_email or client_name,
    barber_name, service_name, starts_at, optional chair_name) and
    the exported ID-based shape (client_id, barber_id, service_id,
    chair_id, starts_at, ...). Booked appointments round-trip;
    duplicates (same client/barber/service/start) are skipped."""
    headers, _rows_list = _rows(text)
    name_based = "barber_name" in headers and "service_name" in headers
    id_based = all(h in headers for h in
                   ("client_id", "barber_id", "service_id"))
    if "starts_at" not in headers or not (name_based or id_based):
        raise ValidationError(
            "CSV missing columns: starts_at and either "
            "barber_name+service_name or "
            "client_id+barber_id+service_id")

    def find(table, column, value, label):
        matches = [r for r in service.store.all(table)
                   if str(r[column]).lower() == value.lower()]
        if not matches:
            raise ValidationError(f"{label} {value!r} not found")
        if len(matches) > 1:
            raise ValidationError(f"{label} {value!r} is ambiguous")
        return matches[0]

    def handler(row):
        if row.get("client_id") and row.get("barber_id") \
                and row.get("service_id"):
            client_id = _int_field(row, "client_id")
            barber_id = _int_field(row, "barber_id")
            service_id = _int_field(row, "service_id")
            chair_id = _int_field(row, "chair_id") or None
            for table, row_id, label in (
                    ("clients", client_id, "client"),
                    ("barbers", barber_id, "barber"),
                    ("services", service_id, "service")):
                if service.store.get(table, row_id) is None:
                    raise ValidationError(f"{label} {row_id} not found")
        else:
            if row.get("client_email"):
                client = find("clients", "email", row["client_email"],
                              "client")
            elif row.get("client_name"):
                client = find("clients", "name", row["client_name"],
                              "client")
            else:
                raise ValidationError(
                    "client_email or client_name is required")
            client_id = client["id"]
            barber_id = find("barbers", "name", row["barber_name"],
                             "barber")["id"]
            service_id = find("services", "name", row["service_name"],
                              "service")["id"]
            chair_id = None
            if row.get("chair_name"):
                chair_id = find("chairs", "name", row["chair_name"],
                                "chair")["id"]
        starts = parse_datetime(row["starts_at"], "starts_at")
        for existing in service.store.all("appointments"):
            if existing["client_id"] == client_id \
                    and existing["barber_id"] == barber_id \
                    and existing["service_id"] == service_id \
                    and parse_datetime(existing["starts_at"]) == starts:
                return  # duplicate import: already here, skip
        status = (row.get("status") or "booked").strip()
        if status != "booked":
            raise ValidationError(
                f"appointment status {status!r} cannot be imported "
                f"(only booked appointments round-trip; historical "
                f"rows are report-only)")
        appt = service.book_appointment(
            client_id, barber_id, service_id, row["starts_at"],
            chair_id=chair_id, notes=row.get("notes", ""))
        extra = {}
        if row.get("service_price_cents"):
            extra["service_price_cents"] = _int_field(
                row, "service_price_cents")
        if row.get("deposit_required_cents"):
            extra["deposit_required_cents"] = _int_field(
                row, "deposit_required_cents")
        if extra:
            service.store.update("appointments", appt["id"], extra)
        deposit_paid = _int_field(row, "deposit_paid_cents")
        if deposit_paid:
            service.pay_deposit(appt["id"], deposit_paid)
    return _import(service, text, ["starts_at"], handler)


IMPORTERS = {
    "clients": import_clients_csv,
    "barbers": import_barbers_csv,
    "services": import_services_csv,
    "inventory": import_inventory_csv,
    "products": import_inventory_csv,
    "appointments": import_appointments_csv,
}


def import_csv(service, table, text):
    if table not in IMPORTERS:
        raise ValidationError(
            f"cannot import {table!r}; choose from {sorted(IMPORTERS)}")
    return IMPORTERS[table](service, text)


# -- JSON backup / restore ------------------------------------------------

def backup_data(service):
    return {
        "app": "barberdesk-pro",
        "schema_version": SCHEMA_VERSION,
        "exported_at": service.now().isoformat(),
        "tables": {table: service.store.all(table) for table in TABLES},
    }


def write_backup(service, path):
    payload = backup_data(service)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    os.replace(tmp, path)  # atomic on the same filesystem
    return {"path": path,
            "rows": sum(len(r) for r in payload["tables"].values())}


def read_backup_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValidationError(f"cannot read backup: {exc}") from None


def _is_int_column(column):
    return column in _INT_COLUMNS or column.endswith(_INT_SUFFIXES)


def _validate_backup(service, payload):
    if not isinstance(payload, dict):
        raise ValidationError("backup must be a JSON object")
    if payload.get("app") != "barberdesk-pro":
        raise ValidationError("backup was not made by BarberDesk Pro")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"incompatible backup schema_version "
            f"{payload.get('schema_version')!r} (expected {SCHEMA_VERSION})")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("backup has no tables object")
    unknown = sorted(set(tables) - set(TABLES))
    if unknown:
        raise ValidationError(f"backup has unknown tables: {unknown}")
    missing = [t for t in TABLES if t not in tables]
    if missing:
        raise ValidationError(f"backup is missing tables: {missing}")
    ids = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"backup table {table} must be a list")
        columns = service.store.columns(table)
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(f"backup {table} row is not an object")
            extra = sorted(set(row) - set(columns))
            if extra:
                raise ValidationError(
                    f"backup {table} has unknown columns: {extra}")
            absent = [c for c in columns if c not in row]
            if absent:
                raise ValidationError(
                    f"backup {table} row missing columns: {absent}")
            for column, value in row.items():
                label = f"backup {table}.{column}"
                if _is_int_column(column):
                    if value is None:
                        if column not in _NULLABLE_INT_COLUMNS:
                            raise ValidationError(
                                f"{label} must be an integer")
                        continue
                    if isinstance(value, bool) \
                            or not isinstance(value, int):
                        raise ValidationError(
                            f"{label} must be an integer")
                    if column in _BOOL_COLUMNS and value not in (0, 1):
                        raise ValidationError(
                            f"{label} must be 0 or 1, got {value}")
                    low, high = _INT_RANGES.get(
                        f"{table}.{column}",
                        (None, None) if column in _SIGNED_INT_COLUMNS
                        else (0, None))
                    if low is not None and value < low:
                        raise ValidationError(
                            f"{label}={value} is below {low}")
                    if high is not None and value > high:
                        raise ValidationError(
                            f"{label}={value} exceeds {high}")
                    continue
                if not isinstance(value, str):
                    raise ValidationError(f"{label} must be text")
                if (table, column) in _REQUIRED_TEXT and not value.strip():
                    raise ValidationError(f"{label} is required")
                enum = _ENUM_COLUMNS.get(f"{table}.{column}")
                if enum and value not in enum:
                    raise ValidationError(
                        f"{label} has invalid value {value!r}")
                optional = _OPTIONAL_ENUM_COLUMNS.get(
                    f"{table}.{column}")
                if optional and value and value not in optional:
                    raise ValidationError(
                        f"{label} has invalid value {value!r}")
                if column in _DATE_COLUMNS and value:
                    parse_date(value, label)
                if column in _TIMESTAMP_COLUMNS and value:
                    parse_datetime(value, label)
            if table != "settings":
                if not isinstance(row["id"], int) or row["id"] < 1:
                    raise ValidationError(f"backup {table} id must be >= 1")
                if row["id"] in seen:
                    raise ValidationError(
                        f"backup {table} has duplicate id {row['id']}")
                seen.add(row["id"])
        ids[table] = seen
    for table, refs in _FOREIGN_KEYS.items():
        for row in tables[table]:
            for column, target in refs.items():
                value = row[column]
                if value is not None and value not in ids[target]:
                    raise ValidationError(
                        f"backup {table}.{column}={value} references a "
                        f"missing {target} row")
    for row in tables["settings"]:
        key, value = row["key"], row["value"]
        if key in SETTING_INT_RANGES:
            low, high = SETTING_INT_RANGES[key]
            if not value.lstrip("-").isdigit() \
                    or not (low <= int(value) <= high):
                raise ValidationError(
                    f"backup setting {key}={value!r} is out of range")
        elif key not in SETTING_TEXT_KEYS:
            raise ValidationError(f"backup has unknown setting {key!r}")
    _validate_backup_invariants(tables, ids)
    return tables


def _validate_backup_invariants(tables, ids):
    """Cross-field invariants a hand-edited/corrupt backup must not
    smuggle in: corrupt values here would otherwise fail open later
    (e.g. broken working_hours meaning "no schedule configured")."""
    def bad(message):
        raise ValidationError(f"backup {message}")

    for table, columns in _UNIQUE_COLUMNS.items():
        for column in columns:
            values = [row[column] for row in tables[table]]
            if len(values) != len(set(values)):
                bad(f"{table}.{column} has duplicate values")
    for client in tables["clients"]:
        if client["email"]:
            valid_email(client["email"], "backup clients.email")
        signed = parse_date(client["consent_signed_on"], "consent")
        expires = parse_date(client["consent_expires_on"], "consent")
        if signed and expires and expires < signed:
            bad("clients consent expires before it was signed")
        if client["is_minor"] and not (
                client["guardian_name"].strip()
                and client["guardian_phone"].strip()):
            bad("minor client without guardian name/phone")
    for barber in tables["barbers"]:
        try:
            validate_working_hours(barber["working_hours"])
        except ValidationError:
            bad(f"barbers.working_hours is corrupt for barber "
                f"{barber['id']}")
        unknown = [item for item in csv_items(barber["specialties"])
                   if item not in SPECIALTIES]
        if unknown:
            bad(f"barbers.specialties has unknown values {unknown}")
    for service in tables["services"]:
        if service["category"] == "color" and not service["chemical"]:
            bad(f"color service {service['id']} is not marked chemical")
        if service["chemical"] and not service["chemical_type"].strip():
            bad(f"chemical service {service['id']} has no chemical_type")
    for appt in tables["appointments"]:
        starts = parse_datetime(appt["starts_at"])
        ends = parse_datetime(appt["ends_at"])
        if ends <= starts:
            bad(f"appointment {appt['id']} ends before it starts")
        if appt["buffer_ends_at"] and \
                parse_datetime(appt["buffer_ends_at"]) < ends:
            bad(f"appointment {appt['id']} buffer ends before the service")
    for off in tables["barber_time_off"]:
        if parse_date(off["ends_on"], "ends_on") < \
                parse_date(off["starts_on"], "starts_on"):
            bad("barber_time_off ends before it starts")
    for membership in tables["memberships"]:
        if parse_date(membership["expires_on"], "expires_on") < \
                parse_date(membership["starts_on"], "starts_on"):
            bad(f"membership {membership['id']} expires before it starts")
        family = csv_items(membership["family_client_ids"])
        parsed = []
        for item in family:
            if not item.isdigit():
                bad("memberships.family_client_ids must be client ids")
            parsed.append(int(item))
        if len(parsed) != len(set(parsed)):
            bad("memberships.family_client_ids has duplicates")
        for member_id in parsed:
            if member_id not in ids["clients"]:
                bad(f"membership family member {member_id} is missing")
        ledger = sum(row["delta"] for row in tables["membership_ledger"]
                     if row["membership_id"] == membership["id"])
        if ledger != membership["credits_remaining"]:
            bad(f"membership {membership['id']} credits_remaining "
                f"does not match its ledger")
    for card in tables["gift_cards"]:
        if card["balance_cents"] > card["initial_cents"]:
            bad(f"gift card {card['id']} balance exceeds its initial "
                f"amount")
        ledger = sum(row["delta_cents"]
                     for row in tables["gift_card_ledger"]
                     if row["gift_card_id"] == card["id"])
        if ledger != card["balance_cents"]:
            bad(f"gift card {card['id']} balance does not match its "
                f"ledger")
    for product in tables["products"]:
        ledger = sum(row["delta"] for row in tables["stock_movements"]
                     if row["product_id"] == product["id"])
        if ledger != product["stock_qty"]:
            bad(f"product {product['id']} stock_qty does not match "
                f"its stock movements")
    for invoice in tables["invoices"]:
        if invoice["discount_cents"] > invoice["subtotal_cents"]:
            bad(f"invoice {invoice['id']} discount exceeds subtotal")
        if invoice["total_cents"] != invoice["subtotal_cents"] \
                - invoice["discount_cents"] + invoice["vat_cents"]:
            bad(f"invoice {invoice['id']} total does not tie out")
        lines = [row for row in tables["invoice_lines"]
                 if row["invoice_id"] == invoice["id"]]
        if sum(row["line_cents"] for row in lines) != \
                invoice["subtotal_cents"]:
            bad(f"invoice {invoice['id']} lines do not sum to subtotal")
        paid = sum(row["amount_cents"] - row["refunded_cents"]
                   for row in tables["payments"]
                   if row["invoice_id"] == invoice["id"])
        if paid < 0 or paid > invoice["total_cents"]:
            bad(f"invoice {invoice['id']} payments exceed its total")
    for line in tables["invoice_lines"]:
        if line["line_cents"] != line["qty"] * line["unit_cents"]:
            bad(f"invoice line {line['id']} amount does not tie out")
        if line["unit_cents"] < 0 and line["kind"] != "membership_credit":
            bad(f"invoice line {line['id']} is negative")
    for payment in tables["payments"]:
        if payment["refunded_cents"] > payment["amount_cents"]:
            bad(f"payment {payment['id']} refunded more than paid")
        if payment["tip_refunded_cents"] > payment["tip_cents"]:
            bad(f"payment {payment['id']} tip refunded more than tipped")
        refunds = [row for row in tables["refunds"]
                   if row["payment_id"] == payment["id"]]
        if sum(row["amount_cents"] for row in refunds) != \
                payment["refunded_cents"] or \
                sum(row["tip_cents"] for row in refunds) != \
                payment["tip_refunded_cents"]:
            bad(f"payment {payment['id']} refunds do not match its "
                f"refund records")
        if payment["method"] == "gift_card" and \
                not payment["gift_card_code"].strip():
            bad(f"payment {payment['id']} is gift-card without a code")
    for appt in tables["appointments"]:
        paid = sum(row["delta_cents"] for row in tables["deposit_ledger"]
                   if row["appointment_id"] == appt["id"]
                   and row["kind"] == "paid")
        if paid != appt["deposit_paid_cents"]:
            bad(f"appointment {appt['id']} deposit_paid_cents does "
                f"not match its deposit ledger")


def restore_backup(service, payload):
    tables = _validate_backup(service, payload)
    try:
        with service.store.transaction():
            # Defer FK enforcement to commit: tables reference each
            # other in both directions (e.g. clients.preferred_barber
            # vs appointments), so no delete/insert order satisfies
            # immediate FK checks for every valid backup.
            service.store.execute("PRAGMA defer_foreign_keys=ON")
            for table in reversed(TABLES):
                service.store.execute(f"DELETE FROM {table}")
            for table in TABLES:
                columns = service.store.columns(table)
                for row in tables[table]:
                    service.store.insert(
                        table, {c: row[c] for c in columns})
            violations = service.store.query("PRAGMA foreign_key_check")
            if violations:
                raise ValidationError(
                    "backup failed foreign-key check; restore aborted")
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"backup failed integrity check; restore aborted ({exc})"
        ) from None
    return {"restored_rows": sum(len(r) for r in tables.values()),
            "tables": {t: len(r) for t, r in tables.items()}}
