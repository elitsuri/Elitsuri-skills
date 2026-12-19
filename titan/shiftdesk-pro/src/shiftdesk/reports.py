"""Markdown reports for ShiftDesk Pro.

Every report is plain Markdown so it can be pasted into email, chat, or a
wiki without conversion.  All user-controlled text (names, roles, reasons)
is escaped for Markdown before interpolation, so a name containing ``|`` or
``*`` can never break a table or inject formatting.

The functions here read through the public store / scheduler contract only;
they never mutate state.
"""

from __future__ import annotations

import inspect
from datetime import date, timedelta
from typing import Any, Iterable, Optional

from . import domain
from .errors import NotFoundError, ShiftDeskError, ValidationError

#: Report ranges are capped so a typo cannot render millions of rows.
MAX_REPORT_RANGE_DAYS = 366

__all__ = [
    "escape_md",
    "weekly_schedule_md",
    "coverage_md",
    "labor_cost_md",
    "employee_hours_md",
    "dashboard_md",
]

_MD_SPECIALS = "\\|`*_[]<>#"
_PENDING = {"pending", "requested", "awaiting", "new", "open"}


# --------------------------------------------------------------------------
# Small shared helpers (also used by web.py)
# --------------------------------------------------------------------------

def escape_md(value: Any) -> str:
    """Escape *value* for safe inclusion in Markdown text / table cells."""
    text = "" if value is None else str(value)
    out = []
    for ch in text:
        if ch in _MD_SPECIALS:
            out.append("\\" + ch)
        elif ch in "\r\n":
            out.append(" <br> ")
        else:
            out.append(ch)
    return "".join(out).strip()


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    """Attribute / mapping lookup trying several field names."""
    for name in names:
        if obj is None:
            break
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        elif hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return default


def _as_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    parse = getattr(domain, "parse_date", None)
    if parse is not None:
        try:
            parsed = parse(value)
            if isinstance(parsed, date):
                return parsed
        except Exception:
            pass
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _fmt_minutes(minutes: Any) -> str:
    fmt = getattr(domain, "fmt_minutes", None)
    if fmt is not None:
        try:
            return str(fmt(int(minutes)))
        except Exception:
            pass
    minutes = int(minutes or 0)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _fmt_money(cents: Any) -> str:
    fmt = getattr(domain, "fmt_money", None)
    if fmt is not None:
        try:
            return str(fmt(int(round(float(cents)))))
        except Exception:
            pass
    cents = int(round(float(cents or 0)))
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100}.{cents % 100:02d}"


def _week_start(value: Any) -> date:
    day = _as_date(value) or date.today()
    fn = getattr(domain, "week_start_of", None)
    if fn is not None:
        try:
            result = _as_date(fn(day))
            if result is not None:
                return result
        except Exception:
            pass
    return day - timedelta(days=day.weekday())


def _params(fn: Any) -> list:
    try:
        return [
            p for p in inspect.signature(fn).parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD,
                          p.KEYWORD_ONLY)
        ]
    except (TypeError, ValueError):
        return []


def _call(fn: Any, *variants: tuple) -> Any:
    """Call *fn* with the first argument variant its signature accepts.

    Each variant is ``(args_tuple, kwargs_dict)``.  Signature binding is
    checked first so a ``TypeError`` raised *inside* the callee is never
    mistaken for a signature mismatch.  Date arguments are retried as ISO
    strings if the callee clearly chokes on ``date`` objects.
    """
    chosen = None
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        sig = None
    for args, kwargs in variants:
        if sig is None:
            chosen = (args, kwargs)
            break
        try:
            sig.bind(*args, **kwargs)
        except TypeError:
            continue
        chosen = (args, kwargs)
        break
    if chosen is None:
        chosen = variants[0]
    args, kwargs = chosen
    try:
        return fn(*args, **kwargs)
    except ShiftDeskError:
        raise
    except (TypeError, AttributeError, ValueError):
        iso_args = tuple(a.isoformat() if isinstance(a, date) else a
                         for a in args)
        iso_kwargs = {k: (v.isoformat() if isinstance(v, date) else v)
                      for k, v in kwargs.items()}
        if iso_args == args and iso_kwargs == kwargs:
            raise
        return fn(*iso_args, **iso_kwargs)


