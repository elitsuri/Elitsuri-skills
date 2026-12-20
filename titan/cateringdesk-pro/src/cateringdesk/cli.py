"""Command-line interface for CateringDesk Pro.

Money arguments are integer cents, net of VAT unless stated:
``--price-per-guest-cents 12000`` means 120.00 NIS per guest plus
18% VAT on the quote. Dates are ``YYYY-MM-DD``; datetimes accept
``"YYYY-MM-DD HH:MM"``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta

from . import reports
from .errors import CateringError
from .io_csv import export_csv, export_snapshot, import_csv, import_snapshot
from .services import (
    EVENT_STATUSES,
    EVENT_TYPES,
    EXTRA_KINDS,
    MENU_CATEGORIES,
    PAYMENT_KINDS,
    PAYMENT_METHODS,
    QUOTE_STATUSES,
    RESERVATION_STATUSES,
    STAFF_ROLES,
    CateringService,
)
from .store import TABLES, Store
from .web import fmt_cents, serve

__all__ = ["build_parser", "fmt_cents", "main"]


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_cents") and isinstance(value, int):
        return f"{fmt_cents(value)} ({value})"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def print_rows(rows, empty="No records found.") -> None:
    if not rows:
        print(empty)
        return
    for row in rows:
        print(" | ".join(
            f"{key}={_fmt_value(key, value)}"
            for key, value in row.items()
            if not isinstance(value, (dict, list))))


def print_value(value, indent=0) -> None:
    prefix = "  " * indent
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                print(f"{prefix}{key}:")
                print_value(item, indent + 1)
            else:
                print(f"{prefix}{key}: {_fmt_value(key, item)}")
    elif isinstance(value, list):
        if not value:
            print(f"{prefix}(none)")
        for item in value:
            if isinstance(item, dict):
                print(prefix + " | ".join(
                    f"{key}={_fmt_value(key, val)}"
                    for key, val in item.items()
                    if not isinstance(val, (dict, list))))
                for key, val in item.items():
                    if isinstance(val, (dict, list)) and val:
                        print(f"{prefix}  {key}:")
                        print_value(val, indent + 2)
            else:
                print(f"{prefix}{item}")
    else:
        print(f"{prefix}{value}")


def _parse_extra(text: str) -> dict:
    """``kind:description:qty:unit_price_cents`` (description may not
    contain a colon; use --extra-json for anything fancier)."""
    parts = text.split(":")
    if len(parts) != 4:
        raise CateringError(
            f"Extra must be kind:description:qty:unit_price_cents, "
            f"got {text!r}.")
    kind, description, qty, unit = parts
    try:
        return {"kind": kind.strip(), "description": description.strip(),
                "qty": int(qty), "unit_price_cents": int(unit)}
    except ValueError:
        raise CateringError(
            f"Extra qty and unit price must be integers: {text!r}.") from None


def _parse_extra_json(text: str) -> dict:
    """One extra as a JSON object, e.g.
    ``{"kind": "bar", "description": "Wine: red", "qty": 10,
    "unit_price_cents": 8000}``."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise CateringError(
            f"--extra-json must be a JSON object, got {text!r}.") from None
    if not isinstance(value, dict):
        raise CateringError(
            f"--extra-json must be a JSON object, got {text!r}.")
    return value


def _parse_item_ids(text: str) -> list:
    ids = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            raise CateringError(
                f"--item-ids must be comma-separated integers, "
                f"got {text!r}.") from None
    return ids


