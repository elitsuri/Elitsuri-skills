#!/usr/bin/env python3
"""No-show rescue engine for a local business (Hebrew-first protocol).

Deterministic, offline, stdlib-only. The ledger holds internal slugs and
operational facts only -- never names, phones, emails or addresses. This
tool plans reminders, gates outgoing messages, ranks a waitlist for a
freed slot (one offer at a time, never a blast) and reports honest
no-show rates with denominators. It never sends anything itself.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta

STATUSES = {"booked", "confirmed", "completed", "no_show",
            "cancelled", "cancelled_late"}
ACTIVE = {"booked", "confirmed"}
RESOLVED = {"completed", "no_show", "cancelled_late"}
BANNED_KEY_PARTS = ("phone", "email", "e_mail", "address", "secret",
                    "password", "token", "id_number", "passport",
                    "credit_card", "teudat", "surname")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# Israeli mobile/landline, local or +972, with optional separators.
PHONE_RE = re.compile(
    r"(?:\+972[-\s]?|0)(?:5\d|[2-9])[-\s]?\d{3}[-\s]?\d{4}\b"
    r"|(?:\+972[-\s]?|0)[2-9][-\s]?\d{7}\b")
ID_RE = re.compile(r"\b\d{9}\b")  # 9-digit national-id-shaped value
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
QUIET_START, QUIET_END = 21, 8          # no direct messages 21:00-08:00
MAX_REMINDERS = 3
MAX_WAITLIST_OFFERS = 3   # unanswered offers before owner review
# (stage name, window upper bound hours, window lower bound hours).
# Stage names are nominal: confirm_24h may go out up to 48h ahead, so
# templates must name the actual day/date, never "tomorrow"/"today".
STAGES = [("value_72h", 96.0, 48.0),
          ("confirm_24h", 48.0, 6.0),
          ("directions_3h", 6.0, 0.5)]
STAGE_NAMES = [s[0] for s in STAGES]


def parse_dt(value):
    return datetime.fromisoformat(value)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def find_pii(obj, path="$"):
    """Return paths of PII-looking keys/values. Values are never echoed."""
    hits = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            low = str(key).lower()
            if (any(part in low for part in BANNED_KEY_PARTS)
                    or low == "name" or low.endswith("_name")
                    or low.startswith("name_")
                    or EMAIL_RE.search(str(key)) or PHONE_RE.search(str(key))):
                hits.append(f"{path}.{key}")
            hits += find_pii(val, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            hits += find_pii(val, f"{path}[{i}]")
    elif isinstance(obj, str):
        if EMAIL_RE.search(obj) or PHONE_RE.search(obj) or ID_RE.search(obj):
            hits.append(path)
    return hits


def _check_bool(errors, owner, obj, field):
    if field in obj and not isinstance(obj[field], bool):
        errors.append(f"{owner}: {field} must be true/false, "
                      f"not {type(obj[field]).__name__}")


def validate(ledger):
    errors = []
    if not isinstance(ledger, dict):
        return ["ledger must be a JSON object"]
    for hit in find_pii(ledger):
        errors.append(f"PII-like field rejected at {hit} (value not shown)")
    appts = ledger.get("appointments")
    if not isinstance(appts, list):
        errors.append("appointments must be a list")
        appts = []
    seen = set()
    for a in appts:
        if not isinstance(a, dict):
            errors.append("each appointment must be an object")
            continue
        aid = a.get("id")
        if not isinstance(aid, str) or not aid or aid in seen:
            errors.append(f"appointment id missing, non-string or "
                          f"duplicated: {aid!r}")
        seen.add(aid)
        if not isinstance(a.get("service"), str) or not a.get("service"):
            errors.append(f"{aid}: service must be a non-empty slug")
        if a.get("status") not in STATUSES:
            errors.append(f"{aid}: unknown status {a.get('status')!r}")
        for field in ("starts_at", "booked_at"):
            try:
                dt = parse_dt(a[field])
                if dt.tzinfo is not None:
                    errors.append(f"{aid}: {field} must be naive business "
                                  f"local time (no timezone offset)")
            except (KeyError, TypeError, ValueError):
                errors.append(f"{aid}: {field} must be ISO datetime")
        if not _is_number(a.get("duration_min")) or a["duration_min"] <= 0:
            errors.append(f"{aid}: duration_min must be a positive number")
        if not _is_number(a.get("value_ils", 0)) or a.get("value_ils", 0) < 0:
            errors.append(f"{aid}: value_ils must be a number >= 0")
        for field in ("reminders_sent", "previous_no_shows"):
            if not _is_int(a.get(field, 0)) or a.get(field, 0) < 0:
                errors.append(f"{aid}: {field} must be an integer >= 0")
        stages = a.get("stages_sent", [])
        if (not isinstance(stages, list)
                or any(s not in STAGE_NAMES for s in stages)
                or len(set(stages)) != len(stages)):
            errors.append(f"{aid}: stages_sent must be a list of distinct "
                          f"stage names {STAGE_NAMES}")
        for field in ("consent", "opted_out", "first_visit", "recovered"):
            _check_bool(errors, aid, a, field)
    waitlist = ledger.get("waitlist", [])
    if not isinstance(waitlist, list):
        errors.append("waitlist must be a list")
        waitlist = []
    for w in waitlist:
        if not isinstance(w, dict):
            errors.append("each waitlist entry must be an object")
            continue
        wid = w.get("id")
        if not isinstance(wid, str) or not wid:
            errors.append("waitlist entry id must be a non-empty slug")
        if not isinstance(w.get("service"), str) or not w.get("service"):
            errors.append(f"{wid}: service must be a non-empty slug")
        if not _is_number(w.get("duration_min")) or w["duration_min"] <= 0:
            errors.append(f"{wid}: duration_min must be a positive number")
        if not _is_number(w.get("min_notice_hours", 0)) \
                or w.get("min_notice_hours", 0) < 0:
            errors.append(f"{wid}: min_notice_hours must be a number >= 0")
        if not _is_int(w.get("offers_sent", 0)) or w.get("offers_sent", 0) < 0:
            errors.append(f"{wid}: offers_sent must be an integer >= 0")
        declined = w.get("declined_slots", [])
        if not isinstance(declined, list) \
                or any(not isinstance(s, str) for s in declined):
            errors.append(f"{wid}: declined_slots must be a list of slot ids")
        if "waiting_since" in w:
            try:
                datetime.fromisoformat(w["waiting_since"])
            except (TypeError, ValueError):
                errors.append(f"{wid}: waiting_since must be an ISO date")
        window = w.get("time_window")
        if window is not None and (
                not isinstance(window, list) or len(window) != 2
                or any(not isinstance(t, str) or not HHMM_RE.match(t)
                       for t in window)):
            errors.append(f"{wid}: time_window must be [\"HH:MM\", \"HH:MM\"]")
        for field in ("consent", "opted_out"):
            _check_bool(errors, wid, w, field)
    return errors


def risk(appt, as_of):
    """Explainable 0-100 no-show risk score with named reasons."""
    score, reasons = 0, []
    if appt.get("first_visit"):
        score += 15; reasons.append("first_visit:+15")
    prev = appt.get("previous_no_shows", 0)
    if prev:
        pts = min(30, 15 * prev)
        score += pts; reasons.append(f"previous_no_shows x{prev}:+{pts}")
    try:
        lead_days = (parse_dt(appt["starts_at"])
                     - parse_dt(appt["booked_at"])).days
    except (KeyError, TypeError, ValueError):
        lead_days = 0
    if lead_days >= 14:
        score += 15; reasons.append(f"booked {lead_days}d ahead:+15")
    elif lead_days >= 7:
        score += 8; reasons.append(f"booked {lead_days}d ahead:+8")
    if appt.get("status") == "booked":
        score += 15; reasons.append("not_yet_confirmed:+15")
    hours_until = (parse_dt(appt["starts_at"]) - as_of).total_seconds() / 3600
    if 0 < hours_until <= 48 and appt.get("reminders_sent", 0) == 0 \
            and not appt.get("stages_sent"):
        score += 10; reasons.append("no_reminder_within_48h:+10")
    if 17 <= parse_dt(appt["starts_at"]).hour < 20:
        score += 5; reasons.append("prime_evening_slot:+5")
    if appt.get("duration_min", 0) >= 90:
        score += 5; reasons.append("long_appointment:+5")
    if appt.get("value_ils", 0) >= 600:
        score += 5; reasons.append("high_value_slot:+5")
    score = min(100, score)
    band = "high" if score >= 55 else "medium" if score >= 30 else "low"
    return {"id": appt.get("id"), "score": score, "band": band,
            "reasons": reasons}


def in_quiet_hours(moment):
    return moment.hour >= QUIET_START or moment.hour < QUIET_END


def quiet_defer_until(moment):
    nxt = moment.replace(hour=QUIET_END, minute=0, second=0, microsecond=0)
    if moment.hour >= QUIET_START:
        nxt += timedelta(days=1)
    return nxt


def message_gate(consent, opted_out, reminders_sent, moment,
                 deposit_threat=False, incentive=False):
    """Hard gate before any direct message. Returns list of block reasons."""
    blocks = []
    if consent is not True:
        blocks.append("no_consent_for_direct_message")
    if opted_out:
        blocks.append("customer_opted_out")
    if reminders_sent >= MAX_REMINDERS:
        blocks.append(f"reminder_cap_reached ({MAX_REMINDERS})")
    if in_quiet_hours(moment):
        blocks.append("quiet_hours_21_to_08")
    if deposit_threat:
        blocks.append("deposit_threat_wording_forbidden")
    if incentive:
        blocks.append("incentive_for_showing_up_forbidden")
    return blocks


def _stage_already_sent(appt, idx, stage):
    """stages_sent is the source of truth. The count fallback exists only
    for legacy ledgers; it cannot tell WHICH stages were sent, so new
    ledgers must record stages_sent (a late booking's first reminder is
    confirm_24h, not value_72h -- count alone would resend it)."""
    if "stages_sent" in appt:
        return stage in appt["stages_sent"]
    return appt.get("reminders_sent", 0) > idx


def plan(ledger, as_of):
    """Reminder actions due now, plus deferrals and at-risk appointments."""
    actions, deferred, at_risk = [], [], []
    for a in ledger.get("appointments", []):
        if a.get("status") not in ACTIVE:
            continue
        start = parse_dt(a["starts_at"])
        hours_until = (start - as_of).total_seconds() / 3600
        r = risk(a, as_of)
        if r["band"] == "high" and 0 < hours_until <= 72:
            at_risk.append(r)
        if hours_until <= 0:
            continue
        for idx, (stage, upper, lower) in enumerate(STAGES):
            if lower < hours_until <= upper:
                if _stage_already_sent(a, idx, stage):
                    break
                sent = max(a.get("reminders_sent", 0),
                           len(a.get("stages_sent", [])))
                blocks = message_gate(a.get("consent", False),
                                      a.get("opted_out", False), sent, as_of)
                entry = {"id": a["id"], "stage": stage,
                         "starts_at": a["starts_at"],
                         "hours_until": round(hours_until, 1),
                         "risk": r["score"], "risk_band": r["band"],
                         "record_after_send": f"append '{stage}' to "
                                              f"stages_sent and increment "
                                              f"reminders_sent"}
                if blocks == ["quiet_hours_21_to_08"]:
                    defer = quiet_defer_until(as_of)
                    if defer < start:
                        entry["defer_until"] = defer.isoformat()
                    else:
                        entry["blocked"] = ["slot_starts_before_quiet_"
                                            "hours_end"]
                    deferred.append(entry)
                elif blocks:
                    entry["blocked"] = blocks
                    deferred.append(entry)
                else:
                    actions.append(entry)
                break
    actions.sort(key=lambda e: (-e["risk"], e["hours_until"]))
    return {"as_of": as_of.isoformat(), "send_now": actions,
            "deferred_or_blocked": deferred, "at_risk": at_risk}


def _in_window(hhmm, window):
    start, end = window
    if start <= end:
        return start <= hhmm <= end
    return hhmm >= start or hhmm <= end  # overnight window, e.g. 22:00-02:00


def backfill(ledger, appointment_id, as_of, offer_window_min=30):
    """Rank waitlist for a freed slot. Only the first person gets an offer
    now; the rest queue. Nobody is auto-booked -- a human 'yes' books.
    After sending an offer, record offers_sent+1 and
    last_offer_slot=<slot id> so a rerun moves to the next person."""
    slot = next((a for a in ledger.get("appointments", [])
                 if a.get("id") == appointment_id), None)
    if slot is None:
        return {"error": f"appointment {appointment_id} not found"}
    if slot.get("status") not in ("cancelled", "cancelled_late", "no_show"):
        return {"error": f"slot {appointment_id} is not freed "
                         f"(status={slot.get('status')})"}
    start = parse_dt(slot["starts_at"])
    notice_h = (start - as_of).total_seconds() / 3600
    if notice_h <= 0:
        return {"error": "slot already started; cannot backfill"}
    ranked, excluded = [], []
    for w in ledger.get("waitlist", []):
        wid = w.get("id")
        if w.get("consent") is not True or w.get("opted_out"):
            excluded.append({"id": wid, "why": "no_consent_or_opted_out"})
            continue
        if appointment_id in w.get("declined_slots", []):
            excluded.append({"id": wid, "why": "already_declined_this_slot"})
            continue
        if w.get("last_offer_slot") == appointment_id:
            excluded.append({"id": wid, "why": "already_offered_this_slot"})
            continue
        if w.get("offers_sent", 0) >= MAX_WAITLIST_OFFERS:
            excluded.append({"id": wid,
                             "why": "offer_cap_reached_owner_review"})
            continue
        if w.get("service") not in (slot.get("service"), "any"):
            excluded.append({"id": wid, "why": "service_mismatch"})
            continue
        if w["duration_min"] > slot["duration_min"]:
            excluded.append({"id": wid, "why": "needs_longer_than_slot"})
            continue
        if notice_h < w.get("min_notice_hours", 0):
            excluded.append({"id": wid, "why": "not_enough_notice"})
            continue
        window = w.get("time_window")
        if window and not _in_window(start.strftime("%H:%M"), window):
            excluded.append({"id": wid, "why": "outside_time_window"})
            continue
        score, reasons = 0, []
        try:
            waited = max(0, (as_of.date() - datetime.fromisoformat(
                w["waiting_since"]).date()).days)
        except (KeyError, TypeError, ValueError):
            waited = 0
        score += min(40, waited * 4)
        reasons.append(f"waiting {waited}d")
        if w["duration_min"] == slot["duration_min"]:
            score += 25; reasons.append("exact_duration_fit")
        elif w["duration_min"] >= slot["duration_min"] * 0.75:
            score += 12; reasons.append("close_duration_fit")
        if w.get("service") == slot.get("service"):
            score += 20; reasons.append("exact_service")
        if notice_h >= 24:
            score += 10; reasons.append("comfortable_notice")
        ranked.append({"id": wid, "score": score, "reasons": reasons})
    # Ties keep ledger order (stable sort) -- first listed, first offered.
    ranked.sort(key=lambda e: -e["score"])
    offer = None
    if ranked and in_quiet_hours(as_of):
        defer = quiet_defer_until(as_of)
        if defer < start:
            offer = {"to": ranked[0]["id"], "action": "defer_offer",
                     "defer_until": defer.isoformat(),
                     "note": "quiet hours: do not message now"}
        else:
            offer = {"action": "no_offer_possible",
                     "note": "slot starts before quiet hours end; "
                             "do not message at night to fill it"}
    elif ranked:
        notice_min = int(notice_h * 60)
        expiry = max(1, min(offer_window_min, notice_min))
        offer = {"to": ranked[0]["id"], "action": "send_offer_now",
                 "expires_in_min": expiry,
                 "record_after_send": "increment offers_sent, set "
                                      f"last_offer_slot='{appointment_id}'",
                 "note": "one offer at a time; book only on explicit yes; "
                         "on no/timeout record declined_slots and move to "
                         "next in queue"}
        if notice_min < 60:
            offer["warning"] = "very_short_notice"
    return {"slot": appointment_id, "starts_at": slot["starts_at"],
            "notice_hours": round(notice_h, 1), "ranked": ranked,
            "offer": offer, "queued": [r["id"] for r in ranked[1:]],
            "excluded": excluded}


def report(ledger, month, as_of):
    if not MONTH_RE.match(month or ""):
        return {"error": "month must be YYYY-MM"}
    appts = [a for a in ledger.get("appointments", [])
             if a["starts_at"][:7] == month]
    counts = {s: sum(1 for a in appts if a["status"] == s) for s in STATUSES}
    resolved = sum(counts[s] for s in RESOLVED)
    # `recovered` marks the NEW refilled appointment; it counts as a
    # rescued slot only once completed. Booked/confirmed ones are
    # reported separately so the same slot is never double-counted.
    recovered = [a for a in appts
                 if a.get("recovered") and a["status"] == "completed"]
    recovered_upcoming = [a for a in appts
                          if a.get("recovered") and a["status"] in ACTIVE]
    reminded = [a for a in appts if a["status"] in RESOLVED
                and (a.get("reminders_sent", 0) >= 1 or a.get("stages_sent"))]
    unconfirmed_soon = [
        a["id"] for a in ledger.get("appointments", [])
        if a["status"] == "booked"
        and 0 < (parse_dt(a["starts_at"]) - as_of).total_seconds() / 3600 <= 24]
    def rate(n, d):
        return {"n": n, "of": d,
                "pct": round(100 * n / d, 1) if d else None}
    return {
        "month": month, "counts": counts, "resolved": resolved,
        "no_show_rate": rate(counts["no_show"], resolved),
        "late_cancel_rate": rate(counts["cancelled_late"], resolved),
        "recovered_slots": len(recovered),
        "recovered_value_ils": sum(a.get("value_ils", 0) for a in recovered),
        "recovered_upcoming": len(recovered_upcoming),
        "reminder_coverage_of_resolved": rate(len(reminded), resolved),
        "unconfirmed_within_24h": unconfirmed_soon,
        "small_sample_warning": resolved < 20,
        "note": "rates always carry their denominator; under 20 resolved "
                "appointments treat the rate as unstable; pct is null "
                "when the denominator is 0",
    }


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "plan", "report"):
        sp = sub.add_parser(name)
        sp.add_argument("ledger")
        if name != "validate":
            sp.add_argument("--as-of", required=True,
                            help="ISO datetime, business local time")
        if name == "report":
            sp.add_argument("--month", required=True, help="YYYY-MM")
    sp = sub.add_parser("backfill")
    sp.add_argument("ledger"); sp.add_argument("appointment_id")
    sp.add_argument("--as-of", required=True)
    sp = sub.add_parser("check-message")
    sp.add_argument("--consent", action="store_true")
    sp.add_argument("--opted-out", action="store_true")
    sp.add_argument("--reminders-sent", type=int, default=0)
    sp.add_argument("--at", required=True, help="ISO datetime of sending")
    sp.add_argument("--deposit-threat", action="store_true")
    sp.add_argument("--incentive", action="store_true")
    args = p.parse_args(argv)

    if args.cmd == "check-message":
        if args.reminders_sent < 0:
            print(json.dumps({"allow": False,
                              "blocks": ["reminders_sent_must_be_>=_0"]},
                             ensure_ascii=False, indent=2))
            return 2
        blocks = message_gate(args.consent, args.opted_out,
                              args.reminders_sent, parse_dt(args.at),
                              args.deposit_threat, args.incentive)
        print(json.dumps({"allow": not blocks, "blocks": blocks},
                         ensure_ascii=False, indent=2))
        return 0 if not blocks else 3

    ledger = load(args.ledger)
    errors = validate(ledger)
    if errors:
        print(json.dumps({"valid": False, "errors": errors},
                         ensure_ascii=False, indent=2))
        return 2
    if args.cmd == "validate":
        print(json.dumps({"valid": True,
                          "appointments": len(ledger.get("appointments", [])),
                          "waitlist": len(ledger.get("waitlist", []))},
                         ensure_ascii=False, indent=2))
        return 0
    as_of = parse_dt(args.as_of)
    if as_of.tzinfo is not None:
        print(json.dumps({"error": "--as-of must be naive business local "
                                   "time"}, ensure_ascii=False, indent=2))
        return 2
    if args.cmd == "plan":
        out = plan(ledger, as_of)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 3 if out["at_risk"] else 0
    if args.cmd == "backfill":
        out = backfill(ledger, args.appointment_id, as_of)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2 if "error" in out else 0
    if args.cmd == "report":
        out = report(ledger, args.month, as_of)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if "error" in out:
            return 2
        return 3 if out["unconfirmed_within_24h"] else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