def _list_via(store: Any, method: str, date_from: Optional[date] = None,
              date_to: Optional[date] = None) -> list:
    """Call a store ``list_*`` method, adapting to its filter parameters."""
    fn = getattr(store, method, None)
    if fn is None:
        return []
    params = _params(fn)
    required = [p for p in params if p.default is inspect.Parameter.empty]
    names = [p.name for p in params]
    if not required:
        result = _call(fn, ((), {}))
    elif date_from is not None and len(required) >= 2:
        result = _call(fn, ((date_from, date_to), {}))
    elif date_from is not None and any(
            n in names for n in ("date_from", "from_date", "start", "week_start")):
        result = _call(fn, ((date_from,), {}))
    else:
        # A required filter we cannot supply generically (e.g. shift_id);
        # the caller handles that case separately.
        return []
    return list(result or [])


def employees(store: Any) -> list:
    return _list_via(store, "list_employees")


def employee_map(store: Any) -> dict:
    return {_get(e, "id"): e for e in employees(store)}


def shifts_in_range(store: Any, date_from: date, date_to: date) -> list:
    rows = _list_via(store, "list_shifts", date_from, date_to)
    kept = []
    for shift in rows:
        day = _as_date(_get(shift, "date", "day", "shift_date"))
        if day is not None and date_from <= day <= date_to:
            kept.append(shift)
    kept.sort(key=lambda s: (
        _as_date(_get(s, "date", "day")) or date.min,
        int(_get(s, "start_min", "start", default=0) or 0),
        str(_get(s, "role", default="")),
    ))
    return kept


def all_assignments(store: Any, shifts: Optional[Iterable] = None) -> list:
    fn = getattr(store, "list_assignments", None)
    if fn is None:
        return []
    params = _params(fn)
    required = [p for p in params if p.default is inspect.Parameter.empty]
    if not required:
        return list(_call(fn, ((), {})) or [])
    # Required filter (typically shift_id): fan out over the known shifts.
    rows: list = []
    for shift in (shifts or []):
        try:
            rows.extend(_call(fn, ((_get(shift, "id"),), {})) or [])
        except ShiftDeskError:
            continue
    return rows


def assignments_by_shift(store: Any, shifts: Iterable) -> dict:
    shifts = list(shifts)
    grouped: dict = {}
    for assignment in all_assignments(store, shifts):
        if _status(assignment) in ("declined", "cancelled", "rejected"):
            continue  # a declined assignment does not fill a slot
        grouped.setdefault(_get(assignment, "shift_id"), []).append(assignment)
    return grouped


def shift_day(shift: Any) -> Optional[date]:
    return _as_date(_get(shift, "date", "day", "shift_date"))


def shift_duration_minutes(shift: Any) -> int:
    fn = getattr(domain, "shift_minutes", None)
    if fn is not None:
        try:
            return int(fn(shift))
        except Exception:
            pass
    start = int(_get(shift, "start_min", "start", default=0) or 0)
    end = int(_get(shift, "end_min", "end", default=0) or 0)
    if end <= start:  # overnight shift
        end += 24 * 60
    return max(0, end - start)


def assigned_names(assignments: Iterable, emp_map: dict) -> list:
    names = []
    for assignment in assignments:
        emp_id = _get(assignment, "employee_id", "employee")
        employee = emp_map.get(emp_id)
        if employee is not None:
            names.append(str(_get(employee, "name", default=emp_id)))
        else:
            names.append(str(_get(assignment, "employee_name",
                                  default=f"#{emp_id}")))
    return names


def _status(obj: Any) -> str:
    return str(_get(obj, "status", "state", default="") or "").strip().lower()


