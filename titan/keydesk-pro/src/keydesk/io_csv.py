"""CSV import/export and validated JSON backup/restore.

CSV cells are escaped against spreadsheet formula injection: a cell
starting with ``=``, ``+``, ``-``, ``@``, tab or carriage return is
prefixed with a single quote so Excel/Sheets show it as text.

Backup is a full JSON snapshot. Restore is *semantically* validated
before anything is written: table/column shape, types, enum values,
non-negative money, referential integrity, gift-card ledger sums,
customer account balances, job totals and claim caps are all
recomputed; a backup that fails any check changes nothing. Restore
merges high-water counters and retired identifiers from the current
database, so ticket/invoice/gift-card numbers are never reissued
even when restoring an older backup.
"""
from __future__ import annotations

import csv
import io
import json

from . import domain as d
from .errors import ValidationError
from .store import TABLE_COLUMNS, TABLES, sequence_suffix

BACKUP_FORMAT = "keydesk-pro-backup"
BACKUP_VERSION = 2

EXPORTS = {
    "customers": ("customers", ("id", "name", "phone", "email",
                                "address", "source",
                                "credit_limit_cents",
                                "account_balance_cents", "active")),
    "staff": ("staff", ("id", "name", "role", "email", "phone",
                        "hourly_rate_cents", "piece_rate_bps",
                        "commission_bps", "licence_number",
                        "licence_expires_on",
                        "insurance_expires_on", "active")),
    "services": ("service_catalog", ("id", "code", "name",
                                     "category", "unit",
                                     "price_cents",
                                     "turnaround_days", "active")),
    "inventory": ("inventory_items", ("id", "sku", "name",
                                      "category", "unit",
                                      "keyway_profile", "restricted",
                                      "quantity", "reorder_level",
                                      "cost_cents",
                                      "retail_price_cents",
                                      "supplier", "active")),
    "jobs": ("jobs", ("id", "ticket_number", "customer_id", "kind",
                      "status", "rush_level", "currency",
                      "subtotal_cents", "total_cents",
                      "intake_on", "promised_on", "ready_on")),
    "payments": ("payments", ("id", "kind", "job_id",
                              "retail_sale_id", "customer_id",
                              "amount_cents", "method", "currency",
                              "created_at")),
    "invoices": ("invoices", ("id", "number", "kind", "job_id",
                              "customer_id", "status", "currency",
                              "net_cents", "vat_cents",
                              "gross_cents", "issued_on")),
    "gift-cards": ("gift_cards", ("id", "code", "status",
                                  "currency", "initial_cents",
                                  "balance_cents", "expires_on")),
    "key-registry": ("key_registry", ("id", "tag_code", "system_id",
                                      "level", "holder_name",
                                      "status", "issued_on",
                                      "returned_on")),
    "claims": ("claims", ("id", "job_id", "kind", "status",
                          "currency", "claimed_cents",
                          "approved_cents", "paid_cents")),
    "expenses": ("expenses", ("id", "category", "description",
                              "amount_cents", "currency",
                              "spent_on")),
}
IMPORT_KINDS = ("customers", "staff", "services", "inventory")


def escape_cell(value):
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def export_csv(service, kind):
    if kind not in EXPORTS:
        raise ValidationError(
            f"unknown export {kind}; choose from: "
            + ", ".join(sorted(EXPORTS)))
    table, columns = EXPORTS[kind]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in service.store.all(table):
        writer.writerow([escape_cell(row[c]) for c in columns])
    return buffer.getvalue()


def _int_cell(row, field, default=0):
    raw = (row.get(field) or "").strip()
    if raw == "":
        return default
    if len(raw) > 15:
        raise ValidationError(f"{field} is too large")
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{field} must be an integer")


def _bool_cell(row, field):
    """Strict boolean: unknown spellings are an error, never a
    silent False (a restricted blank must not be disarmed by
    "TRUE"/"yes" spelling)."""
    raw = (row.get(field) or "").strip().lower()
    if raw in ("", "0", "false", "no"):
        return False
    if raw in ("1", "true", "yes"):
        return True
    raise ValidationError(
        f"{field} must be true/false, yes/no or 1/0, "
        f"not {raw!r}")


def import_csv(service, kind, text):
    """Import customers/staff/services/inventory; all-or-nothing."""
    if kind not in IMPORT_KINDS:
        raise ValidationError(
            f"cannot import {kind}; choose from: "
            + ", ".join(IMPORT_KINDS))
    if text.startswith("\ufeff"):
        text = text[1:]  # UTF-8 BOM from spreadsheet exports
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError("CSV has no header row")
    headers = [(h or "").strip() for h in reader.fieldnames]
    if len(headers) != len(set(headers)):
        raise ValidationError(
            "CSV has duplicate header columns; refusing to guess "
            "which one wins")
    reader.fieldnames = headers
    rows = []
    for row in reader:
        if None in row:
            raise ValidationError(
                "CSV row has more fields than the header")
        if any((v or "").strip() for v in row.values()):
            rows.append(row)
    created, skipped = 0, 0
    with service.store.transaction():
        for row in rows:
            try:
                if kind == "customers":
                    phone = (row.get("phone") or "").strip()
                    email = (row.get("email") or "").strip()
                    duplicate = any(
                        (phone and d.normalize_phone(c["phone"])
                         == d.normalize_phone(phone))
                        or (email and c["email"].lower()
                            == email.lower())
                        for c in service.list_customers(
                            active_only=False))
                    if duplicate:
                        skipped += 1
                        continue
                    service.add_customer(
                        row.get("name", ""), phone=phone,
                        email=email,
                        address=row.get("address", ""),
                        source=(row.get("source") or "walk_in")
                        .strip(),
                        credit_limit_cents=_int_cell(
                            row, "credit_limit_cents"))
                elif kind == "staff":
                    email = (row.get("email") or "").strip()
                    phone = (row.get("phone") or "").strip()
                    name = (row.get("name") or "").strip()
                    duplicate = any(
                        (email and m["email"].lower()
                         == email.lower())
                        or (phone and d.normalize_phone(m["phone"])
                            == d.normalize_phone(phone))
                        or (not email and not phone
                            and m["name"].lower() == name.lower())
                        for m in service.list_staff(
                            active_only=False))
                    if duplicate:
                        skipped += 1
                        continue
                    service.add_staff(
                        row.get("name", ""),
                        role=(row.get("role") or "locksmith").strip(),
                        email=row.get("email", ""),
                        phone=row.get("phone", ""),
                        hourly_rate_cents=_int_cell(
                            row, "hourly_rate_cents"),
                        piece_rate_bps=_int_cell(row,
                                                 "piece_rate_bps"),
                        commission_bps=_int_cell(row,
                                                 "commission_bps"),
                        licence_number=row.get("licence_number", ""),
                        licence_expires_on=row.get(
                            "licence_expires_on", ""),
                        insurance_expires_on=row.get(
                            "insurance_expires_on", ""))
                elif kind == "services":
                    code = (row.get("code") or "").strip().upper()
                    if service.store.find_one("service_catalog",
                                              code=code):
                        skipped += 1
                        continue
                    service.add_service(
                        code, row.get("name", ""),
                        category=(row.get("category") or "other")
                        .strip(),
                        unit=(row.get("unit") or "item").strip(),
                        price_cents=_int_cell(row, "price_cents"),
                        turnaround_days=_int_cell(
                            row, "turnaround_days", 1))
                else:  # inventory
                    sku = (row.get("sku") or "").strip().upper()
                    if service.store.find_one("inventory_items",
                                              sku=sku):
                        skipped += 1
                        continue
                    service.add_inventory_item(
                        sku, row.get("name", ""),
                        category=(row.get("category") or "other")
                        .strip(),
                        unit=(row.get("unit") or "piece").strip(),
                        quantity=_int_cell(row, "quantity"),
                        reorder_level=_int_cell(row, "reorder_level"),
                        cost_cents=_int_cell(row, "cost_cents"),
                        retail_price_cents=_int_cell(
                            row, "retail_price_cents"),
                        supplier=row.get("supplier", ""),
                        keyway_profile=(row.get("keyway_profile")
                                        or "").strip(),
                        restricted=_bool_cell(row, "restricted"))
                created += 1
            except ValidationError:
                raise
            except Exception as exc:  # conflict etc: fail the import
                raise ValidationError(f"import row failed: {exc}")
    return {"kind": kind, "created": created, "skipped": skipped,
            "rows": len(rows)}


