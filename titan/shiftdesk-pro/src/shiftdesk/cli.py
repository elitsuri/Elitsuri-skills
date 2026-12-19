"""Command-line interface for ShiftDesk Pro.

The CLI is a thin adapter over the store, service, CSV, report, and web
layers.  It owns argument parsing, strict input validation for dates and
``HH:MM`` times, human-readable output, and clean error handling: expected
domain errors are reported as ``Error: ...`` on stderr with exit code 1 and
never as a Python traceback.

Conventions shared with the rest of the package:

* Money is an integer number of cents.
* Times of day are minutes since midnight; the CLI accepts strict
  ``HH:MM`` (24-hour, zero-padded).  ``24:00`` is accepted only as an end
  time so a shift can end exactly at midnight.
* Dates are ISO ``YYYY-MM-DD``; weekdays are Monday=0 .. Sunday=6 (the CLI
  also accepts weekday names such as ``mon`` or ``monday``).
* Skills are given as a semicolon-separated list, e.g. ``--skills "till;coffee"``.

The web UI token is read from the ``SHIFT_DESK_TOKEN`` environment variable
only.  It is deliberately never accepted as a command-line argument, where
it would leak into shell history and process listings.
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import os
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .errors import ShiftDeskError, ValidationError

__all__ = ["main", "build_parser"]

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEKDAY_NAMES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# --------------------------------------------------------------------------
# Input parsing helpers
# --------------------------------------------------------------------------

def parse_time(value: str, *, allow_midnight_end: bool = False) -> int:
    """Parse a strict ``HH:MM`` time into minutes since midnight."""
    if allow_midnight_end and value == "24:00":
        return 24 * 60
    match = _TIME_RE.match(value or "")
    if not match:
        raise ValidationError(
            f"invalid time {value!r}: expected HH:MM in 24-hour format, "
            "for example 09:30"
        )
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_cli_date(value: str) -> date:
    """Parse a strict ISO ``YYYY-MM-DD`` date."""
    if not _DATE_RE.match(value or ""):
        raise ValidationError(f"invalid date {value!r}: expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"invalid date {value!r}: not a real calendar date")


def parse_weekdays(values: Sequence[str]) -> list[int]:
    """Parse repeatable/comma-separated weekday arguments into sorted ints.

    Each ``--weekday`` occurrence may be a number (Monday=0 .. Sunday=6), a
    weekday name (``mon`` .. ``sun``, full names accepted), or a
    comma-separated mix such as ``mon,wed,fri`` or ``0,2,4``.
    """
    result: list[int] = []
    for raw in values:
        for part in str(raw).split(","):
            token = part.strip().lower()
            if not token:
                continue
            if token in _WEEKDAY_NAMES:
                weekday = _WEEKDAY_NAMES[token]
            elif token.isdigit() and 0 <= int(token) <= 6:
                weekday = int(token)
            else:
                raise ValidationError(
                    f"invalid weekday {part!r}: use 0-6 (Monday=0) or a name "
                    "such as mon, tue, wed, thu, fri, sat, sun"
                )
            if weekday not in result:
                result.append(weekday)
    if not result:
        raise ValidationError("at least one weekday is required")
    return sorted(result)


def parse_skills(value: Optional[str]) -> list[str]:
    """Parse a semicolon/comma-separated skill list, case-folded, de-duplicated."""
    skills: list[str] = []
    for part in re.split(r"[;,]", value or ""):
        skill = part.strip().casefold()
        if skill and skill not in skills:
            skills.append(skill)
    return skills


def _require_range(start: date, end: date) -> None:
    if end < start:
        raise ValidationError(
            f"end date {end.isoformat()} is before start date {start.isoformat()}"
        )


def _require_positive(name: str, value: int, *, allow_zero: bool = False) -> None:
    if value < 0 or (value == 0 and not allow_zero):
        bound = "zero or more" if allow_zero else "greater than zero"
        raise ValidationError(f"{name} must be {bound}, got {value}")


# --------------------------------------------------------------------------
# Small adapters over the domain/store/service contract
#
# The CLI codes against the documented contract (Store, Scheduler, io_csv,
# reports, web).  A few helpers below normalise return shapes (an id, a
# record, a list, a summary dict, or a count) so the CLI output stays stable
# and readable regardless of which shape a layer returns.
# --------------------------------------------------------------------------

# Semantic argument name -> parameter names other layers may use for it.
_PARAM_SYNONYMS: dict[str, tuple[str, ...]] = {
    "name": ("name", "title"),
    "role": ("role", "required_role", "job_role"),
    "skills": ("skills", "required_skills", "required_skill", "skill_set"),
    "rate_cents": ("hourly_rate_cents", "rate_cents", "pay_rate_cents",
                   "hourly_wage_cents", "wage_cents"),
    "max_weekly_minutes": ("max_weekly_minutes", "max_minutes_per_week",
                           "weekly_cap_minutes", "max_weekly_mins"),
    "employee_id": ("employee_id", "emp_id", "staff_id"),
    "weekday": ("weekday", "day_of_week", "day"),
    "start_min": ("start_min", "start_minutes", "start", "start_time_min"),
    "end_min": ("end_min", "end_minutes", "end", "end_time_min"),
    "headcount": ("headcount", "required_headcount", "staff_needed",
                  "needed", "count"),
    "location": ("location", "site", "branch"),
    "shift_id": ("shift_id",),
    "assignment_id": ("assignment_id",),
    "swap_id": ("swap_id", "swap_request_id", "request_id", "id"),
    "time_off_id": ("time_off_id", "request_id", "id"),
    "target_employee_id": ("target_employee_id", "to_employee_id",
                           "new_employee_id", "replacement_employee_id",
                           "other_employee_id", "colleague_id"),
    "requester_id": ("requester_id", "requested_by", "from_employee_id",
                     "requesting_employee_id"),
    "from_date": ("from_date", "date_from", "start_date", "start", "begin",
                  "week_start", "week", "on_or_after"),
    "to_date": ("to_date", "date_to", "end_date", "end", "until",
                "on_or_before"),
    "reason": ("reason", "note", "notes", "comment"),
    "status": ("status", "new_status", "state"),
    "force": ("force", "override"),
    "text": ("text", "csv_text", "content", "data", "source"),
}
_PARAM_TO_SEMANTIC = {
    alias: semantic
    for semantic, aliases in _PARAM_SYNONYMS.items()
    for alias in aliases
}


def _first_method(obj: Any, names: Iterable[str]) -> Optional[Callable[..., Any]]:
    for name in names:
        method = getattr(obj, name, None)
        if callable(method):
            return method
    return None


def _date_value(param: inspect.Parameter, value: date) -> Any:
    """Return ``value`` as a date or ISO string, matching the annotation."""
    annotation = str(param.annotation)
    if "str" in annotation and "date" not in annotation:
        return value.isoformat()
    return value


def _call_adaptive(func: Callable[..., Any], values: dict[str, Any],
                   *, object_value: Any = None,
                   store: Any = None, scheduler: Any = None,
                   db_path: Optional[str] = None) -> Any:
    """Call ``func`` supplying arguments matched by parameter name.

    Parameters named ``store``/``scheduler``/``db_path`` receive those
    objects; a single record-like parameter receives ``object_value``; other
    parameters are matched through :data:`_PARAM_SYNONYMS`.  Date values are
    passed as ``datetime.date`` unless the parameter is annotated ``str``,
    in which case an ISO string is passed.  If an unannotated callee rejects
    a date object with a type error, the call is retried once with ISO
    strings (the documented interchange format).
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return func()
    params = [
        p for p in signature.parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    ]
    has_var_kw = any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values())

    def build(dates_as_iso: bool) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        for param in params:
            name = param.name
            if name in ("store", "db", "database", "store_or_db_path",
                        "db_path_or_store") and store is not None:
                kwargs[name] = store
            elif name == "scheduler" and scheduler is not None:
                kwargs[name] = scheduler
            elif name in ("db_path", "database_path", "path") and db_path is not None:
                kwargs[name] = db_path
            elif object_value is not None and name in (
                    "employee", "emp", "availability", "template",
                    "shift_template", "shift", "assignment", "entry",
                    "record", "obj", "item", "entity"):
                kwargs[name] = object_value
            else:
                semantic = _PARAM_TO_SEMANTIC.get(name, name)
                if semantic in values:
                    value = values[semantic]
                    if isinstance(value, date):
                        value = value.isoformat() if dates_as_iso else _date_value(param, value)
                    kwargs[name] = value
                elif name in values:
                    kwargs[name] = values[name]
        if has_var_kw and not kwargs:
            # Keyword-only callees (for example a store add_* called without
            # a record object) receive the semantic values directly.  When
            # named parameters already matched, extra keywords would clash
            # with object-or-keywords APIs, so they are not added.
            for key, value in values.items():
                kwargs.setdefault(key, value)
        return kwargs

    kwargs = build(dates_as_iso=False)
    try:
        return func(**kwargs)
    except (TypeError, AttributeError):
        if any(isinstance(v, date) for v in values.values()):
            return func(**build(dates_as_iso=True))
        raise


