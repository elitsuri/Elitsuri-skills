"""CSV import/export and JSON backup/restore for WeddingDesk Pro.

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
import sqlite3

from . import domain as d
from .errors import ValidationError, WeddingError
from .store import SCHEMA_VERSION, TABLES

APP_ID = "weddingdesk-pro"

GUEST_FIELDS = ("name", "household", "email", "phone", "side",
                "rsvp_status", "plus_one", "plus_one_name", "meal",
                "dietary", "allergies", "table", "checked_in")
VENDOR_FIELDS = ("name", "category", "contact_name", "email", "phone",
                 "rating", "insurance_expires_on", "license_expires_on",
                 "notes")
BUDGET_FIELDS = ("category", "description", "planned", "actual",
                 "vat_bps", "notes")
PAYMENT_FIELDS = ("kind", "label", "amount", "due_on", "paid_on",
                  "method", "vendor", "notes")

_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r", "|", "%")


def _escape_cell(value):
    """Prefix formula-leading text so Excel/Sheets show it as text."""
    if isinstance(value, str) and value[:1] in _FORMULA_LEADERS:
        return "'" + value
    return value


def _unescape_cell(value):
    if isinstance(value, str) and value[:1] == "'" \
            and value[1:2] in _FORMULA_LEADERS:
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
    # Excel exports UTF-8 with a BOM; tolerate it (minor 5).
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header", "CSV")
    headers = [(h or "").strip().lstrip("\ufeff")
               for h in reader.fieldnames]
    if len(headers) != len(set(headers)):
        raise ValidationError(
            f"{label} CSV has duplicate columns", "CSV")
    unknown = [h for h in headers if h and h not in fields]
    if unknown:
        raise ValidationError(
            f"unknown {label} CSV columns: {', '.join(unknown)}",
            "CSV")
    rows = []
    for raw in reader:
        # Physical line number: blank lines must not skew reports.
        index = reader.line_num
        row = {}
        extra = raw.get(None)
        for key, value in raw.items():
            if key is None:
                continue
            clean_key = key.strip().lstrip("\ufeff")
            if not clean_key:
                continue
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


def _bool(value, field):
    if value in ("", None):
        return False
    lowered = str(value).strip().lower()
    if lowered in ("1", "true", "yes", "y"):
        return True
    if lowered in ("0", "false", "no", "n"):
        return False
    raise ValidationError(f"{field} must be yes/no", "CSV")


def _int_or(value, field, default=0):
    if value in ("", None):
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        raise ValidationError(f"{field} must be an integer",
                              "CSV") from None


def _result(imported, errors, warnings, skipped):
    return {"imported": imported, "errors": errors,
            "warnings": warnings, "skipped_duplicates": skipped}


# -- guests ---------------------------------------------------------------
def export_guests(service, wedding_id):
    tables = {t["id"]: t["name"]
              for t in service.list_tables(wedding_id)}
    rows = []
    for guest in service.list_guests(wedding_id):
        rows.append({**guest,
                     "plus_one": "yes" if guest["plus_one"] else "no",
                     "checked_in": "yes" if guest["checked_in"]
                     else "no",
                     "table": tables.get(guest["table_id"], "")})
    return _to_csv(GUEST_FIELDS, rows)


def import_guests(service, wedding_id, text, skip_duplicates=False):
    service.get_wedding(wedding_id)
    tables = {t["name"]: t["id"]
              for t in service.list_tables(wedding_id)}
    seen = {(g["name"].lower(), g["household"].lower(),
             g["email"].lower())
            for g in service.list_guests(wedding_id)}
    imported, skipped, errors, warnings = 0, 0, [], []
    for index, row in _from_csv(text, GUEST_FIELDS, "guests"):
        try:
            _check_extra(row)
            key = ((row.get("name") or "").lower(),
                   (row.get("household") or "").lower(),
                   (row.get("email") or "").lower())
            duplicate = key in seen and bool(key[0])
            if duplicate:
                warnings.append({
                    "row": index,
                    "warning": "possible duplicate guest "
                               f"{row.get('name', '')!r}"})
                if skip_duplicates:
                    skipped += 1
                    continue
            table_id = None
            if row.get("table"):
                if row["table"] not in tables:
                    raise ValidationError(
                        f"unknown table: {row['table']}", "CSV")
                table_id = tables[row["table"]]
            checked_in = _bool(row.get("checked_in"), "checked_in")
            rsvp = row.get("rsvp_status") or "invited"
            if checked_in and rsvp != "confirmed":
                raise ValidationError(
                    "only a confirmed guest can be checked in",
                    "CSV")
            # One savepoint per row: a failure leaves no guest.
            with service.store.transaction():
                guest = service.add_guest(
                    wedding_id, row.get("name", ""),
                    household=row.get("household", ""),
                    email=row.get("email", ""),
                    phone=row.get("phone", ""),
                    side=row.get("side") or "both",
                    rsvp_status=rsvp,
                    plus_one=_bool(row.get("plus_one"), "plus_one"),
                    plus_one_name=row.get("plus_one_name", ""),
                    meal=row.get("meal", ""),
                    dietary=row.get("dietary", ""),
                    allergies=row.get("allergies", ""),
                    table_id=table_id)
                if checked_in:
                    service.check_in_guest(guest["id"])
            seen.add(key)
            imported += 1
        except WeddingError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, warnings, skipped)


# -- vendors ---------------------------------------------------------------
def export_vendors(service):
    return _to_csv(VENDOR_FIELDS, service.list_vendors(
        include_inactive=True))


def import_vendors(service, text, skip_duplicates=False):
    seen = {(v["name"].lower(), v["category"], v["email"].lower())
            for v in service.list_vendors(include_inactive=True)}
    imported, skipped, errors, warnings = 0, 0, [], []
    for index, row in _from_csv(text, VENDOR_FIELDS, "vendors"):
        try:
            _check_extra(row)
            key = ((row.get("name") or "").lower(),
                   row.get("category") or "other",
                   (row.get("email") or "").lower())
            if key in seen and key[0]:
                warnings.append({
                    "row": index,
                    "warning": "possible duplicate vendor "
                               f"{row.get('name', '')!r}"})
                if skip_duplicates:
                    skipped += 1
                    continue
            with service.store.transaction():
                service.add_vendor(
                    row.get("name", ""),
                    category=row.get("category") or "other",
                    contact_name=row.get("contact_name", ""),
                    email=row.get("email", ""),
                    phone=row.get("phone", ""),
                    rating=_int_or(row.get("rating"), "rating"),
                    insurance_expires_on=row.get(
                        "insurance_expires_on", ""),
                    license_expires_on=row.get(
                        "license_expires_on", ""),
                    notes=row.get("notes", ""))
            seen.add(key)
            imported += 1
        except WeddingError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, warnings, skipped)


# -- budget ------------------------------------------------------------------
def export_budget(service, wedding_id):
    currency = service.get_wedding(wedding_id)["currency"]
    rows = []
    for line in service.list_budget_lines(wedding_id):
        rows.append({**line,
                     "planned": d.format_decimal(
                         line["planned_cents"], currency),
                     "actual": d.format_decimal(
                         line["actual_cents"], currency)})
    return _to_csv(BUDGET_FIELDS, rows)


def import_budget(service, wedding_id, text, skip_duplicates=False):
    currency = service.get_wedding(wedding_id)["currency"]
    seen = {(line["category"], line["description"].lower(),
             line["planned_cents"], line["actual_cents"])
            for line in service.list_budget_lines(wedding_id)}
    imported, skipped, errors, warnings = 0, 0, [], []
    for index, row in _from_csv(text, BUDGET_FIELDS, "budget"):
        try:
            _check_extra(row)
            planned = d.parse_money(row.get("planned") or "0",
                                    "planned", currency)
            actual = d.parse_money(row.get("actual") or "0",
                                   "actual", currency)
            key = (row.get("category") or "misc",
                   (row.get("description") or "").lower(),
                   planned, actual)
            if key in seen:
                warnings.append({
                    "row": index,
                    "warning": "possible duplicate budget line"})
                if skip_duplicates:
                    skipped += 1
                    continue
            with service.store.transaction():
                service.add_budget_line(
                    wedding_id, category=key[0],
                    description=row.get("description", ""),
                    planned_cents=planned, actual_cents=actual,
                    vat_bps=(_int_or(row.get("vat_bps"), "vat_bps")
                             if row.get("vat_bps") else None),
                    notes=row.get("notes", ""))
            seen.add(key)
            imported += 1
        except WeddingError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, warnings, skipped)


# -- payments ------------------------------------------------------------------
def export_payments(service, wedding_id):
    currency = service.get_wedding(wedding_id)["currency"]
    bookings = {b["id"]: b for b in
                service.list_vendor_bookings(wedding_id)}
    rows = []
    for payment in service.list_payments(wedding_id):
        booking = bookings.get(payment["vendor_booking_id"])
        rows.append({**payment,
                     "amount": d.format_decimal(
                         payment["amount_cents"], currency),
                     "vendor": booking["vendor_name"] if booking
                     else ""})
    return _to_csv(PAYMENT_FIELDS, rows)


def import_payments(service, wedding_id, text, skip_duplicates=False):
    currency = service.get_wedding(wedding_id)["currency"]
    bookings = {b["vendor_name"]: b["id"] for b in
                service.list_vendor_bookings(wedding_id)}
    booking_names = {b["id"]: b["vendor_name"] for b in
                     service.list_vendor_bookings(wedding_id)}
    seen = {(p["kind"], p["label"], p["amount_cents"], p["due_on"],
             p["paid_on"],
             booking_names.get(p["vendor_booking_id"], ""))
            for p in service.list_payments(wedding_id)}
    imported, skipped, errors, warnings = 0, 0, [], []
    for index, row in _from_csv(text, PAYMENT_FIELDS, "payments"):
        try:
            _check_extra(row)
            kind = row.get("kind") or "client"
            booking_id = None
            if kind == "vendor":
                if row.get("vendor") not in bookings:
                    raise ValidationError(
                        f"vendor not booked for this wedding: "
                        f"{row.get('vendor', '')}", "CSV")
                booking_id = bookings[row["vendor"]]
            amount = d.parse_money(row.get("amount", ""), "amount",
                                   currency)
            # Validate the whole row before inserting anything.
            paid_on = d.date_str(row.get("paid_on", ""), "paid_on",
                                 required=False)
            due_on = d.date_str(row.get("due_on", ""), "due_on",
                                required=False)
            key = (kind, row.get("label") or "installment", amount,
                   due_on, paid_on, row.get("vendor", ""))
            if key in seen:
                warnings.append({
                    "row": index,
                    "warning": "possible duplicate payment"})
                if skip_duplicates:
                    skipped += 1
                    continue
            with service.store.transaction():
                payment = service.add_payment(
                    wedding_id, kind=kind,
                    label=row.get("label") or "installment",
                    amount_cents=amount, due_on=due_on,
                    vendor_booking_id=booking_id,
                    method=row.get("method") or "bank-transfer",
                    notes=row.get("notes", ""))
                if paid_on:
                    service.record_payment(payment["id"], paid_on)
            seen.add(key)
            imported += 1
        except WeddingError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, warnings, skipped)


# -- JSON backup / restore -----------------------------------------------------
def backup(service):
    data = {table: service.store.all(table) for table in TABLES}
    return json.dumps({"app": APP_ID, "schema_version": SCHEMA_VERSION,
                       "exported_at": service.now().isoformat(),
                       "tables": data}, indent=2, sort_keys=True)


# Semantic column specs for restore: a structurally valid backup
# with bogus enums/dates/money must be rejected before it can brick
# the live database (C2).
def _specs():
    money = ("money", 0, d.MAX_MONEY_CENTS)
    text, req = ("text",), ("text_req",)
    date, date_req = ("date",), ("date_req",)
    ts, ts_req = ("ts",), ("ts_req",)
    bool01 = ("int", 0, 1)
    fk, fk_null = ("fk",), ("fk_null",)
    return {
        "settings": {"key": req, "value": text},
        "weddings": {
            "id": ("id",), "partner1_name": req, "partner2_name": text,
            "email": ("email",), "phone": text, "wedding_date": date,
            "venue_name": text,
            "venue_capacity": ("int_null", 1, 100000),
            "guest_estimate": ("int", 0, 100000),
            "package_tier": ("enum", d.PACKAGE_TIERS),
            "package_price_cents": money,
            "currency": ("currency",),
            "status": ("enum", d.WEDDING_STATUSES),
            "source": ("enum", d.LEAD_SOURCES),
            "contingency_percent": ("int", 0, 100), "notes": text,
            "active": bool01, "created_at": ts},
        "vendors": {
            "id": ("id",), "name": req,
            "category": ("enum", d.VENDOR_CATEGORIES),
            "contact_name": text, "email": ("email",), "phone": text,
            "rating": ("int", 0, 5),
            "insurance_expires_on": date,
            "license_expires_on": date, "notes": text,
            "active": bool01, "created_at": ts},
        "vendor_bookings": {
            "id": ("id",), "wedding_id": fk, "vendor_id": fk,
            "contract_status": ("enum", d.CONTRACT_STATUSES),
            "total_cents": money, "deposit_cents": money,
            "deposit_due_on": date, "balance_due_on": date,
            "arrival_time": ("time",), "notes": text,
            "created_at": ts},
        "budget_lines": {
            "id": ("id",), "wedding_id": fk,
            "category": ("enum", d.BUDGET_CATEGORIES),
            "description": text, "planned_cents": money,
            "actual_cents": money, "vat_bps": ("int", 0, 10000),
            "vendor_booking_id": fk_null, "notes": text,
            "created_at": ts},
        "seating_tables": {
            "id": ("id",), "wedding_id": fk, "name": req,
            "capacity": ("int", 1, 100), "notes": text,
            "created_at": ts},
        "guests": {
            "id": ("id",), "wedding_id": fk, "name": req,
            "household": text, "email": ("email",), "phone": text,
            "side": ("enum", d.GUEST_SIDES),
            "rsvp_status": ("enum", d.RSVP_STATUSES),
            "plus_one": bool01, "plus_one_name": text,
            "meal": ("enum", d.MEAL_CHOICES), "dietary": text,
            "allergies": text, "table_id": fk_null,
            "checked_in": bool01, "notes": text, "created_at": ts},
        "tasks": {
            "id": ("id",), "wedding_id": fk, "title": req,
            "owner": text, "due_on": date,
            "status": ("enum", d.TASK_STATUSES),
            "template_key": text, "notes": text, "created_at": ts},
        "timeline_events": {
            "id": ("id",), "wedding_id": fk, "title": req,
            "kind": ("enum", d.TIMELINE_KINDS),
            "starts_at": ts_req, "ends_at": ts,
            "vendor_booking_id": fk_null, "location": text,
            "notes": text, "created_at": ts},
        "payments": {
            "id": ("id",), "wedding_id": fk,
            "vendor_booking_id": fk_null,
            "kind": ("enum", d.PAYMENT_KINDS),
            "label": ("enum", d.PAYMENT_LABELS),
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "due_on": date, "paid_on": date,
            "method": ("enum", d.PAYMENT_METHODS),
            "invoice_id": fk_null, "notes": text, "created_at": ts},
        "invoices": {
            "id": ("id",), "number": req, "wedding_id": fk,
            "issued_on": date_req, "due_on": date,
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
        "refunds": {
            "id": ("id",), "wedding_id": fk,
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "reason": text, "days_before": ("int", -36500, 36500),
            "percent": ("int", 0, 100), "paid_on": date,
            "method": ("enum", d.PAYMENT_METHODS),
            "created_at": ts},
        "staff": {
            "id": ("id",), "name": req,
            "role": ("enum", d.STAFF_ROLES), "email": ("email",),
            "phone": text, "hourly_rate_cents": money,
            "commission_bps": ("int", 0, 10000), "notes": text,
            "active": bool01, "created_at": ts},
        "assignments": {
            "id": ("id",), "wedding_id": fk, "staff_id": fk,
            "role": ("enum", d.STAFF_ROLES),
            "shift_starts_at": ts, "shift_ends_at": ts,
            "hours_x100": ("int", 0, 10000),
            "commission_cents": money, "notes": text,
            "created_at": ts},
        "inventory_items": {
            "id": ("id",), "sku": req, "name": req,
            "category": ("enum", d.INVENTORY_CATEGORIES),
            "quantity": ("int", 0, 100000),
            "replacement_cents": money, "notes": text,
            "active": bool01, "created_at": ts},
        "reservations": {
            "id": ("id",), "wedding_id": fk, "item_id": fk,
            "quantity": ("int", 1, 100000), "reserved_on": date,
            "returned_qty": ("int", 0, 100000),
            "damaged_qty": ("int", 0, 100000),
            "lost_qty": ("int", 0, 100000),
            "damage_fee_cents": money,
            "status": ("enum", d.RESERVATION_STATUSES),
            "notes": text, "created_at": ts},
    }


def _bad(table, column, value, why):
    raise ValidationError(
        f"backup {table}.{column} {why}: {value!r}", "BACKUP")


def _validate_value(table, column, spec, value):
    kind = spec[0]
    if kind in ("id", "fk"):
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 1:
            _bad(table, column, value, "must be a positive integer id")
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
    elif kind == "int_null":
        if value is not None:
            _validate_value(table, column,
                            ("int", spec[1], spec[2]), value)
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
        except WeddingError:
            _bad(table, column, value, "is not a valid email")
    elif kind in ("date", "date_req"):
        if not isinstance(value, str):
            _bad(table, column, value, "must be an ISO date string")
        if value == "" and kind == "date":
            return
        try:
            d.parse_date(value, column)
        except WeddingError:
            _bad(table, column, value, "is not an ISO date")
    elif kind in ("ts", "ts_req"):
        if not isinstance(value, str):
            _bad(table, column, value, "must be an ISO timestamp")
        if value == "" and kind == "ts":
            return
        try:
            d.parse_timestamp(value, column)
        except WeddingError:
            _bad(table, column, value, "is not an ISO timestamp")
    elif kind == "time":
        if not isinstance(value, str):
            _bad(table, column, value, "must be HH:MM")
        if value:
            try:
                d.parse_time_of_day(value, column)
            except WeddingError:
                _bad(table, column, value, "must be HH:MM")
    elif kind == "currency":
        if value not in d.CURRENCIES:
            _bad(table, column, value, "is not a supported currency")
    elif kind == "enum":
        if value not in spec[1]:
            _bad(table, column, value,
                 f"must be one of: {', '.join(c for c in spec[1] if c)}")
    else:  # pragma: no cover - spec table bug
        raise AssertionError(kind)


def _validate_backup(payload):
    if not isinstance(payload, dict):
        raise ValidationError("backup must be a JSON object", "BACKUP")
    if payload.get("app") != APP_ID:
        raise ValidationError("backup was not made by WeddingDesk Pro",
                              "BACKUP")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"unsupported backup schema: "
            f"{payload.get('schema_version')}", "BACKUP")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("backup has no tables object", "BACKUP")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(
            f"backup has unknown tables: {', '.join(sorted(unknown))}",
            "BACKUP")
    missing = set(TABLES) - set(tables)
    if missing:
        # A truncated backup must never restore as a silent wipe.
        raise ValidationError(
            f"backup is missing tables: {', '.join(sorted(missing))}",
            "BACKUP")
    specs = _specs()
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"backup table {table} is not a list",
                                  "BACKUP")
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
    # Settings: known keys only, values validated.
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
        d.validate_settings(user_settings)
    except WeddingError as exc:
        raise ValidationError(str(exc), "BACKUP") from None
    if settings.get("demo_seeded", "0") not in ("0", "1"):
        raise ValidationError(
            "backup settings.demo_seeded must be 0 or 1", "BACKUP")
    _validate_cross_field(tables)
    return tables


def _validate_cross_field(tables):
    def bad(message):
        raise ValidationError(f"backup {message}", "BACKUP")

    bookings = {b["id"]: b for b in tables["vendor_bookings"]}
    for booking in tables["vendor_bookings"]:
        if booking["deposit_cents"] > booking["total_cents"]:
            bad("vendor booking deposit exceeds its total")
    seating = {t["id"]: t for t in tables["seating_tables"]}
    for guest in tables["guests"]:
        table = seating.get(guest["table_id"])
        if table and table["wedding_id"] != guest["wedding_id"]:
            bad("guest is seated at another wedding's table")
    for table_name in ("budget_lines", "timeline_events"):
        for row in tables[table_name]:
            booking = bookings.get(row["vendor_booking_id"])
            if booking and booking["wedding_id"] != row["wedding_id"]:
                bad(f"{table_name} references another wedding's "
                    f"vendor booking")
    for event in tables["timeline_events"]:
        if event["ends_at"] and d.parse_timestamp(event["ends_at"]) \
                <= d.parse_timestamp(event["starts_at"]):
            bad("timeline event ends before it starts")
    for payment in tables["payments"]:
        booking = bookings.get(payment["vendor_booking_id"])
        if payment["kind"] == "vendor" and booking is None:
            bad("vendor payment has no vendor booking")
        if payment["kind"] == "client" \
                and payment["vendor_booking_id"] is not None:
            bad("client payment references a vendor booking")
        if booking and booking["wedding_id"] != payment["wedding_id"]:
            bad("payment references another wedding's vendor booking")
    lines_by_invoice = {}
    for line in tables["invoice_lines"]:
        if line["quantity"] * line["unit_cents"] \
                + line["line_vat_cents"] != line["line_total_cents"]:
            bad("invoice line total does not match quantity, unit "
                "price and VAT")
        lines_by_invoice.setdefault(line["invoice_id"],
                                    []).append(line)
    for invoice in tables["invoices"]:
        if invoice["due_on"] and invoice["due_on"] \
                < invoice["issued_on"]:
            bad("invoice due date is before its issue date")
        if invoice["subtotal_cents"] + invoice["vat_cents"] \
                != invoice["total_cents"]:
            bad("invoice total does not match subtotal plus VAT")
        lines = lines_by_invoice.get(invoice["id"], [])
        if sum(line["line_total_cents"] for line in lines) \
                != invoice["total_cents"]:
            bad("invoice total does not match its lines")
    for assignment in tables["assignments"]:
        if bool(assignment["shift_starts_at"]) != bool(
                assignment["shift_ends_at"]):
            bad("staff shift has only one end")
        if assignment["shift_starts_at"] and d.parse_timestamp(
                assignment["shift_ends_at"]) <= d.parse_timestamp(
                assignment["shift_starts_at"]):
            bad("staff shift ends before it starts")
    for res in tables["reservations"]:
        if res["returned_qty"] + res["damaged_qty"] \
                + res["lost_qty"] > res["quantity"]:
            bad("reservation returns exceed the reserved quantity")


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
    if total_rows == 0 and not confirm_wipe and store.all("weddings"):
        raise ValidationError(
            "this backup is empty and restoring it would wipe the "
            "live database; pass confirm_wipe / --yes if that is "
            "really intended", "BACKUP")
    # Dry-run into a scratch in-memory store first: foreign keys and
    # unique constraints must hold before we touch live data.
    from .store import Store
    scratch = Store(":memory:")
    try:
        _load_tables(scratch, tables)
    finally:
        scratch.close()
    with store.transaction():
        _load_tables(store, tables, in_transaction=True)
    return {table: len(tables[table]) for table in TABLES}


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
        except WeddingError as exc:
            raise ValidationError(str(exc), "BACKUP") from None
        except (sqlite3.Error, OverflowError) as exc:
            raise ValidationError(f"backup could not be loaded: "
                                  f"{exc}", "BACKUP") from None
        if violations:
            raise ValidationError(
                "backup has broken references", "BACKUP")
    if in_transaction:
        work()
    else:
        with store.transaction():
            work()
