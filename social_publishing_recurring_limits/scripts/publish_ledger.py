#!/usr/bin/env python3
"""Shared daily publishing ledger for recurring social publishing.

One ledger per workspace, one shared daily budget per account. Every
scheduled job that publishes to the same account (post job, video job,
manual publishing) reads and writes this same ledger, so no job can
assume the full daily allowance is its own.

Rules enforced here:
- `check` is the gate before every publish attempt. It blocks when the
  account is unknown, when a stop (daily limit / disconnection) is in
  force for that date, or when the shared daily budget is used up.
- A limit stop cannot be cleared on the same date. A disconnection stop
  can be cleared only with --verified, after a fresh check shows the
  exact account connected.
- The queue survives across days; waiting prepared items publish first
  on the next day, in queue order.
- Recording a real publication always succeeds (the ledger mirrors
  reality, including manual posts), but warns when it lands over
  budget or during a stop. Duplicate item ids are rejected.

Dates are explicit (--date YYYY-MM-DD) in the owner's timezone
(Asia/Jerusalem for Eli). The script never guesses the timezone.
"""

import argparse
import fcntl
import json
import os
import sys
import tempfile
from datetime import date as _date
from pathlib import Path

STOP_KINDS = ("limit", "disconnected")


def validate_date(value):
    """Fail closed on a malformed date: a typo must never bypass a stop."""
    try:
        parsed = _date.fromisoformat(value)
    except (ValueError, TypeError):
        raise SystemExit(f"invalid --date (want YYYY-MM-DD): {value!r}")
    if parsed.isoformat() != value:
        raise SystemExit(f"invalid --date (want YYYY-MM-DD): {value!r}")
    return value


def load_ledger(path):
    p = Path(path)
    if not p.exists():
        return {"accounts": {}}
    try:
        ledger = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"ledger is not valid JSON: {path}: {exc}")
    if not isinstance(ledger, dict) or "accounts" not in ledger:
        raise SystemExit(f"ledger has no 'accounts' key: {path}")
    return ledger


def save_ledger(path, ledger):
    """Atomic write: temp file in the same directory, then rename."""
    p = Path(path)
    if not p.parent.exists():
        raise SystemExit(f"ledger directory does not exist: {p.parent}")
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def get_account(ledger, account):
    return ledger["accounts"].get(account)


def day_record(account_rec, date):
    return account_rec["days"].setdefault(
        date, {"published": [], "stop": None, "actions": []}
    )


def check(ledger, account, date):
    """Return (allowed: bool, reason: str, remaining: int|None, next_id: str|None)."""
    validate_date(date)
    rec = get_account(ledger, account)
    if rec is None:
        return False, "unknown_account", None, None
    day = rec["days"].get(date, {"published": [], "stop": None})
    nxt = rec["queue"][0]["id"] if rec["queue"] else None
    if day.get("stop"):
        return False, f"stop_{day['stop']['kind']}", 0, nxt
    remaining = rec["daily_budget"] - len(day["published"])
    if remaining <= 0:
        return False, "budget_used", 0, nxt
    return True, "ok", remaining, nxt


PUBLISH_KINDS = ("post", "reel", "story", "video", "carousel")


def record_published(ledger, account, date, item_id, kind, at, link=""):
    validate_date(date)
    if kind not in PUBLISH_KINDS:
        raise SystemExit(
            f"kind must be one of {PUBLISH_KINDS}; follows and other account "
            "actions go through record-action, not the publishing budget"
        )
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account} (run init-account first)")
    for d in rec["days"].values():
        if any(p["id"] == item_id for p in d["published"]):
            raise SystemExit(f"duplicate published id: {item_id}")
    day = day_record(rec, date)
    warnings = []
    if not at.startswith(date):
        warnings.append(f"--at {at} is not on --date {date}")
    if day.get("stop"):
        warnings.append(f"published during stop_{day['stop']['kind']}")
    if len(day["published"]) >= rec["daily_budget"]:
        warnings.append("published over daily budget")
    day["published"].append(
        {"id": item_id, "kind": kind, "at": at, "link": link}
    )
    rec["queue"] = [q for q in rec["queue"] if q["id"] != item_id]
    return warnings


def queue_add(ledger, account, item_id, kind, title, at, front=False):
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account} (run init-account first)")
    existing = [q for q in rec["queue"] if q["id"] == item_id]
    if existing:
        if not front:
            raise SystemExit(f"duplicate queued id: {item_id}")
        rec["queue"] = [q for q in rec["queue"] if q["id"] != item_id]
        rec["queue"].insert(0, existing[0])
        return [q["id"] for q in rec["queue"]]
    for d in rec["days"].values():
        if any(p["id"] == item_id for p in d["published"]):
            raise SystemExit(f"already published: {item_id}")
    item = {"id": item_id, "kind": kind, "title": title, "queued_at": at}
    if front:
        rec["queue"].insert(0, item)
    else:
        rec["queue"].append(item)
    return [q["id"] for q in rec["queue"]]


