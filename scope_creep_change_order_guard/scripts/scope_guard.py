#!/usr/bin/env python3
"""Scope-Creep Change-Order Guard.

Deterministic, offline ledger math for freelancers and small agencies.
It never contacts a client, never starts work, and never invents a price:
every number comes from the project ledger the user supplies.

Commands:
  validate <ledger.json>
  assess <ledger.json> [--as-of YYYY-MM-DD]
  check-change --hours H [--in-scope] [--written-approval] [--urgent]
               [--delays-milestone] [--goodwill-remaining H]
  change-order <ledger.json> --change-id ID
  report <ledger.json> [--client-safe]

Exit codes: 0 = ok / allow, 2 = invalid input, 3 = blocked or red risk.
"""
from __future__ import annotations

import argparse
import json
import datetime
import math
import sys
from pathlib import Path

STATUSES = {"requested", "approved", "rejected", "deferred", "done", "absorbed"}
# Statuses that represent work the client has agreed to pay for.
BILLABLE_STATUSES = {"approved", "done"}
# Statuses still waiting for a decision; their value is at risk, not earned.
PENDING_STATUSES = {"requested"}


class LedgerError(ValueError):
    pass


def _num(value, field: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LedgerError(f"{field} must be a number")
    if not math.isfinite(value) or value < minimum:
        raise LedgerError(f"{field} must be >= {minimum}")
    return float(value)


def load_ledger(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LedgerError(f"ledger not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise LedgerError(f"ledger is not valid JSON: {exc}") from None
    return validate_ledger(data)


def validate_ledger(data) -> dict:
    if not isinstance(data, dict):
        raise LedgerError("ledger must be a JSON object")
    for field in ("project", "currency", "contracted_hours", "hourly_rate"):
        if field not in data:
            raise LedgerError(f"missing required field: {field}")
    if not isinstance(data["project"], str) or not data["project"].strip():
        raise LedgerError("project must be a non-empty string")
    if not isinstance(data["currency"], str) or not data["currency"].strip():
        raise LedgerError("currency must be a non-empty string")
    _num(data["contracted_hours"], "contracted_hours", minimum=0.01)
    _num(data["hourly_rate"], "hourly_rate", minimum=0.01)
    for field, default in (("contingency_pct", 10), ("goodwill_hours_cap", 2),
                           ("hours_per_day", 6)):
        if field in data:
            _num(data[field], field)
        else:
            data[field] = default
    if data["contingency_pct"] > 100:
        raise LedgerError("contingency_pct must be <= 100")
    if data["hours_per_day"] <= 0:
        raise LedgerError("hours_per_day must be > 0")
    for field in ("deliverables", "exclusions"):
        value = data.setdefault(field, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise LedgerError(f"{field} must be a list of strings")
    changes = data.setdefault("changes", [])
    if not isinstance(changes, list):
        raise LedgerError("changes must be a list")
    seen_ids: set[str] = set()
    for i, change in enumerate(changes):
        where = f"changes[{i}]"
        if not isinstance(change, dict):
            raise LedgerError(f"{where} must be an object")
        for field in ("id", "title", "estimated_hours", "status"):
            if field not in change:
                raise LedgerError(f"{where} missing required field: {field}")
        if not isinstance(change["id"], str) or not change["id"].strip():
            raise LedgerError(f"{where}.id must be a non-empty string")
        if change["id"] in seen_ids:
            raise LedgerError(f"duplicate change id: {change['id']}")
        seen_ids.add(change["id"])
        if not isinstance(change["title"], str) or len(change["title"].strip()) < 8:
            raise LedgerError(
                f"{where}.title is too vague (min 8 chars); name the actual work")
        _num(change["estimated_hours"], f"{where}.estimated_hours")
        if "actual_hours" in change:
            _num(change["actual_hours"], f"{where}.actual_hours")
        if change["status"] not in STATUSES:
            raise LedgerError(
                f"{where}.status must be one of {sorted(STATUSES)}")
        if "billable" in change and not isinstance(change["billable"], bool):
            raise LedgerError(f"{where}.billable must be true or false")
        if "requested_on" in change:
            try:
                datetime.date.fromisoformat(change["requested_on"])
            except (TypeError, ValueError):
                raise LedgerError(
                    f"{where}.requested_on must be YYYY-MM-DD") from None
    return data


def _hours(change: dict) -> float:
    """Actual hours win over the estimate once work has happened."""
    return float(change.get("actual_hours", change["estimated_hours"]))


def _business_days_between(start: datetime.date, end: datetime.date) -> int:
    """Whole Mon-Fri days from start (exclusive) to end (inclusive)."""
    if end <= start:
        return 0
    days, cursor = 0, start
    while cursor < end:
        cursor += datetime.timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return days


def assess(data: dict, as_of: str | None = None) -> dict:
    validate_ledger(data)
    as_of_date = None
    if as_of is not None:
        try:
            as_of_date = datetime.date.fromisoformat(as_of)
        except (TypeError, ValueError):
            raise LedgerError("as_of must be YYYY-MM-DD") from None
    rate = float(data["hourly_rate"])
    contracted = float(data["contracted_hours"])
    contingency_hours = contracted * float(data["contingency_pct"]) / 100.0
    goodwill_cap = float(data["goodwill_hours_cap"])

    billable_h = absorbed_h = pending_h = deferred_h = 0.0
    leakage_h = 0.0  # done work nobody approved and nobody will pay for
    flags: list[str] = []
    titles: dict[str, str] = {}

    for change in data["changes"]:
        hours = _hours(change)
        status = change["status"]
        billable = change.get("billable", status in BILLABLE_STATUSES)
        key = " ".join(change["title"].lower().split())
        if key in titles:
            flags.append(
                f"possible duplicate: '{change['id']}' repeats '{titles[key]}' "
                f"({change['title']}) - merge before quoting twice")
        titles[key] = change["id"]

        if status == "absorbed" or change.get("billable") is False and status in (
                "approved", "done", "requested"):
            # Explicitly non-billable work is goodwill, whatever its
            # stage: it must stay visible, never vanish from the totals.
            if status == "requested":
                pending_h += hours
                flags.append(
                    f"{change['id']} is marked non-billable while still "
                    "requested; decide absorb vs. charge before starting")
            else:
                absorbed_h += hours
        elif status in BILLABLE_STATUSES and billable:
            billable_h += hours
            if status in ("approved", "done") and not change.get("approved_by"):
                flags.append(
                    f"{change['id']} is {status} but has no approved_by name; "
                    "a verbal yes is not a change order")
        elif status in PENDING_STATUSES:
            pending_h += hours
        elif status == "deferred":
            deferred_h += hours
        if status in PENDING_STATUSES and as_of_date and change.get("requested_on"):
            requested = datetime.date.fromisoformat(change["requested_on"])
            age = _business_days_between(requested, as_of_date)
            if age > 2:
                flags.append(
                    f"{change['id']} has waited {age} business days for a "
                    "decision; price it, defer it, or drop it in writing")
        # Rejected changes cost nothing and are counted nowhere.

        if status == "done" and billable and not change.get("approved_by"):
            leakage_h += hours
            flags.append(
                f"{change['id']} was done ({hours:g}h) with no recorded approver; "
                "that value is hard to invoice after the fact")

    extra_h = billable_h + absorbed_h + pending_h
    creep_pct = round(100.0 * extra_h / contracted, 1) if contracted else 0.0
    goodwill_remaining = round(max(0.0, goodwill_cap - absorbed_h), 2)
    contingency_remaining = round(contingency_hours - billable_h - absorbed_h, 2)

    if absorbed_h > goodwill_cap:
        flags.append(
            f"absorbed {absorbed_h:g}h exceeds the goodwill cap of "
            f"{goodwill_cap:g}h; the next small ask must be charged or deferred")
    if pending_h > contingency_hours and pending_h > 0:
        flags.append(
            f"pending requests ({pending_h:g}h) exceed the whole contingency "
            f"({contingency_hours:g}h); do not start any of them on a verbal yes")
    if contingency_remaining < 0:
        flags.append(
            f"contingency is overdrawn by {abs(contingency_remaining):g}h; "
            "renegotiate scope, price, or deadline before accepting more")

    if leakage_h > 0 or contingency_remaining < 0 or creep_pct >= 25:
        risk = "red"
    elif creep_pct >= 10 or pending_h > 0 or (goodwill_cap > 0 and absorbed_h >= goodwill_cap):
        risk = "amber"
    else:
        risk = "green"

    def money(hours: float) -> float:
        return round(hours * rate, 2)

    return {
        "project": data["project"],
        "currency": data["currency"],
        "contracted_hours": contracted,
        "hourly_rate": rate,
        "contingency_hours": round(contingency_hours, 2),
        "contingency_remaining_hours": contingency_remaining,
        "goodwill_cap_hours": goodwill_cap,
        "goodwill_remaining_hours": goodwill_remaining,
        "billable_change_hours": round(billable_h, 2),
        "billable_change_value": money(billable_h),
        "absorbed_hours": round(absorbed_h, 2),
        "absorbed_value_given_away": money(absorbed_h),
        "pending_hours": round(pending_h, 2),
        "pending_value_at_risk": money(pending_h),
        "deferred_hours": round(deferred_h, 2),
        "unapproved_done_hours": round(leakage_h, 2),
        "unapproved_done_value": money(leakage_h),
        "scope_creep_pct_of_contracted": creep_pct,
        "risk": risk,
        "flags": flags,
        "next_action": {
            "red": "Stop new extras. Send change orders for pending items, "
                   "invoice approved work, and renegotiate before continuing.",
            "amber": "Price every pending request in writing before starting; "
                     "protect the remaining goodwill and contingency.",
            "green": "Scope is under control. Keep logging every ask, "
                     "however small, so the ledger stays honest.",
        }[risk],
    }


def check_change(*, hours: float, in_scope: bool, written_approval: bool,
                 urgent: bool, delays_milestone: bool,
                 goodwill_remaining: float) -> dict:
    """Decide absorb / charge / defer / block for one new ask.

    The gate is deliberately boring: in-scope work proceeds; out-of-scope
    work needs a written yes before it starts; tiny asks may be absorbed
    only while goodwill remains; urgency never converts unpaid work into
    approved work, it only justifies asking for a same-day decision.
    """
    if not math.isfinite(hours) or hours <= 0:
        raise LedgerError("hours must be a finite number > 0")
    if not math.isfinite(goodwill_remaining) or goodwill_remaining < 0:
        raise LedgerError("goodwill_remaining must be finite and >= 0")
    if in_scope:
        return {"decision": "proceed_in_scope", "allow_start": True,
                "reason": "Covered by the contracted deliverables; log it "
                          "against the original scope, not as a change."}
    if written_approval:
        return {"decision": "charge", "allow_start": True,
                "reason": "Out of scope with written approval: issue the "
                          "change order, then start."}
    if hours <= goodwill_remaining and hours <= 2 and not delays_milestone:
        return {"decision": "absorb_goodwill", "allow_start": True,
                "reason": f"Small ask ({hours:g}h) inside the remaining "
                          f"goodwill ({goodwill_remaining:g}h). Log it as "
                          "absorbed so the cap stays visible; tell the client "
                          "it is a one-off courtesy, not new scope."}
    if delays_milestone:
        return {"decision": "defer_to_next_phase", "allow_start": False,
                "reason": "Out of scope, unapproved, and it delays a "
                          "milestone. Offer phase 2 or a paid change order "
                          "with a moved deadline - the client picks."}
    reason = ("Out of scope and not approved in writing. Send the priced "
              "change order and wait for the yes before starting.")
    if urgent:
        reason += (" Urgency means ask for a same-day decision; it does "
                   "not waive approval or payment.")
    return {"decision": "block_until_approved", "allow_start": False,
            "reason": reason}


def change_order(data: dict, change_id: str) -> str:
    validate_ledger(data)
    change = next((c for c in data["changes"] if c["id"] == change_id), None)
    if change is None:
        raise LedgerError(f"no change with id: {change_id}")
    if change["status"] in ("rejected", "absorbed"):
        raise LedgerError(
            f"change {change_id} is {change['status']}; a change order "
            "would contradict the recorded decision")
    if change.get("billable") is False:
        raise LedgerError(
            f"change {change_id} is recorded as non-billable; a priced "
            "change order would contradict that decision")
    hours = float(change["estimated_hours"])
    rate = float(data["hourly_rate"])
    price = round(hours * rate, 2)
    days = math.ceil(hours / float(data["hours_per_day"])) if hours else 0
    cur = data["currency"]
    lines = [
        f"# Change Order {change['id']} - {data['project']}",
        "",
        f"**Requested change:** {change['title']}",
    ]
    if change.get("requested_by"):
        lines.append(f"**Requested by:** {change['requested_by']}")
    if change.get("reason"):
        lines.append(f"**Reason:** {change['reason']}")
    lines += [
        "",
        "## Impact",
        "",
        f"- Estimated effort: {hours:g} hours at {rate:g} {cur}/hour",
        f"- Price for this change: **{price:,.2f} {cur}** (before any tax "
        "the original agreement specifies)",
        f"- Schedule impact: up to {days} working day(s) added to the "
        "affected milestone, starting from written approval",
        "- Everything not listed here stays exactly as in the original "
        "agreement, including its exclusions:",
    ]
    lines += [f"  - {item}" for item in data["exclusions"]] or ["  - (none recorded)"]
    lines += [
        "",
        "## Approval",
        "",
        "Work on this change starts after written approval of this change "
        "order (a reply saying \"approved\" to this document is enough if "
        "the original agreement allows it). If the actual effort will "
        "exceed the estimate by more than 20%, work pauses and a revised "
        "estimate is sent before continuing.",
        "",
        "Approved by: ______________________  Date: ____________",
        "",
        "_Template only - align payment terms, tax, and signature rules "
        "with the original agreement and local law before use._",
    ]
    return "\n".join(lines) + "\n"


def report(data: dict, *, client_safe: bool = False) -> str:
    result = assess(data)
    cur = result["currency"]
    lines = [
        f"# Scope report - {result['project']}",
        "",
        f"- Contracted: {result['contracted_hours']:g} hours",
        f"- Approved changes: {result['billable_change_hours']:g} hours "
        f"({result['billable_change_value']:,.2f} {cur})",
        f"- Requests awaiting a decision: {result['pending_hours']:g} hours "
        f"({result['pending_value_at_risk']:,.2f} {cur})",
        f"- Deferred to a later phase: {result['deferred_hours']:g} hours",
        f"- Scope growth vs. contracted hours: "
        f"{result['scope_creep_pct_of_contracted']:g}%",
    ]
    if not client_safe:
        lines += [
            f"- Absorbed as goodwill: {result['absorbed_hours']:g} hours "
            f"({result['absorbed_value_given_away']:,.2f} {cur} given away; "
            f"{result['goodwill_remaining_hours']:g}h of goodwill left)",
            f"- Done without a recorded approver: "
            f"{result['unapproved_done_hours']:g} hours "
            f"({result['unapproved_done_value']:,.2f} {cur} at risk)",
            f"- Risk: {result['risk']}",
            f"- Next action: {result['next_action']}",
        ]
        if result["flags"]:
            lines += ["", "## Flags", ""] + [f"- {f}" for f in result["flags"]]
    else:
        lines += ["",
                  "Pending items start after written approval of their "
                  "change order, so price and deadline stay predictable "
                  "for both sides."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="Validate a ledger file")
    p.add_argument("ledger")

    p = sub.add_parser("assess", help="Assess creep, leakage and risk")
    p.add_argument("ledger")
    p.add_argument("--as-of", help="YYYY-MM-DD; flags pending requests "
                                    "older than 2 business days")

    p = sub.add_parser("check-change", help="Gate one new ask")
    p.add_argument("--hours", type=float, required=True)
    p.add_argument("--in-scope", action="store_true")
    p.add_argument("--written-approval", action="store_true")
    p.add_argument("--urgent", action="store_true")
    p.add_argument("--delays-milestone", action="store_true")
    p.add_argument("--goodwill-remaining", type=float, default=0.0)

    p = sub.add_parser("change-order", help="Render a change order")
    p.add_argument("ledger")
    p.add_argument("--change-id", required=True)

    p = sub.add_parser("report", help="Render a scope report")
    p.add_argument("ledger")
    p.add_argument("--client-safe", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            data = load_ledger(args.ledger)
            print(json.dumps({"ok": True, "project": data["project"],
                              "changes": len(data["changes"])}, indent=2))
            return 0
        if args.command == "assess":
            result = assess(load_ledger(args.ledger), as_of=args.as_of)
            print(json.dumps(result, indent=2))
            return 3 if result["risk"] == "red" else 0
        if args.command == "check-change":
            result = check_change(
                hours=args.hours, in_scope=args.in_scope,
                written_approval=args.written_approval, urgent=args.urgent,
                delays_milestone=args.delays_milestone,
                goodwill_remaining=args.goodwill_remaining)
            print(json.dumps(result, indent=2))
            return 0 if result["allow_start"] else 3
        if args.command == "change-order":
            print(change_order(load_ledger(args.ledger), args.change_id),
                  end="")
            return 0
        if args.command == "report":
            print(report(load_ledger(args.ledger),
                         client_safe=args.client_safe), end="")
            return 0
    except LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
