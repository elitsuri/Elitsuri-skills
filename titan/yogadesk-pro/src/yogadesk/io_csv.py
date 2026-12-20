"""CSV import/export and JSON backup/restore for YogaDesk Pro.

Exports neutralize spreadsheet formula injection. Imports are
all-or-nothing: every row is validated inside one transaction and
any error rolls the whole import back, with physical row numbers.
Backup restore validates shape, value domains, and foreign keys
before live data is replaced, and refuses empty/truncated backups.
"""
from __future__ import annotations

import csv
import io
import json

from . import domain as d
from .errors import ValidationError
from .store import SCHEMA_VERSION, TABLES

EXPORTS = {
    "members": ("members", None),
    "instructors": ("instructors", None),
    "rooms": ("rooms", None),
    "plans": ("plans", None),
    "products": ("products", None),
    "memberships": ("memberships", None),
    "invoices": ("invoices", None),
    "sessions": ("class_sessions", None),
    "bookings": ("bookings", None),
    "credit_ledger": ("credit_ledger", None),
}

IMPORTABLE = ("members", "instructors", "rooms", "plans", "products")

_MEMBER_FIELDS = ("name", "email", "phone", "birthdate", "level",
                  "status", "health_flag", "health_notes",
                  "waiver_signed", "waiver_expires", "guardian_name",
                  "guardian_email", "guardian_phone", "emergency_name",
                  "emergency_phone", "joined_on", "notes")
_INT_FIELDS = {"capacity", "mats", "reformers", "aerial_rigs", "heated",
               "active", "price_cents", "credits_included",
               "validity_days", "max_freeze_days", "stock_qty",
               "low_stock_qty", "pay_per_class_cents",
               "pay_percent_bps", "health_flag", "waiver_signed"}


def _neutralize(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@",
                                                "\t", "\r"):
        return "'" + value
    return value


def export_csv(service, entity):
    if entity not in EXPORTS:
        raise ValidationError(
            f"Unknown export {entity!r}. Known: "
            f"{', '.join(sorted(EXPORTS))}.")
    table, _ = EXPORTS[entity]
    rows = service.store.table_rows(table)
    columns = service.store.table_columns(table)
    if entity == "instructors":
        columns = columns + ["specialties"]
        specs = {}
        for row in service.store.table_rows("instructor_specialties"):
            specs.setdefault(row["instructor_id"], []).append(
                row["specialty"])
        for row in rows:
            row["specialties"] = ",".join(
                sorted(specs.get(row["id"], [])))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({c: _neutralize(row.get(c, ""))
                         for c in columns})
    return buffer.getvalue()


def _coerce(row):
    out = {}
    for key, value in row.items():
        if key is None:
            raise ValidationError("Row has more cells than the header.")
        key = key.strip()
        value = "" if value is None else value.strip()
        if key in _INT_FIELDS:
            if value == "":
                continue
            try:
                out[key] = int(value)
            except ValueError:
                raise ValidationError(f"{key} must be an integer.")
        elif value != "":
            out[key] = value
    return out


