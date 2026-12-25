"""CSV import/export and JSON backup/restore for SkiDesk Pro.

Imports are all-or-nothing: every row is validated first, and a
single bad row rejects the whole file with the row number, leaving
the database untouched.  Exports neutralize spreadsheet formula
injection.  Backups carry a SHA-256 checksum over the canonical
payload; because a checksum is not a MAC, restore additionally
validates settings, types, ranges, enums, uniqueness, every
cross-table reference (including polymorphic payment/invoice
references), counters, money consistency (gift payments tied to
the gift ledger, invoices tied to their record, tender nets),
stock/gift ledger ties to their sales/jobs/records, and
cross-entity state consistency (equipment vs open rentals/jobs,
rental/job status vs items and timestamps, one open job per
fleet item, no overlapping bookings) before replacing anything,
inside one transaction.  A backup the live service could never
have produced is rejected with a ValidationError.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3

from .domain import (ABILITY_LEVELS, CONDITIONS, DEFAULT_SETTINGS,
                     EQUIPMENT_STATUSES, EQUIPMENT_TYPES,
                     INT_SETTINGS, JOB_STATUSES, MAX_CENTS,
                     OPEN_JOB_STATUSES, PAYMENT_KINDS,
                     PAYMENT_METHODS, RATE_PLANS, REF_TYPES,
                     RENTAL_STATUSES, SALE_STATUSES, STAFF_ROLES,
                     TEXT_SETTINGS, INVOICE_STATUSES, iso,
                     normalize_code, overlaps, parse_date,
                     parse_datetime, percent_of, plan_units,
                     require_email, validate_text_setting)
from .errors import ValidationError
from .store import APP_MARKER, SCHEMA_VERSION, TABLE_COLUMNS

CUSTOMER_FIELDS = ["name", "phone", "email", "height_cm", "weight_kg",
                   "boot_size", "ability_level", "waiver_signed",
                   "waiver_signed_on", "notes"]
EQUIPMENT_FIELDS = ["asset_code", "equip_type", "brand", "model",
                    "size_label", "length_cm", "condition", "status",
                    "purchase_cost_cents", "rate_half_day_cents",
                    "rate_day_cents", "rate_weekend_cents",
                    "rate_week_cents", "deposit_cents", "din_min_x10",
                    "din_max_x10", "notes"]
PRODUCT_FIELDS = ["sku", "name", "category", "stock", "reorder_point",
                  "cost_cents", "price_cents", "notes"]
_INT_FIELDS = {"height_cm", "weight_kg", "length_cm",
               "purchase_cost_cents", "rate_half_day_cents",
               "rate_day_cents", "rate_weekend_cents",
               "rate_week_cents", "deposit_cents", "din_min_x10",
               "din_max_x10", "stock", "reorder_point", "cost_cents",
               "price_cents"}


_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")


def _needs_csv_escape(value):
    """True when a spreadsheet could read this cell as a formula:
    a formula leader after optional spaces / a UTF-8 BOM, or an
    apostrophe-escaped form of such a cell.  The apostrophe case
    is recursive so that a value literally starting with "'=..."
    escapes one level deeper than "=..." and the round trip is
    exact instead of gaining an apostrophe every cycle."""
    stripped = value.lstrip(" \ufeff")
    if stripped[:1] in _FORMULA_LEADERS:
        return True
    return stripped[:1] == "'" and \
        _needs_csv_escape(stripped[1:])


def _csv_safe(value):
    """Neutralize spreadsheet formula injection: a text cell that
    could start a formula is prefixed with an apostrophe, which
    spreadsheets display as plain text.  _from_csv strips exactly
    that one apostrophe back for round-trip fidelity."""
    if isinstance(value, str) and value and \
            _needs_csv_escape(value):
        return "'" + value
    return value


def _csv_unsafe(value):
    if len(value) > 1 and value[0] == "'" and \
            _needs_csv_escape(value[1:]):
        return value[1:]
    return value


def _to_csv(rows, fields):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields,
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: _csv_safe(
            "" if row.get(f) is None else row.get(f))
            for f in fields})
    return buffer.getvalue()


_CSV_DEFAULTS = {"ability_level": "unknown", "condition": "good",
                 "status": "available", "category": "other"}


def _from_csv(text, fields, label):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{label} CSV is empty")
    # Excel exports carry a UTF-8 BOM; accept it.
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header row")
    header = [h.strip().lstrip("\ufeff") for h in reader.fieldnames]
    if len(header) != len(set(header)):
        raise ValidationError(
            f"{label} CSV has duplicate columns")
    missing = [f for f in fields[:2] if f not in header]
    if missing:
        raise ValidationError(
            f"{label} CSV is missing columns: {missing}")
    unknown = [h for h in header if h not in fields]
    if unknown:
        raise ValidationError(
            f"{label} CSV has unknown columns: {unknown}")
    reader.fieldnames = header
    rows = []
    for number, raw in enumerate(reader, start=2):
        if raw is None or all(not (v or "").strip()
                               for v in (raw.get(None) or [])
                               + [raw.get(h) for h in header]):
            continue
        if raw.get(None):
            raise ValidationError(
                f"{label} row {number}: too many fields")
        row = {}
        for field in fields:
            value = (raw.get(field) or "").strip()
            if field in _INT_FIELDS:
                if value == "":
                    if field in ("din_min_x10", "din_max_x10"):
                        row[field] = None
                        continue
                    value = "0"
                try:
                    row[field] = int(value)
                except ValueError:
                    raise ValidationError(
                        f"{label} row {number}: {field} must be an "
                        f"integer, got {value!r}")
            elif field == "waiver_signed":
                if value.lower() in ("1", "true", "yes"):
                    row[field] = True
                elif value.lower() in ("0", "false", "no", ""):
                    row[field] = False
                else:
                    raise ValidationError(
                        f"{label} row {number}: waiver_signed must "
                        "be true/false")
            else:
                # Minimal-column files: empty optional fields take
                # their domain defaults instead of failing.
                if value == "" and field in _CSV_DEFAULTS:
                    value = _CSV_DEFAULTS[field]
                row[field] = _csv_unsafe(value)
        rows.append((number, row))
    if not rows:
        raise ValidationError(f"{label} CSV has no data rows")
    return rows


def export_customers_csv(service):
    return _to_csv(service.list_customers(), CUSTOMER_FIELDS)


def export_equipment_csv(service):
    return _to_csv(service.list_equipment(), EQUIPMENT_FIELDS)


def export_products_csv(service):
    return _to_csv(service.list_products(), PRODUCT_FIELDS)


def _import(service, text, fields, label, add):
    rows = _from_csv(text, fields, label)
    # Validate duplicates inside the file before touching the DB.
    created = []
    try:
        for number, row in rows:
            try:
                created.append(add(row))
            except Exception as exc:
                raise ValidationError(
                    f"{label} row {number}: {exc}") from exc
    except Exception:
        # Roll back by deleting what this import created is unsafe in
        # general; instead imports run their adds through the
        # service which validates first -- but to guarantee
        # all-or-nothing we pre-validate in the callers below.
        raise
    return created


def import_customers_csv(service, text):
    rows = _from_csv(text, CUSTOMER_FIELDS, "customers")
    for number, row in rows:
        if not row["name"]:
            raise ValidationError(
                f"customers row {number}: name is required")
        if row["waiver_signed"] and not row["waiver_signed_on"]:
            row["waiver_signed_on"] = None
        if not row["waiver_signed"]:
            row["waiver_signed_on"] = None
    # Dry-run validation on a throwaway in-memory service clone is
    # overkill; instead create inside one outer check: snapshot ids
    # and delete on failure (customers have no dependents yet).
    before = {c["id"] for c in service.list_customers()}
    created = []
    try:
        for number, row in rows:
            try:
                created.append(service.add_customer(**row))
            except Exception as exc:
                raise ValidationError(
                    f"customers row {number}: {exc}") from exc
    except Exception:
        with service.store.transaction() as conn:
            for customer in created:
                if customer["id"] not in before:
                    conn.execute("DELETE FROM customers WHERE id=?",
                                 (customer["id"],))
        raise
    return created


def import_equipment_csv(service, text):
    rows = _from_csv(text, EQUIPMENT_FIELDS, "equipment")
    codes = [r["asset_code"].upper() for _n, r in rows]
    if len(codes) != len(set(codes)):
        raise ValidationError(
            "equipment CSV contains duplicate asset_code values")
    created = []
    try:
        for number, row in rows:
            try:
                # status=rented is rejected by add_equipment, not
                # silently rewritten to available.
                created.append(service.add_equipment(**row))
            except Exception as exc:
                raise ValidationError(
                    f"equipment row {number}: {exc}") from exc
    except Exception:
        with service.store.transaction() as conn:
            for equip in created:
                conn.execute("DELETE FROM equipment WHERE id=?",
                             (equip["id"],))
        raise
    return created


def import_products_csv(service, text):
    rows = _from_csv(text, PRODUCT_FIELDS, "products")
    skus = [r["sku"].upper() for _n, r in rows]
    if len(skus) != len(set(skus)):
        raise ValidationError(
            "products CSV contains duplicate sku values")
    created = []
    try:
        for number, row in rows:
            try:
                created.append(service.add_product(**row))
            except Exception as exc:
                raise ValidationError(
                    f"products row {number}: {exc}") from exc
    except Exception:
        with service.store.transaction() as conn:
            for product in created:
                conn.execute(
                    "DELETE FROM stock_moves WHERE product_id=?",
                    (product["id"],))
                conn.execute("DELETE FROM products WHERE id=?",
                             (product["id"],))
        raise
    return created


# ------------------------------------------------------------ backup
def _canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def export_backup(service):
    tables = {}
    for table, columns in TABLE_COLUMNS.items():
        rows = service.store.query(
            f"SELECT {', '.join(columns)} FROM {table}")
        tables[table] = rows
    payload = {"app": APP_MARKER, "schema_version": SCHEMA_VERSION,
                "exported_at": iso(service.now()), "tables": tables}
    checksum = hashlib.sha256(
        _canonical(payload).encode("utf-8")).hexdigest()
    return {"checksum": checksum, "payload": payload}


def backup_to_json(service):
    return json.dumps(export_backup(service), indent=2,
                      ensure_ascii=False)


# -------------------------------------------------- backup validation
# Column kinds: "int" (with optional min/max), "text", "bool" (0/1),
# "date"/"datetime" (ISO, stored as text), or an enum tuple.
# A trailing "?" in the kind string means the column may be NULL.
_ENUMS = {
    ("customers", "ability_level"): ABILITY_LEVELS,
    ("staff", "role"): STAFF_ROLES,
    ("equipment", "equip_type"): EQUIPMENT_TYPES,
    ("equipment", "condition"): CONDITIONS,
    ("equipment", "status"): EQUIPMENT_STATUSES,
    ("rentals", "status"): RENTAL_STATUSES,
    ("rental_items", "rate_plan"): RATE_PLANS,
    ("rental_items", "return_condition"): CONDITIONS,
    ("service_jobs", "status"): JOB_STATUSES,
    ("sales", "status"): SALE_STATUSES,
    ("payments", "ref_type"): REF_TYPES,
    ("payments", "kind"): PAYMENT_KINDS,
    ("payments", "method"): PAYMENT_METHODS,
    ("invoices", "ref_type"): REF_TYPES,
    ("invoices", "status"): INVOICE_STATUSES,
}
_NULLABLE = {
    ("customers", "waiver_signed_on"),
    ("equipment", "din_min_x10"), ("equipment", "din_max_x10"),
    ("rentals", "checked_out_at"), ("rentals", "returned_at"),
    ("rentals", "cancelled_at"),
    ("rental_items", "returned_at"),
    ("rental_items", "return_condition"),
    ("service_jobs", "customer_id"),
    ("service_jobs", "equipment_id"),
    ("service_jobs", "technician_id"),
    ("service_jobs", "promised_on"), ("service_jobs", "ready_at"),
    ("service_jobs", "picked_up_at"),
    ("service_jobs", "cancelled_at"),
    ("job_services", "service_id"),
    ("sales", "customer_id"),
    ("stock_moves", "ref_id"),
    ("gift_cards", "expires_on"),
    ("gift_ledger", "ref_id"),
    ("invoices", "customer_id"), ("invoices", "voided_at"),
}
_DATE_COLS = {"waiver_signed_on", "promised_on", "issued_on",
              "expires_on"}
_DATETIME_COLS = {"created_at", "start_at", "end_at",
                  "checked_out_at", "returned_at", "cancelled_at",
                  "received_at", "ready_at", "picked_up_at",
                  "issued_at", "voided_at"}
_BOOL_COLS = {"waiver_signed", "active", "voided"}
# Integer columns that may legitimately be negative (ledger deltas).
_SIGNED_INT_COLS = {("payments", "amount_cents"),
                    ("stock_moves", "delta"),
                    ("gift_ledger", "delta_cents")}
_INT_RANGES = {
    ("customers", "height_cm"): (0, 300),
    ("customers", "weight_kg"): (0, 500),
    ("equipment", "length_cm"): (0, 300),
    ("equipment", "din_min_x10"): (5, 200),
    ("equipment", "din_max_x10"): (5, 200),
    ("rentals", "tax_bps"): (0, 10000),
    ("service_jobs", "tax_bps"): (0, 10000),
    ("sales", "tax_bps"): (0, 10000),
    ("invoices", "tax_bps"): (0, 10000),
    ("rental_items", "units"): (1, MAX_CENTS),
    ("job_services", "quantity"): (1, MAX_CENTS),
    ("job_parts", "quantity"): (1, MAX_CENTS),
    ("sale_items", "quantity"): (1, MAX_CENTS),
    ("gift_cards", "initial_cents"): (1, MAX_CENTS),
    ("service_catalog", "estimated_minutes"): (1, 100000),
    ("job_services", "estimated_minutes"): (1, MAX_CENTS),
}
_COUNTER_NAMES = {"rental", "job", "gift_card", "invoice"}
# Counters only move forward (a restore can leave them ahead of
# the restored tables), but a value near the money cap is not a
# counter any shop produced; cap them well below it.
_MAX_COUNTER = 10 ** 12 - 1
_MAX_ID = 10 ** 12
_NUMBER_FORMATS = {
    "rentals": ("contract_number", "rental", "RNT"),
    "service_jobs": ("ticket_number", "job", "JOB"),
    "invoices": ("number", "invoice", "INV"),
}
_UNIQUE_COLS = {
    "equipment": ("asset_code",),
    "service_catalog": ("code",),
    "products": ("sku",),
    "rentals": ("contract_number",),
    "service_jobs": ("ticket_number",),
    "gift_cards": ("code",),
    "invoices": ("number",),
}
_CODE_COLS = {("equipment", "asset_code"),
              ("service_catalog", "code"), ("products", "sku"),
              ("gift_cards", "code"),
              ("job_services", "service_code"),
              ("job_parts", "sku"), ("sale_items", "sku"),
              ("payments", "gift_card_code")}
# Text length caps the live validators enforce, per column.
_TEXT_LIMITS = {
    ("customers", "name"): 500, ("customers", "phone"): 40,
    ("customers", "email"): 254, ("customers", "boot_size"): 20,
    ("staff", "name"): 500, ("staff", "email"): 254,
    ("staff", "phone"): 40,
    ("equipment", "asset_code"): 64, ("equipment", "brand"): 100,
    ("equipment", "model"): 100, ("equipment", "size_label"): 40,
    ("service_catalog", "code"): 64,
    ("service_catalog", "name"): 500,
    ("products", "sku"): 64, ("products", "name"): 500,
    ("products", "category"): 60,
    ("stock_moves", "reason"): 60, ("stock_moves", "ref_type"): 10,
    ("rentals", "contract_number"): 16,
    ("service_jobs", "ticket_number"): 16,
    ("job_services", "service_code"): 64,
    ("job_services", "description"): 500,
    ("job_parts", "sku"): 64, ("job_parts", "description"): 500,
    ("sale_items", "sku"): 64, ("sale_items", "description"): 500,
    ("payments", "gift_card_code"): 64,
    ("gift_cards", "code"): 64, ("gift_cards", "void_reason"): 500,
    ("gift_ledger", "reason"): 20, ("gift_ledger", "ref_type"): 10,
    ("invoices", "number"): 16, ("invoices", "void_reason"): 500,
    ("invoices", "lines_json"): 1000000,
    ("settings", "key"): 64, ("settings", "value"): 80,
    ("counters", "name"): 20,
}
_NONEMPTY_TEXT = {"name", "description", "service_code", "sku",
                  "asset_code", "code", "contract_number",
                  "ticket_number", "number", "category", "reason"}


def _backup_fail(message):
    raise ValidationError(f"invalid backup: {message}")


def _validate_backup_rows(tables):
    for table, columns in TABLE_COLUMNS.items():
        seen_ids = set()
        seen_unique = {col: set()
                       for col in _UNIQUE_COLS.get(table, ())}
        for row in tables[table]:
            if not isinstance(row, dict) or \
                    set(row) != set(columns):
                _backup_fail(
                    f"table {table} has unexpected columns")
            for column in columns:
                value = row[column]
                key = (table, column)
                if value is None:
                    if key not in _NULLABLE:
                        _backup_fail(
                            f"{table}.{column} must not be null")
                    continue
                if column == "id" or column.endswith("_id"):
                    if isinstance(value, bool) or \
                            not isinstance(value, int) or \
                            not 1 <= value <= _MAX_ID:
                        _backup_fail(
                            f"{table}.{column} must be a positive "
                            "integer")
                elif key in _ENUMS:
                    if value not in _ENUMS[key]:
                        _backup_fail(
                            f"{table}.{column} has invalid value "
                            f"{value!r}")
                elif column in _BOOL_COLS:
                    if value not in (0, 1) or \
                            isinstance(value, bool):
                        _backup_fail(
                            f"{table}.{column} must be 0 or 1")
                elif column in _DATE_COLS:
                    if not isinstance(value, str):
                        _backup_fail(
                            f"{table}.{column} must be text")
                    try:
                        parsed = parse_date(value, column)
                    except ValidationError:
                        _backup_fail(
                            f"{table}.{column} is not a valid date")
                    if parsed.isoformat() != value:
                        _backup_fail(
                            f"{table}.{column} is not a canonical "
                            "ISO date")
                elif column in _DATETIME_COLS:
                    if not isinstance(value, str):
                        _backup_fail(
                            f"{table}.{column} must be text")
                    try:
                        parsed = parse_datetime(value, column)
                    except ValidationError:
                        _backup_fail(
                            f"{table}.{column} is not a valid "
                            "datetime")
                    if iso(parsed) != value:
                        _backup_fail(
                            f"{table}.{column} is not a canonical "
                            "UTC ISO datetime")
                elif column.endswith("_cents") or column in (
                        "stock", "reorder_point", "rental_count",
                        "rentals_since_service", "quantity",
                        "returned_quantity", "units", "tax_bps",
                        "estimated_minutes", "labor_minutes",
                        "height_cm", "weight_kg", "length_cm",
                        "din_min_x10", "din_max_x10",
                        "balance_after", "delta") or \
                        (table == "counters" and column == "value"):
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        _backup_fail(
                            f"{table}.{column} must be an integer")
                    low, high = _INT_RANGES.get(
                        key, (None, MAX_CENTS))
                    if key not in _SIGNED_INT_COLS and low is None:
                        low = 0
                    if low is not None and value < low:
                        _backup_fail(
                            f"{table}.{column} is below {low}")
                    if value > high or value < -MAX_CENTS:
                        _backup_fail(
                            f"{table}.{column} is out of range")
                else:
                    if not isinstance(value, str):
                        _backup_fail(
                            f"{table}.{column} must be text")
                    if len(value) > _TEXT_LIMITS.get(key, 2000):
                        _backup_fail(
                            f"{table}.{column} is too long")
                    if column in _NONEMPTY_TEXT and not value:
                        _backup_fail(
                            f"{table}.{column} must not be empty")
                    # Every text column is stripped on write.
                    if value != value.strip():
                        _backup_fail(
                            f"{table}.{column} has surrounding "
                            "whitespace")
                    if column == "email" and value:
                        try:
                            if require_email(value) != value:
                                _backup_fail(
                                    f"{table}.email is not a "
                                    "valid email address")
                        except ValidationError:
                            _backup_fail(
                                f"{table}.email is not a valid "
                                "email address")
                if key in _CODE_COLS and value:
                    try:
                        if normalize_code(value, column) != value:
                            _backup_fail(
                                f"{table}.{column} is not a "
                                "normalized code")
                    except ValidationError:
                        _backup_fail(
                            f"{table}.{column} is not a valid code")
            if "id" in row:
                if row["id"] in seen_ids:
                    _backup_fail(f"table {table} has duplicate ids")
                seen_ids.add(row["id"])
            for column, seen in seen_unique.items():
                if row[column] in seen:
                    _backup_fail(
                        f"table {table} has duplicate {column} "
                        f"{row[column]!r}")
                seen.add(row[column])


def _validate_backup_settings(tables, payload_version):
    rows = tables["settings"]
    settings = {}
    for row in rows:
        if row["key"] in settings:
            _backup_fail("duplicate setting keys")
        settings[row["key"]] = row["value"]
    allowed = set(DEFAULT_SETTINGS) | {"app_marker",
                                       "schema_version"}
    unknown = set(settings) - allowed
    if unknown:
        _backup_fail(f"unknown settings: {sorted(unknown)}")
    missing = allowed - set(settings)
    if missing:
        # In particular a missing app_marker would brick the
        # database on next open; never restore that.
        _backup_fail(f"missing settings: {sorted(missing)}")
    if settings["app_marker"] != APP_MARKER:
        _backup_fail("settings app_marker does not match")
    if settings["schema_version"] != str(payload_version):
        _backup_fail("settings schema_version does not match the "
                     "backup schema version")
    for key, (low, high) in INT_SETTINGS.items():
        raw = settings[key]
        if not re.fullmatch(r"-?\d+", raw or "") or \
                str(int(raw)) != raw:
            _backup_fail(f"setting {key} is not an integer")
        if not low <= int(raw) <= high:
            _backup_fail(f"setting {key} is out of range")
    if int(settings["shop_close_hour"]) <= \
            int(settings["shop_open_hour"]):
        _backup_fail("shop_close_hour must be after shop_open_hour")
    for key in TEXT_SETTINGS:
        try:
            if validate_text_setting(key, settings[key]) \
                    != settings[key]:
                _backup_fail(f"setting {key} is not normalized")
        except ValidationError as exc:
            _backup_fail(str(exc))


def _validate_backup_consistency(tables, version, exported_on):
    ids = {t: {r["id"] for r in tables[t]}
           for t in TABLE_COLUMNS if t not in ("settings",
                                               "counters")}
    by_id = {t: {r["id"]: r for r in tables[t]} for t in ids}
    checks = [
        ("rentals", "customer_id", "customers"),
        ("rental_items", "rental_id", "rentals"),
        ("rental_items", "equipment_id", "equipment"),
        ("service_jobs", "customer_id", "customers"),
        ("service_jobs", "equipment_id", "equipment"),
        ("service_jobs", "technician_id", "staff"),
        ("job_services", "job_id", "service_jobs"),
        ("job_services", "service_id", "service_catalog"),
        ("job_parts", "job_id", "service_jobs"),
        ("job_parts", "product_id", "products"),
        ("sales", "customer_id", "customers"),
        ("sale_items", "sale_id", "sales"),
        ("sale_items", "product_id", "products"),
        ("stock_moves", "product_id", "products"),
        ("gift_ledger", "gift_card_id", "gift_cards"),
        ("invoices", "customer_id", "customers"),
    ]
    for table, column, target in checks:
        for row in tables[table]:
            if row[column] is not None and \
                    row[column] not in ids[target]:
                _backup_fail(
                    f"{table}.{column} references a missing "
                    f"{target} record")
    ref_tables = {"rental": "rentals", "job": "service_jobs",
                  "sale": "sales"}
    records = {ref: by_id[table]
               for ref, table in ref_tables.items()}
    gift_by_code = {r["code"]: r for r in tables["gift_cards"]}
    gift_by_id = by_id["gift_cards"]

    def lines_by(table, key):
        grouped = {}
        for row in tables[table]:
            grouped.setdefault(row[key], []).append(row)
        return grouped

    rental_items = lines_by("rental_items", "rental_id")
    job_services = lines_by("job_services", "job_id")
    job_parts = lines_by("job_parts", "job_id")
    sale_items = lines_by("sale_items", "sale_id")
    for grouped in (rental_items, job_services, job_parts,
                    sale_items):
        for rows in grouped.values():
            rows.sort(key=lambda r: r["id"])

    # Payments: polymorphic references and gift-card shape.  The
    # amounts are tied to the gift ledger and to tender nets below.
    for row in tables["payments"]:
        if row["ref_id"] not in ids[ref_tables[row["ref_type"]]]:
            _backup_fail("payments.ref_id references a missing "
                         f"{row['ref_type']} record")
        if row["kind"] == "deposit" and row["ref_type"] != "rental":
            _backup_fail("deposit payment on a non-rental record")
        if row["method"] == "gift_card":
            card = gift_by_code.get(row["gift_card_code"])
            if card is None:
                _backup_fail("gift-card payment references a "
                             "missing gift card")
            if row["kind"] != "charge":
                _backup_fail("gift-card payment is not a charge")
            if card["expires_on"] and \
                    row["created_at"][:10] > card["expires_on"]:
                _backup_fail(
                    "gift-card payment after the card expired")
        elif row["gift_card_code"]:
            _backup_fail("non-gift payment carries a gift card code")
        if row["amount_cents"] == 0:
            _backup_fail("payment amount must not be zero")
        if row["amount_cents"] < 0 and \
                row["notes"] == "sale return refund" and \
                row["ref_type"] != "sale":
            _backup_fail(
                "sale-return refund payment on a non-sale record")

    # Invoices: tied to the underlying record, not just internally
    # consistent.  An invoice is a snapshot, so amounts may lag a
    # record that later grew (extension, late fee, damage, added
    # parts) or shrank (sale returns) -- but customer, tax rate,
    # discount and the tax arithmetic are fixed at issuance.
    for row in tables["invoices"]:
        if row["ref_id"] not in ids[ref_tables[row["ref_type"]]]:
            _backup_fail("invoices.ref_id references a missing "
                         f"{row['ref_type']} record")
        record = records[row["ref_type"]][row["ref_id"]]
        if row["customer_id"] != record["customer_id"]:
            _backup_fail(
                "invoice customer does not match its record")
        if row["tax_bps"] != record["tax_bps"]:
            _backup_fail("invoice tax rate does not match its "
                         "record")
        if row["status"] == "issued":
            if row["voided_at"] is not None or row["void_reason"]:
                _backup_fail("issued invoice carries void data")
            if record["status"] == "cancelled":
                _backup_fail(
                    "issued invoice for a cancelled record")
        elif row["voided_at"] is None or not row["void_reason"]:
            _backup_fail("void invoice has no void time/reason")
        try:
            snapshot = json.loads(row["lines_json"])
        except (ValueError, TypeError):
            _backup_fail("invoice lines_json is not valid JSON")
        if not isinstance(snapshot, dict) or \
                not set(snapshot) <= {"lines", "returns_cents",
                                      "header"} or \
                not isinstance(snapshot.get("lines"), list) or \
                not isinstance(snapshot.get("returns_cents"), int) \
                or isinstance(snapshot.get("returns_cents"), bool):
            _backup_fail("invoice lines_json has an invalid shape")
        if snapshot["returns_cents"] != 0:
            _backup_fail("invoice returns_cents is never produced "
                         "by the live service")
        header = snapshot.get("header")
        if header is not None:
            if not isinstance(header, dict) or set(header) != {
                    "shop_name", "currency_symbol",
                    "customer_name"}:
                _backup_fail("invoice header snapshot is invalid")
            for key in ("shop_name", "currency_symbol"):
                try:
                    if validate_text_setting(key, header[key]) \
                            != header[key]:
                        _backup_fail(
                            "invoice header snapshot is invalid")
                except (ValidationError, TypeError):
                    _backup_fail(
                        "invoice header snapshot is invalid")
            customer_name = header["customer_name"]
            if row["customer_id"] is None:
                if customer_name is not None:
                    _backup_fail(
                        "invoice header names a customer the "
                        "invoice does not have")
            elif not isinstance(customer_name, str) or \
                    not customer_name or \
                    customer_name != customer_name.strip() or \
                    len(customer_name) > 500 or \
                    any(ord(ch) < 32 or ord(ch) == 127
                        for ch in customer_name):
                _backup_fail("invoice header customer is invalid")
        lines = snapshot["lines"]
        for entry in lines:
            if not isinstance(entry, dict) or \
                    set(entry) != {"label", "amount_cents"} or \
                    not isinstance(entry.get("label"), str) or \
                    not entry["label"] or \
                    entry["label"] != entry["label"].strip() or \
                    len(entry["label"]) > 600 or \
                    any(ord(ch) < 32 or ord(ch) == 127
                        for ch in entry["label"]) or \
                    not isinstance(entry.get("amount_cents"), int) \
                    or isinstance(entry.get("amount_cents"), bool) \
                    or entry["amount_cents"] < 0:
                _backup_fail("invoice snapshot line is invalid")
        if version >= 2:
            if not lines:
                _backup_fail("invoice snapshot has no lines")
            if sum(e["amount_cents"] for e in lines) \
                    != row["subtotal_cents"]:
                _backup_fail("invoice snapshot lines do not sum "
                             "to the invoice subtotal")
        if row["subtotal_cents"] - row["discount_cents"] \
                + row["tax_cents"] != row["total_cents"]:
            _backup_fail("invoice total is inconsistent")
        if row["ref_type"] == "rental":
            if row["discount_cents"] != record["discount_cents"]:
                _backup_fail(
                    "invoice discount does not match its rental")
            if percent_of(row["subtotal_cents"]
                          - row["discount_cents"],
                          row["tax_bps"]) != row["tax_cents"]:
                _backup_fail("invoice tax does not match its "
                             "subtotal, discount and tax rate")
            if row["subtotal_cents"] > record["subtotal_cents"] \
                    + record["late_fee_cents"] \
                    + record["damage_cents"]:
                _backup_fail(
                    "invoice subtotal exceeds its rental")
            if version >= 2:
                items = rental_items.get(record["id"], [])
                if not len(items) <= len(lines) \
                        <= len(items) + 2:
                    _backup_fail(
                        "invoice lines do not match its rental")
                for item, entry in zip(items, lines):
                    equip = by_id["equipment"][
                        item["equipment_id"]]
                    prefix = (f"{equip['asset_code']} "
                              f"{equip['equip_type']} "
                              f"{item['rate_plan']} x")
                    suffix = entry["label"][len(prefix):] \
                        if entry["label"].startswith(prefix) \
                        else ""
                    if not suffix.isdigit() or \
                            not 1 <= int(suffix) <= item["units"] \
                            or entry["amount_cents"] != \
                            int(suffix) * item["unit_rate_cents"]:
                        _backup_fail(
                            "invoice line does not match its "
                            "rental item")
                extras = lines[len(items):]
                expected_extras = [
                    ("Late fee", record["late_fee_cents"]),
                    ("Damage", record["damage_cents"])]
                pos = 0
                for label, current in expected_extras:
                    if pos < len(extras) and \
                            extras[pos]["label"] == label:
                        if not 0 < extras[pos]["amount_cents"] \
                                <= current:
                            _backup_fail(
                                "invoice late/damage line exceeds "
                                "its rental")
                        pos += 1
                if pos != len(extras):
                    _backup_fail(
                        "invoice lines do not match its rental")
        elif row["ref_type"] == "job":
            if row["discount_cents"] != record["discount_cents"]:
                _backup_fail(
                    "invoice discount does not match its job")
            if percent_of(row["subtotal_cents"]
                          - row["discount_cents"],
                          row["tax_bps"]) != row["tax_cents"]:
                _backup_fail("invoice tax does not match its "
                             "subtotal, discount and tax rate")
            if not record["services_cents"] \
                    + record["rush_fee_cents"] \
                    <= row["subtotal_cents"] \
                    <= record["services_cents"] \
                    + record["parts_cents"] \
                    + record["rush_fee_cents"]:
                _backup_fail("invoice subtotal does not match "
                             "its job")
            if version >= 2:
                services = job_services.get(record["id"], [])
                parts = job_parts.get(record["id"], [])
                rush_lines = 1 if record["rush_fee_cents"] else 0
                part_count = len(lines) - len(services) - rush_lines
                if not 0 <= part_count <= len(parts):
                    _backup_fail(
                        "invoice lines do not match its job")
                expected = [
                    (f"{s['description']} x{s['quantity']}",
                     s["line_total_cents"]) for s in services]
                expected += [
                    (f"{p['description']} x{p['quantity']}",
                     p["line_total_cents"])
                    for p in parts[:part_count]]
                if rush_lines:
                    expected.append(
                        ("Rush fee", record["rush_fee_cents"]))
                if [(e["label"], e["amount_cents"])
                        for e in lines] != expected:
                    _backup_fail(
                        "invoice lines do not match its job")
        else:
            # Sale invoice amounts are the exact kept-share
            # function of the invoice subtotal (kept gross) that
            # create_invoice computes, so recompute and compare.
            items = sale_items.get(record["id"], [])
            kept = row["subtotal_cents"]
            current_kept = record["subtotal_cents"] - sum(
                i["returned_quantity"] * i["unit_price_cents"]
                for i in items)
            if not current_kept <= kept \
                    <= record["subtotal_cents"]:
                _backup_fail(
                    "invoice subtotal does not match its sale")
            gross_returned = record["subtotal_cents"] - kept
            if not gross_returned or not record["subtotal_cents"]:
                returned_value = 0
            elif kept == 0:
                returned_value = record["total_cents"]
            else:
                returned_value = (
                    2 * record["total_cents"] * gross_returned
                    + record["subtotal_cents"]) \
                    // (2 * record["subtotal_cents"])
            total = record["total_cents"] - returned_value
            if not record["subtotal_cents"] or kept <= 0:
                tax = 0
            elif kept >= record["subtotal_cents"]:
                tax = record["tax_cents"]
            else:
                tax = (2 * record["tax_cents"] * kept
                       + record["subtotal_cents"]) \
                    // (2 * record["subtotal_cents"])
            discount = kept + tax - total
            if discount < 0:
                discount = 0
                tax = total - kept
            elif discount > record["discount_cents"]:
                discount = record["discount_cents"]
                tax = total - kept + discount
            if tax < 0:
                tax = 0
                discount = kept - total
            if (row["discount_cents"], row["tax_cents"],
                    row["total_cents"]) != (discount, tax, total):
                _backup_fail(
                    "invoice amounts do not match the kept share "
                    "of its sale")
            if version >= 2:
                if all(e["label"].startswith("Returned: ")
                       for e in lines):
                    _backup_fail(
                        "invoice for a fully returned sale")
                returned_lines = [
                    e for e in lines
                    if e["label"].startswith("Returned: ")]
                if bool(returned_lines) != bool(gross_returned):
                    _backup_fail(
                        "invoice returned lines do not match its "
                        "sale")
                for entry in lines:
                    if entry["label"].startswith("Returned: "):
                        match = re.fullmatch(
                            r"Returned: (.+) x(\d+) "
                            r"\(not charged\)", entry["label"])
                        if not match or entry["amount_cents"] != 0 \
                                or match.group(1) not in {
                                    i["description"]
                                    for i in items}:
                            _backup_fail(
                                "invoice returned line does not "
                                "match its sale")
                    else:
                        match = re.fullmatch(r"(.+) x(\d+)",
                                             entry["label"])
                        if not match or not any(
                                i["description"] == match.group(1)
                                and 1 <= int(match.group(2))
                                <= i["quantity"]
                                and entry["amount_cents"]
                                == int(match.group(2))
                                * i["unit_price_cents"]
                                for i in items):
                            _backup_fail(
                                "invoice line does not match its "
                                "sale")

    # Counters: known names, capped, never behind an issued
    # number (which would reissue it).  Issued numbers keep the
    # exact zero-padded format the service generates.
    counters = {}
    for row in tables["counters"]:
        if row["name"] not in _COUNTER_NAMES:
            _backup_fail(f"unknown counter {row['name']!r}")
        if row["name"] in counters:
            _backup_fail("duplicate counters")
        if not 0 <= row["value"] <= _MAX_COUNTER:
            _backup_fail(f"counter {row['name']} is out of range")
        counters[row["name"]] = row["value"]
    for table, (column, counter, prefix) in \
            _NUMBER_FORMATS.items():
        highest = 0
        for row in tables[table]:
            match = re.fullmatch(rf"{prefix}-(\d+)", row[column])
            if not match or int(match.group(1)) < 1 or \
                    row[column] != "%s-%06d" % (
                        prefix, int(match.group(1))):
                _backup_fail(
                    f"{table}.{column} {row[column]!r} is not a "
                    "valid issued number")
            highest = max(highest, int(match.group(1)))
        if highest and counters.get(counter, 0) < highest:
            _backup_fail(
                f"counter {counter} is behind issued numbers")

    # Gift cards: balance within face value, sane dates/reasons.
    for row in tables["gift_cards"]:
        if row["balance_cents"] > row["initial_cents"]:
            _backup_fail("gift card balance exceeds its face value")
        if row["expires_on"] and \
                row["expires_on"] < row["issued_on"]:
            _backup_fail("gift card expires before it was issued")
        if row["voided"] and row["balance_cents"] != 0:
            _backup_fail("voided gift card still has a balance")
        if bool(row["voided"]) != bool(row["void_reason"]):
            _backup_fail("gift card void state is inconsistent")

    # Rentals: totals, status vs items/timestamps.
    for row in tables["rentals"]:
        start = parse_datetime(row["start_at"], "start_at")
        end = parse_datetime(row["end_at"], "end_at")
        if end <= start:
            _backup_fail("rental end is not after its start")
        items = rental_items.get(row["id"], [])
        if not items:
            _backup_fail("rental has no items")
        if sum(i["line_total_cents"] for i in items) \
                != row["subtotal_cents"]:
            _backup_fail("rental subtotal does not match its items")
        if sum(i["deposit_cents"] for i in items) \
                != row["deposit_required_cents"]:
            _backup_fail("rental deposit does not match its items")
        if sum(i["damage_cents"] for i in items) \
                != row["damage_cents"]:
            _backup_fail("rental damage does not match its items")
        taxable = row["subtotal_cents"] - row["discount_cents"] \
            + row["late_fee_cents"] + row["damage_cents"]
        if percent_of(taxable, row["tax_bps"]) != row["tax_cents"] \
                or taxable + row["tax_cents"] != row["total_cents"]:
            _backup_fail("rental total is inconsistent")
        if row["discount_cents"] > row["subtotal_cents"]:
            _backup_fail("rental discount exceeds subtotal")
        if row["discount_cents"] and not row["discount_reason"]:
            _backup_fail("rental discount has no reason")
        unreturned = [i for i in items if not i["returned_at"]]
        status = row["status"]
        if status == "reserved":
            if row["checked_out_at"] or row["returned_at"] \
                    or row["cancelled_at"] \
                    or len(unreturned) != len(items) \
                    or row["late_fee_cents"] or row["damage_cents"]:
                _backup_fail(
                    "reserved rental state is inconsistent")
        elif status == "checked_out":
            if not row["checked_out_at"] or row["returned_at"] \
                    or row["cancelled_at"] or not unreturned:
                _backup_fail(
                    "checked-out rental state is inconsistent")
        elif status == "returned":
            if not row["checked_out_at"] \
                    or not row["returned_at"] \
                    or row["cancelled_at"] or unreturned:
                _backup_fail(
                    "returned rental still has items out")
            if row["returned_at"] not in {
                    i["returned_at"] for i in items}:
                _backup_fail(
                    "rental returned_at matches no item return")
        elif status == "cancelled":
            if row["checked_out_at"] or row["returned_at"] \
                    or not row["cancelled_at"] \
                    or len(unreturned) != len(items) \
                    or row["late_fee_cents"] or row["damage_cents"]:
                _backup_fail(
                    "cancelled rental state is inconsistent")
    for row in tables["rental_items"]:
        if row["units"] * row["unit_rate_cents"] \
                != row["line_total_cents"]:
            _backup_fail("rental item line total is inconsistent")
        if bool(row["returned_at"]) != \
                bool(row["return_condition"]):
            _backup_fail(
                "rental item return state is inconsistent")
        if row["damage_cents"] and not row["damage_notes"]:
            _backup_fail("rental item damage has no notes")
        rental = by_id["rentals"][row["rental_id"]]
        expected_units = plan_units(
            row["rate_plan"],
            parse_datetime(rental["start_at"], "start_at"),
            parse_datetime(rental["end_at"], "end_at"))
        if row["returned_at"]:
            # Returned lines freeze; a later extension can only
            # have grown the plan units past them.
            if row["units"] > expected_units:
                _backup_fail(
                    "returned rental item units are impossible")
        elif row["units"] != expected_units:
            _backup_fail("rental item units do not match its "
                         "rate plan and period")

    # Jobs: totals, status vs timestamps/technician/parts.
    for row in tables["service_jobs"]:
        if sum(s["line_total_cents"]
               for s in job_services.get(row["id"], [])) \
                != row["services_cents"]:
            _backup_fail("job services total is inconsistent")
        if sum(p["line_total_cents"]
               for p in job_parts.get(row["id"], [])) \
                != row["parts_cents"]:
            _backup_fail("job parts total is inconsistent")
        taxable = row["services_cents"] + row["parts_cents"] \
            + row["rush_fee_cents"] - row["discount_cents"]
        if percent_of(taxable, row["tax_bps"]) != row["tax_cents"] \
                or taxable + row["tax_cents"] != row["total_cents"]:
            _backup_fail("job total is inconsistent")
        if row["discount_cents"] > row["services_cents"] \
                + row["parts_cents"] + row["rush_fee_cents"]:
            _backup_fail("job discount exceeds subtotal")
        if row["discount_cents"] and not row["discount_reason"]:
            _backup_fail("job discount has no reason")
        if not job_services.get(row["id"]) \
                and not job_parts.get(row["id"]):
            _backup_fail("job has no services or parts")
        if row["equipment_id"] is None \
                and not row["customer_equipment"]:
            _backup_fail(
                "job has neither fleet nor customer equipment")
        if row["promised_on"] and \
                row["promised_on"] < row["received_at"][:10]:
            _backup_fail("job promised date precedes receipt")
        status = row["status"]
        if (status in ("ready", "picked_up")) != \
                bool(row["ready_at"]):
            _backup_fail("job ready state is inconsistent")
        if (status == "picked_up") != bool(row["picked_up_at"]):
            _backup_fail("job pickup state is inconsistent")
        if (status == "cancelled") != bool(row["cancelled_at"]):
            _backup_fail("job cancelled state is inconsistent")
        if status in ("in_progress", "quality_check", "ready",
                      "picked_up") and not row["technician_id"]:
            _backup_fail("job in progress has no technician")

    # Sales: totals and status vs returns.
    for row in tables["sales"]:
        if row["status"] == "cancelled":
            _backup_fail("cancelled sale is never produced")
        items = sale_items.get(row["id"], [])
        if not items:
            _backup_fail("sale has no items")
        if sum(i["line_total_cents"] for i in items) \
                != row["subtotal_cents"]:
            _backup_fail("sale subtotal does not match its items")
        taxable = row["subtotal_cents"] - row["discount_cents"]
        if percent_of(taxable, row["tax_bps"]) != row["tax_cents"] \
                or taxable + row["tax_cents"] != row["total_cents"]:
            _backup_fail("sale total is inconsistent")
        if row["discount_cents"] > row["subtotal_cents"]:
            _backup_fail("sale discount exceeds subtotal")
        if row["discount_cents"] and not row["discount_reason"]:
            _backup_fail("sale discount has no reason")
        if row["refunded_cents"] > row["total_cents"]:
            _backup_fail("sale refunds exceed its total")
        total_qty = sum(i["quantity"] for i in items)
        returned_qty = sum(i["returned_quantity"] for i in items)
        expected = "returned" if returned_qty == total_qty else \
            "partially_returned" if returned_qty else "completed"
        if row["status"] != expected:
            _backup_fail("sale status does not match its returns")

    # Line rows tie to the catalog/product they snapshot (those
    # never change after the line is written).
    for row in tables["job_services"]:
        if row["quantity"] * row["unit_price_cents"] \
                != row["line_total_cents"]:
            _backup_fail("job_services line total is inconsistent")
        if row["service_id"] is not None:
            catalog = by_id["service_catalog"][row["service_id"]]
            if row["service_code"] != catalog["code"] \
                    or row["description"] != catalog["name"] \
                    or row["unit_price_cents"] \
                    != catalog["price_cents"] \
                    or row["estimated_minutes"] != \
                    catalog["estimated_minutes"] * row["quantity"]:
                _backup_fail(
                    "job service line does not match its catalog "
                    "entry")
    for table in ("job_parts", "sale_items"):
        for row in tables[table]:
            if row["quantity"] * row["unit_price_cents"] \
                    != row["line_total_cents"]:
                _backup_fail(f"{table} line total is inconsistent")
            if row["returned_quantity"] > row["quantity"]:
                _backup_fail(
                    f"{table} returned more than its quantity")
            product = by_id["products"][row["product_id"]]
            if row["sku"] != product["sku"] \
                    or row["description"] != product["name"] \
                    or row["unit_price_cents"] \
                    != product["price_cents"]:
                _backup_fail(
                    f"{table} line does not match its product")
            if table == "job_parts":
                job = by_id["service_jobs"][row["job_id"]]
                expected_returned = row["quantity"] \
                    if job["status"] == "cancelled" else 0
                if row["returned_quantity"] != expected_returned:
                    _backup_fail(
                        "job part returned quantity does not "
                        "match its job status")

    checked_out_counts = {}
    for row in tables["rental_items"]:
        if by_id["rentals"][row["rental_id"]]["status"] in (
                "checked_out", "returned"):
            checked_out_counts[row["equipment_id"]] = \
                checked_out_counts.get(row["equipment_id"], 0) + 1
    for row in tables["equipment"]:
        if (row["din_min_x10"] is None) != \
                (row["din_max_x10"] is None):
            _backup_fail("equipment DIN range is incomplete")
        if row["din_min_x10"] is not None and \
                row["din_min_x10"] > row["din_max_x10"]:
            _backup_fail("equipment DIN range is inverted")
        if row["rentals_since_service"] > row["rental_count"]:
            _backup_fail("equipment service counter is impossible")
        if row["rental_count"] != \
                checked_out_counts.get(row["id"], 0):
            _backup_fail(
                "equipment rental count does not match its "
                "checked-out rentals")
    for row in tables["customers"]:
        if bool(row["waiver_signed"]) != \
                bool(row["waiver_signed_on"]):
            _backup_fail("customer waiver state is inconsistent")
    seen_rental_items = set()
    for row in tables["rental_items"]:
        pair = (row["rental_id"], row["equipment_id"])
        if pair in seen_rental_items:
            _backup_fail("rental contains the same equipment twice")
        seen_rental_items.add(pair)
    live_invoices = set()
    for row in tables["invoices"]:
        if row["status"] == "issued":
            pair = (row["ref_type"], row["ref_id"])
            if pair in live_invoices:
                _backup_fail("two live invoices for one record")
            live_invoices.add(pair)

    # Cross-entity state: equipment vs open rentals/jobs, one
    # open job per fleet item, no overlapping bookings.
    open_jobs = {}
    for job in tables["service_jobs"]:
        if job["status"] in OPEN_JOB_STATUSES \
                and job["equipment_id"] is not None:
            if job["equipment_id"] in open_jobs:
                _backup_fail(
                    "two open jobs on the same equipment")
            open_jobs[job["equipment_id"]] = job
            equip = by_id["equipment"][job["equipment_id"]]
            if equip["status"] != "maintenance":
                _backup_fail(
                    "equipment with an open job is not in "
                    "maintenance")
    out_items = {}
    blocking = {}
    for item in tables["rental_items"]:
        rental = by_id["rentals"][item["rental_id"]]
        if rental["status"] == "checked_out" \
                and not item["returned_at"]:
            out_items.setdefault(item["equipment_id"],
                                 []).append(item)
        if rental["status"] in ("reserved", "checked_out") \
                and not item["returned_at"]:
            blocking.setdefault(item["equipment_id"],
                                []).append(rental)
    for equip in tables["equipment"]:
        out = out_items.get(equip["id"], [])
        if len(out) > 1:
            _backup_fail(
                "equipment is checked out on two rentals")
        if bool(out) != (equip["status"] == "rented"):
            _backup_fail(
                "equipment status does not match its checked-out "
                "rental")
    for equipment_id, rentals in blocking.items():
        intervals = sorted(
            (parse_datetime(r["start_at"], "start_at"),
             parse_datetime(r["end_at"], "end_at"))
            for r in rentals)
        latest_end = None
        for start, end in intervals:
            if latest_end is not None and start < latest_end:
                _backup_fail(
                    "overlapping rentals for one equipment")
            latest_end = max(latest_end or end, end)

    # Payment aggregates, tender nets and refund ties.  Charge
    # nets per method can only go negative for cash, and only by
    # the voided/expired gift-card share that fell through to
    # cash; every other tender net is money still held.
    totals = {}
    for row in tables["rentals"]:
        totals[("rental", row["id"])] = (
            row["total_cents"], row["deposit_required_cents"])
    for row in tables["service_jobs"]:
        totals[("job", row["id"])] = (row["total_cents"], 0)
    for row in tables["sales"]:
        items = sale_items.get(row["id"], [])
        gross_returned = sum(
            i["returned_quantity"] * i["unit_price_cents"]
            for i in items)
        if items and all(i["returned_quantity"] >= i["quantity"]
                         for i in items):
            returned_value = row["total_cents"]
        elif row["subtotal_cents"] and gross_returned:
            returned_value = (
                2 * row["total_cents"] * gross_returned
                + row["subtotal_cents"]) \
                // (2 * row["subtotal_cents"])
        else:
            returned_value = 0
        totals[("sale", row["id"])] = (
            row["total_cents"] - returned_value, 0)
    paid = {}
    method_nets = {}
    gift_nets = {}
    sale_return_refunds = {}
    for row in tables["payments"]:
        charge_total, deposit_required = totals[
            (row["ref_type"], row["ref_id"])]
        # The sale charge limit is the kept total, but a single
        # payment predates any return, so its magnitude is
        # bounded by the record's full total.
        full_total = records[row["ref_type"]][
            row["ref_id"]]["total_cents"]
        limit = full_total if row["kind"] == "charge" \
            else deposit_required
        if abs(row["amount_cents"]) > limit:
            _backup_fail(
                "payment exceeds what its record ever owed or "
                "held")
        if row["method"] == "gift_card" and \
                abs(row["amount_cents"]) > gift_by_code[
                    row["gift_card_code"]]["initial_cents"]:
            _backup_fail(
                "gift-card payment exceeds the card face value")
        key = (row["ref_type"], row["ref_id"], row["kind"])
        paid[key] = paid.get(key, 0) + row["amount_cents"]
        mkey = key + (row["method"],)
        method_nets[mkey] = method_nets.get(mkey, 0) \
            + row["amount_cents"]
        if row["method"] == "gift_card":
            gkey = (row["ref_type"], row["ref_id"],
                    row["gift_card_code"])
            gift_nets[gkey] = gift_nets.get(gkey, 0) \
                + row["amount_cents"]
        if row["ref_type"] == "sale" \
                and row["amount_cents"] < 0 \
                and row["notes"] == "sale return refund":
            sale_return_refunds[row["ref_id"]] = \
                sale_return_refunds.get(row["ref_id"], 0) \
                - row["amount_cents"]
    for (ref_type, ref_id, kind), amount in paid.items():
        charge_total, deposit_required = totals[(ref_type, ref_id)]
        limit = charge_total if kind == "charge" \
            else deposit_required
        if amount < 0 or amount > limit:
            _backup_fail(
                f"{kind} payments for {ref_type} {ref_id} exceed "
                "what was owed or held")
    for row in tables["rentals"] + tables["service_jobs"]:
        ref_type = "rental" if "contract_number" in row else "job"
        if row["status"] == "cancelled" and (
                paid.get((ref_type, row["id"], "charge"), 0) != 0
                or paid.get((ref_type, row["id"], "deposit"), 0)
                != 0):
            _backup_fail(
                f"cancelled {ref_type} still holds payments")
    for (ref_type, ref_id, kind, method), net in \
            method_nets.items():
        if kind != "charge" or net >= 0:
            continue
        if method != "cash":
            _backup_fail(
                f"{method} payments for {ref_type} {ref_id} net "
                "negative against another tender")
        fallthrough = 0
        for (g_ref, g_id, code), gift_net in gift_nets.items():
            if (g_ref, g_id) != (ref_type, ref_id) \
                    or gift_net <= 0:
                continue
            card = gift_by_code[code]
            if card["voided"] or (card["expires_on"]
                                  and card["expires_on"]
                                  < exported_on):
                fallthrough += gift_net
        if net < -fallthrough:
            _backup_fail(
                f"cash payments for {ref_type} {ref_id} net "
                "negative against gift-card money")
    for (_ref, _id, _code), gift_net in gift_nets.items():
        if gift_net < 0:
            _backup_fail(
                "gift-card payments net negative for a record")
    for row in tables["sales"]:
        if row["refunded_cents"] != \
                sale_return_refunds.get(row["id"], 0):
            _backup_fail(
                "sale refunded_cents does not match its "
                "sale-return refund payments")

    # Ledger chains: stock moves and gift ledger must reconcile,
    # and each entry must tie to the sale/job/record it cites.
    stock_by_product = {r["id"]: r["stock"]
                        for r in tables["products"]}
    balances = {}
    opening_seen = set()
    move_sums = {}
    for row in sorted(tables["stock_moves"],
                      key=lambda r: r["id"]):
        expected = balances.get(row["product_id"], 0) \
            + row["delta"]
        if row["balance_after"] != expected or expected < 0:
            _backup_fail("stock move ledger does not reconcile")
        first = row["product_id"] not in balances
        balances[row["product_id"]] = expected
        if row["delta"] == 0:
            _backup_fail("stock move delta is zero")
        reason = row["reason"]
        if reason == "opening":
            if row["ref_type"] or row["ref_id"] is not None \
                    or row["delta"] < 0 or not first \
                    or row["product_id"] in opening_seen:
                _backup_fail("opening stock move is inconsistent")
            opening_seen.add(row["product_id"])
        elif reason in ("sale", "sale_return"):
            if row["ref_type"] != "sale" \
                    or row["ref_id"] not in ids["sales"]:
                _backup_fail(
                    "stock move references a missing sale")
            if (reason == "sale") != (row["delta"] < 0):
                _backup_fail("sale stock move sign is wrong")
        elif reason in ("job_part", "job_cancel_return"):
            if row["ref_type"] != "job" \
                    or row["ref_id"] not in ids["service_jobs"]:
                _backup_fail(
                    "stock move references a missing job")
            if (reason == "job_part") != (row["delta"] < 0):
                _backup_fail("job stock move sign is wrong")
        else:
            # A manual adjustment: no reference.
            if row["ref_type"] or row["ref_id"] is not None:
                _backup_fail(
                    "stock adjustment carries a reference")
        if reason in ("sale", "sale_return", "job_part",
                      "job_cancel_return"):
            mkey = (reason, row["ref_id"], row["product_id"])
            move_sums[mkey] = move_sums.get(mkey, 0) + row["delta"]
    for product_id, stock in stock_by_product.items():
        if balances.get(product_id, 0) != stock:
            _backup_fail("product stock does not match its "
                         "stock-move ledger")
    expected_moves = {}
    for row in tables["sale_items"]:
        for reason, qty in (("sale", -row["quantity"]),
                            ("sale_return",
                             row["returned_quantity"])):
            if qty:
                mkey = (reason, row["sale_id"], row["product_id"])
                expected_moves[mkey] = \
                    expected_moves.get(mkey, 0) + qty
    for row in tables["job_parts"]:
        for reason, qty in (("job_part", -row["quantity"]),
                            ("job_cancel_return",
                             row["returned_quantity"])):
            if qty:
                mkey = (reason, row["job_id"], row["product_id"])
                expected_moves[mkey] = \
                    expected_moves.get(mkey, 0) + qty
    if move_sums != expected_moves:
        _backup_fail(
            "stock moves do not match sale/job quantities")

    gift_balances = {}
    ledger_by_card = lines_by("gift_ledger", "gift_card_id")
    ledger_nets = {}
    for card_id, card in gift_by_id.items():
        entries = sorted(ledger_by_card.get(card_id, []),
                         key=lambda r: r["id"])
        if not entries:
            _backup_fail("gift card has no ledger")
        balance = 0
        for position, row in enumerate(entries):
            expected = balance + row["delta_cents"]
            if row["balance_after"] != expected or expected < 0:
                _backup_fail(
                    "gift-card ledger does not reconcile")
            balance = expected
            reason = row["reason"]
            if reason == "issue":
                if position != 0 or row["ref_type"] \
                        or row["ref_id"] is not None \
                        or row["delta_cents"] \
                        != card["initial_cents"] \
                        or row["created_at"][:10] \
                        != card["issued_on"]:
                    _backup_fail(
                        "gift-card issue entry is inconsistent")
            elif reason == "void":
                if position != len(entries) - 1 \
                        or row["ref_type"] \
                        or row["ref_id"] is not None \
                        or row["delta_cents"] > 0 \
                        or row["balance_after"] != 0:
                    _backup_fail(
                        "gift-card void entry is inconsistent")
            elif reason in ("redeem", "refund"):
                if row["ref_type"] not in ref_tables \
                        or row["ref_id"] not in ids[
                            ref_tables[row["ref_type"]]]:
                    _backup_fail(
                        "gift-ledger entry references a missing "
                        "record")
                if (reason == "redeem") != \
                        (row["delta_cents"] < 0):
                    _backup_fail(
                        "gift-ledger entry sign is wrong")
                if card["expires_on"] and \
                        row["created_at"][:10] \
                        > card["expires_on"]:
                    _backup_fail(
                        "gift-ledger entry after the card "
                        "expired")
                lkey = (row["ref_type"], row["ref_id"],
                        card["code"])
                ledger_nets[lkey] = ledger_nets.get(lkey, 0) \
                    + row["delta_cents"]
            else:
                _backup_fail(
                    f"gift-ledger reason {reason!r} is invalid")
        gift_balances[card_id] = balance
        void_entries = [e for e in entries
                        if e["reason"] == "void"]
        if bool(card["voided"]) != bool(void_entries):
            _backup_fail(
                "gift card void state does not match its ledger")
        if balance != card["balance_cents"]:
            _backup_fail("gift-card balance does not match its "
                         "ledger")
    # Every gift-card payment must be backed by a ledger delta
    # on the same card and record, and vice versa: a payment
    # without a delta is spendable money from nowhere.
    for key in set(gift_nets) | set(ledger_nets):
        if gift_nets.get(key, 0) != -ledger_nets.get(key, 0):
            _backup_fail(
                "gift-card payments do not reconcile with the "
                "gift ledger")

def _validate_backup(data):
    if not isinstance(data, dict) or "checksum" not in data \
            or "payload" not in data:
        raise ValidationError("not a SkiDesk Pro backup file")
    payload = data["payload"]
    if not isinstance(payload, dict):
        raise ValidationError("not a SkiDesk Pro backup file")
    expected = hashlib.sha256(
        _canonical(payload).encode("utf-8")).hexdigest()
    if expected != data["checksum"]:
        raise ValidationError(
            "backup checksum mismatch -- file is corrupt or altered")
    if set(payload) != {"app", "schema_version", "exported_at",
                        "tables"}:
        raise ValidationError("backup payload has unexpected keys")
    if payload.get("app") != APP_MARKER:
        raise ValidationError("backup belongs to a different app")
    try:
        exported = parse_datetime(payload["exported_at"],
                                  "exported_at")
    except ValidationError:
        raise ValidationError(
            "backup exported_at is not a valid datetime")
    if iso(exported) != payload["exported_at"]:
        raise ValidationError(
            "backup exported_at is not a canonical UTC datetime")
    version = payload.get("schema_version")
    if version not in (1, SCHEMA_VERSION):
        raise ValidationError(
            f"unsupported backup schema version {version}")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("backup has no tables")
    if set(tables) != set(TABLE_COLUMNS):
        raise ValidationError(
            "backup tables do not match the expected set")
    for table in TABLE_COLUMNS:
        if not isinstance(tables[table], list):
            raise ValidationError(f"backup table {table} is invalid")
    if version == 1:
        # v1 invoices predate the lines snapshot; fill the default
        # so the rest of validation (and restore) sees v2 shape.
        for row in tables["invoices"]:
            if isinstance(row, dict) and "lines_json" not in row:
                row["lines_json"] = \
                    '{"lines":[],"returns_cents":0}'
    _validate_backup_rows(tables)
    _validate_backup_settings(tables, version)
    _validate_backup_consistency(
        tables, version, exported.date().isoformat())
    return payload


def restore_backup(service, data):
    """Replace all data with the backup, atomically.  Counter
    high-water marks only move forward, so invoice/contract numbers
    from before the restore are never reissued."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise ValidationError("backup is not valid JSON")
    payload = _validate_backup(data)
    tables = payload["tables"]
    try:
        with service.store.transaction() as conn:
            old_counters = {r[0]: r[1] for r in conn.execute(
                "SELECT name, value FROM counters")}
            for table in reversed(list(TABLE_COLUMNS)):
                conn.execute(f"DELETE FROM {table}")
            for table, columns in TABLE_COLUMNS.items():
                placeholders = ", ".join("?" * len(columns))
                for row in tables[table]:
                    conn.execute(
                        f"INSERT INTO {table}({', '.join(columns)}) "
                        f"VALUES({placeholders})",
                        tuple(row[c] for c in columns))
            for name, value in old_counters.items():
                conn.execute(
                    "INSERT INTO counters(name,value) VALUES(?,?) "
                    "ON CONFLICT(name) DO UPDATE SET "
                    "value=MAX(value, excluded.value)", (name, value))
            conn.execute(
                "INSERT INTO settings(key,value) "
                "VALUES('schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value", (str(SCHEMA_VERSION),))
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"backup violates database constraints: {exc}") from exc
    return {"restored": True,
            "tables": {t: len(r) for t, r in tables.items()}}
