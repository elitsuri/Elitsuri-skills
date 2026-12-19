"""Read-only reports for DentalDesk Pro.

Every function takes a store (with a ``conn`` sqlite3 connection using a
Row factory) as its first argument and returns plain dicts/lists.  Dates
are ``YYYY-MM-DD`` strings, datetimes are ``YYYY-MM-DDTHH:MM`` strings,
and money is always integer cents (keys end in ``_cents``).

Column names are resolved against the live schema (``PRAGMA
table_info``) with a small alias table, so reports keep working if a
column is spelled ``starts_at`` rather than ``start_at`` and similar.
Nothing in this module writes to the database.
"""

from datetime import date, datetime, timedelta

from dentaldesk import domain
from dentaldesk.errors import ValidationError

__all__ = [
    "dashboard",
    "arrears",
    "recalls_due",
    "dentist_workload",
    "revenue_by_month",
    "lab_due",
    "plan_progress",
]

# Statuses that mean "no longer open" for each workflow.  Anything else
# (scheduled, sent, in_lab, draft, approved, ...) counts as open, which
# keeps the reports correct if new intermediate statuses are added.
_APPOINTMENT_DEAD = frozenset({"cancelled", "canceled", "no_show"})
_APPOINTMENT_DONE = frozenset({"completed", "done", "finished"})
_LAB_CLOSED = frozenset(
    # ordered -> sent -> received -> fitted; only fitted/cancelled close.
    {"completed", "complete", "fitted", "cancelled", "canceled",
     "closed", "done"}
)
_PLAN_CLOSED = frozenset(
    {"completed", "complete", "cancelled", "canceled", "closed", "done"}
)
_ITEM_DONE = frozenset({"completed", "complete", "done"})
_ITEM_DEAD = frozenset({"cancelled", "canceled", "void", "voided"})

# Logical field -> candidate column names, most preferred first.
_ALIASES = {
    "start": ("start_at", "starts_at", "start", "start_time",
              "appointment_start", "scheduled_at"),
    "end": ("end_at", "ends_at", "end", "end_time", "appointment_end"),
    "charge_date": ("charge_date", "charged_date", "date", "created_at"),
    "payment_date": ("payment_date", "paid_date", "date", "created_at"),
    "amount_cents": ("amount_cents", "total_cents", "price_cents",
                     "cents"),
    "price_cents": ("price_cents", "amount_cents", "total_cents"),
    "cost_cents": ("cost_cents", "price_cents", "amount_cents"),
    "quantity": ("quantity", "stock_qty", "qty", "stock", "on_hand"),
    "reorder_level": ("reorder_level", "reorder_point", "min_quantity",
                      "minimum_quantity"),
    "due_date": ("due_date", "due", "recall_date"),
    "completed_date": ("completed_date", "completion_date",
                       "completed_at", "done_date"),
    "plan_id": ("plan_id", "treatment_plan_id"),
    "active": ("active", "is_active"),
    "voided": ("voided", "is_voided", "void"),
}


# ---------------------------------------------------------------------------
# Schema-adaptive row access
# ---------------------------------------------------------------------------

def _columns(store, table):
    rows = store.conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row[1] for row in rows]


def _rows(store, table):
    """All rows of ``table`` as dicts (empty list if the table is absent)."""
    cols = _columns(store, table)
    if not cols:
        return []
    order = " ORDER BY id" if "id" in cols else ""
    cur = store.conn.execute(f"SELECT * FROM {table}{order}")
    return [dict(row) for row in cur.fetchall()]


def _get(row, logical, default=None):
    """Fetch ``logical`` field from a row dict via the alias table."""
    for name in _ALIASES.get(logical, (logical,)):
        if name in row:
            return row[name]
    if logical in row:
        return row[logical]
    return default


def _int(value, default=0):
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_date(value, field):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        value = value.isoformat()
    try:
        return date.fromisoformat(domain.validate_date(value))
    except ValidationError:
        raise ValidationError(
            f"{field} must be a real date (YYYY-MM-DD), got {value!r}."
        ) from None


