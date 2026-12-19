"""Business services for ChildcareDesk Pro.

Every public function takes ``store`` first, validates input through
:mod:`childcaredesk.domain`, runs inside ``store.transaction()``, and
returns plain dicts (or lists of dicts). Missing ids raise
``NotFoundError``; rule conflicts raise ``ConflictError``; malformed
input raises ``ValidationError`` (via the domain validators).

Money is integer cents everywhere. Money inputs are decimal strings
parsed with ``domain.parse_money_to_cents``.
"""

from __future__ import annotations

import sqlite3

from . import domain
from .errors import ConflictError, NotFoundError, ValidationError

__all__ = [
    "get_settings", "update_setting",
    "create_group", "list_groups", "get_group", "set_group_active",
    "create_staff", "list_staff", "get_staff", "set_staff_active",
    "create_guardian", "list_guardians", "get_guardian",
    "create_tuition_plan", "list_tuition_plans", "get_tuition_plan",
    "set_tuition_plan_active",
    "assign_staff", "list_group_staff", "end_staff_assignment",
    "create_child", "list_children", "get_child",
    "link_guardian", "update_guardian_link", "list_child_guardians",
    "enroll_child", "withdraw_child", "assign_plan", "list_child_plans",
    "record_attendance", "check_out", "list_attendance",
    "late_pickup_minutes", "create_late_fee_charge",
    "create_charge", "generate_monthly_tuition", "record_payment",
    "void_payment", "void_charge", "list_charges", "get_charge",
    "list_payments",
    "add_to_waitlist", "list_waitlist", "offer_waitlist_place",
    "decline_waitlist", "expire_offers", "promote_from_waitlist",
    "record_incident", "list_incidents",
    "add_document", "list_documents",
    "record_daily_note", "list_daily_notes",
    "load_demo",
]

SETTING_KEYS = (
    "center_name", "currency", "tax_bp", "closing_time",
    "late_grace_minutes", "late_fee_per_15min_cents", "document_warn_days",
)

_INFINITY_DATE = "9999-12-31"


# --------------------------------------------------------------------------
# Small internal helpers
# --------------------------------------------------------------------------

def _dict(row):
    """Convert a sqlite3.Row / dict / None to a plain dict / None."""
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    return dict(row)  # sqlite3.Row supports dict(row)


def _dicts(rows):
    return [_dict(row) for row in (rows or [])]


def _one(store, sql, params=()):
    return _dict(store.one(sql, tuple(params)))


def _all(store, sql, params=()):
    return _dicts(store.all(sql, tuple(params)))


def _execute(store, sql, params=()):
    return store.execute(sql, tuple(params))


def _insert(store, sql, params=()):
    """Insert a row and return its new id."""
    cursor = _execute(store, sql, params)
    lastrowid = getattr(cursor, "lastrowid", None)
    if lastrowid:
        return int(lastrowid)
    row = _one(store, "SELECT last_insert_rowid() AS id")
    return int(row["id"])


def _id(value, field):
    """Validate a positive integer id (digit strings accepted)."""
    return domain.validate_int(value, field, minimum=1, maximum=10 ** 12)


def _optional_id(value, field):
    if value is None or value == "":
        return None
    return _id(value, field)


def _text(value, field, *, required=True, max_len=200):
    return domain.validate_text(value, field, required=required, max_len=max_len)


def _notes(value):
    return _text(value, "notes", required=False, max_len=2000)


def _optional_date(value, field):
    if value is None or value == "":
        return ""
    return domain.validate_date(value, field)


def _require(store, table, row_id, label):
    """Fetch a row by id from ``table`` or raise NotFoundError."""
    row = _one(store, f'SELECT * FROM "{table}" WHERE id = ?', (row_id,))
    if row is None:
        raise NotFoundError(f"{label} {row_id} not found")
    return row


def _setting_int(settings, key, default=0):
    try:
        return int(str(settings.get(key, default)).strip())
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

def get_settings(store):
    """Return all settings as a plain dict of strings."""
    with store.transaction():
        rows = _all(store, "SELECT key, value FROM settings ORDER BY key")
    return {row["key"]: row["value"] for row in rows}


def validate_setting_value(key, value):
    """Return the canonical stored string for a known setting.

    Shared by :func:`update_setting` and CSV import so imported
    settings obey exactly the same rules. Raises ValidationError for
    an unknown key or an invalid value.
    """
    key = _text(key, "key", max_len=100)
    if key not in SETTING_KEYS:
        raise ValidationError(f"unknown setting: {key}")
    if key == "tax_bp":
        return str(domain.validate_int(value, "tax_bp", minimum=0, maximum=10000))
    if key == "closing_time":
        return domain.validate_time(value, "closing_time")
    if key == "late_grace_minutes":
        return str(domain.validate_int(
            value, "late_grace_minutes", minimum=0, maximum=240))
    if key == "late_fee_per_15min_cents":
        return str(_parse_late_fee(value))
    if key == "document_warn_days":
        return str(domain.validate_int(
            value, "document_warn_days", minimum=0, maximum=365))
    if key == "center_name":
        return _text(value, "center_name", max_len=200)
    # currency
    return _text(value, "currency", max_len=20)


def update_setting(store, key, value):
    """Validate and store one known setting; return all settings."""
    stored = validate_setting_value(key, value)
    key = _text(key, "key", max_len=100)
    with store.transaction():
        _execute(
            store,
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, stored),
        )
        rows = _all(store, "SELECT key, value FROM settings ORDER BY key")
    return {row["key"]: row["value"] for row in rows}


def _parse_late_fee(value):
    """Accept a money string ('5.00') or a cents integer/string ('500')."""
    if isinstance(value, bool):
        raise ValidationError("late_fee_per_15min_cents must be a money amount")
    if isinstance(value, int):
        if value < 0 or value > domain.MAX_CENTS:
            raise ValidationError("late_fee_per_15min_cents is out of range")
        return value
    if isinstance(value, str) and "." in value.strip():
        return domain.parse_money_to_cents(value.strip())
    return domain.validate_int(
        value, "late_fee_per_15min_cents", minimum=0, maximum=domain.MAX_CENTS)


# --------------------------------------------------------------------------
# Groups
# --------------------------------------------------------------------------

