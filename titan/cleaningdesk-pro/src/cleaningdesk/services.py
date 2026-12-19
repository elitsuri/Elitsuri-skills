"""Business logic for CleaningDesk Pro.

Every public function takes a ``Store`` as its first argument, validates
its inputs through :mod:`cleaningdesk.domain`, performs all writes inside
``store.transaction()`` and returns plain dictionaries or lists of them.

Money crossing this layer's public boundary is parsed with
``domain.parse_money`` (so an ``int`` means whole currency units, exactly
as the domain contract states); money stored in the database and money
returned in row dictionaries is always integer cents.

Conflict checks (cleaner/site overlap and the cleaner's daily minute
cap) always run inside the same write transaction as the insert or
update they guard, so a check can never race the write it protects.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

from .domain import (
    DEFAULT_TAX_RATE_BP,
    MAX_ABS_INT,
    MAX_ID,
    ISSUE_SEVERITIES,
    JOB_STATUSES,
    PAYMENT_METHODS,
    optional_text,
    overlaps,
    parse_date,
    parse_money,
    parse_time,
    require_int,
    require_text,
    time_to_minutes,
    validate_email,
    validate_phone,
    vat_cents,
)
from .errors import ConflictError, NotFoundError, StateError, ValidationError
from .store import now_iso

__all__ = [
    "add_client", "update_client", "set_client_active", "get_client",
    "list_clients",
    "add_site", "update_site", "set_site_active", "get_site", "list_sites",
    "add_cleaner", "update_cleaner", "set_cleaner_active", "get_cleaner",
    "list_cleaners",
    "add_plan", "set_plan_active", "get_plan", "list_plans",
    "generate_jobs", "add_job", "assign_cleaner", "reschedule_job",
    "start_job", "complete_job", "cancel_job", "mark_no_access",
    "get_job", "list_jobs", "set_checklist_item",
    "add_supply", "update_supply", "get_supply", "list_supplies",
    "low_stock", "adjust_stock", "consume_supply",
    "add_inspection", "list_inspections",
    "add_issue", "resolve_issue", "list_issues",
    "create_charge", "bill_job", "void_charge", "record_payment",
    "get_charge", "list_charges",
    "seed_demo",
]

_TERMINAL_JOB_STATUSES = ("completed", "cancelled", "no_access")
_MAX_CHECKLIST_ITEMS = 50
_MAX_GENERATE_RANGE_DAYS = 366


# --------------------------------------------------------------------------
# Small shared helpers
# --------------------------------------------------------------------------

def _today() -> date:
    """Today's date in UTC (billing/demo defaults are UTC-based)."""
    return datetime.now(timezone.utc).date()


def _row_id(value, field: str) -> int:
    return require_int(value, field, minimum=1, maximum=MAX_ID)


