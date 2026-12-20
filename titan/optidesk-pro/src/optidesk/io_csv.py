"""CSV and JSON snapshot export/import for OptiDesk Pro.

Import is all-or-nothing: every row is validated (including
cross-field rules such as the exact 18% VAT split on orders and the
AXIS-required-iff-CYL rule on prescriptions) and inserted inside one
``BEGIN IMMEDIATE`` transaction, so a bad file changes nothing and a
concurrent writer cannot interleave. Snapshot import additionally
validates the cross-table invariants the service layer maintains
(paid == sum of payments, extras and stock movement totals,
prescription ownership, appointment conflicts and room rules,
warranty/claim consistency), so a crafted snapshot cannot smuggle in
books the service layer would never produce. CSV import applies the
same checks wherever one table's rows complete an invariant against
the rows already in the database (payments, extras, stock movements,
warranties, claims, appointments).

CSV formula (DDE) protection
----------------------------
Exported text cells that a spreadsheet could interpret as a formula
are prefixed with a single quote. That covers cells starting with
``=``, ``+``, ``-``, ``@``, ``|`` or ``%``, cells starting with a
tab/carriage return, and cells with leading whitespace before any of
those (spreadsheets trim leading whitespace). A leading ``+``/``-``
is exempt only when the whole cell is a plain number (``-5``,
``+3.25``, ``-1e3``); ``-2+3+cmd|...`` is protected.

Import removes the protective quote only when the remainder is a
value export would have protected. Round-tripping through
export -> import is therefore lossless, including for literal values
that already start with a quote: a stored ``'=name`` is exported as
``''=name`` and imported back as ``'=name``, while a stored
``'hello`` or ``'-5`` (not protected forms) is exported and imported
unchanged. Note the inherent ambiguity for third-party files: a
cell ``'=SUM(A1:A2)`` in an imported CSV is read as the protected
formula text ``=SUM(A1:A2)``.

Snapshots
---------
A snapshot must contain exactly the full set of tables, and each row
exactly the full set of columns. A partial or empty snapshot is
rejected rather than wiping the tables it omits. Import validates
everything first, then swaps the contents in one transaction
(validate-before-replace, atomic).
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date, datetime

from .domain import (
    add_months,
    order_totals,
    overlaps,
    validate_email,
    validate_phone,
    validate_refractive_index,
    ADD_MAX_Q,
    ADD_MIN_Q,
    AXIS_MAX,
    AXIS_MIN,
    CYL_MAX_Q,
    CYL_MIN_Q,
    MAX_AGOROT,
    PD_MAX_TENTHS,
    PD_MIN_TENTHS,
    SPH_MAX_Q,
    SPH_MIN_Q,
    format_datetime,
    now_local_iso,
    parse_datetime,
    validate_stored_eye,
    validate_working_hours,
)
from .errors import ValidationError
from .store import TABLES

SNAPSHOT_FORMAT = "optidesk-pro-snapshot"
SNAPSHOT_VERSION = 1

# Integer columns that must never be negative, per table. Money
# columns are additionally bounded by MAX_AGOROT. Payment amounts may
# be negative (refunds), so they are deliberately absent here; an
# order's paid_agorot can never go negative because refunds are
# capped at the amount paid.
_NON_NEGATIVE = {
    "exam_types": ("duration_min", "price_agorot"),
    "frames": ("cost_agorot", "price_agorot", "stock_qty",
               "reorder_level"),
    "lenses": ("cost_agorot", "price_agorot"),
    "orders": ("lens_qty", "frame_price_agorot", "lens_price_agorot",
               "extras_agorot", "discount_agorot", "gross_agorot",
               "net_agorot", "vat_agorot", "paid_agorot"),
    "order_extras": ("qty", "unit_price_agorot"),
    "lab_orders": ("cost_agorot",),
    "warranties": ("frame_months", "lens_months"),
    "appointments": ("duration_min", "price_agorot"),
}
# Inclusive ranges matching the service layer's creation rules.
_RANGES = {
    ("exam_types", "duration_min"): (1, 480),
    ("appointments", "duration_min"): (1, 480),
    ("frames", "stock_qty"): (0, 100000),
    ("frames", "reorder_level"): (0, 100000),
    ("orders", "lens_qty"): (0, 10),
    ("order_extras", "qty"): (1, 1000),
    ("warranties", "frame_months"): (0, 240),
    ("warranties", "lens_months"): (0, 240),
    ("prescriptions", "r_sph_q"): (SPH_MIN_Q, SPH_MAX_Q),
    ("prescriptions", "l_sph_q"): (SPH_MIN_Q, SPH_MAX_Q),
    ("prescriptions", "r_cyl_q"): (CYL_MIN_Q, CYL_MAX_Q),
    ("prescriptions", "l_cyl_q"): (CYL_MIN_Q, CYL_MAX_Q),
    ("prescriptions", "r_add_q"): (ADD_MIN_Q, ADD_MAX_Q),
    ("prescriptions", "l_add_q"): (ADD_MIN_Q, ADD_MAX_Q),
    ("prescriptions", "r_axis"): (AXIS_MIN, AXIS_MAX),
    ("prescriptions", "l_axis"): (AXIS_MIN, AXIS_MAX),
    ("prescriptions", "pd_tenths"): (PD_MIN_TENTHS, PD_MAX_TENTHS),
    ("stock_movements", "delta"): (-100000, 100000),
}
_ENUMS = {
    ("suppliers", "kind"): ("lab", "frames", "lenses", "other"),
    ("lenses", "lens_type"): ("single", "bifocal", "progressive",
                              "reading", "other"),
    ("orders", "status"): ("draft", "sent_to_lab", "in_production",
                           "ready", "delivered", "cancelled"),
    ("lab_orders", "status"): ("pending", "sent", "in_production",
                               "received", "cancelled"),
    ("payments", "kind"): ("deposit", "payment", "refund"),
    ("payments", "method"): ("cash", "card", "transfer", "check",
                             "bit", "other"),
    ("warranty_claims", "component"): ("frame", "lens"),
    ("warranty_claims", "status"): ("open", "approved", "rejected",
                                    "resolved"),
    ("appointments", "status"): ("booked", "completed", "no_show",
                                 "cancelled"),
    ("waitlist", "status"): ("waiting", "offered", "booked", "cancelled"),
    ("stock_movements", "reason"): (
        "initial", "restock", "sale", "reservation", "release",
        "adjustment", "damage", "return"),
}
_DATE_COLUMNS = {
    "issued_on", "expires_on", "promised_on", "due_on", "delivered_on",
    "sent_on", "expected_on", "received_on", "starts_on",
    "frame_expires_on", "lens_expires_on", "opened_on", "resolved_on",
    "preferred_date",
}
_DATETIME_COLUMNS = {"start_at", "end_at", "created_at", "updated_at"}
# Text columns that must be non-blank.
_REQUIRED_TEXT = {
    ("customers", "name"), ("optometrists", "name"), ("rooms", "name"),
    ("exam_types", "name"), ("suppliers", "name"),
    ("frames", "brand"), ("frames", "model"), ("lenses", "name"),
    ("order_extras", "description"), ("warranty_claims", "description"),
}
# Per-column length caps matching the service layer's creation rules,
# so import cannot store a 5,000-character name or note the service
# layer would have refused. Columns absent here are enums, dates or
# datetimes with their own format checks.
_MAX_LENGTHS = {
    ("customers", "name"): 200, ("customers", "address"): 500,
    ("customers", "notes"): 4000,
    ("optometrists", "name"): 200, ("optometrists", "license_no"): 64,
    ("optometrists", "specialties"): 500,
    ("optometrists", "working_hours"): 1000,
    ("rooms", "name"): 200, ("rooms", "equipment"): 500,
    ("exam_types", "name"): 200,
    ("suppliers", "name"): 200, ("suppliers", "contact_name"): 200,
    ("suppliers", "notes"): 4000,
    ("prescriptions", "prescriber"): 200,
    ("prescriptions", "notes"): 4000,
    ("frames", "brand"): 200, ("frames", "model"): 200,
    ("frames", "color"): 100, ("frames", "size"): 100,
    ("frames", "sku"): 100,
    ("lenses", "name"): 200, ("lenses", "coatings"): 500,
    ("orders", "notes"): 4000,
    ("order_extras", "description"): 200,
    ("stock_movements", "note"): 500,
    ("lab_orders", "reference"): 100, ("lab_orders", "notes"): 4000,
    ("payments", "note"): 500,
    ("warranty_claims", "description"): 200,
    ("warranty_claims", "notes"): 4000,
    ("appointments", "notes"): 4000,
    ("waitlist", "notes"): 4000,
}
_PHONE_COLUMNS = {("customers", "phone"), ("suppliers", "phone")}
_EMAIL_COLUMNS = {("customers", "email"), ("suppliers", "email")}
# Single-line text: no control characters at all, not even tab/newline.
_SINGLE_LINE_COLUMNS = {
    "name", "brand", "model", "color", "size", "sku", "description",
    "license_no", "phone", "email", "reference", "method", "kind",
    "status", "lens_type", "refractive_index", "component", "reason",
    "prescriber", "contact_name", "working_hours",
}
_MAX_ID = 10**9
_MAX_INT = 10**12
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMERIC_RE = re.compile(
    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_FORMULA_CHARS = "=+-@|%"


def _check_table(table):
    if table not in TABLES:
        raise ValidationError(
            f"Unknown table {table!r}. Known tables: {', '.join(TABLES)}.")
    return table


# -- spreadsheet formula (DDE) protection ----------------------------

def _needs_protection(value: str, _depth: int = 0) -> bool:
    """True when a spreadsheet might read ``value`` as a formula."""
    if not value:
        return False
    if _depth > 50:
        # Pathological quote/whitespace alternation: protect rather
        # than recurse forever. Export/import stay consistent because
        # import strips exactly one protective quote.
        return True
    if value[0] in "\t\r":
        return True
    # Spreadsheets also trim non-breaking and other Unicode spaces
    # before a formula, so "\u00a0=SUM(...)" is as live as "=SUM(...)".
    stripped = value.lstrip(
        " \t\r\n\f\v\ufeff\u00a0\u2000\u2001\u2002\u2003"
        "\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f"
        "\u205f\u3000")
    if stripped != value:
        # Leading whitespace is trimmed by spreadsheets, so a formula
        # (or an already-protected formula) after it is still live.
        return bool(stripped) and (
            stripped[0] in _FORMULA_CHARS
            or _is_protected_form(stripped, _depth + 1))
    if value[0] in "=@|%":
        return True
    if value[0] in "+-":
        # Exempt only a fully numeric cell: -5 and +3.25 are numbers,
        # -2+3+cmd|' /C calc'!A0 is a formula.
        return _NUMERIC_RE.fullmatch(value) is None
    return False


def _is_protected_form(value: str, _depth: int = 0) -> bool:
    """True when ``value`` is exactly what export would produce for
    ``value[1:]`` (a protective quote before a protected value)."""
    if len(value) < 2 or value[0] != "'":
        return False
    remainder = value[1:]
    return _needs_protection(remainder, _depth + 1) \
        or _is_protected_form(remainder, _depth + 1)


def _protect(value: str) -> str:
    """Neutralize spreadsheet formula injection in exported text.

    Also protects literal values that are themselves in protected
    form (``'=name``), so import can restore them losslessly.
    """
    if _needs_protection(value) or _is_protected_form(value):
        return "'" + value
    return value


def _unprotect(value: str) -> str:
    """Undo :func:`_protect`; leave non-protected literals untouched."""
    if _is_protected_form(value):
        return value[1:]
    return value


# -- value and row validation ----------------------------------------

def _validate_value(table, column, value, row_no):
    """Validate one coerced value; return its normalized form.

    Raises ValidationError with row context. Dates must be exact
    ``YYYY-MM-DD``; datetimes and optometrist working hours are
    normalized to the storage format. Control characters are
    rejected (in names and other single-line fields, any control
    character at all; in long text, everything except tab/newline).
    """
    def fail(message):
        shown = repr(value)
        if len(shown) > 80:
            shown = shown[:77] + "..."
        raise ValidationError(
            f"{table} row {row_no}: {column} {message} (got {shown}).")

    if value is None:
        return None
    if isinstance(value, bool):
        fail("must not be a boolean")
    if isinstance(value, int):
        if column == "id" or column.endswith("_id"):
            if not 1 <= value <= _MAX_ID:
                fail(f"must be an id between 1 and {_MAX_ID}")
        elif abs(value) > _MAX_INT:
            fail("is out of range")
        if column in _NON_NEGATIVE.get(table, ()) and value < 0:
            fail("must not be negative")
        if column.endswith("_agorot") and abs(value) > MAX_AGOROT:
            fail("is out of range")
        if (table, column) == ("customers", "birth_year"):
            if not 1900 <= value <= date.today().year:
                fail(f"must be between 1900 and {date.today().year}")
        bounds = _RANGES.get((table, column))
        if bounds and not bounds[0] <= value <= bounds[1]:
            fail(f"must be between {bounds[0]} and {bounds[1]}")
        if column in ("active", "requires_room", "vat_inclusive") \
                and value not in (0, 1):
            fail("must be 0 or 1")
        return value
    if isinstance(value, str):
        # The service layer strips every text field it stores, so
        # import normalizes the same way instead of storing padded
        # spellings of the same value.
        value = value.strip()
        max_length = _MAX_LENGTHS.get((table, column), 10000)
        if len(value) > max_length:
            fail(f"must be at most {max_length} characters")
        single_line = column in _SINGLE_LINE_COLUMNS \
            or column in _DATE_COLUMNS or column in _DATETIME_COLUMNS
        for char in value:
            code = ord(char)
            if code == 127 or 128 <= code <= 159 or (
                    code < 32 and (single_line or char not in "\t\n\r")):
                fail("must not contain control characters")
        if (table, column) in _REQUIRED_TEXT and not value.strip():
            fail("must not be empty")
        allowed = _ENUMS.get((table, column))
        if allowed and value not in allowed:
            fail(f"must be one of {allowed}")
        if column in _DATE_COLUMNS:
            if not _DATE_RE.match(value):
                fail("must be a YYYY-MM-DD date")
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                fail("must be a YYYY-MM-DD date")
        if column in _DATETIME_COLUMNS:
            try:
                return format_datetime(parse_datetime(value))
            except ValidationError:
                fail("must be an ISO datetime")
        if (table, column) == ("optometrists", "working_hours"):
            try:
                hours = validate_working_hours(value)
            except ValidationError as exc:
                fail(f"is invalid: {exc}")
            return json.dumps(hours, sort_keys=True)
        if (table, column) == ("lenses", "refractive_index"):
            try:
                return validate_refractive_index(value)
            except ValidationError as exc:
                message = str(exc)
                if message.startswith(column + " "):
                    message = message[len(column) + 1:]
                fail(message)
        if (table, column) in _PHONE_COLUMNS:
            try:
                return validate_phone(value)
            except ValidationError as exc:
                message = str(exc)
                if message.startswith(column + " "):
                    message = message[len(column) + 1:]
                fail(message)
        if (table, column) in _EMAIL_COLUMNS:
            try:
                return validate_email(value)
            except ValidationError as exc:
                message = str(exc)
                if message.startswith(column + " "):
                    message = message[len(column) + 1:]
                fail(message)
        return value
    fail("has an unsupported type")


def _validate_row(table, row, row_no):
    """Cross-field validation of one complete (effective) row dict."""
    def fail(message):
        raise ValidationError(f"{table} row {row_no}: {message}.")

    if table == "orders":
        if not 0 <= row["paid_agorot"] <= row["gross_agorot"]:
            fail("paid_agorot must be between 0 and gross_agorot")
        line_total = (row["frame_price_agorot"]
                      + row["lens_price_agorot"] * row["lens_qty"]
                      + row["extras_agorot"])
        # Recompute the exact 18% VAT split: net + vat == gross alone
        # is not enough, or a crafted row could zero the VAT
        # (net == gross, vat == 0) and understate the tax due.
        try:
            gross, net, vat = order_totals(
                line_total, row["discount_agorot"],
                bool(row["vat_inclusive"]))
        except ValidationError as exc:
            fail(str(exc))
        if (row["gross_agorot"], row["net_agorot"], row["vat_agorot"]) \
                != (gross, net, vat):
            fail("gross_agorot/net_agorot/vat_agorot must be the exact "
                 f"18% VAT split of the line total minus discount "
                 f"(expected gross {gross}, net {net}, vat {vat})")
        if row["status"] == "delivered" and not row["delivered_on"]:
            fail("a delivered order must have delivered_on")
        if row["status"] != "delivered" and row["delivered_on"]:
            fail("only a delivered order may have delivered_on")
        if row["delivered_on"] and row["delivered_on"] > add_months(
                date.today(), 12).isoformat():
            fail("delivered_on must not be more than one year in the "
                 "future")
        if row["status"] == "cancelled" and row["paid_agorot"] != 0:
            fail("a cancelled order must have paid_agorot 0")
        if row["lens_id"] is None and row["lens_qty"] not in (0, 2):
            fail("lens_qty must be 0 or 2 when no lens is selected")
        if row["lens_id"] is not None and row["lens_qty"] < 1:
            fail("lens_qty must be at least 1 with a lens")
    elif table == "prescriptions":
        for side in ("r", "l"):
            try:
                validate_stored_eye(
                    row[f"{side}_sph_q"], row[f"{side}_cyl_q"],
                    row[f"{side}_axis"], row[f"{side}_add_q"], side)
            except ValidationError as exc:
                fail(str(exc))
        if row["pd_tenths"] is not None and row["pd_tenths"] % 5 != 0:
            fail("pd_tenths must be a multiple of 5 (0.5 mm steps)")
        if row["expires_on"] < row["issued_on"]:
            fail("expires_on must not be before issued_on")
    elif table == "appointments":
        start = parse_datetime(row["start_at"])
        end = parse_datetime(row["end_at"])
        if end <= start:
            fail("end_at must be after start_at")
        minutes = (end - start).total_seconds() / 60
        if minutes != row["duration_min"]:
            fail("duration_min must equal end_at - start_at in minutes")
        if row["status"] in ("completed", "no_show") \
                and start > datetime.now():
            fail(f"a {row['status']} appointment must not start in "
                 "the future")
    elif table == "payments":
        if row["amount_agorot"] == 0:
            fail("amount_agorot must not be 0")
        if row["kind"] == "refund" and row["amount_agorot"] > 0:
            fail("a refund payment must be negative")
        if row["kind"] != "refund" and row["amount_agorot"] < 0:
            fail("a deposit/payment must be positive")
    elif table == "stock_movements":
        if row["delta"] == 0:
            fail("delta must not be 0")
    elif table == "lab_orders":
        if row["sent_on"] and row["received_on"] \
                and row["received_on"] < row["sent_on"]:
            fail("received_on must not be before sent_on")
        if row["status"] in ("sent", "in_production", "received") \
                and not row["sent_on"]:
            fail(f"a {row['status']} lab order must have sent_on")
        if row["status"] == "received" and not row["received_on"]:
            fail("a received lab order must have received_on")
        if row["status"] != "received" and row["received_on"]:
            fail("only a received lab order may have received_on")
    elif table == "warranties":
        if row["frame_expires_on"] < row["starts_on"] \
                or row["lens_expires_on"] < row["starts_on"]:
            fail("warranty expiry must not be before starts_on")
    elif table == "warranty_claims":
        if row["resolved_on"] and row["resolved_on"] < row["opened_on"]:
            fail("resolved_on must not be before opened_on")
        if row["status"] in ("resolved", "rejected") \
                and not row["resolved_on"]:
            fail(f"a {row['status']} claim must have resolved_on")
        if row["status"] in ("open", "approved") and row["resolved_on"]:
            fail(f"an {row['status']} claim must not have resolved_on")
    elif table == "optometrists":
        try:
            validate_working_hours(row["working_hours"])
        except ValidationError as exc:
            fail(f"working_hours is invalid: {exc}")


def _default_value(column_meta):
    """Python value of a column's SQL default (for empty CSV cells
    and for columns omitted from a CSV header)."""
    default = column_meta["dflt_value"]
    if default is None:
        return None
    if column_meta["type"].upper().startswith("INT"):
        try:
            return int(str(default).strip("()"))
        except ValueError:
            return 0
    text = str(default)
    if "datetime(" in text:
        return now_local_iso()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text.strip("()")


def _coerce(table, column_meta, raw, row_no):
    """Coerce a CSV string cell to the column's type (or None)."""
    column = column_meta["name"]
    if raw == "":
        if column_meta["pk"]:
            return None  # auto-assigned id
        if column_meta["notnull"]:
            if column_meta["dflt_value"] is None:
                raise ValidationError(
                    f"{table} row {row_no}: {column} is required.")
            return _validate_value(
                table, column, _default_value(column_meta), row_no)
        return None
    if column_meta["type"].upper().startswith("INT"):
        try:
            # int() accepts underscores ("1_000") and surrounding
            # whitespace; require a plain integer spelling.
            text = raw.strip()
            if not re.fullmatch(r"[+-]?\d+", text):
                raise ValueError
            value = int(text)
        except ValueError:
            raise ValidationError(
                f"{table} row {row_no}: {column} must be an integer "
                f"(got {raw!r}).") from None
    else:
        value = _unprotect(raw)
    return _validate_value(table, column, value, row_no)