def _shift(day, days):
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > 0 else date.min


def _date_part(value):
    """``YYYY-MM-DD`` prefix of a date/datetime string, or ''."""
    if not value:
        return ""
    return str(value)[:10]


def _is_voided(row):
    voided = _get(row, "voided", 0)
    if voided:
        return True
    return str(row.get("status") or "").lower() in ("void", "voided")


def _recall_open(row):
    if _get(row, "completed_date"):
        return False
    status = str(row.get("status") or "").lower()
    return status not in ("completed", "complete", "done", "cancelled",
                          "canceled", "closed")


def _balances(store):
    """Per-patient (charged, paid, oldest_charge_date) from raw rows."""
    charged = {}
    oldest = {}
    for charge in _rows(store, "charges"):
        if _is_voided(charge):
            continue
        pid = charge.get("patient_id")
        charged[pid] = charged.get(pid, 0) + _int(
            _get(charge, "amount_cents"))
        when = _date_part(_get(charge, "charge_date"))
        if when and (pid not in oldest or when < oldest[pid]):
            oldest[pid] = when
    paid = {}
    for payment in _rows(store, "payments"):
        pid = payment.get("patient_id")
        paid[pid] = paid.get(pid, 0) + _int(_get(payment, "amount_cents"))
    return charged, paid, oldest


def _patient_names(store):
    return {p.get("id"): p.get("name", "") for p in _rows(store, "patients")}


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def dashboard(store, today):
    """Headline numbers for ``today`` (``YYYY-MM-DD`` or a date).

    * ``appointments_today``: appointments starting today that are not
      cancelled / no-show (completed ones still count).
    * ``scheduled_upcoming``: appointments starting after today whose
      status is still live (not cancelled, no-show, or completed).
    * ``charged_cents`` / ``paid_cents``: all-time non-voided charges
      and payments.  ``arrears_cents`` sums positive per-patient
      balances only (a patient in credit never offsets another's debt);
      ``arrears_patients`` counts those patients.
    * ``recalls_due``: open recalls due today through today+30;
      ``recalls_overdue``: open recalls due before today.
    * ``lab_open`` / ``lab_overdue``: open lab orders, and the subset
      past its due date.
    * ``low_supplies``: supplies with quantity <= reorder level.
    * ``open_plans``: treatment plans not completed or cancelled.
    * ``dentists`` counts active dentists when an ``active`` column
      exists; ``dentists_total`` always counts every dentist.
    """
    today_date = _parse_date(today, "today")
    today_str = today_date.isoformat()

    patients = _rows(store, "patients")
    dentists = _rows(store, "dentists")
    active_dentists = sum(
        1 for d in dentists if _int(_get(d, "active", 1), 1))
    has_active = any(_get(d, "active") is not None for d in dentists)

    appointments_today = 0
    scheduled_upcoming = 0
    for appt in _rows(store, "appointments"):
        status = str(appt.get("status") or "scheduled").lower()
        start_day = _date_part(_get(appt, "start"))
        if start_day == today_str and status not in _APPOINTMENT_DEAD:
            appointments_today += 1
        elif (start_day > today_str and status not in _APPOINTMENT_DEAD
              and status not in _APPOINTMENT_DONE):
            scheduled_upcoming += 1

    charged, paid, _oldest = _balances(store)
    arrears_cents = 0
    arrears_patients = 0
    for pid in set(charged) | set(paid):
        balance = charged.get(pid, 0) - paid.get(pid, 0)
        if balance > 0:
            arrears_cents += balance
            arrears_patients += 1

    due_limit = _shift(today_date, 30).isoformat()
    recalls_due_count = 0
    recalls_overdue = 0
    for recall in _rows(store, "recalls"):
        if not _recall_open(recall):
            continue
        due = _date_part(_get(recall, "due_date"))
        if not due:
            continue
        if due < today_str:
            recalls_overdue += 1
        elif due <= due_limit:
            recalls_due_count += 1

    lab_open = 0
    lab_overdue = 0
    for order in _rows(store, "lab_orders"):
        status = str(order.get("status") or "").lower()
        if status in _LAB_CLOSED:
            continue
        lab_open += 1
        due = _date_part(_get(order, "due_date"))
        if due and due < today_str:
            lab_overdue += 1

    low_supplies = sum(
        1 for s in _rows(store, "supplies")
        if _int(_get(s, "quantity")) <= _int(_get(s, "reorder_level"))
    )

    open_plans = sum(
        1 for p in _rows(store, "treatment_plans")
        if str(p.get("status") or "").lower() not in _PLAN_CLOSED
    )

    result = {
        "today": today_str,
        "patients": len(patients),
        "dentists": active_dentists if has_active else len(dentists),
        "dentists_total": len(dentists),
        "appointments_today": appointments_today,
        "scheduled_upcoming": scheduled_upcoming,
        "charged_cents": sum(charged.values()),
        "paid_cents": sum(paid.values()),
        "arrears_cents": arrears_cents,
        "arrears_patients": arrears_patients,
        "recalls_due": recalls_due_count,
        "recalls_overdue": recalls_overdue,
        "lab_open": lab_open,
        "lab_overdue": lab_overdue,
        "low_supplies": low_supplies,
        "open_plans": open_plans,
    }
    # Nested views of the same numbers for callers that prefer grouping.
    result["counts"] = {
        "patients": result["patients"],
        "dentists": result["dentists"],
        "appointments_today": appointments_today,
        "scheduled_upcoming": scheduled_upcoming,
    }
    result["money"] = {
        "charged_cents": result["charged_cents"],
        "paid_cents": result["paid_cents"],
        "arrears_cents": arrears_cents,
        "arrears_patients": arrears_patients,
    }
    return result