def _bool_value(value, field: str) -> bool:
    """Accept a real bool, plus the 0/1 ints a CLI layer may pass."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be a boolean")


def _get_row(store, table: str, row_id, label: str) -> dict:
    row = store.one(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    if row is None:
        raise NotFoundError(f"{label} {row_id} not found")
    return dict(row)


def _setting_int(store, key: str, default: int) -> int:
    """Read an integer setting, tolerating string storage.

    Anything unparsable, absurdly long, or beyond a sane magnitude
    falls back to ``default``; callers additionally clamp to their
    own valid range.
    """
    raw = store.get_setting(key, None)
    if raw is None:
        return default
    text = str(raw).strip()
    if len(text.lstrip("-+")) > 10:
        return default
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def _check_update_fields(fields: dict, allowed: set, label: str) -> None:
    unknown = sorted(set(fields) - allowed)
    if unknown:
        raise ValidationError(
            f"unknown {label} field(s): {', '.join(unknown)}"
        )


def _validate_checklist(checklist) -> list:
    """Normalise a checklist argument to a list of clean labels."""
    if checklist is None:
        return []
    if isinstance(checklist, (str, bytes)) or not isinstance(
        checklist, (list, tuple)
    ):
        raise ValidationError("checklist must be a list of labels")
    if len(checklist) > _MAX_CHECKLIST_ITEMS:
        raise ValidationError(
            f"checklist may contain at most {_MAX_CHECKLIST_ITEMS} items"
        )
    return [
        require_text(label, "checklist item", max_len=200)
        for label in checklist
    ]


def _validate_slot(start_time, duration_minutes) -> tuple:
    """Validate a start time / duration pair; return (time, minutes)."""
    clean_time = parse_time(start_time)
    duration = require_int(
        duration_minutes, "duration_minutes", minimum=1, maximum=1440
    )
    if time_to_minutes(clean_time) + duration > 1440:
        raise ValidationError("job must end by 24:00 on its scheduled date")
    return clean_time, duration


# --------------------------------------------------------------------------
# Clients
# --------------------------------------------------------------------------

_CLIENT_FIELDS = {"name", "email", "phone", "address", "notes"}


def _clean_client_fields(fields: dict) -> dict:
    cleaned = {}
    for key, value in fields.items():
        if key == "name":
            cleaned[key] = require_text(value, "name", max_len=200)
        elif key == "email":
            cleaned[key] = validate_email(value)
        elif key == "phone":
            cleaned[key] = validate_phone(value)
        elif key == "address":
            cleaned[key] = optional_text(value, max_len=500)
        elif key == "notes":
            cleaned[key] = optional_text(value, max_len=1000)
    return cleaned


def add_client(store, name, email="", phone="", address="", notes=""):
    fields = _clean_client_fields(
        {"name": name, "email": email, "phone": phone,
         "address": address, "notes": notes}
    )
    fields["active"] = 1
    with store.transaction():
        client_id = store.insert("clients", fields)
        return _get_row(store, "clients", client_id, "client")


def update_client(store, client_id, **fields):
    client_id = _row_id(client_id, "client_id")
    _check_update_fields(fields, _CLIENT_FIELDS, "client")
    cleaned = _clean_client_fields(fields)
    with store.transaction():
        _get_row(store, "clients", client_id, "client")
        if cleaned:
            store.update("clients", client_id, cleaned)
        return _get_row(store, "clients", client_id, "client")


def set_client_active(store, client_id, active: bool):
    client_id = _row_id(client_id, "client_id")
    flag = 1 if _bool_value(active, "active") else 0
    with store.transaction():
        _get_row(store, "clients", client_id, "client")
        store.update("clients", client_id, {"active": flag})
        return _get_row(store, "clients", client_id, "client")


def get_client(store, client_id):
    return _get_row(store, "clients", _row_id(client_id, "client_id"),
                    "client")


def list_clients(store, active_only=False, search=""):
    clauses, params = [], []
    if active_only:
        clauses.append("active = 1")
    term = optional_text(search, max_len=200).strip()
    if term:
        # Escape LIKE wildcards so a search for "%" stays literal.
        escaped = (
            term.replace("\\", "\\\\").replace("%", "\\%")
            .replace("_", "\\_")
        )
        like = f"%{escaped}%"
        clauses.append(
            "(name LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\'"
            " OR phone LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like])
    sql = "SELECT * FROM clients"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY name COLLATE NOCASE, id"
    return [dict(row) for row in store.all(sql, tuple(params))]


# --------------------------------------------------------------------------
# Sites
# --------------------------------------------------------------------------

_SITE_FIELDS = {"name", "address", "area_sqm", "access_notes"}


def _clean_site_fields(fields: dict) -> dict:
    cleaned = {}
    for key, value in fields.items():
        if key == "name":
            cleaned[key] = require_text(value, "name", max_len=200)
        elif key == "address":
            cleaned[key] = optional_text(value, max_len=500)
        elif key == "area_sqm":
            cleaned[key] = require_int(value, "area_sqm", minimum=0)
        elif key == "access_notes":
            cleaned[key] = optional_text(value, max_len=1000)
    return cleaned


def add_site(store, client_id, name, address="", area_sqm=0,
             access_notes=""):
    client_id = _row_id(client_id, "client_id")
    fields = _clean_site_fields(
        {"name": name, "address": address, "area_sqm": area_sqm,
         "access_notes": access_notes}
    )
    fields["client_id"] = client_id
    fields["active"] = 1
    with store.transaction():
        _get_row(store, "clients", client_id, "client")
        site_id = store.insert("sites", fields)
        return _get_row(store, "sites", site_id, "site")


def update_site(store, site_id, **fields):
    site_id = _row_id(site_id, "site_id")
    _check_update_fields(fields, _SITE_FIELDS, "site")
    cleaned = _clean_site_fields(fields)
    with store.transaction():
        _get_row(store, "sites", site_id, "site")
        if cleaned:
            store.update("sites", site_id, cleaned)
        return _get_row(store, "sites", site_id, "site")


def set_site_active(store, site_id, active: bool):
    site_id = _row_id(site_id, "site_id")
    flag = 1 if _bool_value(active, "active") else 0
    with store.transaction():
        _get_row(store, "sites", site_id, "site")
        store.update("sites", site_id, {"active": flag})
        return _get_row(store, "sites", site_id, "site")


def get_site(store, site_id):
    return _get_row(store, "sites", _row_id(site_id, "site_id"), "site")


def list_sites(store, client_id=None, active_only=False):
    clauses, params = [], []
    if client_id is not None:
        clauses.append("client_id = ?")
        params.append(_row_id(client_id, "client_id"))
    if active_only:
        clauses.append("active = 1")
    sql = "SELECT * FROM sites"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY name COLLATE NOCASE, id"
    return [dict(row) for row in store.all(sql, tuple(params))]


# --------------------------------------------------------------------------
# Cleaners
# --------------------------------------------------------------------------

_CLEANER_FIELDS = {
    "name", "phone", "email", "hourly_rate", "max_daily_minutes",
}


def _clean_cleaner_fields(fields: dict) -> dict:
    cleaned = {}
    for key, value in fields.items():
        if key == "name":
            cleaned[key] = require_text(value, "name", max_len=200)
        elif key == "phone":
            cleaned[key] = validate_phone(value)
        elif key == "email":
            cleaned[key] = validate_email(value)
        elif key == "hourly_rate":
            cleaned["hourly_rate_cents"] = parse_money(value)
        elif key == "max_daily_minutes":
            cleaned[key] = require_int(
                value, "max_daily_minutes", minimum=1, maximum=1440
            )
    return cleaned


def add_cleaner(store, name, phone="", email="", hourly_rate="0",
                max_daily_minutes=600):
    fields = _clean_cleaner_fields(
        {"name": name, "phone": phone, "email": email,
         "hourly_rate": hourly_rate,
         "max_daily_minutes": max_daily_minutes}
    )
    fields["active"] = 1
    with store.transaction():
        cleaner_id = store.insert("cleaners", fields)
        return _get_row(store, "cleaners", cleaner_id, "cleaner")


def update_cleaner(store, cleaner_id, **fields):
    cleaner_id = _row_id(cleaner_id, "cleaner_id")
    _check_update_fields(fields, _CLEANER_FIELDS, "cleaner")
    cleaned = _clean_cleaner_fields(fields)
    with store.transaction():
        _get_row(store, "cleaners", cleaner_id, "cleaner")
        if cleaned:
            store.update("cleaners", cleaner_id, cleaned)
        return _get_row(store, "cleaners", cleaner_id, "cleaner")


def set_cleaner_active(store, cleaner_id, active: bool):
    cleaner_id = _row_id(cleaner_id, "cleaner_id")
    flag = 1 if _bool_value(active, "active") else 0
    with store.transaction():
        _get_row(store, "cleaners", cleaner_id, "cleaner")
        store.update("cleaners", cleaner_id, {"active": flag})
        return _get_row(store, "cleaners", cleaner_id, "cleaner")


def get_cleaner(store, cleaner_id):
    return _get_row(store, "cleaners", _row_id(cleaner_id, "cleaner_id"),
                    "cleaner")


def list_cleaners(store, active_only=False):
    sql = "SELECT * FROM cleaners"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY name COLLATE NOCASE, id"
    return [dict(row) for row in store.all(sql)]


# --------------------------------------------------------------------------
# Conflict rules (always evaluated inside the caller's write transaction)
# --------------------------------------------------------------------------

def _ensure_site_can_receive(store, site: dict) -> dict:
    """Site and its client must both be active to take new work."""
    if not site.get("active"):
        raise StateError(f"site {site['id']} is inactive")
    client = _get_row(store, "clients", site["client_id"], "client")
    if not client.get("active"):
        raise StateError(f"client {client['id']} is inactive")
    return client


def _ensure_cleaner_can_receive(cleaner: dict) -> None:
    if not cleaner.get("active"):
        raise StateError(f"cleaner {cleaner['id']} is inactive")


def _check_conflicts(store, *, site_id, cleaner_id, scheduled_date,
                     start_time, duration_minutes, exclude_job_id=None):
    """Overlap (half-open) and daily-cap checks for one candidate job.

    A cleaner may not hold two overlapping non-cancelled jobs on a date,
    a site may not host two overlapping non-cancelled jobs on a date, and
    a cleaner's assigned minutes that date (excluding cancelled jobs)
    may not exceed ``max_daily_minutes``.  Back-to-back jobs are allowed
    because overlap is half-open: one ending at 10:00 and the next
    starting at 10:00 do not conflict.
    """
    rows = store.all(
        "SELECT id, site_id, cleaner_id, start_time, duration_minutes"
        " FROM jobs WHERE scheduled_date = ? AND status != 'cancelled'",
        (scheduled_date,),
    )
    start = time_to_minutes(start_time)
    cleaner_minutes = 0
    for row in rows:
        if exclude_job_id is not None and row["id"] == exclude_job_id:
            continue
        other_start = time_to_minutes(row["start_time"])
        if overlaps(start, duration_minutes,
                    other_start, row["duration_minutes"]):
            if row["site_id"] == site_id:
                raise ConflictError(
                    f"site {site_id} already has a job overlapping"
                    f" {scheduled_date} {start_time}"
                )
            if cleaner_id is not None and row["cleaner_id"] == cleaner_id:
                raise ConflictError(
                    f"cleaner {cleaner_id} already has a job overlapping"
                    f" {scheduled_date} {start_time}"
                )
        if cleaner_id is not None and row["cleaner_id"] == cleaner_id:
            cleaner_minutes += row["duration_minutes"]
    if cleaner_id is not None:
        cleaner = _get_row(store, "cleaners", cleaner_id, "cleaner")
        cap = cleaner["max_daily_minutes"]
        if cleaner_minutes + duration_minutes > cap:
            raise ConflictError(
                f"cleaner {cleaner_id} would exceed the daily cap of"
                f" {cap} minutes on {scheduled_date}"
                f" ({cleaner_minutes} already assigned)"
            )


def _insert_job(store, *, plan_id, site_id, cleaner_id, scheduled_date,
                start_time, duration_minutes, price_cents, notes,
                checklist_labels) -> int:
    """Insert one scheduled job plus its checklist rows."""
    try:
        job_id = store.insert("jobs", {
            "plan_id": plan_id,
            "site_id": site_id,
            "cleaner_id": cleaner_id,
            "scheduled_date": scheduled_date,
            "start_time": start_time,
            "duration_minutes": duration_minutes,
            "status": "scheduled",
            "price_cents": price_cents,
            "notes": notes,
            "completed_at": None,
        })
    except sqlite3.IntegrityError as exc:
        # Expected business failure (e.g. duplicate plan occurrence):
        # never leak the raw sqlite exception to callers.
        raise ConflictError(f"job conflicts with an existing job: {exc}")
    for index, label in enumerate(checklist_labels):
        store.insert("job_checklist", {
            "job_id": job_id,
            "label": label,
            "done": 0,
            "done_at": None,
            "sort_order": index,
        })
    return job_id


def _job_with_checklist(store, job_id) -> dict:
    job = _get_row(store, "jobs", job_id, "job")
    job["checklist"] = [dict(row) for row in store.all(
        "SELECT * FROM job_checklist WHERE job_id = ?"
        " ORDER BY sort_order, id",
        (job_id,),
    )]
    return job


# --------------------------------------------------------------------------
# Plans
# --------------------------------------------------------------------------

def _plan_row(row: dict) -> dict:
    """Decode a plan row's JSON checklist into a list of labels."""
    plan = dict(row)
    raw = plan.get("checklist")
    if isinstance(raw, list):
        plan["checklist"] = list(raw)
    elif raw:
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            decoded = []
        plan["checklist"] = decoded if isinstance(decoded, list) else []
    else:
        plan["checklist"] = []
    return plan


