"""CSV export/import and JSON backup/restore for SpaDesk Pro.

CSV: one file per table in a directory. Export neutralizes
spreadsheet formula injection (cells starting with =, +, -, @, tab
or carriage return are prefixed with a single quote). Import is
all-or-nothing: every file is validated and inserted inside one
transaction; any error rolls the whole import back. Import inserts
rows as-is (primary keys included), so import into a fresh database
or expect a conflict error on duplicate keys.

JSON backup: a single object with schema version and every table's
rows. Restore validates shape, table/column names, value types,
foreign keys, and domain invariants — enum membership, money and
price ranges, settings keys/ranges, JSON columns, ledger balances
against totals, payments against invoice totals and status,
invoice lines against net, gift-card ledger against balance for
every status, and no overlapping blocking appointments — before
replacing all data atomically. Schema v1 backups are accepted and
upgraded (new columns default); CSV files missing those columns
are likewise accepted.
"""
from __future__ import annotations

import csv
import json
import os
import re

from . import domain as d
from .errors import ValidationError
from .store import SCHEMA_VERSION, TABLES

# Integer columns per table (everything else is text; empty = NULL
# only for nullable integer columns listed in NULLABLE_INT).
INT_COLUMNS = {
    "clients": {"id", "pregnant"},
    "therapists": {"id", "per_treatment_fee_cents",
                   "revenue_share_bps"},
    "therapist_specialties": {"therapist_id"},
    "therapist_certs": {"id", "therapist_id"},
    "rooms": {"id", "capacity", "active"},
    "services": {"id", "duration_minutes", "buffer_minutes",
                 "price_cents", "credit_cost", "is_couples",
                 "is_prenatal", "is_heat", "is_deep_pressure",
                 "active"},
    "addons": {"id", "duration_minutes", "price_cents", "active"},
    "package_plans": {"id", "credits", "price_cents", "valid_days",
                      "freeze_allowance_days", "intro_only",
                      "active"},
    "client_packages": {"id", "client_id", "plan_id",
                        "credits_total", "price_cents",
                        "freeze_allowance_days", "frozen_days_used",
                        "invoice_id"},
    "credit_ledger": {"id", "client_package_id", "client_id",
                      "delta", "appointment_id"},
    "appointments": {"id", "client_id", "partner_client_id",
                     "service_id", "room_id", "therapist_id",
                     "therapist2_id", "service_price_cents",
                     "addons_cents", "credits_used", "invoice_id",
                     "therapist_fee_cents", "therapist_share_bps",
                     "therapist2_fee_cents",
                     "therapist2_share_bps"},
    "appointment_addons": {"appointment_id", "addon_id",
                           "price_cents", "duration_minutes"},
    "waitlist": {"id", "client_id", "partner_client_id",
                 "service_id", "preferred_therapist_id",
                 "use_credit", "promoted_appointment_id"},
    "products": {"id", "price_cents", "stock",
                 "low_stock_threshold", "active"},
    "gift_cards": {"id", "initial_cents", "balance_cents",
                   "purchaser_client_id"},
    "gift_card_ledger": {"id", "gift_card_id", "delta_cents",
                         "invoice_id"},
    "invoices": {"id", "client_id", "ref_id", "net_cents",
                 "tax_cents", "total_cents", "tax_rate_bps"},
    "invoice_lines": {"id", "invoice_id", "qty", "unit_net_cents",
                      "net_cents"},
    "payments": {"id", "invoice_id", "amount_cents", "gift_card_id"},
    "settings": set(),
}
NULLABLE_INT = {
    ("client_packages", "invoice_id"),
    ("credit_ledger", "appointment_id"),
    ("appointments", "partner_client_id"),
    ("appointments", "therapist2_id"),
    ("appointments", "invoice_id"),
    ("waitlist", "partner_client_id"),
    ("waitlist", "preferred_therapist_id"),
    ("appointments", "therapist_fee_cents"),
    ("appointments", "therapist_share_bps"),
    ("appointments", "therapist2_fee_cents"),
    ("appointments", "therapist2_share_bps"),
    ("waitlist", "promoted_appointment_id"),
    ("gift_cards", "purchaser_client_id"),
    ("gift_card_ledger", "invoice_id"),
    ("invoices", "client_id"),
    ("invoices", "ref_id"),
    ("payments", "gift_card_id"),
}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
# Columns added in schema v2: older backups/CSV exports lack them.
OPTIONAL_COLUMNS = {
    ("therapist_certs", "cert_type"): "",
    ("package_plans", "intro_only"): 0,
    ("appointments", "therapist_fee_cents"): None,
    ("appointments", "therapist_share_bps"): None,
    ("appointments", "therapist2_fee_cents"): None,
    ("appointments", "therapist2_share_bps"): None,
    ("waitlist", "partner_client_id"): None,
}
_INT_RE = re.compile(r"^-?\d+$")


