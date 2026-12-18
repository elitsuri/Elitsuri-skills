#!/usr/bin/env python3
"""Demo spec validator, readiness scorer and expiry tracker.

A demo spec is a JSON object describing one labeled, fake-data sales demo.
Validation is fail-closed: blockers must be fixed before anything is built
or sent. No real client data, no credentials, no promised results.

Note: safety flags in the spec are self-declared. This tool enforces that
they are declared and consistent; it does not itself scan demo assets.
Run the privacy-shield skill on the actual demo before sending. The banned
-claims list is a safety net, not a guarantee.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from datetime import date, timedelta

BANNED_CLAIMS = (
    "guaranteed", "guarantee", "מובטח", "מובטחת", "מבטח", "מבטיח", "מבטיחה",
    "תחסוך", "תחסך", "תחסכו", "נחסוך", "נחסך", "חוסך לך", "חוסכת לך",
    "you will save",
    "you'll save", "יכפיל", "double your", "100% הצלחה", "אין סיכון",
    "risk-free", "risk free", "בוודאות תחסוך", "בוודאות תרוויח",
)
REQUIRED_FIELDS = (
    "prospect_alias", "pain", "pain_source", "workflow_steps", "warm_lead",
    "fake_data_only", "labeled", "uses_real_credentials",
    "privacy_scan_passed", "walkthrough_minutes", "cta",
    "timebox_hours", "expiry_days", "cleanup_owner",
)
TEXT_FIELDS = ("prospect_alias", "pain", "pain_source", "cta", "cleanup_owner")
READY_THRESHOLD = 80
DEFAULT_EXPIRY_DAYS = 14
MAX_TIMEBOX_HOURS = 4
MAX_WALKTHROUGH_MINUTES = 3
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _normalize(text: str) -> str:
    """Strip niqqud, zero-width chars and accents so claims can't hide."""
    text = "".join(c for c in text if not (0x05B0 <= ord(c) <= 0x05C7))
    text = "".join(c for c in text
                   if unicodedata.category(c) not in ("Cf", "Mn"))
    return text.lower()


def _all_strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for item in value for s in _all_strings(item)]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _all_strings(item)]
    return []


def _is_number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value))


def validate(spec) -> list[str]:
    """Return blocker strings; empty list means the spec may be built."""
    if not isinstance(spec, dict):
        return ["spec must be a JSON object"]
    blockers: list[str] = []
    for field in REQUIRED_FIELDS:
        if field not in spec or spec[field] in ("", None, []):
            blockers.append(f"missing field: {field}")
    if blockers:
        return blockers

    for field in TEXT_FIELDS:
        if not isinstance(spec[field], str) or not spec[field].strip():
            blockers.append(f"{field} must be a non-empty string")
    if isinstance(spec.get("prospect_alias"), str) and \
            not ALIAS_RE.match(spec["prospect_alias"]):
        blockers.append("prospect_alias must match [a-z0-9-] (alias, never a real name)")

    if spec.get("fake_data_only") is not True:
        blockers.append("fake_data_only must be true: real data never enters a demo")
    if spec.get("labeled") is not True:
        blockers.append("labeled must be true: every demo carries the fictional-data label")
    if spec.get("uses_real_credentials") is not False:
        blockers.append("uses_real_credentials must be explicitly false")
    if spec.get("privacy_scan_passed") is not True:
        blockers.append("privacy_scan_passed must be true before sending")
    if spec.get("warm_lead") is not True:
        blockers.append("warm_lead must be true: bespoke demos are for warm leads only")

    steps = spec["workflow_steps"]
    if (not isinstance(steps, list) or not 3 <= len(steps) <= 7
            or any(not isinstance(s, str) or not s.strip() for s in steps)):
        blockers.append("workflow_steps must list 3-7 non-empty steps (one workflow only)")
    if not _is_number(spec["walkthrough_minutes"]) or \
            not 0 < spec["walkthrough_minutes"] <= MAX_WALKTHROUGH_MINUTES:
        blockers.append(f"walkthrough_minutes must be a number in (0, {MAX_WALKTHROUGH_MINUTES}]")
    if not _is_number(spec["timebox_hours"]) or \
            not 0 < spec["timebox_hours"] <= MAX_TIMEBOX_HOURS:
        blockers.append(f"timebox_hours must be a number in (0, {MAX_TIMEBOX_HOURS}]: shrink the workflow")
    if isinstance(spec["expiry_days"], bool) or \
            not isinstance(spec["expiry_days"], int) or \
            not 1 <= spec["expiry_days"] <= 30:
        blockers.append("expiry_days must be an integer between 1 and 30")

    haystack = _normalize(" ".join(_all_strings(spec)))
    for phrase in BANNED_CLAIMS:
        if _normalize(phrase) in haystack:
            blockers.append(f"banned promised-result claim: {phrase!r}")
    return blockers