def import_csv(service, entity, text):
    """All-or-nothing import. Returns {'imported': n}."""
    if entity not in IMPORTABLE:
        raise ValidationError(
            f"Cannot import {entity!r}. Importable: "
            f"{', '.join(IMPORTABLE)}.")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("CSV text is empty.")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "name" not in \
            [f.strip() for f in reader.fieldnames if f]:
        raise ValidationError("CSV needs a header row including 'name'.")
    errors = []
    imported = 0
    # One transaction: service mutators join it (re-entrant), so any
    # failure below rolls back every row imported so far.
    try:
        with service.store.write():
            for raw in reader:
                # Physical line number (blank lines and quoted
                # multiline fields above shift it; index+2 would lie).
                row_number = reader.line_num
                try:
                    fields = _coerce(raw)
                    fields.pop("id", None)
                    fields.pop("created_at", None)
                    if entity == "members":
                        fields = {k: v for k, v in fields.items()
                                  if k in _MEMBER_FIELDS}
                        name = fields.pop("name", "")
                        service.add_member(name, **fields)
                    elif entity == "instructors":
                        specialties = fields.pop("specialties", "")
                        name = fields.pop("name", "")
                        fields = {k: v for k, v in fields.items() if k in
                                  ("email", "phone", "active",
                                   "pay_per_class_cents",
                                   "pay_percent_bps", "notes")}
                        service.add_instructor(name, specialties, **fields)
                    elif entity == "rooms":
                        name = fields.pop("name", "")
                        capacity = fields.pop("capacity", None)
                        fields = {k: v for k, v in fields.items() if k in
                                  ("mats", "reformers", "aerial_rigs",
                                   "heated", "active", "notes")}
                        service.add_room(name, capacity, **fields)
                    elif entity == "plans":
                        name = fields.pop("name", "")
                        kind = fields.pop("kind", "")
                        price = fields.pop("price_cents", None)
                        fields = {k: v for k, v in fields.items() if k in
                                  ("credits_included", "validity_days",
                                   "specialty_restriction",
                                   "level_restriction", "max_freeze_days",
                                   "active", "description")}
                        service.add_plan(name, kind, price, **fields)
                    elif entity == "products":
                        fields = {k: v for k, v in fields.items() if k in
                                  ("sku", "name", "category",
                                   "price_cents", "stock_qty",
                                   "low_stock_qty", "active")}
                        service.add_product(**fields)
                    imported += 1
                except Exception as exc:  # collect, then roll back all
                    errors.append({"row": row_number, "error": str(exc)})
            if errors:
                raise _ImportFailed(errors)
    except _ImportFailed:
        pass
    if errors:
        raise ValidationError(
            "Import rejected (nothing was imported): " +
            "; ".join(f"row {e['row']}: {e['error']}" for e in errors))
    return {"entity": entity, "imported": imported}


class _ImportFailed(Exception):
    def __init__(self, errors):
        self.errors = errors


# ------------------------------------------------------------------ backup
def backup_dict(service):
    return {
        "format": "yogadesk-backup",
        "schema_version": SCHEMA_VERSION,
        "tables": {table: service.store.table_rows(table)
                   for table in TABLES},
    }


def backup_json(service):
    return json.dumps(backup_dict(service), indent=2, sort_keys=True)


_ENUM_COLUMNS = {
    ("members", "level"): d.LEVELS,
    ("members", "status"): d.MEMBER_STATUSES,
    ("instructor_specialties", "specialty"): d.SPECIALTIES,
    ("plans", "kind"): d.PLAN_KINDS,
    ("memberships", "status"): d.MEMBERSHIP_STATUSES,
    ("invoices", "kind"): d.INVOICE_KINDS,
    ("invoices", "status"): d.INVOICE_STATUSES,
    ("payments", "kind"): d.PAYMENT_KINDS,
    ("payments", "method"): d.PAYMENT_METHODS,
    ("credit_ledger", "kind"): d.CREDIT_KINDS,
    ("timetable_slots", "class_type"): d.CLASS_TYPES,
    ("timetable_slots", "level"): d.LEVELS,
    ("class_sessions", "class_type"): d.CLASS_TYPES,
    ("class_sessions", "level"): d.LEVELS,
    ("class_sessions", "status"): d.SESSION_STATUSES,
    ("bookings", "status"): d.BOOKING_STATUSES,
    ("bookings", "attendance"): d.ATTENDANCE_STATUSES,
    ("bookings", "settlement"): d.SETTLEMENTS,
    ("waitlist", "status"): d.WAITLIST_STATUSES,
    ("private_sessions", "status"): d.PRIVATE_STATUSES,
    ("workshops", "status"): d.WORKSHOP_STATUSES,
    ("workshops", "class_type"): d.CLASS_TYPES,
    ("workshops", "level"): d.LEVELS,
    ("workshop_tickets", "status"): d.TICKET_STATUSES,
    ("products", "category"): d.PRODUCT_CATEGORIES,
    ("prop_types", "kind"): d.PROP_KINDS,
    ("rentals", "status"): d.RENTAL_STATUSES,
    ("rentals", "prop_kind"): d.PROP_KINDS,
}
# Enum columns that may also be empty ("" = unset).
_OPTIONAL_ENUM_COLUMNS = {
    ("plans", "specialty_restriction"): d.SPECIALTIES,
    ("plans", "level_restriction"): d.LEVELS,
    ("memberships", "plan_kind"): d.PLAN_KINDS,
    ("memberships", "plan_specialty_restriction"): d.SPECIALTIES,
    ("memberships", "plan_level_restriction"): d.LEVELS,
    ("private_sessions", "focus"): d.CLASS_TYPES,
}
# Integer columns that must be >= 0 wherever they appear.
_NONNEGATIVE_COLUMNS = {
    "price_cents", "subtotal_cents", "tax_cents", "total_cents",
    "amount_cents", "capacity", "stock_qty", "low_stock_qty",
    "credits_total", "credits_used", "deposit_cents",
    "deposit_refunded_cents", "quantity", "value_cents",
    "pay_per_class_cents", "pay_percent_bps", "tax_rate_bps",
    "mats", "reformers", "aerial_rigs", "credits_included",
    "max_freeze_days", "freeze_days_used", "total_qty",
    "rental_cents", "unit_price_cents", "participants",
    "plan_price_cents", "plan_credits_included",
    "plan_max_freeze_days", "balance_after",
}
_POSITIVE_COLUMNS = {"capacity", "quantity", "participants",
                     "validity_days", "duration_minutes"}