def create_group(store, name, age_min_months, age_max_months, capacity,
                 ratio_children_per_staff=8, notes=""):
    name = _text(name, "name")
    age_min = domain.validate_int(
        age_min_months, "age_min_months", minimum=0, maximum=240)
    age_max = domain.validate_int(
        age_max_months, "age_max_months", minimum=age_min, maximum=240)
    capacity = domain.validate_int(capacity, "capacity", minimum=1, maximum=10000)
    ratio = domain.validate_int(
        ratio_children_per_staff, "ratio_children_per_staff",
        minimum=1, maximum=1000)
    notes = _notes(notes)
    with store.transaction():
        existing = _one(
            store, 'SELECT id FROM "groups" WHERE name = ? COLLATE NOCASE', (name,))
        if existing is not None:
            raise ConflictError(f"a group named {name!r} already exists")
        try:
            group_id = _insert(
                store,
                'INSERT INTO "groups" (name, age_min_months, age_max_months, '
                "capacity, ratio_children_per_staff, active, notes) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                (name, age_min, age_max, capacity, ratio, notes),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"a group named {name!r} already exists") from exc
        return _group_row(store, group_id)


def _group_row(store, group_id):
    row = _one(store, 'SELECT * FROM "groups" WHERE id = ?', (group_id,))
    if row is None:
        raise NotFoundError(f"group {group_id} not found")
    enrolled = _one(
        store,
        "SELECT COUNT(*) AS n FROM children "
        "WHERE group_id = ? AND status = 'enrolled'",
        (group_id,),
    )
    row["enrolled"] = int(enrolled["n"]) if enrolled else 0
    return row


def list_groups(store, active_only=False):
    active_only = domain.validate_bool(active_only, "active_only")
    sql = (
        'SELECT g.*, (SELECT COUNT(*) FROM children c '
        "WHERE c.group_id = g.id AND c.status = 'enrolled') AS enrolled "
        'FROM "groups" g'
    )
    if active_only:
        sql += " WHERE g.active = 1"
    sql += " ORDER BY g.name COLLATE NOCASE, g.id"
    with store.transaction():
        return _all(store, sql)


def get_group(store, group_id):
    group_id = _id(group_id, "group_id")
    with store.transaction():
        return _group_row(store, group_id)


def set_group_active(store, group_id, active):
    group_id = _id(group_id, "group_id")
    active = domain.validate_bool(active, "active")
    with store.transaction():
        _require(store, "groups", group_id, "group")
        _execute(store, 'UPDATE "groups" SET active = ? WHERE id = ?',
                 (active, group_id))
        return _group_row(store, group_id)


# --------------------------------------------------------------------------
# Staff
# --------------------------------------------------------------------------

def create_staff(store, full_name, role="assistant", email="", phone="",
                 certification_expiry="", notes=""):
    full_name = _text(full_name, "full_name")
    role = domain.validate_choice(role, domain.STAFF_ROLES, "role")
    email = domain.validate_email(email)
    phone = _text(phone, "phone", required=False, max_len=50)
    certification_expiry = _optional_date(
        certification_expiry, "certification_expiry")
    notes = _notes(notes)
    with store.transaction():
        staff_id = _insert(
            store,
            "INSERT INTO staff (full_name, role, email, phone, "
            "certification_expiry, active, notes) VALUES (?, ?, ?, ?, ?, 1, ?)",
            (full_name, role, email, phone, certification_expiry, notes),
        )
        return _require(store, "staff", staff_id, "staff member")


def list_staff(store, active_only=False):
    active_only = domain.validate_bool(active_only, "active_only")
    sql = "SELECT * FROM staff"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY full_name COLLATE NOCASE, id"
    with store.transaction():
        return _all(store, sql)


def get_staff(store, staff_id):
    staff_id = _id(staff_id, "staff_id")
    with store.transaction():
        return _require(store, "staff", staff_id, "staff member")


def set_staff_active(store, staff_id, active):
    staff_id = _id(staff_id, "staff_id")
    active = domain.validate_bool(active, "active")
    with store.transaction():
        _require(store, "staff", staff_id, "staff member")
        _execute(store, "UPDATE staff SET active = ? WHERE id = ?",
                 (active, staff_id))
        return _require(store, "staff", staff_id, "staff member")


# --------------------------------------------------------------------------
# Guardians
# --------------------------------------------------------------------------

def create_guardian(store, full_name, email="", phone="", notes=""):
    full_name = _text(full_name, "full_name")
    email = domain.validate_email(email)
    phone = _text(phone, "phone", required=False, max_len=50)
    notes = _notes(notes)
    with store.transaction():
        guardian_id = _insert(
            store,
            "INSERT INTO guardians (full_name, email, phone, notes) "
            "VALUES (?, ?, ?, ?)",
            (full_name, email, phone, notes),
        )
        return _require(store, "guardians", guardian_id, "guardian")


def list_guardians(store):
    with store.transaction():
        return _all(
            store, "SELECT * FROM guardians ORDER BY full_name COLLATE NOCASE, id")


def get_guardian(store, guardian_id):
    guardian_id = _id(guardian_id, "guardian_id")
    with store.transaction():
        return _require(store, "guardians", guardian_id, "guardian")


# --------------------------------------------------------------------------
# Tuition plans
# --------------------------------------------------------------------------

def create_tuition_plan(store, name, monthly, registration="0",
                        sibling_discount_bp=0, notes=""):
    """Create a plan; ``monthly`` and ``registration`` are money strings."""
    name = _text(name, "name")
    monthly_cents = domain.parse_money_to_cents(monthly)
    registration_cents = domain.parse_money_to_cents(registration)
    sibling_discount_bp = domain.validate_int(
        sibling_discount_bp, "sibling_discount_bp", minimum=0, maximum=10000)
    notes = _notes(notes)
    with store.transaction():
        existing = _one(
            store,
            "SELECT id FROM tuition_plans WHERE name = ? COLLATE NOCASE",
            (name,),
        )
        if existing is not None:
            raise ConflictError(f"a tuition plan named {name!r} already exists")
        try:
            plan_id = _insert(
                store,
                "INSERT INTO tuition_plans (name, monthly_cents, "
                "registration_cents, sibling_discount_bp, active, notes) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (name, monthly_cents, registration_cents,
                 sibling_discount_bp, notes),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                f"a tuition plan named {name!r} already exists") from exc
        return _require(store, "tuition_plans", plan_id, "tuition plan")


def list_tuition_plans(store, active_only=False):
    active_only = domain.validate_bool(active_only, "active_only")
    sql = "SELECT * FROM tuition_plans"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY name COLLATE NOCASE, id"
    with store.transaction():
        return _all(store, sql)


def get_tuition_plan(store, plan_id):
    plan_id = _id(plan_id, "plan_id")
    with store.transaction():
        return _require(store, "tuition_plans", plan_id, "tuition plan")


def set_tuition_plan_active(store, plan_id, active):
    plan_id = _id(plan_id, "plan_id")
    active = domain.validate_bool(active, "active")
    with store.transaction():
        _require(store, "tuition_plans", plan_id, "tuition plan")
        _execute(store, "UPDATE tuition_plans SET active = ? WHERE id = ?",
                 (active, plan_id))
        return _require(store, "tuition_plans", plan_id, "tuition plan")


# --------------------------------------------------------------------------
# Staff assignments
# --------------------------------------------------------------------------

def _check_overlap(store, table, where_sql, where_params, start_date, end_date,
                   label):
    """Raise ConflictError if an existing row overlaps [start, end]."""
    new_end = end_date or _INFINITY_DATE
    rows = _all(
        store,
        f'SELECT id, start_date, end_date FROM "{table}" WHERE {where_sql}',
        where_params,
    )
    for row in rows:
        existing_end = row["end_date"] or _INFINITY_DATE
        if row["start_date"] <= new_end and start_date <= existing_end:
            raise ConflictError(label)


def assign_staff(store, group_id, staff_id, start_date, end_date=""):
    group_id = _id(group_id, "group_id")
    staff_id = _id(staff_id, "staff_id")
    start_date = domain.validate_date(start_date, "start_date")
    end_date = _optional_date(end_date, "end_date")
    if end_date and end_date < start_date:
        raise ValidationError("end_date must not be before start_date")
    with store.transaction():
        group = _require(store, "groups", group_id, "group")
        staff = _require(store, "staff", staff_id, "staff member")
        if not group["active"]:
            raise ConflictError("cannot assign staff to an inactive group")
        if not staff["active"]:
            raise ConflictError("cannot assign an inactive staff member")
        _check_overlap(
            store, "group_staff", "group_id = ? AND staff_id = ?",
            (group_id, staff_id), start_date, end_date,
            "staff member already has an overlapping assignment to this group",
        )
        assignment_id = _insert(
            store,
            "INSERT INTO group_staff (group_id, staff_id, start_date, end_date) "
            "VALUES (?, ?, ?, ?)",
            (group_id, staff_id, start_date, end_date),
        )
        return _group_staff_row(store, assignment_id)


def _group_staff_row(store, assignment_id):
    row = _one(
        store,
        "SELECT gs.*, g.name AS group_name, s.full_name AS staff_name "
        "FROM group_staff gs "
        'JOIN "groups" g ON g.id = gs.group_id '
        "JOIN staff s ON s.id = gs.staff_id WHERE gs.id = ?",
        (assignment_id,),
    )
    if row is None:
        raise NotFoundError(f"staff assignment {assignment_id} not found")
    return row


def list_group_staff(store, group_id=None, on_date=None):
    group_id = _optional_id(group_id, "group_id")
    on_date = _optional_date(on_date, "on_date") or None
    sql = (
        "SELECT gs.*, g.name AS group_name, s.full_name AS staff_name "
        "FROM group_staff gs "
        'JOIN "groups" g ON g.id = gs.group_id '
        "JOIN staff s ON s.id = gs.staff_id WHERE 1 = 1"
    )
    params = []
    if group_id is not None:
        sql += " AND gs.group_id = ?"
        params.append(group_id)
    if on_date is not None:
        sql += " AND gs.start_date <= ? AND (gs.end_date = '' OR gs.end_date >= ?)"
        params.extend([on_date, on_date])
    sql += " ORDER BY g.name COLLATE NOCASE, s.full_name COLLATE NOCASE, gs.id"
    with store.transaction():
        if group_id is not None:
            _require(store, "groups", group_id, "group")
        return _all(store, sql, params)


