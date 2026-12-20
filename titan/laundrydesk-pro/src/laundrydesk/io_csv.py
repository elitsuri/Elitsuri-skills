"""CSV import/export and validated JSON backup/restore.

CSV exports neutralise spreadsheet formula injection (cells starting
with =, +, -, @, tab or carriage return are quoted as text and
restored on import). Imports are atomic per row: a bad row leaves
nothing behind, errors carry physical line numbers, Excel's UTF-8
BOM is tolerated, and duplicate headers / extra values are rejected.

Backup/restore validates the whole payload semantically — structure,
settings, enums, money ranges, references, tag/invoice uniqueness —
before an atomic replace, so a bad or truncated file never destroys
live data. Restoring an empty backup over live data needs confirm.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict

from . import domain as d
from .errors import LaundryError, ValidationError
from .store import COLLECTIONS, counter_floor, validate_structure

# ---------------------------------------------------------------------------
# CSV plumbing
# ---------------------------------------------------------------------------

_FORMULA_STARTERS = ("=", "+", "-", "@", "\t", "\r")


def _escape_cell(value):
    text = "" if value is None else str(value)
    # Also escape a literal leading apostrophe before a formula
    # starter ("'=literal") so it survives the round-trip instead
    # of being eaten by _unescape_cell on import.
    if text[:1] in _FORMULA_STARTERS or (
            text[:1] == "'" and text[1:2] in _FORMULA_STARTERS):
        return "'" + text
    return text


def _unescape_cell(value):
    if len(value) > 1 and value[0] == "'" and (
            value[1] in _FORMULA_STARTERS
            or (value[1] == "'" and value[2:3] in _FORMULA_STARTERS)):
        return value[1:]
    return value


def _to_csv(fields, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields,
                            extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: _escape_cell(row.get(f, ""))
                         for f in fields})
    return buffer.getvalue()


def _from_csv(text, fields, label, optional_fields=()):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{label} CSV is empty", "CSV")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if reader.fieldnames is None:
        raise ValidationError(f"{label} CSV has no header row", "CSV")
    # Headers may carry spaces ("name, phone, ..."): map the
    # stripped name back to the raw key DictReader actually used.
    header_map = {}
    for raw_name in reader.fieldnames:
        stripped = (raw_name or "").strip()
        if stripped in header_map:
            raise ValidationError(
                f"{label} CSV has duplicate headers", "CSV")
        header_map[stripped] = raw_name
    missing = [f for f in fields if f not in header_map]
    if missing:
        raise ValidationError(
            f"{label} CSV is missing columns: {', '.join(missing)}",
            "CSV")
    wanted = list(fields) + [f for f in optional_fields
                             if f in header_map]
    rows = []
    for raw in reader:
        if raw.get(None):
            raise ValidationError(
                f"{label} CSV line {reader.line_num} has extra values",
                "CSV")
        if all(not (v or "").strip() for v in raw.values()):
            continue
        rows.append((reader.line_num,
                     {f: _unescape_cell(
                         (raw.get(header_map[f]) or "").strip())
                      for f in wanted}))
    return rows


def _int_or(value, field, default=0):
    if value in ("", None):
        return default
    # Strict digits: int() would silently accept "1_0" as 10.
    if not isinstance(value, str) \
            or not re.fullmatch(r"-?\d+", value.strip()):
        raise ValidationError(f"{field} must be an integer: {value!r}",
                              "CSV")
    return int(value)


def _bool(value, field):
    lowered = str(value).strip().lower()
    if lowered in ("1", "true", "yes", "y"):
        return True
    if lowered in ("0", "false", "no", "n", ""):
        return False
    raise ValidationError(f"{field} must be true/false: {value!r}",
                          "CSV")


def _result(imported, errors, warnings, skipped):
    return {"imported": imported, "errors": errors,
            "warnings": warnings, "skipped": skipped}


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------
CUSTOMER_FIELDS = ("name", "phone", "email", "address", "zone",
                   "starch", "fragrance", "allergy_notes",
                   "preferences", "credit_limit_cents", "notes")


def export_customers(service):
    return _to_csv(CUSTOMER_FIELDS,
                   service.list_customers(include_inactive=True))


def import_customers(service, text, skip_duplicates=False):
    rows = _from_csv(text, CUSTOMER_FIELDS, "customers")
    imported, errors, warnings, skipped = 0, [], [], 0
    for line, row in rows:
        try:
            service.add_customer(
                row["name"], phone=row["phone"], email=row["email"],
                address=row["address"], zone=row["zone"],
                starch=row["starch"] or "none",
                fragrance=row["fragrance"] or "scented",
                allergy_notes=row["allergy_notes"],
                preferences=row["preferences"],
                credit_limit_cents=_int_or(row["credit_limit_cents"],
                                           "credit_limit_cents"),
                notes=row["notes"])
            imported += 1
        except LaundryError as exc:
            if skip_duplicates and getattr(exc, "code", "") == "DUPLICATE":
                skipped += 1
                warnings.append(f"line {line}: skipped duplicate")
            else:
                errors.append(f"line {line}: {exc}")
    return _result(imported, errors, warnings, skipped)


# ---------------------------------------------------------------------------
# Price list
# ---------------------------------------------------------------------------
PRICE_FIELDS = ("code", "name", "service_type", "garment_type", "unit",
                "price_cents", "min_charge_cents", "turnaround_hours",
                "notes")


def export_prices(service):
    return _to_csv(PRICE_FIELDS,
                   service.list_price_items(include_inactive=True))


def import_prices(service, text, skip_duplicates=False):
    rows = _from_csv(text, PRICE_FIELDS, "price list")
    imported, errors, warnings, skipped = 0, [], [], 0
    for line, row in rows:
        try:
            service.add_price_item(
                row["code"], row["name"], row["service_type"],
                _int_or(row["price_cents"], "price_cents"),
                garment_type=row["garment_type"],
                unit=row["unit"] or "item",
                min_charge_cents=_int_or(row["min_charge_cents"],
                                         "min_charge_cents"),
                turnaround_hours=_int_or(row["turnaround_hours"],
                                         "turnaround_hours", 48),
                notes=row["notes"])
            imported += 1
        except LaundryError as exc:
            if skip_duplicates and getattr(exc, "code", "") == "DUPLICATE":
                skipped += 1
                warnings.append(f"line {line}: skipped duplicate")
            else:
                errors.append(f"line {line}: {exc}")
    return _result(imported, errors, warnings, skipped)


# ---------------------------------------------------------------------------
# Orders (export: one row per garment line; import: one garment/order)
# ---------------------------------------------------------------------------
ORDER_FIELDS = ("ticket_number", "customer_id", "customer_name",
                "status", "rush", "intake_at", "promised_at",
                "ready_at", "tag_code", "garment_type", "service_type",
                "quantity", "weight_grams", "color_group", "fabric",
                "line_total_cents", "order_total_cents",
                "balance_due_cents")
ORDER_IMPORT_FIELDS = ("customer_id", "garment_type", "service_type",
                       "quantity", "weight_grams", "color_group",
                       "fabric", "unit_price_cents", "rush", "tag_code")


def export_orders(service):
    customers = {c["id"]: c["name"]
                 for c in service.list_customers(include_inactive=True)}
    rows = []
    for order in service.list_orders():
        for garment in service.order_garments(order["id"]):
            rows.append({
                "ticket_number": order["ticket_number"],
                "customer_id": order["customer_id"],
                "customer_name": customers.get(order["customer_id"],
                                               ""),
                "status": order["status"], "rush": order["rush"],
                "intake_at": order["intake_at"],
                "promised_at": order["promised_at"],
                "ready_at": order["ready_at"],
                "tag_code": garment["tag_code"],
                "garment_type": garment["garment_type"],
                "service_type": garment["service_type"],
                "quantity": garment["quantity"],
                "weight_grams": garment["weight_grams"],
                "color_group": garment["color_group"],
                "fabric": garment["fabric"],
                "line_total_cents": garment["line_total_cents"],
                "order_total_cents": order["total_cents"],
                "balance_due_cents": order["balance_due_cents"],
            })
    return _to_csv(ORDER_FIELDS, rows)


def import_orders(service, text, skip_duplicates=False):
    """Import simple one-garment orders (bulk intake sheets).

    Delicate lines (silk/cashmere/leather/suede/leather-special)
    are rejected unless the sheet carries a ``delicate_ack``
    column recording the customer's acknowledgment; an import
    never fabricates one.
    """
    rows = _from_csv(text, ORDER_IMPORT_FIELDS, "orders",
                     optional_fields=("delicate_ack", "delicate"))
    imported, errors, warnings, skipped = 0, [], [], 0
    for line, row in rows:
        try:
            spec = {
                "garment_type": row["garment_type"] or "other",
                "service_type": row["service_type"] or "wash",
                "quantity": _int_or(row["quantity"], "quantity", 1),
                "weight_grams": _int_or(row["weight_grams"],
                                        "weight_grams"),
                "color_group": row["color_group"] or "mixed",
                "fabric": row["fabric"] or "other",
                "delicate_ack": _bool(row.get("delicate_ack", ""),
                                      "delicate_ack"),
            }
            if row.get("delicate"):
                spec["delicate"] = _bool(row["delicate"], "delicate")
            if row["unit_price_cents"]:
                spec["unit_price_cents"] = _int_or(
                    row["unit_price_cents"], "unit_price_cents")
            if row["tag_code"]:
                spec["tag_code"] = row["tag_code"]
            service.create_order(
                _int_or(row["customer_id"], "customer_id"), [spec],
                rush=row["rush"] or "standard")
            imported += 1
        except LaundryError as exc:
            if skip_duplicates and getattr(exc, "code", "") == "DUPLICATE":
                skipped += 1
                warnings.append(f"line {line}: skipped duplicate")
            else:
                errors.append(f"line {line}: {exc}")
    return _result(imported, errors, warnings, skipped)


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------

def backup(service):
    """Serialize the whole shop database as JSON text."""
    return json.dumps(service.store.snapshot(), ensure_ascii=False,
                      indent=1) + "\n"


# Field kinds: text, int, money (int >= 0), bool, date, timestamp,
# list, or ("enum", choices). Fields not listed are rejected.
def _specs():
    text, integer, money, boolean = "text", "int", "money", "bool"
    return {
        "customers": {
            "name": text, "phone": text, "email": text,
            "address": text, "zone": ("enum", d.ZONES),
            "starch": ("enum", d.STARCH_LEVELS),
            "fragrance": ("enum", d.FRAGRANCE_PREFS),
            "allergy_notes": text, "preferences": text,
            "credit_limit_cents": money,
            "account_balance_cents": money,
            "loyalty_points": integer, "notes": text,
            "active": boolean, "created_at": "timestamp"},
        "price_items": {
            "code": text, "name": text,
            "service_type": ("enum", d.SERVICE_TYPES),
            "garment_type": ("enum", d.GARMENT_TYPES + ("",)),
            "unit": ("enum", d.PRICE_UNITS), "price_cents": money,
            "min_charge_cents": money, "turnaround_hours": integer,
            "notes": text, "active": boolean,
            "created_at": "timestamp"},
        "orders": {
            "ticket_number": text, "customer_id": integer,
            "status": ("enum", d.ORDER_STATUSES),
            "rush": ("enum", d.RUSH_LEVELS),
            "intake_at": "timestamp", "promised_at": "timestamp",
            "ready_at": "timestamp?", "completed_at": "timestamp?",
            "cancelled_at": "timestamp?",
            "subtotal_cents": money, "surcharge_cents": money,
            "discount_cents": money, "delivery_fee_cents": money,
            "storage_fee_cents": money, "total_cents": money,
            "delivery_requested": boolean,
            "pickup_requested": boolean, "rewash_count": integer,
            "qc_passed": boolean, "loyalty_earned": integer,
            "loyalty_redeemed_cents": money,
            "package_applied_cents": money, "notes": text,
            "created_at": "timestamp"},
        "garments": {
            "order_id": integer, "tag_code": text,
            "garment_type": ("enum", d.GARMENT_TYPES),
            "service_type": ("enum", d.SERVICE_TYPES),
            "quantity": integer, "weight_grams": integer,
            "color_group": ("enum", d.COLOR_GROUPS),
            "fabric": ("enum", d.FABRICS), "color": text,
            "care_instructions": text, "damage_notes": text,
            "stain_notes": text, "delicate": boolean,
            "delicate_ack": boolean, "price_item_id": "int?",
            "unit_price_cents": money, "line_total_cents": money,
            "status": ("enum", d.GARMENT_STATUSES),
            "load_id": "int?", "picked_up_at": "timestamp?",
            "rewash_count": integer},
        "machines": {
            "name": text, "kind": ("enum", d.MACHINE_KINDS),
            "capacity_grams": integer,
            "status": ("enum", d.MACHINE_STATUSES),
            "maintenance_interval_days": integer,
            "last_maintenance_on": "date", "cycles": integer,
            "total_load_grams": integer, "notes": text,
            "created_at": "timestamp"},
        "loads": {
            "machine_id": integer, "garment_ids": "list",
            "total_weight_grams": integer,
            "status": ("enum", d.LOAD_STATUSES),
            "scheduled_at": "timestamp?", "started_at": "timestamp?",
            "completed_at": "timestamp?", "notes": text,
            "created_at": "timestamp"},
        "inventory": {
            "sku": text, "name": text,
            "category": ("enum", d.INVENTORY_CATEGORIES),
            "unit": ("enum", d.INVENTORY_UNITS),
            "quantity": integer, "reorder_point": integer,
            "unit_cost_cents": money, "notes": text,
            "active": boolean, "created_at": "timestamp"},
        "stock_moves": {
            "item_id": integer, "delta": integer,
            "quantity_after": integer, "reason": text,
            "created_at": "timestamp"},
        "staff": {
            "name": text, "role": ("enum", d.STAFF_ROLES),
            "email": text, "phone": text,
            "hourly_rate_cents": money, "piece_rate_cents": money,
            "commission_bps": integer, "notes": text,
            "active": boolean, "created_at": "timestamp"},
        "shifts": {
            "staff_id": integer, "starts_at": "timestamp",
            "ends_at": "timestamp", "minutes": integer,
            "hourly_rate_cents": money, "pay_cents": money,
            "notes": text, "created_at": "timestamp"},
        "piece_work": {
            "staff_id": integer,
            "kind": ("enum", d.PIECE_WORK_KINDS),
            "garment_ids": "list", "pieces": integer,
            "piece_rate_cents": money, "pay_cents": money,
            "notes": text, "created_at": "timestamp"},
        "packages": {
            "customer_id": integer, "name": text,
            "face_value_cents": money, "price_paid_cents": money,
            "balance_cents": money,
            "status": ("enum", d.PACKAGE_STATUSES),
            "expires_on": "date?", "created_at": "timestamp"},
        "package_ledger": {
            "package_id": integer, "order_id": "int?",
            "delta_cents": integer, "balance_after_cents": money,
            "kind": text, "idempotency_key": text,
            "created_at": "timestamp"},
        "loyalty_ledger": {
            "customer_id": integer, "order_id": "int?",
            "points_delta": integer, "balance_after": integer,
            "kind": text, "reason": text,
            "created_at": "timestamp"},
        "payments": {
            "customer_id": integer, "order_id": "int?",
            "package_id": "int?",
            "kind": ("enum", d.PAYMENT_KINDS),
            "amount_cents": money,
            "method": ("enum", d.PAYMENT_METHODS),
            "staff_id": "int?", "notes": text,
            "created_at": "timestamp"},
        "refunds": {
            "order_id": integer, "customer_id": integer,
            "amount_cents": money,
            "method": ("enum", d.REFUND_METHODS), "reason": text,
            "created_at": "timestamp"},
        "payouts": {
            "customer_id": integer,
            "kind": ("enum", d.PAYOUT_KINDS),
            "reference_id": integer, "amount_cents": money,
            "method": ("enum", d.PAYOUT_METHODS), "reason": text,
            "created_at": "timestamp"},
        "invoices": {
            "number": text, "order_id": integer,
            "customer_id": integer, "issued_on": "date",
            "due_on": "date?",
            "status": ("enum", d.INVOICE_STATUSES),
            "currency": text, "subtotal_cents": integer,
            "vat_bps": integer, "vat_cents": integer,
            "total_cents": money, "lines": "list",
            "created_at": "timestamp"},
        "claims": {
            "order_id": integer, "customer_id": integer,
            "garment_id": "int?", "kind": ("enum", d.CLAIM_KINDS),
            "description": text, "claimed_cents": money,
            "cleaning_charge_cents": money, "cap_multiple": integer,
            "cap_cents": money,
            "approved_cents": money, "paid_cents": money,
            "status": ("enum", d.CLAIM_STATUSES),
            "created_at": "timestamp", "resolved_at": "timestamp?"},
        "deliveries": {
            "order_id": integer, "customer_id": integer,
            "kind": ("enum", d.DELIVERY_KINDS),
            "scheduled_at": "timestamp", "address": text,
            "zone": ("enum", d.ZONES), "fee_cents": money,
            "status": ("enum", d.DELIVERY_STATUSES),
            "route_id": "int?", "driver_id": "int?", "notes": text,
            "completed_at": "timestamp?",
            "created_at": "timestamp"},
        "routes": {
            "on_date": "date", "zone": ("enum", d.ZONES),
            "driver_id": "int?", "delivery_ids": "list",
            "status": ("enum", d.ROUTE_STATUSES),
            "created_at": "timestamp"},
        "qc_records": {
            "order_id": integer, "result": ("enum", d.QC_RESULTS),
            "garment_ids": "list", "staff_id": "int?",
            "notes": text, "created_at": "timestamp"},
        "warnings": {
            "order_id": integer, "method": text, "notes": text,
            "created_at": "timestamp"},
    }


def _bad(collection, field, value, why):
    raise ValidationError(
        f"backup {collection}.{field} {why}: {value!r}", "BACKUP")


def _validate_value(collection, field, spec, value):
    if isinstance(spec, tuple):  # enum
        if value not in spec[1]:
            _bad(collection, field, value, "is not an allowed value")
        return
    if spec == "text":
        if not isinstance(value, str):
            _bad(collection, field, value, "must be text")
    elif spec in ("int", "money"):
        if isinstance(value, bool) or not isinstance(value, int):
            _bad(collection, field, value, "must be an integer")
        if spec == "money" and not 0 <= value <= d.MAX_MONEY_CENTS:
            _bad(collection, field, value, "is out of money range")
    elif spec == "int?":
        if value is not None and (isinstance(value, bool)
                                  or not isinstance(value, int)):
            _bad(collection, field, value, "must be an integer or null")
    elif spec == "bool":
        if not isinstance(value, bool):
            _bad(collection, field, value, "must be true/false")
    elif spec == "list":
        if not isinstance(value, list):
            _bad(collection, field, value, "must be a list")
        for entry in value:
            if isinstance(entry, float):
                _bad(collection, field, value, "must not contain floats")
    elif spec in ("date", "date?"):
        if spec == "date?" and value in ("", None):
            return
        try:
            d.parse_date(value, field)
        except ValidationError:
            _bad(collection, field, value, "must be an ISO date")
    elif spec in ("timestamp", "timestamp?"):
        if spec == "timestamp?" and value in ("", None):
            return
        try:
            d.parse_timestamp(value, field)
        except ValidationError:
            _bad(collection, field, value, "must be ISO 8601")


# References: collection.field -> target collection (None allowed).
_REFERENCES = {
    ("orders", "customer_id"): "customers",
    ("garments", "order_id"): "orders",
    ("garments", "price_item_id"): "price_items",
    ("garments", "load_id"): "loads",
    ("loads", "machine_id"): "machines",
    ("stock_moves", "item_id"): "inventory",
    ("shifts", "staff_id"): "staff",
    ("piece_work", "staff_id"): "staff",
    ("packages", "customer_id"): "customers",
    ("package_ledger", "package_id"): "packages",
    ("package_ledger", "order_id"): "orders",
    ("loyalty_ledger", "customer_id"): "customers",
    ("loyalty_ledger", "order_id"): "orders",
    ("payments", "customer_id"): "customers",
    ("payments", "order_id"): "orders",
    ("payments", "package_id"): "packages",
    ("payments", "staff_id"): "staff",
    ("refunds", "order_id"): "orders",
    ("refunds", "customer_id"): "customers",
    ("payouts", "customer_id"): "customers",
    ("invoices", "order_id"): "orders",
    ("invoices", "customer_id"): "customers",
    ("claims", "order_id"): "orders",
    ("claims", "customer_id"): "customers",
    ("claims", "garment_id"): "garments",
    ("deliveries", "order_id"): "orders",
    ("deliveries", "customer_id"): "customers",
    ("deliveries", "route_id"): "routes",
    ("deliveries", "driver_id"): "staff",
    ("routes", "driver_id"): "staff",
    ("qc_records", "order_id"): "orders",
    ("qc_records", "staff_id"): "staff",
    ("warnings", "order_id"): "orders",
}


def _check_id_list(payload, collection, field, target, ids):
    for row in payload[collection]:
        values = row[field]
        if len(set(values)) != len(values) if all(
                isinstance(v, int) and not isinstance(v, bool)
                for v in values) else False:
            raise ValidationError(
                f"backup {collection}.{field} has duplicates",
                "BACKUP")
        for value in values:
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value not in ids[target]:
                raise ValidationError(
                    f"backup {collection}.{field} references "
                    f"missing {target} {value!r}", "BACKUP")


def validate_backup_payload(payload):
    """Full semantic validation; raises ValidationError on any flaw.

    Beyond structure/enums/references this enforces the invariants
    the service layer maintains: money never negative or overpaid,
    refunds capped by route collected, line totals matching order
    subtotals, delicate acknowledgments present, no duplicate
    active customers / idempotency keys / live invoices, ledger
    running balances, and counters repaired so ticket/tag/invoice
    numbers can never be reissued after a restore.
    """
    validate_structure(payload)
    settings = dict(payload["settings"])
    for key in d.INTERNAL_SETTING_KEYS:
        settings.pop(key, None)
    d.validate_settings(settings)
    specs = _specs()
    ids = {name: {row["id"] for row in payload[name]}
           for name in COLLECTIONS}
    by_id = {name: {row["id"]: row for row in payload[name]}
             for name in COLLECTIONS}
    for name in COLLECTIONS:
        spec = specs[name]
        for row in payload[name]:
            unknown = set(row) - set(spec) - {"id"}
            if unknown:
                raise ValidationError(
                    f"backup {name} has unknown fields: "
                    f"{', '.join(sorted(unknown))}", "BACKUP")
            missing = set(spec) - set(row)
            if missing:
                raise ValidationError(
                    f"backup {name} record {row['id']} is missing "
                    f"fields: {', '.join(sorted(missing))}", "BACKUP")
            for field, field_spec in spec.items():
                _validate_value(name, field, field_spec, row[field])
    for (name, field), target in _REFERENCES.items():
        for row in payload[name]:
            value = row[field]
            if value is not None and value not in ids[target]:
                raise ValidationError(
                    f"backup {name}.{field} references missing "
                    f"{target} {value}", "BACKUP")
    # References inside list fields are checked too.
    _check_id_list(payload, "loads", "garment_ids", "garments", ids)
    _check_id_list(payload, "routes", "delivery_ids",
                   "deliveries", ids)
    _check_id_list(payload, "piece_work", "garment_ids",
                   "garments", ids)
    _check_id_list(payload, "qc_records", "garment_ids",
                   "garments", ids)

    def bad(message):
        raise ValidationError(f"backup {message}", "BACKUP")

    def in_range(value, low, high, label):
        if not low <= value <= high:
            bad(f"{label} out of range: {value}")

    # Uniqueness that the shop relies on.
    for name, field in (("garments", "tag_code"),
                        ("invoices", "number"),
                        ("orders", "ticket_number"),
                        ("price_items", "code"),
                        ("inventory", "sku"),
                        ("machines", "name")):
        seen = set()
        for row in payload[name]:
            key = str(row[field]).lower()
            if key in seen:
                bad(f"has duplicate {name}.{field}: {row[field]}")
            seen.add(key)
    seen_emails, seen_phones = set(), set()
    for customer in payload["customers"]:
        if not customer["name"].strip():
            bad("customer name is empty")
        if not customer["phone"] and not customer["email"]:
            bad("customer needs a phone number or an email address")
        if customer["email"]:
            try:
                d.optional_email(customer["email"])
            except ValidationError:
                bad(f"customer email is invalid: "
                    f"{customer['email']!r}")
        if customer["phone"] and len(
                d.normalize_phone(customer["phone"])) < 5:
            bad("customer phone looks too short")
        if customer["loyalty_points"] < 0:
            bad("customer has negative loyalty points")
        if customer["account_balance_cents"] > \
                customer["credit_limit_cents"]:
            bad("customer account balance exceeds credit limit")
        if customer.get("active", True):
            if customer["email"]:
                key = customer["email"].strip().lower()
                if key in seen_emails:
                    bad(f"duplicate active customer email: {key}")
                seen_emails.add(key)
            if customer["phone"]:
                key = d.normalize_phone(customer["phone"])
                if key in seen_phones:
                    bad(f"duplicate active customer phone: "
                        f"{customer['phone']}")
                seen_phones.add(key)
    for item in payload["price_items"]:
        in_range(item["price_cents"], 1, d.MAX_MONEY_CENTS,
                 "price_items.price_cents")
        in_range(item["turnaround_hours"], 1, 720,
                 "price_items.turnaround_hours")
        if item["unit"] == "item" and item["min_charge_cents"]:
            bad("min_charge_cents only applies to per-kg pricing")
    for machine in payload["machines"]:
        in_range(machine["capacity_grams"], 1, d.MAX_WEIGHT_GRAMS,
                 "machines.capacity_grams")
        in_range(machine["maintenance_interval_days"], 1, 3650,
                 "machines.maintenance_interval_days")
        in_range(machine["cycles"], 0, 10 ** 9, "machines.cycles")
        in_range(machine["total_load_grams"], 0, 10 ** 12,
                 "machines.total_load_grams")
    for item in payload["inventory"]:
        in_range(item["quantity"], 0, 10 ** 9, "inventory.quantity")
        in_range(item["reorder_point"], 0, 10 ** 9,
                 "inventory.reorder_point")
    for move in payload["stock_moves"]:
        if move["delta"] == 0:
            bad("stock move delta is zero")
        in_range(move["quantity_after"], 0, 10 ** 9,
                 "stock_moves.quantity_after")
    for member in payload["staff"]:
        in_range(member["commission_bps"], 0, 10000,
                 "staff.commission_bps")
        if member["email"]:
            try:
                d.optional_email(member["email"])
            except ValidationError:
                bad("staff email is invalid")
    shifts_by_staff = defaultdict(list)
    for shift in payload["shifts"]:
        starts = d.parse_timestamp(shift["starts_at"])
        ends = d.parse_timestamp(shift["ends_at"])
        if ends <= starts:
            bad("shift ends before it starts")
        seconds = int((ends - starts).total_seconds())
        if seconds > 24 * 3600:
            bad("shift is longer than 24 hours")
        if shift["minutes"] not in (seconds // 60,
                                    -(-seconds // 60)):
            bad("shift minutes do not match its start/end")
        expected_pay = d.div_round_half_up(
            shift["hourly_rate_cents"] * shift["minutes"], 60)
        if shift["pay_cents"] != expected_pay:
            bad("shift pay does not match rate and minutes")
        for other_start, other_end in shifts_by_staff[
                shift["staff_id"]]:
            if starts < other_end and other_start < ends:
                bad("overlapping shifts for one staff member")
        shifts_by_staff[shift["staff_id"]].append((starts, ends))
    piece_seen = set()
    for work in payload["piece_work"]:
        in_range(work["pieces"], 1, 10 ** 7, "piece_work.pieces")
        if work["pay_cents"] != work["pieces"] * \
                work["piece_rate_cents"]:
            bad("piece work pay does not match pieces and rate")
        expected_pieces = sum(
            by_id["garments"][gid]["quantity"]
            for gid in work["garment_ids"])
        if work["pieces"] != expected_pieces:
            bad("piece work pieces do not match its garments")
        for gid in work["garment_ids"]:
            key = (work["kind"], gid)
            if key in piece_seen:
                bad("piece work logged twice for a garment/kind")
            piece_seen.add(key)
    for load in payload["loads"]:
        in_range(load["total_weight_grams"], 0, 10 ** 9,
                 "loads.total_weight_grams")
        if load["status"] == "running" and not load["garment_ids"]:
            bad("running load has no garments")
        if load["status"] in ("planned", "running"):
            for gid in load["garment_ids"]:
                if by_id["garments"][gid].get("load_id") != load["id"]:
                    bad("load garment does not point back at the "
                        "load")
    for garment in payload["garments"]:
        in_range(garment["quantity"], 1, 1000, "garments.quantity")
        in_range(garment["weight_grams"], 0, d.MAX_WEIGHT_GRAMS,
                 "garments.weight_grams")
        in_range(garment["unit_price_cents"], 1, d.MAX_MONEY_CENTS,
                 "garments.unit_price_cents")
        in_range(garment["line_total_cents"], 1, d.MAX_MONEY_CENTS,
                 "garments.line_total_cents")
        in_range(garment["rewash_count"], 0, 10 ** 6,
                 "garments.rewash_count")
        try:
            d.validate_tag_code(garment["tag_code"])
        except ValidationError:
            bad(f"garment tag is invalid: {garment['tag_code']!r}")
        derived = (garment["fabric"] in d.DELICATE_FABRICS
                   or garment["service_type"] == "leather-special")
        if derived and not garment["delicate"]:
            bad("delicate garment is not flagged delicate")
        if garment["delicate"] and not garment["delicate_ack"]:
            bad("delicate garment has no recorded acknowledgment")
        price_item = by_id["price_items"].get(
            garment["price_item_id"])
        if price_item is not None and price_item["unit"] == "kg":
            minimum = -(-garment["weight_grams"]
                        * garment["unit_price_cents"] // 1000)
            if garment["line_total_cents"] < minimum:
                bad("per-kg line total is below the weight charge")
        elif garment["line_total_cents"] != \
                garment["unit_price_cents"] * garment["quantity"]:
            bad("garment line total does not match price x quantity")
        load_id = garment.get("load_id")
        if load_id is not None:
            load = by_id["loads"][load_id]
            if load["status"] in ("planned", "running") and \
                    garment["id"] not in load["garment_ids"]:
                bad("garment points at a load that does not hold it")

    garments_by_order = defaultdict(list)
    for garment in payload["garments"]:
        garments_by_order[garment["order_id"]].append(garment)
    payments_by_order = defaultdict(list)
    for payment in payload["payments"]:
        in_range(payment["amount_cents"], 1, d.MAX_MONEY_CENTS,
                 "payments.amount_cents")
        if payment["kind"] in ("order", "deposit"):
            if payment["order_id"] is None \
                    or payment["package_id"] is not None:
                bad("order payment has wrong references")
            if by_id["orders"][payment["order_id"]][
                    "customer_id"] != payment["customer_id"]:
                bad("payment customer does not match its order")
            payments_by_order[payment["order_id"]].append(payment)
        elif payment["kind"] == "package":
            if payment["package_id"] is None \
                    or payment["order_id"] is not None:
                bad("package payment has wrong references")
            if by_id["packages"][payment["package_id"]][
                    "customer_id"] != payment["customer_id"]:
                bad("package payment customer does not match")
        else:  # account-settlement
            if payment["order_id"] is not None \
                    or payment["package_id"] is not None \
                    or payment["method"] == "account":
                bad("account settlement has wrong references/method")
    refunds_by_order = defaultdict(list)
    for refund in payload["refunds"]:
        in_range(refund["amount_cents"], 1, d.MAX_MONEY_CENTS,
                 "refunds.amount_cents")
        if by_id["orders"][refund["order_id"]]["customer_id"] != \
                refund["customer_id"]:
            bad("refund customer does not match its order")
        refunds_by_order[refund["order_id"]].append(refund)
    for payout in payload["payouts"]:
        in_range(payout["amount_cents"], 1, d.MAX_MONEY_CENTS,
                 "payouts.amount_cents")
        target = ("packages" if payout["kind"] == "package-refund"
                  else "claims")
        if payout["reference_id"] not in ids[target]:
            bad(f"payout references missing {target} "
                f"{payout['reference_id']}")
    for order in payload["orders"]:
        if not re.fullmatch(r"T-\d+", order["ticket_number"]):
            bad(f"ticket number is invalid: "
                f"{order['ticket_number']!r}")
        expected = (order["subtotal_cents"] + order["surcharge_cents"]
                    - order["discount_cents"]
                    + order["delivery_fee_cents"])
        if order["total_cents"] != expected:
            bad(f"order {order['id']} total does not match its parts")
        if order["discount_cents"] > order["subtotal_cents"] \
                + order["surcharge_cents"]:
            bad("order discount exceeds the order amount")
        if order["surcharge_cents"] != d.bps_of(
                order["subtotal_cents"],
                d.RUSH_SURCHARGE_BPS[order["rush"]]):
            bad("order surcharge does not match its rush level")
        line_sum = sum(g["line_total_cents"]
                       for g in garments_by_order[order["id"]])
        if line_sum != order["subtotal_cents"]:
            bad(f"order {order['id']} subtotal does not match its "
                f"garment lines")
        if not garments_by_order[order["id"]]:
            bad(f"order {order['id']} has no garments")
        in_range(order["rewash_count"], 0, 10 ** 6,
                 "orders.rewash_count")
        in_range(order["loyalty_earned"], 0, 10 ** 9,
                 "orders.loyalty_earned")
        intake = d.parse_timestamp(order["intake_at"])
        if d.parse_timestamp(order["promised_at"]) < intake:
            bad("order promised before intake")
        status = order["status"]
        if status in ("ready", "picked-up", "delivered",
                      "disposed") and not order["ready_at"]:
            bad(f"{status} order has no ready_at")
        if status in ("picked-up", "delivered", "disposed") \
                and not order["completed_at"]:
            bad(f"{status} order has no completed_at")
        if status == "cancelled" and not order["cancelled_at"]:
            bad("cancelled order has no cancelled_at")
        if order["qc_passed"] and status not in (
                "ready", "picked-up", "delivered", "disposed"):
            bad("qc_passed set before the order reached ready")
        if status in ("ready", "picked-up", "delivered") \
                and not order["qc_passed"]:
            bad(f"{status} order never passed QC")
        garment_statuses = {g["status"]
                            for g in garments_by_order[order["id"]]}
        if status == "picked-up" and garment_statuses & {
                "ready", "received", "in-process", "damaged",
                "delivered"}:
            bad("picked-up order still has garments in the shop")
        if status == "delivered" and garment_statuses & {
                "ready", "received", "in-process", "damaged",
                "picked-up"}:
            bad("delivered order has mixed/outstanding garments")
        if status == "ready" and garment_statuses & {
                "received", "in-process", "delivered", "returned"}:
            bad("ready order has garments in an impossible state")
        if status in ("intake", "sorting", "cleaning", "pressing",
                      "quality-check") and garment_statuses & {
                "ready", "picked-up", "delivered", "disposed",
                "returned"}:
            bad(f"{status} order has garments in an impossible "
                f"state")
        # Money: settled never exceeds what was charged, and
        # refunds never exceed what arrived by the same route.
        paid = sum(p["amount_cents"]
                   for p in payments_by_order[order["id"]])
        refunded = sum(r["amount_cents"]
                       for r in refunds_by_order[order["id"]])
        settled = (paid - refunded + order["package_applied_cents"]
                   + order["loyalty_redeemed_cents"])
        if settled > order["total_cents"] \
                + order["storage_fee_cents"]:
            bad(f"order {order['id']} is over-settled (negative "
                f"balance due)")
        for on_account in (False, True):
            route_paid = sum(
                p["amount_cents"]
                for p in payments_by_order[order["id"]]
                if (p["method"] == "account") == on_account)
            route_refunded = sum(
                r["amount_cents"]
                for r in refunds_by_order[order["id"]]
                if (r["method"] == "account") == on_account)
            if route_refunded > route_paid:
                bad(f"order {order['id']} refunds exceed money "
                    f"collected by that route")
    # Account balances reconcile with account charges/settlements.
    for customer in payload["customers"]:
        charged = sum(p["amount_cents"] for p in payload["payments"]
                      if p["customer_id"] == customer["id"]
                      and p["method"] == "account")
        settled = sum(p["amount_cents"] for p in payload["payments"]
                      if p["customer_id"] == customer["id"]
                      and p["kind"] == "account-settlement")
        reversed_charges = sum(
            r["amount_cents"] for r in payload["refunds"]
            if r["customer_id"] == customer["id"]
            and r["method"] == "account")
        if customer["account_balance_cents"] != \
                charged - settled - reversed_charges:
            bad("customer account balance does not reconcile with "
                "account charges and settlements")
    for package in payload["packages"]:
        in_range(package["face_value_cents"], 1, d.MAX_MONEY_CENTS,
                 "packages.face_value_cents")
        in_range(package["price_paid_cents"], 1, d.MAX_MONEY_CENTS,
                 "packages.price_paid_cents")
        if package["balance_cents"] > package["face_value_cents"]:
            bad("package balance exceeds its face value")
        if package["status"] in ("exhausted", "cancelled") \
                and package["balance_cents"] != 0:
            bad(f"{package['status']} package still has balance")
        if package["status"] in ("active", "expired") \
                and package["balance_cents"] <= 0:
            bad(f"{package['status']} package has no balance")
        package_payments = sum(
            p["amount_cents"] for p in payload["payments"]
            if p.get("package_id") == package["id"])
        if package_payments != package["price_paid_cents"]:
            bad("package payments do not match its price paid")
    ledger_by_package = defaultdict(list)
    seen_keys = set()
    for entry in payload["package_ledger"]:
        if entry["kind"] not in ("purchase", "spend",
                                 "spend-reversal", "cancel"):
            bad(f"unknown package ledger kind: {entry['kind']!r}")
        if entry["delta_cents"] == 0:
            bad("package ledger delta is zero")
        if entry["kind"] in ("purchase", "spend-reversal") \
                and entry["delta_cents"] < 0:
            bad("package ledger credit has a negative delta")
        if entry["kind"] in ("spend", "cancel") \
                and entry["delta_cents"] > 0:
            bad("package ledger debit has a positive delta")
        if entry["idempotency_key"]:
            if entry["idempotency_key"] in seen_keys:
                bad("duplicate package idempotency key: "
                    f"{entry['idempotency_key']}")
            seen_keys.add(entry["idempotency_key"])
        if entry.get("order_id") is not None:
            package = by_id["packages"][entry["package_id"]]
            order = by_id["orders"][entry["order_id"]]
            if package["customer_id"] != order["customer_id"]:
                bad("package ledger order belongs to another "
                    "customer")
        ledger_by_package[entry["package_id"]].append(entry)
    for package in payload["packages"]:
        running = 0
        for entry in sorted(ledger_by_package[package["id"]],
                            key=lambda e: e["id"]):
            running += entry["delta_cents"]
            if running < 0 or entry["balance_after_cents"] != running:
                bad("package ledger running balance is inconsistent")
        if running != package["balance_cents"]:
            bad("package ledger does not add up to its balance")
    for order in payload["orders"]:
        net_spent = sum(
            -entry["delta_cents"]
            for entry in payload["package_ledger"]
            if entry.get("order_id") == order["id"]
            and entry["kind"] in ("spend", "spend-reversal"))
        if net_spent != order["package_applied_cents"]:
            bad("order package credit does not match its ledger")
    loyalty_by_customer = defaultdict(list)
    for entry in payload["loyalty_ledger"]:
        if entry["kind"] not in ("adjustment", "earn", "redeem",
                                 "redeem-reversal", "clawback"):
            bad(f"unknown loyalty ledger kind: {entry['kind']!r}")
        if entry["points_delta"] == 0:
            bad("loyalty ledger delta is zero")
        if entry["kind"] in ("earn", "redeem-reversal") \
                and entry["points_delta"] < 0:
            bad("loyalty credit has a negative delta")
        if entry["kind"] in ("redeem", "clawback") \
                and entry["points_delta"] > 0:
            bad("loyalty debit has a positive delta")
        in_range(entry["balance_after"], 0, 10 ** 12,
                 "loyalty_ledger.balance_after")
        loyalty_by_customer[entry["customer_id"]].append(entry)
    for customer in payload["customers"]:
        running = 0
        for entry in sorted(loyalty_by_customer[customer["id"]],
                            key=lambda e: e["id"]):
            running += entry["points_delta"]
            if running < 0 or entry["balance_after"] != running:
                bad("loyalty ledger running balance is inconsistent")
        if running != customer["loyalty_points"]:
            bad("loyalty ledger does not add up to the balance")
    live_invoices = defaultdict(list)
    for invoice in payload["invoices"]:
        if not re.fullmatch(r"INV-\d+", invoice["number"]):
            bad(f"invoice number is invalid: {invoice['number']!r}")
        if invoice["currency"] not in d.CURRENCIES:
            bad(f"invoice currency is invalid: "
                f"{invoice['currency']!r}")
        in_range(invoice["total_cents"], 1, d.MAX_MONEY_CENTS,
                 "invoices.total_cents")
        in_range(invoice["vat_bps"], 0, 10000, "invoices.vat_bps")
        net, vat = d.vat_split(invoice["total_cents"],
                               invoice["vat_bps"])
        if invoice["subtotal_cents"] != net \
                or invoice["vat_cents"] != vat:
            bad("invoice net/VAT split is inconsistent")
        if by_id["orders"][invoice["order_id"]]["customer_id"] != \
                invoice["customer_id"]:
            bad("invoice customer does not match its order")
        if invoice["due_on"] and invoice["due_on"] < \
                invoice["issued_on"]:
            bad("invoice due before it was issued")
        if not invoice["lines"]:
            bad("invoice has no lines")
        line_total = 0
        for line in invoice["lines"]:
            if not isinstance(line, dict) or set(line) != {
                    "description", "quantity", "amount_cents"}:
                bad("invoice line has wrong fields")
            if not isinstance(line["description"], str):
                bad("invoice line description must be text")
            if isinstance(line["quantity"], bool) \
                    or not isinstance(line["quantity"], int) \
                    or line["quantity"] < 1:
                bad("invoice line quantity must be a positive "
                    "integer")
            if isinstance(line["amount_cents"], bool) \
                    or not isinstance(line["amount_cents"], int) \
                    or abs(line["amount_cents"]) > d.MAX_MONEY_CENTS:
                bad("invoice line amount must be integer cents")
            line_total += line["amount_cents"]
        if line_total != invoice["total_cents"]:
            bad("invoice lines do not add up to its total")
        if invoice["status"] != "void":
            live_invoices[invoice["order_id"]].append(invoice)
    for order_id, invoices in live_invoices.items():
        if sum(1 for i in invoices if i["status"] == "open") > 1:
            bad(f"order {order_id} has more than one open invoice")
        # A paid invoice plus a supplementary open one is legitimate
        # (charges that arose later), but live invoices together can
        # never bill more than the order actually charges.
        order = by_id["orders"][order_id]
        if sum(i["total_cents"] for i in invoices) > \
                order["total_cents"] + order["storage_fee_cents"]:
            bad(f"order {order_id} live invoices bill more than "
                f"the order total")
    claims_by_order = defaultdict(list)
    for claim in payload["claims"]:
        in_range(claim["claimed_cents"], 1, d.MAX_MONEY_CENTS,
                 "claims.claimed_cents")
        if claim["approved_cents"] > claim["cap_cents"]:
            bad("claim approval exceeds its liability cap")
        if claim["approved_cents"] > claim["claimed_cents"]:
            bad("claim approval exceeds the amount claimed")
        if claim["paid_cents"] > claim["approved_cents"]:
            bad("claim paid exceeds approved compensation")
        if claim["status"] in ("open", "investigating") and (
                claim["approved_cents"] or claim["paid_cents"]):
            bad(f"{claim['status']} claim already has compensation")
        if claim["status"] == "paid" and (
                not claim["approved_cents"]
                or claim["paid_cents"] != claim["approved_cents"]):
            bad("paid claim is not fully paid")
        if by_id["orders"][claim["order_id"]]["customer_id"] != \
                claim["customer_id"]:
            bad("claim customer does not match its order")
        if claim["garment_id"] is not None and by_id["garments"][
                claim["garment_id"]]["order_id"] != claim["order_id"]:
            bad("claim garment is not on its order")
        # The recorded charge and cap must be the ones the service
        # layer computed; an inflated cap in a backup must not
        # multiply the liability limit.
        order = by_id["orders"][claim["order_id"]]
        expected_charge = (
            by_id["garments"][claim["garment_id"]]["line_total_cents"]
            if claim["garment_id"] is not None
            else order["subtotal_cents"])
        if claim["cleaning_charge_cents"] != expected_charge:
            bad("claim cleaning charge does not match its "
                "order/garment")
        in_range(claim["cap_multiple"], 1, 100,
                 "claims.cap_multiple")
        if claim["cap_cents"] != min(
                d.MAX_MONEY_CENTS,
                expected_charge * claim["cap_multiple"]):
            bad("claim liability cap does not match its recorded "
                "multiple of the cleaning charge")
        claims_by_order[claim["order_id"]].append(claim)
    for order_id, claims in claims_by_order.items():
        approved = sum(max(c["approved_cents"], c["paid_cents"])
                       for c in claims
                       if c["status"] in ("approved", "paid"))
        order = by_id["orders"][order_id]
        if approved > min(
                d.MAX_MONEY_CENTS,
                order["subtotal_cents"]
                * max(c["cap_multiple"] for c in claims)):
            bad("aggregate claim compensation exceeds the "
                "liability cap")
    for stop in payload["deliveries"]:
        if by_id["orders"][stop["order_id"]]["customer_id"] != \
                stop["customer_id"]:
            bad("delivery customer does not match its order")
        if stop["status"] == "completed" and not stop["completed_at"]:
            bad("completed delivery has no completed_at")
        if stop["route_id"] is not None:
            route = by_id["routes"][stop["route_id"]]
            if stop["id"] not in route["delivery_ids"]:
                bad("delivery points at a route that does not "
                    "hold it")
    for route in payload["routes"]:
        for delivery_id in route["delivery_ids"]:
            if by_id["deliveries"][delivery_id].get(
                    "route_id") != route["id"]:
                bad("route stop does not point back at the route")
    for record in payload["qc_records"]:
        for gid in record["garment_ids"]:
            if by_id["garments"][gid]["order_id"] != \
                    record["order_id"]:
                bad("QC garment is not on its order")
    for warning in payload["warnings"]:
        if warning["method"] not in ("phone", "email", "sms",
                                     "letter", "in-person"):
            bad(f"unknown warning method: {warning['method']!r}")
    # Repair counters that lag the records so a restore can never
    # reissue a ticket, tag or invoice number (or a record id).
    counters = payload.setdefault("counters", {})
    for name in ("ticket", "tag", "invoice"):
        counters[name] = max(counters.get(name, 0),
                             counter_floor(payload, name))
    for name in COLLECTIONS:
        counters[name] = max(
            counters.get(name, 0),
            max((row["id"] for row in payload[name]), default=0))
    return payload



def restore(service, text, confirm_wipe=False):
    """Validate then atomically replace the live database."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("backup text is empty", "BACKUP")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"backup is not valid JSON: {exc}",
                              "BACKUP") from None
    validate_backup_payload(payload)
    incoming_empty = all(not payload[name] for name in COLLECTIONS)
    if incoming_empty and not service.store.is_empty() \
            and not confirm_wipe:
        raise ValidationError(
            "backup is empty but the live shop has data; pass "
            "confirm_wipe to replace it anyway", "BACKUP")
    service.store.replace_all(payload)
    return {"restored": {name: len(payload[name])
                         for name in COLLECTIONS}}