def add_plan(store, site_id, name, frequency_days, start_date, start_time,
             duration_minutes, price, checklist=None, end_date=None):
    site_id = _row_id(site_id, "site_id")
    clean_name = require_text(name, "name", max_len=200)
    frequency = require_int(
        frequency_days, "frequency_days", minimum=1, maximum=366
    )
    clean_start = parse_date(start_date)
    clean_end = parse_date(end_date) if end_date is not None else None
    if clean_end is not None and clean_end < clean_start:
        raise ValidationError("end_date must not be before start_date")
    clean_time, duration = _validate_slot(start_time, duration_minutes)
    price_cents = parse_money(price)
    labels = _validate_checklist(checklist)
    with store.transaction():
        site = _get_row(store, "sites", site_id, "site")
        _ensure_site_can_receive(store, site)
        plan_id = store.insert("plans", {
            "site_id": site_id,
            "name": clean_name,
            "frequency_days": frequency,
            "start_date": clean_start,
            "end_date": clean_end,
            "start_time": clean_time,
            "duration_minutes": duration,
            "price_cents": price_cents,
            "checklist": json.dumps(labels),
            "active": 1,
        })
        return _plan_row(_get_row(store, "plans", plan_id, "plan"))


def set_plan_active(store, plan_id, active: bool):
    plan_id = _row_id(plan_id, "plan_id")
    flag = 1 if _bool_value(active, "active") else 0
    with store.transaction():
        _get_row(store, "plans", plan_id, "plan")
        store.update("plans", plan_id, {"active": flag})
        return _plan_row(_get_row(store, "plans", plan_id, "plan"))


def get_plan(store, plan_id):
    return _plan_row(
        _get_row(store, "plans", _row_id(plan_id, "plan_id"), "plan")
    )


def list_plans(store, site_id=None, active_only=False):
    clauses, params = [], []
    if site_id is not None:
        clauses.append("site_id = ?")
        params.append(_row_id(site_id, "site_id"))
    if active_only:
        clauses.append("active = 1")
    sql = "SELECT * FROM plans"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY name COLLATE NOCASE, id"
    return [_plan_row(row) for row in store.all(sql, tuple(params))]


