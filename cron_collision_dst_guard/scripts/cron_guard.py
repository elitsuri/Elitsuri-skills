#!/usr/bin/env python3
"""Cron Collision & DST Guard.

Offline, read-only checker for cron schedules. It answers three questions
before a schedule ships:

1. When will this expression actually fire (in a named timezone, across
   daylight-saving transitions)?
2. Do jobs that share a resource overlap, run too close together, fire
   inside quiet hours, or fire more often than policy allows?
3. Will any occurrence be skipped or ambiguous because of a DST change?

It never executes a job, never writes a file, and never touches the
network. Standard library only.

Exit codes (the gate contract):
    0  PASS
    2  PASS_WITH_WARNINGS (DST skip/ambiguity, a job that never fires
       in the horizon, fewer next-fires than requested)
    3  FAIL (collision, quiet-hours, gap, or rate violation; or no
       fire at all in the search window)
    1  gate error (bad expression, bad jobs file, bad arguments) --
       fail closed, trust nothing
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_JOBS = 200
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_CANDIDATES_PER_JOB = 500_000
MAX_TOTAL_INTERVALS = 1_000_000
MAX_HORIZON_DAYS = 366
NEXT_SEARCH_DAYS = 5 * 366
MAX_DURATION_MINUTES = 7 * 24 * 60
MAX_MIN_GAP_MINUTES = 7 * 24 * 60

MACROS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}

MONTH_NAMES = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
DOW_NAMES = {
    "SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6,
}

# (field name, minimum, maximum, names or None)
FIELD_SPECS = [
    ("minute", 0, 59, None),
    ("hour", 0, 23, None),
    ("day-of-month", 1, 31, None),
    ("month", 1, 12, MONTH_NAMES),
    ("day-of-week", 0, 7, DOW_NAMES),
]

POLICY_KEYS = {
    "min_gap_minutes", "max_concurrent_per_resource", "max_fires_per_day",
    "quiet_hours", "fail_on_dst_skip", "fail_on_never_fires",
    "max_reported_violations",
}
JOB_KEYS = {
    "name", "cron", "timezone", "duration_minutes", "resource",
    "enabled", "quiet_hours", "max_fires_per_day",
}
TOP_KEYS = {"version", "default_timezone", "policy", "jobs"}


class GateError(Exception):
    """Anything that makes the gate itself untrustworthy: exit 1."""


# --------------------------------------------------------------------------
# Cron expression parsing
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class CronExpr:
    text: str
    minutes: frozenset
    hours: frozenset
    dom: frozenset
    months: frozenset
    dow: frozenset  # normalized: Sunday is 0 only
    dom_star: bool
    dow_star: bool


def _parse_value(token: str, spec, field_name: str) -> int:
    _, lo, hi, names = spec
    upper = token.upper()
    if names and upper in names:
        return names[upper]
    if not re.fullmatch(r"[0-9]{1,3}", token):
        raise GateError(
            f"{field_name}: invalid value {token!r} "
            f"(expected {lo}-{hi}" + (f" or a name like {next(iter(names))}" if names else "") + ")"
        )
    value = int(token)
    if not lo <= value <= hi:
        raise GateError(f"{field_name}: value {value} out of range {lo}-{hi}")
    return value


def _parse_field(text: str, spec) -> frozenset:
    field_name, lo, hi, _ = spec
    if text == "":
        raise GateError(f"{field_name}: empty field")
    values: set[int] = set()
    for item in text.split(","):
        if item == "":
            raise GateError(f"{field_name}: empty list item in {text!r}")
        if item.count("/") > 1:
            raise GateError(f"{field_name}: malformed item {item!r}")
        base, slash, step_text = item.partition("/")
        step = 1
        if slash:
            if not re.fullmatch(r"[0-9]{1,5}", step_text):
                raise GateError(f"{field_name}: invalid step in {item!r}")
            step = int(step_text)
            if step < 1:
                raise GateError(f"{field_name}: step must be >= 1 in {item!r}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            parts = base.split("-")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise GateError(f"{field_name}: malformed range {item!r}")
            start = _parse_value(parts[0], spec, field_name)
            end = _parse_value(parts[1], spec, field_name)
            if start > end:
                raise GateError(
                    f"{field_name}: range {item!r} wraps around; "
                    "write it as two list items instead"
                )
        else:
            start = _parse_value(base, spec, field_name)
            # Vixie semantics: "5/15" means "5-max/15"; plain "5" is just 5.
            end = hi if slash else start
        values.update(range(start, end + 1, step))
    if not values:
        raise GateError(f"{field_name}: field {text!r} selects nothing")
    return frozenset(values)


def parse_cron(text) -> CronExpr:
    if not isinstance(text, str) or not text.strip():
        raise GateError("cron expression must be a non-empty string")
    stripped = text.strip()
    if stripped.startswith("@"):
        macro = stripped.lower()
        if macro == "@reboot":
            raise GateError("@reboot has no schedule to check; give an explicit expression")
        if macro not in MACROS:
            raise GateError(f"unknown macro {stripped!r}; supported: {', '.join(sorted(MACROS))}")
        stripped = MACROS[macro]
    fields = stripped.split()
    if len(fields) != 5:
        raise GateError(
            f"cron expression must have exactly 5 fields "
            f"(minute hour day-of-month month day-of-week), got {len(fields)}: {text!r}. "
            "Seconds and year fields are not supported."
        )
    parsed = [_parse_field(f, spec) for f, spec in zip(fields, FIELD_SPECS)]
    # Normalize Sunday: 7 -> 0.
    dow = frozenset(0 if v == 7 else v for v in parsed[4])
    return CronExpr(
        text=text.strip(),
        minutes=parsed[0],
        hours=parsed[1],
        dom=parsed[2],
        months=parsed[3],
        dow=dow,
        dom_star=fields[2].startswith("*"),
        dow_star=fields[4].startswith("*"),
    )


def day_matches(expr: CronExpr, day: date) -> bool:
    if day.month not in expr.months:
        return False
    dom_match = day.day in expr.dom
    cron_dow = (day.weekday() + 1) % 7  # Mon=1 .. Sat=6, Sun=0
    dow_match = cron_dow in expr.dow
    # Vixie/cronie semantics: if either day field is a star field, both
    # must match; if both are restricted, either matching is enough.
    if expr.dom_star or expr.dow_star:
        return dom_match and dow_match
    return dom_match or dow_match


# --------------------------------------------------------------------------
# Timezones and occurrence generation
# --------------------------------------------------------------------------

def load_timezone(name) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip():
        raise GateError(f"timezone must be a non-empty IANA name, got {name!r}")
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise GateError(f"unknown timezone {name!r} (use an IANA name like Europe/London)")


def parse_instant(text, what: str) -> datetime:
    if not isinstance(text, str) or not text.strip():
        raise GateError(f"{what} must be an ISO-8601 datetime string with an offset")
    raw = text.strip()
    candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise GateError(f"{what} is not a valid ISO-8601 datetime: {text!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise GateError(
            f"{what} has no UTC offset: {text!r}. "
            "A naive local time is ambiguous; add Z or an offset like +02:00."
        )
    if not 1970 <= parsed.year <= 2100:
        raise GateError(f"{what} year must be between 1970 and 2100, got {parsed.year}")
    if parsed.microsecond or parsed.utcoffset().total_seconds() % 60:
        raise GateError(
            f"{what} must be a whole second with a whole-minute offset: {text!r}")
    return parsed.astimezone(timezone.utc)


@dataclass
class Occurrence:
    utc: datetime
    local: datetime
    dst: str  # "normal" | "ambiguous"


@dataclass
class Skipped:
    wall: datetime  # naive intended local wall time
    nominal_utc: datetime  # fold=0 reading, only for window membership


def classify_wall(wall: datetime, tz: ZoneInfo):
    """Return (Occurrence, None) or (None, Skipped) for a naive wall time.

    Policy, stated plainly:
    - A wall time that does not exist (spring-forward gap) is SKIPPED and
      reported. It is never silently shifted to a different time.
    - A wall time that occurs twice (fall-back fold) fires ONCE, at the
      first occurrence, and is reported as ambiguous.
    """
    valid = []
    for fold in (0, 1):
        aware = wall.replace(tzinfo=tz, fold=fold)
        roundtrip = aware.astimezone(timezone.utc).astimezone(tz)
        if roundtrip.replace(tzinfo=None) == wall and roundtrip.utcoffset() == aware.utcoffset():
            valid.append(aware)
    if not valid:
        nominal = wall.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
        return None, Skipped(wall=wall, nominal_utc=nominal)
    first = valid[0]
    ambiguous = len(valid) == 2 and valid[0].utcoffset() != valid[1].utcoffset()
    return Occurrence(
        utc=first.astimezone(timezone.utc),
        local=first,
        dst="ambiguous" if ambiguous else "normal",
    ), None


def occurrences_between(expr: CronExpr, tz: ZoneInfo, start_utc: datetime, end_utc: datetime):
    """All fires with start_utc <= fire < end_utc, plus DST skips whose
    nominal instant falls in the window. Sorted by UTC instant."""
    if end_utc <= start_utc:
        raise GateError("empty search window")
    first_day = start_utc.astimezone(tz).date() - timedelta(days=2)
    last_day = end_utc.astimezone(tz).date() + timedelta(days=2)
    # Candidates are counted on days that actually match, so a dense but
    # rare expression (every minute on Feb 29) is not mistaken for a
    # dense daily one.
    matching_days = []
    day = first_day
    while day <= last_day:
        if day_matches(expr, day):
            matching_days.append(day)
        day += timedelta(days=1)
    candidates = len(matching_days) * len(expr.hours) * len(expr.minutes)
    if candidates > MAX_CANDIDATES_PER_JOB:
        raise GateError(
            f"expression {expr.text!r} is too dense for this horizon "
            f"({candidates} candidate minutes on matching days > cap "
            f"{MAX_CANDIDATES_PER_JOB}); reduce --days or make the "
            "expression less dense instead of trusting a truncated answer"
        )
    fires: list[Occurrence] = []
    skips: list[Skipped] = []
    for day in matching_days:
        for hour in sorted(expr.hours):
            for minute in sorted(expr.minutes):
                wall = datetime(day.year, day.month, day.day, hour, minute)
                occ, skip = classify_wall(wall, tz)
                if occ is not None and start_utc <= occ.utc < end_utc:
                    fires.append(occ)
                elif skip is not None and start_utc <= skip.nominal_utc < end_utc:
                    skips.append(skip)
    fires.sort(key=lambda o: o.utc)
    skips.sort(key=lambda s: s.nominal_utc)
    return fires, skips


# --------------------------------------------------------------------------
# Jobs file: strict schema
# --------------------------------------------------------------------------

@dataclass
class QuietHours:
    start: time
    end: time

    def contains(self, local: datetime) -> bool:
        t = local.timetz().replace(tzinfo=None)
        if self.start < self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end  # wraps midnight


@dataclass
class Job:
    name: str
    expr: CronExpr
    tz: ZoneInfo
    tz_name: str
    duration_minutes: int
    resource: str | None
    enabled: bool
    quiet_hours: QuietHours | None
    max_fires_per_day: int | None


@dataclass
class Policy:
    min_gap_minutes: int = 0
    max_concurrent_per_resource: int = 1
    max_fires_per_day: int | None = None
    quiet_hours: QuietHours | None = None
    fail_on_dst_skip: bool = False
    fail_on_never_fires: bool = False
    max_reported_violations: int = 50


def _reject_unknown(obj: dict, allowed: set, where: str):
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise GateError(f"{where}: unknown key(s) {unknown}; allowed: {sorted(allowed)}")


def _strict_int(value, where: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GateError(f"{where} must be an integer, got {value!r}")
    if not lo <= value <= hi:
        raise GateError(f"{where} must be between {lo} and {hi}, got {value}")
    return value


def _strict_bool(value, where: str) -> bool:
    if not isinstance(value, bool):
        raise GateError(f"{where} must be true or false, got {value!r}")
    return value


def _parse_quiet_hours(value, where: str) -> QuietHours:
    if not isinstance(value, dict):
        raise GateError(f"{where} must be an object with start/end, or null")
    _reject_unknown(value, {"start", "end"}, where)
    if set(value) != {"start", "end"}:
        raise GateError(f"{where} needs both start and end")
    parsed = {}
    for key in ("start", "end"):
        raw = value[key]
        if not isinstance(raw, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", raw):
            raise GateError(f"{where}.{key} must be HH:MM (00:00-23:59), got {raw!r}")
        parsed[key] = time(int(raw[:2]), int(raw[3:]))
    if parsed["start"] == parsed["end"]:
        raise GateError(f"{where}: start equals end; that is either never or always quiet -- say which")
    return QuietHours(start=parsed["start"], end=parsed["end"])


def _optional_rate(value, where: str):
    if value is None:
        return None
    return _strict_int(value, where, 1, 100_000)


def parse_policy(raw) -> Policy:
    if raw is None:
        return Policy()
    if not isinstance(raw, dict):
        raise GateError("policy must be an object")
    _reject_unknown(raw, POLICY_KEYS, "policy")
    policy = Policy()
    if "min_gap_minutes" in raw:
        policy.min_gap_minutes = _strict_int(
            raw["min_gap_minutes"], "policy.min_gap_minutes", 0, MAX_MIN_GAP_MINUTES)
    if "max_concurrent_per_resource" in raw:
        policy.max_concurrent_per_resource = _strict_int(
            raw["max_concurrent_per_resource"], "policy.max_concurrent_per_resource", 1, 1000)
    if "max_fires_per_day" in raw:
        policy.max_fires_per_day = _optional_rate(raw["max_fires_per_day"], "policy.max_fires_per_day")
    if "quiet_hours" in raw and raw["quiet_hours"] is not None:
        policy.quiet_hours = _parse_quiet_hours(raw["quiet_hours"], "policy.quiet_hours")
    if "fail_on_dst_skip" in raw:
        policy.fail_on_dst_skip = _strict_bool(raw["fail_on_dst_skip"], "policy.fail_on_dst_skip")
    if "fail_on_never_fires" in raw:
        policy.fail_on_never_fires = _strict_bool(raw["fail_on_never_fires"], "policy.fail_on_never_fires")
    if "max_reported_violations" in raw:
        policy.max_reported_violations = _strict_int(
            raw["max_reported_violations"], "policy.max_reported_violations", 1, 1000)
    return policy


def parse_jobs_document(doc) -> tuple[Policy, list[Job]]:
    if not isinstance(doc, dict):
        raise GateError("jobs file must be a JSON object")
    _reject_unknown(doc, TOP_KEYS, "jobs file")
    if type(doc.get("version")) is not int or doc.get("version") != 1:
        raise GateError('jobs file needs "version": 1 (an integer, not 1.0 or "1")')
    default_tz_name = doc.get("default_timezone", "UTC")
    load_timezone(default_tz_name)  # validate even if every job overrides
    if "policy" in doc and doc["policy"] is None:
        raise GateError("policy must be an object; omit it entirely for defaults")
    policy = parse_policy(doc.get("policy"))
    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise GateError("jobs must be a non-empty list")
    if len(raw_jobs) > MAX_JOBS:
        raise GateError(f"too many jobs: {len(raw_jobs)} > cap {MAX_JOBS}")

    jobs: list[Job] = []
    seen_names: dict[str, str] = {}
    for index, raw in enumerate(raw_jobs):
        where = f"jobs[{index}]"
        if not isinstance(raw, dict):
            raise GateError(f"{where} must be an object")
        _reject_unknown(raw, JOB_KEYS, where)
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise GateError(f"{where}.name must be a non-empty string")
        name = name.strip()
        if len(name) > 100 or any(ord(c) < 32 for c in name):
            raise GateError(f"{where}.name is too long or contains control characters")
        folded = name.casefold()
        if folded in seen_names:
            raise GateError(f"duplicate job name {name!r} (also {seen_names[folded]!r}); names must differ by more than case")
        seen_names[folded] = name
        if "cron" not in raw:
            raise GateError(f"{where} ({name}) is missing cron")
        try:
            expr = parse_cron(raw["cron"])
        except GateError as exc:
            raise GateError(f"{where} ({name}): {exc}")
        tz_name = raw.get("timezone", default_tz_name)
        tz = load_timezone(tz_name)
        duration = _strict_int(
            raw.get("duration_minutes", 1), f"{where}.duration_minutes", 1, MAX_DURATION_MINUTES)
        resource = raw.get("resource")
        if resource is not None:
            if not isinstance(resource, str) or not resource.strip():
                raise GateError(f"{where}.resource must be a non-empty string or null")
            resource = resource.strip()
            if len(resource) > 100 or any(ord(c) < 32 for c in resource):
                raise GateError(f"{where}.resource is too long or contains control characters")
        enabled = _strict_bool(raw.get("enabled", True), f"{where}.enabled")
        # quiet_hours / max_fires_per_day: absent = inherit policy,
        # explicit null = no limit for this job, value = override.
        if "quiet_hours" in raw:
            quiet = None if raw["quiet_hours"] is None else _parse_quiet_hours(
                raw["quiet_hours"], f"{where}.quiet_hours")
        else:
            quiet = policy.quiet_hours
        if "max_fires_per_day" in raw:
            rate = _optional_rate(raw["max_fires_per_day"], f"{where}.max_fires_per_day")
        else:
            rate = policy.max_fires_per_day
        jobs.append(Job(
            name=name, expr=expr, tz=tz, tz_name=str(tz_name).strip(),
            duration_minutes=duration, resource=resource, enabled=enabled,
            quiet_hours=quiet, max_fires_per_day=rate,
        ))
    return policy, jobs


def load_jobs_file(path: str):
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise GateError(f"cannot read jobs file {path}: {exc.strerror or exc}")
    if len(raw) > MAX_FILE_BYTES:
        raise GateError(f"jobs file is {len(raw)} bytes, over the {MAX_FILE_BYTES}-byte cap")

    def no_duplicates(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise GateError(f"duplicate JSON key {key!r} in jobs file")
            obj[key] = value
        return obj

    def no_constants(value):
        raise GateError(f"invalid JSON constant {value} in jobs file")

    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates,
                         parse_constant=no_constants)
    except GateError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateError(f"jobs file is not valid UTF-8 JSON: {exc}")
    return parse_jobs_document(doc)


# --------------------------------------------------------------------------
# Checking
# --------------------------------------------------------------------------

@dataclass
class Interval:
    job: str
    resource: str | None
    start: datetime  # UTC
    end: datetime    # UTC, exclusive
    local: datetime
    dst: str
    in_window: bool


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _concurrency_segments(intervals: list[Interval], limit: int):
    """Segments where more than `limit` intervals run at once.

    Returns (segment_count, peak, sample_segments). A segment is a maximal
    span of constant over-limit concurrency; adjacent over-limit spans are
    merged so one pile-up is one violation, not dozens.
    """
    events = []
    for iv in intervals:
        events.append((iv.start, 1, iv))
        events.append((iv.end, -1, iv))
    # Ends before starts at the same instant: [start, end) intervals that
    # merely touch do not overlap.
    events.sort(key=lambda e: (e[0], e[1]))
    segments = []
    active_count = 0
    active_jobs: dict[str, int] = {}
    peak = 0
    seg_start = None
    seg_jobs: set[str] = set()
    seg_peak = 0
    for when, delta, iv in events:
        active_count += delta
        if delta == 1:
            active_jobs[iv.job] = active_jobs.get(iv.job, 0) + 1
        elif active_jobs[iv.job] == 1:
            del active_jobs[iv.job]
        else:
            active_jobs[iv.job] -= 1
        peak = max(peak, active_count)
        if active_count > limit:
            if seg_start is None:
                seg_start = when
                seg_jobs = set(active_jobs)
                seg_peak = 0
            elif delta == 1:
                seg_jobs.add(iv.job)
            seg_peak = max(seg_peak, active_count)
        elif seg_start is not None:
            segments.append((seg_start, when, sorted(seg_jobs), seg_peak))
            seg_start = None
    if seg_start is not None:  # pragma: no cover - events always drain to 0
        segments.append((seg_start, events[-1][0], sorted(seg_jobs), seg_peak))
    return segments, peak


def run_check(policy: Policy, jobs: list[Job], start_utc: datetime, days: int) -> dict:
    end_utc = start_utc + timedelta(days=days)
    enabled = [j for j in jobs if j.enabled]
    # Look back far enough that a run started before the window (or a gap
    # measured from one) is still seen colliding with the window.
    lookback_minutes = 0
    if enabled:
        lookback_minutes = max(j.duration_minutes for j in enabled) + policy.min_gap_minutes
    search_start = start_utc - timedelta(minutes=lookback_minutes)

    violations: list[dict] = []
    warnings: list[dict] = []
    job_reports = []
    all_intervals: list[Interval] = []
    total_fires = 0

    for job in jobs:
        if not job.enabled:
            job_reports.append({"name": job.name, "enabled": False, "fires_in_window": 0})
            continue
        # Rate limits are counted over full local dates overlapping the
        # window, so generation extends two days each side for such jobs;
        # otherwise a noon-to-noon window would split one day's fires
        # across two dates and undercount both.
        gen_start, gen_end = search_start, end_utc
        if job.max_fires_per_day is not None:
            gen_start = min(gen_start, start_utc - timedelta(days=2))
            gen_end = end_utc + timedelta(days=2)
        fires, skips = occurrences_between(job.expr, job.tz, gen_start, gen_end)
        intervals = []
        for occ in fires:
            iv = Interval(
                job=job.name, resource=job.resource, start=occ.utc,
                end=occ.utc + timedelta(minutes=job.duration_minutes),
                local=occ.local, dst=occ.dst,
                in_window=start_utc <= occ.utc < end_utc,
            )
            intervals.append(iv)
        all_intervals.extend(intervals)
        in_window = [iv for iv in intervals if iv.in_window]
        total_fires += len(in_window)
        if len(all_intervals) > MAX_TOTAL_INTERVALS:
            raise GateError(
                f"more than {MAX_TOTAL_INTERVALS} runs in the horizon; "
                "shorten the horizon instead of trusting a truncated answer")

        # Self-overlap: a job still running when its next fire starts.
        self_segments, _ = _concurrency_segments(intervals, 1)
        for seg_start, seg_end, _jobs, seg_peak in self_segments:
            if seg_end > start_utc and seg_start < end_utc:  # pile-ups touching the window
                violations.append({
                    "type": "self_overlap", "job": job.name,
                    "from_utc": _iso(seg_start), "to_utc": _iso(seg_end),
                    "peak_concurrent_runs": seg_peak,
                })

        # Quiet hours: in-window fires. Rate: full local dates (above).
        per_day: dict[date, int] = {}
        if job.max_fires_per_day is not None:
            first_date = start_utc.astimezone(job.tz).date()
            last_date = (end_utc - timedelta(microseconds=1)).astimezone(job.tz).date()
            for iv in intervals:
                if first_date <= iv.local.date() <= last_date:
                    per_day[iv.local.date()] = per_day.get(iv.local.date(), 0) + 1
        for iv in in_window:
            if job.quiet_hours is not None and job.quiet_hours.contains(iv.local):
                violations.append({
                    "type": "quiet_hours", "job": job.name,
                    "fire_utc": _iso(iv.start),
                    "fire_local": iv.local.isoformat(),
                    "timezone": job.tz_name,
                })
        if job.max_fires_per_day is not None:
            for day in sorted(per_day):
                if per_day[day] > job.max_fires_per_day:
                    violations.append({
                        "type": "max_fires_per_day", "job": job.name,
                        "local_date": day.isoformat(), "timezone": job.tz_name,
                        "fires": per_day[day], "limit": job.max_fires_per_day,
                    })

        # DST findings, in-window only.
        for skip in skips:
            if start_utc <= skip.nominal_utc < end_utc:
                entry = {
                    "type": "dst_skipped", "job": job.name,
                    "intended_local": skip.wall.isoformat(), "timezone": job.tz_name,
                }
                (violations if policy.fail_on_dst_skip else warnings).append(entry)
        for iv in in_window:
            if iv.dst == "ambiguous":
                warnings.append({
                    "type": "dst_ambiguous", "job": job.name,
                    "fire_utc": _iso(iv.start), "fire_local": iv.local.isoformat(),
                    "timezone": job.tz_name,
                    "note": "wall time occurs twice; fires once, at the first occurrence",
                })

        if not in_window:
            entry = {"type": "never_fires", "job": job.name,
                     "cron": job.expr.text, "timezone": job.tz_name,
                     "horizon_days": days}
            (violations if policy.fail_on_never_fires else warnings).append(entry)

        job_reports.append({
            "name": job.name, "enabled": True, "cron": job.expr.text,
            "timezone": job.tz_name, "resource": job.resource,
            "duration_minutes": job.duration_minutes,
            "fires_in_window": len(in_window),
            "first_fire_utc": _iso(in_window[0].start) if in_window else None,
            "last_fire_utc": _iso(in_window[-1].start) if in_window else None,
        })

    # Shared-resource concurrency and minimum gap.
    groups: dict[str, list[Interval]] = {}
    display: dict[str, str] = {}
    for iv in all_intervals:
        if iv.resource is not None:
            key = iv.resource.casefold()
            groups.setdefault(key, []).append(iv)
            display.setdefault(key, iv.resource)
    for key in sorted(groups):
        intervals = sorted(groups[key], key=lambda iv: (iv.start, iv.job))
        segments, _peak = _concurrency_segments(intervals, policy.max_concurrent_per_resource)
        for seg_start, seg_end, seg_jobs, seg_peak in segments:
            if len(seg_jobs) < 2:
                continue  # pure self-overlap already reported per job
            if seg_end <= start_utc or seg_start >= end_utc:
                continue
            violations.append({
                "type": "resource_concurrency", "resource": display[key],
                "from_utc": _iso(seg_start), "to_utc": _iso(seg_end),
                "jobs": seg_jobs, "peak_concurrent_runs": seg_peak,
                "limit": policy.max_concurrent_per_resource,
            })
        if policy.min_gap_minutes > 0:
            # For each start, the binding predecessor is the earlier-starting
            # run of a *different* job with the latest end -- including one
            # still running, whose gap is negative. Overlapping a different
            # job therefore always violates a positive min_gap, even when
            # max_concurrent_per_resource would allow the overlap itself:
            # "quiet time between runs" means no overlap either. Keep the
            # best two distinct jobs by end so the same-job case is covered.
            best: list[Interval] = []
            for nxt in intervals:
                prev = next((b for b in best if b.job != nxt.job), None)
                if prev is not None:
                    gap = (nxt.start - prev.end).total_seconds() / 60
                    if gap < policy.min_gap_minutes and start_utc <= nxt.start < end_utc:
                        violations.append({
                            "type": "min_gap", "resource": display[key],
                            "earlier_job": prev.job, "later_job": nxt.job,
                            "gap_minutes": gap,
                            "required_minutes": policy.min_gap_minutes,
                            "next_start_utc": _iso(nxt.start),
                        })
                best = [b for b in best if b.job != nxt.job] + [nxt]
                best.sort(key=lambda b: b.end, reverse=True)
                best = best[:2]

    def sort_key(entry):
        return (entry["type"], json.dumps(entry, sort_keys=True))

    violations.sort(key=sort_key)
    warnings.sort(key=sort_key)
    cap = policy.max_reported_violations
    verdict = "FAIL" if violations else ("PASS_WITH_WARNINGS" if warnings else "PASS")
    return {
        "verdict": verdict,
        "window": {"from_utc": _iso(start_utc), "to_utc": _iso(end_utc), "days": days},
        "jobs_total": len(jobs),
        "jobs_enabled": len(enabled),
        "jobs_disabled": len(jobs) - len(enabled),
        "fires_in_window": total_fires,
        "resource_groups": len(groups),
        "violations_total": len(violations),
        "violations_reported": min(len(violations), cap),
        "violations_truncated": len(violations) > cap,
        "violations": violations[:cap],
        "warnings_total": len(warnings),
        "warnings_reported": min(len(warnings), cap),
        "warnings_truncated": len(warnings) > cap,
        "warnings": warnings[:cap],
        "jobs": job_reports,
    }


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_next(args) -> tuple[int, dict]:
    expr = parse_cron(args.expression)
    tz = load_timezone(args.timezone)
    start = parse_instant(args.from_, "--from")
    # Strictly after --from unless --inclusive.
    search_start = start if args.inclusive else start + timedelta(microseconds=1)
    end = search_start + timedelta(days=NEXT_SEARCH_DAYS)
    # Search in growing chunks so a dense expression (every minute) finds
    # its next fires immediately instead of scanning five years, while a
    # sparse one (Feb 29) still searches the full window.
    fires: list[Occurrence] = []
    skips: list[Skipped] = []
    cursor = search_start
    chunk_days = 2
    while cursor < end and len(fires) < args.count:
        chunk_end = min(end, cursor + timedelta(days=chunk_days))
        chunk_fires, chunk_skips = occurrences_between(expr, tz, cursor, chunk_end)
        fires.extend(chunk_fires)
        skips.extend(chunk_skips)
        cursor = chunk_end
        chunk_days *= 2
    chosen = fires[: args.count]
    horizon_end = chosen[-1].utc if chosen else end
    tz_name = args.timezone.strip()
    report = {
        "expression": expr.text,
        "timezone": tz_name,
        "from_utc": _iso(start),
        "inclusive": args.inclusive,
        "requested": args.count,
        "found": len(chosen),
        "fires": [
            {"utc": _iso(o.utc), "local": o.local.isoformat(), "dst": o.dst}
            for o in chosen
        ],
        "dst_skipped_before_last_fire": [
            {"intended_local": s.wall.isoformat(), "timezone": tz_name}
            for s in skips if s.nominal_utc <= horizon_end
        ],
    }
    if not chosen:
        report["verdict"] = "FAIL"
        report["note"] = f"no fire in the next {NEXT_SEARCH_DAYS} days; the expression may be impossible (e.g. April 31)"
        return 3, report
    # A DST skip or ambiguity on the way to the returned fires is a
    # warning (exit 2), exactly as in check: a CI gate on `next` must not
    # ship silently past a vanished or doubled wall time.
    if (len(chosen) < args.count
            or report["dst_skipped_before_last_fire"]
            or any(o.dst == "ambiguous" for o in chosen)):
        report["verdict"] = "PASS_WITH_WARNINGS"
        return 2, report
    report["verdict"] = "PASS"
    return 0, report


def cmd_explain(args) -> tuple[int, dict]:
    expr = parse_cron(args.expression)
    report = {
        "expression": expr.text,
        "minutes": sorted(expr.minutes),
        "hours": sorted(expr.hours),
        "day_of_month": sorted(expr.dom),
        "months": sorted(expr.months),
        "day_of_week": sorted(expr.dow),
        "day_rule": (
            "both day fields must match (a star field is present)"
            if (expr.dom_star or expr.dow_star)
            else "either day field matching is enough (both restricted: day-of-month OR day-of-week)"
        ),
        "verdict": "PASS",
    }
    return 0, report


def cmd_check(args) -> tuple[int, dict]:
    policy, jobs = load_jobs_file(args.jobs)
    start = parse_instant(args.from_, "--from")
    if not 1 <= args.days <= MAX_HORIZON_DAYS:
        raise GateError(f"--days must be between 1 and {MAX_HORIZON_DAYS}")
    report = run_check(policy, jobs, start, args.days)
    return {"PASS": 0, "PASS_WITH_WARNINGS": 2, "FAIL": 3}[report["verdict"]], report


def print_human(command: str, report: dict):
    print(f"verdict: {report['verdict']}")
    if command == "next":
        print(f"{report['expression']}  [{report['timezone']}]  "
              f"found {report['found']}/{report['requested']}")
        for fire in report["fires"]:
            flag = "  (ambiguous wall time, first occurrence)" if fire["dst"] == "ambiguous" else ""
            print(f"  {fire['utc']}  local {fire['local']}{flag}")
        for skip in report["dst_skipped_before_last_fire"]:
            print(f"  SKIPPED by DST gap: intended local {skip['intended_local']} [{skip['timezone']}]")
        if "note" in report:
            print(report["note"])
    elif command == "explain":
        for key in ("expression", "minutes", "hours", "day_of_month", "months", "day_of_week", "day_rule"):
            print(f"{key}: {report[key]}")
    elif command == "check":
        w = report["window"]
        print(f"window {w['from_utc']} .. {w['to_utc']} ({w['days']} days)")
        print(f"jobs {report['jobs_enabled']} enabled / {report['jobs_total']} total, "
              f"{report['fires_in_window']} fires in window, "
              f"{report['resource_groups']} shared resource group(s)")
        for job in report["jobs"]:
            if job["enabled"]:
                print(f"  {job['name']}: {job['fires_in_window']} fires "
                      f"({job['cron']} [{job['timezone']}])")
            else:
                print(f"  {job['name']}: disabled")
        for label in ("violations", "warnings"):
            total = report[f"{label}_total"]
            if total:
                print(f"{label}: {total} total, showing {report[f'{label}_reported']}"
                      + (" (truncated)" if report[f"{label}_truncated"] else ""))
                for entry in report[label]:
                    print(f"  {json.dumps(entry, sort_keys=True)}")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # CLI misuse is a gate error (1), never confused with warnings (2).
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(1)


def main(argv=None) -> int:
    parser = Parser(description="Cron Collision & DST Guard (offline, read-only)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_next = sub.add_parser("next", help="next fire times for one expression")
    p_next.add_argument("expression")
    p_next.add_argument("--timezone", default="UTC")
    p_next.add_argument("--from", dest="from_", required=True,
                        help="ISO-8601 instant with offset, e.g. 2026-03-01T00:00:00Z")
    p_next.add_argument("--count", type=int, default=5)
    p_next.add_argument("--inclusive", action="store_true",
                        help="include a fire exactly at --from (default: strictly after)")
    p_next.add_argument("--json", action="store_true")

    p_explain = sub.add_parser("explain", help="break an expression into its field sets")
    p_explain.add_argument("expression")
    p_explain.add_argument("--json", action="store_true")

    p_check = sub.add_parser("check", help="check a jobs file for collisions and policy violations")
    p_check.add_argument("jobs", help="path to jobs JSON file")
    p_check.add_argument("--from", dest="from_", required=True,
                         help="ISO-8601 instant with offset, e.g. 2026-03-01T00:00:00Z")
    p_check.add_argument("--days", type=int, default=30)
    p_check.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "next":
            if not 1 <= args.count <= 1000:
                raise GateError("--count must be between 1 and 1000")
            code, report = cmd_next(args)
        elif args.command == "explain":
            code, report = cmd_explain(args)
        else:
            code, report = cmd_check(args)
    except GateError as exc:
        print(f"gate error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_human(args.command, report)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except BrokenPipeError:
            pass
        sys.exit(1)
