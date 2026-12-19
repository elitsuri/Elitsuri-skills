"""Command-line interface for SalonDesk Pro.

Usage: salondesk --db salondesk.db <subcommand> [options]
All output is human-readable English. Money is shown as decimal units
(e.g. 123.45) converted from integer cents.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .errors import SalonError
from .store import Store
from .services import SalonService
from . import reports
from . import io_csv


def fmt_cents(cents) -> str:
    """Format integer cents as a decimal string, e.g. 12345 -> '123.45'."""
    try:
        value = int(cents)
    except (TypeError, ValueError):
        return str(cents)
    sign = "-" if value < 0 else ""
    value = abs(value)
    return f"{sign}{value // 100}.{value % 100:02d}"


_MONEY_KEYS = {
    "price_cents", "cost_cents", "subtotal_cents", "discount_cents",
    "vat_cents", "total_cents", "amount_cents", "paid_cents",
    "balance_cents", "outstanding_cents", "fee_cents", "revenue_cents",
    "commission_cents", "expenses_cents", "profit_cents", "gross_cents",
    "net_cents", "due_cents", "remaining_cents", "value_cents",
}


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if key in _MONEY_KEYS or (isinstance(key, str) and key.endswith("_cents")):
        # Label says cents, so show integer cents first (the exact
        # stored value), with the decimal amount alongside.
        try:
            return f"{int(value)} cents ({fmt_cents(value)})"
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _row_items(row):
    if isinstance(row, dict):
        return list(row.items())
    if hasattr(row, "_asdict"):
        return list(row._asdict().items())
    if hasattr(row, "__dict__"):
        return [(k, v) for k, v in vars(row).items() if not k.startswith("_")]
    return [("value", row)]


def print_rows(rows, empty="No records found.") -> None:
    if rows is None:
        print(empty)
        return
    if isinstance(rows, dict):
        print_value(rows)
        return
    rows = list(rows)
    if not rows:
        print(empty)
        return
    for row in rows:
        parts = [f"{k}={_fmt_value(k, v)}" for k, v in _row_items(row)]
        print("  ".join(parts))


def print_value(value, indent=0) -> None:
    prefix = "  " * indent
    if isinstance(value, dict):
        if not value:
            print(f"{prefix}(empty)")
            return
        for key, val in value.items():
            if isinstance(val, (dict, list)):
                print(f"{prefix}{key}:")
                print_value(val, indent + 1)
            else:
                print(f"{prefix}{key}: {_fmt_value(key, val)}")
    elif isinstance(value, (list, tuple)):
        if not value:
            print(f"{prefix}(none)")
            return
        for item in value:
            if isinstance(item, (dict, list)):
                print_value(item, indent)
            else:
                print(f"{prefix}- {item}")
    else:
        print(f"{prefix}{value}")


def _extract_id(result, *keys):
    if isinstance(result, int):
        return result
    if isinstance(result, dict):
        for key in keys + ("id",):
            if result.get(key) is not None:
                return result[key]
    if result is not None and hasattr(result, "id"):
        return result.id
    return result


def _created(label, result, *keys) -> None:
    ident = _extract_id(result, *keys)
    if isinstance(ident, (dict, list)):
        print(f"{label} created:")
        print_value(ident)
    elif ident is None:
        print(f"{label} created.")
    else:
        print(f"{label} {ident} created.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="salondesk", description="SalonDesk Pro - salon management")
    parser.add_argument("--db", default="salondesk.db",
                        help="path to the SQLite database (default: salondesk.db)")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser("demo", help="seed demo data")
    p = sub.add_parser("dashboard", help="show dashboard summary")
    p.add_argument("--date", default=None)

    p = sub.add_parser("add-client", help="add a client")
    p.add_argument("--name", required=True)
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--birthday", default=None)
    sub.add_parser("clients", help="list clients")

    p = sub.add_parser("add-stylist", help="add a stylist")
    p.add_argument("--name", required=True)
    p.add_argument("--role", default="stylist")
    p.add_argument("--commission-bp", type=int, default=3000)
    sub.add_parser("stylists", help="list stylists")

    p = sub.add_parser("add-service", help="add a service")
    p.add_argument("--name", required=True)
    p.add_argument("--duration-min", type=int, required=True)
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--category", default="")
    sub.add_parser("services", help="list services")

    p = sub.add_parser("add-station", help="add a station/chair")
    p.add_argument("--name", required=True)
    sub.add_parser("stations", help="list stations")

    p = sub.add_parser("book", help="book an appointment")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--stylist", type=int, required=True)
    p.add_argument("--service", type=int, required=True)
    p.add_argument("--station", type=int, required=True)
    p.add_argument("--start", required=True, help="ISO datetime, e.g. 2026-01-05T10:00")
    p.add_argument("--notes", default="")

    p = sub.add_parser("appointments", help="list appointments")
    p.add_argument("--from", dest="date_from", default=None)
    p.add_argument("--to", dest="date_to", default=None)
    p.add_argument("--status", default=None)

    p = sub.add_parser("reschedule", help="reschedule an appointment")
    p.add_argument("id", type=int)
    p.add_argument("--start", required=True)

    p = sub.add_parser("cancel", help="cancel an appointment")
    p.add_argument("id", type=int)

    p = sub.add_parser("no-show", help="mark an appointment as no-show")
    p.add_argument("id", type=int)
    p.add_argument("--fee-cents", type=int, default=None)

    p = sub.add_parser("complete", help="complete an appointment")
    p.add_argument("id", type=int)
    p.add_argument("--package", type=int, default=None)

    p = sub.add_parser("buy-package", help="sell a session package")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--sessions", type=int, required=True)
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--expires", default=None)

    p = sub.add_parser("packages", help="list packages")
    p.add_argument("--client", type=int, default=None)

    p = sub.add_parser("add-product", help="add a retail product")
    p.add_argument("--sku", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--reorder-level", type=int, default=5)
    sub.add_parser("products", help="list products")

    p = sub.add_parser("adjust-stock", help="adjust product stock")
    p.add_argument("id", type=int)
    p.add_argument("--delta", type=int, required=True)
    p.add_argument("--reason", default="")

    p = sub.add_parser("sell", help="sell a product to a client")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--product", type=int, required=True)
    p.add_argument("--qty", type=int, default=1)

    p = sub.add_parser("charge", help="create a charge")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--subtotal-cents", type=int, required=True)
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--vat-bp", type=int, default=1800)
    p.add_argument("--due", default=None)

    p = sub.add_parser("charges", help="list charges")
    p.add_argument("--client", type=int, default=None)
    p.add_argument("--status", default=None)

    p = sub.add_parser("pay", help="record a payment on a charge")
    p.add_argument("charge_id", type=int)
    p.add_argument("--amount-cents", type=int, required=True)
    p.add_argument("--method", default="cash")

    p = sub.add_parser("void-charge", help="void a charge")
    p.add_argument("id", type=int)

    p = sub.add_parser("waitlist-add", help="add a client to the waitlist")
    p.add_argument("--client", type=int, required=True)
    p.add_argument("--service", type=int, required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--notes", default="")
    sub.add_parser("waitlist", help="list waiting waitlist entries")

    p = sub.add_parser("gift-card-issue", help="issue a gift card")
    p.add_argument("--code", required=True)
    p.add_argument("--amount-cents", type=int, required=True)
    p.add_argument("--client", type=int, default=None)

    p = sub.add_parser("gift-card-redeem", help="redeem a gift card against a charge")
    p.add_argument("--code", required=True)
    p.add_argument("--charge", type=int, required=True)
    p.add_argument("--amount-cents", type=int, default=None)

    p = sub.add_parser("add-expense", help="record an expense")
    p.add_argument("--description", required=True)
    p.add_argument("--amount-cents", type=int, required=True)
    p.add_argument("--category", default="")
    p.add_argument("--date", default=None)
    sub.add_parser("expenses", help="list expenses")

    p = sub.add_parser("schedule", help="show schedule for a date range")
    p.add_argument("--from", dest="date_from", required=True)
    p.add_argument("--to", dest="date_to", required=True)

    sub.add_parser("arrears", help="show overdue/unpaid charges")

    p = sub.add_parser("commissions", help="show stylist commissions")
    p.add_argument("--from", dest="date_from", default=None)
    p.add_argument("--to", dest="date_to", default=None)

    sub.add_parser("revenue", help="show revenue by month")

    p = sub.add_parser("statement", help="show a client statement")
    p.add_argument("client_id", type=int)

    sub.add_parser("low-stock", help="show products at/below reorder level")

    p = sub.add_parser("export", help="export a table as CSV")
    p.add_argument("table")
    p.add_argument("--out", default=None)

    p = sub.add_parser("import", help="import a table from a CSV file")
    p.add_argument("table")
    p.add_argument("file")

    p = sub.add_parser("snapshot-export", help="export a full JSON snapshot")
    p.add_argument("--out", default=None)

    p = sub.add_parser("snapshot-import", help="import a full JSON snapshot")
    p.add_argument("file")

    p = sub.add_parser("serve", help="start the web interface")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    return parser


MAX_IMPORT_FILE_BYTES = 20 * 1024 * 1024


def _read_import_file(path) -> str:
    """Read an import file, refusing oversized files before reading."""
    size = Path(path).stat().st_size
    if size > MAX_IMPORT_FILE_BYTES:
        raise SalonError(
            f"Import file is {size} bytes; the limit is "
            f"{MAX_IMPORT_FILE_BYTES} bytes (20 MB).")
    return Path(path).read_text(encoding="utf-8")


def _write_output(text, out) -> None:
    if not isinstance(text, str):
        text = json.dumps(text, indent=2, default=str)
    if out:
        Path(out).write_text(text, encoding="utf-8")
        print(f"Wrote {len(text)} characters to {out}.")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    store = Store(args.db)
    try:
        svc = SalonService(store)
        cmd = args.command

        if cmd == "demo":
            result = svc.seed_demo()
            print("Demo data seeded.")
            if result:
                print_value(result)
        elif cmd == "dashboard":
            print("Dashboard")
            print_value(reports.dashboard(store, on_date=args.date))
        elif cmd == "add-client":
            _created("Client", svc.add_client(
                args.name, phone=args.phone, email=args.email,
                notes=args.notes, birthday=args.birthday))
        elif cmd == "clients":
            print_rows(svc.list_clients(), "No clients found.")
        elif cmd == "add-stylist":
            _created("Stylist", svc.add_stylist(
                args.name, role=args.role, commission_bp=args.commission_bp))
        elif cmd == "stylists":
            print_rows(svc.list_stylists(), "No stylists found.")
        elif cmd == "add-service":
            _created("Service", svc.add_service(
                args.name, args.duration_min, args.price_cents,
                category=args.category))
        elif cmd == "services":
            print_rows(svc.list_services(), "No services found.")
        elif cmd == "add-station":
            _created("Station", svc.add_station(args.name))
        elif cmd == "stations":
            print_rows(svc.list_stations(), "No stations found.")
        elif cmd == "book":
            result = svc.book_appointment(
                args.client, args.stylist, args.service, args.station,
                args.start, notes=args.notes)
            ident = _extract_id(result)
            print(f"Appointment {ident} booked." if not isinstance(ident, (dict, list))
                  else "Appointment booked:")
            if isinstance(ident, (dict, list)):
                print_value(ident)
        elif cmd == "appointments":
            print_rows(svc.list_appointments(
                date_from=args.date_from, date_to=args.date_to,
                status=args.status), "No appointments found.")
        elif cmd == "reschedule":
            svc.reschedule_appointment(args.id, args.start)
            print(f"Appointment {args.id} rescheduled to {args.start}.")
        elif cmd == "cancel":
            svc.cancel_appointment(args.id)
            print(f"Appointment {args.id} cancelled.")
        elif cmd == "no-show":
            result = svc.mark_no_show(args.id, fee_cents=args.fee_cents)
            print(f"Appointment {args.id} marked as no-show.")
            if result is None:
                print("No fee charge created.")
            elif isinstance(result, int):
                print(f"No-show fee charge {result} created.")
            else:
                print_value(result)
        elif cmd == "complete":
            result = svc.complete_appointment(args.id, package_id=args.package)
            print(f"Appointment {args.id} completed.")
            if result is not None:
                charge_id = _extract_id(result, "charge_id")
                if isinstance(charge_id, (dict, list)):
                    print_value(charge_id)
                elif charge_id is not None:
                    print(f"Charge {charge_id} created.")
        elif cmd == "buy-package":
            result = svc.buy_package(
                args.client, args.name, args.sessions, args.price_cents,
                expires_on=args.expires)
            package_id = _extract_id(result, "package_id")
            print(f"Package {package_id} created." if package_id is not None
                  else "Package created.")
            if isinstance(result, dict) and result.get("charge_id") is not None:
                print(f"Charge {result['charge_id']} created.")
        elif cmd == "packages":
            print_rows(svc.list_packages(client_id=args.client),
                       "No packages found.")
        elif cmd == "add-product":
            _created("Product", svc.add_product(
                args.sku, args.name, stock=args.stock,
                cost_cents=args.cost_cents, price_cents=args.price_cents,
                reorder_level=args.reorder_level))
        elif cmd == "products":
            print_rows(svc.list_products(), "No products found.")
        elif cmd == "adjust-stock":
            result = svc.adjust_stock(args.id, args.delta, reason=args.reason)
            print(f"Product {args.id} stock adjusted by {args.delta:+d}.")
            if result is not None and not isinstance(result, int):
                print_value(result)
            elif isinstance(result, int):
                print(f"New stock: {result}")
        elif cmd == "sell":
            result = svc.sell_product(args.client, args.product, qty=args.qty)
            charge_id = _extract_id(result, "charge_id")
            print(f"Product {args.product} sold to client {args.client} (qty {args.qty}).")
            if charge_id is not None and not isinstance(charge_id, (dict, list)):
                print(f"Charge {charge_id} created.")
            elif isinstance(charge_id, (dict, list)):
                print_value(charge_id)
        elif cmd == "charge":
            _created("Charge", svc.create_charge(
                args.client, args.description, args.subtotal_cents,
                discount_cents=args.discount_cents, vat_bp=args.vat_bp,
                due_on=args.due))
        elif cmd == "charges":
            print_rows(svc.list_charges(client_id=args.client, status=args.status),
                       "No charges found.")
        elif cmd == "pay":
            result = svc.record_payment(
                args.charge_id, args.amount_cents, method=args.method)
            print(f"Payment of {fmt_cents(args.amount_cents)} recorded "
                  f"on charge {args.charge_id}.")
            if result is not None and not isinstance(result, int):
                print_value(result)
        elif cmd == "void-charge":
            svc.void_charge(args.id)
            print(f"Charge {args.id} voided.")
        elif cmd == "waitlist-add":
            _created("Waitlist entry", svc.add_waitlist(
                args.client, args.service, args.date, notes=args.notes))
        elif cmd == "waitlist":
            print_rows(svc.list_waitlist(), "Waitlist is empty.")
        elif cmd == "gift-card-issue":
            result = svc.issue_gift_card(
                args.code, args.amount_cents, client_id=args.client)
            print(f"Gift card {args.code} issued for {fmt_cents(args.amount_cents)}.")
            if result is not None and not isinstance(result, int):
                print_value(result)
        elif cmd == "gift-card-redeem":
            result = svc.redeem_gift_card(
                args.code, args.charge, amount_cents=args.amount_cents)
            print(f"Gift card {args.code} redeemed against charge {args.charge}.")
            if isinstance(result, int):
                print(f"Amount redeemed: {result} cents "
                      f"({fmt_cents(result)}).")
            elif result is not None:
                print_value(result)
        elif cmd == "add-expense":
            _created("Expense", svc.add_expense(
                args.description, args.amount_cents,
                category=args.category, spent_on=args.date))
        elif cmd == "expenses":
            print_rows(svc.list_expenses(), "No expenses found.")
        elif cmd == "schedule":
            print_value(reports.schedule(store, args.date_from, args.date_to))
        elif cmd == "arrears":
            print_value(reports.arrears(store))
        elif cmd == "commissions":
            print_value(reports.stylist_commissions(
                store, date_from=args.date_from, date_to=args.date_to))
        elif cmd == "revenue":
            print_value(reports.revenue_by_month(store))
        elif cmd == "statement":
            print_value(reports.client_statement(store, args.client_id))
        elif cmd == "low-stock":
            print_value(reports.low_stock(store))
        elif cmd == "export":
            _write_output(io_csv.export_csv(store, args.table), args.out)
        elif cmd == "import":
            text = _read_import_file(args.file)
            result = io_csv.import_csv(store, args.table, text)
            print(f"Imported table {args.table} from {args.file}.")
            if isinstance(result, int):
                print(f"Rows imported: {result}")
            elif result is not None:
                print_value(result)
        elif cmd == "snapshot-export":
            _write_output(io_csv.export_snapshot(store), args.out)
        elif cmd == "snapshot-import":
            text = _read_import_file(args.file)
            result = io_csv.import_snapshot(store, text)
            print(f"Snapshot imported from {args.file}.")
            if result is not None:
                print_value(result)
        elif cmd == "serve":
            from .web import make_server
            server = make_server(store, host=args.host, port=args.port)
            print(f"SalonDesk Pro web interface: http://{args.host}:{server.server_address[1]}/")
            print(f"Access token: {server.access_token}")
            print("Open the login page and paste the token into the sign-in "
                  "form, or send it as a Bearer token.")
            print("Press Ctrl+C to stop.")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nStopped.")
            finally:
                server.server_close()
        else:  # pragma: no cover - argparse restricts choices
            parser.print_help()
            return 2
        return 0
    except SalonError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (FileNotFoundError, OSError, UnicodeDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            store.close()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