def generate_jobs(store, plan_id, from_date, to_date) -> dict:
    """Materialise plan occurrences inside [from_date, to_date].

    Occurrences are ``start_date + k * frequency_days`` clipped to the
    plan's own [start_date, end_date] window.  Generation is idempotent:
    an occurrence that already exists (in any status, including
    cancelled - the partial unique index covers it) is counted as
    ``skipped_existing`` and never duplicated.  An occurrence that would
    clash with an unrelated job at the site is skipped and counted under
    the extra ``skipped_conflict`` key rather than aborting the batch.
    """
    plan_id = _row_id(plan_id, "plan_id")
    range_from = parse_date(from_date)
    range_to = parse_date(to_date)
    if range_to < range_from:
        raise ValidationError("to_date must not be before from_date")
    span_days = (
        date.fromisoformat(range_to) - date.fromisoformat(range_from)
    ).days
    if span_days > _MAX_GENERATE_RANGE_DAYS:
        raise ValidationError(
            f"generation range may not exceed"
            f" {_MAX_GENERATE_RANGE_DAYS} days"
        )
    with store.transaction():
        plan = _plan_row(_get_row(store, "plans", plan_id, "plan"))
        if not plan.get("active"):
            raise StateError(f"plan {plan_id} is inactive")
        site = _get_row(store, "sites", plan["site_id"], "site")
        _ensure_site_can_receive(store, site)

        plan_start = date.fromisoformat(plan["start_date"])
        window_start = max(date.fromisoformat(range_from), plan_start)
        window_end = date.fromisoformat(range_to)
        if plan.get("end_date"):
            window_end = min(
                window_end, date.fromisoformat(plan["end_date"])
            )

        created_ids = []
        skipped_existing = 0
        skipped_conflict = 0
        if window_start <= window_end:
            # First occurrence on/after window_start, keeping the plan's
            # own phase (multiples of frequency_days from start_date).
            offset = (window_start - plan_start).days
            frequency = plan["frequency_days"]
            k = -(-offset // frequency)  # ceil for non-negative offset
            occurrence = plan_start + timedelta(days=k * frequency)
            while occurrence <= window_end:
                occ_date = occurrence.isoformat()
                existing = store.one(
                    "SELECT id FROM jobs WHERE plan_id = ?"
                    " AND scheduled_date = ? AND start_time = ?",
                    (plan_id, occ_date, plan["start_time"]),
                )
                if existing is not None:
                    skipped_existing += 1
                else:
                    try:
                        _check_conflicts(
                            store,
                            site_id=plan["site_id"],
                            cleaner_id=None,
                            scheduled_date=occ_date,
                            start_time=plan["start_time"],
                            duration_minutes=plan["duration_minutes"],
                        )
                    except ConflictError:
                        skipped_conflict += 1
                    else:
                        job_id = _insert_job(
                            store,
                            plan_id=plan_id,
                            site_id=plan["site_id"],
                            cleaner_id=None,
                            scheduled_date=occ_date,
                            start_time=plan["start_time"],
                            duration_minutes=plan["duration_minutes"],
                            price_cents=plan["price_cents"],
                            notes="",
                            checklist_labels=plan["checklist"],
                        )
                        created_ids.append(job_id)
                if (window_end - occurrence).days < frequency:
                    break
                occurrence += timedelta(days=frequency)
        return {
            "created": len(created_ids),
            "skipped_existing": skipped_existing,
            "skipped_conflict": skipped_conflict,
            "job_ids": created_ids,
        }


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------

def add_job(store, site_id, scheduled_date, start_time, duration_minutes,
            price, cleaner_id=None, notes="", checklist=None):
    site_id = _row_id(site_id, "site_id")
    clean_date = parse_date(scheduled_date)
    clean_time, duration = _validate_slot(start_time, duration_minutes)
    price_cents = parse_money(price)
    clean_notes = optional_text(notes, max_len=1000)
    labels = _validate_checklist(checklist)
    clean_cleaner = (
        _row_id(cleaner_id, "cleaner_id") if cleaner_id is not None else None
    )
    with store.transaction():
        site = _get_row(store, "sites", site_id, "site")
        _ensure_site_can_receive(store, site)
        if clean_cleaner is not None:
            cleaner = _get_row(store, "cleaners", clean_cleaner, "cleaner")
            _ensure_cleaner_can_receive(cleaner)
        _check_conflicts(
            store, site_id=site_id, cleaner_id=clean_cleaner,
            scheduled_date=clean_date, start_time=clean_time,
            duration_minutes=duration,
        )
        job_id = _insert_job(
            store, plan_id=None, site_id=site_id,
            cleaner_id=clean_cleaner, scheduled_date=clean_date,
            start_time=clean_time, duration_minutes=duration,
            price_cents=price_cents, notes=clean_notes,
            checklist_labels=labels,
        )
        return _job_with_checklist(store, job_id)


def assign_cleaner(store, job_id, cleaner_id):
    """Assign a cleaner, or unassign when ``cleaner_id`` is None."""
    job_id = _row_id(job_id, "job_id")
    clean_cleaner = (
        _row_id(cleaner_id, "cleaner_id") if cleaner_id is not None else None
    )
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"cannot assign a cleaner to a {job['status']} job"
            )
        if clean_cleaner is not None:
            cleaner = _get_row(store, "cleaners", clean_cleaner, "cleaner")
            _ensure_cleaner_can_receive(cleaner)
            _check_conflicts(
                store, site_id=job["site_id"], cleaner_id=clean_cleaner,
                scheduled_date=job["scheduled_date"],
                start_time=job["start_time"],
                duration_minutes=job["duration_minutes"],
                exclude_job_id=job_id,
            )
        store.update("jobs", job_id, {"cleaner_id": clean_cleaner})
        return _job_with_checklist(store, job_id)


def reschedule_job(store, job_id, scheduled_date, start_time,
                   duration_minutes=None):
    job_id = _row_id(job_id, "job_id")
    clean_date = parse_date(scheduled_date)
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] != "scheduled":
            raise StateError(
                f"only a scheduled job can be rescheduled"
                f" (this job is {job['status']})"
            )
        duration = (
            job["duration_minutes"] if duration_minutes is None
            else duration_minutes
        )
        clean_time, duration = _validate_slot(start_time, duration)
        _check_conflicts(
            store, site_id=job["site_id"], cleaner_id=job["cleaner_id"],
            scheduled_date=clean_date, start_time=clean_time,
            duration_minutes=duration, exclude_job_id=job_id,
        )
        # The partial unique index covers cancelled occurrences too,
        # but _check_conflicts ignores cancelled jobs: rescheduling
        # onto a cancelled occurrence of the same plan must surface
        # as ConflictError, never a raw IntegrityError.
        if job.get("plan_id") is not None:
            clash = store.one(
                "SELECT id FROM jobs WHERE plan_id = ?"
                " AND scheduled_date = ? AND start_time = ? AND id != ?",
                (job["plan_id"], clean_date, clean_time, job_id),
            )
            if clash is not None:
                raise ConflictError(
                    f"plan {job['plan_id']} already has an occurrence"
                    f" on {clean_date} at {clean_time}"
                    f" (job {clash['id']})"
                )
        try:
            store.update("jobs", job_id, {
                "scheduled_date": clean_date,
                "start_time": clean_time,
                "duration_minutes": duration,
            })
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                f"job conflicts with an existing job: {exc}"
            ) from exc
        return _job_with_checklist(store, job_id)