def _check_duplicate_ids(table, ids):
    seen = set()
    for value in ids:
        if value is None:
            continue
        if value in seen:
            raise ValidationError(
                f"{table}: duplicate id {value} in import.")
        seen.add(value)


def _check_duplicate_warranty_orders(order_ids):
    seen = set()
    for order_id in order_ids:
        if order_id in seen:
            raise ValidationError(
                f"warranties: more than one warranty for order "
                f"{order_id}; only one warranty per order is allowed.")
        seen.add(order_id)

# -- cross-table invariants -------------------------------------------
#
# The service layer maintains these invariants on every write; import
# must re-check them or a crafted file could create state no service
# operation can produce (paid money with no payment rows, VAT-free
# orders, double-booked appointments, stock that disagrees with its
# movement history, warranties on undelivered orders, ...).

# (table, column, referenced table); the column may be NULL.
_FOREIGN_KEYS = (
    ("prescriptions", "customer_id", "customers"),
    ("frames", "supplier_id", "suppliers"),
    ("lenses", "supplier_id", "suppliers"),
    ("orders", "customer_id", "customers"),
    ("orders", "prescription_id", "prescriptions"),
    ("orders", "frame_id", "frames"),
    ("orders", "lens_id", "lenses"),
    ("order_extras", "order_id", "orders"),
    ("stock_movements", "frame_id", "frames"),
    ("stock_movements", "order_id", "orders"),
    ("lab_orders", "order_id", "orders"),
    ("lab_orders", "supplier_id", "suppliers"),
    ("payments", "order_id", "orders"),
    ("warranties", "order_id", "orders"),
    ("warranty_claims", "warranty_id", "warranties"),
    ("appointments", "customer_id", "customers"),
    ("appointments", "optometrist_id", "optometrists"),
    ("appointments", "exam_type_id", "exam_types"),
    ("appointments", "room_id", "rooms"),
    ("waitlist", "customer_id", "customers"),
    ("waitlist", "exam_type_id", "exam_types"),
    ("waitlist", "optometrist_id", "optometrists"),
)
# Appointment statuses that occupy the optometrist/room/customer slot
# (mirrors services.OCCUPYING_STATUSES without a circular import).
_OCCUPYING_STATUSES = ("booked", "completed")