def _looks_like_formula(value):
    if value[:1] in _FORMULA_PREFIXES:
        return True
    stripped = value.lstrip(" \t\r\n")
    return stripped[:1] in ("=", "+", "-", "@")


def neutralize_cell(value):
    """Prefix formula-looking text with a single quote. Text that
    already starts with a quote before a formula (``'=2+2``) gets
    a second quote, so import can restore it exactly instead of
    stripping the user's own quote."""
    if not isinstance(value, str) or not value:
        return value
    if _looks_like_formula(value):
        return "'" + value
    if value[0] == "'" and _looks_like_formula(value[1:]):
        return "'" + value
    return value


def deneutralize_cell(value):
    if isinstance(value, str) and len(value) > 1 \
            and value[0] == "'" and _looks_like_formula(value[1:]):
        return value[1:]
    if isinstance(value, str) and len(value) > 2 \
            and value[:2] == "''" \
            and _looks_like_formula(value[2:]):
        return value[1:]
    return value


def export_csv(service, directory):
    os.makedirs(directory, exist_ok=True)
    counts = {}
    with service.store.read() as conn:
        for table in TABLES:
            columns = service.store.table_columns(conn, table)
            rows = conn.execute(
                f"SELECT * FROM {table} ORDER BY "
                f"{'key' if table == 'settings' else 'rowid'}"
            ).fetchall()
            path = os.path.join(directory, f"{table}.csv")
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(columns)
                for row in rows:
                    writer.writerow([
                        "" if row[col] is None
                        else neutralize_cell(row[col])
                        if isinstance(row[col], str) else row[col]
                        for col in columns])
            counts[table] = len(rows)
    return {"directory": directory, "rows": counts}


def _coerce_row(table, columns, raw, source, allow_missing=False,
                from_csv=False):
    if not isinstance(raw, dict):
        raise ValidationError(
            f"{source}: row must be an object, got "
            f"{type(raw).__name__}.")
    keys = set(raw.keys())
    if not all(isinstance(k, str) for k in keys):
        raise ValidationError(f"{source}: column names must be text.")
    extra = keys - set(columns)
    missing = set(columns) - keys
    if extra:
        raise ValidationError(
            f"{source}: unknown columns {sorted(extra)}.")
    if missing:
        fillable = {c for c in missing
                    if (table, c) in OPTIONAL_COLUMNS}
        if not allow_missing or missing != fillable:
            raise ValidationError(
                f"{source}: columns {sorted(keys)} do not match "
                f"expected {sorted(columns)}.")
    row = {}
    for column in columns:
        if column in missing:
            row[column] = OPTIONAL_COLUMNS[(table, column)]
            continue
        value = raw[column]
        if column in INT_COLUMNS.get(table, set()):
            if value is None or value == "":
                if (table, column) in NULLABLE_INT:
                    row[column] = None
                    continue
                raise ValidationError(
                    f"{source}: {column} must be an integer.")
            if isinstance(value, bool) or not isinstance(
                    value, (int, str)):
                raise ValidationError(
                    f"{source}: {column} must be an integer.")
            if isinstance(value, str):
                if not _INT_RE.match(value.strip()):
                    raise ValidationError(
                        f"{source}: {column}={value!r} is not an "
                        "integer.")
                value = int(value.strip())
            if abs(value) > d.MAX_INT:
                raise ValidationError(
                    f"{source}: {column} is too large.")
            row[column] = value
        else:
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise ValidationError(
                    f"{source}: {column} must be text.")
            # Formula de-neutralization is a CSV concern only;
            # JSON backups store text exactly.
            row[column] = deneutralize_cell(value) if from_csv \
                else value
    return row