def _read_file(path: str, encoding: str = "utf-8") -> str:
    try:
        with open(path, encoding=encoding) as handle:
            return handle.read()
    except OSError as exc:
        raise CateringError(
            f"Cannot read {path}: {exc.strerror or exc}.") from None
    except UnicodeDecodeError:
        raise CateringError(
            f"Cannot read {path}: not valid {encoding} text.") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cateringdesk",
        description="CateringDesk Pro - local catering / events "
                    "management. Money is integer cents, net of VAT.")
    parser.add_argument("--db", default="cateringdesk.db",
                        help="SQLite database file (default cateringdesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Seed fictional demo data into an empty database")
    sub.add_parser("dashboard", help="Show headline numbers")

    serve_cmd = sub.add_parser("serve", help="Start the local web dashboard")
    serve_cmd.add_argument("--host", default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=8768)
    serve_cmd.add_argument("--token", default=None,
                           help="Access token (generated and printed if omitted)")

    setting = sub.add_parser("set-setting")
    setting.add_argument("--key", required=True)
    setting.add_argument("--value", required=True)
    get_setting = sub.add_parser("get-setting")
    get_setting.add_argument("--key", required=True)
    get_setting.add_argument("--default", default="")

    client = sub.add_parser("add-client")
    client.add_argument("--name", required=True)
    client.add_argument("--phone", default="")
    client.add_argument("--email", default="")
    client.add_argument("--address", default="")
    client.add_argument("--dietary-notes", default="")
    client.add_argument("--allergy-notes", default="")
    client.add_argument("--notes", default="")
    clients = sub.add_parser("list-clients")
    clients.add_argument("--search", default="")
    clients.add_argument("--active-only", action="store_true")
    update_client = sub.add_parser("update-client")
    update_client.add_argument("client_id", type=int)
    update_client.add_argument("--name")
    update_client.add_argument("--phone")
    update_client.add_argument("--email")
    update_client.add_argument("--dietary-notes")
    update_client.add_argument("--allergy-notes")
    update_client.add_argument("--active", type=int, choices=(0, 1))

    venue = sub.add_parser("add-venue")
    venue.add_argument("--name", required=True)
    venue.add_argument("--address", default="")
    venue.add_argument("--capacity", type=int, default=0,
                       help="0 = unlimited/unknown")
    venue.add_argument("--contact-name", default="")
    venue.add_argument("--phone", default="")
    venue.add_argument("--notes", default="")
    sub.add_parser("list-venues")

    item = sub.add_parser("add-menu-item")
    item.add_argument("--name", required=True)
    item.add_argument("--category", default="main", choices=MENU_CATEGORIES)
    item.add_argument("--description", default="")
    item.add_argument("--price-per-guest-cents", type=int, default=0)
    item.add_argument("--min-guests", type=int, default=1)
    item.add_argument("--allergens", default="")
    item.add_argument("--dietary-tags", default="")
    items = sub.add_parser("list-menu-items")
    items.add_argument("--category", choices=MENU_CATEGORIES)

    package = sub.add_parser("add-package")
    package.add_argument("--name", required=True)
    package.add_argument("--description", default="")
    package.add_argument("--price-per-guest-cents", type=int,
                         help="Omit to price as the sum of item prices")
    package.add_argument("--min-guests", type=int, default=1)
    package.add_argument("--item-ids", default="",
                         help="Comma-separated menu item ids")
    sub.add_parser("list-packages")
    show_package = sub.add_parser("show-package")
    show_package.add_argument("package_id", type=int)
    add_pkg_item = sub.add_parser("add-package-item")
    add_pkg_item.add_argument("package_id", type=int)
    add_pkg_item.add_argument("menu_item_id", type=int)
    add_pkg_item.add_argument("--qty-per-guest", default="1",
                              help="Portions per guest, e.g. 0.5")
    remove_pkg_item = sub.add_parser("remove-package-item")
    remove_pkg_item.add_argument("package_id", type=int)
    remove_pkg_item.add_argument("menu_item_id", type=int)

    ingredient = sub.add_parser("add-ingredient")
    ingredient.add_argument("--name", required=True)
    ingredient.add_argument("--unit", default="kg")
    ingredient.add_argument("--supplier", default="")
    ingredient.add_argument("--unit-cost-cents", type=int, default=0)
    sub.add_parser("list-ingredients")
    recipe = sub.add_parser("add-recipe-line")
    recipe.add_argument("menu_item_id", type=int)
    recipe.add_argument("ingredient_id", type=int)
    recipe.add_argument("--qty-per-guest", required=True,
                        help="Amount per guest in the ingredient unit, e.g. 0.25")
    show_recipe = sub.add_parser("list-recipe")
    show_recipe.add_argument("menu_item_id", type=int)

    event = sub.add_parser("add-event")
    event.add_argument("--client-id", type=int, required=True)
    event.add_argument("--venue-id", type=int)
    event.add_argument("--title", default="")
    event.add_argument("--event-type", default="other", choices=EVENT_TYPES)
    event.add_argument("--start", required=True, help='"YYYY-MM-DD HH:MM"')
    event.add_argument("--end", required=True)
    event.add_argument("--expected-guests", type=int, default=50)
    event.add_argument("--guaranteed-guests", type=int, default=0)
    event.add_argument("--notes", default="")
    events = sub.add_parser("list-events")
    events.add_argument("--status", choices=EVENT_STATUSES)
    events.add_argument("--client-id", type=int)
    events.add_argument("--venue-id", type=int)
    show_event = sub.add_parser("show-event")
    show_event.add_argument("event_id", type=int)
    update_event = sub.add_parser("update-event")
    update_event.add_argument("event_id", type=int)
    update_event.add_argument("--title")
    update_event.add_argument("--venue-id", type=int)
    update_event.add_argument("--start")
    update_event.add_argument("--end")
    update_event.add_argument("--expected-guests", type=int)
    update_event.add_argument("--guaranteed-guests", type=int)
    update_event.add_argument("--final-guests", type=int)
    final = sub.add_parser("set-final-guests")
    final.add_argument("event_id", type=int)
    final.add_argument("final_guests", type=int)
    for name in ("start-production", "complete-event"):
        cmd = sub.add_parser(name)
        cmd.add_argument("event_id", type=int)
    cancel = sub.add_parser("cancel-event")
    cancel.add_argument("event_id", type=int)
    cancel.add_argument("--on", help="Cancellation date YYYY-MM-DD")

    quote = sub.add_parser("create-quote")
    quote.add_argument("event_id", type=int)
    quote.add_argument("--package-id", type=int)
    quote.add_argument("--per-guest-cents", type=int)
    quote.add_argument("--extra", action="append", default=[],
                       help="kind:description:qty:unit_price_cents "
                            f"(kinds: {', '.join(EXTRA_KINDS)})")
    quote.add_argument("--extra-json", action="append", default=[],
                       help="One extra as a JSON object with kind, "
                            "description, qty, unit_price_cents")
    quote.add_argument("--discount-cents", type=int, default=0)
    quote.add_argument("--deposit-percent", type=int)
    quote.add_argument("--valid-until")
    quote.add_argument("--notes", default="")
    quotes = sub.add_parser("list-quotes")
    quotes.add_argument("--event-id", type=int)
    quotes.add_argument("--status", choices=QUOTE_STATUSES)
    show_quote = sub.add_parser("show-quote")
    show_quote.add_argument("quote_id", type=int)
    for name in ("send-quote", "reject-quote"):
        cmd = sub.add_parser(name)
        cmd.add_argument("quote_id", type=int)
    accept = sub.add_parser("accept-quote")
    accept.add_argument("quote_id", type=int)
    accept.add_argument("--deposit-cents", type=int,
                        help="Deposit recorded now toward the gate")
    accept.add_argument("--method", default="bank_transfer",
                        choices=PAYMENT_METHODS)
    sub.add_parser("expire-quotes")

    payment = sub.add_parser("record-payment")
    payment.add_argument("event_id", type=int)
    payment.add_argument("amount_cents", type=int)
    payment.add_argument("--kind", default="payment",
                         choices=("deposit", "payment", "refund"))
    payment.add_argument("--method", default="bank_transfer",
                         choices=PAYMENT_METHODS)
    payment.add_argument("--paid-on")
    payment.add_argument("--notes", default="")
    payments = sub.add_parser("list-payments")
    payments.add_argument("--event-id", type=int)
    balance = sub.add_parser("event-balance")
    balance.add_argument("event_id", type=int)

    staff = sub.add_parser("add-staff")
    staff.add_argument("--name", required=True)
    staff.add_argument("--role", default="waiter", choices=STAFF_ROLES)
    staff.add_argument("--phone", default="")
    staff.add_argument("--email", default="")
    staff.add_argument("--hourly-rate-cents", type=int, default=0)
    sub.add_parser("list-staff")
    assign = sub.add_parser("assign-staff")
    assign.add_argument("event_id", type=int)
    assign.add_argument("staff_id", type=int)
    assign.add_argument("--start")
    assign.add_argument("--end")
    assign.add_argument("--role", choices=STAFF_ROLES)
    assign.add_argument("--hourly-rate-cents", type=int)
    assignments = sub.add_parser("list-assignments")
    assignments.add_argument("--event-id", type=int)
    assignments.add_argument("--staff-id", type=int)
    assignment_status = sub.add_parser("assignment-status")
    assignment_status.add_argument("assignment_id", type=int)
    assignment_status.add_argument("status",
                                   choices=("assigned", "confirmed",
                                            "completed", "cancelled"))

    equipment = sub.add_parser("add-equipment")
    equipment.add_argument("--name", required=True)
    equipment.add_argument("--category", default="general")
    equipment.add_argument("--quantity", type=int, default=0)
    equipment.add_argument("--rental-price-cents", type=int, default=0)
    equipment.add_argument("--replacement-cost-cents", type=int, default=0)
    sub.add_parser("list-equipment")
    availability = sub.add_parser("equipment-availability")
    availability.add_argument("equipment_id", type=int)
    availability.add_argument("--start", required=True)
    availability.add_argument("--end", required=True)
    reserve = sub.add_parser("reserve-equipment")
    reserve.add_argument("event_id", type=int)
    reserve.add_argument("equipment_id", type=int)
    reserve.add_argument("qty", type=int)
    reserve.add_argument("--start")
    reserve.add_argument("--end")
    reservations = sub.add_parser("list-reservations")
    reservations.add_argument("--event-id", type=int)
    reservations.add_argument("--equipment-id", type=int)
    reservation_status = sub.add_parser("reservation-status")
    reservation_status.add_argument("reservation_id", type=int)
    reservation_status.add_argument("status", choices=RESERVATION_STATUSES)
    reservation_status.add_argument("--damage-charge-cents", type=int)

    prep = sub.add_parser("generate-prep-plan")
    prep.add_argument("event_id", type=int)
    prep_list = sub.add_parser("list-prep-tasks")
    prep_list.add_argument("event_id", type=int)
    prep_add = sub.add_parser("add-prep-task")
    prep_add.add_argument("event_id", type=int)
    prep_add.add_argument("--title", required=True)
    prep_add.add_argument("--due")
    prep_add.add_argument("--offset-minutes", type=int,
                          help="Minutes relative to event start (negative = before)")
    prep_add.add_argument("--category", default="prep")
    prep_done = sub.add_parser("complete-prep-task")
    prep_done.add_argument("task_id", type=int)
    prep_done.add_argument("--status", default="done",
                           choices=("done", "skipped", "pending"))

    shopping = sub.add_parser("shopping-list")
    shopping.add_argument("--from", dest="date_from",
                          default=date.today().isoformat())
    shopping.add_argument("--to", dest="date_to",
                          default=(date.today() + timedelta(days=30)).isoformat())
    shopping.add_argument("--include-quoted", action="store_true")

    report = sub.add_parser("report")
    report.add_argument("name", choices=(
        "revenue-by-month", "revenue-by-type", "upcoming",
        "unpaid-balances", "arrears", "staff-hours",
        "equipment-utilization", "quote-conversion", "vat-summary"))
    report.add_argument("--days", type=int, default=30)
    report.add_argument("--from", dest="date_from")
    report.add_argument("--to", dest="date_to")
    report.add_argument("--include-confirmed", action="store_true")
    statement = sub.add_parser("client-statement")
    statement.add_argument("client_id", type=int)

    export = sub.add_parser("export-csv")
    export.add_argument("table", choices=TABLES)
    export.add_argument("--out", help="Write to this file instead of stdout")
    import_cmd = sub.add_parser("import-csv")
    import_cmd.add_argument("table", choices=TABLES)
    import_cmd.add_argument("path")
    snapshot_out = sub.add_parser("export-snapshot")
    snapshot_out.add_argument("--out", help="Write to this file instead of stdout")
    snapshot_in = sub.add_parser("import-snapshot")
    snapshot_in.add_argument("path")
    return parser