def _get(record: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(record, dict) and name in record and record[name] is not None:
            return record[name]
        value = getattr(record, name, None)
        if value is not None and not callable(value):
            return value
    return default


def _as_list(result: Any) -> list[Any]:
    if result is None:
        return []
    if isinstance(result, dict):
        for key in ("items", "results", "shifts", "employees", "assignments",
                    "templates", "records", "data"):
            if isinstance(result.get(key), list):
                return result[key]
        return [result]
    if isinstance(result, (list, tuple)):
        return list(result)
    return [result]


def _record_id(result: Any) -> Any:
    if isinstance(result, int):
        return result
    return _get(result, "id", default=result)


def _fmt_minutes(value: Any) -> str:
    try:
        from .domain import fmt_minutes
        return fmt_minutes(int(value))
    except Exception:
        minutes = int(value)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _fmt_money(cents: Any) -> str:
    try:
        from .domain import fmt_money
        return fmt_money(int(cents))
    except Exception:
        cents = int(cents)
        sign = "-" if cents < 0 else ""
        cents = abs(cents)
        return f"{sign}{cents // 100}.{cents % 100:02d}"


def _fmt_skills(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, str):
        return value if value else "-"
    skills = [str(s) for s in value]
    return ";".join(skills) if skills else "-"


def _format_record(record: Any) -> str:
    """Render a record as ``key=value`` pairs for list output."""
    if isinstance(record, dict):
        items = list(record.items())
    elif dataclasses.is_dataclass(record):
        items = [(f.name, getattr(record, f.name)) for f in dataclasses.fields(record)]
    elif hasattr(record, "__dict__"):
        items = [(k, v) for k, v in vars(record).items() if not k.startswith("_")]
    else:
        return str(record)
    parts = []
    for key, value in items:
        if isinstance(value, (list, tuple, set)):
            value = ";".join(str(v) for v in value) or "-"
        parts.append(f"{key}={value}")
    return " ".join(parts)


def _build_record(class_names: Sequence[str], values: dict[str, Any]) -> Any:
    """Build a domain dataclass instance, mapping fields by synonym.

    Returns ``None`` when the domain class cannot be found, in which case
    callers fall back to passing plain keyword arguments to the store.
    """
    try:
        from . import domain
    except Exception:
        return None
    cls = None
    for name in class_names:
        cls = getattr(domain, name, None)
        if cls is not None:
            break
    if cls is None or not dataclasses.is_dataclass(cls):
        return None
    kwargs: dict[str, Any] = {}
    for field in dataclasses.fields(cls):
        semantic = _PARAM_TO_SEMANTIC.get(field.name, field.name)
        if field.name in values or semantic in values:
            value = values[field.name] if field.name in values else values[semantic]
            if field.name == "required_skill" and isinstance(value, (list, tuple)):
                # A template/shift requires at most one skill.
                value = value[0] if value else None
            annotation = str(field.type)
            if semantic == "skills" and isinstance(value, (list, tuple, set)):
                if "str" in annotation and "list" not in annotation and "tuple" not in annotation:
                    value = ";".join(value)
                elif "tuple" in annotation:
                    value = tuple(value)
                elif "set" in annotation or "frozenset" in annotation:
                    value = frozenset(value) if "frozenset" in annotation else set(value)
            kwargs[field.name] = value
        elif field.name == "id":
            kwargs[field.name] = None
        elif field.name in ("active", "is_active"):
            kwargs[field.name] = True
        elif field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
            # A required field we have no value for: supply a neutral value
            # based on its annotation so construction cannot fail spuriously.
            annotation = str(field.type)
            if "int" in annotation:
                kwargs[field.name] = 0
            elif "bool" in annotation:
                kwargs[field.name] = False
            elif "list" in annotation:
                kwargs[field.name] = []
            elif "tuple" in annotation:
                kwargs[field.name] = ()
            else:
                kwargs[field.name] = ""
    try:
        return cls(**kwargs)
    except TypeError:
        return None


def _summarise_result(verb: str, noun: str, result: Any) -> list[str]:
    """Turn a service return value into stable CLI output lines."""
    if result is None:
        return [f"{verb} {noun}."]
    if isinstance(result, bool):
        return [f"{verb} {noun}: {'yes' if result else 'no'}"]
    if isinstance(result, int):
        return [f"{verb} {result} {noun}."]
    if isinstance(result, (list, tuple)):
        lines = [f"{verb} {len(result)} {noun}."]
        lines.extend(f"  {_format_record(item)}" for item in result)
        return lines
    if isinstance(result, dict):
        lines = [f"{verb} {noun}:"]
        for key in sorted(result):
            value = result[key]
            if isinstance(value, (list, tuple)):
                lines.append(f"  {key}: {len(value)}")
                lines.extend(f"    {_format_record(item)}" for item in value)
            else:
                lines.append(f"  {key}: {value}")
        return lines
    return [f"{verb} {noun}: {_format_record(result)}"]


# --------------------------------------------------------------------------
# Store / scheduler access
# --------------------------------------------------------------------------

class _Context:
    """Lazily opened store + scheduler for one CLI invocation."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._store: Any = None
        self._scheduler: Any = None

    @property
    def store(self) -> Any:
        if self._store is None:
            from .store import Store

            if self.db_path != ":memory:":
                parent = Path(self.db_path).expanduser().parent
                if str(parent) not in ("", "."):
                    parent.mkdir(parents=True, exist_ok=True)
            self._store = Store(self.db_path)
            init_schema = getattr(self._store, "init_schema", None)
            if callable(init_schema):
                init_schema()
        return self._store

    @property
    def scheduler(self) -> Any:
        if self._scheduler is None:
            from .services import Scheduler

            self._scheduler = Scheduler(self.store)
        return self._scheduler

    def close(self) -> None:
        close = getattr(self._store, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def _store_call(ctx: _Context, names: Sequence[str], values: dict[str, Any],
                *, object_value: Any = None) -> Any:
    method = _first_method(ctx.store, names)
    if method is None:
        raise ShiftDeskError(
            f"store does not provide any of: {', '.join(names)}"
        )
    return _call_adaptive(method, values, object_value=object_value,
                          store=ctx.store, db_path=ctx.db_path)


def _scheduler_call(ctx: _Context, names: Sequence[str],
                    values: dict[str, Any]) -> Any:
    method = _first_method(ctx.scheduler, names)
    if method is None:
        raise ShiftDeskError(
            f"scheduler does not provide any of: {', '.join(names)}"
        )
    return _call_adaptive(method, values, store=ctx.store,
                          scheduler=ctx.scheduler, db_path=ctx.db_path)


def _list_shifts(ctx: _Context, start: date, end: date) -> list[Any]:
    result = _store_call(
        ctx, ("list_shifts", "get_shifts", "shifts_between", "all_shifts"),
        {"from_date": start, "to_date": end},
    )
    shifts = _as_list(result)
    # Defensive filter in case a store returns every shift.
    filtered = []
    for shift in shifts:
        raw = _get(shift, "date", "shift_date", "day")
        try:
            shift_date = raw if isinstance(raw, date) else date.fromisoformat(str(raw)[:10])
        except (TypeError, ValueError):
            filtered.append(shift)
            continue
        if start <= shift_date <= end:
            filtered.append(shift)
    return filtered


# --------------------------------------------------------------------------
# Command implementations (each returns an exit code)
# --------------------------------------------------------------------------

def cmd_init(ctx: _Context, args: argparse.Namespace) -> int:
    _ = ctx.store  # opening the store creates the file and schema
    print(f"Initialized ShiftDesk database at {ctx.db_path}")
    return 0


def cmd_seed_demo(ctx: _Context, args: argparse.Namespace) -> int:
    from .services import seed_demo

    result = _call_adaptive(seed_demo, {}, store=ctx.store,
                            scheduler=ctx.scheduler, db_path=ctx.db_path)
    if result is None:
        employees = _as_list(_store_call(
            ctx, ("list_employees", "get_employees", "all_employees"), {}))
        templates = _as_list(_store_call(
            ctx, ("list_templates", "list_shift_templates", "get_templates"), {}))
        print("Seeded demo data (fictional): "
              f"{len(employees)} employee(s), {len(templates)} shift template(s).")
    else:
        for line in _summarise_result("Seeded", "demo data", result):
            print(line)
    return 0


def cmd_dashboard(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    func = getattr(reports, "dashboard_md", None)
    if func is None:
        raise ShiftDeskError("reports.dashboard_md is not available")
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    text = _call_adaptive(
        func,
        {"from_date": week_start, "to_date": week_start + timedelta(days=6),
         "week_start": week_start},
        store=ctx.store, scheduler=ctx.scheduler, db_path=ctx.db_path,
    )
    print(str(text).rstrip())
    return 0


def cmd_employee_add(ctx: _Context, args: argparse.Namespace) -> int:
    _require_positive("--rate-cents", args.rate_cents, allow_zero=True)
    _require_positive("--max-weekly-minutes", args.max_weekly_minutes)
    values = {
        "name": args.name.strip(),
        "role": args.role.strip().casefold(),
        "skills": parse_skills(args.skills),
        "rate_cents": args.rate_cents,
        "max_weekly_minutes": args.max_weekly_minutes,
    }
    if not values["name"]:
        raise ValidationError("employee name must not be empty")
    record = _build_record(("Employee",), values)
    result = _store_call(
        ctx, ("add_employee", "create_employee", "insert_employee",
              "save_employee", "upsert_employee"),
        values, object_value=record,
    )
    employee_id = _record_id(result)
    print(f"Added employee id={employee_id} name={values['name']} "
          f"role={values['role']} skills={_fmt_skills(values['skills'])} "
          f"rate={_fmt_money(values['rate_cents'])}/h "
          f"max_weekly_minutes={values['max_weekly_minutes']}")
    return 0


def cmd_employee_list(ctx: _Context, args: argparse.Namespace) -> int:
    employees = _as_list(_store_call(
        ctx, ("list_employees", "get_employees", "all_employees"), {}))
    if not employees:
        print("No employees.")
        return 0
    for employee in employees:
        rate = _get(employee, "hourly_rate_cents", "rate_cents",
                    "pay_rate_cents", "hourly_wage_cents", default=0)
        print(
            f"id={_get(employee, 'id')} name={_get(employee, 'name')} "
            f"role={_get(employee, 'role', default='-')} "
            f"skills={_fmt_skills(_get(employee, 'skills', 'required_skills'))} "
            f"rate={_fmt_money(rate)}/h "
            f"max_weekly_minutes={_get(employee, 'max_weekly_minutes', 'max_minutes_per_week', default='-')}"
        )
    return 0


def cmd_availability_set(ctx: _Context, args: argparse.Namespace) -> int:
    """Add availability windows for an employee.

    Repeatable semantics: ``--weekday`` may be repeated and/or comma-separated
    (``--weekday mon --weekday wed,fri``), and the command may be run again
    for the same employee to add another window (for example a split day).
    Windows are additive from the CLI's point of view: existing windows are
    read, merged with the new ones (exact duplicates dropped), and the full
    set is written back through ``Store.set_availability``, which replaces
    an employee's availability atomically.  A shift is coverable only when
    one single window covers the whole shift.
    """
    start_min = parse_time(args.start)
    end_min = parse_time(args.end, allow_midnight_end=True)
    if end_min <= start_min:
        raise ValidationError("--end must be after --start")
    weekdays = parse_weekdays(args.weekday)
    method = _first_method(ctx.store, ("set_availability",))
    if method is None:
        raise ShiftDeskError("store does not provide set_availability")
    # Read-merge-write in one transaction so a concurrent writer cannot
    # slip a window in between the read and the replace (lost update).
    with ctx.store.transaction():
        existing = _as_list(_store_call(
            ctx, ("list_availability", "list_availabilities",
                  "get_availability"),
            {"employee_id": args.employee}))
        merged: dict[tuple[int, int, int], Any] = {}
        for window in existing:
            key = (int(_get(window, "weekday", default=0)),
                   int(_get(window, "start_min", "start_minutes", "start",
                            default=0)),
                   int(_get(window, "end_min", "end_minutes", "end",
                            default=0)))
            record = _build_record(("Availability",), {
                "employee_id": args.employee, "weekday": key[0],
                "start_min": key[1], "end_min": key[2]})
            merged[key] = record if record is not None else window
        for weekday in weekdays:
            key = (weekday, start_min, end_min)
            merged[key] = _build_record(("Availability",), {
                "employee_id": args.employee, "weekday": weekday,
                "start_min": start_min, "end_min": end_min})
        windows = [merged[key] for key in sorted(merged)]
        method(args.employee, windows)
    for weekday in weekdays:
        print(f"Set availability employee_id={args.employee} "
              f"weekday={weekday} ({_WEEKDAY_LABELS[weekday]}) "
              f"{_fmt_minutes(start_min)}-{_fmt_minutes(end_min)}")
    return 0


def cmd_availability_list(ctx: _Context, args: argparse.Namespace) -> int:
    values: dict[str, Any] = {}
    if args.employee is not None:
        values["employee_id"] = args.employee
    rows = _as_list(_store_call(
        ctx, ("list_availability", "list_availabilities", "get_availability",
              "all_availability"), values))
    if args.employee is not None:
        rows = [r for r in rows
                if _get(r, "employee_id") in (None, args.employee)]
    if not rows:
        print("No availability windows.")
        return 0
    for row in rows:
        weekday = _get(row, "weekday", "day_of_week", default="-")
        label = _WEEKDAY_LABELS[weekday] if isinstance(weekday, int) and 0 <= weekday <= 6 else "-"
        print(
            f"employee_id={_get(row, 'employee_id')} "
            f"weekday={weekday} ({label}) "
            f"{_fmt_minutes(_get(row, 'start_min', 'start_minutes', 'start', default=0))}-"
            f"{_fmt_minutes(_get(row, 'end_min', 'end_minutes', 'end', default=0))}"
        )
    return 0


def cmd_template_add(ctx: _Context, args: argparse.Namespace) -> int:
    start_min = parse_time(args.start)
    end_min = parse_time(args.end, allow_midnight_end=True)
    if end_min <= start_min:
        raise ValidationError("--end must be after --start")
    _require_positive("--headcount", args.headcount)
    skills = parse_skills(args.skill)
    if len(skills) > 1:
        raise ValidationError(
            "a shift template requires at most one skill; "
            f"got {len(skills)}: {';'.join(skills)}"
        )
    weekdays = parse_weekdays(args.weekday)
    for weekday in weekdays:
        values = {
            "name": args.name.strip(),
            "weekday": weekday,
            "start_min": start_min,
            "end_min": end_min,
            "role": args.role.strip().casefold(),
            "skills": skills,
            "headcount": args.headcount,
        }
        if not values["name"]:
            raise ValidationError("template name must not be empty")
        record = _build_record(("ShiftTemplate", "Template"), values)
        result = _store_call(
            ctx, ("add_template", "add_shift_template", "create_template",
                  "create_shift_template", "insert_template", "save_template"),
            values, object_value=record,
        )
        print(f"Added template id={_record_id(result)} name={values['name']} "
              f"weekday={weekday} ({_WEEKDAY_LABELS[weekday]}) "
              f"{_fmt_minutes(start_min)}-{_fmt_minutes(end_min)} "
              f"role={values['role']} "
              f"required_skill={skills[0] if skills else '-'} "
              f"headcount={values['headcount']}")
    return 0


def cmd_template_list(ctx: _Context, args: argparse.Namespace) -> int:
    templates = _as_list(_store_call(
        ctx, ("list_templates", "list_shift_templates", "get_templates",
              "all_templates"), {}))
    if not templates:
        print("No shift templates.")
        return 0
    for template in templates:
        weekday = _get(template, "weekday", "day_of_week", default="-")
        label = _WEEKDAY_LABELS[weekday] if isinstance(weekday, int) and 0 <= weekday <= 6 else "-"
        print(
            f"id={_get(template, 'id')} name={_get(template, 'name')} "
            f"weekday={weekday} ({label}) "
            f"{_fmt_minutes(_get(template, 'start_min', 'start_minutes', 'start', default=0))}-"
            f"{_fmt_minutes(_get(template, 'end_min', 'end_minutes', 'end', default=0))} "
            f"role={_get(template, 'role', 'required_role', default='-')} "
            f"required_skill={_get(template, 'required_skill', 'skills', default='-') or '-'} "
            f"headcount={_get(template, 'headcount', 'required_headcount', default=1)}"
        )
    return 0


def cmd_generate(ctx: _Context, args: argparse.Namespace) -> int:
    start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
    _require_range(start, end)
    result = _scheduler_call(
        ctx, ("generate_shifts", "generate"),
        {"from_date": start, "to_date": end})
    for line in _summarise_result("Generated", "shift(s)", result):
        print(line)
    return 0


def cmd_auto_assign(ctx: _Context, args: argparse.Namespace) -> int:
    start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
    _require_range(start, end)
    result = _scheduler_call(
        ctx, ("auto_assign", "autoassign"),
        {"from_date": start, "to_date": end})
    for line in _summarise_result("Auto-assigned", "assignment(s)", result):
        print(line)
    return 0


def cmd_shifts_list(ctx: _Context, args: argparse.Namespace) -> int:
    start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
    _require_range(start, end)
    shifts = _list_shifts(ctx, start, end)
    # Best-effort assignment overlay; absence must not break listing shifts.
    by_shift: dict[Any, list[Any]] = {}
    try:
        assignments = _as_list(_store_call(
            ctx, ("list_assignments", "get_assignments", "all_assignments"),
            {"from_date": start, "to_date": end}))
    except Exception:
        assignments = []
    for assignment in assignments:
        # Declined assignments do not fill a slot; keep them out of the
        # assigned overlay.
        if str(_get(assignment, "status", default="")).lower() not in (
                "assigned", "confirmed"):
            continue
        by_shift.setdefault(_get(assignment, "shift_id"), []).append(assignment)
    if not shifts:
        print("No shifts in range.")
        return 0
    for shift in shifts:
        shift_id = _get(shift, "id")
        assigned = by_shift.get(shift_id, [])
        employee_ids = ",".join(str(_get(a, "employee_id")) for a in assigned) or "-"
        assignment_ids = ",".join(str(_get(a, "id")) for a in assigned) or "-"
        print(
            f"id={shift_id} date={_get(shift, 'date', 'shift_date')} "
            f"{_fmt_minutes(_get(shift, 'start_min', 'start_minutes', 'start', default=0))}-"
            f"{_fmt_minutes(_get(shift, 'end_min', 'end_minutes', 'end', default=0))} "
            f"role={_get(shift, 'role', 'required_role', default='-')} "
            f"required_skill={_get(shift, 'required_skill', 'skills', default='-') or '-'} "
            f"headcount={_get(shift, 'headcount', 'required_headcount', default=1)} "
            f"status={_get(shift, 'status', default='-')} "
            f"template_id={_get(shift, 'template_id', default='-')} "
            f"assigned_employee_ids={employee_ids} assignment_ids={assignment_ids}"
        )
    return 0


def cmd_assign(ctx: _Context, args: argparse.Namespace) -> int:
    result = _scheduler_call(
        ctx, ("assign", "assign_employee"),
        {"shift_id": args.shift, "employee_id": args.employee,
         "force": bool(args.force)})
    print(f"Assigned employee_id={args.employee} to shift_id={args.shift} "
          f"assignment_id={_record_id(result)}")
    return 0


def cmd_unassign(ctx: _Context, args: argparse.Namespace) -> int:
    _scheduler_call(ctx, ("unassign", "remove_assignment"),
                    {"assignment_id": args.assignment, "id": args.assignment})
    print(f"Removed assignment_id={args.assignment}")
    return 0


def cmd_confirm(ctx: _Context, args: argparse.Namespace) -> int:
    _scheduler_call(ctx, ("confirm_assignment", "confirm"),
                    {"assignment_id": args.assignment, "id": args.assignment})
    print(f"Confirmed assignment_id={args.assignment}")
    return 0


def cmd_decline(ctx: _Context, args: argparse.Namespace) -> int:
    _scheduler_call(ctx, ("decline_assignment", "decline"),
                    {"assignment_id": args.assignment, "id": args.assignment})
    print(f"Declined assignment_id={args.assignment}")
    return 0


def cmd_publish(ctx: _Context, args: argparse.Namespace) -> int:
    start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
    _require_range(start, end)
    # Atomic in the scheduler; cancelled shifts are never resurrected.
    result = _scheduler_call(
        ctx, ("publish_range", "publish_shifts", "publish"),
        {"from_date": start, "to_date": end})
    if isinstance(result, dict):
        published = result.get("published", 0)
        total = result.get("total", published)
        print(f"Published {published} shift(s) between {start.isoformat()} "
              f"and {end.isoformat()} ({total} in range).")
    else:
        for line in _summarise_result("Published", "shift(s)", result):
            print(line)
    return 0


def cmd_swap_request(ctx: _Context, args: argparse.Namespace) -> int:
    values: dict[str, Any] = {"assignment_id": args.assignment}
    if args.to_employee is not None:
        values["target_employee_id"] = args.to_employee
    result = _scheduler_call(ctx, ("request_swap", "create_swap_request"), values)
    print(f"Requested swap id={_record_id(result)} "
          f"assignment_id={args.assignment}"
          + (f" to_employee_id={args.to_employee}" if args.to_employee else ""))
    return 0


def _swap_decision(ctx: _Context, args: argparse.Namespace,
                   names: Sequence[str], verb: str) -> int:
    values: dict[str, Any] = {"swap_id": args.swap, "id": args.swap}
    _scheduler_call(ctx, names, values)
    print(f"{verb} swap id={args.swap}")
    return 0


def cmd_swap_list(ctx: _Context, args: argparse.Namespace) -> int:
    rows = _as_list(_store_call(
        ctx, ("list_swap_requests", "list_swaps", "get_swap_requests",
              "all_swap_requests"), {}))
    if not rows:
        print("No swap requests.")
        return 0
    for row in rows:
        print(_format_record(row))
    return 0


def cmd_time_off_request(ctx: _Context, args: argparse.Namespace) -> int:
    start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
    _require_range(start, end)
    result = _scheduler_call(
        ctx, ("request_time_off", "create_time_off"),
        {"employee_id": args.employee, "from_date": start, "to_date": end,
         "reason": args.reason or ""})
    print(f"Requested time off id={_record_id(result)} "
          f"employee_id={args.employee} {start.isoformat()}..{end.isoformat()}")
    return 0


def _time_off_decision(ctx: _Context, args: argparse.Namespace,
                       names: Sequence[str], verb: str) -> int:
    result = _scheduler_call(ctx, names,
                             {"time_off_id": args.time_off, "id": args.time_off})
    print(f"{verb} time off id={args.time_off}")
    if isinstance(result, dict):
        conflicts = result.get("conflicting_assignments") or []
        if conflicts:
            print("Warning: employee already holds assignment(s) "
                  + ", ".join(str(c) for c in conflicts)
                  + " inside the approved window; swap or unassign them.")
    return 0


def cmd_time_off_list(ctx: _Context, args: argparse.Namespace) -> int:
    values: dict[str, Any] = {}
    if args.employee is not None:
        values["employee_id"] = args.employee
    rows = _as_list(_store_call(
        ctx, ("list_time_off", "list_time_off_requests", "get_time_off",
              "all_time_off"), values))
    if args.employee is not None:
        rows = [r for r in rows if _get(r, "employee_id") in (None, args.employee)]
    if not rows:
        print("No time-off requests.")
        return 0
    for row in rows:
        print(_format_record(row))
    return 0


def _report_range(args: argparse.Namespace) -> tuple[date, date]:
    """Resolve --week / --from+--to / default current week into a range."""
    if getattr(args, "week", None):
        anchor = parse_cli_date(args.week)
        start = anchor - timedelta(days=anchor.weekday())
        if (date.max - start).days < 6:
            raise ValidationError("--week is too close to 9999-12-31")
        return start, start + timedelta(days=6)
    if getattr(args, "from_date", None) or getattr(args, "to_date", None):
        if not (args.from_date and args.to_date):
            raise ValidationError("--from and --to must be given together")
        start, end = parse_cli_date(args.from_date), parse_cli_date(args.to_date)
        _require_range(start, end)
        return start, end
    today = date.today()
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6)


def cmd_report(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    start, end = _report_range(args)
    func_names = {
        "schedule": "weekly_schedule_md",
        "coverage": "coverage_md",
        "cost": "labor_cost_md",
        "hours": "employee_hours_md",
    }
    func = getattr(reports, func_names[args.kind], None)
    if func is None:
        raise ShiftDeskError(f"reports.{func_names[args.kind]} is not available")
    values: dict[str, Any] = {"from_date": start, "to_date": end,
                              "week_start": start}
    if args.kind == "hours" and getattr(args, "employee", None) is None:
        employees = _as_list(_store_call(
            ctx, ("list_employees", "get_employees", "all_employees"), {}))
        if not employees:
            print("No employees.")
            return 0
        for employee in employees:
            text = _call_adaptive(
                func, {**values, "employee_id": _get(employee, "id")},
                store=ctx.store, scheduler=ctx.scheduler, db_path=ctx.db_path)
            print(str(text).rstrip())
            print()
        return 0
    if getattr(args, "employee", None) is not None:
        values["employee_id"] = args.employee
    text = _call_adaptive(func, values, store=ctx.store,
                          scheduler=ctx.scheduler, db_path=ctx.db_path)
    print(str(text).rstrip())
    return 0


def cmd_export(ctx: _Context, args: argparse.Namespace) -> int:
    from . import io_csv

    func = getattr(io_csv, f"export_{args.kind}", None)
    if func is None:
        raise ShiftDeskError(f"io_csv.export_{args.kind} is not available")
    text = _call_adaptive(func, {}, store=ctx.store,
                          scheduler=ctx.scheduler, db_path=ctx.db_path)
    text = str(text)
    if not text.endswith("\n"):
        text += "\n"
    if args.out:
        Path(args.out).expanduser().write_text(text, encoding="utf-8", newline="")
        print(f"Exported {args.kind} to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_import(ctx: _Context, args: argparse.Namespace) -> int:
    from . import io_csv

    func = getattr(io_csv, f"import_{args.kind}", None)
    if func is None:
        raise ShiftDeskError(f"io_csv.import_{args.kind} is not available")
    input_path = Path(args.input_path).expanduser()
    # Check size before reading the whole file into memory.
    if input_path.stat().st_size > 5_000_000:
        raise ValidationError(
            f"import file is too large (over 5 MB): {args.input_path}")
    text = input_path.read_text(encoding="utf-8")
    result = _call_adaptive(func, {"text": text}, store=ctx.store,
                            scheduler=ctx.scheduler, db_path=ctx.db_path)
    if isinstance(result, int):
        print(f"Imported {result} {args.kind} record(s) from {args.input_path}")
    elif isinstance(result, (list, tuple)):
        print(f"Imported {len(result)} {args.kind} record(s) from {args.input_path}")
    elif isinstance(result, dict):
        for line in _summarise_result("Imported", f"{args.kind} record(s)", result):
            print(line)
        if result.get("errors"):
            # Partial import: valid rows landed, bad rows were reported.
            print(f"Error: {len(result['errors'])} row(s) could not be "
                  "imported (see above).", file=sys.stderr)
            return 1
    else:
        print(f"Imported {args.kind} from {args.input_path}")
    return 0


def cmd_serve(ctx: _Context, args: argparse.Namespace) -> int:
    token = os.environ.get("SHIFT_DESK_TOKEN", "").strip()
    if not token:
        raise ValidationError(
            "SHIFT_DESK_TOKEN environment variable is not set; refusing to "
            "start the web UI without a token. Set it first, for example: "
            "SHIFT_DESK_TOKEN=<a long random value> shiftdesk serve"
        )
    if len(token) < 32:
        raise ValidationError(
            "SHIFT_DESK_TOKEN must be at least 32 characters long; "
            "generate one with: python3 -c \"import secrets; "
            "print(secrets.token_urlsafe(32))\""
        )
    _require_positive("--port", args.port)
    if args.port > 65535:
        raise ValidationError(f"--port must be at most 65535, got {args.port}")
    from . import web

    serve = getattr(web, "serve", None)
    if serve is None:
        raise ShiftDeskError("web.serve is not available")
    allowed_hosts = list(args.allowed_host or []) or None
    print(f"Starting ShiftDesk web UI on http://{args.host}:{args.port} "
          "(token required; Ctrl+C to stop)", flush=True)
    _call_adaptive(
        serve,
        {"host": args.host, "port": args.port, "token": token,
         "allowed_hosts": allowed_hosts},
        store=ctx.store, scheduler=ctx.scheduler, db_path=ctx.db_path,
    )
    return 0


# --------------------------------------------------------------------------
# Argument parser
# --------------------------------------------------------------------------

def _add_range(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    parser.add_argument("--from", dest="from_date", required=required,
                        metavar="YYYY-MM-DD", help="start date (inclusive)")
    parser.add_argument("--to", dest="to_date", required=required,
                        metavar="YYYY-MM-DD", help="end date (inclusive)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shiftdesk",
        description="ShiftDesk Pro: workforce shift scheduling for small "
                    "businesses (SQLite, standard library only).",
    )
    parser.add_argument("--db", default="shiftdesk.db", metavar="PATH",
                        help="SQLite database path (default: shiftdesk.db)")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="create the database and schema")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("seed-demo",
                       help="seed fictional demo employees/templates/shifts")
    p.set_defaults(func=cmd_seed_demo)

    p = sub.add_parser("dashboard", help="print a Markdown dashboard summary")
    p.set_defaults(func=cmd_dashboard)

    # employee -------------------------------------------------------------
    p = sub.add_parser("employee", help="manage employees")
    emp = p.add_subparsers(dest="employee_command", metavar="COMMAND")
    q = emp.add_parser("add", help="add an employee")
    q.add_argument("--name", required=True, help="employee display name")
    q.add_argument("--role", default="general",
                   help="role, e.g. barista (default: general)")
    q.add_argument("--skills", default="",
                   help='semicolon-separated skills, e.g. "till;coffee"')
    q.add_argument("--rate-cents", type=int, default=0,
                   help="hourly pay rate in cents, e.g. 1850 for 18.50/h")
    q.add_argument("--max-weekly-minutes", type=int, default=2400,
                   help="weekly hours cap in minutes (default: 2400 = 40h)")
    q.set_defaults(func=cmd_employee_add)
    q = emp.add_parser("list", help="list employees")
    q.set_defaults(func=cmd_employee_list)

    # availability ---------------------------------------------------------
    p = sub.add_parser("availability", help="manage weekly availability")
    av = p.add_subparsers(dest="availability_command", metavar="COMMAND")
    q = av.add_parser(
        "set",
        help="add availability window(s); --weekday is repeatable and/or "
             "comma-separated, and re-running adds another window")
    q.add_argument("--employee", type=int, required=True, help="employee id")
    q.add_argument("--weekday", action="append", required=True,
                   metavar="DAY",
                   help="0-6 (Monday=0) or mon..sun; repeat or comma-separate")
    q.add_argument("--start", required=True, metavar="HH:MM")
    q.add_argument("--end", required=True, metavar="HH:MM",
                   help="end time; 24:00 means midnight")
    q.set_defaults(func=cmd_availability_set)
    q = av.add_parser("list", help="list availability windows")
    q.add_argument("--employee", type=int, help="only this employee id")
    q.set_defaults(func=cmd_availability_list)

    # template -------------------------------------------------------------
    p = sub.add_parser("template", help="manage recurring shift templates")
    tp = p.add_subparsers(dest="template_command", metavar="COMMAND")
    q = tp.add_parser("add", help="add a shift template")
    q.add_argument("--name", required=True, help="template name")
    q.add_argument("--weekday", action="append", required=True, metavar="DAY",
                   help="0-6 (Monday=0) or mon..sun; repeat or comma-separate")
    q.add_argument("--start", required=True, metavar="HH:MM")
    q.add_argument("--end", required=True, metavar="HH:MM",
                   help="end time; 24:00 means midnight")
    q.add_argument("--role", default="general", help="required role")
    q.add_argument("--skill", "--skills", dest="skill", default="",
                   help="the one required skill, e.g. till (optional)")
    q.add_argument("--headcount", type=int, default=1,
                   help="people needed per shift (default: 1)")
    q.set_defaults(func=cmd_template_add)
    q = tp.add_parser("list", help="list shift templates")
    q.set_defaults(func=cmd_template_list)

    # scheduling -----------------------------------------------------------
    p = sub.add_parser("generate",
                       help="generate dated shifts from templates in a range")
    _add_range(p)
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("auto-assign",
                       help="auto-assign eligible employees to shifts in a range")
    _add_range(p)
    p.set_defaults(func=cmd_auto_assign)

    p = sub.add_parser("shifts", help="inspect generated shifts")
    sh = p.add_subparsers(dest="shifts_command", metavar="COMMAND")
    q = sh.add_parser("list", help="list shifts in a range")
    _add_range(q)
    q.set_defaults(func=cmd_shifts_list)

    p = sub.add_parser("assign", help="assign an employee to a shift")
    p.add_argument("--shift", type=int, required=True, help="shift id")
    p.add_argument("--employee", type=int, required=True, help="employee id")
    p.add_argument("--force", action="store_true",
                   help="skip eligibility checks (role, skill, availability, "
                        "time off, overlap, weekly cap, prior decline); "
                        "headcount, duplicate and cancelled-shift checks "
                        "still apply")
    p.set_defaults(func=cmd_assign)

    p = sub.add_parser("unassign", help="remove an assignment")
    p.add_argument("--assignment", type=int, required=True, help="assignment id")
    p.set_defaults(func=cmd_unassign)

    p = sub.add_parser("confirm", help="confirm an assignment")
    p.add_argument("--assignment", type=int, required=True, help="assignment id")
    p.set_defaults(func=cmd_confirm)

    p = sub.add_parser("decline", help="decline an assignment")
    p.add_argument("--assignment", type=int, required=True, help="assignment id")
    p.set_defaults(func=cmd_decline)

    p = sub.add_parser("publish",
                       help="mark all shifts in a range as published")
    _add_range(p)
    p.set_defaults(func=cmd_publish)

    # swaps ----------------------------------------------------------------
    p = sub.add_parser("swap", help="manage shift swap requests")
    sw = p.add_subparsers(dest="swap_command", metavar="COMMAND")
    q = sw.add_parser("request", help="request a swap for an assignment")
    q.add_argument("--assignment", type=int, required=True, help="assignment id")
    q.add_argument("--to-employee", type=int,
                   help="employee asked to take the shift (optional: open swap)")
    q.set_defaults(func=cmd_swap_request)
    for name, names, verb in (
            ("approve", ("approve_swap",), "Approved"),
            ("reject", ("reject_swap",), "Rejected"),
            ("cancel", ("cancel_swap",), "Cancelled")):
        q = sw.add_parser(name, help=f"{name} a swap request")
        q.add_argument("--swap", type=int, required=True, help="swap request id")
        q.set_defaults(func=lambda ctx, args, n=names, v=verb:
                       _swap_decision(ctx, args, n, v))
    q = sw.add_parser("list", help="list swap requests")
    q.set_defaults(func=cmd_swap_list)

    # time off -------------------------------------------------------------
    p = sub.add_parser("time-off", help="manage time-off requests")
    to = p.add_subparsers(dest="time_off_command", metavar="COMMAND")
    q = to.add_parser("request", help="request time off")
    q.add_argument("--employee", type=int, required=True, help="employee id")
    _add_range(q)
    q.add_argument("--reason", default="", help="optional reason")
    q.set_defaults(func=cmd_time_off_request)
    for name, names, verb in (
            ("approve", ("approve_time_off",), "Approved"),
            ("reject", ("reject_time_off",), "Rejected")):
        q = to.add_parser(name, help=f"{name} a time-off request")
        q.add_argument("--time-off", type=int, required=True,
                       help="time-off request id")
        q.set_defaults(func=lambda ctx, args, n=names, v=verb:
                       _time_off_decision(ctx, args, n, v))
    q = to.add_parser("list", help="list time-off requests")
    q.add_argument("--employee", type=int, help="only this employee id")
    q.set_defaults(func=cmd_time_off_list)

    # reports --------------------------------------------------------------
    p = sub.add_parser("report", help="print a Markdown report")
    p.add_argument("kind", choices=["schedule", "coverage", "cost", "hours"],
                   help="schedule | coverage | cost | hours")
    p.add_argument("--week", metavar="YYYY-MM-DD",
                   help="any date in the week to report on")
    _add_range(p, required=False)
    p.add_argument("--employee", type=int,
                   help="restrict the hours report to one employee id")
    p.set_defaults(func=cmd_report)

    # CSV ------------------------------------------------------------------
    p = sub.add_parser("export", help="export employees/templates as CSV")
    p.add_argument("kind", choices=["employees", "templates"])
    p.add_argument("--out", metavar="FILE",
                   help="write to FILE instead of stdout")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("import", help="import employees/templates from CSV")
    p.add_argument("kind", choices=["employees", "templates"])
    p.add_argument("--in", dest="input_path", required=True, metavar="FILE",
                   help="CSV file to import")
    p.set_defaults(func=cmd_import)

    # web UI ---------------------------------------------------------------
    p = sub.add_parser(
        "serve",
        help="serve the local web UI (token from SHIFT_DESK_TOKEN env var)")
    p.add_argument("--host", default="127.0.0.1",
                   help="bind host (default: 127.0.0.1, local only)")
    p.add_argument("--port", type=int, default=8000,
                   help="bind port (default: 8000)")
    p.add_argument("--allowed-host", action="append", metavar="HOST",
                   help="extra Host header value to allow; repeatable. "
                        "Required when serving behind a hostname/proxy.")
    p.set_defaults(func=cmd_serve)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point.  Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help(sys.stderr)
        return 2
    ctx = _Context(args.db)
    try:
        return int(func(ctx, args))
    except ShiftDeskError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        # Lock contention / corrupt database: clean error, no traceback.
        print(f"Error: database error: {exc}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print("Error: input is not valid UTF-8 text", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    finally:
        ctx.close()


if __name__ == "__main__":
    sys.exit(main())
