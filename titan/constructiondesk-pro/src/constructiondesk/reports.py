"""Read-only reports for ConstructionDesk Pro.

Every function takes a store (with a ``conn`` sqlite3 connection using a
Row factory) as its first argument and returns plain dicts/lists.  Dates
are ``YYYY-MM-DD`` strings and money is always integer cents (keys end in
``_cents``).  Material quantities are decimal strings, mirroring the
service layer, so no float ever enters a total.

Column names are resolved against the live schema (``PRAGMA
table_info``) with a small alias table, so reports keep working if a
column is spelled ``qty_received`` rather than ``received_qty`` and
similar.  Nothing in this module writes to the database.

Status handling is deliberately forgiving: a record counts as *open*
unless its status is a known terminal spelling, so new intermediate
statuses never silently disappear from a report.  Voided invoices and
expenses (``voided`` flag or ``void``/``voided`` status) are excluded
from every money total.  Only approved/accepted change orders revise a
contract; if the table has no status column at all, every change order
counts.
"""

import functools
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from constructiondesk import domain
from constructiondesk.errors import NotFoundError, ValidationError

__all__ = [
    "dashboard",
    "project_summary",
    "budget_vs_actual",
    "arrears",
    "task_schedule",
    "material_shortages",
    "subcontractor_workload",
    "monthly_cashflow",
]

# Statuses that mean "no longer open" per workflow.
_PROJECT_DONE = frozenset({"completed", "complete", "done", "finished",
                           "closed", "handed_over", "handover"})
# Not "active" for dashboard purposes (includes on-hold spellings).
_PROJECT_DEAD = frozenset({"cancelled", "canceled", "void", "voided",
                           "on_hold", "paused", "suspended"})
# Excluded from total contract value: only cancelled projects.  An
# on-hold (or completed) project's contract is still real money.
_PROJECT_CANCELLED = frozenset({"cancelled", "canceled", "void",
                                "voided"})
_TASK_DONE = frozenset({"completed", "complete", "done", "finished"})
_TASK_DEAD = frozenset({"cancelled", "canceled", "void", "voided"})
_SUBCONTRACT_DEAD = frozenset({"cancelled", "canceled", "rejected",
                               "void", "voided", "terminated"})
_CHANGE_APPROVED = frozenset({"approved", "accepted", "signed",
                              "confirmed"})
_SAFETY_FAIL = frozenset({"fail", "failed", "failure", "non_compliant",
                          "noncompliant", "action_required"})
_SAFETY_CLOSED = frozenset({"resolved", "closed", "done", "completed",
                            "complete", "fixed", "cancelled", "canceled"})

