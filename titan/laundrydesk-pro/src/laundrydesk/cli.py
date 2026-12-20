"""Command line interface for LaundryDesk Pro.

Money arguments are decimal amounts like ``12.50`` (parsed to integer
cents); ``--*-cents`` flags, where present, take raw integer cents.
Output is JSON by default so scripts can consume it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import timedelta

from . import domain as d
from . import io_csv
from .errors import LaundryError
from .reports import Reports
from .services import LaundryService


def _print(value):
    if isinstance(value, (dict, list)):
        print(json.dumps(value, indent=2, default=str))
    else:
        print(value)


def _money(service, text):
    if text is None:
        return None
    return d.parse_money(text, currency=service.settings()["currency"])


def _capacity_kg(text):
    """Machine capacity in kg: a finite positive number (argparse
    float() would otherwise accept nan/inf and crash later)."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"capacity must be a number of kg: {text!r}") from None
    if not math.isfinite(value) or value <= 0 or value > 10000:
        raise argparse.ArgumentTypeError(
            f"capacity must be a finite positive kg amount: "
            f"{text!r}")
    return value


def _ids(text):
    if not text:
        return None
    try:
        return [int(part) for part in str(text).split(",") if part.strip()]
    except ValueError:
        raise LaundryError(f"expected comma-separated ids: {text!r}",
                           "ARG") from None