def _transition_job(store, job_id, allowed_from, new_status,
                    extra_fields=None):
    job_id = _row_id(job_id, "job_id")
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] in _TERMINAL_JOB_STATUSES:
            raise StateError(
                f"job {job_id} is {job['status']} and cannot change state"
            )
        if job["status"] not in allowed_from:
            raise StateError(
                f"cannot move a {job['status']} job to {new_status}"
            )
        fields = {"status": new_status}
        if extra_fields:
            fields.update(extra_fields)
        store.update("jobs", job_id, fields)
        return _job_with_checklist(store, job_id)


def start_job(store, job_id):
    return _transition_job(store, job_id, ("scheduled",), "in_progress")


def complete_job(store, job_id, force=False):
    """Complete a scheduled/in-progress job.

    Undone checklist items block completion with ``StateError`` unless
    ``force=True`` (the items are left as they are, as an honest record
    of what was not ticked off).
    """
    job_id = _row_id(job_id, "job_id")
    force_flag = _bool_value(force, "force")
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] in _TERMINAL_JOB_STATUSES:
            raise StateError(
                f"job {job_id} is {job['status']} and cannot change state"
            )
        if job["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"cannot complete a {job['status']} job"
            )
        if not force_flag:
            undone = store.one(
                "SELECT COUNT(*) AS n FROM job_checklist"
                " WHERE job_id = ? AND done = 0",
                (job_id,),
            )["n"]
            if undone:
                raise StateError(
                    f"job {job_id} has {undone} undone checklist"
                    f" item(s); finish them or complete with force=True"
                )
        store.update("jobs", job_id, {
            "status": "completed",
            "completed_at": now_iso(),
        })
        return _job_with_checklist(store, job_id)


def cancel_job(store, job_id):
    return _transition_job(
        store, job_id, ("scheduled", "in_progress"), "cancelled"
    )


def mark_no_access(store, job_id):
    return _transition_job(
        store, job_id, ("scheduled", "in_progress"), "no_access"
    )


def get_job(store, job_id):
    return _job_with_checklist(store, _row_id(job_id, "job_id"))


def list_jobs(store, date_from=None, date_to=None, cleaner_id=None,
              site_id=None, status=None):
    clauses, params = [], []
    if date_from is not None:
        clauses.append("scheduled_date >= ?")
        params.append(parse_date(date_from))
    if date_to is not None:
        clauses.append("scheduled_date <= ?")
        params.append(parse_date(date_to))
    if cleaner_id is not None:
        clauses.append("cleaner_id = ?")
        params.append(_row_id(cleaner_id, "cleaner_id"))
    if site_id is not None:
        clauses.append("site_id = ?")
        params.append(_row_id(site_id, "site_id"))
    if status is not None:
        if status not in JOB_STATUSES:
            raise ValidationError(
                f"status must be one of: {', '.join(JOB_STATUSES)}"
            )
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM jobs"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY scheduled_date, start_time, id"
    return [dict(row) for row in store.all(sql, tuple(params))]


def set_checklist_item(store, item_id, done: bool):
    item_id = _row_id(item_id, "item_id")
    done_flag = _bool_value(done, "done")
    with store.transaction():
        item = _get_row(store, "job_checklist", item_id, "checklist item")
        job = _get_row(store, "jobs", item["job_id"], "job")
        if job["status"] in _TERMINAL_JOB_STATUSES:
            raise StateError(
                f"checklist of a {job['status']} job cannot be changed"
            )
        store.update("job_checklist", item_id, {
            "done": 1 if done_flag else 0,
            "done_at": now_iso() if done_flag else None,
        })
        return _get_row(store, "job_checklist", item_id, "checklist item")


# --------------------------------------------------------------------------
# Supplies
# --------------------------------------------------------------------------

_SUPPLY_FIELDS = {"name", "unit", "reorder_level", "unit_cost"}


def _clean_supply_fields(fields: dict) -> dict:
    cleaned = {}
    for key, value in fields.items():
        if key == "name":
            cleaned[key] = require_text(value, "name", max_len=200)
        elif key == "unit":
            cleaned[key] = require_text(value, "unit", max_len=50)
        elif key == "reorder_level":
            cleaned[key] = require_int(
                value, "reorder_level", minimum=0
            )
        elif key == "unit_cost":
            cleaned["unit_cost_cents"] = parse_money(value)
    return cleaned


def add_supply(store, name, unit="pcs", stock_qty=0, reorder_level=0,
               unit_cost="0"):
    fields = _clean_supply_fields(
        {"name": name, "unit": unit, "reorder_level": reorder_level,
         "unit_cost": unit_cost}
    )
    fields["stock_qty"] = require_int(stock_qty, "stock_qty", minimum=0)
    fields["active"] = 1
    with store.transaction():
        try:
            supply_id = store.insert("supplies", fields)
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"a supply named {fields['name']!r} already exists"
            )
        return _get_row(store, "supplies", supply_id, "supply")


def update_supply(store, supply_id, **fields):
    """Update supply metadata.  Stock itself only moves through
    ``adjust_stock``/``consume_supply`` so every change leaves a
    movement row; ``stock_qty`` is therefore not an update field."""
    supply_id = _row_id(supply_id, "supply_id")
    _check_update_fields(fields, _SUPPLY_FIELDS, "supply")
    cleaned = _clean_supply_fields(fields)
    with store.transaction():
        _get_row(store, "supplies", supply_id, "supply")
        if cleaned:
            try:
                store.update("supplies", supply_id, cleaned)
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "a supply with that name already exists"
                )
        return _get_row(store, "supplies", supply_id, "supply")


def get_supply(store, supply_id):
    return _get_row(store, "supplies", _row_id(supply_id, "supply_id"),
                    "supply")


def list_supplies(store, active_only=False):
    sql = "SELECT * FROM supplies"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY name COLLATE NOCASE, id"
    return [dict(row) for row in store.all(sql)]


def low_stock(store):
    """Active supplies at or below their reorder level."""
    return [dict(row) for row in store.all(
        "SELECT * FROM supplies"
        " WHERE active = 1 AND stock_qty <= reorder_level"
        " ORDER BY (stock_qty - reorder_level), name COLLATE NOCASE, id"
    )]