def end_staff_assignment(store, assignment_id, end_date):
    assignment_id = _id(assignment_id, "assignment_id")
    end_date = domain.validate_date(end_date, "end_date")
    with store.transaction():
        row = _require(store, "group_staff", assignment_id, "staff assignment")
        if row["end_date"]:
            raise ConflictError("staff assignment has already ended")
        if end_date < row["start_date"]:
            raise ValidationError("end_date must not be before start_date")
        _execute(store, "UPDATE group_staff SET end_date = ? WHERE id = ?",
                 (end_date, assignment_id))
        return _group_staff_row(store, assignment_id)


# --------------------------------------------------------------------------
# Children and guardians
# --------------------------------------------------------------------------

_CHILD_SELECT = (
    "SELECT c.*, g.name AS group_name, "
    "(c.first_name || ' ' || c.last_name) AS child_name "
    "FROM children c LEFT JOIN \"groups\" g ON g.id = c.group_id"
)


def create_child(store, first_name, last_name, date_of_birth, allergies="",
                 medical_notes="", notes=""):
    first_name = _text(first_name, "first_name", max_len=100)
    last_name = _text(last_name, "last_name", max_len=100)
    date_of_birth = domain.validate_date(date_of_birth, "date_of_birth")
    allergies = _text(allergies, "allergies", required=False, max_len=2000)
    medical_notes = _text(
        medical_notes, "medical_notes", required=False, max_len=2000)
    notes = _notes(notes)
    with store.transaction():
        child_id = _insert(
            store,
            "INSERT INTO children (first_name, last_name, date_of_birth, "
            "group_id, status, enrollment_date, allergies, medical_notes, notes) "
            "VALUES (?, ?, ?, NULL, 'waitlist', '', ?, ?, ?)",
            (first_name, last_name, date_of_birth, allergies, medical_notes, notes),
        )
        return _child_row(store, child_id)


def _child_row(store, child_id):
    row = _one(store, _CHILD_SELECT + " WHERE c.id = ?", (child_id,))
    if row is None:
        raise NotFoundError(f"child {child_id} not found")
    return row


def list_children(store, status=None, group_id=None):
    if status is not None and status != "":
        status = domain.validate_choice(status, domain.CHILD_STATUSES, "status")
    else:
        status = None
    group_id = _optional_id(group_id, "group_id")
    sql = _CHILD_SELECT + " WHERE 1 = 1"
    params = []
    if status is not None:
        sql += " AND c.status = ?"
        params.append(status)
    if group_id is not None:
        sql += " AND c.group_id = ?"
        params.append(group_id)
    sql += " ORDER BY c.last_name COLLATE NOCASE, c.first_name COLLATE NOCASE, c.id"
    with store.transaction():
        if group_id is not None:
            _require(store, "groups", group_id, "group")
        return _all(store, sql, params)


def get_child(store, child_id):
    child_id = _id(child_id, "child_id")
    with store.transaction():
        return _child_row(store, child_id)


def link_guardian(store, child_id, guardian_id, relationship="",
                  is_primary=False, can_pickup=True, emergency_order=0):
    child_id = _id(child_id, "child_id")
    guardian_id = _id(guardian_id, "guardian_id")
    relationship = _text(relationship, "relationship", required=False, max_len=100)
    is_primary = domain.validate_bool(is_primary, "is_primary")
    can_pickup = domain.validate_bool(can_pickup, "can_pickup")
    emergency_order = domain.validate_int(
        emergency_order, "emergency_order", minimum=0, maximum=1000)
    with store.transaction():
        _require(store, "children", child_id, "child")
        _require(store, "guardians", guardian_id, "guardian")
        existing = _one(
            store,
            "SELECT id FROM child_guardians WHERE child_id = ? AND guardian_id = ?",
            (child_id, guardian_id),
        )
        if existing is not None:
            raise ConflictError("guardian is already linked to this child")
        if is_primary:
            _execute(
                store,
                "UPDATE child_guardians SET is_primary = 0 WHERE child_id = ?",
                (child_id,),
            )
        try:
            link_id = _insert(
                store,
                "INSERT INTO child_guardians (child_id, guardian_id, relationship, "
                "is_primary, can_pickup, emergency_order) VALUES (?, ?, ?, ?, ?, ?)",
                (child_id, guardian_id, relationship, is_primary, can_pickup,
                 emergency_order),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                "guardian is already linked to this child") from exc
        return _child_guardian_row(store, link_id)


def update_guardian_link(store, child_id, guardian_id, relationship=None,
                         is_primary=None, can_pickup=None,
                         emergency_order=None):
    """Update fields of an existing child-guardian link.

    Only arguments that are not ``None`` are changed, so pickup
    authorization (``can_pickup``) can be revoked or granted without
    unlinking the guardian. Setting ``is_primary`` clears the primary
    flag on the child's other links, as in :func:`link_guardian`.
    """
    child_id = _id(child_id, "child_id")
    guardian_id = _id(guardian_id, "guardian_id")
    if relationship is not None:
        relationship = _text(
            relationship, "relationship", required=False, max_len=100)
    if is_primary is not None:
        is_primary = domain.validate_bool(is_primary, "is_primary")
    if can_pickup is not None:
        can_pickup = domain.validate_bool(can_pickup, "can_pickup")
    if emergency_order is not None:
        emergency_order = domain.validate_int(
            emergency_order, "emergency_order", minimum=0, maximum=1000)
    with store.transaction():
        _require(store, "children", child_id, "child")
        _require(store, "guardians", guardian_id, "guardian")
        link = _one(
            store,
            "SELECT id FROM child_guardians "
            "WHERE child_id = ? AND guardian_id = ?",
            (child_id, guardian_id),
        )
        if link is None:
            raise NotFoundError(
                "guardian is not linked to this child")
        if is_primary:
            _execute(
                store,
                "UPDATE child_guardians SET is_primary = 0 "
                "WHERE child_id = ? AND id != ?",
                (child_id, link["id"]),
            )
        updates = []
        params = []
        for column, value in (
            ("relationship", relationship),
            ("is_primary", is_primary),
            ("can_pickup", can_pickup),
            ("emergency_order", emergency_order),
        ):
            if value is not None:
                updates.append(f"{column} = ?")
                params.append(value)
        if updates:
            _execute(
                store,
                f"UPDATE child_guardians SET {', '.join(updates)} WHERE id = ?",
                tuple(params) + (link["id"],),
            )
        return _child_guardian_row(store, link["id"])


def _child_guardian_row(store, link_id):
    row = _one(
        store,
        "SELECT cg.*, g.full_name AS guardian_name, g.phone AS guardian_phone, "
        "g.email AS guardian_email FROM child_guardians cg "
        "JOIN guardians g ON g.id = cg.guardian_id WHERE cg.id = ?",
        (link_id,),
    )
    if row is None:
        raise NotFoundError(f"child-guardian link {link_id} not found")
    return row


def list_child_guardians(store, child_id):
    child_id = _id(child_id, "child_id")
    with store.transaction():
        _require(store, "children", child_id, "child")
        return _all(
            store,
            "SELECT cg.*, g.full_name AS guardian_name, "
            "g.phone AS guardian_phone, g.email AS guardian_email "
            "FROM child_guardians cg "
            "JOIN guardians g ON g.id = cg.guardian_id "
            "WHERE cg.child_id = ? "
            "ORDER BY cg.is_primary DESC, cg.emergency_order, cg.id",
            (child_id,),
        )


# --------------------------------------------------------------------------
# Enrollment and plans
# --------------------------------------------------------------------------

def enroll_child(store, child_id, group_id, enrollment_date, plan_id=None):
    """Enroll a waitlist/withdrawn child, enforcing age and capacity."""
    child_id = _id(child_id, "child_id")
    group_id = _id(group_id, "group_id")
    enrollment_date = domain.validate_date(enrollment_date, "enrollment_date")
    plan_id = _optional_id(plan_id, "plan_id")
    with store.transaction():
        child = _require(store, "children", child_id, "child")
        group = _require(store, "groups", group_id, "group")
        if child["status"] not in ("waitlist", "withdrawn"):
            raise ConflictError(
                f"child with status {child['status']!r} cannot be enrolled")
        if not group["active"]:
            raise ConflictError("cannot enroll into an inactive group")
        age = domain.age_months(child["date_of_birth"], enrollment_date)
        if age < group["age_min_months"] or age > group["age_max_months"]:
            raise ConflictError(
                f"child age {age} months is outside the group range "
                f"{group['age_min_months']}-{group['age_max_months']} months")
        enrolled = _one(
            store,
            "SELECT COUNT(*) AS n FROM children "
            "WHERE group_id = ? AND status = 'enrolled'",
            (group_id,),
        )
        if int(enrolled["n"]) >= int(group["capacity"]):
            raise ConflictError("group is at full capacity")
        _execute(
            store,
            "UPDATE children SET status = 'enrolled', group_id = ?, "
            "enrollment_date = ? WHERE id = ?",
            (group_id, enrollment_date, child_id),
        )
        if plan_id is not None:
            assign_plan(store, child_id, plan_id, enrollment_date)
        _execute(
            store,
            "UPDATE waitlist SET status = 'accepted' WHERE child_id = ? "
            "AND status IN ('waiting', 'offered')",
            (child_id,),
        )
        return _child_row(store, child_id)


