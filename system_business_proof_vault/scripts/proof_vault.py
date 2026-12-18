#!/usr/bin/env python3
"""Proof Vault gate: publishable proof only with written consent,
verified metrics, exact-approved quotes and anonymization review.

Fail-closed by design. A blocker is a stop, not a warning.
Stdlib only. Input is a JSON object (one proof entry) or a list of them.
"""
import argparse
import json
import re
import sys
from datetime import date, timedelta

BANNED_PHRASES = [
    "guaranteed", "guarantee", "100%", "100 %", "best in", "the best",
    "number one", "number 1", "#1",
    "מבטיח", "מובטח", "מובטחת", "הכי טוב", "הטוב ביותר", "מספר 1",
    "מספר אחת", "מאה אחוז", "בטוח שתרוויח", "תוצאה מובטחת",
]
MULTIPLIER_WORDS = ["שולשו", "שולש", "הוכפל", "הוכפלו", "פי שניים",
                    "פי שלושה", "doubled", "tripled"]
STUDENT_FORBIDDEN = [
    "did the assignment", "done the assignment", "did the exam",
    "עשינו את המטלה", "עשיתי את המטלה", "פתרנו את המבחן",
    "עשינו את הפרויקט במקומו", "עשינו את הפרויקט במקומה",
    "הכנו עבורו", "הכנו עבורה", "כתבנו עבורו", "כתבנו עבורה",
    "wrote the assignment", "wrote his assignment", "wrote her assignment",
]
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE_RE = re.compile(r"(?:\+972[-\s]?|0)(?:5\d|[2-9])(?:[-\s]?\d){7}\b")
VALID_TRACKS = {"business", "student"}
VALID_NAME_USE = {"anonymous", "first_name", "business_name", "full"}
VALID_CHANNELS = {"instagram", "facebook", "landing", "proposal", "whatsapp_status"}


def _texts(entry):
    out = [str(entry.get("work_summary", "")), str(entry.get("alias", ""))]
    quote = entry.get("quote") if isinstance(entry.get("quote"), dict) else {}
    out.append(str(quote.get("text", "")))
    claims = entry.get("claims")
    if isinstance(claims, list):
        out.extend(str(c) for c in claims)
    metrics = entry.get("metrics")
    if isinstance(metrics, list):
        for m in metrics:
            if isinstance(m, dict):
                out.extend(str(m.get(f, "")) for f in ("label", "source", "period"))
    return out


