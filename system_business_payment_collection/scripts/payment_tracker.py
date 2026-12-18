#!/usr/bin/env python3
"""Local payment tracker for System Business. No network, no sending.

Reads a JSON list of payment records (aliases only, no personal data),
derives status/balance, decides which polite Hebrew reminder is due,
and reports honest collection metrics. A human approves and sends
every message; this tool only prepares text and numbers.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date

CURRENCIES = {"ILS", "USD", "EUR"}
OVERRIDES = {None, "disputed", "cancelled"}
TRACKS = {"business", "student"}


def _parse_date(value, field, pid):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{pid}: {field} must be ISO date YYYY-MM-DD, got {value!r}")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate(item, today=None):
    today = today or date.today()
    if not isinstance(item, dict):
        raise ValueError("each payment must be a JSON object")
    pid = item.get("id") or "<missing id>"
    if not item.get("id"):
        raise ValueError("every payment needs an id")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(item.get("client_ref", ""))):
        raise ValueError(f"{pid}: client_ref must be an alias like CLIENT_A, never a real name or email")
    link = item.get("payment_link")
    if link and not (link.startswith("https://") or link == "[קישור תשלום]"):
        raise ValueError(f"{pid}: payment_link must be https or the placeholder")
    if item.get("track") not in TRACKS:
        raise ValueError(f"{pid}: track must be one of {sorted(TRACKS)}")
    if item.get("currency") not in CURRENCIES:
        raise ValueError(f"{pid}: currency must be one of {sorted(CURRENCIES)}")
    amount = item.get("amount")
    if not _is_number(amount) or amount <= 0:
        raise ValueError(f"{pid}: amount must be > 0")
    paid = item.get("paid_amount", 0)
    if not _is_number(paid) or paid < 0 or paid > amount:
        raise ValueError(f"{pid}: paid_amount must be between 0 and amount")
    if item.get("status_override") not in OVERRIDES:
        raise ValueError(f"{pid}: status_override must be null, disputed or cancelled")
    issued = _parse_date(item.get("issued_date"), "issued_date", pid)
    _parse_date(item.get("due_date"), "due_date", pid)
    if item.get("paid_date"):
        if _parse_date(item["paid_date"], "paid_date", pid) < issued:
            raise ValueError(f"{pid}: paid_date cannot precede issued_date")
    events = item.get("payment_events", [])
    for event in events:
        _parse_date(event.get("date"), "payment_events[].date", pid)
        if not _is_number(event.get("amount")) or event["amount"] <= 0:
            raise ValueError(f"{pid}: payment event amount must be > 0")
    if events and abs(sum(e["amount"] for e in events) - paid) > 0.01:
        raise ValueError(f"{pid}: payment_events must sum to paid_amount")
    for reminder in item.get("reminders_sent", []):
        sent = _parse_date(reminder.get("date"), "reminders_sent[].date", pid)
        if reminder.get("level") not in (1, 2, 3, 4):
            raise ValueError(f"{pid}: reminder level must be 1-4")
        if sent > today:
            raise ValueError(f"{pid}: reminder date cannot be in the future")
    return item


def load(path, today=None):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("input must be a JSON list of payments")
    ids = [validate(item, today)["id"] for item in data]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate payment ids")
    return data


def balance(item):
    return round(item["amount"] - item.get("paid_amount", 0), 2)


def status(item, today):
    if item.get("status_override"):
        return item["status_override"]
    if balance(item) == 0:
        return "paid"
    due = date.fromisoformat(item["due_date"])
    if item.get("paid_amount", 0) > 0:
        return "partial_overdue" if today > due else "partial"
    if today > due:
        return "overdue"
    if today == due:
        return "due_today"
    return "open"


def days_overdue(item, today):
    if status(item, today) in ("paid", "disputed", "cancelled"):
        return 0
    return max(0, (today - date.fromisoformat(item["due_date"])).days)


def reminder_level(item, today):
    """1 upcoming (-3..-1d), 2 due today, 3 late 1-7d, 4 late 8d+; else None."""
    if status(item, today) in ("paid", "disputed", "cancelled"):
        return None
    delta = (today - date.fromisoformat(item["due_date"])).days
    if -3 <= delta < 0:
        return 1
    if delta == 0:
        return 2
    if 1 <= delta <= 7:
        return 3
    if delta >= 8:
        return 4
    return None


def should_remind(item, today):
    """Anti-spam: never twice a day; at least 3 days between reminders
    unless the level escalated since the last one."""
    level = reminder_level(item, today)
    if level is None:
        return False
    sent = item.get("reminders_sent", [])
    if not sent:
        return True
    last = max(sent, key=lambda r: r["date"])
    last_date = date.fromisoformat(last["date"])
    if last_date == today:
        return False
    if (today - last_date).days < 3 and level <= last.get("level", 0):
        return False
    return True


def build_reminder(item, today):
    level = reminder_level(item, today)
    if level is None:
        return None
    amount = f"{balance(item):,.2f} {item['currency']}"
    service = item.get("description", "השירות")
    due = item["due_date"]
    link = item.get("payment_link") or "[קישור תשלום]"
    partial = ""
    if item.get("paid_amount", 0) > 0:
        partial = f" (שולם חלקית, זו היתרה)"
    texts = {
        1: f"שלום, תזכורת ידידותית: תשלום של {amount}{partial} עבור {service} צפוי ב-{due}. לתשלום: {link}. תודה!",
        2: f"שלום, היום מועד התשלום של {amount}{partial} עבור {service}. אפשר לשלם כאן: {link}. נשמח לאישור. תודה!",
        3: f"שלום, נראה שהתשלום של {amount}{partial} עבור {service}, שמועדו היה {due}, טרם התקבל. אולי נשכח? לתשלום: {link}. אם כבר שולם, אפשר להתעלם מהודעה זו.",
        4: f"שלום, התשלום של {amount}{partial} עבור {service} ממתין מאז {due}. נשמח לסגור זאת יחד: {link}. אם יש קושי או שאלה, ספרו לנו ונמצא פתרון. תודה על ההבנה.",
    }
    return {"id": item["id"], "level": level, "text": texts[level]}


def summarize(items, today):
    by_currency = {}
    for currency in sorted({i["currency"] for i in items}):
        group = [i for i in items if i["currency"] == currency]
        active = [i for i in group if i.get("status_override") != "cancelled"]
        by_currency[currency] = {
            "open_balance": round(sum(balance(i) for i in active
                                      if i.get("status_override") != "disputed"), 2),
            "disputed_balance": round(sum(balance(i) for i in active
                                          if i.get("status_override") == "disputed"), 2),
            "collected": round(sum(i.get("paid_amount", 0) for i in active), 2),
            "overdue_balance": round(sum(balance(i) for i in active
                                         if days_overdue(i, today) > 0), 2),
            "counts": dict(Counter(status(i, today) for i in group)),
        }
    return {"today": today.isoformat(), "by_currency": by_currency,
            "note": "Currencies are never mixed or converted without a stated rate."}


def metrics(items, month=None, target=None, currency="ILS"):
    paid_full = [i for i in items if balance(i) == 0 and i.get("paid_date")
                 and not i.get("status_override")]
    days = [(date.fromisoformat(i["paid_date"]) - date.fromisoformat(i["issued_date"])).days
            for i in paid_full]
    on_time = [i for i in paid_full if i["paid_date"] <= i["due_date"]]
    reminders = sum(len(i.get("reminders_sent", [])) for i in paid_full)
    result = {
        "paid_in_full": len(paid_full),
        "avg_days_issue_to_paid": round(sum(days) / len(days), 1) if days else None,
        "on_time_pct": round(100 * len(on_time) / len(paid_full), 1) if paid_full else None,
        "reminders_per_paid": round(reminders / len(paid_full), 2) if paid_full else None,
        "excluded_disputed_or_cancelled": sum(1 for i in items if i.get("status_override")),
    }
    if month:
        collected = 0.0
        for item in items:
            if item["currency"] != currency or item.get("status_override") == "cancelled":
                continue
            events = item.get("payment_events", [])
            if events:
                collected += sum(e["amount"] for e in events if e["date"].startswith(month))
            elif (item.get("paid_date") or "").startswith(month):
                collected += item.get("paid_amount", 0)
        result["collected_in_month"] = {"month": month, "currency": currency,
                                        "amount": round(collected, 2)}
        if target:
            result["collected_in_month"]["target"] = target
            result["collected_in_month"]["pct_of_target"] = round(100 * collected / target, 1)
            result["collected_in_month"]["gap"] = round(max(0, target - collected), 2)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["summary", "reminders", "metrics"])
    parser.add_argument("path")
    parser.add_argument("--today", default=date.today().isoformat())
    parser.add_argument("--month", help="YYYY-MM for collected-in-month")
    parser.add_argument("--target", type=float)
    parser.add_argument("--currency", default="ILS")
    args = parser.parse_args(argv)
    if args.month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", args.month):
        print("error: --month must be YYYY-MM", file=sys.stderr); return 1
    if args.target is not None and args.target <= 0:
        print("error: --target must be > 0", file=sys.stderr); return 1
    if args.currency not in CURRENCIES:
        print(f"error: --currency must be one of {sorted(CURRENCIES)}", file=sys.stderr); return 1
    try:
        today = date.fromisoformat(args.today)
        items = load(args.path, today)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.command == "summary":
        print(json.dumps(summarize(items, today), ensure_ascii=False, indent=2))
    elif args.command == "reminders":
        due = [build_reminder(i, today) for i in items if should_remind(i, today)]
        print(json.dumps(due, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(metrics(items, args.month, args.target, args.currency),
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
