"""CSV import/export and JSON backup/restore for TailorDesk Pro.

Imports validate row by row through the service layer, report every
bad row by its physical line number (header is row 1) without
aborting good rows, and wrap each row in a savepoint so a row that
fails halfway leaves nothing behind. Exact-duplicate rows are
flagged as warnings and can be skipped with ``skip_duplicates``.
Exports neutralise spreadsheet formula injection. Backup restore
validates the whole payload semantically (enums, dates, money,
types, all 17 tables) in a scratch database before an atomic
replace, so a bad file never destroys live data.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3

from . import domain as d
from .errors import TailorError, ValidationError
from .store import SCHEMA_VERSION, TABLES

APP_ID = "tailordesk-pro"

CLIENT_FIELDS = ("name", "email", "phone", "source", "notes",
                 "active")
PRICE_FIELDS = ("code", "name", "alteration_type", "garment_type",
                "base", "turnaround_days", "notes", "active")
ITEM_FIELDS = ("sku", "name", "category", "unit", "quantity",
               "reorder", "cost", "supplier", "notes", "active")
EXPENSE_FIELDS = ("category", "description", "amount", "spent_on",
                  "vendor", "notes")

_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r", "|", "%")


def _escape_cell(value):
    if isinstance(value, str) and value:
        stripped = value.lstrip("'")
        if stripped[:1] in _FORMULA_LEADERS:
            # Covers both "=cmd" and a legitimate "'=legit": the
            # extra apostrophe makes the round trip unambiguous.
            return "'" + value
    return value


def _unescape_cell(value):
    if isinstance(value, str) and value[:1] == "'":
        stripped = value[1:].lstrip("'")
        if stripped[:1] in _FORMULA_LEADERS:
            return value[1:]
    return value


def _to_csv(fields, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({f: _escape_cell(row.get(f, ""))
                         for f in fields})
    return buffer.getvalue()


def _from_csv(text, fields, label):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{label} CSV is empty", "CSV")
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header", "CSV")
    headers = [(h or "").strip().lstrip("\ufeff")
               for h in reader.fieldnames]
    if any(not h for h in headers):
        raise ValidationError(
            f"{label} CSV has an empty column header", "CSV")
    if len(headers) != len(set(headers)):
        raise ValidationError(
            f"{label} CSV has duplicate columns", "CSV")
    unknown = [h for h in headers if h not in fields]
    if unknown:
        raise ValidationError(
            f"unknown {label} CSV columns: {', '.join(unknown)}",
            "CSV")
    rows = []
    raw_rows = []
    try:
        for raw in reader:
            raw_rows.append((reader.line_num, raw))
    except csv.Error as exc:
        raise ValidationError(
            f"{label} CSV could not be parsed: {exc}", "CSV") from None
    for index, raw in raw_rows:
        row = {}
        extra = raw.get(None)
        for key, value in raw.items():
            if key is None:
                continue
            clean_key = key.strip().lstrip("\ufeff")
            clean_value = value.strip() if isinstance(value, str) \
                else ""
            row[clean_key] = _unescape_cell(clean_value)
        if extra:
            row["__extra__"] = extra
        if any(v for k, v in row.items() if k != "__extra__") \
                or extra:
            rows.append((index, row))
    return rows


def _check_extra(row):
    if row.get("__extra__"):
        raise ValidationError(
            "row has more values than the header", "CSV")


def _int_or(value, field, default=0):
    if value in ("", None):
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        raise ValidationError(f"{field} must be an integer",
                              "CSV") from None


def _active_or(row):
    value = str(row.get("active") or "1").strip().lower()
    if value in ("1", "true", "yes"):
        return True
    if value in ("0", "false", "no"):
        return False
    raise ValidationError("active must be 1 or 0", "CSV")


def _result(imported, errors, warnings, skipped):
    return {"imported": imported, "errors": errors,
            "warnings": warnings, "skipped_duplicates": skipped}


def _import_rows(service, rows, existing_keys, key_of, create,
                 skip_duplicates):
    imported, errors, warnings, skipped = 0, [], [], 0
    seen = set(existing_keys)
    for index, row in rows:
        try:
            _check_extra(row)
            key = key_of(row)
            if key in seen:
                warnings.append({
                    "row": index,
                    "warning": "exact duplicate of an existing "
                               "record"})
                if skip_duplicates:
                    skipped += 1
                    continue
            with service.store.transaction():
                create(row)
            seen.add(key)
            imported += 1
        except TailorError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, warnings, skipped)


# -- clients ----------------------------------------------------------
def export_clients(service):
    return _to_csv(CLIENT_FIELDS, [
        {**{f: row[f] for f in CLIENT_FIELDS if f != "active"},
         "active": row["active"]}
        for row in service.list_clients(include_inactive=True)])


def import_clients(service, text, skip_duplicates=False):
    rows = _from_csv(text, CLIENT_FIELDS, "clients")
    existing = {(r["name"].lower(), r["email"].lower(),
                 r["phone"], r["source"], r["notes"],
                 bool(r["active"])) for r in
                service.list_clients(include_inactive=True)}

    def key_of(row):
        return (row.get("name", "").lower(),
                row.get("email", "").lower(), row.get("phone", ""),
                row.get("source") or "walk-in",
                row.get("notes", ""), _active_or(row))

    def create(row):
        client = service.add_client(
            row.get("name", ""), email=row.get("email", ""),
            phone=row.get("phone", ""),
            source=row.get("source") or "walk-in",
            notes=row.get("notes", ""))
        if not _active_or(row):
            service.deactivate_client(client["id"])

    return _import_rows(service, rows, existing, key_of, create,
                        skip_duplicates)


# -- price list ---------------------------------------------------------
def export_price_list(service):
    currency = service.settings()["currency"]
    return _to_csv(PRICE_FIELDS, [{
        "code": r["code"], "name": r["name"],
        "alteration_type": r["alteration_type"],
        "garment_type": r["garment_type"],
        "base": d.format_decimal(r["base_cents"], currency),
        "turnaround_days": r["turnaround_days"],
        "notes": r["notes"], "active": r["active"],
    } for r in service.list_price_items(include_inactive=True)])


def import_price_list(service, text, skip_duplicates=False):
    rows = _from_csv(text, PRICE_FIELDS, "price list")
    currency = service.settings()["currency"]
    existing = {(r["code"], r["name"], r["alteration_type"],
                 r["garment_type"], r["base_cents"],
                 r["turnaround_days"], r["notes"],
                 bool(r["active"])) for r in
                service.list_price_items(include_inactive=True)}

    def key_of(row):
        try:
            base = d.parse_money(row.get("base") or "0", "base",
                                 currency)
        except TailorError:
            base = -1
        return (row.get("code", ""), row.get("name", ""),
                row.get("alteration_type") or "other",
                row.get("garment_type") or "other", base,
                _int_or(row.get("turnaround_days"),
                        "turnaround_days", 7),
                row.get("notes", ""), _active_or(row))

    def create(row):
        item = service.add_price_item(
            row.get("code", ""), row.get("name", ""),
            alteration_type=row.get("alteration_type") or "other",
            garment_type=row.get("garment_type") or "other",
            base_cents=d.parse_money(row.get("base") or "0",
                                     "base", currency),
            turnaround_days=_int_or(row.get("turnaround_days"),
                                    "turnaround_days", 7),
            notes=row.get("notes", ""))
        if not _active_or(row):
            service.deactivate_price_item(item["id"])

    return _import_rows(service, rows, existing, key_of, create,
                        skip_duplicates)


# -- inventory ----------------------------------------------------------
def export_items(service):
    currency = service.settings()["currency"]
    return _to_csv(ITEM_FIELDS, [{
        "sku": r["sku"], "name": r["name"],
        "category": r["category"], "unit": r["unit"],
        "quantity": d.format_quantity(r["quantity_milli"]),
        "reorder": d.format_quantity(r["reorder_milli"]),
        "cost": d.format_decimal(r["cost_cents"], currency),
        "supplier": r["supplier"], "notes": r["notes"],
        "active": r["active"],
    } for r in service.list_items(include_inactive=True)])


def import_items(service, text, skip_duplicates=False):
    rows = _from_csv(text, ITEM_FIELDS, "inventory")
    currency = service.settings()["currency"]
    existing = {(r["sku"], r["name"], r["category"], r["unit"],
                 r["quantity_milli"], r["reorder_milli"],
                 r["cost_cents"], r["supplier"], r["notes"],
                 bool(r["active"])) for r in
                service.list_items(include_inactive=True)}

    def key_of(row):
        def qty(field):
            try:
                return d.parse_quantity(row.get(field) or "0", field)
            except TailorError:
                return -1
        try:
            cost = d.parse_money(row.get("cost") or "0", "cost",
                                 currency)
        except TailorError:
            cost = -1
        return (row.get("sku", ""), row.get("name", ""),
                row.get("category") or "notions",
                row.get("unit") or "piece", qty("quantity"),
                qty("reorder"), cost, row.get("supplier", ""),
                row.get("notes", ""), _active_or(row))

    def create(row):
        item = service.add_item(
            row.get("sku", ""), row.get("name", ""),
            category=row.get("category") or "notions",
            unit=row.get("unit") or "piece",
            quantity_milli=d.parse_quantity(
                row.get("quantity") or "0", "quantity"),
            reorder_milli=d.parse_quantity(
                row.get("reorder") or "0", "reorder"),
            cost_cents=d.parse_money(row.get("cost") or "0",
                                     "cost", currency),
            supplier=row.get("supplier", ""),
            notes=row.get("notes", ""))
        if not _active_or(row):
            service.deactivate_item(item["id"])

    return _import_rows(service, rows, existing, key_of, create,
                        skip_duplicates)


# -- expenses -----------------------------------------------------------
def export_expenses(service):
    currency = service.settings()["currency"]
    return _to_csv(EXPENSE_FIELDS, [{
        "category": r["category"], "description": r["description"],
        "amount": d.format_decimal(r["amount_cents"], currency),
        "spent_on": r["spent_on"], "vendor": r["vendor"],
        "notes": r["notes"],
    } for r in service.list_expenses()])


def import_expenses(service, text, skip_duplicates=False):
    rows = _from_csv(text, EXPENSE_FIELDS, "expenses")
    currency = service.settings()["currency"]
    existing = {(r["category"], r["description"],
                 r["amount_cents"], r["spent_on"], r["vendor"],
                 r["notes"]) for r in service.list_expenses()}

    def key_of(row):
        try:
            amount = d.parse_money(row.get("amount") or "0",
                                   "amount", currency)
        except TailorError:
            amount = -1
        return (row.get("category", ""), row.get("description", ""),
                amount, row.get("spent_on", ""),
                row.get("vendor", ""), row.get("notes", ""))

    def create(row):
        service.add_expense(
            row.get("category") or "other",
            d.parse_money(row.get("amount") or "0", "amount",
                          currency),
            description=row.get("description", ""),
            spent_on=row.get("spent_on", ""),
            vendor=row.get("vendor", ""),
            notes=row.get("notes", ""))

    return _import_rows(service, rows, existing, key_of, create,
                        skip_duplicates)


# -- JSON backup / restore ----------------------------------------------
def backup(service):
    data = {table: service.store.all(table) for table in TABLES}
    return json.dumps({"app": APP_ID,
                       "schema_version": SCHEMA_VERSION,
                       "exported_at": service.now().isoformat(),
                       "tables": data}, indent=2, sort_keys=True)


def _specs():
    money = ("money", 0, d.MAX_MONEY_CENTS)
    text, req = ("text",), ("text_req",)
    date, date_req = ("date",), ("date_req",)
    ts, ts_req = ("ts",), ("ts_req",)
    bool01 = ("int", 0, 1)
    fk, fk_null = ("fk",), ("fk_null",)
    measure = ("int", 0, 5000)
    qty = ("int", 0, d.MAX_QTY_MILLI)
    specs = {
        "settings": {"key": req, "value": text},
        "clients": {
            "id": ("id",), "name": req, "email": ("email",),
            "phone": text,
            "source": ("enum", d.CLIENT_SOURCES), "notes": text,
            "active": bool01, "created_at": ts},
        "tailors": {
            "id": ("id",), "name": req,
            "role": ("enum", d.TAILOR_ROLES), "email": ("email",),
            "phone": text, "hourly_rate_cents": money,
            "piece_rate_bps": ("int", 0, 10000), "notes": text,
            "active": bool01, "created_at": ts},
        "price_list": {
            "id": ("id",), "code": req, "name": req,
            "alteration_type": ("enum", d.ALTERATION_TYPES),
            "garment_type": ("enum", d.GARMENT_TYPES),
            "base_cents": money,
            "turnaround_days": ("int", 0, 365), "notes": text,
            "active": bool01, "created_at": ts},
        "garments": {
            "id": ("id",), "client_id": fk, "tag": req,
            "garment_type": ("enum", d.GARMENT_TYPES),
            "description": text, "brand": text, "colour": text,
            "size_label": text,
            "condition": ("enum", d.GARMENT_CONDITIONS),
            "declared_value_cents": money, "intake_on": date,
            "notes": text, "created_at": ts},
        "jobs": {
            "id": ("id",), "client_id": fk, "garment_id": fk,
            "measurement_profile_id": fk_null,
            "status": ("enum", d.JOB_STATUSES),
            "rush_tier": ("enum", d.RUSH_TIERS),
            "rush_percent": ("int", 0, 500),
            "discount_cents": money,
            "deposit_percent": ("int", 0, 100), "intake_on": date,
            "promised_on": date, "ready_on": date,
            "picked_up_on": date, "disposed_on": date,
            "storage_assessed_through": date,
            "currency": ("currency",), "notes": text,
            "created_at": ts},
        "job_lines": {
            "id": ("id",), "job_id": fk, "price_list_id": fk_null,
            "alteration_type": ("enum", d.ALTERATION_TYPES),
            "description": req, "quantity": ("int", 1, 10000),
            "unit_cents": money, "line_total_cents": money,
            "notes": text, "created_at": ts},
        "fittings": {
            "id": ("id",), "job_id": fk, "tailor_id": fk_null,
            "kind": ("enum", d.FITTING_KINDS),
            "starts_at": ts_req, "ends_at": ts_req, "room": text,
            "status": ("enum", d.FITTING_STATUSES),
            "outcome": text, "notes": text, "created_at": ts},
        "payments": {
            "id": ("id",), "job_id": fk_null, "client_id": fk,
            "label": ("enum", d.PAYMENT_LABELS),
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "due_on": date, "paid_on": date,
            "method": ("enum", d.PAYMENT_METHODS),
            "invoice_id": fk_null, "is_charge": bool01,
            "notes": text,
            "created_at": ts},
        "invoices": {
            "id": ("id",), "number": req, "job_id": fk_null,
            "client_id": fk, "issued_on": date_req,
            "due_on": date,
            "status": ("enum", d.INVOICE_STATUSES),
            "currency": ("currency",), "subtotal_cents": money,
            "vat_cents": money, "total_cents": money,
            "notes": text, "created_at": ts},
        "invoice_lines": {
            "id": ("id",), "invoice_id": fk, "description": req,
            "quantity": ("int", 1, 10000), "unit_cents": money,
            "vat_bps": ("int", 0, 10000),
            "line_total_cents": money, "line_vat_cents": money,
            "created_at": ts},
        "inventory_items": {
            "id": ("id",), "sku": req, "name": req,
            "category": ("enum", d.INVENTORY_CATEGORIES),
            "unit": ("enum", d.INVENTORY_UNITS),
            "quantity_milli": qty, "reorder_milli": qty,
            "cost_cents": money, "supplier": text, "notes": text,
            "active": bool01, "created_at": ts},
        "inventory_moves": {
            "id": ("id",), "item_id": fk, "job_id": fk_null,
            "kind": ("enum", d.MOVE_KINDS),
            "quantity_milli": ("int", -d.MAX_QTY_MILLI,
                               d.MAX_QTY_MILLI),
            "balance_after_milli": qty, "moved_on": date,
            "notes": text, "created_at": ts},
        "job_assignments": {
            "id": ("id",), "job_id": fk, "tailor_id": fk,
            "stage": ("enum", d.OPEN_JOB_STATUSES),
            "status": ("enum", d.ASSIGNMENT_STATUSES),
            "piece_cents": money, "hourly_rate_cents": money,
            "hours_x100": ("int", 0, 100000),
            "completed_on": date, "paid_on": date, "notes": text,
            "created_at": ts},
        "expenses": {
            "id": ("id",),
            "category": ("enum", d.EXPENSE_CATEGORIES),
            "description": text,
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "spent_on": date, "vendor": text, "notes": text,
            "created_at": ts},
        "damage_claims": {
            "id": ("id",), "job_id": fk_null, "garment_id": fk,
            "client_id": fk,
            "claim_type": ("enum", d.CLAIM_TYPES),
            "status": ("enum", d.CLAIM_STATUSES),
            "claimed_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "settled_cents": money, "opened_on": date,
            "resolved_on": date, "description": text,
            "notes": text, "created_at": ts},
    }
    profile = {"id": ("id",), "client_id": fk,
               "version": ("int", 1, 100000), "label": text,
               "notes": text, "created_at": ts}
    for field in d.MEASUREMENT_FIELDS:
        profile[field] = measure
    specs["measurement_profiles"] = profile
    return specs


def _bad(table, column, value, why):
    raise ValidationError(
        f"backup {table}.{column} {why}: {value!r}", "BACKUP")


def _validate_value(table, column, spec, value):
    kind = spec[0]
    if kind in ("id", "fk"):
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 1:
            _bad(table, column, value,
                 "must be a positive integer id")
    elif kind == "fk_null":
        if value is not None and (isinstance(value, bool)
                                  or not isinstance(value, int)
                                  or value < 1):
            _bad(table, column, value, "must be an id or null")
    elif kind in ("int", "money"):
        if isinstance(value, bool) or not isinstance(value, int):
            _bad(table, column, value, "must be an integer")
        if not spec[1] <= value <= spec[2]:
            _bad(table, column, value,
                 f"must be between {spec[1]} and {spec[2]}")
    elif kind in ("text", "text_req"):
        if not isinstance(value, str):
            _bad(table, column, value, "must be text")
        if kind == "text_req" and not value.strip():
            _bad(table, column, value, "must not be empty")
        if len(value) > 5000:
            _bad(table, column, value[:40], "is too long")
    elif kind == "email":
        if not isinstance(value, str):
            _bad(table, column, value, "must be text")
        try:
            d.optional_email(value, column)
        except TailorError:
            _bad(table, column, value, "is not a valid email")
    elif kind in ("date", "date_req"):
        if not isinstance(value, str):
            _bad(table, column, value,
                 "must be an ISO date string")
        if value == "" and kind == "date":
            return
        try:
            d.parse_date(value, column)
        except TailorError:
            _bad(table, column, value, "is not an ISO date")
    elif kind in ("ts", "ts_req"):
        if not isinstance(value, str):
            _bad(table, column, value, "must be an ISO timestamp")
        if value == "" and kind == "ts":
            return
        try:
            d.parse_timestamp(value, column)
        except TailorError:
            _bad(table, column, value, "is not an ISO timestamp")
    elif kind == "currency":
        if value not in d.CURRENCIES:
            _bad(table, column, value,
                 "is not a supported currency")
    elif kind == "enum":
        if value not in spec[1]:
            _bad(table, column, value,
                 f"must be one of: "
                 f"{', '.join(c for c in spec[1] if c)}")
    else:  # pragma: no cover
        raise AssertionError(kind)


def _validate_backup(payload):
    if not isinstance(payload, dict):
        raise ValidationError("backup must be a JSON object",
                              "BACKUP")
    if payload.get("app") != APP_ID:
        raise ValidationError(
            "backup was not made by TailorDesk Pro", "BACKUP")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"unsupported backup schema: "
            f"{payload.get('schema_version')}", "BACKUP")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("backup has no tables object",
                              "BACKUP")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(
            f"backup has unknown tables: "
            f"{', '.join(sorted(unknown))}", "BACKUP")
    missing = set(TABLES) - set(tables)
    if missing:
        raise ValidationError(
            f"backup is missing tables: "
            f"{', '.join(sorted(missing))}", "BACKUP")
    specs = _specs()
    _normalize_legacy(tables)
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(
                f"backup table {table} is not a list", "BACKUP")
        columns = specs[table]
        seen_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(
                    f"backup table {table} has a non-object row",
                    "BACKUP")
            if set(row) != set(columns):
                extra = sorted(set(row) - set(columns))
                absent = sorted(set(columns) - set(row))
                raise ValidationError(
                    f"backup {table} row has wrong columns "
                    f"(unknown: {extra or 'none'}, "
                    f"missing: {absent or 'none'})", "BACKUP")
            for column, spec in columns.items():
                _validate_value(table, column, spec, row[column])
            if "id" in row:
                if row["id"] in seen_ids:
                    raise ValidationError(
                        f"backup {table} has duplicate id "
                        f"{row['id']}", "BACKUP")
                seen_ids.add(row["id"])
    settings = {}
    for row in tables["settings"]:
        if row["key"] in settings:
            raise ValidationError(
                f"backup settings has duplicate key {row['key']!r}",
                "BACKUP")
        if row["key"] not in d.DEFAULT_SETTINGS:
            raise ValidationError(
                f"backup has unknown setting: {row['key']!r}",
                "BACKUP")
        settings[row["key"]] = row["value"]
    user_settings = {k: v for k, v in settings.items()
                     if k not in d.INTERNAL_SETTING_KEYS}
    try:
        cleaned = d.validate_settings(user_settings)
    except TailorError as exc:
        raise ValidationError(str(exc), "BACKUP") from None
    # Store the validated/normalised values (e.g. currency case),
    # and fill any missing keys with defaults instead of silently
    # dropping them from the restored settings table.
    settings.update(cleaned)
    for key, value in d.DEFAULT_SETTINGS.items():
        settings.setdefault(key, value)
    if settings.get("demo_seeded", "0") not in ("0", "1"):
        raise ValidationError(
            "backup settings.demo_seeded must be 0 or 1", "BACKUP")
    _validate_internal_settings(settings)
    tables["settings"] = [{"key": k, "value": settings[k]}
                          for k in sorted(settings)]
    _validate_cross_field(tables, settings)
    return tables


def _normalize_legacy(tables):
    """Fill columns added after the first release when restoring
    an older backup, using the old semantics as defaults."""
    settings = {}
    if isinstance(tables.get("settings"), list):
        for row in tables["settings"]:
            if isinstance(row, dict):
                settings[row.get("key")] = row.get("value")
    try:
        deposit = int(settings.get("deposit_percent", "50"))
    except (TypeError, ValueError):
        deposit = 50
    tailor_rates = {}
    if isinstance(tables.get("tailors"), list):
        for row in tables["tailors"]:
            if isinstance(row, dict):
                tailor_rates[row.get("id")] = \
                    row.get("hourly_rate_cents", 0)
    defaults = {
        "jobs": {"deposit_percent": deposit, "disposed_on": ""},
        "payments": {"is_charge": None},  # label-dependent below
        "job_assignments": {"hourly_rate_cents": None},
    }
    for table, columns in defaults.items():
        rows = tables.get(table)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for column, value in columns.items():
                if column not in row:
                    if table == "payments":
                        row[column] = 1 if row.get("label") == \
                            "storage-fee" else 0
                    elif table == "job_assignments":
                        row[column] = tailor_rates.get(
                            row.get("tailor_id"), 0)
                    else:
                        row[column] = value


def _validate_internal_settings(settings):
    def bad(message):
        raise ValidationError(f"backup settings {message}",
                              "BACKUP")

    high = settings.get("invoice_high_water", "0")
    if not isinstance(high, str) or not high.isdigit():
        bad("invoice_high_water must be a non-negative integer")
    for key in ("retired_tags", "retired_price_codes",
                "retired_skus"):
        try:
            values = json.loads(settings.get(key, "[]"))
        except (TypeError, ValueError):
            bad(f"{key} must be a JSON list")
        if not isinstance(values, list) or not all(
                isinstance(v, str) for v in values):
            bad(f"{key} must be a JSON list of strings")
        for value in values:
            try:
                d.validate_tag(value, key)
            except TailorError:
                bad(f"{key} contains an invalid identity value")
        settings[key] = json.dumps(sorted(set(values)))
    try:
        versions = json.loads(
            settings.get("measurement_version_high_water", "{}"))
    except (TypeError, ValueError):
        bad("measurement_version_high_water must be a JSON object")
    if not isinstance(versions, dict) or not all(
            str(k).isdigit() and isinstance(v, int)
            and not isinstance(v, bool) and v >= 0
            for k, v in versions.items()):
        bad("measurement_version_high_water must map client ids "
            "to non-negative integers")
    settings["measurement_version_high_water"] = json.dumps(
        {str(k): v for k, v in versions.items()}, sort_keys=True)


def _validate_cross_field(tables, settings=None):
    def bad(message):
        raise ValidationError(f"backup {message}", "BACKUP")

    settings = settings or {}
    clients = {c["id"]: c for c in tables["clients"]}
    garments = {g["id"]: g for g in tables["garments"]}
    jobs = {j["id"]: j for j in tables["jobs"]}
    invoices = {i["id"]: i for i in tables["invoices"]}
    items = {i["id"]: i for i in tables["inventory_items"]}

    def check_tag(value, what):
        try:
            d.validate_tag(value, what)
        except TailorError:
            bad(f"{what} is not a valid identity value: {value!r}")

    # Identity grammar + uniqueness.
    for table, column in (("garments", "tag"),
                          ("price_list", "code"),
                          ("inventory_items", "sku")):
        values = [r[column] for r in tables[table]]
        for value in values:
            check_tag(value, f"{table}.{column}")
        if len(values) != len(set(values)):
            bad(f"{table} {column} values are not unique")
    for client in tables["clients"]:
        try:
            d.optional_phone(client["phone"])
        except TailorError:
            bad("client phone is invalid")

    # Measurement profiles: plausible ranges, unique versions.
    profiles = {}
    for profile in tables["measurement_profiles"]:
        key = (profile["client_id"], profile["version"])
        if key in profiles:
            bad("duplicate measurement profile version")
        profiles[key] = profile
        try:
            d.validate_measurements(
                {f: profile[f] for f in d.MEASUREMENT_FIELDS})
        except TailorError as exc:
            bad(f"measurement profile is invalid: {exc}")

    # Jobs: ownership, dates, one live job per garment, discount cap.
    lines_by_job = {}
    for line in tables["job_lines"]:
        if line["quantity"] * line["unit_cents"] != \
                line["line_total_cents"]:
            bad("job line total does not match quantity x unit")
        lines_by_job.setdefault(line["job_id"], []).append(line)
    live_by_garment = {}
    for job in tables["jobs"]:
        garment = garments.get(job["garment_id"])
        if garment and garment["client_id"] != job["client_id"]:
            bad("job garment belongs to a different client")
        if job["measurement_profile_id"] is not None:
            profile = next(
                (p for p in tables["measurement_profiles"]
                 if p["id"] == job["measurement_profile_id"]), None)
            if profile and profile["client_id"] != job["client_id"]:
                bad("job measurement profile belongs to a "
                    "different client")
        if not job["intake_on"]:
            bad("job has no intake_on date")
        if job["promised_on"] and \
                job["promised_on"] < job["intake_on"]:
            bad("job promised before intake")
        if job["rush_tier"] == "none" and job["rush_percent"]:
            bad("job rush_percent set without a rush tier")
        subtotal = sum(l["line_total_cents"]
                       for l in lines_by_job.get(job["id"], []))
        rush = d.percent_of(subtotal, job["rush_percent"])
        if job["discount_cents"] > subtotal + rush:
            bad("job discount exceeds subtotal plus rush fee")
        if subtotal + rush > d.MAX_MONEY_CENTS:
            bad("job total is too large")
        if job["status"] not in d.TERMINAL_JOB_STATUSES:
            if job["garment_id"] in live_by_garment:
                bad("garment has more than one live job")
            live_by_garment[job["garment_id"]] = job["id"]
        if job["status"] in ("ready", "unclaimed", "picked-up",
                             "disposed"):
            if not job["ready_on"]:
                bad(f"{job['status']} job has no ready_on date")
            if not lines_by_job.get(job["id"]):
                bad(f"{job['status']} job has no work lines")
        if job["ready_on"] and job["ready_on"] < job["intake_on"]:
            bad("job ready before intake")
        if job["status"] == "picked-up":
            if not job["picked_up_on"]:
                bad("picked-up job has no picked_up_on date")
            if job["picked_up_on"] < job["ready_on"]:
                bad("job picked up before it was ready")
        elif job["picked_up_on"]:
            bad("job has picked_up_on but is not picked-up")
        if job["status"] == "disposed":
            if job["disposed_on"] and \
                    job["disposed_on"] < job["ready_on"]:
                bad("job disposed before it was ready")
        elif job["disposed_on"]:
            bad("job has disposed_on but is not disposed")
        if job["storage_assessed_through"] and job["ready_on"] and \
                job["storage_assessed_through"] < job["ready_on"]:
            bad("storage assessed before the job was ready")

    # Payments: ownership, charge flag, refund cap, invoice links.
    paid_by_job, refunded_by_job = {}, {}
    for payment in tables["payments"]:
        job = jobs.get(payment["job_id"]) \
            if payment["job_id"] is not None else None
        if job and payment["client_id"] != job["client_id"]:
            bad("payment client does not match job client")
        if payment["is_charge"] and \
                payment["label"] != "storage-fee":
            bad("only storage-fee payments can be charges")
        if payment["invoice_id"] is not None:
            invoice = invoices.get(payment["invoice_id"])
            if invoice:
                if invoice["client_id"] != payment["client_id"]:
                    bad("payment client does not match invoice "
                        "client")
                if invoice["job_id"] != payment["job_id"]:
                    bad("payment job does not match invoice job")
                if invoice["status"] != "paid":
                    bad("payment is linked to a non-paid invoice")
        if payment["job_id"] is not None and payment["paid_on"]:
            if payment["label"] == "refund":
                refunded_by_job[payment["job_id"]] = \
                    refunded_by_job.get(payment["job_id"], 0) + \
                    payment["amount_cents"]
            elif payment["label"] != "damage-settlement":
                paid_by_job[payment["job_id"]] = \
                    paid_by_job.get(payment["job_id"], 0) + \
                    payment["amount_cents"]
    for job_id, refunded in refunded_by_job.items():
        if refunded > paid_by_job.get(job_id, 0):
            bad("refunds exceed money held for a job")

    # Picked-up jobs must be settled or carry an override note.
    try:
        grace = int(settings.get("storage_grace_days", "14"))
        fee = int(settings.get("storage_fee_cents_per_day", "100"))
    except (TypeError, ValueError):
        grace, fee = 14, 100
    for job in tables["jobs"]:
        if job["status"] != "picked-up":
            continue
        lines = lines_by_job.get(job["id"], [])
        subtotal = sum(l["line_total_cents"] for l in lines)
        total = subtotal + d.percent_of(subtotal,
                                        job["rush_percent"]) \
            - job["discount_cents"]
        assessed = sum(
            p["amount_cents"] for p in tables["payments"]
            if p["job_id"] == job["id"]
            and p["label"] == "storage-fee" and p["is_charge"])
        accrued = d.storage_fee_cents(
            job["ready_on"], job["picked_up_on"], grace, fee) \
            if job["ready_on"] and job["picked_up_on"] else 0
        balance = total + max(assessed, accrued) \
            - paid_by_job.get(job["id"], 0) \
            + refunded_by_job.get(job["id"], 0)
        if balance > 0 and "Unpaid pickup override:" not in \
                job["notes"]:
            bad("picked-up job has an unpaid balance and no "
                "override reason")

    # Fittings: duration cap and no double-booking.
    scheduled = []
    for fitting in tables["fittings"]:
        starts = d.parse_timestamp(fitting["starts_at"])
        ends = d.parse_timestamp(fitting["ends_at"])
        if ends <= starts:
            bad("fitting ends before it starts")
        if (ends - starts).total_seconds() > 8 * 3600:
            bad("fitting exceeds 8 hours")
        job = jobs.get(fitting["job_id"])
        if fitting["status"] == "scheduled":
            if job and job["status"] in d.TERMINAL_JOB_STATUSES:
                bad("scheduled fitting on a terminal job")
            scheduled.append((fitting, starts, ends))
    for i, (one, o_start, o_end) in enumerate(scheduled):
        for other, t_start, t_end in scheduled[i + 1:]:
            if not (o_start < t_end and t_start < o_end):
                continue
            if one["tailor_id"] is not None and \
                    one["tailor_id"] == other["tailor_id"]:
                bad("tailor is double-booked in fittings")
            room_one = " ".join(one["room"].split()).casefold()
            room_two = " ".join(other["room"].split()).casefold()
            if room_one and room_one == room_two:
                bad("room is double-booked in fittings")

    # Invoices: number grammar, VAT arithmetic, one live per job.
    lines_by_invoice = {}
    for line in tables["invoice_lines"]:
        net = line["quantity"] * line["unit_cents"]
        gross, vat = d.add_vat(net, line["vat_bps"])
        if line["line_vat_cents"] != vat or \
                line["line_total_cents"] != gross:
            bad("invoice line VAT/total does not match quantity, "
                "unit price and vat_bps")
        lines_by_invoice.setdefault(line["invoice_id"],
                                    []).append(line)
    numbers = [i["number"] for i in tables["invoices"]]
    if len(numbers) != len(set(numbers)):
        bad("invoice numbers are not unique")
    live_invoice_jobs = set()
    for invoice in tables["invoices"]:
        if not re.fullmatch(r"INV-\d{4,}", invoice["number"]):
            bad(f"invoice number is malformed: "
                f"{invoice['number']!r}")
        if invoice["due_on"] and \
                invoice["due_on"] < invoice["issued_on"]:
            bad("invoice due date is before its issue date")
        job = jobs.get(invoice["job_id"]) \
            if invoice["job_id"] is not None else None
        if job:
            if invoice["client_id"] != job["client_id"]:
                bad("invoice client does not match job client")
            if invoice["currency"] != job["currency"]:
                bad("invoice currency does not match job currency")
            if invoice["status"] != "void":
                if invoice["job_id"] in live_invoice_jobs:
                    bad("job has more than one live invoice")
                live_invoice_jobs.add(invoice["job_id"])
        lines = lines_by_invoice.get(invoice["id"], [])
        if not lines:
            bad("invoice has no lines")
        if sum(l["line_total_cents"] - l["line_vat_cents"]
               for l in lines) != invoice["subtotal_cents"]:
            bad("invoice subtotal does not match its lines")
        if sum(l["line_vat_cents"] for l in lines) != \
                invoice["vat_cents"]:
            bad("invoice VAT does not match its lines")
        if invoice["subtotal_cents"] + invoice["vat_cents"] != \
                invoice["total_cents"]:
            bad("invoice total does not match subtotal plus VAT")
        if invoice["total_cents"] <= 0:
            bad("invoice total must be more than zero")
        if invoice["total_cents"] > d.MAX_MONEY_CENTS:
            bad("invoice total is too large")

    # Inventory: move signs, running balance, quantity reconciliation.
    moves_by_item = {}
    for move in tables["inventory_moves"]:
        quantity = move["quantity_milli"]
        if quantity == 0:
            bad("inventory move quantity is zero")
        if move["kind"] in ("consumption", "waste") and quantity > 0:
            bad("consumption/waste move must be negative")
        if move["kind"] in ("restock", "return") and quantity < 0:
            bad("restock/return move must be positive")
        moves_by_item.setdefault(move["item_id"], []).append(move)
    for item_id, item in items.items():
        running = 0
        for move in sorted(moves_by_item.get(item_id, []),
                           key=lambda m: m["id"]):
            running += move["quantity_milli"]
            if running < 0:
                bad("inventory balance goes negative")
            if move["balance_after_milli"] != running:
                bad("inventory balance_after does not match the "
                    "running balance")
        if running != item["quantity_milli"]:
            bad("inventory quantity does not match its moves")

    # Assignments: paid implies done; no live work on cancelled jobs.
    for assignment in tables["job_assignments"]:
        if assignment["paid_on"] and \
                assignment["status"] != "done":
            bad("paid assignment is not done")
        if assignment["status"] == "done" and \
                not assignment["completed_on"]:
            bad("done assignment has no completed_on date")
        if assignment["status"] != "done" and \
                assignment["completed_on"]:
            bad("assignment has completed_on but is not done")
        job = jobs.get(assignment["job_id"])
        if job and job["status"] in ("cancelled", "disposed") and \
                assignment["status"] in ("assigned",
                                         "in-progress"):
            bad("live assignment on a cancelled/disposed job")

    # Claims: settlement consistency and ownership.
    for claim in tables["damage_claims"]:
        if claim["settled_cents"] > claim["claimed_cents"]:
            bad("claim settled above claimed amount")
        garment = garments.get(claim["garment_id"])
        if garment and claim["client_id"] != garment["client_id"]:
            bad("claim client does not match garment client")
        job = jobs.get(claim["job_id"]) \
            if claim["job_id"] is not None else None
        if job and job["garment_id"] != claim["garment_id"]:
            bad("claim job is for a different garment")
        if claim["status"] == "rejected":
            if claim["settled_cents"] != 0:
                bad("rejected claim has a settlement amount")
            if not claim["resolved_on"]:
                bad("rejected claim has no resolved_on date")
        elif claim["status"] == "settled":
            if claim["settled_cents"] <= 0:
                bad("settled claim has no settlement amount")
            if not claim["resolved_on"]:
                bad("settled claim has no resolved_on date")
        elif claim["resolved_on"]:
            bad("open claim has a resolved_on date")



def restore(service, text, confirm_wipe=False):
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError("backup is not valid JSON",
                              "BACKUP") from None
    tables = _validate_backup(payload)
    store = service.store
    total_rows = sum(len(tables[t]) for t in TABLES
                     if t != "settings")
    if total_rows == 0 and not confirm_wipe and \
            store.all("clients"):
        raise ValidationError(
            "this backup is empty and restoring it would wipe the "
            "live database; pass confirm_wipe / --yes if that is "
            "really intended", "BACKUP")
    _merge_identity_marks(service, tables)
    from .store import Store
    scratch = Store(":memory:")
    try:
        _load_tables(scratch, tables)
    finally:
        scratch.close()
    with store.transaction():
        _load_tables(store, tables, in_transaction=True)
    return {table: len(tables[table]) for table in TABLES}


def _merge_identity_marks(service, tables):
    """High-water marks and identity tombstones only ever move
    forward: restoring an older backup must not resurrect invoice
    numbers, garment tags, price codes, SKUs or measurement
    versions that were already handed out."""
    store = service.store
    settings = {row["key"]: row["value"]
                for row in tables["settings"]}

    def retired(key):
        try:
            values = json.loads(settings.get(key, "[]"))
        except ValueError:
            values = []
        return set(values) if isinstance(values, list) else set()

    live = store.settings()
    marks = {
        "retired_tags": retired("retired_tags")
        | service._retired("retired_tags")
        | {g["tag"] for g in store.all("garments")},
        "retired_price_codes": retired("retired_price_codes")
        | service._retired("retired_price_codes")
        | {r["code"] for r in store.all("price_list")},
        "retired_skus": retired("retired_skus")
        | service._retired("retired_skus")
        | {r["sku"] for r in store.all("inventory_items")},
    }
    for key, values in marks.items():
        settings[key] = json.dumps(sorted(values))
    highest = 0
    for source in (settings.get("invoice_high_water", "0"),
                   live.get("invoice_high_water", "0")):
        try:
            highest = max(highest, int(source))
        except (TypeError, ValueError):
            pass
    for invoice in list(tables["invoices"]) + store.all("invoices"):
        match = re.fullmatch(r"INV-(\d+)", invoice["number"] or "")
        if match:
            highest = max(highest, int(match.group(1)))
    settings["invoice_high_water"] = str(highest)
    versions = {}
    for raw in (settings.get("measurement_version_high_water",
                             "{}"),
                live.get("measurement_version_high_water", "{}")):
        try:
            parsed = json.loads(raw or "{}")
        except ValueError:
            parsed = {}
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                versions[str(key)] = max(
                    versions.get(str(key), 0), int(value))
    for profile in list(tables["measurement_profiles"]) + \
            store.all("measurement_profiles"):
        key = str(profile["client_id"])
        versions[key] = max(versions.get(key, 0),
                            profile["version"])
    settings["measurement_version_high_water"] = json.dumps(
        versions, sort_keys=True)
    tables["settings"] = [{"key": k, "value": settings[k]}
                          for k in sorted(settings)]


def _load_tables(store, tables, in_transaction=False):
    def work():
        try:
            store.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(TABLES):
                store.execute(f"DELETE FROM {table}")
            for table in TABLES:
                for row in tables[table]:
                    store.insert(table, dict(row))
            violations = store.query("PRAGMA foreign_key_check")
        except TailorError as exc:
            raise ValidationError(str(exc), "BACKUP") from None
        except (sqlite3.Error, OverflowError) as exc:
            raise ValidationError(
                f"backup could not be loaded: {exc}",
                "BACKUP") from None
        if violations:
            raise ValidationError(
                "backup has broken references", "BACKUP")

    if in_transaction:
        work()
    else:
        with store.transaction():
            work()
