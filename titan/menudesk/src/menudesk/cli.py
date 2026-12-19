"""Command-line interface for MenuDesk.

Usage: ``menudesk [--db PATH] <command> ...`` -- the global ``--db``
option comes before the subcommand. Money arguments are decimal text
(e.g. ``38.50``); sale prices are before VAT unless ``--price-incl-vat``
is used.
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal

from . import __version__
from .domain import (Dish, Ingredient, money, percent1, price_ex_vat,
                     validate_price, validate_waste)
from .errors import MenuDeskError
from .io_csv import export_csv, import_csv
from .reports import (SORTS, alerts, dashboard, format_alerts,
                      format_dashboard, format_report, menu_report)
from .services import change_ingredient_price, format_price_change, seed_demo
from .store import Store


def _pct(value) -> str:
    return f"{percent1(value)}%" if value is not None else "n/a"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="menudesk",
        description="MenuDesk: dish costing for restaurants and cafes "
                    "(local, standard library only).")
    parser.add_argument("--db", default="menudesk.db",
                        help="SQLite database path (default: menudesk.db)")
    parser.add_argument("--version", action="version",
                        version=f"menudesk {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database if needed")
    sub.add_parser("seed-demo", help="load the fictional demo menu")
    sub.add_parser("dashboard", help="show the dashboard summary")
    sub.add_parser("alerts", help="list dishes over the food-cost target")

    p = sub.add_parser("report", help="menu report, most profitable first")
    p.add_argument("--sort", choices=SORTS, default="profit")

    p = sub.add_parser("settings", help="show or change settings")
    p.add_argument("--set-target", metavar="PERCENT",
                   help="set the global target food-cost percent (e.g. 30)")

    ing = sub.add_parser("ingredient", help="manage ingredients")
    ing_sub = ing.add_subparsers(dest="action", required=True)
    p = ing_sub.add_parser("add")
    p.add_argument("name")
    p.add_argument("--unit", choices=["kg", "liter", "unit"], required=True)
    p.add_argument("--price", required=True, help="price per kg/liter/unit")
    p.add_argument("--waste", default="0", help="waste percent (0 to <100)")
    ing_sub.add_parser("list")
    p = ing_sub.add_parser("show"); p.add_argument("ref")
    p = ing_sub.add_parser("price", help="change price; reprices all dishes")
    p.add_argument("ref"); p.add_argument("new_price")
    p = ing_sub.add_parser("update")
    p.add_argument("ref")
    p.add_argument("--name"); p.add_argument("--unit", choices=["kg", "liter", "unit"])
    p.add_argument("--price"); p.add_argument("--waste")
    p = ing_sub.add_parser("delete"); p.add_argument("ref")

    dish = sub.add_parser("dish", help="manage dishes and recipes")
    dish_sub = dish.add_subparsers(dest="action", required=True)
    p = dish_sub.add_parser("add")
    p.add_argument("name")
    p.add_argument("--category", default="General")
    price_group = p.add_mutually_exclusive_group(required=True)
    price_group.add_argument("--price", help="sale price before VAT")
    price_group.add_argument("--price-incl-vat", help="sale price including 18%% VAT")
    p.add_argument("--target", help="per-dish target food-cost percent")
    dish_sub.add_parser("list")
    p = dish_sub.add_parser("show"); p.add_argument("ref")
    p = dish_sub.add_parser("update")
    p.add_argument("ref")
    p.add_argument("--name"); p.add_argument("--category")
    p.add_argument("--price"); p.add_argument("--price-incl-vat")
    p.add_argument("--target", help="percent, or 'none' to use the global target")
    p = dish_sub.add_parser("delete"); p.add_argument("ref")
    p = dish_sub.add_parser("add-line", help="add/replace a recipe line")
    p.add_argument("dish"); p.add_argument("ingredient"); p.add_argument("quantity")
    p = dish_sub.add_parser("remove-line")
    p.add_argument("dish"); p.add_argument("ingredient")

    p = sub.add_parser("export", help="export CSV files to a directory")
    p.add_argument("directory")
    p = sub.add_parser("import", help="import CSV files from a directory")
    p.add_argument("directory")

    p = sub.add_parser("serve", help="serve the Hebrew RTL web UI "
                                     "(needs MENUDESK_TOKEN in the environment)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--allowed-host", action="append", default=[],
                   help="extra Host header value to allow (repeatable)")

    sub.add_parser("token", help="print a fresh random token for MENUDESK_TOKEN")
    return parser


def _ingredient_line(store: Store, ing: Ingredient) -> str:
    used = store.ingredient_usage(ing.id)
    return (f"#{ing.id} {ing.name} [{ing.unit}] price {money(ing.price_per_unit)}, "
            f"waste {percent1(ing.waste_percent)}%, effective "
            f"{money(ing.effective_unit_cost)} per usable {ing.unit}"
            + (f", used in: {', '.join(used)}" if used else ""))


def _dish_detail(store: Store, dish: Dish) -> str:
    target = store.get_target()
    lines = [
        f"#{dish.id} {dish.name} ({dish.category})",
        f"  Sale price: {money(dish.sale_price)} ex-VAT, "
        f"{money(dish.sale_price_incl_vat)} incl. 18% VAT",
        f"  Dish cost:  {money(dish.cost)}",
        f"  Food cost:  {_pct(dish.food_cost_percent)} "
        f"(target {percent1(dish.effective_target(target))}%)"
        + ("  [OVER TARGET]" if dish.is_over_target(target) else ""),
        f"  Gross profit: {money(dish.gross_profit)} "
        f"(margin {_pct(dish.margin_percent)})",
        f"  Recommended price at target: {money(dish.recommended_price(target))} ex-VAT, "
        f"{money(dish.recommended_price_incl_vat(target))} incl-VAT",
        "  Recipe:",
    ]
    if dish.lines:
        for line in dish.lines:
            lines.append(
                f"    {line.ingredient.name}: {line.quantity} {line.ingredient.unit} "
                f"x {money(line.ingredient.effective_unit_cost)} = {money(line.cost)}")
    else:
        lines.append("    (empty)")
    return "\n".join(lines)


def run(args, store: Store) -> int:
    store.init()
    cmd = args.command
    if cmd == "init":
        print(f"Database ready: {args.db}")
    elif cmd == "seed-demo":
        counts = seed_demo(store)
        print(f"Demo menu loaded: {counts['ingredients']} ingredients, "
              f"{counts['dishes']} dishes, {counts['recipe_lines']} recipe lines.")
        print(format_dashboard(dashboard(store)))
    elif cmd == "dashboard":
        print(format_dashboard(dashboard(store)))
    elif cmd == "report":
        print(format_report(menu_report(store, sort=args.sort)))
    elif cmd == "alerts":
        print(format_alerts(alerts(store), store.get_target()))
    elif cmd == "settings":
        if args.set_target is not None:
            target = store.set_target(args.set_target)
            print(f"Global target food cost set to {percent1(target)}%.")
        else:
            print(f"Target food cost: {percent1(store.get_target())}%")
            print("VAT rate: 18%")
    elif cmd == "ingredient":
        _ingredient_command(args, store)
    elif cmd == "dish":
        _dish_command(args, store)
    elif cmd == "export":
        result = export_csv(store, args.directory)
        print(f"Exported {result['ingredients']} ingredients, {result['dishes']} dishes, "
              f"{result['recipe_lines']} recipe lines to {result['directory']} "
              "(+ menu-report.csv).")
    elif cmd == "import":
        result = import_csv(store, args.directory)
        print(f"Imported {result['ingredients']} ingredients, {result['dishes']} dishes, "
              f"{result['recipe_lines']} recipe lines.")
    elif cmd == "serve":
        from .web import LOOPBACK_HOSTS, serve
        allowed = set(LOOPBACK_HOSTS) | {h.lower() for h in args.allowed_host}
        serve(args.db, host=args.host, port=args.port, allowed_hosts=allowed)
    elif cmd == "token":
        from .web import generate_token
        print(generate_token())
    return 0


def _ingredient_command(args, store: Store):
    if args.action == "add":
        ing = store.add_ingredient(Ingredient(
            name=args.name, unit=args.unit, price_per_unit=args.price,
            waste_percent=args.waste))
        print("Added " + _ingredient_line(store, ing))
    elif args.action == "list":
        items = store.list_ingredients()
        print("\n".join(_ingredient_line(store, i) for i in items)
              or "No ingredients yet.")
    elif args.action == "show":
        print(_ingredient_line(store, store.get_ingredient(args.ref)))
    elif args.action == "price":
        print(format_price_change(
            change_ingredient_price(store, args.ref, args.new_price)))
    elif args.action == "update":
        ing = store.get_ingredient(args.ref)
        if args.name is not None:
            ing.name = args.name
        if args.unit is not None:
            ing.unit = args.unit
        if args.price is not None:
            ing.price_per_unit = validate_price(args.price, "price_per_unit")
        if args.waste is not None:
            ing.waste_percent = validate_waste(args.waste)
        # Re-validate the whole record before saving.
        ing = Ingredient(id=ing.id, name=ing.name, unit=ing.unit,
                         price_per_unit=ing.price_per_unit,
                         waste_percent=ing.waste_percent)
        print("Updated " + _ingredient_line(store, store.update_ingredient(ing)))
    elif args.action == "delete":
        ing = store.delete_ingredient(args.ref)
        print(f"Deleted ingredient {ing.name}.")


def _dish_command(args, store: Store):
    if args.action == "add":
        price = (price_ex_vat(args.price_incl_vat)
                 if args.price_incl_vat is not None else Decimal(args.price))
        dish = store.add_dish(Dish(
            name=args.name, category=args.category, sale_price=price,
            target_percent=args.target))
        print("Added dish:")
        print(_dish_detail(store, dish))
    elif args.action == "list":
        print(format_report(menu_report(store, sort="name")))
    elif args.action == "show":
        print(_dish_detail(store, store.get_dish(args.ref)))
    elif args.action == "update":
        if args.price is not None and args.price_incl_vat is not None:
            raise MenuDeskError("use either --price or --price-incl-vat, not both")
        dish = store.get_dish(args.ref)
        if args.name is not None:
            dish.name = args.name
        if args.category is not None:
            dish.category = args.category
        if args.price is not None:
            dish.sale_price = validate_price(args.price, "sale_price")
        if args.price_incl_vat is not None:
            dish.sale_price = price_ex_vat(args.price_incl_vat)
        if args.target is not None:
            dish.target_percent = (None if args.target.lower() == "none"
                                   else args.target)
        dish = Dish(id=dish.id, name=dish.name, category=dish.category,
                    sale_price=dish.sale_price, target_percent=dish.target_percent)
        print(_dish_detail(store, store.update_dish(dish)))
    elif args.action == "delete":
        dish = store.delete_dish(args.ref)
        print(f"Deleted dish {dish.name}.")
    elif args.action == "add-line":
        dish = store.set_recipe_line(args.dish, args.ingredient, args.quantity)
        print(_dish_detail(store, dish))
    elif args.action == "remove-line":
        dish = store.remove_recipe_line(args.dish, args.ingredient)
        print(_dish_detail(store, dish))


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        with Store(args.db) as store:
            return run(args, store)
    except MenuDeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