def withdraw_child(store, child_id, status="withdrawn"):
    child_id = _id(child_id, "child_id")
    status = domain.validate_choice(
        status, ("withdrawn", "graduated"), "status")
    with store.transaction():
        child = _require(store, "children", child_id, "child")
        if child["status"] != "enrolled":
            raise ConflictError(
                f"only enrolled children can withdraw or graduate "
                f"(current status: {child['status']})")
        _execute(
            store,
            "UPDATE children SET status = ?, group_id = NULL WHERE id = ?",
            (status, child_id),
        )
        today = domain.today_iso()
        open_plans = _all(
            store,
            "SELECT id, start_date FROM child_plans "
            "WHERE child_id = ? AND end_date = ''",
            (child_id,),
        )
        for plan in open_plans:
            end_date = today if plan["start_date"] <= today else plan["start_date"]
            _execute(store, "UPDATE child_plans SET end_date = ? WHERE id = ?",
                     (end_date, plan["id"]))
        return _child_row(store, child_id)


def assign_plan(store, child_id, plan_id, start_date, end_date=""):
    child_id = _id(child_id, "child_id")
    plan_id = _id(plan_id, "plan_id")
    start_date = domain.validate_date(start_date, "start_date")
    end_date = _optional_date(end_date, "end_date")
    if end_date and end_date < start_date:
        raise ValidationError("end_date must not be before start_date")
    with store.transaction():
        _require(store, "children", child_id, "child")
        plan = _require(store, "tuition_plans", plan_id, "tuition plan")
        if not plan["active"]:
            raise ConflictError("cannot assign an inactive tuition plan")
        _check_overlap(
            store, "child_plans", "child_id = ?", (child_id,),
            start_date, end_date,
            "child already has an overlapping tuition plan assignment",
        )
        assignment_id = _insert(
            store,
            "INSERT INTO child_plans (child_id, plan_id, start_date, end_date) "
            "VALUES (?, ?, ?, ?)",
            (child_id, plan_id, start_date, end_date),
        )
        return _child_plan_row(store, assignment_id)


def _child_plan_row(store, assignment_id):
    row = _one(
        store,
        "SELECT cp.*, p.name AS plan_name, p.monthly_cents, "
        "p.registration_cents, p.sibling_discount_bp "
        "FROM child_plans cp JOIN tuition_plans p ON p.id = cp.plan_id "
        "WHERE cp.id = ?",
        (assignment_id,),
    )
    if row is None:
        raise NotFoundError(f"plan assignment {assignment_id} not found")
    return row


def list_child_plans(store, child_id):
    child_id = _id(child_id, "child_id")
    with store.transaction():
        _require(store, "children", child_id, "child")
        return _all(
            store,
            "SELECT cp.*, p.name AS plan_name, p.monthly_cents, "
            "p.registration_cents, p.sibling_discount_bp "
            "FROM child_plans cp JOIN tuition_plans p ON p.id = cp.plan_id "
            "WHERE cp.child_id = ? ORDER BY cp.start_date, cp.id",
            (child_id,),
        )


# --------------------------------------------------------------------------
# Attendance
# --------------------------------------------------------------------------

_ATTENDANCE_SELECT = (
    "SELECT a.*, (c.first_name || ' ' || c.last_name) AS child_name, "
    "c.group_id AS group_id, g.full_name AS picked_up_by_name "
    "FROM attendance a JOIN children c ON c.id = a.child_id "
    "LEFT JOIN guardians g ON g.id = a.picked_up_by_guardian_id"
)


def record_attendance(store, child_id, attendance_date, check_in="",
                      status="present", notes=""):
    child_id = _id(child_id, "child_id")
    attendance_date = domain.validate_date(attendance_date, "attendance_date")
    status = domain.validate_choice(
        status, domain.ATTENDANCE_STATUSES, "status")
    check_in = domain.validate_time(check_in, "check_in", allow_empty=True)
    notes = _notes(notes)
    if status == "present" and not check_in:
        raise ValidationError("check_in is required for present attendance")
    if status in ("absent", "sick", "vacation") and check_in:
        raise ValidationError(f"check_in must be empty for {status} attendance")
    if status == "checked_out":
        raise ValidationError(
            "record attendance as present first, then check the child out")
    with store.transaction():
        child = _require(store, "children", child_id, "child")
        if child["status"] != "enrolled":
            raise ConflictError("only enrolled children can have attendance")
        if child["enrollment_date"] and attendance_date < child["enrollment_date"]:
            raise ValidationError(
                "attendance_date must not be before enrollment_date")
        if attendance_date > domain.add_days(domain.today_iso(), 366):
            raise ValidationError(
                "attendance_date must not be more than 366 days in the future")
        existing = _one(
            store,
            "SELECT id FROM attendance WHERE child_id = ? AND attendance_date = ?",
            (child_id, attendance_date),
        )
        if existing is not None:
            raise ConflictError(
                "attendance already recorded for this child on this date")
        try:
            attendance_id = _insert(
                store,
                "INSERT INTO attendance (child_id, attendance_date, check_in, "
                "check_out, picked_up_by_guardian_id, status, notes) "
                "VALUES (?, ?, ?, '', NULL, ?, ?)",
                (child_id, attendance_date, check_in, status, notes),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                "attendance already recorded for this child on this date") from exc
        return _attendance_row(store, attendance_id)


def _attendance_row(store, attendance_id):
    row = _one(store, _ATTENDANCE_SELECT + " WHERE a.id = ?", (attendance_id,))
    if row is None:
        raise NotFoundError(f"attendance record {attendance_id} not found")
    return row


def check_out(store, attendance_id, check_out_time, guardian_id):
    """Check a present child out to an authorized pickup guardian."""
    attendance_id = _id(attendance_id, "attendance_id")
    check_out_time = domain.validate_time(check_out_time, "check_out")
    guardian_id = _id(guardian_id, "guardian_id")
    with store.transaction():
        row = _require(store, "attendance", attendance_id, "attendance record")
        _require(store, "guardians", guardian_id, "guardian")
        child = _require(store, "children", row["child_id"], "child")
        if child["status"] != "enrolled":
            raise ConflictError(
                "only enrolled children can be checked out")
        if row["status"] != "present" or not row["check_in"]:
            raise ConflictError("only a present child can be checked out")
        if domain.minutes_between(row["check_in"], check_out_time) <= 0:
            raise ValidationError("check_out must be after check_in")
        link = _one(
            store,
            "SELECT can_pickup FROM child_guardians "
            "WHERE child_id = ? AND guardian_id = ?",
            (row["child_id"], guardian_id),
        )
        if link is None or not link["can_pickup"]:
            raise ConflictError(
                "guardian is not authorized to pick up this child")
        _execute(
            store,
            "UPDATE attendance SET check_out = ?, "
            "picked_up_by_guardian_id = ?, status = 'checked_out' WHERE id = ?",
            (check_out_time, guardian_id, attendance_id),
        )
        return _attendance_row(store, attendance_id)


def list_attendance(store, attendance_date=None, child_id=None, group_id=None):
    attendance_date = _optional_date(attendance_date, "attendance_date") or None
    child_id = _optional_id(child_id, "child_id")
    group_id = _optional_id(group_id, "group_id")
    sql = _ATTENDANCE_SELECT + " WHERE 1 = 1"
    params = []
    if attendance_date is not None:
        sql += " AND a.attendance_date = ?"
        params.append(attendance_date)
    if child_id is not None:
        sql += " AND a.child_id = ?"
        params.append(child_id)
    if group_id is not None:
        sql += " AND c.group_id = ?"
        params.append(group_id)
    sql += " ORDER BY a.attendance_date DESC, child_name COLLATE NOCASE, a.id"
    with store.transaction():
        if child_id is not None:
            _require(store, "children", child_id, "child")
        if group_id is not None:
            _require(store, "groups", group_id, "group")
        return _all(store, sql, params)