def _check_warranty_against_order(warranty, order, prefix):
    """A warranty exists only on a delivered order, starts on the
    delivery date, and expires exactly ``months`` calendar months
    later per component (as set_order_status creates it)."""
    if order["status"] != "delivered":
        raise ValidationError(
            f"{prefix}: order {order['id']} is {order['status']}; "
            "only a delivered order may have a warranty.")
    if warranty["starts_on"] != order["delivered_on"]:
        raise ValidationError(
            f"{prefix}: starts_on {warranty['starts_on']} must equal "
            f"the order's delivered_on {order['delivered_on']}.")
    starts = date.fromisoformat(warranty["starts_on"])
    for component in ("frame", "lens"):
        try:
            expected = add_months(
                starts, warranty[f"{component}_months"]).isoformat()
        except ValidationError:
            raise ValidationError(
                f"{prefix}: {component}_months "
                f"{warranty[f'{component}_months']} puts the expiry "
                "out of range.") from None
        if warranty[f"{component}_expires_on"] != expected:
            raise ValidationError(
                f"{prefix}: {component}_expires_on "
                f"{warranty[f'{component}_expires_on']} is inconsistent "
                f"with starts_on + {warranty[f'{component}_months']} "
                f"months (expected {expected}).")


def _check_claim_against_warranty(claim, warranty, prefix):
    expires = warranty[f"{claim['component']}_expires_on"]
    if claim["opened_on"] < warranty["starts_on"]:
        raise ValidationError(
            f"{prefix}: opened_on {claim['opened_on']} is before the "
            f"warranty start {warranty['starts_on']}.")
    if claim["opened_on"] > expires:
        raise ValidationError(
            f"{prefix}: opened_on {claim['opened_on']} is after the "
            f"{claim['component']} warranty expiry {expires}.")


