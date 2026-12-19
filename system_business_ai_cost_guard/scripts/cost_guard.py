#!/usr/bin/env python3
"""AI cost guardrail ledger: budgets, burn rate, margin floor, spend gate.

Stdlib only. Never stores or prints credentials: secret-like keys anywhere
in the ledger are a validation error and their values are never echoed.
All amounts are ILS unless the ledger says otherwise (only ILS supported).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date, timedelta
from pathlib import Path

CATEGORIES = {"llm", "image", "video", "voice", "automation", "other"}
STATUSES = {"active", "paused", "done"}
SECRET_MARKERS = ("api_key", "apikey", "api-key", "token", "password", "secret",
                  "authorization", "credential", "private_key", "private-key")
LEDGER_KEYS = {"currency", "projects"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PROJECT_KEYS = {"id", "label", "status", "quoted_price_ils", "other_direct_costs_ils",
                "ai_budget_ils", "min_margin_pct", "warn_pct", "hard_stop_pct", "entries"}
ENTRY_KEYS = {"id", "date", "provider", "category", "cost_ils", "billable", "note"}


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _find_secret_keys(obj, path="") -> list[str]:
    hits = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if any(m in str(k).lower() for m in SECRET_MARKERS):
                hits.append(f"{path}{k}")
            hits += _find_secret_keys(v, f"{path}{k}.")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits += _find_secret_keys(v, f"{path}{i}.")
    return hits


def validate(ledger: dict, as_of: date) -> list[str]:
    errors: list[str] = []
    if not isinstance(ledger, dict):
        return ["ledger must be a JSON object"]
    for hit in _find_secret_keys(ledger):
        errors.append(f"secret-like key forbidden in ledger: {hit} (value not shown)")
    unknown_top = set(ledger) - LEDGER_KEYS
    if unknown_top:
        errors.append(f"unknown ledger keys {sorted(unknown_top)}")
    if ledger.get("currency", "ILS") != "ILS":
        errors.append("only currency ILS is supported; convert amounts before recording")
    projects = ledger.get("projects")
    if not isinstance(projects, list) or not projects:
        return errors + ["projects must be a non-empty list"]
    seen_projects: set[str] = set()
    for p in projects:
        if not isinstance(p, dict):
            errors.append("each project must be an object")
            continue
        pid = p.get("id")
        tag = pid if isinstance(pid, str) and pid else "<missing id>"
        unknown = set(p) - PROJECT_KEYS
        if unknown:
            errors.append(f"{tag}: unknown project keys {sorted(unknown)}")
        if not isinstance(pid, str) or not pid.strip():
            errors.append("project id must be a non-empty string")
        elif pid in seen_projects:
            errors.append(f"duplicate project id: {pid}")
        seen_projects.add(str(pid))
        if "label" in p and not isinstance(p["label"], str):
            errors.append(f"{tag}: label must be a string")
        if p.get("status", "active") not in STATUSES:
            errors.append(f"{tag}: status must be one of {sorted(STATUSES)}")
        for field in ("quoted_price_ils", "ai_budget_ils"):
            if not _is_number(p.get(field)) or p[field] <= 0:
                errors.append(f"{tag}: {field} must be a number > 0")
        if not _is_number(p.get("other_direct_costs_ils", 0)) or p.get("other_direct_costs_ils", 0) < 0:
            errors.append(f"{tag}: other_direct_costs_ils must be a number >= 0")
        for field, default in (("min_margin_pct", 0), ("warn_pct", 70), ("hard_stop_pct", 100)):
            v = p.get(field, default)
            if not _is_number(v) or not (0 <= v <= 100):
                errors.append(f"{tag}: {field} must be between 0 and 100")
        if _is_number(p.get("warn_pct", 70)) and _is_number(p.get("hard_stop_pct", 100)) \
                and p.get("warn_pct", 70) >= p.get("hard_stop_pct", 100):
            errors.append(f"{tag}: warn_pct must be below hard_stop_pct")
        entries = p.get("entries", [])
        if not isinstance(entries, list):
            errors.append(f"{tag}: entries must be a list")
            continue
        seen_entries: set[str] = set()
        for e in entries:
            if not isinstance(e, dict):
                errors.append(f"{tag}: each entry must be an object")
                continue
            eid = e.get("id")
            etag = f"{tag}/{eid if isinstance(eid, str) and eid else '<missing id>'}"
            unknown = set(e) - ENTRY_KEYS
            if unknown:
                errors.append(f"{etag}: unknown entry keys {sorted(unknown)}")
            if not isinstance(eid, str) or not eid.strip():
                errors.append(f"{tag}: entry id must be a non-empty string")
            elif eid in seen_entries:
                errors.append(f"{tag}: duplicate entry id {eid} (possible double recording)")
            seen_entries.add(str(eid))
            if not DATE_RE.match(str(e.get("date", ""))):
                errors.append(f"{etag}: date must be YYYY-MM-DD")
            else:
                try:
                    d = date.fromisoformat(str(e["date"]))
                    if d > as_of:
                        errors.append(f"{etag}: date {d} is after as_of {as_of}")
                except ValueError:
                    errors.append(f"{etag}: date must be a real YYYY-MM-DD date")
            if "note" in e and not isinstance(e["note"], str):
                errors.append(f"{etag}: note must be a string")
            if e.get("category") not in CATEGORIES:
                errors.append(f"{etag}: category must be one of {sorted(CATEGORIES)}")
            if not _is_number(e.get("cost_ils")) or e["cost_ils"] < 0:
                errors.append(f"{etag}: cost_ils must be a number >= 0")
            if not isinstance(e.get("provider"), str) or not e["provider"].strip():
                errors.append(f"{etag}: provider must be a non-empty string")
            if "billable" in e and not isinstance(e["billable"], bool):
                errors.append(f"{etag}: billable must be true/false")
    return errors


def project_report(p: dict, as_of: date) -> dict:
    entries = [e for e in p.get("entries", []) if date.fromisoformat(e["date"]) <= as_of]
    spent = round(sum(e["cost_ils"] for e in entries), 2)
    billable = round(sum(e["cost_ils"] for e in entries if e.get("billable")), 2)
    budget = float(p["ai_budget_ils"])
    quoted = float(p["quoted_price_ils"])
    other = float(p.get("other_direct_costs_ils", 0))
    remaining = round(budget - spent, 2)
    pct_raw = spent / budget * 100 if budget else 0.0
    pct_used = round(pct_raw, 1)
    # Billable spend is reimbursed by the client, so it does not eat margin.
    margin_raw = (quoted - other - (spent - billable)) / quoted * 100
    margin_pct = round(margin_raw, 1)
    week_start = as_of - timedelta(days=7)
    burn_7d = round(sum(e["cost_ils"] for e in entries
                        if week_start < date.fromisoformat(e["date"]) <= as_of), 2)
    daily_raw = burn_7d / 7
    daily_burn = round(daily_raw, 2)
    days_left = round(remaining / daily_raw, 1) if daily_raw > 0 and remaining > 0 else None
    by_category: dict[str, float] = {}
    for e in entries:
        by_category[e["category"]] = round(by_category.get(e["category"], 0) + e["cost_ils"], 2)
    warn_pct, hard_pct = float(p.get("warn_pct", 70)), float(p.get("hard_stop_pct", 100))
    min_margin = float(p.get("min_margin_pct", 0))
    reasons: list[str] = []
    if p.get("status", "active") != "active":
        status = p["status"]
    elif pct_raw >= hard_pct:
        status = "blocked"
        reasons.append(f"התקציב נוצל {pct_used}% (סף עצירה {hard_pct}%)")
    elif margin_raw < min_margin:
        status = "blocked"
        reasons.append(f"הרווחיות {margin_pct}% מתחת לרצפה {min_margin}%")
    elif pct_raw >= warn_pct or (days_left is not None and days_left < 14):
        status = "warn"
        if pct_raw >= warn_pct:
            reasons.append(f"התקציב נוצל {pct_used}% (סף אזהרה {warn_pct}%)")
        if days_left is not None and days_left < 14:
            reasons.append(f"בקצב הנוכחי התקציב ייגמר בעוד כ-{days_left} ימים")
    else:
        status = "ok"
    return {
        "id": p["id"], "label": p.get("label", p["id"]), "status": status,
        "spent_ils": spent, "billable_ils": billable, "budget_ils": budget,
        "remaining_ils": remaining, "pct_used": pct_used, "margin_pct": margin_pct,
        "min_margin_pct": min_margin, "burn_7d_ils": burn_7d,
        "daily_burn_ils": daily_burn, "days_left_at_burn": days_left,
        "projected_30d_total_ils": round(spent + daily_raw * 30, 2),
        "by_category": by_category, "reasons": reasons,
    }


def check_spend(p: dict, amount: float, billable: bool, as_of: date) -> dict:
    """Gate one proposed spend. Returns decision allow|needs_approval|block."""
    if not _is_number(amount) or amount <= 0:
        return {"decision": "block", "reasons": ["הסכום חייב להיות מספר חיובי"]}
    rep = project_report(p, as_of)
    if p.get("status", "active") != "active":
        return {"decision": "block", "reasons": [f"הפרויקט במצב {p['status']} — אין הוצאות חדשות"],
                "report": rep}
    new_spent = rep["spent_ils"] + amount
    new_pct_raw = new_spent / rep["budget_ils"] * 100
    new_pct = round(new_pct_raw, 1)
    quoted, other = float(p["quoted_price_ils"]), float(p.get("other_direct_costs_ils", 0))
    new_billable = rep["billable_ils"] + (amount if billable else 0)
    new_margin_raw = (quoted - other - (new_spent - new_billable)) / quoted * 100
    new_margin = round(new_margin_raw, 1)
    hard_pct = float(p.get("hard_stop_pct", 100))
    warn_pct = float(p.get("warn_pct", 70))
    reasons, decision = [], "allow"
    if new_pct_raw >= hard_pct:
        decision = "block"
        reasons.append(f"ההוצאה תביא לניצול {new_pct}% (סף עצירה {hard_pct}%) — נדרש אישור מפורש והגדלת תקציב")
    if new_margin_raw < rep["min_margin_pct"]:
        decision = "block"
        reasons.append(f"ההוצאה תוריד רווחיות ל-{new_margin}% (רצפה {rep['min_margin_pct']}%)")
    if decision == "allow" and new_pct_raw >= warn_pct:
        decision = "needs_approval"
        reasons.append(f"ההוצאה תחצה את סף האזהרה: ניצול {new_pct}%")
    if decision == "allow":
        reasons.append(f"בתוך התקציב: ניצול צפוי {new_pct}%, רווחיות צפויה {new_margin}%")
    return {"decision": decision, "project": p["id"], "amount_ils": amount,
            "billable": billable, "new_pct_used": new_pct,
            "new_margin_pct": new_margin, "reasons": reasons, "report": rep}


def _reject_constant(name: str):
    raise ValueError(f"non-finite number not allowed in ledger: {name}")


def load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      parse_constant=_reject_constant)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AI cost guardrail ledger")
    ap.add_argument("command", choices=["validate", "report", "check"])
    ap.add_argument("ledger")
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--project")
    ap.add_argument("--amount", type=float)
    ap.add_argument("--billable", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        as_of = date.fromisoformat(args.as_of)
        ledger = load(args.ledger)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 1
    errors = validate(ledger, as_of)
    if errors:
        for e in errors:
            print(f"שגיאת אימות: {e}", file=sys.stderr)
        return 1
    if args.command == "validate":
        print("תקין: אין שגיאות אימות")
        return 0
    if args.command == "report":
        reports = [project_report(p, as_of) for p in ledger["projects"]]
        if args.json:
            print(json.dumps({"as_of": str(as_of), "projects": reports},
                             ensure_ascii=False, indent=2))
        else:
            for r in reports:
                print(f"{r['label']} [{r['status']}]: הוצא {r['spent_ils']} מתוך "
                      f"{r['budget_ils']} ₪ ({r['pct_used']}%), נותר {r['remaining_ils']} ₪, "
                      f"רווחיות {r['margin_pct']}%, קצב יומי {r['daily_burn_ils']} ₪")
                for reason in r["reasons"]:
                    print(f"  - {reason}")
        return 0
    # check
    if not args.project or args.amount is None:
        print("שגיאה: check דורש --project ו---amount", file=sys.stderr)
        return 1
    match = [p for p in ledger["projects"] if p["id"] == args.project]
    if not match:
        print(f"שגיאה: פרויקט לא נמצא: {args.project}", file=sys.stderr)
        return 1
    result = check_spend(match[0], args.amount, args.billable, as_of)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        label = {"allow": "מאושר", "needs_approval": "נדרש אישור", "block": "חסום"}[result["decision"]]
        print(f"{label}: " + "; ".join(result["reasons"]))
    return {"allow": 0, "needs_approval": 2, "block": 3}[result["decision"]]


if __name__ == "__main__":
    raise SystemExit(main())
