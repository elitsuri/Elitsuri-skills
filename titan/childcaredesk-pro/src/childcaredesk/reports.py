"""Read-only reports for ChildcareDesk Pro.

Every function takes a :class:`~childcaredesk.store.Store` and returns
plain dicts (or lists of dicts). Money is always integer cents. Basis
points (``*_bp``) are integers in the range 0..10000 and are truncated
(floored), never rounded up, so a group is only reported at 10000 bp
when it is genuinely full.

Conventions used across the reports:

* ``on_date`` defaults to today and is validated as a strict ISO date.
* A staff assignment "covers" a date when ``start_date <= on_date`` and
  ``end_date`` is empty or ``>= on_date``; only active staff count.
* Voided charges never contribute to balances or billing totals.
* ``required_staff`` is ``ceil(enrolled / ratio_children_per_staff)``
  and is 0 for a group with no enrolled children.
"""

from __future__ import annotations

import math

from .domain import (
    ATTENDANCE_STATUSES,
    CHARGE_KINDS,
    CHILD_STATUSES,
    INCIDENT_TYPES,
    SEVERITIES,
    add_days,
    age_months,
    days_between,
    expiry_state,
    period_bounds,
    today_iso,
    validate_date,
    validate_period,
)
from .errors import ValidationError

__all__ = [
    "dashboard",
    "occupancy_report",
    "ratio_report",
    "attendance_report",
    "arrears_report",
    "billing_report",
    "waitlist_report",
    "expiry_report",
    "incident_report",
    "children_report",
]

_DEFAULT_SETTINGS = {
    "center_name": "My Childcare Center",
    "currency": "USD",
    "document_warn_days": "30",
}


# --------------------------------------------------------------------------
# Small store helpers (rows may come back as dicts or sqlite3.Row objects)
# --------------------------------------------------------------------------

def _rows(store, sql, params=()):
    return [dict(row) for row in store.all(sql, params)]


def _one(store, sql, params=()):
    row = store.one(sql, params)
    return dict(row) if row is not None else None


def _scalar(store, sql, params=(), default=0):
    row = _one(store, sql, params)
    if not row:
        return default
    value = next(iter(row.values()))
    return default if value is None else value


def _settings(store):
    settings = dict(_DEFAULT_SETTINGS)
    for row in _rows(store, "SELECT key, value FROM settings"):
        settings[row["key"]] = row["value"]
    return settings


def _warn_days(store):
    try:
        return max(0, int(_settings(store).get("document_warn_days", "30")))
    except (TypeError, ValueError):
        return 30


def _resolve_date(on_date):
    if on_date is None:
        return today_iso()
    return validate_date(on_date, field="on_date")


def _safe_age_months(date_of_birth, on_date):
    """Completed months, or 0 when ``on_date`` precedes the birth date."""
    if not date_of_birth or on_date < date_of_birth:
        return 0
    return age_months(date_of_birth, on_date)


def _child_name(row):
    return f"{row.get('first_name', '')} {row.get('last_name', '')}".strip()


# --------------------------------------------------------------------------
# Group occupancy / staffing (shared by dashboard, occupancy, ratio)
# --------------------------------------------------------------------------

_GROUP_SQL = """
SELECT
    g.id AS id,
    g.name AS name,
    g.capacity AS capacity,
    g.ratio_children_per_staff AS ratio_children_per_staff,
    g.active AS active,
    (SELECT COUNT(*) FROM children c
      WHERE c.group_id = g.id AND c.status = 'enrolled') AS enrolled,
    (SELECT COUNT(*) FROM group_staff gs
      JOIN staff s ON s.id = gs.staff_id
      WHERE gs.group_id = g.id AND s.active = 1
        AND gs.start_date <= ?
        AND (gs.end_date = '' OR gs.end_date >= ?)) AS staff_assigned,
    (SELECT COUNT(*) FROM waitlist w
      WHERE w.desired_group_id = g.id
        AND w.status IN ('waiting', 'offered')) AS waitlist_demand
FROM "groups" g
ORDER BY g.id
"""