def _check_appointment_rules(appointment, optometrist, exam_type,
                             prefix):
    """Room requirement, as booking enforces.

    Working hours are deliberately not re-enforced on import: booking
    supports an explicit --ignore-working-hours override, and a
    snapshot must always be able to restore the shop's own database.
    Overlaps are still rejected by _check_appointment_overlaps."""
    if exam_type["requires_room"] and appointment["room_id"] is None:
        raise ValidationError(
            f"{prefix}: exam type {exam_type['id']} requires a room, "
            "but room_id is empty.")


def _check_appointment_overlaps(appointments):
    """No two occupying appointments may share optometrist, room or
    customer at overlapping times. Grouped sweep per resource, so a
    large snapshot stays near-linear instead of pairwise."""
    occupying = [row for row in appointments
                 if row["status"] in _OCCUPYING_STATUSES]
    for column, label in (("optometrist_id", "optometrist"),
                          ("room_id", "room"),
                          ("customer_id", "customer")):
        groups = {}
        for row in occupying:
            if row[column] is not None:
                groups.setdefault(row[column], []).append(row)
        for resource_id, rows in groups.items():
            rows.sort(key=lambda row: (row["start_at"], row["id"] or 0))
            active = []
            for row in rows:
                active = [other for other in active
                          if other["end_at"] > row["start_at"]]
                for other in active:
                    if overlaps(other["start_at"], other["end_at"],
                                row["start_at"], row["end_at"]):
                        raise ValidationError(
                            f"appointments {other['id']} and {row['id']} "
                            f"overlap for {label} {resource_id}; the "
                            f"{label} cannot be double-booked.")
                active.append(row)