def _write_output(text: str, out_path) -> None:
    if out_path:
        try:
            with open(out_path, "w", encoding="utf-8",
                      newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise CateringError(
                f"Cannot write {out_path}: "
                f"{exc.strerror or exc}.") from None
        print(f"Wrote {len(text)} characters to {out_path}")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")


def run(service: CateringService, args) -> int:
    command = args.command
    if command == "demo":
        print_value(service.seed_demo())
    elif command == "dashboard":
        print_value(reports.dashboard(service))
    elif command == "serve":
        return serve(service, host=args.host, port=args.port,
                     token=args.token)
    elif command == "set-setting":
        print_value(service.set_setting(args.key, args.value))
    elif command == "get-setting":
        print(service.get_setting(args.key, args.default))
    elif command == "add-client":
        print_value(service.add_client(
            args.name, phone=args.phone, email=args.email,
            address=args.address, dietary_notes=args.dietary_notes,
            allergy_notes=args.allergy_notes, notes=args.notes))
    elif command == "list-clients":
        print_rows(service.list_clients(search=args.search,
                                        active_only=args.active_only))
    elif command == "update-client":
        fields = {key: getattr(args, key) for key in
                  ("name", "phone", "email", "dietary_notes",
                   "allergy_notes", "active")
                  if getattr(args, key) is not None}
        print_value(service.update_client(args.client_id, **fields))
    elif command == "add-venue":
        print_value(service.add_venue(
            args.name, address=args.address, capacity=args.capacity,
            contact_name=args.contact_name, phone=args.phone,
            notes=args.notes))
    elif command == "list-venues":
        print_rows(service.list_venues())
    elif command == "add-menu-item":
        print_value(service.add_menu_item(
            args.name, category=args.category,
            description=args.description,
            price_per_guest_cents=args.price_per_guest_cents,
            min_guests=args.min_guests, allergens=args.allergens,
            dietary_tags=args.dietary_tags))
    elif command == "list-menu-items":
        print_rows(service.list_menu_items(category=args.category))
    elif command == "add-package":
        item_ids = _parse_item_ids(args.item_ids) if args.item_ids else []
        print_value(service.add_menu_package(
            args.name, description=args.description,
            price_per_guest_cents=args.price_per_guest_cents,
            min_guests=args.min_guests, item_ids=item_ids))
    elif command == "list-packages":
        print_value(service.list_packages())
    elif command == "show-package":
        print_value(service.get_package(args.package_id))
    elif command == "add-package-item":
        print_value(service.add_package_item(
            args.package_id, args.menu_item_id,
            qty_per_guest=args.qty_per_guest))
    elif command == "remove-package-item":
        print_value(service.remove_package_item(args.package_id,
                                                args.menu_item_id))
    elif command == "add-ingredient":
        print_value(service.add_ingredient(
            args.name, unit=args.unit, supplier=args.supplier,
            unit_cost_cents=args.unit_cost_cents))
    elif command == "list-ingredients":
        print_rows(service.list_ingredients())
    elif command == "add-recipe-line":
        print_value(service.add_recipe_line(
            args.menu_item_id, args.ingredient_id,
            qty_per_guest=args.qty_per_guest))
    elif command == "list-recipe":
        print_rows(service.list_recipe(args.menu_item_id))
    elif command == "add-event":
        print_value(service.create_event(
            args.client_id, args.start, args.end, venue_id=args.venue_id,
            title=args.title, event_type=args.event_type,
            expected_guests=args.expected_guests,
            guaranteed_guests=args.guaranteed_guests, notes=args.notes))
    elif command == "list-events":
        print_rows(service.list_events(status=args.status,
                                       client_id=args.client_id,
                                       venue_id=args.venue_id))
    elif command == "show-event":
        print_value(service.get_event(args.event_id))
    elif command == "update-event":
        fields = {}
        for key, attr in (("title", "title"), ("venue_id", "venue_id"),
                          ("start_at", "start"), ("end_at", "end"),
                          ("expected_guests", "expected_guests"),
                          ("guaranteed_guests", "guaranteed_guests"),
                          ("final_guests", "final_guests")):
            value = getattr(args, attr)
            if value is not None:
                fields[key] = value
        print_value(service.update_event(args.event_id, **fields))
    elif command == "set-final-guests":
        print_value(service.set_final_guests(args.event_id,
                                             args.final_guests))
    elif command == "start-production":
        print_value(service.start_production(args.event_id))
    elif command == "complete-event":
        print_value(service.complete_event(args.event_id))
    elif command == "cancel-event":
        print_value(service.cancel_event(args.event_id, on_date=args.on))
    elif command == "create-quote":
        print_value(service.create_quote(
            args.event_id, package_id=args.package_id,
            per_guest_cents=args.per_guest_cents,
            extras=([_parse_extra(text) for text in args.extra]
                    + [_parse_extra_json(text)
                       for text in args.extra_json]),
            discount_cents=args.discount_cents,
            deposit_percent=args.deposit_percent,
            valid_until=args.valid_until, notes=args.notes))
    elif command == "list-quotes":
        print_value(service.list_quotes(event_id=args.event_id,
                                        status=args.status))
    elif command == "show-quote":
        print_value(service.get_quote(args.quote_id))
    elif command == "send-quote":
        print_value(service.send_quote(args.quote_id))
    elif command == "reject-quote":
        print_value(service.reject_quote(args.quote_id))
    elif command == "accept-quote":
        print_value(service.accept_quote(
            args.quote_id, deposit_cents=args.deposit_cents,
            method=args.method))
    elif command == "expire-quotes":
        print_value(service.expire_quotes())
    elif command == "record-payment":
        print_value(service.record_payment(
            args.event_id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on, notes=args.notes))
    elif command == "list-payments":
        print_rows(service.list_payments(event_id=args.event_id))
    elif command == "event-balance":
        print_value(service.event_balance(args.event_id))
    elif command == "add-staff":
        print_value(service.add_staff(
            args.name, role=args.role, phone=args.phone, email=args.email,
            hourly_rate_cents=args.hourly_rate_cents))
    elif command == "list-staff":
        print_rows(service.list_staff())
    elif command == "assign-staff":
        print_value(service.assign_staff(
            args.event_id, args.staff_id, start_at=args.start,
            end_at=args.end, role=args.role,
            hourly_rate_cents=args.hourly_rate_cents))
    elif command == "list-assignments":
        print_rows(service.list_assignments(event_id=args.event_id,
                                            staff_id=args.staff_id))
    elif command == "assignment-status":
        print_value(service.update_assignment_status(args.assignment_id,
                                                     args.status))
    elif command == "add-equipment":
        print_value(service.add_equipment(
            args.name, category=args.category,
            quantity_total=args.quantity,
            rental_price_cents=args.rental_price_cents,
            replacement_cost_cents=args.replacement_cost_cents))
    elif command == "list-equipment":
        print_rows(service.list_equipment())
    elif command == "equipment-availability":
        print_value(service.equipment_availability(
            args.equipment_id, args.start, args.end))
    elif command == "reserve-equipment":
        print_value(service.reserve_equipment(
            args.event_id, args.equipment_id, args.qty,
            start_at=args.start, end_at=args.end))
    elif command == "list-reservations":
        print_rows(service.list_reservations(event_id=args.event_id,
                                             equipment_id=args.equipment_id))
    elif command == "reservation-status":
        print_value(service.update_reservation(
            args.reservation_id, args.status,
            damage_charge_cents=args.damage_charge_cents))
    elif command == "generate-prep-plan":
        print_rows(service.generate_prep_plan(args.event_id))
    elif command == "list-prep-tasks":
        print_rows(service.list_prep_tasks(args.event_id))
    elif command == "add-prep-task":
        print_value(service.add_prep_task(
            args.event_id, args.title, due_at=args.due,
            offset_minutes=args.offset_minutes, category=args.category))
    elif command == "complete-prep-task":
        print_value(service.complete_prep_task(args.task_id,
                                               status=args.status))
    elif command == "shopping-list":
        print_value(service.shopping_list(
            args.date_from, args.date_to,
            include_quoted=args.include_quoted))
    elif command == "report":
        name = args.name
        if name == "revenue-by-month":
            print_rows(reports.revenue_by_month(
                service, include_confirmed=args.include_confirmed))
        elif name == "revenue-by-type":
            print_rows(reports.revenue_by_event_type(
                service, include_confirmed=args.include_confirmed))
        elif name == "upcoming":
            print_rows(reports.upcoming_events(service, days=args.days))
        elif name == "unpaid-balances":
            print_rows(reports.unpaid_balances(service))
        elif name == "arrears":
            print_value(reports.arrears_aging(service))
        elif name == "staff-hours":
            print_rows(reports.staff_hours(service, args.date_from,
                                           args.date_to))
        elif name == "equipment-utilization":
            print_rows(reports.equipment_utilization(
                service, args.date_from, args.date_to))
        elif name == "quote-conversion":
            print_value(reports.quote_conversion(service))
        elif name == "vat-summary":
            print_value(reports.vat_summary(service, args.date_from,
                                            args.date_to))
    elif command == "client-statement":
        print_value(reports.client_statement(service, args.client_id))
    elif command == "export-csv":
        _write_output(export_csv(service.store, args.table), args.out)
    elif command == "import-csv":
        print_value(import_csv(
            service.store, args.table,
            _read_file(args.path, encoding="utf-8-sig")))
    elif command == "export-snapshot":
        _write_output(export_snapshot(service.store), args.out)
    elif command == "import-snapshot":
        print_value(import_snapshot(
            service.store, _read_file(args.path)))
    else:  # pragma: no cover - argparse restricts commands
        raise CateringError(f"Unknown command {command!r}.")
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        return run(CateringService(store), args)
    except CateringError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
    finally:
        store.close()
