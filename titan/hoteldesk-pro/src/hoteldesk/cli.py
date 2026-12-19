"""Command-line interface for HotelDesk Pro.

``main(argv) -> int`` is the testable entry point; ``main_entry()`` is
the console-script wrapper.  The database path comes from ``--db``
(accepted before or after the subcommand), then the ``HOTELDESK_DB``
environment variable, then ``hoteldesk.db``.  ``serve`` reads its auth
token from ``HOTELDESK_TOKEN``.  Domain and database errors are reported on stderr
with exit code 1; argparse usage errors exit with code 2.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

try:  # pragma: no cover - exercised once sibling modules land
    from .domain import format_cents as _domain_format_cents
except ImportError:  # pragma: no cover
    _domain_format_cents = None

ROOM_STATUSES = ("clean", "dirty", "cleaning", "out_of_order")
RESERVATION_STATUSES = (
    "reserved", "checked_in", "checked_out", "cancelled", "no_show")
HOUSEKEEPING_STATUSES = ("pending", "in_progress", "done")
MAINTENANCE_STATUSES = ("open", "in_progress", "resolved")
MAINTENANCE_PRIORITIES = ("low", "normal", "high", "urgent")
CHARGE_KINDS = (
    "room", "breakfast", "minibar", "laundry", "parking", "other",
    "cancellation_fee", "tax")
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
CHANNELS = ("direct", "phone", "walk_in", "ota", "other")


def _money(cents) -> str:
    if isinstance(cents, bool) or not isinstance(cents, int):
        return str(cents)
    if _domain_format_cents is not None:
        return _domain_format_cents(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _fmt(key, value) -> str:
    if key.endswith("_cents"):
        return _money(value)
    return "" if value is None else str(value)


def _print_record(record) -> None:
    for key, value in record.items():
        if isinstance(value, (list, dict)):
            continue
        print(f"{key}: {_fmt(key, value)}")


def _print_records(records, empty="No records.") -> None:
    records = list(records or [])
    if not records:
        print(empty)
        return
    keys: list[str] = []
    for record in records:
        for key in record:
            if key not in keys and not isinstance(record[key], (list, dict)):
                keys.append(key)
    print(" | ".join(keys))
    for record in records:
        print(" | ".join(_fmt(k, record.get(k, "")) for k in keys))


@contextmanager
def _open_service(db_path):
    """Open Store + HotelService, creating parent directories."""
    from .services import HotelService
    from .store import Store

    if db_path != ":memory:":
        parent = Path(db_path).expanduser().parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
    store = Store(db_path)
    try:
        yield HotelService(store), store
    finally:
        store.close()


def _add_db(parser):
    parser.add_argument(
        "--db", default=argparse.SUPPRESS, metavar="PATH",
        help="database path (default: $HOTELDESK_DB or hoteldesk.db)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hoteldesk",
        description="HotelDesk Pro - local-first hotel management.")
    parser.add_argument(
        "--db", default=None, metavar="PATH",
        help="database path (default: $HOTELDESK_DB or hoteldesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    def leaf(parent, name, help_text):
        p = parent.add_parser(name, help=help_text)
        _add_db(p)
        return p

    def group(name, help_text):
        p = sub.add_parser(name, help=help_text)
        _add_db(p)
        return p.add_subparsers(dest="subcommand", required=True)

    leaf(sub, "init", "initialize the database")
    leaf(sub, "demo", "seed fictional demo data")

    g = group("settings", "property settings")
    leaf(g, "show", "show settings")
    p = leaf(g, "set", "update settings")
    p.add_argument("--property-name")
    p.add_argument("--currency")
    p.add_argument("--tax-bp", type=int)

    g = group("room-type", "room types")
    p = leaf(g, "add", "add a room type")
    p.add_argument("--name", required=True)
    p.add_argument("--capacity", type=int, required=True)
    p.add_argument("--base-rate", required=True,
                   help="nightly base rate, e.g. 120.00")
    p.add_argument("--description", default="")
    leaf(g, "list", "list room types")

    g = group("room", "rooms")
    p = leaf(g, "add", "add a room")
    p.add_argument("--room-type-id", type=int, required=True)
    p.add_argument("--number", required=True)
    p.add_argument("--floor", type=int, default=0)
    p.add_argument("--status", choices=ROOM_STATUSES, default="clean")
    p.add_argument("--notes", default="")
    p = leaf(g, "list", "list rooms")
    p.add_argument("--status", choices=ROOM_STATUSES)
    p = leaf(g, "status", "set a room's status")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=ROOM_STATUSES)

    g = group("rate", "seasonal rate rules")
    p = leaf(g, "add", "add a rate rule")
    p.add_argument("--room-type-id", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--start-date", required=True)
    p.add_argument("--end-date", required=True)
    p.add_argument("--nightly-rate", required=True)
    p.add_argument("--priority", type=int, default=0)
    p = leaf(g, "list", "list rate rules")
    p.add_argument("--room-type-id", type=int)
    p = leaf(g, "delete", "delete a rate rule")
    p.add_argument("id", type=int)

    g = group("guest", "guests")
    p = leaf(g, "add", "add a guest")
    p.add_argument("--full-name", "--name", dest="full_name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--country", default="")
    p.add_argument("--notes", default="")
    p = leaf(g, "list", "list guests")
    p.add_argument("--search")

    p = leaf(sub, "quote", "quote a stay")
    p.add_argument("--room-type-id", type=int, required=True)
    p.add_argument("--check-in", required=True)
    p.add_argument("--check-out", required=True)

    p = leaf(sub, "availability", "list available rooms")
    p.add_argument("--check-in", required=True)
    p.add_argument("--check-out", required=True)
    p.add_argument("--guests", type=int, default=1)
    p.add_argument("--room-type-id", type=int)

    g = group("reservation", "reservations")
    p = leaf(g, "create", "create a reservation")
    p.add_argument("--guest-id", type=int, required=True)
    p.add_argument("--room-id", type=int, required=True)
    p.add_argument("--check-in", required=True)
    p.add_argument("--check-out", required=True)
    p.add_argument("--adults", type=int, default=1)
    p.add_argument("--children", type=int, default=0)
    p.add_argument("--channel", choices=CHANNELS, default="direct")
    p.add_argument("--deposit", default="0")
    p.add_argument("--notes", default="")
    p = leaf(g, "list", "list reservations")
    p.add_argument("--status", choices=RESERVATION_STATUSES)
    p.add_argument("--from-date")
    p.add_argument("--to-date")
    p = leaf(g, "show", "show a reservation")
    p.add_argument("id", type=int)
    p = leaf(g, "cancel", "cancel a reservation")
    p.add_argument("id", type=int)
    p.add_argument("--cancel-date", "--date", dest="cancel_date")
    p = leaf(g, "no-show", "mark a reservation as no-show")
    p.add_argument("id", type=int)
    p.add_argument("--date", "--on-date", dest="on_date")
    p = leaf(g, "check-in", "check a reservation in")
    p.add_argument("id", type=int)
    p.add_argument("--date", "--on-date", dest="on_date")
    p = leaf(g, "check-out", "check a reservation out")
    p.add_argument("id", type=int)
    p.add_argument("--date", "--on-date", dest="on_date")

    g = group("charge", "folio charges")
    p = leaf(g, "add", "add a charge")
    p.add_argument("--reservation-id", type=int, required=True)
    p.add_argument("--kind", choices=CHARGE_KINDS, required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--charge-date", "--date", dest="charge_date")
    p = leaf(g, "void", "void a charge")
    p.add_argument("id", type=int)

    g = group("payment", "folio payments")
    p = leaf(g, "add", "add a payment")
    p.add_argument("--reservation-id", type=int, required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--method", choices=PAYMENT_METHODS, default="card")
    p.add_argument("--paid-date", "--date", dest="paid_date")
    p.add_argument("--reference", default="")
    p = leaf(g, "void", "void a payment")
    p.add_argument("id", type=int)

    p = leaf(sub, "folio", "show a reservation folio")
    p.add_argument("id", type=int)

    g = group("housekeeping", "housekeeping tasks")
    p = leaf(g, "add", "add a housekeeping task")
    p.add_argument("--room-id", type=int, required=True)
    p.add_argument("--task-date", "--date", dest="task_date", required=True)
    p.add_argument("--assignee", default="")
    p.add_argument("--notes", default="")
    p = leaf(g, "list", "list housekeeping tasks")
    p.add_argument("--status", choices=HOUSEKEEPING_STATUSES)
    p.add_argument("--task-date", "--date", dest="task_date")
    p = leaf(g, "status", "set a task's status")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=HOUSEKEEPING_STATUSES)

    g = group("maintenance", "maintenance tickets")
    p = leaf(g, "add", "add a maintenance ticket")
    p.add_argument("--room-id", type=int, required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--priority", choices=MAINTENANCE_PRIORITIES,
                   default="normal")
    p.add_argument("--reported-date", "--date", dest="reported_date")
    p.add_argument("--notes", default="")
    p = leaf(g, "list", "list maintenance tickets")
    p.add_argument("--status", choices=MAINTENANCE_STATUSES)
    p = leaf(g, "status", "set a ticket's status")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=MAINTENANCE_STATUSES)
    p.add_argument("--date", "--on-date", dest="on_date")

    p = leaf(sub, "dashboard", "show today's dashboard")
    p.add_argument("--date", "--on-date", dest="on_date")

    p = leaf(sub, "occupancy", "occupancy report")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)

    leaf(sub, "arrears", "checked-out reservations with a balance")

    p = leaf(sub, "export", "export a table as CSV")
    p.add_argument("table")
    p.add_argument("--out", metavar="FILE")

    p = leaf(sub, "import", "import a table from CSV")
    p.add_argument("table")
    p.add_argument("file")

    p = leaf(sub, "serve", "serve the local web interface")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)

    return parser


def _run(args, service, store) -> int:
    cmd = args.command
    sub = getattr(args, "subcommand", None)

    if cmd == "init":
        print("Database initialized.")
        _print_record(service.get_settings())
    elif cmd == "demo":
        counts = service.seed_demo()
        print("Demo data seeded:")
        _print_record(counts)
    elif cmd == "settings":
        if sub == "show":
            _print_record(service.get_settings())
        else:
            if (args.property_name is None and args.currency is None
                    and args.tax_bp is None):
                raise _usage_error(
                    "settings set needs --property-name, --currency "
                    "and/or --tax-bp")
            _print_record(service.update_settings(
                property_name=args.property_name,
                currency=args.currency, tax_bp=args.tax_bp))
    elif cmd == "room-type":
        if sub == "add":
            _print_record(service.add_room_type(
                args.name, args.capacity, args.base_rate,
                description=args.description))
        else:
            _print_records(service.list_room_types(), "No room types.")
    elif cmd == "room":
        if sub == "add":
            _print_record(service.add_room(
                args.room_type_id, args.number, floor=args.floor,
                status=args.status, notes=args.notes))
        elif sub == "list":
            _print_records(service.list_rooms(status=args.status),
                           "No rooms.")
        else:
            _print_record(service.set_room_status(args.id, args.status))
    elif cmd == "rate":
        if sub == "add":
            _print_record(service.add_rate_rule(
                args.room_type_id, args.name, args.start_date,
                args.end_date, args.nightly_rate, priority=args.priority))
        elif sub == "list":
            _print_records(
                service.list_rate_rules(room_type_id=args.room_type_id),
                "No rate rules.")
        else:
            service.delete_rate_rule(args.id)
            print(f"Rate rule {args.id} deleted.")
    elif cmd == "guest":
        if sub == "add":
            _print_record(service.add_guest(
                args.full_name, email=args.email, phone=args.phone,
                country=args.country, notes=args.notes))
        else:
            _print_records(service.list_guests(search=args.search),
                           "No guests.")
    elif cmd == "quote":
        quote = service.quote(args.room_type_id, args.check_in,
                              args.check_out)
        print(f"nights: {quote.get('nights')}")
        for night in quote.get("per_night", []):
            print(f"{night.get('date')}: {_money(night.get('rate_cents'))}")
        for key in ("room_total_cents", "tax_cents", "grand_total_cents"):
            if key in quote:
                print(f"{key}: {_money(quote[key])}")
    elif cmd == "availability":
        _print_records(service.available_rooms(
            args.check_in, args.check_out, guests=args.guests,
            room_type_id=args.room_type_id), "No rooms available.")
    elif cmd == "reservation":
        if sub == "create":
            _print_record(service.create_reservation(
                args.guest_id, args.room_id, args.check_in, args.check_out,
                adults=args.adults, children=args.children,
                channel=args.channel, deposit=args.deposit,
                notes=args.notes))
        elif sub == "list":
            _print_records(service.list_reservations(
                status=args.status, from_date=args.from_date,
                to_date=args.to_date), "No reservations.")
        elif sub == "show":
            _print_record(service.get_reservation(args.id))
        elif sub == "cancel":
            _print_record(service.cancel_reservation(
                args.id, cancel_date=args.cancel_date))
        elif sub == "no-show":
            _print_record(service.mark_no_show(args.id, on_date=args.on_date))
        elif sub == "check-in":
            _print_record(service.check_in(args.id, on_date=args.on_date))
        else:  # check-out
            _print_record(service.check_out(args.id, on_date=args.on_date))
    elif cmd == "charge":
        if sub == "add":
            _print_record(service.add_charge(
                args.reservation_id, args.kind, args.amount,
                description=args.description,
                charge_date=args.charge_date))
        else:
            _print_record(service.void_charge(args.id))
    elif cmd == "payment":
        if sub == "add":
            _print_record(service.add_payment(
                args.reservation_id, args.amount, method=args.method,
                paid_date=args.paid_date, reference=args.reference))
        else:
            _print_record(service.void_payment(args.id))
    elif cmd == "folio":
        folio = service.folio(args.id)
        print("Reservation:")
        _print_record(folio.get("reservation", {}))
        print("Charges:")
        _print_records(folio.get("charges", []), "No charges.")
        print("Payments:")
        _print_records(folio.get("payments", []), "No payments.")
        for key in ("charges_total_cents", "payments_total_cents",
                    "balance_cents"):
            if key in folio:
                print(f"{key}: {_money(folio[key])}")
    elif cmd == "housekeeping":
        if sub == "add":
            _print_record(service.add_housekeeping(
                args.room_id, args.task_date, assignee=args.assignee,
                notes=args.notes))
        elif sub == "list":
            _print_records(service.list_housekeeping(
                status=args.status, task_date=args.task_date),
                "No housekeeping tasks.")
        else:
            _print_record(service.set_housekeeping_status(
                args.id, args.status))
    elif cmd == "maintenance":
        if sub == "add":
            _print_record(service.add_maintenance(
                args.room_id, args.title, priority=args.priority,
                reported_date=args.reported_date, notes=args.notes))
        elif sub == "list":
            _print_records(service.list_maintenance(status=args.status),
                           "No maintenance tickets.")
        else:
            _print_record(service.set_maintenance_status(
                args.id, args.status, on_date=args.on_date))
    elif cmd == "dashboard":
        from . import reports

        data = reports.dashboard(service, on_date=args.on_date)
        _print_record(data)
        print("Arrivals:")
        _print_records(data.get("arrivals_list", []), "No arrivals.")
        print("Departures:")
        _print_records(data.get("departures_list", []), "No departures.")
    elif cmd == "occupancy":
        from . import reports

        data = reports.occupancy_report(service, args.start, args.end)
        rows = data.get("rows") or next(
            (v for v in data.values()
             if isinstance(v, list) and v and isinstance(v[0], dict)), [])
        _print_records(rows, "No occupancy rows.")
        _print_record({k: v for k, v in data.items()
                       if not isinstance(v, (list, dict))})
    elif cmd == "arrears":
        from . import reports

        _print_records(reports.arrears(service), "No arrears.")
    elif cmd == "export":
        from . import io_csv

        text = io_csv.export_table(store, args.table)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8", newline="")
            print(f"Exported {args.table} to {args.out}.")
        else:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
    elif cmd == "import":
        from . import io_csv

        text = Path(args.file).read_text(encoding="utf-8-sig")
        result = io_csv.import_table(service, args.table, text)
        print(f"inserted: {result.get('inserted', 0)}")
        print(f"skipped: {result.get('skipped', 0)}")
        errors = result.get("errors") or []
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1 if errors else 0
    elif cmd == "serve":
        from . import web

        token = os.environ.get("HOTELDESK_TOKEN") or None
        print(f"HotelDesk Pro serving on http://{args.host}:{args.port}/ "
              "(Ctrl+C to stop)")
        web.serve(service, args.host, args.port, token=token)
    else:  # pragma: no cover - argparse restricts commands
        raise _usage_error(f"unknown command: {cmd}")
    return 0


class _UsageError(Exception):
    pass


def _usage_error(message):
    return _UsageError(message)


def main(argv=None) -> int:
    """Run the CLI; return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    db_path = getattr(args, "db", None) or os.environ.get(
        "HOTELDESK_DB") or "hoteldesk.db"
    try:
        from .errors import HotelDeskError
    except ImportError:  # pragma: no cover
        HotelDeskError = Exception  # type: ignore[assignment,misc]
    try:
        with _open_service(db_path) as (service, store):
            return _run(args, service, store)
    except _UsageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except HotelDeskError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError, sqlite3.Error) as exc:
        # Database errors (constraint, locked, corrupt, oversized id)
        # are reported cleanly, never as a traceback.
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main_entry() -> None:
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    main_entry()
