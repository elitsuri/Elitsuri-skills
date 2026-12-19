"""Command-line interface for RealtyDesk.

Examples:
  realtydesk --db office.db init
  realtydesk --db office.db seed-demo
  realtydesk --db office.db add-client --name "Dana Levi" --phone 050-1234567 \
      --kind buyer --budget-max 2400000 --areas "Ramat Gan,Givatayim" \
      --rooms-min 4 --requirements parking,elevator --follow-up 2026-12-25
  realtydesk --db office.db add-property --address "Herzl 10" --city "Ramat Gan" \
      --price 2290000 --rooms 4 --floor 3 --owner-name "Owner" \
      --owner-phone 050-7654321 --features parking,elevator
  realtydesk --db office.db due
  realtydesk --db office.db dashboard
  realtydesk --db office.db serve --port 8765
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from datetime import date
from pathlib import Path

from . import io_csv, reports, services
from .domain import (
    CLIENT_KINDS, CLIENT_STATUSES, FEATURES, LISTING_TYPES,
    PROPERTY_STATUSES, Client, Property, validate_date, whatsapp_message,
)
from .errors import RealtyDeskError
from .store import Store, seed_demo

DEFAULT_DB = os.environ.get("REALTYDESK_DB", "realtydesk.db")


def _split(value):
    return [v.strip() for v in (value or "").replace(";", ",").split(",")
            if v.strip()]


def _print_matches(matches, with_whatsapp=False):
    if not matches:
        print("אין התאמות כרגע.")
        return
    print(f"נמצאו {len(matches)} התאמות:")
    for match in matches:
        print(reports._match_block(match, with_whatsapp))
        print()


def build_parser():
    parser = argparse.ArgumentParser(
        prog="realtydesk",
        description="RealtyDesk — client & property tracking for "
                    "Israeli real-estate agents (local, stdlib only).")
    parser.add_argument("--db", default=DEFAULT_DB,
                        help="SQLite database path (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create/open the local database")
    sub.add_parser("seed-demo", help="add clearly fictional demo data")

    p = sub.add_parser("add-client", help="add a client, show matching properties")
    p.add_argument("--name", required=True)
    p.add_argument("--phone", required=True)
    p.add_argument("--kind", choices=CLIENT_KINDS, default="buyer")
    p.add_argument("--budget-max", required=True, type=int)
    p.add_argument("--budget-min", type=int, default=0)
    p.add_argument("--areas", default="", help="comma-separated areas/cities")
    p.add_argument("--rooms-min", type=float, default=0)
    p.add_argument("--rooms-max", type=float, default=0)
    p.add_argument("--requirements", default="",
                   help=f"comma-separated: {', '.join(FEATURES)}")
    p.add_argument("--status", choices=CLIENT_STATUSES, default="new")
    p.add_argument("--follow-up", default="", help="YYYY-MM-DD")
    p.add_argument("--notes", default="")
    p.add_argument("--whatsapp", action="store_true",
                   help="also print ready-to-send WhatsApp text per match")

    p = sub.add_parser("add-property",
                       help="add a property, show matching clients")
    p.add_argument("--address", required=True)
    p.add_argument("--area", default="")
    p.add_argument("--city", default="")
    p.add_argument("--listing-type", choices=LISTING_TYPES, default="sale")
    p.add_argument("--price", required=True, type=int)
    p.add_argument("--rooms", required=True, type=float)
    p.add_argument("--floor", type=int, default=0)
    p.add_argument("--total-floors", type=int, default=0)
    p.add_argument("--owner-name", default="")
    p.add_argument("--owner-phone", default="")
    p.add_argument("--features", default="",
                   help=f"comma-separated: {', '.join(FEATURES)}")
    p.add_argument("--status", choices=PROPERTY_STATUSES, default="active")
    p.add_argument("--notes", default="")
    p.add_argument("--whatsapp", action="store_true")

    p = sub.add_parser("list-clients")
    p.add_argument("--status", choices=CLIENT_STATUSES)
    p.add_argument("--kind", choices=CLIENT_KINDS)
    p = sub.add_parser("list-properties")
    p.add_argument("--status", choices=PROPERTY_STATUSES)
    p.add_argument("--listing-type", choices=LISTING_TYPES)

    p = sub.add_parser("set-client-status")
    p.add_argument("client_id", type=int)
    p.add_argument("status", choices=CLIENT_STATUSES)
    p = sub.add_parser("set-follow-up")
    p.add_argument("client_id", type=int)
    p.add_argument("follow_up", help="YYYY-MM-DD, or 'none' to clear")
    p = sub.add_parser("set-property-status")
    p.add_argument("property_id", type=int)
    p.add_argument("status", choices=PROPERTY_STATUSES)
    p = sub.add_parser("delete-client")
    p.add_argument("client_id", type=int)
    p = sub.add_parser("delete-property")
    p.add_argument("property_id", type=int)

    p = sub.add_parser("matches", help="all matches, or for one client/property")
    p.add_argument("--client", type=int)
    p.add_argument("--property", type=int)
    p.add_argument("--whatsapp", action="store_true")

    p = sub.add_parser("whatsapp", help="ready-to-send WhatsApp text for a match")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--property", type=int, required=True)
    p.add_argument("--agent-name", default="")

    p = sub.add_parser("due", help="who to call back today")
    p.add_argument("--upcoming", action="store_true",
                   help="include the next 7 days")
    p.add_argument("--date", default="", help="treat this YYYY-MM-DD as today")

    p = sub.add_parser("dashboard")
    p.add_argument("--json", action="store_true")
    p.add_argument("--date", default="")

    p = sub.add_parser("report")
    p.add_argument("--whatsapp", action="store_true")
    p.add_argument("--date", default="")
    p.add_argument("--out", default="", help="write report to this file")

    p = sub.add_parser("export", help="export clients/properties to CSV")
    p.add_argument("--clients", default="")
    p.add_argument("--properties", default="")
    p = sub.add_parser("import", help="import clients/properties from CSV")
    p.add_argument("--clients", default="")
    p.add_argument("--properties", default="")

    p = sub.add_parser("serve", help="run the Hebrew RTL local web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--token", default="",
                   help="access token (default: REALTYDESK_TOKEN env, "
                        "else a random token is printed once)")
    return parser


def _today(args):
    value = getattr(args, "date", "") or ""
    return validate_date(value) if value else date.today()


def run(args, store):
    cmd = args.command
    if cmd == "init":
        print(f"RealtyDesk database ready: {store.path}")
        print(store.counts())
    elif cmd == "seed-demo":
        result = seed_demo(store)
        print(f"Demo data added (fictional): {result}")
        print(reports.dashboard_report(store))
    elif cmd == "add-client":
        client = Client(
            name=args.name, phone=args.phone, kind=args.kind,
            budget_max=args.budget_max, budget_min=args.budget_min,
            areas=_split(args.areas), rooms_min=args.rooms_min,
            rooms_max=args.rooms_max, requirements=_split(args.requirements),
            status=args.status, follow_up_date=args.follow_up or None,
            notes=args.notes)
        client, matches = services.add_client_with_matches(store, client)
        print(f"הלקוח נוסף: #{client.id} {client.name}")
        _print_matches(matches, args.whatsapp)
    elif cmd == "add-property":
        prop = Property(
            address=args.address, area=args.area, city=args.city,
            listing_type=args.listing_type, price=args.price,
            rooms=args.rooms, floor=args.floor,
            total_floors=args.total_floors, owner_name=args.owner_name,
            owner_phone=args.owner_phone, features=_split(args.features),
            status=args.status, notes=args.notes)
        prop, matches = services.add_property_with_matches(store, prop)
        print(f"הנכס נוסף: #{prop.id} {prop.location}")
        _print_matches(matches, args.whatsapp)
    elif cmd == "list-clients":
        clients = store.list_clients(status=args.status, kind=args.kind)
        for client in clients:
            print(reports._client_line(client, date.today()))
        print(f"סך הכל: {len(clients)} לקוחות")
    elif cmd == "list-properties":
        props = store.list_properties(
            status=args.status, listing_type=args.listing_type)
        for prop in props:
            print(reports._property_line(prop))
        print(f"סך הכל: {len(props)} נכסים")
    elif cmd == "set-client-status":
        client = store.get_client(args.client_id)
        client.status = args.status
        store.update_client(client)
        print(f"#{client.id} {client.name}: {client.status}")
    elif cmd == "set-follow-up":
        client = store.get_client(args.client_id)
        client.follow_up_date = (
            None if args.follow_up.lower() == "none"
            else validate_date(args.follow_up, "follow_up"))
        store.update_client(client)
        print(f"#{client.id} {client.name}: follow-up "
              f"{client.follow_up_date or 'none'}")
    elif cmd == "set-property-status":
        prop = store.get_property(args.property_id)
        prop.status = args.status
        store.update_property(prop)
        print(f"#{prop.id} {prop.location}: {prop.status}")
    elif cmd == "delete-client":
        store.delete_client(args.client_id)
        print(f"client {args.client_id} deleted")
    elif cmd == "delete-property":
        store.delete_property(args.property_id)
        print(f"property {args.property_id} deleted")
    elif cmd == "matches":
        if args.client:
            matches = services.client_matches(store, args.client)
        elif args.property:
            matches = services.property_matches(store, args.property)
        else:
            matches = services.every_match(store)
        _print_matches(matches, args.whatsapp)
    elif cmd == "whatsapp":
        from .domain import score_match
        client = store.get_client(args.client)
        prop = store.get_property(args.property)
        match = score_match(client, prop)
        if match is None:
            print("אין התאמה בין הלקוח לנכס לפי הכללים.")
            return 1
        print(whatsapp_message(match, args.agent_name))
    elif cmd == "due":
        print(reports.call_back_report(store, _today(args), args.upcoming))
    elif cmd == "dashboard":
        if args.json:
            print(json.dumps(services.dashboard(store, _today(args)),
                             ensure_ascii=False, indent=2))
        else:
            print(reports.dashboard_report(store, _today(args)))
    elif cmd == "report":
        text = reports.full_report(store, _today(args), args.whatsapp)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"report written: {args.out}")
        else:
            print(text)
    elif cmd == "export":
        if not args.clients and not args.properties:
            print("error: pass --clients FILE and/or --properties FILE",
                  file=sys.stderr)
            return 2
        if args.clients:
            io_csv.write_csv_file(args.clients,
                                  io_csv.export_clients_csv(store))
            print(f"clients exported: {args.clients}")
        if args.properties:
            io_csv.write_csv_file(args.properties,
                                  io_csv.export_properties_csv(store))
            print(f"properties exported: {args.properties}")
    elif cmd == "import":
        if not args.clients and not args.properties:
            print("error: pass --clients FILE and/or --properties FILE",
                  file=sys.stderr)
            return 2
        for label, path, importer in (
                ("clients", args.clients, io_csv.import_clients_csv),
                ("properties", args.properties,
                 io_csv.import_properties_csv)):
            if not path:
                continue
            text = Path(path).read_text(encoding="utf-8-sig")
            imported, errors = importer(store, text)
            print(f"{label}: imported {imported}, errors {len(errors)}")
            for error in errors:
                print(f"  {error}", file=sys.stderr)
            if errors:
                return 1
    elif cmd == "serve":
        from .web import serve
        token = args.token or os.environ.get("REALTYDESK_TOKEN", "")
        if not token:
            token = secrets.token_urlsafe(24)
            print(f"Access token (shown once): {token}")
        print(f"RealtyDesk web UI: http://{args.host}:{args.port}/")
        serve(store, host=args.host, port=args.port, token=token)
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        return run(args, store)
    except RealtyDeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
