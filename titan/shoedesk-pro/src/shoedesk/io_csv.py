"""CSV import/export and validated JSON backup/restore.

CSV cells are escaped against spreadsheet formula injection.
Backup restore validates structure, types, enums, foreign keys,
uniqueness and the money invariants before touching the live
database, and merges sequence high-water marks so ticket, tag,
invoice and gift-card numbers are never reissued after a restore.
"""
from __future__ import annotations

import csv
import io
import json

from . import domain as d
from .errors import ShoeError, ValidationError
from .store import COUNTER_NAMES, SCHEMA_VERSION, TABLES, \
    counter_floor_rows

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _escape_cell(value):
    text = "" if value is None else str(value)
    if text[:1] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _unescape_cell(value):
    if len(value) > 1 and value[0] == "'" \
            and value[1] in _FORMULA_PREFIXES:
        return value[1:]
    return value


def _to_csv(fields, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields,
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: _escape_cell(row.get(field, ""))
                         for field in fields})
    return buffer.getvalue()


def _from_csv(text, fields, label):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{label} CSV is empty", "CSV")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header", "CSV")
    header = [h.strip() if h else h for h in reader.fieldnames]
    duplicates = sorted({h for h in header
                         if h and header.count(h) > 1})
    if duplicates:
        raise ValidationError(
            f"{label} CSV has duplicate columns: "
            f"{', '.join(duplicates)}", "CSV")
    missing = [f for f in fields if f not in header]
    if missing:
        raise ValidationError(
            f"{label} CSV is missing columns: "
            f"{', '.join(missing)}", "CSV")
    unknown = [h for h in header if h not in fields]
    if unknown:
        raise ValidationError(
            f"{label} CSV has unknown columns: "
            f"{', '.join(unknown)}", "CSV")
    rows = []
    for raw in reader:
        if raw.get(None):
            raise ValidationError(
                f"{label} CSV row has extra values", "CSV")
        row = {}
        for field in fields:
            value = raw.get(field)
            row[field] = _unescape_cell(value.strip()) \
                if isinstance(value, str) else ""
        if any(row.values()):
            rows.append(row)
    return rows


def _int_or(value, field, default=0):
    if value in ("", None):
        return default
    text = str(value).strip()
    if len(text) > 18:
        raise ValidationError(
            f"{field} must be a whole number", "CSV")
    try:
        return int(text)
    except ValueError:
        # Never echo the whole field back: it may be huge.
        raise ValidationError(
            f"{field} must be a whole number", "CSV") from None


def _bool_or(value, field, default=True):
    if value in ("", None):
        return default
    lowered = str(value).strip().lower()
    if lowered in ("1", "true", "yes"):
        return True
    if lowered in ("0", "false", "no"):
        return False
    raise ValidationError(f"{field} must be 1 or 0", "CSV")


def _result(imported, errors, skipped):
    return {"imported": imported, "skipped": skipped,
            "errors": errors}


def _import_rows(rows, existing_keys, key_of, create,
                 skip_duplicates, duplicate_is_error=True):
    imported = skipped = 0
    errors = []
    seen = set(existing_keys)
    for index, row in enumerate(rows, start=2):
        try:
            keys = key_of(row)
            if keys is None:
                keys = []
            elif not isinstance(keys, (list, tuple, set)):
                keys = [keys]
            duplicate = [k for k in keys if k in seen]
            if duplicate:
                if skip_duplicates:
                    skipped += 1
                    continue
                if duplicate_is_error:
                    raise ValidationError(
                        f"duplicate record {duplicate[0]!r}",
                        "DUPLICATE")
            create(row)
            seen.update(keys)
            imported += 1
        except ShoeError as exc:
            errors.append({"line": index, "error": str(exc),
                           "code": exc.code})
    return _result(imported, errors, skipped)


# --- customers ---------------------------------------------------------------
CUSTOMER_FIELDS = ("name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes", "active")


def export_customers(service):
    return _to_csv(CUSTOMER_FIELDS, service.list_customers(
        include_inactive=True))


def import_customers(service, text, skip_duplicates=False):
    rows = _from_csv(text, CUSTOMER_FIELDS, "customers")
    existing = set()
    for customer in service.list_customers(include_inactive=True):
        if customer["email"]:
            existing.add(("email", customer["email"]))
        if customer["phone"]:
            existing.add(("phone",
                          d.normalize_phone(customer["phone"])))

    def key_of(row):
        keys = []
        if row["email"]:
            keys.append(("email", row["email"].lower()))
        if row["phone"]:
            keys.append(("phone",
                         d.normalize_phone(row["phone"])))
        return keys

    def create(row):
        customer = service.add_customer(
            row["name"], phone=row["phone"], email=row["email"],
            address=row["address"], source=row["source"] or "walk_in",
            credit_limit_cents=_int_or(row["credit_limit_cents"],
                                       "credit_limit_cents"),
            notes=row["notes"])
        if not _bool_or(row["active"], "active"):
            service.store.update("customers", customer["id"],
                                 {"active": 0})

    return _import_rows(rows, existing, key_of, create,
                        skip_duplicates)


# --- service catalog -----------------------------------------------------------
SERVICE_FIELDS = ("code", "name", "category", "unit", "price_cents",
                  "turnaround_days", "notes", "active")


def export_services(service):
    return _to_csv(SERVICE_FIELDS, service.list_services(
        include_inactive=True))


def import_services(service, text, skip_duplicates=False):
    rows = _from_csv(text, SERVICE_FIELDS, "services")
    existing = {s["code"] for s in
                service.list_services(include_inactive=True)}

    def create(row):
        item = service.add_service(
            row["code"], row["name"],
            category=row["category"] or "other",
            unit=row["unit"] or "pair",
            price_cents=_int_or(row["price_cents"], "price_cents"),
            turnaround_days=_int_or(row["turnaround_days"],
                                    "turnaround_days", 5),
            notes=row["notes"])
        if not _bool_or(row["active"], "active"):
            service.update_service(item["id"], active=False)

    return _import_rows(rows, existing,
                        lambda row: row["code"].upper() or None,
                        create, skip_duplicates)


# --- inventory -------------------------------------------------------------------
ITEM_FIELDS = ("sku", "name", "category", "unit", "quantity",
               "reorder_level", "cost_cents", "retail_price_cents",
               "supplier", "notes", "active")


def export_items(service):
    return _to_csv(ITEM_FIELDS, service.list_inventory(
        include_inactive=True))


def import_items(service, text, skip_duplicates=False):
    rows = _from_csv(text, ITEM_FIELDS, "inventory")
    existing = {i["sku"] for i in
                service.list_inventory(include_inactive=True)}

    def create(row):
        item = service.add_inventory_item(
            row["sku"], row["name"],
            category=row["category"] or "other",
            unit=row["unit"] or "piece",
            quantity=_int_or(row["quantity"], "quantity"),
            reorder_level=_int_or(row["reorder_level"],
                                  "reorder_level"),
            cost_cents=_int_or(row["cost_cents"], "cost_cents"),
            retail_price_cents=_int_or(row["retail_price_cents"],
                                       "retail_price_cents"),
            supplier=row["supplier"], notes=row["notes"])
        if not _bool_or(row["active"], "active"):
            service.update_inventory_item(item["id"], active=False)

    return _import_rows(rows, existing,
                        lambda row: row["sku"].upper() or None,
                        create, skip_duplicates)


