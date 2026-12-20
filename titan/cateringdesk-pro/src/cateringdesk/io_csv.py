"""CSV and JSON snapshot export/import for CateringDesk Pro.

Import is all-or-nothing. Every row is validated before anything is
written: types, ranges (guest counts, quantities, percents, money
capped at ``MAX_CENTS`` including signed payment amounts), choice
fields (statuses, kinds, roles, categories), date/datetime fields,
contact formats, and the cross-field money rules - a quote's net +
VAT must equal its gross and match the exact 18% computation, extras
must sum to the quote's extras total (unconditionally, including
when a quote has no extras rows left), an extra's total must equal
qty x unit price, an assignment's cost must match its shift length
and rate, and damage flags must agree with the reservation status.

After inserting, inside the same transaction, invariant checks run
over the resulting database and roll everything back on violation:
duplicate client/staff contacts, at most one accepted quote per
event, venue capacity and committed-event overlaps, staff shift
overlaps, equipment over-reservation (lost/damaged units excluded),
payments only against a quote and never beyond the largest amount
that could legitimately have been paid, and - for snapshots, which
replace the whole database - lifecycle consistency (a confirmed
event has exactly one accepted quote, an inquiry has no quotes, a
cancelled event holds no reserved equipment or pending prep).
Single-table CSV import runs the subset that cannot break the
documented parent-tables-first staging order (for example extras
sums are checked when ``quote_extras`` is imported, not when
``quotes`` is, because the extras file comes after the quotes file).

Snapshot import requires exactly the full set of tables and, per
row, the full set of columns; a partial snapshot is rejected instead
of wiping the tables it omits. The one exception is the
``damage_recorded`` / ``out_of_service`` reservation columns added
after the first release: older snapshots/CSVs without them are
accepted and the flags are derived from status and charge, exactly
like the database migration.

CSV formula (DDE) protection: exported text cells that a spreadsheet
could interpret as a formula are prefixed with a single quote (cells
starting with ``=``, ``+``, ``-``, ``@``, ``|``, ``%``, a tab/CR, or
leading whitespace before any of those; a leading ``+``/``-`` is
exempt only when the whole cell is a plain number). Values that
already start with one or more quotes before a formula-like tail are
protected with one more quote, and import removes exactly one
protective quote in those cases, so export -> import round-trips
losslessly for every value, including ``''=2+2``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date, timedelta

from .domain import (
    ASSIGNMENT_STATUSES,
    COMMITTED_EVENT_STATUSES,
    EVENT_STATUSES,
    EVENT_TYPES,
    EXTRA_KINDS,
    MAX_CENTS,
    MAX_GUESTS,
    MAX_QUANTITY,
    MENU_CATEGORIES,
    PAYMENT_KINDS,
    PAYMENT_METHODS,
    PREP_STATUSES,
    QUOTE_STATUSES,
    RESERVATION_STATUSES,
    STAFF_ROLES,
    effective_quote_totals,
    labor_cost_cents,
    normalize_phone,
    overlaps,
    parse_datetime,
    quote_totals,
    validate_email,
    validate_phone,
)
from .errors import ValidationError
from .store import TABLES

SNAPSHOT_FORMAT = "cateringdesk-pro-snapshot"
SNAPSHOT_VERSION = 1

_FORMULA_LEADERS = ("=", "+", "-", "@", "|", "%", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_MISSING = object()

# Columns added after the first release; older files may omit them.
_LEGACY_OPTIONAL = {
    "equipment_reservations": ("damage_recorded", "out_of_service"),
}

_CHOICE_COLUMNS = {
    ("events", "status"): EVENT_STATUSES,
    ("events", "event_type"): EVENT_TYPES,
    ("quotes", "status"): QUOTE_STATUSES,
    ("quote_extras", "kind"): EXTRA_KINDS,
    ("menu_items", "category"): MENU_CATEGORIES,
    ("staff", "role"): STAFF_ROLES,
    ("staff_assignments", "status"): ASSIGNMENT_STATUSES,
    ("staff_assignments", "role"): STAFF_ROLES,
    ("equipment_reservations", "status"): RESERVATION_STATUSES,
    ("prep_tasks", "status"): PREP_STATUSES,
    ("payments", "kind"): PAYMENT_KINDS,
    ("payments", "method"): PAYMENT_METHODS,
}

# Inclusive integer ranges per column. Money columns additionally get
# the absolute MAX_CENTS cap; payment amounts are signed.
_RANGES = {
    ("clients", "active"): (0, 1),
    ("venues", "capacity"): (0, MAX_GUESTS),
    ("venues", "active"): (0, 1),
    ("menu_items", "min_guests"): (1, MAX_GUESTS),
    ("menu_items", "active"): (0, 1),
    ("menu_packages", "min_guests"): (1, MAX_GUESTS),
    ("menu_packages", "active"): (0, 1),
    ("package_items", "qty_per_guest_milli"): (1, MAX_QUANTITY * 1000),
    ("ingredients", "active"): (0, 1),
    ("recipe_lines", "qty_per_guest_milli"): (1, MAX_QUANTITY * 1000),
    ("events", "expected_guests"): (1, MAX_GUESTS),
    ("events", "guaranteed_guests"): (0, MAX_GUESTS),
    ("events", "final_guests"): (0, MAX_GUESTS),
    ("quotes", "billable_guests"): (1, MAX_GUESTS),
    ("quotes", "deposit_percent"): (0, 100),
    ("quote_extras", "qty"): (1, 100_000),
    ("staff", "active"): (0, 1),
    ("equipment", "quantity_total"): (0, 1_000_000),
    ("equipment", "active"): (0, 1),
    ("equipment_reservations", "qty"): (1, 1_000_000),
    ("equipment_reservations", "damage_recorded"): (0, 1),
    ("equipment_reservations", "out_of_service"): (0, 1),
    ("prep_tasks", "offset_minutes"): (-10**9, 10**9),
    ("prep_tasks", "sort_order"): (0, 1_000_000),
}
_NON_NEGATIVE_MONEY = {
    "menu_items", "menu_packages", "ingredients", "events", "quotes",
    "quote_extras", "staff", "staff_assignments", "equipment",
    "equipment_reservations",
}
_DATE_COLUMNS = {
    ("quotes", "valid_until"), ("payments", "paid_on"),
}
_DATETIME_COLUMNS = {
    ("clients", "created_at"),
    ("events", "start_at"), ("events", "end_at"),
    ("events", "cancelled_at"), ("events", "created_at"),
    ("events", "updated_at"),
    ("quotes", "created_at"), ("quotes", "accepted_at"),
    ("staff_assignments", "start_at"), ("staff_assignments", "end_at"),
    ("equipment_reservations", "start_at"),
    ("equipment_reservations", "end_at"),
    ("prep_tasks", "due_at"), ("prep_tasks", "completed_at"),
}
_REQUIRED_TEXT = {
    ("clients", "name"), ("venues", "name"), ("menu_items", "name"),
    ("menu_packages", "name"), ("ingredients", "name"),
    ("ingredients", "unit"), ("staff", "name"),
    ("equipment", "name"), ("equipment", "category"),
    ("prep_tasks", "title"), ("quote_extras", "description"),
    ("settings", "key"),
}
_TEXT_LIMITS = {
    "name": 200, "title": 300, "description": 4000, "address": 500,
    "email": 200, "phone": 40, "key": 80, "value": 500, "unit": 30,
    "category": 80, "supplier": 200, "contact_name": 200,
    "allergens": 500, "dietary_tags": 500,
}
_TEXT_LIMITS_TABLE = {
    ("quote_extras", "description"): 300,
    ("prep_tasks", "title"): 200,
    ("events", "title"): 300,
    ("equipment", "category"): 80,
    ("prep_tasks", "category"): 60,
}
_EMAIL_COLUMNS = {("clients", "email"), ("staff", "email")}
_PHONE_COLUMNS = {
    ("clients", "phone"), ("venues", "phone"), ("staff", "phone"),
}


def _needs_protection(text: str) -> bool:
    if not text:
        return False
    stripped = text.lstrip(" \t\r\n\u00a0")
    if not stripped:
        return False
    if stripped[0] in _FORMULA_LEADERS:
        if stripped[0] in "+-" and _PLAIN_NUMBER.match(stripped):
            return False
        return True
    return False


def _protect(text: str) -> str:
    # Protect formula-like cells, and cells that already start with
    # quote(s) before a formula-like tail: without one more quote,
    # import could not tell them apart from a protected formula.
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
        raise ValidationError(
            f"Unknown table {table!r}. Known: {', '.join(TABLES)}")
    return store.table_columns(table)


def export_csv(store, table: str) -> str:
    """Export one table as CSV text (formula-protected)."""
    columns = _columns(store, table)
    names = [c["name"] for c in columns]
    with store.lock:
        rows = store.conn.execute(
            f"SELECT {', '.join(names)} FROM {table} ORDER BY "
            f"{'key' if table == 'settings' else 'id'}").fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(names)
    for row in rows:
        cells = []
        for name in names:
            value = row[name]
            if value is None:
                cells.append("")
            elif isinstance(value, str):
                cells.append(_protect(value))
            else:
                cells.append(value)
        writer.writerow(cells)
    return buffer.getvalue()


def _validate_date_text(table, name, text, line_no):
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValidationError(
            f"Line {line_no}: {table}.{name} must be a YYYY-MM-DD "
            f"date, got {text!r}.") from None
    if parsed.isoformat() != text:
        raise ValidationError(
            f"Line {line_no}: {table}.{name} must be a YYYY-MM-DD "
            f"date, got {text!r}.")


def _validate_datetime_text(table, name, text, line_no):
    if text.endswith(("Z", "z")) or re.search(r"[+-]\d{2}:\d{2}$", text):
        raise ValidationError(
            f"Line {line_no}: {table}.{name} must be a local naive "
            f"datetime, got {text!r}.")
    try:
        parse_datetime(text)
    except ValidationError:
        raise ValidationError(
            f"Line {line_no}: {table}.{name} must be a datetime, "
            f"got {text!r}.") from None


def _coerce_row(table, columns, raw: dict, line_no: int) -> dict:
    """Validate/coerce one imported row against the column metadata."""
    values = {}
    legacy_missing = set()
    for column in columns:
        name = column["name"]
        value = raw.get(name, _MISSING)
        is_int = "INT" in (column["type"] or "").upper()
        if value is _MISSING or value is None or (
                isinstance(value, str) and value == ""
                and (is_int or not column["notnull"])):
            if name in _LEGACY_OPTIONAL.get(table, ()):
                legacy_missing.add(name)
                values[name] = 0
                continue
            if value is _MISSING:
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} is required.")
            if column["notnull"] and not column["pk"]:
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} is required.")
            values[name] = None
            continue
        if is_int:
            if isinstance(value, bool):
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} must be an integer.")
            if isinstance(value, int):
                number = value
            elif isinstance(value, str) and re.fullmatch(
                    r"-?\d+", value.strip()):
                number = int(value.strip())
            else:
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} must be an integer, "
                    f"got {value!r}.")
            if name == "id" or name.endswith("_id"):
                if number < 1:
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} must be at "
                        f"least 1, got {number}.")
            bounds = _RANGES.get((table, name))
            if bounds and not bounds[0] <= number <= bounds[1]:
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} must be between "
                    f"{bounds[0]} and {bounds[1]}, got {number}.")
            if name.endswith("_cents"):
                if abs(number) > MAX_CENTS:
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} is "
                        f"unreasonably large.")
                if table in _NON_NEGATIVE_MONEY and number < 0:
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} must not be "
                        f"negative.")
            values[name] = number
        else:
            if not isinstance(value, str):
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} must be text.")
            text = _unprotect(value)
            for char in text:
                if ord(char) < 32 and char not in "\n\t":
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} contains "
                        "control characters.")
            if (table, name) in _REQUIRED_TEXT and not text.strip():
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} is required.")
            limit = _TEXT_LIMITS_TABLE.get(
                (table, name), _TEXT_LIMITS.get(name, 4000))
            if len(text) > limit:
                raise ValidationError(
                    f"Line {line_no}: {table}.{name} is too long "
                    f"(max {limit} characters).")
            if (table, name) in _DATE_COLUMNS:
                _validate_date_text(table, name, text, line_no)
            elif (table, name) in _DATETIME_COLUMNS:
                _validate_datetime_text(table, name, text, line_no)
            elif (table, name) in _EMAIL_COLUMNS and text:
                try:
                    validate_email(text)
                except ValidationError:
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} is not a "
                        f"valid email address.") from None
            elif (table, name) in _PHONE_COLUMNS and text:
                try:
                    validate_phone(text)
                except ValidationError:
                    raise ValidationError(
                        f"Line {line_no}: {table}.{name} is not a "
                        f"valid phone number.") from None
            values[name] = text
    for (choice_table, choice_column), allowed in _CHOICE_COLUMNS.items():
        if choice_table == table and values.get(choice_column) not in allowed:
            raise ValidationError(
                f"Line {line_no}: {table}.{choice_column} must be one "
                f"of {', '.join(allowed)}.")
    if legacy_missing:
        # Derive damage flags for pre-existing files, like the
        # database migration does.
        recorded = 1 if values["status"] in ("damaged", "lost") or (
            values["status"] == "returned"
            and values["damage_charge_cents"] > 0) else 0
        if "damage_recorded" in legacy_missing:
            values["damage_recorded"] = recorded
        if "out_of_service" in legacy_missing:
            values["out_of_service"] = recorded
    _validate_cross_field(table, values, line_no)
    return values


def _validate_cross_field(table, values, line_no):
    if table == "settings":
        if values["key"] == "default_deposit_percent":
            raw = values["value"]
            if not raw.isdigit() or not 0 <= int(raw) <= 100:
                raise ValidationError(
                    f"Line {line_no}: default_deposit_percent must be "
                    f"an integer between 0 and 100.")
    elif table == "clients":
        if not values["phone"] and not values["email"]:
            raise ValidationError(
                f"Line {line_no}: a client needs at least a phone "
                f"number or an email.")
    elif table == "quotes":
        try:
            expected = quote_totals(
                per_guest_cents=values["per_guest_cents"],
                billable_guests=values["billable_guests"],
                extras_cents=values["extras_cents"],
                discount_cents=values["discount_cents"],
                deposit_percent=values["deposit_percent"])
        except ValidationError as exc:
            raise ValidationError(f"Line {line_no}: {exc}") from None
        for key, want in expected.items():
            if values[key] != want:
                raise ValidationError(
                    f"Line {line_no}: quotes.{key} is {values[key]} but "
                    f"the exact computation gives {want} "
                    "(net + VAT must equal gross at 18%).")
        if values["status"] == "accepted":
            if not values["accepted_at"]:
                raise ValidationError(
                    f"Line {line_no}: an accepted quote needs "
                    f"accepted_at.")
            if values["valid_until"] and \
                    values["accepted_at"][:10] > values["valid_until"]:
                raise ValidationError(
                    f"Line {line_no}: quote was accepted after its "
                    f"valid_until date.")
        elif values["accepted_at"]:
            raise ValidationError(
                f"Line {line_no}: only an accepted quote may carry "
                f"accepted_at.")
    elif table == "quote_extras":
        if values["total_cents"] != \
                values["qty"] * values["unit_price_cents"]:
            raise ValidationError(
                f"Line {line_no}: quote_extras.total_cents must equal "
                "qty x unit_price_cents.")
    elif table == "events":
        start = parse_datetime(values["start_at"])
        end = parse_datetime(values["end_at"])
        if end <= start:
            raise ValidationError(
                f"Line {line_no}: events.end_at must be after start_at.")
        if end - start > timedelta(days=7):
            raise ValidationError(
                f"Line {line_no}: an event may span at most 7 days.")
        if values["guaranteed_guests"] > values["expected_guests"]:
            raise ValidationError(
                f"Line {line_no}: guaranteed_guests exceeds "
                "expected_guests.")
        if values["status"] == "cancelled":
            if not values["cancelled_at"]:
                raise ValidationError(
                    f"Line {line_no}: a cancelled event needs "
                    f"cancelled_at.")
        else:
            if values["cancelled_at"]:
                raise ValidationError(
                    f"Line {line_no}: only a cancelled event may carry "
                    f"cancelled_at.")
            if values["cancellation_fee_cents"]:
                raise ValidationError(
                    f"Line {line_no}: only a cancelled event may carry "
                    f"a cancellation fee.")
    elif table == "staff_assignments":
        start = parse_datetime(values["start_at"])
        end = parse_datetime(values["end_at"])
        if end <= start:
            raise ValidationError(
                f"Line {line_no}: staff_assignments.end_at must be "
                "after start_at.")
        if end - start > timedelta(hours=24):
            raise ValidationError(
                f"Line {line_no}: a shift may span at most 24 hours.")
        want_cost = labor_cost_cents(
            start, end, values["hourly_rate_cents"])
        if values["cost_cents"] != want_cost:
            raise ValidationError(
                f"Line {line_no}: staff_assignments.cost_cents is "
                f"{values['cost_cents']} but the shift length and "
                f"rate give {want_cost}.")
    elif table == "equipment_reservations":
        if parse_datetime(values["end_at"]) <= \
                parse_datetime(values["start_at"]):
            raise ValidationError(
                f"Line {line_no}: equipment_reservations.end_at must "
                "be after start_at.")
        status = values["status"]
        recorded = values["damage_recorded"]
        out = values["out_of_service"]
        if status in ("reserved", "checked_out", "cancelled"):
            if recorded or out or values["damage_charge_cents"]:
                raise ValidationError(
                    f"Line {line_no}: a {status} reservation cannot "
                    f"carry a damage charge or out-of-service flag.")
        elif status in ("damaged", "lost"):
            if not recorded or not out:
                raise ValidationError(
                    f"Line {line_no}: a {status} reservation must "
                    f"have its damage recorded and be out of service.")
        elif status == "returned":
            if out != recorded:
                raise ValidationError(
                    f"Line {line_no}: a returned reservation is out "
                    f"of service exactly when damage was recorded "
                    f"(until repaired).")
        elif status == "repaired":
            if not recorded or out:
                raise ValidationError(
                    f"Line {line_no}: a repaired reservation must "
                    f"have recorded damage and be back in service.")
        if values["damage_charge_cents"] > 0 and not recorded:
            raise ValidationError(
                f"Line {line_no}: a damage charge must be recorded "
                f"as such.")
    elif table == "prep_tasks":
        if values["status"] == "done":
            if not values["completed_at"]:
                raise ValidationError(
                    f"Line {line_no}: a done prep task needs "
                    f"completed_at.")
        elif values["completed_at"]:
            raise ValidationError(
                f"Line {line_no}: only a done prep task may carry "
                f"completed_at.")
    elif table == "payments":
        if values["kind"] == "refund":
            if values["amount_cents"] >= 0:
                raise ValidationError(
                    f"Line {line_no}: a refund amount must be stored "
                    f"negative.")
        elif values["amount_cents"] <= 0:
            raise ValidationError(
                f"Line {line_no}: a payment amount must be positive.")


def _insert_rows(conn, table, columns, rows):
    names = [c["name"] for c in columns]
    marks = ", ".join("?" for _ in names)
    try:
        for values in rows:
            conn.execute(
                f"INSERT INTO {table} ({', '.join(names)}) VALUES ({marks})",
                tuple(values[name] for name in names))
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            f"Import into {table} failed an integrity check "
            f"(duplicate id or missing referenced row?): {exc}") from None


def _check_extras_sums(conn):
    bad = conn.execute(
        "SELECT q.id FROM quotes q WHERE q.extras_cents != COALESCE("
        "(SELECT SUM(total_cents) FROM quote_extras x "
        "WHERE x.quote_id = q.id), 0)").fetchall()
    if bad:
        raise ValidationError(
            f"Quote extras do not sum to extras_cents for quote "
            f"{bad[0]['id']}.")


def _rows(conn, sql, params=()):
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _check_invariants(conn, *, full: bool, table=None):
    """Cross-row invariants over the post-import database.

    ``full`` (snapshot) checks everything; single-table CSV import
    checks the subset named by ``table`` so the parent-first staging
    order keeps working.
    """
    def wanted(*tables):
        return full or table in tables

    if wanted("quote_extras"):
        _check_extras_sums(conn)

    for contact_table in ("clients", "staff"):
        if not wanted(contact_table):
            continue
        seen_phones, seen_emails = {}, {}
        for row in _rows(conn, f"SELECT id, phone, email FROM "
                               f"{contact_table}"):
            phone = normalize_phone(row["phone"])
            email = (row["email"] or "").strip().lower()
            if phone and phone in seen_phones:
                raise ValidationError(
                    f"Duplicate {contact_table} phone "
                    f"{row['phone']!r} (ids {seen_phones[phone]} and "
                    f"{row['id']}).")
            if email and email in seen_emails:
                raise ValidationError(
                    f"Duplicate {contact_table} email "
                    f"{row['email']!r} (ids {seen_emails[email]} and "
                    f"{row['id']}).")
            if phone:
                seen_phones[phone] = row["id"]
            if email:
                seen_emails[email] = row["id"]

    if wanted("quotes"):
        bad = conn.execute(
            "SELECT event_id, COUNT(*) AS n FROM quotes "
            "WHERE status = 'accepted' GROUP BY event_id "
            "HAVING n > 1").fetchone()
        if bad:
            raise ValidationError(
                f"Event {bad['event_id']} has more than one accepted "
                f"quote.")

    if wanted("events", "venues"):
        venues = {row["id"]: row for row in _rows(
            conn, "SELECT id, name, capacity FROM venues")}
        committed = {}
        for event in _rows(conn, "SELECT * FROM events"):
            venue_id = event["venue_id"]
            if venue_id is None:
                continue
            venue = venues.get(venue_id)
            if venue is None:
                continue  # foreign-key check reports this
            guests = max(event["expected_guests"],
                         event["guaranteed_guests"],
                         event["final_guests"] or 0)
            if venue["capacity"] and guests > venue["capacity"]:
                raise ValidationError(
                    f"Event {event['id']} has {guests} guests but "
                    f"venue {venue['name']!r} holds "
                    f"{venue['capacity']}.")
            if event["status"] in COMMITTED_EVENT_STATUSES:
                for other in committed.get(venue_id, []):
                    if overlaps(event["start_at"], event["end_at"],
                                other["start_at"], other["end_at"]):
                        raise ValidationError(
                            f"Committed events {other['id']} and "
                            f"{event['id']} overlap at venue "
                            f"{venue['name']!r}.")
                committed.setdefault(venue_id, []).append(event)

    if wanted("staff_assignments"):
        by_staff = {}
        for row in _rows(conn, "SELECT * FROM staff_assignments "
                               "WHERE status != 'cancelled'"):
            for other in by_staff.get(row["staff_id"], []):
                if overlaps(row["start_at"], row["end_at"],
                            other["start_at"], other["end_at"]):
                    raise ValidationError(
                        f"Staff {row['staff_id']} has overlapping "
                        f"assignments {other['id']} and {row['id']}.")
            by_staff.setdefault(row["staff_id"], []).append(row)

    if wanted("equipment_reservations", "equipment"):
        for item in _rows(conn, "SELECT * FROM equipment"):
            reservations = _rows(
                conn, "SELECT * FROM equipment_reservations "
                      "WHERE equipment_id = ?", (item["id"],))
            unavailable = sum(
                r["qty"] for r in reservations
                if r["status"] == "lost" or r["out_of_service"])
            active = [r for r in reservations
                      if r["status"] in ("reserved", "checked_out")]
            for reservation in active:
                overlapping_qty = sum(
                    r["qty"] for r in active
                    if overlaps(reservation["start_at"],
                                reservation["end_at"],
                                r["start_at"], r["end_at"]))
                if overlapping_qty > item["quantity_total"] - unavailable:
                    raise ValidationError(
                        f"Equipment {item['name']!r} is over-reserved: "
                        f"{overlapping_qty} units overlap reservation "
                        f"{reservation['id']}, "
                        f"{item['quantity_total'] - unavailable} usable "
                        f"({item['quantity_total']} owned, "
                        f"{unavailable} lost/damaged).")

    if wanted("payments"):
        quotes_by_id = {row["id"]: row for row in _rows(
            conn, "SELECT * FROM quotes")}
        for payment in _rows(conn, "SELECT * FROM payments"):
            if payment["quote_id"] is not None:
                quote = quotes_by_id.get(payment["quote_id"])
                if quote is not None and \
                        quote["event_id"] != payment["event_id"]:
                    raise ValidationError(
                        f"Payment {payment['id']} references quote "
                        f"{payment['quote_id']} of a different event.")
            elif payment["kind"] != "refund":
                raise ValidationError(
                    f"Payment {payment['id']} is not tied to any "
                    f"quote; payments are only recorded against an "
                    f"open or accepted quote.")
        for event in _rows(conn, "SELECT * FROM events"):
            paid = conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) AS total "
                "FROM payments WHERE event_id = ?",
                (event["id"],)).fetchone()["total"]
            if paid < 0:
                raise ValidationError(
                    f"Event {event['id']} has negative total paid "
                    f"({paid}); refunds cannot exceed payments.")
            if paid == 0:
                continue
            event_quotes = [q for q in quotes_by_id.values()
                            if q["event_id"] == event["id"]]
            damage = conn.execute(
                "SELECT COALESCE(SUM(damage_charge_cents), 0) AS total "
                "FROM equipment_reservations WHERE event_id = ? "
                "AND damage_recorded = 1",
                (event["id"],)).fetchone()["total"]
            caps = []
            if event_quotes:
                caps.append(max(q["gross_cents"] for q in event_quotes))
            accepted = [q for q in event_quotes
                        if q["status"] == "accepted"]
            if accepted:
                effective = effective_quote_totals(
                    accepted[0], expected=event["expected_guests"],
                    guaranteed=event["guaranteed_guests"],
                    final=event["final_guests"])["gross_cents"]
                caps.append(max(accepted[0]["gross_cents"], effective)
                            + damage)
            if event["status"] == "cancelled":
                caps.append(event["cancellation_fee_cents"] + damage)
            cap = max(caps) if caps else 0
            if paid > cap:
                raise ValidationError(
                    f"Event {event['id']} is overpaid: {paid} cents "
                    f"paid, at most {cap} could legitimately have "
                    f"been paid against its quotes.")

    if full:
        _check_lifecycle(conn)


def _check_lifecycle(conn):
    """Whole-database lifecycle consistency (snapshot import only)."""
    events = {row["id"]: row for row in _rows(conn, "SELECT * FROM events")}
    quotes = _rows(conn, "SELECT * FROM quotes")
    accepted_by_event = {}
    quotes_by_event = {}
    for quote in quotes:
        quotes_by_event.setdefault(quote["event_id"], []).append(quote)
        if quote["status"] == "accepted":
            accepted_by_event[quote["event_id"]] = quote
    packages = {row["id"]: row for row in _rows(
        conn, "SELECT * FROM menu_packages")}
    for quote in quotes:
        if quote["package_id"] is not None:
            package = packages.get(quote["package_id"])
            if package is not None and \
                    quote["billable_guests"] < package["min_guests"]:
                raise ValidationError(
                    f"Quote {quote['id']} bills "
                    f"{quote['billable_guests']} guests, below package "
                    f"{package['name']!r} minimum "
                    f"{package['min_guests']}.")
    for event in events.values():
        status = event["status"]
        has_accepted = event["id"] in accepted_by_event
        if status in ("confirmed", "in_production", "completed") \
                and not has_accepted:
            raise ValidationError(
                f"Event {event['id']} is {status} without an accepted "
                f"quote.")
        if status in ("inquiry", "quoted") and has_accepted:
            raise ValidationError(
                f"Event {event['id']} is {status} but has an accepted "
                f"quote.")
        if status == "inquiry" and quotes_by_event.get(event["id"]):
            raise ValidationError(
                f"Event {event['id']} is an inquiry but already has "
                f"quotes.")
    for row in _rows(conn, "SELECT * FROM staff_assignments"):
        event = events.get(row["event_id"])
        if event and event["status"] == "cancelled" and \
                row["status"] not in ("completed", "cancelled"):
            raise ValidationError(
                f"Assignment {row['id']} is {row['status']} on "
                f"cancelled event {event['id']}.")
    for row in _rows(conn, "SELECT * FROM equipment_reservations"):
        event = events.get(row["event_id"])
        if event and event["status"] == "cancelled" and \
                row["status"] == "reserved":
            raise ValidationError(
                f"Reservation {row['id']} is still reserved on "
                f"cancelled event {event['id']}.")
    for row in _rows(conn, "SELECT * FROM prep_tasks"):
        event = events.get(row["event_id"])
        if event and event["status"] == "cancelled" and \
                row["status"] == "pending":
            raise ValidationError(
                f"Prep task {row['id']} is still pending on "
                f"cancelled event {event['id']}.")


def import_csv(store, table: str, text: str) -> dict:
    """Import CSV into one table, all-or-nothing.

    Rows are appended with their ids; import parent tables first
    (clients/venues/catalog, then events, then quotes/payments).
    Quote extras for a quote must arrive in one file: importing
    ``quote_extras`` checks that every quote's extras sum to its
    extras total.
    """
    columns = _columns(store, table)
    names = [c["name"] for c in columns]
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    else:
        text = text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise ValidationError("CSV file is empty.") from None
    if len(set(header)) != len(header):
        raise ValidationError("CSV header contains duplicate columns.")
    missing = [n for n in names if n not in header
               and n not in _LEGACY_OPTIONAL.get(table, ())]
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
        _check_invariants(conn, full=False, table=table)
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

    Requires exactly the full table set and full column set per row
    (legacy reservation damage columns excepted); validates every
    row and the whole-database invariants inside the swap
    transaction, rolling back on any violation.
    """
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        raise ValidationError("Snapshot is not valid JSON.") from None
    if not isinstance(data, dict) or data.get("format") != SNAPSHOT_FORMAT:
        raise ValidationError("Not a CateringDesk Pro snapshot file.")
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
            if not isinstance(raw, dict):
                raise ValidationError(
                    f"Snapshot {table} row {index} must be an object "
                    f"with exactly the columns {sorted(names)}.")
            missing = names - set(raw) - set(
                _LEGACY_OPTIONAL.get(table, ()))
            extra = set(raw) - names
            if missing or extra:
                raise ValidationError(
                    f"Snapshot {table} row {index} must contain exactly "
                    f"the columns {sorted(names)} "
                    f"(missing {sorted(missing)}, "
                    f"unexpected {sorted(extra)}).")
            rows.append(_coerce_row(table, columns, raw, index))
        prepared[table] = (columns, rows)
    with store.transaction() as conn:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        for table in reversed(TABLES):
            conn.execute(f"DELETE FROM {table}")
        for table in TABLES:
            columns, rows = prepared[table]
            _insert_rows(conn, table, columns, rows)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise ValidationError(
                "Snapshot contains rows referencing missing records.")
        _check_invariants(conn, full=True)
    return {"imported_tables": len(TABLES),
            "rows": {t: len(prepared[t][1]) for t in TABLES}}