def _demo_path():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "examples",
                                       "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    candidates.append(os.path.join(os.getcwd(), "examples",
                                   "demo-data.json"))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def seed_demo(service, path=None, force=False):
    """Idempotent demo seed: second run is a no-op. Refuses to merge
    demo data into a database with real records unless ``force``."""
    if service.settings().get("demo_seeded") == "1":
        return {"seeded": False, "reason": "demo already seeded"}
    if not service.store.is_empty() and not force:
        raise LaundryError(
            "demo data would merge into a database that already has "
            "records; use a fresh --db file or pass --force", "DEMO")
    with open(path or _demo_path(), encoding="utf-8") as handle:
        data = json.load(handle)
    counts = {}
    with service.store.transaction():
        if data.get("settings"):
            service.update_settings(**data["settings"])
        staff_ids = {}
        for member in data.get("staff", []):
            row = service.add_staff(**member)
            staff_ids[row["name"]] = row["id"]
        customer_ids = {}
        for customer in data.get("customers", []):
            row = service.add_customer(**customer)
            customer_ids[row["name"]] = row["id"]
        for item in data.get("price_items", []):
            service.add_price_item(**item)
        for machine in data.get("machines", []):
            machine = dict(machine)
            days = machine.pop("last_maintenance_days_ago", None)
            if days is not None:
                machine["last_maintenance_on"] = (
                    service.today() - timedelta(days=days)).isoformat()
            service.add_machine(**machine)
        for item in data.get("inventory", []):
            service.add_inventory_item(**item)
        order_count = 0
        for spec in data.get("orders", []):
            spec = dict(spec)
            customer_name = spec.pop("customer")
            advance_to = spec.pop("advance_to", "intake")
            pay = spec.pop("pay", None)
            order = service.create_order(
                customer_ids[customer_name], **spec)
            order_count += 1
            stage_order = ["intake", "sorting", "cleaning", "pressing",
                           "quality-check", "ready"]
            while service.get_order(order["id"])["status"] != advance_to:
                current = service.get_order(order["id"])["status"]
                if current == "quality-check":
                    service.record_qc(order["id"], "pass")
                elif stage_order.index(current) < \
                        stage_order.index(advance_to):
                    service.advance_order(order["id"])
                else:
                    break
            if pay:
                due = service.get_order(order["id"])[
                    "balance_due_cents"]
                amount = due if pay == "full" else min(pay, due)
                if amount > 0:
                    service.add_payment(amount, order_id=order["id"],
                                        method="card")
        for package in data.get("packages", []):
            package = dict(package)
            customer_name = package.pop("customer")
            days = package.pop("expires_in_days", None)
            if days is not None:
                package["expires_on"] = (
                    service.today() + timedelta(days=days)).isoformat()
            service.sell_package(customer_ids[customer_name],
                                 **package)
        counts = {"staff": len(staff_ids),
                  "customers": len(customer_ids),
                  "price_items": len(data.get("price_items", [])),
                  "machines": len(data.get("machines", [])),
                  "inventory": len(data.get("inventory", [])),
                  "orders": order_count,
                  "packages": len(data.get("packages", []))}
        service.store.set_setting("demo_seeded", "1")
    return {"seeded": True, "counts": counts}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="laundrydesk",
        description="LaundryDesk Pro — local-first laundry and "
                    "dry-cleaning shop management. Money arguments "
                    "are decimal amounts like 12.50.")
    parser.add_argument("--db", default=os.environ.get(
        "LAUNDRYDESK_DB", "laundrydesk.json"),
        help="JSON database file (default laundrydesk.json)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON output (the default)")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--json", action="store_true",
                       default=argparse.SUPPRESS,
                       help="print JSON output (the default)")
        return p

    p = cmd("demo", "seed realistic demo data (idempotent)")
    p.add_argument("--file", default=None)
    p.add_argument("--force", action="store_true")
    p = cmd("serve", "start the localhost dashboard")
    p.add_argument("--host", default="127.0.0.1",
                   help="loopback only (127.0.0.1/localhost)")
    p.add_argument("--port", type=int, default=8769)
    p.add_argument("--open", action="store_true")

    cmd("settings", "show shop settings")
    p = cmd("settings-set", "set one setting: KEY VALUE")
    p.add_argument("key")
    p.add_argument("value")

    # Customers
    p = cmd("customer-add", "add a customer")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--address", default="")
    p.add_argument("--zone", default="", choices=d.ZONES)
    p.add_argument("--starch", default="none", choices=d.STARCH_LEVELS)
    p.add_argument("--fragrance", default="scented",
                   choices=d.FRAGRANCE_PREFS)
    p.add_argument("--allergy-notes", default="")
    p.add_argument("--preferences", default="")
    p.add_argument("--credit-limit", default=None)
    p.add_argument("--notes", default="")
    p = cmd("customer-list", "list customers")
    p.add_argument("--search", default="")
    p.add_argument("--all", action="store_true")
    p = cmd("customer-show", "show one customer")
    p.add_argument("id", type=int)
    p = cmd("customer-update", "update customer fields")
    p.add_argument("id", type=int)
    for flag in ("name", "phone", "email", "address", "zone", "starch",
                 "fragrance", "allergy-notes", "preferences", "notes"):
        p.add_argument(f"--{flag}", default=None)
    p.add_argument("--credit-limit", default=None)
    p = cmd("customer-deactivate", "deactivate a customer")
    p.add_argument("id", type=int)
    p = cmd("customer-statement", "customer statement")
    p.add_argument("id", type=int)
    p = cmd("loyalty-adjust", "adjust loyalty points (+/-)")
    p.add_argument("customer_id", type=int)
    p.add_argument("points", type=int)
    p.add_argument("--reason", default="")

    # Price list
    p = cmd("price-add", "add a price-list item")
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("service_type", choices=d.SERVICE_TYPES)
    p.add_argument("price")
    p.add_argument("--garment-type", default="",
                   choices=d.GARMENT_TYPES + ("",))
    p.add_argument("--unit", default="item", choices=d.PRICE_UNITS)
    p.add_argument("--min-charge", default=None)
    p.add_argument("--turnaround-hours", type=int, default=48)
    p = cmd("price-list", "list price items")
    p.add_argument("--service", default=None, choices=d.SERVICE_TYPES)
    p.add_argument("--all", action="store_true")
    p = cmd("price-update", "update a price item")
    p.add_argument("id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--price", default=None)
    p.add_argument("--min-charge", default=None)
    p.add_argument("--turnaround-hours", type=int, default=None)
    p.add_argument("--deactivate", action="store_true")
    p.add_argument("--activate", action="store_true")

    # Orders
    p = cmd("order-create",
            "create an order; garments as JSON list via --garments "
            "or a single line via flags")
    p.add_argument("customer_id", type=int)
    p.add_argument("--garments", default=None,
                   help='JSON list, e.g. [{"garment_type":"shirt",'
                        '"service_type":"dry-clean","quantity":2}]')
    p.add_argument("--garment-type", default="shirt",
                   choices=d.GARMENT_TYPES)
    p.add_argument("--service", default="wash",
                   choices=d.SERVICE_TYPES)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--weight-grams", type=int, default=0)
    p.add_argument("--color-group", default="mixed",
                   choices=d.COLOR_GROUPS)
    p.add_argument("--fabric", default="other", choices=d.FABRICS)
    p.add_argument("--unit-price", default=None)
    p.add_argument("--tag", default=None)
    p.add_argument("--delicate-ack", action="store_true")
    p.add_argument("--rush", default="standard", choices=d.RUSH_LEVELS)
    p.add_argument("--promised-at", default=None)
    p.add_argument("--discount-bps", type=int, default=0)
    p.add_argument("--discount", default=None)
    p.add_argument("--delivery", action="store_true")
    p.add_argument("--pickup", action="store_true")
    p.add_argument("--notes", default="")
    p = cmd("order-list", "list orders")
    p.add_argument("--status", default=None, choices=d.ORDER_STATUSES)
    p.add_argument("--customer", type=int, default=None)
    p.add_argument("--overdue", action="store_true")
    p = cmd("order-show", "show one order with garments")
    p.add_argument("id", type=int)
    p = cmd("order-advance", "advance one pipeline stage")
    p.add_argument("id", type=int)
    p.add_argument("--to", default=None, choices=d.ORDER_STATUSES)
    p = cmd("order-cancel", "cancel an intake/sorting order")
    p.add_argument("id", type=int)
    p = cmd("order-qc", "record quality check (pass/fail)")
    p.add_argument("id", type=int)
    p.add_argument("result", choices=d.QC_RESULTS)
    p.add_argument("--garments", default=None, help="comma ids")
    p.add_argument("--staff", type=int, default=None)
    p.add_argument("--notes", default="")
    p = cmd("order-pickup", "pick up ready garments (partial ok)")
    p.add_argument("id", type=int)
    p.add_argument("--garments", default=None, help="comma ids")
    p.add_argument("--allow-balance", action="store_true")
    p = cmd("order-deliver", "deliver a ready order")
    p.add_argument("id", type=int)
    p.add_argument("--allow-balance", action="store_true")
    p = cmd("tag-lookup", "find a garment and its order by tag")
    p.add_argument("tag")
    p = cmd("garment-list", "list garments")
    p.add_argument("--order", type=int, default=None)
    p.add_argument("--status", default=None,
                   choices=d.GARMENT_STATUSES)
    p = cmd("garment-lost", "mark a garment lost")
    p.add_argument("id", type=int)
    p.add_argument("--notes", default="")
    p = cmd("garment-damaged", "mark a garment damaged")
    p.add_argument("id", type=int)
    p.add_argument("--notes", default="")
    cmd("unclaimed", "ready orders past free storage, with fees")
    cmd("storage-accrue", "accrue storage fees (idempotent)")
    p = cmd("unclaimed-warn", "record an unclaimed-items warning")
    p.add_argument("order_id", type=int)
    p.add_argument("--method", default="phone")
    p.add_argument("--notes", default="")
    p = cmd("unclaimed-dispose", "dispose per unclaimed policy")
    p.add_argument("order_id", type=int)

    # Machines & loads
    p = cmd("machine-add", "add a machine")
    p.add_argument("name")
    p.add_argument("kind", choices=d.MACHINE_KINDS)
    p.add_argument("capacity_kg", type=_capacity_kg)
    p.add_argument("--maintenance-days", type=int, default=90)
    p.add_argument("--last-maintenance", default=None)
    p = cmd("machine-list", "list machines")
    p.add_argument("--kind", default=None, choices=d.MACHINE_KINDS)
    p = cmd("machine-update", "update a machine")
    p.add_argument("id", type=int)
    p.add_argument("--capacity-kg", type=_capacity_kg,
                   default=None)
    p.add_argument("--maintenance-days", type=int, default=None)
    p.add_argument("--status", default=None,
                   choices=d.MACHINE_STATUSES)
    p = cmd("machine-maintenance", "record maintenance (unblocks)")
    p.add_argument("id", type=int)
    p.add_argument("--on", default=None)
    p.add_argument("--notes", default="")
    p = cmd("machine-out-of-service", "take out / return to service")
    p.add_argument("id", type=int)
    p.add_argument("--return", dest="return_to_service",
                   action="store_true")
    p = cmd("load-create", "create a machine load from garment ids")
    p.add_argument("machine_id", type=int)
    p.add_argument("garment_ids", help="comma-separated ids")
    p.add_argument("--scheduled-at", default=None)
    p = cmd("load-plan", "suggest separation-safe loads for a machine")
    p.add_argument("machine_id", type=int)
    p = cmd("load-list", "list loads")
    p.add_argument("--machine", type=int, default=None)
    p.add_argument("--status", default=None, choices=d.LOAD_STATUSES)
    for name, help_text in (("load-start", "start a planned load"),
                            ("load-complete", "complete a running load"),
                            ("load-cancel", "cancel a planned load")):
        p = cmd(name, help_text)
        p.add_argument("id", type=int)

    # Inventory
    p = cmd("inventory-add", "add a chemical/supply item")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("--category", default="chemical",
                   choices=d.INVENTORY_CATEGORIES)
    p.add_argument("--unit", default="ml", choices=d.INVENTORY_UNITS)
    p.add_argument("--quantity", type=int, default=0)
    p.add_argument("--reorder-point", type=int, default=0)
    p.add_argument("--unit-cost", default=None)
    p = cmd("inventory-list", "list inventory")
    p.add_argument("--low-stock", action="store_true")
    p = cmd("inventory-adjust", "receive (+) or consume (-) stock")
    p.add_argument("id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="")
    p = cmd("inventory-update", "update an inventory item")
    p.add_argument("id", type=int)
    p.add_argument("--reorder-point", type=int, default=None)
    p.add_argument("--unit-cost", default=None)

    # Staff
    p = cmd("staff-add", "add a staff member")
    p.add_argument("name")
    p.add_argument("--role", default="counter", choices=d.STAFF_ROLES)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--hourly-rate", default=None)
    p.add_argument("--piece-rate", default=None)
    p.add_argument("--commission-bps", type=int, default=0)
    cmd("staff-list", "list staff")
    p = cmd("staff-update", "update a staff member")
    p.add_argument("id", type=int)
    p.add_argument("--role", default=None, choices=d.STAFF_ROLES)
    p.add_argument("--hourly-rate", default=None)
    p.add_argument("--piece-rate", default=None)
    p.add_argument("--commission-bps", type=int, default=None)
    p.add_argument("--deactivate", action="store_true")
    p = cmd("shift-add", "add a shift (ISO timestamps)")
    p.add_argument("staff_id", type=int)
    p.add_argument("starts_at")
    p.add_argument("ends_at")
    p = cmd("shift-list", "list shifts")
    p.add_argument("--staff", type=int, default=None)
    p = cmd("piece-work-add", "log ironing/finishing piece work")
    p.add_argument("staff_id", type=int)
    p.add_argument("garment_ids", help="comma-separated ids")
    p.add_argument("--kind", default="pressing",
                   choices=d.PIECE_WORK_KINDS)
    p = cmd("payroll", "hourly + piece + commission payroll")
    p.add_argument("--staff", type=int, default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--until", default=None)

    # Money
    p = cmd("payment-add", "collect a payment")
    p.add_argument("amount")
    p.add_argument("--order", type=int, default=None)
    p.add_argument("--customer", type=int, default=None)
    p.add_argument("--kind", default="order", choices=d.PAYMENT_KINDS)
    p.add_argument("--method", default="cash",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--staff", type=int, default=None)
    p.add_argument("--notes", default="")
    p = cmd("payment-list", "list payments")
    p.add_argument("--order", type=int, default=None)
    p.add_argument("--customer", type=int, default=None)
    p = cmd("refund-add", "refund money collected on an order")
    p.add_argument("order_id", type=int)
    p.add_argument("amount")
    p.add_argument("--reason", default="")
    p.add_argument("--method", default="cash",
                   choices=d.REFUND_METHODS)
    p = cmd("refund-list", "list refunds")
    p.add_argument("--order", type=int, default=None)
    p = cmd("package-sell", "sell a prepaid credit pack")
    p.add_argument("customer_id", type=int)
    p.add_argument("face_value")
    p.add_argument("--price-paid", default=None)
    p.add_argument("--name", default="Credit pack")
    p.add_argument("--expires-on", default=None)
    p.add_argument("--method", default="cash")
    p = cmd("package-list", "list credit packs")
    p.add_argument("--customer", type=int, default=None)
    p.add_argument("--status", default=None,
                   choices=d.PACKAGE_STATUSES)
    p = cmd("package-apply", "spend pack credit on an order")
    p.add_argument("package_id", type=int)
    p.add_argument("order_id", type=int)
    p.add_argument("--amount", default=None)
    p.add_argument("--idempotency-key", default="")
    p = cmd("package-cancel", "cancel a credit pack")
    p.add_argument("id", type=int)
    p.add_argument("--refund-unused", action="store_true")
    p.add_argument("--method", default="cash",
                   choices=d.PAYOUT_METHODS)
    cmd("package-expire", "expire packs past their expiry date")
    p = cmd("loyalty-redeem", "redeem loyalty points on an order")
    p.add_argument("order_id", type=int)
    p.add_argument("points", type=int)
    p = cmd("invoice-create", "create a sequential VAT invoice")
    p.add_argument("order_id", type=int)
    p.add_argument("--issued-on", default=None)
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--order", type=int, default=None)
    p.add_argument("--status", default=None,
                   choices=d.INVOICE_STATUSES)
    p = cmd("invoice-show", "show one invoice")
    p.add_argument("id", type=int)
    p = cmd("invoice-pay", "mark invoice paid (records payment)")
    p.add_argument("id", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--no-record-payment", action="store_true")
    p = cmd("invoice-void", "void an open invoice")
    p.add_argument("id", type=int)

    # Claims
    p = cmd("claim-add", "open a damage/loss claim")
    p.add_argument("order_id", type=int)
    p.add_argument("kind", choices=d.CLAIM_KINDS)
    p.add_argument("amount")
    p.add_argument("--description", required=True)
    p.add_argument("--garment", type=int, default=None)
    p = cmd("claim-list", "list claims")
    p.add_argument("--status", default=None, choices=d.CLAIM_STATUSES)
    p = cmd("claim-show", "show one claim")
    p.add_argument("id", type=int)
    p = cmd("claim-investigate", "move claim to investigating")
    p.add_argument("id", type=int)
    p = cmd("claim-approve", "approve compensation (capped)")
    p.add_argument("id", type=int)
    p.add_argument("--amount", default=None)
    p = cmd("claim-reject", "reject a claim")
    p.add_argument("id", type=int)
    p = cmd("claim-pay", "pay approved compensation")
    p.add_argument("id", type=int)
    p.add_argument("--amount", default=None)
    p.add_argument("--method", default="cash")

    # Deliveries & routes
    p = cmd("delivery-schedule", "schedule a pickup/delivery stop")
    p.add_argument("order_id", type=int)
    p.add_argument("kind", choices=d.DELIVERY_KINDS)
    p.add_argument("scheduled_at")
    p.add_argument("--address", default=None)
    p.add_argument("--zone", default=None, choices=d.ZONES)
    p.add_argument("--fee", default=None)
    p = cmd("delivery-list", "list delivery/pickup stops")
    p.add_argument("--status", default=None,
                   choices=d.DELIVERY_STATUSES)
    p.add_argument("--date", default=None)
    p.add_argument("--zone", default=None)
    for name, status in (("delivery-start", "en-route"),
                         ("delivery-complete", "completed"),
                         ("delivery-fail", "failed"),
                         ("delivery-cancel", "cancelled")):
        p = cmd(name, f"mark a stop {status}")
        p.add_argument("id", type=int)
        p.add_argument("--allow-balance", action="store_true")
        p.add_argument("--method", default="cash",
                       choices=d.PAYOUT_METHODS)
    p = cmd("route-create", "group same-day same-zone stops")
    p.add_argument("on_date")
    p.add_argument("zone", choices=[z for z in d.ZONES if z])
    p.add_argument("delivery_ids", help="comma-separated ids")
    p.add_argument("--driver", type=int, default=None)
    p = cmd("route-list", "list routes")
    p.add_argument("--date", default=None)

    # Reports
    p = cmd("report", "run a report")
    p.add_argument("name", choices=(
        "summary", "revenue-service", "revenue-day", "turnaround",
        "overdue", "unclaimed", "machines", "top-customers",
        "claims", "low-stock", "end-of-day", "productivity",
        "routes"))
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--date", default=None)
    p.add_argument("--limit", type=int, default=10)

    # Import / export / backup
    for name in ("export-customers", "export-prices", "export-orders"):
        p = cmd(name, f"{name.replace('-', ' ')} as CSV")
        p.add_argument("--out", default=None)
    for name in ("import-customers", "import-prices", "import-orders"):
        p = cmd(name, f"{name.replace('-', ' ')} from CSV")
        p.add_argument("file")
        p.add_argument("--skip-duplicates", action="store_true")
    p = cmd("backup", "write a JSON backup")
    p.add_argument("--out", default=None)
    p = cmd("restore", "restore a validated JSON backup")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true",
                   help="confirm replacing live data with an empty "
                        "backup")
    return parser


def _write_out(text, out, service=None):
    if out and service is not None \
            and service.store.path != ":memory:" \
            and (os.path.realpath(out) == os.path.realpath(
                    service.store.path)
                 or (os.path.exists(out)
                     and os.path.samefile(out,
                                         service.store.path))):
        raise LaundryError(
            "refusing to overwrite the live database file; choose "
            "a different --out path", "FILE")
    if out:
        with open(out, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        return {"written": out, "bytes": len(text.encode("utf-8"))}
    sys.stdout.write(text)
    return None


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _changes(args, mapping):
    """Build a changes dict from non-None CLI flags."""
    changes = {}
    for attr, field in mapping.items():
        value = getattr(args, attr, None)
        if value is not None:
            changes[field] = value
    return changes


def run(args, service):
    cmd = args.command
    svc = service
    reports = Reports(svc)
    if cmd == "demo":
        return seed_demo(svc, path=args.file, force=args.force)
    if cmd == "serve":
        from .web import serve
        return serve(svc, host=args.host, port=args.port,
                     open_browser=args.open)
    if cmd == "settings":
        return svc.settings()
    if cmd == "settings-set":
        return svc.update_settings(**{args.key: args.value})

    if cmd == "customer-add":
        return svc.add_customer(
            args.name, phone=args.phone, email=args.email,
            address=args.address, zone=args.zone, starch=args.starch,
            fragrance=args.fragrance, allergy_notes=args.allergy_notes,
            preferences=args.preferences,
            credit_limit_cents=_money(svc, args.credit_limit) or 0,
            notes=args.notes)
    if cmd == "customer-list":
        return svc.list_customers(include_inactive=args.all,
                                  search=args.search)
    if cmd == "customer-show":
        return svc.get_customer(args.id)
    if cmd == "customer-update":
        changes = _changes(args, {
            "name": "name", "phone": "phone", "email": "email",
            "address": "address", "zone": "zone", "starch": "starch",
            "fragrance": "fragrance",
            "allergy_notes": "allergy_notes",
            "preferences": "preferences", "notes": "notes"})
        if args.credit_limit is not None:
            changes["credit_limit_cents"] = _money(svc,
                                                   args.credit_limit)
        return svc.update_customer(args.id, **changes)
    if cmd == "customer-deactivate":
        return svc.deactivate_customer(args.id)
    if cmd == "customer-statement":
        return svc.customer_statement(args.id)
    if cmd == "loyalty-adjust":
        return svc.adjust_loyalty(args.customer_id, args.points,
                                  reason=args.reason)

    if cmd == "price-add":
        return svc.add_price_item(
            args.code, args.name, args.service_type,
            _money(svc, args.price), garment_type=args.garment_type,
            unit=args.unit,
            min_charge_cents=_money(svc, args.min_charge) or 0,
            turnaround_hours=args.turnaround_hours)
    if cmd == "price-list":
        return svc.list_price_items(service_type=args.service,
                                    include_inactive=args.all)
    if cmd == "price-update":
        changes = {}
        if args.name is not None:
            changes["name"] = args.name
        if args.price is not None:
            changes["price_cents"] = _money(svc, args.price)
        if args.min_charge is not None:
            changes["min_charge_cents"] = _money(svc, args.min_charge)
        if args.turnaround_hours is not None:
            changes["turnaround_hours"] = args.turnaround_hours
        if args.deactivate:
            changes["active"] = False
        if args.activate:
            changes["active"] = True
        return svc.update_price_item(args.id, **changes)

    if cmd == "order-create":
        if args.garments:
            try:
                garments = json.loads(args.garments)
            except json.JSONDecodeError as exc:
                raise LaundryError(f"--garments is not valid JSON: "
                                   f"{exc}", "ARG") from None
        else:
            spec = {"garment_type": args.garment_type,
                    "service_type": args.service,
                    "quantity": args.quantity,
                    "weight_grams": args.weight_grams,
                    "color_group": args.color_group,
                    "fabric": args.fabric,
                    "delicate_ack": args.delicate_ack}
            if args.unit_price is not None:
                spec["unit_price_cents"] = _money(svc, args.unit_price)
            if args.tag:
                spec["tag_code"] = args.tag
            garments = [spec]
        return svc.create_order(
            args.customer_id, garments, rush=args.rush,
            promised_at=args.promised_at,
            discount_bps=args.discount_bps,
            discount_cents=_money(svc, args.discount) or 0,
            delivery_requested=args.delivery,
            pickup_requested=args.pickup, notes=args.notes)
    if cmd == "order-list":
        return svc.list_orders(status=args.status,
                               customer_id=args.customer,
                               overdue_only=args.overdue)
    if cmd == "order-show":
        return svc.get_order(args.id)
    if cmd == "order-advance":
        return svc.advance_order(args.id, to_status=args.to)
    if cmd == "order-cancel":
        return svc.cancel_order(args.id)
    if cmd == "order-qc":
        return svc.record_qc(args.id, args.result,
                             garment_ids=_ids(args.garments),
                             notes=args.notes, staff_id=args.staff)
    if cmd == "order-pickup":
        return svc.pickup_order(args.id,
                                garment_ids=_ids(args.garments),
                                allow_balance=args.allow_balance)
    if cmd == "order-deliver":
        return svc.deliver_order(args.id,
                                 allow_balance=args.allow_balance)
    if cmd == "tag-lookup":
        return svc.find_by_tag(args.tag)
    if cmd == "garment-list":
        return svc.list_garments(order_id=args.order,
                                 status=args.status)
    if cmd == "garment-lost":
        return svc.mark_garment_lost(args.id, notes=args.notes)
    if cmd == "garment-damaged":
        return svc.mark_garment_damaged(args.id, notes=args.notes)
    if cmd == "unclaimed":
        return svc.unclaimed_orders()
    if cmd == "storage-accrue":
        return svc.accrue_storage_fees()
    if cmd == "unclaimed-warn":
        return svc.record_unclaimed_warning(
            args.order_id, method=args.method, notes=args.notes)
    if cmd == "unclaimed-dispose":
        return svc.dispose_unclaimed(args.order_id)

    if cmd == "machine-add":
        return svc.add_machine(
            args.name, args.kind,
            int(round(args.capacity_kg * 1000)),
            maintenance_interval_days=args.maintenance_days,
            last_maintenance_on=args.last_maintenance)
    if cmd == "machine-list":
        return svc.list_machines(kind=args.kind)
    if cmd == "machine-update":
        changes = {}
        if args.capacity_kg is not None:
            changes["capacity_grams"] = int(round(
                args.capacity_kg * 1000))
        if args.maintenance_days is not None:
            changes["maintenance_interval_days"] = args.maintenance_days
        if args.status is not None:
            changes["status"] = args.status
        return svc.update_machine(args.id, **changes)
    if cmd == "machine-maintenance":
        return svc.record_maintenance(args.id, on=args.on,
                                      notes=args.notes)
    if cmd == "machine-out-of-service":
        return svc.set_machine_out_of_service(
            args.id, out=not args.return_to_service)
    if cmd == "load-create":
        return svc.create_load(args.machine_id, _ids(args.garment_ids),
                               scheduled_at=args.scheduled_at)
    if cmd == "load-plan":
        return svc.plan_loads(args.machine_id)
    if cmd == "load-list":
        return svc.list_loads(machine_id=args.machine,
                              status=args.status)
    if cmd == "load-start":
        return svc.start_load(args.id)
    if cmd == "load-complete":
        return svc.complete_load(args.id)
    if cmd == "load-cancel":
        return svc.cancel_load(args.id)

    if cmd == "inventory-add":
        return svc.add_inventory_item(
            args.sku, args.name, category=args.category, unit=args.unit,
            quantity=args.quantity, reorder_point=args.reorder_point,
            unit_cost_cents=_money(svc, args.unit_cost) or 0)
    if cmd == "inventory-list":
        return svc.list_inventory(low_stock_only=args.low_stock)
    if cmd == "inventory-adjust":
        return svc.adjust_stock(args.id, args.delta,
                                reason=args.reason)
    if cmd == "inventory-update":
        changes = {}
        if args.reorder_point is not None:
            changes["reorder_point"] = args.reorder_point
        if args.unit_cost is not None:
            changes["unit_cost_cents"] = _money(svc, args.unit_cost)
        return svc.update_inventory_item(args.id, **changes)

    if cmd == "staff-add":
        return svc.add_staff(
            args.name, role=args.role, email=args.email,
            phone=args.phone,
            hourly_rate_cents=_money(svc, args.hourly_rate) or 0,
            piece_rate_cents=_money(svc, args.piece_rate) or 0,
            commission_bps=args.commission_bps)
    if cmd == "staff-list":
        return svc.list_staff()
    if cmd == "staff-update":
        changes = {}
        if args.role is not None:
            changes["role"] = args.role
        if args.hourly_rate is not None:
            changes["hourly_rate_cents"] = _money(svc, args.hourly_rate)
        if args.piece_rate is not None:
            changes["piece_rate_cents"] = _money(svc, args.piece_rate)
        if args.commission_bps is not None:
            changes["commission_bps"] = args.commission_bps
        if args.deactivate:
            changes["active"] = False
        return svc.update_staff(args.id, **changes)
    if cmd == "shift-add":
        return svc.add_shift(args.staff_id, args.starts_at,
                             args.ends_at)
    if cmd == "shift-list":
        return svc.list_shifts(staff_id=args.staff)
    if cmd == "piece-work-add":
        return svc.record_piece_work(args.staff_id,
                                     _ids(args.garment_ids),
                                     kind=args.kind)
    if cmd == "payroll":
        return svc.payroll(staff_id=args.staff, since=args.since,
                           until=args.until)

    if cmd == "payment-add":
        return svc.add_payment(
            _money(svc, args.amount), order_id=args.order,
            customer_id=args.customer, kind=args.kind,
            method=args.method, staff_id=args.staff, notes=args.notes)
    if cmd == "payment-list":
        return svc.list_payments(order_id=args.order,
                                 customer_id=args.customer)
    if cmd == "refund-add":
        return svc.add_refund(args.order_id, _money(svc, args.amount),
                              reason=args.reason, method=args.method)
    if cmd == "refund-list":
        return svc.list_refunds(order_id=args.order)
    if cmd == "package-sell":
        return svc.sell_package(
            args.customer_id, _money(svc, args.face_value),
            price_paid_cents=_money(svc, args.price_paid),
            name=args.name, expires_on=args.expires_on,
            method=args.method)
    if cmd == "package-list":
        return svc.list_packages(customer_id=args.customer,
                                 status=args.status)
    if cmd == "package-apply":
        return svc.apply_package(
            args.package_id, args.order_id,
            amount_cents=_money(svc, args.amount),
            idempotency_key=args.idempotency_key)
    if cmd == "package-cancel":
        return svc.cancel_package(args.id,
                                  refund_unused=args.refund_unused,
                                  method=args.method)
    if cmd == "package-expire":
        return {"expired_package_ids": svc.expire_packages()}
    if cmd == "loyalty-redeem":
        return svc.redeem_loyalty(args.order_id, args.points)
    if cmd == "invoice-create":
        return svc.create_invoice(args.order_id,
                                  issued_on=args.issued_on)
    if cmd == "invoice-list":
        return svc.list_invoices(order_id=args.order,
                                 status=args.status)
    if cmd == "invoice-show":
        return svc.get_invoice(args.id)
    if cmd == "invoice-pay":
        return svc.set_invoice_status(
            args.id, "paid", method=args.method,
            record_payment=not args.no_record_payment)
    if cmd == "invoice-void":
        return svc.set_invoice_status(args.id, "void")

    if cmd == "claim-add":
        return svc.add_claim(args.order_id, args.kind,
                             args.description,
                             _money(svc, args.amount),
                             garment_id=args.garment)
    if cmd == "claim-list":
        return svc.list_claims(status=args.status)
    if cmd == "claim-show":
        return svc.get_claim(args.id)
    if cmd == "claim-investigate":
        return svc.set_claim_status(args.id, "investigating")
    if cmd == "claim-approve":
        return svc.set_claim_status(
            args.id, "approved",
            approved_cents=_money(svc, args.amount))
    if cmd == "claim-reject":
        return svc.set_claim_status(args.id, "rejected")
    if cmd == "claim-pay":
        return svc.pay_claim(args.id,
                             amount_cents=_money(svc, args.amount),
                             method=args.method)

    if cmd == "delivery-schedule":
        return svc.schedule_delivery(
            args.order_id, args.kind, args.scheduled_at,
            address=args.address, zone=args.zone,
            fee_cents=_money(svc, args.fee))
    if cmd == "delivery-list":
        return svc.list_deliveries(status=args.status,
                                   on_date=args.date, zone=args.zone)
    if cmd in ("delivery-start", "delivery-complete",
               "delivery-fail", "delivery-cancel"):
        status = {"delivery-start": "en-route",
                  "delivery-complete": "completed",
                  "delivery-fail": "failed",
                  "delivery-cancel": "cancelled"}[cmd]
        return svc.set_delivery_status(
            args.id, status, allow_balance=args.allow_balance,
            method=args.method)
    if cmd == "route-create":
        return svc.create_route(args.on_date, args.zone,
                                _ids(args.delivery_ids),
                                driver_id=args.driver)
    if cmd == "route-list":
        return svc.list_routes(on_date=args.date)

    if cmd == "report":
        name = args.name
        if name == "summary":
            return reports.summary()
        if name == "revenue-service":
            return reports.revenue_by_service()
        if name == "revenue-day":
            return reports.revenue_by_day(days=args.days)
        if name == "turnaround":
            return reports.turnaround()
        if name == "overdue":
            return reports.overdue_orders()
        if name == "unclaimed":
            return reports.unclaimed()
        if name == "machines":
            return reports.machine_utilization()
        if name == "top-customers":
            return reports.top_customers(limit=args.limit)
        if name == "claims":
            return reports.claims_summary()
        if name == "low-stock":
            return reports.low_stock()
        if name == "end-of-day":
            return reports.end_of_day(on_date=args.date)
        if name == "productivity":
            return reports.staff_productivity()
        if name == "routes":
            return reports.delivery_routes(on_date=args.date)

    if cmd == "export-customers":
        return _write_out(io_csv.export_customers(svc), args.out, svc)
    if cmd == "export-prices":
        return _write_out(io_csv.export_prices(svc), args.out, svc)
    if cmd == "export-orders":
        return _write_out(io_csv.export_orders(svc), args.out, svc)
    if cmd == "import-customers":
        return io_csv.import_customers(
            svc, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if cmd == "import-prices":
        return io_csv.import_prices(
            svc, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if cmd == "import-orders":
        return io_csv.import_orders(
            svc, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if cmd == "backup":
        return _write_out(io_csv.backup(svc), args.out, svc)
    if cmd == "restore":
        return io_csv.restore(svc, _read_file(args.file),
                              confirm_wipe=args.yes)
    raise LaundryError(f"unknown command: {cmd}", "ARG")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = LaundryService(args.db)
        result = run(args, service)
    except LaundryError as exc:
        print(f"error [{getattr(exc, 'code', 'ERROR')}]: {exc}",
              file=sys.stderr)
        return 1
    except OSError as exc:
        # Missing files, directories passed as files, permission
        # errors: clean one-line errors, never tracebacks.
        print(f"error [FILE]: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    if isinstance(result, int):
        return result
    if result is not None:
        _print(result)
    return 0