# -- backup / restore ---------------------------------------------------------
def backup(service):
    store = service.store
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created_at": service._stamp(),
        "tables": {table: store.all(table) for table in TABLES},
    }


def backup_json(service):
    return json.dumps(backup(service), indent=1, sort_keys=True)


_INT_SUFFIXES = ("_cents", "_bps", "_id", "_days")
# Columns added in schema v2; v1 backups lack them and are filled
# with legacy defaults on restore.
_V2_COLUMNS = {("jobs", "after_hours_bps"),
               ("payments", "commission_bps"),
               ("shifts", "currency"), ("shifts", "deleted_at"),
               ("expenses", "deleted_at")}
_FLAG_COLUMNS = {"active", "restricted", "restricted_blanks",
                 "id_verified", "after_hours", "qc_passed"}
_ENUM_FIELDS = {
    ("jobs", "kind"): d.JOB_KINDS,
    ("jobs", "status"): d.JOB_STATUSES,
    ("jobs", "rush_level"): d.RUSH_LEVELS,
    ("customers", "source"): d.CUSTOMER_SOURCES,
    ("staff", "role"): d.STAFF_ROLES,
    ("service_catalog", "category"): d.SERVICE_CATEGORIES,
    ("service_catalog", "unit"): d.PRICE_UNITS,
    ("inventory_items", "category"): d.INVENTORY_CATEGORIES,
    ("inventory_items", "unit"): d.INVENTORY_UNITS,
    ("gift_cards", "status"): d.GIFT_CARD_STATUSES,
    ("gift_card_ledger", "kind"): d.GIFT_LEDGER_KINDS,
    ("claims", "status"): d.CLAIM_STATUSES,
    ("claims", "kind"): d.CLAIM_KINDS,
    ("invoices", "status"): d.INVOICE_STATUSES,
    ("invoices", "kind"): d.INVOICE_KINDS,
    ("key_registry", "level"): d.MASTER_LEVELS,
    ("key_registry", "status"): d.KEY_REGISTRY_STATUSES,
    ("payments", "method"): d.PAYMENT_METHODS,
    ("payments", "kind"): d.PAYMENT_KINDS,
    ("refunds", "method"): d.REFUND_METHODS,
    ("payouts", "kind"): d.PAYOUT_KINDS,
    ("payouts", "method"): d.PAYOUT_METHODS,
    ("stock_moves", "reason"): d.STOCK_REASONS,
    ("retail_sales", "status"): d.RETAIL_SALE_STATUSES,
    ("assignments", "stage"): d.ASSIGNMENT_STAGES,
    ("assignments", "status"): d.ASSIGNMENT_STATUSES,
    ("qc_records", "result"): d.QC_RESULTS,
    ("warnings", "channel"): d.WARNING_CHANNELS,
    ("expenses", "category"): d.EXPENSE_CATEGORIES,
    ("job_lines", "category"): d.SERVICE_CATEGORIES,
    ("job_lines", "unit"): d.PRICE_UNITS,
    ("code_access_log", "action"): ("reveal", "reveal_blocked"),
}
# Enum fields that may legitimately be empty.
_OPTIONAL_ENUM_FIELDS = {
    ("jobs", "key_type"): d.KEY_TYPES,
    ("jobs", "key_origin"): d.KEY_ORIGINS,
    ("jobs", "lock_type"): d.LOCK_TYPES,
    ("jobs", "safe_opening_method"): d.SAFE_OPENING_METHODS,
    ("jobs", "callout_reason"): d.CALLOUT_REASONS,
    ("jobs", "id_type"): d.ID_TYPES,
    ("inventory_items", "keyway_profile"): d.KEYWAY_PROFILES,
    ("code_records", "key_type"): d.KEY_TYPES,
}
# Money columns that may legitimately be negative.
_NEGATIVE_OK = {("gift_card_ledger", "delta_cents"),
                ("stock_moves", "delta"),
                ("invoices", "gross_cents"),
                ("invoices", "net_cents"),
                ("invoices", "vat_cents"),
                ("invoice_lines", "line_total_cents"),
                ("invoice_lines", "unit_price_cents"),
                ("payments", "commission_bps")}
_COUNTER_NAMES = {"ticket", "invoice", "gift_card", "key_tag"}
_RETIRED_KINDS = {"ticket", "invoice_number", "gift_card_code",
                  "key_tag", "service_code", "sku",
                  "master_system_code"}
