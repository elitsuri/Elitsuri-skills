"""CSV import/export and atomic JSON backup/restore for NailDesk Pro.

Exports neutralize spreadsheet formula injection. Imports report
row-level errors and import the valid rows. Backup restore validates
the whole payload (app tag, tables, columns, types, settings ranges,
choice vocabularies, uniqueness) and then replaces all data inside
one transaction, checking foreign keys before commit: a bad backup
changes nothing.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import tempfile

from .domain import (ALLERGENS, KIND_CHEMICALS, KIND_SKILL, KIND_STATION,
                     MAINTENANCE_KINDS, MEDICAL_FLAGS, NAIL_SHAPES,
                     PAYMENT_METHODS, PRODUCT_CATEGORIES, SERVICE_KINDS,
                     SETTING_INT_RANGES, SETTING_TEXT_KEYS, STATION_TYPES,
                     STERILIZATION_METHODS, TECHNICIAN_SKILLS, bps_of,
                     parse_date, parse_datetime, split_csv,
                     validate_availability, validate_days_off,
                     validate_email)
from .errors import NailError, ValidationError
from .store import TABLES

_CHOICE_RULES = {
    "services": {"kind": SERVICE_KINDS, "station_type":
                 STATION_TYPES + ("",),
                 "required_skill": TECHNICIAN_SKILLS + ("",)},
    "stations": {"station_type": STATION_TYPES},
    "products": {"category": PRODUCT_CATEGORIES},
    "appointments": {"status": ("scheduled", "completed", "cancelled",
                                "no-show")},
    "memberships": {"status": ("active", "frozen", "exhausted",
                               "expired", "cancelled"),
                    "service_kind": SERVICE_KINDS + ("",)},
    "waitlist": {"status": ("waiting", "offered", "booked", "expired",
                            "cancelled")},
    "gift_cards": {"status": ("active", "exhausted", "expired",
                              "cancelled")},
    "invoices": {"status": ("issued", "partial", "paid", "void")},
    "clients": {"preferred_shape": NAIL_SHAPES + ("",)},
    "payments": {"method": PAYMENT_METHODS,
                 "kind": ("payment", "retail", "deposit",
                          "deposit-applied", "deposit-refund",
                          "gift-card-sale", "membership-purchase",
                          "membership-credit", "refund",
                          "void-reversal")},
    "membership_ledger": {"kind": ("purchase", "redeem", "restore",
                                   "cancelled")},
    "deposit_ledger": {"kind": ("paid", "forfeited", "refunded",
                                "applied", "restored")},
    "sterilization_logs": {"method": STERILIZATION_METHODS,
                           "result": ("pass", "fail")},
    "maintenance_logs": {"kind": MAINTENANCE_KINDS},
    "incidents": {"severity": ("minor", "moderate", "severe")},
}
_CSV_CHOICE_RULES = {
    "clients": {"allergies": ALLERGENS, "medical_flags": MEDICAL_FLAGS},
    "technicians": {"skills": TECHNICIAN_SKILLS},
    "services": {"chemicals": ALLERGENS},
}
_UNIQUE_COLUMNS = {"stations": ("name",), "services": ("name",),
                   "products": ("sku",), "gift_cards": ("code",)}

# Restore validation mirrors the service layer: integer columns must
# be JSON integers in range (a string "false" for a boolean flag is
# rejected, never treated as truthy), dates must parse, and money /
# stock / credit values can never be negative or absurd.
_MONEY = 100_000_000_00
_INT_RANGES = {
    "technicians": {"hourly_rate_cents": (0, _MONEY),
                    "commission_bps": (0, 10000)},
    "stations": {"lamp_bulb_hours": (0, 1000000),
                 "lamp_bulb_max_hours": (0, 1000000)},
    "services": {"duration_minutes": (5, 12 * 60),
                 "buffer_minutes": (0, 240), "price_cents": (0, _MONEY),
                 "deposit_percent": (0, 100),
                 "fill_cycle_weeks": (0, 8)},
    "memberships": {"total_credits": (1, 1000),
                    "remaining_credits": (0, 1000),
                    "price_cents": (0, _MONEY),
                    "credit_value_cents": (0, _MONEY)},
    "appointments": {"duration_minutes": (5, 12 * 60),
                     "deposit_required_cents": (0, _MONEY),
                     "deposit_paid_cents": (0, _MONEY),
                     "forfeited_cents": (0, _MONEY)},
    "membership_ledger": {"delta": (-1000, 1000)},
    "products": {"price_cents": (0, _MONEY), "cost_cents": (0, _MONEY),
                 "stock_qty": (0, 1000000),
                 "low_stock_threshold": (0, 1000000)},
    "stock_movements": {"delta": (-1000000, 1000000)},
    "invoices": {"subtotal_cents": (0, _MONEY), "vat_bps": (0, 10000),
                 "vat_cents": (0, _MONEY), "total_cents": (0, _MONEY),
                 "deposit_applied_cents": (0, _MONEY),
                 "membership_applied_cents": (0, _MONEY)},
    "invoice_lines": {"qty": (1, 100000),
                      "unit_price_cents": (0, _MONEY),
                      "line_total_cents": (0, _MONEY)},
    "payments": {"amount_cents": (-_MONEY, _MONEY)},
    "gift_cards": {"initial_cents": (1, _MONEY),
                   "balance_cents": (0, _MONEY)},
    "deposit_ledger": {"amount_cents": (-_MONEY, _MONEY)},
}
_BOOL_COLUMNS = {
    "clients": ("medical_clearance", "guardian_consent", "active"),
    "technicians": ("active",),
    "stations": ("sterilization_required", "active"),
    "services": ("deposit_required", "requires_consent", "active"),
    "appointments": ("membership_redeemed", "single_use_confirmed"),
    "products": ("single_use", "active"),
    "invoices": ("extras_only",),
    "incidents": ("resolved",),
}
# Foreign-key columns: positive int, or None where nullable.
_FK_COLUMNS = {
    "clients": {"preferred_technician_id": True},
    "memberships": {"client_id": False},
    "appointments": {"client_id": False, "technician_id": False,
                     "station_id": True, "service_id": False,
                     "membership_id": True},
    "waitlist": {"client_id": False, "service_id": False,
                 "technician_id": True, "appointment_id": True},
    "membership_ledger": {"membership_id": False,
                          "appointment_id": True},
    "stock_movements": {"product_id": False},
    "invoices": {"client_id": False, "appointment_id": True,
                 "membership_id": True},
    "invoice_lines": {"invoice_id": False, "product_id": True,
                      "technician_id": True},
    "payments": {"invoice_id": True, "client_id": True,
                 "gift_card_id": True, "appointment_id": True,
                 "membership_id": True, "refund_of_payment_id": True},
    "deposit_ledger": {"appointment_id": False, "client_id": False},
    "sterilization_logs": {"station_id": False},
    "maintenance_logs": {"station_id": False},
    "incidents": {"client_id": False, "appointment_id": True},
}
_DATE_COLUMNS = {
    "clients": ("date_of_birth", "consent_signed_on",
                "consent_expires_on"),
    "technicians": ("license_expires_on", "hygiene_cert_expires_on"),
    "stations": ("bulb_installed_on", "maintenance_due_on",
                 "filter_due_on"),
    "memberships": ("starts_on", "expires_on", "frozen_until",
                    "frozen_since"),
    "waitlist": ("desired_on",),
    "products": ("expires_on",),
    "invoices": ("issued_on", "due_on"),
    "payments": ("paid_on",),
    "gift_cards": ("expires_on",),
    "sterilization_logs": ("performed_on",),
    "maintenance_logs": ("performed_on", "next_due_on"),
    "incidents": ("occurred_on",),
}
_REQUIRED_DATES = {("waitlist", "desired_on"),
                   ("sterilization_logs", "performed_on"),
                   ("maintenance_logs", "performed_on"),
                   ("incidents", "occurred_on")}
_DATETIME_COLUMNS = {
    "appointments": ("starts_at", "ends_at", "cancelled_at",
                     "completed_at", "created_at"),
}
_NONEMPTY_TEXT = {
    "clients": ("name",), "technicians": ("name",),
    "stations": ("name",), "services": ("name",),
    "memberships": ("name",), "products": ("sku", "name"),
    "gift_cards": ("code",), "invoice_lines": ("description",),
    "incidents": ("description",),
}
# Columns added after backup version 1 shipped: old backups may omit
# them and get the default instead of failing validation.
_OPTIONAL_COLUMNS = {"memberships": {"frozen_since": ""},
                     "invoices": {"extras_only": 0}}


def _csv_safe(value):
    """Neutralize spreadsheet formula injection in exported text."""
    if isinstance(value, str) and value:
        # Strip BOM / zero-width characters and whitespace before
        # checking: "\ufeff=2+5" must not slip past as a formula.
        stripped = value.lstrip(" \t\ufeff\u200b\u200c\u200d")
        if stripped[:1] in ("=", "+", "-", "@", "\t", "\r", "|", "%"):
            return "'" + value
    return value


def export_csv(service, table):
    if table not in TABLES:
        raise ValidationError(f"unknown table: {table}")
    columns = service.store.columns(table)
    rows = service.store.all(table)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns,
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: ("" if row.get(c) is None
                             else _csv_safe(row.get(c)))
                         for c in columns})
    return buffer.getvalue()


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "y")


def _int_cell(row, field):
    raw = (row.get(field) or "").strip()
    return int(raw) if raw else 0


def import_clients_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or "name" not in reader.fieldnames:
        raise ValidationError(
            "clients CSV needs a header with at least 'name'")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            service.add_client(
                row.get("name", ""), email=row.get("email", ""),
                phone=row.get("phone", ""),
                date_of_birth=row.get("date_of_birth", ""),
                allergies=row.get("allergies", ""),
                medical_flags=row.get("medical_flags", ""),
                medical_clearance=_truthy(row.get("medical_clearance", "")),
                guardian_name=row.get("guardian_name", ""),
                guardian_consent=_truthy(row.get("guardian_consent", "")),
                consent_signed_on=row.get("consent_signed_on", ""),
                preferred_shape=(row.get("preferred_shape") or "").strip(),
                preferred_colors=row.get("preferred_colors", ""),
                notes=row.get("notes", ""))
            imported += 1
        except NailError as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def import_products_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or not {"sku", "name"} <= set(
            reader.fieldnames):
        raise ValidationError("products CSV needs 'sku' and 'name' columns")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            service.add_product(
                row.get("sku", ""), row.get("name", ""),
                category=(row.get("category") or "other").strip(),
                brand=row.get("brand", ""), color=row.get("color", ""),
                lot=row.get("lot", ""),
                expires_on=(row.get("expires_on") or "").strip(),
                single_use=_truthy(row.get("single_use", "")),
                price_cents=_int_cell(row, "price_cents"),
                cost_cents=_int_cell(row, "cost_cents"),
                stock_qty=_int_cell(row, "stock_qty"),
                low_stock_threshold=_int_cell(row, "low_stock_threshold"))
            imported += 1
        except (NailError, ValueError) as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def import_technicians_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or "name" not in reader.fieldnames:
        raise ValidationError(
            "technicians CSV needs a header with at least 'name'")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            service.add_technician(
                row.get("name", ""), email=row.get("email", ""),
                phone=row.get("phone", ""), skills=row.get("skills", ""),
                hourly_rate_cents=_int_cell(row, "hourly_rate_cents"),
                commission_bps=_int_cell(row, "commission_bps"),
                license_expires_on=(row.get("license_expires_on")
                                    or "").strip(),
                hygiene_cert_expires_on=(
                    row.get("hygiene_cert_expires_on") or "").strip(),
                notes=row.get("notes", ""))
            imported += 1
        except (NailError, ValueError) as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


def import_services_csv(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or not {"name", "kind"} <= set(
            reader.fieldnames):
        raise ValidationError("services CSV needs 'name' and 'kind' columns")
    imported, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        try:
            deposit_raw = (row.get("deposit_percent") or "").strip()
            service.add_service(
                row.get("name", ""), (row.get("kind") or "").strip(),
                duration_minutes=_int_cell(row, "duration_minutes") or 60,
                buffer_minutes=_int_cell(row, "buffer_minutes"),
                price_cents=_int_cell(row, "price_cents"),
                deposit_percent=int(deposit_raw) if deposit_raw else None,
                notes=row.get("notes", ""))
            imported += 1
        except (NailError, ValueError) as exc:
            errors.append({"line": line_no, "error": str(exc)})
    return {"imported": imported, "errors": errors}


IMPORTERS = {"clients": import_clients_csv,
             "products": import_products_csv,
             "technicians": import_technicians_csv,
             "services": import_services_csv}


def backup_data(service):
    return {"app": "naildesk-pro", "version": 1,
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
            "rows": sum(len(v) for v in backup_data(service)["tables"]
                        .values())}


def _validate_settings(rows):
    seen = {}
    for row in rows:
        if set(row) != {"key", "value"}:
            raise ValidationError("settings rows need key and value")
        key, value = row["key"], row["value"]
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValidationError("settings key/value must be text")
        if key in seen:
            raise ValidationError(f"duplicate setting: {key}")
        seen[key] = value
        if key in SETTING_INT_RANGES:
            try:
                number = int(value)
            except ValueError:
                raise ValidationError(
                    f"setting {key} must be an integer") from None
            lo, hi = SETTING_INT_RANGES[key]
            if not lo <= number <= hi:
                raise ValidationError(
                    f"setting {key} out of range {lo}..{hi}")
        elif key not in SETTING_TEXT_KEYS:
            raise ValidationError(f"unknown setting: {key}")
    missing = (set(SETTING_INT_RANGES) | set(SETTING_TEXT_KEYS)) - set(seen)
    if missing:
        raise ValidationError(
            "backup settings missing: " + ", ".join(sorted(missing)))


def _bad(table, column, why="value not allowed"):
    raise ValidationError(f"backup {table}.{column} {why}")


def _validate_row(table, row, columns):
    int_ranges = _INT_RANGES.get(table, {})
    bool_cols = _BOOL_COLUMNS.get(table, ())
    fk_cols = _FK_COLUMNS.get(table, {})
    date_cols = _DATE_COLUMNS.get(table, ())
    datetime_cols = _DATETIME_COLUMNS.get(table, ())
    for column in columns:
        value = row[column]
        if column == "id":
            continue
        if column in bool_cols:
            if isinstance(value, bool) or value not in (0, 1) \
                    or not isinstance(value, int):
                _bad(table, column, "must be 0 or 1")
        elif column in fk_cols:
            if value is None:
                if not fk_cols[column]:
                    _bad(table, column, "must not be null")
            elif isinstance(value, bool) or not isinstance(value, int) \
                    or not 1 <= value <= 9_223_372_036_854_775_807:
                _bad(table, column, "must be a positive integer id")
        elif column in int_ranges:
            lo, hi = int_ranges[column]
            if value is None and column == "deposit_percent":
                continue
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not lo <= value <= hi:
                _bad(table, column, f"must be an integer in {lo}..{hi}")
            if column in ("amount_cents", "delta") and value == 0:
                _bad(table, column, "must not be zero")
        elif column in date_cols:
            if not isinstance(value, str):
                _bad(table, column, "must be a YYYY-MM-DD date")
            if value == "":
                if (table, column) in _REQUIRED_DATES:
                    _bad(table, column, "is required")
            else:
                try:
                    parsed = parse_date(value, column)
                except ValidationError:
                    _bad(table, column, "must be a YYYY-MM-DD date")
                if not 1900 <= parsed.year <= 2200:
                    _bad(table, column, "year out of range")
        elif column in datetime_cols or column == "created_at":
            if not isinstance(value, str):
                _bad(table, column, "must be a datetime")
            if value == "":
                if column in ("starts_at", "ends_at"):
                    _bad(table, column, "is required")
            else:
                try:
                    parse_datetime(value, column)
                except ValidationError:
                    _bad(table, column, "must be 'YYYY-MM-DD HH:MM'")
        else:
            if not isinstance(value, str) or len(value) > 10000:
                _bad(table, column, "must be text")
            if column in _NONEMPTY_TEXT.get(table, ()) \
                    and not value.strip():
                _bad(table, column, "must not be empty")
    for column, choices in _CHOICE_RULES.get(table, {}).items():
        if row[column] not in choices:
            _bad(table, column)
    for column, choices in _CSV_CHOICE_RULES.get(table, {}).items():
        for item in filter(None, row[column].split(",")):
            if item not in choices:
                _bad(table, column)
    if table in ("clients", "technicians") and row["email"]:
        try:
            validate_email(row["email"])
        except ValidationError:
            _bad(table, "email", "is not a valid email address")
    if table == "technicians":
        try:
            availability = json.loads(row["availability"] or "{}")
            validate_availability(availability)
            validate_days_off(row["days_off"])
        except (ValueError, ValidationError):
            _bad(table, "availability", "is not valid availability JSON")
    if table == "services":
        kind = row["kind"]
        inherent = set(split_csv(KIND_CHEMICALS[kind]))
        if not inherent <= set(split_csv(row["chemicals"])):
            _bad(table, "chemicals",
                 "must include the kind-inherent chemicals")
        if KIND_SKILL[kind] and not row["required_skill"]:
            _bad(table, "required_skill", "must not be blank")
        if KIND_STATION[kind] and not row["station_type"]:
            _bad(table, "station_type", "must not be blank")
    if table == "memberships":
        if row["remaining_credits"] > row["total_credits"]:
            _bad(table, "remaining_credits", "exceeds total_credits")
        if row["credit_value_cents"] != \
                row["price_cents"] // row["total_credits"]:
            _bad(table, "credit_value_cents",
                 "does not match price_cents // total_credits")
        if row["starts_on"] and row["expires_on"] \
                and row["expires_on"] < row["starts_on"]:
            _bad(table, "expires_on", "precedes starts_on")
        if row["status"] == "frozen" and not row["frozen_until"]:
            _bad(table, "frozen_until", "is required while frozen")
    if table == "appointments":
        if parse_datetime(row["ends_at"]) <= \
                parse_datetime(row["starts_at"]):
            _bad(table, "ends_at", "must follow starts_at")
    if table == "waitlist":
        for column in ("window_start", "window_end"):
            value = row[column]
            if value and not (len(value) == 5 and value[2] == ":"
                              and value[:2].isdigit()
                              and value[3:].isdigit()
                              and int(value[:2]) <= 23
                              and int(value[3:]) <= 59):
                _bad(table, column, "must be HH:MM")
        if row["window_start"] and row["window_end"] \
                and row["window_start"] >= row["window_end"]:
            _bad(table, "window_start", "must precede window_end")
    if table == "gift_cards":
        if row["balance_cents"] > row["initial_cents"]:
            _bad(table, "balance_cents", "exceeds initial_cents")
    if table == "invoices":
        if row["subtotal_cents"] + row["vat_cents"] != row["total_cents"]:
            _bad(table, "total_cents", "does not equal subtotal + VAT")
        if row["vat_cents"] != bps_of(row["subtotal_cents"],
                                      row["vat_bps"]):
            _bad(table, "vat_cents", "does not match vat_bps")
        if row["deposit_applied_cents"] \
                + row["membership_applied_cents"] > row["total_cents"]:
            _bad(table, "deposit_applied_cents",
                 "applied amounts exceed the invoice total")
        if row["issued_on"] and row["due_on"] \
                and row["due_on"] < row["issued_on"]:
            _bad(table, "due_on", "precedes issued_on")
    if table == "invoice_lines":
        if row["qty"] * row["unit_price_cents"] != \
                row["line_total_cents"]:
            _bad(table, "line_total_cents", "does not equal qty * unit")


def _validate_backup(service, payload):
    if not isinstance(payload, dict):
        raise ValidationError("backup must be a JSON object")
    if payload.get("app") != "naildesk-pro":
        raise ValidationError("backup app tag is not naildesk-pro")
    if payload.get("version") != 1:
        raise ValidationError("unsupported backup version")
    tables = payload.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValidationError("backup tables do not match the schema")
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"backup table {table} must be a list")
        columns = service.store.columns(table)
        ids = set()
        uniques = {col: set() for col in _UNIQUE_COLUMNS.get(table, ())}
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(
                    f"backup row in {table} has wrong columns")
            for column, default in _OPTIONAL_COLUMNS.get(
                    table, {}).items():
                row.setdefault(column, default)
            if set(row) != set(columns):
                raise ValidationError(
                    f"backup row in {table} has wrong columns")
            if table == "settings":
                continue
            if isinstance(row["id"], bool) \
                    or not isinstance(row["id"], int) \
                    or not 1 <= row["id"] <= 9_223_372_036_854_775_807:
                raise ValidationError(f"backup {table} id invalid")
            if row["id"] in ids:
                raise ValidationError(f"backup {table} duplicate id")
            ids.add(row["id"])
            _validate_row(table, row, columns)
            for column in uniques:
                if row[column] in uniques[column]:
                    raise ValidationError(
                        f"backup {table}.{column} duplicate")
                uniques[column].add(row[column])
    _validate_settings(tables["settings"])
    return tables


def restore_backup(service, payload):
    tables = _validate_backup(service, payload)
    store = service.store
    try:
        return _restore_tables(store, tables)
    except sqlite3.IntegrityError:
        raise ValidationError(
            "backup has broken references; nothing was restored") from None


def _restore_tables(store, tables):
    with store.transaction():
        # Tables reference each other in cycles the raw TABLES order
        # cannot satisfy (payments -> gift_cards, clients ->
        # technicians, membership_ledger -> appointments, payments
        # -> payments). Defer FK enforcement to commit time and
        # verify with foreign_key_check before the transaction ends:
        # a broken backup still restores nothing.
        store.conn.execute("PRAGMA defer_foreign_keys=ON")
        for table in TABLES:
            store.conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            columns = store.columns(table)
            sql = (f"INSERT INTO {table} ({','.join(columns)}) "
                   f"VALUES ({','.join('?' * len(columns))})")
            for row in tables[table]:
                store.conn.execute(sql, [row[c] for c in columns])
        violations = store.conn.execute(
            "PRAGMA foreign_key_check").fetchall()
        if violations:
            raise ValidationError(
                "backup has broken references; nothing was restored")
    return {"restored_rows": sum(len(v) for v in tables.values())}


def read_backup_file(path):
    with open(path, encoding="utf-8") as handle:
        try:
            return json.load(handle)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"backup is not valid JSON: {exc}") \
                from None
