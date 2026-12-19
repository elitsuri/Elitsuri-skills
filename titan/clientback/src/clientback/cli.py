"""Command-line interface for ClientBack.

Usage: python -m clientback --db clientback.db <command> ...
The token for ``serve`` comes from the CLIENTBACK_TOKEN environment
variable only, never from a command-line argument.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date

from . import domain, io_csv, reports
from .domain import format_money
from .errors import ClientBackError
from .services import ClientBackService
from .store import Store


def _today(args) -> date:
    return domain.parse_date(args.today, "today") if getattr(args, "today", None) else date.today()


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clientback",
        description="ClientBack: bring back clients who disappeared. "
                    "Local only; generates message text, never sends it.")
    parser.add_argument("--db", default=os.environ.get("CLIENTBACK_DB", "clientback.db"),
                        help="SQLite database path (default: clientback.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, **kw):
        return sub.add_parser(name, **kw)

    add("init", help="create the database schema")
    p = add("seed-demo", help="insert fictional demo data (empty database only)")
    p.add_argument("--today", help="pretend today is YYYY-MM-DD")

    p = add("clients", help="list clients")
    p.add_argument("--search", default="")
    p.add_argument("--json", action="store_true")

    p = add("add-client", help="add a client")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--birthday", help="YYYY-MM-DD")

    p = add("show-client", help="show one client with rhythm and visits")
    p.add_argument("client_id", type=int)
    p.add_argument("--today")

    p = add("delete-client", help="delete a client and her history")
    p.add_argument("client_id", type=int)

    p = add("visits", help="list visits")
    p.add_argument("--client", type=int, dest="client_id")
    p.add_argument("--json", action="store_true")

    p = add("add-visit", help="log a visit")
    p.add_argument("client_id", type=int)
    p.add_argument("treatment")
    p.add_argument("amount", help="e.g. 180 or 180.50")
    p.add_argument("--day", help="YYYY-MM-DD (default: today)")

    p = add("delete-visit", help="delete a visit")
    p.add_argument("visit_id", type=int)

    for name in ("due", "winback"):
        p = add(name, help="who to invite back today")
        p.add_argument("--today")
        p.add_argument("--grace-days", type=int, default=domain.DEFAULT_GRACE_DAYS)
        p.add_argument("--cooldown-days", type=int, default=domain.DEFAULT_COOLDOWN_DAYS)
        p.add_argument("--include-messaged", action="store_true")
        p.add_argument("--json", action="store_true")

    p = add("birthdays", help="birthdays in the coming days")
    p.add_argument("--today")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")

    p = add("message", help="print ready-to-send message text (never sends)")
    p.add_argument("client_id", type=int)
    p.add_argument("--kind", default="winback", choices=domain.MESSAGE_KINDS)

    p = add("mark-sent", help="record that you sent the message yourself")
    p.add_argument("client_id", type=int)
    p.add_argument("--kind", default="winback", choices=domain.MESSAGE_KINDS)
    p.add_argument("--today")
    p.add_argument("--force", action="store_true",
                   help="allow a duplicate inside the cooldown")

    p = add("dashboard", help="headline numbers")
    p.add_argument("--today")
    p.add_argument("--json", action="store_true")

    p = add("report", help="loyalty, revenue and win-back results")
    p.add_argument("--today")
    p.add_argument("--json", action="store_true")

    p = add("export", help="export clients/visits/messages CSV files")
    p.add_argument("directory")

    p = add("import", help="import clients/visits/messages CSV files")
    p.add_argument("directory")

    p = add("serve", help="run the local Hebrew web UI (token from CLIENTBACK_TOKEN)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--allowed-host", action="append", default=[],
                   help="extra Host header value to accept (repeatable)")

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    store = Store(args.db)
    try:
        store.init_schema()
        service = ClientBackService(store)
        cmd = args.command

        if cmd == "init":
            print(f"Initialized {args.db}")
        elif cmd == "seed-demo":
            counts = service.seed_demo(_today(args))
            print(f"Seeded demo data: {counts['clients']} clients, "
                  f"{counts['visits']} visits, {counts['messages']} message(s)")
        elif cmd == "clients":
            clients = store.list_clients(args.search)
            if args.json:
                _print_json([{"id": c.id, "name": c.name, "phone": c.phone,
                              "birthday": c.birthday.isoformat() if c.birthday else None}
                             for c in clients])
            elif not clients:
                print("No clients yet.")
            else:
                for c in clients:
                    bday = c.birthday.isoformat() if c.birthday else "-"
                    print(f"{c.id:>4}  {c.name}  {c.phone or '-'}  birthday {bday}")
        elif cmd == "add-client":
            birthday = domain.parse_date(args.birthday, "birthday") if args.birthday else None
            client = service.add_client(args.name, args.phone, birthday)
            print(f"Added client {client.id}: {client.name}")
        elif cmd == "show-client":
            today = _today(args)
            client = store.get_client(args.client_id)
            r = service.client_rhythm(client.id, today)
            print(f"{client.id}  {client.name}  {client.phone or '-'}")
            print(f"Birthday: {client.birthday or '-'}")
            print(f"Visits: {r.visit_count}  typical interval: "
                  f"{r.interval_days if r.interval_days else '-'} days  "
                  f"last: {r.last_day or '-'}  expected: {r.expected_day or '-'}  "
                  f"status: {r.status}")
            for v in store.list_visits(client.id):
                print(f"  {v.day}  {v.treatment}  {format_money(v.amount_cents)}")
        elif cmd == "delete-client":
            store.delete_client(args.client_id)
            print(f"Deleted client {args.client_id}")
        elif cmd == "visits":
            visits = store.list_visits(args.client_id)
            if args.json:
                _print_json([{"id": v.id, "client_id": v.client_id,
                              "day": v.day.isoformat(), "treatment": v.treatment,
                              "amount_cents": v.amount_cents} for v in visits])
            elif not visits:
                print("No visits yet.")
            else:
                for v in visits:
                    print(f"{v.id:>4}  client {v.client_id}  {v.day}  "
                          f"{v.treatment}  {format_money(v.amount_cents)}")
        elif cmd == "add-visit":
            day = domain.parse_date(args.day, "day") if args.day else date.today()
            visit = service.add_visit(args.client_id, day, args.treatment,
                                      domain.parse_amount_cents(args.amount))
            print(f"Logged visit {visit.id} for client {visit.client_id}: "
                  f"{visit.treatment} {format_money(visit.amount_cents)} on {visit.day}")
        elif cmd == "delete-visit":
            store.delete_visit(args.visit_id)
            print(f"Deleted visit {args.visit_id}")
        elif cmd in ("due", "winback"):
            today = _today(args)
            entries = service.due_list(today, args.grace_days, args.cooldown_days,
                                       args.include_messaged)
            if args.json:
                _print_json([{"client_id": e.client.id, "name": e.client.name,
                              "phone": e.client.phone,
                              "interval_days": e.rhythm.interval_days,
                              "last_visit": str(e.rhythm.last_day),
                              "overdue_days": e.rhythm.overdue_days,
                              "status": e.rhythm.status, "message": e.message}
                             for e in entries])
            elif not entries:
                print("Nobody to invite back today. 🎉")
            else:
                print(f"Invite back today ({len(entries)}):")
                for e in entries:
                    print(f"\n{e.client.id}  {e.client.name}  {e.client.phone or '-'}  "
                          f"every ~{e.rhythm.interval_days} days, last {e.rhythm.last_day}, "
                          f"{e.rhythm.overdue_days} days overdue [{e.rhythm.status}]")
                    print(f"  {e.message}")
        elif cmd == "birthdays":
            today = _today(args)
            entries = service.birthdays(today, args.days)
            if args.json:
                _print_json([{"client_id": e.client.id, "name": e.client.name,
                              "day": e.info.day.isoformat(),
                              "days_until": e.info.days_until,
                              "turning_age": e.info.turning_age,
                              "already_messaged": e.already_messaged,
                              "message": e.message} for e in entries])
            elif not entries:
                print(f"No birthdays in the next {args.days} days.")
            else:
                for e in entries:
                    sent = " (already greeted)" if e.already_messaged else ""
                    print(f"{e.client.id}  {e.client.name}  {e.info.day} "
                          f"(in {e.info.days_until} days, turning {e.info.turning_age}){sent}")
                    print(f"  {e.message}")
        elif cmd == "message":
            print(service.message_text(args.client_id, args.kind))
        elif cmd == "mark-sent":
            msg = service.mark_sent(args.client_id, args.kind, _today(args),
                                    force=args.force)
            print(f"Marked {msg.kind} message to client {msg.client_id} as sent on {msg.sent_day}")
        elif cmd == "dashboard":
            today = _today(args)
            if args.json:
                _print_json(service.dashboard(today))
            else:
                print(reports.dashboard_text(service, today))
        elif cmd == "report":
            today = _today(args)
            if args.json:
                _print_json(service.report(today))
            else:
                print(reports.report_text(service, today))
        elif cmd == "export":
            counts = io_csv.export_csv(store, args.directory)
            print(f"Exported {counts['clients']} clients, {counts['visits']} visits, "
                  f"{counts['messages']} messages to {args.directory}")
        elif cmd == "import":
            counts = io_csv.import_csv(store, args.directory)
            print(f"Imported {counts['clients']} clients, {counts['visits']} visits, "
                  f"{counts['messages']} messages from {args.directory}")
        elif cmd == "serve":
            from .web import serve
            token = os.environ.get("CLIENTBACK_TOKEN", "")
            serve(store, host=args.host, port=args.port, token=token,
                  allowed_hosts=args.allowed_host)
        else:  # pragma: no cover - argparse prevents this
            raise ClientBackError(f"unknown command {cmd}")
        return 0
    except ClientBackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