def late_pickup_minutes(store, attendance_id):
    """Minutes past closing time plus grace; 0 if not late/checked out."""
    attendance_id = _id(attendance_id, "attendance_id")
    with store.transaction():
        row = _require(store, "attendance", attendance_id, "attendance record")
        if row["status"] != "checked_out" or not row["check_out"]:
            return 0
        settings = {r["key"]: r["value"] for r in _all(
            store, "SELECT key, value FROM settings")}
        closing = settings.get("closing_time", "17:00")
        grace = _setting_int(settings, "late_grace_minutes", 10)
        deadline = domain.time_to_minutes(closing) + grace
        return max(0, domain.time_to_minutes(row["check_out"]) - deadline)


def create_late_fee_charge(store, attendance_id, due_date):
    """Charge ceil(late_minutes/15) * the configured per-15-minute fee."""
    attendance_id = _id(attendance_id, "attendance_id")
    due_date = domain.validate_date(due_date, "due_date")
    with store.transaction():
        row = _require(store, "attendance", attendance_id, "attendance record")
        late = late_pickup_minutes(store, attendance_id)
        if late <= 0:
            raise ConflictError("pickup was not late; no late fee applies")
        settings = {r["key"]: r["value"] for r in _all(
            store, "SELECT key, value FROM settings")}
        fee_per_block = _setting_int(settings, "late_fee_per_15min_cents", 500)
        blocks = -(-late // 15)  # ceil division
        fee_cents = blocks * fee_per_block
        description = f"Late pickup {row['attendance_date']}"
        existing = _one(
            store,
            "SELECT id FROM charges WHERE child_id = ? AND kind = 'late_fee' "
            "AND status != 'voided' AND description = ?",
            (row["child_id"], description),
        )
        if existing is not None:
            raise ConflictError(
                "a late fee charge already exists for this pickup date")
        charge_id = _insert_charge(
            store, child_id=row["child_id"], period="", kind="late_fee",
            description=description, amount_cents=fee_cents,
            discount_cents=0, tax_cents=0, due_date=due_date,
        )
        return _charge_row(store, charge_id)


# --------------------------------------------------------------------------
# Billing
# --------------------------------------------------------------------------

_CHARGE_SELECT = (
    "SELECT ch.*, (c.first_name || ' ' || c.last_name) AS child_name, "
    "(ch.total_cents - ch.paid_cents) AS balance_cents "
    "FROM charges ch JOIN children c ON c.id = ch.child_id"
)


def _charge_status(total_cents, paid_cents):
    if paid_cents >= total_cents:
        return "paid"  # includes zero-total charges
    if paid_cents > 0:
        return "partially_paid"
    return "open"


def _insert_charge(store, *, child_id, period, kind, description,
                   amount_cents, discount_cents, tax_cents, due_date):
    total_cents = amount_cents - discount_cents + tax_cents
    status = _charge_status(total_cents, 0)
    try:
        return _insert(
            store,
            "INSERT INTO charges (child_id, period, kind, description, "
            "amount_cents, discount_cents, tax_cents, total_cents, paid_cents, "
            "due_date, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (child_id, period, kind, description, amount_cents, discount_cents,
             tax_cents, total_cents, due_date, status),
        )
    except sqlite3.IntegrityError as exc:
        raise ConflictError(
            "a non-voided tuition charge already exists for this child "
            "and period") from exc


def _charge_row(store, charge_id):
    row = _one(store, _CHARGE_SELECT + " WHERE ch.id = ?", (charge_id,))
    if row is None:
        raise NotFoundError(f"charge {charge_id} not found")
    return row


def _tax_cents(store, taxable_cents):
    settings = {r["key"]: r["value"] for r in _all(
        store, "SELECT key, value FROM settings WHERE key = 'tax_bp'")}
    tax_bp = _setting_int(settings, "tax_bp", 0)
    if tax_bp <= 0 or taxable_cents <= 0:
        return 0
    return domain.percent_of_cents(taxable_cents, tax_bp)


def create_charge(store, child_id, kind, description, amount, due_date,
                  period="", discount="0"):
    """Create a charge; ``amount`` and ``discount`` are money strings."""
    child_id = _id(child_id, "child_id")
    kind = domain.validate_choice(kind, domain.CHARGE_KINDS, "kind")
    description = _text(description, "description", max_len=500)
    amount_cents = domain.parse_money_to_cents(amount)
    discount_cents = domain.parse_money_to_cents(discount)
    due_date = domain.validate_date(due_date, "due_date")
    if period is None or period == "":
        period = ""
    else:
        period = domain.validate_period(period, "period")
    if kind == "tuition" and not period:
        raise ValidationError("period is required for tuition charges")
    if discount_cents > amount_cents:
        raise ValidationError("discount must not exceed amount")
    with store.transaction():
        _require(store, "children", child_id, "child")
        if kind == "tuition":
            existing = _one(
                store,
                "SELECT id FROM charges WHERE child_id = ? AND period = ? "
                "AND kind = 'tuition' AND status != 'voided'",
                (child_id, period),
            )
            if existing is not None:
                raise ConflictError(
                    "a non-voided tuition charge already exists for this "
                    "child and period")
        tax_cents = _tax_cents(store, amount_cents - discount_cents)
        charge_id = _insert_charge(
            store, child_id=child_id, period=period, kind=kind,
            description=description, amount_cents=amount_cents,
            discount_cents=discount_cents, tax_cents=tax_cents,
            due_date=due_date,
        )
        return _charge_row(store, charge_id)


def generate_monthly_tuition(store, period, due_date):
    """Bill every enrolled child with a plan covering the period.

    Idempotent: children who already have a non-voided tuition charge
    for the period are skipped, as are enrolled children without a
    covering plan or whose covering plan is inactive (an inactive plan
    never bills new months). Skipped children are listed in
    ``skipped_child_ids``.

    Sibling discount: rank is counted only among siblings who are
    actually billed in this run. The first billed sibling sharing a
    primary guardian (ordered by child id) pays full price; each later
    billed sibling receives their own plan's sibling discount. A
    sibling who is skipped this run (no covering/active plan, or
    already billed) does not consume the full-price slot.
    """
    period = domain.validate_period(period, "period")
    due_date = domain.validate_date(due_date, "due_date")
    period_start, period_end = domain.period_bounds(period)
    created = []
    skipped_child_ids = []
    with store.transaction():
        children = _all(
            store,
            "SELECT id FROM children WHERE status = 'enrolled' ORDER BY id")
        primary_rows = _all(
            store,
            "SELECT child_id, guardian_id FROM child_guardians "
            "WHERE is_primary = 1")
        primary_of = {r["child_id"]: r["guardian_id"] for r in primary_rows}
        # First pass: decide who will actually be billed this run.
        billable = []  # (child_id, plan)
        for child in children:
            child_id = child["id"]
            plan = _one(
                store,
                "SELECT p.* FROM child_plans cp "
                "JOIN tuition_plans p ON p.id = cp.plan_id "
                "WHERE cp.child_id = ? AND cp.start_date <= ? "
                "AND (cp.end_date = '' OR cp.end_date >= ?) "
                "ORDER BY cp.start_date, cp.id LIMIT 1",
                (child_id, period_end, period_start),
            )
            if plan is None or not plan["active"]:
                skipped_child_ids.append(child_id)
                continue
            existing = _one(
                store,
                "SELECT id FROM charges WHERE child_id = ? AND period = ? "
                "AND kind = 'tuition' AND status != 'voided'",
                (child_id, period),
            )
            if existing is not None:
                skipped_child_ids.append(child_id)
                continue
            billable.append((child_id, plan))
        # Rank siblings among the children billed in this run only.
        sibling_rank = {}
        seen_per_guardian = {}
        for child_id, _plan in billable:
            guardian_id = primary_of.get(child_id)
            if guardian_id is None:
                sibling_rank[child_id] = 0
            else:
                rank = seen_per_guardian.get(guardian_id, 0)
                sibling_rank[child_id] = rank
                seen_per_guardian[guardian_id] = rank + 1
        for child_id, plan in billable:
            amount_cents = int(plan["monthly_cents"])
            discount_cents = 0
            if sibling_rank.get(child_id, 0) > 0:
                discount_cents = domain.percent_of_cents(
                    amount_cents, int(plan["sibling_discount_bp"]))
            tax_cents = _tax_cents(store, amount_cents - discount_cents)
            charge_id = _insert_charge(
                store, child_id=child_id, period=period, kind="tuition",
                description=f"Tuition {period} - {plan['name']}",
                amount_cents=amount_cents, discount_cents=discount_cents,
                tax_cents=tax_cents, due_date=due_date,
            )
            created.append(_charge_row(store, charge_id))
    return {"created": created, "skipped_child_ids": skipped_child_ids}


