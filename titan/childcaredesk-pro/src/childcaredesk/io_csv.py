"""CSV export and import for ChildcareDesk Pro.

Export produces one CSV document per table (header plus rows ordered by
``id``; ``settings`` is ordered by ``key``). Import is atomic: the whole
document is inserted inside one transaction and any error rolls back
every row and raises :class:`~childcaredesk.errors.ValidationError`.

Imported rows are domain-validated before anything is written, so CSV
import cannot bypass the safety and money rules enforced by the
services layer: known/valid settings, valid dates and enums, group
capacity and age bounds for enrolled children, charge arithmetic and
status consistency, payment sums matching ``paid_cents``, authorized
pickup guardians on checked-out attendance, at most one primary
guardian per child, money/basis-point ranges, and valid emails. Cross
checks run against the effective post-import state (existing rows plus
imported rows for a single-table insert; the replacement contents for
``import_all``), scoped to the entities the import actually affects.

Spreadsheet formula injection: a text cell that a spreadsheet could
read as a formula -- starting with ``=``, ``+``, ``-``, ``@`` or ``|``,
optionally after leading whitespace/newlines, or starting with a tab or
carriage return -- is prefixed with a single quote on export. Import
removes exactly one such guard quote when the remainder would itself
need guarding, so export followed by import reproduces the original
value byte for byte, including values that genuinely start with a
quote.

Restore semantics: ``import_all`` replaces the contents of every table
present in the mapping (deleted in reverse foreign-key order, inserted
in foreign-key order, all in a single transaction), which makes an
``export_all`` snapshot restorable into a fresh database. The one
exception is ``settings``: rows merge by key (replace-by-key) in both
``import_all`` and ``import_csv``, so importing a partial settings
document never wipes the other settings/defaults. ``import_csv`` on a
single table only inserts; importing explicit ids that already exist
therefore fails and rolls back rather than silently merging.

Empty cells become ``NULL`` for nullable columns (the optional foreign
keys) and ``''`` for ``NOT NULL`` text columns; an empty cell for a
``NOT NULL`` integer column is an error. Integer columns must contain a
plain ASCII base-10 integer of at most 18 digits within int64 range.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3

from . import domain
from .errors import ValidationError
from .services import validate_setting_value

__all__ = ["TABLES", "export_csv", "import_csv", "export_all", "import_all"]

# Foreign-key-safe order: parents before the tables that reference them.
TABLES = (
    "settings",
    "groups",
    "staff",
    "guardians",
    "tuition_plans",
    "children",
    "group_staff",
    "child_guardians",
    "child_plans",
    "attendance",
    "charges",
    "payments",
    "waitlist",
    "incidents",
    "documents",
    "daily_notes",
)

_FORMULA_TRIGGERS = ("=", "+", "-", "@", "|")
_INT_RE = re.compile(r"^-?[0-9]+$")
_INT64_MIN = -(2 ** 63)
_INT64_MAX = 2 ** 63 - 1

# column -> (parent table, nullable)
_FOREIGN_KEYS = {
    "children": (("group_id", "groups", True),),
    "group_staff": (("group_id", "groups", False),
                    ("staff_id", "staff", False)),
    "child_guardians": (("child_id", "children", False),
                        ("guardian_id", "guardians", False)),
    "child_plans": (("child_id", "children", False),
                    ("plan_id", "tuition_plans", False)),
    "attendance": (("child_id", "children", False),
                   ("picked_up_by_guardian_id", "guardians", True)),
    "charges": (("child_id", "children", False),),
    "payments": (("charge_id", "charges", False),),
    "waitlist": (("child_id", "children", False),
                 ("desired_group_id", "groups", True)),
    "incidents": (("child_id", "children", False),
                  ("reported_by_staff_id", "staff", True)),
    "documents": (("child_id", "children", False),),
    "daily_notes": (("child_id", "children", False),),
}


def _check_table(table):
    if table not in TABLES:
        raise ValidationError(f"unknown table: {table!r}")
    return table


def _rows(store, sql, params=()):
    return [dict(row) for row in store.all(sql, params)]


def _columns(store, table):
    """Column metadata for ``table`` in definition order."""
    info = _rows(store, f'PRAGMA table_info("{table}")')
    if not info:
        raise ValidationError(f"table does not exist: {table}")
    return info  # each row: cid, name, type, notnull, dflt_value, pk


# --------------------------------------------------------------------------
# Spreadsheet formula guard
# --------------------------------------------------------------------------

def _needs_guard(value):
    """True if a spreadsheet could read ``value`` as a formula.

    Covers trigger characters after leading whitespace/newlines and a
    leading tab/carriage return/newline. A leading quote needs guarding
    when the remainder would need guarding, so import can tell a guard
    quote apart from a genuine leading quote.
    """
    if not value:
        return False
    if value[0] in ("\t", "\r", "\n"):
        return True
    stripped = value.lstrip(" \t\r\n\v\f")
    if stripped and stripped[0] in _FORMULA_TRIGGERS:
        return True
    if value[0] == "'" and len(value) > 1:
        return value[1] == "'" or _needs_guard(value[1:])
    return False


def _guard_cell(value):
    """Prefix a text cell that a spreadsheet could read as a formula."""
    if not isinstance(value, str) or not value:
        return value
    return "'" + value if _needs_guard(value) else value


def _unguard_cell(value):
    """Remove one export guard quote, mirroring :func:`_guard_cell`."""
    if len(value) > 1 and value[0] == "'" and _needs_guard(value[1:]):
        return value[1:]
    return value


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def export_csv(store, table):
    """Return ``table`` as CSV text (header plus rows, ordered by id)."""
    _check_table(table)
    with store.read_snapshot():
        columns = [col["name"] for col in _columns(store, table)]
        order = "key" if table == "settings" else "id"
        rows = _rows(store, f'SELECT * FROM "{table}" ORDER BY "{order}"')

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(
            [
                "" if row[name] is None else _guard_cell(row[name])
                for name in columns
            ]
        )
    return buffer.getvalue()


def export_all(store):
    """Return ``{table: csv_text}`` for every table, in FK-safe order.

    All tables are read in one snapshot so a concurrent writer cannot
    tear the backup across tables.
    """
    with store.read_snapshot():
        return {table: export_csv(store, table) for table in TABLES}


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def _convert_cell(raw, column, table):
    name = column["name"]
    declared = (column["type"] or "").upper()
    is_int = "INT" in declared
    if raw == "":
        if not column["notnull"] and not column["pk"]:
            return None
        if is_int:
            raise ValidationError(
                f"{table}.{name}: empty value for required integer column"
            )
        return ""
    value = _unguard_cell(raw)
    if is_int:
        if not _INT_RE.match(value):
            raise ValidationError(
                f"{table}.{name}: expected an integer, got {raw!r}"
            )
        if len(value.lstrip("-")) > 18:
            raise ValidationError(
                f"{table}.{name}: integer has too many digits"
            )
        number = int(value)
        if not _INT64_MIN <= number <= _INT64_MAX:
            raise ValidationError(
                f"{table}.{name}: integer is outside the int64 range"
            )
        return number
    return value


def _parse_csv(store, table, text):
    """Validate ``text`` against the table shape; return converted rows."""
    if not isinstance(text, str):
        raise ValidationError("CSV input must be text")
    text = text.removeprefix("\ufeff")  # tolerate a UTF-8 BOM from Excel
    columns = _columns(store, table)
    names = [col["name"] for col in columns]

    try:
        records = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ValidationError(f"invalid CSV for {table}: {exc}") from exc
    records = [record for record in records if record != []]
    if not records:
        raise ValidationError(f"CSV for {table} is empty; header row required")
    header, body = records[0], records[1:]
    if header != names:
        raise ValidationError(
            f"CSV header for {table} must be exactly: {','.join(names)}"
        )

    rows = []
    for line_number, record in enumerate(body, start=2):
        if len(record) != len(names):
            raise ValidationError(
                f"{table} line {line_number}: expected {len(names)} "
                f"fields, got {len(record)}"
            )
        rows.append(
            {
                name: _convert_cell(raw, column, table)
                for raw, column, name in zip(record, columns, names)
            }
        )
    return names, rows


def _insert_rows(store, table, names, rows):
    placeholders = ", ".join("?" for _ in names)
    column_list = ", ".join(f'"{name}"' for name in names)
    verb = "INSERT OR REPLACE" if table == "settings" else "INSERT"
    sql = f'{verb} INTO "{table}" ({column_list}) VALUES ({placeholders})'
    try:
        for row in rows:
            store.execute(sql, tuple(row[name] for name in names))
    except sqlite3.Error as exc:
        raise ValidationError(f"import into {table} failed: {exc}") from exc
    return len(rows)


# --------------------------------------------------------------------------
# Domain validation of imported rows
# --------------------------------------------------------------------------

def _fail(table, row, message):
    ident = row.get("key") if table == "settings" else row.get("id")
    raise ValidationError(f"{table} (id={ident}): {message}")


def _check(table, row, condition, message):
    if not condition:
        _fail(table, row, message)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _int_range(table, row, field, minimum, maximum):
    value = row.get(field)
    _check(table, row, _is_int(value) and minimum <= value <= maximum,
           f"{field} must be an integer between {minimum} and {maximum}")
    return value


def _bool01(table, row, field):
    return _int_range(table, row, field, 0, 1)


def _nonempty(table, row, field):
    value = row.get(field)
    _check(table, row, isinstance(value, str) and value.strip() != "",
           f"{field} is required")
    return value


def _date(table, row, field, *, required=True):
    value = row.get(field)
    if value == "" or value is None:
        _check(table, row, not required, f"{field} is required")
        return ""
    try:
        return domain.validate_date(value, field)
    except ValidationError as exc:
        _fail(table, row, str(exc))


def _time(table, row, field):
    value = row.get(field)
    try:
        return domain.validate_time(value, field, allow_empty=True)
    except ValidationError as exc:
        _fail(table, row, str(exc))


def _choice(table, row, field, choices):
    value = row.get(field)
    _check(table, row, value in choices,
           f"{field} must be one of: {', '.join(repr(c) for c in choices)}")
    return value


def _email(table, row, field="email"):
    try:
        domain.validate_email(row.get(field) or "", field)
    except ValidationError as exc:
        _fail(table, row, str(exc))


def _optional_id(table, row, field):
    value = row.get(field)
    if value is not None:
        _check(table, row, _is_int(value) and value > 0,
               f"{field} must be a positive integer or empty")
    return value


def _validate_row(table, row):
    """Row-level domain rules for one imported row (no cross checks)."""
    if table == "settings":
        # Canonicalize through the same rules as services.update_setting.
        try:
            row["value"] = validate_setting_value(row.get("key"),
                                                  row.get("value"))
        except ValidationError as exc:
            _fail(table, row, str(exc))
        return
    _check(table, row, _is_int(row.get("id")) and row["id"] > 0,
           "id must be a positive integer")

    if table == "groups":
        _nonempty(table, row, "name")
        age_min = _int_range(table, row, "age_min_months", 0, 240)
        _int_range(table, row, "age_max_months", age_min, 240)
        _int_range(table, row, "capacity", 1, 10000)
        _int_range(table, row, "ratio_children_per_staff", 1, 1000)
        _bool01(table, row, "active")
    elif table == "staff":
        _nonempty(table, row, "full_name")
        _choice(table, row, "role", domain.STAFF_ROLES)
        _email(table, row)
        _date(table, row, "certification_expiry", required=False)
        _bool01(table, row, "active")
    elif table == "guardians":
        _nonempty(table, row, "full_name")
        _email(table, row)
    elif table == "tuition_plans":
        _nonempty(table, row, "name")
        _int_range(table, row, "monthly_cents", 0, domain.MAX_CENTS)
        _int_range(table, row, "registration_cents", 0, domain.MAX_CENTS)
        _int_range(table, row, "sibling_discount_bp", 0, 10000)
        _bool01(table, row, "active")
    elif table == "children":
        _nonempty(table, row, "first_name")
        _nonempty(table, row, "last_name")
        dob = _date(table, row, "date_of_birth")
        _choice(table, row, "status", domain.CHILD_STATUSES)
        enrollment = _date(table, row, "enrollment_date", required=False)
        if enrollment:
            _check(table, row, enrollment >= dob,
                   "enrollment_date must not be before date_of_birth")
        _optional_id(table, row, "group_id")
        if row["status"] == "enrolled":
            _check(table, row, row.get("group_id") is not None,
                   "enrolled children require a group")
    elif table in ("group_staff", "child_plans"):
        start = _date(table, row, "start_date")
        end = _date(table, row, "end_date", required=False)
        if end:
            _check(table, row, end >= start,
                   "end_date must not be before start_date")
    elif table == "child_guardians":
        _bool01(table, row, "is_primary")
        _bool01(table, row, "can_pickup")
        _int_range(table, row, "emergency_order", 0, 1000)
    elif table == "attendance":
        _date(table, row, "attendance_date")
        status = _choice(table, row, "status", domain.ATTENDANCE_STATUSES)
        check_in = _time(table, row, "check_in")
        check_out = _time(table, row, "check_out")
        _optional_id(table, row, "picked_up_by_guardian_id")
        pickup = row.get("picked_up_by_guardian_id")
        if status == "present":
            _check(table, row, bool(check_in),
                   "check_in is required for present attendance")
            _check(table, row, not check_out and pickup is None,
                   "present attendance must not have check_out or pickup")
        elif status == "checked_out":
            _check(table, row, bool(check_in) and bool(check_out),
                   "checked_out attendance requires check_in and check_out")
            _check(table, row,
                   domain.minutes_between(check_in, check_out) > 0,
                   "check_out must be after check_in")
            _check(table, row, pickup is not None,
                   "checked_out attendance requires a pickup guardian")
        else:  # absent / sick / vacation
            _check(table, row, not check_in and not check_out
                   and pickup is None,
                   f"{status} attendance must not have check_in, "
                   "check_out or pickup")
    elif table == "charges":
        _validate_charge_row(row)
    elif table == "payments":
        _date(table, row, "payment_date")
        _int_range(table, row, "amount_cents", 1, domain.MAX_CENTS)
        _choice(table, row, "method", domain.PAYMENT_METHODS)
        _bool01(table, row, "voided")
    elif table == "waitlist":
        _optional_id(table, row, "desired_group_id")
        _date(table, row, "applied_date")
        _int_range(table, row, "priority", 0, 100000)
        status = _choice(table, row, "status", domain.WAITLIST_STATUSES)
        offer = _date(table, row, "offer_expires", required=False)
        if status == "offered":
            _check(table, row, bool(offer),
                   "offered waitlist entries require offer_expires")
    elif table == "incidents":
        _date(table, row, "incident_date")
        _time(table, row, "incident_time")
        _choice(table, row, "incident_type", domain.INCIDENT_TYPES)
        _choice(table, row, "severity", domain.SEVERITIES)
        _nonempty(table, row, "description")
        _bool01(table, row, "guardian_notified")
        _optional_id(table, row, "reported_by_staff_id")
    elif table == "documents":
        _choice(table, row, "document_type", domain.DOCUMENT_TYPES)
        _nonempty(table, row, "title")
        issued = _date(table, row, "issued_date", required=False)
        expiry = _date(table, row, "expiry_date", required=False)
        if issued and expiry:
            _check(table, row, expiry >= issued,
                   "expiry_date must not be before issued_date")
    elif table == "daily_notes":
        _date(table, row, "note_date")
        _int_range(table, row, "nap_minutes", 0, 1440)
        _choice(table, row, "meal_quality", domain.MEAL_QUALITIES)
        _choice(table, row, "mood", domain.MOODS)


def _validate_charge_row(row):
    table = "charges"
    kind = _choice(table, row, "kind", domain.CHARGE_KINDS)
    _nonempty(table, row, "description")
    amount = _int_range(table, row, "amount_cents", 0, domain.MAX_CENTS)
    discount = _int_range(table, row, "discount_cents", 0, domain.MAX_CENTS)
    tax = _int_range(table, row, "tax_cents", 0, domain.MAX_CENTS)
    total = _int_range(table, row, "total_cents", 0, 2 * domain.MAX_CENTS)
    paid = _int_range(table, row, "paid_cents", 0, 2 * domain.MAX_CENTS)
    _date(table, row, "due_date")
    period = row.get("period") or ""
    if kind == "tuition":
        _check(table, row, bool(period),
               "period is required for tuition charges")
    if period:
        try:
            domain.validate_period(period, "period")
        except ValidationError as exc:
            _fail(table, row, str(exc))
    _check(table, row, discount <= amount,
           "discount_cents must not exceed amount_cents")
    _check(table, row, total == amount - discount + tax,
           "total_cents must equal amount_cents - discount_cents + tax_cents")
    _check(table, row, paid <= total,
           "paid_cents must not exceed total_cents")
    status = _choice(table, row, "status", domain.CHARGE_STATUSES)
    if status == "voided":
        _check(table, row, paid == 0,
               "a voided charge must have paid_cents = 0")
        return
    if paid == total:  # includes zero-total charges
        expected = "paid"
    elif paid > 0:
        expected = "partially_paid"
    else:
        expected = "open"
    _check(table, row, status == expected,
           f"status {status!r} is inconsistent with paid_cents={paid} "
           f"and total_cents={total} (expected {expected!r})")


def _validate_import(store, imported, replaced):
    """Validate imported rows against the effective post-import state.

    ``imported`` maps table -> list of row dicts; ``replaced`` is the
    set of tables whose existing contents are being replaced
    (``import_all``; settings always merges and is never replaced).
    Must be called inside ``store.transaction()`` before writing.
    """
    existing = {
        table: _rows(store, f'SELECT * FROM "{table}"') for table in TABLES
    }
    effective = {}
    for table in TABLES:
        if table in imported and table in replaced:
            effective[table] = list(imported[table])
        elif table in imported and table == "settings":
            merged = {row["key"]: row for row in existing[table]}
            for row in imported[table]:
                merged[row["key"]] = row
            effective[table] = list(merged.values())
        elif table in imported:
            effective[table] = existing[table] + list(imported[table])
        else:
            effective[table] = existing[table]

    # Row-level rules and duplicate ids/keys within the import.
    for table, rows in imported.items():
        seen = set()
        for row in rows:
            _validate_row(table, row)
            ident = row.get("key") if table == "settings" else row.get("id")
            if ident in seen:
                _fail(table, row, "duplicate id/key in import")
            seen.add(ident)
        if table != "settings" and table not in replaced:
            existing_ids = {row["id"] for row in existing[table]}
            for row in rows:
                if row["id"] in existing_ids:
                    _fail(table, row, "id already exists")

    # Foreign keys: imported rows always; effective rows of a table
    # whose parent table is being replaced.
    parent_ids = {
        table: {row["id"] for row in effective[table]}
        for table in TABLES if table != "settings"
    }
    for table, fks in _FOREIGN_KEYS.items():
        if table in imported:
            rows_to_check = list(imported[table])
        else:
            rows_to_check = []
        if any(parent in replaced for _col, parent, _null in fks):
            rows_to_check = list(effective[table])
        for row in rows_to_check:
            for column, parent, nullable in fks:
                value = row.get(column)
                if value is None:
                    _check(table, row, nullable,
                           f"{column} is required")
                    continue
                _check(table, row,
                       _is_int(value) and value in parent_ids[parent],
                       f"{column}={value} does not reference an existing "
                       f"{parent} row")

    _validate_children_groups(imported, replaced, effective)
    _validate_primary_guardians(imported, replaced, effective)
    _validate_attendance_pickup(imported, replaced, effective)
    _validate_charges_payments(imported, replaced, effective)
    _validate_overlaps(imported, replaced, effective)


def _validate_children_groups(imported, replaced, effective):
    if "children" not in imported and "groups" not in imported:
        return
    groups = {row["id"]: row for row in effective["groups"]}
    children = effective["children"]

    # Age bounds: imported children, plus (when groups are replaced)
    # every effective child, since group bounds may have changed.
    if "groups" in replaced or "children" in replaced:
        age_scope = children
    else:
        age_scope = imported.get("children", [])
    for child in age_scope:
        group_id = child.get("group_id")
        enrollment = child.get("enrollment_date") or ""
        if group_id is None or not enrollment:
            continue
        group = groups.get(group_id)
        if group is None:
            continue  # FK check already reported it
        try:
            age = domain.age_months(child.get("date_of_birth"), enrollment)
        except ValidationError as exc:
            _fail("children", child, str(exc))
        _check("children", child,
               group["age_min_months"] <= age <= group["age_max_months"],
               f"child age {age} months on enrollment_date is outside "
               f"the group range {group['age_min_months']}-"
               f"{group['age_max_months']} months")

    # Capacity: total effective enrolled per affected group.
    if "groups" in replaced or "children" in replaced:
        capacity_scope = set(groups)
    else:
        capacity_scope = {
            child["group_id"] for child in imported.get("children", [])
            if child.get("status") == "enrolled"
            and child.get("group_id") is not None
        }
    enrolled_counts = {}
    for child in children:
        if child.get("status") == "enrolled" and child.get("group_id"):
            gid = child["group_id"]
            enrolled_counts[gid] = enrolled_counts.get(gid, 0) + 1
    for gid in capacity_scope:
        group = groups.get(gid)
        if group is None:
            continue
        _check("groups", group,
               enrolled_counts.get(gid, 0) <= group["capacity"],
               f"group capacity {group['capacity']} exceeded by "
               f"{enrolled_counts.get(gid, 0)} enrolled children")


def _validate_primary_guardians(imported, replaced, effective):
    if "child_guardians" not in imported:
        return
    if "child_guardians" in replaced:
        scope = {row["child_id"] for row in effective["child_guardians"]}
    else:
        scope = {row["child_id"] for row in imported["child_guardians"]}
    primary_counts = {}
    for row in effective["child_guardians"]:
        if row.get("is_primary") == 1 and row["child_id"] in scope:
            cid = row["child_id"]
            primary_counts[cid] = primary_counts.get(cid, 0) + 1
    for cid, count in primary_counts.items():
        if count > 1:
            raise ValidationError(
                f"child_guardians: child {cid} has {count} primary "
                "guardians; at most one is allowed")


def _validate_attendance_pickup(imported, replaced, effective):
    if "attendance" in imported:
        scope = list(imported["attendance"])
    elif "child_guardians" in replaced:
        # Replacing links can revoke a pickup authorization that an
        # existing checked-out row relies on.
        scope = list(effective["attendance"])
    else:
        return
    links = {}
    for row in effective["child_guardians"]:
        key = (row["child_id"], row["guardian_id"])
        links[key] = max(links.get(key, 0), row.get("can_pickup") or 0)
    for row in scope:
        if row.get("status") != "checked_out":
            continue
        pickup = row.get("picked_up_by_guardian_id")
        _check("attendance", row, pickup is not None,
               "checked_out attendance requires a pickup guardian")
        _check("attendance", row,
               links.get((row["child_id"], pickup)) == 1,
               "pickup guardian is not linked to this child with "
               "can_pickup=1")


def _validate_charges_payments(imported, replaced, effective):
    if "charges" not in imported and "payments" not in imported:
        return
    charges = {row["id"]: row for row in effective["charges"]}
    if "charges" in replaced or "payments" in replaced:
        scope = set(charges)
    else:
        scope = {row["id"] for row in imported.get("charges", [])}
        scope |= {row["charge_id"] for row in imported.get("payments", [])}
    paid_sums = {}
    for payment in effective["payments"]:
        if not payment.get("voided"):
            cid = payment["charge_id"]
            paid_sums[cid] = paid_sums.get(cid, 0) + payment["amount_cents"]
    for cid in scope:
        charge = charges.get(cid)
        if charge is None:
            continue  # FK check already reported it
        if cid not in {row["id"] for row in imported.get("charges", [])}:
            _validate_charge_row(charge)
        _check("charges", charge,
               paid_sums.get(cid, 0) == charge["paid_cents"],
               f"non-voided payments sum to {paid_sums.get(cid, 0)} "
               f"but paid_cents is {charge['paid_cents']}")


def _validate_overlaps(imported, replaced, effective):
    """No overlapping plan/staff assignments (services-layer rule)."""
    specs = (
        ("child_plans", lambda r: (r["child_id"],)),
        ("group_staff", lambda r: (r["group_id"], r["staff_id"])),
    )
    for table, key_of in specs:
        if table not in imported:
            continue
        rows = effective[table]
        imported_ids = {row["id"] for row in imported[table]}
        for index, first in enumerate(rows):
            for second in rows[index + 1:]:
                if key_of(first) != key_of(second):
                    continue
                if table not in replaced and not (
                        first["id"] in imported_ids
                        or second["id"] in imported_ids):
                    continue
                if not first.get("start_date") or not second.get("start_date"):
                    continue
                first_end = first.get("end_date") or "9999-12-31"
                second_end = second.get("end_date") or "9999-12-31"
                if (first["start_date"] <= second_end
                        and second["start_date"] <= first_end):
                    _fail(table, second,
                          "assignment overlaps an existing assignment")


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

def import_csv(store, table, text):
    """Insert one CSV document into ``table`` atomically; return count.

    Explicit ids are preserved. Imported rows are domain-validated
    against the existing database state (see module docstring); any
    validation, constraint, or foreign key error rolls the whole
    import back and raises :class:`ValidationError`. ``settings`` rows
    replace existing keys; every other table is insert-only.
    """
    _check_table(table)
    names, rows = _parse_csv(store, table, text)
    with store.transaction():
        _validate_import(store, {table: rows}, replaced=set())
        return _insert_rows(store, table, names, rows)


def import_all(store, mapping):
    """Restore a mapping of ``{table: csv_text}`` in one transaction.

    Tables present in ``mapping`` have their current contents replaced,
    except ``settings``, which merges by key so defaults/other keys are
    never wiped. Tables absent from the mapping are left untouched.
    All documents are parsed and domain-validated against the
    effective post-import state before anything is written, and any
    error rolls the entire restore back.
    """
    if not isinstance(mapping, dict):
        raise ValidationError("import_all expects a dict of table to CSV text")
    for table in mapping:
        _check_table(table)

    parsed = {table: _parse_csv(store, table, mapping[table])
              for table in mapping}
    imported = {table: rows for table, (_names, rows) in parsed.items()}
    replaced = {table for table in mapping if table != "settings"}
    counts = {}
    with store.transaction():
        _validate_import(store, imported, replaced)
        try:
            for table in reversed(TABLES):
                if table in replaced:
                    store.execute(f'DELETE FROM "{table}"')
        except sqlite3.Error as exc:
            raise ValidationError(f"import_all failed: {exc}") from exc
        for table in TABLES:
            if table in parsed:
                names, rows = parsed[table]
                counts[table] = _insert_rows(store, table, names, rows)
    return counts