# --- expenses ----------------------------------------------------------------------
EXPENSE_FIELDS = ("category", "description", "vendor",
                  "amount_cents", "currency", "method", "spent_on",
                  "notes")


def export_expenses(service):
    return _to_csv(EXPENSE_FIELDS, service.list_expenses())


def import_expenses(service, text, skip_duplicates=False):
    rows = _from_csv(text, EXPENSE_FIELDS, "expenses")

    def expense_key(category, description, vendor, amount,
                    currency, method, spent_on, notes):
        return (category or "other", description, vendor,
                str(amount), (currency or "").upper(),
                method or "cash", spent_on, notes)

    existing = {expense_key(
        e["category"], e["description"], e["vendor"],
        e["amount_cents"], e["currency"], e["method"],
        e["spent_on"], e["notes"])
        for e in service.list_expenses()}

    def key_of(row):
        # A list of keys (here: one full-row tuple key), as
        # _import_rows expects; a bare tuple would be read as
        # several separate keys and never match.
        return [expense_key(
            row["category"], row["description"], row["vendor"],
            _int_or(row["amount_cents"], "amount_cents"),
            row["currency"] or service.settings()["currency"],
            row["method"], row["spent_on"], row["notes"])]

    def create(row):
        service.add_expense(
            row["category"] or "other",
            _int_or(row["amount_cents"], "amount_cents"),
            description=row["description"], vendor=row["vendor"],
            currency=row["currency"] or None,
            method=row["method"] or "cash",
            spent_on=row["spent_on"] or None, notes=row["notes"])

    # Expenses have no id natural key, so the full row is the
    # duplicate key: re-importing an export with
    # skip_duplicates skips every row instead of duplicating
    # them. Without the flag, identical rows still import
    # (two identical real expenses are legitimate).
    return _import_rows(rows, existing, key_of, create,
                        skip_duplicates,
                        duplicate_is_error=False)


# --- jobs (export only) ---------------------------------------------------------------
JOB_FIELDS = ("id", "ticket_number", "customer_id", "status",
              "rush_level", "currency", "subtotal_cents",
              "rush_cents", "discount_cents", "storage_fee_cents",
              "total_cents", "intake_on", "promised_on", "ready_on",
              "picked_up_on")


def export_jobs(service):
    return _to_csv(JOB_FIELDS, service.store.all("jobs"))


# --- backup / restore -------------------------------------------------------------------
_INT_COLUMNS = {
    "id", "active", "credit_limit_cents", "account_balance_cents",
    "hourly_rate_cents", "piece_rate_bps", "commission_bps",
    "price_cents", "turnaround_days", "quantity", "reorder_level",
    "cost_cents", "retail_price_cents", "delta", "balance_after",
    "item_id", "job_id", "retail_sale_id", "customer_id",
    "subtotal_cents", "rush_cents", "discount_cents", "discount_bps",
    "storage_fee_cents", "total_cents", "deposit_percent",
    "deposit_due_cents", "rework_count", "qc_passed",
    "declared_value_cents", "acknowledged", "service_id",
    "unit_cents", "line_total_cents", "staff_id", "minutes",
    "piece_base_cents", "gift_card_id", "amount_cents",
    "invoice_id", "vat_bps", "vat_cents", "refunded_cents",
    "returned_quantity", "sale_id", "initial_cents",
    "balance_cents", "delta_cents", "balance_after_cents",
    "claimed_cents", "approved_cents", "paid_cents", "cap_cents",
    "reference_id", "value", "commission_bps",
}
_NULLABLE_INT = {"service_id", "staff_id", "customer_id", "job_id",
                 "retail_sale_id", "gift_card_id", "item_id",
                 "reference_id"}
_ENUM_COLUMNS = {
    ("customers", "source"): d.CUSTOMER_SOURCES,
    ("staff", "role"): d.STAFF_ROLES,
    ("service_catalog", "category"): d.SERVICE_CATEGORIES,
    ("service_catalog", "unit"): d.PRICE_UNITS,
    ("inventory_items", "category"): d.INVENTORY_CATEGORIES,
    ("inventory_items", "unit"): d.INVENTORY_UNITS,
    ("stock_moves", "reason"): d.STOCK_REASONS,
    ("jobs", "status"): d.JOB_STATUSES,
    ("jobs", "rush_level"): d.RUSH_LEVELS,
    ("job_items", "kind"): d.ITEM_KINDS,
    ("job_items", "shoe_type"): d.SHOE_TYPES,
    ("job_items", "material"): d.MATERIALS,
    ("job_items", "condition"): d.ITEM_CONDITIONS,
    ("job_items", "status"): d.ITEM_STATUSES,
    ("job_lines", "category"): d.SERVICE_CATEGORIES,
    ("assignments", "stage"): d.ASSIGNMENT_STAGES,
    ("assignments", "status"): d.ASSIGNMENT_STATUSES,
    ("qc_records", "result"): d.QC_RESULTS,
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
    ("expenses", "method"): d.PAYOUT_METHODS,
}
_FK_COLUMNS = {
    ("stock_moves", "item_id"): "inventory_items",
    ("stock_moves", "job_id"): "jobs",
    ("stock_moves", "retail_sale_id"): "retail_sales",
    ("jobs", "customer_id"): "customers",
    ("job_items", "job_id"): "jobs",
    ("job_lines", "job_id"): "jobs",
    ("job_lines", "item_id"): "job_items",
    ("job_lines", "service_id"): "service_catalog",
    ("assignments", "job_id"): "jobs",
    ("assignments", "staff_id"): "staff",
    ("shifts", "staff_id"): "staff",
    ("qc_records", "job_id"): "jobs",
    ("qc_records", "staff_id"): "staff",
    ("warnings", "job_id"): "jobs",
    ("payments", "customer_id"): "customers",
    ("payments", "job_id"): "jobs",
    ("payments", "retail_sale_id"): "retail_sales",
    ("payments", "gift_card_id"): "gift_cards",
    ("payments", "staff_id"): "staff",
    ("refunds", "customer_id"): "customers",
    ("refunds", "job_id"): "jobs",
    ("refunds", "retail_sale_id"): "retail_sales",
    ("refunds", "gift_card_id"): "gift_cards",
    ("refunds", "staff_id"): "staff",
    ("payouts", "customer_id"): "customers",
    ("invoices", "job_id"): "jobs",
    ("invoices", "retail_sale_id"): "retail_sales",
    ("invoices", "customer_id"): "customers",
    ("invoice_lines", "invoice_id"): "invoices",
    ("retail_sales", "customer_id"): "customers",
    ("retail_sales", "staff_id"): "staff",
    ("retail_sale_lines", "sale_id"): "retail_sales",
    ("retail_sale_lines", "item_id"): "inventory_items",
    ("gift_cards", "customer_id"): "customers",
    ("gift_card_ledger", "gift_card_id"): "gift_cards",
    ("gift_card_ledger", "job_id"): "jobs",
    ("gift_card_ledger", "retail_sale_id"): "retail_sales",
    ("claims", "job_id"): "jobs",
    ("claims", "item_id"): "job_items",
    ("claims", "customer_id"): "customers",
}
_UNIQUE_COLUMNS = {
    ("service_catalog", "code"),
    ("inventory_items", "sku"), ("jobs", "ticket_number"),
    ("job_items", "tag_code"), ("invoices", "number"),
    ("gift_cards", "code"), ("payments", "idempotency_key"),
    ("gift_card_ledger", "idempotency_key"),
}
_NEGATIVE_OK = {("invoice_lines", "unit_cents"),
                ("invoice_lines", "line_total_cents"),
                ("stock_moves", "delta"),
                ("gift_card_ledger", "delta_cents"),
                # -1 = legacy row without a commission snapshot
                ("payments", "commission_bps"),
                ("refunds", "commission_bps")}