def record_payment(store, charge_id, payment_date, amount, method="cash",
                   reference="", notes=""):
    """Record a payment; ``amount`` is a money string, no overpayment."""
    charge_id = _id(charge_id, "charge_id")
    payment_date = domain.validate_date(payment_date, "payment_date")
    amount_cents = domain.parse_money_to_cents(amount)
    if amount_cents <= 0:
        raise ValidationError("payment amount must be greater than zero")
    method = domain.validate_choice(method, domain.PAYMENT_METHODS, "method")
    reference = _text(reference, "reference", required=False, max_len=200)
    notes = _notes(notes)
    with store.transaction():
        charge = _require(store, "charges", charge_id, "charge")
        if charge["status"] == "voided":
            raise ConflictError("cannot pay a voided charge")
        new_paid = int(charge["paid_cents"]) + amount_cents
        if new_paid > int(charge["total_cents"]):
            raise ConflictError("payment exceeds the charge balance")
        payment_id = _insert(
            store,
            "INSERT INTO payments (charge_id, payment_date, amount_cents, "
            "method, reference, voided, notes) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (charge_id, payment_date, amount_cents, method, reference, notes),
        )
        status = _charge_status(int(charge["total_cents"]), new_paid)
        _execute(
            store, "UPDATE charges SET paid_cents = ?, status = ? WHERE id = ?",
            (new_paid, status, charge_id),
        )
        payment = _payment_row(store, payment_id)
        payment["charge_status"] = status
        payment["balance_cents"] = int(charge["total_cents"]) - new_paid
        return payment


def _payment_row(store, payment_id):
    row = _one(
        store,
        "SELECT p.*, ch.child_id AS child_id, "
        "(c.first_name || ' ' || c.last_name) AS child_name "
        "FROM payments p JOIN charges ch ON ch.id = p.charge_id "
        "JOIN children c ON c.id = ch.child_id WHERE p.id = ?",
        (payment_id,),
    )
    if row is None:
        raise NotFoundError(f"payment {payment_id} not found")
    return row


def void_payment(store, payment_id):
    payment_id = _id(payment_id, "payment_id")
    with store.transaction():
        payment = _require(store, "payments", payment_id, "payment")
        if payment["voided"]:
            raise ConflictError("payment has already been voided")
        charge = _require(store, "charges", payment["charge_id"], "charge")
        if charge["status"] == "voided":
            raise ConflictError(
                "cannot void a payment on a voided charge")
        _execute(store, "UPDATE payments SET voided = 1 WHERE id = ?",
                 (payment_id,))
        paid_row = _one(
            store,
            "SELECT COALESCE(SUM(amount_cents), 0) AS paid FROM payments "
            "WHERE charge_id = ? AND voided = 0",
            (payment["charge_id"],),
        )
        paid_cents = int(paid_row["paid"])
        if charge["status"] != "voided":
            status = _charge_status(int(charge["total_cents"]), paid_cents)
            _execute(
                store,
                "UPDATE charges SET paid_cents = ?, status = ? WHERE id = ?",
                (paid_cents, status, payment["charge_id"]),
            )
        return _payment_row(store, payment_id)


def void_charge(store, charge_id):
    charge_id = _id(charge_id, "charge_id")
    with store.transaction():
        charge = _require(store, "charges", charge_id, "charge")
        if charge["status"] == "voided":
            raise ConflictError("charge has already been voided")
        if int(charge["paid_cents"]) > 0:
            raise ConflictError("cannot void a charge with payments")
        _execute(store, "UPDATE charges SET status = 'voided' WHERE id = ?",
                 (charge_id,))
        return _charge_row(store, charge_id)


def list_charges(store, child_id=None, status=None, period=None):
    child_id = _optional_id(child_id, "child_id")
    if status is not None and status != "":
        status = domain.validate_choice(status, domain.CHARGE_STATUSES, "status")
    else:
        status = None
    if period is not None and period != "":
        period = domain.validate_period(period, "period")
    else:
        period = None
    sql = _CHARGE_SELECT + " WHERE 1 = 1"
    params = []
    if child_id is not None:
        sql += " AND ch.child_id = ?"
        params.append(child_id)
    if status is not None:
        sql += " AND ch.status = ?"
        params.append(status)
    if period is not None:
        sql += " AND ch.period = ?"
        params.append(period)
    sql += " ORDER BY ch.due_date, ch.id"
    with store.transaction():
        if child_id is not None:
            _require(store, "children", child_id, "child")
        return _all(store, sql, params)


def get_charge(store, charge_id):
    charge_id = _id(charge_id, "charge_id")
    with store.transaction():
        return _charge_row(store, charge_id)


def list_payments(store, charge_id=None):
    charge_id = _optional_id(charge_id, "charge_id")
    sql = (
        "SELECT p.*, ch.child_id AS child_id, "
        "(c.first_name || ' ' || c.last_name) AS child_name "
        "FROM payments p JOIN charges ch ON ch.id = p.charge_id "
        "JOIN children c ON c.id = ch.child_id WHERE 1 = 1"
    )
    params = []
    if charge_id is not None:
        sql += " AND p.charge_id = ?"
        params.append(charge_id)
    sql += " ORDER BY p.payment_date, p.id"
    with store.transaction():
        if charge_id is not None:
            _require(store, "charges", charge_id, "charge")
        return _all(store, sql, params)


# --------------------------------------------------------------------------
# Waitlist
# --------------------------------------------------------------------------

_WAITLIST_SELECT = (
    "SELECT w.*, (c.first_name || ' ' || c.last_name) AS child_name, "
    "c.date_of_birth AS date_of_birth, g.name AS desired_group_name, "
    "g.name AS group_name "
    "FROM waitlist w JOIN children c ON c.id = w.child_id "
    'LEFT JOIN "groups" g ON g.id = w.desired_group_id'
)


def add_to_waitlist(store, child_id, applied_date, desired_group_id=None,
                    priority=0, notes=""):
    child_id = _id(child_id, "child_id")
    applied_date = domain.validate_date(applied_date, "applied_date")
    desired_group_id = _optional_id(desired_group_id, "desired_group_id")
    priority = domain.validate_int(priority, "priority", minimum=0, maximum=100000)
    notes = _notes(notes)
    with store.transaction():
        child = _require(store, "children", child_id, "child")
        if desired_group_id is not None:
            _require(store, "groups", desired_group_id, "group")
        if child["status"] != "waitlist":
            raise ConflictError("only waitlist children can join the waitlist")
        existing = _one(
            store,
            "SELECT id FROM waitlist WHERE child_id = ? "
            "AND status IN ('waiting', 'offered')",
            (child_id,),
        )
        if existing is not None:
            raise ConflictError("child already has an open waitlist entry")
        waitlist_id = _insert(
            store,
            "INSERT INTO waitlist (child_id, desired_group_id, applied_date, "
            "priority, status, offer_expires, notes) "
            "VALUES (?, ?, ?, ?, 'waiting', '', ?)",
            (child_id, desired_group_id, applied_date, priority, notes),
        )
        return _waitlist_row(store, waitlist_id)


def _waitlist_row(store, waitlist_id):
    row = _one(store, _WAITLIST_SELECT + " WHERE w.id = ?", (waitlist_id,))
    if row is None:
        raise NotFoundError(f"waitlist entry {waitlist_id} not found")
    return row


def list_waitlist(store, status=None):
    if status is not None and status != "":
        status = domain.validate_choice(
            status, domain.WAITLIST_STATUSES, "status")
    else:
        status = None
    sql = _WAITLIST_SELECT + " WHERE 1 = 1"
    params = []
    if status is not None:
        sql += " AND w.status = ?"
        params.append(status)
    sql += " ORDER BY w.priority DESC, w.applied_date, w.id"
    with store.transaction():
        return _all(store, sql, params)