def _apply_stock_delta(store, supply, delta, reason, job_id):
    """Move stock by ``delta`` (never below zero) + movement row.

    Caller must already hold the write transaction; the stock read,
    the negative check, the update and the movement insert are one
    atomic unit.
    """
    new_qty = supply["stock_qty"] + delta
    if new_qty > MAX_ABS_INT:
        raise ValidationError("stock quantity is out of range")
    if new_qty < 0:
        raise ConflictError(
            f"insufficient stock of {supply['name']!r}:"
            f" {supply['stock_qty']} on hand, {-delta} requested"
        )
    store.update("supplies", supply["id"], {"stock_qty": new_qty})
    store.insert("supply_movements", {
        "supply_id": supply["id"],
        "job_id": job_id,
        "delta": delta,
        "reason": reason,
    })
    return _get_row(store, "supplies", supply["id"], "supply")


def adjust_stock(store, supply_id, delta, reason, job_id=None):
    supply_id = _row_id(supply_id, "supply_id")
    clean_delta = require_int(delta, "delta")
    if clean_delta == 0:
        raise ValidationError("delta must not be zero")
    clean_reason = require_text(reason, "reason", max_len=500)
    clean_job = _row_id(job_id, "job_id") if job_id is not None else None
    with store.transaction():
        supply = _get_row(store, "supplies", supply_id, "supply")
        if clean_job is not None:
            _get_row(store, "jobs", clean_job, "job")
        return _apply_stock_delta(
            store, supply, clean_delta, clean_reason, clean_job
        )


def consume_supply(store, job_id, supply_id, qty):
    job_id = _row_id(job_id, "job_id")
    supply_id = _row_id(supply_id, "supply_id")
    clean_qty = require_int(qty, "qty", minimum=1)
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] == "cancelled":
            raise StateError("cannot consume supplies for a cancelled job")
        supply = _get_row(store, "supplies", supply_id, "supply")
        if not supply.get("active"):
            raise StateError(f"supply {supply_id} is inactive")
        return _apply_stock_delta(
            store, supply, -clean_qty,
            f"Consumed for job {job_id}", job_id,
        )


# --------------------------------------------------------------------------
# Inspections and issues
# --------------------------------------------------------------------------

def add_inspection(store, job_id, inspector, score, notes=""):
    job_id = _row_id(job_id, "job_id")
    clean_inspector = require_text(inspector, "inspector", max_len=200)
    clean_score = require_int(score, "score", minimum=0, maximum=100)
    clean_notes = optional_text(notes, max_len=1000)
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        if job["status"] != "completed":
            raise StateError(
                f"only a completed job can be inspected"
                f" (this job is {job['status']})"
            )
        inspection_id = store.insert("inspections", {
            "job_id": job_id,
            "inspector": clean_inspector,
            "score": clean_score,
            "notes": clean_notes,
        })
        return _get_row(store, "inspections", inspection_id, "inspection")


def list_inspections(store, job_id=None):
    sql = "SELECT * FROM inspections"
    params = ()
    if job_id is not None:
        sql += " WHERE job_id = ?"
        params = (_row_id(job_id, "job_id"),)
    sql += " ORDER BY id"
    return [dict(row) for row in store.all(sql, params)]


def add_issue(store, site_id, description, severity="medium", job_id=None):
    site_id = _row_id(site_id, "site_id")
    clean_description = require_text(
        description, "description", max_len=1000
    )
    if severity not in ISSUE_SEVERITIES:
        raise ValidationError(
            f"severity must be one of: {', '.join(ISSUE_SEVERITIES)}"
        )
    clean_job = _row_id(job_id, "job_id") if job_id is not None else None
    with store.transaction():
        _get_row(store, "sites", site_id, "site")
        if clean_job is not None:
            job = _get_row(store, "jobs", clean_job, "job")
            if job["site_id"] != site_id:
                raise ValidationError(
                    f"job {clean_job} does not belong to site {site_id}"
                )
        issue_id = store.insert("issues", {
            "site_id": site_id,
            "job_id": clean_job,
            "severity": severity,
            "description": clean_description,
            "status": "open",
            "resolved_at": None,
        })
        return _get_row(store, "issues", issue_id, "issue")


def resolve_issue(store, issue_id):
    issue_id = _row_id(issue_id, "issue_id")
    with store.transaction():
        issue = _get_row(store, "issues", issue_id, "issue")
        if issue["status"] == "resolved":
            raise StateError(f"issue {issue_id} is already resolved")
        store.update("issues", issue_id, {
            "status": "resolved",
            "resolved_at": now_iso(),
        })
        return _get_row(store, "issues", issue_id, "issue")


def list_issues(store, status=None, site_id=None):
    clauses, params = [], []
    if status is not None:
        if status not in ("open", "resolved"):
            raise ValidationError("status must be 'open' or 'resolved'")
        clauses.append("status = ?")
        params.append(status)
    if site_id is not None:
        clauses.append("site_id = ?")
        params.append(_row_id(site_id, "site_id"))
    sql = "SELECT * FROM issues"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id"
    return [dict(row) for row in store.all(sql, tuple(params))]


# --------------------------------------------------------------------------
# Billing
# --------------------------------------------------------------------------

def _resolve_billing_dates(store, issued_date, due_date):
    issued = (
        parse_date(issued_date) if issued_date is not None
        else _today().isoformat()
    )
    if due_date is not None:
        due = parse_date(due_date)
    else:
        # Clamp the stored setting to a sane range; anything outside
        # 0..3650 days (corrupt or hand-edited) falls back to 30.
        terms = _setting_int(store, "payment_terms_days", 30)
        if not 0 <= terms <= 3650:
            terms = 30
        try:
            due = (
                date.fromisoformat(issued) + timedelta(days=terms)
            ).isoformat()
        except OverflowError:
            raise ValidationError(
                "due date is out of the supported date range"
            ) from None
    if due < issued:
        raise ValidationError("due_date must not be before issued_date")
    return issued, due


def _charge_with_payments(store, charge_id) -> dict:
    charge = _get_row(store, "charges", charge_id, "charge")
    payments = [dict(row) for row in store.all(
        "SELECT * FROM payments WHERE charge_id = ?"
        " ORDER BY paid_date, id",
        (charge_id,),
    )]
    paid = sum(p["amount_cents"] for p in payments)
    charge["paid_cents"] = paid
    charge["outstanding_cents"] = (
        0 if charge["status"] == "void"
        else charge["total_cents"] - paid
    )
    charge["payments"] = payments
    return charge


