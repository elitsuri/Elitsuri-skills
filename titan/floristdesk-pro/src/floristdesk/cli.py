"""Command-line interface for FloristDesk Pro.

Money arguments are integer cents, gross (VAT included) unless
stated: ``--price-cents 24900`` means a 249.00 NIS price. Flower
quantities are whole stems. Dates are ``YYYY-MM-DD``; datetimes
accept ``"YYYY-MM-DD HH:MM"``. Add ``--json`` before the subcommand
for machine-readable output, and ``--db PATH`` to choose the database
file (default ``floristdesk.db`` in the current folder).

Priced lines use ``--line arrangement_id:qty[:unit_price_cents
[:discount_percent]]`` (repeatable) or ``--line-json '{...}'`` for
custom lines, e.g. ``--line-json '{"description":"Delivery setup",
"qty":1,"unit_price_cents":15000}'``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, timedelta

from . import reports
from .domain import (
    ADDON_KINDS, ARRANGEMENT_CATEGORIES, CUSTOMER_KINDS, FULFILLMENT_KINDS,
    OCCASION_KINDS, ORDER_KINDS, ORDER_STATUSES, PAYMENT_KINDS,
    PAYMENT_METHODS, PO_STATUSES, QUOTE_STATUSES, SHIFT_STATUSES,
    STAFF_ROLES, SUBSCRIPTION_FREQUENCIES, SUBSCRIPTION_STATUSES,
    WASTE_REASONS,
)
from .errors import FloristError
from .io_csv import CSV_ENTITIES, export_csv, export_snapshot_json, \
    import_csv, import_snapshot
from .services import FloristService
from .store import Store
from .web import DEFAULT_PORT, fmt_cents, serve

__all__ = ["build_parser", "fmt_cents", "main", "seed_demo"]


def _int_arg(text: str) -> int:
    """argparse int that fails cleanly on absurd digit counts."""
    stripped = text.strip()
    digits = stripped[1:] if stripped[:1] in "+-" else stripped
    if not digits.isdigit() or len(digits) > 19:
        raise argparse.ArgumentTypeError(
            f"expected an integer, got {text!r}")
    return int(stripped)


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_cents") and isinstance(value, int):
        return f"{fmt_cents(value)} ({value})"
    if key.endswith("_percent_x100") and isinstance(value, int):
        sign = "-" if value < 0 else ""
        return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}%"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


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


def _parse_line(text: str) -> dict:
    parts = [part.strip() for part in text.split(":")]
    if not 2 <= len(parts) <= 4:
        raise FloristError(
            "Line must be arrangement_id:qty[:unit_price_cents"
            f"[:discount_percent]], got {text!r}.")
    try:
        line = {"arrangement_id": int(parts[0]), "qty": int(parts[1])}
        if len(parts) >= 3 and parts[2]:
            line["unit_price_cents"] = int(parts[2])
        if len(parts) >= 4 and parts[3]:
            line["discount_percent"] = int(parts[3])
    except ValueError:
        raise FloristError(
            f"Line values must be integers: {text!r}.") from None
    return line


def _lines(args) -> list[dict]:
    lines = [_parse_line(text) for text in (args.line or [])]
    for text in (args.line_json or []):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            raise FloristError(
                f"--line-json must be a JSON object, got {text!r}.") from None
        if not isinstance(value, dict):
            raise FloristError(
                f"--line-json must be a JSON object, got {text!r}.")
        lines.append(value)
    return lines


def _read_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        raise FloristError(
            f"Cannot read {path}: {exc.strerror or exc}.") from None
    except UnicodeDecodeError:
        raise FloristError(f"Cannot read {path}: not valid UTF-8.") from None


def _write_output(text: str, out_path) -> str:
    if out_path:
        try:
            with open(out_path, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise FloristError(
                f"Cannot write {out_path}: {exc.strerror or exc}.") from None
        return f"Wrote {out_path}"
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return ""


def _add_line_args(parser):
    parser.add_argument("--line", action="append", default=[],
                        metavar="ID:QTY[:PRICE[:DISCOUNT]]")
    parser.add_argument("--line-json", action="append", default=[],
                        metavar="JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="floristdesk",
        description="FloristDesk Pro - local flower shop management. "
                    "Money is integer cents, gross (VAT included).")
    parser.add_argument("--db", default="floristdesk.db",
                        help="SQLite database file (default floristdesk.db)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable JSON output")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        return sub.add_parser(name, help=help_text)

    p = cmd("serve", "start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=_int_arg, default=DEFAULT_PORT)
    p.add_argument("--token", default=None,
                   help="access token (default: generated and printed)")

    cmd("seed-demo", "load fictional demo data into an empty database")
    p = cmd("dashboard", "today at a glance")
    p.add_argument("--on", default=None)

    # Suppliers / varieties / stock
    p = cmd("supplier-add", "add a supplier")
    p.add_argument("name")
    p.add_argument("--contact-name", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--lead-time-days", type=_int_arg, default=1)
    p.add_argument("--notes", default="")
    cmd("supplier-list", "list suppliers")
    p = cmd("supplier-deactivate", "deactivate a supplier")
    p.add_argument("supplier_id", type=_int_arg)

    p = cmd("variety-add", "add a flower variety")
    p.add_argument("name")
    p.add_argument("--color", default="")
    p.add_argument("--stem-cost-cents", type=_int_arg, default=0)
    p.add_argument("--shelf-life-days", type=_int_arg, default=7)
    p.add_argument("--low-stock-stems", type=_int_arg, default=0)
    p.add_argument("--supplier-id", type=_int_arg, default=None)
    p.add_argument("--notes", default="")
    p = cmd("variety-list", "list varieties with stock")
    p.add_argument("--active-only", action="store_true")
    p = cmd("variety-update", "update variety cost / levels")
    p.add_argument("variety_id", type=_int_arg)
    p.add_argument("--stem-cost-cents", type=_int_arg, default=None)
    p.add_argument("--low-stock-stems", type=_int_arg, default=None)
    p.add_argument("--shelf-life-days", type=_int_arg, default=None)
    p = cmd("variety-deactivate", "deactivate a variety")
    p.add_argument("variety_id", type=_int_arg)

    p = cmd("batch-receive", "receive stems into a dated batch")
    p.add_argument("variety_id", type=_int_arg)
    p.add_argument("stems", type=_int_arg)
    p.add_argument("--received-on", default=None)
    p.add_argument("--shelf-life-days", type=_int_arg, default=None)
    p.add_argument("--unit-cost-cents", type=_int_arg, default=None)
    p.add_argument("--supplier-id", type=_int_arg, default=None)
    p.add_argument("--notes", default="")
    p = cmd("batch-list", "list batches in FEFO order")
    p.add_argument("--variety-id", type=_int_arg, default=None)
    p.add_argument("--include-empty", action="store_true")
    p.add_argument("--expiring-within-days", type=_int_arg, default=None)
    p.add_argument("--on", default=None)
    p = cmd("stock-alerts", "low-stock, expiring and expired alerts")
    p.add_argument("--expiring-within-days", type=_int_arg, default=2)
    p.add_argument("--on", default=None)
    p = cmd("stock-consume", "manually consume stems FEFO")
    p.add_argument("variety_id", type=_int_arg)
    p.add_argument("stems", type=_int_arg)
    p.add_argument("--on", default=None)
    p.add_argument("--reason", default="manual consumption")
    p = cmd("batch-adjust", "correct one batch by a signed delta")
    p.add_argument("batch_id", type=_int_arg)
    p.add_argument("delta_stems", type=_int_arg)
    p.add_argument("--reason", default="count")
    p = cmd("waste-record", "record waste / shrinkage")
    p.add_argument("variety_id", type=_int_arg)
    p.add_argument("stems", type=_int_arg)
    p.add_argument("--reason", choices=WASTE_REASONS, default="unsold")
    p.add_argument("--batch-id", type=_int_arg, default=None)
    p.add_argument("--recorded-on", default=None)
    p.add_argument("--notes", default="")
    p = cmd("waste-list", "list waste records")
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)
    p = cmd("movements", "audited stock movements")
    p.add_argument("--variety-id", type=_int_arg, default=None)
    p.add_argument("--limit", type=_int_arg, default=200)

    # Purchase orders
    p = cmd("po-create", "create a purchase order")
    p.add_argument("supplier_id", type=_int_arg)
    p.add_argument("--line", action="append", default=[],
                   metavar="VARIETY_ID:STEMS[:UNIT_COST_CENTS]",
                   help="repeatable")
    p.add_argument("--ordered-on", default=None)
    p.add_argument("--expected-on", default=None)
    p.add_argument("--notes", default="")
    p = cmd("po-list", "list purchase orders")
    p.add_argument("--status", choices=PO_STATUSES, default=None)
    p = cmd("po-show", "show a purchase order")
    p.add_argument("po_id", type=_int_arg)
    p = cmd("po-ordered", "mark a PO as ordered")
    p.add_argument("po_id", type=_int_arg)
    p = cmd("po-cancel", "cancel a PO")
    p.add_argument("po_id", type=_int_arg)
    p = cmd("po-receive", "receive a PO into dated batches")
    p.add_argument("po_id", type=_int_arg)
    p.add_argument("--receipt", action="append", default=[],
                   metavar="VARIETY_ID:STEMS",
                   help="partial receipt; repeatable. Default: all.")
    p.add_argument("--received-on", default=None)

    # Addons / arrangements
    p = cmd("addon-add", "add an addon (vase, card, chocolates...)")
    p.add_argument("name")
    p.add_argument("--kind", choices=ADDON_KINDS, default="other")
    p.add_argument("--cost-cents", type=_int_arg, default=0)
    p.add_argument("--price-cents", type=_int_arg, default=0)
    cmd("addon-list", "list addons")
    p = cmd("addon-deactivate", "deactivate an addon")
    p.add_argument("addon_id", type=_int_arg)

    p = cmd("arrangement-add", "add an arrangement")
    p.add_argument("name")
    p.add_argument("--category", choices=ARRANGEMENT_CATEGORIES,
                   default="bouquet")
    p.add_argument("--description", default="")
    p.add_argument("--price-cents", type=_int_arg, default=0)
    p.add_argument("--prep-minutes", type=_int_arg, default=30)
    p = cmd("arrangement-list", "list arrangements with cost/margin")
    p.add_argument("--category", choices=ARRANGEMENT_CATEGORIES,
                   default=None)
    p.add_argument("--active-only", action="store_true")
    p = cmd("arrangement-show", "show arrangement recipe/cost/margin")
    p.add_argument("arrangement_id", type=_int_arg)
    p = cmd("arrangement-price", "set arrangement price")
    p.add_argument("arrangement_id", type=_int_arg)
    p.add_argument("price_cents", type=_int_arg)
    p = cmd("recipe-set", "set recipe stems (0 removes the line)")
    p.add_argument("arrangement_id", type=_int_arg)
    p.add_argument("variety_id", type=_int_arg)
    p.add_argument("stems", type=_int_arg)
    p = cmd("arrangement-addon-set", "set an arrangement addon qty")
    p.add_argument("arrangement_id", type=_int_arg)
    p.add_argument("addon_id", type=_int_arg)
    p.add_argument("qty", type=_int_arg)
    p = cmd("arrangement-deactivate",
            "deactivate an arrangement (blocks new orders)")
    p.add_argument("arrangement_id", type=_int_arg)
    p = cmd("arrangement-availability", "how many can current stock make")
    p.add_argument("arrangement_id", type=_int_arg)
    p.add_argument("--on", default=None)

    # Customers / occasions
    p = cmd("customer-add", "add a customer")
    p.add_argument("name")
    p.add_argument("--kind", choices=CUSTOMER_KINDS, default="retail")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--address", default="")
    p.add_argument("--discount-percent", type=_int_arg, default=0)
    p.add_argument("--credit-limit-cents", type=_int_arg, default=0)
    p.add_argument("--payment-terms-days", type=_int_arg, default=30)
    p.add_argument("--notes", default="")
    p = cmd("customer-list", "list customers")
    p.add_argument("--kind", choices=CUSTOMER_KINDS, default=None)
    p = cmd("customer-show", "show a customer")
    p.add_argument("customer_id", type=_int_arg)
    p = cmd("customer-update", "update customer fields")
    p.add_argument("customer_id", type=_int_arg)
    p.add_argument("--phone", default=None)
    p.add_argument("--email", default=None)
    p.add_argument("--address", default=None)
    p.add_argument("--discount-percent", type=_int_arg, default=None)
    p.add_argument("--credit-limit-cents", type=_int_arg, default=None)
    p.add_argument("--payment-terms-days", type=_int_arg, default=None)
    p = cmd("customer-deactivate",
            "deactivate a customer (blocks new orders/sales)")
    p.add_argument("customer_id", type=_int_arg)
    p = cmd("occasion-add", "add a birthday/anniversary reminder")
    p.add_argument("customer_id", type=_int_arg)
    p.add_argument("--kind", choices=OCCASION_KINDS, default="birthday")
    p.add_argument("--recipient-name", default="")
    p.add_argument("--month", type=_int_arg, required=True)
    p.add_argument("--day", type=_int_arg, required=True)
    p.add_argument("--year", type=_int_arg, default=None)
    p.add_argument("--remind-days-before", type=_int_arg, default=7)
    p.add_argument("--notes", default="")
    p = cmd("occasions", "upcoming occasions")
    p.add_argument("--within-days", type=_int_arg, default=14)
    p.add_argument("--on", default=None)

    # Zones / slots / staff / shifts
    p = cmd("zone-add", "add a delivery zone")
    p.add_argument("name")
    p.add_argument("--fee-cents", type=_int_arg, default=0)
    p.add_argument("--min-order-cents", type=_int_arg, default=0)
    cmd("zone-list", "list delivery zones")
    p = cmd("zone-deactivate", "deactivate a delivery zone")
    p.add_argument("zone_id", type=_int_arg)
    p = cmd("slot-add", "add a delivery time slot")
    p.add_argument("slot_date")
    p.add_argument("start_time")
    p.add_argument("end_time")
    p.add_argument("--capacity", type=_int_arg, default=10)
    p = cmd("slot-list", "list delivery slots with load")
    p.add_argument("--date", default=None)
    p = cmd("staff-add", "add a staff member")
    p.add_argument("name")
    p.add_argument("--role", choices=STAFF_ROLES, default="florist")
    p.add_argument("--phone", default="")
    p.add_argument("--hourly-rate-cents", type=_int_arg, default=0)
    p.add_argument("--max-orders-per-day", type=_int_arg, default=20)
    p.add_argument("--max-deliveries-per-slot", type=_int_arg, default=8)
    p = cmd("staff-list", "list staff")
    p.add_argument("--role", choices=STAFF_ROLES, default=None)
    p = cmd("staff-deactivate", "deactivate a staff member")
    p.add_argument("staff_id", type=_int_arg)
    p = cmd("shift-add", "add a shift (overlap-checked)")
    p.add_argument("staff_id", type=_int_arg)
    p.add_argument("start_at")
    p.add_argument("end_at")
    p.add_argument("--notes", default="")
    p = cmd("shift-list", "list shifts")
    p.add_argument("--staff-id", type=_int_arg, default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)
    p = cmd("shift-status", "set shift status")
    p.add_argument("shift_id", type=_int_arg)
    p.add_argument("status", choices=SHIFT_STATUSES)

    # Subscriptions
    p = cmd("subscription-add", "add a flower subscription")
    p.add_argument("customer_id", type=_int_arg)
    p.add_argument("arrangement_id", type=_int_arg)
    p.add_argument("--qty", type=_int_arg, default=1)
    p.add_argument("--frequency", choices=SUBSCRIPTION_FREQUENCIES,
                   default="weekly")
    p.add_argument("--start-on", default=None)
    p.add_argument("--end-on", default=None)
    p.add_argument("--fulfillment", choices=FULFILLMENT_KINDS,
                   default="delivery")
    p.add_argument("--delivery-zone-id", type=_int_arg, default=None)
    p.add_argument("--recipient-name", default="")
    p.add_argument("--recipient-address", default="")
    p.add_argument("--card-message", default="")
    p.add_argument("--notes", default="")
    p = cmd("subscription-list", "list subscriptions")
    p.add_argument("--status", choices=SUBSCRIPTION_STATUSES, default=None)
    p = cmd("subscription-status", "set subscription status")
    p.add_argument("subscription_id", type=_int_arg)
    p.add_argument("status", choices=SUBSCRIPTION_STATUSES)
    p = cmd("subscription-due", "subscriptions due soon")
    p.add_argument("--on", default=None)
    p.add_argument("--within-days", type=_int_arg, default=7)
    p = cmd("subscription-generate", "generate due subscription orders")
    p.add_argument("--until", default=None)
    p.add_argument("--time", default="10:00")

    # Orders
    p = cmd("order-create", "create an order (draft)")
    p.add_argument("customer_id", type=_int_arg)
    _add_line_args(p)
    p.add_argument("--scheduled-at", required=True)
    p.add_argument("--kind", choices=ORDER_KINDS, default="standard")
    p.add_argument("--fulfillment", choices=FULFILLMENT_KINDS,
                   default="pickup")
    p.add_argument("--delivery-zone-id", type=_int_arg, default=None)
    p.add_argument("--delivery-slot-id", type=_int_arg, default=None)
    p.add_argument("--recipient-name", default="")
    p.add_argument("--recipient-phone", default="")
    p.add_argument("--recipient-address", default="")
    p.add_argument("--card-message", default="")
    p.add_argument("--substitution-note", default="")
    p.add_argument("--florist-id", type=_int_arg, default=None)
    p.add_argument("--driver-id", type=_int_arg, default=None)
    p.add_argument("--deposit-percent", type=_int_arg, default=None)
    p.add_argument("--notes", default="")
    p = cmd("order-list", "list orders")
    p.add_argument("--status", choices=ORDER_STATUSES, default=None)
    p.add_argument("--customer-id", type=_int_arg, default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)
    p = cmd("order-show", "show an order")
    p.add_argument("order_id", type=_int_arg)
    p = cmd("order-transition", "move an order through its lifecycle")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("status", choices=ORDER_STATUSES)
    p.add_argument("--deposit-cents", type=_int_arg, default=None)
    p.add_argument("--deposit-method", choices=PAYMENT_METHODS,
                   default="cash")
    p.add_argument("--at", default=None)
    p.add_argument("--production-on", default=None)
    p = cmd("order-cancel", "cancel an order (fee tiers apply)")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("--at", default=None)
    p = cmd("order-assign-florist", "assign a florist (capacity-checked)")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("florist_id", type=_int_arg)
    p = cmd("order-assign-driver", "assign a driver (capacity-checked)")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("driver_id", type=_int_arg)
    p = cmd("order-substitution", "set the substitution note")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("note")
    p = cmd("order-stock-check", "stem needs vs usable stock")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("--on", default=None)
    p = cmd("order-pay", "record a payment on an order")
    p.add_argument("order_id", type=_int_arg)
    p.add_argument("amount_cents", type=_int_arg)
    p.add_argument("--kind", choices=PAYMENT_KINDS, default="payment")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    p.add_argument("--paid-on", default=None)

    # Quotes
    p = cmd("quote-create", "create a wedding/event quote")
    p.add_argument("customer_id", type=_int_arg)
    _add_line_args(p)
    p.add_argument("--event-at", required=True)
    p.add_argument("--title", default="")
    p.add_argument("--guaranteed-minimum-cents", type=_int_arg, default=0)
    p.add_argument("--deposit-percent", type=_int_arg, default=None)
    p.add_argument("--valid-until", default=None)
    p.add_argument("--notes", default="")
    p = cmd("quote-list", "list quotes")
    p.add_argument("--status", choices=QUOTE_STATUSES, default=None)
    p = cmd("quote-show", "show a quote")
    p.add_argument("quote_id", type=_int_arg)
    p = cmd("quote-transition", "move a quote (sent/accepted/...)")
    p.add_argument("quote_id", type=_int_arg)
    p.add_argument("status", choices=QUOTE_STATUSES)
    p = cmd("quote-pay", "record a deposit/payment on a quote")
    p.add_argument("quote_id", type=_int_arg)
    p.add_argument("amount_cents", type=_int_arg)
    p.add_argument("--kind", choices=PAYMENT_KINDS, default="deposit")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    p.add_argument("--paid-on", default=None)
    p = cmd("quote-convert", "convert a quote into an order")
    p.add_argument("quote_id", type=_int_arg)
    p.add_argument("--kind", choices=("standard", "event", "wedding"),
                   default="wedding")
    p.add_argument("--fulfillment", choices=FULFILLMENT_KINDS,
                   default="delivery")
    p.add_argument("--delivery-zone-id", type=_int_arg, default=None)
    p.add_argument("--delivery-slot-id", type=_int_arg, default=None)
    p.add_argument("--recipient-name", default="")
    p.add_argument("--recipient-phone", default="")
    p.add_argument("--recipient-address", default="")
    p.add_argument("--card-message", default="")
    p.add_argument("--substitution-note", default="")
    p.add_argument("--scheduled-at", default=None)
    p.add_argument("--notes", default="")

    # Sales / invoices / payments
    p = cmd("sale-create", "record a POS-lite sale")
    _add_line_args(p)
    p.add_argument("--customer-id", type=_int_arg, default=None)
    p.add_argument("--sold-on", default=None)
    p.add_argument("--no-consume-stock", action="store_true")
    p.add_argument("--payment-cents", type=_int_arg, default=None)
    p.add_argument("--payment-method", choices=PAYMENT_METHODS,
                   default="cash")
    p.add_argument("--notes", default="")
    p = cmd("sale-list", "list sales")
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)
    p.add_argument("--customer-id", type=_int_arg, default=None)
    p = cmd("sale-show", "show a sale")
    p.add_argument("sale_id", type=_int_arg)
    p = cmd("sale-void", "void a sale (refund payments first)")
    p.add_argument("sale_id", type=_int_arg)
    p = cmd("sale-pay", "record a payment/refund on a sale")
    p.add_argument("sale_id", type=_int_arg)
    p.add_argument("amount_cents", type=_int_arg)
    p.add_argument("--kind", choices=PAYMENT_KINDS, default="payment")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    p.add_argument("--paid-on", default=None)

    p = cmd("invoice-create", "create an invoice (optionally from order)")
    p.add_argument("customer_id", type=_int_arg)
    _add_line_args(p)
    p.add_argument("--order-id", type=_int_arg, default=None)
    p.add_argument("--issued-on", default=None)
    p.add_argument("--due-on", default=None)
    p.add_argument("--notes", default="")
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--status", choices=("open", "paid", "void"),
                   default=None)
    p.add_argument("--customer-id", type=_int_arg, default=None)
    p = cmd("invoice-show", "show an invoice")
    p.add_argument("invoice_id", type=_int_arg)
    p = cmd("invoice-void", "void an invoice")
    p.add_argument("invoice_id", type=_int_arg)
    p = cmd("invoice-pay", "record a payment/refund on an invoice")
    p.add_argument("invoice_id", type=_int_arg)
    p.add_argument("amount_cents", type=_int_arg)
    p.add_argument("--kind", choices=PAYMENT_KINDS, default="payment",
                   help="use --kind refund to refund a payment")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    p.add_argument("--paid-on", default=None)
    p = cmd("arrears", "open invoice balances with aging")
    p.add_argument("--on", default=None)
    p = cmd("payments", "list payments")
    p.add_argument("--entity-type",
                   choices=("order", "invoice", "quote", "sale"),
                   default=None)
    p.add_argument("--entity-id", type=_int_arg, default=None)

    # Reports
    p = cmd("report", "owner reports")
    report_sub = p.add_subparsers(dest="report", required=True)
    for name in ("sales", "waste", "staff-hours"):
        rp = report_sub.add_parser(name)
        rp.add_argument("--since", default=None)
        rp.add_argument("--until", default=None)
    rp = report_sub.add_parser("daily")
    rp.add_argument("--on", default=None)
    rp = report_sub.add_parser("expiry-risk")
    rp.add_argument("--within-days", type=_int_arg, default=2)
    rp.add_argument("--on", default=None)
    rp = report_sub.add_parser("delivery-load")
    rp.add_argument("--on", default=None)
    rp = report_sub.add_parser("production")
    rp.add_argument("--on", default=None)
    rp = report_sub.add_parser("top-arrangements")
    rp.add_argument("--since", default=None)
    rp.add_argument("--until", default=None)
    rp.add_argument("--limit", type=_int_arg, default=10)
    rp = report_sub.add_parser("arrears-aging")
    rp.add_argument("--on", default=None)
    rp = report_sub.add_parser("subscriptions-due")
    rp.add_argument("--on", default=None)
    rp.add_argument("--within-days", type=_int_arg, default=7)

    # Import / export / backup
    p = cmd("export-csv", "export one table as CSV")
    p.add_argument("table", choices=CSV_ENTITIES)
    p.add_argument("--out", default=None)
    p = cmd("import-csv", "import one table from CSV (atomic)")
    p.add_argument("table", choices=CSV_ENTITIES)
    p.add_argument("path")
    p.add_argument("--replace", action="store_true")
    p = cmd("backup", "write a full JSON snapshot backup")
    p.add_argument("--out", default=None)
    p = cmd("restore", "restore a JSON snapshot (replaces all data)")
    p.add_argument("path")

    return parser


def seed_demo(service: FloristService) -> dict:
    """Load fictional demo data. Refuses a non-empty database."""
    if service.list_customers() or service.list_varieties():
        raise FloristError(
            "seed-demo only runs on an empty database; "
            "use a fresh --db file.")
    today = date.today()
    supplier = service.add_supplier(
        "Demo Flower Market", contact_name="Demo Contact",
        phone="050-0000001", lead_time_days=1)
    rose = service.add_variety("Rose", color="red", stem_cost_cents=350,
                               default_shelf_life_days=7,
                               low_stock_stems=40,
                               supplier_id=supplier["id"])
    tulip = service.add_variety("Tulip", color="yellow",
                                stem_cost_cents=280,
                                default_shelf_life_days=5,
                                low_stock_stems=30,
                                supplier_id=supplier["id"])
    lily = service.add_variety("Lily", color="white", stem_cost_cents=600,
                               default_shelf_life_days=9,
                               low_stock_stems=15,
                               supplier_id=supplier["id"])
    service.receive_batch(rose["id"], 200, received_on=today)
    service.receive_batch(tulip["id"], 120,
                          received_on=today - timedelta(days=1))
    service.receive_batch(lily["id"], 60, received_on=today)
    vase = service.add_addon("Glass vase", kind="vase", cost_cents=1200,
                             price_cents=3900)
    card = service.add_addon("Greeting card", kind="card", cost_cents=150,
                             price_cents=900)
    bouquet = service.add_arrangement(
        "Classic Rose Bouquet", category="bouquet", price_cents=24900,
        description="Twelve red roses with a greeting card.")
    service.set_recipe_line(bouquet["id"], rose["id"], 12)
    service.set_arrangement_addon(bouquet["id"], card["id"], 1)
    vase_arr = service.add_arrangement(
        "Spring Vase", category="vase_arrangement", price_cents=32900)
    service.set_recipe_line(vase_arr["id"], tulip["id"], 10)
    service.set_recipe_line(vase_arr["id"], lily["id"], 5)
    service.set_arrangement_addon(vase_arr["id"], vase["id"], 1)
    customer = service.add_customer("Demo Customer", phone="050-0000002")
    corporate = service.add_customer(
        "Demo Hotel", kind="corporate", phone="050-0000003",
        credit_limit_cents=500000, payment_terms_days=30)
    occasion_day = today + timedelta(days=5)
    service.add_occasion(customer["id"], kind="birthday",
                         recipient_name="Demo Recipient",
                         month=occasion_day.month, day=occasion_day.day)
    zone = service.add_delivery_zone("City center", fee_cents=3500,
                                     min_order_cents=9900)
    slot_day = today + timedelta(days=1)
    slot = service.add_delivery_slot(slot_day, "09:00", "12:00",
                                     capacity=12)
    florist = service.add_staff("Demo Florist", role="florist",
                                hourly_rate_cents=5500)
    driver = service.add_staff("Demo Driver", role="driver",
                               hourly_rate_cents=4500)
    order = service.create_order(
        customer["id"], [{"arrangement_id": bouquet["id"], "qty": 1}],
        scheduled_at=f"{slot_day.isoformat()} 10:00",
        fulfillment="delivery", delivery_zone_id=zone["id"],
        delivery_slot_id=slot["id"], recipient_name="Demo Recipient",
        recipient_address="1 Demo Street",
        card_message="Happy birthday!",
        substitution_note="Same color family if a variety runs out.",
        florist_id=florist["id"], driver_id=driver["id"])
    service.transition_order(order["id"], "confirmed")
    service.add_subscription(
        corporate["id"], vase_arr["id"], frequency="weekly",
        start_on=today + timedelta(days=2), fulfillment="delivery",
        delivery_zone_id=zone["id"], recipient_name="Demo Hotel Lobby",
        recipient_address="2 Demo Avenue")
    return {
        "supplier_id": supplier["id"],
        "variety_ids": [rose["id"], tulip["id"], lily["id"]],
        "arrangement_ids": [bouquet["id"], vase_arr["id"]],
        "customer_id": customer["id"], "corporate_id": corporate["id"],
        "zone_id": zone["id"], "slot_id": slot["id"],
        "order_id": order["id"],
    }


def _dispatch(service: FloristService, args):
    command = args.command
    if command == "seed-demo":
        return seed_demo(service)
    if command == "dashboard":
        return reports.dashboard(service, on=args.on)
    if command == "supplier-add":
        return service.add_supplier(
            args.name, contact_name=args.contact_name, phone=args.phone,
            email=args.email, lead_time_days=args.lead_time_days,
            notes=args.notes)
    if command == "supplier-list":
        return service.list_suppliers()
    if command == "supplier-deactivate":
        return service.deactivate_supplier(args.supplier_id)
    if command == "variety-add":
        return service.add_variety(
            args.name, color=args.color,
            stem_cost_cents=args.stem_cost_cents,
            default_shelf_life_days=args.shelf_life_days,
            low_stock_stems=args.low_stock_stems,
            supplier_id=args.supplier_id, notes=args.notes)
    if command == "variety-list":
        return service.list_varieties(active_only=args.active_only)
    if command == "variety-update":
        fields = {}
        if args.stem_cost_cents is not None:
            fields["stem_cost_cents"] = args.stem_cost_cents
        if args.low_stock_stems is not None:
            fields["low_stock_stems"] = args.low_stock_stems
        if args.shelf_life_days is not None:
            fields["default_shelf_life_days"] = args.shelf_life_days
        return service.update_variety(args.variety_id, **fields)
    if command == "variety-deactivate":
        return service.deactivate_variety(args.variety_id)
    if command == "batch-receive":
        return service.receive_batch(
            args.variety_id, args.stems, received_on=args.received_on,
            shelf_life_days=args.shelf_life_days,
            unit_cost_cents=args.unit_cost_cents,
            supplier_id=args.supplier_id, notes=args.notes)
    if command == "batch-list":
        return service.list_batches(
            variety_id=args.variety_id, include_empty=args.include_empty,
            expiring_within_days=args.expiring_within_days, on=args.on)
    if command == "stock-alerts":
        return service.stock_alerts(
            expiring_within_days=args.expiring_within_days, on=args.on)
    if command == "stock-consume":
        return service.consume_stems(args.variety_id, args.stems,
                                     on=args.on, reason=args.reason)
    if command == "batch-adjust":
        return service.adjust_batch(args.batch_id, args.delta_stems,
                                    reason=args.reason)
    if command == "waste-record":
        return service.record_waste(
            args.variety_id, args.stems, reason=args.reason,
            batch_id=args.batch_id, recorded_on=args.recorded_on,
            notes=args.notes)
    if command == "waste-list":
        return service.list_waste(since=args.since, until=args.until)
    if command == "movements":
        return service.list_movements(variety_id=args.variety_id,
                                      limit=args.limit)
    if command == "po-create":
        lines = []
        for text in args.line:
            parts = [part.strip() for part in text.split(":")]
            if not 2 <= len(parts) <= 3:
                raise FloristError(
                    "PO line must be variety_id:stems[:unit_cost_cents], "
                    f"got {text!r}.")
            try:
                line = {"variety_id": int(parts[0]),
                        "stems": int(parts[1])}
                if len(parts) == 3 and parts[2]:
                    line["unit_cost_cents"] = int(parts[2])
            except ValueError:
                raise FloristError(
                    f"PO line values must be integers: {text!r}.") from None
            lines.append(line)
        return service.create_purchase_order(
            args.supplier_id, lines, ordered_on=args.ordered_on,
            expected_on=args.expected_on, notes=args.notes)
    if command == "po-list":
        return service.list_purchase_orders(status=args.status)
    if command == "po-show":
        return service.get_purchase_order(args.po_id)
    if command == "po-ordered":
        return service.mark_purchase_order_ordered(args.po_id)
    if command == "po-cancel":
        return service.cancel_purchase_order(args.po_id)
    if command == "po-receive":
        receipts = None
        if args.receipt:
            receipts = {}
            for text in args.receipt:
                parts = [part.strip() for part in text.split(":")]
                if len(parts) != 2:
                    raise FloristError(
                        f"Receipt must be variety_id:stems, got {text!r}.")
                try:
                    receipts[int(parts[0])] = int(parts[1])
                except ValueError:
                    raise FloristError(
                        f"Receipt values must be integers: {text!r}.") \
                        from None
        return service.receive_purchase_order(
            args.po_id, receipts, received_on=args.received_on)
    if command == "addon-add":
        return service.add_addon(args.name, kind=args.kind,
                                 cost_cents=args.cost_cents,
                                 price_cents=args.price_cents)
    if command == "addon-list":
        return service.list_addons()
    if command == "addon-deactivate":
        return service.deactivate_addon(args.addon_id)
    if command == "arrangement-add":
        return service.add_arrangement(
            args.name, category=args.category,
            description=args.description, price_cents=args.price_cents,
            prep_minutes=args.prep_minutes)
    if command == "arrangement-list":
        return service.list_arrangements(active_only=args.active_only,
                                         category=args.category)
    if command == "arrangement-show":
        return service.get_arrangement(args.arrangement_id)
    if command == "arrangement-price":
        return service.update_arrangement_price(args.arrangement_id,
                                                args.price_cents)
    if command == "recipe-set":
        return service.set_recipe_line(args.arrangement_id, args.variety_id,
                                       args.stems)
    if command == "arrangement-addon-set":
        return service.set_arrangement_addon(args.arrangement_id,
                                             args.addon_id, args.qty)
    if command == "arrangement-deactivate":
        return service.deactivate_arrangement(args.arrangement_id)
    if command == "arrangement-availability":
        return service.arrangement_availability(args.arrangement_id,
                                                on=args.on)
    if command == "customer-add":
        return service.add_customer(
            args.name, kind=args.kind, phone=args.phone, email=args.email,
            address=args.address, discount_percent=args.discount_percent,
            credit_limit_cents=args.credit_limit_cents,
            payment_terms_days=args.payment_terms_days, notes=args.notes)
    if command == "customer-list":
        return service.list_customers(kind=args.kind)
    if command == "customer-show":
        return service.get_customer(args.customer_id)
    if command == "customer-update":
        fields = {key: getattr(args, key) for key in (
            "phone", "email", "address", "discount_percent",
            "credit_limit_cents", "payment_terms_days")
            if getattr(args, key) is not None}
        return service.update_customer(args.customer_id, **fields)
    if command == "customer-deactivate":
        return service.deactivate_customer(args.customer_id)
    if command == "occasion-add":
        return service.add_occasion(
            args.customer_id, kind=args.kind,
            recipient_name=args.recipient_name, month=args.month,
            day=args.day, year=args.year,
            remind_days_before=args.remind_days_before, notes=args.notes)
    if command == "occasions":
        return service.upcoming_occasions(within_days=args.within_days,
                                          on=args.on)
    if command == "zone-add":
        return service.add_delivery_zone(
            args.name, fee_cents=args.fee_cents,
            min_order_cents=args.min_order_cents)
    if command == "zone-list":
        return service.list_delivery_zones()
    if command == "zone-deactivate":
        return service.deactivate_delivery_zone(args.zone_id)
    if command == "slot-add":
        return service.add_delivery_slot(args.slot_date, args.start_time,
                                         args.end_time,
                                         capacity=args.capacity)
    if command == "slot-list":
        return service.list_delivery_slots(slot_date=args.date)
    if command == "staff-add":
        return service.add_staff(
            args.name, role=args.role, phone=args.phone,
            hourly_rate_cents=args.hourly_rate_cents,
            max_orders_per_day=args.max_orders_per_day,
            max_deliveries_per_slot=args.max_deliveries_per_slot)
    if command == "staff-list":
        return service.list_staff(role=args.role)
    if command == "staff-deactivate":
        return service.deactivate_staff(args.staff_id)
    if command == "shift-add":
        return service.add_shift(args.staff_id, args.start_at, args.end_at,
                                 notes=args.notes)
    if command == "shift-list":
        return service.list_shifts(staff_id=args.staff_id,
                                   since=args.since, until=args.until)
    if command == "shift-status":
        return service.set_shift_status(args.shift_id, args.status)
    if command == "subscription-add":
        return service.add_subscription(
            args.customer_id, args.arrangement_id, qty=args.qty,
            frequency=args.frequency, start_on=args.start_on,
            end_on=args.end_on, fulfillment=args.fulfillment,
            delivery_zone_id=args.delivery_zone_id,
            recipient_name=args.recipient_name,
            recipient_address=args.recipient_address,
            card_message=args.card_message, notes=args.notes)
    if command == "subscription-list":
        return service.list_subscriptions(status=args.status)
    if command == "subscription-status":
        return service.set_subscription_status(args.subscription_id,
                                               args.status)
    if command == "subscription-due":
        return reports.subscription_due_report(
            service, on=args.on, within_days=args.within_days)
    if command == "subscription-generate":
        return service.generate_subscription_orders(
            until=args.until, scheduled_time=args.time)
    if command == "order-create":
        return service.create_order(
            args.customer_id, _lines(args), scheduled_at=args.scheduled_at,
            kind=args.kind, fulfillment=args.fulfillment,
            delivery_zone_id=args.delivery_zone_id,
            delivery_slot_id=args.delivery_slot_id,
            recipient_name=args.recipient_name,
            recipient_phone=args.recipient_phone,
            recipient_address=args.recipient_address,
            card_message=args.card_message,
            substitution_note=args.substitution_note,
            florist_id=args.florist_id, driver_id=args.driver_id,
            deposit_percent=args.deposit_percent, notes=args.notes)
    if command == "order-list":
        return service.list_orders(status=args.status,
                                   customer_id=args.customer_id,
                                   since=args.since, until=args.until)
    if command == "order-show":
        return service.get_order(args.order_id)
    if command == "order-transition":
        return service.transition_order(
            args.order_id, args.status, deposit_cents=args.deposit_cents,
            deposit_method=args.deposit_method, at=args.at,
            production_on=args.production_on)
    if command == "order-cancel":
        return service.cancel_order(args.order_id, at=args.at)
    if command == "order-assign-florist":
        return service.assign_florist(args.order_id, args.florist_id)
    if command == "order-assign-driver":
        return service.assign_driver(args.order_id, args.driver_id)
    if command == "order-substitution":
        return service.set_substitution_note(args.order_id, args.note)
    if command == "order-stock-check":
        return service.order_stock_check(args.order_id, on=args.on)
    if command == "order-pay":
        return service.record_payment(
            "order", args.order_id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on)
    if command == "quote-create":
        return service.create_quote(
            args.customer_id, _lines(args), event_at=args.event_at,
            title=args.title,
            guaranteed_minimum_cents=args.guaranteed_minimum_cents,
            deposit_percent=args.deposit_percent,
            valid_until=args.valid_until, notes=args.notes)
    if command == "quote-list":
        return service.list_quotes(status=args.status)
    if command == "quote-show":
        return service.get_quote(args.quote_id)
    if command == "quote-transition":
        return service.transition_quote(args.quote_id, args.status)
    if command == "quote-pay":
        return service.record_payment(
            "quote", args.quote_id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on)
    if command == "quote-convert":
        return service.convert_quote_to_order(
            args.quote_id, kind=args.kind, fulfillment=args.fulfillment,
            delivery_zone_id=args.delivery_zone_id,
            delivery_slot_id=args.delivery_slot_id,
            recipient_name=args.recipient_name,
            recipient_phone=args.recipient_phone,
            recipient_address=args.recipient_address,
            card_message=args.card_message,
            substitution_note=args.substitution_note,
            scheduled_at=args.scheduled_at, notes=args.notes)
    if command == "sale-create":
        return service.create_sale(
            _lines(args), customer_id=args.customer_id,
            sold_on=args.sold_on,
            consume_stock=not args.no_consume_stock,
            payment_cents=args.payment_cents,
            payment_method=args.payment_method, notes=args.notes)
    if command == "sale-list":
        return service.list_sales(since=args.since, until=args.until,
                                  customer_id=args.customer_id)
    if command == "sale-show":
        return service.get_sale(args.sale_id)
    if command == "sale-void":
        return service.void_sale(args.sale_id)
    if command == "sale-pay":
        return service.record_payment(
            "sale", args.sale_id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on)
    if command == "invoice-create":
        lines = _lines(args) or None
        return service.create_invoice(
            args.customer_id, lines, order_id=args.order_id,
            issued_on=args.issued_on, due_on=args.due_on, notes=args.notes)
    if command == "invoice-list":
        return service.list_invoices(status=args.status,
                                     customer_id=args.customer_id)
    if command == "invoice-show":
        return service.get_invoice(args.invoice_id)
    if command == "invoice-void":
        return service.void_invoice(args.invoice_id)
    if command == "invoice-pay":
        return service.record_payment(
            "invoice", args.invoice_id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on)
    if command == "arrears":
        return service.arrears(on=args.on)
    if command == "payments":
        return service.list_payments(entity_type=args.entity_type,
                                     entity_id=args.entity_id)
    if command == "report":
        if args.report == "sales":
            return reports.sales_report(service, since=args.since,
                                        until=args.until)
        if args.report == "daily":
            return reports.daily_report(service, on=args.on)
        if args.report == "waste":
            return reports.waste_report(service, since=args.since,
                                        until=args.until)
        if args.report == "expiry-risk":
            return reports.expiry_risk_report(
                service, within_days=args.within_days, on=args.on)
        if args.report == "delivery-load":
            return reports.delivery_load_report(service, on=args.on)
        if args.report == "production":
            return reports.production_sheet(service, on=args.on)
        if args.report == "top-arrangements":
            return reports.top_arrangements(service, since=args.since,
                                            until=args.until,
                                            limit=args.limit)
        if args.report == "arrears-aging":
            return reports.arrears_aging_report(service, on=args.on)
        if args.report == "subscriptions-due":
            return reports.subscription_due_report(
                service, on=args.on, within_days=args.within_days)
        if args.report == "staff-hours":
            return reports.staff_hours_report(service, since=args.since,
                                              until=args.until)
    if command == "export-csv":
        return _write_output(export_csv(service.store, args.table),
                             args.out)
    if command == "import-csv":
        return import_csv(service.store, args.table,
                          _read_file(args.path), replace=args.replace)
    if command == "backup":
        return _write_output(export_snapshot_json(service.store), args.out)
    if command == "restore":
        return import_snapshot(service.store, _read_file(args.path))
    raise FloristError(f"Unknown command: {command}")


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        store = Store(args.db)
    except FloristError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    service = FloristService(store)
    try:
        if args.command == "serve":
            serve(service, host=args.host, port=args.port,
                  token=args.token)
            return 0
        result = _dispatch(service, args)
    except FloristError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"Error: database problem: {exc}", file=sys.stderr)
        return 1
    except (OverflowError, ValueError) as exc:
        print(f"Error: invalid numeric value: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    if isinstance(result, str):
        if result:
            print(result)
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2,
                         sort_keys=True, default=str))
    else:
        print_value(result)
    return 0