def offer_waitlist_place(store, waitlist_id, offer_expires):
    waitlist_id = _id(waitlist_id, "waitlist_id")
    offer_expires = domain.validate_date(offer_expires, "offer_expires")
    with store.transaction():
        row = _require(store, "waitlist", waitlist_id, "waitlist entry")
        if row["status"] != "waiting":
            raise ConflictError("only a waiting entry can be offered a place")
        _execute(
            store,
            "UPDATE waitlist SET status = 'offered', offer_expires = ? "
            "WHERE id = ?",
            (offer_expires, waitlist_id),
        )
        return _waitlist_row(store, waitlist_id)


def decline_waitlist(store, waitlist_id):
    waitlist_id = _id(waitlist_id, "waitlist_id")
    with store.transaction():
        row = _require(store, "waitlist", waitlist_id, "waitlist entry")
        if row["status"] not in ("waiting", "offered"):
            raise ConflictError(
                f"a {row['status']} waitlist entry cannot be declined")
        _execute(store, "UPDATE waitlist SET status = 'declined' WHERE id = ?",
                 (waitlist_id,))
        return _waitlist_row(store, waitlist_id)


def expire_offers(store, on_date):
    """Expire offered rows whose offer_expires is before ``on_date``."""
    on_date = domain.validate_date(on_date, "on_date")
    with store.transaction():
        rows = _all(
            store,
            "SELECT id FROM waitlist WHERE status = 'offered' "
            "AND offer_expires != '' AND offer_expires < ?",
            (on_date,),
        )
        for row in rows:
            _execute(store, "UPDATE waitlist SET status = 'expired' WHERE id = ?",
                     (row["id"],))
        return len(rows)


def promote_from_waitlist(store, waitlist_id, enrollment_date, plan_id=None):
    """Enroll a waitlist child into its desired group (enroll rules apply)."""
    waitlist_id = _id(waitlist_id, "waitlist_id")
    enrollment_date = domain.validate_date(enrollment_date, "enrollment_date")
    plan_id = _optional_id(plan_id, "plan_id")
    with store.transaction():
        row = _require(store, "waitlist", waitlist_id, "waitlist entry")
        if row["status"] not in ("waiting", "offered"):
            raise ConflictError(
                f"a {row['status']} waitlist entry cannot be promoted")
        if (row["status"] == "offered" and row["offer_expires"]
                and row["offer_expires"] < enrollment_date):
            raise ConflictError(
                "the waitlist offer expired before the enrollment date")
        if row["desired_group_id"] is None:
            raise ConflictError(
                "waitlist entry has no desired group to enroll into")
        return enroll_child(
            store, row["child_id"], row["desired_group_id"],
            enrollment_date, plan_id=plan_id,
        )


# --------------------------------------------------------------------------
# Incidents, documents, daily notes
# --------------------------------------------------------------------------

def record_incident(store, child_id, incident_date, description,
                    incident_type="other", severity="low", incident_time="",
                    action_taken="", guardian_notified=False,
                    reported_by_staff_id=None):
    child_id = _id(child_id, "child_id")
    incident_date = domain.validate_date(incident_date, "incident_date")
    description = _text(description, "description", max_len=2000)
    incident_type = domain.validate_choice(
        incident_type, domain.INCIDENT_TYPES, "incident_type")
    severity = domain.validate_choice(severity, domain.SEVERITIES, "severity")
    incident_time = domain.validate_time(
        incident_time, "incident_time", allow_empty=True)
    action_taken = _text(action_taken, "action_taken", required=False, max_len=2000)
    guardian_notified = domain.validate_bool(
        guardian_notified, "guardian_notified")
    reported_by_staff_id = _optional_id(
        reported_by_staff_id, "reported_by_staff_id")
    with store.transaction():
        _require(store, "children", child_id, "child")
        if reported_by_staff_id is not None:
            _require(store, "staff", reported_by_staff_id, "staff member")
        incident_id = _insert(
            store,
            "INSERT INTO incidents (child_id, incident_date, incident_time, "
            "incident_type, severity, description, action_taken, "
            "guardian_notified, reported_by_staff_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (child_id, incident_date, incident_time, incident_type, severity,
             description, action_taken, guardian_notified, reported_by_staff_id),
        )
        return _incident_row(store, incident_id)


def _incident_row(store, incident_id):
    row = _one(
        store,
        "SELECT i.*, (c.first_name || ' ' || c.last_name) AS child_name, "
        "s.full_name AS reported_by_name FROM incidents i "
        "JOIN children c ON c.id = i.child_id "
        "LEFT JOIN staff s ON s.id = i.reported_by_staff_id WHERE i.id = ?",
        (incident_id,),
    )
    if row is None:
        raise NotFoundError(f"incident {incident_id} not found")
    return row


def list_incidents(store, child_id=None, severity=None):
    child_id = _optional_id(child_id, "child_id")
    if severity is not None and severity != "":
        severity = domain.validate_choice(severity, domain.SEVERITIES, "severity")
    else:
        severity = None
    sql = (
        "SELECT i.*, (c.first_name || ' ' || c.last_name) AS child_name, "
        "s.full_name AS reported_by_name FROM incidents i "
        "JOIN children c ON c.id = i.child_id "
        "LEFT JOIN staff s ON s.id = i.reported_by_staff_id WHERE 1 = 1"
    )
    params = []
    if child_id is not None:
        sql += " AND i.child_id = ?"
        params.append(child_id)
    if severity is not None:
        sql += " AND i.severity = ?"
        params.append(severity)
    sql += " ORDER BY i.incident_date DESC, i.id DESC"
    with store.transaction():
        if child_id is not None:
            _require(store, "children", child_id, "child")
        return _all(store, sql, params)


def add_document(store, child_id, title, document_type="other",
                 issued_date="", expiry_date="", notes=""):
    child_id = _id(child_id, "child_id")
    title = _text(title, "title", max_len=500)
    document_type = domain.validate_choice(
        document_type, domain.DOCUMENT_TYPES, "document_type")
    issued_date = _optional_date(issued_date, "issued_date")
    expiry_date = _optional_date(expiry_date, "expiry_date")
    if issued_date and expiry_date and expiry_date < issued_date:
        raise ValidationError("expiry_date must not be before issued_date")
    notes = _notes(notes)
    with store.transaction():
        _require(store, "children", child_id, "child")
        document_id = _insert(
            store,
            "INSERT INTO documents (child_id, document_type, title, "
            "issued_date, expiry_date, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (child_id, document_type, title, issued_date, expiry_date, notes),
        )
        return _document_row(store, document_id)


def _document_row(store, document_id):
    row = _one(
        store,
        "SELECT d.*, (c.first_name || ' ' || c.last_name) AS child_name "
        "FROM documents d JOIN children c ON c.id = d.child_id WHERE d.id = ?",
        (document_id,),
    )
    if row is None:
        raise NotFoundError(f"document {document_id} not found")
    return row


def list_documents(store, child_id=None):
    child_id = _optional_id(child_id, "child_id")
    sql = (
        "SELECT d.*, (c.first_name || ' ' || c.last_name) AS child_name "
        "FROM documents d JOIN children c ON c.id = d.child_id WHERE 1 = 1"
    )
    params = []
    if child_id is not None:
        sql += " AND d.child_id = ?"
        params.append(child_id)
    sql += " ORDER BY d.expiry_date = '', d.expiry_date, d.id"
    with store.transaction():
        if child_id is not None:
            _require(store, "children", child_id, "child")
        return _all(store, sql, params)


def record_daily_note(store, child_id, note_date, nap_minutes=0,
                      meal_quality="", mood="", note=""):
    """Insert or update (upsert) the daily note for a child and date."""
    child_id = _id(child_id, "child_id")
    note_date = domain.validate_date(note_date, "note_date")
    nap_minutes = domain.validate_int(
        nap_minutes, "nap_minutes", minimum=0, maximum=1440)
    meal_quality = domain.validate_choice(
        meal_quality, domain.MEAL_QUALITIES, "meal_quality")
    mood = domain.validate_choice(mood, domain.MOODS, "mood")
    note = _text(note, "note", required=False, max_len=2000)
    with store.transaction():
        _require(store, "children", child_id, "child")
        _execute(
            store,
            "INSERT INTO daily_notes (child_id, note_date, nap_minutes, "
            "meal_quality, mood, note) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(child_id, note_date) DO UPDATE SET "
            "nap_minutes = excluded.nap_minutes, "
            "meal_quality = excluded.meal_quality, mood = excluded.mood, "
            "note = excluded.note",
            (child_id, note_date, nap_minutes, meal_quality, mood, note),
        )
        row = _one(
            store,
            "SELECT dn.*, (c.first_name || ' ' || c.last_name) AS child_name "
            "FROM daily_notes dn JOIN children c ON c.id = dn.child_id "
            "WHERE dn.child_id = ? AND dn.note_date = ?",
            (child_id, note_date),
        )
        return row