def _validate_snapshot_cross(rows_by_table):
    """Validate every cross-table invariant of a full snapshot.

    ``rows_by_table`` maps each table to its validated row dicts.
    Raises ValidationError on the first inconsistency; the caller has
    not touched the database yet, so rejection is atomic.
    """
    by_id = {table: {row["id"]: row for row in rows}
             for table, rows in rows_by_table.items()}
    for table, column, ref_table in _FOREIGN_KEYS:
        for row in rows_by_table[table]:
            value = row[column]
            if value is not None and value not in by_id[ref_table]:
                raise ValidationError(
                    f"{table} id {row['id']}: {column} {value} does "
                    f"not exist in {ref_table}.")

    extras_by_order = {}
    for extra in rows_by_table["order_extras"]:
        extras_by_order[extra["order_id"]] = (
            extras_by_order.get(extra["order_id"], 0)
            + extra["qty"] * extra["unit_price_agorot"])
    payments_by_order = {}
    for payment in sorted(rows_by_table["payments"],
                          key=lambda row: row["id"]):
        payments_by_order.setdefault(
            payment["order_id"], []).append(payment)
    for order in rows_by_table["orders"]:
        prefix = f"orders id {order['id']}"
        if order["prescription_id"] is not None:
            prescription = by_id["prescriptions"][
                order["prescription_id"]]
            if prescription["customer_id"] != order["customer_id"]:
                raise ValidationError(
                    f"{prefix}: prescription "
                    f"{order['prescription_id']} belongs to customer "
                    f"{prescription['customer_id']}, not customer "
                    f"{order['customer_id']}.")
        extras_total = extras_by_order.get(order["id"], 0)
        if extras_total != order["extras_agorot"]:
            raise ValidationError(
                f"{prefix}: extras_agorot {order['extras_agorot']} "
                f"does not equal the sum of its order_extras rows "
                f"({extras_total}).")
        # paid must be exactly the money the payment rows record, and
        # the running balance must never have left 0..gross (a refund
        # larger than what had been paid at that point, or an
        # overpayment later "fixed" by a refund, is still forged).
        running = 0
        for payment in payments_by_order.get(order["id"], []):
            running += payment["amount_agorot"]
            if not 0 <= running <= order["gross_agorot"]:
                raise ValidationError(
                    f"{prefix}: payment id {payment['id']} takes the "
                    f"running paid total to {running}, outside "
                    f"0..gross_agorot ({order['gross_agorot']}).")
        if running != order["paid_agorot"]:
            raise ValidationError(
                f"{prefix}: paid_agorot {order['paid_agorot']} does "
                f"not equal the sum of its payment rows ({running}).")

    movements_by_frame = {}
    for movement in sorted(rows_by_table["stock_movements"],
                           key=lambda row: row["id"]):
        movements_by_frame.setdefault(
            movement["frame_id"], []).append(movement)
    for frame in rows_by_table["frames"]:
        running = 0
        for movement in movements_by_frame.get(frame["id"], []):
            running += movement["delta"]
            if running < 0:
                raise ValidationError(
                    f"frames id {frame['id']}: stock movement id "
                    f"{movement['id']} takes the stock below zero.")
        if running != frame["stock_qty"]:
            raise ValidationError(
                f"frames id {frame['id']}: stock_qty "
                f"{frame['stock_qty']} does not equal the sum of its "
                f"stock_movements ({running}).")

    for warranty in rows_by_table["warranties"]:
        _check_warranty_against_order(
            warranty, by_id["orders"][warranty["order_id"]],
            f"warranties id {warranty['id']}")
    for claim in rows_by_table["warranty_claims"]:
        _check_claim_against_warranty(
            claim, by_id["warranties"][claim["warranty_id"]],
            f"warranty_claims id {claim['id']}")

    for appointment in rows_by_table["appointments"]:
        _check_appointment_rules(
            appointment,
            by_id["optometrists"][appointment["optometrist_id"]],
            by_id["exam_types"][appointment["exam_type_id"]],
            f"appointments id {appointment['id']}")
    _check_appointment_overlaps(rows_by_table["appointments"])