# ---------------------------------------------------------------------------
# Arrears
# ---------------------------------------------------------------------------

def arrears(store):
    """Patients owing money (balance > 0), largest balance first.

    Ties break by patient name, then id, so output is deterministic.
    ``oldest_charge_date`` is the earliest non-voided charge date.
    """
    charged, paid, oldest = _balances(store)
    names = _patient_names(store)
    rows = []
    for pid in set(charged) | set(paid):
        balance = charged.get(pid, 0) - paid.get(pid, 0)
        if balance <= 0:
            continue
        rows.append({
            "patient_id": pid,
            "name": names.get(pid, ""),
            "charged_cents": charged.get(pid, 0),
            "paid_cents": paid.get(pid, 0),
            "balance_cents": balance,
            "oldest_charge_date": oldest.get(pid),
        })
    rows.sort(key=lambda r: (-r["balance_cents"], r["name"] or "",
                             r["patient_id"] or 0))
    return rows


# ---------------------------------------------------------------------------
# Recalls
# ---------------------------------------------------------------------------

def recalls_due(store, today, within_days=30):
    """Open recalls due on/before ``today + within_days`` (overdue incl.).

    ``days_until`` is negative when overdue; ``overdue`` mirrors that.
    Sorted by due date, then patient name, then recall id.
    """
    today_date = _parse_date(today, "today")
    if isinstance(within_days, bool) or not isinstance(within_days, int):
        raise ValidationError("within_days must be a whole number.")
    if within_days < 0:
        raise ValidationError("within_days must not be negative.")
    if within_days > 3650:
        raise ValidationError("within_days must be at most 3650.")
    limit = _shift(today_date, within_days).isoformat()
    names = _patient_names(store)

    rows = []
    for recall in _rows(store, "recalls"):
        if not _recall_open(recall):
            continue
        due = _date_part(_get(recall, "due_date"))
        if not due or due > limit:
            continue
        try:
            due_date = date.fromisoformat(due)
        except ValueError:
            continue
        rows.append({
            "recall_id": recall.get("id"),
            "patient_id": recall.get("patient_id"),
            "patient_name": names.get(recall.get("patient_id"), ""),
            "recall_type": recall.get("recall_type", ""),
            "due_date": due,
            "days_until": (due_date - today_date).days,
            "overdue": due < today_date.isoformat(),
        })
    rows.sort(key=lambda r: (r["due_date"], r["patient_name"] or "",
                             r["recall_id"] or 0))
    return rows


