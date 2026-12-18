#!/usr/bin/env python3
"""Lead follow-up ledger for System Business.

Tracks outreach leads, records events, and lists follow-ups that are due.
Rules: business leads get at most three follow-ups (48h, +4d, +7d);
student leads get at most one (after 3 days). A refusal or silence after
the last follow-up is a hard stop.
"""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BUSINESS_GAPS = [timedelta(hours=48), timedelta(days=4), timedelta(days=7)]
STUDENT_GAPS = [timedelta(days=3)]
GAPS = {"business": BUSINESS_GAPS, "student": STUDENT_GAPS}


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_ledger(path):
    p = Path(path)
    if not p.exists():
        return {"leads": []}
    return json.loads(p.read_text(encoding="utf-8"))


def save_ledger(path, ledger):
    Path(path).write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def find_lead(ledger, lead_id):
    for lead in ledger["leads"]:
        if lead["id"] == lead_id:
            return lead
    raise SystemExit(f"lead not found: {lead_id}")


def next_due(lead):
    """Return the datetime the next follow-up is due, or None if stopped/done."""
    if lead.get("stopped") or lead.get("replied"):
        return None
    gaps = GAPS[lead["track"]]
    sent = lead.get("followups_sent", 0)
    if sent >= len(gaps):
        return None
    last = parse_time(lead["last_message_at"])
    return last + gaps[sent]


def due_leads(ledger, now):
    due = []
    for lead in ledger["leads"]:
        when = next_due(lead)
        if when is not None and when <= now:
            due.append((lead, when))
    return due


def cmd_add(args):
    ledger = load_ledger(args.ledger)
    if any(lead["id"] == args.id for lead in ledger["leads"]):
        raise SystemExit(f"duplicate lead: {args.id}")
    ledger["leads"].append(
        {
            "id": args.id,
            "track": args.track,
            "account": args.account,
            "first_message_at": args.at,
            "last_message_at": args.at,
            "followups_sent": 0,
            "replied": False,
            "stopped": False,
            "events": [{"at": args.at, "kind": "first_message"}],
        }
    )
    save_ledger(args.ledger, ledger)
    print(f"added {args.id} ({args.track})")


def cmd_record(args):
    ledger = load_ledger(args.ledger)
    lead = find_lead(ledger, args.id)
    lead["events"].append({"at": args.at, "kind": args.kind})
    if args.kind == "followup_sent":
        lead["followups_sent"] += 1
        lead["last_message_at"] = args.at
    elif args.kind == "reply":
        lead["replied"] = True
    elif args.kind == "refusal":
        lead["stopped"] = True
    save_ledger(args.ledger, ledger)
    print(f"recorded {args.kind} for {args.id}")


def cmd_due(args):
    ledger = load_ledger(args.ledger)
    now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
    due = due_leads(ledger, now)
    if not due:
        print("no follow-ups due")
        return
    for lead, when in due:
        number = lead.get("followups_sent", 0) + 1
        print(f"{lead['id']}\t{lead['track']}\tfollow-up #{number}\tdue {when.isoformat()}")


def cmd_list(args):
    ledger = load_ledger(args.ledger)
    for lead in ledger["leads"]:
        state = (
            "stopped" if lead.get("stopped")
            else "replied" if lead.get("replied")
            else "waiting"
        )
        when = next_due(lead)
        nxt = when.isoformat() if when else "-"
        print(f"{lead['id']}\t{lead['track']}\t{state}\tnext {nxt}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", default="ledger.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add")
    p.add_argument("id")
    p.add_argument("--track", choices=["business", "student"], required=True)
    p.add_argument("--account", required=True)
    p.add_argument("--at", required=True, help="ISO timestamp of first message")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("record")
    p.add_argument("id")
    p.add_argument("--kind", choices=["followup_sent", "reply", "refusal"], required=True)
    p.add_argument("--at", required=True, help="ISO timestamp of the event")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("due")
    p.add_argument("--now", help="ISO timestamp to evaluate against (default: now)")
    p.set_defaults(func=cmd_due)

    p = sub.add_parser("list")
    p.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
