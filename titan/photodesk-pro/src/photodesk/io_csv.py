"""CSV import/export and JSON backup/restore for PhotoDesk Pro.

Imports validate row by row through the service layer, report every
bad row by its physical line number (header is row 1) without
aborting good rows, and wrap each row in a savepoint so a row that
fails halfway leaves nothing behind. Exact-duplicate rows are
flagged as warnings and can be skipped with ``skip_duplicates``.
Exports neutralise spreadsheet formula injection. Backup restore
validates the whole payload semantically (enums, dates, money,
types, all tables) in a scratch database before an atomic replace,
so a bad file never destroys live data.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3

from . import domain as d
from .errors import PhotoError, ValidationError
from .store import SCHEMA_VERSION, TABLES

APP_ID = "photodesk-pro"

CLIENT_FIELDS = ("name", "email", "phone", "client_type", "source",
                 "lead_status", "next_followup_date", "model_release",
                 "allergies", "has_pet", "is_minor", "guardian_name",
                 "guardian_consent", "notes", "active")
PHOTOGRAPHER_FIELDS = ("name", "email", "phone", "specialties",
                       "work_start", "work_end", "work_days",
                       "commission_bps", "license_expires_on",
                       "insurance_expires_on", "notes", "active")
PACKAGE_FIELDS = ("name", "session_type", "duration_min", "price",
                  "currency", "included_digitals", "included_prints",
                  "deposit_percent", "turnaround_days", "buffer_min",
                  "description", "active")
GEAR_FIELDS = ("name", "category", "serial", "status",
               "maintenance_until", "replacement", "notes", "active")
BOOKING_FIELDS = ("client", "photographer", "package", "space",
                  "shoot_date", "start", "duration_min", "location_type",
                  "location", "status", "price", "currency", "deposit",
                  "buffer_min", "travel_min", "travel_km", "travel_fee",
                  "included_digitals", "turnaround_days", "notes")
EXPENSE_FIELDS = ("category", "description", "vendor", "amount",
                  "currency", "expense_date", "vat_bps", "receipt_ref",
                  "notes")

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
    text = text.lstrip("\ufeff")  # Excel UTF-8 BOM
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header", "CSV")
    headers = [(h or "").strip().lstrip("\ufeff")
               for h in reader.fieldnames]
    if any(not h for h in headers):
        raise ValidationError(
            f"{label} CSV has an empty (unnamed) column; values in "
            "it would be silently dropped", "CSV")
    if len(headers) != len(set(headers)):
        raise ValidationError(f"{label} CSV has duplicate columns",
                              "CSV")
    unknown = [h for h in headers if h and h not in fields]
    if unknown:
        raise ValidationError(
            f"unknown {label} CSV columns: {', '.join(unknown)}", "CSV")
    rows = []
    for raw in reader:
        index = reader.line_num  # physical line number
        row, extra = {}, raw.get(None)
        for key, value in raw.items():
            if key is None:
                continue
            clean_key = key.strip().lstrip("\ufeff")
            clean_value = value.strip() if isinstance(value, str) else ""
            row[clean_key] = _unescape_cell(clean_value)
        if extra:
            row["__extra__"] = extra
        if any(v for k, v in row.items() if k != "__extra__") or extra:
            rows.append((index, row))
    return rows


def _check_extra(row):
    if row.get("__extra__"):
        raise ValidationError("row has more values than the header",
                              "CSV")


def _bool(value, field):
    if value in ("", None):
        return False
    lowered = str(value).strip().lower()
    if lowered in ("1", "true", "yes", "y"):
        return True
    if lowered in ("0", "false", "no", "n"):
        return False
    raise ValidationError(f"{field} must be yes/no", "CSV")


def _active(row):
    """Imported ``active`` flag; absent/blank column means active
    (backward compatible with exports made before the column)."""
    value = row.get("active")
    if value in ("", None):
        return True
    return _bool(value, "active")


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


def _run_import(label, fields, text, seen, key_of, create,
                skip_duplicates):
    imported, skipped, errors, warnings = 0, 0, [], []
    for index, row in _from_csv(text, fields, label):
        try:
            _check_extra(row)
            key = key_of(row)
            if key in seen and any(str(part) for part in key):
                warnings.append({"row": index,
                                 "warning": f"possible duplicate {label} "
                                            f"row {key!r}"})
                if skip_duplicates:
                    skipped += 1
                    continue
            with create[0].store.transaction():
                create[1](row)
            seen.add(key)
            imported += 1
        except PhotoError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": exc.code})
        except ValueError as exc:
            errors.append({"row": index, "error": str(exc),
                           "code": "VALUE"})
    return _result(imported, errors, warnings, skipped)


# -- clients ---------------------------------------------------------------
def export_clients(service):
    rows = []
    for client in service.list_clients(include_inactive=True):
        rows.append({**client,
                     "has_pet": "yes" if client["has_pet"] else "no",
                     "is_minor": "yes" if client["is_minor"] else "no",
                     "guardian_consent": "yes"
                     if client["guardian_consent"] else "no",
                     "active": "yes" if client["active"] else "no"})
    return _to_csv(CLIENT_FIELDS, rows)


def import_clients(service, text, skip_duplicates=False):
    seen = {(c["name"].lower(), c["email"].lower())
            for c in service.list_clients(include_inactive=True)}

    def create(row):
        client = service.add_client(
            row.get("name", ""), email=row.get("email", ""),
            phone=row.get("phone", ""),
            client_type=row.get("client_type") or "family",
            source=row.get("source") or "other",
            notes=row.get("notes", ""), allergies=row.get("allergies", ""),
            has_pet=_bool(row.get("has_pet"), "has_pet"),
            is_minor=_bool(row.get("is_minor"), "is_minor"),
            guardian_name=row.get("guardian_name", ""),
            guardian_consent=_bool(row.get("guardian_consent"),
                                   "guardian_consent"),
            model_release=row.get("model_release") or "pending",
            lead_status=row.get("lead_status") or "lead",
            next_followup_date=row.get("next_followup_date", ""))
        if not _active(row):
            service.update_client(client["id"], active=False)

    return _run_import(
        "clients", CLIENT_FIELDS, text, seen,
        lambda r: ((r.get("name") or "").lower(),
                   (r.get("email") or "").lower()),
        (service, create), skip_duplicates)


# -- photographers -----------------------------------------------------------
def export_photographers(service):
    rows = []
    for person in service.list_photographers(include_inactive=True):
        rows.append({**person,
                     "work_start": d.format_time_of_day(
                         person["work_start_min"]),
                     "work_end": d.format_time_of_day(
                         person["work_end_min"]),
                     "active": "yes" if person["active"] else "no"})
    return _to_csv(PHOTOGRAPHER_FIELDS, rows)


def import_photographers(service, text, skip_duplicates=False):
    seen = {(p["name"].lower(), p["email"].lower())
            for p in service.list_photographers(include_inactive=True)}

    def create(row):
        person = service.add_photographer(
            row.get("name", ""), email=row.get("email", ""),
            phone=row.get("phone", ""),
            specialties=row.get("specialties", ""),
            work_start=row.get("work_start") or "09:00",
            work_end=row.get("work_end") or "18:00",
            work_days=row.get("work_days") or "0,1,2,3,4",
            commission_bps=_int_or(row.get("commission_bps"),
                                   "commission_bps"),
            license_expires_on=row.get("license_expires_on", ""),
            insurance_expires_on=row.get("insurance_expires_on", ""),
            notes=row.get("notes", ""))
        if not _active(row):
            service.update_photographer(person["id"], active=False)

    return _run_import(
        "photographers", PHOTOGRAPHER_FIELDS, text, seen,
        lambda r: ((r.get("name") or "").lower(),
                   (r.get("email") or "").lower()),
        (service, create), skip_duplicates)


# -- packages ------------------------------------------------------------------
def export_packages(service):
    rows = [{**pkg, "price": d.format_decimal(pkg["price_cents"],
                                              pkg["currency"]),
             "active": "yes" if pkg["active"] else "no"}
            for pkg in service.list_packages(include_inactive=True)]
    return _to_csv(PACKAGE_FIELDS, rows)


def import_packages(service, text, skip_duplicates=False):
    seen = {(p["name"].lower(), p["session_type"])
            for p in service.list_packages(include_inactive=True)}

    def create(row):
        currency = row.get("currency") or service.settings()["currency"]
        package = service.add_package(
            row.get("name", ""),
            session_type=row.get("session_type") or "portrait",
            duration_min=_int_or(row.get("duration_min"), "duration_min",
                                 60),
            price_cents=d.parse_money(row.get("price") or "0", "price",
                                      currency),
            currency=currency,
            included_digitals=_int_or(row.get("included_digitals"),
                                      "included_digitals"),
            included_prints=_int_or(row.get("included_prints"),
                                    "included_prints"),
            deposit_percent=(_int_or(row.get("deposit_percent"),
                                     "deposit_percent")
                             if row.get("deposit_percent") else None),
            turnaround_days=_int_or(row.get("turnaround_days"),
                                    "turnaround_days", 14),
            buffer_min=(_int_or(row.get("buffer_min"), "buffer_min")
                        if row.get("buffer_min") else None),
            description=row.get("description", ""))
        if not _active(row):
            service.update_package(package["id"], active=False)

    return _run_import(
        "packages", PACKAGE_FIELDS, text, seen,
        lambda r: ((r.get("name") or "").lower(),
                   r.get("session_type") or "portrait"),
        (service, create), skip_duplicates)


# -- gear ------------------------------------------------------------------------
def export_gear(service):
    currency = service.settings()["currency"]
    rows = [{**gear, "replacement": d.format_decimal(
        gear["replacement_cents"], currency),
        "active": "yes" if gear["active"] else "no"}
        for gear in service.list_gear(include_inactive=True)]
    return _to_csv(GEAR_FIELDS, rows)


def import_gear(service, text, skip_duplicates=False):
    currency = service.settings()["currency"]
    seen = {(g["name"].lower(), g["serial"].lower())
            for g in service.list_gear(include_inactive=True)}

    def create(row):
        gear = service.add_gear(
            row.get("name", ""), category=row.get("category") or "other",
            serial=row.get("serial", ""),
            status=row.get("status") or "available",
            maintenance_until=row.get("maintenance_until", ""),
            replacement_cents=d.parse_money(
                row.get("replacement") or "0", "replacement", currency),
            notes=row.get("notes", ""))
        if not _active(row):
            service.update_gear(gear["id"], active=False)

    return _run_import(
        "gear", GEAR_FIELDS, text, seen,
        lambda r: ((r.get("name") or "").lower(),
                   (r.get("serial") or "").lower()),
        (service, create), skip_duplicates)


# -- bookings ----------------------------------------------------------------------
def export_bookings(service):
    clients = {c["id"]: c["name"]
               for c in service.list_clients(include_inactive=True)}
    people = {p["id"]: p["name"]
              for p in service.list_photographers(include_inactive=True)}
    packages = {p["id"]: p["name"]
                for p in service.list_packages(include_inactive=True)}
    spaces = {s["id"]: s["name"]
              for s in service.list_spaces(include_inactive=True)}
    rows = []
    for booking in service.list_bookings():
        rows.append({
            "client": clients.get(booking["client_id"], ""),
            "photographer": people.get(booking["photographer_id"], ""),
            "package": packages.get(booking["package_id"], ""),
            "space": spaces.get(booking["space_id"], ""),
            "shoot_date": booking["shoot_date"],
            "start": d.format_time_of_day(booking["start_min"]),
            "duration_min": booking["duration_min"],
            "location_type": booking["location_type"],
            "location": booking["location"], "status": booking["status"],
            "price": d.format_decimal(booking["price_cents"],
                                      booking["currency"]),
            "currency": booking["currency"],
            "deposit": d.format_decimal(booking["deposit_cents"],
                                        booking["currency"]),
            "buffer_min": booking["buffer_min"],
            "travel_min": booking["travel_min"],
            "travel_km": booking["travel_km"],
            "travel_fee": d.format_decimal(
                booking["travel_fee_cents"], booking["currency"]),
            "included_digitals": booking["included_digitals"],
            "turnaround_days": booking["turnaround_days"],
            "notes": booking["notes"],
        })
    return _to_csv(BOOKING_FIELDS, rows)


def _import_historical_booking(service, row, client_id, photographer_id,
                               package, space_id, status):
    """Insert a booking already past the inquiry/booked stage.

    A bookings export must round-trip once shoots progress, so
    shot/culling/editing/proofing/delivered/archived/cancelled/
    no-show rows are inserted directly with the same field
    validation the service applies at creation. No conflict or
    active-party check runs (this is history, not a new reservation)
    and no payment schedule is created (payments are not part of the
    bookings CSV). Unknown extra columns in the live schema keep
    their database defaults.
    """
    settings = service.settings()
    currency = d.validate_currency(
        row.get("currency")
        or (package["currency"] if package else settings["currency"]))
    price = (d.parse_money(row["price"], "price", currency)
             if row.get("price")
             else (package["price_cents"] if package else 0))
    price = d.require_money(price, "price_cents")
    if row.get("deposit"):
        deposit = d.parse_money(row["deposit"], "deposit", currency)
    else:
        percent = (package["deposit_percent"] if package
                   else int(settings["deposit_percent"]))
        deposit = d.percent_of(price, percent)
    deposit = d.require_money(deposit, "deposit_cents")
    if deposit > price:
        raise ValidationError("deposit cannot exceed price", "CSV")
    duration = (_int_or(row.get("duration_min"), "duration_min")
                if row.get("duration_min")
                else (package["duration_min"] if package else 60))
    duration = d.require_int(duration, "duration_min", 5, 24 * 60)
    start_min = d.parse_time_of_day(row.get("start") or "10:00",
                                    "start")
    if start_min + duration > 24 * 60:
        raise ValidationError("shoot ends after midnight", "CSV")
    location_type = d.require_choice(
        row.get("location_type") or "studio", "location_type",
        d.LOCATION_TYPES)
    shoot_date = d.date_str(row.get("shoot_date", ""), "shoot_date",
                            required=False)
    if status in d.BLOCKING_STATUSES or status == "no-show":
        if not shoot_date:
            raise ValidationError(
                f"a {status} booking needs a shoot_date", "CSV")
        if photographer_id is None:
            raise ValidationError(
                f"a {status} booking needs a photographer", "CSV")
    buffer_min = (_int_or(row.get("buffer_min"), "buffer_min")
                  if row.get("buffer_min")
                  else (package["buffer_min"] if package
                        else int(settings["buffer_min"])))
    travel_min = (_int_or(row.get("travel_min"), "travel_min")
                  if row.get("travel_min")
                  else (0 if location_type == "studio"
                        else int(settings["travel_min"])))
    travel_km = _int_or(row.get("travel_km"), "travel_km")
    if row.get("travel_fee"):
        travel_fee = d.parse_money(row["travel_fee"], "travel_fee",
                                   currency)
    elif location_type == "studio":
        travel_fee = 0
    else:
        travel_fee = d.travel_fee_cents(
            travel_km, int(settings["travel_fee_per_km_cents"]),
            int(settings["free_travel_km"]))
    turnaround = (_int_or(row.get("turnaround_days"), "turnaround_days")
                  if row.get("turnaround_days")
                  else (package["turnaround_days"] if package else 14))
    included = (_int_or(row.get("included_digitals"),
                        "included_digitals")
                if row.get("included_digitals")
                else (package["included_digitals"] if package else 0))
    shot_date = shoot_date if status in (
        "shot", "culling", "editing", "proofing", "delivered",
        "archived") else ""
    values = {
        "client_id": client_id, "photographer_id": photographer_id,
        "package_id": package["id"] if package else None,
        "space_id": space_id, "shoot_date": shoot_date,
        "start_min": start_min, "duration_min": duration,
        "buffer_min": d.require_int(buffer_min, "buffer_min", 0, 480),
        "travel_min": d.require_int(travel_min, "travel_min", 0, 720),
        "travel_km": d.require_int(travel_km, "travel_km", 0, 100000),
        "travel_fee_cents": d.require_money(travel_fee,
                                            "travel_fee_cents"),
        "location_type": location_type,
        "location": d.optional_text(row.get("location", ""),
                                    "location", 500),
        "status": status, "price_cents": price, "currency": currency,
        "deposit_cents": deposit,
        "turnaround_days": d.require_int(turnaround,
                                         "turnaround_days", 0, 365),
        "included_digitals": d.require_int(included,
                                           "included_digitals",
                                           0, 100000),
        "contract_signed": 0, "model_release_signed": 0,
        "minor_consent_signed": 0, "print_release_signed": 0,
        "weather_hold": 0, "series_id": "", "shot_date": shot_date,
        "delivered_date": "", "stage_due_date": "",
        "proof_total": 0, "proof_selected": 0, "extra_images": 0,
        "extra_image_cents": int(settings["extra_image_cents"]),
        "cancel_reason": "",
        "notes": d.optional_text(row.get("notes", ""), "notes"),
        "created_at": service.now().isoformat(),
    }
    if status in ("shot", "culling", "editing", "proofing"):
        next_stage = {"shot": "culling", "culling": "editing",
                      "editing": "proofing",
                      "proofing": "delivered"}[status]
        values["stage_due_date"] = d.stage_due_date(
            shoot_date, values["turnaround_days"],
            next_stage).isoformat()
    row_id = service.store.insert("bookings", values)
    return service.get_booking(row_id)


def import_bookings(service, text, skip_duplicates=False):
    def lookup(rows, name, label):
        if not name:
            return None
        matches = [row for row in rows if row["name"] == name]
        if not matches:
            raise ValidationError(f"unknown {label}: {name}", "CSV")
        if len(matches) > 1:
            raise ValidationError(
                f"ambiguous {label} name: {name}", "CSV")
        return matches[0]["id"]

    clients = service.list_clients(include_inactive=True)
    people = service.list_photographers(include_inactive=True)
    packages = service.list_packages(include_inactive=True)
    spaces = service.list_spaces(include_inactive=True)
    seen = set()
    names = {c["id"]: c["name"].lower() for c in clients}
    for booking in service.list_bookings():
        seen.add((names.get(booking["client_id"], ""),
                  booking["shoot_date"],
                  d.format_time_of_day(booking["start_min"])))

    def create(row):
        status = row.get("status") or "inquiry"
        if status not in d.BOOKING_STATUSES:
            raise ValidationError(
                f"status must be one of: "
                f"{', '.join(d.BOOKING_STATUSES)}", "CSV")
        client_id = lookup(clients, row.get("client", ""), "client")
        if client_id is None:
            raise ValidationError("client is required", "CSV")
        photographer_id = lookup(people, row.get("photographer", ""),
                                 "photographer")
        package_id = lookup(packages, row.get("package", ""), "package")
        space_id = lookup(spaces, row.get("space", ""), "space")
        package = next((pkg for pkg in packages
                        if pkg["id"] == package_id), None)
        if status not in ("inquiry", "booked"):
            return _import_historical_booking(
                service, row, client_id, photographer_id, package,
                space_id, status)
        currency = row.get("currency") or (
            package["currency"] if package
            else service.settings()["currency"])
        booking = service.add_booking(
            client_id, photographer_id=photographer_id,
            package_id=package_id, space_id=space_id,
            shoot_date=row.get("shoot_date", ""),
            start=row.get("start") or "10:00",
            duration_min=(_int_or(row.get("duration_min"),
                                  "duration_min")
                          if row.get("duration_min") else None),
            buffer_min=(_int_or(row.get("buffer_min"), "buffer_min")
                        if row.get("buffer_min") else None),
            travel_min=(_int_or(row.get("travel_min"), "travel_min")
                        if row.get("travel_min") else None),
            location_type=row.get("location_type") or "studio",
            location=row.get("location", ""), status=status,
            price_cents=(d.parse_money(row["price"], "price", currency)
                         if row.get("price") else None),
            currency=currency,
            deposit_cents=(d.parse_money(row["deposit"], "deposit",
                                         currency)
                           if row.get("deposit") else None),
            turnaround_days=(_int_or(row.get("turnaround_days"),
                                     "turnaround_days")
                             if row.get("turnaround_days") else None),
            travel_km=_int_or(row.get("travel_km"), "travel_km"),
            travel_fee_cents=(d.parse_money(row["travel_fee"],
                                            "travel_fee", currency)
                              if row.get("travel_fee") else None),
            notes=row.get("notes", ""))
        if row.get("included_digitals"):
            service.store.update(
                "bookings", booking["id"],
                {"included_digitals": d.require_int(
                    _int_or(row["included_digitals"],
                            "included_digitals"),
                    "included_digitals", 0, 100000)})
        return booking

    return _run_import(
        "bookings", BOOKING_FIELDS, text, seen,
        lambda r: ((r.get("client") or "").lower(),
                   r.get("shoot_date") or "",
                   r.get("start") or "10:00"),
        (service, create), skip_duplicates)


# -- expenses ----------------------------------------------------------------------
def export_expenses(service):
    rows = [{**expense, "amount": d.format_decimal(
        expense["amount_cents"], expense["currency"])}
        for expense in service.list_expenses()]
    return _to_csv(EXPENSE_FIELDS, rows)


def import_expenses(service, text, skip_duplicates=False):
    seen = {(e["category"], e["description"].lower(),
             e["amount_cents"], e["expense_date"])
            for e in service.list_expenses()}

    def create(row):
        currency = row.get("currency") or service.settings()["currency"]
        service.add_expense(
            row.get("category") or "other",
            d.parse_money(row.get("amount", ""), "amount", currency),
            expense_date=row.get("expense_date") or None,
            description=row.get("description", ""),
            vendor=row.get("vendor", ""), currency=currency,
            vat_bps=_int_or(row.get("vat_bps"), "vat_bps"),
            receipt_ref=row.get("receipt_ref", ""),
            notes=row.get("notes", ""))

    def key_of(row):
        # The duplicate key uses the effective values the import
        # would store: a blank date becomes today and a blank
        # currency becomes the settings currency.
        try:
            amount = d.parse_money(
                row.get("amount") or "0", "amount",
                row.get("currency") or service.settings()["currency"])
        except PhotoError:
            amount = -1
        return (row.get("category") or "other",
                (row.get("description") or "").lower(), amount,
                row.get("expense_date")
                or service.today().isoformat())

    return _run_import("expenses", EXPENSE_FIELDS, text, seen, key_of,
                       (service, create), skip_duplicates)


# -- JSON backup / restore -----------------------------------------------------
def backup(service):
    data = {table: service.store.all(table) for table in TABLES}
    return json.dumps({"app": APP_ID, "schema_version": SCHEMA_VERSION,
                       "exported_at": service.now().isoformat(),
                       "tables": data}, indent=2, sort_keys=True)


def _specs():
    money = ("money", 0, d.MAX_MONEY_CENTS)
    text, req = ("text",), ("text_req",)
    date, date_req = ("date",), ("date_req",)
    ts = ("ts",)
    bool01 = ("int", 0, 1)
    fk, fk_null = ("fk",), ("fk_null",)
    return {
        "settings": {"key": req, "value": text},
        "clients": {
            "id": ("id",), "name": req, "email": ("email",),
            "phone": text, "client_type": ("enum", d.CLIENT_TYPES),
            "source": ("enum", d.CLIENT_SOURCES), "notes": text,
            "allergies": text, "has_pet": bool01, "is_minor": bool01,
            "guardian_name": text, "guardian_consent": bool01,
            "model_release": ("enum", d.MODEL_RELEASE_STATUSES),
            "lead_status": ("enum", d.LEAD_STATUSES),
            "next_followup_date": date, "active": bool01,
            "created_at": ts},
        "photographers": {
            "id": ("id",), "name": req, "email": ("email",),
            "phone": text, "specialties": text,
            "work_start_min": ("int", 0, 1439),
            "work_end_min": ("int", 1, 1440), "work_days": text,
            "commission_bps": ("int", 0, 10000),
            "license_expires_on": date, "insurance_expires_on": date,
            "notes": text, "active": bool01, "created_at": ts},
        "time_off": {
            "id": ("id",), "photographer_id": fk, "start_date": date_req,
            "end_date": date_req, "reason": text, "created_at": ts},
        "packages": {
            "id": ("id",), "name": req,
            "session_type": ("enum", d.SESSION_TYPES),
            "duration_min": ("int", 5, 1440), "price_cents": money,
            "currency": ("currency",),
            "included_digitals": ("int", 0, 100000),
            "included_prints": ("int", 0, 100000),
            "deposit_percent": ("int", 0, 100),
            "turnaround_days": ("int", 0, 365),
            "buffer_min": ("int", 0, 480), "description": text,
            "active": bool01, "created_at": ts},
        "package_addons": {
            "id": ("id",), "package_id": fk, "name": req,
            "price_cents": money, "active": bool01, "created_at": ts},
        "spaces": {
            "id": ("id",), "name": req,
            "space_type": ("enum", d.SPACE_TYPES),
            "capacity": ("int", 1, 100000), "notes": text,
            "active": bool01, "created_at": ts},
        "gear": {
            "id": ("id",), "name": req,
            "category": ("enum", d.GEAR_CATEGORIES), "serial": text,
            "status": ("enum", d.GEAR_STATUSES),
            "maintenance_until": date, "replacement_cents": money,
            "assigned_photographer_id": fk_null, "notes": text,
            "active": bool01, "created_at": ts},
        "bookings": {
            "id": ("id",), "client_id": fk, "photographer_id": fk_null,
            "package_id": fk_null, "space_id": fk_null,
            "shoot_date": date, "start_min": ("int", 0, 1439),
            "duration_min": ("int", 5, 1440),
            "buffer_min": ("int", 0, 480),
            "travel_min": ("int", 0, 720),
            "travel_km": ("int", 0, 100000),
            "travel_fee_cents": money,
            "location_type": ("enum", d.LOCATION_TYPES),
            "location": text, "status": ("enum", d.BOOKING_STATUSES),
            "price_cents": money, "currency": ("currency",),
            "deposit_cents": money,
            "turnaround_days": ("int", 0, 365),
            "included_digitals": ("int", 0, 100000),
            "contract_signed": bool01, "model_release_signed": bool01,
            "minor_consent_signed": bool01,
            "print_release_signed": bool01, "weather_hold": bool01,
            "series_id": text, "shot_date": date,
            "delivered_date": date, "stage_due_date": date,
            "proof_total": ("int", 0, 1000000),
            "proof_selected": ("int", 0, 1000000),
            "extra_images": ("int", 0, 1000000),
            "extra_image_cents": money, "cancel_reason": text,
            "cancelled_on": date,
            "cancel_forfeit_percent": ("int", -1, 100),
            "cancel_forfeited_cents": ("int", -1, d.MAX_MONEY_CENTS),
            "cancel_refund_due_cents": ("int", -1, d.MAX_MONEY_CENTS),
            "notes": text, "created_at": ts},
        "booking_addons": {
            "id": ("id",), "booking_id": fk, "name": req,
            "price_cents": money, "quantity": ("int", 1, 10000),
            "created_at": ts},
        "booking_gear": {
            "id": ("id",), "booking_id": fk, "gear_id": fk,
            "status": ("enum", d.BOOKING_GEAR_STATUSES),
            "damage_fee_cents": money, "notes": text,
            "created_at": ts},
        "waitlist": {
            "id": ("id",), "client_id": fk, "package_id": fk_null,
            "photographer_id": fk_null, "space_id": fk_null,
            "preferred_date": date, "start_min": ("int", 0, 1439),
            "status": ("enum", d.WAITLIST_STATUSES),
            "booking_id": fk_null, "notes": text, "created_at": ts},
        "orders": {
            "id": ("id",), "booking_id": fk_null, "client_id": fk,
            "product_type": ("enum", d.PRODUCT_TYPES),
            "description": text, "quantity": ("int", 1, 100000),
            "unit_price_cents": money, "lab_cost_cents": money,
            "currency": ("currency",),
            "status": ("enum", d.ORDER_STATUSES), "vendor": text,
            "tracking": text, "ordered_date": date,
            "delivered_date": date, "notes": text, "created_at": ts},
        "payments": {
            "id": ("id",), "booking_id": fk_null, "client_id": fk_null,
            "order_id": fk_null, "gift_card_id": fk_null,
            "pack_id": fk_null, "invoice_id": fk_null,
            "kind": ("enum", d.PAYMENT_KINDS),
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "currency": ("currency",),
            "method": ("enum", d.PAYMENT_METHODS),
            "status": ("enum", d.PAYMENT_STATUSES),
            "due_date": date, "paid_date": date, "notes": text,
            "created_at": ts},
        "gift_cards": {
            "id": ("id",), "code": req, "initial_cents": money,
            "balance_cents": money, "currency": ("currency",),
            "status": ("enum", d.GIFT_CARD_STATUSES),
            "expires_date": date, "purchaser": text, "recipient": text,
            "notes": text, "created_at": ts},
        "gift_card_ledger": {
            "id": ("id",), "gift_card_id": fk, "booking_id": fk_null,
            "delta_cents": ("int", -d.MAX_MONEY_CENTS,
                            d.MAX_MONEY_CENTS),
            "reason": text, "idempotency_key": req, "created_at": ts},
        "packs": {
            "id": ("id",), "client_id": fk, "name": req,
            "total_credits": ("int", 1, 10000),
            "used_credits": ("int", 0, 10000), "price_cents": money,
            "currency": ("currency",), "expires_date": date,
            "status": ("enum", d.PACK_STATUSES), "notes": text,
            "created_at": ts},
        "pack_ledger": {
            "id": ("id",), "pack_id": fk, "booking_id": fk_null,
            "delta": ("int", -10000, 10000), "reason": text,
            "idempotency_key": req, "created_at": ts},
        "invoices": {
            "id": ("id",), "number": req, "client_id": fk,
            "booking_id": fk_null, "currency": ("currency",),
            "issued_date": date_req, "due_date": date,
            "status": ("enum", d.INVOICE_STATUSES),
            "vat_bps": ("int", 0, 10000), "subtotal_cents": money,
            "vat_cents": money, "total_cents": money,
            "payment_id": fk_null, "notes": text, "created_at": ts},
        "invoice_lines": {
            "id": ("id",), "invoice_id": fk, "description": req,
            "quantity": ("int", 1, 100000), "unit_cents": money,
            "vat_bps": ("int", 0, 10000), "line_total_cents": money,
            "line_vat_cents": money, "created_at": ts},
        "contracts": {
            "id": ("id",), "booking_id": fk_null, "client_id": fk,
            "kind": ("enum", d.CONTRACT_KINDS),
            "status": ("enum", d.CONTRACT_STATUSES),
            "signed_date": date, "notes": text, "created_at": ts},
        "booking_staff": {
            "id": ("id",), "booking_id": fk, "photographer_id": fk,
            "role": ("enum", d.STAFF_ROLES),
            "status": ("enum", d.ASSIGNMENT_STATUSES),
            "flat_fee_cents": money, "hourly_rate_cents": money,
            "hours_minutes": ("int", 0, 100000),
            "currency": ("currency",), "notes": text,
            "created_at": ts},
        "expenses": {
            "id": ("id",), "booking_id": fk_null,
            "photographer_id": fk_null,
            "category": ("enum", d.EXPENSE_CATEGORIES),
            "description": text, "vendor": text,
            "amount_cents": ("money", 1, d.MAX_MONEY_CENTS),
            "vat_bps": ("int", 0, 10000), "currency": ("currency",),
            "expense_date": date, "receipt_ref": text, "notes": text,
            "created_at": ts},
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
        except PhotoError:
            _bad(table, column, value, "is not a valid email")
    elif kind in ("date", "date_req"):
        if not isinstance(value, str):
            _bad(table, column, value, "must be an ISO date string")
        if value == "" and kind == "date":
            return
        try:
            d.parse_date(value, column)
        except PhotoError:
            _bad(table, column, value, "is not an ISO date")
    elif kind == "ts":
        if not isinstance(value, str):
            _bad(table, column, value, "must be an ISO timestamp")
        if value:
            try:
                d.parse_timestamp(value, column)
            except PhotoError:
                _bad(table, column, value, "is not an ISO timestamp")
    elif kind == "currency":
        if value not in d.CURRENCIES:
            _bad(table, column, value, "is not a supported currency")
    elif kind == "enum":
        if value not in spec[1]:
            _bad(table, column, value,
                 f"must be one of: {', '.join(c for c in spec[1] if c)}")
    else:  # pragma: no cover - spec table bug
        raise AssertionError(kind)


# Columns added after the first schema: a backup row may omit them
# (old backup; defaults are filled) and a live database may not have
# them yet (they are dropped on load rather than failing restore).
_OPTIONAL_COLUMNS = {
    "bookings": {"cancelled_on": "", "cancel_forfeit_percent": -1,
                 "cancel_forfeited_cents": -1,
                 "cancel_refund_due_cents": -1},
}
_INVOICE_NUMBER_RE = re.compile(r"^INV-([0-9]+)$")
_COUNTER_RE = re.compile(r"^[0-9]{1,15}$")


def _invoice_number_value(number):
    match = _INVOICE_NUMBER_RE.match(number or "")
    return int(match.group(1)) if match else 0


def _db_columns(store):
    """Actual live schema, so columns added to the store do not
    break restore of backups that contain them."""
    return {table: [row["name"] for row in store.query(
        f"PRAGMA table_info({table})")] for table in TABLES}


def _validate_backup(payload, db_columns=None):
    if not isinstance(payload, dict):
        raise ValidationError("backup must be a JSON object", "BACKUP")
    if payload.get("app") != APP_ID:
        raise ValidationError("backup was not made by PhotoDesk Pro",
                              "BACKUP")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) \
            or not isinstance(schema_version, int) \
            or schema_version != SCHEMA_VERSION:
        raise ValidationError(
            f"unsupported backup schema: {schema_version!r}", "BACKUP")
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
        optional = _OPTIONAL_COLUMNS.get(table, {})
        live = set(db_columns.get(table, ())) if db_columns else set()
        allowed = set(columns) | live
        required = set(columns) - set(optional)
        seen_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(
                    f"backup table {table} has a non-object row",
                    "BACKUP")
            extra = sorted(set(row) - allowed)
            absent = sorted(required - set(row))
            if extra or absent:
                raise ValidationError(
                    f"backup {table} row has wrong columns "
                    f"(unknown: {extra or 'none'}, "
                    f"missing: {absent or 'none'})", "BACKUP")
            for column, value in list(row.items()):
                if column in columns:
                    _validate_value(table, column, columns[column],
                                    value)
                elif value is not None and (isinstance(value, bool)
                                            or not isinstance(
                                                value, (str, int))):
                    # Column known to the live schema but not to the
                    # spec table: only plain scalars may load.
                    _bad(table, column, value, "must be text or integer")
            for column, default in optional.items():
                row.setdefault(column, default)
                if live and column not in live:
                    # Live schema predates this column; dropping the
                    # snapshot value beats failing the whole restore.
                    del row[column]
            if "id" in row:
                if row["id"] in seen_ids:
                    raise ValidationError(
                        f"backup {table} has duplicate id {row['id']}",
                        "BACKUP")
                seen_ids.add(row["id"])
    settings = {}
    for row in tables["settings"]:
        if row["key"] in settings:
            raise ValidationError(
                f"backup settings has duplicate key {row['key']!r}",
                "BACKUP")
        if row["key"] not in d.DEFAULT_SETTINGS:
            raise ValidationError(
                f"backup has unknown setting: {row['key']!r}", "BACKUP")
        settings[row["key"]] = row
    user_settings = {key: row["value"] for key, row in settings.items()
                     if key not in d.INTERNAL_SETTING_KEYS}
    try:
        normalized = d.validate_settings(user_settings)
    except PhotoError as exc:
        raise ValidationError(str(exc), "BACKUP") from None
    # Store the normalized values (e.g. currency "usd" -> "USD"),
    # never the raw backup strings.
    for key, value in normalized.items():
        settings[key]["value"] = value
    if settings.get("demo_seeded", {}).get("value", "0") not in ("0", "1"):
        raise ValidationError(
            "backup settings.demo_seeded must be 0 or 1", "BACKUP")
    counter = settings.get("invoice_counter", {}).get("value", "0")
    if not isinstance(counter, str) or not _COUNTER_RE.match(counter):
        raise ValidationError(
            "backup settings.invoice_counter must be a non-negative "
            "integer", "BACKUP")
    if "invoice_counter" in settings:
        settings["invoice_counter"]["value"] = str(int(counter))
    _validate_cross_field(tables)
    return tables


def _validate_cross_field(tables):
    """Semantic consistency: a backup the service could never have
    produced is rejected before it can replace live data."""
    def bad(message):
        raise ValidationError(f"backup {message}", "BACKUP")

    by_id = {table: {row["id"]: row for row in tables[table]}
             for table in TABLES if table != "settings"}
    clients, bookings = by_id["clients"], by_id["bookings"]
    orders, invoices = by_id["orders"], by_id["invoices"]
    gift_cards, packs = by_id["gift_cards"], by_id["packs"]
    payments = by_id["payments"]

    def ref(table, row_id, what):
        row = by_id[table].get(row_id)
        if row is None:
            bad(f"{what} references a missing {table[:-1]} {row_id}")
        return row

    for client in tables["clients"]:
        if client["is_minor"] and not client["guardian_name"].strip():
            bad("minor client has no guardian_name")
        if client["guardian_consent"] \
                and not client["guardian_name"].strip():
            bad("guardian_consent without a guardian_name")
    for person in tables["photographers"]:
        if person["work_end_min"] <= person["work_start_min"]:
            bad("photographer work_end is not after work_start")
        try:
            d.validate_work_days(person["work_days"])
        except PhotoError:
            bad("photographer work_days is invalid")
    for off in tables["time_off"]:
        ref("photographers", off["photographer_id"], "time_off")
        if off["end_date"] < off["start_date"]:
            bad("time_off ends before it starts")
    for addon in tables["package_addons"]:
        ref("packages", addon["package_id"], "package add-on")
    for gear in tables["gear"]:
        if gear["assigned_photographer_id"] is not None:
            ref("photographers", gear["assigned_photographer_id"],
                "gear assignment")

    for booking in tables["bookings"]:
        ref("clients", booking["client_id"], "booking")
        for field, table in (("photographer_id", "photographers"),
                             ("package_id", "packages"),
                             ("space_id", "spaces")):
            if booking[field] is not None:
                ref(table, booking[field], "booking")
        if booking["deposit_cents"] > booking["price_cents"]:
            bad("booking deposit exceeds its price")
        if booking["start_min"] + booking["duration_min"] > 1440:
            bad("booking ends after midnight")
        if booking["proof_selected"] > booking["proof_total"]:
            bad("proof_selected exceeds proof_total")
        expected_extra = max(
            0, booking["proof_selected"] - booking["included_digitals"])
        if booking["extra_images"] != expected_extra:
            bad("extra_images does not match proof_selected minus "
                "included_digitals")
        if booking["status"] not in ("inquiry", "cancelled") \
                and not booking["shoot_date"]:
            bad("a booked-or-later booking has no shoot_date")
        if booking["status"] in d.BLOCKING_STATUSES \
                or booking["status"] == "no-show":
            if booking["photographer_id"] is None:
                bad(f"a {booking['status']} booking has no "
                    "photographer")

    # Overlapping blocking bookings (window incl. buffer/travel,
    # adjacent days included) for one photographer or one space,
    # counting staff assignments as occupying the person too.
    def window(booking):
        travel = (booking["travel_min"]
                  if booking["location_type"] != "studio" else 0)
        base = d.parse_date(booking["shoot_date"]).toordinal() * 1440
        return (base + booking["start_min"] - travel,
                base + booking["start_min"] + booking["duration_min"]
                + booking["buffer_min"] + travel)

    def check_overlaps(groups, what):
        for key, spans in groups.items():
            spans.sort()
            furthest_end, furthest_booking = None, None
            for start, end, booking_id in spans:
                if furthest_end is not None and start < furthest_end \
                        and booking_id != furthest_booking:
                    bad(f"overlapping bookings for the same {what}")
                if furthest_end is None or end > furthest_end:
                    furthest_end, furthest_booking = end, booking_id

    by_photographer, by_space, by_person = {}, {}, {}
    for booking in tables["bookings"]:
        if booking["status"] not in d.BLOCKING_STATUSES:
            continue
        start, end = window(booking)
        span = (start, end, booking["id"])
        by_photographer.setdefault(
            booking["photographer_id"], []).append(span)
        by_person.setdefault(booking["photographer_id"], []).append(span)
        if booking["space_id"] is not None:
            by_space.setdefault(booking["space_id"], []).append(span)
    for assignment in tables["booking_staff"]:
        booking = ref("bookings", assignment["booking_id"],
                      "staff assignment")
        ref("photographers", assignment["photographer_id"],
            "staff assignment")
        if assignment["photographer_id"] == booking["photographer_id"]:
            bad("lead photographer is also assigned as staff on the "
                "same booking")
        if booking["status"] in d.BLOCKING_STATUSES and \
                assignment["status"] in ("assigned", "confirmed",
                                         "completed"):
            start, end = window(booking)
            by_person.setdefault(
                assignment["photographer_id"], []).append(
                    (start, end, booking["id"]))
    check_overlaps(by_photographer, "photographer")
    check_overlaps(by_space, "space")
    check_overlaps(by_person, "photographer (including staff)")

    for addon in tables["booking_addons"]:
        ref("bookings", addon["booking_id"], "booking add-on")
    for link in tables["booking_gear"]:
        ref("bookings", link["booking_id"], "gear reservation")
        ref("gear", link["gear_id"], "gear reservation")
    for entry in tables["waitlist"]:
        ref("clients", entry["client_id"], "waitlist entry")
        if entry["booking_id"] is not None:
            booking = ref("bookings", entry["booking_id"],
                          "waitlist entry")
            if booking["client_id"] != entry["client_id"]:
                bad("waitlist entry converted to another client's "
                    "booking")

    for order in tables["orders"]:
        ref("clients", order["client_id"], "order")
        if order["booking_id"] is not None:
            booking = ref("bookings", order["booking_id"], "order")
            if booking["client_id"] != order["client_id"]:
                bad("order references another client's booking")
            if booking["currency"] != order["currency"]:
                bad("order currency does not match its booking")
    for contract in tables["contracts"]:
        ref("clients", contract["client_id"], "contract")
        if contract["booking_id"] is not None:
            booking = ref("bookings", contract["booking_id"],
                          "contract")
            if booking["client_id"] != contract["client_id"]:
                bad("contract references another client's booking")
    for expense in tables["expenses"]:
        if expense["booking_id"] is not None:
            booking = ref("bookings", expense["booking_id"], "expense")
            if booking["currency"] != expense["currency"]:
                bad("expense currency does not match its booking")
        if expense["photographer_id"] is not None:
            ref("photographers", expense["photographer_id"], "expense")

    # Gift cards: balance is exactly the ledger sum (issue +amount,
    # redeem -amount, void -remaining balance).
    codes = set()
    for card in tables["gift_cards"]:
        if card["code"] in codes:
            bad("duplicate gift card code")
        codes.add(card["code"])
        if card["balance_cents"] > card["initial_cents"]:
            bad("gift card balance exceeds its initial amount")
        if card["status"] == "redeemed" and card["balance_cents"] != 0:
            bad("redeemed gift card still has a balance")
        if card["status"] == "active" and card["balance_cents"] == 0 \
                and card["initial_cents"] > 0:
            bad("active gift card has no balance")
        if card["status"] == "void" and card["balance_cents"] != 0:
            bad("void gift card still has a balance")
    gift_ledger_sum, gift_keys = {}, set()
    for entry in tables["gift_card_ledger"]:
        card = ref("gift_cards", entry["gift_card_id"],
                   "gift card ledger")
        if entry["idempotency_key"] in gift_keys:
            bad("duplicate gift card ledger idempotency key")
        gift_keys.add(entry["idempotency_key"])
        gift_ledger_sum[card["id"]] = \
            gift_ledger_sum.get(card["id"], 0) + entry["delta_cents"]
        if entry["booking_id"] is not None:
            booking = ref("bookings", entry["booking_id"],
                          "gift card ledger")
            if booking["currency"] != card["currency"]:
                bad("gift card redemption currency does not match "
                    "its booking")
    for card in tables["gift_cards"]:
        if gift_ledger_sum.get(card["id"], 0) != card["balance_cents"]:
            bad("gift card balance does not match its ledger")

    # Session packs: ledger issue +total, use -credits, refund
    # +credits, so used = total - sum(deltas).
    for pack in tables["packs"]:
        ref("clients", pack["client_id"], "pack")
        if pack["used_credits"] > pack["total_credits"]:
            bad("pack used_credits exceeds total_credits")
        if pack["status"] == "exhausted" \
                and pack["used_credits"] != pack["total_credits"]:
            bad("exhausted pack still has credits left")
        if pack["status"] == "active" \
                and pack["used_credits"] >= pack["total_credits"]:
            bad("active pack has no credits left")
    pack_ledger_sum, pack_keys = {}, set()
    for entry in tables["pack_ledger"]:
        pack = ref("packs", entry["pack_id"], "pack ledger")
        if entry["idempotency_key"] in pack_keys:
            bad("duplicate pack ledger idempotency key")
        pack_keys.add(entry["idempotency_key"])
        pack_ledger_sum[pack["id"]] = \
            pack_ledger_sum.get(pack["id"], 0) + entry["delta"]
        if entry["booking_id"] is not None:
            ref("bookings", entry["booking_id"], "pack ledger")
    for pack in tables["packs"]:
        used = pack["total_credits"] - pack_ledger_sum.get(pack["id"], 0)
        if used != pack["used_credits"]:
            bad("pack used_credits does not match its ledger")

    lines_by_invoice = {}
    for line in tables["invoice_lines"]:
        ref("invoices", line["invoice_id"], "invoice line")
        if line["quantity"] * line["unit_cents"] \
                != line["line_total_cents"]:
            bad("invoice line total does not match quantity and "
                "unit price")
        _, line_vat = d.vat_split(line["line_total_cents"],
                                  line["vat_bps"])
        if line_vat != line["line_vat_cents"]:
            bad("invoice line VAT does not match its total and "
                "VAT rate")
        lines_by_invoice.setdefault(line["invoice_id"], []).append(line)
    numbers = set()
    for invoice in tables["invoices"]:
        if not _INVOICE_NUMBER_RE.match(invoice["number"]):
            bad("invoice number is not in INV-<number> form")
        if invoice["number"] in numbers:
            bad("duplicate invoice number")
        numbers.add(invoice["number"])
        ref("clients", invoice["client_id"], "invoice")
        if invoice["booking_id"] is not None:
            booking = ref("bookings", invoice["booking_id"], "invoice")
            if booking["client_id"] != invoice["client_id"]:
                bad("invoice references another client's booking")
            if booking["currency"] != invoice["currency"]:
                bad("invoice currency does not match its booking")
        if invoice["due_date"] and invoice["due_date"] \
                < invoice["issued_date"]:
            bad("invoice due date is before its issue date")
        if invoice["subtotal_cents"] + invoice["vat_cents"] \
                != invoice["total_cents"]:
            bad("invoice total does not match subtotal plus VAT")
        lines = lines_by_invoice.get(invoice["id"], [])
        if sum(line["line_total_cents"] for line in lines) \
                != invoice["total_cents"]:
            bad("invoice total does not match its lines")
        if sum(line["line_vat_cents"] for line in lines) \
                != invoice["vat_cents"]:
            bad("invoice VAT does not match its lines")
        if invoice["payment_id"] is not None:
            if invoice["status"] != "paid":
                bad("unpaid invoice links a payment")
            payment = ref("payments", invoice["payment_id"], "invoice")
            if payment["invoice_id"] != invoice["id"]:
                bad("invoice payment_id points at a payment that "
                    "does not belong to the invoice")
            if payment["client_id"] != invoice["client_id"] \
                    or payment["currency"] != invoice["currency"] \
                    or payment["booking_id"] != invoice["booking_id"]:
                bad("invoice payment client/currency/booking does "
                    "not match the invoice")
            if payment["status"] != "paid" \
                    or payment["amount_cents"] != invoice["total_cents"]:
                bad("invoice payment does not settle the invoice total")

    # Payments: client/currency linkage to every linked entity, and
    # refunds never exceed money paid in the same currency, per
    # booking and per client.
    paid_booking, refund_booking = {}, {}
    paid_client, refund_client = {}, {}
    for payment in tables["payments"]:
        if payment["booking_id"] is not None:
            booking = ref("bookings", payment["booking_id"], "payment")
            if payment["client_id"] != booking["client_id"]:
                bad("payment client does not match its booking")
            if payment["currency"] != booking["currency"]:
                bad("payment currency does not match its booking")
        if payment["client_id"] is not None:
            ref("clients", payment["client_id"], "payment")
        if payment["order_id"] is not None:
            order = ref("orders", payment["order_id"], "payment")
            if payment["client_id"] != order["client_id"]:
                bad("payment client does not match its order")
            if payment["currency"] != order["currency"]:
                bad("payment currency does not match its order")
        if payment["gift_card_id"] is not None:
            card = gift_cards.get(payment["gift_card_id"])
            if card is None:
                bad("payment references a missing gift card")
            if payment["currency"] != card["currency"]:
                bad("payment currency does not match its gift card")
            if payment["kind"] != "gift-card":
                bad("gift-card payment is not labelled gift-card")
        elif payment["kind"] == "gift-card":
            bad("gift-card payment has no gift card")
        if payment["pack_id"] is not None:
            pack = packs.get(payment["pack_id"])
            if pack is None:
                bad("payment references a missing pack")
            if payment["client_id"] != pack["client_id"]:
                bad("payment client does not match its pack")
            if payment["currency"] != pack["currency"]:
                bad("payment currency does not match its pack")
            if payment["kind"] != "pack":
                bad("pack payment is not labelled pack")
        elif payment["kind"] == "pack":
            bad("pack payment has no pack")
        if payment["invoice_id"] is not None:
            invoice = invoices.get(payment["invoice_id"])
            if invoice is None:
                bad("payment references a missing invoice")
            if payment["client_id"] != invoice["client_id"]:
                bad("payment client does not match its invoice")
            if payment["currency"] != invoice["currency"]:
                bad("payment currency does not match its invoice")
            if payment["booking_id"] != invoice["booking_id"]:
                bad("payment booking does not match its invoice")
            if payment["kind"] not in ("other", "refund"):
                bad("invoice payment has an unexpected kind")
            if payment["kind"] != "refund" \
                    and invoice["payment_id"] != payment["id"]:
                bad("invoice has an unlinked non-refund payment")
        if payment["status"] != "paid":
            continue
        if payment["booking_id"] is not None:
            key = (payment["booking_id"], payment["currency"])
            target = refund_booking if payment["kind"] == "refund" \
                else paid_booking
            target[key] = target.get(key, 0) + payment["amount_cents"]
        if payment["client_id"] is not None:
            key = (payment["client_id"], payment["currency"])
            target = refund_client if payment["kind"] == "refund" \
                else paid_client
            target[key] = target.get(key, 0) + payment["amount_cents"]
    for key, refunded in refund_booking.items():
        if refunded > paid_booking.get(key, 0):
            bad("refunds exceed money paid for a booking in that "
                "currency")
    for key, refunded in refund_client.items():
        if refunded > paid_client.get(key, 0):
            bad("refunds exceed money paid by a client in that "
                "currency")


def restore(service, text, confirm_wipe=False):
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError("backup is not valid JSON",
                              "BACKUP") from None
    store = service.store
    # Capture the live invoice sequence before validating/loading:
    # restoring an older backup must never roll it backwards, or an
    # invoice number would be reused.
    live_counter = 0
    for row in store.all("settings"):
        if row["key"] == "invoice_counter" \
                and _COUNTER_RE.match(row["value"] or ""):
            live_counter = int(row["value"])
    live_highest = max(
        (_invoice_number_value(row["number"])
         for row in store.all("invoices")), default=0)
    tables = _validate_backup(payload, _db_columns(store))
    restored_counter = 0
    counter_row = None
    for row in tables["settings"]:
        if row["key"] == "invoice_counter":
            counter_row = row
            restored_counter = int(row["value"])
    restored_highest = max(
        (_invoice_number_value(row["number"])
         for row in tables["invoices"]), default=0)
    counter = max(restored_counter, live_counter, live_highest,
                  restored_highest)
    if counter_row is None:
        tables["settings"].append(
            {"key": "invoice_counter", "value": str(counter)})
    else:
        counter_row["value"] = str(counter)
    total_rows = sum(len(tables[t]) for t in TABLES
                     if t != "settings")
    if total_rows == 0 and not confirm_wipe \
            and not store.is_empty():
        raise ValidationError(
            "this backup is empty and restoring it would wipe the "
            "live database; pass confirm_wipe / --yes if that is "
            "really intended", "BACKUP")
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
        except PhotoError as exc:
            raise ValidationError(str(exc), "BACKUP") from None
        except (sqlite3.Error, OverflowError) as exc:
            raise ValidationError(f"backup could not be loaded: {exc}",
                                  "BACKUP") from None
        if violations:
            raise ValidationError("backup has broken references",
                                  "BACKUP")

    if in_transaction:
        work()
    else:
        with store.transaction():
            work()