# ---------------------------------------------------------------------------
# Dentist workload
# ---------------------------------------------------------------------------

def _minutes_between(start, end):
    """Whole minutes between two datetime strings (0 if unparseable)."""
    try:
        start_dt = datetime.fromisoformat(str(start).replace(" ", "T"))
        end_dt = datetime.fromisoformat(str(end).replace(" ", "T"))
    except (TypeError, ValueError):
        return 0
    seconds = (end_dt - start_dt).total_seconds()
    return max(0, int(seconds // 60))


def dentist_workload(store, start_date, end_date):
    """Per-dentist appointment load between two dates (inclusive).

    ``appointments`` excludes cancelled / no-show; ``completed`` counts
    completed ones; ``minutes`` sums durations of the counted
    appointments and ``completed_minutes`` only the completed subset.
    Every dentist appears, even with zero appointments in the range.
    Sorted by dentist name, then id.
    """
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")
    if end < start:
        raise ValidationError("end_date must not be before start_date.")
    start_str, end_str = start.isoformat(), end.isoformat()

    stats = {}
    for dentist in _rows(store, "dentists"):
        stats[dentist.get("id")] = {
            "dentist_id": dentist.get("id"),
            "name": dentist.get("name", ""),
            "appointments": 0,
            "completed": 0,
            "cancelled": 0,
            "no_show": 0,
            "minutes": 0,
            "completed_minutes": 0,
        }
    for appt in _rows(store, "appointments"):
        day = _date_part(_get(appt, "start"))
        if not (start_str <= day <= end_str):
            continue
        entry = stats.setdefault(appt.get("dentist_id"), {
            "dentist_id": appt.get("dentist_id"),
            "name": "",
            "appointments": 0,
            "completed": 0,
            "cancelled": 0,
            "no_show": 0,
            "minutes": 0,
            "completed_minutes": 0,
        })
        status = str(appt.get("status") or "scheduled").lower()
        if status in ("cancelled", "canceled"):
            entry["cancelled"] += 1
            continue
        if status == "no_show":
            entry["no_show"] += 1
            continue
        minutes = _minutes_between(_get(appt, "start"), _get(appt, "end"))
        entry["appointments"] += 1
        entry["minutes"] += minutes
        if status in _APPOINTMENT_DONE:
            entry["completed"] += 1
            entry["completed_minutes"] += minutes
    return sorted(stats.values(),
                  key=lambda r: (r["name"] or "", r["dentist_id"] or 0))


# ---------------------------------------------------------------------------
# Revenue by month
# ---------------------------------------------------------------------------

def revenue_by_month(store):
    """Charged (non-voided) and paid totals grouped by ``YYYY-MM``.

    Months appearing in only one of charges/payments still appear, with
    zero for the other side.  ``net_cents`` is paid minus charged.
    Sorted chronologically.
    """
    months = {}

    def bucket(month):
        return months.setdefault(month, {
            "month": month,
            "charged_cents": 0,
            "paid_cents": 0,
            "net_cents": 0,
        })

    for charge in _rows(store, "charges"):
        if _is_voided(charge):
            continue
        when = _date_part(_get(charge, "charge_date"))
        if len(when) >= 7:
            bucket(when[:7])["charged_cents"] += _int(
                _get(charge, "amount_cents"))
    for payment in _rows(store, "payments"):
        when = _date_part(_get(payment, "payment_date"))
        if len(when) >= 7:
            bucket(when[:7])["paid_cents"] += _int(
                _get(payment, "amount_cents"))
    rows = [months[m] for m in sorted(months)]
    for row in rows:
        row["net_cents"] = row["paid_cents"] - row["charged_cents"]
    return rows


# ---------------------------------------------------------------------------
# Lab orders due
# ---------------------------------------------------------------------------

def lab_due(store, today):
    """Open lab orders sorted by due date (earliest first).

    ``overdue`` is true when the due date is before ``today``;
    ``days_until`` is negative then.  Orders without a due date sort
    last with ``days_until`` of None.
    """
    today_date = _parse_date(today, "today")
    today_str = today_date.isoformat()
    names = _patient_names(store)

    rows = []
    for order in _rows(store, "lab_orders"):
        status = str(order.get("status") or "").lower()
        if status in _LAB_CLOSED:
            continue
        due = _date_part(_get(order, "due_date")) or None
        days_until = None
        if due:
            try:
                days_until = (date.fromisoformat(due) - today_date).days
            except ValueError:
                due = None
        rows.append({
            "lab_order_id": order.get("id"),
            "patient_id": order.get("patient_id"),
            "patient_name": names.get(order.get("patient_id"), ""),
            "lab_name": order.get("lab_name", ""),
            "work_type": order.get("work_type", ""),
            "tooth": order.get("tooth"),
            "due_date": due,
            "cost_cents": _int(_get(order, "cost_cents")),
            "status": order.get("status", ""),
            "days_until": days_until,
            "overdue": bool(due and due < today_str),
        })
    rows.sort(key=lambda r: (r["due_date"] is None, r["due_date"] or "",
                             r["lab_order_id"] or 0))
    return rows


# ---------------------------------------------------------------------------
# Treatment plan progress
# ---------------------------------------------------------------------------

def plan_progress(store):
    """Open treatment plans with item totals and completion percent.

    Cancelled items are excluded from every total.  ``percent_complete``
    is by item count (0-100, one decimal); ``percent_complete_cents``
    is the same by money.  A plan with no live items reports 0.
    Sorted by plan id.
    """
    names = _patient_names(store)
    dentists = {d.get("id"): d.get("name", "")
                for d in _rows(store, "dentists")}
    items_by_plan = {}
    for item in _rows(store, "plan_items"):
        items_by_plan.setdefault(_get(item, "plan_id"), []).append(item)

    rows = []
    for plan in _rows(store, "treatment_plans"):
        status = str(plan.get("status") or "").lower()
        if status in _PLAN_CLOSED:
            continue
        live = [
            i for i in items_by_plan.get(plan.get("id"), [])
            if str(i.get("status") or "").lower() not in _ITEM_DEAD
        ]
        done = [
            i for i in live
            if str(i.get("status") or "").lower() in _ITEM_DONE
            or _get(i, "completed_date")
        ]
        total_cents = sum(_int(_get(i, "price_cents")) for i in live)
        completed_cents = sum(_int(_get(i, "price_cents")) for i in done)
        rows.append({
            "plan_id": plan.get("id"),
            "patient_id": plan.get("patient_id"),
            "patient_name": names.get(plan.get("patient_id"), ""),
            "dentist_id": plan.get("dentist_id"),
            "dentist_name": dentists.get(plan.get("dentist_id"), ""),
            "title": plan.get("title", ""),
            "status": plan.get("status", ""),
            "items_total": len(live),
            "items_completed": len(done),
            "items_pending": len(live) - len(done),
            "total_cents": total_cents,
            "completed_cents": completed_cents,
            "remaining_cents": total_cents - completed_cents,
            "percent_complete": (
                round(100.0 * len(done) / len(live), 1) if live else 0.0
            ),
            "percent_complete_cents": (
                round(100.0 * completed_cents / total_cents, 1)
                if total_cents else 0.0
            ),
        })
    rows.sort(key=lambda r: r["plan_id"] or 0)
    return rows