def _create_charge_cents(store, *, client_id, description, net_cents,
                         discount_cents, tax_rate_bp, issued_date,
                         due_date, job_id):
    """Insert a charge from already-validated cent amounts.

    Kept separate from ``create_charge`` so internal callers (billing a
    job, whose price is already in cents) never round-trip through
    ``parse_money``, where an int would mean whole currency units.
    """
    if discount_cents > net_cents:
        raise ValidationError("discount must not exceed the net amount")
    with store.transaction():
        _get_row(store, "clients", client_id, "client")
        if job_id is not None:
            job = _get_row(store, "jobs", job_id, "job")
            if job["status"] != "completed":
                raise StateError(
                    f"only a completed job can be billed"
                    f" (this job is {job['status']})"
                )
            site = _get_row(store, "sites", job["site_id"], "site")
            if site["client_id"] != client_id:
                raise ValidationError(
                    f"job {job_id} belongs to client"
                    f" {site['client_id']}, not client {client_id}"
                )
            existing = store.one(
                "SELECT id FROM charges"
                " WHERE job_id = ? AND status != 'void'",
                (job_id,),
            )
            if existing is not None:
                raise ConflictError(
                    f"job {job_id} already has charge {existing['id']}"
                )
        taxable = net_cents - discount_cents
        total = taxable + vat_cents(taxable, tax_rate_bp)
        try:
            charge_id = store.insert("charges", {
                "client_id": client_id,
                "job_id": job_id,
                "description": description,
                "net_cents": net_cents,
                "discount_cents": discount_cents,
                "tax_rate_bp": tax_rate_bp,
                "total_cents": total,
                # A zero-total charge has nothing to collect.
                "status": "paid" if total == 0 else "open",
                "issued_date": issued_date,
                "due_date": due_date,
            })
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"job {job_id} already has a non-void charge"
            )
        return _charge_with_payments(store, charge_id)


def create_charge(store, client_id, description, net, discount="0",
                  tax_rate_bp=None, issued_date=None, due_date=None,
                  job_id=None):
    client_id = _row_id(client_id, "client_id")
    clean_description = require_text(
        description, "description", max_len=500
    )
    net_cents = parse_money(net)
    discount_cents = parse_money(discount)
    if tax_rate_bp is None:
        clean_tax = _setting_int(
            store, "tax_rate_bp", DEFAULT_TAX_RATE_BP
        )
        if clean_tax < 0 or clean_tax > 10000:
            clean_tax = DEFAULT_TAX_RATE_BP
    else:
        clean_tax = require_int(
            tax_rate_bp, "tax_rate_bp", minimum=0, maximum=10000
        )
    issued, due = _resolve_billing_dates(store, issued_date, due_date)
    clean_job = _row_id(job_id, "job_id") if job_id is not None else None
    return _create_charge_cents(
        store, client_id=client_id, description=clean_description,
        net_cents=net_cents, discount_cents=discount_cents,
        tax_rate_bp=clean_tax, issued_date=issued, due_date=due,
        job_id=clean_job,
    )


def bill_job(store, job_id, issued_date=None):
    """Create a charge for a completed job at the job's price."""
    job_id = _row_id(job_id, "job_id")
    with store.transaction():
        job = _get_row(store, "jobs", job_id, "job")
        site = _get_row(store, "sites", job["site_id"], "site")
        issued, due = _resolve_billing_dates(store, issued_date, None)
        tax = _setting_int(store, "tax_rate_bp", DEFAULT_TAX_RATE_BP)
        if tax < 0 or tax > 10000:
            tax = DEFAULT_TAX_RATE_BP
        return _create_charge_cents(
            store,
            client_id=site["client_id"],
            description=(
                f"Cleaning job #{job_id} on {job['scheduled_date']}"
            ),
            net_cents=job["price_cents"],
            discount_cents=0,
            tax_rate_bp=tax,
            issued_date=issued,
            due_date=due,
            job_id=job_id,
        )


def void_charge(store, charge_id):
    charge_id = _row_id(charge_id, "charge_id")
    with store.transaction():
        charge = _get_row(store, "charges", charge_id, "charge")
        if charge["status"] == "void":
            raise StateError(f"charge {charge_id} is already void")
        payments = store.one(
            "SELECT COUNT(*) AS n FROM payments WHERE charge_id = ?",
            (charge_id,),
        )["n"]
        if payments:
            raise StateError(
                f"charge {charge_id} has {payments} payment(s)"
                f" and cannot be voided"
            )
        store.update("charges", charge_id, {"status": "void"})
        return _charge_with_payments(store, charge_id)


def record_payment(store, charge_id, amount, method="transfer",
                   paid_date=None, reference=""):
    charge_id = _row_id(charge_id, "charge_id")
    amount_cents = parse_money(amount)
    if amount_cents <= 0:
        raise ValidationError("payment amount must be greater than zero")
    if method not in PAYMENT_METHODS:
        raise ValidationError(
            f"method must be one of: {', '.join(PAYMENT_METHODS)}"
        )
    clean_paid = (
        parse_date(paid_date) if paid_date is not None
        else _today().isoformat()
    )
    clean_reference = optional_text(reference, max_len=200)
    with store.transaction():
        charge = _get_row(store, "charges", charge_id, "charge")
        if charge["status"] == "void":
            raise StateError(
                f"charge {charge_id} is void and cannot take payments"
            )
        paid_so_far = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total"
            " FROM payments WHERE charge_id = ?",
            (charge_id,),
        )["total"]
        outstanding = charge["total_cents"] - paid_so_far
        if amount_cents > outstanding:
            raise ConflictError(
                f"payment of {amount_cents} cents exceeds the"
                f" outstanding balance of {outstanding} cents"
                f" on charge {charge_id}"
            )
        store.insert("payments", {
            "charge_id": charge_id,
            "amount_cents": amount_cents,
            "method": method,
            "paid_date": clean_paid,
            "reference": clean_reference,
        })
        new_paid = paid_so_far + amount_cents
        new_status = (
            "paid" if new_paid >= charge["total_cents"] else "partial"
        )
        store.update("charges", charge_id, {"status": new_status})
        return _charge_with_payments(store, charge_id)


def get_charge(store, charge_id):
    return _charge_with_payments(
        store, _row_id(charge_id, "charge_id")
    )


def list_charges(store, client_id=None, status=None):
    clauses, params = [], []
    if client_id is not None:
        clauses.append("client_id = ?")
        params.append(_row_id(client_id, "client_id"))
    if status is not None:
        if status not in ("open", "partial", "paid", "void"):
            raise ValidationError(
                "status must be one of: open, partial, paid, void"
            )
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM charges"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY issued_date, id"
    charges = []
    for row in store.all(sql, tuple(params)):
        charge = dict(row)
        paid = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total"
            " FROM payments WHERE charge_id = ?",
            (charge["id"],),
        )["total"]
        charge["paid_cents"] = paid
        charge["outstanding_cents"] = (
            0 if charge["status"] == "void"
            else charge["total_cents"] - paid
        )
        charges.append(charge)
    return charges