def _validate_csv_cross(conn, table, rows):
    """Cross-table checks for one-table CSV import.

    Runs inside the import transaction against the rows already in
    the database plus the rows being imported. Only the invariants
    this table's rows can complete are enforced here: importing
    ``payments`` must bring each affected order's payment sum exactly
    to its ``paid_agorot``, ``order_extras`` to ``extras_agorot``,
    ``stock_movements`` to ``stock_qty``, and so on. Parent tables
    (``orders``, ``frames``) are checked for what can be known at
    that point (exact VAT split in the row itself, prescription
    ownership); their child tables are then held to the totals when
    they are imported, which is the order a full CSV migration uses.
    """
    if not rows:
        return
    if table == "orders":
        for row in rows:
            if row["prescription_id"] is not None:
                found = conn.execute(
                    "SELECT customer_id FROM prescriptions WHERE id = ?",
                    (row["prescription_id"],)).fetchone()
                if found is None:
                    raise ValidationError(
                        f"orders id {row['id']}: prescription_id "
                        f"{row['prescription_id']} does not exist.")
                if found[0] != row["customer_id"]:
                    raise ValidationError(
                        f"orders id {row['id']}: prescription "
                        f"{row['prescription_id']} belongs to customer "
                        f"{found[0]}, not customer {row['customer_id']}.")
            recorded = conn.execute(
                "SELECT COALESCE(SUM(amount_agorot), 0) FROM payments"
                " WHERE order_id = ?", (row["id"],)).fetchone()[0]
            has_payments = conn.execute(
                "SELECT 1 FROM payments WHERE order_id = ? LIMIT 1",
                (row["id"],)).fetchone()
            if has_payments and recorded != row["paid_agorot"]:
                raise ValidationError(
                    f"orders id {row['id']}: paid_agorot "
                    f"{row['paid_agorot']} does not equal the sum of "
                    f"its existing payment rows ({recorded}).")
    elif table == "order_extras":
        by_order = {}
        for row in rows:
            by_order[row["order_id"]] = (
                by_order.get(row["order_id"], 0)
                + row["qty"] * row["unit_price_agorot"])
        for order_id, added in by_order.items():
            order = conn.execute(
                "SELECT extras_agorot FROM orders WHERE id = ?",
                (order_id,)).fetchone()
            if order is None:
                raise ValidationError(
                    f"order_extras: order_id {order_id} does not exist.")
            existing = conn.execute(
                "SELECT COALESCE(SUM(qty * unit_price_agorot), 0)"
                " FROM order_extras WHERE order_id = ?",
                (order_id,)).fetchone()[0]
            if existing + added != order[0]:
                raise ValidationError(
                    f"order_extras for order {order_id} sum to "
                    f"{existing + added}, but the order's "
                    f"extras_agorot is {order[0]}.")
    elif table == "payments":
        by_order = {}
        for row in rows:
            by_order.setdefault(row["order_id"], []).append(row)
        for order_id, new_payments in by_order.items():
            order = conn.execute(
                "SELECT gross_agorot, paid_agorot FROM orders"
                " WHERE id = ?", (order_id,)).fetchone()
            if order is None:
                raise ValidationError(
                    f"payments: order_id {order_id} does not exist.")
            running = conn.execute(
                "SELECT COALESCE(SUM(amount_agorot), 0) FROM payments"
                " WHERE order_id = ?", (order_id,)).fetchone()[0]
            for payment in new_payments:
                running += payment["amount_agorot"]
                if not 0 <= running <= order[0]:
                    raise ValidationError(
                        f"payments for order {order_id} take the "
                        f"running paid total to {running}, outside "
                        f"0..gross_agorot ({order[0]}).")
            if running != order[1]:
                raise ValidationError(
                    f"payments for order {order_id} sum to {running}, "
                    f"but the order's paid_agorot is {order[1]}. "
                    "Import the order's full payment history, or fix "
                    "paid_agorot first.")
    elif table == "stock_movements":
        by_frame = {}
        for row in rows:
            by_frame.setdefault(row["frame_id"], []).append(row)
        for frame_id, new_movements in by_frame.items():
            frame = conn.execute(
                "SELECT stock_qty FROM frames WHERE id = ?",
                (frame_id,)).fetchone()
            if frame is None:
                raise ValidationError(
                    f"stock_movements: frame_id {frame_id} does not "
                    "exist.")
            running = conn.execute(
                "SELECT COALESCE(SUM(delta), 0) FROM stock_movements"
                " WHERE frame_id = ?", (frame_id,)).fetchone()[0]
            for movement in new_movements:
                running += movement["delta"]
                if running < 0:
                    raise ValidationError(
                        f"stock_movements for frame {frame_id} take "
                        "the stock below zero.")
            if running != frame[0]:
                raise ValidationError(
                    f"stock_movements for frame {frame_id} sum to "
                    f"{running}, but the frame's stock_qty is "
                    f"{frame[0]}.")
    elif table == "warranties":
        for row in rows:
            order = conn.execute(
                "SELECT id, status, delivered_on FROM orders"
                " WHERE id = ?", (row["order_id"],)).fetchone()
            if order is None:
                raise ValidationError(
                    f"warranties: order_id {row['order_id']} does not "
                    "exist.")
            _check_warranty_against_order(
                row, dict(order), f"warranties id {row['id']}")
    elif table == "warranty_claims":
        for row in rows:
            warranty = conn.execute(
                "SELECT * FROM warranties WHERE id = ?",
                (row["warranty_id"],)).fetchone()
            if warranty is None:
                raise ValidationError(
                    f"warranty_claims: warranty_id {row['warranty_id']} "
                    "does not exist.")
            _check_claim_against_warranty(
                row, dict(warranty), f"warranty_claims id {row['id']}")
    elif table == "appointments":
        for row in rows:
            optometrist = conn.execute(
                "SELECT * FROM optometrists WHERE id = ?",
                (row["optometrist_id"],)).fetchone()
            if optometrist is None:
                raise ValidationError(
                    f"appointments id {row['id']}: optometrist_id "
                    f"{row['optometrist_id']} does not exist.")
            exam_type = conn.execute(
                "SELECT * FROM exam_types WHERE id = ?",
                (row["exam_type_id"],)).fetchone()
            if exam_type is None:
                raise ValidationError(
                    f"appointments id {row['id']}: exam_type_id "
                    f"{row['exam_type_id']} does not exist.")
            _check_appointment_rules(
                row, dict(optometrist), dict(exam_type),
                f"appointments id {row['id']}")
        existing = [dict(found) for found in conn.execute(
            "SELECT * FROM appointments WHERE status IN (?, ?)",
            _OCCUPYING_STATUSES).fetchall()]
        _check_appointment_overlaps(existing + rows)


