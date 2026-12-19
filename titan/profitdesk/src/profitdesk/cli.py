"""Command line interface.

Usage: ``python -m profitdesk [--db PATH] <command> ...``

The web token is read from the ``PROFITDESK_TOKEN`` environment
variable only, never from a command-line argument (which would leak
into shell history and process listings).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from .domain import Product, Settings, analyze
from .errors import ProfitDeskError, ValidationError
from .io_csv import export_csv, import_csv
from .reports import (
    render_analysis,
    render_dashboard,
    render_report,
    render_settings,
    render_what_if,
)
from .services import build_dashboard, seed_demo, what_if
from .store import Store

__all__ = ["build_parser", "main"]

_PRODUCT_FIELDS = [
    ("sale-price", "sale_price_incl_vat", "sale price incl. VAT (ILS)"),
    ("product-cost", "product_cost", "product cost incl. VAT (ILS)"),
    ("shipping-cost", "shipping_cost", "shipping cost incl. VAT (ILS)"),
    ("packaging-cost", "packaging_cost", "packaging cost incl. VAT (ILS)"),
    ("payment-fee-percent", "payment_fee_percent", "payment fee % of gross"),
    ("returns-percent", "returns_percent", "returns % of placed orders"),
    ("ad-cost", "ad_cost_per_sale", "average ad cost per sale (ILS)"),
    ("monthly-units", "monthly_units", "expected units per month"),
]


def _add_product_args(parser: argparse.ArgumentParser, *, required_price: bool) -> None:
    parser.add_argument("--sku", required=True)
    parser.add_argument("--name", required=required_price)
    for flag, dest, help_text in _PRODUCT_FIELDS:
        parser.add_argument(
            f"--{flag}",
            dest=dest,
            required=(required_price and dest == "sale_price_incl_vat"),
            default=None,
            help=help_text,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="profitdesk",
        description=(
            "ProfitDesk: online-store profit calculator for Israeli "
            "small businesses (local only, standard library only)."
        ),
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("PROFITDESK_DB", "profitdesk.db"),
        help="SQLite database path (default: profitdesk.db or $PROFITDESK_DB)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database and default settings")

    seed = sub.add_parser("seed-demo", help="load fictional demo data")
    seed.add_argument("--replace", action="store_true",
                      help="overwrite existing products with demo data")

    settings_cmd = sub.add_parser("settings", help="show or change settings")
    settings_sub = settings_cmd.add_subparsers(
        dest="settings_command", required=True
    )
    settings_sub.add_parser("show", help="show current settings")
    set_parser = settings_sub.add_parser("set", help="change settings")
    set_parser.add_argument(
        "--business-type", choices=["authorized", "exempt"], default=None,
        help="authorized = osek murshe, exempt = osek patur",
    )
    set_parser.add_argument("--vat-rate-percent", default=None)
    set_parser.add_argument("--platform-monthly-fee", default=None)
    set_parser.add_argument("--platform-monthly-orders", default=None)

    add = sub.add_parser("add", help="add a product")
    _add_product_args(add, required_price=True)

    update = sub.add_parser("update", help="update fields of a product")
    _add_product_args(update, required_price=False)

    sub.add_parser("list", help="list products sorted by profitability")

    show = sub.add_parser("show", help="show one product breakdown")
    show.add_argument("sku")

    delete = sub.add_parser("delete", help="delete a product")
    delete.add_argument("sku")

    whatif = sub.add_parser(
        "what-if", help="preview a change without saving it"
    )
    _add_product_args(whatif, required_price=False)

    sub.add_parser("dashboard", help="profitability dashboard")
    sub.add_parser("report", help="full per-product report")

    export = sub.add_parser("export", help="export CSV backup")
    export.add_argument("path", help="output CSV path, or - for stdout")

    import_cmd = sub.add_parser("import", help="import CSV backup")
    import_cmd.add_argument("path", help="input CSV path, or - for stdin")
    import_cmd.add_argument(
        "--mode", choices=["replace", "append"], default="replace"
    )

    serve = sub.add_parser(
        "serve", help="serve the Hebrew RTL web UI (token from "
        "$PROFITDESK_TOKEN)"
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--allowed-host", action="append", default=None)
    serve.add_argument("--secure-cookies", action="store_true")
    return parser


def _changes_from_args(args: argparse.Namespace) -> dict:
    changes = {}
    if getattr(args, "name", None) is not None:
        changes["name"] = args.name
    for _flag, dest, _help in _PRODUCT_FIELDS:
        value = getattr(args, dest, None)
        if value is not None:
            changes[dest] = value
    return changes


def _run(args: argparse.Namespace, store: Store) -> int:
    command = args.command
    if command == "init":
        store.save_settings(store.get_settings())
        print(f"Initialized {store.path}")
        print(render_settings(store.get_settings()))
    elif command == "seed-demo":
        count = seed_demo(store, replace=args.replace)
        print(f"Seeded {count} demo products.")
        print(render_dashboard(build_dashboard(store)))
    elif command == "settings":
        if args.settings_command == "show":
            print(render_settings(store.get_settings()))
        else:
            current = store.get_settings().to_dict()
            updates = {
                "business_type": args.business_type,
                "vat_rate_percent": args.vat_rate_percent,
                "platform_monthly_fee": args.platform_monthly_fee,
                "platform_monthly_orders": args.platform_monthly_orders,
            }
            applied = {k: v for k, v in updates.items() if v is not None}
            if not applied:
                raise ValidationError("settings set needs at least one option")
            current.update(applied)
            saved = store.save_settings(Settings.from_dict(current))
            print(render_settings(saved))
    elif command == "add":
        changes = _changes_from_args(args)
        product = Product(sku=args.sku, **changes)
        store.add_product(product)
        print(render_analysis(analyze(product, store.get_settings())))
    elif command == "update":
        product = store.get_product(args.sku)
        assert product is not None
        changes = _changes_from_args(args)
        if not changes:
            raise ValidationError("update needs at least one field to change")
        updated = store.update_product(product.with_changes(**changes))
        print(render_analysis(analyze(updated, store.get_settings())))
    elif command == "list":
        print(render_dashboard(build_dashboard(store)))
    elif command == "show":
        product = store.get_product(args.sku)
        assert product is not None
        print(render_analysis(analyze(product, store.get_settings())))
    elif command == "delete":
        store.delete_product(args.sku)
        print(f"Deleted {args.sku}")
    elif command == "what-if":
        changes = _changes_from_args(args)
        before, after = what_if(store, args.sku, changes)
        print(render_what_if(before, after))
    elif command == "dashboard":
        print(render_dashboard(build_dashboard(store)))
    elif command == "report":
        print(render_report(build_dashboard(store)))
    elif command == "export":
        text = export_csv(store)
        if args.path == "-":
            sys.stdout.write(text)
        else:
            Path(args.path).write_text(text, encoding="utf-8", newline="")
            print(f"Exported {store.count_products()} products to {args.path}")
    elif command == "import":
        if args.path == "-":
            text = sys.stdin.read()
        else:
            text = Path(args.path).read_text(encoding="utf-8-sig")
        count = import_csv(store, text, mode=args.mode)
        print(f"Imported {count} products ({args.mode}).")
    elif command == "serve":
        from .web import serve

        token = os.environ.get("PROFITDESK_TOKEN", "")
        serve(
            store,
            host=args.host,
            port=args.port,
            token=token,
            allowed_hosts=args.allowed_host,
            secure_cookies=args.secure_cookies,
        )
    else:  # pragma: no cover - argparse restricts commands
        raise ValidationError(f"unknown command {command!r}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        return _run(args, store)
    except ProfitDeskError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    finally:
        store.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