def _group_rows(store, on_date):
    groups = []
    for row in _rows(store, _GROUP_SQL, (on_date, on_date)):
        enrolled = int(row["enrolled"])
        capacity = int(row["capacity"])
        ratio = int(row["ratio_children_per_staff"]) or 1
        staff_assigned = int(row["staff_assigned"])
        required_staff = math.ceil(enrolled / ratio) if enrolled else 0
        groups.append(
            {
                "id": row["id"],
                "name": row["name"],
                "capacity": capacity,
                "ratio_children_per_staff": ratio,
                "active": row["active"],
                "enrolled": enrolled,
                "occupancy_bp": (enrolled * 10000 // capacity) if capacity else 0,
                "available_places": max(capacity - enrolled, 0),
                "staff_assigned": staff_assigned,
                "assigned_staff": staff_assigned,
                "required_staff": required_staff,
                "ratio_ok": staff_assigned >= required_staff,
                "shortfall": max(required_staff - staff_assigned, 0),
                "waitlist_demand": int(row["waitlist_demand"]),
            }
        )
    return groups


def occupancy_report(store, on_date=None):
    """Per-group occupancy plus open waitlist demand for the group.

    ``on_date`` is only used to decide which staff assignments count as
    current; it defaults to today.
    """
    return _group_rows(store, _resolve_date(on_date))


def ratio_report(store, on_date=None):
    """Per-group staffing ratio check for ``on_date`` (default today)."""
    on_date = _resolve_date(on_date)
    return [
        {
            "id": group["id"],
            "name": group["name"],
            "active": group["active"],
            "enrolled": group["enrolled"],
            "ratio_children_per_staff": group["ratio_children_per_staff"],
            "staff_assigned": group["staff_assigned"],
            "assigned_staff": group["assigned_staff"],
            "required_staff": group["required_staff"],
            "ratio_ok": group["ratio_ok"],
            "shortfall": group["shortfall"],
        }
        for group in _group_rows(store, on_date)
    ]


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def dashboard(store, on_date=None):
    """Headline numbers for one day (default today).

    All reads run in one snapshot so concurrent writes cannot tear
    the totals.
    """
    with store.read_snapshot():
        return _dashboard(store, on_date)


def _dashboard(store, on_date=None):
    on_date = _resolve_date(on_date)
    settings = _settings(store)
    warn_days = _warn_days(store)
    warn_until = add_days(on_date, warn_days)
    period = on_date[:7]

    children_by_status = {status: 0 for status in CHILD_STATUSES}
    for row in _rows(
        store, "SELECT status, COUNT(*) AS n FROM children GROUP BY status"
    ):
        if row["status"] in children_by_status:
            children_by_status[row["status"]] = int(row["n"])

    attendance_today = {status: 0 for status in ATTENDANCE_STATUSES}
    for row in _rows(
        store,
        "SELECT status, COUNT(*) AS n FROM attendance "
        "WHERE attendance_date = ? GROUP BY status",
        (on_date,),
    ):
        if row["status"] in attendance_today:
            attendance_today[row["status"]] = int(row["n"])

    open_balance = _scalar(
        store,
        "SELECT COALESCE(SUM(total_cents - paid_cents), 0) AS v FROM charges "
        "WHERE status IN ('open', 'partially_paid')",
    )
    overdue_balance = _scalar(
        store,
        "SELECT COALESCE(SUM(total_cents - paid_cents), 0) AS v FROM charges "
        "WHERE status IN ('open', 'partially_paid') AND due_date < ?",
        (on_date,),
    )
    revenue = _scalar(
        store,
        "SELECT COALESCE(SUM(amount_cents), 0) AS v FROM payments "
        "WHERE voided = 0 AND substr(payment_date, 1, 7) = ?",
        (period,),
    )

    return {
        "center_name": settings.get("center_name", ""),
        "currency": settings.get("currency", ""),
        "on_date": on_date,
        "children_by_status": children_by_status,
        "groups": [
            {
                "id": group["id"],
                "name": group["name"],
                "capacity": group["capacity"],
                "enrolled": group["enrolled"],
                "occupancy_bp": group["occupancy_bp"],
                "staff_assigned": group["staff_assigned"],
                "required_staff": group["required_staff"],
                "ratio_ok": group["ratio_ok"],
            }
            for group in _group_rows(store, on_date)
        ],
        "attendance_today": attendance_today,
        "open_balance_cents": int(open_balance),
        "overdue_balance_cents": int(overdue_balance),
        "waitlist_waiting": int(
            _scalar(
                store,
                "SELECT COUNT(*) AS v FROM waitlist WHERE status = 'waiting'",
            )
        ),
        "expiring_documents": int(
            _scalar(
                store,
                "SELECT COUNT(*) AS v FROM documents "
                "WHERE expiry_date <> '' AND expiry_date >= ? AND expiry_date <= ?",
                (on_date, warn_until),
            )
        ),
        "expired_documents": int(
            _scalar(
                store,
                "SELECT COUNT(*) AS v FROM documents "
                "WHERE expiry_date <> '' AND expiry_date < ?",
                (on_date,),
            )
        ),
        "expiring_certifications": int(
            _scalar(
                store,
                "SELECT COUNT(*) AS v FROM staff WHERE active = 1 "
                "AND certification_expiry <> '' "
                "AND certification_expiry >= ? AND certification_expiry <= ?",
                (on_date, warn_until),
            )
        ),
        # High-severity incidents in the last 30 days, today included.
        "open_incidents_high": int(
            _scalar(
                store,
                "SELECT COUNT(*) AS v FROM incidents "
                "WHERE severity = 'high' AND incident_date >= ? "
                "AND incident_date <= ?",
                (add_days(on_date, -29), on_date),
            )
        ),
        "revenue_period_cents": int(revenue),
    }


# --------------------------------------------------------------------------
# Attendance
# --------------------------------------------------------------------------

def attendance_report(store, start_date, end_date):
    """Per-child attendance counts between two dates, inclusive.

    Only children with at least one attendance row in the range appear.
    ``attendance_rate_bp`` is ``(present + checked_out) / total`` in
    basis points, floored.
    """
    start_date = validate_date(start_date, field="start_date")
    end_date = validate_date(end_date, field="end_date")
    if end_date < start_date:
        raise ValidationError("end_date must not be before start_date")

    rows = _rows(
        store,
        """
        SELECT a.child_id AS child_id, c.first_name AS first_name,
               c.last_name AS last_name, a.status AS status,
               COUNT(*) AS n
        FROM attendance a
        JOIN children c ON c.id = a.child_id
        WHERE a.attendance_date >= ? AND a.attendance_date <= ?
        GROUP BY a.child_id, a.status
        ORDER BY a.child_id
        """,
        (start_date, end_date),
    )
    by_child = {}
    for row in rows:
        entry = by_child.setdefault(
            row["child_id"],
            {
                "child_id": row["child_id"],
                "child_name": _child_name(row),
                "first_name": row["first_name"],
                "last_name": row["last_name"],
                **{status: 0 for status in ATTENDANCE_STATUSES},
                "total": 0,
            },
        )
        if row["status"] in ATTENDANCE_STATUSES:
            entry[row["status"]] += int(row["n"])
            entry["total"] += int(row["n"])

    report = []
    for child_id in sorted(by_child):
        entry = by_child[child_id]
        attended = entry["present"] + entry["checked_out"]
        entry["attendance_rate_bp"] = (
            attended * 10000 // entry["total"] if entry["total"] else 0
        )
        report.append(entry)
    return report


# --------------------------------------------------------------------------
# Money: arrears and billing
# --------------------------------------------------------------------------

def arrears_report(store, on_date=None):
    """Unpaid charges past their due date, oldest first.

    Each row carries the child's primary guardian contact when one is
    linked (``primary_guardian_*`` fields, otherwise ``None``).
    """
    on_date = _resolve_date(on_date)
    rows = _rows(
        store,
        """
        SELECT ch.*, c.first_name AS first_name, c.last_name AS last_name,
               g.full_name AS primary_guardian_name,
               g.email AS primary_guardian_email,
               g.phone AS primary_guardian_phone
        FROM charges ch
        JOIN children c ON c.id = ch.child_id
        LEFT JOIN child_guardians cg
               ON cg.child_id = c.id AND cg.is_primary = 1
        LEFT JOIN guardians g ON g.id = cg.guardian_id
        WHERE ch.status IN ('open', 'partially_paid')
          AND ch.total_cents > ch.paid_cents
          AND ch.due_date < ?
        ORDER BY ch.due_date, ch.id
        """,
        (on_date,),
    )
    for row in rows:
        row["child_name"] = _child_name(row)
        row["balance_cents"] = int(row["total_cents"]) - int(row["paid_cents"])
        row["days_overdue"] = days_between(row["due_date"], on_date)
        row["guardian_name"] = row["primary_guardian_name"]
        row["guardian_email"] = row["primary_guardian_email"]
        row["guardian_phone"] = row["primary_guardian_phone"]
    return rows


def _empty_billing_bucket():
    return {
        "charge_count": 0,
        "billed_cents": 0,
        "amount_cents": 0,
        "discount_cents": 0,
        "tax_cents": 0,
        "total_cents": 0,
        "paid_cents": 0,
        "balance_cents": 0,
    }


def billing_report(store, period):
    """Billing totals for one ``YYYY-MM`` period, overall and by kind.

    Voided charges are excluded. ``billed_cents`` is the gross amount
    before discount and tax (same value as ``amount_cents``), so
    ``billed - discount + tax = total`` and ``total - paid = balance``.
    """
    period = validate_period(period)
    period_bounds(period)  # validates the month is real
    rows = _rows(
        store,
        """
        SELECT kind, COUNT(*) AS charge_count,
               COALESCE(SUM(amount_cents), 0) AS amount_cents,
               COALESCE(SUM(discount_cents), 0) AS discount_cents,
               COALESCE(SUM(tax_cents), 0) AS tax_cents,
               COALESCE(SUM(total_cents), 0) AS total_cents,
               COALESCE(SUM(paid_cents), 0) AS paid_cents
        FROM charges
        WHERE period = ? AND status <> 'voided'
        GROUP BY kind
        """,
        (period,),
    )
    by_kind = {kind: _empty_billing_bucket() for kind in CHARGE_KINDS}
    totals = _empty_billing_bucket()
    for row in rows:
        bucket = by_kind.setdefault(row["kind"], _empty_billing_bucket())
        for target in (bucket, totals):
            target["charge_count"] += int(row["charge_count"])
            target["amount_cents"] += int(row["amount_cents"])
            target["billed_cents"] += int(row["amount_cents"])
            target["discount_cents"] += int(row["discount_cents"])
            target["tax_cents"] += int(row["tax_cents"])
            target["total_cents"] += int(row["total_cents"])
            target["paid_cents"] += int(row["paid_cents"])
            target["balance_cents"] += int(row["total_cents"]) - int(
                row["paid_cents"]
            )
    return {"period": period, **totals, "by_kind": by_kind}


# --------------------------------------------------------------------------
# Waitlist, expiry, incidents, children
# --------------------------------------------------------------------------

def waitlist_report(store, on_date=None):
    """Waiting/offered waitlist rows, highest priority first."""
    on_date = _resolve_date(on_date)
    rows = _rows(
        store,
        """
        SELECT w.*, c.first_name AS first_name, c.last_name AS last_name,
               c.date_of_birth AS date_of_birth,
               g.name AS desired_group_name
        FROM waitlist w
        JOIN children c ON c.id = w.child_id
        LEFT JOIN "groups" g ON g.id = w.desired_group_id
        WHERE w.status IN ('waiting', 'offered')
        ORDER BY w.priority DESC, w.applied_date, w.id
        """,
    )
    for row in rows:
        row["child_name"] = _child_name(row)
        row["waiting_days"] = max(days_between(row["applied_date"], on_date), 0)
        row["age_months"] = _safe_age_months(row["date_of_birth"], on_date)
    return rows


def expiry_report(store, on_date=None):
    """Documents and staff certifications expired or expiring soon.

    "Soon" means within the ``document_warn_days`` setting. Each row
    carries ``state`` (``expired``/``expiring``) and a signed
    ``days_until_expiry`` (negative when already expired).
    """
    on_date = _resolve_date(on_date)
    warn_days = _warn_days(store)
    warn_until = add_days(on_date, warn_days)

    documents = _rows(
        store,
        """
        SELECT d.*, c.first_name AS first_name, c.last_name AS last_name
        FROM documents d
        JOIN children c ON c.id = d.child_id
        WHERE d.expiry_date <> '' AND d.expiry_date <= ?
        ORDER BY d.expiry_date, d.id
        """,
        (warn_until,),
    )
    for row in documents:
        row["child_name"] = _child_name(row)
        row["state"] = expiry_state(row["expiry_date"], on_date, warn_days)
        row["days_until_expiry"] = days_between(on_date, row["expiry_date"])

    certifications = _rows(
        store,
        """
        SELECT id AS staff_id, full_name AS staff_name, role,
               certification_expiry AS expiry_date
        FROM staff
        WHERE active = 1 AND certification_expiry <> ''
          AND certification_expiry <= ?
        ORDER BY certification_expiry, id
        """,
        (warn_until,),
    )
    for row in certifications:
        row["state"] = expiry_state(row["expiry_date"], on_date, warn_days)
        row["days_until_expiry"] = days_between(on_date, row["expiry_date"])

    return {
        "on_date": on_date,
        "warn_days": warn_days,
        "documents": documents,
        "certifications": certifications,
    }


def incident_report(store, start_date, end_date):
    """Incident counts by type and severity plus the rows, inclusive."""
    start_date = validate_date(start_date, field="start_date")
    end_date = validate_date(end_date, field="end_date")
    if end_date < start_date:
        raise ValidationError("end_date must not be before start_date")

    rows = _rows(
        store,
        """
        SELECT i.*, c.first_name AS first_name, c.last_name AS last_name,
               s.full_name AS reported_by_name
        FROM incidents i
        JOIN children c ON c.id = i.child_id
        LEFT JOIN staff s ON s.id = i.reported_by_staff_id
        WHERE i.incident_date >= ? AND i.incident_date <= ?
        ORDER BY i.incident_date, i.id
        """,
        (start_date, end_date),
    )
    by_type = {kind: 0 for kind in INCIDENT_TYPES}
    by_severity = {severity: 0 for severity in SEVERITIES}
    for row in rows:
        row["child_name"] = _child_name(row)
        if row["incident_type"] in by_type:
            by_type[row["incident_type"]] += 1
        if row["severity"] in by_severity:
            by_severity[row["severity"]] += 1
    return {
        "start_date": start_date,
        "end_date": end_date,
        "total": len(rows),
        "by_type": by_type,
        "by_severity": by_severity,
        "rows": rows,
    }


def children_report(store, on_date=None):
    """Enrolled children with group, age, guardian, plan, and balance.

    ``on_date`` (default today) drives ``age_months`` and which tuition
    plan counts as current.
    """
    on_date = _resolve_date(on_date)
    rows = _rows(
        store,
        """
        SELECT c.id AS child_id, c.first_name, c.last_name,
               c.date_of_birth, c.group_id, c.status, c.enrollment_date,
               g.name AS group_name,
               gu.full_name AS primary_guardian_name,
               gu.email AS primary_guardian_email,
               gu.phone AS primary_guardian_phone,
               (SELECT p.name FROM child_plans cp
                 JOIN tuition_plans p ON p.id = cp.plan_id
                 WHERE cp.child_id = c.id AND cp.start_date <= ?
                   AND (cp.end_date = '' OR cp.end_date >= ?)
                 ORDER BY cp.start_date DESC, cp.id DESC LIMIT 1) AS plan_name,
               (SELECT COALESCE(SUM(total_cents - paid_cents), 0) FROM charges
                 WHERE child_id = c.id
                   AND status IN ('open', 'partially_paid'))
                   AS open_balance_cents
        FROM children c
        LEFT JOIN "groups" g ON g.id = c.group_id
        LEFT JOIN child_guardians cg
               ON cg.child_id = c.id AND cg.is_primary = 1
        LEFT JOIN guardians gu ON gu.id = cg.guardian_id
        WHERE c.status = 'enrolled'
        ORDER BY c.id
        """,
        (on_date, on_date),
    )
    for row in rows:
        row["id"] = row["child_id"]
        row["child_name"] = _child_name(row)
        row["age_months"] = _safe_age_months(row["date_of_birth"], on_date)
        row["guardian_name"] = row["primary_guardian_name"]
        row["open_balance_cents"] = int(row["open_balance_cents"])
    return rows