def queue_remove(ledger, account, item_id):
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account}")
    before = len(rec["queue"])
    rec["queue"] = [q for q in rec["queue"] if q["id"] != item_id]
    if len(rec["queue"]) == before:
        raise SystemExit(f"not in queue: {item_id}")
    return [q["id"] for q in rec["queue"]]


def record_action(ledger, account, date, kind, at, count=1):
    """Follows etc.: their own daily budget, never the publishing budget."""
    validate_date(date)
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account} (run init-account first)")
    day = day_record(rec, date)
    day.setdefault("actions", []).append({"kind": kind, "at": at, "count": count})
    used = sum(a["count"] for a in day["actions"] if a["kind"] == kind)
    budget = (rec.get("action_budgets") or {}).get(kind)
    warnings = []
    if budget is not None and used > budget:
        warnings.append(f"{kind} over its daily budget ({used}>{budget})")
    return used, budget, warnings


def set_budget(ledger, account, daily=None, action_kind=None, action=None, evidence=""):
    if not evidence:
        raise SystemExit("budget changes need --evidence (what proved the new pace)")
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account}")
    history = rec.setdefault("budget_history", [])
    if daily is not None:
        if daily < 1:
            raise SystemExit("daily budget must be at least 1")
        history.append({"field": "daily_budget", "from": rec["daily_budget"],
                        "to": daily, "evidence": evidence})
        rec["daily_budget"] = daily
    if action_kind is not None and action is not None:
        budgets = rec.setdefault("action_budgets", {})
        history.append({"field": f"action:{action_kind}",
                        "from": budgets.get(action_kind), "to": action,
                        "evidence": evidence})
        budgets[action_kind] = action
    return history[-1] if history else None


def mark_reported(ledger, account, date):
    validate_date(date)
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account}")
    stop = rec["days"].get(date, {}).get("stop")
    if not stop:
        raise SystemExit("no stop in force to mark reported")
    stop["reported"] = True
    return stop


def record_stop(ledger, account, date, kind, at, note=""):
    validate_date(date)
    if kind not in STOP_KINDS:
        raise SystemExit(f"stop kind must be one of {STOP_KINDS}")
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account} (run init-account first)")
    day = day_record(rec, date)
    current = day.get("stop")
    if current:
        if current["kind"] == "limit" or kind == "disconnected":
            return current  # a limit stop is never downgraded or replaced
        # A 429 after a disconnection upgrades the stop to limit, which
        # cannot be cleared today even if the account reconnects.
        day["stop"] = {"kind": "limit", "at": at, "note": note,
                       "reported": current.get("reported", False),
                       "upgraded_from": "disconnected"}
        return day["stop"]
    day["stop"] = {"kind": kind, "at": at, "note": note, "reported": False}
    return day["stop"]


def clear_stop(ledger, account, date, verified=False):
    validate_date(date)
    rec = get_account(ledger, account)
    if rec is None:
        raise SystemExit(f"unknown account: {account}")
    day = rec["days"].get(date, {})
    stop = day.get("stop")
    if not stop:
        return "no stop in force"
    if stop["kind"] == "limit":
        raise SystemExit(
            "a daily-limit stop cannot be cleared the same day; "
            "the queue publishes first tomorrow"
        )
    if not verified:
        raise SystemExit(
            "a disconnection stop clears only with --verified, after a fresh "
            "check shows the exact account connected"
        )
    day["stop"] = None
    return "stop cleared"


def cmd_init_account(args):
    ledger = load_ledger(args.ledger)
    if args.account in ledger["accounts"]:
        raise SystemExit(f"account already exists: {args.account}")
    if args.budget < 1:
        raise SystemExit("daily budget must be at least 1")
    ledger["accounts"][args.account] = {
        "daily_budget": args.budget,
        "days": {},
        "queue": [],
    }
    save_ledger(args.ledger, ledger)
    print(f"initialized {args.account} daily_budget={args.budget}")


def cmd_check(args):
    ledger = load_ledger(args.ledger)
    allowed, reason, remaining, nxt = check(ledger, args.account, args.date)
    verdict = "ALLOW" if allowed else "BLOCK"
    print(
        f"{verdict} account={args.account} date={args.date} reason={reason} "
        f"remaining={remaining} next={nxt or '-'}"
    )
    sys.exit(0 if allowed else 3)


def cmd_record_published(args):
    ledger = load_ledger(args.ledger)
    warnings = record_published(
        ledger, args.account, args.date, args.id, args.kind, args.at, args.link
    )
    save_ledger(args.ledger, ledger)
    print(f"recorded {args.id} on {args.account} {args.date}")
    for w in warnings:
        print(f"WARNING: {w}")


def cmd_queue_add(args):
    ledger = load_ledger(args.ledger)
    order = queue_add(
        ledger, args.account, args.id, args.kind, args.title, args.at, args.front
    )
    save_ledger(args.ledger, ledger)
    print(f"queued {args.id}; queue order: {', '.join(order)}")