_IDEMPOTENCY_TARGETS = {"job_payment": "payments",
                        "deposit": "payments",
                        "account_settlement": "payments",
                        "gift_card_issue": "gift_cards",
                        "retail_sale": "retail_sales"}
_DATE_FIELDS = {  # (table, column) -> required?
    ("staff", "licence_expires_on"): False,
    ("staff", "insurance_expires_on"): False,
    ("key_registry", "issued_on"): True,
    ("key_registry", "returned_on"): False,
    ("jobs", "intake_on"): True,
    ("jobs", "promised_on"): True,
    ("jobs", "ready_on"): False,
    ("jobs", "completed_on"): False,
    ("jobs", "cancelled_on"): False,
    ("jobs", "disposed_on"): False,
    ("jobs", "storage_assessed_through"): False,
    ("invoices", "issued_on"): True,
    ("gift_cards", "issued_on"): True,
    ("gift_cards", "expires_on"): True,
    ("expenses", "spent_on"): True,
}
_TIMESTAMP_FIELDS = {  # (table, column) -> required?
    ("assignments", "started_at"): False,
    ("assignments", "finished_at"): False,
    ("claims", "resolved_at"): False,
    ("shifts", "starts_at"): True,
    ("shifts", "ends_at"): True,
    ("shifts", "deleted_at"): False,
    ("expenses", "deleted_at"): False,
}
_CURRENCY_FIELDS = {("jobs", "currency"), ("payments", "currency"),
                    ("refunds", "currency"),
                    ("payouts", "currency"),
                    ("invoices", "currency"),
                    ("retail_sales", "currency"),
                    ("gift_cards", "currency"),
                    ("claims", "currency"),
                    ("expenses", "currency")}


def _fail(message):
    raise ValidationError(message)


def _is_int_column(table, column):
    from .store import _INT_COLUMNS
    if table == "settings":
        return False
    if table == "counters" and column == "value":
        return True
    return column == "id" or column in _INT_COLUMNS or \
        column.endswith(_INT_SUFFIXES)


def validate_backup(data):
    """Validate a backup fully; return normalized tables.

    Raises ValidationError (never an uncaught exception) unless
    schema, types, bounds, enums, dates, currencies, references,
    settings and every cross-field money/state invariant the live
    service maintains all hold. v1 backups are accepted and filled
    with legacy defaults for v2 columns.
    """
    try:
        return _validate_backup(data)
    except ValidationError:
        raise
    except Exception as exc:  # malformed shapes of any kind
        raise ValidationError(f"invalid backup: {exc}")


def _validate_backup(data):
    if not isinstance(data, dict):
        _fail("backup must be a JSON object")
    if data.get("format") != BACKUP_FORMAT:
        _fail("not a KeyDesk Pro backup")
    version = data.get("version")
    if isinstance(version, bool) or version not in (1, 2):
        _fail(f"unsupported backup version {version!r}")
    tables_in = data.get("tables")
    if not isinstance(tables_in, dict):
        _fail("backup has no tables object")
    unknown = set(tables_in) - set(TABLES)
    if unknown:
        _fail(f"backup has unknown tables: {sorted(unknown)}")
    missing = set(TABLES) - set(tables_in)
    if missing:
        _fail(f"backup is missing tables: {sorted(missing)}")
    created_at = data.get("created_at", "")
    backup_day = None
    if created_at:
        backup_day = d.parse_timestamp(
            created_at, "created_at").date()

    # Settings first: exact keys, no duplicates, bounded values.
    settings = {}
    for row in tables_in["settings"] if isinstance(
            tables_in["settings"], list) else _fail(
            "table settings must be a list"):
        if not isinstance(row, dict) or set(row) != {"key", "value"}:
            _fail("settings row columns do not match the schema")
        key, value = row["key"], row["value"]
        if not isinstance(key, str) or not isinstance(value, str):
            _fail("settings key/value must be text")
        if key in settings:
            _fail(f"duplicate setting {key}")
        settings[key] = value
    expected_keys = set(d.DEFAULT_SETTINGS) | {"app",
                                               "schema_version"}
    if set(settings) != expected_keys:
        _fail("backup settings do not match the shop settings "
              f"(extra {sorted(set(settings) - expected_keys)}, "
              f"missing {sorted(expected_keys - set(settings))})")
    if settings["app"] != "keydesk-pro":
        _fail("backup belongs to another application")
    if settings["schema_version"] != str(version):
        _fail("backup schema_version does not match its version")
    for key in d.DEFAULT_SETTINGS:
        settings[key] = d.validate_setting_value(key, settings[key])

    tables = {}
    ids = {}
    for table in TABLES:
        rows = tables_in[table]
        if not isinstance(rows, list):
            _fail(f"table {table} must be a list")
        columns = set(TABLE_COLUMNS[table])
        if version == 1:
            columns -= {c for (t, c) in _V2_COLUMNS if t == table}
        seen_ids = set()
        normalized = []
        for row in rows:
            if not isinstance(row, dict):
                _fail(f"{table} row must be object")
            if set(row) != columns:
                _fail(f"{table} row columns do not match the "
                      "schema")
            row = dict(row)
            if version == 1:
                for (t, c) in _V2_COLUMNS:
                    if t != table:
                        continue
                    if c == "commission_bps":
                        row[c] = -1
                    elif c == "after_hours_bps":
                        row[c] = int(settings["after_hours_bps"]) \
                            if row.get("after_hours") else 0
                    else:
                        row[c] = ""
            for column, value in row.items():
                if isinstance(value, bool) or value is None:
                    _fail(f"{table}.{column} has an invalid value")
                if _is_int_column(table, column):
                    if not isinstance(value, int):
                        _fail(f"{table}.{column} must be an integer")
                    if abs(value) > 10 ** 12:
                        _fail(f"{table}.{column} is out of range")
                    if column.endswith("_cents") and value < 0 and \
                            (table, column) not in _NEGATIVE_OK:
                        _fail(f"{table}.{column} must not be "
                              "negative")
                    if column in _FLAG_COLUMNS and value not in (0, 1):
                        _fail(f"{table}.{column} must be 0 or 1")
                else:
                    if not isinstance(value, str):
                        _fail(f"{table}.{column} must be text")
                    if len(value) > 10000:
                        _fail(f"{table}.{column} is too long")
            if "id" in row:
                if row["id"] in seen_ids or not 1 <= row["id"] \
                        <= 10 ** 9:
                    _fail(f"{table} has duplicate/invalid ids")
                seen_ids.add(row["id"])
            for (t, column), allowed in _ENUM_FIELDS.items():
                if t == table and row[column] not in allowed:
                    _fail(f"{table}.{column}={row[column]!r} is "
                          "not a known value")
            for (t, column), allowed in \
                    _OPTIONAL_ENUM_FIELDS.items():
                if t == table and row[column] and \
                        row[column] not in allowed:
                    _fail(f"{table}.{column}={row[column]!r} is "
                          "not a known value")
            for (t, column), required in _DATE_FIELDS.items():
                if t != table:
                    continue
                if row[column]:
                    d.parse_date(row[column], f"{table}.{column}")
                elif required:
                    _fail(f"{table}.{column} is required")
            for (t, column), required in _TIMESTAMP_FIELDS.items():
                if t != table:
                    continue
                if row[column]:
                    d.parse_timestamp(row[column],
                                      f"{table}.{column}")
                elif required:
                    _fail(f"{table}.{column} is required")
            if "created_at" in row:
                if not row["created_at"]:
                    _fail(f"{table}.created_at is required")
                d.parse_timestamp(row["created_at"],
                                  f"{table}.created_at")
            for (t, column) in _CURRENCY_FIELDS:
                if t == table and d.validate_currency(
                        row[column]) != row[column]:
                    _fail(f"{table}.{column} must be an uppercase "
                          "3-letter currency code")
            if table == "shifts" and row["currency"] and \
                    d.validate_currency(row["currency"]) != \
                    row["currency"]:
                _fail("shifts.currency must be an uppercase "
                      "3-letter currency code")
            normalized.append(row)
        tables[table] = normalized
        ids[table] = seen_ids
    # Settings rows normalized to validated values.
    tables["settings"] = [{"key": k, "value": v}
                          for k, v in settings.items()]

    # Referential integrity (0 means "none" where nullable).
    from .store import _FOREIGN
    required_refs = {
        ("stock_moves", "item_id"), ("key_registry", "system_id"),
        ("jobs", "customer_id"), ("job_lines", "job_id"),
        ("code_records", "job_id"),
        ("code_access_log", "code_record_id"),
        ("code_access_log", "staff_id"),
        ("assignments", "job_id"), ("assignments", "staff_id"),
        ("shifts", "staff_id"), ("qc_records", "job_id"),
        ("warnings", "job_id"), ("refunds", "payment_id"),
        ("invoice_lines", "invoice_id"),
        ("retail_sale_lines", "sale_id"),
        ("retail_sale_lines", "item_id"),
        ("gift_card_ledger", "gift_card_id"), ("claims", "job_id"),
    }
    for (table, column), target in _FOREIGN.items():
        for row in tables[table]:
            ref = row[column]
            if ref < 0 or (ref and ref not in ids[target]):
                _fail(f"{table}.{column}={ref} has no matching "
                      f"{target} row")
            if not ref and (table, column) in required_refs:
                _fail(f"{table}.{column} is required")
    _validate_semantics(tables, settings, version, backup_day)
    return tables