def score(spec) -> dict:
    """Readiness score 0-100 with the checklist behind it."""
    if not isinstance(spec, dict):
        return {"score": 0, "ready": False, "checks": {},
                "blockers": validate(spec)}
    steps = spec.get("workflow_steps")
    checks = {
        "pain_verified": isinstance(spec.get("pain_source"), str)
        and bool(spec["pain_source"].strip()),
        "one_workflow": isinstance(steps, list) and 3 <= len(steps) <= 7
        and all(isinstance(s, str) and s.strip() for s in steps),
        "fake_data_only": spec.get("fake_data_only") is True,
        "labeled": spec.get("labeled") is True,
        "walkthrough_short": _is_number(spec.get("walkthrough_minutes"))
        and 0 < spec["walkthrough_minutes"] <= MAX_WALKTHROUGH_MINUTES,
        "recorded_fallback": spec.get("recorded_fallback") is True,
        "expiry_set": isinstance(spec.get("expiry_days"), int)
        and not isinstance(spec.get("expiry_days"), bool)
        and 1 <= spec["expiry_days"] <= 30,
        "cleanup_owner": isinstance(spec.get("cleanup_owner"), str)
        and bool(spec["cleanup_owner"].strip()),
        "privacy_scan_passed": spec.get("privacy_scan_passed") is True,
        "single_cta": isinstance(spec.get("cta"), str)
        and bool(spec["cta"].strip()) and "\n" not in spec["cta"],
    }
    blockers = validate(spec)
    points = round(100 * sum(checks.values()) / len(checks))
    return {"score": points,
            "ready": points >= READY_THRESHOLD and not blockers,
            "checks": checks, "blockers": blockers}


def _expiry_days(spec: dict) -> int:
    days = spec.get("expiry_days", DEFAULT_EXPIRY_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) \
            or not 1 <= days <= 30:
        raise ValueError("expiry_days must be an integer between 1 and 30")
    return days


def expiry(spec: dict, sent_on: date) -> dict:
    expires = sent_on + timedelta(days=_expiry_days(spec))
    return {"sent_on": sent_on.isoformat(), "expires_on": expires.isoformat(),
            "cleanup_due": expires.isoformat()}


def status(spec: dict, sent_on: date, today: date) -> str:
    expires = sent_on + timedelta(days=_expiry_days(spec))
    return "expired-cleanup-due" if today > expires else "active"


def _reject_constant(name):
    raise ValueError(f"non-finite JSON constant not allowed: {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "score"):
        p = sub.add_parser(name)
        p.add_argument("spec", help="path to demo spec JSON")
    p = sub.add_parser("expiry")
    p.add_argument("spec")
    p.add_argument("--sent-on", required=True, help="YYYY-MM-DD")
    args = parser.parse_args(argv)

    try:
        with open(args.spec, encoding="utf-8") as fh:
            spec = json.load(fh, parse_constant=_reject_constant)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2

    if args.cmd == "validate":
        blockers = validate(spec)
        print(json.dumps({"ok": not blockers, "blockers": blockers},
                         ensure_ascii=False, indent=2))
        return 0 if not blockers else 1
    if args.cmd == "score":
        result = score(spec)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ready"] else 1
    blockers = validate(spec)
    if blockers:
        print(json.dumps({"ok": False, "blockers": blockers},
                         ensure_ascii=False, indent=2))
        return 1
    try:
        sent = date.fromisoformat(args.sent_on)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    out = expiry(spec, sent)
    out["status_today"] = status(spec, sent, date.today())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