def cmd_record_stop(args):
    ledger = load_ledger(args.ledger)
    stop = record_stop(ledger, args.account, args.date, args.kind, args.at, args.note)
    save_ledger(args.ledger, ledger)
    tail = (
        "already reported today; do not report again"
        if stop.get("reported")
        else "report to the owner once, with what is queued, then mark-reported"
    )
    print(
        f"stop in force for {args.account} {args.date}: "
        f"{stop['kind']} at {stop['at']} — all jobs skip publishing today; {tail}"
    )


def cmd_clear_stop(args):
    ledger = load_ledger(args.ledger)
    print(clear_stop(ledger, args.account, args.date, args.verified))
    save_ledger(args.ledger, ledger)


def cmd_status(args):
    ledger = load_ledger(args.ledger)
    rec = get_account(ledger, args.account)
    if rec is None:
        raise SystemExit(f"unknown account: {args.account}")
    day = rec["days"].get(args.date, {"published": [], "stop": None})
    print(f"account={args.account} date={args.date} budget={rec['daily_budget']}")
    print(f"published today: {len(day['published'])}")
    for p in day["published"]:
        print(f"  - {p['id']} ({p['kind']}) {p['at']} {p['link']}".rstrip())
    print(f"stop: {day['stop'] or 'none'}")
    print(f"queue ({len(rec['queue'])}):")
    for q in rec["queue"]:
        print(f"  - {q['id']} ({q['kind']}) {q['title']}")


def cmd_queue_remove(args):
    ledger = load_ledger(args.ledger)
    order = queue_remove(ledger, args.account, args.id)
    save_ledger(args.ledger, ledger)
    print(f"removed {args.id}; queue order: {', '.join(order) or '(empty)'}")


def cmd_record_action(args):
    ledger = load_ledger(args.ledger)
    used, budget, warnings = record_action(
        ledger, args.account, args.date, args.kind, args.at, args.count
    )
    save_ledger(args.ledger, ledger)
    print(f"{args.kind} today: {used} (budget: {budget if budget is not None else 'unset'})")
    for w in warnings:
        print(f"WARNING: {w}")


def cmd_set_budget(args):
    ledger = load_ledger(args.ledger)
    change = set_budget(ledger, args.account, args.daily, args.action_kind,
                        args.action, args.evidence)
    save_ledger(args.ledger, ledger)
    print(f"budget updated: {change}")


def cmd_mark_reported(args):
    ledger = load_ledger(args.ledger)
    mark_reported(ledger, args.account, args.date)
    save_ledger(args.ledger, ledger)
    print(f"marked reported: {args.account} {args.date}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, help="path to ledger JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-account")
    p.add_argument("--account", required=True)
    p.add_argument("--budget", type=int, required=True)
    p.set_defaults(func=cmd_init_account)

    p = sub.add_parser("check")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("record-published")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--kind", required=True, help="post / reel / story / ...")
    p.add_argument("--at", required=True, help="ISO timestamp with timezone")
    p.add_argument("--link", default="")
    p.set_defaults(func=cmd_record_published)

    p = sub.add_parser("queue-add")
    p.add_argument("--account", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--kind", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--at", required=True)
    p.add_argument("--front", action="store_true", help="put first in queue")
    p.set_defaults(func=cmd_queue_add)

    p = sub.add_parser("record-stop")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--kind", choices=STOP_KINDS, required=True)
    p.add_argument("--at", required=True)
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_record_stop)

    p = sub.add_parser("clear-stop")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--verified", action="store_true")
    p.set_defaults(func=cmd_clear_stop)

    p = sub.add_parser("queue-remove")
    p.add_argument("--account", required=True)
    p.add_argument("--id", required=True)
    p.set_defaults(func=cmd_queue_remove)

    p = sub.add_parser("record-action")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--kind", required=True, help="follow / comment / ...")
    p.add_argument("--at", required=True)
    p.add_argument("--count", type=int, default=1)
    p.set_defaults(func=cmd_record_action)

    p = sub.add_parser("set-budget")
    p.add_argument("--account", required=True)
    p.add_argument("--daily", type=int)
    p.add_argument("--action-kind")
    p.add_argument("--action", type=int)
    p.add_argument("--evidence", required=True)
    p.set_defaults(func=cmd_set_budget)

    p = sub.add_parser("mark-reported")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.set_defaults(func=cmd_mark_reported)

    p = sub.add_parser("status")
    p.add_argument("--account", required=True)
    p.add_argument("--date", required=True)
    p.set_defaults(func=cmd_status)

    args = parser.parse_args()
    # One exclusive lock per ledger for the whole command, so parallel
    # jobs cannot both pass check on the last slot or overwrite each
    # other's records. Note: check alone is not a reservation — a job
    # must publish and record promptly; the lock only serializes ledger
    # access, it does not hold a slot during the publish itself.
    lock_path = Path(args.ledger).with_suffix(Path(args.ledger).suffix + ".lock")
    if not lock_path.parent.exists():
        raise SystemExit(f"ledger directory does not exist: {lock_path.parent}")
    with open(lock_path, "w") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        args.func(args)


if __name__ == "__main__":
    main()