def _check_range_days(start: date, end: date) -> None:
    """Reject report ranges over 366 days (unbounded-render DoS guard)."""
    days = (end - start).days + 1
    if days > MAX_REPORT_RANGE_DAYS:
        raise ValidationError(
            f"date range must be at most {MAX_REPORT_RANGE_DAYS} days, "
            f"got {days}"
        )


def _scheduler(store: Any):
    from .services import Scheduler  # local import: services may import us
    return Scheduler(store)


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

def weekly_schedule_md(store: Any, week_start: Any) -> str:
    """One Markdown table per day for the week containing *week_start*."""
    start = _week_start(week_start)
    if (date.max - start).days < 6:
        raise ValidationError("week_start is too close to 9999-12-31")
    end = start + timedelta(days=6)
    emp_map = employee_map(store)
    shifts = shifts_in_range(store, start, end)
    grouped = assignments_by_shift(store, shifts)
    by_day: dict = {}
    for shift in shifts:
        by_day.setdefault(shift_day(shift), []).append(shift)

    lines = [f"# Weekly schedule: {start.isoformat()} to {end.isoformat()}", ""]
    total_slots = total_filled = 0
    for offset in range(7):
        day = start + timedelta(days=offset)
        lines.append(f"## {day.strftime('%A')} {day.isoformat()}")
        lines.append("")
        day_shifts = by_day.get(day, [])
        if not day_shifts:
            lines.append("_No shifts scheduled._")
            lines.append("")
            continue
        lines.append("| Shift | Role | Time | Required skill | Assigned | "
                     "Filled | Missing | Status |")
        lines.append("| --- | --- | --- | --- | --- | ---: | ---: | --- |")
        for shift in day_shifts:
            headcount = int(_get(shift, "headcount", "needed", default=1) or 1)
            assigns = grouped.get(_get(shift, "id"), [])
            filled = len(assigns)
            missing = max(0, headcount - filled)
            if _status(shift) != "cancelled":
                # Cancelled shifts are listed but excluded from totals.
                total_slots += headcount
                total_filled += min(filled, headcount)
            names = ", ".join(escape_md(n)
                              for n in assigned_names(assigns, emp_map))
            lines.append(
                "| {sid} | {role} | {time} | {skill} | {names} | "
                "{filled}/{head} | {missing} | {status} |".format(
                    sid=escape_md(_get(shift, "id", default="")),
                    role=escape_md(_get(shift, "role", default="")),
                    time=f"{_fmt_minutes(_get(shift, 'start_min', default=0))}"
                         f"-{_fmt_minutes(_get(shift, 'end_min', default=0))}",
                    skill=escape_md(_get(shift, "required_skill", "skill",
                                         default="") or "-"),
                    names=names or "-",
                    filled=filled, head=headcount, missing=missing,
                    status=escape_md(_status(shift) or "-"),
                ))
        lines.append("")
    lines.append(f"**Week total:** {total_filled}/{total_slots} slots filled, "
                 f"{total_slots - total_filled} missing.")
    lines.append("")
    return "\n".join(lines)


