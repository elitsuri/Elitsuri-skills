"""Command-line interface for TimeDesk.

Examples::

    timedesk --db timedesk.db init
    timedesk seed-demo
    timedesk add-client "Northwind Studio" --email hello@example.com
    timedesk add-project 1 "Brand website" --rate 280 --rounding 6
    timedesk start 1 --description "Homepage layout"
    timedesk status
    timedesk stop
    timedesk add-entry 1 --date 2026-12-19 --minutes 95 --description "Review"
    timedesk dashboard
    timedesk alerts
    timedesk report --client 1 --month 2026-12
    timedesk report --client 1 --month 2026-12 --format pdf --out report.pdf
    timedesk export entries --out entries.csv
    timedesk import entries entries.csv
    TIMEDESK_TOKEN=... timedesk serve --port 8000

The web token is read from the TIMEDESK_TOKEN environment variable
only -- never from a command-line argument, where it would leak into
shell history and process listings.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal

from . import __version__
from .domain import format_duration, format_hours, format_money
from .errors import TimeDeskError
from .io_csv import KINDS, export_csv, import_csv
from .reports import (
    monthly_report,
    render_report_html,
    render_report_pdf,
    render_report_text,
)
from .services import TimeDeskService
from .store import Store

__all__ = ["main", "build_parser"]


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _print_json(value) -> None:
    print(json.dumps(_jsonable(value), ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="timedesk",
        description="TimeDesk: billable-hours time clock for freelancers "
                    "and offices (local, standard library only).",
    )
    parser.add_argument("--db", default=os.environ.get("TIMEDESK_DB",
                                                       "timedesk.db"),
                        help="SQLite database path (default: timedesk.db "
                             "or $TIMEDESK_DB)")
    parser.add_argument("--json", action="store_true",
                        help="print machine-readable JSON where supported")
    parser.add_argument("--version", action="version",
                        version=f"timedesk {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database if needed")
    sub.add_parser("seed-demo", help="insert fictional demo data (once)")

    p = sub.add_parser("add-client", help="add a client")
    p.add_argument("name")
    p.add_argument("--email")
    p.add_argument("--notes", default="")

    p = sub.add_parser("clients", help="list clients")
    p.add_argument("--all", action="store_true", help="include archived")

    p = sub.add_parser("archive-client", help="archive a client")
    p.add_argument("client_id", type=int)

    p = sub.add_parser("add-project", help="add a project with an hourly rate")
    p.add_argument("client_id", type=int)
    p.add_argument("name")
    p.add_argument("--rate", required=True, help="hourly rate, e.g. 280 or 249.90")
    p.add_argument("--rounding", type=int, default=0,
                   help="billing increment minutes: 0,1,5,6,10,15,30")

    p = sub.add_parser("projects", help="list projects")
    p.add_argument("--client", type=int)
    p.add_argument("--all", action="store_true", help="include archived")

    p = sub.add_parser("set-rate", help="change a project's hourly rate "
                                        "(future entries only)")
    p.add_argument("project_id", type=int)
    p.add_argument("--rate", required=True)

    p = sub.add_parser("start", help="start the timer on a project")
    p.add_argument("project_id", type=int)
    p.add_argument("--description", default="")
    p.add_argument("--at", help="start time ISO, e.g. 2026-12-19T09:00")
    p.add_argument("--switch", action="store_true",
                   help="stop the running timer first, then start this one")

    p = sub.add_parser("stop", help="stop the timer and save the entry")
    p.add_argument("--at", help="stop time ISO")
    p.add_argument("--description", help="override the entry description")

    sub.add_parser("discard", help="discard the running timer, saving nothing")

    p = sub.add_parser("status", help="show the running timer and elapsed time")
    p.add_argument("--at", help="evaluate at this ISO time")

    p = sub.add_parser("add-entry", help="add a manual time entry")
    p.add_argument("project_id", type=int)
    p.add_argument("--description", default="")
    p.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p.add_argument("--start", dest="start_time", help="HH:MM (default 09:00)")
    p.add_argument("--end", dest="end_time", help="HH:MM")
    p.add_argument("--minutes", help="duration in minutes (may be decimal)")
    p.add_argument("--started-at", help="ISO datetime (with --ended-at)")
    p.add_argument("--ended-at", help="ISO datetime (with --started-at)")
    p.add_argument("--non-billable", action="store_true")
    p.add_argument("--billed", action="store_true")

    p = sub.add_parser("entries", help="list time entries")
    p.add_argument("--client", type=int)
    p.add_argument("--project", type=int)
    p.add_argument("--month", help="YYYY-MM")
    p.add_argument("--from", dest="date_from", help="YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", help="YYYY-MM-DD")
    p.add_argument("--unbilled", action="store_true")
    p.add_argument("--limit", type=int)

    p = sub.add_parser("delete-entry", help="delete a time entry")
    p.add_argument("entry_id", type=int)

    p = sub.add_parser("dashboard", help="today/week/month hours and unbilled")
    p.add_argument("--at", help="evaluate at this ISO time")

    p = sub.add_parser("alerts", help="show active alerts")
    p.add_argument("--at", help="evaluate at this ISO time")

    p = sub.add_parser("report", help="monthly per-client report with VAT")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--month", required=True, help="YYYY-MM")
    p.add_argument("--format", choices=("text", "html", "pdf"),
                   default="text")
    p.add_argument("--out", help="write to this file instead of stdout")
    p.add_argument("--mark-billed", action="store_true",
                   help="mark the month's billable entries as billed")

    p = sub.add_parser("mark-billed", help="mark entries as billed")
    p.add_argument("--client", type=int)
    p.add_argument("--month", help="YYYY-MM")

    p = sub.add_parser("export", help="export CSV")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("--out", help="write to this file instead of stdout")

    p = sub.add_parser("import", help="import CSV")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("file", help="CSV file path, or - for stdin")

    p = sub.add_parser("config", help="show or set alert configuration")
    p.add_argument("key", nargs="?",
                   help="long_timer_hours | workday_alert_time | workdays")
    p.add_argument("value", nargs="?")

    p = sub.add_parser("serve", help="serve the Hebrew RTL web UI "
                                     "(token from $TIMEDESK_TOKEN)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--allowed-host", action="append", default=None,
                   help="extra Host header value to allow (repeatable)")
    p.add_argument("--secure-cookies", action="store_true",
                   help="set Secure on the session cookie (TLS proxy)")
    return parser


def _entry_line(e: dict) -> str:
    flag = "" if e["billable"] else " [non-billable]"
    billed = "billed" if e["billed"] else "open"
    return (f"#{e['id']} {e['entry_date']} {e['client_name']} / "
            f"{e['project_name']}  {format_hours(e['billable_seconds'])}h  "
            f"{format_money(e['amount'])}  ({billed}){flag}  "
            f"{e['description']}")


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    service = TimeDeskService(store)
    try:
        return _dispatch(args, store, service)
    except TimeDeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
    finally:
        store.close()


def _dispatch(args, store: Store, service: TimeDeskService) -> int:
    cmd = args.command
    if cmd == "init":
        print(f"Database ready: {args.db}")
    elif cmd == "seed-demo":
        result = service.seed_demo()
        if args.json:
            _print_json(result)
        elif result["seeded"]:
            print(f"Demo data seeded: {result['clients']} clients, "
                  f"{result['projects']} projects, {result['entries']} entries.")
        else:
            print("Demo data was already seeded; nothing changed.")
    elif cmd == "add-client":
        client = service.add_client(args.name, args.email, args.notes)
        if args.json:
            _print_json(client)
        else:
            print(f"Client #{client['id']}: {client['name']}")
    elif cmd == "clients":
        clients = service.list_clients(include_archived=args.all)
        if args.json:
            _print_json(clients)
        else:
            for c in clients:
                suffix = " (archived)" if c["archived"] else ""
                email = f" <{c['email']}>" if c["email"] else ""
                print(f"#{c['id']} {c['name']}{email}{suffix}")
            if not clients:
                print("No clients yet. Add one with add-client or seed-demo.")
    elif cmd == "archive-client":
        store.set_client_archived(args.client_id, True)
        print(f"Client #{args.client_id} archived.")
    elif cmd == "add-project":
        project = service.add_project(args.client_id, args.name, args.rate,
                                      args.rounding)
        if args.json:
            _print_json(project)
        else:
            print(f"Project #{project['id']}: {project['client_name']} / "
                  f"{project['name']} at {format_money(project['hourly_rate'])}/h"
                  f" (rounding {project['rounding_minutes']} min)")
    elif cmd == "projects":
        projects = service.list_projects(args.client, include_archived=args.all)
        if args.json:
            _print_json(projects)
        else:
            for p in projects:
                suffix = " (archived)" if p["archived"] else ""
                print(f"#{p['id']} {p['client_name']} / {p['name']}  "
                      f"{format_money(p['hourly_rate'])}/h  "
                      f"rounding={p['rounding_minutes']}m{suffix}")
            if not projects:
                print("No projects yet.")
    elif cmd == "set-rate":
        project = service.update_project_rate(args.project_id, args.rate)
        print(f"Project #{project['id']} rate set to "
              f"{format_money(project['hourly_rate'])}/h "
              "(existing entries keep their snapshot rate).")
    elif cmd == "start":
        status = service.start_timer(args.project_id, args.description,
                                     at=args.at, switch=args.switch)
        if args.json:
            _print_json(status)
        else:
            t = status["timer"]
            if status.get("stopped_entry"):
                e = status["stopped_entry"]
                print(f"Stopped previous timer: {_entry_line(e)}")
            print(f"Timer started: {t['client_name']} / {t['project_name']}"
                  f" at {t['started_at']}")
    elif cmd == "stop":
        entry = service.stop_timer(at=args.at, description=args.description)
        if args.json:
            _print_json(entry)
        else:
            print(f"Saved entry: {_entry_line(entry)} "
                  f"(raw {format_duration(entry['raw_seconds'])})")
    elif cmd == "discard":
        timer = service.discard_timer()
        print(f"Discarded timer for {timer['project_name']} "
              f"(started {timer['started_at']}); nothing saved.")
    elif cmd == "status":
        status = service.timer_status(at=args.at)
        if args.json:
            _print_json(status)
        elif status["running"]:
            t = status["timer"]
            print(f"Running: {t['client_name']} / {t['project_name']}"
                  f"{' - ' + t['description'] if t['description'] else ''}")
            print(f"Started: {t['started_at']}  Elapsed: {status['elapsed']}")
        else:
            print("No timer running.")
    elif cmd == "add-entry":
        entry = service.add_entry(
            args.project_id, description=args.description, date=args.date,
            start_time=args.start_time, end_time=args.end_time,
            duration_minutes=args.minutes, started_at=args.started_at,
            ended_at=args.ended_at, billable=not args.non_billable,
            billed=args.billed,
        )
        if args.json:
            _print_json(entry)
        else:
            print(f"Saved entry: {_entry_line(entry)}")
    elif cmd == "entries":
        entries = service.list_entries(
            client_id=args.client, project_id=args.project, month=args.month,
            date_from=args.date_from, date_to=args.date_to,
            billed=False if args.unbilled else None, limit=args.limit,
        )
        if args.json:
            _print_json(entries)
        else:
            for e in entries:
                print(_entry_line(e))
            if not entries:
                print("No entries match.")
    elif cmd == "delete-entry":
        service.delete_entry(args.entry_id)
        print(f"Entry #{args.entry_id} deleted.")
    elif cmd == "dashboard":
        dash = service.dashboard(at=args.at)
        if args.json:
            data = dict(dash)
            data["alerts"] = [
                {"code": a.code, "message_en": a.message_en,
                 "message_he": a.message_he,
                 "elapsed_seconds": a.elapsed_seconds}
                for a in dash["alerts"]
            ]
            _print_json(data)
        else:
            print(f"Dashboard for {dash['date']} (week from {dash['week_from']})")
            for label, totals in (("Today", dash["today"]),
                                  ("Week", dash["week"]),
                                  ("Month", dash["month_totals"])):
                print(f"  {label:<6} {totals['hours']:.2f} billable hours  "
                      f"{format_money(totals['amount'])}  "
                      f"({totals['entries']} entries)")
            unbilled = dash["unbilled"]
            print(f"  Unbilled: {format_money(unbilled['amount'])} "
                  f"({unbilled['entries']} entries, "
                  f"{unbilled['hours']:.2f} hours)")
            timer = dash["timer"]
            if timer["running"]:
                t = timer["timer"]
                print(f"  Timer running: {t['client_name']} / "
                      f"{t['project_name']}  elapsed {timer['elapsed']}")
            else:
                print("  Timer: not running")
            for alert in dash["alerts"]:
                print(f"  ALERT [{alert.code}] {alert.message_en}")
    elif cmd == "alerts":
        alerts = service.alerts(at=args.at)
        if args.json:
            _print_json([{"code": a.code, "message_en": a.message_en,
                          "message_he": a.message_he,
                          "elapsed_seconds": a.elapsed_seconds}
                         for a in alerts])
        elif alerts:
            for alert in alerts:
                print(f"[{alert.code}] {alert.message_en}")
        else:
            print("No active alerts.")
    elif cmd == "report":
        report = monthly_report(service, args.client, args.month)
        if args.json and args.format == "text" and not args.out:
            _print_json(report)
        elif args.format == "pdf":
            data = render_report_pdf(report)
            if args.out:
                with open(args.out, "wb") as fh:
                    fh.write(data)
                print(f"PDF report written: {args.out} ({len(data)} bytes)")
            else:
                sys.stdout.buffer.write(data)
        else:
            text = (render_report_html(report) if args.format == "html"
                    else render_report_text(report))
            if args.out:
                with open(args.out, "w", encoding="utf-8") as fh:
                    fh.write(text)
                print(f"Report written: {args.out}")
            else:
                print(text, end="" if text.endswith("\n") else "\n")
        if args.mark_billed:
            count = service.mark_billed(client_id=args.client,
                                        month=args.month)
            print(f"Marked {count} entr{'y' if count == 1 else 'ies'} as billed.",
                  file=sys.stderr)
    elif cmd == "mark-billed":
        count = service.mark_billed(client_id=args.client, month=args.month)
        print(f"Marked {count} entr{'y' if count == 1 else 'ies'} as billed.")
    elif cmd == "export":
        text = export_csv(service, args.kind)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            print(f"Exported {args.kind} to {args.out}")
        else:
            print(text, end="")
    elif cmd == "import":
        if args.file == "-":
            text = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8-sig") as fh:
                text = fh.read()
        result = import_csv(service, args.kind, text)
        print(f"Imported {args.kind}: {result['created']} created, "
              f"{result['skipped']} skipped.")
    elif cmd == "config":
        if args.key is None:
            settings = service.get_settings()
            if args.json:
                _print_json(settings)
            else:
                print(f"long_timer_hours = {settings['long_timer_hours']}")
                print(f"workday_alert_time = {settings['workday_alert_time']}")
                print("workdays = "
                      + ",".join(str(d) for d in settings["workdays"])
                      + "  (Mon=0..Sun=6)")
        elif args.value is None:
            raise TimeDeskError("config needs a value: config <key> <value>")
        else:
            stored = service.set_setting(args.key, args.value)
            print(f"{args.key} = {stored}")
    elif cmd == "serve":
        from .web import serve

        token = os.environ.get("TIMEDESK_TOKEN")
        allowed = None
        if args.allowed_host:
            allowed = {"localhost", "127.0.0.1", "::1", *args.allowed_host}
        print(f"TimeDesk web UI on http://{args.host}:{args.port}/ "
              "(Ctrl+C to stop)")
        serve(store, host=args.host, port=args.port, token=token,
              allowed_hosts=allowed, secure_cookies=args.secure_cookies)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