def _validate_semantics(tables, settings, version, backup_day):
    by_id = {t: {r["id"]: r for r in tables[t]}
             for t in tables if tables[t] and "id" in tables[t][0]}
    jobs = by_id.get("jobs", {})
    customers = by_id.get("customers", {})
    sales = by_id.get("retail_sales", {})
    cards = by_id.get("gift_cards", {})
    payments = by_id.get("payments", {})

    def grouped(table, field):
        out = {}
        for row in tables[table]:
            out.setdefault(row[field], []).append(row)
        return out

    # Counters / retired / idempotency uniqueness and shape.
    counter_names = [r["name"] for r in tables["counters"]]
    if len(counter_names) != len(set(counter_names)) or \
            not set(counter_names) <= _COUNTER_NAMES:
        _fail("backup counters are invalid")
    for row in tables["counters"]:
        if not 0 <= row["value"] <= 10 ** 9:
            _fail("counter value out of range")
    retired = [(r["kind"], r["value"])
               for r in tables["retired_identifiers"]]
    if len(retired) != len(set(retired)) or any(
            k not in _RETIRED_KINDS or not v for k, v in retired):
        _fail("retired identifiers are invalid")
    idem_keys = [r["key"] for r in tables["idempotency_keys"]]
    if len(idem_keys) != len(set(idem_keys)):
        _fail("duplicate idempotency key in backup")
    for row in tables["idempotency_keys"]:
        target = _IDEMPOTENCY_TARGETS.get(row["operation"])
        if target is None or not row["key"] or \
                len(row["fingerprint"]) != 64 or any(
                    c not in "0123456789abcdef"
                    for c in row["fingerprint"]):
            _fail("idempotency key row is invalid")
        if row["result_id"] not in by_id.get(target, {}):
            _fail("idempotency key points at a missing record")

    # Unique identifiers (case-insensitive where codes normalize).
    for table, column in (("jobs", "ticket_number"),
                          ("invoices", "number"),
                          ("gift_cards", "code"),
                          ("key_registry", "tag_code"),
                          ("service_catalog", "code"),
                          ("inventory_items", "sku"),
                          ("master_systems", "code")):
        values = [r[column] for r in tables[table]]
        if any(not v for v in values) or \
                len(values) != len(set(values)) or \
                len({v.upper() for v in values}) != len(values):
            _fail(f"duplicate {table}.{column} in backup")
    for table in ("service_catalog", "inventory_items",
                  "master_systems"):
        column = "sku" if table == "inventory_items" else "code"
        for row in tables[table]:
            if d.validate_code(row[column], column) != row[column]:
                _fail(f"{table}.{column} is not a stored code")
    active_customers = [c for c in tables["customers"]
                        if c["active"]]
    for field, key in (("email", lambda c: c["email"].lower()),
                       ("phone",
                        lambda c: d.normalize_phone(c["phone"]))):
        values = [key(c) for c in active_customers if key(c)]
        if len(values) != len(set(values)):
            _fail(f"duplicate active customer {field} in backup")
    for customer in tables["customers"]:
        if not customer["phone"] and not customer["email"]:
            _fail("customer needs a phone number or an email")
        if customer["account_balance_cents"] > \
                customer["credit_limit_cents"]:
            _fail("customer account balance exceeds credit limit")
    for member in tables["staff"]:
        if not 0 <= member["piece_rate_bps"] <= 10000 or \
                not 0 <= member["commission_bps"] <= 10000:
            _fail("staff rate out of range")

    # Jobs: totals recomputed, guards, status/date/balance matrix.
    lines_by_job = grouped("job_lines", "job_id")
    refunds_by_payment = grouped("refunds", "payment_id")
    for line in tables["job_lines"]:
        if not 1 <= line["quantity"] <= 100000 or \
                line["line_total_cents"] != line["quantity"] \
                * line["unit_price_cents"]:
            _fail("job line total mismatch")
    job_paid = {}
    for job in tables["jobs"]:
        lines = lines_by_job.get(job["id"], [])
        if not lines:
            _fail(f"job {job['ticket_number']} has no lines")
        subtotal = sum(l["line_total_cents"] for l in lines)
        if job["subtotal_cents"] != subtotal:
            _fail(f"job {job['ticket_number']} subtotal mismatch")
        if job["surcharge_cents"] != d.bps_of(
                subtotal, d.RUSH_SURCHARGE_BPS[job["rush_level"]]):
            _fail(f"job {job['ticket_number']} surcharge mismatch")
        if not 0 <= job["after_hours_bps"] <= 10000:
            _fail("after_hours_bps out of range")
        if job["after_hours"]:
            expected_ah = d.bps_of(subtotal,
                                   job["after_hours_bps"])
            if version == 2 and job["after_hours_cents"] != \
                    expected_ah:
                _fail("after-hours surcharge mismatch")
            if job["after_hours_cents"] > subtotal:
                _fail("after-hours surcharge mismatch")
        elif job["after_hours_cents"] != 0:
            _fail("after-hours surcharge without after-hours flag")
        if not 0 <= job["discount_bps"] <= 10000 or \
                not 0 <= job["deposit_percent"] <= 100 or \
                not 0 <= job["cylinders_count"] <= 10000 or \
                job["rework_count"] < 0:
            _fail(f"job {job['ticket_number']} field out of range")
        chargeable = (subtotal + job["surcharge_cents"]
                      + job["travel_fee_cents"]
                      + job["after_hours_cents"])
        discount = job["discount_cents"] + d.bps_of(
            chargeable, job["discount_bps"])
        if discount > chargeable or (chargeable and
                discount * 10000 > chargeable
                * d.MAX_DISCOUNT_BPS):
            _fail(f"job {job['ticket_number']} discount is "
                  "over-large")
        if job["total_cents"] != chargeable - discount \
                + job["storage_fee_cents"]:
            _fail(f"job {job['ticket_number']} total mismatch")
        if job["deposit_due_cents"] != -(
                -job["total_cents"] * job["deposit_percent"] // 100):
            _fail(f"job {job['ticket_number']} deposit due "
                  "mismatch")
        paid = sum(p["amount_cents"] for p in tables["payments"]
                   if p["job_id"] == job["id"]) - sum(
            r["amount_cents"] for r in tables["refunds"]
            if r["job_id"] == job["id"])
        job_paid[job["id"]] = paid
        if not 0 <= paid <= job["total_cents"]:
            _fail(f"job {job['ticket_number']} paid amount is "
                  "outside its total")
        status = job["status"]
        if status in ("ready", "unclaimed", "completed",
                      "disposed"):
            if not job["ready_on"] or not job["qc_passed"]:
                _fail(f"job {job['ticket_number']} is {status} "
                      "without QC pass / ready date")
        if status == "completed":
            if not job["completed_on"] or \
                    paid != job["total_cents"]:
                _fail("completed job still owes money")
        if status == "cancelled":
            if not job["cancelled_on"] or paid != 0:
                _fail("cancelled job holds money or has no "
                      "cancellation date")
        if status == "disposed":
            if not job["disposed_on"]:
                _fail("disposed job has no disposal date")
            if version == 2 and paid != job["total_cents"]:
                _fail("disposed job has an unsettled balance")
        if job["kind"] == "automotive" and \
                d.validate_vin(job["vin"]) != job["vin"] or \
                (job["kind"] == "automotive" and not job["vin"]):
            _fail("automotive job without a valid VIN")
        if job["kind"] == "master_key" and \
                not job["master_system_id"]:
            _fail("master-key job without a master-key system")
        if job["kind"] == "callout" and not job["site_address"]:
            _fail("callout job without a site address")
        if version == 2 and job["kind"] == "key_cutting" and \
                not (job["key_type"] and job["key_origin"]):
            _fail("key-cutting job without key type/origin")
        if version == 2 and job["kind"] == "safe" and \
                not job["safe_opening_method"]:
            _fail("safe job without an opening method")
        if job["key_origin"] in d.AUTHORIZATION_ORIGINS and \
                not job["authorization_note"]:
            _fail("code-cut/decode job without authorization")
        if job["safe_opening_method"] in \
                d.DESTRUCTIVE_SAFE_METHODS and \
                not job["authorization_note"]:
            _fail("destructive safe job without authorization")
        if job["id_verified"]:
            if not job["id_type"]:
                _fail("ID verified without an ID type")
            if version == 2:
                d.validate_id_last4(job["id_last4"])
            elif job["id_last4"] and len(job["id_last4"]) != 4:
                _fail("id_last4 must be four characters")
        if job["kind"] == "callout" and status in (
                "in_progress", "quality_check", "ready",
                "completed") and not (job["id_verified"]
                                      and job["id_type"]):
            _fail("callout progressed without ID verification")

    # Payments / refunds linkage and caps.
    for payment in tables["payments"]:
        if payment["amount_cents"] <= 0 or \
                not -1 <= payment["commission_bps"] <= 10000:
            _fail("payment amount/commission out of range")
        kind, method = payment["kind"], payment["method"]
        if kind in ("deposit", "payment"):
            job = jobs.get(payment["job_id"])
            if job is None or payment["retail_sale_id"] or \
                    payment["customer_id"] != job["customer_id"] \
                    or payment["currency"] != job["currency"]:
                _fail("job payment linkage mismatch")
        elif kind == "retail":
            sale = sales.get(payment["retail_sale_id"])
            if sale is None or payment["job_id"] or \
                    payment["customer_id"] != sale["customer_id"] \
                    or payment["currency"] != sale["currency"]:
                _fail("retail payment linkage mismatch")
        elif kind == "gift_card_sale":
            card = cards.get(payment["gift_card_id"])
            if card is None or payment["job_id"] or \
                    payment["retail_sale_id"] or \
                    method in ("gift_card", "account") or \
                    payment["currency"] != card["currency"] or \
                    payment["amount_cents"] != card["initial_cents"]:
                _fail("gift-card sale payment linkage mismatch")
        elif kind == "account_settlement":
            if payment["job_id"] or payment["retail_sale_id"] or \
                    payment["gift_card_id"] or \
                    not payment["customer_id"] or method not in (
                        "cash", "card", "bank_transfer", "other"):
                _fail("account settlement linkage mismatch")
        if method == "gift_card":
            card = cards.get(payment["gift_card_id"])
            if card is None or card["currency"] != \
                    payment["currency"]:
                _fail("gift-card tender linkage mismatch")
        elif payment["gift_card_id"] and kind != "gift_card_sale":
            _fail("payment carries a gift card it did not use")
        refunded = sum(r["amount_cents"] for r in
                       refunds_by_payment.get(payment["id"], []))
        if refunded > payment["amount_cents"]:
            _fail("refunds exceed the payment they reverse")
    for refund in tables["refunds"]:
        payment = payments.get(refund["payment_id"])
        if payment is None or refund["amount_cents"] <= 0 or \
                refund["job_id"] != payment["job_id"] or \
                refund["retail_sale_id"] != \
                payment["retail_sale_id"] or \
                refund["currency"] != payment["currency"]:
            _fail("refund linkage mismatch")
        if payment["method"] == "account":
            if refund["method"] not in (
                    "account", "cash", "card", "bank_transfer",
                    "other"):
                _fail("account refund route mismatch")
        elif refund["method"] != payment["method"]:
            _fail("refund does not follow the original route")

    # Account balances recomputed; settlement currency FIFO (v2).
    for customer in tables["customers"]:
        charges = [p for p in tables["payments"]
                   if p["customer_id"] == customer["id"]
                   and p["method"] == "account"
                   and p["kind"] in ("deposit", "payment",
                                     "retail")]
        settlements = [p for p in tables["payments"]
                       if p["customer_id"] == customer["id"]
                       and p["kind"] == "account_settlement"]
        account_refunds = sum(
            r["amount_cents"] for r in tables["refunds"]
            if r["method"] == "account"
            and payments.get(r["payment_id"], {}).get(
                "customer_id") == customer["id"])
        balance = sum(p["amount_cents"] for p in charges) \
            - account_refunds - sum(p["amount_cents"]
                                    for p in settlements)
        if balance != customer["account_balance_cents"] or \
                balance < 0:
            _fail("customer account balance does not recompute "
                  "from charges, settlements and refunds")
        if version == 2:
            pool = [[p["currency"], p["amount_cents"]]
                    for p in settlements]
            for charge in charges:
                capacity = charge["amount_cents"] - sum(
                    r["amount_cents"] for r in
                    refunds_by_payment.get(charge["id"], [])
                    if r["method"] == "account")
                while capacity > 0 and pool:
                    if pool[0][0] != charge["currency"]:
                        _fail("account settlement currency does "
                              "not match the charge it settles")
                    take = min(pool[0][1], capacity)
                    pool[0][1] -= take
                    capacity -= take
                    if pool[0][1] == 0:
                        pool.pop(0)
            if pool:
                _fail("account settlements exceed account charges")

    # Gift cards: status/balance, ledger chain, initial, sale link.
    ledger_by_card = grouped("gift_card_ledger", "gift_card_id")
    for card in tables["gift_cards"]:
        if card["initial_cents"] <= 0 or \
                card["expires_on"] < card["issued_on"]:
            _fail(f"gift card {card['code']} is invalid")
        if card["status"] == "active" and \
                card["balance_cents"] <= 0:
            _fail("active gift card with no balance")
        if card["status"] != "active" and \
                card["balance_cents"] != 0:
            _fail(f"{card['status']} gift card with a live "
                  "balance")
        entries = ledger_by_card.get(card["id"], [])
        if not entries:
            _fail(f"gift card {card['code']} has no ledger")
        running = 0
        for entry in entries:
            delta = entry["delta_cents"]
            if entry["kind"] in ("issue", "refund") and delta <= 0:
                _fail("gift-card ledger credit must be positive")
            if entry["kind"] in ("redeem", "cancel", "expire") \
                    and delta >= 0:
                _fail("gift-card ledger debit must be negative")
            running += delta
            if running < 0 or \
                    entry["balance_after_cents"] != running:
                _fail("gift-card ledger balance chain mismatch")
            for field, target in (("job_id", jobs),
                                  ("retail_sale_id", sales)):
                if entry[field] and target[entry[field]][
                        "currency"] != card["currency"]:
                    _fail("gift-card ledger currency mismatch")
        if running != card["balance_cents"]:
            _fail(f"gift card {card['code']} balance does not "
                  "equal its ledger sum")
        first = entries[0]
        if first["delta_cents"] != card["initial_cents"] or \
                first["kind"] not in ("issue", "refund"):
            _fail("gift-card initial amount does not match its "
                  "first ledger entry")
        sale_payments = [p for p in tables["payments"]
                         if p["kind"] == "gift_card_sale"
                         and p["gift_card_id"] == card["id"]]
        if first["kind"] == "issue" and len(sale_payments) != 1:
            _fail("issued gift card without exactly one sale "
                  "payment")
        if first["kind"] == "refund" and sale_payments:
            _fail("replacement gift card carries a sale payment")

    # Retail sales: shares, returns, status, paid state.
    sale_lines = grouped("retail_sale_lines", "sale_id")
    for sale in tables["retail_sales"]:
        lines = sale_lines.get(sale["id"], [])
        if not lines:
            _fail("retail sale has no lines")
        subtotal = sum(l["quantity"] * l["unit_price_cents"]
                       for l in lines)
        if sale["subtotal_cents"] != subtotal or \
                sale["discount_cents"] != subtotal \
                - sale["total_cents"] or \
                not 0 <= sale["discount_bps"] <= 10000:
            _fail("retail sale totals mismatch")
        if sum(l["line_total_cents"] for l in lines) != \
                sale["total_cents"]:
            _fail("retail line shares do not sum to the total")
        refunded_total = 0
        for line in lines:
            if not 1 <= line["quantity"] <= 100000 or \
                    not 0 <= line["returned_quantity"] \
                    <= line["quantity"]:
                _fail("retail line quantity out of range")
            expected_refund = line["line_total_cents"] \
                * line["returned_quantity"] // line["quantity"]
            if line["refunded_cents"] != expected_refund:
                _fail("retail line refunded amount mismatch")
            refunded_total += line["refunded_cents"]
            item = by_id["inventory_items"][line["item_id"]]
            if item["restricted"]:
                _fail("restricted blank on a retail sale")
        refunds = sum(r["amount_cents"] for r in tables["refunds"]
                      if r["retail_sale_id"] == sale["id"])
        if refunds != refunded_total:
            _fail("retail refunds do not match returned lines")
        if all(l["returned_quantity"] == l["quantity"]
               for l in lines):
            expected_status = "returned"
        elif any(l["returned_quantity"] for l in lines):
            expected_status = "partially_returned"
        else:
            expected_status = "completed"
        if sale["status"] != expected_status:
            _fail("retail sale status does not match returns")
        paid = sum(p["amount_cents"] for p in tables["payments"]
                   if p["retail_sale_id"] == sale["id"]) - refunds
        if not 0 <= paid <= sale["total_cents"] - refunded_total:
            _fail("retail sale paid amount out of range")
        if version == 2 and paid != sale["total_cents"] \
                - refunded_total:
            _fail("retail sale is not paid in full")

    # Inventory: quantity is the sum of moves, chain intact.
    moves_by_item = grouped("stock_moves", "item_id")
    for item in tables["inventory_items"]:
        if item["category"] == "key_blank" and \
                not item["keyway_profile"]:
            _fail("key blank without a keyway profile")
        running = 0
        for move in moves_by_item.get(item["id"], []):
            if move["delta"] == 0:
                _fail("stock move with zero delta")
            running += move["delta"]
            if running < 0 or move["balance_after"] != running:
                _fail("stock move balance chain mismatch")
            if item["restricted"] and move["delta"] < 0:
                job = jobs.get(move["job_id"])
                if move["reason"] == "retail_sale" or not (
                        move["notes"] or (job and
                                          job["master_system_id"])):
                    _fail("restricted blank left stock without "
                          "authorization")
        if running != item["quantity"]:
            _fail("inventory quantity does not equal the sum of "
                  "its stock moves")

    # Master systems and key registry.
    systems = by_id.get("master_systems", {})
    for system in tables["master_systems"]:
        if not 1 <= system["levels"] <= len(d.MASTER_LEVELS):
            _fail("master system levels out of range")
    issued_codes = {}
    for entry in tables["key_registry"]:
        system = systems[entry["system_id"]]
        allowed = d.MASTER_LEVELS[len(d.MASTER_LEVELS)
                                  - system["levels"]:]
        if entry["level"] not in allowed:
            _fail("key issued at a level the system does not have")
        if not entry["holder_name"]:
            _fail("key registry entry without a holder")
        if entry["status"] in ("returned", "destroyed"):
            if not entry["returned_on"]:
                _fail("returned/destroyed key without a date")
        elif entry["returned_on"]:
            _fail("issued/lost key with a returned date")
        if entry["status"] == "issued" and entry["key_code_ref"]:
            key = (entry["system_id"],
                   d.normalize_key_code(entry["key_code_ref"]))
            if key in issued_codes:
                _fail("same key code issued to two holders")
            issued_codes[key] = entry["id"]

    # Invoices: VAT, lines, linkage, duplicates, caps.
    invoice_lines = grouped("invoice_lines", "invoice_id")
    invoices = by_id.get("invoices", {})
    standard_targets = {}
    for invoice in tables["invoices"]:
        if not 0 <= invoice["vat_bps"] <= 10000:
            _fail("invoice vat_bps out of range")
        net, vat = d.vat_split(invoice["gross_cents"],
                               invoice["vat_bps"])
        if (net, vat) != (invoice["net_cents"],
                          invoice["vat_cents"]):
            _fail(f"invoice {invoice['number']} VAT split "
                  "mismatch")
        lines = invoice_lines.get(invoice["id"], [])
        if not lines or sum(l["line_total_cents"]
                            for l in lines) != \
                invoice["gross_cents"]:
            _fail(f"invoice {invoice['number']} lines do not "
                  "sum to its gross")
        if bool(invoice["job_id"]) == bool(
                invoice["retail_sale_id"]):
            _fail("invoice needs exactly one of job / sale")
        if invoice["job_id"]:
            target = jobs[invoice["job_id"]]
            if invoice["customer_id"] != target["customer_id"] \
                    or invoice["currency"] != target["currency"]:
                _fail("invoice customer/currency mismatch")
            if invoice["kind"] == "standard" and \
                    invoice["gross_cents"] > target["total_cents"]:
                _fail("standard invoice exceeds the job total")
        else:
            target = sales[invoice["retail_sale_id"]]
            if invoice["customer_id"] != target["customer_id"] \
                    or invoice["currency"] != target["currency"]:
                _fail("invoice customer/currency mismatch")
            if invoice["kind"] == "standard" and \
                    invoice["gross_cents"] > target["total_cents"]:
                _fail("standard invoice exceeds the sale total")
        if invoice["kind"] == "standard":
            if invoice["parent_invoice_id"]:
                _fail("standard invoice with a parent")
            if invoice["status"] != "void":
                key = (invoice["job_id"],
                       invoice["retail_sale_id"])
                if key in standard_targets:
                    _fail("duplicate standard invoice for one "
                          "charge")
                standard_targets[key] = invoice["id"]
        else:
            parent = invoices.get(invoice["parent_invoice_id"])
            if parent is None or parent["kind"] != "standard" or \
                    parent["job_id"] != invoice["job_id"] or \
                    parent["retail_sale_id"] != \
                    invoice["retail_sale_id"] or \
                    parent["customer_id"] != \
                    invoice["customer_id"] or \
                    parent["currency"] != invoice["currency"]:
                _fail("supplementary/credit invoice parent "
                      "mismatch")
            if invoice["kind"] == "credit" and \
                    invoice["gross_cents"] >= 0:
                _fail("credit invoice must be negative")
            if invoice["kind"] == "supplementary" and \
                    invoice["gross_cents"] <= 0:
                _fail("supplementary invoice must be positive")
    if version == 2:
        for parent in tables["invoices"]:
            if parent["kind"] != "standard":
                continue
            children = [i for i in tables["invoices"]
                        if i["parent_invoice_id"] == parent["id"]
                        and i["status"] != "void"]
            credited = -sum(i["gross_cents"] for i in children
                            if i["kind"] == "credit")
            supplemented = sum(i["gross_cents"] for i in children
                               if i["kind"] == "supplementary")
            if credited > parent["gross_cents"] or \
                    supplemented > parent["gross_cents"]:
                _fail("cumulative credit/supplementary exceeds "
                      "the parent invoice gross")

    # Claims and payouts.
    claims = by_id.get("claims", {})
    claims_by_job = grouped("claims", "job_id")
    for claim in tables["claims"]:
        job = jobs[claim["job_id"]]
        if job["status"] == "cancelled":
            _fail("claim on a cancelled job")
        if claim["currency"] != job["currency"] or \
                claim["claimed_cents"] <= 0 or \
                claim["approved_cents"] > claim["claimed_cents"] \
                or claim["paid_cents"] > claim["approved_cents"]:
            _fail("claim amounts are inconsistent")
        cap_bound = max(100 * job["total_cents"],
                        job["declared_value_cents"])
        if claim["cap_cents"] > cap_bound:
            _fail("claim cap exceeds any legitimate cap for "
                  "the job")
        status = claim["status"]
        if status in ("open", "investigating") and (
                claim["approved_cents"] or claim["paid_cents"]):
            _fail("open claim with approved/paid amounts")
        if status == "approved" and (
                claim["approved_cents"] <= 0 or
                claim["paid_cents"] >= claim["approved_cents"]):
            _fail("approved claim amounts are inconsistent")
        if status == "rejected" and (
                claim["approved_cents"] or claim["paid_cents"]):
            _fail("rejected claim with approved/paid amounts")
        if status == "paid" and (
                claim["paid_cents"] != claim["approved_cents"]
                or claim["approved_cents"] <= 0):
            _fail("paid claim amounts are inconsistent")
    for job_id, job_claims in claims_by_job.items():
        approved = sum(c["approved_cents"] for c in job_claims
                       if c["status"] in ("approved", "paid"))
        if approved > min(c["cap_cents"] for c in job_claims):
            _fail("approved claims exceed the frozen liability "
                  "cap")
    for payout in tables["payouts"]:
        if payout["amount_cents"] <= 0:
            _fail("payout amount out of range")
        if payout["kind"] == "claim":
            claim = claims.get(payout["claim_id"])
            if claim is None or payout["gift_card_id"] or \
                    payout["currency"] != claim["currency"]:
                _fail("claim payout linkage mismatch")
        else:
            card = cards.get(payout["gift_card_id"])
            if card is None or payout["claim_id"] or \
                    payout["currency"] != card["currency"]:
                _fail("gift-card payout linkage mismatch")
    for claim in tables["claims"]:
        paid_out = sum(p["amount_cents"] for p in tables["payouts"]
                       if p["claim_id"] == claim["id"])
        if paid_out != claim["paid_cents"]:
            _fail("claim paid amount does not match payouts")

    # Assignments, shifts, expenses.
    for assignment in tables["assignments"]:
        if not 0 <= assignment["piece_rate_bps"] <= 10000 or \
                not 0 <= assignment["minutes"] <= 24 * 60:
            _fail("assignment field out of range")
        status = assignment["status"]
        if status == "assigned" and assignment["started_at"]:
            _fail("assigned assignment with a start time")
        if status == "in_progress" and (
                not assignment["started_at"]
                or assignment["finished_at"]):
            _fail("in-progress assignment times are inconsistent")
        if status == "done":
            if not assignment["started_at"] or \
                    not assignment["finished_at"]:
                _fail("done assignment without times")
            started = d.parse_timestamp(assignment["started_at"])
            finished = d.parse_timestamp(
                assignment["finished_at"])
            if int((finished - started).total_seconds() // 60) \
                    != assignment["minutes"]:
                _fail("assignment minutes do not match its times")
            if backup_day and finished.date() > backup_day:
                _fail("assignment finished after the backup date")
    shifts_by_staff = grouped("shifts", "staff_id")
    for shift in tables["shifts"]:
        start = d.parse_timestamp(shift["starts_at"])
        end = d.parse_timestamp(shift["ends_at"])
        if int((end - start).total_seconds() // 60) != \
                shift["minutes"] or not 0 < shift["minutes"] \
                <= 24 * 60:
            _fail("shift minutes do not match its times")
        if backup_day and start.date() > backup_day:
            _fail("shift starts after the backup date")
    for staff_id, staff_shifts in shifts_by_staff.items():
        live = sorted(
            (d.parse_timestamp(x["starts_at"]),
             d.parse_timestamp(x["ends_at"]))
            for x in staff_shifts if not x["deleted_at"])
        for (_, prev_end), (next_start, _) in zip(live, live[1:]):
            if next_start < prev_end:
                _fail("overlapping shifts in backup")
    for expense in tables["expenses"]:
        if expense["amount_cents"] <= 0:
            _fail("expense amount out of range")


def restore(service, data):
    """Validate, then replace business data; never reissue numbers."""
    tables = validate_backup(data)
    store = service.store
    import sqlite3
    try:
        with store.transaction():
            # Remember current high-water marks + retired
            # identifiers so restoring an older backup cannot
            # resurrect a number.
            current_counters = {r["name"]: r["value"]
                                for r in store.all("counters")}
            current_retired = {(r["kind"], r["value"])
                               for r in store.all(
                                   "retired_identifiers")}
            store.wipe()
            for table in TABLES:
                if table in ("settings", "counters",
                             "retired_identifiers"):
                    continue
                for row in tables[table]:
                    columns = list(TABLE_COLUMNS[table])
                    sql = (f"INSERT INTO {table} "
                           f"({', '.join(columns)}) VALUES "
                           f"({', '.join('?' * len(columns))})")
                    store._conn.execute(
                        sql, [row[c] for c in columns])
            for row in tables["settings"]:
                if row["key"] not in ("app", "schema_version"):
                    store.set_setting(row["key"], row["value"])
            for row in tables["counters"]:
                store.raise_counter(row["name"], row["value"])
            for name, value in current_counters.items():
                store.raise_counter(name, value)
            # Counters must also cover every identifier present.
            for table, column, counter in (
                    ("jobs", "ticket_number", "ticket"),
                    ("invoices", "number", "invoice"),
                    ("gift_cards", "code", "gift_card"),
                    ("key_registry", "tag_code", "key_tag")):
                highest = max([sequence_suffix(r[column])
                               for r in tables[table]] + [0])
                if highest:
                    store.raise_counter(counter, highest)
            for row in tables["retired_identifiers"]:
                store.retire_identifier(row["kind"], row["value"])
            for kind, value in current_retired:
                store.retire_identifier(kind, value)
    except sqlite3.Error as exc:
        raise ValidationError(f"restore failed: {exc}")
    return {"restored": {table: len(tables[table])
                         for table in TABLES
                         if table not in ("settings",)}}
