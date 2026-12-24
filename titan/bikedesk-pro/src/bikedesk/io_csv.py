"""CSV import/export and validated JSON backup/restore.

CSV export is formula-injection safe (cells starting with =, +, -,
@, tab or carriage return are quoted with a leading apostrophe) and
import is all-or-nothing per file: one bad row rolls back the lot.

JSON backup restore is validated fail-closed before anything is
written: unknown fields, booleans posing as integers, floats
(including NaN/Infinity), duplicate JSON keys, dangling references,
duplicate unique values (including padded/respelled variants),
negative money, foreign app markers and cross-table inconsistency
(gift payments against the gift ledger, invoice gross against
job/sale totals, claim caps against the frozen declared value,
stock ledger chains, QC epoch coherence, job totals against lines
plus parts plus storage) are all rejected.  Sequence high-water
marks are merged and retired identifiers honoured, so numbers are
never reissued after restoring an older backup.  Settings are
replaced wholesale from a validated complete set; an incomplete
settings set is rejected, never merged with the target's policy.

Validation catches inconsistency, not authorship: a backup is
unsigned, so a consistently rewritten backup cannot be told from a
genuine one.  Protect the backup file like the database itself.
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, timedelta

from .domain import (
    ASSIGNMENT_STAGES, BIKE_STATUSES, BIKE_TYPES, CLAIM_KINDS,
    CLAIM_STATUSES, CONDITION_GRADES, DEFAULT_SETTINGS,
    EXPENSE_CATEGORIES, JOB_KINDS, PART_CATEGORIES, PAYMENT_METHODS,
    PRICING_MODES, REMINDER_KINDS, SALE_STATUSES, STAFF_ROLES,
    MAX_CENTS, STOCK_REASONS, TRANSITIONS, WARNING_CHANNELS,
    normalize_identifier, parse_date, percent_ceil, phones_match,
    round_half_up, validate_code, validate_currency, validate_email,
    validate_phone, validate_setting, vat_split,
)
from .errors import ValidationError
from .store import (APP_MARKER, SCHEMA_VERSION, TABLE_COLUMNS, TABLES,
                    is_int_column, sequence_suffix)

# ---------------------------------------------------------------- CSV

CSV_SPECS = {
    "customers": {
        "fields": ("name", "phone", "email", "address",
                   "credit_limit_cents", "currency", "notes"),
        "ints": {"credit_limit_cents"},
    },
    "staff": {
        "fields": ("name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_cents",
                   "commission_bps", "currency", "certification",
                   "certification_expires_on", "notes"),
        "ints": {"hourly_rate_cents", "piece_rate_cents",
                 "commission_bps"},
    },
    "labor": {
        "fields": ("code", "name", "job_kind", "pricing", "flat_cents",
                   "hourly_cents", "default_minutes", "currency",
                   "notes"),
        "ints": {"flat_cents", "hourly_cents", "default_minutes"},
    },
    "parts": {
        "fields": ("sku", "name", "category", "stock", "reorder_point",
                   "cost_cents", "price_cents", "currency", "supplier",
                   "notes"),
        "ints": {"stock", "reorder_point", "cost_cents", "price_cents"},
    },
    "bikes": {
        "fields": ("customer_id", "serial_number", "brand", "model",
                   "bike_type", "frame_size_cm_x10", "wheel_size",
                   "color", "model_year", "declared_value_cents",
                   "currency", "condition_grade", "condition_report",
                   "photo_refs", "status", "next_service_due", "notes"),
        "ints": {"customer_id", "frame_size_cm_x10", "model_year",
                 "declared_value_cents"},
    },
    "expenses": {
        "fields": ("category", "description", "amount_cents",
                   "currency", "spent_on", "vendor", "notes"),
        "ints": {"amount_cents"},
    },
}

_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r", "|", "%")


def _escape_cell(value):
    text = "" if value is None else str(value)
    stripped = text.lstrip(" \t\r\n")
    if stripped[:1] in _FORMULA_LEAD:
        return "'" + text
    return text


def export_csv(service, entity):
    if entity not in CSV_SPECS:
        raise ValidationError(
            f"unknown CSV entity {entity}; choose from "
            + ", ".join(sorted(CSV_SPECS)))
    spec = CSV_SPECS[entity]
    table = {"labor": "labor_catalog"}.get(entity, entity)
    rows = service.store.all(table)
    if entity in ("customers", "staff", "labor", "parts", "bikes",
                  "expenses"):
        rows = [r for r in rows if r.get("active", 1)]
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(spec["fields"])
    for row in rows:
        writer.writerow([_escape_cell(row[field])
                         for field in spec["fields"]])
    return output.getvalue()


def import_csv(service, entity, text):
    if entity not in CSV_SPECS:
        raise ValidationError(
            f"unknown CSV entity {entity}; choose from "
            + ", ".join(sorted(CSV_SPECS)))
    if not isinstance(text, str):
        raise ValidationError("CSV input must be text")
    spec = CSV_SPECS[entity]
    reader = csv.reader(io.StringIO(text))
    try:
        rows = list(reader)
    except csv.Error as error:
        raise ValidationError(f"invalid CSV: {error}")
    if not rows:
        raise ValidationError("CSV file is empty")
    header = [cell.strip() for cell in rows[0]]
    if len(header) != len(set(header)):
        raise ValidationError("CSV header has duplicate columns")
    unknown = sorted(set(header) - set(spec["fields"]))
    if unknown:
        raise ValidationError(
            f"unknown CSV columns: {', '.join(unknown)}")
    if not header:
        raise ValidationError("CSV header is empty")
    adders = {
        "customers": service.add_customer,
        "staff": service.add_staff,
        "labor": service.add_labor,
        "parts": service.add_part,
        "bikes": service.add_bike,
        "expenses": service.add_expense,
    }
    imported = 0
    # All-or-nothing: the nested service transactions join this one,
    # so any bad row rolls back every row in the file.
    with service.store.transaction():
        for line_number, cells in enumerate(rows[1:], start=2):
            if not cells or all(not cell.strip() for cell in cells):
                continue
            if len(cells) != len(header):
                raise ValidationError(
                    f"CSV line {line_number}: expected {len(header)} "
                    f"cells, found {len(cells)}")
            kwargs = {}
            for field, cell in zip(header, cells):
                if field in spec["ints"]:
                    cell = cell.strip()
                    if cell == "":
                        kwargs[field] = 0
                    elif re.fullmatch(r"-?\d+", cell):
                        kwargs[field] = int(cell)
                    else:
                        raise ValidationError(
                            f"CSV line {line_number}: {field} must be "
                            "an integer")
                else:
                    # Undo the export formula escape so an exported
                    # file round-trips exactly: a leading apostrophe
                    # before a formula lead is the escape marker.
                    if len(cell) > 1 and cell[0] == "'" and \
                            cell[1] in _FORMULA_LEAD:
                        cell = cell[1:]
                    kwargs[field] = cell
            try:
                adders[entity](**kwargs)
            except TypeError as error:
                raise ValidationError(
                    f"CSV line {line_number}: {error}")
            imported += 1
    return {"entity": entity, "imported": imported}

# ------------------------------------------------------------- backup


def backup_dict(service):
    return {
        "app": APP_MARKER,
        "schema_version": SCHEMA_VERSION,
        "exported_at": service._now_iso(),
        "tables": {table: service.store.all(table) for table in TABLES},
    }


def backup_json(service):
    return json.dumps(backup_dict(service), indent=2, sort_keys=True)


def _reject_constant(value):
    raise ValidationError(f"non-finite number in backup: {value}")


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _parse_backup(payload):
    if isinstance(payload, dict):
        return payload
    if not isinstance(payload, str):
        raise ValidationError("backup must be JSON text")
    try:
        return json.loads(payload, parse_constant=_reject_constant,
                          object_pairs_hook=_no_duplicate_keys)
    except ValidationError:
        raise
    except (ValueError, TypeError) as error:
        raise ValidationError(f"backup is not valid JSON: {error}")


_ENUMS = {
    ("staff", "role"): STAFF_ROLES,
    ("labor_catalog", "job_kind"): JOB_KINDS,
    ("labor_catalog", "pricing"): PRICING_MODES,
    ("parts", "category"): PART_CATEGORIES,
    ("stock_moves", "reason"): STOCK_REASONS,
    ("bikes", "bike_type"): BIKE_TYPES,
    ("bikes", "condition_grade"): CONDITION_GRADES,
    ("bikes", "status"): BIKE_STATUSES,
    ("jobs", "kind"): JOB_KINDS,
    ("jobs", "status"): tuple(TRANSITIONS),
    ("job_lines", "pricing"): PRICING_MODES,
    ("assignments", "stage"): ASSIGNMENT_STAGES,
    ("assignments", "status"): ("assigned", "in_progress", "done",
                                "cancelled"),
    ("payments", "kind"): ("payment", "deposit", "refund",
                           "settlement"),
    ("payments", "target_type"): ("job", "sale", "customer"),
    ("payments", "method"): PAYMENT_METHODS,
    ("gift_cards", "status"): ("active", "cancelled", "expired"),
    ("gift_ledger", "kind"): ("issue", "redeem", "refund",
                              "cancel_payout", "expire"),
    ("invoices", "kind"): ("invoice", "credit"),
    ("invoices", "target_type"): ("job", "sale"),
    ("invoices", "status"): ("issued", "void"),
    ("sales", "status"): SALE_STATUSES,
    ("claims", "kind"): CLAIM_KINDS,
    ("claims", "status"): CLAIM_STATUSES,
    ("warnings", "channel"): WARNING_CHANNELS,
    ("reminders", "kind"): REMINDER_KINDS,
    ("reminders", "status"): ("pending", "done", "dismissed"),
    ("expenses", "category"): EXPENSE_CATEGORIES,
}
_FLAG_COLUMNS = {"active", "estimate_approved", "reached_repair",
                 "brakes_ok", "gears_ok", "wheels_ok", "torque_ok",
                 "test_ride_ok", "passed", "is_rework"}
_DATE_COLUMNS = {"certification_expires_on", "next_service_due",
                 "intake_on", "promised_on", "diagnosed_on",
                 "ready_on", "delivered_on", "cancelled_on",
                 "unclaimed_on", "disposed_on", "logged_on",
                 "started_on", "finished_on", "work_date",
                 "created_on", "issued_on", "expires_on", "as_of",
                 "warned_on", "due_date", "completed_on", "spent_on",
                 "resolved_on"}
_REQUIRED_DATES = {("jobs", "intake_on"), ("qc_checks", "logged_on"),
                   ("shifts", "work_date"), ("payments", "created_on"),
                   ("gift_cards", "issued_on"),
                   ("invoices", "issued_on"), ("sales", "created_on"),
                   ("storage_fees", "as_of"), ("warnings", "warned_on"),
                   ("reminders", "due_date"), ("expenses", "spent_on")}
_NEGATIVE_OK = {"delta", "delta_cents"}
_COUNTERS = {"bike_tag", "job_ticket", "invoice", "credit_note",
             "gift_code"}
_RETIRED_KINDS = {"serial", "bike_tag", "ticket", "invoice",
                  "gift_code", "sku", "labor_code"}
_IDEMPOTENCY_TABLES = {"payment": "payments", "refund": "payments",
                       "settlement": "payments",
                       "gift_issue": "gift_cards", "sale": "sales",
                       "consume_parts": "job_parts",
                       "receive_stock": "stock_moves"}
# Job columns added in schema 2 (frozen storage/disposal/QC policy
# and the estimate approver).  A schema-1 backup may omit them;
# they are backfilled from the backup's own settings.
_LEGACY_JOB_COLUMNS = ("free_storage_days", "disposal_notice_days",
                       "disposal_min_warnings", "disposal_grace_days",
                       "qc_min_checks", "estimate_approved_by")
_FKS = {
    ("bikes", "customer_id"): "customers",
    ("jobs", "customer_id"): "customers",
    ("jobs", "bike_id"): "bikes",
    ("jobs", "assigned_staff_id"): "staff",
    ("job_lines", "job_id"): "jobs",
    ("job_lines", "service_id"): "labor_catalog",
    ("job_parts", "job_id"): "jobs",
    ("job_parts", "part_id"): "parts",
    ("qc_checks", "job_id"): "jobs",
    ("qc_checks", "staff_id"): "staff",
    ("assignments", "job_id"): "jobs",
    ("assignments", "staff_id"): "staff",
    ("shifts", "staff_id"): "staff",
    ("payments", "customer_id"): "customers",
    ("payments", "gift_card_id"): "gift_cards",
    ("payments", "staff_id"): "staff",
    ("gift_ledger", "gift_card_id"): "gift_cards",
    ("invoices", "customer_id"): "customers",
    ("invoices", "parent_invoice_id"): "invoices",
    ("sales", "customer_id"): "customers",
    ("sales", "staff_id"): "staff",
    ("sale_lines", "sale_id"): "sales",
    ("sale_lines", "part_id"): "parts",
    ("claims", "job_id"): "jobs",
    ("claims", "bike_id"): "bikes",
    ("storage_fees", "job_id"): "jobs",
    ("warnings", "job_id"): "jobs",
    ("reminders", "bike_id"): "bikes",
    ("reminders", "customer_id"): "customers",
    ("stock_moves", "part_id"): "parts",
}
# FK columns that must be non-zero.
_REQUIRED_FKS = {
    ("jobs", "customer_id"), ("jobs", "bike_id"),
    ("job_lines", "job_id"), ("job_parts", "job_id"),
    ("job_parts", "part_id"), ("qc_checks", "job_id"),
    ("assignments", "job_id"), ("assignments", "staff_id"),
    ("shifts", "staff_id"), ("gift_ledger", "gift_card_id"),
    ("sale_lines", "sale_id"), ("sale_lines", "part_id"),
    ("claims", "job_id"), ("claims", "bike_id"),
    ("storage_fees", "job_id"), ("warnings", "job_id"),
    ("reminders", "bike_id"), ("stock_moves", "part_id"),
}


def _fail(message):
    raise ValidationError(f"invalid backup: {message}")


def _validate_structure(data, service):
    if not isinstance(data, dict):
        _fail("top level must be an object")
    if set(data) != {"app", "schema_version", "exported_at", "tables"}:
        _fail("unknown or missing top-level fields")
    if data["app"] != APP_MARKER:
        _fail("foreign application marker")
    if isinstance(data["schema_version"], bool) or \
            data["schema_version"] not in (1, SCHEMA_VERSION):
        _fail("unsupported schema version")
    if not isinstance(data["exported_at"], str) or \
            not data["exported_at"]:
        _fail("exported_at must be text")
    tables = data["tables"]
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        _fail("tables must be exactly the BikeDesk Pro table set")
    today = service.today()
    # Legacy (schema-1) repairs, applied before validation so a
    # genuine old backup still restores: job rows may lack the
    # frozen-policy columns (backfilled from the backup settings),
    # storage-fee rates were stored as text, and normalized
    # identifiers folded only a purely numeric tail.
    raw_settings = {}
    if isinstance(tables.get("settings"), list):
        raw_settings = {r.get("key"): r.get("value")
                        for r in tables["settings"]
                        if isinstance(r, dict)}
    legacy_job_ids = set()
    if isinstance(tables.get("jobs"), list):
        for row in tables["jobs"]:
            if not isinstance(row, dict):
                continue
            if any(column not in row
                   for column in _LEGACY_JOB_COLUMNS):
                legacy_job_ids.add(row.get("id"))
            for column in _LEGACY_JOB_COLUMNS:
                if column not in row:
                    if column == "estimate_approved_by":
                        row[column] = ""
                    elif column == "qc_min_checks":
                        # The gate in force when a legacy job became
                        # ready is unrecorded; the minimum is the
                        # only value that cannot false-reject it.
                        row[column] = 1
                    else:
                        try:
                            row[column] = int(raw_settings.get(
                                column, DEFAULT_SETTINGS[column]))
                        except (TypeError, ValueError):
                            row[column] = int(
                                DEFAULT_SETTINGS[column])
    if isinstance(tables.get("storage_fees"), list):
        for row in tables["storage_fees"]:
            if isinstance(row, dict) and isinstance(
                    row.get("fee_cents_per_day"), str) and \
                    re.fullmatch(r"-?\d+",
                                 row["fee_cents_per_day"].strip()):
                row["fee_cents_per_day"] = int(
                    row["fee_cents_per_day"])
    if isinstance(tables.get("bikes"), list):
        for row in tables["bikes"]:
            if isinstance(row, dict) and isinstance(
                    row.get("serial_number"), str):
                row["serial_norm"] = normalize_identifier(
                    row["serial_number"])
    if isinstance(tables.get("gift_cards"), list):
        for row in tables["gift_cards"]:
            if isinstance(row, dict) and isinstance(
                    row.get("code"), str):
                row["code_norm"] = normalize_identifier(row["code"])
    if isinstance(tables.get("retired_identifiers"), list):
        seen_retired = set()
        deduped = []
        for row in tables["retired_identifiers"]:
            if isinstance(row, dict) and isinstance(
                    row.get("value"), str):
                row["value"] = normalize_identifier(row["value"])
                key = (row.get("kind"), row["value"])
                if key in seen_retired:
                    continue
                seen_retired.add(key)
            deduped.append(row)
        tables["retired_identifiers"] = deduped
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            _fail(f"{table} must be a list")
        seen_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                _fail(f"{table} rows must be objects")
            if set(row) != set(TABLE_COLUMNS[table]):
                _fail(f"{table} row has unknown or missing fields")
            for column, value in row.items():
                if table == "counters" and column == "value":
                    if isinstance(value, bool) or \
                            not isinstance(value, int) or value < 0:
                        _fail("counter values must be non-negative "
                              "integers")
                    continue
                if is_int_column(table, column):
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        _fail(f"{table}.{column} must be an integer "
                              "(booleans and floats are rejected)")
                    if column not in _NEGATIVE_OK and value < 0:
                        _fail(f"{table}.{column} cannot be negative")
                    if abs(value) > MAX_CENTS:
                        _fail(f"{table}.{column} is implausibly "
                              "large")
                    if column in _FLAG_COLUMNS and value not in (0, 1):
                        _fail(f"{table}.{column} must be 0 or 1")
                else:
                    if not isinstance(value, str):
                        _fail(f"{table}.{column} must be text")
                    if "\x00" in value:
                        _fail(f"{table}.{column} contains a NUL byte")
                if (table, column) in _ENUMS and \
                        value not in _ENUMS[(table, column)]:
                    _fail(f"{table}.{column} has an unknown value")
                if column == "currency" or \
                        column == "frozen_declared_currency":
                    try:
                        validate_currency(value)
                    except ValidationError:
                        _fail(f"{table}.{column} is not a currency")
                if column in _DATE_COLUMNS:
                    if value == "":
                        if (table, column) in _REQUIRED_DATES:
                            _fail(f"{table}.{column} is required")
                    else:
                        try:
                            parsed = parse_date(value, column)
                        except ValidationError:
                            _fail(f"{table}.{column} is not a date")
                        if column in ("logged_on", "warned_on",
                                      "created_on", "spent_on",
                                      "finished_on", "started_on",
                                      "intake_on", "diagnosed_on",
                                      "ready_on", "delivered_on",
                                      "cancelled_on", "unclaimed_on",
                                      "disposed_on", "issued_on",
                                      "as_of", "resolved_on",
                                      "completed_on") and \
                                parsed > today:
                            _fail(f"{table}.{column} is in the future")
            if "id" in row:
                if row["id"] <= 0 or row["id"] in seen_ids:
                    _fail(f"{table} ids must be positive and unique")
                seen_ids.add(row["id"])
    # Settings: complete validated set, replaced wholesale.
    settings = {r["key"]: r["value"] for r in tables["settings"]}
    if len(settings) != len(tables["settings"]):
        _fail("duplicate settings keys")
    if set(settings) != set(DEFAULT_SETTINGS) | {"app_marker",
                                                 "schema_version"}:
        _fail("settings set is incomplete; restore never merges "
              "settings with the target database")
    if settings["app_marker"] != APP_MARKER or \
            settings["schema_version"] != str(data["schema_version"]):
        _fail("settings carry a foreign marker")
    for key in DEFAULT_SETTINGS:
        try:
            if validate_setting(key, settings[key]) != settings[key]:
                _fail(f"setting {key} is not in canonical form")
        except ValidationError:
            _fail(f"setting {key} is invalid")
    counters = {r["name"]: r["value"] for r in tables["counters"]}
    if len(counters) != len(tables["counters"]):
        _fail("duplicate counters")
    if set(counters) - _COUNTERS:
        _fail("unknown counters")
    for row in tables["retired_identifiers"]:
        if row["kind"] not in _RETIRED_KINDS:
            _fail("unknown retired identifier kind")
        if not row["value"] or \
                normalize_identifier(row["value"]) != row["value"]:
            _fail("retired identifiers must be in normalized form")
    retired_pairs = [(r["kind"], r["value"])
                     for r in tables["retired_identifiers"]]
    if len(retired_pairs) != len(set(retired_pairs)):
        _fail("duplicate retired identifiers")
    return settings, counters, legacy_job_ids


def _validate_uniques_and_refs(tables):
    by_id = {table: {r["id"]: r for r in tables[table]}
             for table in TABLES if "id" in TABLE_COLUMNS[table]}

    def unique(table, keyfunc, label):
        seen = {}
        for row in tables[table]:
            key = keyfunc(row)
            if key in seen:
                _fail(f"duplicate {label} (padded/respelled variants "
                      "count as the same identifier)")
            seen[key] = row["id"]

    unique("labor_catalog", lambda r: normalize_identifier(r["code"]),
           "labor code")
    unique("parts", lambda r: normalize_identifier(r["sku"]), "SKU")
    unique("bikes", lambda r: normalize_identifier(r["tag_code"]),
           "bike tag")
    unique("bikes", lambda r: r["serial_norm"], "bike serial")
    unique("jobs", lambda r: normalize_identifier(r["ticket_number"]),
           "job ticket")
    unique("invoices", lambda r: normalize_identifier(r["number"]),
           "invoice number")
    unique("gift_cards", lambda r: r["code_norm"], "gift-card code")
    unique("idempotency_keys", lambda r: r["key"], "idempotency key")
    for bike in tables["bikes"]:
        if bike["serial_norm"] != normalize_identifier(
                bike["serial_number"]) or not bike["serial_norm"]:
            _fail("bike serial_norm does not match serial_number")
        if not re.fullmatch(r"BIK-\d{6,}", bike["tag_code"]):
            _fail("bike tag_code is malformed")
    for card in tables["gift_cards"]:
        if card["code_norm"] != normalize_identifier(card["code"]):
            _fail("gift code_norm does not match code")
    for job in tables["jobs"]:
        if not re.fullmatch(r"JOB-\d{6,}", job["ticket_number"]):
            _fail("job ticket_number is malformed")
        if job["hold_from"] and job["status"] != "on_hold":
            _fail("hold_from set on a job that is not on hold")
        if job["status"] == "on_hold" and job["hold_from"] not in (
                "intake", "diagnosed", "estimate_approved",
                "in_repair", "quality_check"):
            _fail("on-hold job has an invalid hold_from")
    for invoice in tables["invoices"]:
        pattern = r"INV-\d{6,}" if invoice["kind"] == "invoice" \
            else r"CRN-\d{6,}"
        if not re.fullmatch(pattern, invoice["number"]):
            _fail("invoice number does not match its kind")
    for table in ("customers", "staff"):
        active = [r for r in tables[table] if r["active"]]
        emails = [r["email"] for r in active if r["email"]]
        if len(emails) != len(set(emails)):
            _fail(f"duplicate active {table} email")
        for i, left in enumerate(active):
            for right in active[i + 1:]:
                if left["phone"] and right["phone"] and phones_match(
                        left["phone"], right["phone"]):
                    _fail(f"duplicate active {table} phone")
    # Required text, contact formats and bike owner/status
    # coherence, mirroring the service-layer validators.
    for table, column in (("customers", "name"), ("staff", "name"),
                          ("labor_catalog", "name"),
                          ("labor_catalog", "code"),
                          ("parts", "name"), ("parts", "sku"),
                          ("bikes", "serial_number"),
                          ("gift_cards", "code"),
                          ("expenses", "description")):
        for row in tables[table]:
            if not row[column].strip() or \
                    row[column] != row[column].strip():
                _fail(f"{table}.{column} must be non-empty text")
    for table, column in (("labor_catalog", "code"),
                          ("parts", "sku"), ("gift_cards", "code")):
        for row in tables[table]:
            try:
                validate_code(row[column], column)
            except ValidationError:
                _fail(f"{table}.{column} contains invalid characters")
    for table in ("customers", "staff"):
        for row in tables[table]:
            try:
                if validate_email(row["email"]) != row["email"]:
                    _fail(f"{table}.email is not in canonical form")
                validate_phone(row["phone"])
            except ValidationError:
                _fail(f"{table} contact details are malformed")
    for customer in tables["customers"]:
        if not customer["phone"] and not customer["email"]:
            _fail("customer has neither phone nor email")
    for bike in tables["bikes"]:
        if bike["status"] == "active" and not bike["customer_id"]:
            _fail("active bike has no customer owner")
        if bike["status"] == "for_sale" and bike["customer_id"]:
            _fail("for-sale bike has a customer owner")
    for (table, column), target in _FKS.items():
        for row in tables[table]:
            value = row[column]
            if value == 0:
                if (table, column) in _REQUIRED_FKS:
                    _fail(f"{table}.{column} is required")
                continue
            if value not in by_id[target]:
                _fail(f"{table}.{column} references a missing "
                      f"{target} row")
    return by_id


def _validate_cross(tables, by_id, settings, counters, service,
                    legacy_job_ids=()):
    jobs = by_id["jobs"]
    sales = by_id["sales"]

    def rows_for(table, field, value):
        return [r for r in tables[table] if r[field] == value]

    # Payments first: several checks need net paid per target.
    net_paid = {}
    bucket_net = {}
    for payment in tables["payments"]:
        if payment["amount_cents"] <= 0:
            _fail("payment amounts must be positive")
        if payment["commission_bps"] > 10000:
            _fail("commission_bps out of range")
        if payment["kind"] == "settlement":
            if payment["target_type"] != "customer" or \
                    payment["method"] == "account":
                _fail("settlement must target a customer externally")
            customer = by_id["customers"].get(payment["target_id"])
            if customer is None:
                _fail("settlement references a missing customer")
            if payment["customer_id"] != payment["target_id"]:
                _fail("settlement customer mismatch")
            if payment["currency"] != customer["currency"]:
                _fail("settlement currency mismatch")
        else:
            if payment["target_type"] == "customer":
                _fail("only settlements target customers")
            target = (jobs if payment["target_type"] == "job"
                      else sales).get(payment["target_id"])
            if target is None:
                _fail("payment references a missing target")
            if payment["customer_id"] != target["customer_id"]:
                _fail("payment customer does not match target")
            if payment["currency"] != target["currency"]:
                _fail("payment currency does not match target")
            if payment["kind"] == "deposit" and \
                    payment["target_type"] != "job":
                _fail("deposits only apply to jobs")
        if (payment["method"] == "gift_card") != \
                bool(payment["gift_card_id"]):
            _fail("gift_card_id must match the payment method")
        if payment["gift_card_id"]:
            card = by_id["gift_cards"].get(payment["gift_card_id"])
            if card is None or card["currency"] != payment["currency"]:
                _fail("gift payment currency does not match its card")
        key = (payment["target_type"], payment["target_id"])
        sign = -1 if payment["kind"] == "refund" else 1
        if payment["kind"] != "settlement":
            net_paid[key] = net_paid.get(key, 0) + \
                sign * payment["amount_cents"]
            bucket = ("gift_card" if payment["method"] == "gift_card"
                      else "account" if payment["method"] == "account"
                      else "external")
            bkey = key + (bucket,)
            bucket_net[bkey] = bucket_net.get(bkey, 0) + \
                sign * payment["amount_cents"]
    for key, amount in net_paid.items():
        if amount < 0:
            _fail("refunds exceed payments on a target")
    # Chronologically, a target's net paid and each method bucket
    # can never have been negative at any point.
    running = {}
    for payment in sorted(tables["payments"],
                          key=lambda r: (r["created_on"], r["id"])):
        if payment["kind"] == "settlement":
            continue
        sign = -1 if payment["kind"] == "refund" else 1
        bucket = ("gift_card" if payment["method"] == "gift_card"
                  else "account" if payment["method"] == "account"
                  else "external")
        for key in ((payment["target_type"], payment["target_id"]),
                    (payment["target_type"], payment["target_id"],
                     bucket)):
            running[key] = running.get(key, 0) + \
                sign * payment["amount_cents"]
            if running[key] < 0:
                _fail("payments are chronologically incoherent "
                      "(refund before payment)")
    for amount in bucket_net.values():
        if amount < 0:
            _fail("refunds exceed money held in a method bucket")

    # Customers: account balance within the credit limit.
    for customer in tables["customers"]:
        balance = 0
        for payment in rows_for("payments", "customer_id",
                                customer["id"]):
            if payment["kind"] == "settlement":
                balance -= payment["amount_cents"]
            elif payment["method"] == "account":
                if payment["currency"] != customer["currency"]:
                    _fail("account payment currency mismatch")
                balance += (-payment["amount_cents"]
                            if payment["kind"] == "refund"
                            else payment["amount_cents"])
        if balance < 0 or balance > customer["credit_limit_cents"]:
            _fail("account balance outside the credit limit")

    # Bikes / jobs coherence.
    open_statuses = ("intake", "diagnosed", "estimate_approved",
                     "in_repair", "quality_check", "ready", "on_hold",
                     "unclaimed")
    open_bikes = set()
    for job in tables["jobs"]:
        bike = by_id["bikes"][job["bike_id"]]
        if job["status"] in open_statuses:
            # Owner, currency and declared value are frozen while a
            # job is open, so an open job must still reconcile with
            # the bike record.  A closed job is a historical
            # snapshot: the bike may since have been transferred or
            # revalued, so only open jobs are checked this way.
            if bike["customer_id"] != job["customer_id"]:
                _fail("open job customer does not own the bike")
            if job["currency"] != bike["currency"]:
                _fail("open job currency differs from bike currency")
            if job["frozen_declared_cents"] != \
                    bike["declared_value_cents"] or \
                    job["frozen_declared_currency"] != bike["currency"]:
                _fail("open job frozen declared value does not "
                      "match the bike record")
            if bike["status"] != "active" or not bike["active"]:
                _fail("open job's bike is not an active customer bike")
            if not by_id["customers"][job["customer_id"]]["active"]:
                _fail("open job's customer is inactive")
        if not 0 <= job["free_storage_days"] <= 3650 or \
                not 0 <= job["disposal_notice_days"] <= 3650 or \
                not 0 <= job["disposal_min_warnings"] <= 100 or \
                not 0 <= job["disposal_grace_days"] <= 3650 or \
                not 1 <= job["qc_min_checks"] <= 20:
            _fail("job frozen policy is out of range")
        if job["status"] in open_statuses:
            if job["bike_id"] in open_bikes:
                _fail("bike has two open jobs")
            open_bikes.add(job["bike_id"])
        labor = sum(r["line_total_cents"]
                    for r in rows_for("job_lines", "job_id", job["id"]))
        parts_total = sum(
            (r["quantity"] - r["returned_quantity"])
            * r["unit_price_cents"]
            for r in rows_for("job_parts", "job_id", job["id"]))
        storage = sum(r["amount_cents"]
                      for r in rows_for("storage_fees", "job_id",
                                        job["id"]))
        if (job["labor_cents"], job["parts_cents"],
                job["storage_cents"], job["total_cents"]) != \
                (labor, parts_total, storage,
                 labor + parts_total + storage):
            _fail("job totals do not match lines + parts + storage")
        if job["deposit_percent"] > 100:
            _fail("deposit_percent out of range")
        if job["estimate_approved"]:
            if job["approved_cents"] <= 0 or \
                    job["estimate_cents"] < job["approved_cents"]:
                _fail("approved estimate is incoherent")
            expected_due = percent_ceil(
                max(job["approved_cents"], labor + parts_total),
                job["deposit_percent"])
            if job["deposit_due_cents"] != expected_due:
                _fail("deposit due does not match approved amount "
                      "and job total")
        else:
            if job["approved_cents"] or job["deposit_due_cents"]:
                _fail("unapproved job carries approval/deposit figures")
            if job["status"] in ("estimate_approved", "in_repair",
                                 "quality_check", "ready",
                                 "delivered", "unclaimed", "disposed"):
                _fail("job past diagnosis without estimate approval")
        reached = job["status"] in ("in_repair", "quality_check",
                                    "ready", "delivered", "unclaimed",
                                    "disposed") or (
            job["status"] == "on_hold" and job["hold_from"] in
            ("in_repair", "quality_check"))
        if reached and not job["reached_repair"]:
            _fail("job reached repair without the reached_repair flag")
        if job["status"] in ("intake", "diagnosed",
                             "estimate_approved", "cancelled") and \
                job["reached_repair"]:
            _fail("pre-repair job claims to have reached repair")
        paid = net_paid.get(("job", job["id"]), 0)
        if paid > job["total_cents"] - job["write_off_cents"]:
            _fail("job payments exceed the payable total")
        deposit_gated = job["status"] in (
            "in_repair", "quality_check", "ready", "unclaimed") or (
            job["status"] == "on_hold" and job["hold_from"] in
            ("in_repair", "quality_check"))
        if deposit_gated and paid < job["deposit_due_cents"]:
            _fail("job past the deposit gate is below its deposit "
                  "due")
        if job["status"] == "cancelled" and paid != 0:
            _fail("cancelled job still holds collected money")
        if job["status"] == "delivered":
            if not job["delivered_on"] or \
                    paid != job["total_cents"] - job["write_off_cents"]:
                _fail("delivered job is not settled in full")
        if job["status"] in ("ready", "unclaimed", "delivered",
                             "disposed") and not job["ready_on"]:
            _fail("ready-or-later job has no ready_on date")
        # Event-date coherence: the pipeline dates must be in
        # order, so a backdated ready/delivered date cannot invent
        # storage fees or disposal eligibility.
        intake = parse_date(job["intake_on"])
        for column in ("diagnosed_on", "ready_on", "delivered_on",
                       "cancelled_on", "unclaimed_on", "disposed_on"):
            if job[column] and parse_date(job[column]) < intake:
                _fail(f"job {column} precedes the intake date")
        if job["diagnosed_on"] and job["ready_on"] and \
                job["ready_on"] < job["diagnosed_on"]:
            _fail("job ready_on precedes diagnosed_on")
        if job["ready_on"]:
            for column in ("delivered_on", "unclaimed_on",
                           "disposed_on"):
                if job[column] and job[column] < job["ready_on"]:
                    _fail(f"job {column} precedes the ready date")
        if job["unclaimed_on"] and job["disposed_on"] and \
                job["disposed_on"] < job["unclaimed_on"]:
            _fail("job disposed_on precedes unclaimed_on")
        if job["status"] in ("delivered",) and not job["delivered_on"]:
            _fail("delivered job has no delivered_on date")
        if job["status"] == "unclaimed" and not job["unclaimed_on"]:
            _fail("unclaimed job has no unclaimed_on date")
        if job["status"] == "cancelled" and not job["cancelled_on"]:
            _fail("cancelled job has no cancelled_on date")
        if job["status"] == "disposed":
            if not job["disposed_on"] or not job["unclaimed_on"]:
                _fail("disposed job has no unclaimed/disposed date")
            if paid + job["write_off_cents"] != job["total_cents"]:
                _fail("disposed job write-off does not settle it")
            if bike["status"] != "disposed":
                _fail("disposed job's bike is not disposed")
            # Disposal protection must be evidenced in the data:
            # notice period, counting warnings after the frozen
            # free period, and final-warning grace.
            ready = parse_date(job["ready_on"])
            disposed = parse_date(job["disposed_on"])
            if job["id"] in legacy_job_ids:
                # Schema-1 backups predate frozen disposal policy;
                # the evidence checks below cannot be applied to
                # them (all other checks still are).
                pass
            elif True:
                if (disposed - ready).days < job["disposal_notice_days"]:
                    _fail("disposed job did not serve its notice period")
                free_end = ready + timedelta(
                    days=job["free_storage_days"])
                counting = [w for w in rows_for("warnings", "job_id",
                                                job["id"])
                            if parse_date(w["warned_on"]) > free_end
                            and parse_date(w["warned_on"]) <= disposed]
                if len(counting) < job["disposal_min_warnings"]:
                    _fail("disposed job lacks the required collection "
                          "warnings after the free storage period")
                if counting:
                    last = max(parse_date(w["warned_on"])
                               for w in counting)
                    if (disposed - last).days < \
                            job["disposal_grace_days"]:
                        _fail("disposed job did not serve its "
                              "final-warning grace period")
        elif job["write_off_cents"]:
            _fail("write-off on a job that was not disposed")
        # QC epoch coherence: a ready-or-later job needs a fresh
        # passing check in its current epoch; verdicts are recomputed
        # from the frozen threshold on each check.
        checks = sorted(rows_for("qc_checks", "job_id", job["id"]),
                        key=lambda r: r["id"])
        for check in checks:
            if check["epoch"] > job["qc_epoch"]:
                _fail("QC check epoch is ahead of the job")
            expected = int(
                check["brakes_ok"] and check["gears_ok"]
                and check["wheels_ok"] and check["torque_ok"]
                and check["test_ride_ok"]
                and check["safety_score"] >=
                check["threshold_min_score"])
            if check["passed"] != expected:
                _fail("QC verdict does not match its frozen threshold")
            if check["safety_score"] > 100 or \
                    check["threshold_min_score"] > 100:
                _fail("QC score out of range")
        for check in checks:
            if check["logged_on"] < job["intake_on"]:
                _fail("QC check logged before intake")
            if job["ready_on"] and check["logged_on"] > job["ready_on"]:
                _fail("QC check logged after the ready date")
        if job["status"] in ("ready", "delivered", "unclaimed",
                             "disposed"):
            current = [c for c in checks
                       if c["epoch"] == job["qc_epoch"]]
            if not current or not current[-1]["passed"]:
                _fail("ready-or-later job lacks a fresh passing QC "
                      "check in the current epoch")
            if job["id"] not in legacy_job_ids and \
                    sum(1 for c in current if c["passed"]) < \
                    job["qc_min_checks"]:
                _fail("ready-or-later job has fewer passing QC "
                      "checks than its frozen minimum")
    for line in tables["job_lines"]:
        if line["quantity"] <= 0:
            _fail("job line quantity must be positive")
        if line["pricing"] == "flat":
            if line["line_total_cents"] != \
                    line["unit_price_cents"] * line["quantity"]:
                _fail("flat job line total is wrong")
        else:
            if line["minutes"] <= 0 or line["line_total_cents"] != \
                    round_half_up(line["unit_price_cents"]
                                  * line["minutes"]
                                  * line["quantity"], 60):
                _fail("hourly job line total is wrong")
    for row in tables["job_parts"]:
        if row["quantity"] <= 0 or \
                row["returned_quantity"] > row["quantity"]:
            _fail("job part quantities are incoherent")
        if row["line_total_cents"] != \
                row["unit_price_cents"] * row["quantity"]:
            _fail("job part line total is wrong")
    for fee in tables["storage_fees"]:
        if fee["days_charged"] <= 0 or fee["amount_cents"] != \
                fee["days_charged"] * fee["fee_cents_per_day"]:
            _fail("storage fee amount does not match days x rate")
        job = jobs[fee["job_id"]]
        if not job["ready_on"]:
            _fail("storage fee on a job that was never ready")
        if fee["as_of"] < job["ready_on"]:
            _fail("storage fee accrued before the ready date")
    for job in tables["jobs"]:
        if not job["ready_on"] or job["id"] in legacy_job_ids:
            continue
        charged = 0
        for fee in sorted(rows_for("storage_fees", "job_id",
                                   job["id"]),
                          key=lambda r: (r["as_of"], r["id"])):
            charged += fee["days_charged"]
            due = max(0, (parse_date(fee["as_of"])
                          - parse_date(job["ready_on"])).days
                      - job["free_storage_days"])
            if charged > due:
                _fail("storage days charged exceed days due under "
                      "the frozen free period")
    for warning in tables["warnings"]:
        job = jobs[warning["job_id"]]
        if not job["ready_on"] or warning["warned_on"] < job["ready_on"]:
            _fail("collection warning precedes the ready date")
        for column in ("delivered_on", "disposed_on"):
            if job[column] and warning["warned_on"] > job[column]:
                _fail("collection warning after the job ended")

    # Stock ledger chains: never negative, balances chain exactly,
    # and job consumption reconciles with job part lines.
    for part in tables["parts"]:
        moves = sorted(rows_for("stock_moves", "part_id", part["id"]),
                       key=lambda r: r["id"])
        balance = 0
        for move in moves:
            balance += move["delta"]
            if balance < 0 or move["balance_after"] != balance:
                _fail("stock ledger chain is broken or negative")
            if move["reason"] == "consume" and move["delta"] >= 0:
                _fail("consume move must reduce stock")
            if move["reason"] in ("receive", "opening",
                                  "return_job", "return_sale") and \
                    move["delta"] <= 0:
                _fail("stock-in move must increase stock")
        if balance != part["stock"]:
            _fail("part stock does not match its stock ledger")
        consumed = -sum(m["delta"] for m in moves
                        if m["reason"] == "consume")
        returned = sum(m["delta"] for m in moves
                       if m["reason"] == "return_job")
        billed = sum(r["quantity"] - r["returned_quantity"]
                     for r in tables["job_parts"]
                     if r["part_id"] == part["id"])
        if consumed - returned != billed:
            _fail("job part consumption does not reconcile with the "
                  "stock ledger")
    # Stock-move references and per-target reconciliation: a sale
    # move relabelled as an adjustment (or a consumption move
    # pointed at another job) must not reconcile.
    for move in tables["stock_moves"]:
        reason = move["reason"]
        if reason in ("consume", "return_job"):
            if move["ref_type"] != "job" or \
                    move["ref_id"] not in jobs:
                _fail("job stock move references a missing job")
        elif reason in ("sale", "return_sale"):
            if move["ref_type"] != "sale" or \
                    move["ref_id"] not in sales:
                _fail("sale stock move references a missing sale")
            if reason == "sale" and move["delta"] >= 0:
                _fail("sale move must reduce stock")
        elif move["ref_type"] or move["ref_id"]:
            _fail("unreferenced stock move carries a reference")
    def move_total(reason, ref_id, part_id):
        return sum(m["delta"] for m in tables["stock_moves"]
                   if m["reason"] == reason
                   and m["ref_id"] == ref_id
                   and m["part_id"] == part_id)
    for sale in tables["sales"]:
        part_qty = {}
        part_returned = {}
        for line in rows_for("sale_lines", "sale_id", sale["id"]):
            part_qty[line["part_id"]] = part_qty.get(
                line["part_id"], 0) + line["quantity"]
            part_returned[line["part_id"]] = part_returned.get(
                line["part_id"], 0) + line["returned_quantity"]
        for part_id, quantity in part_qty.items():
            if move_total("sale", sale["id"], part_id) != -quantity:
                _fail("sale stock moves do not reconcile with "
                      "sale lines")
            restocked = move_total("return_sale", sale["id"], part_id)
            if restocked < 0 or restocked > part_returned[part_id]:
                _fail("sale return stock moves exceed returned "
                      "quantities")
    for job in tables["jobs"]:
        part_qty = {}
        part_returned = {}
        for row in rows_for("job_parts", "job_id", job["id"]):
            part_qty[row["part_id"]] = part_qty.get(
                row["part_id"], 0) + row["quantity"]
            part_returned[row["part_id"]] = part_returned.get(
                row["part_id"], 0) + row["returned_quantity"]
        for part_id, quantity in part_qty.items():
            if move_total("consume", job["id"], part_id) != -quantity:
                _fail("job consumption moves do not reconcile "
                      "with job part lines")
            if move_total("return_job", job["id"], part_id) != \
                    part_returned[part_id]:
                _fail("job part return moves do not reconcile "
                      "with returned quantities")

    # Gift cards: balance is the ledger, and gift payments reconcile
    # against redeem/refund ledger entries per card and per target.
    for card in tables["gift_cards"]:
        ledger = sorted(rows_for("gift_ledger", "gift_card_id",
                                 card["id"]), key=lambda r: r["id"])
        balance = 0
        for entry in ledger:
            balance += entry["delta_cents"]
            if balance < 0 or entry["balance_after_cents"] != balance:
                _fail("gift ledger chain is broken or negative")
            if entry["kind"] in ("issue", "refund") and \
                    entry["delta_cents"] <= 0:
                _fail("gift issue/refund must increase the balance")
            if entry["kind"] in ("redeem", "cancel_payout", "expire") \
                    and entry["delta_cents"] >= 0:
                _fail("gift redeem/cancel/expire must reduce balance")
        if balance != card["balance_cents"]:
            _fail("gift-card balance does not match its ledger")
        issued = sum(e["delta_cents"] for e in ledger
                     if e["kind"] == "issue")
        if issued != card["initial_cents"]:
            _fail("gift-card initial amount does not match issue "
                  "ledger entries")
        if card["status"] in ("cancelled", "expired") and balance:
            _fail("cancelled/expired gift card still holds a balance")
        redeemed = -sum(e["delta_cents"] for e in ledger
                        if e["kind"] == "redeem")
        gift_paid = sum(p["amount_cents"] for p in tables["payments"]
                        if p["gift_card_id"] == card["id"]
                        and p["kind"] in ("payment", "deposit",
                                          "settlement"))
        if redeemed != gift_paid:
            _fail("gift payments do not reconcile with the gift "
                  "ledger")
        refunded = sum(e["delta_cents"] for e in ledger
                       if e["kind"] == "refund")
        gift_refunds = sum(p["amount_cents"]
                           for p in tables["payments"]
                           if p["gift_card_id"] == card["id"]
                           and p["kind"] == "refund")
        if refunded != gift_refunds:
            _fail("gift refunds do not reconcile with the gift ledger")
        if card["expires_on"] and card["expires_on"] < card["issued_on"]:
            _fail("gift card expires before it was issued")
    # Per-target gift reconciliation: every redeem/refund ledger
    # entry must point at a real target and match the gift payments
    # for that card and target exactly.
    ledger_by_target = {}
    for entry in tables["gift_ledger"]:
        kind = entry["kind"]
        if kind in ("issue", "cancel_payout", "expire"):
            if entry["target_type"] or entry["target_id"]:
                _fail("gift issue/cancel/expire entry carries a "
                      "target")
            continue
        target_type, target_id = entry["target_type"], \
            entry["target_id"]
        pool = (jobs if target_type == "job" else
                sales if target_type == "sale" else
                by_id["customers"] if target_type == "customer"
                else None)
        if pool is None or target_id not in pool:
            _fail("gift ledger entry references a missing target")
        if kind == "refund" and target_type == "customer":
            _fail("gift refund cannot target a customer")
        key = (entry["gift_card_id"], kind, target_type, target_id)
        ledger_by_target[key] = ledger_by_target.get(key, 0) + \
            abs(entry["delta_cents"])
    payments_by_target = {}
    for payment in tables["payments"]:
        if not payment["gift_card_id"]:
            continue
        kind = "refund" if payment["kind"] == "refund" else "redeem"
        key = (payment["gift_card_id"], kind,
               payment["target_type"], payment["target_id"])
        payments_by_target[key] = payments_by_target.get(key, 0) + \
            payment["amount_cents"]
    if ledger_by_target != payments_by_target:
        _fail("gift ledger entries do not reconcile per target "
              "with gift payments")
    for (card_id, kind, target_type, target_id), amount in \
            payments_by_target.items():
        if kind == "refund" and amount > payments_by_target.get(
                (card_id, "redeem", target_type, target_id), 0):
            _fail("gift refund exceeds what the card paid on that "
                  "target")

    # Sales arithmetic and returns.
    for sale in tables["sales"]:
        lines = rows_for("sale_lines", "sale_id", sale["id"])
        if not lines:
            _fail("sale has no lines")
        if sale["subtotal_cents"] != sum(
                l["line_total_cents"] for l in lines):
            _fail("sale subtotal does not match its lines")
        if sale["discount_cents"] > sale["subtotal_cents"]:
            _fail("sale discount exceeds subtotal")
        if sum(l["net_cents"] for l in lines) != \
                sale["subtotal_cents"] - sale["discount_cents"]:
            _fail("sale line nets do not match subtotal - discount")
        if sale["returned_cents"] != sum(l["returned_cents"]
                                         for l in lines):
            _fail("sale returned total does not match its lines")
        if sale["total_cents"] != sale["subtotal_cents"] - \
                sale["discount_cents"] - sale["returned_cents"]:
            _fail("sale total is incoherent")
        for line in lines:
            if line["quantity"] <= 0 or \
                    line["returned_quantity"] > line["quantity"]:
                _fail("sale line quantities are incoherent")
            if line["line_total_cents"] != \
                    line["unit_price_cents"] * line["quantity"]:
                _fail("sale line total is wrong")
            expected = round_half_up(
                line["net_cents"] * line["returned_quantity"],
                line["quantity"])
            if line["returned_cents"] != expected:
                _fail("sale return is not the exact discounted share")
        fully = all(l["returned_quantity"] >= l["quantity"]
                    for l in lines)
        any_returned = any(l["returned_quantity"] for l in lines)
        expected_status = ("returned" if fully else
                           "partially_returned" if any_returned
                           else "completed")
        if sale["status"] != expected_status:
            _fail("sale status does not match its returns")
        if net_paid.get(("sale", sale["id"]), 0) > sale["total_cents"]:
            _fail("sale payments exceed the sale total")

    # Invoices: VAT split, totals against job/sale, credit bounds.
    invoiced_net = {}
    for invoice in tables["invoices"]:
        if invoice["gross_cents"] <= 0:
            _fail("invoice gross must be positive")
        if invoice["vat_bps"] > 10000:
            _fail("invoice vat_bps out of range")
        net, vat = vat_split(invoice["gross_cents"], invoice["vat_bps"])
        if (invoice["net_cents"], invoice["vat_cents"]) != (net, vat):
            _fail("invoice VAT split is wrong")
        target = (jobs if invoice["target_type"] == "job"
                  else sales)[invoice["target_id"]] \
            if invoice["target_id"] in (
                jobs if invoice["target_type"] == "job" else sales) \
            else None
        if target is None:
            _fail("invoice references a missing target")
        if invoice["customer_id"] != target["customer_id"]:
            _fail("invoice customer does not match target")
        if invoice["currency"] != target["currency"]:
            _fail("invoice currency does not match target")
        if invoice["parent_invoice_id"]:
            parent = by_id["invoices"][invoice["parent_invoice_id"]]
            if parent["target_type"] != invoice["target_type"] or \
                    parent["target_id"] != invoice["target_id"]:
                _fail("invoice parent belongs to another target")
            if invoice["kind"] == "credit" and \
                    parent["kind"] != "invoice":
                _fail("credit note parent must be an invoice")
        if invoice["status"] != "void":
            key = (invoice["target_type"], invoice["target_id"])
            sign = 1 if invoice["kind"] == "invoice" else -1
            invoiced_net[key] = invoiced_net.get(key, 0) + \
                sign * invoice["gross_cents"]
    for (target_type, target_id), amount in invoiced_net.items():
        target = (jobs if target_type == "job" else sales)[target_id]
        payable = target["total_cents"] - (
            target["write_off_cents"] if target_type == "job" else 0)
        if amount < 0 or amount > payable:
            _fail("invoiced net is outside the job/sale total")

    # Claims: frozen declared value, aggregate cap (zero stays zero).
    approved_by_job = {}
    for claim in tables["claims"]:
        job = jobs[claim["job_id"]]
        if claim["bike_id"] != job["bike_id"]:
            _fail("claim bike does not match its job")
        if claim["frozen_declared_cents"] != \
                job["frozen_declared_cents"] or \
                claim["multiplier_bps"] != \
                job["claim_cap_multiplier_bps"]:
            _fail("claim cap basis is not the frozen declared value")
        expected_cap = (job["frozen_declared_cents"]
                        * job["claim_cap_multiplier_bps"] // 10000)
        if claim["cap_cents"] != expected_cap:
            _fail("claim cap does not match frozen declared value x "
                  "multiplier")
        if claim["currency"] != job["currency"]:
            _fail("claim currency does not match job")
        if claim["claimed_cents"] <= 0 or \
                claim["approved_cents"] > claim["claimed_cents"] or \
                claim["paid_cents"] > claim["approved_cents"]:
            _fail("claim amounts are incoherent")
        if claim["status"] == "paid" and (
                not claim["approved_cents"]
                or claim["paid_cents"] != claim["approved_cents"]):
            _fail("paid claim is not paid in full")
        if claim["status"] in ("open", "investigating") and (
                claim["approved_cents"] or claim["paid_cents"]):
            _fail("open claim carries approved/paid amounts")
        if claim["status"] == "rejected" and (
                claim["approved_cents"] or claim["paid_cents"]):
            _fail("rejected claim carries approved/paid amounts")
        if claim["status"] in ("approved", "paid"):
            approved_by_job[claim["job_id"]] = \
                approved_by_job.get(claim["job_id"], 0) + \
                claim["approved_cents"]
    for job_id, amount in approved_by_job.items():
        job = jobs[job_id]
        cap = (job["frozen_declared_cents"]
               * job["claim_cap_multiplier_bps"] // 10000)
        if amount > cap:
            _fail("aggregate approved claims exceed the liability cap")

    # Assignments / shifts.
    stage_seen = set()
    for assignment in tables["assignments"]:
        job = jobs[assignment["job_id"]]
        if assignment["currency"] != job["currency"]:
            _fail("assignment currency does not match job")
        if not job["reached_repair"]:
            _fail("assignment on a job that never reached repair")
        if assignment["status"] == "done" and \
                not assignment["finished_on"]:
            _fail("done assignment has no finished_on")
        if assignment["started_on"] and assignment["finished_on"] and \
                assignment["finished_on"] < assignment["started_on"]:
            _fail("assignment finishes before it starts")
        if assignment["status"] != "cancelled" and \
                not assignment["is_rework"]:
            key = (assignment["job_id"], assignment["stage"])
            if key in stage_seen:
                _fail("duplicate non-rework stage assignment")
            stage_seen.add(key)
        if assignment["started_on"] and \
                assignment["started_on"] < job["intake_on"]:
            _fail("assignment starts before job intake")
    rework_seen = {}
    for assignment in tables["assignments"]:
        if assignment["is_rework"] and \
                assignment["status"] != "cancelled":
            key = (assignment["job_id"], assignment["stage"])
            rework_seen[key] = rework_seen.get(key, 0) + 1
            if rework_seen[key] > jobs[assignment["job_id"]][
                    "rework_count"]:
                _fail("more rework assignments for a stage than "
                      "rework cycles on the job")
    for shift in tables["shifts"]:
        if shift["end_minute"] <= shift["start_minute"] or \
                shift["minutes"] != shift["end_minute"] - \
                shift["start_minute"] or shift["end_minute"] > 1440:
            _fail("shift times are incoherent")
    active_shifts = [s for s in tables["shifts"] if s["active"]]
    for i, left in enumerate(active_shifts):
        for right in active_shifts[i + 1:]:
            if left["staff_id"] == right["staff_id"] and \
                    left["work_date"] == right["work_date"] and \
                    left["start_minute"] < right["end_minute"] and \
                    right["start_minute"] < left["end_minute"]:
                _fail("overlapping shifts for one staff member")

    for reminder in tables["reminders"]:
        bike = by_id["bikes"][reminder["bike_id"]]
        if reminder["customer_id"] not in (0, bike["customer_id"]):
            _fail("reminder customer does not own the bike")
        if reminder["status"] == "pending" and \
                reminder["completed_on"]:
            _fail("pending reminder has a completion date")
        if reminder["status"] in ("done", "dismissed") and \
                not reminder["completed_on"]:
            _fail("completed reminder has no completion date")
    for claim in tables["claims"]:
        if claim["status"] in ("paid", "rejected") and \
                not claim["resolved_on"]:
            _fail("resolved claim has no resolved_on date")
        if claim["status"] in ("open", "investigating", "approved") \
                and claim["resolved_on"]:
            _fail("unresolved claim carries a resolved_on date")
    for expense in tables["expenses"]:
        if expense["amount_cents"] <= 0:
            _fail("expense amount must be positive")
    for row in tables["idempotency_keys"]:
        if row["operation"] not in _IDEMPOTENCY_TABLES:
            _fail("unknown idempotency operation")
        if not re.fullmatch(r"[0-9a-f]{64}", row["fingerprint"]):
            _fail("idempotency fingerprint is malformed")
        if row["result_id"] not in by_id[_IDEMPOTENCY_TABLES[
                row["operation"]]]:
            _fail("idempotency result references a missing row")

    # Sequence high-water marks must cover every issued number, and
    # retired identifiers must not be live again -- in the backup or
    # against the target database's own retired set (restoring an
    # older backup can never resurrect a retired identifier).
    def require_counter(name, values):
        highest = max([sequence_suffix(v) for v in values], default=0)
        if counters.get(name, 0) < highest:
            _fail(f"counter {name} is below an issued number")

    require_counter("bike_tag",
                    [b["tag_code"] for b in tables["bikes"]])
    require_counter("job_ticket",
                    [j["ticket_number"] for j in tables["jobs"]])
    require_counter("invoice", [i["number"] for i in tables["invoices"]
                                if i["kind"] == "invoice"])
    require_counter("credit_note",
                    [i["number"] for i in tables["invoices"]
                     if i["kind"] == "credit"])
    require_counter("gift_code", [c["code"] for c in
                                  tables["gift_cards"]
                                  if re.fullmatch(r"GC-\d+", c["code"])])
    retired = {(r["kind"], r["value"])
               for r in tables["retired_identifiers"]}
    for row in service.store.all("retired_identifiers"):
        retired.add((row["kind"], row["value"]))
    live = []
    for bike in tables["bikes"]:
        if bike["status"] in ("active", "for_sale") and bike["active"]:
            live.append(("serial", bike["serial_number"]))
            live.append(("bike_tag", bike["tag_code"]))
    for card in tables["gift_cards"]:
        if card["status"] == "active":
            live.append(("gift_code", card["code"]))
    for part in tables["parts"]:
        if part["active"]:
            live.append(("sku", part["sku"]))
    for item in tables["labor_catalog"]:
        if item["active"]:
            live.append(("labor_code", item["code"]))
    for job in tables["jobs"]:
        if job["status"] not in ("cancelled", "disposed"):
            live.append(("ticket", job["ticket_number"]))
    for invoice in tables["invoices"]:
        if invoice["status"] == "issued":
            live.append(("invoice", invoice["number"]))
    for kind, value in live:
        if (kind, normalize_identifier(value)) in retired:
            _fail("a retired identifier is live again in the backup")


def restore(service, payload):
    """Validate a backup fail-closed, then replace the database.

    Counters merge by high-water mark and retired identifiers union,
    so restoring an older backup never reissues a number.
    """
    data = _parse_backup(payload)
    settings, counters, legacy_job_ids = _validate_structure(
        data, service)
    tables = data["tables"]
    by_id = _validate_uniques_and_refs(tables)
    _validate_cross(tables, by_id, settings, counters, service,
                    legacy_job_ids)
    store = service.store
    with store.transaction():
        store.wipe()
        for table in TABLES:
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            for row in tables[table]:
                store.insert_with_id(table, row)
        store.clear_settings()
        for row in tables["settings"]:
            store.set_setting(row["key"], row["value"])
        store.set_setting("schema_version", str(SCHEMA_VERSION))
        for name, value in counters.items():
            store.raise_counter(name, value)
        for row in tables["retired_identifiers"]:
            store.retire_identifier(row["kind"], row["value"])
    return {"restored": True,
            "rows": {table: len(tables[table]) for table in TABLES}}
