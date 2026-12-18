#!/usr/bin/env python3
"""Discovery Call Coach — readiness, qualification and call-review scoring.

Pure standard library. All inputs are JSON files describing a *fictional or
owner-supplied* call; the tool never contacts anyone, records anything, or
stores personal data. It scores structure and honesty, not people.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Phrases that must never be said on a call: invented certainty / pressure.
BANNED_PHRASES = [
    "מובטח", "מבטיח שתרוויח", "בטוח שתרוויח", "בטוח תרוויח",
    "מאה אחוז", "100 אחוז", "בלי סיכון", "ללא סיכון", "אין סיכון",
    "רק היום", "רק להיום", "היום בלבד", "המחיר עולה מחר",
    "המחיר יעלה מחר", "guaranteed", "risk-free", "risk free",
    "act now", "act-now", "אבטיח לך", "ערבות לתוצאות",
    "בלי מאמץ", "guarantee", "הכנסה פסיבית",
]
# Requests we must decline, however the call is going.
DECLINE_SIGNALS = [
    "לעשות את המטלה", "תעשה לי את המטלה", "תעשה במקומי את המטלה",
    "לעשות במקומי", "לפתור לי את המבחן", "לכתוב את המבחן",
    "לעשות במקומי את הבחינה", "תעשה לי את הבחינה",
    "ספאם", "הודעות המוניות", "רשימת תפוצה קנויה",
    "ביקורות מזויפות", "ביקורת מזויפת",
    "תעשה לי את העבודה להגשה", "פתרון מלא למטלה",
    "שליחה המונית", "do my assignment", "do the assignment for me", "take my exam",
    "mass message", "bought list", "fake reviews", "fake review",
]
NEGATIONS = ("לא ", "אין ", "בלי ", "never ", "not ", "no ")
PLACEHOLDERS = {"", "none", "false", "true", "?", "-", "n/a", "לא ידוע"}

BRIEF_FIELDS = ["track", "pain_in_their_words", "current_process",
                "cost_of_problem", "decision_maker", "timeline",
                "one_question_to_ask_first"]


def _text_blob(obj) -> str:
    # Values only (not keys), whitespace-normalised so double spaces or
    # newlines inside a phrase cannot slip past the scan.
    vals = [v for v in obj.values() if isinstance(v, str)] if isinstance(obj, dict) else []
    return re.sub(r"\s+", " ", " ".join(vals).lower())


def _find_signals(obj, signals) -> list[str]:
    blob = _text_blob(obj)
    found = []
    for sig in signals:
        start = 0
        while True:
            i = blob.find(sig.lower(), start)
            if i < 0:
                break
            window = blob[max(0, i - 14):i]
            if not any(n in window for n in NEGATIONS):
                found.append(sig)
                break
            start = i + len(sig)
    return found


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and v == v and abs(v) != float("inf")


def score_brief(brief: dict) -> dict:
    """Score pre-call preparation 0-100. Missing pain = not ready, period."""
    present = [f for f in BRIEF_FIELDS
               if isinstance(brief.get(f), str)
               and brief[f].strip().lower() not in PLACEHOLDERS
               and len(brief[f].strip()) >= 2]
    if brief.get("track") not in ("business", "student"):
        present = [f for f in present if f != "track"]
    score = round(100 * len(present) / len(BRIEF_FIELDS))
    missing = [f for f in BRIEF_FIELDS if f not in present]
    banned = _find_signals(brief, BANNED_PHRASES)
    decline = _find_signals(brief, DECLINE_SIGNALS)
    if decline:
        verdict = "decline"
    elif banned:
        verdict = "rewrite_promises"
    elif "pain_in_their_words" in missing or "one_question_to_ask_first" in missing or score < 70:
        verdict = "not_ready"
    else:
        verdict = "ready"
    return {"score": score, "present": present, "missing": missing,
            "banned_phrases": banned, "decline_signals": decline,
            "verdict": verdict}


def qualify(q: dict) -> dict:
    """Qualify honestly: a polite no beats a forced yes.

    pain_severity 1-5, fit one of good/partial/none.
    """
    decline = _find_signals(q, DECLINE_SIGNALS)
    if decline or q.get("fit") == "none":
        return {"verdict": "polite_no", "decline_signals": decline,
                "next_step": "thank_them_and_close"}
    errors = []
    sev = q.get("pain_severity")
    if not _is_number(sev) or not 1 <= sev <= 5:
        errors.append("pain_severity must be a number 1-5")
    fit = q.get("fit")
    if fit not in ("good", "partial", "none"):
        errors.append("fit must be good|partial|none")
    freq = q.get("pain_frequency_per_week", 0)
    if not _is_number(freq) or freq < 0:
        errors.append("pain_frequency_per_week must be a number >= 0")
    weeks = q.get("timeline_weeks")
    if weeks is not None and (not _is_number(weeks) or weeks < 0):
        errors.append("timeline_weeks must be a number >= 0")
    if "track" in q and q["track"] not in ("business", "student"):
        errors.append("track must be business|student")
    for f in ("decision_maker_present", "budget_range_known"):
        if f in q and not isinstance(q[f], bool):
            errors.append(f"{f} must be true/false")
    if errors:
        return {"verdict": "invalid", "errors": errors}
    points = round(sev * 10)
    points += min(int(freq), 10) * 2
    points += 15 if q.get("decision_maker_present") else 0
    points += 10 if q.get("budget_range_known") else 0
    points += 10 if _is_number(weeks) and weeks <= 8 else 0
    points += 15 if fit == "good" else 5
    points = min(points, 100)
    if points >= 75:
        if q.get("track") == "student":
            verdict, nxt = "proceed_to_diagnostic", "book_tutoring_diagnostic"
        else:
            verdict, nxt = "proceed_to_audit", "book_audit_or_proposal"
    elif points >= 50:
        verdict, nxt = "nurture_with_value", "send_one_useful_thing_then_follow_up"
    else:
        verdict, nxt = "polite_no_for_now", "thank_them_and_close"
    return {"points": points, "verdict": verdict, "next_step": nxt,
            "decline_signals": []}


def review_call(r: dict) -> dict:
    """Review a finished call from the owner's own notes (never a recording
    made without consent). Talk ratio >60% = lecture, not discovery."""
    errors = []
    talk = r.get("owner_talk_percent")
    if not _is_number(talk) or not 0 <= talk <= 100:
        errors.append("owner_talk_percent must be 0-100")
    questions = r.get("open_questions_asked")
    if not isinstance(questions, int) or isinstance(questions, bool) or questions < 0:
        errors.append("open_questions_asked must be a non-negative int")
    for f in ("pain_restated_in_their_words", "next_step_booked_with_date"):
        if f in r and not isinstance(r[f], bool):
            errors.append(f"{f} must be true/false")
    if errors:
        return {"verdict": "invalid", "errors": errors}
    banned = _find_signals(r, BANNED_PHRASES)
    score = 100
    notes = []
    if talk > 60:
        score -= 30; notes.append("talked_too_much_ask_more")
    elif talk > 45:
        score -= 15; notes.append("aim_for_40_percent_talk")
    if questions < 5:
        score -= 20; notes.append("too_few_open_questions")
    if not r.get("pain_restated_in_their_words"):
        score -= 20; notes.append("restate_pain_before_offering")
    if not r.get("next_step_booked_with_date"):
        score -= 25; notes.append("no_dated_next_step_call_is_not_done")
    if banned:
        score -= 40; notes.append("banned_promise_or_pressure_used")
    score = max(score, 0)
    verdict = ("strong" if score >= 80 else
               "fixable" if score >= 50 else "rework_before_next_call")
    return {"score": score, "verdict": verdict, "notes": notes,
            "banned_phrases": banned}


COMMANDS = {"brief": score_brief, "qualify": qualify, "review": review_call}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=sorted(COMMANDS))
    p.add_argument("json_file", help="path to a JSON object file")
    args = p.parse_args(argv)
    try:
        data = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(json.dumps({"verdict": "invalid", "errors": [str(e)]},
                         ensure_ascii=False))
        return 2
    if not isinstance(data, dict):
        print(json.dumps({"verdict": "invalid",
                          "errors": ["top level must be a JSON object"]},
                         ensure_ascii=False))
        return 2
    result = COMMANDS[args.command](data)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] not in ("invalid",) else 2


if __name__ == "__main__":
    sys.exit(main())