def coverage_md(store: Any, date_from: Any, date_to: Any) -> str:
    """Per-day staffing coverage for an inclusive date range."""
    start, end = _as_date(date_from), _as_date(date_to)
    if start is None or end is None or end < start:
        return "# Coverage\n\n_Invalid date range._\n"
    _check_range_days(start, end)
    shifts = shifts_in_range(store, start, end)
    grouped = assignments_by_shift(store, shifts)
    per_day: dict = {}
    for shift in shifts:
        if _status(shift) == "cancelled":
            continue
        day = shift_day(shift)
        headcount = int(_get(shift, "headcount", "needed", default=1) or 1)
        filled = min(len(grouped.get(_get(shift, "id"), [])), headcount)
        bucket = per_day.setdefault(day, [0, 0, 0])  # shifts, slots, filled
        bucket[0] += 1
        bucket[1] += headcount
        bucket[2] += filled

    lines = [f"# Coverage: {start.isoformat()} to {end.isoformat()}", "",
             "| Date | Shifts | Slots | Filled | Missing | Coverage |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    total = [0, 0, 0]
    day = start
    while day <= end:
        bucket = per_day.get(day, [0, 0, 0])
        for i in range(3):
            total[i] += bucket[i]
        pct = (100.0 * bucket[2] / bucket[1]) if bucket[1] else 100.0
        lines.append(f"| {day.isoformat()} | {bucket[0]} | {bucket[1]} | "
                     f"{bucket[2]} | {bucket[1] - bucket[2]} | {pct:.0f}% |")
        if day >= end:  # avoid overflowing past 9999-12-31
            break
        day += timedelta(days=1)
    pct = (100.0 * total[2] / total[1]) if total[1] else 100.0
    lines.append(f"| **Total** | **{total[0]}** | **{total[1]}** | "
                 f"**{total[2]}** | **{total[1] - total[2]}** | "
                 f"**{pct:.0f}%** |")
    lines.append("")
    return "\n".join(lines)


def _labor_rows(result: Any, emp_map: dict) -> tuple:
    """Normalise Scheduler.labor_cost output to (rows, total_cents, total_min).

    Accepts the documented per-employee-plus-totals dict in its plausible
    shapes: a mapping of employee id to a detail dict / cents value, or a
    dict with an ``employees`` / ``per_employee`` / ``rows`` collection.
    """
    rows: list = []
    total_cents = total_minutes = None
    if not isinstance(result, dict):
        return rows, None, None
    for key in ("total_cents", "total_cost_cents", "total", "grand_total_cents",
                "total_cost"):
        if isinstance(result.get(key), (int, float)):
            total_cents = int(round(result[key]))
            break
    for key in ("total_minutes", "minutes_total"):
        if isinstance(result.get(key), (int, float)):
            total_minutes = int(result[key])
            break
    totals = result.get("totals")
    if isinstance(totals, dict):
        if total_cents is None and isinstance(
                totals.get("cost_cents"), (int, float)):
            total_cents = int(round(totals["cost_cents"]))
        if total_minutes is None and isinstance(
                totals.get("minutes"), (int, float)):
            total_minutes = int(totals["minutes"])

    collection = None
    for key in ("employees", "per_employee", "rows", "by_employee", "detail"):
        if isinstance(result.get(key), (dict, list)):
            collection = result[key]
            break
    if collection is None:
        collection = {k: v for k, v in result.items()
                      if not str(k).startswith("total")}

    items = collection.items() if isinstance(collection, dict) else (
        (_get(row, "employee_id", "id"), row) for row in collection)
    for emp_id, detail in items:
        if isinstance(detail, (int, float)):
            minutes, cents, name = None, int(round(detail)), None
        elif isinstance(detail, dict):
            minutes = _get(detail, "minutes", "total_minutes", "worked_minutes")
            cents = _get(detail, "cost_cents", "cents", "total_cents",
                         "amount_cents", "cost")
            name = _get(detail, "name", "employee_name")
            if emp_id is None:
                emp_id = _get(detail, "employee_id", "id")
        else:
            minutes = _get(detail, "minutes", "total_minutes")
            cents = _get(detail, "cost_cents", "cents", "total_cents", "cost")
            name = _get(detail, "name", "employee_name")
        if cents is None and minutes is None:
            continue
        employee = emp_map.get(emp_id)
        if name is None and employee is not None:
            name = _get(employee, "name")
        rows.append({
            "id": emp_id,
            "name": str(name if name is not None else f"#{emp_id}"),
            "minutes": int(minutes) if minutes is not None else None,
            "cents": int(round(float(cents))) if cents is not None else None,
        })
    rows.sort(key=lambda r: r["name"].lower())
    if total_cents is None and rows:
        total_cents = sum(r["cents"] or 0 for r in rows)
    if total_minutes is None and rows:
        total_minutes = sum(r["minutes"] or 0 for r in rows)
    return rows, total_cents, total_minutes


def labor_cost_md(store: Any, date_from: Any, date_to: Any) -> str:
    """Labor cost per employee for a range, via ``Scheduler.labor_cost``."""
    start, end = _as_date(date_from), _as_date(date_to)
    if start is None or end is None or end < start:
        return "# Labor cost\n\n_Invalid date range._\n"
    _check_range_days(start, end)
    emp_map = employee_map(store)
    result = _call(_scheduler(store).labor_cost, ((start, end), {}))
    rows, total_cents, total_minutes = _labor_rows(result, emp_map)

    lines = [f"# Labor cost: {start.isoformat()} to {end.isoformat()}", ""]
    if not rows:
        lines.append("_No assigned shifts in this range._")
        lines.append("")
        lines.append(f"**Total:** {_fmt_money(total_cents or 0)}")
        lines.append("")
        return "\n".join(lines)
    lines += ["| Employee | Hours | Cost |",
              "| --- | ---: | ---: |"]
    for row in rows:
        hours = (f"{row['minutes'] / 60:.2f}"
                 if row["minutes"] is not None else "-")
        lines.append(f"| {escape_md(row['name'])} | {hours} | "
                     f"{_fmt_money(row['cents'] or 0)} |")
    total_hours = (f"{total_minutes / 60:.2f}"
                   if total_minutes is not None else "-")
    lines.append(f"| **Total** | **{total_hours}** | "
                 f"**{_fmt_money(total_cents or 0)}** |")
    lines.append("")
    return "\n".join(lines)


def employee_hours_md(store: Any, employee_id: Any, date_from: Any,
                      date_to: Any) -> str:
    """One employee's assigned shifts and hours in a range."""
    start, end = _as_date(date_from), _as_date(date_to)
    if start is None or end is None or end < start:
        return "# Employee hours\n\n_Invalid date range._\n"
    _check_range_days(start, end)
    emp_map = employee_map(store)
    employee = emp_map.get(employee_id)
    if employee is None:  # tolerate str/int id mismatch from callers
        for key, value in emp_map.items():
            if str(key) == str(employee_id):
                employee, employee_id = value, key
                break
    if employee is None:
        raise NotFoundError(f"employee {employee_id} not found")
    name = _get(employee, "name", default=f"#{employee_id}")
    shifts = shifts_in_range(store, start, end)
    grouped = assignments_by_shift(store, shifts)

    lines = [f"# Hours for {escape_md(name)}: "
             f"{start.isoformat()} to {end.isoformat()}", ""]
    mine = []
    for shift in shifts:
        if _status(shift) == "cancelled":
            continue
        for assignment in grouped.get(_get(shift, "id"), []):
            if str(_get(assignment, "employee_id", "employee")) == str(employee_id):
                mine.append(shift)
    if not mine:
        lines.append("_No assigned shifts in this range._")
        lines.append("")
        lines.append("**Total:** 0.00 hours")
        lines.append("")
        return "\n".join(lines)
    lines += ["| Date | Role | Time | Hours |", "| --- | --- | --- | ---: |"]
    total_minutes = 0
    for shift in mine:
        minutes = shift_duration_minutes(shift)
        total_minutes += minutes
        day = shift_day(shift)
        lines.append(
            f"| {day.isoformat() if day else '-'} | "
            f"{escape_md(_get(shift, 'role', default=''))} | "
            f"{_fmt_minutes(_get(shift, 'start_min', default=0))}-"
            f"{_fmt_minutes(_get(shift, 'end_min', default=0))} | "
            f"{minutes / 60:.2f} |")
    lines.append(f"| **Total** | | | **{total_minutes / 60:.2f}** |")
    rate = _get(employee, "hourly_rate_cents", "rate_cents")
    if rate is not None:
        # Use Scheduler.labor_cost so the estimate includes the weekly
        # overtime premium, consistent with the labor-cost report.
        est = None
        try:
            result = _call(_scheduler(store).labor_cost, ((start, end), {}))
            detail = (result.get("employees") or {}).get(employee_id)
            if isinstance(detail, dict) and detail.get("cost_cents") is not None:
                est = int(detail["cost_cents"])
        except ShiftDeskError:
            raise
        except Exception:
            est = None
        lines.append("")
        if est is not None:
            lines.append(
                f"Estimated pay at {_fmt_money(rate)}/hour (including "
                f"weekly overtime premium where applicable): "
                f"**{_fmt_money(est)}**")
        else:
            est = int(round(total_minutes / 60.0 * int(rate)))
            lines.append(
                f"Estimated pay at {_fmt_money(rate)}/hour (flat-rate "
                f"estimate excluding overtime premium): "
                f"**{_fmt_money(est)}**")
    lines.append("")
    return "\n".join(lines)


def dashboard_summary(store: Any, today: Optional[date] = None) -> dict:
    """Numbers behind :func:`dashboard_md` (shared with the web UI)."""
    today = _as_date(today) or date.today()
    horizon_end = today + timedelta(days=min(6, (date.max - today).days))
    all_employees = employees(store)
    active = [e for e in all_employees
              if _get(e, "active", default=True) not in (False, 0, "0")]
    shifts = shifts_in_range(store, today, horizon_end)
    grouped = assignments_by_shift(store, shifts)
    unfilled_slots = 0
    open_shifts = 0
    for shift in shifts:
        if _status(shift) == "cancelled":
            continue
        headcount = int(_get(shift, "headcount", "needed", default=1) or 1)
        missing = max(0, headcount - len(grouped.get(_get(shift, "id"), [])))
        unfilled_slots += missing
        if missing > 0:
            open_shifts += 1
    swaps = _list_via(store, "list_swaps")
    time_off = _list_via(store, "list_time_off")
    week_start = _week_start(today)
    projected_cents = None
    try:
        week_end = week_start + timedelta(
            days=min(6, (date.max - week_start).days))
        result = _call(_scheduler(store).labor_cost,
                       ((week_start, week_end), {}))
        _, projected_cents, _ = _labor_rows(result, employee_map(store))
    except Exception:
        projected_cents = None
    return {
        "today": today,
        "headcount": len(active),
        "total_employees": len(all_employees),
        "shifts_next_7_days": sum(1 for s in shifts
                                  if _status(s) != "cancelled"),
        "open_shifts_next_7_days": open_shifts,
        "unfilled_slots_next_7_days": unfilled_slots,
        "pending_swaps": sum(1 for s in swaps if _status(s) in _PENDING),
        "pending_time_off": sum(1 for t in time_off if _status(t) in _PENDING),
        "week_start": week_start,
        "projected_weekly_cost_cents": projected_cents,
    }


def dashboard_md(store: Any, today: Any = None) -> str:
    """At-a-glance summary: headcount, gaps, pending requests, weekly cost."""
    summary = dashboard_summary(store, _as_date(today))
    projected = summary["projected_weekly_cost_cents"]
    lines = [
        f"# ShiftDesk dashboard: {summary['today'].isoformat()}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Active employees | {summary['headcount']} |",
        f"| Shifts in next 7 days | {summary['shifts_next_7_days']} |",
        f"| Open shifts in next 7 days | {summary['open_shifts_next_7_days']} |",
        f"| Unfilled slots in next 7 days | "
        f"{summary['unfilled_slots_next_7_days']} |",
        f"| Pending swap requests | {summary['pending_swaps']} |",
        f"| Pending time-off requests | {summary['pending_time_off']} |",
        f"| Projected cost, week of {summary['week_start'].isoformat()} | "
        f"{_fmt_money(projected) if projected is not None else '-'} |",
        "",
    ]
    return "\n".join(lines)