def _parse_date(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def validate_entry(entry, today=None):
    """Return (blockers, warnings). Any blocker means: do not publish."""
    today = today or date.today()
    blockers, warnings = [], []
    if not isinstance(entry, dict):
        return ["entry is not an object"], []

    for field in ("id", "alias", "work_summary"):
        if not str(entry.get(field, "")).strip():
            blockers.append(f"missing required field: {field}")
    if entry.get("track") not in VALID_TRACKS:
        blockers.append("track must be 'business' or 'student'")
    for field in ("consent", "quote", "anonymization"):
        if entry.get(field) is not None and not isinstance(entry.get(field), dict):
            blockers.append(f"{field} must be an object")
    if entry.get("claims") is not None and (
            not isinstance(entry.get("claims"), list)
            or not all(isinstance(c, str) for c in entry["claims"])):
        blockers.append("claims must be a list of strings")
    if entry.get("metrics") is not None and not isinstance(entry.get("metrics"), list):
        blockers.append("metrics must be a list")

    consent = entry.get("consent") if isinstance(entry.get("consent"), dict) else {}
    status = consent.get("status")
    if status == "revoked":
        blockers.append("consent was revoked — remove from every channel")
    elif status != "written":
        blockers.append("no written consent (verbal/none is not publishable)")
    expires = _parse_date(consent.get("expires"))
    if consent.get("expires") and expires is None:
        blockers.append("consent.expires is not a valid ISO date")
    elif expires is not None and expires < today:
        blockers.append(f"consent expired on {expires.isoformat()}")
    elif expires is not None and expires - today <= timedelta(days=30):
        warnings.append(f"consent expires soon: {expires.isoformat()}")
    elif expires is None and status == "written":
        blockers.append("written consent has no expiry date")
    consent_date = _parse_date(consent.get("date"))
    if status == "written" and consent_date is None:
        blockers.append("consent.date missing or not a valid ISO date")
    elif consent_date is not None and consent_date > today:
        blockers.append("consent.date is in the future")
    if status == "written" and len(str(consent.get("evidence_ref", "")).strip()) < 3:
        blockers.append("consent.evidence_ref missing (where the written consent is kept)")
    channels = consent.get("channels") or []
    if not channels:
        blockers.append("consent covers no channels")
    unknown = [c for c in channels if c not in VALID_CHANNELS]
    if unknown:
        blockers.append(f"unknown consent channels: {', '.join(map(str, unknown))}")
    name_use = consent.get("name_use", "anonymous")
    if name_use not in VALID_NAME_USE:
        blockers.append(f"invalid consent.name_use: {name_use}")
    elif name_use != "anonymous":
        approved_name = str(consent.get("approved_name_exact", "")).strip()
        if not approved_name:
            blockers.append("named proof without consent.approved_name_exact")
        elif str(entry.get("alias", "")).strip() != approved_name:
            blockers.append("alias does not match consent.approved_name_exact")

    quote = entry.get("quote") if isinstance(entry.get("quote"), dict) else {}
    if str(quote.get("text", "")).strip():
        if quote.get("approved_text_exact") is not True:
            blockers.append("quote present but its exact text was not approved")
    else:
        warnings.append("no quote — proof is weaker without the client's words")

    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), list) else []
    if not metrics:
        warnings.append("no metrics — describe the work, claim no outcome")
    for i, m in enumerate(metrics):
        if not isinstance(m, dict):
            blockers.append(f"metric[{i}] is not an object")
            continue
        label = str(m.get("label", "")).strip() or f"metric[{i}]"
        for field in ("label", "before", "after", "source", "period"):
            value = m.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                blockers.append(f"{label}: missing {field} (unverified metric)")
        if 0 < len(str(m.get("source", "")).strip()) < 8:
            blockers.append(f"{label}: source too vague to verify")
        if 0 < len(str(m.get("period", "")).strip()) < 4:
            blockers.append(f"{label}: period too vague to verify")
        if entry.get("track") == "student" and any(
                w in label.lower() for w in ("ציון", "grade", "score")):
            if consent.get("grade_share_approved") is not True:
                blockers.append(f"{label}: student grade shared without "
                                "consent.grade_share_approved")
        if m.get("before") is not None and m.get("before") == m.get("after"):
            warnings.append(f"{label}: before == after, no change to claim")

    anon = entry.get("anonymization") if isinstance(entry.get("anonymization"), dict) else {}
    if anon.get("reviewed") is not True:
        blockers.append("anonymization was not reviewed")
    if name_use == "anonymous" and anon.get("identifiers_removed") is not True:
        blockers.append("anonymous proof but identifiers not confirmed removed")

    metric_numbers = set()
    for m in metrics:
        if isinstance(m, dict):
            for f in ("before", "after"):
                if isinstance(m.get(f), (int, float)) and not isinstance(m.get(f), bool):
                    metric_numbers.add(float(m[f]))
    claims = entry.get("claims") if isinstance(entry.get("claims"), list) else []
    for claim in claims:
        if not isinstance(claim, str):
            continue
        for word in MULTIPLIER_WORDS:
            if word in claim.lower():
                blockers.append(f"multiplier claim not tied to a verified metric: {word!r}")
        for num in re.findall(r"\d+(?:\.\d+)?", claim):
            if float(num) not in metric_numbers:
                blockers.append(f"numeric claim {num} matches no verified metric value")

    published = entry.get("published_log")
    if published is not None:
        if not isinstance(published, list):
            blockers.append("published_log must be a list")
        else:
            for item in published:
                if not isinstance(item, dict) or item.get("channel") not in channels:
                    blockers.append("published_log entry outside consented channels")

    for text in _texts(entry):
        low = text.lower()
        for phrase in BANNED_PHRASES:
            if phrase in low:
                blockers.append(f"banned claim phrase present: {phrase!r}")
        if EMAIL_RE.search(text) or PHONE_RE.search(text):
            blockers.append("personal contact detail (email/phone) in proof text")
        if entry.get("track") == "student":
            for phrase in STUDENT_FORBIDDEN:
                if phrase in low:
                    blockers.append(
                        f"student proof implies doing work for the student: {phrase!r}")
    # De-duplicate, keep order.
    blockers = list(dict.fromkeys(blockers))
    warnings = list(dict.fromkeys(warnings))
    return blockers, warnings


