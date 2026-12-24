"""CSV import/export and validated JSON backup/restore.

CSV export escapes spreadsheet formula injection. CSV import is
all-or-nothing per file: one bad row rejects the whole file and
nothing is written. JSON backup validation is fail-closed: unknown
fields, booleans posing as integers, floats, dangling references,
duplicate unique values, negative money, broken totals and foreign
app markers are all rejected before anything is written. Restore
merges sequence high-water marks and retires identifiers so invoice,
ticket, gift-card and artwork-tag numbers are never reissued.
"""
from __future__ import annotations

import csv
import io
import json
import re

from . import domain as d
from .errors import ValidationError
from .services import _exact_shares, _validate_setting
from .domain import DEFAULT_SETTINGS
from .store import (APP_MARKER, SCHEMA_VERSION, TABLE_COLUMNS,
                    TABLES, canonical_identifier, is_int_column,
                    sequence_suffix)

EXPORT_KINDS = {
    "customers": ("customers",
                  ("id", "name", "phone", "email", "address",
                   "source", "credit_limit_cents",
                   "account_balance_cents", "notes", "active")),
    "staff": ("staff",
              ("id", "name", "role", "email", "phone",
               "hourly_rate_cents", "piece_rate_bps",
               "commission_bps", "certification",
               "certification_expires_on", "insurance_expires_on",
               "notes", "active")),
    "services": ("service_catalog",
                 ("id", "code", "name", "category", "unit",
                  "price_cents", "turnaround_days", "notes",
                  "active")),
    "inventory": ("inventory_items",
                  ("id", "sku", "name", "category", "unit",
                   "price_basis", "quantity", "reorder_level",
                   "cost_cents", "retail_price_cents",
                   "profile_width_mm", "sheet_width_mm",
                   "sheet_height_mm", "supplier", "notes",
                   "active")),
    "artworks": ("artworks",
                 ("id", "tag_code", "customer_id", "title",
                  "artist", "medium", "year_created", "width_mm",
                  "height_mm", "depth_mm",
                  "declared_value_cents", "currency",
                  "condition_grade", "condition_report",
                  "provenance_notes", "photo_refs", "status",
                  "insurance_expires_on", "notes", "active")),
    "jobs": ("jobs",
             ("id", "ticket_number", "customer_id", "artwork_id",
              "kind", "status", "currency", "mat_border_mm",
              "moulding_width_mm", "glass_type", "mat_type",
              "materials_cents", "subtotal_cents",
              "discount_cents", "storage_fee_cents", "total_cents",
              "intake_on", "promised_on", "ready_on")),
    "payments": ("payments",
                 ("id", "kind", "job_id", "retail_sale_id",
                  "customer_id", "amount_cents", "method",
                  "currency", "reference", "created_at")),
    "invoices": ("invoices",
                 ("id", "number", "kind", "job_id",
                  "retail_sale_id", "customer_id", "status",
                  "currency", "vat_bps", "net_cents", "vat_cents",
                  "gross_cents", "issued_on")),
    "gift_cards": ("gift_cards",
                   ("id", "code", "status", "currency",
                    "initial_cents", "balance_cents", "issued_on",
                    "expires_on")),
    "claims": ("claims",
               ("id", "job_id", "artwork_id", "kind", "status",
                "currency", "claimed_cents", "approved_cents",
                "paid_cents", "cap_cents",
                "frozen_declared_cents", "description")),
    "expenses": ("expenses",
                 ("id", "category", "description", "amount_cents",
                  "currency", "spent_on", "notes")),
    "cut_records": ("cut_records",
                    ("id", "job_id", "item_id", "material_kind",
                     "required_mm", "required_area_mm2", "sheets",
                     "waste_mm", "waste_area_mm2",
                     "utilization_bps", "pieces")),
}
IMPORT_KINDS = ("customers", "staff", "services", "inventory",
                "artworks", "expenses")

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "|", "%")


# Whitespace and invisible format characters spreadsheets may
# skip before a formula: vertical tab, form feed, NBSP, em space,
# BOM and zero-width characters included.
_CELL_LEADERS = (" \t\r\n\x0b\x0c\xa0\u2000\u2001\u2002"
                 "\u2003\u2004\u2005\u2006\u2007\u2008\u2009"
                 "\u200a\u202f\u205f\u3000\ufeff\u200b\u200c"
                 "\u200d\u2060\u00ad")


