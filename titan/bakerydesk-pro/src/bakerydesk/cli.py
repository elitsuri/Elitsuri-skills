"""Command-line interface for BakeryDesk Pro.

Money arguments are integer cents, gross (VAT included) unless
stated: ``--sale-price-cents 2400`` means a 24.00 NIS shelf price.
Ingredient quantities are decimals in the ingredient's unit
(``--stock 12.5``). Dates are ``YYYY-MM-DD``; datetimes accept
``"YYYY-MM-DD HH:MM"``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from . import reports
from .domain import (
    CAKE_SIZES,
    CAKE_TRANSITIONS,
    CUSTOMER_KINDS,
    FULFILLMENT_KINDS,
    INGREDIENT_UNITS,
    MOVEMENT_KINDS,
    PAYMENT_KINDS,
    PAYMENT_METHODS,
    PRODUCT_CATEGORIES,
    PRODUCTION_TRANSITIONS,
    SHIFT_STATUSES,
    STAFF_ROLES,
    STATION_KINDS,
    WASTE_KINDS,
    WHOLESALE_TIERS,
)
from .errors import BakeryError
from .io_csv import export_csv, export_snapshot, import_csv, import_snapshot
from .services import BakeryService
from .store import TABLES, Store
from .web import DEFAULT_PORT, fmt_cents, serve

__all__ = ["build_parser", "fmt_cents", "main"]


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


def _parse_line(text: str) -> dict:
    """``product_id:qty[:unit_price_cents[:discount_percent]]``."""
    parts = [part.strip() for part in text.split(":")]
    if not 2 <= len(parts) <= 4:
        raise BakeryError(
            "Line must be product_id:qty[:unit_price_cents"
            f"[:discount_percent]], got {text!r}.")
    try:
        line = {"product_id": int(parts[0]), "qty": int(parts[1])}
        if len(parts) >= 3 and parts[2]:
            line["unit_price_cents"] = int(parts[2])
        if len(parts) >= 4 and parts[3]:
            line["discount_percent"] = int(parts[3])
    except ValueError:
        raise BakeryError(
            f"Line values must be integers: {text!r}.") from None
    return line


def _parse_line_json(text: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise BakeryError(
            f"--line-json must be a JSON object, got {text!r}.") from None
    if not isinstance(value, dict):
        raise BakeryError(
            f"--line-json must be a JSON object, got {text!r}.")
    return value


def _read_file(path: str, encoding: str = "utf-8") -> str:
    try:
        with open(path, encoding=encoding) as handle:
            return handle.read()
    except OSError as exc:
        raise BakeryError(
            f"Cannot read {path}: {exc.strerror or exc}.") from None
    except UnicodeDecodeError:
        raise BakeryError(
            f"Cannot read {path}: not valid {encoding} text.") from None


def _write_output(text: str, out_path) -> None:
    if out_path:
        try:
            with open(out_path, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise BakeryError(
                f"Cannot write {out_path}: {exc.strerror or exc}.") from None
        print(f"Wrote {out_path}")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bakerydesk",
        description="BakeryDesk Pro - local bakery / pastry-shop "
                    "management. Money is integer cents, gross "
                    "(VAT included).")
    parser.add_argument("--db", default="bakerydesk.db",
                        help="SQLite database file (default bakerydesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Seed fictional demo data into an empty database")
    dash = sub.add_parser("dashboard", help="Show headline numbers")
    dash.add_argument("--date")

    serve_cmd = sub.add_parser("serve", help="Start the local web dashboard")
    serve_cmd.add_argument("--host", default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve_cmd.add_argument("--token", default=None)

    setting = sub.add_parser("setting", help="Get or set a setting")
    setting.add_argument("key")
    setting.add_argument("value", nargs="?")

    # Ingredients ------------------------------------------------------
    ing_add = sub.add_parser("ingredient-add")
    ing_add.add_argument("--name", required=True)
    ing_add.add_argument("--unit", choices=INGREDIENT_UNITS, default="kg")
    ing_add.add_argument("--supplier", default="")
    ing_add.add_argument("--cost-per-unit-cents", type=int, default=0)
    ing_add.add_argument("--stock", default="0")
    ing_add.add_argument("--low-stock", default="0")
    ing_add.add_argument("--expiry-date")
    ing_list = sub.add_parser("ingredient-list")
    ing_list.add_argument("--low-stock", action="store_true")
    ing_list.add_argument("--search", default="")
    ing_show = sub.add_parser("ingredient-show")
    ing_show.add_argument("id", type=int)
    ing_cost = sub.add_parser(
        "ingredient-cost",
        help="Change ingredient cost and show repricing impact")
    ing_cost.add_argument("id", type=int)
    ing_cost.add_argument("--cost-per-unit-cents", type=int, required=True)
    receive = sub.add_parser("stock-receive")
    receive.add_argument("id", type=int)
    receive.add_argument("--qty", required=True)
    receive.add_argument("--reason", default="delivery")
    receive.add_argument("--expiry-date")
    receive.add_argument("--cost-per-unit-cents", type=int)
    adjust = sub.add_parser("stock-adjust")
    adjust.add_argument("id", type=int)
    adjust.add_argument("--delta", required=True,
                        help="Signed decimal, e.g. -1.5")
    adjust.add_argument("--kind", choices=MOVEMENT_KINDS,
                        default="adjustment")
    adjust.add_argument("--reason", default="")
    moves = sub.add_parser("stock-movements")
    moves.add_argument("--ingredient-id", type=int)
    moves.add_argument("--limit", type=int, default=200)
    expiry = sub.add_parser("expiry-alerts")
    expiry.add_argument("--within-days", type=int, default=7)
    expiry.add_argument("--date")

    # Products / recipes ----------------------------------------------
    prod_add = sub.add_parser("product-add")
    prod_add.add_argument("--name", required=True)
    prod_add.add_argument("--category", choices=PRODUCT_CATEGORIES,
                          default="pastry")
    prod_add.add_argument("--description", default="")
    prod_add.add_argument("--yield-qty", type=int, default=1)
    prod_add.add_argument("--allergens", default="")
    prod_add.add_argument("--shelf-life-hours", type=int, default=24)
    prod_add.add_argument("--sale-price-cents", type=int, default=0)
    prod_list = sub.add_parser("product-list")
    prod_list.add_argument("--category", choices=PRODUCT_CATEGORIES)
    prod_list.add_argument("--search", default="")
    prod_show = sub.add_parser("product-show")
    prod_show.add_argument("id", type=int)
    prod_price = sub.add_parser("product-price")
    prod_price.add_argument("id", type=int)
    prod_price.add_argument("--sale-price-cents", type=int, required=True)
    recipe_set = sub.add_parser("recipe-set")
    recipe_set.add_argument("--product-id", type=int, required=True)
    recipe_set.add_argument("--ingredient-id", type=int, required=True)
    recipe_set.add_argument("--qty-per-batch", required=True)
    recipe_list = sub.add_parser("recipe-list")
    recipe_list.add_argument("product_id", type=int)
    recipe_remove = sub.add_parser("recipe-remove")
    recipe_remove.add_argument("--product-id", type=int, required=True)
    recipe_remove.add_argument("--ingredient-id", type=int, required=True)
    reprice = sub.add_parser(
        "reprice", help="Suggest/apply prices at a food-cost target")
    reprice.add_argument("--target-percent", type=int)
    reprice.add_argument("--apply", action="store_true")

    # Stations / production -------------------------------------------
    station_add = sub.add_parser("station-add")
    station_add.add_argument("--name", required=True)
    station_add.add_argument("--kind", choices=STATION_KINDS, default="oven")
    station_add.add_argument("--capacity-qty", type=int, default=0)
    station_add.add_argument("--notes", default="")
    sub.add_parser("station-list")
    station_avail = sub.add_parser("station-availability")
    station_avail.add_argument("id", type=int)
    station_avail.add_argument("--start", required=True)
    station_avail.add_argument("--end", required=True)

    plan = sub.add_parser("production-plan")
    plan.add_argument("--product-id", type=int, required=True)
    plan.add_argument("--batches", type=int, required=True)
    plan.add_argument("--start", required=True)
    plan.add_argument("--end", required=True)
    plan.add_argument("--station-id", type=int)
    plan.add_argument("--notes", default="")
    plan.add_argument("--allow-shortage", action="store_true")
    prod_list_cmd = sub.add_parser("production-list")
    prod_list_cmd.add_argument("--status",
                               choices=tuple(PRODUCTION_TRANSITIONS))
    prod_list_cmd.add_argument("--date-from")
    prod_list_cmd.add_argument("--date-to")
    prod_start = sub.add_parser("production-start")
    prod_start.add_argument("id", type=int)
    prod_start.add_argument("--allow-expired-ingredients",
                            action="store_true",
                            help="Start even if an ingredient expired")
    prod_cancel = sub.add_parser("production-cancel")
    prod_cancel.add_argument("id", type=int)
    complete = sub.add_parser("production-complete")
    complete.add_argument("id", type=int)
    complete.add_argument("--produced-qty", type=int)
    complete.add_argument("--completed-at")
    requirements = sub.add_parser("production-requirements")
    requirements.add_argument("--product-id", type=int, required=True)
    requirements.add_argument("--batches", type=int, required=True)
    sheet = sub.add_parser("production-sheet")
    sheet.add_argument("--date")
    shopping = sub.add_parser("shopping-list")
    shopping.add_argument("--date-from")
    shopping.add_argument("--date-to")

    finished = sub.add_parser("finished-stock")
    finished.add_argument("--product-id", type=int)
    waste_add = sub.add_parser("waste-add")
    waste_add.add_argument("--product-id", type=int, required=True)
    waste_add.add_argument("--qty", type=int, required=True)
    waste_add.add_argument("--kind", choices=WASTE_KINDS, default="unsold")
    waste_add.add_argument("--production-id", type=int)
    waste_add.add_argument("--date")
    waste_add.add_argument("--notes", default="")
    sub.add_parser("waste-expire", help="Write off expired finished goods")
    waste_rep = sub.add_parser("waste-report")
    waste_rep.add_argument("--date-from")
    waste_rep.add_argument("--date-to")

    # Customers / cake orders -----------------------------------------
    cust_add = sub.add_parser("customer-add")
    cust_add.add_argument("--name", required=True)
    cust_add.add_argument("--kind", choices=CUSTOMER_KINDS, default="retail")
    cust_add.add_argument("--tier", choices=tuple(WHOLESALE_TIERS), default="")
    cust_add.add_argument("--phone", default="")
    cust_add.add_argument("--email", default="")
    cust_add.add_argument("--address", default="")
    cust_add.add_argument("--discount-percent", type=int)
    cust_add.add_argument("--credit-limit-cents", type=int, default=0)
    cust_list = sub.add_parser("customer-list")
    cust_list.add_argument("--kind", choices=CUSTOMER_KINDS)
    cust_list.add_argument("--search", default="")
    cust_show = sub.add_parser("customer-show")
    cust_show.add_argument("id", type=int)
    statement = sub.add_parser("customer-statement")
    statement.add_argument("id", type=int)

    cake_add = sub.add_parser("cake-add")
    cake_add.add_argument("--customer-id", type=int, required=True)
    cake_add.add_argument("--pickup-at", required=True)
    cake_add.add_argument("--product-id", type=int)
    cake_add.add_argument("--title", default="")
    cake_add.add_argument("--flavor", default="")
    cake_add.add_argument("--size", choices=CAKE_SIZES, default="medium")
    cake_add.add_argument("--inscription", default="")
    cake_add.add_argument("--qty", type=int, default=1)
    cake_add.add_argument("--unit-price-cents", type=int)
    cake_add.add_argument("--discount-percent", type=int)
    cake_add.add_argument("--extras-cents", type=int, default=0)
    cake_add.add_argument("--deposit-percent", type=int)
    cake_add.add_argument("--fulfillment", choices=FULFILLMENT_KINDS,
                          default="pickup")
    cake_add.add_argument("--delivery-address", default="")
    cake_add.add_argument("--notes", default="")
    cake_list = sub.add_parser("cake-list")
    cake_list.add_argument("--status", choices=tuple(CAKE_TRANSITIONS))
    cake_list.add_argument("--customer-id", type=int)
    cake_show = sub.add_parser("cake-show")
    cake_show.add_argument("id", type=int)
    cake_move = sub.add_parser("cake-transition")
    cake_move.add_argument("id", type=int)
    cake_move.add_argument("status", choices=tuple(CAKE_TRANSITIONS))
    cake_move.add_argument("--deposit-cents", type=int)
    cake_move.add_argument("--method", choices=PAYMENT_METHODS,
                           default="cash")
    cake_pay = sub.add_parser("cake-pay")
    cake_pay.add_argument("id", type=int)
    cake_pay.add_argument("--amount-cents", type=int, required=True)
    cake_pay.add_argument("--kind", choices=PAYMENT_KINDS, default="payment")
    cake_pay.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    cake_pay.add_argument("--paid-on")
    cake_cancel = sub.add_parser("cake-cancel")
    cake_cancel.add_argument("id", type=int)
    cake_cancel.add_argument("--date")

    # Sales / invoices --------------------------------------------------
    def _line_args(cmd):
        cmd.add_argument("--line", action="append", default=[],
                         help="product_id:qty[:unit_price_cents"
                              "[:discount_percent]] (repeatable)")
        cmd.add_argument("--line-json", action="append", default=[],
                         help="One line as a JSON object (repeatable)")

    sale_add = sub.add_parser("sale-add")
    sale_add.add_argument("--customer-id", type=int)
    sale_add.add_argument("--sold-on")
    sale_add.add_argument("--paid-cents", type=int)
    sale_add.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    sale_add.add_argument("--notes", default="")
    sale_add.add_argument("--allow-expired", action="store_true",
                          help="Allow selling expired finished batches")
    _line_args(sale_add)
    sale_list = sub.add_parser("sale-list")
    sale_list.add_argument("--customer-id", type=int)
    sale_list.add_argument("--date-from")
    sale_list.add_argument("--date-to")
    sale_show = sub.add_parser("sale-show")
    sale_show.add_argument("id", type=int)
    sale_pay = sub.add_parser("sale-pay")
    sale_pay.add_argument("id", type=int)
    sale_pay.add_argument("--amount-cents", type=int, required=True)
    sale_pay.add_argument("--kind", choices=PAYMENT_KINDS, default="payment")
    sale_pay.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    sale_pay.add_argument("--paid-on")
    sale_void = sub.add_parser("sale-void")
    sale_void.add_argument("id", type=int)

    inv_add = sub.add_parser("invoice-add")
    inv_add.add_argument("--customer-id", type=int, required=True)
    inv_add.add_argument("--issued-on")
    inv_add.add_argument("--due-on")
    inv_add.add_argument("--due-days", type=int, default=30)
    inv_add.add_argument("--notes", default="")
    inv_add.add_argument("--allow-expired", action="store_true",
                         help="Allow invoicing expired finished batches")
    _line_args(inv_add)
    inv_list = sub.add_parser("invoice-list")
    inv_list.add_argument("--customer-id", type=int)
    inv_list.add_argument("--status", choices=("open", "paid", "void"))
    inv_show = sub.add_parser("invoice-show")
    inv_show.add_argument("id", type=int)
    inv_pay = sub.add_parser("invoice-pay")
    inv_pay.add_argument("id", type=int)
    inv_pay.add_argument("--amount-cents", type=int, required=True)
    inv_pay.add_argument("--kind", choices=PAYMENT_KINDS, default="payment")
    inv_pay.add_argument("--method", choices=PAYMENT_METHODS,
                         default="bank_transfer")
    inv_pay.add_argument("--paid-on")
    inv_void = sub.add_parser("invoice-void")
    inv_void.add_argument("id", type=int)

    # Staff -------------------------------------------------------------
    staff_add = sub.add_parser("staff-add")
    staff_add.add_argument("--name", required=True)
    staff_add.add_argument("--role", choices=STAFF_ROLES, default="baker")
    staff_add.add_argument("--phone", default="")
    staff_add.add_argument("--email", default="")
    staff_add.add_argument("--hourly-rate-cents", type=int, default=0)
    sub.add_parser("staff-list")
    shift_add = sub.add_parser("shift-add")
    shift_add.add_argument("--staff-id", type=int, required=True)
    shift_add.add_argument("--start", required=True)
    shift_add.add_argument("--end", required=True)
    shift_add.add_argument("--station-id", type=int)
    shift_add.add_argument("--role", choices=STAFF_ROLES)
    shift_list = sub.add_parser("shift-list")
    shift_list.add_argument("--staff-id", type=int)
    shift_list.add_argument("--date-from")
    shift_list.add_argument("--date-to")
    shift_status = sub.add_parser("shift-status")
    shift_status.add_argument("id", type=int)
    shift_status.add_argument("status", choices=SHIFT_STATUSES)

    # Reports -----------------------------------------------------------
    best = sub.add_parser("best-sellers")
    best.add_argument("--date-from")
    best.add_argument("--date-to")
    best.add_argument("--limit", type=int, default=20)
    revenue = sub.add_parser("revenue-report")
    revenue.add_argument("--date-from")
    revenue.add_argument("--date-to")
    sub.add_parser("revenue-by-month")
    arrears = sub.add_parser("arrears")
    arrears.add_argument("--date")
    food_cost = sub.add_parser("food-cost-report")
    food_cost.add_argument("--target-percent", type=int)
    hours = sub.add_parser("staff-hours")
    hours.add_argument("--date-from")
    hours.add_argument("--date-to")

    # Import / export ---------------------------------------------------
    export_cmd = sub.add_parser("export-csv")
    export_cmd.add_argument("table", choices=TABLES)
    export_cmd.add_argument("--out")
    import_cmd = sub.add_parser("import-csv")
    import_cmd.add_argument("table", choices=TABLES)
    import_cmd.add_argument("path")
    snapshot_out = sub.add_parser("export-snapshot")
    snapshot_out.add_argument("--out")
    snapshot_in = sub.add_parser("import-snapshot")
    snapshot_in.add_argument("path")
    return parser


def _lines(args) -> list[dict]:
    lines = [_parse_line(text) for text in args.line]
    lines.extend(_parse_line_json(text) for text in args.line_json)
    return lines


def run(service: BakeryService, args) -> int:
    command = args.command
    if command == "demo":
        print_value(service.seed_demo())
    elif command == "dashboard":
        print_value(reports.dashboard(service, on_date=args.date))
    elif command == "serve":
        return serve(service, host=args.host, port=args.port,
                     token=args.token)
    elif command == "setting":
        if args.value is None:
            print(service.get_setting(args.key))
        else:
            print_value(service.set_setting(args.key, args.value))
    elif command == "ingredient-add":
        print_value(service.add_ingredient(
            args.name, unit=args.unit, supplier=args.supplier,
            cost_per_unit_cents=args.cost_per_unit_cents,
            stock=args.stock, low_stock=args.low_stock,
            expiry_date=args.expiry_date))
    elif command == "ingredient-list":
        print_rows(service.list_ingredients(
            low_stock_only=args.low_stock, search=args.search))
    elif command == "ingredient-show":
        print_value(service.get_ingredient(args.id))
    elif command == "ingredient-cost":
        print_value(service.update_ingredient_cost(
            args.id, args.cost_per_unit_cents))
    elif command == "stock-receive":
        print_value(service.receive_stock(
            args.id, args.qty, reason=args.reason,
            expiry_date=args.expiry_date,
            cost_per_unit_cents=args.cost_per_unit_cents))
    elif command == "stock-adjust":
        print_value(service.adjust_stock(
            args.id, args.delta, kind=args.kind, reason=args.reason))
    elif command == "stock-movements":
        print_rows(service.list_stock_movements(
            ingredient_id=args.ingredient_id, limit=args.limit))
    elif command == "expiry-alerts":
        print_value(reports.expiry_report(
            service, within_days=args.within_days, on_date=args.date))
    elif command == "product-add":
        print_value(service.add_product(
            args.name, category=args.category,
            description=args.description, yield_qty=args.yield_qty,
            allergens=args.allergens,
            shelf_life_hours=args.shelf_life_hours,
            sale_price_cents=args.sale_price_cents))
    elif command == "product-list":
        print_rows(service.list_products(category=args.category,
                                         search=args.search))
    elif command == "product-show":
        print_value(service.get_product(args.id))
        print_rows(service.list_recipe(args.id), empty="No recipe lines.")
    elif command == "product-price":
        print_value(service.update_product(
            args.id, sale_price_cents=args.sale_price_cents))
    elif command == "recipe-set":
        print_value(service.set_recipe_line(
            args.product_id, args.ingredient_id, args.qty_per_batch))
    elif command == "recipe-list":
        print_rows(service.list_recipe(args.product_id))
    elif command == "recipe-remove":
        print_value(service.remove_recipe_line(
            args.product_id, args.ingredient_id))
    elif command == "reprice":
        print_rows(service.reprice_products(
            target_food_cost_percent=args.target_percent,
            apply=args.apply))
    elif command == "station-add":
        print_value(service.add_station(
            args.name, kind=args.kind, capacity_qty=args.capacity_qty,
            notes=args.notes))
    elif command == "station-list":
        print_rows(service.list_stations())
    elif command == "station-availability":
        print_value(service.station_availability(
            args.id, args.start, args.end))
    elif command == "production-plan":
        print_value(service.create_production_order(
            args.product_id, args.batches, args.start, args.end,
            station_id=args.station_id, notes=args.notes,
            allow_shortage=args.allow_shortage))
    elif command == "production-list":
        print_rows(service.list_production_orders(
            status=args.status, date_from=args.date_from,
            date_to=args.date_to))
    elif command == "production-start":
        print_value(service.start_production(
            args.id,
            allow_expired_ingredients=args.allow_expired_ingredients))
    elif command == "production-complete":
        print_value(service.complete_production(
            args.id, produced_qty=args.produced_qty,
            completed_at=args.completed_at))
    elif command == "production-cancel":
        print_value(service.cancel_production(args.id))
    elif command == "production-requirements":
        print_rows(service.production_requirements(
            args.product_id, args.batches))
    elif command == "production-sheet":
        print_value(reports.daily_production_sheet(service,
                                                   on_date=args.date))
    elif command == "shopping-list":
        print_rows(service.shopping_list(date_from=args.date_from,
                                         date_to=args.date_to))
    elif command == "finished-stock":
        print_rows(service.finished_stock(product_id=args.product_id))
    elif command == "waste-add":
        print_value(service.record_waste(
            args.product_id, args.qty, kind=args.kind,
            production_id=args.production_id, recorded_on=args.date,
            notes=args.notes))
    elif command == "waste-expire":
        print_value(service.expire_finished_goods())
    elif command == "waste-report":
        print_value(reports.waste_report(
            service, date_from=args.date_from, date_to=args.date_to))
    elif command == "customer-add":
        print_value(service.add_customer(
            args.name, kind=args.kind, tier=args.tier, phone=args.phone,
            email=args.email, address=args.address,
            discount_percent=args.discount_percent,
            credit_limit_cents=args.credit_limit_cents))
    elif command == "customer-list":
        print_rows(service.list_customers(kind=args.kind,
                                          search=args.search))
    elif command == "customer-show":
        print_value(service.get_customer(args.id))
    elif command == "customer-statement":
        print_value(reports.customer_statement(service, args.id))
    elif command == "cake-add":
        print_value(service.create_cake_order(
            args.customer_id, args.pickup_at, product_id=args.product_id,
            title=args.title, flavor=args.flavor, size=args.size,
            inscription=args.inscription, qty=args.qty,
            unit_price_cents=args.unit_price_cents,
            discount_percent=args.discount_percent,
            extras_cents=args.extras_cents,
            deposit_percent=args.deposit_percent,
            fulfillment=args.fulfillment,
            delivery_address=args.delivery_address, notes=args.notes))
    elif command == "cake-list":
        print_rows(service.list_cake_orders(
            status=args.status, customer_id=args.customer_id))
    elif command == "cake-show":
        print_value(service.get_cake_order(args.id))
    elif command == "cake-transition":
        print_value(service.transition_cake_order(
            args.id, args.status, deposit_cents=args.deposit_cents,
            method=args.method))
    elif command == "cake-pay":
        print_value(service.record_cake_payment(
            args.id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on))
    elif command == "cake-cancel":
        print_value(service.cancel_cake_order(args.id, on_date=args.date))
    elif command == "sale-add":
        print_value(service.create_sale(
            _lines(args), customer_id=args.customer_id,
            sold_on=args.sold_on, paid_cents=args.paid_cents,
            method=args.method, notes=args.notes,
            allow_expired=args.allow_expired))
    elif command == "sale-list":
        print_rows(service.list_sales(
            customer_id=args.customer_id, date_from=args.date_from,
            date_to=args.date_to))
    elif command == "sale-show":
        print_value(service.get_sale(args.id))
    elif command == "sale-pay":
        print_value(service.record_sale_payment(
            args.id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on))
    elif command == "sale-void":
        print_value(service.void_sale(args.id))
    elif command == "invoice-add":
        print_value(service.create_invoice(
            args.customer_id, _lines(args), issued_on=args.issued_on,
            due_on=args.due_on, due_days=args.due_days, notes=args.notes,
            allow_expired=args.allow_expired))
    elif command == "invoice-list":
        print_rows(service.list_invoices(customer_id=args.customer_id,
                                         status=args.status))
    elif command == "invoice-show":
        print_value(service.get_invoice(args.id))
    elif command == "invoice-pay":
        print_value(service.record_invoice_payment(
            args.id, args.amount_cents, kind=args.kind,
            method=args.method, paid_on=args.paid_on))
    elif command == "invoice-void":
        print_value(service.void_invoice(args.id))
    elif command == "staff-add":
        print_value(service.add_staff(
            args.name, role=args.role, phone=args.phone, email=args.email,
            hourly_rate_cents=args.hourly_rate_cents))
    elif command == "staff-list":
        print_rows(service.list_staff())
    elif command == "shift-add":
        print_value(service.assign_shift(
            args.staff_id, args.start, args.end,
            station_id=args.station_id, role=args.role))
    elif command == "shift-list":
        print_rows(service.list_shifts(
            staff_id=args.staff_id, date_from=args.date_from,
            date_to=args.date_to))
    elif command == "shift-status":
        print_value(service.update_shift_status(args.id, args.status))
    elif command == "best-sellers":
        print_rows(reports.best_sellers(
            service, date_from=args.date_from, date_to=args.date_to,
            limit=args.limit))
    elif command == "revenue-report":
        print_value(reports.revenue_vat_split(
            service, date_from=args.date_from, date_to=args.date_to))
    elif command == "revenue-by-month":
        print_rows(reports.revenue_by_month(service))
    elif command == "arrears":
        print_value(reports.arrears_aging(service, on_date=args.date))
    elif command == "food-cost-report":
        print_rows(reports.food_cost_report(
            service, target_percent=args.target_percent))
    elif command == "staff-hours":
        print_rows(reports.staff_hours(
            service, date_from=args.date_from, date_to=args.date_to))
    elif command == "export-csv":
        _write_output(export_csv(service.store, args.table), args.out)
    elif command == "import-csv":
        print_value(import_csv(service.store, args.table,
                               _read_file(args.path)))
    elif command == "export-snapshot":
        _write_output(export_snapshot(service.store), args.out)
    elif command == "import-snapshot":
        print_value(import_snapshot(service.store, _read_file(args.path)))
    else:  # pragma: no cover - argparse restricts commands
        raise BakeryError(f"Unknown command: {command}")
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = None
    try:
        store = Store(args.db)
        return run(BakeryService(store), args)
    except BakeryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
    except (sqlite3.Error, OSError, OverflowError) as exc:
        # Directory as --db, corrupt database file, unwritable path,
        # out-of-range numbers: a clean error, never a traceback.
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()
