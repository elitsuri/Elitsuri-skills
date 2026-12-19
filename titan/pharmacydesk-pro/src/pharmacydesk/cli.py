"""Command-line interface for PharmacyDesk Pro.

The global ``--db`` option comes before the subcommand; it defaults to the
``PHARMACYDESK_DB`` environment variable or ``pharmacydesk.db``. Item syntax
for sales, prescriptions, and purchase orders is a repeatable ``--item``
option: ``PRODUCT_ID:QTY`` for sales, ``PRODUCT_ID:QTY:REFILLS`` for
prescriptions, and ``PRODUCT_ID:QTY:COST`` for purchase orders. Money
fields keep their ``_cents`` name and print as raw cents plus the
formatted amount, for example ``total_cents: 2000 (20.00)``, so a cents
value is never shown as decimal dollars under a cents name. Domain and
database errors are reported as ``Error: ...`` on stderr with exit code
1 and no traceback. ``export --out`` refuses to overwrite an existing
file without ``--force`` and never overwrites the database file.
"""

import argparse
import os
import re
import sqlite3
import sys

from .domain import format_cents
from .errors import PharmacyDeskError, ValidationError
from .io_csv import MAX_IMPORT_BYTES, TABLES, export_csv, import_csv
from .reports import Reports
from .services import PharmacyService
from .store import Store
from .web import serve as web_serve

DEFAULT_DB = "pharmacydesk.db"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8771


# --------------------------------------------------------------------------
# Item parsing
# --------------------------------------------------------------------------

_CLI_INT_RE = re.compile(r"^-?[0-9]+$")


def _cli_int(text):
    """argparse type: ASCII-digit integers only, bounded length."""
    if not isinstance(text, str) or not _CLI_INT_RE.match(text.strip()):
        raise argparse.ArgumentTypeError(
            "invalid integer value: %r" % (text,))
    if len(text.strip().lstrip("-")) > 18:
        raise argparse.ArgumentTypeError("integer value is too large")
    return int(text.strip(), 10)


def _parse_positive_int(text, field, raw):
    try:
        value = int(text, 10)
    except (TypeError, ValueError):
        raise ValidationError(
            "Invalid --item %r: %s must be an integer" % (raw, field)
        ) from None
    if str(value) != text.strip().lstrip("+") or value <= 0:
        raise ValidationError(
            "Invalid --item %r: %s must be a positive integer" % (raw, field)
        )
    return value


def parse_items(values, kind):
    """Parse repeatable ``--item`` values for ``kind``.

    ``kind`` is ``"sale"`` (PRODUCT_ID:QTY), ``"prescription"``
    (PRODUCT_ID:QTY:REFILLS, refills optional), or ``"po"``
    (PRODUCT_ID:QTY:COST, cost kept as a decimal string for the service
    layer to validate). Returns a list of item dicts ready for the
    corresponding service method. Raises ValidationError on bad syntax.
    """
    items = []
    for raw in values or []:
        if not isinstance(raw, str) or not raw.strip():
            raise ValidationError("Invalid --item %r: must not be empty" % (raw,))
        parts = [part.strip() for part in raw.strip().split(":")]
        if kind == "sale":
            if len(parts) != 2:
                raise ValidationError(
                    "Invalid --item %r: expected PRODUCT_ID:QTY" % (raw,)
                )
            items.append({
                "product_id": _parse_positive_int(parts[0], "product id", raw),
                "quantity": _parse_positive_int(parts[1], "quantity", raw),
            })
        elif kind == "prescription":
            if len(parts) not in (2, 3):
                raise ValidationError(
                    "Invalid --item %r: expected PRODUCT_ID:QTY:REFILLS" % (raw,)
                )
            refills = 0
            if len(parts) == 3:
                try:
                    refills = int(parts[2], 10)
                except ValueError:
                    raise ValidationError(
                        "Invalid --item %r: refills must be an integer" % (raw,)
                    ) from None
                if refills < 0 or str(refills) != parts[2].lstrip("+"):
                    raise ValidationError(
                        "Invalid --item %r: refills must be zero or more" % (raw,)
                    )
            items.append({
                "product_id": _parse_positive_int(parts[0], "product id", raw),
                "quantity": _parse_positive_int(parts[1], "quantity", raw),
                "refills_allowed": refills,
            })
        elif kind == "po":
            if len(parts) != 3:
                raise ValidationError(
                    "Invalid --item %r: expected PRODUCT_ID:QTY:COST" % (raw,)
                )
            if not parts[2]:
                raise ValidationError(
                    "Invalid --item %r: cost must not be empty" % (raw,)
                )
            items.append({
                "product_id": _parse_positive_int(parts[0], "product id", raw),
                "quantity": _parse_positive_int(parts[1], "quantity", raw),
                "unit_cost": parts[2],
            })
        else:  # pragma: no cover - internal misuse only
            raise ValueError("unknown item kind: %r" % (kind,))
    if not items:
        raise ValidationError("At least one --item is required")
    return items


