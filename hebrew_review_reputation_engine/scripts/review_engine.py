#!/usr/bin/env python3
"""Hebrew review & reputation engine: honest metrics + request gate.

No fake reviews, no incentives, no review gating (asking only happy
customers), no personal data in the ledger. Fail-closed validation:
unknown or secret-like fields are rejected without echoing their values.
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import date

SECRET_RE = re.compile(r"(?i)(api[_-]?key|token|secret|password|credential|phone|email|full[_-]?name|address|id[_-]?number)")
TOP_FIELDS = {"business_alias", "reviews", "requests"}
REVIEW_FIELDS = {"id", "date", "rating", "source", "responded", "response_date", "themes", "status"}
REQUEST_FIELDS = {"id", "date", "channel", "consent", "outcome"}
SOURCES = {"google", "facebook", "other"}
STATUSES = {"open", "responded", "escalated", "resolved", "flagged_fake"}
CHANNELS = {"whatsapp", "sms", "email", "in_person", "qr"}
OUTCOMES = {"sent", "reviewed", "declined", "no_response", "complained"}
THEME_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
PASSIVE_CHANNELS = {"qr", "in_person"}


class LedgerError(ValueError):
    pass


def _check_fields(obj, allowed, where):
    if not isinstance(obj, dict):
        raise LedgerError(f"{where}: must be an object")
    for key in obj:
        if SECRET_RE.search(key):
            raise LedgerError(f"{where}: forbidden field present (value not shown)")
        if key not in allowed:
            raise LedgerError(f"{where}: unknown field '{key}'")


def _parse_date(value, where):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise LedgerError(f"{where}: date must be YYYY-MM-DD")


def validate(ledger):
    _check_fields(ledger, TOP_FIELDS, "ledger")
    alias = ledger.get("business_alias")
    if not isinstance(alias, str) or not alias.strip() or len(alias) > 60:
        raise LedgerError("business_alias: non-empty string up to 60 chars required")
    if "@" in alias or re.search(r"\d{7,}", alias):
        raise LedgerError("business_alias: must be an alias, not contact details")
    reviews = ledger.get("reviews", [])
    requests = ledger.get("requests", [])
    if not isinstance(reviews, list) or not isinstance(requests, list):
        raise LedgerError("reviews/requests must be lists")
    seen = set()
    for i, r in enumerate(reviews):
        where = f"reviews[{i}]"
        _check_fields(r, REVIEW_FIELDS, where)
        rid = r.get("id")
        if not isinstance(rid, str) or not ID_RE.match(rid) or rid in seen:
            raise LedgerError(f"{where}: unique non-empty id required")
        seen.add(rid)
        _parse_date(r.get("date"), where)
        rating = r.get("rating")
        if not isinstance(rating, int) or isinstance(rating, bool) or not 1 <= rating <= 5:
            raise LedgerError(f"{where}: rating must be an integer 1-5")
        if r.get("source") not in SOURCES:
            raise LedgerError(f"{where}: source must be one of {sorted(SOURCES)}")
        if not isinstance(r.get("responded"), bool):
            raise LedgerError(f"{where}: responded must be boolean")
        if r.get("status", "open") not in STATUSES:
            raise LedgerError(f"{where}: invalid status")
        status = r.get("status", "open")
        if r["responded"]:
            if not r.get("response_date"):
                raise LedgerError(f"{where}: responded reviews require response_date")
            if _parse_date(r["response_date"], where) < _parse_date(r["date"], where):
                raise LedgerError(f"{where}: response_date before review date")
            if status in ("open", "escalated", "flagged_fake"):
                raise LedgerError(f"{where}: status inconsistent with responded=true")
        else:
            if r.get("response_date"):
                raise LedgerError(f"{where}: response_date without responded=true")
            if status == "responded":
                raise LedgerError(f"{where}: status=responded requires responded=true")
        themes = r.get("themes", [])
        if not isinstance(themes, list) or any(not isinstance(t, str) or not THEME_RE.match(t) for t in themes):
            raise LedgerError(f"{where}: themes must be short lowercase slugs")
    seen = set()
    for i, q in enumerate(requests):
        where = f"requests[{i}]"
        _check_fields(q, REQUEST_FIELDS, where)
        qid = q.get("id")
        if not isinstance(qid, str) or not ID_RE.match(qid) or qid in seen:
            raise LedgerError(f"{where}: unique non-empty id required")
        seen.add(qid)
        _parse_date(q.get("date"), where)
        if q.get("channel") not in CHANNELS:
            raise LedgerError(f"{where}: invalid channel")
        if q.get("channel") in PASSIVE_CHANNELS:
            if not isinstance(q.get("consent"), bool):
                raise LedgerError(f"{where}: consent must be boolean")
        elif q.get("consent") is not True:
            raise LedgerError(f"{where}: direct review requests require recorded consent=true")
        if q.get("outcome", "sent") not in OUTCOMES:
            raise LedgerError(f"{where}: invalid outcome")
    return ledger


def report(ledger, as_of, month=None):
    validate(ledger)
    reviews = [r for r in ledger.get("reviews", []) if _parse_date(r["date"], "r") <= as_of]
    requests = [q for q in ledger.get("requests", []) if _parse_date(q["date"], "q") <= as_of]
    if month:
        if not re.match(r"^\d{4}-\d{2}$", month):
            raise LedgerError("month must be YYYY-MM")
        reviews = [r for r in reviews if r["date"][:7] == month]
        requests = [q for q in requests if q["date"][:7] == month]
    n = len(reviews)
    dist = Counter(r["rating"] for r in reviews)
    avg = round(sum(r["rating"] for r in reviews) / n, 2) if n else None
    responded = sum(1 for r in reviews if r["responded"])
    overdue_negative = [
        r["id"] for r in reviews
        if r["rating"] <= 2 and not r["responded"]
        and (as_of - _parse_date(r["date"], "r")).days >= 2
        and r.get("status", "open") not in ("resolved", "flagged_fake")
    ]
    unresponded = [r["id"] for r in reviews if not r["responded"] and r.get("status","open") not in ("resolved","flagged_fake")]
    themes = Counter(t for r in reviews for t in set(r.get("themes", [])))
    negative_themes = Counter(t for r in reviews if r["rating"] <= 2 for t in set(r.get("themes", [])))
    positive_themes = Counter(t for r in reviews if r["rating"] >= 4 for t in set(r.get("themes", [])))
    sent = len(requests)
    reviewed = sum(1 for q in requests if q.get("outcome") == "reviewed")
    return {
        "business_alias": ledger["business_alias"],
        "as_of": as_of.isoformat(),
        "reviews": n,
        "average_rating": avg,
        "distribution": {str(k): dist.get(k, 0) for k in range(1, 6)},
        "response_rate_pct": round(100 * responded / n, 1) if n else None,
        "unresponded_ids": unresponded,
        "overdue_negative_ids": overdue_negative,
        "top_themes": themes.most_common(5),
        "negative_themes": negative_themes.most_common(5),
        "positive_themes": positive_themes.most_common(5),
        "period_month": month,
        "requests_sent": sent,
        "requests_reviewed": reviewed,
        "request_conversion_pct": round(100 * reviewed / sent, 1) if sent else None,
        "small_sample_warning": n < 10,
        "note": "Averages with <10 reviews are unstable; report counts alongside.",
    }


def check_request(consent, incentive, satisfied_only, days_since_last, employee_or_family, channel="whatsapp"):
    """Gate before asking a customer for a review. Returns (verdict, reasons)."""
    reasons = []
    if employee_or_family:
        reasons.append("block: employees/family must not be asked to review the business")
    if incentive:
        reasons.append("block: incentives for reviews are forbidden")
    if satisfied_only:
        reasons.append("block: review gating (asking only satisfied customers) is forbidden")
    if not consent and channel not in PASSIVE_CHANNELS:
        reasons.append("block: no recorded consent to contact this customer")
    if days_since_last is not None and days_since_last < 90:
        reasons.append("block: asked within the last 90 days; respect the frequency cap")
    if reasons:
        return "block", reasons
    return "allow", ["ask once, neutrally, with a direct link; accept any rating"]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("report")
    pr.add_argument("ledger")
    pr.add_argument("--as-of", default=date.today().isoformat())
    pc = sub.add_parser("check-request")
    pc.add_argument("--consent", action="store_true")
    pc.add_argument("--incentive", action="store_true")
    pc.add_argument("--satisfied-only", action="store_true")
    pc.add_argument("--employee-or-family", action="store_true")
    pc.add_argument("--days-since-last", type=int, default=None)
    pc.add_argument("--channel", choices=sorted(CHANNELS), default="whatsapp")
    pr.add_argument("--month", default=None, help="YYYY-MM; monthly report instead of cumulative")
    args = p.parse_args(argv)
    try:
        if args.cmd == "report":
            with open(args.ledger, encoding="utf-8") as fh:
                ledger = json.load(fh)
            result = report(ledger, _parse_date(args.as_of, "--as-of"), month=args.month)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 3 if result["overdue_negative_ids"] else 0
        verdict, reasons = check_request(
            args.consent, args.incentive, args.satisfied_only,
            args.days_since_last, args.employee_or_family, channel=args.channel)
        print(json.dumps({"verdict": verdict, "reasons": reasons}, ensure_ascii=False, indent=2))
        return 0 if verdict == "allow" else 3
    except (LedgerError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
