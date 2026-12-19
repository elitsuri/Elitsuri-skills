#!/usr/bin/env python3
"""SLA / SLO error-budget guard.

Offline, read-only. Reads one JSON document describing services, their SLO
targets, observed good/bad event counts, burn-rate windows, and any planned
release, then decides whether the error budget still allows shipping.

Exit codes: 0 = PASS, 2 = PASS_WITH_WARNINGS, 3 = FAIL (breaking findings),
1 = the gate itself failed (malformed input) -- fail closed, never a pass.

No network, no API keys, no file writes. Owner fields are team aliases;
email-shaped owners are rejected so reports stay free of personal data.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

MAX_INPUT_BYTES = 5_000_000
MAX_SERVICES = 500
MAX_EVENTS = 10**15
SECRET_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|private[_-]?key|credential|auth[_-]?key)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

POLICY_DEFAULTS = {
    "min_events_for_verdict": 1000,
    "freeze_remaining_percent": 10.0,
    "warn_remaining_percent": 25.0,
    "page_burn_rate": 14.4,
    "slow_page_burn_rate": 6.0,
    "ticket_burn_rate": 3.0,
    "slow_ticket_burn_rate": 1.0,
    "max_exclusion_percent_of_bad": 20.0,
    "max_data_age_hours": 24.0,
    "confidence_z": 1.96,
    "override_max_days": 7,
    "min_window_events": 100,
}
# (code, severity, long_minutes, short_minutes, policy threshold key)
ALERT_RULES = [
    ("page-fast-burn", "breaking", 60, 5, "page_burn_rate"),
    ("page-slow-burn", "breaking", 360, 30, "slow_page_burn_rate"),
    ("ticket-fast-burn", "warning", 1440, 120, "ticket_burn_rate"),
    ("ticket-slow-burn", "warning", 4320, 360, "slow_ticket_burn_rate"),
]
TIERS = ("critical", "standard", "internal")
RISKS = ("low", "medium", "high")
SLO_WEAK_FLOOR = {"critical": 99.5, "standard": 99.0, "internal": 95.0}


class InputError(Exception):
    """Malformed input: the gate fails closed with exit 1."""


# ---------------------------------------------------------------- validation

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


_CONFUSABLES = str.maketrans({
    # Cyrillic / Greek lookalikes of Latin letters, for approver identity
    # comparison only: "p\u0430yments" must not pose as a different team.
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0445": "x", "\u0443": "y", "\u0456": "i",
    "\u0458": "j", "\u0455": "s", "\u04bb": "h", "\u043a": "k",
    "\u043c": "m", "\u043d": "h", "\u0442": "t", "\u0432": "b",
    "\u03b1": "a", "\u03b5": "e", "\u03bf": "o", "\u03c1": "p",
    "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "\u03ba": "k",
    "\u03bd": "v", "\u03bc": "u", "\u0454": "e",
    "\u0251": "a", "\u0261": "g", "\u2010": "-", "\u2011": "-",
    "\u2012": "-", "\u2013": "-", "\u2014": "-", "_": "-",
})


def _norm(text):
    # NFKC folds fullwidth forms; stripping format (Cf) and combining
    # marks (Mn/Me: variation selectors, combining grapheme joiner,
    # stray accents) plus confusable folding means invisible or lookalike
    # variants of the owner's alias cannot pose as a different approver.
    cleaned = "".join(
        c for c in unicodedata.normalize("NFKC", text)
        if unicodedata.category(c) not in ("Cf", "Mn", "Me"))
    folded = cleaned.casefold().translate(_CONFUSABLES)
    # Separator variants of the same alias are the same approver:
    # "payments team", "payments.team", "payments--team" == "payments-team".
    return re.sub(r"[\s._-]+", "-", folded).strip("-")


def _check_secret_keys(node, path="$"):
    if isinstance(node, dict):
        for key, value in node.items():
            if SECRET_KEY_RE.search(str(key)):
                raise InputError(
                    f"{path}.{key}: secret-like key is not allowed in this file; "
                    "keep credentials out of SLO exports")
            _check_secret_keys(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _check_secret_keys(value, f"{path}[{i}]")


def _keys(obj, required, optional, path):
    if not isinstance(obj, dict):
        raise InputError(f"{path}: must be an object")
    unknown = sorted(set(obj) - set(required) - set(optional))
    if unknown:
        raise InputError(f"{path}: unknown key(s): {', '.join(unknown)}")
    missing = [k for k in required if k not in obj]
    if missing:
        raise InputError(f"{path}: missing required key(s): {', '.join(missing)}")


def _clean_str(value, path, max_len=120):
    if not isinstance(value, str):
        raise InputError(f"{path}: must be a string")
    text = unicodedata.normalize("NFC", value).strip()
    if not text:
        raise InputError(f"{path}: must not be empty")
    if len(text) > max_len:
        raise InputError(f"{path}: longer than {max_len} characters")
    if any(ord(c) < 32 or ord(c) == 127
           or unicodedata.category(c).startswith("C") for c in text) \
            or "|" in text:
        raise InputError(f"{path}: control/format characters and '|' are "
                         "not allowed")
    return text


def _int_range(value, path, lo, hi):
    if not _is_int(value):
        raise InputError(f"{path}: must be an integer")
    if not lo <= value <= hi:
        raise InputError(f"{path}: must be between {lo} and {hi}, got {value}")
    return value


def _num_range(value, path, lo, hi, lo_exclusive=False, hi_exclusive=False):
    if not _is_num(value):
        raise InputError(f"{path}: must be a finite number")
    v = float(value)
    if (v <= lo if lo_exclusive else v < lo) or (v >= hi if hi_exclusive else v > hi):
        raise InputError(f"{path}: out of range ({lo}, {hi}), got {value}")
    return v


def parse_dt(value, path):
    if not isinstance(value, str):
        raise InputError(f"{path}: must be an ISO-8601 timestamp string")
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
    except ValueError:
        raise InputError(f"{path}: not a valid ISO-8601 timestamp: {value!r}")
    if dt.tzinfo is None:
        raise InputError(f"{path}: timestamp must carry a timezone offset")
    return dt.astimezone(timezone.utc)


def load_document(raw):
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError(f"input larger than {MAX_INPUT_BYTES} bytes")

    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise InputError(f"duplicate JSON key: {k!r}")
            obj[k] = v
        return obj

    def no_constants(name):
        raise InputError(f"non-finite JSON constant not allowed: {name}")

    try:
        doc = json.loads(raw, object_pairs_hook=no_dupes,
                         parse_constant=no_constants)
    except InputError:
        raise
    except (ValueError, UnicodeDecodeError) as exc:
        raise InputError(f"invalid JSON: {exc}")
    if not isinstance(doc, dict):
        raise InputError("$: top level must be an object")
    _check_secret_keys(doc)
    return doc


def validate_policy(raw):
    policy = dict(POLICY_DEFAULTS)
    if raw is None:
        return policy
    _keys(raw, [], list(POLICY_DEFAULTS), "$.policy")
    int_fields = {"min_events_for_verdict": (1, 10_000_000),
                  "override_max_days": (1, 30),
                  "min_window_events": (1, 10_000_000)}
    num_fields = {
        "freeze_remaining_percent": (0.0, 100.0),
        "warn_remaining_percent": (0.0, 100.0),
        "page_burn_rate": (0.1, 100.0),
        "slow_page_burn_rate": (0.1, 100.0),
        "ticket_burn_rate": (0.1, 100.0),
        "slow_ticket_burn_rate": (0.1, 100.0),
        "max_exclusion_percent_of_bad": (0.0, 100.0),
        "max_data_age_hours": (0.0, 8760.0),
        "confidence_z": (0.5, 4.0),
    }
    for key, value in raw.items():
        if key in int_fields:
            lo, hi = int_fields[key]
            policy[key] = _int_range(value, f"$.policy.{key}", lo, hi)
        else:
            lo, hi = num_fields[key]
            policy[key] = _num_range(value, f"$.policy.{key}", lo, hi)
    if policy["warn_remaining_percent"] < policy["freeze_remaining_percent"]:
        raise InputError("$.policy: warn_remaining_percent must be >= "
                         "freeze_remaining_percent")
    ladder = [policy[k] for k in ("page_burn_rate", "slow_page_burn_rate",
                                  "ticket_burn_rate", "slow_ticket_burn_rate")]
    if ladder != sorted(ladder, reverse=True):
        raise InputError("$.policy: burn thresholds must descend "
                         "page >= slow_page >= ticket >= slow_ticket")
    return policy


def validate_service(raw, idx, as_of):
    path = f"$.services[{idx}]"
    _keys(raw,
          ["name", "owner", "tier", "slo_target_percent", "window_days",
           "elapsed_days", "total_events", "bad_events"],
          ["forecast_events_per_day", "data_updated_at", "windows",
           "release", "exclusions"],
          path)
    svc = {}
    svc["name"] = _clean_str(raw["name"], f"{path}.name", 80)
    if "@" in svc["name"]:
        raise InputError(f"{path}.name: use a service name, not an email address")
    svc["owner"] = _clean_str(raw["owner"], f"{path}.owner", 80)
    if EMAIL_RE.match(svc["owner"]) or "@" in svc["owner"]:
        raise InputError(f"{path}.owner: use a team alias, not an email address")
    if raw["tier"] not in TIERS:
        raise InputError(f"{path}.tier: must be one of {', '.join(TIERS)}")
    svc["tier"] = raw["tier"]
    svc["slo_target_percent"] = _num_range(
        raw["slo_target_percent"], f"{path}.slo_target_percent",
        0.0, 100.0, lo_exclusive=True, hi_exclusive=True)
    svc["window_days"] = _int_range(raw["window_days"], f"{path}.window_days", 1, 366)
    svc["elapsed_days"] = _num_range(raw["elapsed_days"], f"{path}.elapsed_days",
                                     0.0, float(svc["window_days"]))
    svc["total_events"] = _int_range(raw["total_events"], f"{path}.total_events",
                                     0, MAX_EVENTS)
    svc["bad_events"] = _int_range(raw["bad_events"], f"{path}.bad_events",
                                   0, MAX_EVENTS)
    if svc["bad_events"] > svc["total_events"]:
        raise InputError(f"{path}: bad_events exceeds total_events")
    if svc["elapsed_days"] == 0 and svc["total_events"] > 0:
        raise InputError(f"{path}: total_events > 0 with elapsed_days = 0 "
                         "is inconsistent; events need elapsed time")
    if "forecast_events_per_day" in raw:
        svc["forecast_events_per_day"] = _num_range(
            raw["forecast_events_per_day"], f"{path}.forecast_events_per_day",
            0.0, float(MAX_EVENTS))
        svc["forecast_source"] = "provided"
    elif svc["elapsed_days"] > 0:
        svc["forecast_events_per_day"] = svc["total_events"] / svc["elapsed_days"]
        svc["forecast_source"] = "derived-from-elapsed"
    else:
        svc["forecast_events_per_day"] = 0.0
        svc["forecast_source"] = "unknown"
    svc["data_updated_at"] = None
    if "data_updated_at" in raw:
        svc["data_updated_at"] = parse_dt(raw["data_updated_at"],
                                          f"{path}.data_updated_at")
        if svc["data_updated_at"] > as_of + timedelta(minutes=5):
            raise InputError(f"{path}.data_updated_at: more than 5 minutes "
                             "after as_of (clock skew or future data)")
    svc["windows"] = _validate_windows(raw.get("windows", []), path, svc)
    svc["release"] = _validate_release(raw.get("release"), path)
    svc["exclusions"] = _validate_exclusions(raw.get("exclusions"), path, svc)
    return svc


def _validate_windows(raw, path, svc):
    if not isinstance(raw, list):
        raise InputError(f"{path}.windows: must be an array")
    if len(raw) > 64:
        raise InputError(f"{path}.windows: at most 64 windows")
    seen = {}
    for i, item in enumerate(raw):
        wp = f"{path}.windows[{i}]"
        _keys(item, ["window_minutes", "total_events", "bad_events"], [], wp)
        minutes = _int_range(item["window_minutes"], f"{wp}.window_minutes",
                             1, 366 * 24 * 60)
        if minutes in seen:
            raise InputError(f"{wp}: duplicate window_minutes {minutes}")
        total = _int_range(item["total_events"], f"{wp}.total_events", 0, MAX_EVENTS)
        bad = _int_range(item["bad_events"], f"{wp}.bad_events", 0, MAX_EVENTS)
        if bad > total:
            raise InputError(f"{wp}: bad_events exceeds total_events")
        # A window fully inside the elapsed period cannot contain more
        # events than the whole period reports.
        if minutes <= svc["elapsed_days"] * 24 * 60:
            if (total > svc["total_events"] or bad > svc["bad_events"]
                    or total - bad > svc["total_events"] - svc["bad_events"]):
                raise InputError(
                    f"{wp}: window inside the elapsed period reports more "
                    "events than the service total; counts are inconsistent")
        seen[minutes] = {"window_minutes": minutes, "total_events": total,
                         "bad_events": bad}
    # Trailing windows ending at the same instant nest: a shorter window
    # can never contain more events (total or bad) than a longer one.
    ordered = [seen[m] for m in sorted(seen)]
    for shorter, longer in zip(ordered, ordered[1:]):
        if (shorter["total_events"] > longer["total_events"]
                or shorter["bad_events"] > longer["bad_events"]
                or shorter["total_events"] - shorter["bad_events"]
                > longer["total_events"] - longer["bad_events"]):
            raise InputError(
                f"{path}.windows: {shorter['window_minutes']}m window "
                f"reports more events than the enclosing "
                f"{longer['window_minutes']}m window; counts are inconsistent")
    return seen


def _validate_release(raw, path):
    if raw is None:
        return {"planned": False, "risk": None, "freeze_override": None}
    _keys(raw, ["planned"], ["risk", "freeze_override"], f"{path}.release")
    if not isinstance(raw["planned"], bool):
        raise InputError(f"{path}.release.planned: must be a boolean")
    risk = raw.get("risk", "medium" if raw["planned"] else None)
    if "risk" in raw and raw["risk"] not in RISKS:
        raise InputError(f"{path}.release.risk: must be one of "
                         f"{', '.join(RISKS)}")
    if risk is not None and risk not in RISKS:
        raise InputError(f"{path}.release.risk: must be one of {', '.join(RISKS)}")
    override = raw.get("freeze_override")
    if override is not None:
        if not raw["planned"]:
            raise InputError(f"{path}.release.freeze_override: override without "
                             "a planned release is meaningless; remove it")
        _keys(override, ["approved_by", "reason", "expires_at"], [],
              f"{path}.release.freeze_override")
        override = {
            "approved_by": _clean_str(override["approved_by"],
                                      f"{path}.release.freeze_override.approved_by", 80),
            "reason": _clean_str(override["reason"],
                                 f"{path}.release.freeze_override.reason", 500),
            "expires_at": parse_dt(override["expires_at"],
                                   f"{path}.release.freeze_override.expires_at"),
        }
        if "@" in override["approved_by"]:
            raise InputError(f"{path}.release.freeze_override.approved_by: "
                             "use a team alias, not an email address")
    return {"planned": raw["planned"], "risk": risk, "freeze_override": override}


def _validate_exclusions(raw, path, svc):
    if raw is None:
        return {"excluded_bad_events": 0, "reason": None, "approved_by": None}
    _keys(raw, ["excluded_bad_events", "reason", "approved_by"], [],
          f"{path}.exclusions")
    excluded = _int_range(raw["excluded_bad_events"],
                          f"{path}.exclusions.excluded_bad_events", 0, MAX_EVENTS)
    if excluded > svc["bad_events"]:
        raise InputError(f"{path}.exclusions: excluded_bad_events exceeds bad_events")
    reason = _clean_str(raw["reason"], f"{path}.exclusions.reason", 500)
    approver = _clean_str(raw["approved_by"], f"{path}.exclusions.approved_by", 80)
    if "@" in approver:
        raise InputError(f"{path}.exclusions.approved_by: use a team alias, "
                         "not an email address")
    if excluded > 0:
        if len(reason) < 10 or len(reason.split()) < 3:
            raise InputError(f"{path}.exclusions.reason: a justification of "
                             "at least 10 characters and 3 words is required "
                             "to exclude bad events")
        if _norm(approver) == _norm(svc["owner"]):
            raise InputError(f"{path}.exclusions.approved_by: the owner cannot "
                             "approve their own exclusions")
    return {"excluded_bad_events": excluded, "reason": reason,
            "approved_by": approver}


def validate_document(doc):
    _keys(doc, ["as_of", "services"], ["policy"], "$")
    as_of = parse_dt(doc["as_of"], "$.as_of")
    policy = validate_policy(doc.get("policy"))
    raw_services = doc["services"]
    if not isinstance(raw_services, list) or not raw_services:
        raise InputError("$.services: must be a non-empty array")
    if len(raw_services) > MAX_SERVICES:
        raise InputError(f"$.services: at most {MAX_SERVICES} services")
    services = []
    seen = {}
    for i, raw in enumerate(raw_services):
        svc = validate_service(raw, i, as_of)
        key = _norm(svc["name"])
        if key in seen:
            raise InputError(f"$.services[{i}].name: duplicate service name "
                             f"{svc['name']!r} (matches services[{seen[key]}] "
                             "after normalization)")
        seen[key] = i
        services.append(svc)
    return as_of, policy, services


# ------------------------------------------------------------------- scoring

def _finding(severity, code, service, message, details=None):
    return {"severity": severity, "code": code, "service": service,
            "message": message, "details": details or {}}


def wilson_upper(bad, total, z):
    """Wilson score upper bound for the true bad-event rate."""
    if total == 0:
        return None
    p = bad / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    margin = (z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
              / denom)
    return min(1.0, centre + margin)


def wilson_lower(bad, total, z):
    """Wilson score lower bound for the true bad-event rate."""
    if total == 0:
        return None
    p = bad / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    margin = (z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
              / denom)
    return max(0.0, centre - margin)


def policy_weakening_findings(policy):
    """Any loosening versus the shipped defaults is reported. Tightening
    is silent; there is no invisible middle band just under a threshold."""
    d = POLICY_DEFAULTS
    checks = [
        (policy["min_events_for_verdict"] < d["min_events_for_verdict"],
         f"min_events_for_verdict={policy['min_events_for_verdict']} is below "
         f"the {d['min_events_for_verdict']} default; smaller samples can pass"),
        (policy["freeze_remaining_percent"] < d["freeze_remaining_percent"],
         f"freeze_remaining_percent={policy['freeze_remaining_percent']} is "
         f"below the {d['freeze_remaining_percent']} default; releases freeze later"),
        (policy["warn_remaining_percent"] < d["warn_remaining_percent"],
         f"warn_remaining_percent={policy['warn_remaining_percent']} is below "
         f"the {d['warn_remaining_percent']} default; low budget warns later"),
        (policy["page_burn_rate"] > d["page_burn_rate"],
         f"page_burn_rate={policy['page_burn_rate']} is above the 14.4 default"),
        (policy["slow_page_burn_rate"] > d["slow_page_burn_rate"],
         f"slow_page_burn_rate={policy['slow_page_burn_rate']} is above the 6 default"),
        (policy["ticket_burn_rate"] > d["ticket_burn_rate"],
         f"ticket_burn_rate={policy['ticket_burn_rate']} is above the 3 default"),
        (policy["slow_ticket_burn_rate"] > d["slow_ticket_burn_rate"],
         f"slow_ticket_burn_rate={policy['slow_ticket_burn_rate']} is above the 1 default"),
        (policy["max_exclusion_percent_of_bad"] > d["max_exclusion_percent_of_bad"],
         f"max_exclusion_percent_of_bad={policy['max_exclusion_percent_of_bad']} "
         f"is above the {d['max_exclusion_percent_of_bad']} default; more bad "
         "events can be excluded"),
        (policy["max_data_age_hours"] > d["max_data_age_hours"],
         f"max_data_age_hours={policy['max_data_age_hours']} is above the "
         f"{d['max_data_age_hours']} default; older data is accepted"),
        (policy["confidence_z"] < d["confidence_z"],
         f"confidence_z={policy['confidence_z']} is below the {d['confidence_z']} "
         "default; the statistical bound is weaker"),
        (policy["override_max_days"] > d["override_max_days"],
         f"override_max_days={policy['override_max_days']} is above the "
         f"{d['override_max_days']} default; freeze overrides live longer"),
        (policy["min_window_events"] != d["min_window_events"],
         f"min_window_events={policy['min_window_events']} differs from the "
         f"{d['min_window_events']} default; lower lets near-empty windows "
         "clear a burn alert, higher blinds alert pairs entirely"),
    ]
    return [_finding("warning", "policy-weakened", None, msg)
            for weakened, msg in checks if weakened]


def evaluate_service(svc, policy, as_of, now=None):
    name = svc["name"]
    findings = []
    allowed_rate = 1.0 - svc["slo_target_percent"] / 100.0
    total = svc["total_events"]
    raw_bad = svc["bad_events"]
    excluded = svc["exclusions"]["excluded_bad_events"]
    effective_bad = raw_bad - excluded
    remaining_days = svc["window_days"] - svc["elapsed_days"]

    metrics = {
        "name": name, "owner": svc["owner"], "tier": svc["tier"],
        "slo_target_percent": svc["slo_target_percent"],
        "allowed_bad_rate_percent": round(allowed_rate * 100, 6),
        "window_days": svc["window_days"],
        "elapsed_days": svc["elapsed_days"],
        "remaining_days": round(remaining_days, 6),
        "total_events": total, "bad_events": raw_bad,
        "excluded_bad_events": excluded, "effective_bad_events": effective_bad,
        "forecast_events_per_day": round(svc["forecast_events_per_day"], 3),
        "forecast_source": svc["forecast_source"],
        "release_planned": svc["release"]["planned"],
        "release_risk": svc["release"]["risk"],
    }

    if svc["slo_target_percent"] < SLO_WEAK_FLOOR[svc["tier"]]:
        findings.append(_finding(
            "warning", "slo-target-weak", name,
            f"SLO target {svc['slo_target_percent']}% is below the "
            f"{SLO_WEAK_FLOOR[svc['tier']]}% floor expected for a "
            f"{svc['tier']} service"))

    # Exclusions: transparent, capped, never silent.
    if excluded > 0:
        pct = excluded / raw_bad * 100 if raw_bad else 0.0
        metrics["excluded_percent_of_bad"] = round(pct, 4)
        if pct > policy["max_exclusion_percent_of_bad"]:
            findings.append(_finding(
                "breaking", "exclusion-cap-exceeded", name,
                f"excluded {excluded} of {raw_bad} bad events ({pct:.1f}%), "
                f"above the {policy['max_exclusion_percent_of_bad']}% cap; "
                "the budget verdict cannot trust these exclusions"))
        else:
            findings.append(_finding(
                "warning", "exclusion-applied", name,
                f"{excluded} of {raw_bad} bad events ({pct:.1f}%) excluded "
                f"with approval; raw counts are still reported"))

    # Data freshness.
    stale = False
    if svc["data_updated_at"] is not None:
        reference = max(as_of, now) if now is not None else as_of
        age_hours = (reference - svc["data_updated_at"]).total_seconds() / 3600
        metrics["data_age_hours"] = round(age_hours, 3)
        if age_hours > policy["max_data_age_hours"]:
            stale = True
            findings.append(_finding(
                "breaking" if svc["tier"] == "critical" else "warning",
                "stale-data", name,
                f"data is {age_hours:.1f}h old, beyond the "
                f"{policy['max_data_age_hours']}h freshness limit"))
    else:
        findings.append(_finding(
            "warning", "data-freshness-unknown", name,
            "no data_updated_at; freshness cannot be verified, and a "
            "planned release cannot ship on unverifiable freshness"))

    insufficient = total < policy["min_events_for_verdict"]
    if insufficient:
        findings.append(_finding(
            "breaking", "insufficient-data", name,
            f"only {total} events observed, below the "
            f"{policy['min_events_for_verdict']} minimum for a verdict; "
            "a quiet service is not a healthy service"))

    page_alert = False
    ticket_alert = False
    window_burns = {}
    for minutes, win in sorted(svc["windows"].items()):
        if win["total_events"] > 0:
            window_burns[minutes] = (win["bad_events"] / win["total_events"]) / allowed_rate
    metrics["window_burn_rates"] = {str(k): round(v, 4)
                                    for k, v in window_burns.items()}

    # A pair is only usable when both windows are reported AND each has
    # enough traffic to mean anything. A near-empty short window must not
    # silently clear a hot long window.
    complete_rules = set()
    blind_rules = []
    for code, severity, long_m, short_m, threshold_key in ALERT_RULES:
        threshold = policy[threshold_key]
        pair = [svc["windows"].get(long_m), svc["windows"].get(short_m)]
        if all(w is not None for w in pair) and all(
                w["total_events"] >= policy["min_window_events"] for w in pair):
            complete_rules.add(code)
            long_burn, short_burn = window_burns[long_m], window_burns[short_m]
            if long_burn >= threshold and short_burn >= threshold:
                if severity == "breaking":
                    page_alert = True
                else:
                    ticket_alert = True
                findings.append(_finding(
                    severity, code, name,
                    f"burn rate {long_burn:.2f}x over {long_m}m and "
                    f"{short_burn:.2f}x over {short_m}m, both at or above "
                    f"the {threshold}x threshold",
                    {"long_burn": round(long_burn, 4),
                     "short_burn": round(short_burn, 4),
                     "threshold": threshold}))
            continue
        blind_rules.append(code)
        # A window is hot evidence when it has enough traffic and burns
        # past the threshold, OR when it is small but unambiguous: at
        # least 10 bad events and a Wilson lower-bound burn still past
        # the threshold (99 bad of 99 is an outage, not noise; 1 of 1
        # is not evidence).
        present_burns = []
        for m in (long_m, short_m):
            win = svc["windows"].get(m)
            if win is None or win["total_events"] == 0:
                continue
            if win["total_events"] >= policy["min_window_events"]:
                if window_burns[m] >= threshold:
                    present_burns.append(window_burns[m])
            elif win["bad_events"] >= 10:
                lower_burn = (wilson_lower(win["bad_events"],
                                           win["total_events"],
                                           policy["confidence_z"])
                              / allowed_rate)
                if lower_burn >= threshold:
                    present_burns.append(window_burns[m])
        if present_burns:
            findings.append(_finding(
                "warning", "alert-pair-incomplete", name,
                f"{code}: a reported window burns at "
                f"{max(present_burns):.2f}x (threshold {threshold}x) but "
                "its pair is missing or below the "
                f"{policy['min_window_events']}-event minimum; the alert "
                "can neither fire nor clear"))
    metrics["alert_rules_complete"] = sorted(complete_rules)
    metrics["alert_rules_blind"] = blind_rules
    if blind_rules:
        findings.append(_finding(
            "warning", "alert-coverage-missing", name,
            "burn-rate alert pairs missing or below the "
            f"{policy['min_window_events']}-event minimum: "
            + ", ".join(blind_rules)
            + "; an alert cannot fire on data that was never supplied"))

    # Window traffic must be plausible against the observed daily rate.
    # A 3-day window reporting 100 events for a service doing 133k/day is
    # not coverage, it is a blindfold; likewise understating elapsed_days
    # to inflate the derived forecast makes every real window look
    # impossibly small, which this catches.
    if svc["elapsed_days"] > 0 and total > 0 and svc["windows"]:
        observed_daily = total / svc["elapsed_days"]
        for minutes, win in sorted(svc["windows"].items()):
            expected = observed_daily * minutes / 1440
            if expected <= 0:
                continue
            ratio = win["total_events"] / expected
            # Diurnal variation justifies a wide band for minute-scale
            # windows, not for day-scale ones: a 3d window describing a
            # ninth of the service's traffic is a blindfold.
            if minutes >= 1440:
                warn_lo, warn_hi, break_lo, break_hi = 0.5, 2.0, 0.1, 10.0
            elif minutes >= 360:
                warn_lo, warn_hi, break_lo, break_hi = 0.25, 4.0, 0.05, 20.0
            else:
                warn_lo, warn_hi, break_lo, break_hi = 0.1, 10.0, 0.02, 50.0
            if ratio < break_lo or ratio > break_hi:
                findings.append(_finding(
                    "breaking", "window-traffic-implausible", name,
                    f"{minutes}m window reports {win['total_events']} events "
                    f"but the observed rate implies about {expected:.0f} "
                    f"({ratio:.3f}x); the window cannot describe this "
                    "service's traffic"))
            elif ratio < warn_lo or ratio > warn_hi:
                findings.append(_finding(
                    "warning", "window-traffic-implausible", name,
                    f"{minutes}m window reports {win['total_events']} events "
                    f"versus about {expected:.0f} implied by the observed "
                    f"rate ({ratio:.2f}x); check the exporter"))
    hot_incomplete = any(f["code"] == "alert-pair-incomplete" for f in findings)

    # Budget math. The budget covers the whole window: allowed bad events
    # are the allowed rate times the expected window traffic (observed so
    # far plus forecast for the remaining days). This is what lets a burn
    # rate above 1x coexist with budget still remaining early in a window.
    exhausted = False
    remaining_percent = None
    if svc["elapsed_days"] > 0 and total > 0:
        observed_daily = total / svc["elapsed_days"]
        if svc["forecast_source"] == "provided" and observed_daily > 0:
            ratio = svc["forecast_events_per_day"] / observed_daily
            metrics["forecast_vs_observed_daily_ratio"] = round(ratio, 4)
            if ratio > 3:
                findings.append(_finding(
                    "breaking", "forecast-inflated", name,
                    f"forecast traffic is {ratio:.1f}x the observed daily "
                    "rate; an inflated forecast inflates the error budget, "
                    "so the verdict and any release are blocked until the "
                    "forecast is defensible"))
            elif ratio < 0.2:
                findings.append(_finding(
                    "warning", "forecast-deflated", name,
                    f"forecast traffic is {ratio:.2f}x the observed daily "
                    "rate; projections and budget size are unreliable"))
    if total > 0:
        error_rate = effective_bad / total
        forecast_remaining = svc["forecast_events_per_day"] * remaining_days
        expected_window_total = total + forecast_remaining
        allowed_bad = allowed_rate * expected_window_total
        consumed_percent = effective_bad / allowed_bad * 100
        remaining_bad = allowed_bad - effective_bad
        remaining_percent = 100.0 - consumed_percent
        burn = error_rate / allowed_rate
        upper = wilson_upper(effective_bad, total, policy["confidence_z"])
        metrics.update({
            "error_rate_percent": round(error_rate * 100, 6),
            "expected_window_total_events": round(expected_window_total, 1),
            "allowed_bad_events_window": round(allowed_bad, 3),
            "consumed_percent": round(consumed_percent, 4),
            "remaining_percent": round(remaining_percent, 4),
            "remaining_bad_events": round(remaining_bad, 3),
            "overall_burn_rate": round(burn, 4),
            "wilson_upper_error_rate_percent": round(upper * 100, 6),
            "wilson_upper_burn_rate": round(upper / allowed_rate, 4),
        })
        exhausted = remaining_bad <= 0
        if exhausted:
            findings.append(_finding(
                "breaking", "budget-exhausted", name,
                f"error budget exhausted: {effective_bad} effective bad "
                f"events against {allowed_bad:.1f} allowed for the window "
                f"({consumed_percent:.1f}% consumed)"))
        elif remaining_percent <= policy["freeze_remaining_percent"]:
            findings.append(_finding(
                "breaking", "budget-freeze-zone", name,
                f"only {remaining_percent:.1f}% of the error budget remains, "
                f"at or below the {policy['freeze_remaining_percent']}% "
                "freeze line; releases stay frozen until budget recovers"))
        elif remaining_percent <= policy["warn_remaining_percent"]:
            findings.append(_finding(
                "warning", "budget-low", name,
                f"{remaining_percent:.1f}% of the error budget remains, "
                f"at or below the {policy['warn_remaining_percent']}% warning line"))
        if burn > 1 and not exhausted:
            findings.append(_finding(
                "warning", "burn-rate-above-one", name,
                f"overall burn rate {burn:.2f}x: at this rate the budget "
                "shrinks every day"))
        if (not insufficient and burn <= 1
                and upper / allowed_rate > 1):
            findings.append(_finding(
                "warning", "statistically-unclear", name,
                f"point burn is {burn:.2f}x but the Wilson upper bound is "
                f"{upper / allowed_rate:.2f}x; the sample cannot yet prove "
                "the service is inside budget"))
        if svc["elapsed_days"] >= 1 and svc["elapsed_days"] < svc["window_days"]:
            elapsed_fraction = svc["elapsed_days"] / svc["window_days"]
            pace = (consumed_percent / 100) / elapsed_fraction
            metrics["pace_ratio"] = round(pace, 4)
            if pace > 1.25 and not exhausted:
                findings.append(_finding(
                    "warning", "pace-ahead-of-window", name,
                    f"{consumed_percent:.1f}% of budget consumed in "
                    f"{elapsed_fraction * 100:.1f}% of the window "
                    f"(pace {pace:.2f}x); budget runs out before the window ends"))
        projected_bad = effective_bad + forecast_remaining * error_rate
        metrics["projected_consumed_percent_at_window_end"] = round(
            projected_bad / allowed_bad * 100, 4)
        future_bad_per_day = svc["forecast_events_per_day"] * error_rate
        if exhausted:
            metrics["days_to_exhaustion"] = 0.0
        elif future_bad_per_day > 0:
            days = remaining_bad / future_bad_per_day
            metrics["days_to_exhaustion"] = round(days, 3)
            if days <= remaining_days:
                findings.append(_finding(
                    "breaking",
                    "projected-exhaustion", name,
                    f"at the current error rate and forecast traffic the "
                    f"budget exhausts in {days:.1f} days, before the "
                    f"{remaining_days:.1f} days left in the window"))
                metrics["exhaustion_date"] = (
                    as_of + timedelta(days=days)).date().isoformat()
        else:
            metrics["days_to_exhaustion"] = None
        if svc["forecast_source"] == "unknown":
            findings.append(_finding(
                "warning", "forecast-unknown", name,
                "no forecast_events_per_day and no elapsed time to derive "
                "one; the budget is sized on observed traffic only"))
    else:
        metrics.update({"error_rate_percent": None, "consumed_percent": None,
                        "remaining_percent": None, "overall_burn_rate": None,
                        "wilson_upper_error_rate_percent": None,
                        "wilson_upper_burn_rate": None,
                        "days_to_exhaustion": None})

    # Release gate. Principle: a planned release ships only when the
    # service has no breaking finding, except the budget freeze/warning
    # zone, which a valid override may waive. The release decision and
    # the exit code therefore never contradict each other.
    release = svc["release"]
    metrics["release_decision"] = "not-planned"
    if release["planned"]:
        override = release["freeze_override"]
        override_valid, override_problems = False, []
        if override is not None:
            if _norm(override["approved_by"]) == _norm(svc["owner"]):
                override_problems.append("approver is the service owner")
            if len(override["reason"]) < 10 or len(override["reason"].split()) < 3:
                override_problems.append(
                    "reason needs at least 10 characters and 3 words")
            reference = max(as_of, now) if now is not None else as_of
            if override["expires_at"] <= reference:
                override_problems.append("override has expired")
            elif override["expires_at"] > as_of + timedelta(
                    days=policy["override_max_days"]):
                override_problems.append(
                    f"override lives longer than {policy['override_max_days']} days")
            override_valid = not override_problems

        waivable = []
        if (remaining_percent is not None and remaining_percent > 0
                and remaining_percent <= policy["freeze_remaining_percent"]):
            waivable.append(
                f"remaining budget {remaining_percent:.1f}% is in the freeze zone")
        if (release["risk"] == "high" and not waivable
                and remaining_percent is not None and remaining_percent > 0
                and remaining_percent <= policy["warn_remaining_percent"]):
            waivable.append(
                f"high-risk release with only {remaining_percent:.1f}% "
                "budget remaining")
        if release["risk"] == "high" and ticket_alert:
            waivable = []  # ticket alert on high risk is never waivable

        hard = []
        for f in findings:
            if f["severity"] == "breaking" and f["code"] != "budget-freeze-zone":
                hard.append(f["code"])
        # Coverage and freshness requirements by tier: omitting data must
        # not evade the gate.
        if svc["data_updated_at"] is None:
            hard.append("data-freshness-unknown")
        elif stale:
            hard.append("stale-data")
        page_rules = {"page-fast-burn", "page-slow-burn"}
        if svc["tier"] == "critical" and blind_rules:
            hard.append("alert-coverage-missing")
        elif svc["tier"] == "standard" and not page_rules <= complete_rules:
            hard.append("alert-coverage-missing")
        elif svc["tier"] == "internal" and not complete_rules:
            hard.append("alert-coverage-missing")
        if release["risk"] == "high" and ticket_alert:
            hard.append("ticket-alert-on-high-risk-release")
        if hot_incomplete:
            # A reported window is burning past its alert threshold and
            # its pair cannot confirm or clear it. Shipping anyway would
            # let omission evade a hot alert at any tier.
            hard.append("alert-pair-incomplete")
        hard = sorted(set(hard))

        if hard or (waivable and not override_valid):
            reasons = (["blocked by: " + ", ".join(hard)] if hard else []) + waivable
            if waivable and override is not None and not override_valid:
                reasons.append("freeze override is invalid: "
                               + "; ".join(override_problems))
            metrics["release_decision"] = "blocked"
            findings.append(_finding(
                "breaking", "release-blocked", name,
                f"planned {release['risk']}-risk release is blocked: "
                + "; ".join(reasons)))
        elif waivable and override_valid:
            metrics["release_decision"] = "allowed-with-override"
            # The override makes the freeze zone a warning, so the exit
            # code agrees that this release may ship.
            for f in findings:
                if f["code"] == "budget-freeze-zone":
                    f["severity"] = "warning"
                    f["message"] += " (waived by a valid freeze override)"
            findings.append(_finding(
                "warning", "release-override-applied", name,
                f"planned {release['risk']}-risk release proceeds under a "
                f"freeze override approved by {override['approved_by']} "
                f"until {override['expires_at'].date().isoformat()}: "
                + "; ".join(waivable)))
        else:
            metrics["release_decision"] = "allowed"
            if override is not None:
                findings.append(_finding(
                    "warning", "release-override-unused", name,
                    "a freeze override is attached but the release needed "
                    "no override; remove it so it cannot be reused silently"
                    + ("" if override_valid else
                       " (it is also invalid: "
                       + "; ".join(override_problems) + ")")))

    severities = {f["severity"] for f in findings}
    metrics["verdict"] = ("FAIL" if "breaking" in severities
                          else "PASS_WITH_WARNINGS" if "warning" in severities
                          else "PASS")
    return metrics, findings


def evaluate(doc, now=None):
    """now: wall-clock reference for export staleness. The CLI passes the
    real clock (or --now); library callers who replay snapshots pass
    now=None explicitly and own that choice."""
    as_of, policy, services = validate_document(doc)
    findings = policy_weakening_findings(policy)
    if now is not None:
        if as_of > now + timedelta(minutes=5):
            findings.append(_finding(
                "breaking", "export-from-future", None,
                f"as_of {as_of.isoformat()} is in the future relative to "
                f"now {now.isoformat()}"))
        elif (now - as_of).total_seconds() / 3600 > policy["max_data_age_hours"]:
            age = (now - as_of).total_seconds() / 3600
            findings.append(_finding(
                "breaking", "stale-export", None,
                f"export is {age:.1f}h old (as_of {as_of.isoformat()}), "
                f"beyond the {policy['max_data_age_hours']}h freshness "
                "limit; replaying an old export cannot pass the gate. "
                "Use --now for deliberate snapshot replay"))
    results = []
    for svc in services:
        metrics, svc_findings = evaluate_service(svc, policy, as_of, now=now)
        results.append(metrics)
        findings.extend(svc_findings)
    global_breaking = [f["code"] for f in findings
                       if f["service"] is None and f["severity"] == "breaking"]
    if global_breaking:
        for r in results:
            if r["release_planned"] and r["release_decision"] != "blocked":
                r["release_decision"] = "blocked"
                r["verdict"] = "FAIL"
                findings.append(_finding(
                    "breaking", "release-blocked", r["name"],
                    "planned release is blocked by: "
                    + ", ".join(sorted(set(global_breaking)))))
    order = {"breaking": 0, "warning": 1}
    findings.sort(key=lambda f: (order[f["severity"]], f["service"] or "",
                                 f["code"]))
    breaking = sum(1 for f in findings if f["severity"] == "breaking")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    verdict = ("FAIL" if breaking else
               "PASS_WITH_WARNINGS" if warnings else "PASS")
    summary = {
        "services_checked": len(results),
        "services_pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "services_pass_with_warnings": sum(
            1 for r in results if r["verdict"] == "PASS_WITH_WARNINGS"),
        "services_fail": sum(1 for r in results if r["verdict"] == "FAIL"),
        "breaking_findings": breaking,
        "policy_warnings": sum(1 for f in findings
                               if f["code"] == "policy-weakened"),
        "warning_findings": warnings,
        "page_alerts": sum(1 for f in findings
                           if f["code"] in ("page-fast-burn", "page-slow-burn")),
        "ticket_alerts": sum(1 for f in findings
                             if f["code"] in ("ticket-fast-burn",
                                              "ticket-slow-burn")),
        "releases_planned": sum(1 for r in results if r["release_planned"]),
        "releases_blocked": sum(1 for r in results
                                if r["release_decision"] == "blocked"),
        "releases_allowed": sum(1 for r in results
                                if r["release_decision"] in
                                ("allowed", "allowed-with-override")),
    }
    return {"as_of": as_of.isoformat(), "verdict": verdict,
            "exit_code": 3 if breaking else 2 if warnings else 0,
            "policy": policy, "summary": summary,
            "services": results, "findings": findings}


def config_fingerprint(doc):
    """Hash of policy + SLO configuration only.

    Counts and timestamps are excluded on purpose: the fingerprint changes
    when someone quietly weakens an SLO target, window, tier, owner, or
    policy threshold, not when traffic moves. Pin it in CI.
    """
    _, policy, services = validate_document(doc)
    config = {
        "policy": policy,
        "services": sorted(
            ({"name": _norm(s["name"]), "owner": _norm(s["owner"]),
              "tier": s["tier"],
              "slo_target_percent": s["slo_target_percent"],
              "window_days": s["window_days"]} for s in services),
            key=lambda s: s["name"]),
    }
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# -------------------------------------------------------------------- output

def _fmt(value, suffix=""):
    return "n/a" if value is None else f"{value}{suffix}"


def render_text(result):
    s = result["summary"]
    lines = [
        f"Verdict: {result['verdict']} (exit {result['exit_code']}) as of "
        f"{result['as_of']}",
        f"Services: {s['services_pass']} pass, "
        f"{s['services_pass_with_warnings']} pass with warnings, "
        f"{s['services_fail']} fail, of {s['services_checked']} checked",
        f"Alerts: {s['page_alerts']} page, {s['ticket_alerts']} ticket; "
        f"releases: {s['releases_blocked']} blocked, "
        f"{s['releases_allowed']} allowed, of {s['releases_planned']} planned",
        "",
    ]
    for r in result["services"]:
        lines.append(
            f"- {r['name']} [{r['tier']}, owner {r['owner']}] {r['verdict']}: "
            f"SLO {r['slo_target_percent']}%, consumed "
            f"{_fmt(r['consumed_percent'], '%')}, remaining "
            f"{_fmt(r['remaining_percent'], '%')}, burn "
            f"{_fmt(r['overall_burn_rate'], 'x')}, release "
            f"{r['release_decision']}")
    if result["findings"]:
        lines.append("")
        for f in result["findings"]:
            where = f["service"] or "policy"
            lines.append(f"[{f['severity']}] {where} {f['code']}: {f['message']}")
    return "\n".join(lines)


def _md(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace("|", "\\|")
            .replace("[", "\\[").replace("]", "\\]")
            .replace("(", "\\(").replace(")", "\\)")
            .replace("`", "\\`").replace("*", "\\*")
            .replace("_", "\\_").replace("~", "\\~"))


def render_markdown(result):
    s = result["summary"]
    lines = [
        "# Error Budget Report",
        "",
        f"- As of: `{result['as_of']}`",
        f"- Verdict: **{result['verdict']}** (exit {result['exit_code']})",
        f"- Services: {s['services_pass']} pass, "
        f"{s['services_pass_with_warnings']} pass with warnings, "
        f"{s['services_fail']} fail, of {s['services_checked']} checked",
        f"- Alerts: {s['page_alerts']} page, {s['ticket_alerts']} ticket",
        f"- Releases: {s['releases_blocked']} blocked, "
        f"{s['releases_allowed']} allowed, of {s['releases_planned']} planned",
        "",
        "| Service | Tier | Owner | SLO % | Consumed % | Remaining % | "
        "Burn x | Days to exhaustion | Release | Verdict |",
        "|---|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in result["services"]:
        lines.append(
            f"| {_md(r['name'])} | {r['tier']} | {_md(r['owner'])} | "
            f"{r['slo_target_percent']} | {_fmt(r['consumed_percent'])} | "
            f"{_fmt(r['remaining_percent'])} | {_fmt(r['overall_burn_rate'])} | "
            f"{_fmt(r['days_to_exhaustion'])} | {r['release_decision']} | "
            f"{r['verdict']} |")
    lines += ["", "## Findings", ""]
    if not result["findings"]:
        lines.append("No findings.")
    for f in result["findings"]:
        where = f["service"] or "policy"
        lines.append(f"- **{f['severity']}** `{f['code']}` ({_md(where)}): "
                     f"{_md(f['message'])}")
    lines += ["", "Counts are the exporter's own numbers; this report checks "
              "budget arithmetic and policy, not whether the underlying "
              "monitoring is truthful."]
    return "\n".join(lines)


def explain_service(result, name):
    target = _norm(name)
    for r in result["services"]:
        if _norm(r["name"]) == target:
            lines = [
                f"{r['name']} [{r['tier']}, owner {r['owner']}] — {r['verdict']}",
                f"SLO {r['slo_target_percent']}% allows "
                f"{r['allowed_bad_rate_percent']}% bad events over a "
                f"{r['window_days']}-day window "
                f"({r['elapsed_days']} days elapsed, "
                f"{r['remaining_days']} remaining).",
                f"Observed {r['total_events']} events, {r['bad_events']} bad, "
                f"{r['excluded_bad_events']} excluded, "
                f"{r['effective_bad_events']} effective bad "
                f"({_fmt(r['error_rate_percent'], '%')} error rate).",
                f"Allowed bad for the window: "
                f"{_fmt(r.get('allowed_bad_events_window'))} on "
                f"{_fmt(r.get('expected_window_total_events'))} expected "
                f"events; consumed "
                f"{_fmt(r['consumed_percent'], '%')}, remaining "
                f"{_fmt(r['remaining_percent'], '%')} "
                f"({_fmt(r.get('remaining_bad_events'))} bad events of headroom).",
                f"Overall burn {_fmt(r['overall_burn_rate'], 'x')}; Wilson "
                f"upper-bound burn "
                f"{_fmt(r.get('wilson_upper_burn_rate'), 'x')}.",
                f"Forecast {r['forecast_events_per_day']} events/day "
                f"({r['forecast_source']}); projected consumption at window "
                f"end "
                f"{_fmt(r.get('projected_consumed_percent_at_window_end'), '%')}; "
                f"days to exhaustion {_fmt(r['days_to_exhaustion'])}"
                + (f" (around {r['exhaustion_date']})"
                   if r.get("exhaustion_date") else "") + ".",
                f"Window burn rates: "
                + (", ".join(f"{m}m={b}x"
                             for m, b in r["window_burn_rates"].items())
                   or "none reported") + ".",
                f"Release: planned={r['release_planned']} "
                f"risk={r['release_risk']} decision={r['release_decision']}.",
            ]
            own = [f for f in result["findings"] if f["service"] == r["name"]]
            if own:
                lines.append("Findings:")
                lines += [f"  [{f['severity']}] {f['code']}: {f['message']}"
                          for f in own]
            return "\n".join(lines), r
    names = ", ".join(r["name"] for r in result["services"])
    raise InputError(f"service {name!r} not found; available: {names}")


TEMPLATE = {
    "as_of": "2026-01-15T12:00:00Z",
    "policy": {"min_events_for_verdict": 1000,
               "freeze_remaining_percent": 10,
               "warn_remaining_percent": 25},
    "services": [{
        "name": "checkout-api", "owner": "payments-team", "tier": "critical",
        "slo_target_percent": 99.9, "window_days": 30, "elapsed_days": 15,
        "total_events": 2000000, "bad_events": 800,
        "forecast_events_per_day": 133333,
        "data_updated_at": "2026-01-15T11:30:00Z",
        "windows": [
            {"window_minutes": 5, "total_events": 460, "bad_events": 0},
            {"window_minutes": 60, "total_events": 5555, "bad_events": 3},
            {"window_minutes": 30, "total_events": 2777, "bad_events": 1},
            {"window_minutes": 360, "total_events": 33333, "bad_events": 13},
            {"window_minutes": 120, "total_events": 11111, "bad_events": 4},
            {"window_minutes": 1440, "total_events": 133333, "bad_events": 53},
            {"window_minutes": 4320, "total_events": 400000, "bad_events": 160},
        ],
        "release": {"planned": True, "risk": "medium"},
    }],
}


def simulate(doc, service_name, add_total, add_bad, future_days,
             future_error_rate_percent, now=None):
    """What-if on a deep copy; the input document is never mutated on disk
    (nothing is ever written) and burn windows are left as reported."""
    if add_total < 0 or add_bad < 0 or add_bad > add_total:
        raise InputError("simulate: need 0 <= --add-bad <= --add-total")
    if not math.isfinite(future_days) or future_days < 0:
        raise InputError("simulate: --future-days must be a finite number >= 0")
    if (future_error_rate_percent is not None
            and not math.isfinite(future_error_rate_percent)):
        raise InputError("simulate: --future-error-rate-percent must be finite")
    if future_error_rate_percent is not None and not (
            0 <= future_error_rate_percent <= 100):
        raise InputError("simulate: --future-error-rate-percent must be 0..100")
    if future_days > 0 and future_error_rate_percent is None:
        raise InputError("simulate: --future-days needs "
                         "--future-error-rate-percent")
    if future_days == 0 and future_error_rate_percent is not None:
        raise InputError("simulate: --future-error-rate-percent without "
                         "--future-days does nothing; pass both")
    before = evaluate(doc, now=now)
    _, _, services = validate_document(doc)
    target = None
    for svc in services:
        if _norm(svc["name"]) == _norm(service_name):
            target = svc
    if target is None:
        names = ", ".join(s["name"] for s in services)
        raise InputError(f"service {service_name!r} not found; available: {names}")
    if future_days > 0 and target["forecast_events_per_day"] <= 0:
        raise InputError(
            "simulate: cannot simulate future days without a positive "
            "forecast_events_per_day; refusing to assume zero traffic")
    remaining_days = target["window_days"] - target["elapsed_days"]
    if future_days > remaining_days:
        raise InputError(
            f"simulate: --future-days {future_days} exceeds the "
            f"{remaining_days} days left in the window; the window would roll")
    sim = copy.deepcopy(doc)
    for raw in sim["services"]:
        if _norm(raw["name"]) == _norm(service_name):
            future_total = int(round(
                target["forecast_events_per_day"] * future_days))
            future_bad = int(round(
                future_total * (future_error_rate_percent or 0) / 100))
            raw["total_events"] += add_total + future_total
            raw["bad_events"] += add_bad + future_bad
            raw["elapsed_days"] = float(raw["elapsed_days"]) + future_days
            # Pin the forecast to the original effective value so added
            # events cannot re-derive a bigger forecast and inflate the
            # simulated budget. Burn windows and freshness are carried
            # over unchanged (not simulated), and the output says so.
            raw["forecast_events_per_day"] = target["forecast_events_per_day"]
            simulated = {"added_total_events": add_total + future_total,
                         "added_bad_events": add_bad + future_bad,
                         "future_total_events": future_total,
                         "future_bad_events": future_bad}
    after = evaluate(sim, now=now)
    def pick(result):
        return next(r for r in result["services"]
                    if _norm(r["name"]) == _norm(service_name))
    return {"service": target["name"], "simulated": simulated,
            "note": "burn-rate windows and data freshness are carried over "
                    "unchanged, not simulated; forecast is pinned to the "
                    "original effective value",
            "before": pick(before), "after": pick(after),
            "after_verdict": after["verdict"],
            "after_exit_code": after["exit_code"],
            "after_findings": [f for f in after["findings"]
                               if f["service"] in (target["name"], None)]}


def read_input(path):
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    else:
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_INPUT_BYTES + 1)
        except OSError as exc:
            raise InputError(f"cannot read {path}: {exc.strerror or exc}")
    return load_document(raw)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Usage errors must fail closed with exit 1; argparse's default 2
        # would collide with PASS_WITH_WARNINGS and could ship a release
        # through CI on a typo'd flag.
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        sys.exit(1)


def main(argv=None):
    parser = _Parser(
        prog="sla_guard",
        description="SLA/SLO error-budget guard (offline, read-only).")
    sub = parser.add_subparsers(dest="command", required=True,
                                parser_class=_Parser)
    def add_now(p):
        p.add_argument("--now", default=None,
                       help="wall-clock reference (ISO-8601) for export "
                            "staleness; defaults to the real clock. Use "
                            "for deliberate snapshot replay")
        p.add_argument("--allow-stale-export", action="store_true",
                       help="skip the export-staleness check entirely")
    for cmd in ("check", "report", "fingerprint"):
        p = sub.add_parser(cmd)
        p.add_argument("file", help="JSON file, or - for stdin")
        if cmd == "check":
            p.add_argument("--json", action="store_true")
        if cmd != "fingerprint":
            add_now(p)
    p = sub.add_parser("explain")
    p.add_argument("file")
    p.add_argument("service")
    p.add_argument("--json", action="store_true")
    add_now(p)
    p = sub.add_parser("simulate")
    p.add_argument("file")
    p.add_argument("service")
    p.add_argument("--add-total", type=int, default=0)
    p.add_argument("--add-bad", type=int, default=0)
    p.add_argument("--future-days", type=float, default=0.0)
    p.add_argument("--future-error-rate-percent", type=float, default=None)
    p.add_argument("--json", action="store_true")
    add_now(p)
    sub.add_parser("template")
    args = parser.parse_args(argv)
    try:
        if args.command == "template":
            print(json.dumps(TEMPLATE, indent=2))
            return 0
        doc = read_input(args.file)
        now = None
        if getattr(args, "allow_stale_export", False):
            now = None
        elif getattr(args, "now", None):
            now = parse_dt(args.now, "--now")
        elif args.command != "fingerprint":
            now = datetime.now(timezone.utc)
        if args.command == "fingerprint":
            print(config_fingerprint(doc))
            return 0
        if args.command == "simulate":
            out = simulate(doc, args.service, args.add_total, args.add_bad,
                           args.future_days, args.future_error_rate_percent,
                           now=now)
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                b, a = out["before"], out["after"]
                print(f"Simulate {out['service']}: "
                      f"+{out['simulated']['added_total_events']} events, "
                      f"+{out['simulated']['added_bad_events']} bad")
                print(f"  before: consumed {_fmt(b['consumed_percent'], '%')}, "
                      f"remaining {_fmt(b['remaining_percent'], '%')}, "
                      f"verdict {b['verdict']}, release {b['release_decision']}")
                print(f"  after:  consumed {_fmt(a['consumed_percent'], '%')}, "
                      f"remaining {_fmt(a['remaining_percent'], '%')}, "
                      f"verdict {a['verdict']}, release {a['release_decision']}")
                print(f"  note: {out['note']}")
                for f in out["after_findings"]:
                    print(f"  [{f['severity']}] {f['code']}: {f['message']}")
            return out["after_exit_code"]
        result = evaluate(doc, now=now)
        if args.command == "check":
            print(json.dumps(result, indent=2, ensure_ascii=False)
                  if args.json else render_text(result))
        elif args.command == "report":
            print(render_markdown(result))
        elif args.command == "explain":
            text, record = explain_service(result, args.service)
            print(json.dumps(record, indent=2, ensure_ascii=False)
                  if args.json else text)
            return 0
        return result["exit_code"]
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