# -- CSV ---------------------------------------------------------------

def export_csv(store, table) -> str:
    """Export one table as CSV text (header row plus all rows)."""
    _check_table(table)
    columns = [meta["name"] for meta in store.table_columns(table)]
    with store.lock:
        rows = store.conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([
            "" if row[i] is None
            else _protect(row[i]) if isinstance(row[i], str) else row[i]
            for i in range(len(columns))
        ])
    return output.getvalue()


def import_csv(store, table, text) -> int:
    """Import CSV text into one table. All-or-nothing; returns row count.

    Rows carry explicit ids, so importing into a non-empty table with
    clashing ids fails cleanly and changes nothing. A UTF-8 BOM is
    accepted. Duplicate header names, rows with extra or missing
    fields, and headers omitting a required column are rejected.
    Cross-field rules are checked against the effective row (omitted
    columns take their defaults), so an orders CSV must carry a
    consistent line-total/discount/gross/net/VAT/paid set.
    """
    _check_table(table)
    if not isinstance(text, str) or not text.strip("\ufeff \t\r\n"):
        raise ValidationError("CSV input is empty.")
    text = text.lstrip("\ufeff")
    metas = store.table_columns(table)
    by_name = {meta["name"]: meta for meta in metas}
    reader = csv.DictReader(io.StringIO(text))
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:
        raise ValidationError(f"CSV input is malformed: {exc}") from exc
    if not fieldnames:
        raise ValidationError("CSV input has no header row.")
    fieldnames = [name.lstrip("\ufeff") if name else name
                  for name in fieldnames]
    if any(not name for name in fieldnames):
        raise ValidationError("CSV header contains an empty column name.")
    duplicates = sorted(
        {name for name in fieldnames if fieldnames.count(name) > 1})
    if duplicates:
        raise ValidationError(
            f"CSV header has duplicate column(s): {', '.join(duplicates)}.")
    unknown = [name for name in fieldnames if name not in by_name]
    if unknown:
        raise ValidationError(
            f"Unknown column(s) for {table}: {', '.join(unknown)}.")
    columns = fieldnames
    missing_required = [
        meta["name"] for meta in metas
        if meta["name"] not in columns and meta["notnull"]
        and meta["dflt_value"] is None and not meta["pk"]]
    if missing_required:
        raise ValidationError(
            f"CSV for {table} is missing required column(s): "
            f"{', '.join(missing_required)}.")
    rows = []
    effective_rows = []
    try:
        for row_no, raw_row in enumerate(reader, start=2):
            if None in raw_row:
                raise ValidationError(
                    f"{table} row {row_no}: row has extra field(s) "
                    "beyond the header.")
            # DictReader keys are the original fieldnames; a BOM on
            # the first header was stripped above for validation, so
            # remap that one key if needed.
            if set(raw_row) != set(columns):
                raw_row = {
                    (key.lstrip("\ufeff") if key else key): value
                    for key, value in raw_row.items()}
            if any(raw_row.get(column) is None for column in columns):
                raise ValidationError(
                    f"{table} row {row_no}: row has fewer fields "
                    "than the header.")
            values = {
                column: _coerce(table, by_name[column],
                                raw_row[column], row_no)
                for column in columns}
            effective = {
                meta["name"]: values.get(
                    meta["name"],
                    None if meta["pk"] or not meta["notnull"]
                    else _default_value(meta))
                for meta in metas}
            _validate_row(table, effective, row_no)
            rows.append(tuple(values[column] for column in columns))
            effective_rows.append(effective)
    except csv.Error as exc:
        raise ValidationError(f"CSV input is malformed: {exc}") from exc
    _check_duplicate_ids(table, [row["id"] for row in effective_rows])
    if table == "warranties":
        _check_duplicate_warranty_orders(
            [row["order_id"] for row in effective_rows])
    placeholders = ", ".join("?" * len(columns))
    try:
        with store.transaction() as conn:
            if table == "warranties" and effective_rows:
                existing = {
                    row[0] for row in conn.execute(
                        "SELECT order_id FROM warranties").fetchall()}
                clash = existing & {
                    row["order_id"] for row in effective_rows}
                if clash:
                    raise ValidationError(
                        "warranties: order(s) "
                        f"{', '.join(str(o) for o in sorted(clash))} "
                        "already have a warranty; only one warranty "
                        "per order is allowed.")
            _validate_csv_cross(conn, table, effective_rows)
            conn.executemany(
                f"INSERT INTO {table} ({', '.join(columns)})"
                f" VALUES ({placeholders})", rows)
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Import into {table} failed and was rolled back: {exc}") from exc
    except OverflowError as exc:
        raise ValidationError(
            f"Import into {table} failed and was rolled back: "
            f"value out of range ({exc}).") from exc
    return len(rows)


