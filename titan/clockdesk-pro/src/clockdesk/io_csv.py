"""CSV import/export and validated JSON backup/restore.

Backup validation is fail-closed: unknown fields, wrong types,
booleans posing as integers, non-finite numbers, dangling
references, duplicate unique values, negative money and foreign
app markers are all rejected before anything is written. Restore
merges sequence high-water marks and retires every identifier that
existed before the restore, so invoice/ticket/gift-card/clock
numbers are never reissued.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import math

from . import domain as d
from .errors import ValidationError
from .store import (APP_MARKER, SCHEMA_VERSION, TABLE_COLUMNS, TABLES,
                    is_int_column, sequence_suffix)

EXPORT_KINDS = {
    "customers": "customers", "staff": "staff",
    "services": "service_catalog", "inventory": "inventory_items",
    "clocks": "clocks", "jobs": "jobs", "job_lines": "job_lines",
    "payments": "payments", "refunds": "refunds",
    "invoices": "invoices", "gift_cards": "gift_cards",
    "claims": "claims", "expenses": "expenses",
    "appraisals": "appraisals",
    "regulation_logs": "regulation_logs",
    "retail_sales": "retail_sales",
    "stock_moves": "stock_moves",
}
IMPORT_KINDS = ("customers", "staff", "services", "inventory",
                "clocks", "expenses")

# References that must resolve (0 / "" means none) on restore.
_REFERENCES = {
    ("clocks", "customer_id"): "customers",
    ("appraisals", "clock_id"): "clocks",
    ("appraisals", "customer_id"): "customers",
    ("appraisals", "job_id"): "jobs",
    ("jobs", "customer_id"): "customers",
    ("jobs", "clock_id"): "clocks",
    ("jobs", "assigned_staff_id"): "staff",
    ("job_lines", "job_id"): "jobs",
    ("job_lines", "service_id"): "service_catalog",
    ("job_lines", "item_id"): "inventory_items",
    ("regulation_logs", "job_id"): "jobs",
    ("regulation_logs", "staff_id"): "staff",
    ("assignments", "job_id"): "jobs",
    ("assignments", "staff_id"): "staff",
    ("shifts", "staff_id"): "staff",
    ("warnings", "job_id"): "jobs",
    ("payments", "job_id"): "jobs",
    ("payments", "retail_sale_id"): "retail_sales",
    ("payments", "customer_id"): "customers",
    ("payments", "gift_card_id"): "gift_cards",
    ("payments", "staff_id"): "staff",
    ("refunds", "job_id"): "jobs",
    ("refunds", "retail_sale_id"): "retail_sales",
    ("refunds", "payment_id"): "payments",
    ("payouts", "claim_id"): "claims",
    ("payouts", "gift_card_id"): "gift_cards",
    ("invoices", "job_id"): "jobs",
    ("invoices", "retail_sale_id"): "retail_sales",
    ("invoices", "customer_id"): "customers",
    ("invoices", "parent_invoice_id"): "invoices",
    ("invoice_lines", "invoice_id"): "invoices",
    ("retail_sales", "customer_id"): "customers",
    ("retail_sales", "staff_id"): "staff",
    ("retail_sale_lines", "sale_id"): "retail_sales",
    ("retail_sale_lines", "item_id"): "inventory_items",
    ("retail_sale_lines", "clock_id"): "clocks",
    ("gift_card_ledger", "gift_card_id"): "gift_cards",
    ("gift_card_ledger", "job_id"): "jobs",
    ("gift_card_ledger", "retail_sale_id"): "retail_sales",
    ("claims", "job_id"): "jobs",
    ("claims", "clock_id"): "clocks",
    ("stock_moves", "item_id"): "inventory_items",
    ("stock_moves", "job_id"): "jobs",
    ("stock_moves", "retail_sale_id"): "retail_sales",
}
_REQUIRED_REFS = {("jobs", "customer_id"), ("jobs", "clock_id"),
                  ("job_lines", "job_id"),
                  ("regulation_logs", "job_id"),
                  ("assignments", "job_id"),
                  ("assignments", "staff_id"),
                  ("shifts", "staff_id"), ("warnings", "job_id"),
                  ("invoice_lines", "invoice_id"),
                  ("retail_sale_lines", "sale_id"),
                  ("gift_card_ledger", "gift_card_id"),
                  ("claims", "job_id"), ("claims", "clock_id"),
                  ("refunds", "payment_id"),
                  ("stock_moves", "item_id"),
                  ("appraisals", "clock_id")}
_UNIQUE_COLUMNS = {("service_catalog", "code"),
                   ("inventory_items", "sku"),
                   ("jobs", "ticket_number"),
                   ("invoices", "number"), ("gift_cards", "code"),
                   ("clocks", "tag_code")}
_ENUM_COLUMNS = {
    ("jobs", "kind"): d.JOB_KINDS,
    ("jobs", "status"): d.JOB_STATUSES,
    ("clocks", "clock_type"): d.CLOCK_TYPES,
    ("clocks", "movement_type"): d.MOVEMENT_TYPES,
    ("clocks", "status"): d.CLOCK_STATUSES,
    ("clocks", "condition_grade"): d.CONDITION_GRADES,
    ("customers", "source"): d.CUSTOMER_SOURCES,
    ("staff", "role"): d.STAFF_ROLES,
    ("service_catalog", "category"): d.SERVICE_CATEGORIES,
    ("service_catalog", "unit"): d.PRICE_UNITS,
    ("inventory_items", "category"): d.INVENTORY_CATEGORIES,
    ("inventory_items", "unit"): d.INVENTORY_UNITS,
    ("stock_moves", "reason"): d.STOCK_REASONS,
    ("payments", "kind"): d.PAYMENT_KINDS,
    ("payments", "method"): d.PAYMENT_METHODS,
    ("refunds", "method"): d.REFUND_METHODS,
    ("payouts", "kind"): d.PAYOUT_KINDS,
    ("payouts", "method"): d.PAYOUT_METHODS,
    ("gift_card_ledger", "kind"): d.GIFT_LEDGER_KINDS,
    ("invoices", "kind"): d.INVOICE_KINDS,
    ("invoices", "status"): d.INVOICE_STATUSES,
    ("gift_cards", "status"): d.GIFT_CARD_STATUSES,
    ("claims", "status"): d.CLAIM_STATUSES,
    ("claims", "kind"): d.CLAIM_KINDS,
    ("retail_sales", "status"): d.RETAIL_SALE_STATUSES,
    ("appraisals", "purpose"): d.APPRAISAL_PURPOSES,
    ("assignments", "stage"): d.ASSIGNMENT_STAGES,
    ("assignments", "status"): d.ASSIGNMENT_STATUSES,
    ("warnings", "channel"): d.WARNING_CHANNELS,
    ("expenses", "category"): d.EXPENSE_CATEGORIES,
}


def escape_cell(value):
    """Neutralise spreadsheet formula injection in exported CSV.

    Leading whitespace does not make a formula safe (' =2+2' is
    still evaluated by some spreadsheets), and neither does
    any other Unicode whitespace or control character (NBSP,
    vertical tab, form feed, CR, zero-width characters, ...)
    before the formula marker. '|' and '%' start formulas in
    older Lotus/Excel dialects.
    """
    import unicodedata
    text = "" if value is None else str(value)
    index = 0
    while index < len(text) and (
            text[index].isspace()
            or unicodedata.category(text[index]) in ("Cc", "Cf")):
        index += 1
    if text[index:index + 1] in ("=", "+", "-", "@", "|", "%") \
            or text[:1] in ("\t", "\r", "\n"):
        return "'" + text
    return text


def export_csv(service, kind):
    if kind not in EXPORT_KINDS:
        raise ValidationError(
            f"unknown export kind {kind}; choose from: "
            + ", ".join(sorted(EXPORT_KINDS)))
    table = EXPORT_KINDS[kind]
    columns = TABLE_COLUMNS[table]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in service.store.all(table):
        writer.writerow([escape_cell(row[c]) for c in columns])
    return buffer.getvalue()


def _int_cell(row, field, default=0):
    raw = (row.get(field) or "").strip()
    if raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(
            f"CSV field {field} must be an integer, got {raw!r}")


def _bool_cell(row, field):
    raw = (row.get(field) or "").strip().lower()
    if raw in ("", "0", "false", "no"):
        return False
    if raw in ("1", "true", "yes"):
        return True
    raise ValidationError(f"CSV field {field} must be true/false")


def _text_cell(row, field):
    return (row.get(field) or "").strip()


def import_csv(service, kind, text):
    if kind not in IMPORT_KINDS:
        raise ValidationError(
            f"CSV import supports: {', '.join(IMPORT_KINDS)}")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV needs a header row")
    rows = list(reader)
    if len(rows) > 10000:
        raise ValidationError("CSV import allows at most 10000 rows")
    created = []
    with service.store.transaction():
        for index, row in enumerate(rows, start=2):
            try:
                created.append(_import_row(service, kind, row))
            except ValidationError as exc:
                raise ValidationError(f"CSV line {index}: {exc}")
            except Exception as exc:
                raise ValidationError(f"CSV line {index}: {exc}")
    return {"kind": kind, "imported": len(created), "ids": created}


def _import_row(service, kind, row):
    if kind == "customers":
        return service.add_customer(
            _text_cell(row, "name"), phone=_text_cell(row, "phone"),
            email=_text_cell(row, "email"),
            address=_text_cell(row, "address"),
            source=_text_cell(row, "source") or "walk_in",
            credit_limit_cents=_int_cell(row, "credit_limit_cents"),
            notes=_text_cell(row, "notes"))["id"]
    if kind == "staff":
        return service.add_staff(
            _text_cell(row, "name"),
            role=_text_cell(row, "role") or "horologist",
            email=_text_cell(row, "email"),
            phone=_text_cell(row, "phone"),
            hourly_rate_cents=_int_cell(row, "hourly_rate_cents"),
            piece_rate_bps=_int_cell(row, "piece_rate_bps"),
            commission_bps=_int_cell(row, "commission_bps"),
            certification=_text_cell(row, "certification"),
            certification_expires_on=_text_cell(
                row, "certification_expires_on"),
            insurance_expires_on=_text_cell(
                row, "insurance_expires_on"),
            notes=_text_cell(row, "notes"))["id"]
    if kind == "services":
        return service.add_service(
            _text_cell(row, "code"), _text_cell(row, "name"),
            category=_text_cell(row, "category") or "other",
            unit=_text_cell(row, "unit") or "job",
            price_cents=_int_cell(row, "price_cents"),
            turnaround_days=_int_cell(row, "turnaround_days"),
            notes=_text_cell(row, "notes"))["id"]
    if kind == "inventory":
        return service.add_inventory_item(
            _text_cell(row, "sku"), _text_cell(row, "name"),
            category=_text_cell(row, "category") or "other",
            unit=_text_cell(row, "unit") or "piece",
            quantity=_int_cell(row, "quantity"),
            reorder_level=_int_cell(row, "reorder_level"),
            cost_cents=_int_cell(row, "cost_cents"),
            retail_price_cents=_int_cell(row, "retail_price_cents"),
            supplier=_text_cell(row, "supplier"),
            notes=_text_cell(row, "notes"))["id"]
    if kind == "clocks":
        return service.add_clock(
            customer_id=_int_cell(row, "customer_id"),
            clock_type=_text_cell(row, "clock_type") or "longcase",
            maker=_text_cell(row, "maker"),
            circa_year=_int_cell(row, "circa_year"),
            movement_type=_text_cell(row, "movement_type")
            or "weight_driven",
            serial_markings=_text_cell(row, "serial_markings"),
            provenance_notes=_text_cell(row, "provenance_notes"),
            declared_value_cents=_int_cell(
                row, "declared_value_cents"),
            currency=_text_cell(row, "currency"),
            condition_grade=_text_cell(row, "condition_grade")
            or "unknown",
            condition_report=_text_cell(row, "condition_report"),
            photo_refs=_text_cell(row, "photo_refs"),
            status=_text_cell(row, "status") or "in_studio",
            insurance_expires_on=_text_cell(
                row, "insurance_expires_on"),
            notes=_text_cell(row, "notes"))["id"]
    if kind == "expenses":
        return service.add_expense(
            _text_cell(row, "category") or "other",
            _text_cell(row, "description"),
            _int_cell(row, "amount_cents"),
            currency=_text_cell(row, "currency"),
            spent_on=_text_cell(row, "spent_on"),
            notes=_text_cell(row, "notes"))["id"]
    raise ValidationError(f"unknown import kind {kind}")


# -- JSON backup / restore ------------------------------------------------------

def backup(service):
    tables = {}
    for table in TABLES:
        if table == "settings":
            continue
        tables[table] = service.store.all(table)
    return {"app": APP_MARKER, "schema_version": SCHEMA_VERSION,
            "exported_at": service._stamp(),
            "settings": service.settings(), "tables": tables}


def backup_json(service):
    return json.dumps(backup(service), indent=2, sort_keys=True)


def _fail(message):
    raise ValidationError(f"invalid backup: {message}")


def validate_backup(data):
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            _fail("not valid JSON")
    if not isinstance(data, dict):
        _fail("top level must be an object")
    # Never mutate the caller's dict: legacy-column filling
    # below writes into the tables, and a caller who
    # validates then restores the same dict must get the
    # same result both times.
    data = copy.deepcopy(data)
    unknown = set(data) - {"app", "schema_version", "exported_at",
                           "settings", "tables"}
    if unknown:
        _fail(f"unknown top-level fields: {sorted(unknown)}")
    if data.get("app") != APP_MARKER:
        _fail("this backup belongs to another application")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        _fail("schema_version must be an integer")
    if version > SCHEMA_VERSION:
        _fail("backup was written by a newer version")
    if version < 1:
        _fail("schema_version is too old")
    settings = data.get("settings")
    if not isinstance(settings, dict):
        _fail("settings must be an object")
    for key, value in settings.items():
        if key not in d.DEFAULT_SETTINGS:
            _fail(f"unknown setting {key}")
        if not isinstance(value, str):
            _fail(f"setting {key} must be text")
        from .services import _validate_setting
        try:
            _validate_setting(key, value)
        except ValidationError as exc:
            _fail(str(exc))
    tables = data.get("tables")
    if not isinstance(tables, dict):
        _fail("tables must be an object")
    expected = set(TABLES) - {"settings"}
    if set(tables) != expected:
        _fail("tables must contain exactly: "
              + ", ".join(sorted(expected)))
    ids_by_table = {}
    for table in TABLES:
        if table == "settings":
            continue
        rows = tables[table]
        if not isinstance(rows, list):
            _fail(f"table {table} must be a list")
        if len(rows) > 100000:
            _fail(f"table {table} is implausibly large")
        columns = TABLE_COLUMNS[table]
        legacy_extra = set()
        if version < 4:
            # Older backups predate the frozen/snapshot
            # columns; they are filled in below, after the
            # structural checks, then cross-validated.
            drop = set(_V4_COLUMNS.get(table, ()))
            if version < 3:
                drop |= set(_V3_COLUMNS.get(table, ()))
            if version < 2:
                drop |= set(_V2_COLUMNS.get(table, ()))
            columns = tuple(c for c in columns if c not in drop)
            # A newer column present in an older backup is
            # tolerated only because legacy filling below
            # overwrites it unconditionally; its carried
            # value is never trusted.
            legacy_extra = drop
        seen_ids = set()
        seen_unique = {c: set() for (t, c) in _UNIQUE_COLUMNS
                       if t == table}
        for row in rows:
            if not isinstance(row, dict):
                _fail(f"rows in {table} must be objects")
            if not set(columns) <= set(row) <= \
                    set(columns) | legacy_extra:
                _fail(f"row in {table} has wrong fields: "
                      f"{sorted(set(row) ^ set(columns))}")
            for column in columns:
                value = row[column]
                if isinstance(value, float):
                    if not math.isfinite(value):
                        _fail(f"{table}.{column} is not finite")
                    _fail(f"{table}.{column} must not be a float")
                if is_int_column(table, column):
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        _fail(f"{table}.{column} must be an integer")
                    if abs(value) > 10 ** 15:
                        _fail(f"{table}.{column} is implausibly "
                              "large")
                else:
                    if not isinstance(value, str):
                        _fail(f"{table}.{column} must be text")
                    if len(value) > 10000:
                        _fail(f"{table}.{column} is too long")
                enum = _ENUM_COLUMNS.get((table, column))
                if enum and value not in enum:
                    _fail(f"{table}.{column} has unknown value "
                          f"{value!r}")
            if "id" in columns:
                if row["id"] < 1 or row["id"] in seen_ids:
                    _fail(f"duplicate or invalid id in {table}")
                seen_ids.add(row["id"])
            for column, seen in seen_unique.items():
                if row[column] in seen:
                    _fail(f"duplicate {table}.{column} "
                          f"{row[column]!r}")
                seen.add(row[column])
            _validate_row_money(table, row)
        ids_by_table[table] = seen_ids
    # Dangling references.
    for (table, column), target in _REFERENCES.items():
        for row in tables[table]:
            value = row[column]
            if value == 0:
                if (table, column) in _REQUIRED_REFS:
                    _fail(f"{table}.{column} must reference a "
                          f"{target} row")
                continue
            if value not in ids_by_table[target]:
                _fail(f"{table}.{column}={value} references a "
                      f"missing {target} row")
    if version < 4:
        _fill_legacy_columns(tables, settings, version)
    exported_at = data.get("exported_at", "")
    if exported_at and not isinstance(exported_at, str):
        _fail("exported_at must be text")
    _validate_cross(tables, settings, version, exported_at)
    return data


# Columns added in schema v2 (frozen claim cap, supplementary
# totals, piece-pay snapshot, invoice total delta).
_V2_COLUMNS = {
    "jobs": ("supplementary_cents", "claim_cap_cents"),
    "retail_sales": ("supplementary_cents",),
    "assignments": ("piece_cents", "rework"),
    "invoices": ("total_delta_cents",),
}
# Schema v3 froze the claim-cap basis/multiplier and the
# declared-value currency, tracks the testing-period start,
# and records disposal write-offs.
_V3_COLUMNS = {
    "jobs": ("testing_started_on", "declared_currency",
             "claim_cap_basis_cents", "claim_cap_multiplier",
             "write_off_cents", "frozen_regulation_days",
             "frozen_rate_tolerance_sec",
             "frozen_max_beat_error_ms",
             "frozen_min_amplitude_deg"),
}
# Schema v4 freezes the disposal parameters on the job at
# disposal (notice period, free-storage days, minimum
# warnings), so later setting changes cannot invalidate a
# disposed job's own backup.
_V4_COLUMNS = {
    "jobs": ("frozen_disposal_after_days",
             "frozen_free_storage_days",
             "frozen_disposal_min_warnings"),
}


def _fill_legacy_columns(tables, settings, version):
    try:
        multiplier = int(settings.get(
            "claim_cap_multiplier",
            d.DEFAULT_SETTINGS["claim_cap_multiplier"]))
    except (TypeError, ValueError):
        multiplier = 10
    jobs = {j["id"]: j for j in tables["jobs"]}
    if version < 2:
        for job in tables["jobs"]:
            job["supplementary_cents"] = 0
            basis = max(0, job["total_cents"]
                        - job["storage_fee_cents"])
            by_total = basis * multiplier
            declared = job["declared_value_cents"]
            job["claim_cap_cents"] = (
                min(declared, by_total) if declared and by_total
                else declared or by_total)
        for sale in tables["retail_sales"]:
            sale["supplementary_cents"] = 0
        for assignment in tables["assignments"]:
            assignment["rework"] = 0
            job = jobs.get(assignment["job_id"])
            assignment["piece_cents"] = d.bps_of(
                job["total_cents"],
                assignment["piece_rate_bps"]) \
                if assignment["status"] == "done" and job else 0
    if version < 2:
        for invoice in tables["invoices"]:
            invoice["total_delta_cents"] = 0
    def setting_int(key):
        try:
            return int(settings.get(
                key, d.DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            return int(d.DEFAULT_SETTINGS[key])
    if version < 3:
        # v3 fills (grandfathered): the basis/multiplier are
        # the best reconstruction available, the declared
        # currency is taken as the job currency, the testing
        # start is unknown (regulation bound falls back to
        # intake), a disposed job's unpaid balance is its
        # recorded write-off, and a ready-or-later job's
        # frozen regulation thresholds are the settings the
        # backup itself carries (a zero-day requirement is
        # recorded as -2, never 0).
        for job in tables["jobs"]:
            job["testing_started_on"] = ""
            job["declared_currency"] = job["currency"]
            job["claim_cap_basis_cents"] = max(
                0, job["total_cents"] - job["storage_fee_cents"]
                - job["supplementary_cents"])
            job["claim_cap_multiplier"] = multiplier
            paid = sum(p["amount_cents"]
                       for p in tables["payments"]
                       if p["job_id"] == job["id"]) - sum(
                           r["amount_cents"]
                           for r in tables["refunds"]
                           if r["job_id"] == job["id"])
            job["write_off_cents"] = max(
                0, job["total_cents"] - paid) \
                if job["status"] == "disposed" else 0
            if job["status"] in ("ready", "unclaimed",
                                 "delivered", "disposed"):
                job["frozen_regulation_days"] = setting_int(
                    "regulation_min_test_days") or -2
                job["frozen_rate_tolerance_sec"] = setting_int(
                    "regulation_rate_tolerance_sec")
                job["frozen_max_beat_error_ms"] = setting_int(
                    "regulation_max_beat_error_ms")
                job["frozen_min_amplitude_deg"] = setting_int(
                    "regulation_min_amplitude_deg")
            else:
                job["frozen_regulation_days"] = -1
                job["frozen_rate_tolerance_sec"] = 0
                job["frozen_max_beat_error_ms"] = 0
                job["frozen_min_amplitude_deg"] = 0
    # v4 fills (grandfathered): a disposed job's frozen
    # disposal parameters are the settings the backup itself
    # carries; every other job is unfrozen (-1).
    for job in tables["jobs"]:
        if job["status"] == "disposed":
            job["frozen_disposal_after_days"] = setting_int(
                "disposal_after_days")
            job["frozen_free_storage_days"] = setting_int(
                "free_storage_days")
            job["frozen_disposal_min_warnings"] = setting_int(
                "disposal_min_warnings")
        else:
            job["frozen_disposal_after_days"] = -1
            job["frozen_free_storage_days"] = -1
            job["frozen_disposal_min_warnings"] = -1


def _validate_row_money(table, row):
    non_negative = {
        "customers": ("credit_limit_cents",
                      "account_balance_cents"),
        "staff": ("hourly_rate_cents",),
        "service_catalog": ("price_cents",),
        "inventory_items": ("quantity", "reorder_level",
                            "cost_cents", "retail_price_cents"),
        "clocks": ("declared_value_cents",),
        "appraisals": ("appraised_value_cents",),
        "jobs": ("subtotal_cents", "discount_cents",
                 "storage_fee_cents", "total_cents",
                 "estimate_cents", "approved_estimate_cents",
                 "deposit_due_cents", "declared_value_cents",
                 "claim_cap_basis_cents", "write_off_cents"),
        "job_lines": ("quantity", "unit_price_cents",
                      "line_total_cents"),
        "payments": ("amount_cents",),
        "refunds": ("amount_cents",),
        "payouts": ("amount_cents",),
        "gift_cards": ("initial_cents", "balance_cents"),
        "claims": ("claimed_cents", "approved_cents", "paid_cents",
                   "cap_cents", "frozen_declared_cents"),
        "retail_sales": ("subtotal_cents", "discount_cents",
                         "total_cents"),
        "retail_sale_lines": ("quantity", "unit_price_cents",
                              "line_total_cents",
                              "returned_quantity", "refunded_cents"),
        "expenses": ("amount_cents",),
        "shifts": ("minutes", "hourly_rate_cents"),
        "assignments": ("minutes",),
        "regulation_logs": ("beat_error_ms", "amplitude_deg"),
    }
    for column in non_negative.get(table, ()):
        if column in row and row[column] < 0:
            _fail(f"{table}.{column} must not be negative")
    positive = {
        "payments": ("amount_cents",), "refunds": ("amount_cents",),
        "payouts": ("amount_cents",), "expenses": ("amount_cents",),
        "gift_cards": ("initial_cents",),
        "claims": ("claimed_cents",),
        "appraisals": ("appraised_value_cents",),
        "job_lines": ("quantity",),
        "retail_sale_lines": ("quantity",),
    }
    for column in positive.get(table, ()):
        if row[column] < 1:
            _fail(f"{table}.{column} must be positive")
    bps_columns = {
        "staff": ("piece_rate_bps", "commission_bps"),
        "assignments": ("piece_rate_bps",),
        "payments": ("commission_bps",),
        "invoices": ("vat_bps",),
    }
    for column in bps_columns.get(table, ()):
        if not 0 <= row[column] <= 10000:
            _fail(f"{table}.{column} is out of range")
    for column in ("discount_bps",):
        if column in row and not 0 <= row[column] <= \
                d.MAX_DISCOUNT_BPS:
            _fail(f"{table}.{column} is out of range")
    if table == "claims" and row["paid_cents"] > \
            row["approved_cents"]:
        _fail("claim paid exceeds approved")

_CURRENCY_COLUMNS = {
    "clocks": ("currency",), "appraisals": ("currency",),
    "jobs": ("currency",), "payments": ("currency",),
    "refunds": ("currency",), "payouts": ("currency",),
    "invoices": ("currency",), "retail_sales": ("currency",),
    "gift_cards": ("currency",), "claims": ("currency",),
    "expenses": ("currency",), "shifts": ("currency",),
}
_DATE_COLUMNS = {
    "staff": ("certification_expires_on", "insurance_expires_on"),
    "clocks": ("insurance_expires_on",),
    "appraisals": ("appraised_on", "expires_on"),
    "jobs": ("intake_on", "promised_on", "ready_on",
             "delivered_on", "cancelled_on", "disposed_on",
             "storage_assessed_through", "testing_started_on"),
    "regulation_logs": ("logged_on",),
    "invoices": ("issued_on",),
    "gift_cards": ("issued_on", "expires_on"),
    "expenses": ("spent_on",),
}
_REQUIRED_DATES = {("appraisals", "appraised_on"),
                   ("jobs", "intake_on"),
                   ("regulation_logs", "logged_on"),
                   ("invoices", "issued_on"),
                   ("gift_cards", "issued_on"),
                   ("gift_cards", "expires_on"),
                   ("expenses", "spent_on")}
_TIMESTAMP_COLUMNS = {
    "customers": ("created_at",), "staff": ("created_at",),
    "service_catalog": ("created_at",),
    "inventory_items": ("created_at",),
    "stock_moves": ("created_at",), "clocks": ("created_at",),
    "appraisals": ("created_at",), "jobs": ("created_at",),
    "job_lines": ("created_at",),
    "regulation_logs": ("created_at",),
    "assignments": ("started_at", "finished_at", "created_at"),
    "shifts": ("starts_at", "ends_at", "deleted_at", "created_at"),
    "warnings": ("created_at",), "payments": ("created_at",),
    "refunds": ("created_at",), "payouts": ("created_at",),
    "invoices": ("created_at",), "retail_sales": ("created_at",),
    "gift_cards": ("created_at",),
    "gift_card_ledger": ("created_at",),
    "claims": ("created_at", "resolved_at"),
    "expenses": ("deleted_at", "created_at"),
    "idempotency_keys": ("created_at",),
}
_REQUIRED_TEXT = {
    "customers": ("name",), "staff": ("name",),
    "service_catalog": ("code", "name"),
    "inventory_items": ("sku", "name"),
    "clocks": ("tag_code",), "jobs": ("ticket_number",),
    "job_lines": ("description",), "invoices": ("number",),
    "invoice_lines": ("description",),
    "retail_sale_lines": ("description",),
    "gift_cards": ("code",), "expenses": ("description",),
    "counters": ("name",),
    "idempotency_keys": ("key", "operation", "fingerprint"),
    "retired_identifiers": ("kind", "value"),
}
_ACTIVE_TABLES = ("customers", "staff", "service_catalog",
                  "inventory_items", "clocks")


def _exact_shares(weights, total):
    weight_sum = sum(weights)
    if weight_sum == 0:
        shares = [0] * len(weights)
        if shares:
            shares[0] = total
        return shares
    shares, remainders = [], []
    for index, weight in enumerate(weights):
        exact = total * weight
        shares.append(exact // weight_sum)
        remainders.append((exact % weight_sum, index))
    leftover = total - sum(shares)
    for _, index in sorted(remainders, reverse=True)[:leftover]:
        shares[index] += 1
    return shares


def _validate_cross(tables, settings, version, exported_at=""):
    """Recompute every derived amount and cross-field invariant.

    A backup whose totals, ledgers or balances do not reconcile
    with its own lines/payments/ledger rows is tampered or
    corrupt and is rejected before anything is written.
    """
    import re as _re
    from datetime import timedelta as _td

    shop_currency = settings.get("currency",
                                 d.DEFAULT_SETTINGS["currency"])
    # Dates in a backup cannot postdate the backup itself
    # (one day of timezone/clock tolerance). A legit backup
    # restored later still validates: the bound is the
    # backup's own timestamp, not today.
    reference_day = None
    if exported_at:
        try:
            reference_day = d.parse_timestamp(
                exported_at, "exported_at").date()
        except ValidationError:
            _fail("exported_at is not a timestamp")

    def setting_int(key):
        try:
            return int(settings.get(key, d.DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            return int(d.DEFAULT_SETTINGS[key])
    by_id = {t: {r["id"]: r for r in tables[t]}
             for t in tables if tables[t] and "id" in tables[t][0]}
    for table in tables:
        by_id.setdefault(table, {r["id"]: r for r in tables[table]
                                 if "id" in r})

    def rows(table):
        return tables[table]

    def total(table, field, **where):
        return sum(r[field] for r in tables[table]
                   if all(r[k] == v for k, v in where.items()))

    # -- generic field semantics ------------------------------------
    for table, columns in _CURRENCY_COLUMNS.items():
        for row in rows(table):
            for column in columns:
                if row[column] not in d.ISO_CURRENCIES:
                    _fail(f"{table}.{column} is not an ISO "
                          f"currency code: {row[column]!r}")
    for table, columns in _DATE_COLUMNS.items():
        for row in rows(table):
            for column in columns:
                value = row[column]
                if not value:
                    if (table, column) in _REQUIRED_DATES:
                        _fail(f"{table}.{column} is required")
                    continue
                try:
                    d.parse_date(value, column)
                except ValidationError:
                    _fail(f"{table}.{column} is not a date: "
                          f"{value!r}")
    for table, columns in _TIMESTAMP_COLUMNS.items():
        for row in rows(table):
            for column in columns:
                if row[column]:
                    try:
                        d.parse_timestamp(row[column], column)
                    except ValidationError:
                        _fail(f"{table}.{column} is not a "
                              f"timestamp: {row[column]!r}")
                elif column == "created_at":
                    _fail(f"{table}.created_at is required")
    # Nothing in a backup can have been created after the
    # backup was exported (one day of tolerance).
    if reference_day:
        for table, columns in _TIMESTAMP_COLUMNS.items():
            if "created_at" not in columns:
                continue
            for row in rows(table):
                if d.parse_timestamp(row["created_at"]).date() > \
                        reference_day + _td(days=1):
                    _fail(f"{table}.created_at postdates the "
                          "backup")
        for table, column in (("invoices", "issued_on"),
                              ("gift_cards", "issued_on"),
                              ("expenses", "spent_on"),
                              ("appraisals", "appraised_on")):
            for row in rows(table):
                if row[column] and d.parse_date(row[column]) > \
                        reference_day + _td(days=1):
                    _fail(f"{table}.{column} postdates the "
                          "backup")
    for table, columns in _REQUIRED_TEXT.items():
        for row in rows(table):
            for column in columns:
                if not row[column].strip():
                    _fail(f"{table}.{column} must not be empty")
    for table in _ACTIVE_TABLES:
        for row in rows(table):
            if row["active"] not in (0, 1):
                _fail(f"{table}.active must be 0 or 1")
    for name, table, column in (
            ("counter", "counters", "name"),
            ("idempotency key", "idempotency_keys", "key")):
        seen = set()
        for row in rows(table):
            if row[column] in seen:
                _fail(f"duplicate {name} {row[column]!r}")
            seen.add(row[column])
    for row in rows("counters"):
        if row["value"] < 0:
            _fail("counters.value must not be negative")
    seen_retired = set()
    for row in rows("retired_identifiers"):
        key = (row["kind"], row["value"])
        if key in seen_retired:
            _fail("duplicate retired identifier")
        seen_retired.add(key)

    # -- customers ----------------------------------------------------
    seen_email = set()
    seen_phones = []
    for customer in rows("customers"):
        try:
            d.validate_email(customer["email"])
            d.validate_phone(customer["phone"])
        except ValidationError as exc:
            _fail(f"customers: {exc}")
        if not customer["phone"] and not customer["email"]:
            _fail("customer needs a phone number or an email")
        if customer["account_balance_cents"] > \
                customer["credit_limit_cents"]:
            _fail("account balance exceeds the credit limit")
        if customer["active"]:
            email = customer["email"].lower()
            if email and email in seen_email:
                _fail("duplicate active customer email")
            if customer["phone"] and any(
                    d.phones_match(customer["phone"], other)
                    for other in seen_phones):
                _fail("duplicate active customer phone")
            seen_email.add(email)
            if customer["phone"]:
                seen_phones.append(customer["phone"])

    # -- clocks ---------------------------------------------------------
    seen_serial = set()
    for clock in rows("clocks"):
        if clock["circa_year"] and not 1200 <= \
                clock["circa_year"] <= 2100:
            _fail("clocks.circa_year is out of range")
        try:
            d.validate_photo_refs(clock["photo_refs"])
        except ValidationError as exc:
            _fail(f"clocks: {exc}")
        if clock["customer_id"] and clock["status"] == "for_sale":
            _fail("a customer-owned clock cannot be for_sale")
        if clock["status"] in ("sold", "for_sale", "disposed",
                               "lost") and any(
                j["clock_id"] == clock["id"]
                and j["status"] in d.ACTIVE_JOB_STATUSES
                for j in rows("jobs")):
            _fail(f"{clock['status']} clock has an open job")
        serial = d.normalize_serial(clock["serial_markings"])
        if clock["active"] and serial:
            if serial in seen_serial:
                _fail("duplicate active clock serial marking")
            seen_serial.add(serial)

    # -- inventory / stock ledger --------------------------------------
    for item in rows("inventory_items"):
        balance = 0
        for move in sorted((m for m in rows("stock_moves")
                            if m["item_id"] == item["id"]),
                           key=lambda m: m["id"]):
            if move["delta"] == 0:
                _fail("stock move delta must not be zero")
            balance += move["delta"]
            if balance < 0 or move["balance_after"] != balance:
                _fail("stock ledger does not reconcile")
        if balance != item["quantity"]:
            _fail("inventory quantity does not match stock ledger")

    # -- jobs and lines --------------------------------------------------
    for job in rows("jobs"):
        lines = [l for l in rows("job_lines")
                 if l["job_id"] == job["id"]]
        if not lines:
            _fail("job has no lines")
        for line in lines:
            if line["line_total_cents"] != \
                    line["quantity"] * line["unit_price_cents"]:
                _fail("job line total does not reconcile")
        subtotal = sum(l["line_total_cents"] for l in lines)
        if job["subtotal_cents"] != subtotal:
            _fail("job subtotal does not match its lines")
        if job["discount_bps"]:
            if job["discount_cents"] != d.bps_of(
                    subtotal, job["discount_bps"]):
                _fail("job discount does not match discount_bps")
        if job["discount_cents"] > subtotal:
            _fail("job discount exceeds the subtotal")
        if subtotal and job["discount_cents"] * 10000 > \
                subtotal * d.MAX_DISCOUNT_BPS:
            _fail("job discount exceeds the maximum share")
        if job["total_cents"] != subtotal - job["discount_cents"] \
                + job["storage_fee_cents"] \
                + job["supplementary_cents"]:
            _fail("job total does not reconcile with lines, "
                  "discount, storage and supplementary charges")
        if job["estimate_approved"] not in (0, 1):
            _fail("jobs.estimate_approved must be 0 or 1")
        if not 0 <= job["deposit_percent"] <= 100:
            _fail("jobs.deposit_percent is out of range")
        if job["estimate_approved"]:
            if job["approved_estimate_cents"] < 1:
                _fail("approved estimate must be positive")
            if job["deposit_due_cents"] != d.percent_of(
                    job["approved_estimate_cents"],
                    job["deposit_percent"]):
                _fail("deposit due does not reconcile")
        elif job["approved_estimate_cents"] or \
                job["deposit_due_cents"]:
            _fail("unapproved job carries an approved estimate")
        if job["declared_value_cents"] and \
                job["claim_cap_cents"] > \
                job["declared_value_cents"]:
            _fail("claim cap exceeds the frozen declared value")
        if not 0 <= job["claim_cap_multiplier"] <= 100:
            _fail("claim cap multiplier is out of range")
        if job["declared_currency"] not in d.ISO_CURRENCIES:
            _fail("declared currency is not an ISO code")
        if job["declared_value_cents"] and \
                job["declared_currency"] != job["currency"]:
            _fail("declared value currency does not match "
                  "the job currency")
        if version >= 3:
            # The cap was frozen at intake from the declared
            # value, the initial total (basis) and the
            # multiplier then in force; recompute it exactly
            # so an edited-up cap cannot restore. (Older
            # backups are grandfathered to the bound above:
            # their basis/multiplier were reconstructed.)
            by_total = job["claim_cap_basis_cents"] * \
                job["claim_cap_multiplier"]
            declared = job["declared_value_cents"]
            expected_cap = (
                min(declared, by_total) if declared and by_total
                else declared or by_total)
            if job["claim_cap_cents"] != expected_cap:
                _fail("claim cap does not recompute from the "
                      "frozen declared value, basis and "
                      "multiplier")
        if job["claim_cap_cents"] < 0 or job["rework_count"] < 0:
            _fail("job counters must not be negative")
        if job["status"] in ("ready", "unclaimed", "delivered",
                             "disposed") and not job["ready_on"]:
            _fail(f"{job['status']} job has no ready_on date")
        if job["status"] == "delivered" and \
                not job["delivered_on"]:
            _fail("delivered job has no delivered_on date")
        if job["status"] == "cancelled" and \
                not job["cancelled_on"]:
            _fail("cancelled job has no cancelled_on date")
        if job["status"] == "disposed" and not job["disposed_on"]:
            _fail("disposed job has no disposed_on date")
        if job["hold_from"] and job["hold_from"] not in \
                d.HOLDABLE_STATUSES:
            _fail("jobs.hold_from is not a holdable status")
        if job["status"] == "on_hold" and not job["hold_from"]:
            _fail("held job does not record where it was held")
        clock_row = by_id["clocks"][job["clock_id"]]
        if clock_row["customer_id"] and \
                clock_row["customer_id"] != job["customer_id"]:
            _fail("job clock belongs to a different customer")
        if job["status"] in ("in_workshop", "testing", "ready",
                             "unclaimed", "delivered",
                             "disposed") and \
                not job["estimate_approved"]:
            _fail(f"{job['status']} job has no approved "
                  "estimate")
        # Date order and futurity (against the backup's own
        # timestamp, with a day of tolerance).
        intake = d.parse_date(job["intake_on"])
        created_day = d.parse_timestamp(
            job["created_at"]).date()
        if abs((intake - created_day).days) > 1:
            _fail("job intake date does not match its "
                  "creation timestamp")
        for field in ("intake_on", "testing_started_on",
                      "ready_on", "delivered_on", "cancelled_on",
                      "disposed_on", "storage_assessed_through"):
            if job[field] and reference_day and \
                    d.parse_date(job[field]) > \
                    reference_day + _td(days=1):
                _fail(f"jobs.{field} postdates the backup")
        if job["testing_started_on"] and \
                d.parse_date(job["testing_started_on"]) < intake:
            _fail("testing started before intake")
        if job["ready_on"]:
            if d.parse_date(job["ready_on"]) < intake:
                _fail("job was ready before intake")
            if job["testing_started_on"] and \
                    d.parse_date(job["ready_on"]) < \
                    d.parse_date(job["testing_started_on"]):
                _fail("job was ready before testing started")
        if job["delivered_on"] and job["ready_on"] and \
                d.parse_date(job["delivered_on"]) < \
                d.parse_date(job["ready_on"]):
            _fail("job was delivered before it was ready")
        if job["cancelled_on"] and \
                d.parse_date(job["cancelled_on"]) < intake:
            _fail("job was cancelled before intake")
        if job["disposed_on"] and job["ready_on"] and \
                d.parse_date(job["disposed_on"]) < \
                d.parse_date(job["ready_on"]):
            _fail("job was disposed before it was ready")
        if job["write_off_cents"] and \
                job["status"] != "disposed":
            _fail("only a disposed job carries a write-off")
        # Frozen regulation thresholds exist only once a job
        # has reached ready (they are frozen as it passes
        # the gate): -1 with zeroed companions before that,
        # and on a ready-or-later job either at least one
        # test day or -2, the recorded explicit zero-day
        # requirement. A frozen 0, or any frozen value on a
        # job that never reached ready, is tampering that
        # would bypass the gate after restore.
        frozen_days = job["frozen_regulation_days"]
        if job["status"] in ("ready", "unclaimed", "delivered",
                             "disposed"):
            if not (frozen_days == -2 or
                    1 <= frozen_days <= 365):
                _fail("ready-or-later job has no valid frozen "
                      "regulation test days")
            if not 0 <= job["frozen_rate_tolerance_sec"] <= \
                    86400 or \
                    not 0 <= job["frozen_max_beat_error_ms"] \
                    <= 100000 or \
                    not 0 <= job["frozen_min_amplitude_deg"] \
                    <= 360:
                _fail("frozen regulation thresholds out of "
                      "range")
        elif frozen_days != -1 or \
                job["frozen_rate_tolerance_sec"] or \
                job["frozen_max_beat_error_ms"] or \
                job["frozen_min_amplitude_deg"]:
            _fail("job that never reached ready carries "
                  "frozen regulation thresholds")
        # Frozen disposal parameters likewise exist only on
        # a disposed job, in the ranges the settings allow;
        # every other job is unfrozen (-1).
        frozen_disposal = (
            job["frozen_disposal_after_days"],
            job["frozen_free_storage_days"],
            job["frozen_disposal_min_warnings"])
        if job["status"] == "disposed":
            if not 1 <= frozen_disposal[0] <= 3650 or \
                    not 0 <= frozen_disposal[1] <= 3650 or \
                    not 1 <= frozen_disposal[2] <= 100:
                _fail("disposed job has no valid frozen "
                      "disposal parameters")
        elif frozen_disposal != (-1, -1, -1):
            _fail("job that was not disposed carries frozen "
                  "disposal parameters")

    # -- regulation logs --------------------------------------------------
    for log in rows("regulation_logs"):
        if not 0 <= log["beat_error_ms"] <= 100000 or \
                not 0 <= log["amplitude_deg"] <= 360 or \
                not -86400 <= log["rate_deviation_sec"] <= 86400:
            _fail("regulation reading is out of range")
        job = by_id["jobs"][log["job_id"]]
        earliest = d.parse_date(job["intake_on"])
        if version < 3:
            # Grandfathered: older versions allowed readings
            # backdated into the qualifying window.
            earliest -= _td(days=max(
                0, setting_int("regulation_min_test_days") - 1))
        # Readings logged in the workshop, or in an earlier
        # testing period before a rework loop restarted it,
        # are retained history: they predate the latest
        # testing_started_on and simply do not count toward
        # the gate (the ready-job coherence check below
        # only looks inside the qualifying window). Only a
        # reading before intake is impossible.
        if d.parse_date(log["logged_on"]) < earliest:
            _fail("regulation reading predates intake")
        if reference_day and d.parse_date(log["logged_on"]) > \
                reference_day + _td(days=1):
            _fail("regulation reading postdates the backup")

    # -- job status coherence ----------------------------------------------
    for job in rows("jobs"):
        net_paid = total("payments", "amount_cents",
                         job_id=job["id"]) - total(
                             "refunds", "amount_cents",
                             job_id=job["id"])
        gross_paid = total("payments", "amount_cents",
                           job_id=job["id"])
        if job["status"] in ("ready", "unclaimed", "delivered",
                             "disposed") and \
                job["kind"] in d.REGULATION_JOB_KINDS:
            frozen = job.get("frozen_regulation_days", -1)
            # -2 is a frozen explicit zero-day requirement;
            # frozen thresholds were already checked for
            # consistency with the job status above.
            min_days = max(0, frozen) if frozen >= -2 else \
                setting_int("regulation_min_test_days")
            if min_days:
                earliest = d.parse_date(job["intake_on"])
                if version < 3:
                    earliest -= _td(days=max(0, min_days - 1))
                elif job["testing_started_on"]:
                    earliest = max(earliest, d.parse_date(
                        job["testing_started_on"]))
                ready = d.parse_date(job["ready_on"])
                by_day = {}
                for log in rows("regulation_logs"):
                    if log["job_id"] != job["id"]:
                        continue
                    day = d.parse_date(log["logged_on"])
                    if earliest <= day <= ready:
                        by_day.setdefault(day, []).append(log)
                qualifying = 0
                if by_day:
                    expected = max(by_day)
                    while expected in by_day and \
                            qualifying < min_days:
                        tolerance = (
                            job["frozen_rate_tolerance_sec"]
                            if frozen >= 0 else setting_int(
                                "regulation_rate_tolerance_sec"))
                        max_beat = (
                            job["frozen_max_beat_error_ms"]
                            if frozen >= 0 else setting_int(
                                "regulation_max_beat_error_ms"))
                        min_amplitude = (
                            job["frozen_min_amplitude_deg"]
                            if frozen >= 0 else setting_int(
                                "regulation_min_amplitude_deg"))
                        if all(
                                abs(r["rate_deviation_sec"]) <=
                                tolerance
                                and r["beat_error_ms"] <= max_beat
                                and r["amplitude_deg"] >=
                                min_amplitude
                                for r in by_day[expected]):
                            qualifying += 1
                            expected -= _td(days=1)
                        else:
                            break
                if qualifying < min_days:
                    _fail(f"{job['status']} job has no "
                          "qualifying regulation run")
        if job["status"] == "delivered":
            # Delivery requires payment in full or on-account
            # (both are payments). Afterwards a refund, a
            # supplementary charge, or voiding a credit
            # invoice (which raises the total back up) can
            # legitimately reopen a receivable; what cannot
            # restore is a delivered job that was never paid
            # in full under any total it ever carried. Gross
            # payments must cover the current total adjusted
            # for live supplementary deltas (charges added
            # after delivery were not owed at delivery) and
            # voided credit deltas (the total was that much
            # lower while the credit stood).
            if version >= 2:
                live_supplementary = sum(
                    i["total_delta_cents"]
                    for i in rows("invoices")
                    if i["job_id"] == job["id"]
                    and i["kind"] == "supplementary"
                    and i["status"] != "void")
                voided_credits = sum(
                    i["total_delta_cents"]
                    for i in rows("invoices")
                    if i["job_id"] == job["id"]
                    and i["kind"] == "credit"
                    and i["status"] == "void")
                owed_at_delivery = job["total_cents"] \
                    - live_supplementary + voided_credits
                if gross_paid < owed_at_delivery:
                    _fail("delivered job was never paid in "
                          "full")
            elif net_paid < job["total_cents"] and \
                    gross_paid < job["total_cents"]:
                _fail("delivered job was never paid in full")
        if job["status"] == "cancelled":
            if net_paid != 0:
                _fail("cancelled job still holds money")
            if any(i["status"] != "void"
                   for i in rows("invoices")
                   if i["job_id"] == job["id"]):
                _fail("cancelled job keeps a live invoice")
            if any(c["status"] in ("open", "investigating",
                                   "approved")
                   for c in rows("claims")
                   if c["job_id"] == job["id"]):
                _fail("cancelled job has an open claim")
        if job["status"] == "disposed" and version >= 3:
            if net_paid + job["write_off_cents"] < \
                    job["total_cents"]:
                _fail("disposed job has an unwritten-off "
                      "balance")
            ready = d.parse_date(job["ready_on"])
            # Judged against the parameters frozen at
            # disposal, never the current settings, so
            # raising a disposal setting afterwards cannot
            # invalidate the job's own backup.
            free_until = ready + _td(
                days=job["frozen_free_storage_days"])
            shop_tz = d.shop_timezone(
                settings.get("timezone", "UTC"))
            warning_days = sorted(
                day for day in (
                    d.parse_timestamp(w["created_at"])
                    .astimezone(shop_tz).date()
                    for w in rows("warnings")
                    if w["job_id"] == job["id"])
                if day > free_until)
            if len(warning_days) < \
                    job["frozen_disposal_min_warnings"]:
                _fail("disposed job lacks qualifying warnings")
            disposed = d.parse_date(job["disposed_on"])
            if warning_days and disposed < warning_days[-1] + \
                    _td(days=d.DISPOSAL_FINAL_WARNING_DAYS):
                _fail("disposal followed the final warning "
                      "too soon")
            if disposed < ready + _td(
                    days=job["frozen_disposal_after_days"]):
                _fail("disposal before the notice period ended")

    # -- assignments / shifts ---------------------------------------------
    done_stages = set()
    open_stages = set()
    for assignment in sorted(rows("assignments"),
                             key=lambda a: a["id"]):
        if assignment["status"] in ("assigned", "in_progress") \
                and not assignment["rework"]:
            key = (assignment["job_id"], assignment["stage"])
            if version >= 3 and key in open_stages:
                _fail("stage assigned twice in parallel "
                      "without rework")
            open_stages.add(key)
        for field in ("started_at", "finished_at"):
            if assignment[field] and reference_day and \
                    d.parse_timestamp(assignment[field]).date() \
                    > reference_day + _td(days=1):
                _fail("assignment timestamp postdates the "
                      "backup")
        if assignment["rework"] not in (0, 1):
            _fail("assignments.rework must be 0 or 1")
        if assignment["status"] == "done":
            if not assignment["started_at"] or \
                    not assignment["finished_at"]:
                _fail("done assignment lacks start/finish times")
            if assignment["piece_cents"] < 0:
                _fail("piece_cents must not be negative")
            started = d.parse_timestamp(assignment["started_at"])
            finished = d.parse_timestamp(
                assignment["finished_at"])
            if finished < started or assignment["minutes"] != \
                    int((finished - started).total_seconds()
                        // 60):
                _fail("assignment minutes do not reconcile")
            key = (assignment["job_id"], assignment["stage"])
            if version >= 2 and key in done_stages and \
                    not assignment["rework"]:
                _fail("stage done twice without rework")
            done_stages.add(key)
        elif assignment["piece_cents"]:
            _fail("unfinished assignment carries piece pay")
    for shift in rows("shifts"):
        start = d.parse_timestamp(shift["starts_at"])
        end = d.parse_timestamp(shift["ends_at"])
        if end <= start:
            _fail("shift must end after it starts")
        minutes = int((end - start).total_seconds() // 60)
        if shift["minutes"] != minutes or minutes > 24 * 60:
            _fail("shift minutes do not reconcile")

    # -- retail sales --------------------------------------------------------
    for sale in rows("retail_sales"):
        lines = sorted((l for l in rows("retail_sale_lines")
                        if l["sale_id"] == sale["id"]),
                       key=lambda l: l["id"])
        if not lines:
            _fail("retail sale has no lines")
        for line in lines:
            if line["line_total_cents"] != \
                    line["quantity"] * line["unit_price_cents"]:
                _fail("retail line total does not reconcile")
            if line["returned_quantity"] > line["quantity"]:
                _fail("returned quantity exceeds sold quantity")
            if line["clock_id"] and line["quantity"] != 1:
                _fail("a clock sale line must be one unit")
        subtotal = sum(l["line_total_cents"] for l in lines)
        if sale["subtotal_cents"] != subtotal:
            _fail("retail subtotal does not match its lines")
        if sale["discount_bps"] and sale["discount_cents"] != \
                d.bps_of(subtotal, sale["discount_bps"]):
            _fail("retail discount does not match discount_bps")
        if sale["discount_cents"] > subtotal:
            _fail("retail discount exceeds the subtotal")
        if sale["total_cents"] != subtotal \
                - sale["discount_cents"] \
                + sale["supplementary_cents"]:
            _fail("retail total does not reconcile")
        base_total = subtotal - sale["discount_cents"]
        shares = _exact_shares(
            [l["line_total_cents"] for l in lines], base_total)
        for line, share in zip(lines, shares):
            if line["refunded_cents"] > share:
                _fail("line refund exceeds its discounted share")
        refunded = total("refunds", "amount_cents",
                         retail_sale_id=sale["id"])
        if sum(l["refunded_cents"] for l in lines) != refunded:
            _fail("retail refunds do not match line refunds")
        if all(l["returned_quantity"] == l["quantity"]
               for l in lines):
            expected = "returned"
        elif any(l["returned_quantity"] for l in lines):
            expected = "partially_returned"
        else:
            expected = "completed"
        if sale["status"] != expected:
            _fail("retail sale status does not match returns")

    # -- payments / refunds ---------------------------------------------------
    for payment in rows("payments"):
        kind = payment["kind"]
        if kind in ("deposit", "payment"):
            if not payment["job_id"] or payment["retail_sale_id"]:
                _fail("job payment must reference exactly one job")
            job = by_id["jobs"][payment["job_id"]]
            if payment["currency"] != job["currency"] or \
                    payment["customer_id"] != job["customer_id"]:
                _fail("job payment currency/customer mismatch")
        elif kind == "retail":
            if not payment["retail_sale_id"] or payment["job_id"]:
                _fail("retail payment must reference one sale")
            sale = by_id["retail_sales"][payment["retail_sale_id"]]
            if payment["currency"] != sale["currency"]:
                _fail("retail payment currency mismatch")
        elif kind == "account_settlement":
            if not payment["customer_id"] or payment["job_id"] \
                    or payment["retail_sale_id"]:
                _fail("settlement must reference one customer")
            if payment["currency"] != shop_currency:
                _fail("settlement currency is not the shop "
                      "currency")
        elif kind == "gift_card_sale":
            if not payment["gift_card_id"]:
                _fail("gift card sale must reference a card")
            card = by_id["gift_cards"][payment["gift_card_id"]]
            if payment["currency"] != card["currency"]:
                _fail("gift card sale currency mismatch")
        if payment["method"] == "gift_card":
            if not payment["gift_card_id"]:
                _fail("gift card payment needs a gift card")
            card = by_id["gift_cards"][payment["gift_card_id"]]
            if card["currency"] != payment["currency"]:
                _fail("gift card payment currency mismatch")
        if payment["method"] == "account" and \
                payment["currency"] != shop_currency:
            _fail("on-account charge is not in the shop currency")
        refunded = total("refunds", "amount_cents",
                         payment_id=payment["id"])
        if refunded > payment["amount_cents"]:
            _fail("refunds exceed the original payment")
    for refund in rows("refunds"):
        payment = by_id["payments"][refund["payment_id"]]
        # A refund normally returns by the original tender.
        # The one recorded exception is a retail return
        # whose original tender can no longer take the
        # money -- a gift card since expired/cancelled, or
        # an account charge already settled -- rerouted to
        # a cash/card/bank/other tender (split legs are
        # separate refund rows). Any other method change
        # does not match its payment.
        rerouted = payment["method"] in ("gift_card",
                                         "account") and \
            refund["method"] in ("cash", "card",
                                 "bank_transfer", "other") and \
            refund["retail_sale_id"]
        if refund["currency"] != payment["currency"] or \
                (refund["method"] != payment["method"]
                 and not rerouted) or \
                refund["job_id"] != payment["job_id"] or \
                refund["retail_sale_id"] != \
                payment["retail_sale_id"]:
            _fail("refund does not match its payment")
    for job in rows("jobs"):
        net_paid = total("payments", "amount_cents",
                         job_id=job["id"]) - total(
                             "refunds", "amount_cents",
                             job_id=job["id"])
        credits = sum(-i["gross_cents"] for i in rows("invoices")
                      if i["job_id"] == job["id"]
                      and i["kind"] == "credit"
                      and i["status"] != "void")
        # A credit below the amount paid strands a refund
        # owed; current backups must have refunded first.
        # (Grandfathered for older backups.)
        ceiling = job["total_cents"] if version >= 3 else \
            job["total_cents"] + credits
        if net_paid < 0 or net_paid > ceiling:
            _fail("job payments exceed the job total")
    for sale in rows("retail_sales"):
        net_paid = total("payments", "amount_cents",
                         retail_sale_id=sale["id"]) - total(
                             "refunds", "amount_cents",
                             retail_sale_id=sale["id"])
        credits = sum(-i["gross_cents"] for i in rows("invoices")
                      if i["retail_sale_id"] == sale["id"]
                      and i["kind"] == "credit"
                      and i["status"] != "void")
        if net_paid < 0 or net_paid > sale["total_cents"] + credits:
            _fail("retail payments exceed the sale total")
    # On-account ledger per customer.
    for customer in rows("customers"):
        balance = 0
        for payment in rows("payments"):
            if payment["customer_id"] != customer["id"]:
                continue
            if payment["method"] == "account":
                balance += payment["amount_cents"]
            if payment["kind"] == "account_settlement":
                balance -= payment["amount_cents"]
        for refund in rows("refunds"):
            if refund["method"] != "account":
                continue
            payment = by_id["payments"][refund["payment_id"]]
            if payment["customer_id"] == customer["id"]:
                balance -= refund["amount_cents"]
        if balance != customer["account_balance_cents"]:
            _fail("account balance does not match its ledger")

    # -- gift cards -------------------------------------------------------------
    for card in rows("gift_cards"):
        if d.parse_date(card["expires_on"]) <= \
                d.parse_date(card["issued_on"]):
            _fail("gift card expiry must follow its issue date")
        ledger = sorted((e for e in rows("gift_card_ledger")
                         if e["gift_card_id"] == card["id"]),
                        key=lambda e: e["id"])
        if not ledger or ledger[0]["kind"] != "issue" or \
                ledger[0]["delta_cents"] != card["initial_cents"]:
            _fail("gift card ledger lacks its issue entry")
        balance = 0
        for entry in ledger:
            balance += entry["delta_cents"]
            if balance < 0 or \
                    entry["balance_after_cents"] != balance:
                _fail("gift card ledger does not reconcile")
        if balance != card["balance_cents"]:
            _fail("gift card balance does not match its ledger")
        if card["status"] in ("cancelled", "expired", "redeemed") \
                and card["balance_cents"] != 0:
            _fail(f"{card['status']} gift card holds a balance")
        if card["status"] == "active" and \
                card["balance_cents"] == 0:
            _fail("active gift card has no balance")
        sold = sum(p["amount_cents"] for p in rows("payments")
                   if p["kind"] == "gift_card_sale"
                   and p["gift_card_id"] == card["id"])
        if sold != card["initial_cents"]:
            _fail("gift card sale payment does not match the card")
        # The ledger must reconcile with the money records,
        # not just with itself: deleting a redeem row and
        # restoring the balance would otherwise let the card
        # spend twice after restore.
        redeem_ledger = {}
        for entry in ledger:
            if entry["kind"] == "redeem":
                if entry["delta_cents"] >= 0:
                    _fail("redeem ledger entry is not a debit")
                key = (entry["job_id"], entry["retail_sale_id"])
                redeem_ledger[key] = redeem_ledger.get(key, 0) \
                    - entry["delta_cents"]
            elif entry["kind"] in ("issue", "refund"):
                if entry["delta_cents"] <= 0:
                    _fail(f"{entry['kind']} ledger entry is "
                          "not a credit")
            elif entry["kind"] in ("expire", "cancel"):
                if entry["delta_cents"] > 0 or \
                        entry["balance_after_cents"] != 0:
                    _fail(f"{entry['kind']} ledger entry does "
                          "not zero the card")
            elif entry["kind"] == "adjust" and \
                    not entry["notes"].strip():
                _fail("adjust ledger entry lacks a reason")
        redeem_payments = {}
        for payment in rows("payments"):
            if payment["method"] == "gift_card" and \
                    payment["gift_card_id"] == card["id"]:
                key = (payment["job_id"],
                       payment["retail_sale_id"])
                redeem_payments[key] = \
                    redeem_payments.get(key, 0) \
                    + payment["amount_cents"]
        if redeem_ledger != redeem_payments:
            _fail("gift card redemptions do not match its "
                  "payments")
        issue_entries = [e for e in ledger
                         if e["kind"] == "issue"]
        if len(issue_entries) != 1:
            _fail("gift card ledger must have one issue entry")
        terminal = [e for e in ledger
                    if e["kind"] in ("expire", "cancel")]
        if card["status"] in ("expired", "cancelled"):
            if len(terminal) != 1 or \
                    terminal[0]["kind"] != (
                        "expire" if card["status"] == "expired"
                        else "cancel"):
                _fail("gift card status does not match its "
                      "ledger")
        elif terminal:
            _fail("live gift card has a terminal ledger entry")
        cancel_payouts = sum(p["amount_cents"]
                             for p in rows("payouts")
                             if p["kind"] == "gift_card_refund"
                             and p["gift_card_id"] == card["id"])
        cancelled = -sum(e["delta_cents"] for e in ledger
                         if e["kind"] == "cancel")
        if cancel_payouts != cancelled:
            _fail("gift card cancellation payout mismatch")

    # Gift-card refund credits (which may land on a different
    # live card than the one redeemed) must match gift-card
    # refunds in total and per job/sale.
    refund_ledger, refund_records = {}, {}
    for entry in rows("gift_card_ledger"):
        if entry["kind"] == "refund":
            key = (entry["job_id"], entry["retail_sale_id"])
            refund_ledger[key] = refund_ledger.get(key, 0) \
                + entry["delta_cents"]
    for refund in rows("refunds"):
        if refund["method"] == "gift_card":
            key = (refund["job_id"], refund["retail_sale_id"])
            refund_records[key] = refund_records.get(key, 0) \
                + refund["amount_cents"]
    if refund_ledger != refund_records:
        _fail("gift card refund credits do not match refunds")

    # -- invoices -----------------------------------------------------------------
    for invoice in rows("invoices"):
        if invoice["net_cents"] + invoice["vat_cents"] != \
                invoice["gross_cents"]:
            _fail("invoice net + VAT does not equal gross")
        vat_bps = invoice["vat_bps"]
        gross = invoice["gross_cents"]
        if gross >= 0:
            net = (gross * 10000 * 2 + (10000 + vat_bps)) \
                // (2 * (10000 + vat_bps)) if vat_bps else gross
        else:
            net = -(((-gross) * 10000 * 2 + (10000 + vat_bps))
                    // (2 * (10000 + vat_bps))) if vat_bps \
                else gross
        if invoice["net_cents"] != net:
            _fail("invoice net does not reconcile with VAT rate")
        lines = [l for l in rows("invoice_lines")
                 if l["invoice_id"] == invoice["id"]]
        if not lines:
            _fail("invoice has no lines")
        for line in lines:
            if line["quantity"] < 1 or \
                    line["line_total_cents"] != \
                    line["quantity"] * line["unit_price_cents"]:
                _fail("invoice line total does not reconcile")
        if sum(l["line_total_cents"] for l in lines) != gross:
            _fail("invoice lines do not sum to the gross")
        if invoice["kind"] == "standard" and gross < 0:
            _fail("standard invoice gross must not be negative")
        if invoice["kind"] == "supplementary" and gross <= 0:
            _fail("supplementary invoice must be positive")
        if invoice["kind"] == "credit" and gross >= 0:
            _fail("credit invoice must be negative")
        if bool(invoice["job_id"]) == \
                bool(invoice["retail_sale_id"]):
            _fail("invoice must reference exactly one job or sale")
        if invoice["job_id"]:
            job = by_id["jobs"][invoice["job_id"]]
            if invoice["currency"] != job["currency"] or \
                    invoice["customer_id"] != job["customer_id"]:
                _fail("invoice currency/customer mismatch")
        else:
            sale = by_id["retail_sales"][invoice["retail_sale_id"]]
            if invoice["currency"] != sale["currency"]:
                _fail("invoice currency mismatch")
        delta = invoice["total_delta_cents"]
        if invoice["kind"] == "standard" and delta != 0:
            _fail("standard invoice carries a total delta")
        if invoice["kind"] == "credit" and \
                delta not in (gross, 0):
            _fail("credit invoice delta does not match its gross")
        if invoice["kind"] == "supplementary" and \
                delta not in (0, gross):
            _fail("supplementary delta does not match its gross")
        if invoice["kind"] in ("supplementary", "credit"):
            parent = by_id["invoices"].get(
                invoice["parent_invoice_id"])
            if parent is None or parent["kind"] != "standard":
                _fail("child invoice parent is not a standard "
                      "invoice")
            if invoice["status"] != "void" and \
                    parent["status"] == "void":
                _fail("live child invoice on a void parent")
            for field in ("job_id", "retail_sale_id",
                          "customer_id", "currency"):
                if invoice[field] != parent[field]:
                    _fail("child invoice does not match its parent")
        elif invoice["parent_invoice_id"]:
            _fail("standard invoice must not have a parent")
    # One live standard invoice per job/sale; net invoiced ties
    # to the amount owed.
    for job in rows("jobs"):
        live = [i for i in rows("invoices")
                if i["job_id"] == job["id"]
                and i["status"] != "void"]
        standards = [i for i in live if i["kind"] == "standard"]
        if len(standards) > 1:
            _fail("job has more than one live standard invoice")
        if standards and version >= 2:
            if sum(i["gross_cents"] for i in live) != \
                    job["total_cents"] - job["write_off_cents"]:
                _fail("net invoiced does not equal the job "
                      "total less any write-off")
            if sum(i["total_delta_cents"] for i in live) != \
                    job["supplementary_cents"]:
                _fail("supplementary total does not match "
                      "invoice deltas")
            manual = sum(i["gross_cents"] for i in live
                         if i["kind"] == "supplementary"
                         and i["total_delta_cents"])
            if manual > standards[0]["gross_cents"]:
                _fail("supplementary charges exceed the parent "
                      "gross")
            net_paid = total("payments", "amount_cents",
                             job_id=job["id"]) - total(
                                 "refunds", "amount_cents",
                                 job_id=job["id"])
            expected = "paid" if net_paid >= \
                sum(i["gross_cents"] for i in live) else "open"
            if any(i["status"] != expected for i in live):
                _fail("invoice status does not match payments")
    for sale in rows("retail_sales"):
        live = [i for i in rows("invoices")
                if i["retail_sale_id"] == sale["id"]
                and i["status"] != "void"]
        standards = [i for i in live if i["kind"] == "standard"]
        if len(standards) > 1:
            _fail("sale has more than one live standard invoice")
        if version >= 3 and sale["supplementary_cents"]:
            _fail("retail sale carries a supplementary charge")
        if standards and version >= 2:
            refunded = total("refunds", "amount_cents",
                             retail_sale_id=sale["id"])
            net_invoiced = sum(i["gross_cents"] for i in live)
            if version >= 3:
                if net_invoiced != \
                        sale["total_cents"] - refunded:
                    _fail("net invoiced does not equal the "
                          "sale total less returns")
                net_paid = total(
                    "payments", "amount_cents",
                    retail_sale_id=sale["id"]) - refunded
                expected = "paid" if net_paid >= net_invoiced \
                    else "open"
                if any(i["status"] != expected for i in live):
                    _fail("retail invoice status does not "
                          "match payments")
            elif not sale["total_cents"] - refunded <= \
                    net_invoiced <= sale["total_cents"]:
                _fail("net invoiced does not tie to the sale")
            if sum(i["total_delta_cents"] for i in live) != \
                    sale["supplementary_cents"]:
                _fail("supplementary total does not match "
                      "invoice deltas")

    # -- claims ---------------------------------------------------------------------
    for claim in rows("claims"):
        job = by_id["jobs"][claim["job_id"]]
        if claim["clock_id"] != job["clock_id"] or \
                claim["currency"] != job["currency"]:
            _fail("claim does not match its job")
        if claim["frozen_declared_cents"] != \
                job["declared_value_cents"]:
            _fail("claim frozen declared value mismatch")
        if claim["cap_cents"] != job["claim_cap_cents"]:
            _fail("claim cap does not match the frozen job cap")
        if claim["approved_cents"] > claim["claimed_cents"]:
            _fail("claim approved exceeds claimed")
        if claim["status"] in ("open", "investigating",
                               "rejected") and \
                (claim["approved_cents"] or claim["paid_cents"]):
            _fail(f"{claim['status']} claim carries money")
        if claim["status"] == "paid" and (
                claim["paid_cents"] != claim["approved_cents"]
                or not claim["approved_cents"]):
            _fail("paid claim is not fully paid")
        if claim["status"] == "approved" and \
                claim["paid_cents"] >= claim["approved_cents"]:
            _fail("approved claim is already fully paid")
        paid_out = sum(p["amount_cents"] for p in rows("payouts")
                       if p["kind"] == "claim"
                       and p["claim_id"] == claim["id"])
        if paid_out != claim["paid_cents"]:
            _fail("claim payouts do not match paid amount")
    for job in rows("jobs"):
        aggregate = sum(c["approved_cents"] for c in rows("claims")
                        if c["job_id"] == job["id"]
                        and c["status"] in ("approved", "paid"))
        if aggregate > job["claim_cap_cents"]:
            _fail("aggregate approved claims exceed the frozen "
                  "cap")
    for payout in rows("payouts"):
        if payout["kind"] == "claim":
            if not payout["claim_id"] or payout["gift_card_id"]:
                _fail("claim payout must reference one claim")
            claim = by_id["claims"][payout["claim_id"]]
            if payout["currency"] != claim["currency"]:
                _fail("claim payout currency mismatch")
        elif payout["kind"] == "gift_card_refund":
            if not payout["gift_card_id"] or payout["claim_id"]:
                _fail("gift card payout must reference one card")
            card = by_id["gift_cards"][payout["gift_card_id"]]
            if payout["currency"] != card["currency"]:
                _fail("gift card payout currency mismatch")

    # -- appraisals -------------------------------------------------------------------
    for appraisal in rows("appraisals"):
        if appraisal["expires_on"] and \
                d.parse_date(appraisal["expires_on"]) <= \
                d.parse_date(appraisal["appraised_on"]):
            _fail("appraisal expiry must follow appraised_on")
        if appraisal["job_id"]:
            job = by_id["jobs"][appraisal["job_id"]]
            if job["clock_id"] != appraisal["clock_id"]:
                _fail("appraisal job does not match its clock")


def restore(service, data):
    data = validate_backup(data)
    store = service.store
    with store.transaction():
        # Retire every identifier that exists now, and remember the
        # high-water marks, before wiping.
        for invoice in store.all("invoices"):
            store.retire_identifier("invoice", invoice["number"])
            store.raise_counter("invoice",
                                sequence_suffix(invoice["number"]))
        for job in store.all("jobs"):
            store.retire_identifier("ticket", job["ticket_number"])
            store.raise_counter("ticket",
                                sequence_suffix(job["ticket_number"]))
        for card in store.all("gift_cards"):
            store.retire_identifier("gift_card", card["code"])
            store.raise_counter("gift_card",
                                sequence_suffix(card["code"]))
        for clock in store.all("clocks"):
            store.retire_identifier("clock_tag", clock["tag_code"])
            store.raise_counter("clock_tag",
                                sequence_suffix(clock["tag_code"]))
        counters_before = {row["name"]: row["value"]
                           for row in store.all("counters")}
        retired_before = store.all("retired_identifiers")
        store.wipe()
        tables = data["tables"]
        for table in TABLES:
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            for row in tables[table]:
                store.insert_with_id(table, row)
        # Counters: max of backup, pre-restore, and identifiers in
        # the backup itself — numbers are never reissued.
        for row in tables.get("counters", []):
            store.raise_counter(row["name"], row["value"])
        for name, value in counters_before.items():
            store.raise_counter(name, value)
        for row in tables.get("invoices", []):
            store.raise_counter("invoice",
                                sequence_suffix(row["number"]))
        for row in tables.get("jobs", []):
            store.raise_counter(
                "ticket", sequence_suffix(row["ticket_number"]))
        for row in tables.get("gift_cards", []):
            store.raise_counter("gift_card",
                                sequence_suffix(row["code"]))
        for row in tables.get("clocks", []):
            store.raise_counter("clock_tag",
                                sequence_suffix(row["tag_code"]))
        for row in retired_before:
            store.retire_identifier(row["kind"], row["value"])
        for row in tables.get("retired_identifiers", []):
            store.retire_identifier(row["kind"], row["value"])
        for key, value in data["settings"].items():
            store.set_setting(key, value)
    return {"restored": True,
            "tables": {t: len(data["tables"][t])
                       for t in data["tables"]}}