# --------------------------------------------------------------------------
# Demo seed (entirely fictional data, dates relative to today)
# --------------------------------------------------------------------------

def seed_demo(store) -> dict:
    """Populate an empty database with fictional demo data.

    Raises ``StateError`` when clients already exist, so running the
    demo seed twice can never duplicate the dataset.  The whole seed
    runs in one transaction: a failure leaves the database untouched.
    """
    today = _today()

    def day(offset: int) -> str:
        return (today + timedelta(days=offset)).isoformat()

    with store.transaction():
        existing = store.one("SELECT COUNT(*) AS n FROM clients")["n"]
        if existing:
            raise StateError("demo data already present")

        northwind = add_client(
            store, "Northwind Offices",
            email="office@northwind.example.com",
            phone="050-000-0101", address="12 Example Street",
            notes="Fictional demo client.",
        )
        blue_door = add_client(
            store, "Blue Door Clinics",
            email="admin@bluedoor.example.com",
            phone="050-000-0102", address="48 Sample Avenue",
            notes="Fictional demo client.",
        )
        harbor = add_client(
            store, "Harbor Retail Group",
            email="ops@harbor.example.com",
            phone="050-000-0103", address="3 Demo Promenade",
            notes="Fictional demo client.",
        )

        hq = add_site(
            store, northwind["id"], "Northwind HQ",
            address="12 Example Street, Floor 4", area_sqm=420,
            access_notes="Reception desk holds the key card.",
        )
        clinic = add_site(
            store, blue_door["id"], "Blue Door Central Clinic",
            address="48 Sample Avenue", area_sqm=260,
            access_notes="Use the staff entrance after 17:00.",
        )
        storefront = add_site(
            store, harbor["id"], "Harbor Flagship Store",
            address="3 Demo Promenade", area_sqm=180,
            access_notes="Alarm code is held by the shift manager.",
        )
        warehouse = add_site(
            store, harbor["id"], "Harbor Warehouse",
            address="9 Sample Industrial Zone", area_sqm=900,
            access_notes="Forklift lanes must stay clear.",
        )

        dana = add_cleaner(
            store, "Dana Levi (demo)", phone="050-000-0201",
            email="dana@cleaningdesk.example.com",
            hourly_rate="45.00", max_daily_minutes=600,
        )
        omar = add_cleaner(
            store, "Omar Haddad (demo)", phone="050-000-0202",
            email="omar@cleaningdesk.example.com",
            hourly_rate="42.00", max_daily_minutes=540,
        )
        maya = add_cleaner(
            store, "Maya Cohen (demo)", phone="050-000-0203",
            email="maya@cleaningdesk.example.com",
            hourly_rate="48.00", max_daily_minutes=600,
        )
        cleaners = [dana, omar, maya]

        plans = [
            add_plan(
                store, hq["id"], "Weekly HQ clean", 7, day(-21),
                "09:00", 120, "240.00",
                checklist=["Empty bins", "Vacuum offices",
                           "Clean glass doors", "Restock kitchen"],
            ),
            add_plan(
                store, clinic["id"], "Fortnightly clinic clean", 14,
                day(-14), "13:00", 90, "180.00",
                checklist=["Disinfect waiting room",
                           "Clean treatment rooms", "Restock supplies"],
            ),
            add_plan(
                store, storefront["id"], "Weekly store clean", 7,
                day(-7), "17:00", 60, "120.00",
                checklist=["Sweep entrance", "Clean display windows",
                           "Mop sales floor"],
            ),
        ]
        for plan in plans:
            generate_jobs(store, plan["id"], plan["start_date"], day(14))

        # One ad-hoc warehouse job next week.
        add_job(
            store, warehouse["id"], day(5), "08:00", 180, "360.00",
            cleaner_id=omar["id"],
            notes="Quarterly deep clean (demo).",
            checklist=["Clear forklift lanes", "Pressure-wash loading bay"],
        )

        # Assign cleaners round-robin and complete everything in the
        # past, ticking each checklist item off first.
        all_jobs = list_jobs(store)
        for index, job in enumerate(all_jobs):
            if job["cleaner_id"] is None:
                assign_cleaner(
                    store, job["id"], cleaners[index % 3]["id"]
                )
        completed = []
        for job in list_jobs(store):
            if job["scheduled_date"] < today.isoformat():
                for item in get_job(store, job["id"])["checklist"]:
                    set_checklist_item(store, item["id"], True)
                complete_job(store, job["id"])
                completed.append(job["id"])

        # Bill every completed job; pay the first in full, the second
        # in part, and leave the rest open.
        charges = [bill_job(store, job_id) for job_id in completed]
        payments = 0
        if charges:
            first = charges[0]
            record_payment(
                store, first["id"],
                f"{first['total_cents'] // 100}."
                f"{first['total_cents'] % 100:02d}",
                method="transfer", reference="DEMO-PAY-1",
            )
            payments += 1
        if len(charges) > 1:
            second = charges[1]
            half = max(1, second["total_cents"] // 2)
            record_payment(
                store, second["id"],
                f"{half // 100}.{half % 100:02d}",
                method="card", reference="DEMO-PAY-2",
            )
            payments += 1

        supplies = [
            add_supply(store, "All-purpose cleaner 5L", unit="bottle",
                       stock_qty=14, reorder_level=4, unit_cost="32.00"),
            add_supply(store, "Microfibre cloths (pack)", unit="pack",
                       stock_qty=2, reorder_level=6, unit_cost="18.50"),
            add_supply(store, "Disposable gloves (box)", unit="box",
                       stock_qty=20, reorder_level=5, unit_cost="24.00"),
            add_supply(store, "Floor detergent 5L", unit="bottle",
                       stock_qty=8, reorder_level=3, unit_cost="41.00"),
        ]
        if completed:
            consume_supply(store, completed[0], supplies[0]["id"], 1)

        inspections = 0
        if completed:
            add_inspection(
                store, completed[0], "Quality Lead (demo)", 92,
                notes="Demo inspection: glass and kitchen excellent.",
            )
            inspections += 1

        add_issue(
            store, clinic["id"],
            "Demo issue: waiting-room tap drips after cleaning.",
            severity="medium",
        )

        return {
            "clients": 3,
            "sites": 4,
            "cleaners": 3,
            "plans": len(plans),
            "jobs": len(list_jobs(store)),
            "charges": len(charges),
            "payments": payments,
            "supplies": len(supplies),
            "inspections": inspections,
            "issues": 1,
        }