def _validate_domain_rows(conn):
    """Domain invariants checked after import/restore, inside the
    transaction so a failure rolls everything back. This is the
    same rulebook the service layer enforces on live writes:
    enums, ranges, JSON columns, ledger/payment arithmetic and
    scheduling conflicts. A tampered or corrupted backup must
    fail here, not produce negative prices, million-credit
    packages or a crashing tax setting later."""

    def fail(label):
        raise ValidationError(f"Domain validation failed: {label}.")

    def rows(table):
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM {table}").fetchall()]

    def check(condition, label):
        if not condition:
            fail(label)

    def enum(value, choices, label):
        check(value in choices, f"unknown {label} {value!r}")

    def boolean(value, label):
        check(value in (0, 1), f"{label} must be 0 or 1")

    def nonnegative(value, label):
        check(isinstance(value, int) and value >= 0,
              f"{label} must not be negative")

    def positive_id(value, label):
        check(isinstance(value, int) and value > 0,
              f"{label} must be a positive id")

    def date_ok(value, label, required=False):
        try:
            return d.parse_date(value, label, required=required)
        except ValidationError:
            fail(f"invalid {label} {value!r}")

    def dt_ok(value, label, required=False):
        if not value and not required:
            return None
        try:
            return d.parse_datetime(value, label)
        except ValidationError:
            fail(f"invalid {label} {value!r}")

    def json_list(value, label):
        try:
            parsed = json.loads(value) if value else []
        except (ValueError, TypeError):
            fail(f"{label} is not valid JSON")
        check(isinstance(parsed, list), f"{label} must be a JSON list")
        return parsed

    # ---------------------------------------------------------- settings
    for row in rows("settings"):
        check(row["key"] in d.SETTINGS_KEYS,
              f"unknown setting {row['key']!r}")
        if row["key"] in d.SETTING_RANGES:
            low, high = d.SETTING_RANGES[row["key"]]
            check(_INT_RE.match(row["value"].strip()) is not None
                  and low <= int(row["value"]) <= high,
                  f"setting {row['key']}={row['value']!r} out of "
                  f"range ({low}-{high})")
        else:
            check(len(row["value"]) <= 200,
                  f"setting {row['key']} is too long")

    # ----------------------------------------------------------- clients
    for row in rows("clients"):
        positive_id(row["id"], "client id")
        check(row["name"].strip(), "client name is empty")
        enum(row["status"], d.CLIENT_STATUSES, "client status")
        boolean(row["pregnant"], "client pregnant")
        flags = json_list(row["health_flags"], "client health_flags")
        try:
            d.validate_health_flags(flags)
            d.validate_tokens(json_list(row["allergies"],
                                        "client allergies"),
                              "allergies")
            d.require_email(row["email"])
        except ValidationError as exc:
            fail(str(exc))
        signed = date_ok(row["consent_signed_on"],
                         "consent_signed_on")
        expires = date_ok(row["consent_expires_on"],
                          "consent_expires_on")
        check(not expires or signed,
              "consent expiry without a signed date")
        check(not (signed and expires) or expires >= signed,
              "consent expiry precedes signed date")
        dt_ok(row["created_at"], "client created_at")

    # -------------------------------------------------------- therapists
    for row in rows("therapists"):
        positive_id(row["id"], "therapist id")
        check(row["name"].strip(), "therapist name is empty")
        enum(row["status"], d.THERAPIST_STATUSES, "therapist status")
        nonnegative(row["per_treatment_fee_cents"],
                    "per_treatment_fee_cents")
        check(0 <= row["revenue_share_bps"] <= 10000,
              "revenue_share_bps out of range")
        try:
            availability = json.loads(row["availability"]) \
                if row["availability"] else {}
        except (ValueError, TypeError):
            fail("therapist availability is not valid JSON")
        try:
            d.validate_availability(availability)
            d.require_email(row["email"])
        except ValidationError as exc:
            fail(str(exc))
    for row in rows("therapist_specialties"):
        enum(row["specialty"], d.SPECIALTIES, "specialty")
    for row in rows("therapist_certs"):
        check(row["name"].strip(), "certification name is empty")
        issued = date_ok(row["issued_on"], "cert issued_on")
        expires = date_ok(row["expires_on"], "cert expires_on")
        check(not (issued and expires) or expires >= issued,
              "certification expiry precedes issued date")

    # ------------------------------------------------------------- rooms
    for row in rows("rooms"):
        check(row["name"].strip(), "room name is empty")
        enum(row["room_type"], d.ROOM_TYPES, "room type")
        check(1 <= row["capacity"] <= 100, "room capacity out of range")
        boolean(row["active"], "room active")
        check(row["room_type"] != "couples" or row["capacity"] >= 2,
              "couples room capacity below 2")

    # ---------------------------------------------------------- services
    services = {}
    for row in rows("services"):
        services[row["id"]] = row
        check(row["name"].strip(), "service name is empty")
        check(5 <= row["duration_minutes"] <= 12 * 60,
              "service duration out of range")
        check(0 <= row["buffer_minutes"] <= 240,
              "service buffer out of range")
        nonnegative(row["price_cents"], "service price_cents")
        check(1 <= row["credit_cost"] <= 100,
              "service credit_cost out of range")
        if row["required_specialty"]:
            enum(row["required_specialty"], d.SPECIALTIES,
                 "required_specialty")
        if row["room_type"]:
            enum(row["room_type"], d.ROOM_TYPES, "service room_type")
        try:
            d.validate_health_flags(
                json_list(row["contraindicated_flags"],
                          "contraindicated_flags"),
                "contraindicated_flags")
        except ValidationError as exc:
            fail(str(exc))
        for key in ("is_couples", "is_prenatal", "is_heat",
                    "is_deep_pressure", "active"):
            boolean(row[key], f"service {key}")
        check(not (row["is_prenatal"] and row["is_heat"]),
              "prenatal service marked as heat treatment")
        check(not (row["is_prenatal"] and row["is_deep_pressure"]),
              "prenatal service marked as deep-pressure")
        check(not row["is_couples"]
              or row["room_type"] in ("", "couples"),
              "couples service with non-couples room type")
    for row in rows("addons"):
        check(row["name"].strip(), "add-on name is empty")
        nonnegative(row["price_cents"], "add-on price_cents")
        check(0 <= row["duration_minutes"] <= 240,
              "add-on duration out of range")
        boolean(row["active"], "add-on active")
        try:
            d.validate_tokens(json_list(row["allergen_tags"],
                                        "allergen_tags"),
                              "allergen_tags")
        except ValidationError as exc:
            fail(str(exc))

    # ---------------------------------------------------- plans/packages
    for row in rows("package_plans"):
        check(row["name"].strip(), "package plan name is empty")
        check(1 <= row["credits"] <= 10000,
              "package plan credits out of range")
        nonnegative(row["price_cents"], "package plan price_cents")
        check(1 <= row["valid_days"] <= 3650,
              "package plan valid_days out of range")
        check(0 <= row["freeze_allowance_days"] <= 3650,
              "freeze allowance out of range")
        boolean(row["intro_only"], "plan intro_only")
        boolean(row["active"], "plan active")

    packages = {r["id"]: r for r in rows("client_packages")}
    credit_entries = rows("credit_ledger")
    for row in packages.values():
        enum(row["status"], d.PACKAGE_STATUSES, "package status")
        check(row["credits_total"] >= 1,
              "package credits_total must be positive")
        nonnegative(row["price_cents"], "package price_cents")
        starts = date_ok(row["starts_on"], "package starts_on",
                         required=True)
        expires = date_ok(row["expires_on"], "package expires_on",
                          required=True)
        check(expires >= starts, "package expires before it starts")
        nonnegative(row["freeze_allowance_days"],
                    "package freeze_allowance_days")
        check(0 <= row["frozen_days_used"]
              <= row["freeze_allowance_days"],
              "frozen_days_used exceeds freeze allowance")
        if row["frozen_since"]:
            if "T" in row["frozen_since"] or \
                    " " in row["frozen_since"]:
                dt_ok(row["frozen_since"], "frozen_since")
            else:
                date_ok(row["frozen_since"], "frozen_since")
        entries = [e for e in credit_entries
                   if e["client_package_id"] == row["id"]]
        balance = sum(e["delta"] for e in entries)
        granted = sum(e["delta"] for e in entries
                      if e["kind"] == "grant")
        adjust_allowance = sum(e["delta"] for e in entries
                               if e["kind"] == "adjust"
                               and e["delta"] > 0)
        check(granted == row["credits_total"],
              "package grant ledger does not match credits_total")
        check(0 <= balance
              <= row["credits_total"] + adjust_allowance,
              "package credit balance out of range")
        if row["status"] in ("cancelled", "expired"):
            # Refunded reserved credits reactivate a package, so a
            # cancelled/expired package must hold no balance.
            check(balance == 0,
                  f"{row['status']} package still holds credits")
    for row in credit_entries:
        enum(row["kind"], d.CREDIT_KINDS, "credit ledger kind")
        package = packages.get(row["client_package_id"])
        check(package is not None
              and package["client_id"] == row["client_id"],
              "credit ledger client does not match package client")
        sign_rules = {"grant": row["delta"] > 0,
                      "consume": row["delta"] < 0,
                      "refund": row["delta"] > 0,
                      "expire": row["delta"] < 0,
                      "forfeit": row["delta"] <= 0,
                      "adjust": row["delta"] != 0}
        check(sign_rules[row["kind"]],
              f"credit ledger {row['kind']} delta has wrong sign")

    # ------------------------------------------------------- appointments
    appointments = rows("appointments")
    blocking = []
    for row in appointments:
        enum(row["status"], d.APPOINTMENT_STATUSES,
             "appointment status")
        start = dt_ok(row["starts_at"], "starts_at", required=True)
        end = dt_ok(row["ends_at"], "ends_at", required=True)
        buffer_end = dt_ok(row["buffer_end_at"], "buffer_end_at",
                           required=True)
        check(end > start, "appointment ends before it starts")
        check(buffer_end >= end,
              "appointment buffer ends before treatment")
        nonnegative(row["service_price_cents"],
                    "service_price_cents")
        nonnegative(row["addons_cents"], "addons_cents")
        nonnegative(row["credits_used"], "credits_used")
        check(row["therapist2_id"] != row["therapist_id"]
              or row["therapist2_id"] is None,
              "couples therapists are the same person")
        check(row["partner_client_id"] != row["client_id"]
              or row["partner_client_id"] is None,
              "partner client is the client")
        service = services.get(row["service_id"])
        if service is not None:
            if service["is_couples"]:
                check(row["therapist2_id"] is not None,
                      "couples appointment without second therapist")
            else:
                check(row["therapist2_id"] is None
                      and row["partner_client_id"] is None,
                      "non-couples appointment with partner/second "
                      "therapist")
        for fee_key, share_key in (
                ("therapist_fee_cents", "therapist_share_bps"),
                ("therapist2_fee_cents", "therapist2_share_bps")):
            if row[fee_key] is not None:
                nonnegative(row[fee_key], fee_key)
            if row[share_key] is not None:
                check(0 <= row[share_key] <= 10000,
                      f"{share_key} out of range")
        if row["cancel_reason"]:
            enum(row["cancel_reason"], d.CANCEL_REASONS,
                 "cancel_reason")
        if row["cancel_outcome"]:
            enum(row["cancel_outcome"],
                 ("free", "late", "spa", "excused", "no_show"),
                 "cancel_outcome")
        dt_ok(row["cancelled_at"], "cancelled_at")
        if row["status"] in d.BLOCKING_STATUSES:
            blocking.append((row, start, buffer_end))
    for i, (a, a_start, a_buffer) in enumerate(blocking):
        for b, b_start, b_buffer in blocking[i + 1:]:
            if not (a_start < b_buffer and b_start < a_buffer):
                continue
            check(a["room_id"] != b["room_id"],
                  f"appointments {a['id']} and {b['id']} overlap "
                  "in the same room")
            therapists_a = {a["therapist_id"], a["therapist2_id"]} - {None}
            therapists_b = {b["therapist_id"], b["therapist2_id"]} - {None}
            check(not therapists_a & therapists_b,
                  f"appointments {a['id']} and {b['id']} overlap "
                  "for a therapist")
            clients_a = {a["client_id"], a["partner_client_id"]} - {None}
            clients_b = {b["client_id"], b["partner_client_id"]} - {None}
            check(not clients_a & clients_b,
                  f"appointments {a['id']} and {b['id']} overlap "
                  "for a client")
    for row in rows("appointment_addons"):
        nonnegative(row["price_cents"], "appointment add-on price")
        nonnegative(row["duration_minutes"],
                    "appointment add-on duration")
    for row in rows("waitlist"):
        enum(row["status"], d.WAITLIST_STATUSES, "waitlist status")
        boolean(row["use_credit"], "waitlist use_credit")
        earliest = dt_ok(row["earliest_at"], "earliest_at",
                         required=True)
        latest = dt_ok(row["latest_at"], "latest_at", required=True)
        check(latest >= earliest, "waitlist window is inverted")
        check(row["partner_client_id"] != row["client_id"]
              or row["partner_client_id"] is None,
              "waitlist partner is the client")

    # ------------------------------------------------------------ retail
    for row in rows("products"):
        check(row["sku"].strip() and row["name"].strip(),
              "product sku/name is empty")
        nonnegative(row["price_cents"], "product price_cents")
        nonnegative(row["stock"], "product stock")
        nonnegative(row["low_stock_threshold"],
                    "low_stock_threshold")
        boolean(row["active"], "product active")

    # --------------------------------------------------------- gift cards
    gift_ledger = rows("gift_card_ledger")
    gift_cards = {r["id"]: r for r in rows("gift_cards")}
    for row in gift_cards.values():
        check(row["code"].strip(), "gift card code is empty")
        enum(row["status"], d.GIFT_CARD_STATUSES, "gift card status")
        check(row["initial_cents"] > 0,
              "gift card initial value must be positive")
        check(0 <= row["balance_cents"] <= row["initial_cents"],
              "gift card balance out of range")
        date_ok(row["expires_on"], "gift card expires_on")
        entries = [e for e in gift_ledger
                   if e["gift_card_id"] == row["id"]]
        check(sum(e["delta_cents"] for e in entries)
              == row["balance_cents"],
              "gift card ledger does not match balance")
        check(sum(e["delta_cents"] for e in entries
                  if e["kind"] == "issue") == row["initial_cents"],
              "gift card issue ledger does not match initial value")
        if row["status"] in ("cancelled", "depleted"):
            check(row["balance_cents"] == 0,
                  f"{row['status']} gift card still holds a balance")
    for row in gift_ledger:
        enum(row["kind"], d.GIFT_LEDGER_KINDS, "gift ledger kind")
        sign_rules = {"issue": row["delta_cents"] > 0,
                      "redeem": row["delta_cents"] < 0,
                      "refund": row["delta_cents"] > 0,
                      "expire": row["delta_cents"] < 0,
                      "cancel": row["delta_cents"] < 0}
        check(sign_rules[row["kind"]],
              f"gift ledger {row['kind']} delta has wrong sign")

    # ------------------------------------------------- invoices/payments
    invoices = {r["id"]: r for r in rows("invoices")}
    lines = rows("invoice_lines")
    payments = rows("payments")
    for row in lines:
        check(row["description"].strip(),
              "invoice line description is empty")
        check(row["qty"] >= 1, "invoice line qty must be positive")
        nonnegative(row["unit_net_cents"], "unit_net_cents")
        check(row["net_cents"] == row["qty"] * row["unit_net_cents"],
              "invoice line net does not equal qty x unit price")
    for row in payments:
        enum(row["method"], d.PAYMENT_METHODS, "payment method")
        enum(row["kind"], d.PAYMENT_KINDS, "payment kind")
        check(row["amount_cents"] > 0, "non-positive payment")
        if row["method"] == "gift_card":
            check(row["gift_card_id"] is not None,
                  "gift-card payment without a card")
        elif row["gift_card_id"] is not None:
            # Only cash conversion of a cancelled card's money may
            # carry a card id on a non-gift payment row.
            card = gift_cards.get(row["gift_card_id"])
            check(row["method"] == "cash" and card is not None
                  and card["status"] == "cancelled",
                  "non-gift payment carries a gift card id")
    for row in invoices.values():
        enum(row["kind"], d.INVOICE_KINDS, "invoice kind")
        enum(row["status"], d.INVOICE_STATUSES, "invoice status")
        nonnegative(row["net_cents"], "invoice net_cents")
        nonnegative(row["tax_cents"], "invoice tax_cents")
        check(row["total_cents"]
              == row["net_cents"] + row["tax_cents"],
              "invoice total does not equal net + tax")
        check(0 <= row["tax_rate_bps"] <= 10000,
              "invoice tax_rate_bps out of range")
        check(row["tax_cents"] == d.tax_cents(
            row["net_cents"], row["tax_rate_bps"]),
            "invoice tax does not match its tax rate")
        check(sum(l["net_cents"] for l in lines
                  if l["invoice_id"] == row["id"])
              == row["net_cents"],
              "invoice lines do not sum to invoice net")
        dt_ok(row["issued_at"], "invoice issued_at")
        date_ok(row["due_on"], "invoice due_on")
        inv_payments = [p for p in payments
                        if p["invoice_id"] == row["id"]]
        paid = sum(p["amount_cents"] if p["kind"] == "payment"
                   else -p["amount_cents"] for p in inv_payments)
        check(0 <= paid <= row["total_cents"],
              "invoice payments exceed its total or are negative")
        if row["status"] == "open":
            check(paid == 0 and row["total_cents"] > 0,
                  "open invoice is not actually open")
        elif row["status"] == "partial":
            check(0 < paid < row["total_cents"],
                  "partial invoice payments do not match status")
        elif row["status"] == "paid":
            check(paid == row["total_cents"],
                  "paid invoice payments do not match status")
        elif row["status"] == "void" and paid > 0:
            # Only cancellation settlement leaves retained money on
            # a void invoice, and it always creates a fee invoice
            # for the same appointment.
            check(row["kind"] == "appointment" and any(
                other["kind"] == "fee"
                and other["ref_id"] == row["ref_id"]
                for other in invoices.values()),
                "void invoice still holds payments with no "
                "settlement fee invoice")
        # No source may be refunded more than it paid.
        by_card = {}
        by_method = {}
        for p in inv_payments:
            signed = p["amount_cents"] if p["kind"] == "payment" \
                else -p["amount_cents"]
            if p["gift_card_id"] is not None and (
                    p["method"] == "gift_card"
                    or p["kind"] == "refund"):
                by_card[p["gift_card_id"]] = \
                    by_card.get(p["gift_card_id"], 0) + signed
            else:
                by_method[p["method"]] = \
                    by_method.get(p["method"], 0) + signed
        check(all(v >= 0 for v in by_card.values()),
              "gift card refunded more than it paid on an invoice")
        check(all(v >= 0 for v in by_method.values()),
              "payment method refunded more than it paid")

    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise ValidationError(
            f"Foreign key violations after load: {len(fk)}.")


