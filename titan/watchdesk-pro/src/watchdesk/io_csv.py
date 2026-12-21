"""CSV import/export and validated JSON backup/restore.

CSV exports escape spreadsheet formula injection (a leading
``= + - @`` tab or CR is prefixed with a single quote; import strips
exactly that prefix). Backup restore validates structure, types
(floats rejected), enums, foreign keys, uniqueness and the money
invariants before touching the live database, verifies a SHA-256
checksum over the payload, refuses to wipe existing records without
explicit confirmation, and merges sequence high-water marks plus
retired identifiers so no claim/tag/invoice/gift number is ever
reissued.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re

from . import domain as d
from .errors import ConflictError, ValidationError
from .store import FOREIGN_KEYS, TABLE_COLUMNS, TABLES

BACKUP_FORMAT = "watchdesk-pro-backup"
BACKUP_VERSION = 1

CSV_FIELDS = {
    "customers": ["id", "name", "phone", "email", "address",
                  "source", "credit_limit_cents", "notes",
                  "active"],
    "services": ["id", "code", "name", "category", "unit",
                 "price_cents", "turnaround_days", "warranty_days",
                 "notes", "active"],
    "staff": ["id", "name", "role", "email", "phone",
              "hourly_rate_cents", "piece_rate_bps",
              "commission_bps", "notes", "active"],
    "watches": ["id", "customer_id", "tag_code", "kind", "brand",
                "model", "caliber", "movement_type", "serial",
                "case_material", "strap_type", "condition",
                "condition_notes", "photo_notes",
                "insurance_value_cents", "fragile", "acknowledged",
                "status", "notes"],
    "inventory": ["id", "sku", "name", "category", "unit",
                  "quantity", "reorder_level", "cost_cents",
                  "retail_price_cents", "supplier", "notes",
                  "active"],
    "expenses": ["id", "category", "amount_cents", "currency",
                 "description", "spent_on"],
    "jobs": ["id", "claim_number", "customer_id", "status",
             "rush_level", "currency", "subtotal_cents",
             "rush_cents", "discount_cents", "storage_fee_cents",
             "total_cents", "intake_on", "promised_on", "ready_on",
             "picked_up_on", "warranty_until"],
}
CSV_TABLES = {
    "customers": "customers", "services": "service_catalog",
    "staff": "staff", "watches": "watches",
    "inventory": "inventory_items", "expenses": "expenses",
    "jobs": "jobs",
}
IMPORTABLE = ("customers", "services", "staff", "watches",
              "inventory", "expenses")
_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r", "|")


def _formula_risk(text):
    # Some spreadsheets trim leading whitespace before evaluating,
    # so " =2+2" and " \t=2+2" are formula cells too.
    stripped = text.lstrip(" \t\r\n")
    return bool(stripped) and stripped[:1] in _FORMULA_LEAD


def escape_cell(value):
    text = "" if value is None else str(value)
    if _formula_risk(text):
        return "'" + text
    return text


def unescape_cell(text):
    if len(text) > 1 and text[0] == "'" \
            and _formula_risk(text[1:]):
        return text[1:]
    return text


def export_csv(service, entity):
    if entity not in CSV_FIELDS:
        raise ValidationError(
            f"entity must be one of: {', '.join(CSV_FIELDS)}",
            "CHOICE")
    rows = service.store.rows(CSV_TABLES[entity])
    if entity == "expenses":
        rows = [r for r in rows if not r["deleted_at"]]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_FIELDS[entity])
    for row in rows:
        writer.writerow([escape_cell(row.get(field, ""))
                         for field in CSV_FIELDS[entity]])
    return buffer.getvalue()


def _int_cell(row, field, default=0):
    raw = (row.get(field) or "").strip()
    if raw == "":
        return default
    if len(raw) > 18:
        raise ValidationError(f"{field} is unreasonably large",
                              "RANGE")
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{field} must be a whole number",
                              "TYPE") from None


def import_csv(service, entity, text, skip_duplicates=False):
    if entity not in IMPORTABLE:
        raise ValidationError(
            f"importable entities: {', '.join(IMPORTABLE)}",
            "CHOICE")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty", "REQUIRED")
    # Excel exports carry a UTF-8 BOM; accept it.
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV has no header row", "FORMAT")
    headers = [h.strip() for h in reader.fieldnames if h]
    if len(headers) != len(set(headers)):
        raise ValidationError("duplicate header columns",
                              "FORMAT")
    unknown = set(headers) - set(CSV_FIELDS[entity])
    if unknown:
        raise ValidationError(
            f"unknown column(s): {', '.join(sorted(unknown))}",
            "FIELD")
    imported = skipped = 0
    errors = []
    for line_number, raw in enumerate(reader, start=2):
        try:
            if raw.get(None):
                raise ValidationError(
                    "row has more fields than the header",
                    "FORMAT")
            row = {key.strip().lstrip("\ufeff"):
                   unescape_cell(value or "")
                   for key, value in raw.items() if key}
            with service.store.transaction():
                if _import_row(service, entity, row,
                               skip_duplicates):
                    imported += 1
                else:
                    skipped += 1
        except Exception as exc:  # per-line error reporting
            message = str(exc)
            if len(message) > 300:
                message = message[:300] + "..."
            errors.append({"line": line_number,
                           "error": message})
    return {"entity": entity, "imported": imported,
            "skipped": skipped, "errors": errors}


def _active_cell(row):
    raw = (row.get("active") or "").strip().lower()
    if raw in ("", "1", "true"):
        return True
    if raw in ("0", "false"):
        return False
    raise ValidationError("active must be 0 or 1", "FORMAT")


def _import_row(service, entity, row, skip_duplicates):
    if entity == "customers":
        email = (row.get("email") or "").strip().lower()
        phone = d.normalize_phone(row.get("phone") or "")
        if skip_duplicates:
            for other in service.list_customers(
                    include_inactive=True):
                if (email and other["email"] == email) or (
                        phone and d.normalize_phone(
                            other["phone"]) == phone):
                    return False
        created = service.add_customer(
            row.get("name", ""), phone=row.get("phone", ""),
            email=row.get("email", ""),
            address=row.get("address", ""),
            source=row.get("source") or "walk_in",
            credit_limit_cents=_int_cell(row,
                                         "credit_limit_cents"),
            notes=row.get("notes", ""))
        if not _active_cell(row):
            service.deactivate_customer(created["id"])
        return True
    if entity == "services":
        code = (row.get("code") or "").strip().upper()
        if skip_duplicates and service.store.one(
                "service_catalog", "code=?", (code,)):
            return False
        created = service.add_service(
            code, row.get("name", ""),
            category=row.get("category") or "other",
            unit=row.get("unit") or "watch",
            price_cents=_int_cell(row, "price_cents"),
            turnaround_days=_int_cell(row, "turnaround_days", 14),
            warranty_days=_int_cell(row, "warranty_days", None)
            if (row.get("warranty_days") or "").strip() else None,
            notes=row.get("notes", ""))
        if not _active_cell(row):
            service.deactivate_service(created["id"])
        return True
    if entity == "staff":
        if skip_duplicates:
            email = (row.get("email") or "").strip().lower()
            if email and any(
                    s["email"] == email
                    for s in service.list_staff(
                        include_inactive=True)):
                return False
        created = service.add_staff(
            row.get("name", ""), role=row.get("role") or "watchmaker",
            email=row.get("email", ""), phone=row.get("phone", ""),
            hourly_rate_cents=_int_cell(row, "hourly_rate_cents"),
            piece_rate_bps=_int_cell(row, "piece_rate_bps"),
            commission_bps=_int_cell(row, "commission_bps"),
            notes=row.get("notes", ""))
        if not _active_cell(row):
            service.deactivate_staff(created["id"])
        return True
    if entity == "watches":
        serial = (row.get("serial") or "").strip().upper()
        tag = (row.get("tag_code") or "").strip().upper()
        if skip_duplicates and (
                (serial and service.store.one(
                    "watches", "serial=?", (serial,)))
                or (tag and service.store.one(
                    "watches", "tag_code=?", (tag,)))):
            return False
        customer_id = _int_cell(row, "customer_id", None) \
            if (row.get("customer_id") or "").strip() else None
        created = service.add_watch(
            customer_id=customer_id, tag_code=tag or None,
            kind=row.get("kind") or "wristwatch",
            brand=row.get("brand", ""), model=row.get("model", ""),
            caliber=row.get("caliber", ""),
            movement_type=row.get("movement_type") or "automatic",
            serial=serial,
            case_material=row.get("case_material")
            or "stainless_steel",
            strap_type=row.get("strap_type", ""),
            condition=row.get("condition") or "good",
            condition_notes=row.get("condition_notes", ""),
            photo_notes=row.get("photo_notes", ""),
            insurance_value_cents=_int_cell(
                row, "insurance_value_cents"),
            fragile=(row.get("fragile") or "").strip()
            in ("1", "true", "True"),
            acknowledged=(row.get("acknowledged") or "").strip()
            in ("1", "true", "True"),
            notes=row.get("notes", ""))
        status = (row.get("status") or "").strip()
        if status:
            d.require_choice(status, d.ITEM_STATUSES, "status")
            if status != created["status"]:
                service.store.update(
                    "watches", created["id"], {"status": status})
        return True
    if entity == "inventory":
        sku = (row.get("sku") or "").strip().upper()
        if skip_duplicates and service.store.one(
                "inventory_items", "sku=?", (sku,)):
            return False
        created = service.add_inventory_item(
            sku, row.get("name", ""),
            category=row.get("category") or "other",
            unit=row.get("unit") or "piece",
            quantity=_int_cell(row, "quantity"),
            reorder_level=_int_cell(row, "reorder_level"),
            cost_cents=_int_cell(row, "cost_cents"),
            retail_price_cents=_int_cell(row,
                                         "retail_price_cents"),
            supplier=row.get("supplier", ""),
            notes=row.get("notes", ""))
        if not _active_cell(row):
            service.deactivate_inventory_item(created["id"])
        return True
    if entity == "expenses":
        if skip_duplicates:
            for other in service.list_expenses():
                if (other["category"] == row.get("category")
                        and other["amount_cents"] == _int_cell(
                            row, "amount_cents")
                        and other["description"]
                        == row.get("description", "")
                        and other["spent_on"]
                        == row.get("spent_on", "")):
                    return False
        service.add_expense(
            row.get("category") or "other",
            _int_cell(row, "amount_cents"),
            description=row.get("description", ""),
            spent_on=row.get("spent_on") or None,
            currency=row.get("currency") or None)
        return True
    raise ValidationError(f"cannot import {entity}", "CHOICE")


# --- backup / restore ---------------------------------------------------------

def _checksum(payload):
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def export_backup(service):
    tables = {}
    for table in TABLES:
        order = "key" if table == "settings" else (
            "name" if table == "counters" else "id")
        rows = service.store.rows(table, order=order)
        if table == "settings":
            rows = [r for r in rows
                    if not r["key"].startswith("_")]
        tables[table] = rows
    payload = {"format": BACKUP_FORMAT, "version": BACKUP_VERSION,
               "exported_at": service._stamp(), "tables": tables}
    payload["checksum"] = _checksum(
        {"format": payload["format"], "version": payload["version"],
         "tables": tables})
    return payload


def _bad(message):
    raise ValidationError(f"invalid backup: {message}", "BACKUP")


_ENUMS = {
    ("customers", "source"): d.CUSTOMER_SOURCES,
    ("staff", "role"): d.STAFF_ROLES,
    ("service_catalog", "category"): d.SERVICE_CATEGORIES,
    ("service_catalog", "unit"): d.PRICE_UNITS,
    ("watches", "kind"): d.ITEM_KINDS,
    ("watches", "movement_type"): d.MOVEMENT_TYPES,
    ("watches", "condition"): d.ITEM_CONDITIONS,
    ("watches", "case_material"): d.CASE_MATERIALS,
    ("watches", "status"): d.ITEM_STATUSES,
    ("inventory_items", "category"): d.INVENTORY_CATEGORIES,
    ("inventory_items", "unit"): d.INVENTORY_UNITS,
    ("stock_moves", "reason"): d.STOCK_REASONS,
    ("jobs", "status"): d.JOB_STATUSES,
    ("jobs", "rush_level"): d.RUSH_LEVELS,
    ("job_items", "status"): d.ITEM_STATUSES,
    ("job_lines", "category"): d.SERVICE_CATEGORIES,
    ("assignments", "stage"): d.ASSIGNMENT_STAGES,
    ("assignments", "status"): d.ASSIGNMENT_STATUSES,
    ("qc_records", "result"): d.QC_RESULTS,
    ("qc_records", "water_test"): d.WATER_TEST_RESULTS,
    ("warnings", "method"): d.WARNING_METHODS,
    ("payments", "kind"): d.PAYMENT_KINDS,
    ("payments", "method"): d.PAYMENT_METHODS,
    ("refunds", "method"): d.REFUND_METHODS,
    ("payouts", "kind"): d.PAYOUT_KINDS,
    ("payouts", "method"): d.PAYOUT_METHODS,
    ("invoices", "kind"): d.INVOICE_KINDS,
    ("invoices", "status"): d.INVOICE_STATUSES,
    ("retail_sales", "status"): d.RETAIL_SALE_STATUSES,
    ("gift_cards", "status"): d.GIFT_CARD_STATUSES,
    ("gift_card_ledger", "kind"): d.GIFT_LEDGER_KINDS,
    ("claims", "kind"): d.CLAIM_KINDS,
    ("claims", "status"): d.CLAIM_STATUSES,
    ("expenses", "category"): d.EXPENSE_CATEGORIES,
}
_NONNEGATIVE = {
    "credit_limit_cents", "account_balance_cents",
    "hourly_rate_cents", "price_cents", "insurance_value_cents",
    "quantity", "reorder_level", "cost_cents",
    "retail_price_cents", "subtotal_cents", "rush_cents",
    "discount_cents", "discount_fixed_cents", "storage_fee_cents",
    "total_cents", "deposit_due_cents", "line_total_cents",
    "unit_cents", "amount_cents", "net_cents", "vat_cents",
    "initial_cents", "balance_cents", "claimed_cents",
    "approved_cents", "paid_cents", "returned_quantity",
    "refunded_cents", "piece_base_cents", "minutes",
}
_BOOL_FIELDS = {"active", "fragile", "high_value",
                "acknowledged", "qc_passed", "is_warranty_rework"}
_BPS_FIELDS = {"discount_bps", "vat_bps", "piece_rate_bps"}
_REQUIRED_DATES = {
    "jobs": ("intake_on", "promised_on"),
    "payments": ("paid_on",),
    "refunds": ("refunded_on",),
    "invoices": ("issued_on", "due_on"),
    "retail_sales": ("sold_on",),
    "gift_cards": ("issued_on",),
    "claims": ("opened_on",),
    "expenses": ("spent_on",),
    "warnings": ("warned_on",),
}
_TIMESTAMP_FIELDS = {"created_at", "starts_at", "ends_at",
                     "started_at", "finished_at", "deleted_at"}
_DATE_FIELDS = {
    "intake_on", "promised_on", "assessed_on",
    "estimate_approved_on", "ready_on", "picked_up_on",
    "cancelled_on", "disposed_on", "storage_assessed_through",
    "warranty_until", "warned_on", "paid_on", "refunded_on",
    "issued_on", "due_on", "sold_on", "expires_on", "opened_on",
    "resolved_on", "spent_on",
}


def validate_backup(payload):
    """Semantic validation; returns cleaned tables or raises."""
    if not isinstance(payload, dict):
        _bad("top level must be an object")
    if payload.get("format") != BACKUP_FORMAT:
        _bad("unknown format")
    if payload.get("version") != BACKUP_VERSION:
        _bad("unsupported version")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        _bad("tables missing")
    if set(tables) != set(TABLES):
        _bad("table set does not match this version")
    expected_checksum = _checksum(
        {"format": BACKUP_FORMAT, "version": BACKUP_VERSION,
         "tables": tables})
    if payload.get("checksum") != expected_checksum:
        _bad("checksum mismatch (file was tampered with or "
             "corrupted)")
    cleaned = {}
    ids = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            _bad(f"{table} must be a list")
        columns = TABLE_COLUMNS[table]
        expected_keys = {name for name, _ in columns}
        if table not in ("settings", "counters"):
            expected_keys.add("id")
        seen_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                _bad(f"{table} row must be an object")
            if set(row) != expected_keys:
                _bad(f"{table} row has wrong fields")
            for name, kind in columns:
                value = row[name]
                if kind.endswith("?") and value is None:
                    continue
                if kind.startswith("int"):
                    if isinstance(value, bool) \
                            or not isinstance(value, int):
                        _bad(f"{table}.{name} must be an integer")
                    if abs(value) > 10 ** 15:
                        _bad(f"{table}.{name} is unreasonably large")
                    # Invoice adjustment lines (discount exceeding
                    # rush+storage) are legitimately negative; every
                    # other money field is non-negative. Invoice
                    # lines are recomputed below.
                    if name in _NONNEGATIVE and value < 0 and not (
                            table == "invoice_lines" and name in
                            ("unit_cents", "line_total_cents")):
                        _bad(f"{table}.{name} cannot be negative")
                    if name in _BOOL_FIELDS and value not in (0, 1):
                        _bad(f"{table}.{name} must be 0 or 1")
                    if name in _BPS_FIELDS \
                            and not 0 <= value <= 10000:
                        _bad(f"{table}.{name} is out of range")
                    if name == "commission_bps" \
                            and not -1 <= value <= 10000:
                        _bad(f"{table}.{name} is out of range")
                    if name == "deposit_percent" \
                            and not 0 <= value <= 100:
                        _bad(f"{table}.{name} is out of range")
                else:
                    if not isinstance(value, str):
                        _bad(f"{table}.{name} must be text")
                    if len(value) > 5000:
                        _bad(f"{table}.{name} is too long")
                    if name in _DATE_FIELDS and value:
                        try:
                            d.parse_date(value, name)
                        except ValidationError:
                            _bad(f"{table}.{name} is not a date")
                    if name in _REQUIRED_DATES.get(table, ()) \
                            and not value:
                        _bad(f"{table}.{name} is required")
                    if name == "currency" \
                            and value not in d.CURRENCIES:
                        _bad(f"{table}.currency is not a known "
                             "currency code")
                    if name in _TIMESTAMP_FIELDS and value:
                        try:
                            d.parse_timestamp(value, name)
                        except ValidationError:
                            _bad(f"{table}.{name} is not a "
                                 "timestamp")
                    choices = _ENUMS.get((table, name))
                    if choices and value not in choices:
                        _bad(f"{table}.{name} has unknown value")
            if table not in ("settings", "counters"):
                if isinstance(row["id"], bool) \
                        or not isinstance(row["id"], int) \
                        or row["id"] < 1:
                    _bad(f"{table}.id must be a positive integer")
                if row["id"] in seen_ids:
                    _bad(f"{table} has duplicate id {row['id']}")
                seen_ids.add(row["id"])
        ids[table] = seen_ids
        cleaned[table] = [dict(row) for row in rows]
    setting_keys = [r["key"] for r in cleaned["settings"]]
    if len(setting_keys) != len(set(setting_keys)):
        _bad("settings have duplicate keys")
    counter_names = [r["name"] for r in cleaned["counters"]]
    if len(counter_names) != len(set(counter_names)):
        _bad("counters have duplicate names")
    for counter in cleaned["counters"]:
        if counter["name"] not in ("claim", "tag", "invoice",
                                   "gift"):
            _bad("unknown counter name")
        if not 0 <= counter["value"] <= 999999999:
            _bad("counter value out of range")
    retired = [(r["kind"], r["value"])
               for r in cleaned["retired_identifiers"]]
    if len(retired) != len(set(retired)):
        _bad("retired identifiers have duplicates")
    for kind, value in retired:
        if kind not in ("claim", "tag", "invoice", "gift_card") \
                or not value or len(value) > 40:
            _bad("retired identifier is invalid")
    # Identifier numeric suffixes must stay in a sane range so
    # counter raising on restore cannot overflow.
    for table, column in (("jobs", "claim_number"),
                          ("watches", "tag_code"),
                          ("job_items", "tag_code"),
                          ("invoices", "number"),
                          ("gift_cards", "code")):
        for row in cleaned[table]:
            match = re.search(r"-(\d+)$", row[column] or "")
            if match and len(match.group(1)) > 12:
                _bad(f"{table}.{column} number is too large")
    for _kind, value in retired:
        match = re.search(r"-(\d+)$", value)
        if match and len(match.group(1)) > 12:
            _bad("retired identifier number is too large")
    # Settings complete and valid (normalized, not restored raw).
    settings = {r["key"]: r["value"] for r in cleaned["settings"]}
    if set(settings) != set(d.DEFAULT_SETTINGS):
        _bad("settings are incomplete or contain unknown keys")
    try:
        normalized = d.validate_settings(
            {k: v for k, v in settings.items()
             if k not in d.INTERNAL_SETTING_KEYS},
            dict(d.DEFAULT_SETTINGS))
    except ValidationError as exc:
        _bad(f"settings invalid: {exc}")
    if settings["demo_seeded"] not in ("0", "1"):
        _bad("demo_seeded must be 0 or 1")
    cleaned["settings"] = [
        {"key": key, "value": normalized.get(key, settings[key])}
        for key in sorted(settings)]
    # Foreign keys.
    for (table, column), target in FOREIGN_KEYS.items():
        for row in cleaned[table]:
            value = row[column]
            if value is not None and value not in ids[target]:
                _bad(f"{table}.{column} references a missing "
                     f"{target} row")
    # Uniqueness of natural keys.
    for table, column in (
            ("service_catalog", "code"), ("watches", "tag_code"),
            ("inventory_items", "sku"), ("jobs", "claim_number"),
            ("invoices", "number"),
            ("gift_cards", "code")):
        values = [r[column] for r in cleaned[table]]
        if len(values) != len(set(values)):
            _bad(f"{table}.{column} has duplicates")
    for watch in cleaned["watches"]:
        watch["serial"] = watch["serial"].upper()
        if not watch["tag_code"]:
            _bad("watch tag_code is required")
        needs_ack = watch["fragile"] or watch["high_value"] \
            or watch["condition"] in d.ACK_CONDITIONS
        if needs_ack and not watch["acknowledged"]:
            _bad("fragile/damaged/high-value watch has no "
                 "recorded acknowledgment")
    serials = [r["serial"] for r in cleaned["watches"]
               if r["serial"]]
    if len(serials) != len(set(serials)):
        _bad("watch serials have duplicates")
    for table in ("payments", "refunds", "gift_card_ledger"):
        keys = [r["idempotency_key"] for r in cleaned[table]
                if r["idempotency_key"]]
        if len(keys) != len(set(keys)):
            _bad(f"{table} idempotency keys have duplicates")
    # Active customer contacts unique.
    emails, phones = set(), set()
    for customer in cleaned["customers"]:
        if not customer["active"]:
            continue
        if customer["email"]:
            if customer["email"] in emails:
                _bad("duplicate active customer email")
            emails.add(customer["email"])
        phone = d.normalize_phone(customer["phone"])
        if phone:
            if phone in phones:
                _bad("duplicate active customer phone")
            phones.add(phone)
    _validate_money_invariants(cleaned, normalized)
    _validate_semantics(cleaned, normalized)
    return cleaned


def _validate_money_invariants(tables, settings):
    jobs = {j["id"]: j for j in tables["jobs"]}
    lines_by_job = {}
    for line in tables["job_lines"]:
        if line["line_total_cents"] != line["quantity"] \
                * line["unit_cents"]:
            _bad("job line total does not recompute")
        if line["quantity"] < 1:
            _bad("job line quantity must be positive")
        lines_by_job.setdefault(line["job_id"], []).append(line)
    max_discount = int(settings["max_discount_bps"])
    for job in tables["jobs"]:
        subtotal = sum(line["line_total_cents"] for line in
                       lines_by_job.get(job["id"], []))
        if subtotal != job["subtotal_cents"]:
            _bad("job subtotal does not recompute from lines")
        rush = d.percent_of(
            subtotal, d.RUSH_SURCHARGE_BPS[job["rush_level"]])
        if rush != job["rush_cents"]:
            _bad("job rush surcharge does not recompute")
        discount = d.percent_of(subtotal + rush,
                                job["discount_bps"]) \
            + job["discount_fixed_cents"]
        if discount != job["discount_cents"]:
            _bad("job discount does not recompute")
        if discount * 10000 > (subtotal + rush) * max_discount \
                + 5000:
            _bad("job discount exceeds the cap")
        if job["total_cents"] != subtotal + rush - discount \
                + job["storage_fee_cents"]:
            _bad("job total does not recompute")
        if not 0 <= job["deposit_percent"] <= 100:
            _bad("deposit percent out of range")
        deposit_due = (job["total_cents"]
                       * job["deposit_percent"] + 99) // 100 \
            if job["deposit_percent"] else 0
        if deposit_due != job["deposit_due_cents"]:
            _bad("deposit due does not recompute")
        if job["status"] in ("in_progress", "quality_check",
                             "ready", "unclaimed", "picked_up") \
                and not job["estimate_approved_on"]:
            _bad("bench-stage job has no estimate approval")
        if job["status"] in ("ready", "unclaimed", "picked_up",
                             "disposed") and not job["ready_on"]:
            _bad("ready-stage job has no ready date")
        if job["status"] == "picked_up" \
                and not job["picked_up_on"]:
            _bad("picked-up job has no pickup date")
    paid_by_job, refunded_by_job = {}, {}
    for payment in tables["payments"]:
        if payment["amount_cents"] <= 0:
            _bad("payment amount must be positive")
        if payment["job_id"] is not None:
            job = jobs[payment["job_id"]]
            if payment["customer_id"] != job["customer_id"]:
                _bad("payment customer does not match its job")
            if payment["currency"] != job["currency"]:
                _bad("payment currency does not match its job")
            if payment["kind"] == "account_settlement":
                _bad("account settlement cannot attach to a job")
            paid_by_job[job["id"]] = paid_by_job.get(job["id"], 0) \
                + payment["amount_cents"]
    for refund in tables["refunds"]:
        if refund["amount_cents"] <= 0:
            _bad("refund amount must be positive")
        if refund["job_id"] is not None:
            job = jobs[refund["job_id"]]
            if refund["customer_id"] != job["customer_id"] \
                    or refund["currency"] != job["currency"]:
                _bad("refund linkage does not match its job")
            refunded_by_job[job["id"]] = refunded_by_job.get(
                job["id"], 0) + refund["amount_cents"]
    for job in tables["jobs"]:
        net = paid_by_job.get(job["id"], 0) \
            - refunded_by_job.get(job["id"], 0)
        if net > job["total_cents"]:
            _bad("job is overpaid")
        if net < 0:
            _bad("job refunds exceed payments")
    # Account balances recompute from charges/settlements/refunds.
    for customer in tables["customers"]:
        charges = sum(p["amount_cents"] for p in tables["payments"]
                      if p["customer_id"] == customer["id"]
                      and p["method"] == "account")
        settlements = sum(
            p["amount_cents"] for p in tables["payments"]
            if p["customer_id"] == customer["id"]
            and p["kind"] == "account_settlement")
        account_refunds = sum(
            r["amount_cents"] for r in tables["refunds"]
            if r["customer_id"] == customer["id"]
            and r["method"] == "account")
        if charges - settlements - account_refunds != \
                customer["account_balance_cents"]:
            _bad("customer account balance does not recompute")
        if customer["account_balance_cents"] > \
                customer["credit_limit_cents"]:
            _bad("account balance exceeds the credit limit")
    # Gift ledger running balances.
    for card in tables["gift_cards"]:
        balance = 0
        for entry in sorted(
                (e for e in tables["gift_card_ledger"]
                 if e["gift_card_id"] == card["id"]),
                key=lambda e: e["id"]):
            balance += entry["delta_cents"]
            if balance < 0 or entry["balance_after"] != balance:
                _bad("gift card ledger does not recompute")
        if balance != card["balance_cents"]:
            _bad("gift card balance does not equal ledger sum")
    # Stock running balances.
    for item in tables["inventory_items"]:
        balance = 0
        for move in sorted(
                (m for m in tables["stock_moves"]
                 if m["item_id"] == item["id"]),
                key=lambda m: m["id"]):
            balance += move["delta"]
            if balance < 0 or move["balance_after"] != balance:
                _bad("stock moves do not recompute")
        if balance != item["quantity"]:
            _bad("inventory quantity does not equal stock moves")
    # Invoices: line sums and VAT splits.
    for invoice in tables["invoices"]:
        line_sum = sum(
            line["line_total_cents"]
            for line in tables["invoice_lines"]
            if line["invoice_id"] == invoice["id"])
        if line_sum != invoice["total_cents"]:
            _bad("invoice lines do not sum to its total")
        net, vat = d.vat_split(invoice["total_cents"],
                               invoice["vat_bps"])
        if (net, vat) != (invoice["net_cents"],
                          invoice["vat_cents"]):
            _bad("invoice VAT split does not recompute")
    # Retail sales recompute.
    for sale in tables["retail_sales"]:
        lines = [line for line in tables["retail_sale_lines"]
                 if line["sale_id"] == sale["id"]]
        if sum(line["line_total_cents"] for line in lines) != \
                sale["subtotal_cents"]:
            _bad("retail subtotal does not recompute")
        if sale["discount_cents"] != d.percent_of(
                sale["subtotal_cents"], sale["discount_bps"]):
            _bad("retail discount does not recompute")
        if sale["total_cents"] != sale["subtotal_cents"] \
                - sale["discount_cents"]:
            _bad("retail total does not recompute")
        for line in lines:
            if line["returned_quantity"] > line["quantity"]:
                _bad("returned more than sold")
            if line["refunded_cents"] > line["line_total_cents"]:
                _bad("retail line refund exceeds its total")
    # Claims within the aggregate cap.
    cap_multiple = int(settings["claim_cap_multiple"])
    watches = {w["id"]: w for w in tables["watches"]}
    for job in tables["jobs"]:
        insurance = 0
        for item in tables["job_items"]:
            if item["job_id"] == job["id"]:
                insurance = max(
                    insurance,
                    watches[item["watch_id"]]
                    ["insurance_value_cents"])
        cap = max(cap_multiple * max(
            0, job["total_cents"] - job["storage_fee_cents"]),
            insurance)
        reserved = 0
        for claim in tables["claims"]:
            if claim["job_id"] != job["id"]:
                continue
            if claim["paid_cents"] > claim["approved_cents"]:
                _bad("claim paid more than approved")
            if claim["status"] in ("open", "investigating"):
                reserved += claim["claimed_cents"]
            elif claim["status"] in ("approved", "paid"):
                reserved += max(claim["approved_cents"],
                                claim["paid_cents"])
        if reserved > cap:
            _bad("claims exceed the aggregate liability cap")


def _validate_semantics(tables, settings):
    """Linkage / route / status-consistency checks (M9).

    The checksum is unkeyed, so semantic validation is the defence
    against a hand-edited backup: every money row must link to the
    job/sale/customer/currency it claims, refunds must fit the
    tender route that paid, and statuses must agree with amounts.
    """
    shop_currency = settings["currency"]
    jobs = {j["id"]: j for j in tables["jobs"]}
    sales = {s["id"]: s for s in tables["retail_sales"]}
    cards = {c["id"]: c for c in tables["gift_cards"]}
    claims = {c["id"]: c for c in tables["claims"]}
    items = {i["id"]: i for i in tables["job_items"]}

    # Customers / catalog / staff ranges.
    for customer in tables["customers"]:
        if not customer["name"].strip():
            _bad("customer name is required")
        if not customer["phone"] and not customer["email"]:
            _bad("customer needs a phone or an email")
        if customer["email"]:
            try:
                d.validate_email(customer["email"])
            except ValidationError:
                _bad("customer email is invalid")
    for service in tables["service_catalog"]:
        if not 0 <= service["turnaround_days"] <= 365 \
                or not 0 <= service["warranty_days"] <= 3650:
            _bad("service turnaround/warranty out of range")
    for person in tables["staff"]:
        if not 0 <= person["commission_bps"] <= 10000:
            _bad("staff commission out of range")

    # Jobs: items/lines present, dates ordered, status consistent.
    for job in tables["jobs"]:
        job_items = [i for i in tables["job_items"]
                     if i["job_id"] == job["id"]]
        job_lines = [line for line in tables["job_lines"]
                     if line["job_id"] == job["id"]]
        if not job_items or not job_lines:
            _bad("job has no items or no lines")
        for line in job_lines:
            if items[line["item_id"]]["job_id"] != job["id"]:
                _bad("job line item belongs to another job")
            if not 0 <= line["warranty_days"] <= 3650:
                _bad("line warranty out of range")
        if job["promised_on"] < job["intake_on"]:
            _bad("promised date precedes intake")
        for field in ("assessed_on", "estimate_approved_on",
                      "ready_on", "picked_up_on", "cancelled_on",
                      "disposed_on", "storage_assessed_through"):
            if job[field] and job[field] < job["intake_on"]:
                _bad(f"job {field} precedes intake")
        if job["estimate_approved_on"] and \
                not job["estimate_approved_by"].strip():
            _bad("estimate approval has no approver")
        if job["picked_up_on"] and job["ready_on"] and \
                job["picked_up_on"] < job["ready_on"]:
            _bad("pickup precedes ready date")
        if job["warranty_until"] and job["picked_up_on"] and \
                job["warranty_until"] < job["picked_up_on"]:
            _bad("warranty ends before pickup")
        if not 0 <= job["warranty_days"] <= 3650 \
                or job["rework_count"] < 0:
            _bad("job warranty/rework out of range")
        if job["ready_on"] and job["status"] not in (
                "ready", "unclaimed", "picked_up", "disposed"):
            _bad("job has a ready date before the ready stage")
        if job["picked_up_on"] and job["status"] != "picked_up":
            _bad("job has a pickup date but is not picked up")
        if job["cancelled_on"] and job["status"] != "cancelled":
            _bad("job has a cancel date but is not cancelled")
        if job["disposed_on"] and job["status"] != "disposed":
            _bad("job has a disposal date but is not disposed")
        if job["status"] == "cancelled" \
                and not job["cancelled_on"]:
            _bad("cancelled job has no cancel date")
        if job["status"] == "disposed" and not job["disposed_on"]:
            _bad("disposed job has no disposal date")
        if job["storage_fee_cents"] and not job["ready_on"]:
            _bad("storage fee on a job that was never ready")
        if job["is_warranty_rework"]:
            original = jobs.get(job["warranty_of_job_id"] or -1)
            if original is None or original["id"] == job["id"] \
                    or original["customer_id"] \
                    != job["customer_id"]:
                _bad("warranty rework linkage is invalid")
            if job["warranty_until"] and original["warranty_until"] \
                    and job["warranty_until"] \
                    > original["warranty_until"]:
                _bad("rework warranty extends past the original")
        elif job["warranty_of_job_id"] is not None:
            _bad("non-rework job references an original job")
        if job["status"] == "picked_up" and any(
                i["status"] not in ("picked_up", "lost",
                                    "damaged", "disposed")
                for i in job_items):
            _bad("picked-up job has items still in the shop")
        if job["status"] == "cancelled" and any(
                i["status"] not in ("returned", "lost", "damaged")
                for i in job_items):
            _bad("cancelled job has items not returned")

    # Payments: kind linkage and tender rules.
    for payment in tables["payments"]:
        kind, method = payment["kind"], payment["method"]
        if kind in ("deposit", "payment"):
            if payment["job_id"] is None \
                    or payment["retail_sale_id"] is not None:
                _bad("job payment linkage is invalid")
        elif kind == "retail":
            sale = sales.get(payment["retail_sale_id"] or -1)
            if sale is None or payment["job_id"] is not None:
                _bad("retail payment linkage is invalid")
            if payment["customer_id"] != sale["customer_id"] \
                    or payment["currency"] != sale["currency"]:
                _bad("retail payment does not match its sale")
        elif kind == "gift_card_sale":
            card = cards.get(payment["gift_card_id"] or -1)
            if card is None or payment["job_id"] is not None \
                    or payment["retail_sale_id"] is not None:
                _bad("gift-card sale payment linkage is invalid")
            if method in ("gift_card", "account"):
                _bad("gift card cannot be bought by gift/account")
            if payment["amount_cents"] != card["initial_cents"] \
                    or payment["currency"] != card["currency"] \
                    or payment["customer_id"] \
                    != card["customer_id"]:
                _bad("gift-card sale does not match its card")
        elif kind == "account_settlement":
            if payment["job_id"] is not None \
                    or payment["retail_sale_id"] is not None \
                    or payment["gift_card_id"] is not None \
                    or payment["customer_id"] is None:
                _bad("account settlement linkage is invalid")
            if method in ("gift_card", "account"):
                _bad("account cannot settle by gift/account")
            if payment["currency"] != shop_currency:
                _bad("account settlement is not in shop currency")
        if method == "account":
            if payment["currency"] != shop_currency:
                _bad("account charge is not in shop currency")
            if payment["customer_id"] is None:
                _bad("account charge has no customer")
        if method == "gift_card":
            card = cards.get(payment["gift_card_id"] or -1)
            if card is None:
                _bad("gift-card payment has no card")
            if card["currency"] != payment["currency"]:
                _bad("gift-card payment currency mismatch")
        elif kind != "gift_card_sale" \
                and payment["gift_card_id"] is not None:
            _bad("non-gift payment references a gift card")

    # Refunds: linkage, then route caps per job/sale.
    for refund in tables["refunds"]:
        if bool(refund["job_id"]) == bool(
                refund["retail_sale_id"]):
            _bad("refund must link to exactly one job or sale")
        if refund["retail_sale_id"] is not None:
            sale = sales[refund["retail_sale_id"]]
            if refund["customer_id"] != sale["customer_id"] \
                    or refund["currency"] != sale["currency"]:
                _bad("refund linkage does not match its sale")
        if refund["method"] == "gift_card":
            card = cards.get(refund["gift_card_id"] or -1)
            if card is None:
                _bad("gift-card refund has no card")
            if card["currency"] != refund["currency"]:
                _bad("gift-card refund currency mismatch")
            if card["customer_id"] not in (
                    None, refund["customer_id"]):
                _bad("gift-card refund onto another customer")
        elif refund["gift_card_id"] is not None:
            _bad("non-gift refund references a gift card")
    # Settled shares, allocated exactly as the service does.
    customers = {c["id"] for c in tables["customers"]}
    settled_by_key = {}
    for customer_id in customers:
        charges = []
        for payment in tables["payments"]:
            if payment["customer_id"] == customer_id \
                    and payment["method"] == "account":
                if payment["job_id"] is not None:
                    key = ("job", payment["job_id"])
                elif payment["retail_sale_id"] is not None:
                    key = ("sale", payment["retail_sale_id"])
                else:
                    key = ("payment", payment["id"])
                charges.append((key, payment["amount_cents"]))
        settlements = [(p["method"], p["amount_cents"])
                       for p in tables["payments"]
                       if p["customer_id"] == customer_id
                       and p["kind"] == "account_settlement"]
        account_refunds = {}
        for refund in tables["refunds"]:
            if refund["customer_id"] == customer_id \
                    and refund["method"] == "account":
                if refund["job_id"] is not None:
                    key = ("job", refund["job_id"])
                elif refund["retail_sale_id"] is not None:
                    key = ("sale", refund["retail_sale_id"])
                else:
                    continue
                account_refunds[key] = account_refunds.get(
                    key, 0) + refund["amount_cents"]
        settled_by_key.update(d.allocate_account_settlements(
            charges, settlements, account_refunds))

    def check_route(key, payments, refunds):
        gross = {}
        for payment in payments:
            gross[payment["method"]] = gross.get(
                payment["method"], 0) + payment["amount_cents"]
        settled = settled_by_key.get(key, {})
        settled_total = sum(settled.values())
        if settled_total:
            gross["account"] = gross.get("account", 0) \
                - settled_total
            for tender, amount in settled.items():
                gross[tender] = gross.get(tender, 0) + amount
        refunded = {}
        for refund in refunds:
            refunded[refund["method"]] = refunded.get(
                refund["method"], 0) + refund["amount_cents"]
        for tender, amount in refunded.items():
            if amount > gross.get(tender, 0):
                _bad("refunds exceed the tender route that paid")

    for job in tables["jobs"]:
        check_route(
            ("job", job["id"]),
            [p for p in tables["payments"]
             if p["job_id"] == job["id"]],
            [r for r in tables["refunds"]
             if r["job_id"] == job["id"]])
    for sale in tables["retail_sales"]:
        check_route(
            ("sale", sale["id"]),
            [p for p in tables["payments"]
             if p["retail_sale_id"] == sale["id"]],
            [r for r in tables["refunds"]
             if r["retail_sale_id"] == sale["id"]])

    # Invoices: linkage, kinds, caps, line recomputation.
    invoiced_job, invoiced_sale = {}, {}
    standard_job, retail_sale = {}, {}
    for invoice in tables["invoices"]:
        if bool(invoice["job_id"]) == bool(
                invoice["retail_sale_id"]):
            _bad("invoice must link to exactly one job or sale")
        if invoice["total_cents"] <= 0:
            _bad("invoice total must be positive")
        if invoice["due_on"] < invoice["issued_on"]:
            _bad("invoice due date precedes issue date")
        lines = [line for line in tables["invoice_lines"]
                 if line["invoice_id"] == invoice["id"]]
        if not lines:
            _bad("invoice has no lines")
        for line in lines:
            if line["quantity"] < 1:
                _bad("invoice line quantity must be positive")
            if line["line_total_cents"] != line["quantity"] \
                    * line["unit_cents"]:
                _bad("invoice line total does not recompute")
        if invoice["status"] == "void":
            continue
        if invoice["job_id"] is not None:
            job = jobs[invoice["job_id"]]
            if invoice["kind"] not in ("standard",
                                       "supplementary"):
                _bad("job invoice kind is invalid")
            if invoice["customer_id"] != job["customer_id"] \
                    or invoice["currency"] != job["currency"]:
                _bad("invoice does not match its job")
            invoiced_job[job["id"]] = invoiced_job.get(
                job["id"], 0) + invoice["total_cents"]
            if invoice["kind"] == "standard":
                standard_job[job["id"]] = standard_job.get(
                    job["id"], 0) + 1
        else:
            sale = sales[invoice["retail_sale_id"]]
            if invoice["kind"] not in ("retail", "supplementary"):
                _bad("retail invoice kind is invalid")
            if invoice["customer_id"] != sale["customer_id"] \
                    or invoice["currency"] != sale["currency"]:
                _bad("invoice does not match its sale")
            invoiced_sale[sale["id"]] = invoiced_sale.get(
                sale["id"], 0) + invoice["total_cents"]
            if invoice["kind"] == "retail":
                retail_sale[sale["id"]] = retail_sale.get(
                    sale["id"], 0) + 1
    for job_id, total in invoiced_job.items():
        if total > jobs[job_id]["total_cents"]:
            _bad("invoiced total exceeds the job total")
    for sale_id, total in invoiced_sale.items():
        refunded = sum(
            line["refunded_cents"]
            for line in tables["retail_sale_lines"]
            if line["sale_id"] == sale_id)
        if total > sales[sale_id]["total_cents"] - refunded:
            _bad("invoiced total exceeds the sale net total")
    if any(count > 1 for count in standard_job.values()) \
            or any(count > 1 for count in retail_sale.values()):
        _bad("duplicate standard/retail invoice")

    # Retail sales: line recomputation, status, money tie-out.
    for sale in tables["retail_sales"]:
        lines = [line for line in tables["retail_sale_lines"]
                 if line["sale_id"] == sale["id"]]
        if not lines:
            _bad("retail sale has no lines")
        for line in lines:
            if line["quantity"] < 1:
                _bad("retail line quantity must be positive")
            if line["line_total_cents"] != line["quantity"] \
                    * line["unit_cents"]:
                _bad("retail line total does not recompute")
        if all(line["returned_quantity"] >= line["quantity"]
               for line in lines):
            expected = "returned"
        elif any(line["returned_quantity"] for line in lines):
            expected = "partially_returned"
        else:
            expected = "completed"
        if sale["status"] != expected:
            _bad("retail sale status does not match returns")
        paid = sum(p["amount_cents"] for p in tables["payments"]
                   if p["retail_sale_id"] == sale["id"])
        if paid != sale["total_cents"]:
            _bad("retail payments do not equal the sale total")
        refunded_rows = sum(
            r["amount_cents"] for r in tables["refunds"]
            if r["retail_sale_id"] == sale["id"])
        refunded_lines = sum(line["refunded_cents"]
                             for line in lines)
        if refunded_rows != refunded_lines:
            _bad("retail refunds do not match returned lines")
        if refunded_lines > sale["total_cents"]:
            _bad("retail refunds exceed the sale total")

    # Gift cards: status/balance, issue ledger, sale payment.
    for card in tables["gift_cards"]:
        if card["status"] == "cancelled" \
                and card["balance_cents"] != 0:
            _bad("cancelled gift card holds a balance")
        if card["status"] == "exhausted" \
                and card["balance_cents"] != 0:
            _bad("exhausted gift card holds a balance")
        if card["status"] == "active" \
                and card["balance_cents"] <= 0:
            _bad("active gift card has no balance")
        if card["expires_on"] and card["expires_on"] \
                < card["issued_on"]:
            _bad("gift card expires before it was issued")
        entries = [e for e in tables["gift_card_ledger"]
                   if e["gift_card_id"] == card["id"]]
        issues = [e for e in entries if e["kind"] == "issue"]
        if len(issues) != 1 or issues[0]["delta_cents"] \
                != card["initial_cents"]:
            _bad("gift card initial amount does not match its "
                 "issue ledger entry")
        for entry in entries:
            delta = entry["delta_cents"]
            if entry["kind"] in ("issue", "refund") and delta <= 0:
                _bad("gift ledger credit must be positive")
            if entry["kind"] == "redeem" and delta >= 0:
                _bad("gift ledger redemption must be negative")
            if entry["kind"] == "cancel" and delta > 0:
                _bad("gift ledger cancel cannot credit")
            if entry["kind"] == "expire" and delta != 0:
                _bad("gift ledger expiry cannot move money")
            if entry["kind"] == "adjust" and delta == 0:
                _bad("gift ledger adjustment cannot be zero")
        sale_payments = [p for p in tables["payments"]
                         if p["kind"] == "gift_card_sale"
                         and p["gift_card_id"] == card["id"]]
        if len(sale_payments) != 1:
            _bad("gift card must have exactly one sale payment")

    # Claims and payouts.
    for claim in tables["claims"]:
        job = jobs[claim["job_id"]]
        if claim["approved_cents"] > claim["claimed_cents"]:
            _bad("claim approved more than claimed")
        if claim["customer_id"] != job["customer_id"] \
                or claim["currency"] != job["currency"]:
            _bad("claim does not match its job")
        if claim["item_id"] is not None and items[
                claim["item_id"]]["job_id"] != claim["job_id"]:
            _bad("claim item belongs to another job")
        if claim["resolved_on"] and claim["resolved_on"] \
                < claim["opened_on"]:
            _bad("claim resolved before it opened")
        status = claim["status"]
        if status in ("open", "investigating") and (
                claim["approved_cents"] or claim["paid_cents"]):
            _bad("open claim already has approved/paid amounts")
        if status == "rejected" and claim["paid_cents"]:
            _bad("rejected claim was paid")
        if status == "paid" and not (
                claim["paid_cents"] == claim["approved_cents"] > 0):
            _bad("paid claim amounts do not agree")
        paid_out = sum(p["amount_cents"] for p in tables["payouts"]
                       if p["kind"] == "claim"
                       and p["reference_id"] == claim["id"])
        if paid_out != claim["paid_cents"]:
            _bad("claim payouts do not equal the paid amount")
    for payout in tables["payouts"]:
        if payout["amount_cents"] <= 0:
            _bad("payout amount must be positive")
        if payout["kind"] == "claim":
            claim = claims.get(payout["reference_id"] or -1)
            if claim is None \
                    or payout["customer_id"] \
                    != claim["customer_id"] \
                    or payout["currency"] != claim["currency"]:
                _bad("claim payout linkage is invalid")
        else:
            card = cards.get(payout["reference_id"] or -1)
            if card is None \
                    or payout["customer_id"] \
                    != card["customer_id"] \
                    or payout["currency"] != card["currency"]:
                _bad("gift-card payout linkage is invalid")

    # Expenses, stock, assignments, shifts, QC, warnings.
    for expense in tables["expenses"]:
        if expense["amount_cents"] <= 0:
            _bad("expense amount must be positive")
    for move in tables["stock_moves"]:
        if move["delta"] == 0:
            _bad("stock move cannot be zero")
    for assignment in tables["assignments"]:
        if not 0 <= assignment["minutes"] <= 24 * 60 * 7:
            _bad("assignment minutes out of range")
        if assignment["status"] == "done" \
                and not assignment["finished_at"]:
            _bad("done assignment has no finish time")
        if assignment["status"] == "in_progress" \
                and not assignment["started_at"]:
            _bad("in-progress assignment has no start time")
        if assignment["started_at"] and assignment["finished_at"] \
                and assignment["finished_at"] \
                < assignment["started_at"]:
            _bad("assignment finishes before it starts")
    for shift in tables["shifts"]:
        start = d.parse_timestamp(shift["starts_at"])
        end = d.parse_timestamp(shift["ends_at"])
        minutes = int((end - start).total_seconds() // 60)
        if end <= start or minutes > 24 * 60 \
                or shift["minutes"] != minutes:
            _bad("shift times/minutes do not recompute")
    for record in tables["qc_records"]:
        if not -3600 <= record["rate_seconds_per_day"] <= 3600 \
                or not 0 <= record["amplitude_deg"] <= 360 \
                or not 0 <= record["beat_error_x10_ms"] <= 1000:
            _bad("QC measurements out of range")
    for warning in tables["warnings"]:
        job = jobs[warning["job_id"]]
        if job["ready_on"] and warning["warned_on"] \
                < job["ready_on"]:
            _bad("warning predates the ready date")


_IDENTIFIER_COUNTERS = (
    ("jobs", "claim_number", "claim", "claim"),
    ("watches", "tag_code", "tag", "tag"),
    ("job_items", "tag_code", "tag", "tag"),
    ("invoices", "number", "invoice", "invoice"),
    ("gift_cards", "code", "gift", "gift_card"),
)


def restore_backup(service, payload, confirm=False):
    tables = validate_backup(payload)
    store = service.store
    existing_records = sum(
        len(store.rows(table)) for table in TABLES
        if table not in ("settings", "counters",
                         "retired_identifiers"))
    if existing_records and not confirm:
        raise ConflictError(
            "restore would wipe existing records; pass "
            "confirm=True to proceed", "RESTORE_CONFIRM")
    # Remember current identifiers + counters so numbers never
    # reissue after restoring an older backup.
    retired = {(r["kind"], r["value"]) for r in
               store.rows("retired_identifiers")}
    for table, column, _counter, kind in _IDENTIFIER_COUNTERS:
        for row in store.rows(table):
            retired.add((kind, row[column]))
    current_counters = {r["name"]: r["value"]
                        for r in store.rows("counters")}
    with store.transaction():
        # Tables reference each other (and jobs reference jobs for
        # warranty rework), so check foreign keys at commit time;
        # validate_backup has already verified every reference.
        store.conn.execute("PRAGMA defer_foreign_keys=ON")
        for table in reversed(TABLES):
            store.conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            for row in tables[table]:
                store.insert(table, row)
        for key, value in (("_app", "watchdesk-pro"),
                           ("_schema_version", "1")):
            store.set_setting(key, value)
        for kind, value in retired:
            store.conn.execute(
                "INSERT OR IGNORE INTO retired_identifiers"
                "(kind, value) VALUES (?, ?)", (kind, value))
        for name, value in current_counters.items():
            store.raise_counter(name, value)
        # Raise counters beyond any numeric identifier present or
        # retired, so the next issued number is fresh.
        pattern = re.compile(r"-(\d+)$")
        for table, column, counter, kind in _IDENTIFIER_COUNTERS:
            highest = store.counter_value(counter)
            values = [r[column] for r in tables[table]]
            values += [value for k, value in retired if k == kind]
            for value in values:
                match = pattern.search(value or "")
                if match and len(match.group(1)) <= 12:
                    highest = max(highest, int(match.group(1)))
            store.raise_counter(counter, highest)
    return {"restored": True,
            "records": {table: len(tables[table])
                        for table in TABLES}}