_BOOL_COLUMNS = {"health_flag", "waiver_signed", "active", "heated",
                 "credit_consumed", "backfill"}
# (low, high) inclusive ranges by column name.
_RANGES = {
    "pay_percent_bps": (0, 10000),
    "tax_rate_bps": (0, 10000),
    "pay_percent_snapshot_bps": (-1, 10000),
    "pay_per_class_snapshot_cents": (-1, d.MAX_INT),
    "weekday": (0, 6),
    "validity_days": (1, 3650),
    "duration_minutes": (1, 12 * 60),
    "max_freeze_days": (0, 365),
    "plan_max_freeze_days": (0, 365),
    "freeze_days_used": (0, 365),
}
_DATE_COLUMNS = {
    ("members", "birthdate"), ("members", "waiver_expires"),
    ("members", "joined_on"), ("instructor_certs", "issued_on"),
    ("instructor_certs", "expires_on"), ("memberships", "starts_on"),
    ("memberships", "expires_on"),
    ("memberships", "freeze_started_on"),
    ("memberships", "freeze_ends_on"), ("invoices", "issued_on"),
    ("invoices", "due_on"), ("payments", "paid_on"),
    ("timetable_slots", "effective_from"),
    ("timetable_slots", "effective_to"),
    ("workshop_tickets", "sold_on"), ("sales", "sold_on"),
    ("rentals", "rented_on"), ("rentals", "due_on"),
    ("rentals", "returned_on"),
}
_REQUIRED_DATE_COLUMNS = {
    ("memberships", "starts_on"), ("memberships", "expires_on"),
    ("invoices", "issued_on"), ("payments", "paid_on"),
    ("workshop_tickets", "sold_on"), ("sales", "sold_on"),
    ("rentals", "rented_on"), ("rentals", "due_on"),
}
_DATETIME_COLUMNS = {
    ("members", "created_at"), ("instructors", "created_at"),
    ("memberships", "created_at"), ("invoices", "created_at"),
    ("payments", "created_at"), ("credit_ledger", "created_at"),
    ("class_sessions", "starts_at"), ("class_sessions", "ends_at"),
    ("class_sessions", "created_at"), ("bookings", "booked_at"),
    ("bookings", "cancelled_at"), ("waitlist", "created_at"),
    ("waitlist", "expires_at"), ("private_sessions", "starts_at"),
    ("private_sessions", "ends_at"),
    ("private_sessions", "created_at"), ("workshops", "starts_at"),
    ("workshops", "ends_at"), ("workshops", "created_at"),
}
_REQUIRED_DATETIME_COLUMNS = {
    ("class_sessions", "starts_at"), ("class_sessions", "ends_at"),
    ("private_sessions", "starts_at"), ("private_sessions", "ends_at"),
    ("workshops", "starts_at"), ("workshops", "ends_at"),
}
_TIME_COLUMNS = {
    ("instructor_availability", "start_time"),
    ("instructor_availability", "end_time"),
    ("timetable_slots", "start_time"),
}
# Manual foreign keys: (table, column) -> referenced table. Includes
# columns SQLite has no FK on (invoices.membership_id,
# credit_ledger.booking_id), which must not dangle either.
_REFERENCES = {
    ("instructor_specialties", "instructor_id"): "instructors",
    ("instructor_certs", "instructor_id"): "instructors",
    ("instructor_availability", "instructor_id"): "instructors",
    ("memberships", "member_id"): "members",
    ("memberships", "plan_id"): "plans",
    ("memberships", "invoice_id"): "invoices",
    ("invoices", "member_id"): "members",
    ("invoices", "membership_id"): "memberships",
    ("payments", "invoice_id"): "invoices",
    ("credit_ledger", "membership_id"): "memberships",
    ("credit_ledger", "member_id"): "members",
    ("credit_ledger", "booking_id"): "bookings",
    ("timetable_slots", "instructor_id"): "instructors",
    ("timetable_slots", "room_id"): "rooms",
    ("class_sessions", "slot_id"): "timetable_slots",
    ("class_sessions", "instructor_id"): "instructors",
    ("class_sessions", "room_id"): "rooms",
    ("bookings", "session_id"): "class_sessions",
    ("bookings", "member_id"): "members",
    ("bookings", "membership_id"): "memberships",
    ("bookings", "fee_invoice_id"): "invoices",
    ("waitlist", "session_id"): "class_sessions",
    ("waitlist", "member_id"): "members",
    ("waitlist", "membership_id"): "memberships",
    ("waitlist", "promoted_booking_id"): "bookings",
    ("private_sessions", "member_id"): "members",
    ("private_sessions", "instructor_id"): "instructors",
    ("private_sessions", "room_id"): "rooms",
    ("private_sessions", "invoice_id"): "invoices",
    ("workshops", "instructor_id"): "instructors",
    ("workshops", "room_id"): "rooms",
    ("workshop_tickets", "workshop_id"): "workshops",
    ("workshop_tickets", "member_id"): "members",
    ("workshop_tickets", "invoice_id"): "invoices",
    ("sales", "member_id"): "members",
    ("sales", "invoice_id"): "invoices",
    ("sale_items", "sale_id"): "sales",
    ("sale_items", "product_id"): "products",
    ("rentals", "member_id"): "members",
    ("rentals", "rental_invoice_id"): "invoices",
    ("rentals", "fee_invoice_id"): "invoices",
}


