"""Local web UI for ShiftDesk Pro (standard library only).

Security model
--------------
* An auth ``token`` of at least 32 characters is mandatory; the server
  refuses to start without one, so it can never run unauthenticated or
  with a guessable token by accident.
* Authentication is either ``Authorization: Bearer <token>`` or a session
  cookie issued by ``POST /login`` (the token travels in the form body,
  never in a URL).  Token comparison uses :func:`hmac.compare_digest` on
  UTF-8 bytes, so non-ASCII tokens work and do not crash the handler.
* The ``Host`` header must be on an allowlist (loopback names by default,
  plus any explicit ``allowed_hosts``).  Binding to ``0.0.0.0`` does not
  widen the allowlist; exposing the UI under another name is a deliberate
  configuration choice, which blocks DNS-rebinding style attacks.
* Every cookie-session POST form carries a CSRF token derived with HMAC
  from a separate server-side random secret (generated at startup, never
  the auth token, so a leaked CSRF token is not an offline oracle for
  guessing the auth token) and the session id; missing or wrong tokens
  get 403.  Bearer-authenticated requests are exempt (no ambient cookie
  authority to abuse) and never mint sessions.  Cookie sessions expire
  after 12 hours and are capped, oldest evicted first.
* Request bodies are capped at 256 KiB, only GET/POST are accepted, all
  user data is HTML-escaped, error pages never show tracebacks, and
  responses carry nosniff / frame-deny / no-referrer / a restrictive CSP.

This is a local, single-operator UI.  If it is ever exposed beyond a
trusted network it should sit behind a TLS-terminating reverse proxy.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import re
import secrets
import sqlite3
import sys
import time
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlsplit

from . import domain
from . import reports as R
from .errors import (AuthError, ConflictError, NotFoundError, ShiftDeskError,
                     ValidationError)

__all__ = ["make_server", "serve", "MAX_BODY_BYTES", "DEFAULT_ALLOWED_HOSTS"]

MAX_BODY_BYTES = 256 * 1024
MIN_TOKEN_LENGTH = 32
MAX_SESSIONS = 1000
SESSION_TTL_SECONDS = 12 * 60 * 60
DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SESSION_COOKIE = "sd_session"
_MESSAGES = {
    "added": "Employee added.",
    "generated": "Shifts generated for the week.",
    "auto_assigned": "Auto-assignment finished.",
    "published": "Week published.",
    "assigned": "Employee assigned.",
    "unassigned": "Assignment removed.",
    "swap_approved": "Swap approved.",
    "swap_rejected": "Swap rejected.",
    "time_off_requested": "Time-off request recorded.",
    "time_off_approved": "Time-off request approved.",
    "time_off_rejected": "Time-off request rejected.",
    "done": "Done.",
}


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _coerce_id(value: Any) -> Any:
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text):
        # Bound before int(): a huge digit string must be a clean 400,
        # not an OverflowError/ValueError traceback (500).
        if len(text.lstrip("-")) > 19 or abs(int(text)) > domain.MAX_ID:
            raise ValidationError(f"id is too large: {text[:32]}...")
        return int(text)
    return text


def _int_field(form: dict, name: str, default: Optional[int] = None) -> int:
    raw = (form.get(name) or "").strip()
    if not raw:
        if default is not None:
            return default
        raise ValidationError(f"{name} is required")
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{name} must be a whole number") from None


def _date_field(form: dict, name: str) -> date:
    raw = (form.get(name) or "").strip()
    if not raw:
        raise ValidationError(f"{name} is required")
    return domain.parse_date(raw, name)


# --------------------------------------------------------------------------
# Service / store adapters (code against the documented contract)
# --------------------------------------------------------------------------

def _scheduler(store: Any):
    from .services import Scheduler
    return Scheduler(store)


def _first_method(obj: Any, names: tuple):
    for name in names:
        fn = getattr(obj, name, None)
        if callable(fn):
            return fn
    return None


def _add_employee(store: Any, form: dict) -> None:
    skills = tuple(s.strip() for s in (form.get("skills") or "").split(",")
                   if s.strip())
    employee = domain.Employee(
        id=None,
        name=(form.get("name") or "").strip(),
        role=(form.get("role") or "").strip(),
        skills=skills,
        hourly_rate_cents=_int_field(form, "hourly_rate_cents", 0),
        max_weekly_minutes=_int_field(form, "max_weekly_minutes", 2400),
        active=form.get("active") in ("on", "true", "1", "yes"),
    )
    fn = getattr(store, "add_employee")
    params = R._params(fn)
    names = [p.name for p in params]
    if "name" in names:
        values = {
            "name": employee.name, "role": employee.role,
            "skills": employee.skills,
            "hourly_rate_cents": employee.hourly_rate_cents,
            "max_weekly_minutes": employee.max_weekly_minutes,
            "active": employee.active,
        }
        R._call(fn, ((), {k: v for k, v in values.items() if k in names}))
    else:
        R._call(fn, ((employee,), {}))


def _week_action(store: Any, kind: str, week: date) -> None:
    scheduler = _scheduler(store)
    if (date.max - week).days < 6:
        raise ValidationError("week is too close to 9999-12-31")
    week_end = week + timedelta(days=6)
    if kind == "generate":
        fn = _first_method(scheduler, ("generate_shifts", "generate_week",
                                       "generate"))
    elif kind == "auto_assign":
        fn = _first_method(scheduler, ("auto_assign", "auto_assign_week"))
    else:  # publish
        fn = _first_method(scheduler, ("publish_range", "publish_week",
                                       "publish_shifts", "publish"))
        if fn is None:
            _publish_via_store(store, week, week_end)
            return
    if fn is None:
        raise ValidationError(f"{kind} is not supported by this build")
    params = R._params(fn)
    required = [p for p in params
                if p.default is R.inspect.Parameter.empty]
    names = [p.name for p in params]
    if kind == "auto_assign" and names[:1] == ["shift_id"]:
        for shift in R.shifts_in_range(store, week, week_end):
            R._call(fn, ((R._get(shift, "id"),), {}))
    elif len(required) >= 2:
        R._call(fn, ((week, week_end), {}))
    elif len(required) == 1:
        R._call(fn, ((week,), {}))
    else:
        R._call(fn, ((), {}))


def _publish_via_store(store: Any, week: date, week_end: date) -> None:
    fn = _first_method(store, ("update_shift_status", "set_shift_status",
                               "update_shift"))
    if fn is None:
        raise ValidationError(
            "Publishing is not supported by this store; shifts keep their "
            "current status.")
    names = [p.name for p in R._params(fn)]
    for shift in R.shifts_in_range(store, week, week_end):
        if R._status(shift) == "cancelled":
            continue
        shift_id = R._get(shift, "id")
        if "status" in names and len(names) >= 2:
            R._call(fn, ((shift_id, "published"), {}))
        elif len(names) >= 2:
            R._call(fn, ((shift_id, "published"), {}))
        else:
            R._call(fn, ((shift_id,), {}))


def _assign(store: Any, form: dict) -> None:
    shift_id = _coerce_id(form.get("shift_id", ""))
    employee_id = _coerce_id(form.get("employee_id", ""))
    fn = _scheduler(store).assign
    names = [p.name for p in R._params(fn)]
    if "shift_id" in names and "employee_id" in names:
        R._call(fn, ((), {"shift_id": shift_id, "employee_id": employee_id}))
    else:
        R._call(fn, ((shift_id, employee_id), {}))


def _unassign(store: Any, form: dict) -> None:
    fn = _scheduler(store).unassign
    names = [p.name for p in R._params(fn)]
    assignment_id = _coerce_id(form.get("assignment_id", ""))
    shift_id = _coerce_id(form.get("shift_id", ""))
    employee_id = _coerce_id(form.get("employee_id", ""))
    if "assignment_id" in names:
        R._call(fn, ((assignment_id,), {}))
    elif "shift_id" in names and "employee_id" in names:
        R._call(fn, ((shift_id, employee_id), {}))
    elif names[:1] in (["assignment"], ["id"]):
        R._call(fn, ((assignment_id,), {}))
    else:
        R._call(fn, ((assignment_id,), {}))


def _swap_decision(store: Any, form: dict, approve: bool) -> None:
    scheduler = _scheduler(store)
    fn = scheduler.approve_swap if approve else scheduler.reject_swap
    R._call(fn, ((_coerce_id(form.get("swap_id", "")),), {}))


def _time_off_request(store: Any, form: dict) -> None:
    employee_id = _coerce_id(form.get("employee_id", ""))
    start = _date_field(form, "start_date")
    end = _date_field(form, "end_date")
    reason = (form.get("reason") or "").strip()
    fn = getattr(_scheduler(store), "request_time_off", None)
    if fn is not None:
        names = [p.name for p in R._params(fn)]
        values = {"employee_id": employee_id, "start_date": start,
                  "end_date": end, "date_from": start, "date_to": end,
                  "from_date": start, "to_date": end, "reason": reason}
        kwargs = {k: v for k, v in values.items() if k in names}
        if "employee_id" in kwargs and len(kwargs) >= 3:
            R._call(fn, ((), kwargs))
        else:
            R._call(fn, ((employee_id, start, end, reason), {}),
                    ((employee_id, start, end), {}))
        return
    record = domain.TimeOff(id=None, employee_id=int(employee_id),
                            start_date=start.isoformat(),
                            end_date=end.isoformat(), reason=reason)
    R._call(store.add_time_off, ((record,), {}))


def _time_off_decision(store: Any, form: dict, approve: bool):
    scheduler = _scheduler(store)
    fn = (scheduler.approve_time_off if approve
          else scheduler.reject_time_off)
    return R._call(fn, ((_coerce_id(form.get("time_off_id", "")),), {}))


# --------------------------------------------------------------------------
# HTML rendering
# --------------------------------------------------------------------------

_CSS = """
:root{color-scheme:light}
*{box-sizing:border-box}body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;
margin:0;background:#f4f6f8;color:#17202a;line-height:1.45}
header{background:#14532d;color:#fff;padding:.7rem 1rem;display:flex;flex-wrap:wrap;
gap:.6rem 1rem;align-items:center}header .brand{font-weight:700;font-size:1.1rem}
nav{display:flex;flex-wrap:wrap;gap:.4rem}nav a{color:#d1fae5;text-decoration:none;
padding:.25rem .6rem;border-radius:.4rem}nav a:hover{background:#166534;color:#fff}
header form{margin-inline-start:auto}main{max-width:1180px;margin:0 auto;padding:1rem}
h1{font-size:1.4rem;margin:.2rem 0 1rem}h2{font-size:1.1rem;margin:1.2rem 0 .5rem}
table{border-collapse:collapse;width:100%;background:#fff;margin:.5rem 0 1rem}
th,td{border:1px solid #d5dbe1;padding:.4rem .55rem;text-align:start;vertical-align:top}
th{background:#e8eef2}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));
gap:.8rem}.card{background:#fff;border:1px solid #d5dbe1;border-radius:.6rem;padding:.9rem}
.card .num{font-size:1.7rem;font-weight:700}.card .label{color:#52616e}
form.inline{display:inline}label{display:block;margin:.5rem 0 .2rem;font-weight:600}
input,select,textarea{padding:.45rem .55rem;border:1px solid #aeb9c2;border-radius:.4rem;
font:inherit;max-width:100%}button{background:#166534;color:#fff;border:0;border-radius:.4rem;
padding:.45rem .9rem;font:inherit;cursor:pointer}button.secondary{background:#52616e}
button.danger{background:#991b1b}.panel{background:#fff;border:1px solid #d5dbe1;
border-radius:.6rem;padding:1rem;margin:1rem 0}.error{background:#fee2e2;border:1px solid #fca5a5;
padding:.7rem 1rem;border-radius:.5rem;margin:0 0 1rem}.ok{background:#dcfce7;
border:1px solid #86efac;padding:.7rem 1rem;border-radius:.5rem;margin:0 0 1rem}
.badge{display:inline-block;padding:.05rem .45rem;border-radius:1rem;background:#e8eef2;
font-size:.85em}.badge.missing{background:#fee2e2}.badge.full{background:#dcfce7}
.week{display:grid;grid-template-columns:repeat(7,minmax(150px,1fr));gap:.6rem;overflow-x:auto}
.day{background:#fff;border:1px solid #d5dbe1;border-radius:.6rem;padding:.6rem;min-height:7rem}
.day h3{margin:.1rem 0 .5rem;font-size:.95rem}.shift{border-top:1px solid #e5eaee;
padding:.45rem 0}.muted{color:#52616e}.login{max-width:360px;margin:8vh auto}
.row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:end}.row>div{flex:0 1 auto}
"""


def _layout(title: str, body: str, csrf: str = "", msg: str = "",
            error: str = "", authed: bool = True, notice: str = "") -> str:
    nav = ""
    if authed:
        links = [("/", "Dashboard"), ("/employees", "Employees"),
                 ("/schedule", "Schedule"), ("/shifts", "Shifts"),
                 ("/swaps", "Swaps"), ("/time-off", "Time off"),
                 ("/reports", "Reports")]
        nav = "<nav>" + "".join(
            f'<a href="{href}">{label}</a>' for href, label in links) + "</nav>"
        nav += (f'<form method="post" action="/logout">'
                f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
                f'<button type="submit" class="secondary">Log out</button>'
                f"</form>")
    banner = ""
    if error:
        banner += f'<div class="error" role="alert">{_e(error)}</div>'
    if msg in _MESSAGES:
        banner += f'<div class="ok">{_e(_MESSAGES[msg])}</div>'
    if notice:
        banner += f'<div class="error" role="alert">{_e(notice)}</div>'
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1\">"
            f"<title>{_e(title)} - ShiftDesk Pro</title>"
            f"<style>{_CSS}</style></head><body>"
            f'<header><span class="brand">ShiftDesk Pro</span>{nav}</header>'
            f"<main>{banner}{body}</main></body></html>")


def _csrf_field(csrf: str) -> str:
    return f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'


def _employee_options(employees: list, selected: Any = None) -> str:
    options = []
    for emp in employees:
        emp_id = R._get(emp, "id")
        sel = " selected" if str(emp_id) == str(selected) else ""
        options.append(f'<option value="{_e(emp_id)}"{sel}>'
                       f'{_e(R._get(emp, "name"))} '
                       f'({_e(R._get(emp, "role"))})</option>')
    return "".join(options)


def _page_dashboard(store: Any, csrf: str) -> str:
    summary = R.dashboard_summary(store)
    projected = summary["projected_weekly_cost_cents"]
    cards = [
        (summary["headcount"], "Active employees"),
        (summary["shifts_next_7_days"], "Shifts, next 7 days"),
        (summary["open_shifts_next_7_days"], "Open shifts, next 7 days"),
        (summary["unfilled_slots_next_7_days"], "Unfilled slots, next 7 days"),
        (summary["pending_swaps"], "Pending swaps"),
        (summary["pending_time_off"], "Pending time-off requests"),
        (R._fmt_money(projected) if projected is not None else "-",
         f"Projected cost, week of {summary['week_start'].isoformat()}"),
    ]
    body = f"<h1>Dashboard - {_e(summary['today'].isoformat())}</h1>"
    body += '<div class="cards">' + "".join(
        f'<div class="card"><div class="num">{_e(num)}</div>'
        f'<div class="label">{_e(label)}</div></div>'
        for num, label in cards) + "</div>"
    today = summary["today"]
    shifts = R.shifts_in_range(store, today, today + timedelta(days=6))
    grouped = R.assignments_by_shift(store, shifts)
    gaps = []
    for shift in shifts:
        if R._status(shift) == "cancelled":
            continue
        headcount = int(R._get(shift, "headcount", default=1) or 1)
        missing = headcount - len(grouped.get(R._get(shift, "id"), []))
        if missing > 0:
            gaps.append((shift, missing))
    body += "<h2>Shifts still needing people (next 7 days)</h2>"
    if not gaps:
        body += "<p>Every shift in the next 7 days is fully staffed.</p>"
    else:
        body += ("<table><tr><th>Date</th><th>Role</th><th>Time</th>"
                 "<th>Missing</th></tr>")
        for shift, missing in gaps:
            body += (f"<tr><td>{_e(R.shift_day(shift))}</td>"
                     f"<td>{_e(R._get(shift, 'role'))}</td>"
                     f"<td>{_e(R._fmt_minutes(R._get(shift, 'start_min', default=0)))}"
                     f"-{_e(R._fmt_minutes(R._get(shift, 'end_min', default=0)))}</td>"
                     f"<td>{missing}</td></tr>")
        body += "</table>"
    body += ('<p><a href="/schedule">Open the weekly schedule</a> to generate '
             "shifts, auto-assign, and publish.</p>")
    return body


def _page_employees(store: Any, csrf: str) -> str:
    employees = R.employees(store)
    body = "<h1>Employees</h1>"
    if employees:
        body += ("<table><tr><th>ID</th><th>Name</th><th>Role</th>"
                 "<th>Skills</th><th>Rate/hour</th><th>Max hours/week</th>"
                 "<th>Active</th></tr>")
        for emp in employees:
            skills = R._get(emp, "skills", default=()) or ()
            if isinstance(skills, str):
                skills_text = skills
            else:
                skills_text = ", ".join(str(s) for s in skills)
            max_minutes = int(R._get(emp, "max_weekly_minutes",
                                     default=0) or 0)
            body += (f"<tr><td>{_e(R._get(emp, 'id'))}</td>"
                     f"<td>{_e(R._get(emp, 'name'))}</td>"
                     f"<td>{_e(R._get(emp, 'role'))}</td>"
                     f"<td>{_e(skills_text)}</td>"
                     f"<td>{_e(R._fmt_money(R._get(emp, 'hourly_rate_cents', default=0)))}</td>"
                     f"<td>{max_minutes / 60:.1f}</td>"
                     f"<td>{'yes' if R._get(emp, 'active', default=True) else 'no'}</td></tr>")
        body += "</table>"
    else:
        body += "<p>No employees yet. Add the first one below.</p>"
    body += f"""
<div class="panel"><h2>Add employee</h2>
<form method="post" action="/employees">{_csrf_field(csrf)}
<div class="row">
<div><label for="name">Name</label><input id="name" name="name" required maxlength="120"></div>
<div><label for="role">Role</label><input id="role" name="role" required maxlength="120"></div>
<div><label for="skills">Skills (comma separated)</label>
<input id="skills" name="skills" placeholder="register, forklift"></div>
<div><label for="rate">Hourly rate (cents)</label>
<input id="rate" name="hourly_rate_cents" type="number" min="0" value="1500" required></div>
<div><label for="maxmin">Max minutes/week</label>
<input id="maxmin" name="max_weekly_minutes" type="number" min="0" max="10080" value="2400" required></div>
<div><label for="active">Active</label>
<input id="active" name="active" type="checkbox" checked></div>
<div><button type="submit">Add employee</button></div>
</div></form></div>"""
    return body


def _week_param(query: dict) -> date:
    raw = (query.get("week") or [""])[0]
    if raw:
        return R._week_start(domain.parse_date(raw, "week"))
    return R._week_start(date.today())


def _page_schedule(store: Any, csrf: str, query: dict) -> str:
    week = _week_param(query)
    if (date.max - week).days < 13 or (week - date.min).days < 7:
        raise ValidationError("week is too close to the calendar edge")
    week_end = week + timedelta(days=6)
    emp_map = R.employee_map(store)
    shifts = R.shifts_in_range(store, week, week_end)
    grouped = R.assignments_by_shift(store, shifts)
    by_day: dict = {}
    for shift in shifts:
        by_day.setdefault(R.shift_day(shift), []).append(shift)
    prev_week = (week - timedelta(days=7)).isoformat()
    next_week = (week + timedelta(days=7)).isoformat()
    body = (f"<h1>Schedule: {week.isoformat()} to {week_end.isoformat()}</h1>"
            f'<p><a href="/schedule?week={prev_week}">Previous week</a> | '
            f'<a href="/schedule?week={next_week}">Next week</a></p>')
    body += '<div class="row">'
    for action, label in (("generate", "Generate shifts from templates"),
                          ("auto-assign", "Auto-assign employees"),
                          ("publish", "Publish week")):
        body += (f'<form method="post" action="/schedule/{action}">'
                 f"{_csrf_field(csrf)}"
                 f'<input type="hidden" name="week" value="{week.isoformat()}">'
                 f'<button type="submit">{label}</button></form>')
    body += "</div>"
    body += '<div class="week">'
    for offset in range(7):
        day = week + timedelta(days=offset)
        body += f'<div class="day"><h3>{day.strftime("%a")} {day.isoformat()}</h3>'
        day_shifts = by_day.get(day, [])
        if not day_shifts:
            body += '<p class="muted">No shifts</p>'
        for shift in day_shifts:
            headcount = int(R._get(shift, "headcount", default=1) or 1)
            assigns = grouped.get(R._get(shift, "id"), [])
            missing = max(0, headcount - len(assigns))
            names = R.assigned_names(assigns, emp_map)
            badge = (f'<span class="badge missing">{missing} missing</span>'
                     if missing else
                     '<span class="badge full">full</span>')
            skill = R._get(shift, "required_skill", default=None)
            body += ('<div class="shift">'
                     f"<strong>{_e(R._get(shift, 'role'))}</strong> "
                     f"{_e(R._fmt_minutes(R._get(shift, 'start_min', default=0)))}-"
                     f"{_e(R._fmt_minutes(R._get(shift, 'end_min', default=0)))}<br>"
                     + (f'<span class="muted">needs {_e(skill)}</span><br>'
                        if skill else "")
                     + (_e(", ".join(names)) if names
                        else '<span class="muted">nobody assigned</span>')
                     + f"<br>{badge} "
                     f'<span class="badge">{_e(R._status(shift))}</span></div>')
        body += "</div>"
    body += "</div>"
    body += ('<p class="muted">Assign or remove people on the '
             '<a href="/shifts">Shifts</a> page.</p>')
    return body


def _page_shifts(store: Any, csrf: str, query: dict) -> str:
    today = date.today()
    shifts = R.shifts_in_range(store, today - timedelta(days=30),
                               today + timedelta(days=180))
    total = len(shifts)
    shifts = shifts[:200]
    emp_map = R.employee_map(store)
    employees = [e for e in R.employees(store)
                  if R._get(e, "active", default=True)]
    grouped = R.assignments_by_shift(store, shifts)
    body = "<h1>Shifts</h1>"
    if total > len(shifts):
        body += f'<p class="muted">Showing {len(shifts)} of {total} shifts.</p>'
    if not shifts:
        body += ('<p>No shifts yet. Generate a week from templates on the '
                 '<a href="/schedule">Schedule</a> page.</p>')
        return body
    body += ("<table><tr><th>Date</th><th>Role</th><th>Time</th><th>Status</th>"
             "<th>Assigned</th><th>Assign</th></tr>")
    for shift in shifts:
        shift_id = R._get(shift, "id")
        headcount = int(R._get(shift, "headcount", default=1) or 1)
        assigns = grouped.get(shift_id, [])
        missing = max(0, headcount - len(assigns))
        assigned_html = []
        for assignment in assigns:
            emp = emp_map.get(R._get(assignment, "employee_id"))
            name = R._get(emp, "name",
                          default=f"#{R._get(assignment, 'employee_id')}")
            assigned_html.append(
                f"{_e(name)} "
                f'<form class="inline" method="post" action="/shifts/unassign">'
                f"{_csrf_field(csrf)}"
                f'<input type="hidden" name="assignment_id" '
                f'value="{_e(R._get(assignment, "id"))}">'
                f'<input type="hidden" name="shift_id" value="{_e(shift_id)}">'
                f'<input type="hidden" name="employee_id" '
                f'value="{_e(R._get(assignment, "employee_id"))}">'
                f'<button type="submit" class="danger">Remove</button></form>')
        assign_form = (
            f'<form method="post" action="/shifts/assign">{_csrf_field(csrf)}'
            f'<input type="hidden" name="shift_id" value="{_e(shift_id)}">'
            f'<select name="employee_id" aria-label="Employee">'
            f"{_employee_options(employees)}</select> "
            f'<button type="submit">Assign</button></form>'
            if employees else '<span class="muted">no active employees</span>')
        body += (f"<tr><td>{_e(R.shift_day(shift))}</td>"
                 f"<td>{_e(R._get(shift, 'role'))}</td>"
                 f"<td>{_e(R._fmt_minutes(R._get(shift, 'start_min', default=0)))}-"
                 f"{_e(R._fmt_minutes(R._get(shift, 'end_min', default=0)))}</td>"
                 f"<td>{_e(R._status(shift))}"
                 + (f' <span class="badge missing">{missing} missing</span>'
                    if missing else "")
                 + f"</td><td>{'<br>'.join(assigned_html) or '-'}</td>"
                 f"<td>{assign_form}</td></tr>")
    body += "</table>"
    return body


def _decision_forms(csrf: str, base: str, field: str, record_id: Any) -> str:
    return (
        f'<form class="inline" method="post" action="{base}/approve">'
        f"{_csrf_field(csrf)}"
        f'<input type="hidden" name="{field}" value="{_e(record_id)}">'
        f'<button type="submit">Approve</button></form> '
        f'<form class="inline" method="post" action="{base}/reject">'
        f"{_csrf_field(csrf)}"
        f'<input type="hidden" name="{field}" value="{_e(record_id)}">'
        f'<button type="submit" class="danger">Reject</button></form>')


def _page_swaps(store: Any, csrf: str) -> str:
    swaps = R._list_via(store, "list_swaps")
    emp_map = R.employee_map(store)
    assignments = {R._get(a, "id"): a for a in R.all_assignments(store)}
    body = "<h1>Swap requests</h1>"
    if not swaps:
        body += "<p>No swap requests.</p>"
        return body
    body += ("<table><tr><th>ID</th><th>Shift</th><th>From</th><th>To</th>"
             "<th>Status</th><th>Decision</th></tr>")
    for swap in swaps:
        assignment = assignments.get(R._get(swap, "assignment_id"))
        shift_ref = (f"shift #{R._get(assignment, 'shift_id')}"
                     if assignment is not None
                     else f"assignment #{R._get(swap, 'assignment_id')}")
        from_emp = emp_map.get(R._get(swap, "from_employee_id"))
        to_id = R._get(swap, "to_employee_id")
        to_emp = emp_map.get(to_id) if to_id is not None else None
        status = R._status(swap)
        decision = (_decision_forms(csrf, "/swaps", "swap_id",
                                     R._get(swap, "id"))
                    if status == "pending" else "-")
        body += (f"<tr><td>{_e(R._get(swap, 'id'))}</td>"
                 f"<td>{_e(shift_ref)}</td>"
                 f"<td>{_e(R._get(from_emp, 'name', default=R._get(swap, 'from_employee_id')))}</td>"
                 f"<td>{_e(R._get(to_emp, 'name', default='open to anyone' if to_id is None else to_id))}</td>"
                 f"<td>{_e(status)}</td><td>{decision}</td></tr>")
    body += "</table>"
    return body


def _page_time_off(store: Any, csrf: str) -> str:
    records = R._list_via(store, "list_time_off")
    emp_map = R.employee_map(store)
    employees = R.employees(store)
    body = "<h1>Time off</h1>"
    if records:
        body += ("<table><tr><th>ID</th><th>Employee</th><th>From</th>"
                 "<th>To</th><th>Reason</th><th>Status</th>"
                 "<th>Decision</th></tr>")
        for record in records:
            emp = emp_map.get(R._get(record, "employee_id"))
            status = R._status(record)
            decision = (_decision_forms(csrf, "/time-off", "time_off_id",
                                         R._get(record, "id"))
                        if status == "pending" else "-")
            body += (f"<tr><td>{_e(R._get(record, 'id'))}</td>"
                     f"<td>{_e(R._get(emp, 'name', default=R._get(record, 'employee_id')))}</td>"
                     f"<td>{_e(R._get(record, 'start_date', 'date_from'))}</td>"
                     f"<td>{_e(R._get(record, 'end_date', 'date_to'))}</td>"
                     f"<td>{_e(R._get(record, 'reason', default=''))}</td>"
                     f"<td>{_e(status)}</td><td>{decision}</td></tr>")
        body += "</table>"
    else:
        body += "<p>No time-off requests.</p>"
    today = date.today().isoformat()
    body += f"""
<div class="panel"><h2>Request time off</h2>
<form method="post" action="/time-off/request">{_csrf_field(csrf)}
<div class="row">
<div><label for="employee_id">Employee</label>
<select id="employee_id" name="employee_id">{_employee_options(employees)}</select></div>
<div><label for="start_date">From</label>
<input id="start_date" name="start_date" type="date" value="{today}" required></div>
<div><label for="end_date">To</label>
<input id="end_date" name="end_date" type="date" value="{today}" required></div>
<div><label for="reason">Reason</label><input id="reason" name="reason" maxlength="500"></div>
<div><button type="submit">Request</button></div>
</div></form></div>"""
    return body


def _md_to_html(markdown: str) -> str:
    """Render the small Markdown subset our own reports produce."""
    def inline(text: str) -> str:
        placeholders: dict = {}

        def stash(match):
            key = f"\ue000{len(placeholders)}\ue001"
            placeholders[key] = match.group(1)
            return key
        text = re.sub(r"\\([\\|`*_[\]<>#])", stash, text)
        text = html.escape(text, quote=False)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<em>\1</em>", text)
        text = text.replace("&lt;br&gt;", "<br>")
        for key, value in placeholders.items():
            text = text.replace(key, html.escape(value, quote=False))
        return text

    def split_row(line: str) -> list:
        cells, current, i = [], "", 0
        stripped = line.strip().strip("|")
        while i < len(stripped):
            if stripped[i] == "\\" and i + 1 < len(stripped):
                current += stripped[i:i + 2]
                i += 2
            elif stripped[i] == "|":
                cells.append(current.strip())
                current = ""
                i += 1
            else:
                current += stripped[i]
                i += 1
        cells.append(current.strip())
        return cells

    out: list = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
        elif line.startswith("### "):
            out.append(f"<h3>{inline(line[4:])}</h3>")
            i += 1
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
            i += 1
        elif line.startswith("# "):
            out.append(f"<h2>{inline(line[2:])}</h2>")
            i += 1
        elif line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(split_row(lines[i]))
                i += 1
            if len(rows) >= 2 and all(
                    re.fullmatch(r":?-{2,}:?", c or "-") for c in rows[1]):
                header, body_rows = rows[0], rows[2:]
            else:
                header, body_rows = rows[0], rows[1:]
            table = ["<table><tr>"] + [f"<th>{inline(c)}</th>"
                                       for c in header] + ["</tr>"]
            for row in body_rows:
                table.append("<tr>" + "".join(
                    f"<td>{inline(c)}</td>" for c in row) + "</tr>")
            table.append("</table>")
            out.append("".join(table))
        else:
            out.append(f"<p>{inline(line)}</p>")
            i += 1
    return "\n".join(out)


def _page_reports(store: Any, csrf: str, query: dict) -> str:
    week = R._week_start(date.today())
    raw_from = (query.get("from") or [""])[0]
    raw_to = (query.get("to") or [""])[0]
    date_from = domain.parse_date(raw_from, "from") if raw_from else week
    date_to = (domain.parse_date(raw_to, "to") if raw_to
               else week + timedelta(days=6))
    if date_to < date_from:
        raise ValidationError("'to' must not be before 'from'")
    if (date_to - date_from).days + 1 > 366:
        raise ValidationError(
            "report date range must be at most 366 days, got "
            f"{(date_to - date_from).days + 1}")
    employees = R.employees(store)
    selected = (query.get("employee_id") or [""])[0]
    body = f"""
<h1>Reports</h1>
<form method="get" action="/reports"><div class="row">
<div><label for="from">From</label>
<input id="from" name="from" type="date" value="{date_from.isoformat()}" required></div>
<div><label for="to">To</label>
<input id="to" name="to" type="date" value="{date_to.isoformat()}" required></div>
<div><label for="employee_id">Employee hours (optional)</label>
<select id="employee_id" name="employee_id"><option value="">-</option>
{_employee_options(employees, selected)}</select></div>
<div><button type="submit">Run reports</button></div>
</div></form>"""
    body += _md_to_html(R.coverage_md(store, date_from, date_to))
    body += _md_to_html(R.labor_cost_md(store, date_from, date_to))
    if selected:
        body += _md_to_html(R.employee_hours_md(
            store, _coerce_id(selected), date_from, date_to))
    body += _md_to_html(R.weekly_schedule_md(store, date_from))
    return body


def _page_login(csrf: str) -> str:
    return f"""
<div class="login panel"><h1>Log in</h1>
<p class="muted">Enter the ShiftDesk Pro access token.</p>
<form method="post" action="/login">{_csrf_field(csrf)}
<label for="token">Access token</label>
<input id="token" name="token" type="password" autocomplete="current-password" required>
<p><button type="submit">Log in</button></p>
</form></div>"""


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

def _normalize_host(value: str) -> Optional[str]:
    value = (value or "").strip()
    if not value or any(c in value for c in " \t/@\\"):
        return None
    try:
        host = urlsplit("//" + value).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.rstrip(".").lower()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, store, token_bytes, allowed_hosts):
        super().__init__(address, handler)
        self.store = store
        self.token_bytes = token_bytes
        self.allowed_hosts = allowed_hosts
        # Separate random secret for CSRF derivation: knowing a CSRF
        # token must not let an attacker test auth-token guesses offline.
        self.csrf_secret = secrets.token_bytes(32)
        # session_id -> expiry (monotonic); insertion order = age order.
        self.sessions: dict = {}
        self.lock = threading.RLock()

    def add_session(self, session_id: str) -> None:
        """Register a cookie session, pruning expired/over-cap entries."""
        now = time.monotonic()
        with self.lock:
            expired = [sid for sid, exp in self.sessions.items()
                       if exp <= now]
            for sid in expired:
                del self.sessions[sid]
            self.sessions.pop(session_id, None)
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[session_id] = now + SESSION_TTL_SECONDS

    def session_valid(self, session_id) -> bool:
        if not session_id:
            return False
        with self.lock:
            expiry = self.sessions.get(session_id)
            if expiry is None:
                return False
            if expiry <= time.monotonic():
                del self.sessions[session_id]
                return False
            return True

    def discard_session(self, session_id) -> None:
        with self.lock:
            self.sessions.pop(session_id, None)


class _Handler(BaseHTTPRequestHandler):
    server_version = "ShiftDeskPro"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30  # socket timeout: slow-loris connections cannot hang

    # -- plumbing ---------------------------------------------------------
    def log_message(self, format, *args):  # keep test/operator output clean
        pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    def _send(self, status: int, body: str, extra_headers: Optional[dict] = None,
              content_type: str = "text/html; charset=utf-8") -> None:
        payload = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; "
                "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _error_page(self, status: int, message: str,
                    extra_headers: Optional[dict] = None) -> None:
        # Early errors may leave an unread request body; do not let it
        # poison the next request on a keep-alive connection.
        self.close_connection = True
        body = _layout("Error", f"<h1>{status}</h1><p>{_e(message)}</p>",
                       authed=False)
        self._send(status, body, extra_headers)

    def _redirect(self, location: str,
                  extra_headers: Optional[dict] = None) -> None:
        headers = {"Location": location}
        headers.update(extra_headers or {})
        self._send(303, f'<p>Redirecting to <a href="{_e(location)}">'
                        f"{_e(location)}</a>.</p>", headers)

    @staticmethod
    def _cookie_header(session_id: str, clear: bool = False) -> str:
        value = "" if clear else session_id
        cookie = (f"{_SESSION_COOKIE}={value}; HttpOnly; SameSite=Strict; "
                  f"Path=/")
        if clear:
            cookie += "; Max-Age=0"
        return cookie

    def _session_id_from_cookie(self) -> Optional[str]:
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == _SESSION_COOKIE and re.fullmatch(r"[A-Za-z0-9_-]{16,128}",
                                                        value.strip()):
                return value.strip()
        return None

    def _csrf_for(self, session_id: Optional[str]) -> str:
        if not session_id:
            return ""
        return hmac.new(self.server.csrf_secret,
                        b"csrf:" + session_id.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    def _csrf_ok(self, form: dict, session_id: Optional[str]) -> bool:
        supplied = (form.get("csrf_token") or "").encode("utf-8", "replace")
        expected = self._csrf_for(session_id).encode("utf-8")
        return bool(expected) and hmac.compare_digest(supplied, expected)

    # -- main dispatch ------------------------------------------------------
    def _handle(self, method: str) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        try:
            host = _normalize_host(self.headers.get("Host") or "")
            if host is None or host not in server.allowed_hosts:
                self._error_page(403, "This host name is not allowed.")
                return
            if method not in ("GET", "POST"):
                self._error_page(405, "Method not allowed.",
                                 {"Allow": "GET, POST"})
                return
            split = urlsplit(self.path)
            path = split.path
            if len(path) > 1:
                path = path.rstrip("/") or "/"
            query = parse_qs(split.query)

            form: dict = {}
            if method == "POST":
                form = self._read_form()
                if form is None:
                    return  # error response already sent

            session_id = self._session_id_from_cookie()
            auth_header = self.headers.get("Authorization")
            bearer_ok = False
            if auth_header is not None:
                scheme, _, credential = auth_header.partition(" ")
                bearer_ok = (
                    scheme.lower() == "bearer"
                    and hmac.compare_digest(
                        credential.strip().encode("utf-8", "replace"),
                        server.token_bytes))
                if not bearer_ok:
                    self._error_page(
                        401, "Invalid access token.",
                        {"WWW-Authenticate": 'Bearer realm="ShiftDesk Pro"'})
                    return
            cookie_ok = server.session_valid(session_id)
            authenticated = bearer_ok or cookie_ok

            if path == "/login":
                self._handle_login(method, form, session_id, authenticated)
                return
            if not authenticated:
                if method == "GET":
                    self._redirect("/login")
                else:
                    self._error_page(
                        401, "Authentication required.",
                        {"WWW-Authenticate": 'Bearer realm="ShiftDesk Pro"'})
                return

            extra_headers: dict = {}
            # Bearer requests never mint sessions (a session per API call
            # is an unbounded leak) and are exempt from CSRF: the Bearer
            # header is not ambient authority a cross-site form can ride.
            csrf = self._csrf_for(session_id) if cookie_ok else ""

            if (method == "POST" and not bearer_ok
                    and not self._csrf_ok(form, session_id)):
                self._error_page(403, "Missing or invalid CSRF token. "
                                      "Reload the page and try again.")
                return

            with server.lock:
                if method == "GET":
                    self._dispatch_get(path, query, csrf, extra_headers)
                else:
                    self._dispatch_post(path, form, csrf, session_id,
                                        extra_headers)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except sqlite3.Error as exc:
            print(f"shiftdesk web: database error: {exc}", file=sys.stderr)
            try:
                self._error_page(
                    503, "Database is busy; please retry in a moment.")
            except Exception:
                self.close_connection = True
        except Exception as exc:  # never leak a traceback to the client
            print(f"shiftdesk web: unhandled {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            try:
                self._error_page(500, "Internal error. Please try again.")
            except Exception:
                self.close_connection = True

    def _read_form(self) -> Optional[dict]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            length = 0
        else:
            try:
                length = int(raw_length)
            except ValueError:
                self._error_page(400, "Invalid Content-Length.")
                return None
        if length < 0:
            self._error_page(400, "Invalid Content-Length.")
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._error_page(413, "Request body too large.")
            return None
        content_type = (self.headers.get("Content-Type") or "").split(";")[0]
        if content_type.strip().lower() != \
                "application/x-www-form-urlencoded":
            self.close_connection = True
            self._error_page(415, "Unsupported content type.")
            return None
        raw = self.rfile.read(length) if length else b""
        parsed = parse_qs(raw.decode("utf-8", "replace"),
                          keep_blank_values=True)
        return {key: values[0] for key, values in parsed.items()}

    def _handle_login(self, method: str, form: dict,
                      session_id: Optional[str], authenticated: bool) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        if method == "GET":
            if authenticated:
                self._redirect("/")
                return
            headers = {}
            if not session_id:
                session_id = secrets.token_urlsafe(32)
                headers["Set-Cookie"] = self._cookie_header(session_id)
            self._send(200, _layout("Log in",
                                    _page_login(self._csrf_for(session_id)),
                                    authed=False), headers)
            return
        # POST /login: CSRF first (login CSRF), then the token itself.
        if not self._csrf_ok(form, session_id):
            self._error_page(403, "Missing or invalid CSRF token. "
                                  "Reload the login page and try again.")
            return
        supplied = (form.get("token") or "").encode("utf-8", "replace")
        if not hmac.compare_digest(supplied, server.token_bytes):
            body = _layout("Log in", _page_login(self._csrf_for(session_id)),
                           error="Invalid access token.", authed=False)
            self._send(401, body)
            return
        new_session = secrets.token_urlsafe(32)  # rotate on privilege gain
        if session_id:
            server.discard_session(session_id)
        server.add_session(new_session)
        self._redirect("/", {"Set-Cookie": self._cookie_header(new_session)})

    # -- pages ---------------------------------------------------------------
    def _render_page(self, path: str, query: dict, csrf: str) -> tuple:
        """Return (title, body_html) for a GET page; raises ShiftDeskError."""
        store = self.server.store
        if path == "/":
            return "Dashboard", _page_dashboard(store, csrf)
        if path == "/employees":
            return "Employees", _page_employees(store, csrf)
        if path == "/schedule":
            return "Schedule", _page_schedule(store, csrf, query)
        if path == "/shifts":
            return "Shifts", _page_shifts(store, csrf, query)
        if path == "/swaps":
            return "Swaps", _page_swaps(store, csrf)
        if path == "/time-off":
            return "Time off", _page_time_off(store, csrf)
        if path == "/reports":
            return "Reports", _page_reports(store, csrf, query)
        raise NotFoundError("Page not found")

    def _dispatch_get(self, path: str, query: dict, csrf: str,
                      extra_headers: dict) -> None:
        msg = (query.get("msg") or [""])[0]
        notice = ""
        raw_conflicts = (query.get("conflicts") or [""])[0]
        if raw_conflicts and re.fullmatch(r"\d+(,\d+)*", raw_conflicts[:512]):
            notice = ("Warning: the employee already holds assignment(s) "
                      + raw_conflicts.replace(",", ", ")
                      + " inside the approved time-off window; swap or "
                        "unassign them.")
        try:
            title, body = self._render_page(path, query, csrf)
        except ShiftDeskError as exc:
            status = 404 if isinstance(exc, NotFoundError) else 400
            self._error_page(status, str(exc), extra_headers)
            return
        self._send(200, _layout(title, body, csrf=csrf, msg=msg,
                                notice=notice),
                   extra_headers)

    def _dispatch_post(self, path: str, form: dict, csrf: str,
                       session_id: Optional[str],
                       extra_headers: dict) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        store = server.store
        # path -> (action, success location, page to re-render on error)
        routes = {
            "/employees": (lambda: _add_employee(store, form),
                           "/employees?msg=added", "/employees"),
            "/schedule/generate": (
                lambda: _week_action(store, "generate",
                                     _date_field(form, "week")),
                "/schedule?week={week}&msg=generated", "/schedule"),
            "/schedule/auto-assign": (
                lambda: _week_action(store, "auto_assign",
                                     _date_field(form, "week")),
                "/schedule?week={week}&msg=auto_assigned", "/schedule"),
            "/schedule/publish": (
                lambda: _week_action(store, "publish",
                                     _date_field(form, "week")),
                "/schedule?week={week}&msg=published", "/schedule"),
            "/shifts/assign": (lambda: _assign(store, form),
                               "/shifts?msg=assigned", "/shifts"),
            "/shifts/unassign": (lambda: _unassign(store, form),
                                 "/shifts?msg=unassigned", "/shifts"),
            "/swaps/approve": (lambda: _swap_decision(store, form, True),
                               "/swaps?msg=swap_approved", "/swaps"),
            "/swaps/reject": (lambda: _swap_decision(store, form, False),
                              "/swaps?msg=swap_rejected", "/swaps"),
            "/time-off/request": (lambda: _time_off_request(store, form),
                                  "/time-off?msg=time_off_requested",
                                  "/time-off"),
            "/time-off/approve": (
                lambda: _time_off_decision(store, form, True),
                "/time-off?msg=time_off_approved", "/time-off"),
            "/time-off/reject": (
                lambda: _time_off_decision(store, form, False),
                "/time-off?msg=time_off_rejected", "/time-off"),
        }
        if path == "/logout":
            if session_id:
                server.discard_session(session_id)
            headers = dict(extra_headers)
            headers["Set-Cookie"] = self._cookie_header("", clear=True)
            self._redirect("/login", headers)
            return
        route = routes.get(path)
        if route is None:
            self._error_page(404, "Page not found.", extra_headers)
            return
        action, location, rerender = route
        try:
            result = action()
        except ShiftDeskError as exc:
            status = (404 if isinstance(exc, NotFoundError)
                      else 409 if isinstance(exc, ConflictError)
                      else 403 if isinstance(exc, AuthError) else 400)
            query = {}
            if form.get("week"):
                query = {"week": [form["week"]]}
            try:
                title, body = self._render_page(rerender, query, csrf)
            except ShiftDeskError:
                self._error_page(status, str(exc), extra_headers)
                return
            self._send(status, _layout(title, body, csrf=csrf,
                                       error=str(exc)), extra_headers)
            return
        week = quote(form.get("week", ""), safe="")
        target = location.format(week=week)
        if isinstance(result, dict):
            conflicts = result.get("conflicting_assignments") or []
            if conflicts:
                separator = "&" if "?" in target else "?"
                target += (separator + "conflicts="
                           + ",".join(str(int(c)) for c in conflicts))
        self._redirect(target, extra_headers)


def make_server(store_or_db_path: Any, host: str = "127.0.0.1",
                port: int = 8000, token: Optional[str] = None,
                allowed_hosts: Optional[Any] = None) -> ThreadingHTTPServer:
    """Build (but do not start) the ShiftDesk Pro web server.

    ``store_or_db_path`` is a ``Store`` instance or a path to its database.
    ``token`` is required and must be at least 32 characters (generate one
    with ``secrets.token_urlsafe(32)``).  ``allowed_hosts`` adds
    host names to the loopback-only ``Host`` allowlist (needed, for
    example, when running behind a Docker port mapping under a custom
    name); binding ``host="0.0.0.0"`` alone never widens it.
    """
    if not isinstance(token, str) or token == "":
        raise ValueError(
            "a non-empty auth token is required; refusing to run "
            "unauthenticated")
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"auth token must be at least {MIN_TOKEN_LENGTH} characters "
            "long; generate one with secrets.token_urlsafe(32)")
    if isinstance(store_or_db_path, (str, os.PathLike)):
        from .store import Store
        store = Store(str(store_or_db_path))
    else:
        store = store_or_db_path
    allowed = set(DEFAULT_ALLOWED_HOSTS)
    for entry in (allowed_hosts or []):
        normalized = _normalize_host(str(entry))
        if normalized:
            allowed.add(normalized)
    return _Server((host, port), _Handler, store,
                   token.encode("utf-8"), frozenset(allowed))


def serve(store_or_db_path: Any, host: str = "127.0.0.1", port: int = 8000,
          token: Optional[str] = None,
          allowed_hosts: Optional[Any] = None) -> None:
    """Run the web UI until interrupted (Ctrl-C)."""
    server = make_server(store_or_db_path, host, port, token, allowed_hosts)
    print(f"ShiftDesk Pro web UI on http://{host}:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
