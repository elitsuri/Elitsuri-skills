#!/usr/bin/env python3
"""On-call rotation fairness and fatigue guard.

Offline, read-only audit of one exported on-call roster (JSON). It never
connects to a paging system, never pages anyone, and never writes a file.

Exit codes: 0 = PASS, 2 = PASS_WITH_WARNINGS, 3 = FAIL (breaking
findings), 1 = the gate itself failed (malformed input; fail closed).
"""
from __future__ import annotations

import argparse
import bisect
import copy
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_FILE_BYTES = 5_000_000
MAX_MEMBERS = 500
MAX_SHIFTS = 10_000
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SECRET_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey",
                    "credential", "private_key", "access_key")
TIERS = ("critical", "standard", "internal")
ROLES = ("primary", "secondary")
REASON_CODES = ("pto", "sick", "parental", "training", "other")

DEFAULT_POLICY = {
    "min_rest_hours": 11.0,
    "preferred_rest_hours": 16.0,
    "absolute_rest_floor_hours": 8.0,
    "max_shift_hours": 24.0,
    "warn_shift_hours": 16.0,
    "absolute_max_shift_hours": 36.0,
    "max_hours_7d": 60.0,
    "max_hours_28d": 200.0,
    "max_consecutive_days": 7,
    "warn_consecutive_days": 6,
    "max_nights_28d": 8,
    "max_primary_overlap_minutes": 60.0,
    "max_secondary_overlap_minutes": 60.0,
    "max_primary_overlap_minutes_per_24h": 180.0,
    "max_secondary_overlap_minutes_per_24h": 180.0,
    "require_secondary": True,
    "min_horizon_days": 14.0,
    "max_roster_age_hours": 168.0,
    "fairness_warn_ratio": 1.25,
    "fairness_fail_ratio": 1.5,
    "underuse_warn_ratio": 0.5,
    "gini_warn": 0.35,
    "secondary_weight": 0.5,
    "night_load_bonus": 0.5,
    "weekend_load_bonus": 0.25,
    "min_eligible_members": 3,
    "waiver_max_days": 30.0,
}
# Direction in which a policy value becomes weaker than the default.
WEAKER_WHEN_LOWER = {
    "min_rest_hours", "preferred_rest_hours", "absolute_rest_floor_hours",
    "min_horizon_days", "underuse_warn_ratio", "secondary_weight",
    "night_load_bonus", "weekend_load_bonus", "min_eligible_members",
}
WEAKER_WHEN_HIGHER = set(DEFAULT_POLICY) - WEAKER_WHEN_LOWER - {"require_secondary"}
WAIVABLE_RULES = {
    "insufficient-rest", "max-shift-hours", "rolling-hours-7d",
    "rolling-hours-28d", "consecutive-days", "nights-28d",
    "fairness-overload", "concentration", "roster-stale",
    "horizon-short", "small-roster", "primary-overlap",
    "secondary-overlap", "primary-overlap-total",
    "secondary-overlap-total",
}
# Aggregate findings describe the planned window as a whole; a waiver
# approved at as_of covers them without needing expiry past the window.
AGGREGATE_WAIVER_RULES = {"fairness-overload", "concentration",
                          "consecutive-days", "nights-28d",
                          "roster-stale", "horizon-short", "small-roster"}
GLOBAL_WAIVER_RULES = {"fairness-overload", "concentration", "roster-stale",
                       "horizon-short", "small-roster", "primary-overlap",
                       "secondary-overlap", "primary-overlap-total",
                       "secondary-overlap-total"}
# Weakening these is breaking, not a warning: they are the absolute floors.
HARD_POLICY_KEYS = {"absolute_rest_floor_hours", "absolute_max_shift_hours",
                    "waiver_max_days"}


class InputError(Exception):
    pass