def escape_cell(value):
    """Neutralise spreadsheet formula injection in exported cells."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    text = str(value)
    stripped = text.lstrip(_CELL_LEADERS)
    if text[:1] in _FORMULA_PREFIXES or \
            stripped[:1] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def export_csv(service, kind):
    if kind not in EXPORT_KINDS:
        raise ValidationError(
            f"unknown export kind {kind!r}; choose from: "
            + ", ".join(sorted(EXPORT_KINDS)))
    table, columns = EXPORT_KINDS[kind]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in service.store.all(table):
        writer.writerow([escape_cell(row.get(column, ""))
                         for column in columns])
    return buffer.getvalue()


def _int_cell(row, field, default=0):
    raw = (row.get(field) or "").strip()
    if raw == "":
        return default
    # Strict decimal only: int() would also accept "1_000",
    # "+1000" and non-ASCII digits.
    if not re.fullmatch(r"-?[0-9]+", raw):
        raise ValidationError(f"{field} must be an integer, "
                              f"got {raw!r}")
    return int(raw)


def _text_cell(row, field):
    return (row.get(field) or "").strip()


def import_csv(service, kind, text):
    if kind not in IMPORT_KINDS:
        raise ValidationError(
            f"unknown import kind {kind!r}; choose from: "
            + ", ".join(IMPORT_KINDS))
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty")
    reader = csv.DictReader(
        io.StringIO(text.lstrip("\ufeff")))
    if reader.fieldnames is None:
        raise ValidationError("CSV needs a header row")
    headers = [h.strip().lstrip("\ufeff").strip()
               for h in reader.fieldnames if h and h.strip()]
    if len(headers) != len(set(headers)):
        raise ValidationError(
            "CSV header has duplicate columns")
    allowed = set(EXPORT_KINDS[kind][1])
    unknown = sorted(set(headers) - allowed)
    if unknown:
        raise ValidationError(
            f"unknown CSV columns: {', '.join(unknown)}")
    rows = []
    for raw in reader:
        if raw is None or all(
                not (v or "").strip() for v in raw.values()
                if v is not None):
            continue
        if None in raw and raw[None]:
            raise ValidationError(
                "a CSV row has more cells than the header")
        rows.append({(k or "").strip().lstrip("\ufeff").strip():
                     (v or "") for k, v in raw.items() if k})
    if not rows:
        raise ValidationError("CSV has no data rows")
    # All-or-nothing: every row imports inside one transaction.
    with service.store.transaction():
        imported = []
        for index, row in enumerate(rows, start=2):
            try:
                imported.append(_import_row(service, kind, row))
            except Exception as exc:
                from .errors import FrameDeskError
                if not isinstance(exc, FrameDeskError):
                    raise
                raise ValidationError(
                    f"CSV line {index}: {exc}") from exc
    return {"kind": kind, "imported": len(imported),
            "ids": [row["id"] for row in imported]}


def _import_row(service, kind, row):
    if kind == "customers":
        return service.add_customer(
            _text_cell(row, "name"),
            phone=_text_cell(row, "phone"),
            email=_text_cell(row, "email"),
            address=_text_cell(row, "address"),
            source=_text_cell(row, "source") or "walk_in",
            credit_limit_cents=_int_cell(row,
                                         "credit_limit_cents"),
            notes=_text_cell(row, "notes"))
    if kind == "staff":
        return service.add_staff(
            _text_cell(row, "name"),
            role=_text_cell(row, "role") or "framer",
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
            notes=_text_cell(row, "notes"))
    if kind == "services":
        return service.add_service(
            _text_cell(row, "code"), _text_cell(row, "name"),
            category=_text_cell(row, "category") or "other",
            unit=_text_cell(row, "unit") or "job",
            price_cents=_int_cell(row, "price_cents"),
            turnaround_days=_int_cell(row, "turnaround_days"),
            notes=_text_cell(row, "notes"))
    if kind == "inventory":
        return service.add_inventory_item(
            _text_cell(row, "sku"), _text_cell(row, "name"),
            category=_text_cell(row, "category") or "other",
            unit=_text_cell(row, "unit") or "piece",
            price_basis=_text_cell(row, "price_basis")
            or "per_piece",
            quantity=_int_cell(row, "quantity"),
            reorder_level=_int_cell(row, "reorder_level"),
            cost_cents=_int_cell(row, "cost_cents"),
            retail_price_cents=_int_cell(row,
                                         "retail_price_cents"),
            profile_width_mm=_int_cell(row, "profile_width_mm"),
            sheet_width_mm=_int_cell(row, "sheet_width_mm"),
            sheet_height_mm=_int_cell(row, "sheet_height_mm"),
            supplier=_text_cell(row, "supplier"),
            notes=_text_cell(row, "notes"))
    if kind == "artworks":
        return service.add_artwork(
            customer_id=_int_cell(row, "customer_id"),
            title=_text_cell(row, "title"),
            artist=_text_cell(row, "artist"),
            medium=_text_cell(row, "medium") or "print",
            year_created=_int_cell(row, "year_created"),
            width_mm=_int_cell(row, "width_mm"),
            height_mm=_int_cell(row, "height_mm"),
            depth_mm=_int_cell(row, "depth_mm"),
            declared_value_cents=_int_cell(
                row, "declared_value_cents"),
            currency=_text_cell(row, "currency"),
            condition_grade=_text_cell(row, "condition_grade")
            or "unknown",
            condition_report=_text_cell(row, "condition_report"),
            provenance_notes=_text_cell(row, "provenance_notes"),
            photo_refs=_text_cell(row, "photo_refs"),
            status=_text_cell(row, "status") or "in_studio",
            insurance_expires_on=_text_cell(
                row, "insurance_expires_on"),
            notes=_text_cell(row, "notes"))
    if kind == "expenses":
        return service.add_expense(
            _text_cell(row, "category") or "other",
            _text_cell(row, "description"),
            _int_cell(row, "amount_cents"),
            currency=_text_cell(row, "currency"),
            spent_on=_text_cell(row, "spent_on"),
            notes=_text_cell(row, "notes"))
    raise ValidationError(f"unknown import kind {kind!r}")


# --- JSON backup / restore ------------------------------------------------------

def backup(service):
    tables = {}
    for table in TABLES:
        tables[table] = service.store.all(table)
    return {"app": APP_MARKER, "schema_version": SCHEMA_VERSION,
            "exported_at": service._stamp(), "tables": tables}


def backup_json(service):
    return json.dumps(backup(service), indent=2, sort_keys=True)


def _fail(message):
    raise ValidationError(f"invalid backup: {message}")


# Columns allowed to be negative (deltas and signed invoice
# amounts). supplementary_cents is the running sum of live
# supplementary/credit total_delta_cents on a job or sale, so a
# manual credit larger than any supplementary charge makes it
# legitimately negative; the cross-checks below pin it to that
# exact sum (and reject a non-zero value with no live invoice),
# so a tampered negative still fails.
_SIGNED_COLUMNS = {"delta", "delta_cents", "total_delta_cents",
                   "net_cents", "vat_cents", "gross_cents",
                   "unit_price_cents", "line_total_cents",
                   "supplementary_cents"}
# Foreign keys: column -> table it must reference when non-zero.
_REFERENCES = {
    "customer_id": "customers", "staff_id": "staff",
    "service_id": "service_catalog", "item_id": "inventory_items",
    "artwork_id": "artworks", "job_id": "jobs",
    "retail_sale_id": "retail_sales", "sale_id": "retail_sales",
    "gift_card_id": "gift_cards", "claim_id": "claims",
    "invoice_id": "invoices", "parent_invoice_id": "invoices",
    "payment_id": "payments", "assigned_staff_id": "staff",
    "moulding_item_id": "inventory_items",
    "mat_item_id": "inventory_items",
    "glass_item_id": "inventory_items",
    "backing_item_id": "inventory_items",
}
_UNIQUE_COLUMNS = {
    "service_catalog": ("code",), "inventory_items": ("sku",),
    "jobs": ("ticket_number",), "invoices": ("number",),
    "gift_cards": ("code",), "artworks": ("tag_code",),
    "settings": ("key",), "counters": ("name",),
    "idempotency_keys": ("key",),
}
_ENUM_COLUMNS = {
    ("customers", "source"): d.CUSTOMER_SOURCES,
    ("staff", "role"): d.STAFF_ROLES,
    ("service_catalog", "category"): d.SERVICE_CATEGORIES,
    ("service_catalog", "unit"): d.PRICE_UNITS,
    ("inventory_items", "category"): d.INVENTORY_CATEGORIES,
    ("inventory_items", "unit"): d.INVENTORY_UNITS,
    ("inventory_items", "price_basis"): d.PRICE_BASES,
    ("stock_moves", "reason"): d.STOCK_REASONS,
    ("artworks", "medium"): d.ARTWORK_MEDIA,
    ("artworks", "status"): d.ARTWORK_STATUSES,
    ("artworks", "condition_grade"): d.CONDITION_GRADES,
    ("jobs", "kind"): d.JOB_KINDS,
    ("jobs", "status"): d.JOB_STATUSES,
    ("jobs", "glass_type"): d.GLASS_TYPES,
    ("jobs", "mat_type"): d.MAT_TYPES,
    ("jobs", "mount_type"): d.MOUNT_TYPES,
    ("assignments", "stage"): d.ASSIGNMENT_STAGES,
    ("assignments", "status"): d.ASSIGNMENT_STATUSES,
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
    ("warnings", "channel"): d.WARNING_CHANNELS,
    ("expenses", "category"): d.EXPENSE_CATEGORIES,
    ("cut_records", "material_kind"): (
        "moulding", "mat_board", "glass", "backing"),
}


_LEGACY_COLUMNS = {
    "customers": ("account_currency",),
    "jobs": ("declared_currency", "claim_cap_basis_cents",
             "claim_cap_multiplier", "kerf_mm", "waste_bps"),
    "qc_logs": ("rework_count",),
}


def _fill_legacy_columns(tables):
    """Schema v1 backups lack the frozen v2 fields; reconstruct
    them from the backup's own settings and job figures (never
    from the target database) so cross-validation can run."""
    if not isinstance(tables, dict):
        return tables
    settings = {}
    for row in tables.get("settings", []) \
            if isinstance(tables.get("settings"), list) else []:
        if isinstance(row, dict):
            settings[row.get("key")] = row.get("value")

    def setting_int(key):
        try:
            return int(settings.get(
                key, DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            return int(DEFAULT_SETTINGS[key])

    shop_currency = settings.get(
        "currency", DEFAULT_SETTINGS["currency"])
    filled = {}
    for table, rows in tables.items():
        if not isinstance(rows, list):
            filled[table] = rows
            continue
        new_rows = []
        for row in rows:
            if not isinstance(row, dict):
                new_rows.append(row)
                continue
            row = dict(row)
            if table == "customers":
                row.setdefault(
                    "account_currency",
                    shop_currency
                    if row.get("account_balance_cents") else "")
            elif table == "jobs":
                row.setdefault("declared_currency",
                               row.get("currency", ""))
                row.setdefault(
                    "claim_cap_basis_cents",
                    max(row.get("total_cents", 0),
                        row.get("estimate_cents", 0),
                        row.get("approved_estimate_cents", 0)))
                row.setdefault(
                    "claim_cap_multiplier",
                    setting_int("claim_cap_multiplier"))
                row.setdefault("kerf_mm",
                               setting_int("default_kerf_mm"))
                row.setdefault("waste_bps",
                               setting_int("default_waste_bps"))
            elif table == "qc_logs":
                if "rework_count" not in row:
                    job = next(
                        (j for j in tables.get("jobs", [])
                         if isinstance(j, dict)
                         and j.get("id") == row.get("job_id")),
                        {})
                    row["rework_count"] = job.get(
                        "rework_count", 0)
            new_rows.append(row)
        filled[table] = new_rows
    return filled


def validate_backup(data):
    """Fail-closed validation; returns the normalised tables dict."""
    if not isinstance(data, dict):
        _fail("top level must be an object")
    unknown = sorted(set(data) - {"app", "schema_version",
                                  "exported_at", "tables"})
    if unknown:
        _fail(f"unknown fields: {', '.join(unknown)}")
    if data.get("app") != APP_MARKER:
        _fail("not a FrameDesk Pro backup")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        _fail("schema_version must be an integer")
    if version > SCHEMA_VERSION or version < 1:
        _fail(f"unsupported schema_version {version}")
    tables = data.get("tables")
    if not isinstance(tables, dict):
        _fail("tables must be an object")
    unknown_tables = sorted(set(tables) - set(TABLES))
    if unknown_tables:
        _fail(f"unknown tables: {', '.join(unknown_tables)}")
    missing = sorted(set(TABLES) - set(tables))
    if missing:
        _fail(f"missing tables: {', '.join(missing)}")

    if version < SCHEMA_VERSION:
        tables = _fill_legacy_columns(tables)
    normalised = {}
    ids = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            _fail(f"table {table} must be a list")
        columns = TABLE_COLUMNS[table]
        seen_ids = set()
        seen_unique = {c: set() for c in _UNIQUE_COLUMNS.get(
            table, ())}
        clean_rows = []
        for row in rows:
            if not isinstance(row, dict):
                _fail(f"a {table} row is not an object")
            unknown_cols = sorted(set(row) - set(columns))
            if unknown_cols:
                _fail(f"{table} has unknown columns: "
                      f"{', '.join(unknown_cols)}")
            missing_cols = sorted(set(columns) - set(row))
            if missing_cols:
                _fail(f"{table} row is missing columns: "
                      f"{', '.join(missing_cols)}")
            for column in columns:
                value = row[column]
                if is_int_column(table, column):
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        _fail(f"{table}.{column} must be an "
                              "integer")
                    if column not in _SIGNED_COLUMNS and value < 0:
                        _fail(f"{table}.{column} must not be "
                              "negative")
                    if abs(value) > 10 ** 15:
                        _fail(f"{table}.{column} is implausibly "
                              "large")
                else:
                    if not isinstance(value, str):
                        _fail(f"{table}.{column} must be text")
                    if len(value) > 10000:
                        _fail(f"{table}.{column} is too long")
                allowed = _ENUM_COLUMNS.get((table, column))
                if allowed is not None and value not in allowed:
                    _fail(f"{table}.{column} has unknown value "
                          f"{value!r}")
            if "id" in columns:
                if row["id"] < 1:
                    _fail(f"{table}.id must be positive")
                if row["id"] in seen_ids:
                    _fail(f"duplicate {table}.id {row['id']}")
                seen_ids.add(row["id"])
            for column in _UNIQUE_COLUMNS.get(table, ()):
                # Codes are padding- and case-insensitive
                # identities (" cut " duplicates "CUT").
                identity = canonical_identifier(row[column]) \
                    if isinstance(row[column], str) \
                    else row[column]
                if identity in seen_unique[column]:
                    _fail(f"duplicate {table}.{column} "
                          f"{row[column]!r}")
                seen_unique[column].add(identity)
            clean_rows.append(dict(row))
        normalised[table] = clean_rows
        ids[table] = seen_ids

    # Settings must be a valid FrameDesk configuration. Missing
    # keys are filled from defaults here, never leaked from the
    # database being restored into.
    settings = {r["key"]: r["value"]
                for r in normalised["settings"]}
    if settings.get("app") != APP_MARKER:
        _fail("settings carry no FrameDesk Pro marker")
    for key, value in settings.items():
        if key in ("app", "schema_version"):
            continue
        try:
            settings[key] = _validate_setting(key, value)
        except ValidationError as exc:
            _fail(f"setting {key}: {exc}")
    for key, value in DEFAULT_SETTINGS.items():
        settings.setdefault(key, value)
    settings["app"] = APP_MARKER
    settings["schema_version"] = str(SCHEMA_VERSION)
    normalised["settings"] = [
        {"key": key, "value": settings[key]}
        for key in sorted(settings)]

    # Dangling references.
    for table in TABLES:
        for row in normalised[table]:
            for column, target in _REFERENCES.items():
                if column in row and row[column]:
                    if row[column] not in ids[target]:
                        _fail(f"{table}.{column} references "
                              f"missing {target} {row[column]}")

    _validate_cross(normalised, settings, version,
                    data.get("exported_at", ""))
    return normalised


def _validate_cross(tables, settings, version, exported_at):
    """Totals, ledgers and status/date coherence must reconcile.

    Cross-table money is recomputed, never trusted: gift-card
    payments against the gift ledger, claim caps against the
    frozen declared value/basis/multiplier, live invoice gross
    against the job/sale total, account balances against account
    payments/refunds/settlements. A backup that is internally
    consistent table by table but spends the same money twice
    is rejected before anything is written.
    """
    def rows(table):
        return tables[table]

    def total(table, field, **where):
        return sum(r[field] for r in rows(table)
                   if all(r[k] == v for k, v in where.items()))

    def by_id(table):
        return {r["id"]: r for r in rows(table)}

    customers = by_id("customers")
    staff = by_id("staff")
    items = by_id("inventory_items")
    artworks = by_id("artworks")
    jobs = by_id("jobs")
    sales = by_id("retail_sales")
    cards = by_id("gift_cards")
    invoices = by_id("invoices")
    payments = by_id("payments")
    claims = by_id("claims")

    try:
        exported = d.parse_timestamp(exported_at, "exported_at")
    except ValidationError:
        _fail("exported_at must be an ISO timestamp")
    tz = d.shop_timezone(settings.get("timezone", "UTC"))
    export_day = exported.astimezone(tz).date()

    def parse_day(value, label, required=False):
        if not value:
            if required:
                _fail(f"{label} is required")
            return None
        try:
            return d.parse_date(value, label)
        except ValidationError:
            _fail(f"{label} must be an ISO date")

    def parse_stamp(value, label, required=False):
        if not value:
            if required:
                _fail(f"{label} is required")
            return None
        try:
            return d.parse_timestamp(value, label)
        except ValidationError:
            _fail(f"{label} must be an ISO timestamp")

    def check_currency(value, label, allow_empty=False):
        if allow_empty and not value:
            return
        try:
            if d.validate_currency(value) != value:
                _fail(f"{label} is not a canonical currency code")
        except ValidationError:
            _fail(f"{label} is not a currency code")

    def check_money(value, label):
        if value > d.MAX_CENTS:
            _fail(f"{label} exceeds the maximum supported amount")

    # -- counters, retired identifiers, idempotency -------------------
    known_counters = {"ticket", "invoice", "gift_card",
                      "artwork_tag"}
    for counter in rows("counters"):
        if counter["name"] not in known_counters:
            _fail(f"unknown counter {counter['name']!r}")
    known_retired = {"invoice", "ticket", "gift_card",
                     "artwork_tag"}
    # A retired identifier must not clash with a live invoice
    # number or gift-card code: voiding/cancelling retires the
    # identifier, so a live row carrying a retired value is
    # incoherent (identifiers are padding- and case-
    # insensitive, so " inv-000001 " clashes with INV-000001).
    # Restore never creates such a clash itself (see restore()).
    live_invoice_numbers = {
        canonical_identifier(i["number"])
        for i in rows("invoices") if i["status"] != "void"}
    live_gift_codes = {
        canonical_identifier(c["code"])
        for c in rows("gift_cards")
        if c["status"] in ("active", "redeemed")}
    seen_retired = set()
    for retired in rows("retired_identifiers"):
        if retired["kind"] not in known_retired \
                or not retired["value"].strip():
            _fail("retired identifier has unknown kind or "
                  "empty value")
        folded = canonical_identifier(retired["value"])
        if (retired["kind"], folded) in seen_retired:
            _fail("duplicate retired identifier "
                  f"{retired['value']!r}")
        seen_retired.add((retired["kind"], folded))
        if retired["kind"] == "invoice" \
                and folded in live_invoice_numbers:
            _fail("retired invoice identifier clashes with a "
                  "live invoice number")
        if retired["kind"] == "gift_card" \
                and folded in live_gift_codes:
            _fail("retired gift-card identifier clashes with a "
                  "live gift-card code")
    known_operations = {"add_payment", "collect_deposit",
                        "settle_account", "issue_gift_card",
                        "adjust_stock", "cut_materials",
                        "add_material_to_job",
                        "create_retail_sale"}
    for key in rows("idempotency_keys"):
        if key["operation"] not in known_operations \
                or not key["key"].strip() \
                or not re.fullmatch(r"[0-9a-f]{64}",
                                    key["fingerprint"]):
            _fail("idempotency key row is malformed")
        parse_stamp(key["created_at"], "idempotency created_at",
                    required=True)

    # -- contacts and codes are unique identities ---------------------
    for table, label in (("customers", "customer"),
                         ("staff", "staff")):
        seen_phone, seen_email = {}, {}
        for row in rows(table):
            if row["active"] not in (0, 1):
                _fail(f"{label} {row['id']} active flag is invalid")
            if not row["active"]:
                continue
            phone = d.normalize_phone(row["phone"])
            if phone:
                if phone in seen_phone:
                    _fail(f"duplicate active {label} phone")
                seen_phone[phone] = row["id"]
            email = canonical_identifier(row["email"])
            if email:
                if email in seen_email:
                    _fail(f"duplicate active {label} email")
                seen_email[email] = row["id"]
    for customer in rows("customers"):
        check_money(customer["credit_limit_cents"],
                    "credit limit")
        check_money(customer["account_balance_cents"],
                    "account balance")
        check_currency(customer["account_currency"],
                       "account currency", allow_empty=True)
        parse_stamp(customer["created_at"], "customer created_at",
                    required=True)
    for member in rows("staff"):
        if member["piece_rate_bps"] > 10000 \
                or member["commission_bps"] > 10000:
            _fail(f"staff {member['id']} rate exceeds 100%")
        check_money(member["hourly_rate_cents"], "hourly rate")
        parse_day(member["certification_expires_on"],
                  "certification expiry")
        parse_day(member["insurance_expires_on"],
                  "insurance expiry")
    for service in rows("service_catalog"):
        check_money(service["price_cents"], "service price")
        if service["active"] not in (0, 1):
            _fail("service active flag is invalid")

    # -- inventory and stock chain ------------------------------------
    for item in rows("inventory_items"):
        if item["active"] not in (0, 1):
            _fail("inventory active flag is invalid")
        if item["quantity"] > d.MAX_QUANTITY \
                or item["reorder_level"] > d.MAX_QUANTITY:
            _fail(f"item {item['id']} quantity is implausible")
        check_money(item["cost_cents"], "item cost")
        check_money(item["retail_price_cents"], "item price")
        if item["category"] in d.CATEGORY_UNITS and \
                item["unit"] not in \
                d.CATEGORY_UNITS[item["category"]]:
            _fail(f"item {item['id']} unit does not match its "
                  "category")
        if item["category"] in d.CATEGORY_BASES and \
                item["price_basis"] not in \
                d.CATEGORY_BASES[item["category"]]:
            _fail(f"item {item['id']} price basis does not match "
                  "its category")
        if item["category"] == "moulding" and \
                not item["profile_width_mm"]:
            _fail(f"moulding {item['id']} has no profile width")
        if item["unit"] == "sheet" and not (
                item["sheet_width_mm"]
                and item["sheet_height_mm"]):
            _fail(f"sheet item {item['id']} has no sheet size")
        moves = [m for m in rows("stock_moves")
                 if m["item_id"] == item["id"]]
        balance = 0
        for move in moves:
            if move["delta"] == 0 \
                    or abs(move["delta"]) > d.MAX_QUANTITY:
                _fail(f"stock move {move['id']} delta is invalid")
            positive = ("receive", "retail_return", "job_return",
                        "offcut_return")
            negative = ("cut", "consume", "retail_sale",
                        "damage")
            if move["reason"] in positive and move["delta"] < 0:
                _fail(f"stock move {move['id']} sign does not "
                      "match its reason")
            if move["reason"] in negative and move["delta"] > 0:
                _fail(f"stock move {move['id']} sign does not "
                      "match its reason")
            parse_stamp(move["created_at"], "stock move date",
                        required=True)
            balance += move["delta"]
            if move["balance_after"] != balance or balance < 0:
                _fail(f"stock moves for item {item['id']} do not "
                      "reconcile")
        if balance != item["quantity"]:
            _fail(f"item {item['id']} quantity does not match "
                  "its stock moves")

    # -- artworks -------------------------------------------------------
    for art in rows("artworks"):
        if not (d.MIN_ARTWORK_MM <= art["width_mm"]
                <= d.MAX_ARTWORK_MM) or \
                not (d.MIN_ARTWORK_MM <= art["height_mm"]
                     <= d.MAX_ARTWORK_MM):
            _fail(f"artwork {art['id']} has impossible dimensions")
        if art["active"] not in (0, 1):
            _fail("artwork active flag is invalid")
        check_money(art["declared_value_cents"], "declared value")
        check_currency(art["currency"], "artwork currency")
        try:
            d.validate_photo_refs(art["photo_refs"])
        except ValidationError as exc:
            _fail(f"artwork {art['id']}: {exc}")
        parse_day(art["insurance_expires_on"], "insurance expiry")
        if art["status"] == "for_sale" and art["customer_id"]:
            _fail(f"for-sale artwork {art['id']} has a customer")

    # -- jobs: totals, frozen cap, status/date coherence ---------------
    open_by_artwork = {}
    for job in rows("jobs"):
        art = artworks.get(job["artwork_id"])
        if art is None:
            _fail(f"job {job['id']} references missing artwork")
        check_currency(job["currency"], "job currency")
        check_currency(job["declared_currency"],
                       "declared currency")
        if job["declared_value_cents"] \
                != art["declared_value_cents"] and \
                job["status"] in d.ACTIVE_JOB_STATUSES:
            # Declared value may be edited after a job closes;
            # while it is open the frozen copy is the record.
            pass
        if not (0 <= job["kerf_mm"] <= 20) \
                or not (0 <= job["waste_bps"] <= 10000) \
                or not (0 <= job["claim_cap_multiplier"] <= 100) \
                or not (0 <= job["deposit_percent"] <= 100):
            _fail(f"job {job['id']} frozen plan is out of range")
        check_money(job["claim_cap_basis_cents"], "claim basis")
        check_money(job["declared_value_cents"], "declared value")
        declared = job["declared_value_cents"] \
            if job["declared_currency"] == job["currency"] else 0
        expected_cap = _compute_cap(
            declared, job["claim_cap_basis_cents"],
            job["claim_cap_multiplier"])
        if version >= 2:
            if job["claim_cap_cents"] != expected_cap:
                _fail(f"job {job['id']} claim cap does not match "
                      "its frozen declared value, basis and "
                      "multiplier")
        else:
            # v1 did not store the frozen inputs; bound the cap
            # by the reconstructed ones instead.
            bound = max(expected_cap, declared)
            if job["claim_cap_cents"] > bound:
                _fail(f"job {job['id']} claim cap exceeds its "
                      "declared value and basis")
        lines_total = total("job_lines", "line_total_cents",
                            job_id=job["id"])
        subtotal = lines_total + job["materials_cents"]
        if subtotal != job["subtotal_cents"]:
            _fail(f"job {job['id']} subtotal does not reconcile")
        expected_total = subtotal - job["discount_cents"] \
            + job["storage_fee_cents"] \
            + job["supplementary_cents"]
        if expected_total != job["total_cents"]:
            _fail(f"job {job['id']} total does not reconcile")
        if job["discount_cents"] > subtotal:
            _fail(f"job {job['id']} discount exceeds subtotal")
        if subtotal and job["discount_cents"] * 10000 \
                > subtotal * d.MAX_DISCOUNT_BPS:
            _fail(f"job {job['id']} discount exceeds the "
                  "maximum share")
        check_money(job["total_cents"], "job total")
        check_money(abs(job["supplementary_cents"]),
                    "job supplementary")
        check_money(job["materials_cents"], "materials")
        paid = total("payments", "amount_cents", job_id=job["id"]) \
            - total("refunds", "amount_cents", job_id=job["id"])
        if paid < 0 or paid > job["total_cents"]:
            _fail(f"job {job['id']} payments do not reconcile")
        if job["status"] in d.ACTIVE_JOB_STATUSES:
            try:
                d.frame_geometry(
                    art["width_mm"], art["height_mm"],
                    job["mat_border_mm"], job["moulding_width_mm"],
                    job["mat_overlap_mm"],
                    job["glass_clearance_mm"], job["kerf_mm"],
                    job["waste_bps"])
            except ValidationError as exc:
                _fail(f"job {job['id']} geometry is impossible: "
                      f"{exc}")
            if job["artwork_id"] in open_by_artwork:
                _fail(f"artwork {job['artwork_id']} has two open "
                      "jobs")
            open_by_artwork[job["artwork_id"]] = job["id"]
            if art["status"] in ("for_sale", "sold", "disposed",
                                 "lost"):
                _fail(f"open job {job['id']} is on a "
                      f"{art['status']} artwork")
            if art["customer_id"] and \
                    art["customer_id"] != job["customer_id"]:
                _fail(f"job {job['id']} customer does not match "
                      "the artwork owner")
        if job["kind"] not in d.CUTTING_JOB_KINDS and any(
                job[field] for field in
                ("moulding_item_id", "mat_item_id",
                 "glass_item_id", "backing_item_id")):
            _fail(f"job {job['id']} is a no-cut kind with cut "
                  "materials chosen")
        for field, category in (
                ("moulding_item_id", "moulding"),
                ("mat_item_id", "mat_board"),
                ("glass_item_id", "glass"),
                ("backing_item_id", "backing")):
            if job[field] and items[job[field]]["category"] \
                    != category:
                _fail(f"job {job['id']} {field} is not a "
                      f"{category} item")
        intake = parse_day(job["intake_on"], "intake_on",
                           required=True)
        promised = parse_day(job["promised_on"], "promised_on")
        ready = parse_day(job["ready_on"], "ready_on")
        delivered = parse_day(job["delivered_on"], "delivered_on")
        cancelled = parse_day(job["cancelled_on"], "cancelled_on")
        disposed = parse_day(job["disposed_on"], "disposed_on")
        assessed = parse_day(job["storage_assessed_through"],
                             "storage_assessed_through")
        for label, day in (("intake_on", intake),
                           ("ready_on", ready),
                           ("delivered_on", delivered),
                           ("cancelled_on", cancelled),
                           ("disposed_on", disposed),
                           ("storage_assessed_through", assessed)):
            if day and day > export_day:
                _fail(f"job {job['id']} {label} is after the "
                      "backup export date")
        if promised and promised < intake:
            _fail(f"job {job['id']} promised before intake")
        status = job["status"]
        if status == "on_hold":
            if job["hold_from"] not in d.HOLDABLE_STATUSES:
                _fail(f"job {job['id']} hold_from is incoherent")
        elif job["hold_from"]:
            _fail(f"job {job['id']} has hold_from but is not "
                  "on hold")
        approved = job["estimate_approved"]
        if approved not in (0, 1):
            _fail(f"job {job['id']} estimate_approved is invalid")
        if status in ("intake", "design"):
            if approved or job["approved_estimate_cents"] \
                    or job["deposit_due_cents"]:
                _fail(f"job {job['id']} is unapproved but "
                      "carries approval figures")
        elif status == "cancelled":
            pass  # may cancel before or after approval
        elif status == "on_hold" and job["hold_from"] in (
                "intake", "design"):
            if approved:
                _fail(f"job {job['id']} approval is incoherent")
        else:
            if not approved:
                _fail(f"job {job['id']} reached {status} without "
                      "an approved estimate")
            if job["deposit_due_cents"] != d.percent_of(
                    job["approved_estimate_cents"],
                    job["deposit_percent"]):
                _fail(f"job {job['id']} deposit due does not "
                      "match the approved estimate")
        if status in ("ready", "unclaimed", "delivered",
                      "disposed") and not ready:
            _fail(f"job {job['id']} is {status} with no ready_on")
        if status == "delivered":
            if not delivered or delivered < ready:
                _fail(f"job {job['id']} delivered_on is "
                      "incoherent")
        elif delivered:
            _fail(f"job {job['id']} has delivered_on but is "
                  f"{status}")
        if status == "cancelled":
            if not cancelled or ready or paid != 0:
                _fail(f"cancelled job {job['id']} still carries "
                      "money or a ready date")
            if any(i["kind"] == "standard"
                   and i["status"] != "void"
                   for i in rows("invoices")
                   if i["job_id"] == job["id"]):
                _fail(f"cancelled job {job['id']} has a live "
                      "invoice")
        elif cancelled:
            _fail(f"job {job['id']} has cancelled_on but is "
                  f"{status}")
        if status == "disposed":
            if not disposed or disposed < ready:
                _fail(f"job {job['id']} disposed_on is "
                      "incoherent")
        elif disposed:
            _fail(f"job {job['id']} has disposed_on but is "
                  f"{status}")
        if job["storage_fee_cents"] and not assessed:
            _fail(f"job {job['id']} has storage fees with no "
                  "assessment date")
        if assessed and (not ready or assessed < ready):
            _fail(f"job {job['id']} storage assessment predates "
                  "ready")
        # Cutting and QC gates must hold in the restored state.
        if status in ("assembly", "quality_check", "ready",
                      "delivered", "unclaimed", "disposed") or (
                status == "on_hold" and job["hold_from"] in (
                    "assembly", "quality_check")):
            chosen = [(job["moulding_item_id"], "moulding"),
                      (job["mat_item_id"], "mat_board"),
                      (job["glass_item_id"], "glass"),
                      (job["backing_item_id"], "backing")]
            cut = {(r["item_id"], r["material_kind"])
                   for r in rows("cut_records")
                   if r["job_id"] == job["id"]}
            for item_id, kind in chosen:
                if item_id and (item_id, kind) not in cut:
                    _fail(f"job {job['id']} reached {status} "
                          f"without cutting {kind}")
        if status in ("ready", "delivered", "unclaimed",
                      "disposed") and \
                job["kind"] in d.QC_JOB_KINDS:
            logs = [l for l in rows("qc_logs")
                    if l["job_id"] == job["id"]]
            if not logs or not logs[-1]["passed"] or \
                    logs[-1]["rework_count"] \
                    != job["rework_count"]:
                _fail(f"job {job['id']} is {status} without a "
                      "fresh passing quality check")

    for line in rows("job_lines"):
        if line["quantity"] < 1 \
                or line["quantity"] > d.MAX_QUANTITY:
            _fail(f"job line {line['id']} quantity is invalid")
        check_money(line["unit_price_cents"], "line price")
        check_money(line["line_total_cents"], "line total")
        if line["line_total_cents"] != \
                line["quantity"] * line["unit_price_cents"]:
            _fail(f"job line {line['id']} total does not "
                  "reconcile")
        if line["item_id"]:
            moved = -sum(
                m["delta"] for m in rows("stock_moves")
                if m["job_id"] == line["job_id"]
                and m["item_id"] == line["item_id"]
                and m["reason"] == "consume")
            fitted = sum(
                l["quantity"] for l in rows("job_lines")
                if l["job_id"] == line["job_id"]
                and l["item_id"] == line["item_id"])
            if moved != fitted:
                _fail(f"job line {line['id']} fitted quantity "
                      "does not match stock moves")
    for record in rows("cut_records"):
        job = jobs[record["job_id"]]
        chosen = {"moulding": job["moulding_item_id"],
                  "mat_board": job["mat_item_id"],
                  "glass": job["glass_item_id"],
                  "backing": job["backing_item_id"]}
        if chosen[record["material_kind"]] != record["item_id"]:
            _fail(f"cut record {record['id']} does not match "
                  "the job's chosen material")
        if record["utilization_bps"] > 10000:
            _fail(f"cut record {record['id']} utilisation is "
                  "impossible")
        moved = -sum(
            m["delta"] for m in rows("stock_moves")
            if m["job_id"] == record["job_id"]
            and m["item_id"] == record["item_id"]
            and m["reason"] == "cut")
        expected_move = record["required_mm"] \
            if record["material_kind"] == "moulding" \
            else record["sheets"]
        if moved != expected_move:
            _fail(f"cut record {record['id']} does not match "
                  "the stock it consumed")
    for log in rows("qc_logs"):
        job = jobs[log["job_id"]]
        if log["rework_count"] > job["rework_count"]:
            _fail(f"qc log {log['id']} rework round is ahead "
                  "of the job")
        # Pass coherence. The diagonal tolerance is a shop
        # setting (0-100mm), not frozen into the log, and it
        # may legitimately have changed since the check was
        # logged, so the stored pass is bounded rather than
        # recomputed against today's setting: a pass needs
        # every sub-check and a diagonal within the maximum
        # configurable tolerance, and a fail with every
        # sub-check green at 0mm is impossible under any
        # tolerance. Flags must be exactly 0/1.
        sub_checks = ("corners_ok", "glass_clean",
                      "mat_aligned", "backing_sealed",
                      "hardware_fitted")
        for field in sub_checks + ("passed",):
            if log[field] not in (0, 1):
                _fail(f"qc log {log['id']} {field} is not 0/1")
        if not (0 <= log["diagonal_diff_mm"] <= 500):
            _fail(f"qc log {log['id']} diagonal difference is "
                  "out of range")
        all_ok = all(log[field] for field in sub_checks)
        if log["passed"] and (not all_ok
                              or log["diagonal_diff_mm"] > 100):
            _fail(f"qc log {log['id']} passes with a failed "
                  "sub-check or a diagonal beyond the maximum "
                  "tolerance")
        if not log["passed"] and all_ok \
                and log["diagonal_diff_mm"] == 0:
            _fail(f"qc log {log['id']} fails with every "
                  "sub-check green at 0mm")
        day = parse_day(log["logged_on"], "qc logged_on",
                        required=True)
        if day > export_day:
            _fail(f"qc log {log['id']} is after the export date")
    for warning in rows("warnings"):
        stamp = parse_stamp(warning["created_at"],
                            "warning date", required=True)
        if stamp.astimezone(tz).date() > export_day:
            _fail("warning is after the export date")

    # -- payments and refunds -------------------------------------------
    for payment in rows("payments"):
        check_money(payment["amount_cents"], "payment")
        if payment["amount_cents"] < 1:
            _fail(f"payment {payment['id']} amount is not "
                  "positive")
        if payment["commission_bps"] > 10000:
            _fail(f"payment {payment['id']} commission exceeds "
                  "100%")
        check_currency(payment["currency"], "payment currency")
        stamp = parse_stamp(payment["created_at"],
                            "payment date", required=True)
        if stamp.astimezone(tz).date() > export_day:
            _fail(f"payment {payment['id']} is after the "
                  "export date")
        kind, method = payment["kind"], payment["method"]
        if kind != "gift_card_sale" and \
                (method == "gift_card") != bool(
                    payment["gift_card_id"]):
            _fail(f"payment {payment['id']} gift card does not "
                  "match its method")
        if kind in ("deposit", "payment"):
            job = jobs.get(payment["job_id"])
            if not job or payment["retail_sale_id"] \
                    or payment["customer_id"] \
                    != job["customer_id"] \
                    or payment["currency"] != job["currency"]:
                _fail(f"payment {payment['id']} does not match "
                      "its job")
        elif kind == "retail":
            sale = sales.get(payment["retail_sale_id"])
            if not sale or payment["job_id"] \
                    or payment["customer_id"] \
                    != sale["customer_id"] \
                    or payment["currency"] != sale["currency"]:
                _fail(f"payment {payment['id']} does not match "
                      "its sale")
        elif kind == "account_settlement":
            if payment["job_id"] or payment["retail_sale_id"] \
                    or not payment["customer_id"] \
                    or method in ("gift_card", "account"):
                _fail(f"settlement {payment['id']} is incoherent")
        elif kind == "gift_card_sale":
            card = cards.get(payment["gift_card_id"])
            if not card or payment["job_id"] \
                    or payment["retail_sale_id"] \
                    or payment["customer_id"] \
                    or method in ("gift_card", "account") \
                    or payment["currency"] != card["currency"] \
                    or payment["amount_cents"] \
                    != card["initial_cents"] \
                    or payment["reference"] != card["code"]:
                _fail(f"gift card sale {payment['id']} does not "
                      "match its card")
        refunded = total("refunds", "amount_cents",
                         payment_id=payment["id"])
        if refunded > payment["amount_cents"]:
            _fail(f"payment {payment['id']} is over-refunded")
    for refund in rows("refunds"):
        payment = payments.get(refund["payment_id"])
        if not payment or refund["amount_cents"] < 1 \
                or refund["job_id"] != payment["job_id"] \
                or refund["retail_sale_id"] \
                != payment["retail_sale_id"] \
                or refund["currency"] != payment["currency"]:
            _fail(f"refund {refund['id']} does not match its "
                  "payment")
        if refund["method"] != payment["method"]:
            # The one recorded exception: a retail return
            # whose original tender can no longer take the
            # money (gift card expired/cancelled, account
            # charge already settled) is rerouted to a
            # cash/card/bank/other tender, split legs as
            # separate refund rows, with the reroute spelled
            # out in the reason. Accept exactly that recorded
            # reroute; any other method change is tampering.
            stamp = parse_stamp(refund["created_at"],
                                "refund date", required=True)
            rerouted = bool(refund["retail_sale_id"]) \
                and payment["kind"] == "retail" \
                and refund["method"] in (
                    "cash", "card", "bank_transfer", "other")
            if rerouted and payment["method"] == "gift_card":
                card = cards.get(payment["gift_card_id"])
                dead = card is not None and (
                    card["status"] in ("expired", "cancelled")
                    or parse_day(card["expires_on"],
                                 "expires_on")
                    < stamp.astimezone(tz).date())
                rerouted = dead and refund["reason"] == (
                    "retail return; original gift card "
                    "expired/cancelled, refunded by "
                    f"{refund['method']}")
            elif rerouted and payment["method"] == "account":
                settled = any(
                    pay["kind"] == "account_settlement"
                    and pay["customer_id"]
                    == payment["customer_id"]
                    and pay["currency"] == refund["currency"]
                    and parse_stamp(pay["created_at"],
                                    "settlement date",
                                    required=True) <= stamp
                    for pay in rows("payments"))
                rerouted = settled and refund["reason"] == (
                    "retail return; account charge already "
                    f"settled, refunded by {refund['method']}")
            else:
                rerouted = False
            if not rerouted:
                _fail(f"refund {refund['id']} does not match "
                      "its payment")
        if payment["kind"] in ("account_settlement",
                               "gift_card_sale"):
            _fail(f"refund {refund['id']} refunds a "
                  f"{payment['kind']} payment")
        stamp = parse_stamp(refund["created_at"], "refund date",
                            required=True)
        if stamp.astimezone(tz).date() > export_day:
            _fail(f"refund {refund['id']} is after the export "
                  "date")

    # -- gift cards: ledger chains and payment cross-checks -------------
    for card in rows("gift_cards"):
        check_currency(card["currency"], "gift card currency")
        check_money(card["initial_cents"], "gift card initial")
        check_money(card["balance_cents"], "gift card balance")
        if card["initial_cents"] < 1:
            _fail(f"gift card {card['id']} initial is not "
                  "positive")
        issued = parse_day(card["issued_on"], "issued_on",
                           required=True)
        expires = parse_day(card["expires_on"], "expires_on",
                            required=True)
        if issued > export_day or expires <= issued:
            _fail(f"gift card {card['id']} dates are incoherent")
        if card["status"] in ("expired", "cancelled",
                              "redeemed") \
                and card["balance_cents"] != 0:
            _fail(f"{card['status']} gift card {card['id']} "
                  "still has a balance")
        if card["status"] == "active" \
                and card["balance_cents"] < 1:
            _fail(f"active gift card {card['id']} has no balance")
        entries = [e for e in rows("gift_card_ledger")
                   if e["gift_card_id"] == card["id"]]
        if not entries or entries[0]["kind"] != "issue" \
                or entries[0]["delta_cents"] \
                != card["initial_cents"]:
            _fail(f"gift card {card['id']} ledger does not "
                  "start with its issue")
        balance = 0
        for index, entry in enumerate(entries):
            kind = entry["kind"]
            if kind == "redeem" and entry["delta_cents"] >= 0:
                _fail("redeem ledger entry is not negative")
            if kind == "refund" and entry["delta_cents"] <= 0:
                _fail("refund ledger entry is not positive")
            if kind == "adjust" and (
                    entry["delta_cents"] == 0
                    or not entry["notes"].strip()):
                _fail("adjust ledger entry needs a reason")
            if kind in ("expire", "cancel"):
                if entry["balance_after_cents"] != 0 \
                        or index != len(entries) - 1:
                    _fail(f"{kind} ledger entry is not final")
            balance += entry["delta_cents"]
            if entry["balance_after_cents"] != balance \
                    or balance < 0:
                _fail(f"gift card {card['id']} ledger does not "
                      "reconcile")
            parse_stamp(entry["created_at"], "ledger date",
                        required=True)
        if balance != card["balance_cents"]:
            _fail(f"gift card {card['id']} balance does not "
                  "match its ledger")
        sales_payments = [pay for pay in rows("payments")
                          if pay["kind"] == "gift_card_sale"
                          and pay["gift_card_id"] == card["id"]]
        if len(sales_payments) != 1:
            _fail(f"gift card {card['id']} does not have "
                  "exactly one sale payment")
        # Redeem ledger debits must equal gift-card payments,
        # per job/sale: the same gift money cannot be spent
        # twice by adding a payment with no ledger debit.
        for target_field in ("job_id", "retail_sale_id"):
            ledger_by_target = {}
            for entry in entries:
                if entry["kind"] == "redeem":
                    key = entry[target_field]
                    ledger_by_target[key] = \
                        ledger_by_target.get(key, 0) \
                        - entry["delta_cents"]
            paid_by_target = {}
            for pay in rows("payments"):
                if pay["method"] == "gift_card" \
                        and pay["gift_card_id"] == card["id"]:
                    key = pay[target_field]
                    paid_by_target[key] = \
                        paid_by_target.get(key, 0) \
                        + pay["amount_cents"]
            if ledger_by_target != paid_by_target:
                _fail(f"gift card {card['id']} payments do not "
                      "match its redeem ledger")
        payouts = [pay for pay in rows("payouts")
                   if pay["kind"] == "gift_card_refund"
                   and pay["gift_card_id"] == card["id"]]
        cancel_entries = [e for e in entries
                          if e["kind"] == "cancel"]
        if card["status"] == "cancelled":
            if len(cancel_entries) != 1:
                _fail(f"cancelled gift card {card['id']} has "
                      "no cancel ledger entry")
            owed = -cancel_entries[0]["delta_cents"]
            if owed:
                if len(payouts) != 1 \
                        or payouts[0]["amount_cents"] != owed \
                        or payouts[0]["currency"] \
                        != card["currency"]:
                    _fail(f"cancelled gift card {card['id']} "
                          "payout does not match its balance")
            elif payouts:
                _fail(f"cancelled gift card {card['id']} paid "
                      "out a zero balance")
        elif payouts or cancel_entries:
            _fail(f"gift card {card['id']} has a cancel payout "
                  "but is not cancelled")
        if card["status"] == "expired" and not any(
                e["kind"] == "expire" for e in entries):
            _fail(f"expired gift card {card['id']} has no "
                  "expire ledger entry")
    # Gift refund credits must equal gift-method refunds per
    # job/sale (a refund may land on a different live card).
    for target_field in ("job_id", "retail_sale_id"):
        credited = {}
        for entry in rows("gift_card_ledger"):
            if entry["kind"] == "refund":
                key = entry[target_field]
                credited[key] = credited.get(key, 0) \
                    + entry["delta_cents"]
        refunded = {}
        for refund in rows("refunds"):
            if refund["method"] == "gift_card":
                key = refund[target_field]
                refunded[key] = refunded.get(key, 0) \
                    + refund["amount_cents"]
        if credited != refunded:
            _fail("gift card refund credits do not match "
                  "gift-method refunds")

    # -- retail sales -----------------------------------------------------
    for sale in rows("retail_sales"):
        check_currency(sale["currency"], "sale currency")
        check_money(sale["total_cents"], "sale total")
        check_money(abs(sale["supplementary_cents"]),
                    "sale supplementary")
        lines = [l for l in rows("retail_sale_lines")
                 if l["sale_id"] == sale["id"]]
        if not lines:
            _fail(f"sale {sale['id']} has no lines")
        if sum(l["line_total_cents"] for l in lines) != \
                sale["subtotal_cents"]:
            _fail(f"sale {sale['id']} subtotal does not "
                  "reconcile")
        if sale["subtotal_cents"] - sale["discount_cents"] \
                + sale["supplementary_cents"] \
                != sale["total_cents"]:
            _fail(f"sale {sale['id']} total does not reconcile")
        if sale["discount_cents"] > sale["subtotal_cents"] or (
                sale["subtotal_cents"]
                and sale["discount_cents"] * 10000
                > sale["subtotal_cents"] * d.MAX_DISCOUNT_BPS):
            _fail(f"sale {sale['id']} discount is impossible")
        shares = _exact_shares(
            [l["line_total_cents"] for l in lines],
            sale["subtotal_cents"] - sale["discount_cents"])
        for line, share in zip(lines, shares):
            if bool(line["item_id"]) == bool(line["artwork_id"]):
                _fail(f"sale line {line['id']} needs exactly "
                      "one of item/artwork")
            if line["quantity"] < 1 \
                    or line["returned_quantity"] \
                    > line["quantity"]:
                _fail(f"sale line {line['id']} is over-returned")
            check_money(line["line_total_cents"], "sale line")
            if line["returned_quantity"] == line["quantity"]:
                expected_refund = share
            else:
                expected_refund = share \
                    * line["returned_quantity"] \
                    // line["quantity"]
            if line["refunded_cents"] != expected_refund:
                _fail(f"sale line {line['id']} refund does not "
                      "match its discounted share")
            if line["artwork_id"] and line["quantity"] != 1:
                _fail(f"sale line {line['id']} artwork quantity "
                      "is not one")
        if all(l["returned_quantity"] == l["quantity"]
               for l in lines):
            expected_status = "returned"
        elif any(l["returned_quantity"] for l in lines):
            expected_status = "partially_returned"
        else:
            expected_status = "completed"
        if sale["status"] != expected_status:
            _fail(f"sale {sale['id']} status does not match "
                  "its returns")
        refunded = total("refunds", "amount_cents",
                         retail_sale_id=sale["id"])
        if refunded != sum(l["refunded_cents"] for l in lines):
            _fail(f"sale {sale['id']} refunds do not match its "
                  "returned lines")
        sale_payments = [pay for pay in rows("payments")
                         if pay["retail_sale_id"] == sale["id"]]
        if len(sale_payments) > 1:
            _fail(f"sale {sale['id']} has multiple payments")
        net_paid = sum(pay["amount_cents"]
                       for pay in sale_payments) - refunded
        if net_paid < 0 or net_paid > sale["total_cents"] \
                - refunded:
            _fail(f"sale {sale['id']} payments do not reconcile")
        for line in lines:
            if line["item_id"]:
                sold_moves = -sum(
                    m["delta"] for m in rows("stock_moves")
                    if m["retail_sale_id"] == sale["id"]
                    and m["item_id"] == line["item_id"]
                    and m["reason"] == "retail_sale")
                sold_qty = sum(
                    l["quantity"] for l in lines
                    if l["item_id"] == line["item_id"])
                if sold_moves != sold_qty:
                    _fail(f"sale {sale['id']} stock does not "
                          "match its lines")
                returned_moves = sum(
                    m["delta"] for m in rows("stock_moves")
                    if m["retail_sale_id"] == sale["id"]
                    and m["item_id"] == line["item_id"]
                    and m["reason"] == "retail_return")
                returned_qty = sum(
                    l["returned_quantity"] for l in lines
                    if l["item_id"] == line["item_id"])
                if returned_moves > returned_qty:
                    _fail(f"sale {sale['id']} restocked more "
                          "than was returned")

    # -- invoices ---------------------------------------------------------
    live_standard = {}
    for invoice in rows("invoices"):
        check_currency(invoice["currency"], "invoice currency")
        if invoice["net_cents"] + invoice["vat_cents"] != \
                invoice["gross_cents"]:
            _fail(f"invoice {invoice['id']} net+VAT != gross")
        if abs(invoice["gross_cents"]) > d.MAX_CENTS:
            _fail(f"invoice {invoice['id']} gross is implausible")
        if not (0 <= invoice["vat_bps"] <= 10000):
            _fail(f"invoice {invoice['id']} VAT rate is invalid")
        vat_bps = invoice["vat_bps"]
        gross = invoice["gross_cents"]
        if vat_bps:
            magnitude = (abs(gross) * 10000 * 2
                         + (10000 + vat_bps)) \
                // (2 * (10000 + vat_bps))
            expected_net = magnitude if gross >= 0 else -magnitude
        else:
            expected_net = gross
        if invoice["net_cents"] != expected_net:
            _fail(f"invoice {invoice['id']} net does not match "
                  "its VAT rate")
        lines_total = total("invoice_lines", "line_total_cents",
                            invoice_id=invoice["id"])
        if lines_total != gross:
            _fail(f"invoice {invoice['id']} lines do not sum "
                  "to gross")
        issued = parse_day(invoice["issued_on"], "issued_on",
                           required=True)
        if issued > export_day:
            _fail(f"invoice {invoice['id']} issued after the "
                  "export date")
        if bool(invoice["job_id"]) == bool(
                invoice["retail_sale_id"]):
            _fail(f"invoice {invoice['id']} needs exactly one "
                  "target")
        if invoice["job_id"]:
            job = jobs[invoice["job_id"]]
            if invoice["customer_id"] != job["customer_id"] \
                    or invoice["currency"] != job["currency"]:
                _fail(f"invoice {invoice['id']} does not match "
                      "its job")
            target_key = ("job", invoice["job_id"])
        else:
            sale = sales[invoice["retail_sale_id"]]
            if invoice["customer_id"] != sale["customer_id"] \
                    or invoice["currency"] != sale["currency"]:
                _fail(f"invoice {invoice['id']} does not match "
                      "its sale")
            target_key = ("sale", invoice["retail_sale_id"])
        if invoice["kind"] == "standard":
            if invoice["parent_invoice_id"] \
                    or invoice["total_delta_cents"] \
                    or gross < 0:
                _fail(f"standard invoice {invoice['id']} is "
                      "incoherent")
            if invoice["status"] != "void":
                if target_key in live_standard:
                    _fail("two live standard invoices on one "
                          "target")
                live_standard[target_key] = invoice
        else:
            parent = invoices.get(invoice["parent_invoice_id"])
            if not parent or parent["kind"] != "standard" \
                    or parent["job_id"] != invoice["job_id"] \
                    or parent["retail_sale_id"] \
                    != invoice["retail_sale_id"] \
                    or parent["customer_id"] \
                    != invoice["customer_id"] \
                    or parent["currency"] != invoice["currency"]:
                _fail(f"invoice {invoice['id']} parent does not "
                      "match")
            if invoice["status"] != "void" \
                    and parent["status"] == "void":
                _fail(f"live invoice {invoice['id']} hangs off "
                      "a void standard invoice")
            delta = invoice["total_delta_cents"]
            if invoice["kind"] == "supplementary":
                if gross <= 0 or delta not in (0, gross):
                    _fail(f"supplementary invoice "
                          f"{invoice['id']} is incoherent")
            else:
                if gross >= 0 or delta not in (0, gross):
                    _fail(f"credit invoice {invoice['id']} is "
                          "incoherent")
    # Live invoice gross must equal what is owed on the target.
    for (target_kind, target_id), parent in live_standard.items():
        live = [i for i in rows("invoices")
                if i["status"] != "void"
                and ((target_kind == "job"
                      and i["job_id"] == target_id)
                     or (target_kind == "sale"
                         and i["retail_sale_id"] == target_id))]
        net_invoiced = sum(i["gross_cents"] for i in live)
        delta_sum = sum(i["total_delta_cents"] for i in live
                        if i["kind"] != "standard")
        if target_kind == "job":
            job = jobs[target_id]
            if net_invoiced != job["total_cents"]:
                _fail(f"live invoices on job {target_id} do not "
                      "match the job total")
            if delta_sum != job["supplementary_cents"]:
                _fail(f"job {target_id} supplementary does not "
                      "match its invoices")
            paid = total("payments", "amount_cents",
                         job_id=target_id) - total(
                             "refunds", "amount_cents",
                             job_id=target_id)
            expected_status = "paid" if paid >= net_invoiced \
                else "open"
            for invoice in live:
                if invoice["status"] != expected_status:
                    _fail(f"invoice {invoice['id']} status does "
                          "not match payments")
        else:
            sale = sales[target_id]
            refunded = total("refunds", "amount_cents",
                             retail_sale_id=target_id)
            if net_invoiced != sale["total_cents"] - refunded:
                _fail(f"live invoices on sale {target_id} do "
                      "not match the sale total net of returns")
            if delta_sum != sale["supplementary_cents"]:
                _fail(f"sale {target_id} supplementary does not "
                      "match its invoices")
    for job in rows("jobs"):
        if ("job", job["id"]) not in live_standard and \
                job["supplementary_cents"]:
            _fail(f"job {job['id']} has supplementary charges "
                  "with no live invoice")
    for sale in rows("retail_sales"):
        if ("sale", sale["id"]) not in live_standard and \
                sale["supplementary_cents"]:
            _fail(f"sale {sale['id']} has supplementary charges "
                  "with no live invoice")

    # -- claims -------------------------------------------------------------
    for claim in rows("claims"):
        job = jobs[claim["job_id"]]
        if claim["artwork_id"] != job["artwork_id"] \
                or claim["currency"] != job["currency"] \
                or claim["frozen_declared_cents"] \
                != job["declared_value_cents"] \
                or claim["cap_cents"] != job["claim_cap_cents"]:
            _fail(f"claim {claim['id']} does not match the "
                  "job's frozen cap")
        if claim["claimed_cents"] < 1 \
                or claim["approved_cents"] \
                > claim["claimed_cents"] \
                or claim["paid_cents"] \
                > claim["approved_cents"]:
            _fail(f"claim {claim['id']} amounts do not "
                  "reconcile")
        status = claim["status"]
        if status in ("open", "investigating"):
            if claim["approved_cents"] or claim["paid_cents"]:
                _fail(f"{status} claim {claim['id']} carries "
                      "approved/paid money")
        elif status == "approved":
            if not claim["approved_cents"] or \
                    claim["paid_cents"] >= claim["approved_cents"]:
                _fail(f"approved claim {claim['id']} is "
                      "incoherent")
        elif status == "paid":
            if not claim["approved_cents"] or \
                    claim["paid_cents"] != claim["approved_cents"]:
                _fail(f"paid claim {claim['id']} is incoherent")
        elif status == "rejected":
            if claim["approved_cents"] or claim["paid_cents"]:
                _fail(f"rejected claim {claim['id']} carries "
                      "approved/paid money")
        payouts = [pay for pay in rows("payouts")
                   if pay["kind"] == "claim"
                   and pay["claim_id"] == claim["id"]]
        if sum(pay["amount_cents"] for pay in payouts) \
                != claim["paid_cents"]:
            _fail(f"claim {claim['id']} payouts do not match "
                  "what was paid")
        for pay in payouts:
            if pay["currency"] != claim["currency"] \
                    or pay["amount_cents"] < 1:
                _fail(f"claim payout {pay['id']} is incoherent")
        parse_stamp(claim["created_at"], "claim date",
                    required=True)
        parse_stamp(claim["resolved_at"], "claim resolved date")
    for job in rows("jobs"):
        approved = sum(c["approved_cents"] for c in rows("claims")
                       if c["job_id"] == job["id"]
                       and c["status"] in ("approved", "paid"))
        if approved > job["claim_cap_cents"]:
            _fail(f"claims on job {job['id']} exceed the cap")
    for payout in rows("payouts"):
        if payout["kind"] == "claim" and payout["gift_card_id"]:
            _fail(f"payout {payout['id']} is incoherent")
        if payout["kind"] == "gift_card_refund" \
                and payout["claim_id"]:
            _fail(f"payout {payout['id']} is incoherent")
        check_currency(payout["currency"], "payout currency")
        parse_stamp(payout["created_at"], "payout date",
                    required=True)

    # -- account balances derive from account money ---------------------
    for customer in rows("customers"):
        charges = [pay for pay in rows("payments")
                   if pay["method"] == "account"
                   and pay["customer_id"] == customer["id"]]
        charge_ids = {pay["id"] for pay in charges}
        # Only the account leg of a return reduces the balance;
        # a rerouted cash/card leg against an account payment
        # (charge already settled) never touched the account.
        account_refunds = sum(
            r["amount_cents"] for r in rows("refunds")
            if r["payment_id"] in charge_ids
            and r["method"] == "account")
        settlements = [pay for pay in rows("payments")
                       if pay["kind"] == "account_settlement"
                       and pay["customer_id"] == customer["id"]]
        expected = sum(pay["amount_cents"] for pay in charges) \
            - account_refunds \
            - sum(pay["amount_cents"] for pay in settlements)
        if expected != customer["account_balance_cents"]:
            _fail(f"customer {customer['id']} account balance "
                  "does not match account payments, refunds "
                  "and settlements")
        if customer["account_balance_cents"] > \
                customer["credit_limit_cents"]:
            _fail(f"customer {customer['id']} account balance "
                  "exceeds the credit limit")
        currencies = {pay["currency"]
                      for pay in charges + settlements}
        if len(currencies) > 1:
            _fail(f"customer {customer['id']} account mixes "
                  "currencies")
        if customer["account_balance_cents"]:
            if not customer["account_currency"]:
                _fail(f"customer {customer['id']} balance has "
                      "no frozen currency")
            if currencies and customer["account_currency"] \
                    not in currencies:
                _fail(f"customer {customer['id']} account "
                      "currency does not match its payments")

    # -- assignments, shifts, expenses ------------------------------------
    done_piece = {}
    for assignment in rows("assignments"):
        job = jobs[assignment["job_id"]]
        if assignment["piece_rate_bps"] > 10000:
            _fail("assignment piece rate exceeds 100%")
        check_money(assignment["piece_cents"], "piece pay")
        started = parse_stamp(assignment["started_at"],
                              "assignment start")
        finished = parse_stamp(assignment["finished_at"],
                               "assignment finish")
        for label, stamp in (("start", started),
                             ("finish", finished)):
            if stamp and stamp.astimezone(tz).date() \
                    > export_day:
                _fail(f"assignment {label} is after the "
                      "export date")
        status = assignment["status"]
        if status == "assigned":
            if started or finished or assignment["minutes"] \
                    or assignment["piece_cents"]:
                _fail(f"assigned task {assignment['id']} "
                      "carries work figures")
        elif status == "in_progress":
            if not started or finished \
                    or assignment["piece_cents"]:
                _fail(f"in-progress task {assignment['id']} is "
                      "incoherent")
        elif status == "done":
            if not started or not finished or finished < started:
                _fail(f"done task {assignment['id']} times are "
                      "incoherent")
            minutes = int((finished - started).total_seconds()
                          // 60)
            if assignment["minutes"] != minutes:
                _fail(f"done task {assignment['id']} minutes "
                      "do not match its times")
            if assignment["rework"] and assignment["piece_cents"]:
                _fail("rework assignment carries piece pay")
            if job["status"] in ("cancelled", "disposed") \
                    and assignment["piece_cents"]:
                _fail("cancelled job assignment carries piece "
                      "pay")
            if not assignment["rework"]:
                key = (assignment["job_id"], assignment["stage"])
                if key in done_piece:
                    _fail("two paid-piece assignments for one "
                          "job stage")
                done_piece[key] = assignment["id"]
        elif status == "cancelled":
            if assignment["piece_cents"]:
                _fail("cancelled assignment carries piece pay")
    shifts_by_staff = {}
    for shift in rows("shifts"):
        starts = parse_stamp(shift["starts_at"], "shift start",
                             required=True)
        ends = parse_stamp(shift["ends_at"], "shift end",
                           required=True)
        if ends <= starts:
            _fail(f"shift {shift['id']} ends before it starts")
        minutes = int((ends - starts).total_seconds() // 60)
        if shift["minutes"] != minutes or minutes > 24 * 60:
            _fail(f"shift {shift['id']} minutes are incoherent")
        if ends.astimezone(tz).date() > export_day:
            _fail(f"shift {shift['id']} is after the export "
                  "date")
        check_currency(shift["currency"], "shift currency")
        # Shifts are recorded in the shop currency and the
        # shop currency is frozen once shifts exist, so a
        # shift in any other currency is tampering.
        if shift["currency"] != settings["currency"]:
            _fail(f"shift {shift['id']} currency is not the "
                  "shop currency")
        check_money(shift["hourly_rate_cents"], "shift rate")
        parse_stamp(shift["deleted_at"], "shift deleted date")
        if not shift["deleted_at"]:
            for other_start, other_end in shifts_by_staff.get(
                    shift["staff_id"], []):
                if starts < other_end and other_start < ends:
                    _fail("overlapping shifts for one staff "
                          "member")
            shifts_by_staff.setdefault(
                shift["staff_id"], []).append((starts, ends))
    for expense in rows("expenses"):
        if expense["amount_cents"] < 1:
            _fail(f"expense {expense['id']} amount is not "
                  "positive")
        check_money(expense["amount_cents"], "expense")
        check_currency(expense["currency"], "expense currency")
        # Expenses are recorded in the shop currency and the
        # shop currency is frozen once expenses exist, so an
        # expense in any other currency is tampering.
        if expense["currency"] != settings["currency"]:
            _fail(f"expense {expense['id']} currency is not "
                  "the shop currency")
        spent = parse_day(expense["spent_on"], "spent_on",
                          required=True)
        if spent > export_day:
            _fail(f"expense {expense['id']} is dated after "
                  "the export date")
        parse_stamp(expense["deleted_at"], "expense deleted date")


def _compute_cap(declared, basis_cents, multiplier):
    by_basis = basis_cents * multiplier
    if declared:
        return min(declared, by_basis) if by_basis else declared
    return by_basis


def restore(service, data):
    """Replace the database with a validated backup.

    Sequence high-water marks only move forward and identifiers
    issued by the database being replaced are retired, so a
    restore can never reissue an invoice, ticket, gift-card or
    artwork-tag number.
    """
    tables = validate_backup(data)
    store = service.store
    # Identifiers that stay live in the restored database are
    # protected by their own rows and the counters; retiring
    # them too would make the next backup carry a retired
    # identifier clashing with a live invoice/gift code, which
    # validation rejects. So only identifiers that disappear
    # in the wipe are retired, and any pre-existing retired
    # entry clashing with a live restored row is dropped (the
    # live row itself, and void/cancel retiring it later,
    # keep the number from ever being reissued).
    live_restored = {
        "invoice": {canonical_identifier(i["number"])
                    for i in tables["invoices"]
                    if i["status"] != "void"},
        "gift_card": {canonical_identifier(c["code"])
                      for c in tables["gift_cards"]
                      if c["status"] in ("active", "redeemed")},
        "ticket": {canonical_identifier(j["ticket_number"])
                   for j in tables["jobs"]},
        "artwork_tag": {canonical_identifier(a["tag_code"])
                        for a in tables["artworks"]},
    }
    with store.transaction():
        # Canonicalise pre-existing retired rows (strip padding,
        # drop padding/case duplicates) so the merged table
        # carries one clean row per retired identity.
        # Delete duplicates before stripping survivors, so a
        # strip can never collide with a not-yet-deleted twin
        # under UNIQUE(kind, value).
        kept_retired = set()
        for row in store.all("retired_identifiers"):
            identity = (row["kind"],
                        canonical_identifier(row["value"]))
            if identity in kept_retired:
                store._conn.execute(
                    "DELETE FROM retired_identifiers "
                    "WHERE id=?", (row["id"],))
            else:
                kept_retired.add(identity)
        for row in store.all("retired_identifiers"):
            if row["value"] != row["value"].strip():
                store._conn.execute(
                    "UPDATE retired_identifiers SET value=? "
                    "WHERE id=?",
                    (row["value"].strip(), row["id"]))
        for row in tables["retired_identifiers"]:
            store.retire_identifier(row["kind"], row["value"])
        for kind, table, column in (
                ("invoice", "invoices", "number"),
                ("ticket", "jobs", "ticket_number"),
                ("gift_card", "gift_cards", "code"),
                ("artwork_tag", "artworks", "tag_code")):
            for row in store.all(table):
                if canonical_identifier(row[column]) \
                        not in live_restored[kind]:
                    store.retire_identifier(kind, row[column])
        for row in store.all("retired_identifiers"):
            if canonical_identifier(row["value"]) \
                    in live_restored.get(row["kind"], ()):
                store._conn.execute(
                    "DELETE FROM retired_identifiers "
                    "WHERE id=?", (row["id"],))
        # Remember current counters; restore merges, never lowers.
        current_counters = {r["name"]: r["value"]
                            for r in store.all("counters")}
        store.wipe()
        for table in TABLES:
            if table in ("settings", "counters",
                         "retired_identifiers"):
                continue
            for row in tables[table]:
                store.insert_with_id(table, row)
        # Settings: replace wholesale with the backup's
        # (validated complete, defaults filled), so no target
        # configuration leaks into the restored database.
        store._conn.execute("DELETE FROM settings")
        for row in tables["settings"]:
            store.set_setting(row["key"], row["value"])
        store.set_setting("app", APP_MARKER)
        store.set_setting("schema_version", str(SCHEMA_VERSION))
        for row in tables["counters"]:
            store.raise_counter(row["name"], row["value"])
        for name, value in current_counters.items():
            store.raise_counter(name, value)
        # Counters must also cover every identifier in the
        # backup and every retired identifier, so deleting the
        # voided rows and zeroing a counter in a tampered
        # backup still cannot reissue a number.
        retired = store.all("retired_identifiers")
        for name, table, column, prefix in (
                ("invoice", "invoices", "number", "INV"),
                ("ticket", "jobs", "ticket_number", "FRM"),
                ("gift_card", "gift_cards", "code", "GC"),
                ("artwork_tag", "artworks", "tag_code", "ART")):
            highest = max(
                [sequence_suffix(r[column], prefix)
                 for r in tables[table]]
                + [sequence_suffix(r["value"], prefix)
                   for r in retired if r["kind"] == name]
                or [0])
            if highest:
                store.raise_counter(name, highest)
    return {"restored": {table: len(tables[table])
                         for table in TABLES}}