# -- JSON snapshot ------------------------------------------------------

def export_snapshot(store) -> str:
    """Export the whole database as one JSON snapshot string."""
    data = {}
    with store.lock:
        for table in TABLES:
            columns = [meta["name"] for meta in store.table_columns(table)]
            data[table] = [
                dict(zip(columns, row))
                for row in store.conn.execute(
                    f"SELECT {', '.join(columns)} FROM {table} ORDER BY id")
            ]
    return json.dumps(
        {"format": SNAPSHOT_FORMAT, "version": SNAPSHOT_VERSION,
         "tables": data},
        ensure_ascii=False, indent=2, sort_keys=True)


def import_snapshot(store, text) -> dict:
    """Replace the database contents with a JSON snapshot.

    The snapshot must contain exactly the full table set and, per
    row, exactly the full column set: a partial or empty snapshot is
    rejected instead of wiping omitted tables. Validates format,
    tables, columns, values and cross-field rules first; the swap
    itself is one transaction, so a bad snapshot changes nothing.
    Returns the imported row counts.
    """
    if not isinstance(text, str) or not text.strip("\ufeff \t\r\n"):
        raise ValidationError("Snapshot input is empty.")
    try:
        payload = json.loads(text.lstrip("\ufeff"))
    except ValueError:
        raise ValidationError("Snapshot is not valid JSON.") from None
    if not isinstance(payload, dict) \
            or payload.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError("Not an OptiDesk Pro snapshot file.")
    if set(payload) != {"format", "version", "tables"}:
        raise ValidationError(
            "Snapshot must contain exactly 'format', 'version' and "
            "'tables'.")
    if payload.get("version") != SNAPSHOT_VERSION \
            or isinstance(payload.get("version"), bool):
        raise ValidationError(
            f"Unsupported snapshot version: {payload.get('version')!r}.")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError("Snapshot has no tables object.")
    missing = [name for name in TABLES if name not in tables]
    unknown = [name for name in tables if name not in TABLES]
    if missing or unknown:
        parts = []
        if missing:
            parts.append(f"missing table(s): {', '.join(missing)}")
        if unknown:
            parts.append(f"unknown table(s): {', '.join(unknown)}")
        raise ValidationError(
            "Snapshot must contain exactly the full table set ("
            + "; ".join(parts) + "). Refusing a partial snapshot, "
            "which would wipe the omitted tables.")

    prepared = {}
    rows_by_table = {}
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValidationError(f"Snapshot table {table} is not a list.")
        metas = store.table_columns(table)
        by_name = {meta["name"]: meta for meta in metas}
        columns = [meta["name"] for meta in metas]
        values = []
        effective_rows = []
        for row_no, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise ValidationError(f"{table} row {row_no} is not an object.")
            if set(row) != set(columns):
                extra = [name for name in row if name not in by_name]
                absent = [name for name in columns if name not in row]
                parts = []
                if absent:
                    parts.append(f"missing column(s): {', '.join(absent)}")
                if extra:
                    parts.append(f"unknown column(s): {', '.join(extra)}")
                raise ValidationError(
                    f"{table} row {row_no} must contain exactly the "
                    f"full column set ({'; '.join(parts)}).")
            coerced = {}
            for column in columns:
                value = row[column]
                meta = by_name[column]
                if value is None:
                    if meta["notnull"] or meta["pk"]:
                        raise ValidationError(
                            f"{table} row {row_no}: {column} is required.")
                    coerced[column] = None
                    continue
                if meta["type"].upper().startswith("INT"):
                    if isinstance(value, bool) or not isinstance(value, int):
                        raise ValidationError(
                            f"{table} row {row_no}: {column} must be an "
                            f"integer (got {value!r}).")
                elif not isinstance(value, str):
                    raise ValidationError(
                        f"{table} row {row_no}: {column} must be text "
                        f"(got {value!r}).")
                coerced[column] = _validate_value(
                    table, column, value, row_no)
            _validate_row(table, coerced, row_no)
            effective_rows.append(coerced)
            values.append(tuple(coerced[column] for column in columns))
        _check_duplicate_ids(
            table, [row["id"] for row in effective_rows])
        if table == "warranties":
            _check_duplicate_warranty_orders(
                [row["order_id"] for row in effective_rows])
        prepared[table] = (columns, values)
        rows_by_table[table] = effective_rows

    _validate_snapshot_cross(rows_by_table)
    try:
        with store.transaction() as conn:
            conn.execute("PRAGMA defer_foreign_keys = ON")
            for table in reversed(TABLES):
                conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                columns, values = prepared[table]
                placeholders = ", ".join("?" * len(columns))
                conn.executemany(
                    f"INSERT INTO {table} ({', '.join(columns)})"
                    f" VALUES ({placeholders})", values)
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Snapshot import failed and was rolled back: {exc}") from exc
    except OverflowError as exc:
        raise ValidationError(
            "Snapshot import failed and was rolled back: "
            f"value out of range ({exc}).") from exc
    return {table: len(prepared[table][1]) for table in TABLES}