def _reject_constant(value):
    raise InputError(f"non-finite JSON constant {value!r} is not allowed")


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def load_json(path: str):
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise InputError(f"file exceeds {MAX_FILE_BYTES} bytes")
    try:
        return json.loads(raw.decode("utf-8"),
                          object_pairs_hook=_no_duplicate_keys,
                          parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InputError(f"invalid JSON: {exc}") from exc


def scan_secret_keys(node, where="$"):
    if isinstance(node, dict):
        for key, value in node.items():
            lowered = str(key).lower()
            if any(part in lowered for part in SECRET_KEY_PARTS):
                raise InputError(
                    f"secret-like key at {where}.{key}; export ids and "
                    "times only, never credentials")
            scan_secret_keys(value, f"{where}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            scan_secret_keys(value, f"{where}[{i}]")


def check_keys(obj, required, optional, where):
    if not isinstance(obj, dict):
        raise InputError(f"{where} must be an object")
    keys = set(obj)
    missing = set(required) - keys
    unknown = keys - set(required) - set(optional)
    if missing:
        raise InputError(f"{where} missing keys: {sorted(missing)}")
    if unknown:
        raise InputError(f"{where} unknown keys: {sorted(unknown)}")


def as_id(value, where):
    if not isinstance(value, str) or not ID_RE.match(value):
        raise InputError(
            f"{where} must be an id matching {ID_RE.pattern} "
            "(no email addresses or real names needed)")
    return value


def as_number(value, where, lo=None, hi=None, lo_exclusive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{where} must be a number")
    try:
        value = float(value)
    except OverflowError as exc:
        raise InputError(f"{where} is too large") from exc
    if not math.isfinite(value):
        raise InputError(f"{where} must be finite")
    if lo is not None and (value <= lo if lo_exclusive else value < lo):
        raise InputError(f"{where} must be {'>' if lo_exclusive else '>='} {lo}")
    if hi is not None and value > hi:
        raise InputError(f"{where} must be <= {hi}")
    return value


def as_int(value, where, lo=None, hi=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise InputError(f"{where} must be an integer")
    if lo is not None and value < lo:
        raise InputError(f"{where} must be >= {lo}")
    if hi is not None and value > hi:
        raise InputError(f"{where} must be <= {hi}")
    return value


def as_bool(value, where):
    if not isinstance(value, bool):
        raise InputError(f"{where} must be a boolean")
    return value


def as_str(value, where, max_len=500):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{where} must be a non-empty string")
    if len(value) > max_len:
        raise InputError(f"{where} exceeds {max_len} characters")
    return value.strip()


def parse_dt(value, where):
    if not isinstance(value, str):
        raise InputError(f"{where} must be an ISO-8601 datetime string")
    text = value.strip()
    if not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?"
            r"(Z|z|[+-]((0\d|1[0-3]):[0-5]\d|14:00))", text):
        raise InputError(
            f"{where} must be YYYY-MM-DDTHH:MM[:SS] with a UTC offset: "
            f"{value!r}")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InputError(f"{where} is not a valid ISO-8601 datetime: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise InputError(f"{where} must carry a UTC offset (e.g. +02:00 or Z)")
    if not (2000 <= parsed.year <= 2100):
        raise InputError(f"{where} year {parsed.year} is outside 2000-2100")
    return parsed.astimezone(timezone.utc)


def parse_date(value, where):
    if not isinstance(value, str):
        raise InputError(f"{where} must be a YYYY-MM-DD date string")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise InputError(f"{where} must be YYYY-MM-DD: {value!r}")
    try:
        parsed = date.fromisoformat(value.strip())
    except ValueError as exc:
        raise InputError(f"{where} is not a valid YYYY-MM-DD date: {value!r}") from exc
    if not (2000 <= parsed.year <= 2100):
        raise InputError(f"{where} year {parsed.year} is outside 2000-2100")
    return parsed


def validate_policy(raw):
    policy = dict(DEFAULT_POLICY)
    if raw is None:
        return policy
    check_keys(raw, [], list(DEFAULT_POLICY), "policy")
    for key, value in raw.items():
        where = f"policy.{key}"
        if key == "require_secondary":
            policy[key] = as_bool(value, where)
        elif key in ("max_consecutive_days", "warn_consecutive_days",
                     "max_nights_28d", "min_eligible_members"):
            policy[key] = as_int(value, where, lo=1, hi=366)
        elif key in ("secondary_weight", "night_load_bonus",
                     "weekend_load_bonus", "gini_warn", "underuse_warn_ratio"):
            policy[key] = as_number(value, where, lo=0.0, hi=2.0)
        elif key in ("fairness_warn_ratio", "fairness_fail_ratio"):
            policy[key] = as_number(value, where, lo=1.0, hi=10.0)
        else:
            policy[key] = as_number(value, where, lo=0.0, hi=100_000.0,
                                    lo_exclusive=True)
    if not (policy["absolute_rest_floor_hours"] <= policy["min_rest_hours"]
            <= policy["preferred_rest_hours"]):
        raise InputError("policy rest hours must satisfy floor <= min <= preferred")
    if not (policy["warn_shift_hours"] <= policy["max_shift_hours"]
            <= policy["absolute_max_shift_hours"]):
        raise InputError("policy shift hours must satisfy warn <= max <= absolute max")
    if policy["warn_consecutive_days"] > policy["max_consecutive_days"]:
        raise InputError("policy warn_consecutive_days exceeds max_consecutive_days")
    if policy["fairness_warn_ratio"] >= policy["fairness_fail_ratio"]:
        raise InputError("policy fairness_warn_ratio must be below fairness_fail_ratio")
    if policy["underuse_warn_ratio"] >= 1.0:
        raise InputError("policy underuse_warn_ratio must be below 1")
    if policy["max_hours_7d"] > policy["max_hours_28d"]:
        raise InputError("policy max_hours_7d exceeds max_hours_28d")
    return policy


def validate(data):
    scan_secret_keys(data)
    check_keys(data,
               ["schema_version", "service", "generated_at", "as_of",
                "window_start", "window_end", "members", "shifts"],
               ["policy", "waivers", "approvers"], "$")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise InputError("schema_version must be 1")
    check_keys(data["service"], ["id", "tier"], [], "service")
    service = {"id": as_id(data["service"]["id"], "service.id"),
               "tier": data["service"]["tier"]}
    if service["tier"] not in TIERS:
        raise InputError(f"service.tier must be one of {TIERS}")
    generated_at = parse_dt(data["generated_at"], "generated_at")
    as_of = parse_dt(data["as_of"], "as_of")
    window_start = parse_dt(data["window_start"], "window_start")
    window_end = parse_dt(data["window_end"], "window_end")
    if window_end <= window_start:
        raise InputError("window_end must be after window_start")
    window_days = (window_end - window_start).total_seconds() / 86400
    if window_days < 1 or window_days > 92:
        raise InputError("audit window must be between 1 and 92 days")
    if not (window_start <= as_of < window_end):
        raise InputError("as_of must lie inside [window_start, window_end)")
    if generated_at > as_of:
        raise InputError("generated_at must not be after as_of")
    policy = validate_policy(data.get("policy"))

    raw_members = data["members"]
    if not isinstance(raw_members, list) or not raw_members:
        raise InputError("members must be a non-empty list")
    if len(raw_members) > MAX_MEMBERS:
        raise InputError(f"members exceeds {MAX_MEMBERS}")
    members = {}
    for i, raw in enumerate(raw_members):
        where = f"members[{i}]"
        check_keys(raw, ["id"],
                   ["fte", "timezone", "eligible_from", "eligible_until", "skills",
                    "unavailable", "personal_max_hours_7d",
                    "personal_max_nights_28d", "personal_min_rest_hours"],
                   where)
        member_id = as_id(raw["id"], f"{where}.id")
        if member_id in members:
            raise InputError(f"duplicate member id {member_id!r}")
        member = {
            "id": member_id,
            "fte": as_number(raw.get("fte", 1.0), f"{where}.fte",
                             lo=0.0, hi=1.0, lo_exclusive=True),
            "eligible_from": (parse_dt(raw["eligible_from"], f"{where}.eligible_from")
                              if "eligible_from" in raw else window_start),
            "eligible_until": (parse_dt(raw["eligible_until"], f"{where}.eligible_until")
                               if "eligible_until" in raw else window_end),
            "skills": {},
            "unavailable": [],
            "personal_max_hours_7d": None,
            "personal_max_nights_28d": None,
            "personal_min_rest_hours": None,
            "timezone": None,
        }
        if "timezone" in raw:
            tz_name = as_str(raw["timezone"], f"{where}.timezone", max_len=100)
            try:
                ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise InputError(
                    f"{where}.timezone {tz_name!r} is not a known IANA zone") from exc
            member["timezone"] = tz_name
        if member["eligible_until"] <= member["eligible_from"]:
            raise InputError(f"{where} eligible_until must be after eligible_from")
        skills = raw.get("skills", [])
        if not isinstance(skills, list) or len(skills) > 100:
            raise InputError(f"{where}.skills must be a list of at most 100")
        for j, skill in enumerate(skills):
            swhere = f"{where}.skills[{j}]"
            check_keys(skill, ["name"], ["expires_on"], swhere)
            name = as_id(skill["name"], f"{swhere}.name")
            if name in member["skills"]:
                raise InputError(f"{where} duplicate skill {name!r}")
            member["skills"][name] = (
                parse_date(skill["expires_on"], f"{swhere}.expires_on")
                if "expires_on" in skill else None)
        unavailable = raw.get("unavailable", [])
        if not isinstance(unavailable, list) or len(unavailable) > 1000:
            raise InputError(f"{where}.unavailable must be a list of at most 1000")
        for j, block in enumerate(unavailable):
            bwhere = f"{where}.unavailable[{j}]"
            check_keys(block, ["start", "end", "reason_code"], [], bwhere)
            start = parse_dt(block["start"], f"{bwhere}.start")
            end = parse_dt(block["end"], f"{bwhere}.end")
            if end <= start:
                raise InputError(f"{bwhere} end must be after start")
            if block["reason_code"] not in REASON_CODES:
                raise InputError(f"{bwhere}.reason_code must be one of {REASON_CODES}")
            member["unavailable"].append(
                {"start": start, "end": end, "reason_code": block["reason_code"]})
        if "personal_max_hours_7d" in raw:
            value = as_number(raw["personal_max_hours_7d"],
                              f"{where}.personal_max_hours_7d",
                              lo=0.0, hi=1000.0, lo_exclusive=True)
            if value > policy["max_hours_7d"]:
                raise InputError(
                    f"{where}.personal_max_hours_7d is looser than policy; "
                    "personal caps may only be stricter")
            member["personal_max_hours_7d"] = value
        if "personal_max_nights_28d" in raw:
            value = as_int(raw["personal_max_nights_28d"],
                           f"{where}.personal_max_nights_28d", lo=0, hi=366)
            if value > policy["max_nights_28d"]:
                raise InputError(
                    f"{where}.personal_max_nights_28d is looser than policy; "
                    "personal caps may only be stricter")
            member["personal_max_nights_28d"] = value
        if "personal_min_rest_hours" in raw:
            value = as_number(raw["personal_min_rest_hours"],
                              f"{where}.personal_min_rest_hours",
                              lo=0.0, hi=1000.0, lo_exclusive=True)
            if value < policy["min_rest_hours"]:
                raise InputError(
                    f"{where}.personal_min_rest_hours is looser than policy; "
                    "personal floors may only be stricter")
            member["personal_min_rest_hours"] = value
        members[member_id] = member

    raw_shifts = data["shifts"]
    if not isinstance(raw_shifts, list):
        raise InputError("shifts must be a list")
    if len(raw_shifts) > MAX_SHIFTS:
        raise InputError(f"shifts exceeds {MAX_SHIFTS}")
    shifts = []
    seen_ids = set()
    seen_exact = set()
    for i, raw in enumerate(raw_shifts):
        where = f"shifts[{i}]"
        check_keys(raw, ["id", "member_id", "role", "start", "end", "timezone"],
                   ["required_skill"], where)
        shift_id = as_id(raw["id"], f"{where}.id")
        if shift_id in seen_ids:
            raise InputError(f"duplicate shift id {shift_id!r}")
        seen_ids.add(shift_id)
        member_id = as_id(raw["member_id"], f"{where}.member_id")
        if member_id not in members:
            raise InputError(f"{where}.member_id {member_id!r} is not in members")
        if raw["role"] not in ROLES:
            raise InputError(f"{where}.role must be one of {ROLES}")
        start = parse_dt(raw["start"], f"{where}.start")
        end = parse_dt(raw["end"], f"{where}.end")
        if end <= start:
            raise InputError(f"{where} end must be after start")
        if start < window_start or end > window_end:
            raise InputError(
                f"{where} lies outside the audit window; split boundary "
                "shifts at the window edge before exporting")
        tz_name = as_str(raw["timezone"], f"{where}.timezone", max_len=100)
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise InputError(f"{where}.timezone {tz_name!r} is not a known IANA zone") from exc
        required_skill = raw.get("required_skill")
        if required_skill is not None:
            required_skill = as_id(required_skill, f"{where}.required_skill")
        exact = (member_id, raw["role"], start, end)
        duplicate_exact = exact in seen_exact
        seen_exact.add(exact)
        shifts.append({
            "id": shift_id, "member_id": member_id, "role": raw["role"],
            "start": start, "end": end, "timezone": tz_name, "tz": tz,
            "required_skill": required_skill,
            "duplicate_exact": duplicate_exact,
            "hours": (end - start).total_seconds() / 3600,
        })

    waivers = []
    raw_waivers = data.get("waivers", [])
    if not isinstance(raw_waivers, list) or len(raw_waivers) > 1000:
        raise InputError("waivers must be a list of at most 1000")
    seen_waivers = set()
    for i, raw in enumerate(raw_waivers):
        where = f"waivers[{i}]"
        check_keys(raw, ["id", "rule", "approver_id", "reason", "expires_at"],
                   ["member_id", "shift_ids", "max_findings"], where)
        waiver_id = as_id(raw["id"], f"{where}.id")
        if waiver_id in seen_waivers:
            raise InputError(f"duplicate waiver id {waiver_id!r}")
        seen_waivers.add(waiver_id)
        member_id = raw.get("member_id")
        if member_id is not None:
            member_id = as_id(member_id, f"{where}.member_id")
            if member_id not in members:
                raise InputError(f"{where}.member_id {member_id!r} is not in members")
        shift_ids = raw.get("shift_ids")
        if shift_ids is not None:
            if not isinstance(shift_ids, list) or not shift_ids or len(shift_ids) > 100:
                raise InputError(f"{where}.shift_ids must be a list of 1-100 ids")
            shift_ids = [as_id(s, f"{where}.shift_ids") for s in shift_ids]
            unknown = [s for s in shift_ids if s not in seen_ids]
            if unknown:
                raise InputError(f"{where}.shift_ids unknown shifts: {unknown}")
        waivers.append({
            "id": waiver_id,
            "shift_ids": shift_ids,
            "max_findings": as_int(raw.get("max_findings", 1),
                                   f"{where}.max_findings", lo=1, hi=10),
            "rule": as_id(raw["rule"], f"{where}.rule"),
            "member_id": member_id,
            "approver_id": as_id(raw["approver_id"], f"{where}.approver_id"),
            "reason": as_str(raw["reason"], f"{where}.reason"),
            "expires_at": parse_dt(raw["expires_at"], f"{where}.expires_at"),
        })

    approvers = set()
    raw_approvers = data.get("approvers", [])
    if not isinstance(raw_approvers, list) or len(raw_approvers) > 500:
        raise InputError("approvers must be a list of at most 500")
    for i, raw in enumerate(raw_approvers):
        check_keys(raw, ["id"], [], f"approvers[{i}]")
        approver_id = as_id(raw["id"], f"approvers[{i}].id")
        if approver_id in approvers:
            raise InputError(f"duplicate approver id {approver_id!r}")
        approvers.add(approver_id)

    return {
        "approvers": approvers,
        "service": service, "generated_at": generated_at, "as_of": as_of,
        "window_start": window_start, "window_end": window_end,
        "policy": policy, "members": members, "shifts": shifts,
        "waivers": waivers,
    }


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def r2(value):
    return round(float(value), 2)


def finding(severity, rule, message, member_id=None, shift_ids=None, details=None):
    item = {"severity": severity, "rule": rule, "message": message}
    if member_id is not None:
        item["member_id"] = member_id
    if shift_ids:
        item["shift_ids"] = list(shift_ids)
    if details:
        item["details"] = details
    return item


def coverage_segments(intervals, window_start, window_end):
    """Sweep line: return (gaps, overlaps, covered_seconds).

    intervals: list of (start, end, shift_id). Gaps/overlaps are merged
    (start, end, shift_ids) segments inside the window.
    """
    events = []
    for start, end, shift_id in intervals:
        events.append((start, 1, shift_id))
        events.append((end, -1, shift_id))
    events.sort(key=lambda e: (e[0], e[1]))
    gaps, overlaps = [], []
    active = set()
    cursor = window_start
    covered = 0.0

    def record(start, end, active_ids):
        nonlocal covered
        if end <= start:
            return
        seconds = (end - start).total_seconds()
        if not active_ids:
            gaps.append((start, end, ()))
        else:
            covered += seconds
            if len(active_ids) >= 2:
                overlaps.append((start, end, tuple(sorted(active_ids))))

    for when, delta, shift_id in events:
        record(cursor, when, active)
        if delta == 1:
            active.add(shift_id)
        else:
            active.discard(shift_id)
        cursor = when
    record(cursor, window_end, active)

    def merge(segments, union_ids=False):
        merged = []
        for start, end, ids in segments:
            if merged and merged[-1][1] == start and \
                    (union_ids or merged[-1][2] == ids):
                merged_ids = tuple(sorted(set(merged[-1][2]) | set(ids))) \
                    if union_ids else ids
                merged[-1] = (merged[-1][0], end, merged_ids)
            else:
                merged.append((start, end, ids))
        return merged

    # Contiguous overlap is one handoff window even when the overlapping
    # pair changes mid-way; chaining 60-minute overlaps must not defeat
    # the allowance.
    return merge(gaps), merge(overlaps, union_ids=True), covered


def local_classified_hours(shift):
    """Split a shift at local midnight / 06:00; return night, weekend hours
    and the set of local dates touched. Night is local [00:00, 06:00)."""
    tz = shift["tz"]
    start, end = shift["start"], shift["end"]
    points = {start, end}
    first_day = start.astimezone(tz).date() - timedelta(days=1)
    last_day = end.astimezone(tz).date() + timedelta(days=1)
    day = first_day
    while day <= last_day:
        for boundary in (time(0, 0), time(6, 0)):
            moment = datetime.combine(day, boundary, tzinfo=tz).astimezone(timezone.utc)
            if start < moment < end:
                points.add(moment)
        day += timedelta(days=1)
    ordered = sorted(points)
    night = weekend = 0.0
    dates = set()
    night_dates = set()
    for seg_start, seg_end in zip(ordered, ordered[1:]):
        if seg_end <= seg_start:
            continue
        local = seg_start.astimezone(tz)
        dates.add(local.date())
        hours = (seg_end - seg_start).total_seconds() / 3600
        if local.hour < 6:
            night += hours
            night_dates.add(local.date())
        if local.weekday() >= 5:
            weekend += hours
    # A shift ending exactly at local midnight does not touch the new date;
    # the segment loop already excludes it. A zero-length remainder is
    # impossible because end > start.
    return night, weekend, dates, night_dates


def rolling_max_hours(intervals, window):
    """Exact maximum covered hours in any [t, t+window) interval.

    Overlapping intervals count with multiplicity (a double-booked person
    is committed twice), so this integrates the coverage count. The
    optimum starts at an interval start or ends at an interval end; each
    candidate is evaluated in O(log n) from a prefix integral, giving
    O(n log n) overall instead of O(n^2)."""
    if not intervals:
        return 0.0, None
    events = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end, -1))
    events.sort()
    times, prefix = [], []  # prefix[i] = integral up to times[i]
    count, integral, prev = 0, 0.0, None
    i = 0
    while i < len(events):
        when = events[i][0]
        if prev is not None:
            integral += count * (when - prev).total_seconds()
        times.append(when)
        prefix.append(integral)
        while i < len(events) and events[i][0] == when:
            count += events[i][1]
            i += 1
        prev = when
    # Coverage count on [times[k], times[k+1]) for integral_at lookups.
    counts = []
    count = 0
    event_map = {}
    for when, delta in events:
        event_map[when] = event_map.get(when, 0) + delta
    for when in times:
        count += event_map[when]
        counts.append(count)

    def integral_at(moment):
        idx = bisect.bisect_right(times, moment) - 1
        if idx < 0:
            return 0.0
        return prefix[idx] + counts[idx] * (moment - times[idx]).total_seconds()

    candidates = set()
    for start, end in intervals:
        candidates.add(start)
        candidates.add(end - window)
    best, best_start = 0.0, None
    for cand in candidates:
        hours = (integral_at(cand + window) - integral_at(cand)) / 3600
        if hours > best:
            best, best_start = hours, cand
    return best, best_start


def longest_date_run(dates):
    """(length, last date) of the longest run of consecutive dates."""
    if not dates:
        return 0, None
    ordered = sorted(dates)
    best = run = 1
    best_last = ordered[0]
    for prev, cur in zip(ordered, ordered[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        if run > best:
            best, best_last = run, cur
    return best, best_last


def gini(values):
    values = sorted(values)
    n = len(values)
    total = sum(values)
    if n < 2 or total <= 0:
        return 0.0
    weighted = sum((i + 1) * v for i, v in enumerate(values))
    return (2 * weighted) / (n * total) - (n + 1) / n


def evaluate(roster):
    policy = roster["policy"]
    members = roster["members"]
    shifts = roster["shifts"]
    window_start, window_end = roster["window_start"], roster["window_end"]
    as_of = roster["as_of"]
    tier = roster["service"]["tier"]
    findings = []

    # Policy weakening versus shipped defaults is always visible.
    for key, default in DEFAULT_POLICY.items():
        value = policy[key]
        weakened = False
        if key == "require_secondary":
            weakened = default and not value
        elif key in WEAKER_WHEN_LOWER:
            weakened = value < default
        elif key in WEAKER_WHEN_HIGHER:
            weakened = value > default
        if weakened:
            findings.append(finding(
                "breaking" if key in HARD_POLICY_KEYS else "warning",
                "policy-weakened",
                f"policy.{key}={value} is weaker than the shipped "
                f"default {default}",
                details={"key": key, "value": value, "default": default}))

    by_member = defaultdict(list)
    for shift in shifts:
        by_member[shift["member_id"]].append(shift)
        (shift["night_hours"], shift["weekend_hours"],
         shift["local_dates"], shift["night_dates"]) = \
            local_classified_hours(shift)
        shift["is_night"] = shift["night_hours"] > 0

    # Timezone consistency: a declared member timezone locks shift
    # classification; undeclared members using several zones are visible.
    for member_id, member in members.items():
        zones = {s["timezone"] for s in by_member.get(member_id, [])}
        if member["timezone"]:
            for s in by_member.get(member_id, []):
                if s["timezone"] != member["timezone"]:
                    findings.append(finding(
                        "breaking", "timezone-mismatch",
                        f"shift {s['id']} is classified in {s['timezone']} "
                        f"but this member's declared timezone is "
                        f"{member['timezone']}; night/weekend classification "
                        "must not be relabelled per shift",
                        member_id=member_id, shift_ids=[s["id"]]))
        elif zones:
            findings.append(finding(
                "warning", "member-timezone-undeclared",
                f"member has no declared timezone; shifts are classified "
                f"in {', '.join(sorted(zones))} as exported, which the "
                "gate cannot verify — declare the member timezone to "
                "lock night/weekend classification",
                member_id=member_id))

    # Coverage per role.
    coverage = {}
    for role in ROLES:
        intervals = [(s["start"], s["end"], s["id"])
                     for s in shifts if s["role"] == role]
        owner_of = {s["id"]: s["member_id"] for s in shifts}
        gaps, overlaps, covered = coverage_segments(
            intervals, window_start, window_end)
        coverage[role] = {"gaps": gaps, "overlaps": overlaps,
                          "covered_hours": covered / 3600}
        required = role == "primary" or policy["require_secondary"]
        if required:
            for start, end, _ in gaps:
                findings.append(finding(
                    "breaking", f"{role}-coverage-gap",
                    f"no {role} on call from {iso(start)} to {iso(end)} "
                    f"({r2((end-start).total_seconds()/60)} minutes)",
                    details={"start": iso(start), "end": iso(end),
                             "minutes": r2((end - start).total_seconds() / 60)}))
        max_overlap = policy[f"max_{role}_overlap_minutes"]
        for start, end, ids in overlaps:
            minutes = (end - start).total_seconds() / 60
            if minutes > max_overlap:
                overlap_finding = finding(
                    "breaking", f"{role}-overlap",
                    f"{len(ids)} {role} shifts overlap for {r2(minutes)} "
                    f"minutes from {iso(start)} (handoff allowance "
                    f"{max_overlap} minutes)",
                    shift_ids=ids,
                    details={"start": iso(start), "end": iso(end),
                             "minutes": r2(minutes),
                             "event_end": iso(end)})
                overlap_finding["member_ids"] = sorted(
                    {owner_of[i] for i in ids})
                findings.append(overlap_finding)

    for role in ROLES:
        segments = [(s, e) for s, e, _ in coverage[role]["overlaps"]]
        if not segments:
            continue
        total_hours, seg_start = rolling_max_hours(
            segments, timedelta(hours=24))
        cap_minutes = policy[f"max_{role}_overlap_minutes_per_24h"]
        if total_hours * 60 > cap_minutes:
            ids = sorted({i for s, e, seg_ids in coverage[role]["overlaps"]
                          if s < seg_start + timedelta(hours=24)
                          and seg_start < e for i in seg_ids})
            total_finding = finding(
                "breaking", f"{role}-overlap-total",
                f"{r2(total_hours * 60)} minutes of dual {role} coverage "
                f"in the 24h from {iso(seg_start)}, above "
                f"max_{role}_overlap_minutes_per_24h {cap_minutes}; "
                "chained short overlaps are not handoffs",
                shift_ids=ids,
                details={"minutes": r2(total_hours * 60),
                         "window_start": iso(seg_start),
                         "event_end": iso(seg_start + timedelta(hours=24))})
            owner_of = {s["id"]: s["member_id"] for s in shifts}
            total_finding["member_ids"] = sorted({owner_of[i] for i in ids})
            findings.append(total_finding)

    # Per-shift and per-member checks.
    member_stats = {}
    for member_id, member in members.items():
        own = sorted(by_member.get(member_id, []),
                     key=lambda s: (s["start"], s["end"], s["id"]))
        primary_hours = sum(s["hours"] for s in own if s["role"] == "primary")
        secondary_hours = sum(s["hours"] for s in own if s["role"] == "secondary")
        night_hours = sum(s["night_hours"] for s in own)
        weekend_hours = sum(s["weekend_hours"] for s in own)
        load = 0.0
        for s in own:
            weight = 1.0 if s["role"] == "primary" else policy["secondary_weight"]
            load += weight * (s["hours"]
                              + policy["night_load_bonus"] * s["night_hours"]
                              + policy["weekend_load_bonus"] * s["weekend_hours"])
        eligible_start = max(member["eligible_from"], window_start)
        eligible_end = min(member["eligible_until"], window_end)
        eligible_days = max(
            0.0, (eligible_end - eligible_start).total_seconds() / 86400)
        member_stats[member_id] = {
            "shift_count": len(own),
            "primary_hours": r2(primary_hours),
            "secondary_hours": r2(secondary_hours),
            "night_hours": r2(night_hours),
            "weekend_hours": r2(weekend_hours),
            "night_shifts": sum(1 for s in own if s["is_night"]),
            "weighted_load": r2(load),
            "eligible_days": r2(eligible_days),
            "fte": member["fte"],
            "_load_raw": load,
            "_last_end": max((s["end"] for s in own), default=None),
            "_eligible_weight": eligible_days * member["fte"],
        }

        merged_unavailable = []
        for block in sorted(member["unavailable"],
                            key=lambda b: (b["start"], b["end"])):
            if merged_unavailable and \
                    block["start"] <= merged_unavailable[-1]["end"]:
                last = merged_unavailable[-1]
                last["end"] = max(last["end"], block["end"])
                last["reason_codes"].add(block["reason_code"])
            else:
                merged_unavailable.append({
                    "start": block["start"], "end": block["end"],
                    "reason_codes": {block["reason_code"]}})
        for s in own:
            if s["duplicate_exact"]:
                findings.append(finding(
                    "breaking", "duplicate-shift",
                    f"shift {s['id']} exactly duplicates another "
                    f"{s['role']} shift for this member",
                    member_id=member_id, shift_ids=[s["id"]]))
            if s["hours"] > policy["absolute_max_shift_hours"]:
                findings.append(finding(
                    "breaking", "excessive-shift-length",
                    f"shift {s['id']} is {r2(s['hours'])}h, above the "
                    f"absolute cap {policy['absolute_max_shift_hours']}h; "
                    "this cannot be waived",
                    member_id=member_id, shift_ids=[s["id"]]))
            elif s["hours"] > policy["max_shift_hours"]:
                findings.append(finding(
                    "breaking", "max-shift-hours",
                    f"shift {s['id']} is {r2(s['hours'])}h, above "
                    f"max_shift_hours {policy['max_shift_hours']}h",
                    member_id=member_id, shift_ids=[s["id"]],
                    details={"event_end": iso(s["end"])}))
            elif s["hours"] > policy["warn_shift_hours"]:
                findings.append(finding(
                    "warning", "long-shift",
                    f"shift {s['id']} is {r2(s['hours'])}h, above "
                    f"warn_shift_hours {policy['warn_shift_hours']}h",
                    member_id=member_id, shift_ids=[s["id"]]))
            if s["start"] < member["eligible_from"] or s["end"] > member["eligible_until"]:
                findings.append(finding(
                    "breaking", "ineligible-shift",
                    f"shift {s['id']} lies outside this member's "
                    "eligible period",
                    member_id=member_id, shift_ids=[s["id"]]))
            overlapping = [b for b in merged_unavailable
                           if s["start"] < b["end"] and b["start"] < s["end"]]
            if overlapping:
                codes = sorted({c for b in overlapping
                                for c in b["reason_codes"]})
                findings.append(finding(
                    "breaking", "unavailable-overlap",
                    f"shift {s['id']} overlaps unavailable time "
                    f"({', '.join(codes)}) "
                    f"{iso(min(b['start'] for b in overlapping))} to "
                    f"{iso(max(b['end'] for b in overlapping))}",
                    member_id=member_id, shift_ids=[s["id"]],
                    details={"reason_codes": codes,
                             "blocks": len(overlapping)}))
            if s["required_skill"]:
                skill = s["required_skill"]
                if skill not in member["skills"]:
                    findings.append(finding(
                        "breaking", "missing-skill",
                        f"shift {s['id']} requires skill {skill!r} which "
                        "this member does not hold",
                        member_id=member_id, shift_ids=[s["id"]]))
                else:
                    expires = member["skills"][skill]
                    local_end = s["end"].astimezone(s["tz"])
                    local_end_date = local_end.date()
                    if local_end.time() == time(0, 0):
                        # Coverage ran up to, not into, the new date.
                        local_end_date -= timedelta(days=1)
                    if expires is not None and expires < local_end_date:
                        findings.append(finding(
                            "breaking", "skill-expired",
                            f"skill {skill!r} expired {expires.isoformat()} "
                            f"before shift {s['id']} ends "
                            f"{local_end_date.isoformat()} (local)",
                            member_id=member_id, shift_ids=[s["id"]]))

        # Double booking and rest between consecutive shifts.
        min_rest = member["personal_min_rest_hours"] or policy["min_rest_hours"]
        # Compare each shift with the earlier shift that ends last, not
        # just its predecessor by start: a long shift can double-book or
        # starve rest for several later shifts.
        prev = None
        for cur in own:
            if prev is None:
                prev = cur
                continue
            if cur["start"] < prev["end"]:
                findings.append(finding(
                    "breaking", "double-booked",
                    f"shifts {prev['id']} ({prev['role']}) and {cur['id']} "
                    f"({cur['role']}) overlap for this member; one person "
                    "cannot be their own escalation",
                    member_id=member_id, shift_ids=[prev["id"], cur["id"]]))
            else:
                rest = (cur["start"] - prev["end"]).total_seconds() / 3600
                if rest < policy["absolute_rest_floor_hours"]:
                    findings.append(finding(
                        "breaking", "rest-below-absolute-floor",
                        f"only {r2(rest)}h rest between {prev['id']} and "
                        f"{cur['id']}, below the absolute floor "
                        f"{policy['absolute_rest_floor_hours']}h; cannot be waived",
                        member_id=member_id, shift_ids=[prev["id"], cur["id"]],
                        details={"rest_hours": r2(rest),
                                 "event_end": iso(cur["end"])}))
                elif rest < min_rest:
                    findings.append(finding(
                        "breaking", "insufficient-rest",
                        f"only {r2(rest)}h rest between {prev['id']} and "
                        f"{cur['id']}, below the required {min_rest}h",
                        member_id=member_id, shift_ids=[prev["id"], cur["id"]],
                        details={"rest_hours": r2(rest),
                                 "event_end": iso(cur["end"])}))
                elif rest < policy["preferred_rest_hours"]:
                    findings.append(finding(
                        "warning", "short-rest",
                        f"{r2(rest)}h rest between {prev['id']} and {cur['id']}, "
                        f"below the preferred {policy['preferred_rest_hours']}h",
                        member_id=member_id, shift_ids=[prev["id"], cur["id"]],
                        details={"rest_hours": r2(rest),
                                 "event_end": iso(cur["end"])}))
            if cur["end"] > prev["end"]:
                prev = cur
        intervals = [(s["start"], s["end"]) for s in own]
        cap7 = policy["max_hours_7d"] * member["fte"]
        if member["personal_max_hours_7d"] is not None:
            cap7 = min(cap7, member["personal_max_hours_7d"])
        max7, start7 = rolling_max_hours(intervals, timedelta(days=7))
        member_stats[member_id]["max_hours_7d"] = r2(max7)
        member_stats[member_id]["cap_hours_7d"] = r2(cap7)
        if max7 > cap7:
            findings.append(finding(
                "breaking", "rolling-hours-7d",
                f"{r2(max7)} on-call hours in the 7 days from "
                f"{iso(start7)}, above the cap {r2(cap7)}h "
                f"(policy {policy['max_hours_7d']}h x FTE {member['fte']}"
                + (", personal cap applied" if member["personal_max_hours_7d"] else "")
                + ")",
                member_id=member_id,
                shift_ids=[s["id"] for s in own
                           if s["start"] < start7 + timedelta(days=7)
                           and start7 < s["end"]],
                details={"hours": r2(max7), "cap": r2(cap7),
                         "window_start": iso(start7),
                         "event_end": iso(start7 + timedelta(days=7))}))
        cap28 = policy["max_hours_28d"] * member["fte"]
        max28, start28 = rolling_max_hours(intervals, timedelta(days=28))
        member_stats[member_id]["max_hours_28d"] = r2(max28)
        member_stats[member_id]["cap_hours_28d"] = r2(cap28)
        if max28 > cap28:
            findings.append(finding(
                "breaking", "rolling-hours-28d",
                f"{r2(max28)} on-call hours in the 28 days from "
                f"{iso(start28)}, above the cap {r2(cap28)}h",
                member_id=member_id,
                shift_ids=[s["id"] for s in own
                           if s["start"] < start28 + timedelta(days=28)
                           and start28 < s["end"]],
                details={"hours": r2(max28), "cap": r2(cap28),
                         "window_start": iso(start28),
                         "event_end": iso(start28 + timedelta(days=28))}))

        dates = set()
        for s in own:
            dates |= s["local_dates"]
        run, run_last = longest_date_run(dates)
        run_dates = ({run_last - timedelta(days=i) for i in range(run)}
                     if run_last else set())
        run_shifts = [s for s in own if s["local_dates"] & run_dates]
        run_end = max((s["end"] for s in run_shifts), default=window_end)
        member_stats[member_id]["max_consecutive_days"] = run
        if run > policy["max_consecutive_days"]:
            findings.append(finding(
                "breaking", "consecutive-days",
                f"on call on {run} consecutive local calendar days, above "
                f"max_consecutive_days {policy['max_consecutive_days']}",
                member_id=member_id,
                shift_ids=[s["id"] for s in run_shifts],
                details={"days": run, "event_end": iso(run_end)}))
        elif run > policy["warn_consecutive_days"]:
            findings.append(finding(
                "warning", "consecutive-days-warning",
                f"on call on {run} consecutive local calendar days, above "
                f"warn_consecutive_days {policy['warn_consecutive_days']}",
                member_id=member_id, details={"days": run}))

        # Count distinct local nights touched, not night shifts: one
        # 24h shift touches two local nights and must count twice.
        night_dates = sorted({d for s in own for d in s["night_dates"]})
        nights28 = 0
        left = 0
        night_window = []
        for right, day in enumerate(night_dates):
            while (day - night_dates[left]).days >= 28:
                left += 1
            if right - left + 1 > nights28:
                nights28 = right - left + 1
                night_window = night_dates[left:right + 1]
        cap_nights = max(1, math.floor(policy["max_nights_28d"] * member["fte"]))
        if member["personal_max_nights_28d"] is not None:
            cap_nights = min(cap_nights, member["personal_max_nights_28d"])
        member_stats[member_id]["max_nights_28d"] = nights28
        member_stats[member_id]["cap_nights_28d"] = cap_nights
        if nights28 > cap_nights:
            findings.append(finding(
                "breaking", "nights-28d",
                f"{nights28} distinct local nights (00:00-06:00) touched "
                f"within 28 days, above the cap {cap_nights}",
                member_id=member_id,
                shift_ids=[s["id"] for s in own
                           if s["night_dates"] & set(night_window)],
                details={"nights": nights28, "cap": cap_nights,
                         "event_end": iso(max(
                             (s["end"] for s in own
                              if s["night_dates"] & set(night_window)),
                             default=window_end))}))

    # Fairness: expected share is proportional to eligible days x FTE.
    total_load = sum(s["_load_raw"] for s in member_stats.values())
    total_weight = sum(s["_eligible_weight"] for s in member_stats.values())
    rebalance = []
    if total_load > 0 and total_weight > 0:
        for member_id, stats in member_stats.items():
            expected = total_load * stats["_eligible_weight"] / total_weight
            stats["expected_load"] = r2(expected)
            ratio = stats["_load_raw"] / expected if expected > 0 else None
            stats["load_ratio"] = r2(ratio) if ratio is not None else None
            if expected <= 0:
                if stats["_load_raw"] > 0:
                    findings.append(finding(
                        "breaking", "load-without-eligibility",
                        "member carries on-call load but has no eligible "
                        "days inside the window",
                        member_id=member_id))
                continue
            if ratio > policy["fairness_fail_ratio"]:
                findings.append(finding(
                    "breaking", "fairness-overload",
                    f"weighted load {r2(stats['_load_raw'])} is {r2(ratio)}x "
                    f"the fair share {r2(expected)} (eligible days x FTE "
                    "proportional), above fairness_fail_ratio "
                    f"{policy['fairness_fail_ratio']}",
                    member_id=member_id,
                    details={"ratio": r2(ratio), "expected_load": r2(expected),
                             "event_end": iso(stats["_last_end"] or window_end)}))
            elif ratio > policy["fairness_warn_ratio"]:
                findings.append(finding(
                    "warning", "fairness-overload-warning",
                    f"weighted load {r2(stats['_load_raw'])} is {r2(ratio)}x "
                    f"the fair share {r2(expected)}, above "
                    f"fairness_warn_ratio {policy['fairness_warn_ratio']}",
                    member_id=member_id,
                    details={"ratio": r2(ratio), "expected_load": r2(expected),
                             "event_end": iso(stats["_last_end"] or window_end)}))
            elif ratio < policy["underuse_warn_ratio"] and expected >= 8:
                findings.append(finding(
                    "warning", "fairness-underuse",
                    f"weighted load {r2(stats['_load_raw'])} is only "
                    f"{r2(ratio)}x the fair share {r2(expected)}; load is "
                    "concentrated on teammates (or this member is not "
                    "really in the rotation)",
                    member_id=member_id,
                    details={"ratio": r2(ratio), "expected_load": r2(expected),
                             "event_end": iso(stats["_last_end"] or window_end)}))
        rates = [s["_load_raw"] / s["_eligible_weight"]
                 for s in member_stats.values() if s["_eligible_weight"] > 0]
        gini_value = gini(rates)
        if gini_value > policy["gini_warn"]:
            findings.append(finding(
                "warning", "load-gini",
                f"Gini coefficient of load per eligible FTE-day is "
                f"{r2(gini_value)}, above gini_warn {policy['gini_warn']} "
                f"({len(rates)} members in the denominator)",
                details={"gini": r2(gini_value), "members": len(rates)}))
        # Deterministic rebalance suggestions (amounts only; a specific
        # shift move must still pass `simulate`).
        overloaded = []
        underloaded = []
        for member_id, stats in member_stats.items():
            expected = total_load * stats["_eligible_weight"] / total_weight
            ceiling = policy["fairness_warn_ratio"] * expected
            if stats["_load_raw"] > ceiling:
                overloaded.append([member_id, stats["_load_raw"] - ceiling])
            elif ceiling - stats["_load_raw"] > 0 and expected >= 8:
                underloaded.append([member_id, ceiling - stats["_load_raw"]])
        overloaded.sort(key=lambda x: -x[1])
        underloaded.sort(key=lambda x: -x[1])
        for over in overloaded:
            for under in underloaded:
                if over[1] <= 0.01:
                    break
                move = min(over[1], under[1])
                if move > 0.01:
                    rebalance.append({
                        "from_member": over[0], "to_member": under[0],
                        "weighted_load_hours": r2(move),
                        "note": "move roughly this much weighted load; "
                                "verify the concrete shift with simulate"})
                    over[1] -= move
                    under[1] -= move
    else:
        gini_value = 0.0
        for stats in member_stats.values():
            stats["expected_load"] = 0.0
            stats["load_ratio"] = None

    # Concentration of primary hours.
    total_primary = sum(s["primary_hours"] for s in member_stats.values())
    eligible_members = [m for m, s in member_stats.items()
                        if s["_eligible_weight"] > 0]
    if total_primary > 0 and eligible_members:
        top_id = max(member_stats, key=lambda m: member_stats[m]["primary_hours"])
        share = member_stats[top_id]["primary_hours"] / total_primary
        n = len(eligible_members)
        fail_line = max(0.5, 1.5 / n)
        warn_line = max(0.4, 1.25 / n)
        if share > fail_line:
            findings.append(finding(
                "breaking", "concentration",
                f"member carries {r2(share * 100)}% of all primary hours "
                f"({n} eligible members; fail line {r2(fail_line * 100)}%); "
                "the rotation has a single point of failure",
                member_id=top_id,
                details={"share": r2(share),
                         "event_end": iso(member_stats[top_id]["_last_end"] or window_end)}))
        elif share > warn_line and n >= 2:
            findings.append(finding(
                "warning", "concentration-warning",
                f"member carries {r2(share * 100)}% of all primary hours "
                f"({n} eligible members; warn line {r2(warn_line * 100)}%)",
                member_id=top_id,
                details={"share": r2(share),
                         "event_end": iso(member_stats[top_id]["_last_end"] or window_end)}))

    # Roster-level freshness, horizon, size.
    age_hours = (as_of - roster["generated_at"]).total_seconds() / 3600
    if age_hours > policy["max_roster_age_hours"]:
        findings.append(finding(
            "breaking" if tier == "critical" else "warning", "roster-stale",
            f"roster was generated {r2(age_hours)}h before as_of, above "
            f"max_roster_age_hours {policy['max_roster_age_hours']}h; "
            "swaps and PTO since then are invisible",
            details={"age_hours": r2(age_hours), "event_end": iso(as_of)}))
    horizon_days = (window_end - as_of).total_seconds() / 86400
    if horizon_days < policy["min_horizon_days"]:
        findings.append(finding(
            "breaking" if tier == "critical" else "warning", "horizon-short",
            f"only {r2(horizon_days)} days of roster remain after as_of, "
            f"below min_horizon_days {policy['min_horizon_days']}",
            details={"horizon_days": r2(horizon_days),
                     "event_end": iso(window_end)}))
    eligible_now = sum(
        1 for m in members.values()
        if m["eligible_from"] <= as_of < m["eligible_until"])
    if eligible_now < policy["min_eligible_members"]:
        findings.append(finding(
            "breaking" if tier == "critical" else "warning", "small-roster",
            f"only {eligible_now} members are eligible at as_of, below "
            f"min_eligible_members {policy['min_eligible_members']}",
            details={"eligible_members": eligible_now,
                     "event_end": iso(as_of)}))

    # Waivers: audited, expiring, bounded, never self- or cyclically
    # approved, never for hard rules. A waiver covers at most
    # max_findings findings (default 1), only findings whose event ends
    # on or before its expiry (aggregate window findings are decided at
    # as_of), and only findings touching the named shifts when shift_ids
    # is given. The approver must be a roster member or a declared
    # approver, so an invented alias cannot self-approve. Allocation is
    # a maximum bipartite matching, so the verdict does not depend on
    # member or waiver ordering.
    known_approvers = set(members) | roster["approvers"]

    def beneficiaries(item):
        if item.get("member_id"):
            return {item["member_id"]}
        return set(item.get("member_ids", []))

    def waiver_could_apply(waiver, item):
        if item["severity"] != "breaking" or item["rule"] != waiver["rule"]:
            return False
        if item["rule"] not in WAIVABLE_RULES:
            return False
        targets = beneficiaries(item)
        if waiver["member_id"] is not None:
            if targets and waiver["member_id"] not in targets:
                return False
            if not targets and item["rule"] not in GLOBAL_WAIVER_RULES:
                return False
        elif item["rule"] not in GLOBAL_WAIVER_RULES:
            return False
        if waiver["shift_ids"] is not None:
            if not set(item.get("shift_ids", [])) & set(waiver["shift_ids"]):
                return False
        if waiver["approver_id"] not in known_approvers:
            return False
        if waiver["approver_id"] in targets:
            return False
        if waiver["approver_id"] == waiver["member_id"]:
            return False
        if not (as_of < waiver["expires_at"]
                <= as_of + timedelta(days=policy["waiver_max_days"])):
            return False
        if item["rule"] not in AGGREGATE_WAIVER_RULES:
            event_end = item.get("details", {}).get("event_end")
            if event_end is not None:
                parsed_end = datetime.fromisoformat(
                    event_end.replace("Z", "+00:00"))
                if parsed_end > waiver["expires_at"]:
                    return False
        return True

    # Approval-cycle detection over edges that could actually apply:
    # a dead (expired / non-matching) waiver creates no edge and cannot
    # veto a live one. SCC via iterative Kosaraju.
    adjacency = defaultdict(set)
    reverse_adjacency = defaultdict(set)
    waiver_edges = {}
    for waiver in roster["waivers"]:
        targets = set()
        for item in findings:
            if waiver_could_apply(waiver, item):
                targets |= beneficiaries(item)
                if waiver["member_id"] is not None:
                    targets.add(waiver["member_id"])
        waiver_edges[waiver["id"]] = targets
        for target in targets:
            if target != waiver["approver_id"]:
                adjacency[waiver["approver_id"]].add(target)
                reverse_adjacency[target].add(waiver["approver_id"])
    nodes = set(adjacency) | set(reverse_adjacency)
    visited, finish_order = set(), []
    for root_node in nodes:
        if root_node in visited:
            continue
        stack = [(root_node, iter(sorted(adjacency.get(root_node, ()))))]
        visited.add(root_node)
        while stack:
            node, neighbours = stack[-1]
            advanced = False
            for neighbour in neighbours:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append((neighbour,
                                  iter(sorted(adjacency.get(neighbour, ())))))
                    advanced = True
                    break
            if not advanced:
                finish_order.append(node)
                stack.pop()
    component = {}
    component_size = {}
    for root_node in reversed(finish_order):
        if root_node in component:
            continue
        members_of = []
        stack = [root_node]
        component[root_node] = root_node
        while stack:
            node = stack.pop()
            members_of.append(node)
            for neighbour in reverse_adjacency.get(node, ()):
                if neighbour not in component:
                    component[neighbour] = root_node
                    stack.append(neighbour)
        component_size[root_node] = len(members_of)
    reciprocal = set()
    for waiver in roster["waivers"]:
        for target in waiver_edges[waiver["id"]]:
            comp = component.get(target)
            if target != waiver["approver_id"] and comp is not None and \
                    comp == component.get(waiver["approver_id"]) and \
                    component_size.get(comp, 1) > 1:
                reciprocal.add(waiver["id"])
                break

    # Maximum bipartite matching: breaking findings (most constrained
    # first) to waiver slots (max_findings copies each).
    ordered_waivers = sorted(
        roster["waivers"],
        key=lambda w: (w["member_id"] is None, w["shift_ids"] is None,
                       w["expires_at"], w["id"]))
    slots = []
    for waiver in ordered_waivers:
        if waiver["id"] in reciprocal:
            continue
        slots.extend([waiver] * waiver["max_findings"])
    candidates = []
    for item in findings:
        if item["severity"] != "breaking":
            continue
        matching = [i for i, waiver in enumerate(slots)
                    if waiver_could_apply(waiver, item)]
        if matching:
            candidates.append((len(matching), item, matching))
    candidates.sort(key=lambda entry: entry[0])
    slot_owner = {}  # slot index -> finding

    def augment(item, matching, seen_slots):
        for slot in matching:
            if slot in seen_slots:
                continue
            seen_slots.add(slot)
            owner = slot_owner.get(slot)
            if owner is None or augment(owner[0], owner[1], seen_slots):
                slot_owner[slot] = (item, matching)
                return True
        return False

    for _, item, matching in candidates:
        augment(item, matching, set())
    waiver_uses = Counter()
    for slot, (item, _) in slot_owner.items():
        waiver = slots[slot]
        item["severity"] = "warning"
        item["waived_by"] = waiver["id"]
        item["message"] += (f" [waived by {waiver['id']}, approved by "
                            f"{waiver['approver_id']}, expires "
                            f"{iso(waiver['expires_at'])}]")
        waiver_uses[waiver["id"]] += 1
    for waiver in roster["waivers"]:
        problems = []
        if waiver["rule"] not in WAIVABLE_RULES:
            problems.append(f"rule {waiver['rule']!r} cannot be waived")
        if waiver["shift_ids"] is not None and \
                waiver["rule"] in ("fairness-overload", "concentration",
                                   "roster-stale", "horizon-short",
                                   "small-roster"):
            problems.append(
                f"shift_ids cannot scope aggregate rule {waiver['rule']!r}")
        if waiver["approver_id"] not in known_approvers:
            problems.append(
                f"approver {waiver['approver_id']!r} is neither a roster "
                "member nor a declared approver")
        if waiver["approver_id"] == waiver["member_id"] and waiver["member_id"]:
            problems.append("approver is the waived member (self-approval)")
        if waiver["id"] in reciprocal:
            problems.append("participates in a reciprocal/cyclic approval ring")
        if waiver["expires_at"] <= as_of:
            problems.append("already expired at as_of")
        elif waiver["expires_at"] > as_of + timedelta(days=policy["waiver_max_days"]):
            problems.append(
                f"expiry is more than waiver_max_days "
                f"{policy['waiver_max_days']} after as_of")
        if problems:
            findings.append(finding(
                "warning", "invalid-waiver",
                f"waiver {waiver['id']}: " + "; ".join(problems)))
        elif waiver_uses[waiver["id"]] == 0:
            findings.append(finding(
                "warning", "unused-waiver",
                f"waiver {waiver['id']} for {waiver['rule']} waived "
                "nothing; remove it so it cannot be reused silently"))

    for stats in member_stats.values():
        stats.pop("_load_raw", None)
        stats.pop("_eligible_weight", None)
        stats.pop("_last_end", None)

    breaking = [f for f in findings if f["severity"] == "breaking"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    verdict = "FAIL" if breaking else (
        "PASS_WITH_WARNINGS" if warnings else "PASS")
    window_hours = (window_end - window_start).total_seconds() / 3600
    return {
        "verdict": verdict,
        "service": roster["service"],
        "as_of": iso(as_of),
        "window": {"start": iso(window_start), "end": iso(window_end),
                   "hours": r2(window_hours)},
        "totals": {
            "members": len(members),
            "eligible_members_at_as_of": eligible_now,
            "shifts": len(shifts),
            "primary_covered_hours": r2(coverage["primary"]["covered_hours"]),
            "primary_coverage_percent": r2(
                100 * coverage["primary"]["covered_hours"] / window_hours),
            "secondary_covered_hours": r2(coverage["secondary"]["covered_hours"]),
            "secondary_coverage_percent": r2(
                100 * coverage["secondary"]["covered_hours"] / window_hours),
            "primary_gap_minutes": r2(sum(
                (e - s).total_seconds() / 60
                for s, e, _ in coverage["primary"]["gaps"])),
            "secondary_gap_minutes": r2(sum(
                (e - s).total_seconds() / 60
                for s, e, _ in coverage["secondary"]["gaps"])),
            "weighted_load_total": r2(total_load),
            "load_gini": r2(gini_value),
            "breaking_findings": len(breaking),
            "warning_findings": len(warnings),
        },
        "members": member_stats,
        "rebalance_suggestions": rebalance,
        "findings": findings,
    }


def fingerprint(roster):
    canonical = {
        "service": roster["service"],
        "generated_at": iso(roster["generated_at"]),
        "as_of": iso(roster["as_of"]),
        "approvers": sorted(roster["approvers"]),
        "window_start": iso(roster["window_start"]),
        "window_end": iso(roster["window_end"]),
        "policy": roster["policy"],
        "members": [
            {"id": m["id"], "fte": m["fte"], "timezone": m["timezone"],
             "eligible_from": iso(m["eligible_from"]),
             "eligible_until": iso(m["eligible_until"]),
             "skills": {k: (v.isoformat() if v else None)
                        for k, v in sorted(m["skills"].items())},
             "unavailable": sorted(
                 [{"start": iso(b["start"]), "end": iso(b["end"]),
                   "reason_code": b["reason_code"]}
                  for b in m["unavailable"]],
                 key=lambda b: (b["start"], b["end"], b["reason_code"])),
             "personal_max_hours_7d": m["personal_max_hours_7d"],
             "personal_max_nights_28d": m["personal_max_nights_28d"],
             "personal_min_rest_hours": m["personal_min_rest_hours"]}
            for m in sorted(roster["members"].values(), key=lambda x: x["id"])],
        "shifts": [
            {"id": s["id"], "member_id": s["member_id"], "role": s["role"],
             "start": iso(s["start"]), "end": iso(s["end"]),
             "timezone": s["timezone"], "required_skill": s["required_skill"]}
            for s in sorted(roster["shifts"], key=lambda x: x["id"])],
        "waivers": [
            {"id": w["id"], "rule": w["rule"], "member_id": w["member_id"],
             "approver_id": w["approver_id"], "reason": w["reason"],
             "shift_ids": sorted(w["shift_ids"]) if w["shift_ids"] else None,
             "max_findings": w["max_findings"],
             "expires_at": iso(w["expires_at"])}
            for w in sorted(roster["waivers"], key=lambda x: x["id"])],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")
    return hashlib.sha256(blob).hexdigest()


def render_text(report):
    lines = [f"{report['verdict']}  service={report['service']['id']} "
             f"tier={report['service']['tier']} as_of={report['as_of']}",
             f"window {report['window']['start']} .. {report['window']['end']} "
             f"({report['window']['hours']}h)"]
    totals = report["totals"]
    lines.append(
        f"primary coverage {totals['primary_coverage_percent']}% "
        f"(gap {totals['primary_gap_minutes']}m), secondary "
        f"{totals['secondary_coverage_percent']}% "
        f"(gap {totals['secondary_gap_minutes']}m), "
        f"{totals['shifts']} shifts, {totals['members']} members "
        f"({totals['eligible_members_at_as_of']} eligible at as_of), "
        f"load Gini {totals['load_gini']}")
    for member_id in sorted(report["members"]):
        s = report["members"][member_id]
        lines.append(
            f"  {member_id}: primary {s['primary_hours']}h secondary "
            f"{s['secondary_hours']}h night {s['night_hours']}h weekend "
            f"{s['weekend_hours']}h load {s['weighted_load']} "
            f"(fair {s['expected_load']}, ratio {s['load_ratio']}) "
            f"max7d {s['max_hours_7d']}/{s['cap_hours_7d']}h "
            f"nights28 {s['max_nights_28d']}/{s['cap_nights_28d']} "
            f"consec {s['max_consecutive_days']}d")
    for suggestion in report["rebalance_suggestions"]:
        lines.append(
            f"  rebalance: move ~{suggestion['weighted_load_hours']} "
            f"weighted load hours from {suggestion['from_member']} to "
            f"{suggestion['to_member']} (verify with simulate)")
    for item in report["findings"]:
        who = f" [{item['member_id']}]" if "member_id" in item else ""
        lines.append(f"{item['severity'].upper()} {item['rule']}{who}: "
                     f"{item['message']}")
    if not report["findings"]:
        lines.append("no findings")
    return "\n".join(lines)


def exit_code(report):
    return {"PASS": 0, "PASS_WITH_WARNINGS": 2, "FAIL": 3}[report["verdict"]]


def finding_signature(item):
    return (item["rule"], item.get("member_id"),
            tuple(item.get("shift_ids", [])))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Audit an on-call roster for coverage, fatigue and fairness.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="audit one roster JSON file")
    check.add_argument("file")
    check.add_argument("--json", action="store_true")
    finger = sub.add_parser("fingerprint",
                            help="canonical SHA-256 of policy + roster for CI pinning")
    finger.add_argument("file")
    sim = sub.add_parser("simulate",
                         help="reassign one shift to another member and diff the verdict")
    sim.add_argument("file")
    sim.add_argument("--shift-id", required=True)
    sim.add_argument("--to-member", required=True)
    sim.add_argument("--json", action="store_true")
    sub.add_parser("defaults", help="print the shipped default policy as JSON")
    args = parser.parse_args(argv)

    if args.command == "defaults":
        print(json.dumps(DEFAULT_POLICY, indent=2, sort_keys=True))
        return 0
    try:
        data = load_json(args.file)
        roster = validate(data)
        if args.command == "fingerprint":
            print(fingerprint(roster))
            return 0
        if args.command == "check":
            report = evaluate(roster)
            print(json.dumps(report, indent=2, sort_keys=True)
                  if args.json else render_text(report))
            return exit_code(report)
        # simulate: work on a deep copy of the raw export; never write.
        shift = next((s for s in data["shifts"] if s["id"] == args.shift_id), None)
        if shift is None:
            raise InputError(f"shift {args.shift_id!r} not found")
        if args.to_member not in roster["members"]:
            raise InputError(f"member {args.to_member!r} not found")
        if shift["member_id"] == args.to_member:
            raise InputError("shift already belongs to that member")
        before = evaluate(roster)
        moved = copy.deepcopy(data)
        recipient_tz = roster["members"][args.to_member]["timezone"]
        for candidate in moved["shifts"]:
            if candidate["id"] == args.shift_id:
                candidate["member_id"] = args.to_member
                if recipient_tz:
                    # Classify nights/weekends where the recipient lives.
                    candidate["timezone"] = recipient_tz
        after = evaluate(validate(moved))
        before_breaking = Counter(finding_signature(f) for f in before["findings"]
                                  if f["severity"] == "breaking")
        after_breaking = Counter(finding_signature(f) for f in after["findings"]
                                 if f["severity"] == "breaking")
        introduced = [f for f in after["findings"]
                      if f["severity"] == "breaking"
                      and after_breaking[finding_signature(f)]
                      > before_breaking.get(finding_signature(f), 0)]
        # De-duplicate introduced by signature count.
        seen = Counter()
        introduced_unique = []
        for item in introduced:
            sig = finding_signature(item)
            seen[sig] += 1
            if seen[sig] <= after_breaking[sig] - before_breaking.get(sig, 0):
                introduced_unique.append(item)
        result = {
            "shift_id": args.shift_id,
            "from_member": shift["member_id"],
            "to_member": args.to_member,
            "verdict_before": before["verdict"],
            "verdict_after": after["verdict"],
            "breaking_before": before["totals"]["breaking_findings"],
            "breaking_after": after["totals"]["breaking_findings"],
            "introduced_breaking": introduced_unique,
            "members_after": {m: after["members"][m]
                              for m in (shift["member_id"], args.to_member)},
        }
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(f"move {args.shift_id}: {shift['member_id']} -> "
                  f"{args.to_member}")
            print(f"verdict {before['verdict']} -> {after['verdict']} "
                  f"(breaking {result['breaking_before']} -> "
                  f"{result['breaking_after']})")
            for item in introduced_unique:
                print(f"INTRODUCED {item['rule']}: {item['message']}")
            if not introduced_unique and \
                    result["breaking_after"] > result["breaking_before"]:
                print("breaking findings increased (existing findings "
                      "worsened or multiplied)")
            elif not introduced_unique:
                print("no new breaking findings introduced")
        if introduced_unique or \
                result["breaking_after"] > result["breaking_before"]:
            return 3
        return exit_code(after)
    except (InputError, RecursionError) as exc:
        print(f"INPUT ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