# --------------------------------------------------------------------------
# Output helpers (tolerant of the exact dict keys the services return)
# --------------------------------------------------------------------------

def _format_value(key, value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return ""
    if (
        isinstance(value, int)
        and isinstance(key, str)
        and key.endswith("_cents")
    ):
        return "%d (%s)" % (value, format_cents(value))
    return str(value)


def _print_dict(record, indent=""):
    for key, value in record.items():
        if isinstance(value, list):
            print("%s%s:" % (indent, key))
            if not value:
                print("%s  (none)" % indent)
            for entry in value:
                if isinstance(entry, dict):
                    print("%s  - %s" % (indent, _inline_dict(entry)))
                else:
                    print("%s  - %s" % (indent, entry))
        elif isinstance(value, dict):
            print("%s%s:" % (indent, key))
            _print_dict(value, indent + "  ")
        else:
            print("%s%s: %s" % (indent, key, _format_value(key, value)))


def _inline_dict(record):
    parts = []
    for key, value in record.items():
        if isinstance(value, (list, dict)):
            continue
        parts.append("%s=%s" % (key, _format_value(key, value)))
    return " ".join(parts)


def _print_list(records):
    records = list(records or [])
    if not records:
        print("No records.")
        return
    for record in records:
        if isinstance(record, dict):
            print(_inline_dict(record))
        else:
            print(record)


def _print_result(result, success_message):
    """Print a service result of unknown shape, or a success message."""
    if isinstance(result, dict):
        _print_dict(result)
    elif isinstance(result, (list, tuple)):
        _print_list(result)
    elif result is None:
        print(success_message)
    elif isinstance(result, bool):
        print(success_message)
    elif isinstance(result, int):
        print("%s: %d" % (success_message, result))
    else:
        print(result)


# --------------------------------------------------------------------------
# Argument parser
# --------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="pharmacydesk",
        description="PharmacyDesk Pro: local-first pharmacy management.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="database path (default: $PHARMACYDESK_DB or pharmacydesk.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database if it does not exist")
    sub.add_parser("demo", help="seed fictional demo data into an empty database")

    p = sub.add_parser("dashboard", help="show key figures")
    p.add_argument("--date", "--on-date", dest="date", default=None,
                   help="date YYYY-MM-DD (default: today)")

    # settings ------------------------------------------------------------
    p = sub.add_parser("settings", help="show or change settings")
    ssub = p.add_subparsers(dest="action", required=True)
    ssub.add_parser("show", help="show current settings")
    p = ssub.add_parser("set", help="change settings")
    p.add_argument("--pharmacy-name", default=None)
    p.add_argument("--currency", default=None, help="3 uppercase letters, e.g. USD")
    p.add_argument("--tax-bp", type=_cli_int, default=None,
                   help="tax rate in basis points (100 = 1%%)")
    p.add_argument("--expiry-warn-days", type=_cli_int, default=None)

    # supplier ------------------------------------------------------------
    p = sub.add_parser("supplier", help="manage suppliers")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("add", help="add a supplier")
    p.add_argument("--name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--lead-days", type=_cli_int, default=3)
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list suppliers")
    p.add_argument("--active-only", action="store_true")

    # product -------------------------------------------------------------
    p = sub.add_parser("product", help="manage products")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("add", help="add a product")
    p.add_argument("--sku", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--price", required=True, help="decimal amount, e.g. 12.50")
    p.add_argument("--category", default="otc",
                   help="otc, prescription, controlled, vitamin, "
                        "personal_care, device, or other")
    p.add_argument("--manufacturer", default="")
    p.add_argument("--unit", default="unit")
    p.add_argument("--cost", default="0", help="decimal amount, e.g. 4.25")
    p.add_argument("--taxable", action=argparse.BooleanOptionalAction,
                   default=True, help="--taxable / --no-taxable")
    p.add_argument("--requires-prescription", action="store_true")
    p.add_argument("--controlled", action="store_true",
                   help="controlled products also require a prescription")
    p.add_argument("--reorder-point", type=_cli_int, default=0)
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list products")
    p.add_argument("--search", default=None)
    p.add_argument("--category", default=None)
    p.add_argument("--active-only", action="store_true")
    p = ssub.add_parser("show", help="show one product and its sellable stock")
    p.add_argument("id", type=_cli_int)

    # batch ---------------------------------------------------------------
    p = sub.add_parser("batch", help="manage stock batches")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("receive", help="receive stock into a batch")
    p.add_argument("--product-id", type=_cli_int, required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--expiry-date", "--expiry", dest="expiry_date", required=True,
                   help="YYYY-MM-DD")
    p.add_argument("--quantity", type=_cli_int, required=True)
    p.add_argument("--supplier-id", type=_cli_int, default=None)
    p.add_argument("--cost", default=None,
                   help="unit cost as a decimal amount (default: product cost)")
    p.add_argument("--received-date", default=None, help="YYYY-MM-DD")
    p = ssub.add_parser("list", help="list batches")
    p.add_argument("--product-id", type=_cli_int, default=None)
    p.add_argument("--status", default=None,
                   help="active, quarantined, or recalled")
    p = ssub.add_parser("quarantine", help="quarantine a batch")
    p.add_argument("id", type=_cli_int)
    p.add_argument("--reason", default="")
    p = ssub.add_parser("release", help="release a quarantined batch")
    p.add_argument("id", type=_cli_int)

    # customer ------------------------------------------------------------
    p = sub.add_parser("customer", help="manage customers")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("add", help="add a customer")
    p.add_argument("--full-name", "--name", dest="full_name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--date-of-birth", "--dob", dest="date_of_birth", default="",
                   help="YYYY-MM-DD")
    p.add_argument("--allergies", default="")
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list customers")
    p.add_argument("--search", default=None)

    # prescription --------------------------------------------------------
    p = sub.add_parser("prescription", help="manage prescriptions")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("create", help="create a prescription")
    p.add_argument("--customer-id", type=_cli_int, required=True)
    p.add_argument("--prescriber", required=True)
    p.add_argument("--issued-date", required=True, help="YYYY-MM-DD")
    p.add_argument("--valid-until", required=True, help="YYYY-MM-DD")
    p.add_argument("--item", dest="items", action="append", required=True,
                   metavar="PRODUCT_ID:QTY:REFILLS",
                   help="repeatable, e.g. --item 3:30:2")
    p.add_argument("--dosage-instructions", default="",
                   help="applied to every item")
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list prescriptions")
    p.add_argument("--customer-id", type=_cli_int, default=None)
    p.add_argument("--status", default=None)
    p = ssub.add_parser("show", help="show one prescription with its items")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("cancel", help="cancel a prescription (nothing dispensed)")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("refill", help="refill a fully dispensed prescription")
    p.add_argument("id", type=_cli_int)
    p.add_argument("--date", "--refill-date", dest="date", default=None)
    p = ssub.add_parser("expire", help="mark overdue prescriptions expired")
    p.add_argument("--date", "--on-date", dest="date", default=None)

    # sale ----------------------------------------------------------------
    p = sub.add_parser("sale", help="manage sales")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("create", help="create a sale (FEFO stock deduction)")
    p.add_argument("--item", dest="items", action="append", required=True,
                   metavar="PRODUCT_ID:QTY", help="repeatable, e.g. --item 3:2")
    p.add_argument("--customer-id", type=_cli_int, default=None)
    p.add_argument("--prescription-id", type=_cli_int, default=None)
    p.add_argument("--date", "--sale-date", dest="date", default=None)
    p.add_argument("--payment-amount", default=None,
                   help="decimal amount paid now, e.g. 20.00")
    p.add_argument("--payment-method", default="cash",
                   help="cash, card, transfer, insurance, or other")
    p.add_argument("--payment-reference", default="")
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list sales")
    p.add_argument("--status", default=None, help="completed or voided")
    p.add_argument("--from-date", default=None, help="YYYY-MM-DD")
    p.add_argument("--to-date", default=None, help="YYYY-MM-DD")
    p = ssub.add_parser("show", help="show one sale with items and payments")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("void", help="void a sale")
    p.add_argument("id", type=_cli_int)
    p.add_argument("--reason", default="")
    p.add_argument("--no-return-to-stock", action="store_true",
                   help="do not return quantities to their batches")

    # payment -------------------------------------------------------------
    p = sub.add_parser("payment", help="manage sale payments")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("add", help="record a payment for a sale")
    p.add_argument("--sale-id", type=_cli_int, required=True)
    p.add_argument("--amount", required=True, help="decimal amount, e.g. 20.00")
    p.add_argument("--method", default="cash",
                   help="cash, card, transfer, insurance, or other")
    p.add_argument("--date", "--paid-date", dest="date", default=None)
    p.add_argument("--reference", default="")
    p = ssub.add_parser("void", help="void a payment")
    p.add_argument("id", type=_cli_int)

    # purchase order ------------------------------------------------------
    p = sub.add_parser("po", help="manage purchase orders")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("create", help="create a draft purchase order")
    p.add_argument("--supplier-id", type=_cli_int, required=True)
    p.add_argument("--item", dest="items", action="append", required=True,
                   metavar="PRODUCT_ID:QTY:COST",
                   help="repeatable, e.g. --item 3:100:4.25")
    p.add_argument("--date", "--order-date", dest="date", default=None)
    p.add_argument("--expected-date", default="", help="YYYY-MM-DD")
    p.add_argument("--notes", default="")
    p = ssub.add_parser("list", help="list purchase orders")
    p.add_argument("--status", default=None)
    p = ssub.add_parser("show", help="show one purchase order with its items")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("order", help="mark a draft purchase order ordered")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("cancel", help="cancel a purchase order")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("receive", help="receive one purchase-order item")
    p.add_argument("id", type=_cli_int, nargs="?", default=None,
                   help="purchase order id")
    p.add_argument("--po-id", type=_cli_int, default=None,
                   help="purchase order id (alternative to positional)")
    p.add_argument("--product-id", type=_cli_int, required=True)
    p.add_argument("--quantity", type=_cli_int, required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--expiry-date", "--expiry", dest="expiry_date", required=True)
    p.add_argument("--received-date", default=None)

    # recall --------------------------------------------------------------
    p = sub.add_parser("recall", help="manage batch recalls")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("create", help="recall a batch")
    p.add_argument("--batch-id", type=_cli_int, required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--date", "--announced-date", dest="date", default=None)
    p = ssub.add_parser("list", help="list recalls")
    p.add_argument("--status", default=None, help="open or closed")
    p = ssub.add_parser("close", help="close a recall")
    p.add_argument("id", type=_cli_int)
    p.add_argument("--date", "--closed-date", dest="date", default=None)

    # stock count ---------------------------------------------------------
    p = sub.add_parser("count", help="manage stock counts")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("start", help="start a stock count (one draft at a time)")
    p.add_argument("--date", "--count-date", dest="date", default=None)
    p.add_argument("--notes", default="")
    p = ssub.add_parser("record", help="record a counted quantity for a batch")
    p.add_argument("id", type=_cli_int, nargs="?", default=None,
                   help="stock count id")
    p.add_argument("--count-id", type=_cli_int, default=None,
                   help="stock count id (alternative to positional)")
    p.add_argument("--batch-id", type=_cli_int, required=True)
    p.add_argument("--counted-quantity", "--quantity", dest="counted_quantity",
                   type=_cli_int, required=True)
    p = ssub.add_parser("complete", help="complete a stock count and apply variances")
    p.add_argument("id", type=_cli_int)
    p = ssub.add_parser("show", help="show one stock count with its items")
    p.add_argument("id", type=_cli_int)

    # adjust --------------------------------------------------------------
    p = sub.add_parser("adjust", help="adjust a batch quantity by a signed delta")
    p.add_argument("--batch-id", type=_cli_int, required=True)
    p.add_argument("--delta", type=_cli_int, required=True,
                   help="signed change, e.g. -3 or 5")
    p.add_argument("--reason", required=True)
    p.add_argument("--date", "--movement-date", dest="date", default=None)

    # report --------------------------------------------------------------
    p = sub.add_parser("report", help="run a report")
    ssub = p.add_subparsers(dest="action", required=True)
    p = ssub.add_parser("low-stock", help="products at or below reorder point")
    p.add_argument("--date", "--on-date", dest="date", default=None)
    p = ssub.add_parser("expiry", help="expired and expiring-soon batches")
    p.add_argument("--date", "--on-date", dest="date", default=None)
    p.add_argument("--warn-days", type=_cli_int, default=None)
    p = ssub.add_parser("sales", help="sales totals for a date range")
    p.add_argument("--from-date", required=True, help="YYYY-MM-DD")
    p.add_argument("--to-date", required=True, help="YYYY-MM-DD")
    p = ssub.add_parser("arrears", help="completed sales with a balance owed")
    p.add_argument("--date", "--on-date", dest="date", default=None)
    p = ssub.add_parser("prescriptions", help="prescription status summary")
    p.add_argument("--date", "--on-date", dest="date", default=None)
    ssub.add_parser("suppliers", help="per-supplier purchasing summary")
    p = ssub.add_parser("movements", help="stock movement totals for a date range")
    p.add_argument("--from-date", required=True, help="YYYY-MM-DD")
    p.add_argument("--to-date", required=True, help="YYYY-MM-DD")

    # export / import -----------------------------------------------------
    p = sub.add_parser("export", help="export one table as CSV")
    p.add_argument("table", help="one of: " + ", ".join(TABLES))
    p.add_argument("--out", default=None, help="write to this file instead of stdout")
    p.add_argument("--force", action="store_true",
                   help="overwrite the --out file if it already exists"
                        " (never the database file)")
    p = sub.add_parser("import", help="import one table from a CSV file")
    p.add_argument("table", help="one of: " + ", ".join(TABLES))
    p.add_argument("file", help="CSV file to read")

    # serve ---------------------------------------------------------------
    p = sub.add_parser("serve", help="serve the local web interface")
    p.add_argument("--host", default=DEFAULT_HOST)
    p.add_argument("--port", type=_cli_int, default=DEFAULT_PORT)

    return parser


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------

def _dispatch(args, store, db_path):
    command = args.command
    action = getattr(args, "action", None)

    if command == "init":
        print("Initialized database: %s" % db_path)
        return 0
    if command == "serve":
        token = os.environ.get("PHARMACYDESK_TOKEN") or None
        web_serve(store, args.host, args.port, token=token)
        return 0
    if command == "export":
        if args.table not in TABLES:
            raise ValidationError(
                "Unknown table %r; expected one of: %s"
                % (args.table, ", ".join(TABLES))
            )
        if args.out:
            out_path = os.path.realpath(args.out)
            protected = {
                os.path.realpath(db_path),
                os.path.realpath(db_path + "-wal"),
                os.path.realpath(db_path + "-shm"),
                os.path.realpath(db_path + "-journal"),
            }
            if out_path in protected or (
                    os.path.exists(args.out) and os.path.exists(db_path)
                    and os.path.samefile(args.out, db_path)):
                raise ValidationError(
                    "refusing to export over the database file")
            if os.path.exists(args.out) and not args.force:
                raise ValidationError(
                    "%s already exists; pass --force to overwrite it"
                    % args.out)
        text = export_csv(store, args.table)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            print("Exported %s to %s" % (args.table, args.out))
        else:
            sys.stdout.write(text)
            if text and not text.endswith("\n"):
                sys.stdout.write("\n")
        return 0
    if command == "import":
        if args.table not in TABLES:
            raise ValidationError(
                "Unknown table %r; expected one of: %s"
                % (args.table, ", ".join(TABLES))
            )
        if os.path.getsize(args.file) > MAX_IMPORT_BYTES:
            raise ValidationError("CSV input exceeds the 10 MB limit")
        with open(args.file, "r", encoding="utf-8", newline="") as handle:
            text = handle.read(MAX_IMPORT_BYTES + 1)
        count = import_csv(store, args.table, text)
        print("Imported %s rows into %s." % (count, args.table))
        return 0

    if command == "dashboard":
        _print_dict(Reports(store).dashboard(on_date=args.date))
        return 0
    if command == "report":
        reports = Reports(store)
        if action == "low-stock":
            _print_list(reports.low_stock(on_date=args.date))
        elif action == "expiry":
            _print_list(reports.expiry_report(on_date=args.date,
                                              warn_days=args.warn_days))
        elif action == "sales":
            _print_result(reports.sales_report(args.from_date, args.to_date),
                          "Sales report")
        elif action == "arrears":
            _print_list(reports.arrears(on_date=args.date))
        elif action == "prescriptions":
            _print_result(reports.prescription_report(on_date=args.date),
                          "Prescription report")
        elif action == "suppliers":
            _print_list(reports.supplier_report())
        elif action == "movements":
            _print_result(reports.movement_report(args.from_date, args.to_date),
                          "Movement report")
        return 0

    service = PharmacyService(store)

    if command == "demo":
        print("Demo data seeded:")
        _print_result(service.seed_demo(), "Demo data seeded")
    elif command == "settings":
        if action == "show":
            _print_dict(service.get_settings())
        else:
            _print_result(
                service.update_settings(
                    pharmacy_name=args.pharmacy_name,
                    currency=args.currency,
                    tax_bp=args.tax_bp,
                    expiry_warn_days=args.expiry_warn_days,
                ),
                "Settings updated",
            )
    elif command == "supplier":
        if action == "add":
            _print_result(
                service.add_supplier(args.name, email=args.email,
                                     phone=args.phone, lead_days=args.lead_days,
                                     notes=args.notes),
                "Supplier added",
            )
        else:
            _print_list(service.list_suppliers(active_only=args.active_only))
    elif command == "product":
        if action == "add":
            _print_result(
                service.add_product(
                    args.sku, args.name, args.price, category=args.category,
                    manufacturer=args.manufacturer, unit=args.unit,
                    cost=args.cost, taxable=args.taxable,
                    requires_prescription=args.requires_prescription,
                    controlled=args.controlled,
                    reorder_point=args.reorder_point, notes=args.notes,
                ),
                "Product added",
            )
        elif action == "list":
            _print_list(service.list_products(search=args.search,
                                              category=args.category,
                                              active_only=args.active_only))
        else:
            product = dict(service.get_product(args.id))
            product["stock_on_hand"] = service.stock_on_hand(args.id)
            _print_dict(product)
    elif command == "batch":
        if action == "receive":
            _print_result(
                service.receive_batch(
                    args.product_id, args.lot, args.expiry_date, args.quantity,
                    supplier_id=args.supplier_id, cost=args.cost,
                    received_date=args.received_date,
                ),
                "Batch received",
            )
        elif action == "list":
            _print_list(service.list_batches(product_id=args.product_id,
                                             status=args.status))
        elif action == "quarantine":
            _print_result(service.quarantine_batch(args.id, reason=args.reason),
                          "Batch quarantined")
        else:
            _print_result(service.release_batch(args.id), "Batch released")
    elif command == "customer":
        if action == "add":
            _print_result(
                service.add_customer(
                    args.full_name, email=args.email, phone=args.phone,
                    date_of_birth=args.date_of_birth, allergies=args.allergies,
                    notes=args.notes,
                ),
                "Customer added",
            )
        else:
            _print_list(service.list_customers(search=args.search))
    elif command == "prescription":
        if action == "create":
            items = parse_items(args.items, "prescription")
            for item in items:
                item["dosage_instructions"] = args.dosage_instructions
            _print_result(
                service.create_prescription(
                    args.customer_id, args.prescriber, args.issued_date,
                    args.valid_until, items, notes=args.notes,
                ),
                "Prescription created",
            )
        elif action == "list":
            _print_list(service.list_prescriptions(customer_id=args.customer_id,
                                                   status=args.status))
        elif action == "show":
            _print_result(service.get_prescription(args.id), "Prescription")
        elif action == "cancel":
            _print_result(service.cancel_prescription(args.id),
                          "Prescription cancelled")
        elif action == "refill":
            _print_result(
                service.refill_prescription(args.id, refill_date=args.date),
                "Prescription refilled",
            )
        else:  # expire
            count = service.expire_prescriptions(on_date=args.date)
            print("Expired prescriptions: %s" % count)
    elif command == "sale":
        if action == "create":
            payment = None
            if args.payment_amount is not None:
                payment = {
                    "amount": args.payment_amount,
                    "method": args.payment_method,
                    "reference": args.payment_reference,
                }
            _print_result(
                service.create_sale(
                    parse_items(args.items, "sale"),
                    customer_id=args.customer_id,
                    prescription_id=args.prescription_id,
                    sale_date=args.date,
                    payment=payment,
                    notes=args.notes,
                ),
                "Sale created",
            )
        elif action == "list":
            _print_list(service.list_sales(status=args.status,
                                           from_date=args.from_date,
                                           to_date=args.to_date))
        elif action == "show":
            sale = dict(service.get_sale(args.id))
            if "balance_cents" not in sale:
                sale["balance_cents"] = service.sale_balance_cents(args.id)
            _print_dict(sale)
        else:  # void
            _print_result(
                service.void_sale(
                    args.id, reason=args.reason,
                    return_to_stock=not args.no_return_to_stock,
                ),
                "Sale voided",
            )
    elif command == "payment":
        if action == "add":
            _print_result(
                service.add_payment(
                    args.sale_id, args.amount, method=args.method,
                    paid_date=args.date, reference=args.reference,
                ),
                "Payment recorded",
            )
        else:
            _print_result(service.void_payment(args.id), "Payment voided")
    elif command == "po":
        if action == "create":
            _print_result(
                service.create_po(
                    args.supplier_id, parse_items(args.items, "po"),
                    order_date=args.date, expected_date=args.expected_date,
                    notes=args.notes,
                ),
                "Purchase order created",
            )
        elif action == "list":
            _print_list(service.list_pos(status=args.status))
        elif action == "show":
            _print_result(service.get_po(args.id), "Purchase order")
        elif action == "order":
            _print_result(service.order_po(args.id), "Purchase order ordered")
        elif action == "cancel":
            _print_result(service.cancel_po(args.id), "Purchase order cancelled")
        else:  # receive
            po_id = args.po_id if args.po_id is not None else args.id
            if po_id is None:
                raise ValidationError("purchase order id is required")
            _print_result(
                service.receive_po_item(
                    po_id, args.product_id, args.quantity, args.lot,
                    args.expiry_date, received_date=args.received_date,
                ),
                "Purchase order item received",
            )
    elif command == "recall":
        if action == "create":
            _print_result(
                service.create_recall(args.batch_id, args.reason,
                                      announced_date=args.date),
                "Recall created",
            )
        elif action == "list":
            _print_list(service.list_recalls(status=args.status))
        else:
            _print_result(service.close_recall(args.id, closed_date=args.date),
                          "Recall closed")
    elif command == "count":
        if action == "start":
            _print_result(
                service.start_count(count_date=args.date, notes=args.notes),
                "Stock count started",
            )
        elif action == "record":
            count_id = args.count_id if args.count_id is not None else args.id
            if count_id is None:
                raise ValidationError("stock count id is required")
            _print_result(
                service.record_count(count_id, args.batch_id,
                                     args.counted_quantity),
                "Count recorded",
            )
        elif action == "complete":
            _print_result(service.complete_count(args.id),
                          "Stock count completed")
        else:
            _print_result(service.get_count(args.id), "Stock count")
    elif command == "adjust":
        _print_result(
            service.adjust_stock(args.batch_id, args.delta, args.reason,
                                 movement_date=args.date),
            "Stock adjusted",
        )
    return 0


def main(argv=None):
    """Run the CLI. Returns 0 on success and 1 on a handled error."""
    args = build_parser().parse_args(argv)
    db_path = args.db or os.environ.get("PHARMACYDESK_DB") or DEFAULT_DB
    store = None
    try:
        store = Store(db_path)
        return _dispatch(args, store, db_path)
    except PharmacyDeskError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except (sqlite3.Error, OverflowError) as exc:
        print("Error: database error: %s" % exc, file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        # ValueError covers the web layer refusing an unsafe bind and bad
        # numeric input; OSError covers unreadable import/export files.
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if store is not None:
            store.close()
