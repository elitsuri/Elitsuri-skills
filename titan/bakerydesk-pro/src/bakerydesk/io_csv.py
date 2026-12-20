"""CSV and JSON snapshot export/import for BakeryDesk Pro.

Import is all-or-nothing. Every row is validated before anything is
written: types, ranges (quantities, percents, money capped at
``MAX_CENTS``), choice fields (statuses, kinds, roles, categories),
date/datetime fields, contact formats, and the cross-field money
rules - net + VAT must equal gross and match the exact 18% split,
line gross must equal qty x unit price less discount, a cake order's
totals must recompute exactly, and a shift's cost must match its
length and rate.

After inserting, inside the same transaction, invariant checks run
over the resulting database and roll everything back on violation:
foreign keys, duplicate customer/staff contacts, peak-instantaneous
station capacity, staff shift overlaps, payment kind/customer fit
and net paid within [0, due] (void documents hold nothing). A full
snapshot additionally reconciles document totals against lines,
allocations against line quantities, finished goods against
production and waste, and ingredient stock against its movement
ledger. Empty strings never satisfy required/choice/date/datetime
columns, control characters are rejected, and dates/datetimes are
normalized to canonical form so representation tricks cannot bypass
overlap checks.

Snapshot import requires exactly the full set of tables and, per
row, the full set of columns; a partial snapshot is rejected instead
of wiping the tables it omits. Single-table CSV import appends rows
with their ids; import parent tables first (see ``store.TABLES``).

CSV formula (DDE) protection: exported text cells that a spreadsheet
could interpret as a formula are prefixed with a single quote, and
import removes exactly one protective quote, so export -> import
round-trips losslessly.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3

from .domain import (
    CAKE_SIZES,
    CAKE_TRANSITIONS,
    CUSTOMER_KINDS,
    FULFILLMENT_KINDS,
    INGREDIENT_UNITS,
    MAX_CENTS,
    MAX_ID,
    MAX_QUANTITY,
    MOVEMENT_KINDS,
    PAYMENT_KINDS,
    PAYMENT_METHODS,
    PRODUCT_CATEGORIES,
    PRODUCTION_TRANSITIONS,
    SHIFT_STATUSES,
    STAFF_ROLES,
    STATION_KINDS,
    WASTE_KINDS,
    WHOLESALE_TIERS,
    cancellation_fee,
    format_datetime,
    labor_cost_cents,
    line_gross_cents,
    normalize_phone,
    order_totals,
    overlaps,
    peak_load as _peak_load,
    parse_date,
    parse_datetime,
    validate_email,
    validate_phone,
    vat_split,
)
from .errors import ValidationError
from .store import TABLES

SNAPSHOT_FORMAT = "bakerydesk-pro-snapshot"
SNAPSHOT_VERSION = 1

_FORMULA_LEADERS = ("=", "+", "-", "@", "|", "%", ";", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")

_CHOICE_COLUMNS = {
    ("ingredients", "unit"): INGREDIENT_UNITS,
    ("stock_movements", "kind"): MOVEMENT_KINDS,
    ("products", "category"): PRODUCT_CATEGORIES,
    ("stations", "kind"): STATION_KINDS,
    ("production_orders", "status"): tuple(PRODUCTION_TRANSITIONS),
    ("waste_records", "kind"): WASTE_KINDS,
    ("customers", "kind"): CUSTOMER_KINDS,
    ("cake_orders", "status"): tuple(CAKE_TRANSITIONS),
    ("cake_orders", "size"): CAKE_SIZES,
    ("cake_orders", "fulfillment"): FULFILLMENT_KINDS,
    ("sales", "status"): ("completed", "void"),
    ("invoices", "status"): ("open", "paid", "void"),
    ("payments", "kind"): PAYMENT_KINDS,
    ("payments", "method"): PAYMENT_METHODS,
    ("staff", "role"): STAFF_ROLES,
    ("shifts", "role"): STAFF_ROLES,
    ("shifts", "status"): SHIFT_STATUSES,
}

# Inclusive integer ranges per column. Money columns additionally get
# the absolute MAX_CENTS cap.
_RANGES = {
    ("ingredients", "active"): (0, 1),
    ("ingredients", "stock_milli"): (0, MAX_QUANTITY * 1000),
    ("ingredients", "low_stock_milli"): (0, MAX_QUANTITY * 1000),
    ("stock_movements", "delta_milli"): (-MAX_QUANTITY * 1000,
                                         MAX_QUANTITY * 1000),
    ("stock_movements", "balance_after_milli"): (0, MAX_QUANTITY * 1000),
    ("products", "yield_qty"): (1, MAX_QUANTITY),
    ("products", "shelf_life_hours"): (1, 24 * 365),
    ("products", "active"): (0, 1),
    ("recipe_lines", "qty_per_batch_milli"): (1, MAX_QUANTITY * 1000),
    ("stations", "capacity_qty"): (0, MAX_QUANTITY),
    ("stations", "active"): (0, 1),
    ("production_orders", "batches"): (1, MAX_QUANTITY),
    ("production_orders", "qty_planned"): (1, MAX_QUANTITY),
    ("production_orders", "produced_qty"): (0, MAX_QUANTITY),
    ("finished_batches", "qty_remaining"): (0, MAX_QUANTITY),
    ("waste_records", "qty"): (1, MAX_QUANTITY),
    ("customers", "discount_percent"): (0, 90),
    ("customers", "active"): (0, 1),
    ("cake_orders", "qty"): (1, MAX_QUANTITY),
    ("cake_orders", "discount_percent"): (0, 90),
    ("cake_orders", "deposit_percent"): (0, 100),
    ("sale_lines", "qty"): (1, MAX_QUANTITY),
    ("sale_lines", "discount_percent"): (0, 90),
    ("sale_allocations", "qty"): (1, MAX_QUANTITY),
    ("invoice_lines", "qty"): (1, MAX_QUANTITY),
    ("invoice_lines", "discount_percent"): (0, 90),
    ("invoice_allocations", "qty"): (1, MAX_QUANTITY),
    ("staff", "active"): (0, 1),
}

_DATE_COLUMNS = {
    ("ingredients", "expiry_date"),
    ("waste_records", "recorded_on"),
    ("sales", "sold_on"),
    ("invoices", "issued_on"), ("invoices", "due_on"),
    ("payments", "paid_on"),
}
_DATETIME_COLUMNS = {
    ("stock_movements", "created_at"),
    ("production_orders", "start_at"), ("production_orders", "end_at"),
    ("production_orders", "created_at"),
    ("production_orders", "completed_at"),
    ("finished_batches", "produced_at"),
    ("finished_batches", "expires_at"),
    ("customers", "created_at"),
    ("cake_orders", "pickup_at"), ("cake_orders", "cancelled_at"),
    ("cake_orders", "created_at"), ("cake_orders", "updated_at"),
    ("sales", "created_at"), ("invoices", "created_at"),
    ("payments", "created_at"),
    ("shifts", "start_at"), ("shifts", "end_at"),
}
_REQUIRED_TEXT = {
    ("settings", "key"),
    ("ingredients", "name"), ("ingredients", "unit"),
    ("products", "name"), ("stations", "name"),
    ("customers", "name"), ("staff", "name"),
}
_EMAIL_COLUMNS = {("customers", "email"), ("staff", "email")}
_PHONE_COLUMNS = {("customers", "phone"), ("staff", "phone")}


def _needs_protection(text: str) -> bool:
    if not text:
        return False
    stripped = text.lstrip(" \t\r\n\x0b\x0c\u00a0\ufeff")
    if not stripped:
        return False
    if stripped[0] in _FORMULA_LEADERS:
        if stripped[0] in "+-" and _PLAIN_NUMBER.match(stripped):
            return False
        return True
    return False


def _protect(text: str) -> str:
    if _needs_protection(text) or (
            text.startswith("'")
            and _needs_protection(text.lstrip("'"))):
        return "'" + text
    return text


def _unprotect(text: str) -> str:
    if text.startswith("'") and (
            _needs_protection(text[1:])
            or (text[1:].startswith("'")
                and _needs_protection(text[1:].lstrip("'")))):
        return text[1:]
    return text


def _columns(store, table):
    if table not in TABLES:
        raise ValidationError(f"Unknown table: {table!r}")
    return store.table_columns(table)


def export_csv(store, table: str) -> str:
    """One table as CSV text (header + rows, formula-protected)."""
    columns = [c["name"] for c in _columns(store, table)]
    order = "key" if table == "settings" else "id"
    with store.lock:
        rows = store.conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}"
        ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        cells = []
        for column in columns:
            value = row[column]
            if value is None:
                cells.append("")
            elif isinstance(value, str):
                cells.append(_protect(value))
            else:
                cells.append(value)
        writer.writerow(cells)
    return buffer.getvalue()


def _coerce_value(table, column, raw, line_no, unprotect=True):
    name = column["name"]
    where = f"{table} line {line_no}, column {name}"
    key = (table, name)
    if raw is None or raw == "":
        if column["pk"] and not unprotect:
            # A snapshot row must carry its real id; an empty id would
            # silently auto-assign a different one.
            raise ValidationError(f"{where}: value is required.")
        if column["notnull"] and not column["pk"]:
            if "INT" in column["type"].upper():
                raise ValidationError(f"{where}: value is required.")
            # NOT NULL text may be empty only for plain optional text.
            # Required text, choice, date and datetime columns must
            # not slip through as "" (they would crash or bypass
            # overlap checks later).
            if key in _REQUIRED_TEXT or key in _CHOICE_COLUMNS \
                    or key in _DATE_COLUMNS or key in _DATETIME_COLUMNS:
                raise ValidationError(f"{where}: value is required.")
            return ""
        return None
    if "INT" in column["type"].upper():
        if isinstance(raw, bool):
            raise ValidationError(f"{where}: must be an integer.")
        if isinstance(raw, str):
            if not re.fullmatch(r"-?\d+", raw.strip()):
                raise ValidationError(
                    f"{where}: must be an integer, got {raw!r}.")
            value = int(raw.strip())
        else:
            value = raw
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationError(f"{where}: must be an integer.")
        if abs(value) > MAX_ID:
            raise ValidationError(f"{where}: integer out of range.")
        if name.endswith("_cents") and abs(value) > MAX_CENTS:
            raise ValidationError(f"{where}: money amount out of range.")
        if name.endswith("_cents") and name != "amount_cents" and value < 0:
            raise ValidationError(f"{where}: money may not be negative.")
        bounds = _RANGES.get((table, name))
        if bounds and not bounds[0] <= value <= bounds[1]:
            raise ValidationError(
                f"{where}: must be between {bounds[0]} and {bounds[1]}, "
                f"got {value}.")
        if column["pk"] and value < 1:
            raise ValidationError(f"{where}: id must be positive.")
        return value
    # Text column.
    if not isinstance(raw, str):
        raise ValidationError(f"{where}: must be text.")
    text = _unprotect(raw) if unprotect else raw
    for char in text:
        if (ord(char) < 32 and char not in "\n\t") or ord(char) == 127:
            raise ValidationError(
                f"{where}: contains control characters.")
    if key in _REQUIRED_TEXT and not text.strip():
        raise ValidationError(f"{where}: value is required.")
    if len(text) > 4000:
        raise ValidationError(f"{where}: text is too long.")
    choices = _CHOICE_COLUMNS.get(key)
    if choices and text not in choices:
        raise ValidationError(
            f"{where}: must be one of {', '.join(choices)}, got {text!r}.")
    if key == ("customers", "tier") and text \
            and text not in WHOLESALE_TIERS:
        raise ValidationError(f"{where}: unknown wholesale tier {text!r}.")
    if key in _DATE_COLUMNS:
        # Strict YYYY-MM-DD only: a datetime in a date column is
        # rejected, never stored verbatim or silently truncated.
        # The stored value is the canonical isoformat.
        stripped = text.strip()
        try:
            parsed = parse_date(stripped)
        except ValidationError:
            raise ValidationError(
                f"{where}: invalid date {text!r}.") from None
        if stripped != parsed.isoformat():
            raise ValidationError(
                f"{where}: date must be YYYY-MM-DD, got {text!r}.")
        return parsed.isoformat()
    if key in _DATETIME_COLUMNS:
        # Normalize every accepted form (space separator, date-only,
        # UTC offset) to canonical local YYYY-MM-DDTHH:MM:SS so
        # string overlap/capacity comparisons cannot be bypassed
        # by a non-canonical representation.
        try:
            return format_datetime(parse_datetime(text.strip()))
        except ValidationError:
            raise ValidationError(
                f"{where}: invalid datetime {text!r}.") from None
    if key in _EMAIL_COLUMNS and text:
        try:
            validate_email(text)
        except ValidationError:
            raise ValidationError(
                f"{where}: invalid email {text!r}.") from None
    if key in _PHONE_COLUMNS and text:
        try:
            validate_phone(text)
        except ValidationError:
            raise ValidationError(
                f"{where}: invalid phone {text!r}.") from None
    return text


def _coerce_row(table, columns, raw: dict, line_no: int, unprotect=True) -> dict:
    values = {}
    for column in columns:
        values[column["name"]] = _coerce_value(
            table, column, raw.get(column["name"]), line_no, unprotect)
    _validate_cross_field(table, values, line_no)
    return values


def _validate_cross_field(table, v, line_no):
    where = f"{table} line {line_no}"
    if table in ("cake_orders", "sales", "invoices"):
        if v["net_cents"] + v["vat_cents"] != v["gross_cents"]:
            raise ValidationError(f"{where}: net + VAT must equal gross.")
        net, vat, _gross = vat_split(v["gross_cents"])
        if (net, vat) != (v["net_cents"], v["vat_cents"]):
            raise ValidationError(
                f"{where}: net/VAT do not match the exact 18% split.")
        if v["subtotal_cents"] - v["discount_cents"] > v["gross_cents"] \
                and table != "cake_orders":
            raise ValidationError(f"{where}: discount exceeds subtotal.")
    if table == "cake_orders":
        totals = order_totals(
            qty=v["qty"], unit_price_cents=v["unit_price_cents"],
            discount_percent=v["discount_percent"],
            extras_cents=v["extras_cents"],
            deposit_percent=v["deposit_percent"])
        for key in ("subtotal_cents", "discount_cents", "net_cents",
                    "vat_cents", "gross_cents", "deposit_required_cents"):
            if v[key] != totals[key]:
                raise ValidationError(
                    f"{where}: {key} {v[key]} does not recompute "
                    f"({totals[key]}).")
        if v["fulfillment"] == "delivery" and not v["delivery_address"]:
            raise ValidationError(
                f"{where}: delivery order without an address.")
        if v["status"] == "cancelled":
            if not v["cancelled_at"]:
                raise ValidationError(
                    f"{where}: cancelled order without cancelled_at.")
            # The fee is recomputed from the cancellation moment and
            # pickup time; an arbitrary fee is fabrication.
            days_before = (parse_datetime(v["pickup_at"]).date()
                           - parse_datetime(v["cancelled_at"]).date()).days
            _percent, fee = cancellation_fee(v["gross_cents"], days_before)
            if v["cancellation_fee_cents"] != fee:
                raise ValidationError(
                    f"{where}: cancellation fee "
                    f"{v['cancellation_fee_cents']} does not recompute "
                    f"({fee}).")
        elif v["cancelled_at"] or v["cancellation_fee_cents"]:
            raise ValidationError(
                f"{where}: non-cancelled order with a cancellation "
                "fee/timestamp.")
    if table in ("sale_lines", "invoice_lines"):
        expected = line_gross_cents(v["qty"], v["unit_price_cents"],
                                    v["discount_percent"])
        if v["line_gross_cents"] != expected:
            raise ValidationError(
                f"{where}: line gross {v['line_gross_cents']} does not "
                f"recompute ({expected}).")
    if table == "production_orders":
        if v["end_at"] <= v["start_at"]:
            raise ValidationError(f"{where}: production ends before start.")
        if v["status"] == "done":
            if v["produced_qty"] is None or not v["completed_at"]:
                raise ValidationError(
                    f"{where}: done production without "
                    "produced_qty/completed_at.")
            if v["produced_qty"] > 2 * v["qty_planned"]:
                raise ValidationError(
                    f"{where}: produced_qty exceeds twice the "
                    "planned quantity.")
        elif v["produced_qty"] is not None or v["completed_at"]:
            raise ValidationError(
                f"{where}: unfinished production with "
                "produced_qty/completed_at.")
    if table == "finished_batches":
        if v["expires_at"] <= v["produced_at"]:
            raise ValidationError(f"{where}: batch expires before produced.")
    if table == "shifts":
        if v["end_at"] <= v["start_at"]:
            raise ValidationError(f"{where}: shift ends before start.")
        if (parse_datetime(v["end_at"])
                - parse_datetime(v["start_at"])).total_seconds() > 24 * 3600:
            raise ValidationError(
                f"{where}: shift may not exceed 24 hours.")
        expected = labor_cost_cents(parse_datetime(v["start_at"]),
                                    parse_datetime(v["end_at"]),
                                    v["hourly_rate_cents"])
        if v["cost_cents"] != expected:
            raise ValidationError(
                f"{where}: shift cost {v['cost_cents']} does not "
                f"recompute ({expected}).")
    if table == "invoices" and v["due_on"] < v["issued_on"]:
        raise ValidationError(f"{where}: due date before issue date.")
    if table == "payments":
        targets = [v["cake_order_id"], v["sale_id"], v["invoice_id"]]
        if sum(1 for t in targets if t is not None) != 1:
            raise ValidationError(
                f"{where}: payment must target exactly one document.")
        if v["amount_cents"] <= 0:
            raise ValidationError(f"{where}: payment amount must be positive.")
    if table == "customers" and v["kind"] == "retail" and v["tier"]:
        raise ValidationError(f"{where}: retail customer with a tier.")
    if table == "stock_movements" and v["delta_milli"] == 0:
        raise ValidationError(f"{where}: stock movement of zero.")
    if table == "settings" and v["key"] in (
            "default_deposit_percent", "target_food_cost_percent"):
        try:
            value = int(v["value"])
        except (TypeError, ValueError):
            raise ValidationError(
                f"{where}: setting {v['key']} must be an integer."
            ) from None
        low = 0 if v["key"] == "default_deposit_percent" else 1
        if not low <= value <= 100 or str(value) != v["value"].strip():
            raise ValidationError(
                f"{where}: setting {v['key']} out of range.")


def _insert_rows(conn, table, columns, rows):
    names = [c["name"] for c in columns]
    marks = ", ".join("?" for _ in names)
    try:
        for row in rows:
            conn.execute(
                f"INSERT INTO {table} ({', '.join(names)}) "
                f"VALUES ({marks})",
                tuple(row[name] for name in names))
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Import into {table} failed: {exc}") from None


def _paid(conn, column, value):
    return conn.execute(
        f"SELECT COALESCE(SUM(CASE WHEN kind = 'refund' "
        f"THEN -amount_cents ELSE amount_cents END), 0) "
        f"FROM payments WHERE {column} = ?", (value,)).fetchone()[0]


def _check_invariants(conn, complete=False, payments_imported=False):
    """Whole-database invariants after an import.

    ``complete`` (snapshot import) additionally reconciles documents
    against their lines/allocations, finished batches against
    production, and stock against its movement ledger - checks that
    cannot run during single-table CSV import, where child tables
    may not have been imported yet. ``payments_imported`` enables the
    payment-dependent status checks during CSV import once the
    payments table itself is being imported.
    """
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise ValidationError(
            "Import contains rows referencing missing records.")
    for table in ("customers", "staff"):
        seen_phones, seen_emails = set(), set()
        for row in conn.execute(
                f"SELECT phone, email FROM {table}").fetchall():
            phone = normalize_phone(row["phone"])
            email = (row["email"] or "").strip().lower()
            if phone and phone in seen_phones:
                raise ValidationError(
                    f"Duplicate phone number in {table}.")
            if email and email in seen_emails:
                raise ValidationError(f"Duplicate email in {table}.")
            seen_phones.add(phone)
            seen_emails.add(email)
    # Station capacity: peak instantaneous load, not window sum.
    stations = {row["id"]: row for row in conn.execute(
        "SELECT id, name, capacity_qty FROM stations").fetchall()}
    orders = conn.execute(
        "SELECT * FROM production_orders WHERE station_id IS NOT NULL "
        "AND status IN ('planned', 'in_production')").fetchall()
    for station_id, station in stations.items():
        if not station["capacity_qty"]:
            continue
        mine = [o for o in orders if o["station_id"] == station_id]
        if _peak_load(mine) > station["capacity_qty"]:
            raise ValidationError(
                f"Station {station['name']} is over capacity in "
                "the imported data.")
    # Staff shift overlaps.
    shifts = conn.execute(
        "SELECT * FROM shifts WHERE status != 'cancelled'").fetchall()
    by_staff: dict[int, list] = {}
    for shift in shifts:
        by_staff.setdefault(shift["staff_id"], []).append(shift)
    for staff_id, mine in by_staff.items():
        mine.sort(key=lambda s: s["start_at"])
        for earlier, later in zip(mine, mine[1:]):
            if overlaps(earlier["start_at"], earlier["end_at"],
                        later["start_at"], later["end_at"]):
                raise ValidationError(
                    f"Staff member {staff_id} has overlapping shifts "
                    "in the imported data.")
    # Payments: kind must fit the document, the customer must be the
    # document's customer, and net paid stays within [0, due].
    cake_by_id = {row["id"]: row for row in conn.execute(
        "SELECT * FROM cake_orders").fetchall()}
    sale_by_id = {row["id"]: row for row in conn.execute(
        "SELECT * FROM sales").fetchall()}
    invoice_by_id = {row["id"]: row for row in conn.execute(
        "SELECT * FROM invoices").fetchall()}
    for payment in conn.execute("SELECT * FROM payments").fetchall():
        if payment["cake_order_id"] is not None:
            doc = cake_by_id[payment["cake_order_id"]]
            allowed = ("deposit", "payment", "refund",
                       "cancellation_fee")
            if payment["kind"] == "cancellation_fee" \
                    and doc["status"] != "cancelled":
                raise ValidationError(
                    "Cancellation-fee payment on a non-cancelled cake "
                    "order in the imported data.")
            # A deposit on a now-cancelled order is legitimate: it
            # was paid before the cancellation.
        elif payment["sale_id"] is not None:
            doc = sale_by_id[payment["sale_id"]]
            allowed = ("payment", "refund")
        else:
            doc = invoice_by_id[payment["invoice_id"]]
            allowed = ("payment", "refund")
        if payment["kind"] not in allowed:
            raise ValidationError(
                f"Payment kind {payment['kind']} does not fit its "
                "document in the imported data.")
        if payment["customer_id"] != doc["customer_id"]:
            raise ValidationError(
                "Payment customer does not match its document in "
                "the imported data.")
    for order in cake_by_id.values():
        paid = _paid(conn, "cake_order_id", order["id"])
        # A cancelled order may legitimately hold more than its fee
        # (refundable deposit), but never more than the gross, and
        # never a negative net (refund without payment).
        if not 0 <= paid <= order["gross_cents"]:
            raise ValidationError(
                f"Cake order {order['id']} has impossible payments "
                "in the imported data.")
        if complete or payments_imported:
            gross_paid = conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
                "WHERE cake_order_id = ? AND kind != 'refund'",
                (order["id"],)).fetchone()[0]
            if order["status"] in ("confirmed", "in_production",
                                   "ready", "delivered") \
                    and gross_paid < order["deposit_required_cents"]:
                raise ValidationError(
                    f"Cake order {order['id']} is confirmed without "
                    "its deposit in the imported data.")
    for sale in sale_by_id.values():
        paid = _paid(conn, "sale_id", sale["id"])
        if sale["status"] == "void" and paid != 0:
            raise ValidationError(
                f"Void sale {sale['id']} still holds payments in "
                "the imported data.")
        if not 0 <= paid <= sale["gross_cents"]:
            raise ValidationError(
                f"Sale {sale['id']} has impossible payments in "
                "the imported data.")
    for invoice in invoice_by_id.values():
        paid = _paid(conn, "invoice_id", invoice["id"])
        if invoice["status"] == "void" and paid != 0:
            raise ValidationError(
                f"Void invoice {invoice['id']} still holds payments "
                "in the imported data.")
        if not 0 <= paid <= invoice["gross_cents"]:
            raise ValidationError(
                f"Invoice {invoice['id']} has impossible payments "
                "in the imported data.")
        if complete or payments_imported:
            if invoice["status"] == "paid" \
                    and paid < invoice["gross_cents"]:
                raise ValidationError(
                    f"Invoice {invoice['id']} is marked paid but is "
                    "not fully paid in the imported data.")
            if invoice["status"] == "open" \
                    and paid >= invoice["gross_cents"]:
                raise ValidationError(
                    f"Invoice {invoice['id']} is fully paid but "
                    "marked open in the imported data.")
    # Finished batches must come from a real, done production order
    # for the same product, at most one batch per order.
    production_by_id = {row["id"]: row for row in conn.execute(
        "SELECT * FROM production_orders").fetchall()}
    batches = conn.execute("SELECT * FROM finished_batches").fetchall()
    seen_production = set()
    for batch in batches:
        if batch["production_id"] is None:
            raise ValidationError(
                "Finished batch without a production order in the "
                "imported data.")
        order = production_by_id[batch["production_id"]]
        if order["status"] != "done" \
                or order["product_id"] != batch["product_id"] \
                or not order["produced_qty"]:
            raise ValidationError(
                "Finished batch does not match a done production "
                "order in the imported data.")
        if batch["production_id"] in seen_production:
            raise ValidationError(
                "Multiple finished batches for one production order "
                "in the imported data.")
        seen_production.add(batch["production_id"])
        if batch["qty_remaining"] > order["produced_qty"]:
            raise ValidationError(
                "Finished batch holds more than was produced in "
                "the imported data.")
    # Waste attributed to a production order: done order, same
    # product, cumulative waste never beyond what it produced.
    waste_by_production: dict[int, int] = {}
    for waste in conn.execute("SELECT * FROM waste_records").fetchall():
        if waste["production_id"] is None:
            continue
        order = production_by_id[waste["production_id"]]
        if order["status"] != "done" \
                or order["product_id"] != waste["product_id"]:
            raise ValidationError(
                "Waste attributed to a non-done or different-product "
                "production order in the imported data.")
        waste_by_production[waste["production_id"]] = (
            waste_by_production.get(waste["production_id"], 0)
            + waste["qty"])
        if waste_by_production[waste["production_id"]] \
                > (order["produced_qty"] or 0):
            raise ValidationError(
                "Waste exceeds produced quantity for a production "
                "order in the imported data.")
    if not complete:
        return
    # --- Complete-snapshot reconciliation ---
    for doc_table, line_table, fk in (
            ("sales", "sale_lines", "sale_id"),
            ("invoices", "invoice_lines", "invoice_id")):
        for doc in conn.execute(f"SELECT * FROM {doc_table}").fetchall():
            lines = conn.execute(
                f"SELECT * FROM {line_table} WHERE {fk} = ?",
                (doc["id"],)).fetchall()
            if not lines:
                raise ValidationError(
                    f"{doc_table[:-1]} {doc['id']} has no lines in "
                    "the imported data.")
            subtotal = sum(line["qty"] * line["unit_price_cents"]
                           for line in lines)
            gross = sum(line["line_gross_cents"] for line in lines)
            if doc["subtotal_cents"] != subtotal \
                    or doc["gross_cents"] != gross \
                    or doc["discount_cents"] != subtotal - gross:
                raise ValidationError(
                    f"{doc_table[:-1]} {doc['id']} totals do not "
                    "reconcile with its lines in the imported data.")
    batch_by_id = {batch["id"]: batch for batch in batches}
    allocated_by_product: dict[int, int] = {}
    for line_table, alloc_table, fk, doc_table, doc_fk in (
            ("sale_lines", "sale_allocations", "sale_line_id",
             "sales", "sale_id"),
            ("invoice_lines", "invoice_allocations", "invoice_line_id",
             "invoices", "invoice_id")):
        docs = sale_by_id if doc_table == "sales" else invoice_by_id
        for line in conn.execute(f"SELECT * FROM {line_table}").fetchall():
            allocations = conn.execute(
                f"SELECT * FROM {alloc_table} WHERE {fk} = ?",
                (line["id"],)).fetchall()
            if sum(a["qty"] for a in allocations) != line["qty"]:
                raise ValidationError(
                    "Line allocations do not add up to the line "
                    "quantity in the imported data.")
            for allocation in allocations:
                batch = batch_by_id[allocation["finished_batch_id"]]
                if batch["product_id"] != line["product_id"]:
                    raise ValidationError(
                        "Allocation batch product does not match its "
                        "line in the imported data.")
                if docs[line[doc_fk]]["status"] != "void":
                    allocated_by_product[line["product_id"]] = (
                        allocated_by_product.get(line["product_id"], 0)
                        + allocation["qty"])
    # Per product: remaining + sold (non-void) + wasted == produced.
    produced_by_product: dict[int, int] = {}
    for order in production_by_id.values():
        if order["status"] == "done":
            produced_by_product[order["product_id"]] = (
                produced_by_product.get(order["product_id"], 0)
                + (order["produced_qty"] or 0))
    remaining_by_product: dict[int, int] = {}
    for batch in batches:
        remaining_by_product[batch["product_id"]] = (
            remaining_by_product.get(batch["product_id"], 0)
            + batch["qty_remaining"])
    wasted_by_product: dict[int, int] = {}
    for waste in conn.execute("SELECT * FROM waste_records").fetchall():
        wasted_by_product[waste["product_id"]] = (
            wasted_by_product.get(waste["product_id"], 0) + waste["qty"])
    for product_id in set(produced_by_product) | set(remaining_by_product) \
            | set(allocated_by_product) | set(wasted_by_product):
        accounted = (remaining_by_product.get(product_id, 0)
                     + allocated_by_product.get(product_id, 0)
                     + wasted_by_product.get(product_id, 0))
        if accounted != produced_by_product.get(product_id, 0):
            raise ValidationError(
                "Finished goods do not reconcile with production "
                "for a product in the imported data.")
    # Ingredient stock must equal its audited movement ledger.
    for ingredient in conn.execute("SELECT * FROM ingredients").fetchall():
        balance = 0
        for movement in conn.execute(
                "SELECT * FROM stock_movements "
                "WHERE ingredient_id = ? ORDER BY id",
                (ingredient["id"],)).fetchall():
            balance += movement["delta_milli"]
            if movement["balance_after_milli"] != balance or balance < 0:
                raise ValidationError(
                    "Stock movement ledger does not reconcile in "
                    "the imported data.")
        if balance != ingredient["stock_milli"]:
            raise ValidationError(
                "Ingredient stock does not match its movement "
                "ledger in the imported data.")


def import_csv(store, table: str, text: str) -> dict:
    """Import CSV into one table, all-or-nothing.

    Rows are appended with their ids; import parent tables first
    (ingredients/products/customers, then production, sales,
    payments - the order in ``store.TABLES``).
    """
    columns = _columns(store, table)
    names = [c["name"] for c in columns]
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    else:
        text = text.lstrip("\ufeff")
    # Tolerate a UTF-8 BOM and semicolon-delimited files (the Excel
    # default in some locales), detected from the header line.
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if ";" in first_line and "," not in first_line else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [cell.strip().lstrip("\ufeff") for cell in next(reader)]
    except StopIteration:
        raise ValidationError("CSV file is empty.") from None
    if len(set(header)) != len(header):
        raise ValidationError("CSV header contains duplicate columns.")
    missing = [n for n in names if n not in header]
    extra = [h for h in header if h not in names]
    if missing or extra:
        raise ValidationError(
            f"CSV columns do not match {table}: missing {missing}, "
            f"unexpected {extra}.")
    rows = []
    for line_no, cells in enumerate(reader, start=2):
        if not cells or all(cell == "" for cell in cells):
            continue
        if len(cells) != len(header):
            raise ValidationError(
                f"Line {line_no}: expected {len(header)} fields, "
                f"got {len(cells)}.")
        rows.append(_coerce_row(
            table, columns, dict(zip(header, cells)), line_no))
    with store.transaction() as conn:
        _insert_rows(conn, table, columns, rows)
        _check_invariants(conn, payments_imported=(table == "payments"))
    return {"table": table, "imported": len(rows)}


def export_snapshot(store) -> str:
    """Whole database as one JSON snapshot string."""
    data = {"format": SNAPSHOT_FORMAT, "version": SNAPSHOT_VERSION,
            "tables": {}}
    with store.lock:
        for table in TABLES:
            columns = [c["name"] for c in store.table_columns(table)]
            rows = store.conn.execute(
                f"SELECT {', '.join(columns)} FROM {table} ORDER BY "
                f"{'key' if table == 'settings' else 'id'}").fetchall()
            data["tables"][table] = [dict(row) for row in rows]
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def import_snapshot(store, text: str) -> dict:
    """Replace the whole database from a snapshot, atomically.

    Requires exactly the full table set and full column set per row;
    validates every row and the whole-database invariants inside the
    swap transaction, rolling back on any violation.
    """
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        raise ValidationError("Snapshot is not valid JSON.") from None
    if not isinstance(data, dict) or data.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError("Not a BakeryDesk Pro snapshot file.")
    if data.get("version") != SNAPSHOT_VERSION:
        raise ValidationError(
            f"Unsupported snapshot version: {data.get('version')!r}.")
    tables = data.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValidationError(
            "Snapshot must contain exactly the full set of tables: "
            + ", ".join(TABLES))
    prepared = {}
    for table in TABLES:
        columns = store.table_columns(table)
        names = {c["name"] for c in columns}
        raw_rows = tables[table]
        if not isinstance(raw_rows, list):
            raise ValidationError(f"Snapshot table {table} is not a list.")
        rows = []
        for index, raw in enumerate(raw_rows, start=1):
            if not isinstance(raw, dict) or set(raw) != names:
                raise ValidationError(
                    f"Snapshot {table} row {index} must contain exactly "
                    f"the columns {sorted(names)}.")
            rows.append(_coerce_row(table, columns, raw, index, unprotect=False))
        prepared[table] = (columns, rows)
    with store.transaction() as conn:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        for table in reversed(TABLES):
            conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            columns, rows = prepared[table]
            _insert_rows(conn, table, columns, rows)
        _check_invariants(conn, complete=True)
    return {"imported_tables": len(TABLES),
            "rows": {t: len(prepared[t][1]) for t in TABLES}}