# Columns added in schema v2. Older (v1) backups lack them and
# restore with these defaults, preserving the old semantics.
_ADDED_COLUMN_DEFAULTS = {
    "assignments": {"currency": ""},
    "shifts": {"deleted_at": ""},
    "payments": {"commission_bps": -1},
    "refunds": {"commission_bps": -1},
    "expenses": {"deleted_at": ""},
}


def backup(service):
    payload = {
        "app": "shoedesk-pro",
        "schema_version": SCHEMA_VERSION,
        "exported_at": service._stamp(),
        "settings": service.store.settings(),
        "counters": {name: service.store.counter_value(name)
                     for name in COUNTER_NAMES},
        "tables": {table: rows for table, rows in
                   service.store.dump_tables().items()
                   if table not in ("settings", "counters")},
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def _bad(message):
    raise ValidationError(f"invalid backup: {message}", "BACKUP")


def _validate_backup(service, payload):
    if not isinstance(payload, dict):
        _bad("top level must be an object")
    if payload.get("app") != "shoedesk-pro":
        _bad("app must be 'shoedesk-pro'")
    version = payload.get("schema_version")
    if isinstance(version, bool) \
            or not isinstance(version, int) \
            or version not in (1, SCHEMA_VERSION):
        _bad(f"unsupported schema_version {version!r}")
    unknown_top = set(payload) - {
        "app", "schema_version", "exported_at", "settings",
        "counters", "tables"}
    if unknown_top:
        _bad("unknown backup fields: "
             + ", ".join(sorted(unknown_top)))
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        _bad("settings must be an object")
    if set(settings) != set(d.DEFAULT_SETTINGS):
        _bad("settings must contain exactly the shop settings; "
             "a partial settings object would silently keep "
             "the live database's values")
    for key, value in settings.items():
        if not isinstance(value, str):
            _bad(f"setting {key} must be text")
    public = {k: v for k, v in settings.items()
              if k not in d.INTERNAL_SETTING_KEYS}
    try:
        # Use the cleaned values (currency upper-cased, ints
        # normalized), never the raw payload values.
        settings = d.validate_settings(public)
    except ValidationError as exc:
        _bad(str(exc))
    if payload["settings"].get("demo_seeded", "0") \
            not in ("0", "1"):
        _bad("demo_seeded must be 0 or 1")
    settings["demo_seeded"] = payload["settings"]["demo_seeded"]
    counters = payload.get("counters", {})
    if not isinstance(counters, dict):
        _bad("counters must be an object")
    for name, value in counters.items():
        if name not in COUNTER_NAMES:
            _bad(f"unknown counter {name!r}")
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 0:
            _bad(f"counter {name} must be a non-negative integer")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        _bad("tables must be an object")
    expected = {t for t in TABLES
                if t not in ("settings", "counters")}
    if set(tables) != expected:
        _bad(f"tables must be exactly: {', '.join(sorted(expected))}")
    ids = {}
    for table in expected:
        rows = tables[table]
        if not isinstance(rows, list):
            _bad(f"{table} must be a list")
        columns = service.store.columns(table)
        seen_ids = set()
        seen_unique = {col: set() for (tbl, col) in _UNIQUE_COLUMNS
                       if tbl == table}
        for row in rows:
            if not isinstance(row, dict):
                _bad(f"every {table} record must be an object")
            defaults = _ADDED_COLUMN_DEFAULTS.get(table, {})
            if set(row) != set(columns) \
                    and set(row) != set(columns) - set(defaults):
                _bad(f"{table} record fields must be exactly: "
                     f"{', '.join(columns)}")
            for column, default in defaults.items():
                row.setdefault(column, default)
            row_id = row["id"]
            if isinstance(row_id, bool) \
                    or not isinstance(row_id, int) or row_id < 1:
                _bad(f"every {table} record needs a positive "
                     "integer id")
            if row_id in seen_ids:
                _bad(f"duplicate id {row_id} in {table}")
            seen_ids.add(row_id)
            for column in columns:
                value = row[column]
                if isinstance(value, float):
                    _bad(f"{table}.{column} must not be a float "
                         "(money is integer cents)")
                if column in _INT_COLUMNS:
                    if value is None and column in _NULLABLE_INT:
                        continue
                    if isinstance(value, bool) \
                            or not isinstance(value, int):
                        _bad(f"{table}.{column} must be an integer")
                    if value < 0 and (table, column) \
                            not in _NEGATIVE_OK:
                        _bad(f"{table}.{column} must not be negative")
                    if abs(value) > d.MAX_MONEY_CENTS \
                            and column.endswith("_cents"):
                        _bad(f"{table}.{column} is unreasonably "
                             "large")
                else:
                    if value is None and column == "idempotency_key":
                        continue
                    if not isinstance(value, str):
                        _bad(f"{table}.{column} must be text")
                enum = _ENUM_COLUMNS.get((table, column))
                if enum is not None and value not in enum:
                    _bad(f"{table}.{column} {value!r} is not a "
                         "known value")
                if column == "currency":
                    if not value and table == "assignments":
                        continue
                    try:
                        cleaned_currency = \
                            d.validate_currency(value)
                    except ValidationError:
                        _bad(f"{table}.currency {value!r} "
                             "is invalid")
                    if cleaned_currency != value:
                        _bad(f"{table}.currency {value!r} must "
                             "be an upper-case currency code")
            for column, seen in seen_unique.items():
                value = row[column]
                if value in (None, ""):
                    continue
                if value in seen:
                    _bad(f"duplicate {table}.{column} {value!r}")
                seen.add(value)
        ids[table] = seen_ids
    for (table, column), target in _FK_COLUMNS.items():
        for row in tables[table]:
            value = row[column]
            if value is not None and value not in ids[target]:
                _bad(f"{table}.{column} references missing "
                     f"{target} {value}")
    _validate_cross_field(tables, settings)
    return settings, counters, tables


def _validate_cross_field(tables, settings=None):
    """Semantic money/state invariants across backup tables.

    Beyond totals: tender/currency/customer linkage of every
    payment, refund and invoice; status-vs-balance consistency;
    caps and deposit recomputation; date validity and ordering;
    duplicate active contacts; bps ranges; running balances of
    gift-card ledgers and stock moves; account balances
    recomputed from charges, settlements and account refunds.
    """
    settings = settings or {}
    jobs = {j["id"]: j for j in tables["jobs"]}
    sales = {s["id"]: s for s in tables["retail_sales"]}
    cards = {c["id"]: c for c in tables["gift_cards"]}
    services = {s["id"]: s for s in tables["service_catalog"]}
    items = {i["id"]: i for i in tables["job_items"]}
    claims = {c["id"]: c for c in tables["claims"]}

    def check_date(value, label, required=False):
        if value in ("", None):
            if required:
                _bad(f"{label} is required")
            return None
        try:
            return d.parse_date(value, label)
        except ValidationError:
            _bad(f"{label} {value!r} is not a valid date")

    def check_timestamp(value, label, required=False):
        if value in ("", None):
            if required:
                _bad(f"{label} is required")
            return None
        try:
            return d.parse_timestamp(value, label)
        except ValidationError:
            _bad(f"{label} {value!r} is not a valid timestamp")

    for table, rows in tables.items():
        for row in rows:
            for column, value in row.items():
                if column.endswith("_on"):
                    check_date(value, f"{table}.{column}")
                elif column.endswith("_at"):
                    check_timestamp(value, f"{table}.{column}")
                if column in ("active", "acknowledged",
                              "qc_passed") and value not in (0, 1):
                    _bad(f"{table}.{column} must be 0 or 1")

    seen_emails, seen_phones = {}, {}
    for customer in tables["customers"]:
        if not customer["phone"] and not customer["email"]:
            _bad(f"customer {customer['id']} has no phone or email")
        if customer["email"]:
            try:
                cleaned = d.validate_email(customer["email"])
            except ValidationError:
                _bad(f"customer {customer['id']} email is invalid")
            if cleaned != customer["email"]:
                _bad(f"customer {customer['id']} email must be "
                     "stored lower-case")
        if customer["phone"] and len(
                d.normalize_phone(customer["phone"])) < 5:
            _bad(f"customer {customer['id']} phone is invalid")
        if customer["active"]:
            if customer["email"]:
                if customer["email"] in seen_emails:
                    _bad("two active customers share an email")
                seen_emails[customer["email"]] = customer["id"]
            phone = d.normalize_phone(customer["phone"])
            if phone:
                if phone in seen_phones:
                    _bad("two active customers share a phone")
                seen_phones[phone] = customer["id"]
        if customer["account_balance_cents"] \
                > customer["credit_limit_cents"]:
            _bad(f"customer {customer['id']} account balance "
                 "exceeds the credit limit")

    for member in tables["staff"]:
        for field in ("piece_rate_bps", "commission_bps"):
            if not 0 <= member[field] <= 10000:
                _bad(f"staff {member['id']} {field} out of range")
    for service in tables["service_catalog"]:
        if not 0 <= service["turnaround_days"] <= 365:
            _bad(f"service {service['code']} turnaround out of "
                 "range")

    lines_by_job, lines_by_item = {}, {}
    for line in tables["job_lines"]:
        if line["quantity"] < 1:
            _bad("job line quantity must be positive")
        if line["line_total_cents"] != line["quantity"] \
                * line["unit_cents"]:
            _bad("job line total does not equal quantity x unit")
        item = items.get(line["item_id"])
        if item is None or item["job_id"] != line["job_id"]:
            _bad("job line item does not belong to its job")
        if line["service_id"] is not None:
            service = services.get(line["service_id"])
            if service is None \
                    or line["service_code"] != service["code"] \
                    or line["category"] != service["category"]:
                _bad("job line service code/category does not "
                     "match the catalog service")
        elif line["service_code"]:
            _bad("job line has a service code but no service")
        lines_by_job.setdefault(line["job_id"], []).append(line)
        lines_by_item.setdefault(line["item_id"], []).append(line)
    items_by_job = {}
    for item in tables["job_items"]:
        items_by_job.setdefault(item["job_id"], []).append(item)
        if not lines_by_item.get(item["id"]):
            _bad(f"item {item['tag_code']} has no service lines")
        needs_ack = item["condition"] in d.ACK_CONDITIONS \
            or item["material"] in d.ACK_MATERIALS
        if needs_ack and not item["acknowledged"]:
            _bad(f"item {item['tag_code']} lacks the intake "
                 "acknowledgment its condition requires")

    item_status_by_job = {
        "received": ("received", "lost", "damaged"),
        "assessed": ("received", "lost", "damaged"),
        "in_progress": ("received", "in_progress", "lost",
                        "damaged"),
        "quality_check": ("received", "in_progress", "lost",
                          "damaged"),
        "ready": ("ready", "picked_up", "lost", "damaged"),
        "unclaimed": ("ready", "picked_up", "lost", "damaged"),
        "picked_up": ("picked_up", "lost", "damaged"),
        "cancelled": ("returned", "lost", "damaged"),
        "disposed": ("disposed", "picked_up", "lost", "damaged"),
    }

    paid_by_job, refunded_by_job = {}, {}
    for payment in tables["payments"]:
        if payment["amount_cents"] <= 0:
            _bad("payment amounts must be positive")
        if not -1 <= payment.get("commission_bps", -1) <= 10000:
            _bad("payment commission_bps out of range")
        check_date(payment["paid_on"], "payments.paid_on",
                   required=True)
        if payment["job_id"] is not None:
            paid_by_job[payment["job_id"]] = paid_by_job.get(
                payment["job_id"], 0) + payment["amount_cents"]
    for refund in tables["refunds"]:
        if refund["amount_cents"] <= 0:
            _bad("refund amounts must be positive")
        if not -1 <= refund.get("commission_bps", -1) <= 10000:
            _bad("refund commission_bps out of range")
        check_date(refund["refunded_on"], "refunds.refunded_on",
                   required=True)
        if refund["job_id"] is not None:
            refunded_by_job[refund["job_id"]] = \
                refunded_by_job.get(refund["job_id"], 0) \
                + refund["amount_cents"]

    for job in tables["jobs"]:
        label = f"job {job['ticket_number']}"
        if not 0 <= job["discount_bps"] <= 10000:
            _bad(f"{label} discount_bps out of range")
        if not 0 <= job["deposit_percent"] <= 100:
            _bad(f"{label} deposit_percent out of range")
        intake = check_date(job["intake_on"], "jobs.intake_on",
                            required=True)
        promised = check_date(job["promised_on"],
                              "jobs.promised_on", required=True)
        if promised < intake:
            _bad(f"{label} promised before intake")
        for field in ("assessed_on", "ready_on", "picked_up_on",
                      "cancelled_on", "disposed_on",
                      "storage_assessed_through"):
            day = check_date(job[field], f"jobs.{field}")
            if day is not None and day < intake:
                _bad(f"{label} {field} precedes intake")
        if job["status"] in ("ready", "unclaimed", "picked_up",
                             "disposed"):
            if not job["ready_on"]:
                _bad(f"{label} is {job['status']} without a "
                     "ready date")
            if not job["qc_passed"]:
                _bad(f"{label} is {job['status']} without a QC "
                     "pass")
        if job["status"] == "picked_up" and not job["picked_up_on"]:
            _bad(f"{label} picked up without a pickup date")
        if job["picked_up_on"] and job["ready_on"] \
                and job["picked_up_on"] < job["ready_on"]:
            _bad(f"{label} picked up before it was ready")
        if job["status"] == "cancelled" \
                and not job["cancelled_on"]:
            _bad(f"{label} cancelled without a cancel date")
        if job["status"] == "disposed" and not job["disposed_on"]:
            _bad(f"{label} disposed without a disposal date")
        if job["storage_assessed_through"] and not job["ready_on"]:
            _bad(f"{label} storage assessed before ready")
        subtotal = sum(l["line_total_cents"]
                       for l in lines_by_job.get(job["id"], []))
        if subtotal != job["subtotal_cents"]:
            _bad(f"{label} subtotal does not match its lines")
        rush = d.percent_of(
            subtotal, d.RUSH_SURCHARGE_BPS[job["rush_level"]])
        if rush != job["rush_cents"]:
            _bad(f"{label} rush fee mismatch")
        discount = job["discount_cents"] + d.percent_of(
            subtotal + rush, job["discount_bps"])
        if discount > subtotal + rush:
            _bad(f"{label} discount exceeds its subtotal")
        total = subtotal + rush - discount \
            + job["storage_fee_cents"]
        if total != job["total_cents"]:
            _bad(f"{label} total mismatch")
        deposit_due = (total * job["deposit_percent"] + 99) // 100 \
            if job["deposit_percent"] else 0
        if deposit_due != job["deposit_due_cents"]:
            _bad(f"{label} deposit due does not recompute from "
                 "its total and deposit percent")
        if not items_by_job.get(job["id"]):
            _bad(f"{label} has no items")
        allowed_item = item_status_by_job[job["status"]]
        for item in items_by_job[job["id"]]:
            if item["status"] not in allowed_item:
                _bad(f"{label} is {job['status']} but item "
                     f"{item['tag_code']} is {item['status']}")
        net_paid = paid_by_job.get(job["id"], 0) \
            - refunded_by_job.get(job["id"], 0)
        if net_paid > total:
            _bad(f"{label} is overpaid")
        if refunded_by_job.get(job["id"], 0) \
                > paid_by_job.get(job["id"], 0):
            _bad(f"{label} refunds exceed payments")

    for payment in tables["payments"]:
        kind, method = payment["kind"], payment["method"]
        if kind in ("deposit", "payment"):
            job = jobs.get(payment["job_id"]) \
                if payment["job_id"] is not None else None
            if job is None:
                _bad("job payment without a job")
            if payment["customer_id"] != job["customer_id"]:
                _bad("job payment customer does not match the job")
            if payment["currency"] != job["currency"]:
                _bad("job payment currency does not match the job")
            if payment["retail_sale_id"] is not None:
                _bad("job payment tied to a retail sale")
            if payment["paid_on"] < job["intake_on"]:
                _bad("job payment predates intake")
            if method == "account" and kind != "payment":
                _bad("account charge recorded as a deposit")
            if method == "gift_card":
                card = cards.get(payment["gift_card_id"]) \
                    if payment["gift_card_id"] else None
                if card is None:
                    _bad("gift-card payment without a gift card")
                if card["currency"] != payment["currency"]:
                    _bad("gift-card payment currency mismatch")
            elif payment["gift_card_id"] is not None:
                _bad("non-gift-card payment tied to a gift card")
        elif kind == "account_settlement":
            if payment["job_id"] is not None \
                    or payment["retail_sale_id"] is not None \
                    or payment["gift_card_id"] is not None:
                _bad("account settlement tied to a job/sale/card")
            if payment["customer_id"] is None:
                _bad("account settlement without a customer")
            if method in ("account", "gift_card"):
                _bad("account settled by account/gift card")
        elif kind == "retail":
            sale = sales.get(payment["retail_sale_id"]) \
                if payment["retail_sale_id"] is not None else None
            if sale is None:
                _bad("retail payment without a sale")
            if payment["job_id"] is not None:
                _bad("retail payment tied to a job")
            if payment["customer_id"] != sale["customer_id"]:
                _bad("retail payment customer mismatch")
            if payment["currency"] != sale["currency"]:
                _bad("retail payment currency mismatch")
            if method == "account":
                _bad("retail sale charged to account")
            if method == "gift_card":
                if not payment["gift_card_id"]:
                    _bad("gift-card retail payment without a card")
            elif payment["gift_card_id"] is not None:
                _bad("non-gift-card retail payment tied to a card")
            if payment["paid_on"] < sale["sold_on"]:
                _bad("retail payment predates the sale")
        elif kind == "gift_card_sale":
            card = cards.get(payment["gift_card_id"]) \
                if payment["gift_card_id"] else None
            if card is None:
                _bad("gift-card sale without a gift card")
            if payment["job_id"] is not None \
                    or payment["retail_sale_id"] is not None:
                _bad("gift-card sale tied to a job/sale")
            if payment["customer_id"] != card["customer_id"]:
                _bad("gift-card sale customer mismatch")
            if payment["currency"] != card["currency"]:
                _bad("gift-card sale currency mismatch")
            if method in ("gift_card", "account"):
                _bad("gift card bought by gift card/account")
            if payment["paid_on"] < card["issued_on"]:
                _bad("gift-card sale predates the card")

    for customer in tables["customers"]:
        charged = sum(
            p["amount_cents"] for p in tables["payments"]
            if p["customer_id"] == customer["id"]
            and p["method"] == "account")
        settled = sum(
            p["amount_cents"] for p in tables["payments"]
            if p["customer_id"] == customer["id"]
            and p["kind"] == "account_settlement")
        account_refunded = sum(
            r["amount_cents"] for r in tables["refunds"]
            if r["customer_id"] == customer["id"]
            and r["method"] == "account")
        if charged - settled - account_refunded \
                != customer["account_balance_cents"]:
            _bad(f"customer {customer['id']} account balance "
                 "does not recompute from charges, settlements "
                 "and account refunds")

    def settled_by_method(job):
        charges = []
        for other in sorted(
                (j for j in tables["jobs"]
                 if j["customer_id"] == job["customer_id"]),
                key=lambda j: j["id"]):
            charged = sum(
                p["amount_cents"] for p in tables["payments"]
                if p["job_id"] == other["id"]
                and p["method"] == "account")
            refunded = sum(
                r["amount_cents"] for r in tables["refunds"]
                if r["job_id"] == other["id"]
                and r["method"] == "account")
            charges.append([other["id"],
                            max(0, charged - refunded)])
        settled = {}
        for settlement in sorted(
                (p for p in tables["payments"]
                 if p["customer_id"] == job["customer_id"]
                 and p["kind"] == "account_settlement"),
                key=lambda p: p["id"]):
            remaining = settlement["amount_cents"]
            for charge in charges:
                if remaining <= 0:
                    break
                take = min(remaining, charge[1])
                if take <= 0:
                    continue
                charge[1] -= take
                remaining -= take
                if charge[0] == job["id"]:
                    settled[settlement["method"]] = settled.get(
                        settlement["method"], 0) + take
        return settled

    for job in tables["jobs"]:
        refundable = {}
        for payment in tables["payments"]:
            if payment["job_id"] == job["id"]:
                refundable[payment["method"]] = refundable.get(
                    payment["method"], 0) + payment["amount_cents"]
        for method, amount in settled_by_method(job).items():
            refundable["account"] = refundable.get("account", 0) \
                - amount
            refundable[method] = refundable.get(method, 0) + amount
        refunded_by_method = {}
        for refund in tables["refunds"]:
            if refund["job_id"] == job["id"]:
                refunded_by_method[refund["method"]] = \
                    refunded_by_method.get(refund["method"], 0) \
                    + refund["amount_cents"]
        for method, amount in refunded_by_method.items():
            if amount > refundable.get(method, 0):
                _bad(f"job {job['ticket_number']} refunds by "
                     f"{method} exceed what was collected by "
                     "that route")

    for refund in tables["refunds"]:
        if (refund["job_id"] is None) \
                == (refund["retail_sale_id"] is None):
            _bad("refund must belong to exactly one job or sale")
        if refund["job_id"] is not None:
            job = jobs[refund["job_id"]]
            if refund["customer_id"] != job["customer_id"]:
                _bad("refund customer does not match the job")
            if refund["currency"] != job["currency"]:
                _bad("refund currency does not match the job")
            if refund["refunded_on"] < job["intake_on"]:
                _bad("refund predates intake")
        else:
            sale = sales[refund["retail_sale_id"]]
            if refund["customer_id"] != sale["customer_id"]:
                _bad("retail refund customer mismatch")
            if refund["currency"] != sale["currency"]:
                _bad("retail refund currency mismatch")
            if refund["method"] == "account":
                _bad("retail refund to account")
            if refund["refunded_on"] < sale["sold_on"]:
                _bad("retail refund predates the sale")
        if refund["method"] == "gift_card":
            card = cards.get(refund["gift_card_id"]) \
                if refund["gift_card_id"] else None
            if card is None:
                _bad("gift-card refund without a gift card")
            if card["currency"] != refund["currency"]:
                _bad("gift-card refund currency mismatch")
            if card["customer_id"] is not None \
                    and refund["customer_id"] is not None \
                    and card["customer_id"] != refund["customer_id"]:
                _bad("gift-card refund landed on another "
                     "customer's card")
        elif refund["gift_card_id"] is not None:
            _bad("non-gift-card refund tied to a gift card")

    for card in tables["gift_cards"]:
        check_date(card["issued_on"], "gift_cards.issued_on",
                   required=True)
        if card["expires_on"] and card["expires_on"] \
                < card["issued_on"]:
            _bad(f"gift card {card['code']} expires before issue")
        if card["initial_cents"] <= 0:
            _bad(f"gift card {card['code']} initial value must "
                 "be positive")
        if card["status"] == "active" \
                and card["balance_cents"] <= 0:
            _bad(f"gift card {card['code']} active with no "
                 "balance")
        if card["status"] in ("exhausted", "cancelled") \
                and card["balance_cents"] != 0:
            _bad(f"gift card {card['code']} is "
                 f"{card['status']} with a balance")
        entries = sorted(
            (e for e in tables["gift_card_ledger"]
             if e["gift_card_id"] == card["id"]),
            key=lambda e: e["id"])
        if not entries:
            _bad(f"gift card {card['code']} has no ledger")
        running = 0
        for index, entry in enumerate(entries):
            delta = entry["delta_cents"]
            if entry["kind"] == "issue" and delta <= 0:
                _bad("gift ledger issue must be positive")
            if entry["kind"] == "redeem" and delta >= 0:
                _bad("gift ledger redeem must be negative")
            if entry["kind"] == "refund" and delta <= 0:
                _bad("gift ledger refund must be positive")
            if entry["kind"] == "cancel" and delta > 0:
                _bad("gift ledger cancel must not be positive")
            if entry["kind"] == "expire" and delta != 0:
                _bad("gift ledger expire must not move money")
            if index == 0 and (entry["kind"] != "issue"
                               or delta != card["initial_cents"]):
                _bad(f"gift card {card['code']} ledger does not "
                     "start with its issue amount")
            if index > 0 and entry["kind"] == "issue":
                _bad(f"gift card {card['code']} issued twice")
            running += delta
            if running < 0:
                _bad(f"gift card {card['code']} ledger goes "
                     "negative")
            if entry["balance_after_cents"] != running:
                _bad(f"gift card {card['code']} ledger "
                     "balance_after does not match the running "
                     "balance")
            if entry["job_id"] is not None and jobs[
                    entry["job_id"]]["currency"] \
                    != card["currency"]:
                _bad("gift ledger job currency mismatch")
            if entry["retail_sale_id"] is not None and sales[
                    entry["retail_sale_id"]]["currency"] \
                    != card["currency"]:
                _bad("gift ledger sale currency mismatch")
        if running != card["balance_cents"]:
            _bad(f"gift card {card['code']} balance does not "
                 "match its ledger")

    for item in tables["inventory_items"]:
        moves = sorted(
            (m for m in tables["stock_moves"]
             if m["item_id"] == item["id"]),
            key=lambda m: m["id"])
        running = 0
        for move in moves:
            if move["delta"] == 0:
                _bad(f"stock move for {item['sku']} is zero")
            if move["reason"] in ("consume", "job_return") \
                    and move["job_id"] is None:
                _bad("consume/job_return move without a job")
            if move["reason"] in ("retail_sale", "retail_return") \
                    and move["retail_sale_id"] is None:
                _bad("retail stock move without a sale")
            if move["reason"] in ("receive", "adjust", "damage",
                                  "count") and (
                    move["job_id"] is not None
                    or move["retail_sale_id"] is not None):
                _bad("manual stock move tied to a job/sale")
            running += move["delta"]
            if running < 0:
                _bad(f"item {item['sku']} stock goes negative")
            if move["balance_after"] != running:
                _bad(f"item {item['sku']} stock move "
                     "balance_after does not match the running "
                     "quantity")
        if running != item["quantity"]:
            _bad(f"item {item['sku']} quantity does not match "
                 "its stock moves")

    for sale in tables["retail_sales"]:
        check_date(sale["sold_on"], "retail_sales.sold_on",
                   required=True)
        lines = [l for l in tables["retail_sale_lines"]
                 if l["sale_id"] == sale["id"]]
        if not lines:
            _bad(f"sale {sale['id']} has no lines")
        for line in lines:
            if line["quantity"] < 1 \
                    or line["returned_quantity"] > line["quantity"]:
                _bad(f"sale {sale['id']} returned more than sold")
            if line["line_total_cents"] != line["quantity"] \
                    * line["unit_cents"]:
                _bad(f"sale {sale['id']} line total mismatch")
        if sum(l["line_total_cents"] for l in lines) \
                != sale["subtotal_cents"]:
            _bad(f"sale {sale['id']} subtotal mismatch")
        if sale["discount_cents"] > sale["subtotal_cents"]:
            _bad(f"sale {sale['id']} discount exceeds subtotal")
        if sale["subtotal_cents"] - sale["discount_cents"] \
                != sale["total_cents"]:
            _bad(f"sale {sale['id']} total mismatch")
        refund_rows = [r for r in tables["refunds"]
                       if r["retail_sale_id"] == sale["id"]]
        if sum(r["amount_cents"] for r in refund_rows) \
                != sale["refunded_cents"]:
            _bad(f"sale {sale['id']} refunded amount does not "
                 "match its refund rows")
        if sale["refunded_cents"] > sale["total_cents"]:
            _bad(f"sale {sale['id']} refunds exceed its total")
        all_returned = all(
            l["returned_quantity"] >= l["quantity"] for l in lines)
        any_returned = any(
            l["returned_quantity"] > 0 for l in lines)
        expected_status = "returned" if all_returned else (
            "partially_returned" if any_returned else "completed")
        if sale["status"] != expected_status:
            _bad(f"sale {sale['id']} status {sale['status']} "
                 f"does not match its returns ({expected_status})")
        collected = sum(
            p["amount_cents"] for p in tables["payments"]
            if p["retail_sale_id"] == sale["id"]
            and p["kind"] == "retail")
        if collected != sale["total_cents"]:
            _bad(f"sale {sale['id']} payments do not match its "
                 "total")
        for method in ("cash", "card", "bank_transfer", "other"):
            refunded = sum(
                r["amount_cents"] for r in refund_rows
                if r["method"] == method)
            paid_method = sum(
                p["amount_cents"] for p in tables["payments"]
                if p["retail_sale_id"] == sale["id"]
                and p["method"] == method)
            if refunded > paid_method:
                _bad(f"sale {sale['id']} refunds by {method} "
                     "exceed collections by that route")

    invoice_lines = {}
    for line in tables["invoice_lines"]:
        if line["quantity"] < 0 or line["line_total_cents"] \
                != line["quantity"] * line["unit_cents"]:
            _bad("invoice line total does not equal "
                 "quantity x unit")
        invoice_lines.setdefault(line["invoice_id"], []).append(line)
    invoiced_by_job, invoiced_by_sale = {}, {}
    for invoice in tables["invoices"]:
        label = f"invoice {invoice['number']}"
        if not 0 <= invoice["vat_bps"] <= 10000:
            _bad(f"{label} vat_bps out of range")
        if invoice["total_cents"] <= 0:
            _bad(f"{label} total must be positive")
        check_date(invoice["issued_on"], "invoices.issued_on",
                   required=True)
        if invoice["due_on"] and invoice["due_on"] \
                < invoice["issued_on"]:
            _bad(f"{label} due before it was issued")
        if (invoice["job_id"] is None) \
                == (invoice["retail_sale_id"] is None):
            _bad(f"{label} must belong to exactly one job or "
                 "sale")
        if invoice["job_id"] is not None:
            job = jobs[invoice["job_id"]]
            if invoice["kind"] not in ("standard",
                                       "supplementary"):
                _bad(f"{label} kind does not match a job invoice")
            if invoice["customer_id"] != job["customer_id"]:
                _bad(f"{label} customer does not match the job")
            if invoice["currency"] != job["currency"]:
                _bad(f"{label} currency does not match the job")
            if invoice["issued_on"] < job["intake_on"]:
                _bad(f"{label} issued before intake")
            if invoice["status"] != "void":
                invoiced_by_job[invoice["job_id"]] = \
                    invoiced_by_job.get(invoice["job_id"], 0) \
                    + invoice["total_cents"]
        else:
            sale = sales[invoice["retail_sale_id"]]
            if invoice["kind"] != "retail":
                _bad(f"{label} kind does not match a retail "
                     "invoice")
            if invoice["customer_id"] != sale["customer_id"]:
                _bad(f"{label} customer does not match the sale")
            if invoice["currency"] != sale["currency"]:
                _bad(f"{label} currency does not match the sale")
            if invoice["issued_on"] < sale["sold_on"]:
                _bad(f"{label} issued before the sale")
            if invoice["status"] != "void":
                if invoice["retail_sale_id"] in invoiced_by_sale:
                    _bad(f"sale {sale['id']} has two live "
                         "invoices")
                invoiced_by_sale[invoice["retail_sale_id"]] = \
                    invoice["total_cents"]
                if invoice["total_cents"] > sale["total_cents"] \
                        - sale["refunded_cents"]:
                    _bad(f"{label} exceeds the sale's net total")
        lines = invoice_lines.get(invoice["id"], [])
        if not lines:
            _bad(f"{label} has no lines")
        if sum(l["line_total_cents"] for l in lines) \
                != invoice["total_cents"]:
            _bad(f"{label} lines do not sum to its total")
        net, vat = d.vat_split(invoice["total_cents"],
                               invoice["vat_bps"])
        if net != invoice["subtotal_cents"] \
                or vat != invoice["vat_cents"]:
            _bad(f"{label} VAT split mismatch")
    for job_id, invoiced in invoiced_by_job.items():
        if invoiced > jobs[job_id]["total_cents"]:
            _bad(f"job {jobs[job_id]['ticket_number']} is "
                 "invoiced beyond its total")

    approved_by_job = {}
    for claim in tables["claims"]:
        job = jobs[claim["job_id"]]
        if job["status"] == "cancelled":
            _bad(f"claim {claim['id']} is on a cancelled job")
        if claim["customer_id"] != job["customer_id"]:
            _bad(f"claim {claim['id']} customer mismatch")
        if claim["currency"] != job["currency"]:
            _bad(f"claim {claim['id']} currency mismatch")
        if claim["item_id"] is not None and items[
                claim["item_id"]]["job_id"] != claim["job_id"]:
            _bad(f"claim {claim['id']} item belongs to another "
                 "job")
        check_date(claim["opened_on"], "claims.opened_on",
                   required=True)
        if claim["claimed_cents"] <= 0 or claim["cap_cents"] <= 0:
            _bad(f"claim {claim['id']} claimed/cap must be "
                 "positive")
        if claim["approved_cents"] > claim["claimed_cents"]:
            _bad(f"claim {claim['id']} approved beyond claimed")
        if claim["approved_cents"] > claim["cap_cents"]:
            _bad(f"claim {claim['id']} approved beyond its "
                 "liability cap")
        if claim["paid_cents"] > claim["approved_cents"]:
            _bad(f"claim {claim['id']} paid beyond approved")
        if claim["status"] in ("open", "investigating"):
            if claim["approved_cents"] or claim["paid_cents"]:
                _bad(f"claim {claim['id']} is {claim['status']} "
                     "with approved/paid amounts")
            if claim["resolved_on"]:
                _bad(f"claim {claim['id']} resolved while open")
        if claim["status"] == "approved" and claim["resolved_on"]:
            _bad(f"claim {claim['id']} resolved while approved")
        if claim["status"] == "paid":
            if claim["paid_cents"] != claim["approved_cents"]:
                _bad(f"claim {claim['id']} is paid but paid "
                     "amount differs from approved")
            if not claim["resolved_on"]:
                _bad(f"claim {claim['id']} paid without a "
                     "resolved date")
        if claim["status"] == "rejected":
            if claim["paid_cents"]:
                _bad(f"claim {claim['id']} rejected with payments")
            if not claim["resolved_on"]:
                _bad(f"claim {claim['id']} rejected without a "
                     "resolved date")
        if claim["status"] in ("approved", "paid"):
            entry = approved_by_job.setdefault(
                claim["job_id"], [0, 0])
            entry[0] += claim["approved_cents"]
            entry[1] = max(entry[1], claim["cap_cents"])
    for job_id, (approved, cap) in approved_by_job.items():
        if approved > cap:
            _bad(f"job {jobs[job_id]['ticket_number']} aggregate "
                 "approved claims exceed the liability cap")

    for payout in tables["payouts"]:
        if payout["amount_cents"] <= 0:
            _bad("payout amounts must be positive")
        check_date(payout["paid_on"], "payouts.paid_on",
                   required=True)
        if payout["kind"] == "claim":
            claim = claims.get(payout["reference_id"])
            if claim is None:
                _bad("claim payout without a claim")
            if payout["customer_id"] != claim["customer_id"] \
                    or payout["currency"] != claim["currency"]:
                _bad("claim payout customer/currency mismatch")
        elif payout["kind"] == "gift_card_refund":
            card = cards.get(payout["reference_id"])
            if card is None:
                _bad("gift-card payout without a gift card")
            if card["status"] != "cancelled":
                _bad("gift-card payout on a card that is not "
                     "cancelled")
            if payout["customer_id"] != card["customer_id"] \
                    or payout["currency"] != card["currency"]:
                _bad("gift-card payout customer/currency mismatch")
    for claim in tables["claims"]:
        paid_out = sum(
            p["amount_cents"] for p in tables["payouts"]
            if p["kind"] == "claim"
            and p["reference_id"] == claim["id"])
        if paid_out != claim["paid_cents"]:
            _bad(f"claim {claim['id']} payouts do not match its "
                 "paid amount")

    for assignment in tables["assignments"]:
        if not 0 <= assignment["piece_rate_bps"] <= 10000:
            _bad("assignment piece_rate_bps out of range")
        if not 0 <= assignment["minutes"] <= 24 * 60:
            _bad("assignment minutes out of range")
        job = jobs[assignment["job_id"]]
        if assignment.get("currency") \
                and assignment["currency"] != job["currency"]:
            _bad("assignment currency does not match its job")
        started = check_timestamp(assignment["started_at"],
                                  "assignments.started_at")
        finished = check_timestamp(assignment["finished_at"],
                                   "assignments.finished_at")
        if assignment["status"] == "assigned" and (
                started or finished):
            _bad("assigned assignment already has start/finish")
        if assignment["status"] == "in_progress" and (
                not started or finished):
            _bad("in-progress assignment start/finish mismatch")
        if assignment["status"] == "done" and not finished:
            _bad("done assignment without a finish time")
        if started and finished:
            if finished < started:
                _bad("assignment finishes before it starts")
            elapsed = int((finished - started)
                          .total_seconds()) // 60
            if assignment["status"] == "done" \
                    and assignment["minutes"] > elapsed:
                _bad("assignment minutes exceed its "
                     "start/finish times")
    shifts_by_staff = {}
    for shift in tables["shifts"]:
        start = check_timestamp(shift["starts_at"],
                                "shifts.starts_at", required=True)
        end = check_timestamp(shift["ends_at"], "shifts.ends_at",
                              required=True)
        if end <= start:
            _bad("shift ends before it starts")
        minutes = int((end - start).total_seconds()) // 60
        if minutes < 1 or minutes > 24 * 60 \
                or shift["minutes"] != minutes:
            _bad("shift minutes do not match its start/end")
        if not shift.get("deleted_at"):
            shifts_by_staff.setdefault(
                shift["staff_id"], []).append((start, end))
    for staff_id, spans in shifts_by_staff.items():
        spans.sort()
        for (start_a, end_a), (start_b, end_b) in zip(
                spans, spans[1:]):
            if start_b < end_a:
                _bad(f"staff {staff_id} has overlapping shifts")
    for warning in tables["warnings"]:
        check_date(warning["warned_on"], "warnings.warned_on",
                   required=True)
        job = jobs[warning["job_id"]]
        if job["ready_on"] and warning["warned_on"] \
                < job["ready_on"]:
            _bad("warning predates the ready date")
    for expense in tables["expenses"]:
        if expense["amount_cents"] <= 0:
            _bad("expense amounts must be positive")
        check_date(expense["spent_on"], "expenses.spent_on",
                   required=True)

    retired_seen = set()
    for row in tables.get("retired_identifiers", []):
        if row["kind"] not in ("ticket", "tag", "invoice",
                               "gift_card"):
            _bad(f"retired identifier kind {row['kind']!r} is "
                 "unknown")
        if not row["value"]:
            _bad("retired identifier value is empty")
        key = (row["kind"], row["value"])
        if key in retired_seen:
            _bad("duplicate retired identifier")
        retired_seen.add(key)

def restore(service, text, confirm_wipe=False):
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError("backup is not valid JSON",
                              "BACKUP") from None
    settings, counters, tables = _validate_backup(service, payload)
    store = service.store
    existing = {table: len(store.all(table)) for table in TABLES
                if table not in ("settings", "counters",
                                 "retired_identifiers")}
    if any(existing.values()) and not confirm_wipe:
        raise ValidationError(
            "restore would replace existing records "
            f"{ {k: v for k, v in existing.items() if v} }; "
            "pass confirm_wipe to proceed", "BACKUP")
    # Identifiers issued by the database being replaced stay retired
    # forever, and counters only move forward.
    retired = []
    for kind, table, column in (
            ("ticket", "jobs", "ticket_number"),
            ("tag", "job_items", "tag_code"),
            ("invoice", "invoices", "number"),
            ("gift_card", "gift_cards", "code")):
        for row in store.all(table):
            retired.append((kind, row[column]))
    current_counters = {name: store.counter_value(name)
                        for name in COUNTER_NAMES}
    with store.transaction():
        store.execute("PRAGMA defer_foreign_keys = ON")
        for table in TABLES:
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            store.execute(f"DELETE FROM {table}")
        for table, rows in tables.items():
            if table == "retired_identifiers":
                continue
            columns = store.columns(table)
            sql = (f"INSERT INTO {table} ({', '.join(columns)}) "
                   f"VALUES ({', '.join('?' for _ in columns)})")
            for row in rows:
                store.execute(sql, [row[c] for c in columns])
        for row in tables.get("retired_identifiers", []):
            store.retire_identifier(row["kind"], row["value"])
        for kind, value in retired:
            store.retire_identifier(kind, value)
        for key, value in settings.items():
            store.set_setting(key, value)
        for name in COUNTER_NAMES:
            floor = max(current_counters[name],
                        counters.get(name, 0),
                        counter_floor_rows(tables, name))
            store.raise_counter(name, floor)
    return {"restored": {table: len(rows)
                         for table, rows in tables.items()},
            "counters": {name: store.counter_value(name)
                         for name in COUNTER_NAMES}}