# Logical field -> candidate column names, most preferred first.
_ALIASES = {
    "amount_cents": ("amount_cents", "total_cents", "value_cents",
                     "cents"),
    "contract_cents": ("contract_cents", "contract_value_cents",
                       "value_cents", "amount_cents"),
    "planned_cents": ("planned_cents", "budget_cents", "amount_cents"),
    "agreed_cents": ("agreed_cents", "contract_cents", "amount_cents",
                     "value_cents"),
    "unit_cost_cents": ("unit_cost_cents", "cost_cents", "price_cents"),
    "issue_date": ("issue_date", "issued_date", "issued_on", "date",
                   "created_at"),
    "due_date": ("due_date", "due", "due_on"),
    "expense_date": ("expense_date", "date", "spent_date", "created_at"),
    "payment_date": ("payment_date", "paid_date", "paid_on", "date",
                     "created_at"),
    "check_date": ("check_date", "inspection_date", "date",
                   "created_at"),
    "corrective_due": ("corrective_due", "corrective_due_date",
                       "due_date", "fix_by"),
    "resolved_date": ("resolved_date", "resolved_on", "closed_date",
                      "completed_date"),
    "start_date": ("start_date", "starts_on", "start"),
    "end_date": ("end_date", "ends_on", "end", "finish_date"),
    "progress_percent": ("progress_percent", "progress", "percent",
                         "percent_complete", "completion_percent"),
    "milestone": ("milestone", "is_milestone"),
    "depends_on_id": ("depends_on_id", "dependency_id",
                      "predecessor_id", "depends_on"),
    "number": ("number", "invoice_number", "reference", "ref"),
    "planned_qty": ("planned_qty_milli", "planned_qty",
                    "planned_quantity", "qty_planned",
                    "quantity_planned"),
    "received_qty": ("received_qty_milli", "received_qty",
                     "received_quantity", "qty_received",
                     "quantity_received", "delivered_qty"),
    "used_qty": ("used_qty_milli", "used_qty", "used_quantity",
                 "qty_used", "quantity_used", "consumed_qty"),
    "on_hand_qty": ("on_hand_qty_milli", "on_hand_qty", "on_hand",
                    "stock_qty", "quantity", "qty_on_hand",
                    "balance_qty"),
    "voided": ("voided", "is_voided", "void"),
    "result": ("result", "outcome", "verdict"),
    "manager": ("manager", "project_manager", "site_manager"),
    "site_address": ("site_address", "address", "site", "location"),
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


def _has(row, logical):
    return any(name in row for name in _ALIASES.get(logical, (logical,)))


def _int(value, default=0):
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _qty(value):
    """Parse a material quantity (decimal string / int / float) exactly."""
    if value is None or isinstance(value, bool):
        return Decimal(0)
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return number if number.is_finite() else Decimal(0)


def _qty_str(number):
    """Canonical decimal string: no exponent, no trailing zeros."""
    text = format(number.normalize(), "f") if number else "0"
    return text


def _get_qty(row, logical):
    """Quantity in whole units; ``*_milli`` columns are thousandths."""
    for name in _ALIASES.get(logical, (logical,)):
        if name in row:
            value = _qty(row[name])
            return value / 1000 if name.endswith("_milli") else value
    return Decimal(0)


def _status(row, default=""):
    return str(row.get("status") or default).strip().lower() \
        .replace("-", "_").replace(" ", "_")


def _is_voided(row):
    if _get(row, "voided", 0):
        return True
    return _status(row) in ("void", "voided")


def _parse_date(value, field):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        value = value.isoformat()
    try:
        return date.fromisoformat(domain.validate_date(value))
    except (ValidationError, AttributeError, TypeError):
        raise ValidationError(
            f"{field} must be a real date (YYYY-MM-DD), got {value!r}."
        ) from None


def _validate_id(value, field="project_id"):
    if isinstance(value, bool) or not isinstance(value, int) \
            or value <= 0:
        raise ValidationError(
            f"{field} must be a positive whole number, got {value!r}.")
    return value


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


def _days_between(earlier, later):
    try:
        return (date.fromisoformat(later)
                - date.fromisoformat(earlier)).days
    except ValueError:
        return 0


# ---------------------------------------------------------------------------
# Shared aggregates
# ---------------------------------------------------------------------------

def _project_rows(store):
    return _rows(store, "projects")


def _client_names(store):
    return {c.get("id"): c.get("name", "") for c in _rows(store, "clients")}


def _revised_contracts(store):
    """``{project_id: revised contract cents}`` from raw rows."""
    revised = {}
    for project in _project_rows(store):
        revised[project.get("id")] = _int(_get(project, "contract_cents"))
    for order in _rows(store, "change_orders"):
        if "status" in order and _status(order) not in _CHANGE_APPROVED:
            continue
        pid = order.get("project_id")
        revised[pid] = revised.get(pid, 0) + _int(
            _get(order, "amount_cents"))
    return revised


def _invoice_payments(store):
    """``{invoice_id: paid cents}`` (payments link by invoice)."""
    paid = {}
    for payment in _rows(store, "payments"):
        invoice_id = payment.get("invoice_id")
        if invoice_id is None:
            continue
        paid[invoice_id] = paid.get(invoice_id, 0) + _int(
            _get(payment, "amount_cents"))
    return paid


def _live_invoices(store):
    return [inv for inv in _rows(store, "invoices")
            if not _is_voided(inv)]


def _live_expenses(store):
    return [exp for exp in _rows(store, "expenses")
            if not _is_voided(exp)]


def _task_open(task):
    return _status(task, "pending") not in _TASK_DONE | _TASK_DEAD \
        and _int(_get(task, "progress_percent")) < 100


def _safety_open_fail(check):
    if str(_get(check, "result") or "").strip().lower() \
            .replace("-", "_").replace(" ", "_") not in _SAFETY_FAIL:
        return False
    if _date_part(_get(check, "resolved_date")):
        return False
    if _int(check.get("resolved")):
        return False
    return _status(check) not in _SAFETY_CLOSED


def _subcontract_committed(row):
    """Committed = active or completed (drafts are not commitments)."""
    return _status(row, "draft") not in _SUBCONTRACT_DEAD | {"draft"}


def _project_is_active(project):
    return _status(project, "active") not in _PROJECT_DONE | _PROJECT_DEAD


# ---------------------------------------------------------------------------
# Snapshot locking
# ---------------------------------------------------------------------------

def _snapshot(func):
    """Run a report against one consistent snapshot.

    Uses the store's read transaction (which also holds its lock)
    when available, so a concurrent writer cannot change rows
    halfway through a multi-table report.  Minimal fake stores with
    only ``conn`` still work.
    """
    @functools.wraps(func)
    def wrapper(store, *args, **kwargs):
        read_transaction = getattr(store, "read_transaction", None)
        if callable(read_transaction):
            context = read_transaction()
        elif getattr(store, "lock", None) is not None:
            context = store.lock
        else:
            context = nullcontext()
        with context:
            return func(store, *args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@_snapshot
def dashboard(store, today):
    """Headline numbers for ``today`` (``YYYY-MM-DD`` or a date).

    * ``projects_by_status`` / ``active_projects``: every project counted
      under its stored status; "active" here means planned or actively
      running -- completed, cancelled and on-hold projects are not
      counted (an unknown intermediate status still counts as active).
      ``active_project_ids`` lists exactly those projects.
    * ``overdue_tasks``: open tasks due before today.
      ``milestones_due_14d``: open milestone tasks due today..today+14.
    * ``open_safety_fails``: failed safety checks not yet resolved.
    * ``overdue_invoices`` / ``outstanding_cents``: live invoices past
      their due date with a positive balance, and the total positive
      balance across all live invoices (an overpaid invoice never
      offsets another project's debt).
    * ``total_contract_cents``: revised contract value (base contract
      plus approved change orders) over every project except cancelled
      ones -- on-hold and completed contracts still count.
    * ``total_expenses_cents``: all non-voided expenses.
    * ``projects_at_risk``: active projects with at least one risk
      signal -- overdue tasks, open safety fails, overdue invoices,
      spend (expenses + committed subcontracts) above the revised
      contract, or an end date already passed.  Each entry carries its
      ``reasons`` list; sorted by project id.
    """
    today_date = _parse_date(today, "today")
    today_str = today_date.isoformat()
    horizon = _shift(today_date, 14).isoformat()

    projects = _project_rows(store)
    by_status = {}
    for project in projects:
        status = _status(project, "active") or "active"
        by_status[status] = by_status.get(status, 0) + 1
    active = [p for p in projects if _project_is_active(p)]
    active_ids = {p.get("id") for p in active}

    overdue_tasks = 0
    milestones_due = 0
    overdue_by_project = {}
    for task in _rows(store, "tasks"):
        if not _task_open(task):
            continue
        due = _date_part(_get(task, "due_date"))
        if due and due < today_str:
            overdue_tasks += 1
            pid = task.get("project_id")
            overdue_by_project[pid] = overdue_by_project.get(pid, 0) + 1
        if _int(_get(task, "milestone")) and due \
                and today_str <= due <= horizon:
            milestones_due += 1

    open_safety = 0
    safety_by_project = {}
    for check in _rows(store, "safety_checks"):
        if _safety_open_fail(check):
            open_safety += 1
            pid = check.get("project_id")
            safety_by_project[pid] = safety_by_project.get(pid, 0) + 1

    paid_by_invoice = _invoice_payments(store)
    overdue_invoices = 0
    outstanding = 0
    overdue_invoice_by_project = {}
    for invoice in _live_invoices(store):
        balance = _int(_get(invoice, "amount_cents")) \
            - paid_by_invoice.get(invoice.get("id"), 0)
        if balance <= 0:
            continue
        outstanding += balance
        due = _date_part(_get(invoice, "due_date"))
        if due and due < today_str:
            overdue_invoices += 1
            pid = invoice.get("project_id")
            overdue_invoice_by_project[pid] = \
                overdue_invoice_by_project.get(pid, 0) + 1

    revised = _revised_contracts(store)
    total_contract = sum(
        revised.get(p.get("id"), 0) for p in projects
        if _status(p, "active") not in _PROJECT_CANCELLED)

    expenses = _live_expenses(store)
    total_expenses = sum(_int(_get(e, "amount_cents")) for e in expenses)
    expenses_by_project = {}
    for expense in expenses:
        pid = expense.get("project_id")
        expenses_by_project[pid] = expenses_by_project.get(pid, 0) \
            + _int(_get(expense, "amount_cents"))

    committed_by_project = {}
    for subcontract in _rows(store, "subcontracts"):
        if not _subcontract_committed(subcontract):
            continue
        pid = subcontract.get("project_id")
        committed_by_project[pid] = committed_by_project.get(pid, 0) \
            + _int(_get(subcontract, "agreed_cents"))

    at_risk = []
    for project in active:
        pid = project.get("id")
        reasons = []
        if overdue_by_project.get(pid):
            reasons.append("overdue_tasks")
        if safety_by_project.get(pid):
            reasons.append("open_safety_fails")
        if overdue_invoice_by_project.get(pid):
            reasons.append("overdue_invoices")
        spend = expenses_by_project.get(pid, 0) \
            + committed_by_project.get(pid, 0)
        if spend > revised.get(pid, 0):
            reasons.append("over_contract_spend")
        end = _date_part(_get(project, "end_date"))
        if end and end < today_str:
            reasons.append("past_end_date")
        if reasons:
            at_risk.append({
                "project_id": pid,
                "name": project.get("name", ""),
                "status": _status(project, "active"),
                "reasons": reasons,
                "overdue_tasks": overdue_by_project.get(pid, 0),
                "open_safety_fails": safety_by_project.get(pid, 0),
                "overdue_invoices":
                    overdue_invoice_by_project.get(pid, 0),
                "revised_contract_cents": revised.get(pid, 0),
                "expenses_cents": expenses_by_project.get(pid, 0),
                "committed_subcontracts_cents":
                    committed_by_project.get(pid, 0),
            })
    at_risk.sort(key=lambda r: r["project_id"] or 0)

    return {
        "today": today_str,
        "clients": len(_rows(store, "clients")),
        "projects": len(projects),
        "projects_by_status": dict(sorted(by_status.items())),
        "active_projects": len(active),
        "active_project_ids": sorted(
            pid for pid in active_ids if pid is not None),
        "overdue_tasks": overdue_tasks,
        "milestones_due_14d": milestones_due,
        "open_safety_fails": open_safety,
        "overdue_invoices": overdue_invoices,
        "outstanding_cents": outstanding,
        "total_contract_cents": total_contract,
        "total_expenses_cents": total_expenses,
        "projects_at_risk": at_risk,
    }


# ---------------------------------------------------------------------------
# Per-project reports
# ---------------------------------------------------------------------------

def _find_project(store, project_id):
    _validate_id(project_id)
    for project in _project_rows(store):
        if project.get("id") == project_id:
            return project
    raise NotFoundError(f"project {project_id} not found.")


def _raw_project_balance(store, project_id):
    """project_balance() computed from raw rows (service fallback)."""
    project = _find_project(store, project_id)
    contract = _int(_get(project, "contract_cents"))
    revised = _revised_contracts(store).get(project_id, contract)
    paid_by_invoice = _invoice_payments(store)
    invoiced = 0
    paid = 0
    for invoice in _live_invoices(store):
        if invoice.get("project_id") != project_id:
            continue
        invoiced += _int(_get(invoice, "amount_cents"))
        paid += paid_by_invoice.get(invoice.get("id"), 0)
    expenses = sum(
        _int(_get(e, "amount_cents")) for e in _live_expenses(store)
        if e.get("project_id") == project_id)
    budget_planned = sum(
        _int(_get(line, "planned_cents"))
        for line in _rows(store, "budget_lines")
        if line.get("project_id") == project_id)
    committed = sum(
        _int(_get(sub, "agreed_cents"))
        for sub in _rows(store, "subcontracts")
        if sub.get("project_id") == project_id
        and _subcontract_committed(sub))
    return {
        "contract_cents": contract,
        "revised_contract_cents": revised,
        "invoiced_cents": invoiced,
        "paid_cents": paid,
        "outstanding_cents": invoiced - paid,
        "expenses_cents": expenses,
        "budget_planned_cents": budget_planned,
        "committed_subcontracts_cents": committed,
        "remaining_to_invoice_cents": revised - invoiced,
    }


@_snapshot
def project_summary(store, project_id):
    """One project: identity, balance, task/safety/material counters.

    Money comes from ``ConstructionService.project_balance`` when the
    service layer is available (single source of truth), falling back
    to the same arithmetic over raw rows.  Raises NotFoundError for an
    unknown project and ValidationError for a malformed id.
    """
    project = _find_project(store, project_id)
    balance = None
    try:
        from constructiondesk.services import ConstructionService
        result = ConstructionService(store).project_balance(project_id)
        if isinstance(result, dict) and result:
            balance = {str(k): _int(v) if str(k).endswith("_cents")
                       else v for k, v in result.items()}
    except Exception:
        balance = None
    if balance is None:
        balance = _raw_project_balance(store, project_id)
    else:
        for key, value in _raw_project_balance(store, project_id).items():
            balance.setdefault(key, value)

    tasks = [t for t in _rows(store, "tasks")
             if t.get("project_id") == project_id]
    open_tasks = [t for t in tasks if _task_open(t)]
    safety = [c for c in _rows(store, "safety_checks")
              if c.get("project_id") == project_id]
    summary = {
        "project_id": project_id,
        "name": project.get("name", ""),
        "client_id": project.get("client_id"),
        "client_name": _client_names(store).get(
            project.get("client_id"), ""),
        "status": _status(project, "active"),
        "site_address": _get(project, "site_address", "") or "",
        "manager": _get(project, "manager", "") or "",
        "start_date": _date_part(_get(project, "start_date")) or None,
        "end_date": _date_part(_get(project, "end_date")) or None,
        "tasks_total": len(tasks),
        "tasks_open": len(open_tasks),
        "tasks_completed": len(tasks) - len(open_tasks) - sum(
            1 for t in tasks if _status(t) in _TASK_DEAD),
        "milestones_total": sum(
            1 for t in tasks if _int(_get(t, "milestone"))),
        "milestones_open": sum(
            1 for t in open_tasks if _int(_get(t, "milestone"))),
        "safety_checks": len(safety),
        "open_safety_fails": sum(
            1 for c in safety if _safety_open_fail(c)),
        "daily_logs": sum(
            1 for log in _rows(store, "daily_logs")
            if log.get("project_id") == project_id),
        "material_shortages": sum(
            1 for row in material_shortages(store)
            if row["project_id"] == project_id),
    }
    summary.update(balance)
    return summary


@_snapshot
def budget_vs_actual(store, project_id):
    """Planned vs actual spend per budget category for one project.

    Actuals are non-voided expenses.  An expense linked to a budget
    line counts under that line's category; otherwise its own category
    is used.  Categories with spend but no budget line still appear
    (planned 0), and a ``total`` row sums everything.  ``variance_cents``
    is planned minus actual (negative means over budget).
    """
    _find_project(store, project_id)
    planned = {}
    line_category = {}
    for line in _rows(store, "budget_lines"):
        if line.get("project_id") != project_id:
            continue
        category = str(line.get("category") or "uncategorized")
        line_category[line.get("id")] = category
        planned[category] = planned.get(category, 0) \
            + _int(_get(line, "planned_cents"))
    actual = {}
    for expense in _live_expenses(store):
        if expense.get("project_id") != project_id:
            continue
        category = line_category.get(expense.get("budget_line_id")) \
            or str(expense.get("category") or "uncategorized")
        actual[category] = actual.get(category, 0) \
            + _int(_get(expense, "amount_cents"))
    rows = []
    for category in sorted(set(planned) | set(actual)):
        plan = planned.get(category, 0)
        spent = actual.get(category, 0)
        rows.append({
            "category": category,
            "planned_cents": plan,
            "actual_cents": spent,
            "variance_cents": plan - spent,
            "over_budget": spent > plan,
            "percent_spent": round(100.0 * spent / plan, 1)
            if plan else None,
        })
    total_planned = sum(planned.values())
    total_actual = sum(actual.values())
    return {
        "project_id": project_id,
        "categories": rows,
        "total": {
            "planned_cents": total_planned,
            "actual_cents": total_actual,
            "variance_cents": total_planned - total_actual,
            "over_budget": total_actual > total_planned,
            "percent_spent": round(100.0 * total_actual / total_planned, 1)
            if total_planned else None,
        },
    }


# ---------------------------------------------------------------------------
# Arrears / schedule / shortages / workload / cashflow
# ---------------------------------------------------------------------------

@_snapshot
def arrears(store, today):
    """Overdue live invoices with a positive balance, worst first.

    Sorted by days overdue (descending), then balance (descending),
    then invoice id, so output is deterministic.
    """
    today_str = _parse_date(today, "today").isoformat()
    paid_by_invoice = _invoice_payments(store)
    project_names = {p.get("id"): p.get("name", "")
                     for p in _project_rows(store)}
    client_names = _client_names(store)
    project_client = {p.get("id"): p.get("client_id")
                      for p in _project_rows(store)}
    rows = []
    for invoice in _live_invoices(store):
        amount = _int(_get(invoice, "amount_cents"))
        paid = paid_by_invoice.get(invoice.get("id"), 0)
        balance = amount - paid
        due = _date_part(_get(invoice, "due_date"))
        if balance <= 0 or not due or due >= today_str:
            continue
        pid = invoice.get("project_id")
        rows.append({
            "invoice_id": invoice.get("id"),
            "number": _get(invoice, "number"),
            "project_id": pid,
            "project_name": project_names.get(pid, ""),
            "client_id": project_client.get(pid),
            "client_name": client_names.get(project_client.get(pid), ""),
            "amount_cents": amount,
            "paid_cents": paid,
            "balance_cents": balance,
            "issue_date": _date_part(_get(invoice, "issue_date")) or None,
            "due_date": due,
            "days_overdue": _days_between(due, today_str),
        })
    rows.sort(key=lambda r: (-r["days_overdue"], -r["balance_cents"],
                             r["invoice_id"] or 0))
    return rows


@_snapshot
def task_schedule(store, project_id=None, today=None):
    """Tasks sorted by due date with overdue/blocked flags.

    ``today`` defaults to the real today; pass it for deterministic
    reports.  A task is ``blocked`` when its dependency exists and is
    not completed.  Tasks without a due date sort last.  Cancelled
    tasks are excluded; completed ones are included with
    ``overdue`` False so the schedule shows progress.
    """
    if project_id is not None:
        _find_project(store, project_id)
    today_str = _parse_date(
        today if today is not None else date.today(), "today").isoformat()
    tasks = [t for t in _rows(store, "tasks")
             if _status(t) not in _TASK_DEAD
             and (project_id is None
                  or t.get("project_id") == project_id)]
    by_id = {t.get("id"): t for t in _rows(store, "tasks")}
    project_names = {p.get("id"): p.get("name", "")
                     for p in _project_rows(store)}
    rows = []
    for task in tasks:
        due = _date_part(_get(task, "due_date")) or None
        dependency_id = _get(task, "depends_on_id")
        dependency = by_id.get(dependency_id) \
            if dependency_id is not None else None
        blocked = (dependency is not None and _task_open(dependency)) \
            or _status(task) == "blocked"
        rows.append({
            "task_id": task.get("id"),
            "project_id": task.get("project_id"),
            "project_name": project_names.get(task.get("project_id"), ""),
            "title": task.get("title", ""),
            "assignee": task.get("assignee", "") or "",
            "status": _status(task, "pending"),
            "progress_percent": _int(_get(task, "progress_percent")),
            "milestone": bool(_int(_get(task, "milestone"))),
            "due_date": due,
            "depends_on_id": dependency_id,
            "blocked": blocked,
            "overdue": bool(due and due < today_str
                            and _task_open(task)),
            "days_until_due": _days_between(today_str, due)
            if due else None,
        })
    rows.sort(key=lambda r: (r["due_date"] is None, r["due_date"] or "",
                             r["project_id"] or 0, r["task_id"] or 0))
    return rows


@_snapshot
def material_shortages(store):
    """Materials still short of plan, largest shortfall value first.

    A material is short when less has been received than planned, or
    when on-hand stock (received minus used, or the stored on-hand
    quantity) has run to zero while planned work remains.  Quantities
    are exact decimal strings; ``shortfall_value_cents`` values the
    missing quantity at unit cost, rounded half-up to whole cents.
    """
    project_names = {p.get("id"): p.get("name", "")
                     for p in _project_rows(store)}
    rows = []
    for material in _rows(store, "materials"):
        planned = _get_qty(material, "planned_qty")
        received = _get_qty(material, "received_qty")
        used = _get_qty(material, "used_qty")
        if _has(material, "on_hand_qty") \
                and _get(material, "on_hand_qty") is not None:
            on_hand = _get_qty(material, "on_hand_qty")
        else:
            on_hand = received - used
        shortfall = planned - received
        remaining_need = planned - used
        if shortfall <= 0 and not (on_hand <= 0 < remaining_need):
            continue
        unit_cost = _int(_get(material, "unit_cost_cents"))
        value = int((max(shortfall, Decimal(0)) * unit_cost)
                    .to_integral_value(rounding=ROUND_HALF_UP))
        rows.append({
            "material_id": material.get("id"),
            "project_id": material.get("project_id"),
            "project_name": project_names.get(
                material.get("project_id"), ""),
            "name": material.get("name", ""),
            "unit": material.get("unit", "") or "",
            "supplier": material.get("supplier", "") or "",
            "planned_qty": _qty_str(planned),
            "received_qty": _qty_str(received),
            "used_qty": _qty_str(used),
            "on_hand_qty": _qty_str(on_hand),
            "shortfall_qty": _qty_str(max(shortfall, Decimal(0))),
            "planned_qty_milli": int(planned * 1000),
            "received_qty_milli": int(received * 1000),
            "used_qty_milli": int(used * 1000),
            "on_hand_qty_milli": int(on_hand * 1000),
            "shortfall_qty_milli":
                int(max(shortfall, Decimal(0)) * 1000),
            "unit_cost_cents": unit_cost,
            "shortfall_value_cents": value,
        })
    rows.sort(key=lambda r: (-r["shortfall_value_cents"],
                             r["project_id"] or 0,
                             r["material_id"] or 0))
    return rows


@_snapshot
def subcontractor_workload(store):
    """Per-subcontractor committed work across all projects.

    Cancelled/rejected subcontracts are counted separately and never
    add to committed cents.  Every subcontractor appears, even with no
    subcontracts.  Sorted by name, then id.
    """
    stats = {}
    for sub in _rows(store, "subcontractors"):
        stats[sub.get("id")] = {
            "subcontractor_id": sub.get("id"),
            "name": sub.get("name", ""),
            "trade": sub.get("trade", "") or "",
            "subcontracts": 0,
            "active_subcontracts": 0,
            "completed_subcontracts": 0,
            "cancelled_subcontracts": 0,
            "projects": 0,
            "committed_cents": 0,
            "_project_ids": set(),
        }
    for contract in _rows(store, "subcontracts"):
        sid = contract.get("subcontractor_id")
        entry = stats.setdefault(sid, {
            "subcontractor_id": sid, "name": "", "trade":
            contract.get("trade", "") or "", "subcontracts": 0,
            "active_subcontracts": 0, "completed_subcontracts": 0,
            "cancelled_subcontracts": 0, "projects": 0,
            "committed_cents": 0, "_project_ids": set(),
        })
        entry["subcontracts"] += 1
        status = _status(contract, "active")
        if status in _SUBCONTRACT_DEAD:
            entry["cancelled_subcontracts"] += 1
            continue
        if _subcontract_committed(contract):
            entry["committed_cents"] += _int(
                _get(contract, "agreed_cents"))
        entry["_project_ids"].add(contract.get("project_id"))
        if status in _PROJECT_DONE:
            entry["completed_subcontracts"] += 1
        else:
            entry["active_subcontracts"] += 1
    rows = []
    for entry in stats.values():
        entry["projects"] = len(entry.pop("_project_ids"))
        rows.append(entry)
    rows.sort(key=lambda r: (r["name"] or "",
                             r["subcontractor_id"] or 0))
    return rows


@_snapshot
def monthly_cashflow(store):
    """Invoiced vs paid vs expenses grouped by ``YYYY-MM``.

    Invoices count by issue date (voided excluded), payments by payment
    date, expenses by expense date (voided excluded).  Months appearing
    in only one stream still appear with zeros elsewhere.
    ``net_cents`` is paid minus expenses.  Sorted chronologically.
    """
    months = {}

    def bucket(month):
        return months.setdefault(month, {
            "month": month,
            "invoiced_cents": 0,
            "paid_cents": 0,
            "expenses_cents": 0,
            "net_cents": 0,
        })

    for invoice in _live_invoices(store):
        when = _date_part(_get(invoice, "issue_date"))
        if len(when) >= 7:
            bucket(when[:7])["invoiced_cents"] += _int(
                _get(invoice, "amount_cents"))
    for payment in _rows(store, "payments"):
        when = _date_part(_get(payment, "payment_date"))
        if len(when) >= 7:
            bucket(when[:7])["paid_cents"] += _int(
                _get(payment, "amount_cents"))
    for expense in _live_expenses(store):
        when = _date_part(_get(expense, "expense_date"))
        if len(when) >= 7:
            bucket(when[:7])["expenses_cents"] += _int(
                _get(expense, "amount_cents"))
    rows = [months[m] for m in sorted(months)]
    for row in rows:
        row["net_cents"] = row["paid_cents"] - row["expenses_cents"]
    return rows