def import_csv(service, directory):
    """All-or-nothing import of <table>.csv files present in the
    directory. Unknown files are ignored; missing tables are left
    untouched. Settings rows replace existing keys."""
    if not os.path.isdir(directory):
        raise ValidationError(f"Directory {directory!r} not found.")
    counts = {}
    with service.store.transaction() as conn:
        # Tables reference each other in both directions (packages
        # point at invoices, invoices point back via ref_id), so FK
        # checks are deferred to commit and verified explicitly below.
        conn.execute("PRAGMA defer_foreign_keys=ON")
        for table in TABLES:
            path = os.path.join(directory, f"{table}.csv")
            if not os.path.exists(path):
                continue
            columns = service.store.table_columns(conn, table)
            with open(path, newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                if reader.fieldnames is None:
                    raise ValidationError(f"{path}: missing header row.")
                rows = list(reader)
            placeholders = ", ".join("?" for _ in columns)
            verb = "INSERT OR REPLACE" if table == "settings" \
                else "INSERT"
            sql = (f"{verb} INTO {table}({', '.join(columns)}) "
                   f"VALUES ({placeholders})")
            for index, raw in enumerate(rows, start=2):
                if None in raw or None in raw.values():
                    raise ValidationError(
                        f"{path} line {index}: wrong number of fields.")
                row = _coerce_row(table, columns, raw,
                                  f"{path} line {index}",
                                  allow_missing=True, from_csv=True)
                try:
                    conn.execute(sql, [row[c] for c in columns])
                except Exception as exc:
                    raise ValidationError(
                        f"{path} line {index}: {exc}")
            counts[table] = len(rows)
        _validate_domain_rows(conn)
    return {"directory": directory, "rows": counts}


def backup_json(service, now=None):
    now = service._now(now)
    with service.store.read() as conn:
        tables = {}
        for table in TABLES:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            tables[table] = [dict(r) for r in rows]
    return {"app": "spadesk-pro", "schema_version": SCHEMA_VERSION,
            "exported_at": d.fmt_dt(now), "tables": tables}


def restore_json(service, data):
    """Replace all data with a backup, after full validation.
    Atomic: any failure leaves the database untouched."""
    if not isinstance(data, dict):
        raise ValidationError("Backup must be a JSON object.")
    if data.get("app") != "spadesk-pro":
        raise ValidationError("Backup was not produced by SpaDesk Pro.")
    if data.get("schema_version") not in (1, SCHEMA_VERSION):
        raise ValidationError(
            f"Unsupported backup schema version "
            f"{data.get('schema_version')!r}; expected "
            f"{SCHEMA_VERSION} (or 1, upgraded on restore).")
    tables = data.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("Backup has no tables object.")
    unknown = set(tables) - set(TABLES)
    if unknown:
        raise ValidationError(
            f"Backup contains unknown tables: "
            f"{', '.join(sorted(unknown))}.")
    missing = set(TABLES) - set(tables)
    if missing:
        raise ValidationError(
            f"Backup is missing tables: {', '.join(sorted(missing))}.")
    counts = {}
    with service.store.transaction() as conn:
        # Validate/coerce everything before touching existing data.
        prepared = {}
        for table in TABLES:
            rows = tables[table]
            if not isinstance(rows, list):
                raise ValidationError(f"Table {table} must be a list.")
            columns = service.store.table_columns(conn, table)
            prepared[table] = [
                _coerce_row(table, columns, row,
                            f"backup {table} row {i}",
                            allow_missing=True)
                for i, row in enumerate(rows)]
            counts[table] = len(rows)
        conn.execute("PRAGMA defer_foreign_keys=ON")
        for table in reversed(TABLES):
            conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            columns = service.store.table_columns(conn, table)
            placeholders = ", ".join("?" for _ in columns)
            sql = (f"INSERT INTO {table}({', '.join(columns)}) "
                   f"VALUES ({placeholders})")
            for row in prepared[table]:
                try:
                    conn.execute(sql, [row[c] for c in columns])
                except Exception as exc:
                    raise ValidationError(f"backup {table}: {exc}")
        # Settings defaults for any keys the backup lacked.
        for key, value in d.DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) "
                "VALUES (?, ?)", (key, value))
        _validate_domain_rows(conn)
    return {"restored": counts}