def list_daily_notes(store, child_id=None, note_date=None):
    child_id = _optional_id(child_id, "child_id")
    note_date = _optional_date(note_date, "note_date") or None
    sql = (
        "SELECT dn.*, (c.first_name || ' ' || c.last_name) AS child_name "
        "FROM daily_notes dn JOIN children c ON c.id = dn.child_id WHERE 1 = 1"
    )
    params = []
    if child_id is not None:
        sql += " AND dn.child_id = ?"
        params.append(child_id)
    if note_date is not None:
        sql += " AND dn.note_date = ?"
        params.append(note_date)
    sql += " ORDER BY dn.note_date DESC, child_name COLLATE NOCASE, dn.id"
    with store.transaction():
        if child_id is not None:
            _require(store, "children", child_id, "child")
        return _all(store, sql, params)


# --------------------------------------------------------------------------
# Demo data (fictional)
# --------------------------------------------------------------------------

def load_demo(store):
    """Load fictional demo data into an empty database; return counts."""
    with store.transaction():
        for table in ("groups", "staff", "guardians", "children",
                      "tuition_plans"):
            existing = _one(
                store, f'SELECT COUNT(*) AS n FROM "{table}"')
            if existing is not None and int(existing["n"]) > 0:
                raise ConflictError(
                    "demo data can only be loaded into an empty database "
                    f"(table {table} is not empty)")

        toddlers = create_group(store, "Toddlers", 12, 35, 12,
                                ratio_children_per_staff=5)
        preschool = create_group(store, "Preschool", 36, 59, 20,
                                 ratio_children_per_staff=8)
        kindergarten = create_group(store, "Kindergarten", 60, 83, 24,
                                    ratio_children_per_staff=10)

        staff_rows = [
            create_staff(store, "Alex Morgan", role="lead",
                         email="alex@example.com", phone="555-0101",
                         certification_expiry="2027-06-30"),
            create_staff(store, "Jamie Lee", role="assistant",
                         email="jamie@example.com", phone="555-0102",
                         certification_expiry="2027-03-31"),
            create_staff(store, "Robin Chen", role="lead",
                         email="robin@example.com", phone="555-0103",
                         certification_expiry="2026-12-31"),
            create_staff(store, "Sam Patel", role="cook",
                         email="sam@example.com", phone="555-0104"),
        ]
        assign_staff(store, toddlers["id"], staff_rows[0]["id"], "2026-09-01")
        assign_staff(store, toddlers["id"], staff_rows[1]["id"], "2026-09-01")
        assign_staff(store, preschool["id"], staff_rows[2]["id"], "2026-09-01")
        assign_staff(store, kindergarten["id"], staff_rows[2]["id"], "2026-09-01")

        guardians = [
            create_guardian(store, "Taylor Brooks",
                            email="taylor@example.com", phone="555-0201"),
            create_guardian(store, "Jordan Ellis",
                            email="jordan@example.com", phone="555-0202"),
            create_guardian(store, "Casey Nguyen",
                            email="casey@example.com", phone="555-0203"),
            create_guardian(store, "Riley Thompson",
                            email="riley@example.com", phone="555-0204"),
        ]

        full_day = create_tuition_plan(
            store, "Full Day", "850.00", registration="100.00",
            sibling_discount_bp=1000)
        half_day = create_tuition_plan(
            store, "Half Day", "520.00", registration="75.00",
            sibling_discount_bp=500)

        enrollment = "2026-09-01"
        # (first, last, dob, group, plan, guardian) -- ages fit on enrollment.
        enrolled_specs = [
            ("Mia", "Brooks", "2024-06-15", toddlers, full_day, guardians[0]),
            ("Noah", "Brooks", "2023-03-10", preschool, full_day, guardians[0]),
            ("Ava", "Ellis", "2022-08-20", preschool, half_day, guardians[1]),
            ("Liam", "Nguyen", "2021-05-05", kindergarten, full_day, guardians[2]),
        ]
        enrolled_children = []
        for first, last, dob, group, plan, guardian in enrolled_specs:
            child = create_child(store, first, last, dob)
            link_guardian(store, child["id"], guardian["id"],
                          relationship="parent", is_primary=True,
                          can_pickup=True, emergency_order=1)
            enroll_child(store, child["id"], group["id"], enrollment,
                         plan_id=plan["id"])
            enrolled_children.append(child)

        waitlist_child = create_child(store, "Ella", "Thompson", "2024-02-01")
        link_guardian(store, waitlist_child["id"], guardians[3]["id"],
                      relationship="parent", is_primary=True, can_pickup=True,
                      emergency_order=1)
        add_to_waitlist(store, waitlist_child["id"], "2026-09-15",
                        desired_group_id=toddlers["id"], priority=5)

        withdrawn_child = create_child(store, "Owen", "Ellis", "2023-07-07")
        link_guardian(store, withdrawn_child["id"], guardians[1]["id"],
                      relationship="parent", is_primary=True, can_pickup=True,
                      emergency_order=1)
        enroll_child(store, withdrawn_child["id"], preschool["id"], enrollment,
                     plan_id=half_day["id"])
        withdraw_child(store, withdrawn_child["id"], status="withdrawn")

        today = domain.today_iso()
        period = today[:7]
        due_date = domain.add_days(today, 7)
        attendance_rows = []
        first_attendance = record_attendance(
            store, enrolled_children[0]["id"], today, check_in="08:05")
        check_out(store, first_attendance["id"], "16:45", guardians[0]["id"])
        attendance_rows.append(first_attendance)
        attendance_rows.append(record_attendance(
            store, enrolled_children[1]["id"], today, check_in="08:20"))
        attendance_rows.append(record_attendance(
            store, enrolled_children[2]["id"], today, status="sick"))
        attendance_rows.append(record_attendance(
            store, enrolled_children[3]["id"], today, check_in="07:55"))

        billing = generate_monthly_tuition(store, period, due_date)
        charges = list(billing["created"])
        charges.append(create_charge(
            store, enrolled_children[0]["id"], "registration",
            "Registration fee", "100.00", due_date))
        payments = []
        if charges:
            half = domain.format_cents(max(1, charges[0]["total_cents"] // 2))
            payments.append(record_payment(
                store, charges[0]["id"], today, half, method="card",
                reference="DEMO-001"))

        incident = record_incident(
            store, enrolled_children[1]["id"], today,
            "Scraped knee on the playground.", incident_type="injury",
            severity="low", incident_time="10:15",
            action_taken="Cleaned and bandaged.", guardian_notified=True,
            reported_by_staff_id=staff_rows[2]["id"])

        documents = [
            add_document(store, enrolled_children[0]["id"],
                         "Immunization record", document_type="immunization",
                         issued_date="2026-08-15", expiry_date="2027-08-15"),
            add_document(store, enrolled_children[1]["id"],
                         "Medical form", document_type="medical_form",
                         issued_date="2026-08-20", expiry_date="2027-08-20"),
            add_document(store, enrolled_children[3]["id"],
                         "Photo consent", document_type="consent",
                         issued_date="2026-09-01"),
        ]

        daily_notes = [
            record_daily_note(store, enrolled_children[0]["id"], today,
                              nap_minutes=75, meal_quality="most",
                              mood="happy", note="Played well with friends."),
            record_daily_note(store, enrolled_children[1]["id"], today,
                              nap_minutes=45, meal_quality="half",
                              mood="calm", note="Enjoyed story time."),
            record_daily_note(store, enrolled_children[3]["id"], today,
                              nap_minutes=0, meal_quality="all",
                              mood="happy", note="Finished a puzzle."),
        ]

        counts = {
            "groups": 3,
            "staff": len(staff_rows),
            "guardians": len(guardians),
            "children": 6,
            "enrolled": len(enrolled_children),
            "waitlist": 1,
            "withdrawn": 1,
            "plans": 2,
            "tuition_plans": 2,
            "attendance": len(attendance_rows),
            "charges": len(charges),
            "payments": len(payments),
            "waitlist_entries": 1,
            "incidents": 1,
            "documents": len(documents),
            "daily_notes": len(daily_notes),
        }
        counts["incident_id"] = incident["id"]
        return counts
