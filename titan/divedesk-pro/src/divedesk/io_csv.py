"""CSV import/export and JSON backup/restore for DiveDesk Pro.

CSV imports are all-or-nothing with row-numbered errors, accept an
Excel BOM and minimal column sets, and exports neutralize
spreadsheet formula injection (a leading quote is itself escaped
by doubling, so '=cmd and ''=cmd round-trip exactly; surrounding
whitespace in imported cells is normalized, as it is when records
are created).

Backup is checksummed JSON (format v2; v1 backups are migrated on
restore). Restore verifies the checksum and then validates
settings, types, ranges, enums, uniqueness, every cross-table
reference, counters, money consistency (record totals recomputed
from lines, payments capped at totals and tied by tender to the
gift-card ledger, gift balances never above the issued amount,
stock moves tied to the sales/jobs that caused them, issued
invoices tied to their record) and cross-entity state consistency
(equipment status vs checked-out rentals and open jobs, safety
gates on live rentals/bookings, QC state, capacity limits, no
overlapping bookings or instructor/guide clashes) before
replacing data atomically. A tampered backup that the live
service could never have produced is rejected, even with a
recomputed checksum -- with two documented exceptions that are
indistinguishable from legitimate operator action: a stock
adjustment recorded as such, and (in v1 backups only) trip seats
booked before per-passenger records existed. Sequence counters
only ever move forward across a restore.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import timedelta

from .domain import (
    BOOKING_STATUSES, CERT_LEVELS, CERT_RANK, CONDITIONS,
    COURSE_LEVELS, DEFAULT_SETTINGS, ENROLLMENT_STATUSES,
    EQUIPMENT_STATUSES, EQUIPMENT_TYPES, GAS_TYPES, GUIDE_ROLES,
    INT_SETTINGS, JOB_STATUSES, LIFE_SUPPORT_TYPES,
    PAYMENT_KINDS, PAYMENT_METHODS, RATE_PLANS, REF_TYPES,
    RENTAL_STATUSES, SALE_STATUSES, SERVICE_GATED_TYPES,
    SESSION_KINDS, STAFF_ROLES, TECHNICIAN_ROLES, TEXT_SETTINGS,
    TRIP_STATUSES, cert_at_least, depth_limit_m,
    max_operating_depth_m, overlaps, parse_date, parse_datetime,
    percent_of, plan_units, qc_quarantine_active, tank_contents,
    validate_gas_mix,
    validate_text_setting,
)
from .errors import DiveDeskError, ValidationError
from .store import APP_MARKER, SCHEMA_VERSION, TABLE_COLUMNS

CUSTOMER_FIELDS = ("name", "phone", "email", "date_of_birth",
                   "cert_level", "cert_agency", "cert_number",
                   "nitrox_certified", "logged_dives", "suit_size",
                   "medical_form_on", "waiver_signed", "active",
                   "notes")
EQUIPMENT_FIELDS = ("asset_code", "serial_number", "equip_type",
                    "brand", "model", "size_label", "condition",
                    "status", "purchase_cost_cents",
                    "rate_half_day_cents", "rate_day_cents",
                    "rate_weekend_cents", "rate_week_cents",
                    "deposit_cents", "last_service_on",
                    "service_due_on", "vip_expires_on",
                    "hydro_expires_on", "tank_volume_l_x10", "notes")
PRODUCT_FIELDS = ("sku", "name", "category", "stock",
                  "reorder_point", "cost_cents", "price_cents",
                  "active", "notes")

_FORMULA_LEADERS = ("=", "+", "-", "@", "|", "%")


def _csv_safe(value):
    text = "" if value is None else str(value)
    stripped = text.lstrip(" \t\r\n\x00")
    if stripped[:1] in _FORMULA_LEADERS:
        return "'" + text
    if text[:1] == "'":
        # Escape a literal leading quote by doubling it, so the
        # import side can tell '=cmd (escaped formula) apart from
        # ''=cmd (a name that really starts with a quote).
        return "'" + text
    return text


def _csv_unsafe(value):
    text = value
    if text[:2] == "''":
        return text[1:]
    if text[:1] == "'":
        stripped = text[1:].lstrip(" \t\r\n\x00")
        if stripped[:1] in _FORMULA_LEADERS:
            return text[1:]
    return text


def _to_csv(rows, fields):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(fields)
    for row in rows:
        writer.writerow([_csv_safe(row.get(field, ""))
                         for field in fields])
    return buffer.getvalue()


def _from_csv(text, fields, required, label):
    if not isinstance(text, str):
        raise ValidationError(f"{label} CSV must be text")
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header row")
    headers = [h.strip() if h else "" for h in reader.fieldnames]
    unknown = [h for h in headers if h not in fields]
    if unknown:
        raise ValidationError(
            f"{label} CSV has unknown columns: "
            f"{', '.join(unknown)}")
    missing = [f for f in required if f not in headers]
    if missing:
        raise ValidationError(
            f"{label} CSV is missing required columns: "
            f"{', '.join(missing)}")
    rows = []
    for index, raw in enumerate(reader, start=2):
        if raw is None or all(
                not (value or "").strip()
                for value in raw.values() if value is not None):
            continue
        if None in raw and raw[None]:
            raise ValidationError(
                f"{label} CSV row {index} has too many columns")
        row = {}
        for field in fields:
            value = raw.get(field)
            row[field] = _csv_unsafe(value.strip()) \
                if isinstance(value, str) else ""
        rows.append((index, row))
    return rows


def export_customers_csv(service):
    return _to_csv(service.list_customers(), CUSTOMER_FIELDS)


def export_equipment_csv(service):
    return _to_csv(service.list_equipment(), EQUIPMENT_FIELDS)


def export_products_csv(service):
    return _to_csv(service.list_products(), PRODUCT_FIELDS)


def _parse_int_cell(value, field, default=0):
    if value == "":
        return default
    try:
        return int(value)
    except ValueError:
        raise ValidationError(f"{field} must be an integer")


def _parse_bool_cell(value, field, default=False):
    if value == "":
        return default
    lowered = value.lower()
    if lowered in ("1", "true", "yes"):
        return True
    if lowered in ("0", "false", "no"):
        return False
    raise ValidationError(f"{field} must be true or false")


def _import(service, text, fields, required, label, add):
    rows = _from_csv(text, fields, required, label)
    created = []
    with service.store.transaction():
        for index, row in rows:
            try:
                created.append(add(row))
            except DiveDeskError as exc:
                raise ValidationError(
                    f"{label} CSV row {index}: {exc}") from exc
    return {"imported": len(created), "records": created}


def import_customers_csv(service, text):
    def add(row):
        customer = service.add_customer(
            row["name"], phone=row["phone"], email=row["email"],
            date_of_birth=row["date_of_birth"] or None,
            cert_level=row["cert_level"] or "none",
            cert_agency=row["cert_agency"],
            cert_number=row["cert_number"],
            nitrox_certified=_parse_bool_cell(
                row["nitrox_certified"], "nitrox_certified"),
            logged_dives=_parse_int_cell(row["logged_dives"],
                                         "logged_dives"),
            suit_size=row["suit_size"],
            medical_form_on=row["medical_form_on"] or None,
            waiver_signed=_parse_bool_cell(row["waiver_signed"],
                                           "waiver_signed"),
            notes=row["notes"])
        if row["active"] != "" and not _parse_bool_cell(
                row["active"], "active", default=True):
            customer = service.update_customer(customer["id"],
                                               active=False)
        return customer
    return _import(service, text, CUSTOMER_FIELDS, ("name",),
                   "customers", add)


def import_equipment_csv(service, text):
    def add(row):
        status = row["status"] or "available"
        if status == "rented":
            # A fleet import cannot recreate a live rental; gear
            # comes back as available.
            status = "available"
        return service.add_equipment(
            row["asset_code"], row["equip_type"],
            brand=row["brand"], model=row["model"],
            size_label=row["size_label"],
            serial_number=row["serial_number"],
            condition=row["condition"] or "good", status=status,
            purchase_cost_cents=_parse_int_cell(
                row["purchase_cost_cents"], "purchase_cost_cents"),
            rate_half_day_cents=_parse_int_cell(
                row["rate_half_day_cents"], "rate_half_day_cents"),
            rate_day_cents=_parse_int_cell(
                row["rate_day_cents"], "rate_day_cents"),
            rate_weekend_cents=_parse_int_cell(
                row["rate_weekend_cents"], "rate_weekend_cents"),
            rate_week_cents=_parse_int_cell(
                row["rate_week_cents"], "rate_week_cents"),
            deposit_cents=_parse_int_cell(
                row["deposit_cents"], "deposit_cents"),
            last_service_on=row["last_service_on"] or None,
            service_due_on=row["service_due_on"] or None,
            vip_expires_on=row["vip_expires_on"] or None,
            hydro_expires_on=row["hydro_expires_on"] or None,
            tank_volume_l_x10=_parse_int_cell(
                row["tank_volume_l_x10"], "tank_volume_l_x10"),
            notes=row["notes"])
    return _import(service, text, EQUIPMENT_FIELDS,
                   ("asset_code", "equip_type"), "equipment", add)


def import_products_csv(service, text):
    def add(row):
        product = service.add_product(
            row["sku"], row["name"],
            category=row["category"] or "other",
            stock=_parse_int_cell(row["stock"], "stock"),
            reorder_point=_parse_int_cell(row["reorder_point"],
                                          "reorder_point"),
            cost_cents=_parse_int_cell(row["cost_cents"],
                                       "cost_cents"),
            price_cents=_parse_int_cell(row["price_cents"],
                                        "price_cents"),
            notes=row["notes"])
        if row["active"] != "" and not _parse_bool_cell(
                row["active"], "active", default=True):
            product = service.set_product_active(product["id"],
                                                 False)
        return product
    return _import(service, text, PRODUCT_FIELDS, ("sku", "name"),
                   "products", add)


# ------------------------------------------------------------ backup
def _canonical(payload):
    return json.dumps(payload, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def export_backup(service):
    tables = {}
    for table, columns in TABLE_COLUMNS.items():
        tables[table] = service.store.query(
            f"SELECT {', '.join(columns)} FROM {table} "
            f"ORDER BY {columns[0]}")
    payload = {
        "app": APP_MARKER,
        "version": SCHEMA_VERSION,
        "exported_at": service.now().isoformat(),
        "tables": tables,
    }
    payload["checksum"] = hashlib.sha256(
        _canonical(payload)).hexdigest()
    return payload


def backup_to_json(service):
    return json.dumps(export_backup(service), indent=2,
                      sort_keys=True)


_INT_COLUMNS = {
    "id", "height_cm", "nitrox_certified", "logged_dives",
    "waiver_signed", "active", "hourly_rate_cents",
    "purchase_cost_cents", "rate_half_day_cents",
    "rate_day_cents", "rate_weekend_cents", "rate_week_cents",
    "deposit_cents", "tank_volume_l_x10", "rental_count",
    "rentals_since_service", "price_cents", "estimated_minutes",
    "resets_service", "extends_vip", "extends_hydro", "stock",
    "reorder_point", "cost_cents", "product_id", "delta",
    "balance_after", "customer_id", "planned_max_depth_m",
    "subtotal_cents", "discount_cents", "late_fee_cents",
    "damage_cents", "tax_bps", "tax_cents", "total_cents",
    "deposit_required_cents", "rental_id", "equipment_id", "units",
    "unit_rate_cents", "line_total_cents", "technician_id",
    "rush_fee_cents", "services_cents", "parts_cents",
    "labor_minutes", "qc_passed", "qc_pressure_bar", "job_id",
    "service_id", "quantity", "returned_quantity", "refunded_cents",
    "unit_price_cents",
    "sale_id", "filled_by_id", "o2_percent_x10",
    "helium_percent_x10", "measured_o2_x10", "mod_m",
    "start_pressure_bar", "end_pressure_bar", "instructor_id",
    "capacity", "course_id", "guide_id", "price_per_seat_cents",
    "max_depth_m", "trip_id", "seats", "ref_id", "amount_cents",
    "initial_cents", "balance_cents", "voided", "gift_card_id",
    "delta_cents", "booking_id", "qc_quarantine",
}
_NULLABLE = {
    "date_of_birth", "medical_form_on", "waiver_signed_on",
    "serial_number", "last_service_on", "service_due_on",
    "vip_expires_on", "hydro_expires_on", "checked_out_at",
    "returned_at", "cancelled_at", "return_condition",
    "customer_id", "equipment_id", "technician_id", "promised_on",
    "qc_passed", "qc_at", "ready_at", "picked_up_at", "service_id",
    "filled_by_id", "instructor_id", "starts_on", "ends_on",
    "completed_at", "guide_id", "ref_id", "expires_on",
    "voided_at",
}
_ENUMS = {
    ("customers", "cert_level"): CERT_LEVELS,
    ("staff", "role"): STAFF_ROLES,
    ("staff", "cert_level"): CERT_LEVELS,
    ("equipment", "equip_type"): EQUIPMENT_TYPES,
    ("equipment", "condition"): CONDITIONS,
    ("equipment", "status"): EQUIPMENT_STATUSES,
    ("rentals", "status"): RENTAL_STATUSES,
    ("rental_items", "rate_plan"): RATE_PLANS,
    ("service_jobs", "status"): JOB_STATUSES,
    ("sales", "status"): SALE_STATUSES,
    ("tank_fills", "gas_type"): GAS_TYPES,
    ("tank_fills", "status"): ("completed", "cancelled"),
    ("courses", "level"): COURSE_LEVELS,
    ("courses", "status"): ("scheduled", "cancelled"),
    ("course_sessions", "kind"): SESSION_KINDS,
    ("enrollments", "status"): ENROLLMENT_STATUSES,
    ("trips", "status"): TRIP_STATUSES,
    ("trips", "min_cert_level"): CERT_LEVELS,
    ("trip_bookings", "status"): BOOKING_STATUSES,
    ("payments", "ref_type"): REF_TYPES,
    ("payments", "kind"): PAYMENT_KINDS,
    ("payments", "method"): PAYMENT_METHODS,
    ("invoices", "ref_type"): REF_TYPES,
    ("invoices", "status"): ("issued", "void"),
}
_DATE_COLUMNS = {"date_of_birth", "medical_form_on",
                 "waiver_signed_on", "last_service_on",
                 "service_due_on", "vip_expires_on",
                 "hydro_expires_on", "promised_on", "starts_on",
                 "ends_on", "issued_on", "expires_on"}
_DATETIME_COLUMNS = {"created_at", "start_at", "end_at",
                     "checked_out_at", "returned_at", "cancelled_at",
                     "received_at", "ready_at", "picked_up_at",
                     "qc_at", "completed_at", "departs_at",
                     "returns_at", "starts_at", "ends_at",
                     "issued_at", "voided_at"}


def _fail(message):
    raise ValidationError(f"invalid backup: {message}")


def _validate_backup(data):
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            _fail("not valid JSON")
    if not isinstance(data, dict):
        _fail("top level must be an object")
    if set(data) != {"app", "version", "exported_at", "tables",
                     "checksum"}:
        _fail("top-level keys mismatch")
    if data.get("app") != APP_MARKER:
        _fail("app marker mismatch")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) \
            or version < 1 or version > SCHEMA_VERSION:
        _fail("unsupported backup version")
    try:
        parse_datetime(data["exported_at"], "exported_at")
    except ValidationError:
        _fail("exported_at is not a datetime")
    checksum = data.get("checksum")
    payload = {k: v for k, v in data.items() if k != "checksum"}
    if not isinstance(checksum, str) or hashlib.sha256(
            _canonical(payload)).hexdigest() != checksum:
        _fail("checksum mismatch")
    tables = data.get("tables")
    # v1 backups predate trip_passengers and jobs.qc_quarantine;
    # they are migrated to the v2 shape after shape validation.
    expected = {table: columns for table, columns
                in TABLE_COLUMNS.items()
                if version >= 2 or table != "trip_passengers"}
    if version < 2:
        expected["service_jobs"] = tuple(
            c for c in TABLE_COLUMNS["service_jobs"]
            if c != "qc_quarantine")
    if not isinstance(tables, dict) \
            or set(tables) != set(expected):
        _fail("table set mismatch")
    for table, columns in expected.items():
        rows = tables[table]
        if not isinstance(rows, list):
            _fail(f"{table} must be a list")
        seen_ids = set()
        for row in rows:
            if not isinstance(row, dict) \
                    or set(row) != set(columns):
                _fail(f"{table} row has wrong columns")
            for column in columns:
                value = row[column]
                if value is None:
                    if column not in _NULLABLE:
                        _fail(f"{table}.{column} must not be null")
                    continue
                if column in _INT_COLUMNS or (
                        table, column) == ("counters", "value"):
                    if isinstance(value, bool) \
                            or not isinstance(value, int):
                        _fail(f"{table}.{column} must be an integer")
                    if abs(value) > 10 ** 24:
                        _fail(f"{table}.{column} out of range")
                elif not isinstance(value, str):
                    _fail(f"{table}.{column} must be text")
                enum = _ENUMS.get((table, column))
                if enum and value not in enum:
                    _fail(f"{table}.{column}={value!r} not allowed")
                if column in _DATE_COLUMNS:
                    try:
                        parse_date(value, column)
                    except ValidationError:
                        _fail(f"{table}.{column} is not a date")
                if column in _DATETIME_COLUMNS:
                    try:
                        parse_datetime(value, column)
                    except ValidationError:
                        _fail(f"{table}.{column} is not a datetime")
            if "id" in columns:
                if row["id"] < 1 or row["id"] in seen_ids:
                    _fail(f"{table} has duplicate/invalid ids")
                seen_ids.add(row["id"])
    if version < 2:
        tables["trip_passengers"] = []
        for job in tables["service_jobs"]:
            job["qc_quarantine"] = \
                1 if job["qc_passed"] == 0 else 0
    _validate_settings(tables)
    _validate_uniqueness(tables)
    _validate_references(tables)
    _validate_money(tables)
    _validate_state(tables, version)
    return tables


def _validate_settings(tables):
    seen = set()
    for row in tables["settings"]:
        key, value = row["key"], row["value"]
        if key in seen:
            _fail(f"duplicate setting {key}")
        seen.add(key)
        if key == "app_marker":
            if value != APP_MARKER:
                _fail("settings app_marker mismatch")
        elif key == "schema_version":
            if not value.isdigit() or int(value) > SCHEMA_VERSION:
                _fail("settings schema_version invalid")
        elif key in INT_SETTINGS:
            low, high = INT_SETTINGS[key]
            if not value.lstrip("-").isdigit() \
                    or not low <= int(value) <= high:
                _fail(f"setting {key} out of range")
        elif key in TEXT_SETTINGS:
            try:
                validate_text_setting(key, value)
            except ValidationError as exc:
                _fail(str(exc))
        else:
            _fail(f"unknown setting {key}")
    seen_counters = set()
    for row in tables["counters"]:
        if row["name"] not in ("rental", "job", "invoice",
                               "gift_card", "certification"):
            _fail(f"unknown counter {row['name']!r}")
        if row["name"] in seen_counters:
            _fail(f"duplicate counter {row['name']}")
        seen_counters.add(row["name"])
        if isinstance(row["value"], bool) or not isinstance(
                row["value"], int) or row["value"] < 0:
            _fail("counter value invalid")


def _validate_uniqueness(tables):
    checks = (
        ("equipment", "asset_code"), ("products", "sku"),
        ("service_catalog", "code"), ("courses", "code"),
        ("rentals", "contract_number"),
        ("service_jobs", "ticket_number"),
        ("gift_cards", "code"), ("invoices", "number"),
    )
    for table, column in checks:
        values = [row[column] for row in tables[table]]
        if len(values) != len(set(values)):
            _fail(f"{table}.{column} is not unique")
    serials = [row["serial_number"] for row in tables["equipment"]
               if row["serial_number"] is not None]
    if len(serials) != len(set(serials)):
        _fail("equipment.serial_number is not unique")
    certs = [row["certification_number"]
             for row in tables["enrollments"]
             if row["certification_number"]]
    if len(certs) != len(set(certs)):
        _fail("certification numbers are not unique")
    for table, column, prefix in (
            ("invoices", "number", "INV-"),
            ("rentals", "contract_number", "RNT-"),
            ("service_jobs", "ticket_number", "JOB-")):
        for row in tables[table]:
            if not re.fullmatch(prefix + r"\d{6,}", row[column]):
                _fail(f"{table}.{column} {row[column]!r} is not "
                      "a system-issued number")
    for cert in certs:
        if not re.fullmatch(r"CERT-\d{6,}", cert):
            _fail("certification number format invalid")
    code_re = re.compile(r"[A-Z0-9][A-Z0-9\-_]*")
    for table, column in (("equipment", "asset_code"),
                          ("products", "sku"),
                          ("service_catalog", "code"),
                          ("courses", "code"),
                          ("gift_cards", "code")):
        for row in tables[table]:
            if not code_re.fullmatch(row[column]):
                _fail(f"{table}.{column} format invalid")
    counters = {row["name"]: row["value"]
                for row in tables["counters"]}
    numbered = (
        ("invoice", tables["invoices"], "number", "INV-"),
        ("rental", tables["rentals"], "contract_number", "RNT-"),
        ("job", tables["service_jobs"], "ticket_number", "JOB-"),
        ("gift_card", [r for r in tables["gift_cards"]
                       if r["code"].startswith("GIFT-")],
         "code", "GIFT-"),
        ("certification",
         [r for r in tables["enrollments"]
          if r["certification_number"]],
         "certification_number", "CERT-"),
    )
    for name, rows, column, prefix in numbered:
        highest = 0
        for row in rows:
            suffix = row[column][len(prefix):]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
        if counters.get(name, 0) < highest:
            _fail(f"counter {name} is behind issued numbers")


def _ids(tables, table):
    return {row["id"] for row in tables[table]}


_REF_TABLE = {"rental": "rentals", "job": "service_jobs",
              "sale": "sales", "enrollment": "enrollments",
              "trip_booking": "trip_bookings", "fill": "tank_fills"}


def _validate_references(tables):
    refs = (
        ("rentals", "customer_id", "customers", False),
        ("rental_items", "rental_id", "rentals", False),
        ("rental_items", "equipment_id", "equipment", False),
        ("service_jobs", "customer_id", "customers", True),
        ("service_jobs", "equipment_id", "equipment", True),
        ("service_jobs", "technician_id", "staff", True),
        ("job_services", "job_id", "service_jobs", False),
        ("job_services", "service_id", "service_catalog", True),
        ("job_parts", "job_id", "service_jobs", False),
        ("job_parts", "product_id", "products", False),
        ("sales", "customer_id", "customers", True),
        ("sale_items", "sale_id", "sales", False),
        ("sale_items", "product_id", "products", False),
        ("stock_moves", "product_id", "products", False),
        ("tank_fills", "equipment_id", "equipment", False),
        ("tank_fills", "customer_id", "customers", True),
        ("tank_fills", "filled_by_id", "staff", True),
        ("courses", "instructor_id", "staff", True),
        ("course_sessions", "course_id", "courses", False),
        ("enrollments", "course_id", "courses", False),
        ("enrollments", "customer_id", "customers", False),
        ("trips", "guide_id", "staff", True),
        ("trip_bookings", "trip_id", "trips", False),
        ("trip_bookings", "customer_id", "customers", False),
        ("trip_passengers", "booking_id", "trip_bookings", False),
        ("trip_passengers", "customer_id", "customers", False),
        ("gift_ledger", "gift_card_id", "gift_cards", False),
        ("invoices", "customer_id", "customers", True),
    )
    id_sets = {table: _ids(tables, table) for table in TABLE_COLUMNS
               if "id" in TABLE_COLUMNS[table]}
    for table, column, target, nullable in refs:
        for row in tables[table]:
            value = row[column]
            if value is None:
                if not nullable:
                    _fail(f"{table}.{column} must not be null")
            elif value not in id_sets[target]:
                _fail(f"{table}.{column} references missing "
                      f"{target} {value}")
    gift_codes = {row["code"] for row in tables["gift_cards"]}
    for table in ("payments", "invoices"):
        for row in tables[table]:
            if row["ref_id"] not in id_sets[_REF_TABLE[
                    row["ref_type"]]]:
                _fail(f"{table} references missing "
                      f"{row['ref_type']} {row['ref_id']}")
    for row in tables["payments"]:
        if row["amount_cents"] == 0:
            _fail("payment amount is zero")
        if row["method"] == "gift_card":
            if row["gift_card_code"] not in gift_codes:
                _fail("gift-card payment references unknown card")
        elif row["gift_card_code"]:
            _fail("non-gift payment carries a gift-card code")
        if row["kind"] == "deposit" and row["ref_type"] != "rental":
            _fail("deposit payment on a non-rental")
        if row["notes"] == "sale return refund" and not (
                row["ref_type"] == "sale"
                and row["kind"] == "charge"
                and row["amount_cents"] < 0):
            _fail("reserved payment note on a non-return payment")
    for row in tables["stock_moves"]:
        if row["ref_type"] and row["ref_id"] is not None:
            target = _REF_TABLE.get(row["ref_type"])
            if target and row["ref_id"] not in id_sets[target]:
                _fail("stock move references missing record")
    for row in tables["gift_ledger"]:
        if row["ref_type"] and row["ref_id"] is not None:
            target = _REF_TABLE.get(row["ref_type"])
            if target and row["ref_id"] not in id_sets[target]:
                _fail("gift ledger references missing record")


def _by(table_rows, key):
    grouped = {}
    for row in table_rows:
        grouped.setdefault(row[key], []).append(row)
    return grouped


def _check_taxed(row, taxable, label):
    if not 0 <= row["tax_bps"] <= 10000:
        _fail(f"{label} tax_bps out of range")
    if taxable < 0:
        _fail(f"{label} taxable amount is negative")
    if row["tax_cents"] != percent_of(taxable, row["tax_bps"]):
        _fail(f"{label} tax does not recompute")
    if row["total_cents"] != taxable + row["tax_cents"]:
        _fail(f"{label} total does not recompute")


def _check_discount(row, base, label):
    if row["discount_cents"] > base:
        _fail(f"{label} discount exceeds its base")
    if row["discount_cents"] and not row["discount_reason"]:
        _fail(f"{label} discount has no reason")


def _validate_money(tables):
    for table in ("customers", "staff", "equipment", "products",
                  "service_catalog", "rentals", "service_jobs",
                  "sales", "enrollments", "trip_bookings",
                  "tank_fills", "gift_cards", "invoices"):
        for row in tables[table]:
            for column, value in row.items():
                if column.endswith("_cents") and isinstance(
                        value, int) and value < 0:
                    _fail(f"{table}.{column} is negative")
    items_by_rental = _by(tables["rental_items"], "rental_id")
    for rental in tables["rentals"]:
        items = items_by_rental.get(rental["id"], [])
        if not items:
            _fail("rental has no items")
        for item in items:
            if item["line_total_cents"] != item["units"] \
                    * item["unit_rate_cents"]:
                _fail("rental item line does not recompute")
            if item["units"] < 1:
                _fail("rental item units invalid")
        if rental["subtotal_cents"] != sum(
                i["line_total_cents"] for i in items):
            _fail("rental subtotal does not recompute")
        if rental["deposit_required_cents"] != sum(
                i["deposit_cents"] for i in items):
            _fail("rental deposit does not recompute")
        if rental["damage_cents"] != sum(
                i["damage_cents"] for i in items):
            _fail("rental damage does not recompute")
        _check_discount(rental, rental["subtotal_cents"], "rental")
        _check_taxed(rental, rental["subtotal_cents"]
                     - rental["discount_cents"]
                     + rental["late_fee_cents"]
                     + rental["damage_cents"], "rental")
    services_by_job = _by(tables["job_services"], "job_id")
    parts_by_job = _by(tables["job_parts"], "job_id")
    for job in tables["service_jobs"]:
        services = services_by_job.get(job["id"], [])
        parts = parts_by_job.get(job["id"], [])
        for line in services + parts:
            if line["line_total_cents"] != line["quantity"] \
                    * line["unit_price_cents"] \
                    or line["quantity"] < 1:
                _fail("job line does not recompute")
        if job["services_cents"] != sum(
                s["line_total_cents"] for s in services):
            _fail("job services total does not recompute")
        if job["parts_cents"] != sum(
                p["line_total_cents"] for p in parts):
            _fail("job parts total does not recompute")
        _check_discount(job, job["services_cents"]
                        + job["parts_cents"] + job["rush_fee_cents"],
                        "job")
        _check_taxed(job, job["services_cents"] + job["parts_cents"]
                     + job["rush_fee_cents"]
                     - job["discount_cents"], "job")
    items_by_sale = _by(tables["sale_items"], "sale_id")
    for sale in tables["sales"]:
        items = items_by_sale.get(sale["id"], [])
        if not items:
            _fail("sale has no items")
        for item in items:
            if item["line_total_cents"] != item["quantity"] \
                    * item["unit_price_cents"] \
                    or not 0 <= item["returned_quantity"] \
                    <= item["quantity"]:
                _fail("sale item does not recompute")
        if sale["subtotal_cents"] != sum(
                i["line_total_cents"] for i in items):
            _fail("sale subtotal does not recompute")
        _check_discount(sale, sale["subtotal_cents"], "sale")
        returned_any = any(i["returned_quantity"] for i in items)
        returned_all = all(
            i["returned_quantity"] >= i["quantity"] for i in items)
        expected_status = "returned" if returned_all else \
            "partially_returned" if returned_any else "completed"
        if sale["status"] != expected_status:
            _fail("sale status does not match its returned items")
        _check_taxed(sale, sale["subtotal_cents"]
                     - sale["discount_cents"], "sale")
    for enrollment in tables["enrollments"]:
        _check_discount(enrollment, enrollment["price_cents"],
                        "enrollment")
        _check_taxed(enrollment, enrollment["price_cents"]
                     - enrollment["discount_cents"], "enrollment")
    trips = {row["id"]: row for row in tables["trips"]}
    for booking in tables["trip_bookings"]:
        if not 1 <= booking["seats"] <= 1000:
            _fail("booking seats invalid")
        if booking["subtotal_cents"] != booking["seats"] \
                * trips[booking["trip_id"]]["price_per_seat_cents"]:
            _fail("booking subtotal does not recompute from seats")
        _check_discount(booking, booking["subtotal_cents"],
                        "trip booking")
        _check_taxed(booking, booking["subtotal_cents"]
                     - booking["discount_cents"], "trip booking")
    for fill in tables["tank_fills"]:
        _check_taxed(fill, fill["price_cents"], "tank fill")
        try:
            validate_gas_mix(fill["gas_type"],
                             fill["o2_percent_x10"],
                             fill["helium_percent_x10"],
                             fill["measured_o2_x10"])
        except ValidationError as exc:
            _fail(f"tank fill mix invalid: {exc}")
        if fill["mod_m"] != max_operating_depth_m(
                fill["o2_percent_x10"]):
            _fail("fill MOD does not recompute")
        if not 0 <= fill["start_pressure_bar"] <= 400 \
                or not 0 <= fill["end_pressure_bar"] <= 400:
            _fail("fill pressure out of range")
        if 0 < fill["end_pressure_bar"] < 50:
            _fail("fill end pressure implausibly low")
        if fill["end_pressure_bar"] and fill["start_pressure_bar"] \
                and fill["end_pressure_bar"] \
                <= fill["start_pressure_bar"]:
            _fail("fill end pressure not above start pressure")
        if fill["gas_type"] in ("nitrox", "trimix") and (
                fill["customer_id"] is None
                or fill["filled_by_id"] is None):
            _fail("enriched fill without customer/operator")
    # Payments capped at what each record could ever collect.
    totals = {}
    returned_value = {}
    for rental in tables["rentals"]:
        totals[("rental", rental["id"])] = (
            rental["total_cents"], rental["deposit_required_cents"])
    for job in tables["service_jobs"]:
        totals[("job", job["id"])] = (job["total_cents"], 0)
    for sale in tables["sales"]:
        items = items_by_sale.get(sale["id"], [])
        gross = sum(i["returned_quantity"] * i["unit_price_cents"]
                    for i in items)
        if gross and sale["subtotal_cents"]:
            if all(i["returned_quantity"] >= i["quantity"]
                   for i in items):
                returned = sale["total_cents"]
            else:
                returned = (2 * sale["total_cents"] * gross
                            + sale["subtotal_cents"]) // (
                                2 * sale["subtotal_cents"])
        else:
            returned = 0
        returned_value[sale["id"]] = returned
        totals[("sale", sale["id"])] = (
            sale["total_cents"] - returned, 0)
        # refunded_cents is exactly the sale-return refunds paid.
        return_refunds = -sum(
            pay["amount_cents"] for pay in tables["payments"]
            if pay["ref_type"] == "sale"
            and pay["ref_id"] == sale["id"]
            and pay["notes"] == "sale return refund")
        if sale["refunded_cents"] != return_refunds \
                or not 0 <= sale["refunded_cents"] <= returned:
            _fail("sale refunded_cents does not tie to its "
                  "return refunds")
    for enrollment in tables["enrollments"]:
        totals[("enrollment", enrollment["id"])] = (
            enrollment["total_cents"], 0)
    for booking in tables["trip_bookings"]:
        totals[("trip_booking", booking["id"])] = (
            booking["total_cents"], 0)
    for fill in tables["tank_fills"]:
        totals[("fill", fill["id"])] = (fill["total_cents"], 0)
    paid = {}
    deposits = {}
    tender_net = {}
    for payment in tables["payments"]:
        key = (payment["ref_type"], payment["ref_id"])
        bucket = paid if payment["kind"] == "charge" else deposits
        bucket[key] = bucket.get(key, 0) + payment["amount_cents"]
        tkey = (payment["ref_type"], payment["ref_id"],
                payment["kind"], payment["method"],
                payment["gift_card_code"])
        tender_net[tkey] = tender_net.get(tkey, 0) \
            + payment["amount_cents"]
    for key, amount in paid.items():
        if amount < 0 or amount > totals[key][0]:
            _fail(f"payments for {key} exceed the record total")
    for key, amount in deposits.items():
        if amount < 0 or amount > totals[key][1]:
            _fail(f"deposits for {key} exceed the deposit due")
    # Refunds go back by the original tender: no tender may be
    # net-negative, except cash absorbing a dead gift card's
    # share (bounded by the gift money held on that record).
    gift_net = {}
    for (ref_type, ref_id, kind, method, _code), net \
            in tender_net.items():
        if method == "gift_card":
            gkey = (ref_type, ref_id, kind)
            gift_net[gkey] = gift_net.get(gkey, 0) + net
    for (ref_type, ref_id, kind, method, _code), net \
            in tender_net.items():
        if net >= 0:
            continue
        if method != "cash" or -net > max(
                0, gift_net.get((ref_type, ref_id, kind), 0)):
            _fail("a tender was refunded more than it collected")
    # Gift cards: balance can never exceed what was issued (there
    # are no top-ups), the ledger starts with the issue entry,
    # and every ledger movement ties to gift-card payments on
    # the same record -- a paid-by-gift record with no ledger
    # debit (double spend) cannot validate.
    ledger_by_card = _by(tables["gift_ledger"], "gift_card_id")
    cards_by_code = {c["code"]: c for c in tables["gift_cards"]}
    ledger_by_ref = {}
    for card in tables["gift_cards"]:
        if card["initial_cents"] < 1:
            _fail("gift card initial amount invalid")
        if not 0 <= card["balance_cents"] <= card["initial_cents"]:
            _fail("gift-card balance exceeds the issued amount")
        if card["voided"] not in (0, 1):
            _fail("gift card voided flag invalid")
        if bool(card["voided"]) != bool(card["void_reason"]):
            _fail("gift card void state inconsistent")
        if card["expires_on"] and card["expires_on"] \
                < card["issued_on"]:
            _fail("gift card expires before it was issued")
        entries = sorted(ledger_by_card.get(card["id"], []),
                         key=lambda r: r["id"])
        if not entries or entries[0]["reason"] != "issue" \
                or entries[0]["delta_cents"] \
                != card["initial_cents"] \
                or entries[0]["ref_type"] or entries[0]["ref_id"]:
            _fail("gift-card ledger does not start with its issue")
        balance = 0
        saw_void = False
        for entry in entries:
            reason = entry["reason"]
            if reason == "issue":
                if entry is not entries[0]:
                    _fail("second gift-card issue entry")
            elif reason == "void":
                if entry["delta_cents"] != 0 or entry["ref_type"] \
                        or entry["ref_id"]:
                    _fail("gift-card void entry malformed")
                saw_void = True
            elif reason in ("redeem", "refund", "deposit released",
                            "sale return"):
                if reason == "redeem" \
                        and entry["delta_cents"] >= 0:
                    _fail("gift redeem entry must debit the card")
                if reason != "redeem" \
                        and entry["delta_cents"] <= 0:
                    _fail("gift credit entry must credit the card")
                if not entry["ref_type"] or not entry["ref_id"]:
                    _fail("gift ledger entry has no record reference")
                rkey = (card["code"], entry["ref_type"],
                        entry["ref_id"])
                ledger_by_ref[rkey] = ledger_by_ref.get(rkey, 0) \
                    + entry["delta_cents"]
            else:
                _fail(f"unknown gift ledger reason {reason!r}")
            if reason != "void" and card["expires_on"] \
                    and entry["created_at"][:10] \
                    > card["expires_on"]:
                _fail("gift-card ledger entry after card expiry")
            balance += entry["delta_cents"]
            if not 0 <= balance <= card["initial_cents"] \
                    or entry["balance_after"] != balance:
                _fail("gift-card ledger does not replay")
        if balance != card["balance_cents"]:
            _fail("gift-card balance does not match its ledger")
        if bool(card["voided"]) != saw_void:
            _fail("gift card void state has no ledger entry")
    gift_payments_by_ref = {}
    for payment in tables["payments"]:
        if payment["method"] == "gift_card":
            rkey = (payment["gift_card_code"], payment["ref_type"],
                    payment["ref_id"])
            gift_payments_by_ref[rkey] = \
                gift_payments_by_ref.get(rkey, 0) \
                + payment["amount_cents"]
    for rkey in set(ledger_by_ref) | set(gift_payments_by_ref):
        if ledger_by_ref.get(rkey, 0) \
                != -gift_payments_by_ref.get(rkey, 0):
            _fail("gift-card payments do not tie to the card "
                  "ledger for their record")
    # Stock: ledger replays, and moves caused by sales/jobs tie
    # exactly to those records' lines. Free-form adjustments
    # (reason initial/adjust/operator text, no record reference)
    # are the operator's own stock counts.
    moves_by_product = _by(tables["stock_moves"], "product_id")
    expected_moves = {}
    for item in tables["sale_items"]:
        key = (item["product_id"], "sale", item["sale_id"], "sale")
        expected_moves[key] = expected_moves.get(key, 0) \
            - item["quantity"]
        if item["returned_quantity"]:
            key = (item["product_id"], "sale", item["sale_id"],
                   "sale_return")
            expected_moves[key] = expected_moves.get(key, 0) \
                + item["returned_quantity"]
    jobs_by_id = {j["id"]: j for j in tables["service_jobs"]}
    for part in tables["job_parts"]:
        key = (part["product_id"], "job", part["job_id"],
               "job_part")
        expected_moves[key] = expected_moves.get(key, 0) \
            - part["quantity"]
        if part["returned_quantity"]:
            key = (part["product_id"], "job", part["job_id"],
                   "job_cancel")
            expected_moves[key] = expected_moves.get(key, 0) \
                + part["returned_quantity"]
    actual_moves = {}
    for product in tables["products"]:
        if product["stock"] < 0 or product["active"] not in (0, 1) \
                or not 0 <= product["reorder_point"] <= 10 ** 9:
            _fail("product stock/flags invalid")
        balance = 0
        for move in sorted(moves_by_product.get(product["id"], []),
                           key=lambda r: r["id"]):
            if move["delta"] == 0:
                _fail("stock move with zero delta")
            if move["reason"] in ("sale", "sale_return", "job_part",
                                  "job_cancel"):
                if not move["ref_type"] or not move["ref_id"]:
                    _fail("record stock move has no reference")
                key = (product["id"], move["ref_type"],
                       move["ref_id"], move["reason"])
                actual_moves[key] = actual_moves.get(key, 0) \
                    + move["delta"]
            elif move["ref_type"] or move["ref_id"]:
                _fail("adjustment stock move carries a reference")
            balance += move["delta"]
            if balance < 0 or move["balance_after"] != balance:
                _fail("stock ledger does not replay")
        if balance != product["stock"]:
            _fail("product stock does not match its ledger")
    if actual_moves != expected_moves:
        _fail("stock moves do not tie to sale/job lines")
    # Issued invoices tie to their record's money. (Void invoices
    # are frozen history: the record may legitimately have moved
    # on after voiding, so only their internal math is checked.
    # A rental invoice may predate late/damage charges assessed
    # at physical return, so its subtotal may lag the record by
    # at most the current late+damage total.)
    record_money = {}
    for rental in tables["rentals"]:
        record_money[("rental", rental["id"])] = {
            "customer_id": rental["customer_id"],
            "subtotal": rental["subtotal_cents"]
            + rental["late_fee_cents"] + rental["damage_cents"],
            "min_subtotal": rental["subtotal_cents"],
            "discount": rental["discount_cents"],
            "tax_bps": rental["tax_bps"], "returns": 0}
    for job in tables["service_jobs"]:
        subtotal = job["services_cents"] + job["parts_cents"] \
            + job["rush_fee_cents"]
        record_money[("job", job["id"])] = {
            "customer_id": job["customer_id"], "subtotal": subtotal,
            "min_subtotal": subtotal,
            "discount": job["discount_cents"],
            "tax_bps": job["tax_bps"], "returns": 0}
    for sale in tables["sales"]:
        record_money[("sale", sale["id"])] = {
            "customer_id": sale["customer_id"],
            "subtotal": sale["subtotal_cents"],
            "min_subtotal": sale["subtotal_cents"],
            "discount": sale["discount_cents"],
            "tax_bps": sale["tax_bps"],
            "returns": returned_value[sale["id"]]}
    for enrollment in tables["enrollments"]:
        record_money[("enrollment", enrollment["id"])] = {
            "customer_id": enrollment["customer_id"],
            "subtotal": enrollment["price_cents"],
            "min_subtotal": enrollment["price_cents"],
            "discount": enrollment["discount_cents"],
            "tax_bps": enrollment["tax_bps"], "returns": 0}
    for booking in tables["trip_bookings"]:
        record_money[("trip_booking", booking["id"])] = {
            "customer_id": booking["customer_id"],
            "subtotal": booking["subtotal_cents"],
            "min_subtotal": booking["subtotal_cents"],
            "discount": booking["discount_cents"],
            "tax_bps": booking["tax_bps"], "returns": 0}
    for fill in tables["tank_fills"]:
        record_money[("fill", fill["id"])] = {
            "customer_id": fill["customer_id"],
            "subtotal": fill["price_cents"],
            "min_subtotal": fill["price_cents"], "discount": 0,
            "tax_bps": fill["tax_bps"], "returns": 0}
    live = set()
    for invoice in tables["invoices"]:
        key = (invoice["ref_type"], invoice["ref_id"])
        if not 0 <= invoice["tax_bps"] <= 10000:
            _fail("invoice tax_bps out of range")
        if invoice["status"] == "issued":
            if key in live:
                _fail("two live invoices for one record")
            live.add(key)
            if invoice["void_reason"] or invoice["voided_at"]:
                _fail("issued invoice carries void data")
        else:
            if not invoice["void_reason"] \
                    or not invoice["voided_at"]:
                _fail("void invoice has no reason/timestamp")
        try:
            snapshot = json.loads(invoice["lines_json"])
            if not isinstance(snapshot, dict):
                raise TypeError
            lines = snapshot["lines"]
            returns = snapshot["returns_cents"]
            if not isinstance(lines, list) \
                    or isinstance(returns, bool) \
                    or not isinstance(returns, int) or returns < 0:
                raise TypeError
            line_sum = 0
            for line in lines:
                if not isinstance(line, dict) \
                        or not isinstance(line["description"], str) \
                        or isinstance(line["amount_cents"], bool) \
                        or not isinstance(line["amount_cents"], int) \
                        or line["amount_cents"] < 0:
                    raise TypeError
                line_sum += line["amount_cents"]
        except (ValueError, KeyError, TypeError):
            _fail("invoice snapshot is malformed")
        if line_sum != invoice["subtotal_cents"]:
            _fail("invoice lines do not sum to its subtotal")
        if invoice["tax_cents"] != percent_of(
                invoice["subtotal_cents"]
                - invoice["discount_cents"], invoice["tax_bps"]):
            _fail("invoice tax does not recompute")
        if invoice["subtotal_cents"] - invoice["discount_cents"] \
                + invoice["tax_cents"] - returns \
                != invoice["total_cents"]:
            _fail("invoice total does not recompute")
        if invoice["status"] == "issued":
            record = record_money[key]
            if invoice["customer_id"] != record["customer_id"] \
                    or invoice["discount_cents"] \
                    != record["discount"] \
                    or invoice["tax_bps"] != record["tax_bps"] \
                    or returns != record["returns"] \
                    or not record["min_subtotal"] \
                    <= invoice["subtotal_cents"] \
                    <= record["subtotal"]:
                _fail("issued invoice does not tie to its record")

def _validate_state(tables, version=SCHEMA_VERSION):
    customers = {r["id"]: r for r in tables["customers"]}
    staff = {r["id"]: r for r in tables["staff"]}
    equipment = {r["id"]: r for r in tables["equipment"]}
    rentals = {r["id"]: r for r in tables["rentals"]}
    courses = {r["id"]: r for r in tables["courses"]}
    trips = {r["id"]: r for r in tables["trips"]}
    settings = dict(DEFAULT_SETTINGS)
    for row in tables["settings"]:
        if row["key"] in settings:
            settings[row["key"]] = row["value"]

    # --- people / fleet / catalog ranges and flags ---
    email_re = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    for customer in tables["customers"]:
        if not customer["name"].strip():
            _fail("customer name is empty")
        for flag in ("nitrox_certified", "waiver_signed", "active"):
            if customer[flag] not in (0, 1):
                _fail(f"customer {flag} flag invalid")
        if not 0 <= customer["logged_dives"] <= 100000:
            _fail("customer logged_dives out of range")
        if bool(customer["waiver_signed"]) != bool(
                customer["waiver_signed_on"]):
            _fail("customer waiver state inconsistent")
        if customer["email"] and not email_re.match(
                customer["email"]):
            _fail("customer email invalid")
    for member in tables["staff"]:
        if not member["name"].strip() or member["active"] not in (0, 1):
            _fail("staff record invalid")
        if member["role"] in GUIDE_ROLES and not cert_at_least(
                member["cert_level"], "divemaster"):
            _fail("guide/instructor without divemaster certification")
        if member["email"] and not email_re.match(member["email"]):
            _fail("staff email invalid")
    for equip in tables["equipment"]:
        if equip["condition"] == "damaged" \
                and equip["status"] == "available":
            _fail("damaged equipment in the available fleet")
        if equip["rental_count"] < 0 \
                or equip["rentals_since_service"] < 0 \
                or equip["rentals_since_service"] \
                > equip["rental_count"]:
            _fail("equipment rental counters inconsistent")
        if not 0 <= equip["tank_volume_l_x10"] <= 10000:
            _fail("tank volume out of range")
        if equip["equip_type"] != "tank" and (
                equip["vip_expires_on"] or equip["hydro_expires_on"]):
            _fail("VIP/hydro dates on non-tank equipment")
    for service in tables["service_catalog"]:
        if not service["name"].strip() \
                or service["active"] not in (0, 1) \
                or not 0 <= service["estimated_minutes"] <= 100000 \
                or any(service[f] not in (0, 1) for f in
                       ("resets_service", "extends_vip",
                        "extends_hydro")):
            _fail("service catalog record invalid")

    # Current gas contents per tank, conservative across
    # cancelled fills exactly as the live service computes them
    # (a cancelled fill may physically have happened).
    fills_by_tank = {}
    for fill in sorted(tables["tank_fills"], key=lambda r: r["id"]):
        if equipment[fill["equipment_id"]]["equip_type"] != "tank":
            _fail("tank fill on non-tank equipment")
        if fill["filled_by_id"] is not None and staff[
                fill["filled_by_id"]]["role"] not in (
                TECHNICIAN_ROLES + GUIDE_ROLES + ("manager",)):
            _fail("fill operator role invalid")
        fills_by_tank.setdefault(
            fill["equipment_id"], []).append(fill)
    tank_gas = {equip_id: tank_contents(fills)
                for equip_id, fills in fills_by_tank.items()}

    # --- rentals ---
    items_by_rental = _by(tables["rental_items"], "rental_id")
    deposit_net = {}
    for payment in tables["payments"]:
        if payment["kind"] == "deposit":
            deposit_net[payment["ref_id"]] = deposit_net.get(
                payment["ref_id"], 0) + payment["amount_cents"]
    out_equipment = set()
    bookings_by_equipment = {}
    for rental in tables["rentals"]:
        start = parse_datetime(rental["start_at"], "start_at")
        end = parse_datetime(rental["end_at"], "end_at")
        if end <= start:
            _fail("rental end is not after its start")
        if not 0 <= rental["planned_max_depth_m"] <= 200:
            _fail("rental planned depth out of range")
        items = items_by_rental.get(rental["id"], [])
        if len({i["equipment_id"] for i in items}) != len(items):
            _fail("rental has duplicate equipment")
        status = rental["status"]
        if status == "reserved":
            if rental["checked_out_at"] or rental["returned_at"] \
                    or rental["cancelled_at"] \
                    or rental["late_fee_cents"] \
                    or rental["damage_cents"]:
                _fail("reserved rental carries checkout/return data")
        elif status == "checked_out":
            if not rental["checked_out_at"] \
                    or rental["returned_at"] \
                    or rental["cancelled_at"]:
                _fail("checked-out rental timestamps inconsistent")
        elif status == "returned":
            if not rental["checked_out_at"] \
                    or not rental["returned_at"] \
                    or rental["cancelled_at"]:
                _fail("returned rental timestamps inconsistent")
            if any(i["returned_at"] is None for i in items):
                _fail("returned rental has unreturned items")
        elif status == "cancelled":
            if not rental["cancelled_at"] \
                    or rental["checked_out_at"] \
                    or rental["returned_at"] \
                    or rental["late_fee_cents"] \
                    or rental["damage_cents"]:
                _fail("cancelled rental carries checkout/return data")
        for item in items:
            if bool(item["returned_at"]) != bool(
                    item["return_condition"]):
                _fail("rental item return state inconsistent")
            if item["return_condition"] is not None and \
                    item["return_condition"] not in CONDITIONS:
                _fail("rental item return condition invalid")
            if item["damage_cents"] and not item["damage_notes"]:
                _fail("rental item damage without notes")
            if status in ("reserved", "cancelled") \
                    and item["returned_at"]:
                _fail("un-checked-out rental has returned items")
            units = plan_units(item["rate_plan"], start, end)
            if item["returned_at"] is None:
                if item["units"] != units:
                    _fail("rental item units do not recompute")
            elif not 1 <= item["units"] <= units:
                _fail("returned rental item units inconsistent")
            if status in ("reserved", "checked_out") \
                    and item["returned_at"] is None:
                bookings_by_equipment.setdefault(
                    item["equipment_id"], []).append(rental)
                if status == "checked_out":
                    out_equipment.add(item["equipment_id"])
        if status == "checked_out":
            # A live rental must satisfy the checkout safety
            # gates against its own period.
            customer = customers[rental["customer_id"]]
            if not customer["waiver_signed"]:
                _fail("checked-out rental without a signed waiver")
            if rental["planned_max_depth_m"] > depth_limit_m(
                    customer["cert_level"]):
                _fail("checked-out rental exceeds depth limit")
            cover = (end - timedelta(microseconds=1)).date()
            for item in items:
                if item["returned_at"]:
                    continue
                equip = equipment[item["equipment_id"]]
                if equip["equip_type"] in LIFE_SUPPORT_TYPES \
                        and not cert_at_least(
                            customer["cert_level"], "open_water"):
                    _fail("life-support gear checked out to an "
                          "uncertified diver")
                if equip["equip_type"] == "tank":
                    for field in ("vip_expires_on",
                                  "hydro_expires_on"):
                        if not equip[field] or parse_date(
                                equip[field], field) < cover:
                            _fail("checked-out tank test does not "
                                  "cover the rental period")
                    fill = tank_gas.get(equip["id"])
                    if fill and fill["gas_type"] in (
                            "nitrox", "trimix"):
                        if not customer["nitrox_certified"]:
                            _fail("enriched-gas tank checked out "
                                  "to a non-nitrox diver")
                        if fill["gas_type"] == "trimix" \
                                and not cert_at_least(
                                    customer["cert_level"],
                                    "advanced_open_water"):
                            _fail("trimix tank checked out below "
                                  "advanced certification")
                        if not rental["planned_max_depth_m"] \
                                or rental["planned_max_depth_m"] \
                                > fill["mod_m"]:
                            _fail("enriched-gas tank checked out "
                                  "without an explicit planned "
                                  "depth within its MOD")
                if equip["equip_type"] in SERVICE_GATED_TYPES:
                    if not equip["service_due_on"] or parse_date(
                            equip["service_due_on"],
                            "service_due_on") < cover:
                        _fail("checked-out gear service does not "
                              "cover the rental period")
            if settings.get("deposit_required") == "1" \
                    and deposit_net.get(rental["id"], 0) \
                    < rental["deposit_required_cents"]:
                _fail("checked-out rental without its deposit")
    for equip_id, equip in equipment.items():
        if equip["status"] == "rented" \
                and equip_id not in out_equipment:
            _fail("equipment marked rented with no live rental")
        if equip_id in out_equipment \
                and equip["status"] != "rented":
            _fail("checked-out equipment is not marked rented")
    for equip_id, booked in bookings_by_equipment.items():
        for i, first in enumerate(booked):
            for second in booked[i + 1:]:
                if overlaps(
                        parse_datetime(first["start_at"], "start"),
                        parse_datetime(first["end_at"], "end"),
                        parse_datetime(second["start_at"], "start"),
                        parse_datetime(second["end_at"], "end")):
                    _fail("equipment is double-booked")

    # --- workshop jobs / QC ---
    parts_by_job = _by(tables["job_parts"], "job_id")
    open_jobs = {}
    jobs_by_equipment = {}
    for job in sorted(tables["service_jobs"],
                      key=lambda r: r["id"]):
        if job["equipment_id"]:
            jobs_by_equipment.setdefault(
                job["equipment_id"], []).append(job)
        if not job["equipment_id"] \
                and not job["customer_equipment"].strip():
            _fail("job has no equipment")
        if job["technician_id"] is not None and staff[
                job["technician_id"]]["role"] \
                not in TECHNICIAN_ROLES:
            _fail("job technician role invalid")
        if job["labor_minutes"] < 0:
            _fail("job labor minutes negative")
        if job["qc_passed"] not in (None, 0, 1) \
                or job["qc_quarantine"] not in (0, 1):
            _fail("job QC flags invalid")
        if job["qc_passed"] == 0 and not job["qc_quarantine"]:
            _fail("QC-failed job is not quarantined")
        if job["qc_passed"] == 1 and job["qc_quarantine"]:
            _fail("QC-passed job still quarantined")
        if job["qc_passed"] is not None and not job["qc_at"]:
            _fail("job QC result without a timestamp")
        if job["qc_passed"] == 1 \
                and job["qc_pressure_bar"] < 100:
            _fail("passed QC below minimum test pressure")
        if not 0 <= job["qc_pressure_bar"] <= 1000:
            _fail("job QC pressure out of range")
        status = job["status"]
        if status in ("received", "in_progress", "quality_check"):
            if job["ready_at"] or job["picked_up_at"] \
                    or job["cancelled_at"]:
                _fail("open job carries closing timestamps")
        elif status == "ready":
            if not job["ready_at"] or job["picked_up_at"] \
                    or job["cancelled_at"]:
                _fail("ready job timestamps inconsistent")
            if job["qc_passed"] != 1:
                _fail("ready job without passed QC")
        elif status == "picked_up":
            if not job["ready_at"] or not job["picked_up_at"] \
                    or job["cancelled_at"]:
                _fail("picked-up job timestamps inconsistent")
            if job["qc_passed"] != 1:
                _fail("picked-up job without passed QC")
        elif status == "cancelled":
            if not job["cancelled_at"] or job["ready_at"] \
                    or job["picked_up_at"]:
                _fail("cancelled job timestamps inconsistent")
        for part in parts_by_job.get(job["id"], []):
            if not 0 <= part["returned_quantity"] \
                    <= part["quantity"]:
                _fail("job part returned quantity invalid")
            if status == "cancelled" and part["returned_quantity"] \
                    != part["quantity"]:
                _fail("cancelled job parts were not restocked")
            if status != "cancelled" and part["returned_quantity"]:
                _fail("open job part marked returned")
        if status in ("received", "in_progress", "quality_check",
                      "ready") and job["equipment_id"]:
            if job["equipment_id"] in open_jobs:
                _fail("two open jobs for one equipment")
            open_jobs[job["equipment_id"]] = job
            if equipment[job["equipment_id"]]["status"] \
                    != "maintenance":
                _fail("equipment in workshop is not maintenance")
    for equip_id, jobs in jobs_by_equipment.items():
        # Equipment-level quarantine over the whole history: an
        # intervening created-and-cancelled job does not clear
        # it, so quarantined gear can never sit in (or be out
        # from) the rentable fleet in a restorable backup.
        if qc_quarantine_active(jobs) and equipment[equip_id][
                "status"] in ("available", "rented"):
            _fail("QC-quarantined equipment back in available fleet")

    # --- courses / sessions / enrollments ---
    for course in tables["courses"]:
        if not 1 <= course["capacity"] <= 1000:
            _fail("course capacity out of range")
        if course["instructor_id"] is None or staff[
                course["instructor_id"]]["role"] != "instructor":
            _fail("course instructor invalid")
        if course["starts_on"] and course["ends_on"] \
                and course["ends_on"] < course["starts_on"]:
            _fail("course ends before it starts")
    sessions_by_instructor = {}
    for session in tables["course_sessions"]:
        start = parse_datetime(session["starts_at"], "starts_at")
        end = parse_datetime(session["ends_at"], "ends_at")
        if end <= start:
            _fail("course session ends before it starts")
        course = courses[session["course_id"]]
        if course["status"] != "cancelled":
            sessions_by_instructor.setdefault(
                course["instructor_id"], []).append(
                (start, end, course["code"]))
    for sessions in sessions_by_instructor.values():
        for i, first in enumerate(sessions):
            for second in sessions[i + 1:]:
                if overlaps(first[0], first[1], second[0], second[1]):
                    _fail("instructor teaches overlapping sessions")
    enrolled = {}
    live_enrollments = set()
    for enrollment in tables["enrollments"]:
        status = enrollment["status"]
        if status in ("enrolled", "completed"):
            enrolled[enrollment["course_id"]] = enrolled.get(
                enrollment["course_id"], 0) + 1
            key = (enrollment["course_id"],
                   enrollment["customer_id"])
            if key in live_enrollments:
                _fail("duplicate live enrollment")
            live_enrollments.add(key)
            if courses[enrollment["course_id"]]["status"] \
                    == "cancelled":
                _fail("live enrollment in a cancelled course")
        if status == "completed":
            if not enrollment["certification_number"] \
                    or not enrollment["completed_at"] \
                    or enrollment["cancelled_at"]:
                _fail("completed enrollment data inconsistent")
        elif status == "enrolled":
            if enrollment["certification_number"] \
                    or enrollment["completed_at"] \
                    or enrollment["cancelled_at"]:
                _fail("active enrollment carries completion data")
        else:
            if not enrollment["cancelled_at"] \
                    or enrollment["certification_number"] \
                    or enrollment["completed_at"]:
                _fail("cancelled enrollment data inconsistent")
    for course_id, count in enrolled.items():
        if count > courses[course_id]["capacity"]:
            _fail("course is over capacity")

    # --- trips / bookings / passengers ---
    for trip in tables["trips"]:
        if not 1 <= trip["capacity"] <= 1000:
            _fail("trip capacity out of range")
        if not 1 <= trip["max_depth_m"] <= 200:
            _fail("trip depth out of range")
        if trip["min_cert_level"] != "none" \
                and trip["max_depth_m"] > depth_limit_m(
                    trip["min_cert_level"]):
            _fail("trip depth exceeds its minimum certification")
        if trip["guide_id"] is None or staff[trip["guide_id"]][
                "role"] not in GUIDE_ROLES:
            _fail("trip guide invalid")
        if parse_datetime(trip["returns_at"], "returns_at") \
                <= parse_datetime(trip["departs_at"], "departs_at"):
            _fail("trip returns before it departs")
        if trip["status"] == "scheduled":
            for start, end, _code in sessions_by_instructor.get(
                    trip["guide_id"], []):
                if overlaps(
                        start, end,
                        parse_datetime(trip["departs_at"],
                                       "departs_at"),
                        parse_datetime(trip["returns_at"],
                                       "returns_at")):
                    _fail("guide teaches and guides at the same time")
    scheduled_by_guide = {}
    for trip in tables["trips"]:
        if trip["status"] == "scheduled":
            scheduled_by_guide.setdefault(
                trip["guide_id"], []).append(trip)
    for guided in scheduled_by_guide.values():
        for i, first in enumerate(guided):
            for second in guided[i + 1:]:
                if overlaps(
                        parse_datetime(first["departs_at"], "d"),
                        parse_datetime(first["returns_at"], "r"),
                        parse_datetime(second["departs_at"], "d"),
                        parse_datetime(second["returns_at"], "r")):
                    _fail("guide leads overlapping trips")
    passengers_by_booking = _by(tables["trip_passengers"],
                                 "booking_id")
    seats = {}
    divers_by_trip = {}
    for booking in tables["trip_bookings"]:
        trip = trips[booking["trip_id"]]
        passengers = passengers_by_booking.get(booking["id"], [])
        passenger_ids = [p["customer_id"] for p in passengers]
        if version >= 2 and len(passenger_ids) \
                != booking["seats"] - 1:
            _fail("trip booking seats do not match named divers")
        diver_ids = [booking["customer_id"], *passenger_ids]
        if len(set(diver_ids)) != len(diver_ids):
            _fail("trip booking has a duplicate diver")
        status = booking["status"]
        if status == "cancelled":
            if not booking["cancelled_at"]:
                _fail("cancelled booking has no timestamp")
        elif booking["cancelled_at"]:
            _fail("live booking carries a cancellation timestamp")
        if trip["status"] in ("cancelled", "cancelled_weather") \
                and status != "cancelled":
            _fail("live booking on a cancelled trip")
        if trip["status"] == "completed" and status == "booked":
            _fail("unresolved booking on a completed trip")
        if trip["status"] == "scheduled" and status == "no_show":
            _fail("no-show booking on a scheduled trip")
        if status in ("booked", "checked_in"):
            seats[booking["trip_id"]] = seats.get(
                booking["trip_id"], 0) + booking["seats"]
            trip_divers = divers_by_trip.setdefault(
                booking["trip_id"], set())
            for cid in diver_ids:
                if cid in trip_divers:
                    _fail("diver booked twice on one trip")
                trip_divers.add(cid)
                customer = customers[cid]
                if not customer["waiver_signed"]:
                    _fail("trip diver without a signed waiver")
                if not cert_at_least(customer["cert_level"],
                                     trip["min_cert_level"]):
                    _fail("trip diver below minimum certification")
                if trip["max_depth_m"] > depth_limit_m(
                        customer["cert_level"]):
                    _fail("trip diver depth limit exceeded")
    for trip_id, count in seats.items():
        if count > trips[trip_id]["capacity"]:
            _fail("trip is over capacity")

def restore_backup(service, data):
    """Validate, then atomically replace all data. Counters keep
    the higher of current/backup so numbers are never reissued."""
    tables = _validate_backup(data)
    current_counters = {
        row["name"]: row["value"] for row in service.store.query(
            "SELECT name, value FROM counters")}
    with service.store.transaction() as conn:
        for table in reversed(list(TABLE_COLUMNS)):
            conn.execute(f"DELETE FROM {table}")
        for table, columns in TABLE_COLUMNS.items():
            placeholders = ",".join("?" * len(columns))
            for row in tables[table]:
                conn.execute(
                    f"INSERT INTO {table}({', '.join(columns)}) "
                    f"VALUES({placeholders})",
                    tuple(row[column] for column in columns))
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key,value) "
                "VALUES(?,?)", (key, value))
        conn.execute(
            "INSERT OR IGNORE INTO settings(key,value) "
            "VALUES('app_marker',?)", (APP_MARKER,))
        conn.execute(
            "INSERT INTO settings(key,value) "
            "VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE "
            "SET value=excluded.value", (str(SCHEMA_VERSION),))
        for name, value in current_counters.items():
            conn.execute(
                "INSERT INTO counters(name,value) VALUES(?,?) "
                "ON CONFLICT(name) DO UPDATE SET value="
                "MAX(value, excluded.value)", (name, value))
    return {"restored": True,
            "counts": {table: len(rows)
                       for table, rows in tables.items()}}