def score_entry(entry, today=None):
    """0-100 readiness. Publish gate: score >= 80 AND zero blockers."""
    today = today or date.today()
    blockers, _ = validate_entry(entry, today)
    if not isinstance(entry, dict):
        return {"score": 0, "blockers": blockers, "publishable": False}
    consent = entry.get("consent") if isinstance(entry.get("consent"), dict) else {}
    score = 0
    if consent.get("status") == "written":
        score += 25
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), list) else []
    verified = [m for m in metrics if isinstance(m, dict)
                and all(m.get(f) is not None
                        and not (isinstance(m.get(f), str) and not m[f].strip())
                        for f in ("label", "before", "after", "source", "period"))]
    if metrics and len(verified) == len(metrics):
        score += 25
    elif verified:
        score += 10
    quote = entry.get("quote") if isinstance(entry.get("quote"), dict) else {}
    if str(quote.get("text", "")).strip() and quote.get("approved_text_exact") is True:
        score += 20
    anon = entry.get("anonymization") if isinstance(entry.get("anonymization"), dict) else {}
    if anon.get("reviewed") is True and (
            consent.get("name_use", "anonymous") != "anonymous"
            or anon.get("identifiers_removed") is True):
        score += 20
    if consent.get("channels"):
        score += 10
    return {"score": score, "blockers": blockers,
            "publishable": score >= 80 and not blockers}


def load_entries(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else [data]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["validate", "score", "gate", "summary"])
    parser.add_argument("file")
    parser.add_argument("--today", help="ISO date override (testing)")
    parser.add_argument("--channel", help="gate: channel about to publish on")
    args = parser.parse_args(argv)
    today = _parse_date(args.today) if args.today else date.today()
    if args.today and today is None:
        parser.error("--today must be an ISO date")
    entries = load_entries(args.file)
    exit_code = 0
    for entry in entries:
        blockers, warnings = validate_entry(entry, today)
        result = score_entry(entry, today)
        label = entry.get("id", "<no id>") if isinstance(entry, dict) else "<invalid>"
        if args.command == "validate":
            print(f"{label}: {'OK' if not blockers else 'BLOCKED'}")
            for b in blockers:
                print(f"  BLOCKER: {b}")
            for w in warnings:
                print(f"  warning: {w}")
            if blockers:
                exit_code = 2
        elif args.command == "score":
            print(f"{label}: score={result['score']} publishable={result['publishable']}")
        elif args.command == "gate":
            channel_ok = True
            if args.channel:
                consent = entry.get("consent") if isinstance(entry, dict) else {}
                channel_ok = args.channel in ((consent or {}).get("channels") or [])
                if not channel_ok:
                    print(f"  BLOCKER: channel {args.channel!r} not in consent")
            publish = result["publishable"] and channel_ok
            print(f"{label}: {'PUBLISH' if publish else 'DO NOT PUBLISH'} "
                  f"(score={result['score']}, blockers={len(blockers)})")
            if not publish:
                exit_code = 2
        elif args.command == "summary":
            print(f"{label} [{entry.get('track', '?')}] {entry.get('alias', '')} — "
                  f"score={result['score']} blockers={len(blockers)} "
                  f"warnings={len(warnings)}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