def _bad(message):
    raise ValidationError(f"Backup rejected: {message}")


def validate_backup(service, data):
    """Strict restore validation.

    Exact column sets and per-column types (bool/str never pass as
    int), every enum/date/datetime/time column, ranges for every
    numeric column, the full prop-type and settings sets, settings
    jointly, manual foreign keys (including columns without a
    SQLite FK), uniqueness, and cross-row invariants (invoice tax
    arithmetic and payment sums vs totals/status, credit-ledger
    running balances vs membership balances, capacity vs bookings/
    tickets, ticket/sale arithmetic). Anything short of this would
    restore a file that crashes or corrupts the studio later.
    """
    if not isinstance(data, dict):
        raise ValidationError("Backup must be a JSON object.")
    if data.get("format") != "yogadesk-backup":
        raise ValidationError("Not a YogaDesk backup file.")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"Backup schema_version {data.get('schema_version')!r} "
            f"does not match {SCHEMA_VERSION}.")
    tables = data.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValidationError("Backup has no tables (empty/truncated?).")
    unknown = set(tables) - set(TABLES)
    missing = set(TABLES) - set(tables)
    if unknown:
        raise ValidationError(f"Backup has unknown tables: {unknown}.")
    if missing:
        raise ValidationError(
            f"Backup is missing tables: {sorted(missing)} "
            "(truncated backup refused).")

    total_rows = 0
    ids = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            _bad(f"table {table} is not a list.")
        schema = {c["name"]: c
                  for c in service.store.table_schema(table)}
        seen_ids = set()
        for row in rows:
            total_rows += 1
            if not isinstance(row, dict):
                _bad(f"table {table} has a bad row.")
            if set(row) != set(schema):
                _bad(f"table {table} row columns "
                     f"{sorted(set(row) ^ set(schema))} do not match "
                     "the schema exactly (missing/extra columns).")
            for column, value in row.items():
                meta = schema[column]
                if value is None:
                    if meta["notnull"] or meta["pk"]:
                        _bad(f"{table}.{column} must not be null.")
                    continue
                if meta["type"] == "INTEGER":
                    if isinstance(value, bool) or \
                            not isinstance(value, int):
                        _bad(f"{table}.{column} must be an integer, "
                             f"got {value!r}.")
                    if abs(value) > d.MAX_INT:
                        _bad(f"{table}.{column} is unreasonably large.")
                elif not isinstance(value, str):
                    _bad(f"{table}.{column} must be text, "
                         f"got {value!r}.")
                choices = _ENUM_COLUMNS.get((table, column))
                if choices and value not in choices:
                    _bad(f"{table}.{column} value {value!r} is not "
                         f"one of {choices}.")
                optional = _OPTIONAL_ENUM_COLUMNS.get((table, column))
                if optional and value != "" and value not in optional:
                    _bad(f"{table}.{column} value {value!r} is not "
                         f"one of {optional} or empty.")
                if column in _NONNEGATIVE_COLUMNS and value < 0:
                    _bad(f"{table}.{column} must not be negative.")
                if column in _POSITIVE_COLUMNS and value <= 0:
                    _bad(f"{table}.{column} must be positive.")
                if column in _BOOL_COLUMNS and value not in (0, 1):
                    _bad(f"{table}.{column} must be 0 or 1.")
                if column in _RANGES:
                    low, high = _RANGES[column]
                    if not low <= value <= high:
                        _bad(f"{table}.{column} must be between "
                             f"{low} and {high}.")
                if (table, column) in _DATE_COLUMNS:
                    if value == "":
                        if (table, column) in _REQUIRED_DATE_COLUMNS:
                            _bad(f"{table}.{column} is required.")
                    else:
                        d.parse_date(value, f"{table}.{column}")
                if (table, column) in _DATETIME_COLUMNS:
                    if value == "":
                        if (table, column) in \
                                _REQUIRED_DATETIME_COLUMNS:
                            _bad(f"{table}.{column} is required.")
                    else:
                        d.parse_datetime(value, f"{table}.{column}")
                if (table, column) in _TIME_COLUMNS:
                    d.parse_time(value, f"{table}.{column}")
            if "id" in schema:
                if row["id"] <= 0:
                    _bad(f"{table}.id must be positive.")
                if row["id"] in seen_ids:
                    _bad(f"{table} has duplicate id {row['id']}.")
                seen_ids.add(row["id"])
        ids[table] = seen_ids
    if total_rows == 0:
        raise ValidationError("Backup is empty; refusing to restore.")

    def rows_of(table):
        return tables[table]

    def by_id(table):
        return {r["id"]: r for r in tables[table]}

    # Settings: exact key set, valid individually and jointly.
    settings = {}
    for row in rows_of("settings"):
        if row["key"] in settings:
            _bad(f"duplicate setting {row['key']!r}.")
        settings[row["key"]] = row["value"]
    if set(settings) != set(d.SETTINGS_KEYS):
        _bad("settings keys do not match the known set exactly.")
    for key, value in settings.items():
        d.validate_setting(key, value)
    if d.parse_time(settings["open_time"]) >= \
            d.parse_time(settings["close_time"]):
        _bad("settings open_time must be before close_time.")

    # Prop types: exactly the seven kinds (rent_prop assumes them).
    prop_kinds = [r["kind"] for r in rows_of("prop_types")]
    if sorted(prop_kinds) != sorted(d.PROP_KINDS):
        _bad("prop_types must contain exactly the seven prop kinds.")

    # Uniqueness that the app enforces case-insensitively / partially.
    for table, column in (("rooms", "name"), ("products", "sku")):
        seen = set()
        for row in rows_of(table):
            key = row[column].strip().lower()
            if not key or key in seen:
                _bad(f"{table}.{column} {row[column]!r} is empty or "
                     "duplicated (case-insensitive).")
            seen.add(key)
    seen = set()
    for row in rows_of("instructor_specialties"):
        key = (row["instructor_id"], row["specialty"])
        if key in seen:
            _bad("duplicate instructor specialty.")
        seen.add(key)
    for instructor in rows_of("instructors"):
        if not any(r["instructor_id"] == instructor["id"]
                   for r in rows_of("instructor_specialties")):
            _bad(f"instructor {instructor['id']} has no specialties.")
    seen = set()
    for row in rows_of("class_sessions"):
        if row["slot_id"] is not None:
            key = (row["slot_id"], row["starts_at"])
            if key in seen:
                _bad("duplicate generated session for a slot.")
            seen.add(key)
    seen = set()
    for row in rows_of("bookings"):
        if row["status"] == "booked":
            key = (row["session_id"], row["member_id"])
            if key in seen:
                _bad("member booked twice into one session.")
            seen.add(key)
    seen = set()
    for row in rows_of("waitlist"):
        if row["status"] == "waiting":
            key = (row["session_id"], row["member_id"])
            if key in seen:
                _bad("member waitlisted twice for one session.")
            seen.add(key)

    # Manual foreign keys (all references, FK or not).
    for (table, column), target in _REFERENCES.items():
        for row in rows_of(table):
            value = row[column]
            if value is not None and value not in ids[target]:
                _bad(f"{table}.{column}={value} references a missing "
                     f"{target} row.")

    members = by_id("members")
    memberships = by_id("memberships")
    invoices = by_id("invoices")
    sessions = by_id("class_sessions")
    workshops = by_id("workshops")

    # Plan shape consistency.
    for plan in rows_of("plans"):
        if plan["kind"] == "unlimited" and plan["credits_included"]:
            _bad("unlimited plan carries credits.")
        if plan["kind"] in ("pack", "intro") and \
                not plan["credits_included"]:
            _bad(f"{plan['kind']} plan has no credits.")
        if plan["kind"] == "drop_in" and plan["credits_included"] != 1:
            _bad("drop_in plan must carry exactly one credit.")

    # Memberships: dates, credits, freeze, snapshot consistency.
    for m in rows_of("memberships"):
        if m["starts_on"] > m["expires_on"]:
            _bad("membership starts after it expires.")
        if m["credits_used"] > m["credits_total"]:
            _bad("membership credits_used exceeds credits_total.")
        if m["status"] == "frozen" and not (
                m["freeze_started_on"] and m["freeze_ends_on"]):
            _bad("frozen membership has no freeze window.")
        if m["freeze_started_on"] and m["freeze_ends_on"] and \
                m["freeze_ends_on"] < m["freeze_started_on"]:
            _bad("freeze window ends before it starts.")
        if m["plan_kind"] and \
                m["freeze_days_used"] > m["plan_max_freeze_days"]:
            _bad("freeze_days_used exceeds the sold freeze allowance.")
        if m["invoice_id"] is not None:
            invoice = invoices[m["invoice_id"]]
            if invoice["member_id"] != m["member_id"]:
                _bad("membership invoice belongs to another member.")

    # Invoices: exact tax arithmetic and date order.
    for invoice in rows_of("invoices"):
        if invoice["subtotal_cents"] + invoice["tax_cents"] != \
                invoice["total_cents"]:
            _bad("invoice subtotal + tax does not equal total.")
        if invoice["tax_cents"] != d.tax_cents(
                invoice["subtotal_cents"], invoice["tax_rate_bps"]):
            _bad("invoice tax does not match its tax rate.")
        if invoice["due_on"] and \
                invoice["due_on"] < invoice["issued_on"]:
            _bad("invoice due_on is before issued_on.")
        if invoice["membership_id"] is not None:
            membership = memberships[invoice["membership_id"]]
            if invoice["member_id"] != membership["member_id"]:
                _bad("invoice membership belongs to another member.")

    # Payments: sums vs invoice total/status, dates vs issue date.
    totals = {}
    for payment in rows_of("payments"):
        if payment["amount_cents"] <= 0:
            _bad("payment amount must be positive.")
        invoice = invoices[payment["invoice_id"]]
        if payment["paid_on"] < invoice["issued_on"]:
            _bad("payment is dated before its invoice was issued.")
        entry = totals.setdefault(payment["invoice_id"],
                                  {"payment": 0, "refund": 0,
                                   "deposit_applied": 0})
        entry[payment["kind"]] += payment["amount_cents"]
    for invoice in rows_of("invoices"):
        entry = totals.get(invoice["id"], {"payment": 0, "refund": 0,
                                           "deposit_applied": 0})
        if entry["refund"] > entry["payment"]:
            _bad("invoice refunds exceed cash paid.")
        settled = entry["payment"] - entry["refund"] + \
            entry["deposit_applied"]
        if settled > invoice["total_cents"]:
            _bad("invoice payments exceed its total "
                 "(negative balance).")
        status = invoice["status"]
        if status == "paid" and settled != invoice["total_cents"]:
            _bad("paid invoice is not settled in full.")
        if status == "open" and not (
                0 <= settled < invoice["total_cents"]):
            _bad("open invoice settlement is inconsistent "
                 "(zero-total invoices are paid).")
        if status == "void" and settled != 0:
            _bad("void invoice has settled payments.")
        if status == "written_off" and \
                settled >= invoice["total_cents"]:
            _bad("written-off invoice is settled in full.")

    # Credit ledger: signs, running balance, final vs membership.
    sign_rules = {"grant": 1, "refund": 1, "consume": -1,
                  "expire": -1, "forfeit": -1}
    running = {}
    for entry in sorted(rows_of("credit_ledger"),
                        key=lambda r: r["id"]):
        if entry["delta"] == 0:
            _bad("credit ledger delta is zero.")
        sign = sign_rules.get(entry["kind"])
        if sign and (entry["delta"] > 0) != (sign > 0):
            _bad(f"credit ledger {entry['kind']} delta has the "
                 "wrong sign.")
        membership = memberships[entry["membership_id"]]
        if entry["member_id"] != membership["member_id"]:
            _bad("credit ledger member does not match membership.")
        balance = running.get(entry["membership_id"], 0) + \
            entry["delta"]
        if balance < 0 or balance != entry["balance_after"]:
            _bad("credit ledger running balance is inconsistent.")
        running[entry["membership_id"]] = balance
    for m in rows_of("memberships"):
        final = running.get(m["id"], 0)
        if m["status"] in ("active", "frozen"):
            expected = m["credits_total"] - m["credits_used"]
        else:
            expected = 0
        if final != expected:
            _bad("credit ledger final balance does not match the "
                 "membership balance.")

    # Sessions/workshops/privates: time order; capacity vs bookings.
    for table in ("class_sessions", "private_sessions", "workshops"):
        for row in rows_of(table):
            if row["ends_at"] <= row["starts_at"]:
                _bad(f"{table} ends before it starts.")
    booked = {}
    for booking in rows_of("bookings"):
        membership_id = booking["membership_id"]
        if membership_id is not None and \
                memberships[membership_id]["member_id"] != \
                booking["member_id"]:
            _bad("booking membership belongs to another member.")
        if booking["status"] == "booked" and \
                booking["attendance"] != "excused":
            booked[booking["session_id"]] = \
                booked.get(booking["session_id"], 0) + 1
    for session_id, count in booked.items():
        if count > sessions[session_id]["capacity"]:
            _bad("bookings exceed session capacity.")
    for entry in rows_of("waitlist"):
        if entry["membership_id"] is not None and \
                memberships[entry["membership_id"]]["member_id"] != \
                entry["member_id"]:
            _bad("waitlist membership belongs to another member.")
        if entry["promoted_booking_id"] is not None:
            promoted = by_id("bookings")[entry["promoted_booking_id"]]
            if promoted["member_id"] != entry["member_id"] or \
                    promoted["session_id"] != entry["session_id"]:
                _bad("waitlist promoted booking does not match the "
                     "waitlist entry.")
    # Linked invoices must belong to the same member as the
    # entitlement they pay for.
    for table in ("bookings", "workshop_tickets", "sales",
                  "private_sessions", "rentals"):
        for row in rows_of(table):
            for column in ("fee_invoice_id", "invoice_id",
                           "rental_invoice_id"):
                invoice_id = row.get(column)
                if invoice_id is not None and \
                        row.get("member_id") is not None and \
                        invoices[invoice_id]["member_id"] not in \
                        (None, row["member_id"]):
                    _bad(f"{table}.{column} belongs to another "
                         "member.")

    # Workshop tickets and retail sales arithmetic.
    sold = {}
    for ticket in rows_of("workshop_tickets"):
        if ticket["total_cents"] != ticket["quantity"] * \
                ticket["unit_price_cents"]:
            _bad("workshop ticket total does not match quantity x "
                 "unit price.")
        if ticket["invoice_id"] is not None and \
                invoices[ticket["invoice_id"]]["subtotal_cents"] != \
                ticket["total_cents"]:
            _bad("workshop ticket invoice does not match ticket total.")
        if ticket["status"] == "sold":
            sold[ticket["workshop_id"]] = \
                sold.get(ticket["workshop_id"], 0) + ticket["quantity"]
    for workshop_id, count in sold.items():
        if count > workshops[workshop_id]["capacity"]:
            _bad("workshop tickets exceed workshop capacity.")
    items_by_sale = {}
    for item in rows_of("sale_items"):
        items_by_sale[item["sale_id"]] = \
            items_by_sale.get(item["sale_id"], 0) + \
            item["quantity"] * item["unit_price_cents"]
    for sale in rows_of("sales"):
        if sale["id"] not in items_by_sale:
            _bad("retail sale has no items.")
        if sale["invoice_id"] is not None:
            invoice = invoices[sale["invoice_id"]]
            if invoice["subtotal_cents"] != items_by_sale[sale["id"]]:
                _bad("retail invoice does not match sale items.")
            if sale["total_cents"] != invoice["total_cents"]:
                _bad("retail sale total does not match its invoice.")

    # Rentals: date order and deposit refund bounds.
    for rental in rows_of("rentals"):
        if rental["due_on"] < rental["rented_on"]:
            _bad("rental due before it was rented.")
        if rental["returned_on"] and \
                rental["returned_on"] < rental["rented_on"]:
            _bad("rental returned before it was rented.")
        if rental["deposit_refunded_cents"] > rental["deposit_cents"]:
            _bad("deposit refund exceeds the deposit held.")
        if rental["status"] == "active" and rental["returned_on"]:
            _bad("active rental has a return date.")
    for cert in rows_of("instructor_certs"):
        if cert["issued_on"] and cert["expires_on"] and \
                cert["expires_on"] < cert["issued_on"]:
            _bad("certification expires before it was issued.")
    for slot in rows_of("timetable_slots"):
        if slot["effective_from"] and slot["effective_to"] and \
                slot["effective_to"] < slot["effective_from"]:
            _bad("timetable slot effective range is inverted.")
    for window in rows_of("instructor_availability"):
        if window["end_time"] <= window["start_time"]:
            _bad("availability window ends before it starts.")
    return tables


def restore_backup(service, data):
    """Validate, then atomically replace all live data."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Backup is not valid JSON: {exc}.")
    tables = validate_backup(service, data)
    service.store.replace_all(tables)
    integrity = service.store.integrity()
    if not integrity["ok"]:
        raise ValidationError(
            f"Restore left the database unhealthy: {integrity}.")
    return {"restored": True,
            "rows": {t: len(tables[t]) for t in TABLES},
            "integrity": integrity}
