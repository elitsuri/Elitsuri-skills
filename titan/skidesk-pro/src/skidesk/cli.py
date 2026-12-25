"""Command-line interface for SkiDesk Pro.

Money arguments are integer cents.  Output is JSON (or plain text
for invoices/CSV) so the CLI composes with scripts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import io_csv
from .domain import INT_SETTINGS
from .errors import SkiDeskError
from .reports import Reports
from .services import SkiService
from .web import serve


def _demo_data():
    candidates = []
    if getattr(sys, "_MEIPASS", None):
        candidates.append(os.path.join(sys._MEIPASS, "examples",
                                       "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    for path in candidates:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
    return {}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="skidesk",
        description="SkiDesk Pro - ski & snowboard rental and "
                    "service shop management (offline, local).")
    parser.add_argument("--db", default=os.environ.get(
        "SKIDESK_DB", "skidesk.db"), help="SQLite database file")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, **kwargs):
        return sub.add_parser(name, **kwargs)

    p = cmd("serve", help="start the local dashboard")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--open", action="store_true",
                   help="open the dashboard in your browser")
    cmd("demo-seed", help="load fictional demo data (empty DB only)")
    cmd("settings", help="show settings")
    p = cmd("set-setting", help="change a setting")
    p.add_argument("key")
    p.add_argument("value")

    p = cmd("customer-add")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--height-cm", type=int, default=0)
    p.add_argument("--weight-kg", type=int, default=0)
    p.add_argument("--boot-size", default="")
    p.add_argument("--ability", default="unknown")
    p.add_argument("--waiver", action="store_true")
    p.add_argument("--notes", default="")
    cmd("customer-list")
    p = cmd("customer-show")
    p.add_argument("id", type=int)
    p = cmd("customer-waiver", help="record a signed waiver")
    p.add_argument("id", type=int)

    p = cmd("staff-add")
    p.add_argument("name")
    p.add_argument("--role", default="technician")
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--email", default="")
    cmd("staff-list")

    p = cmd("equipment-add")
    p.add_argument("asset_code")
    p.add_argument("equip_type")
    p.add_argument("--brand", default="")
    p.add_argument("--model", default="")
    p.add_argument("--size", default="")
    p.add_argument("--length-cm", type=int, default=0)
    p.add_argument("--condition", default="good")
    p.add_argument("--purchase-cost-cents", type=int, default=0)
    p.add_argument("--rate-half-day-cents", type=int, default=0)
    p.add_argument("--rate-day-cents", type=int, default=0)
    p.add_argument("--rate-weekend-cents", type=int, default=0)
    p.add_argument("--rate-week-cents", type=int, default=0)
    p.add_argument("--deposit-cents", type=int, default=0)
    p.add_argument("--din-min-x10", type=int)
    p.add_argument("--din-max-x10", type=int)
    p = cmd("equipment-list")
    p.add_argument("--type", dest="equip_type")
    p.add_argument("--status")
    p = cmd("equipment-status")
    p.add_argument("id", type=int)
    p.add_argument("status")

    p = cmd("availability", help="free equipment for a period")
    p.add_argument("start_at")
    p.add_argument("end_at")
    p.add_argument("--type", dest="equip_type")
    p.add_argument("--size")

    p = cmd("rental-create")
    p.add_argument("customer_id", type=int)
    p.add_argument("start_at")
    p.add_argument("end_at")
    p.add_argument("--item", action="append", required=True,
                   help="equipment_id or equipment_id:rate_plan")
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-bps", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    p = cmd("rental-list")
    p.add_argument("--status")
    p = cmd("rental-show")
    p.add_argument("id", type=int)
    for name in ("rental-checkout", "rental-cancel",
                 "rental-release-deposit"):
        p = cmd(name)
        p.add_argument("id", type=int)
    p = cmd("rental-extend")
    p.add_argument("id", type=int)
    p.add_argument("new_end_at")
    p = cmd("rental-return")
    p.add_argument("id", type=int)
    p.add_argument("--equipment-id", type=int, action="append",
                   help="return only these items (partial return)")
    p.add_argument("--condition", default="good")
    p.add_argument("--damage-cents", type=int, default=0)
    p.add_argument("--damage-notes", default="")

    cmd("service-seed", help="load the standard tuning menu")
    p = cmd("service-add")
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("price_cents", type=int)
    p.add_argument("--minutes", type=int, default=30)
    cmd("service-list")

    p = cmd("job-create")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--equipment-id", type=int)
    p.add_argument("--customer-equipment", default="")
    p.add_argument("--service", action="append", default=[],
                   help="CODE or CODE:quantity")
    p.add_argument("--part", action="append", default=[],
                   help="SKU or SKU:quantity")
    p.add_argument("--technician-id", type=int)
    p.add_argument("--promised-on")
    p.add_argument("--rush-fee-cents", type=int, default=0)
    p = cmd("job-list")
    p.add_argument("--status")
    p.add_argument("--overdue", action="store_true")
    p = cmd("job-show")
    p.add_argument("id", type=int)
    p = cmd("job-advance")
    p.add_argument("id", type=int)
    p.add_argument("status")
    p = cmd("job-assign")
    p.add_argument("id", type=int)
    p.add_argument("technician_id", type=int)
    p = cmd("job-labor")
    p.add_argument("id", type=int)
    p.add_argument("minutes", type=int)
    p = cmd("job-cancel")
    p.add_argument("id", type=int)

    p = cmd("product-add")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("--category", default="other")
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--reorder-point", type=int, default=0)
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--price-cents", type=int, default=0)
    cmd("product-list")
    p = cmd("product-adjust")
    p.add_argument("id", type=int)
    p.add_argument("delta", type=int)

    p = cmd("sale-create")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--item", action="append", required=True,
                   help="SKU or SKU:quantity")
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    cmd("sale-list")
    p = cmd("sale-return")
    p.add_argument("id", type=int)
    p.add_argument("--item", action="append", required=True,
                   help="SKU or SKU:quantity")

    p = cmd("pay", help="record a payment (integer cents)")
    p.add_argument("ref_type", choices=["rental", "job", "sale"])
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--kind", default="charge")
    p = cmd("refund")
    p.add_argument("ref_type", choices=["rental", "job", "sale"])
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--kind", default="charge")

    p = cmd("gift-issue")
    p.add_argument("amount_cents", type=int)
    p.add_argument("--code")
    p = cmd("gift-show")
    p.add_argument("code")
    p = cmd("gift-redeem")
    p.add_argument("code")
    p.add_argument("ref_type", choices=["rental", "job", "sale"])
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p = cmd("gift-void")
    p.add_argument("code")
    p.add_argument("reason")
    cmd("gift-list")

    p = cmd("invoice-create")
    p.add_argument("ref_type", choices=["rental", "job", "sale"])
    p.add_argument("ref_id", type=int)
    p = cmd("invoice-show", help="print a text invoice")
    p.add_argument("id", type=int)
    p = cmd("invoice-void")
    p.add_argument("id", type=int)
    p.add_argument("reason")
    cmd("invoice-list")

    p = cmd("report")
    p.add_argument("name", choices=[
        "summary", "daily-revenue", "revenue", "utilization",
        "overdue", "maintenance", "workload", "top-customers",
        "low-stock", "balances", "deposits", "gift-liability",
        "profitability"])
    p.add_argument("--days", type=int, default=14)

    for name in ("export-customers", "export-equipment",
                 "export-products"):
        cmd(name, help="print CSV to stdout")
    for name in ("import-customers", "import-equipment",
                 "import-products"):
        p = cmd(name, help="import CSV from a file (all-or-nothing)")
        p.add_argument("path")
    p = cmd("backup", help="write a JSON backup")
    p.add_argument("path")
    p = cmd("restore", help="restore a JSON backup (replaces data)")
    p.add_argument("path")
    return parser


def _parse_items(specs, key):
    items = []
    for spec in specs:
        if ":" in spec:
            value, qty = spec.rsplit(":", 1)
            items.append({key: value, "quantity": int(qty)})
        else:
            items.append({key: spec, "quantity": 1})
    return items


def run(service, args):
    reports = Reports(service)
    command = args.command
    if command == "serve":
        serve(service, port=args.port, open_browser=args.open)
        return None
    if command == "demo-seed":
        return service.seed_demo(_demo_data())
    if command == "settings":
        return service.settings()
    if command == "set-setting":
        value = args.value
        # Only numeric settings are coerced; a shop literally
        # named "123" stays text.
        if args.key in INT_SETTINGS:
            try:
                value = int(value)
            except ValueError:
                pass  # service raises a clean validation error
        return service.set_setting(args.key, value)
    if command == "customer-add":
        return service.add_customer(
            args.name, phone=args.phone, email=args.email,
            height_cm=args.height_cm, weight_kg=args.weight_kg,
            boot_size=args.boot_size, ability_level=args.ability,
            waiver_signed=args.waiver, notes=args.notes)
    if command == "customer-list":
        return service.list_customers()
    if command == "customer-show":
        return service.get_customer(args.id)
    if command == "customer-waiver":
        return service.sign_waiver(args.id)
    if command == "staff-add":
        return service.add_staff(
            args.name, role=args.role, email=args.email,
            hourly_rate_cents=args.hourly_rate_cents)
    if command == "staff-list":
        return service.list_staff()
    if command == "equipment-add":
        return service.add_equipment(
            args.asset_code, args.equip_type, brand=args.brand,
            model=args.model, size_label=args.size,
            length_cm=args.length_cm, condition=args.condition,
            purchase_cost_cents=args.purchase_cost_cents,
            rate_half_day_cents=args.rate_half_day_cents,
            rate_day_cents=args.rate_day_cents,
            rate_weekend_cents=args.rate_weekend_cents,
            rate_week_cents=args.rate_week_cents,
            deposit_cents=args.deposit_cents,
            din_min_x10=args.din_min_x10,
            din_max_x10=args.din_max_x10)
    if command == "equipment-list":
        return service.list_equipment(equip_type=args.equip_type,
                                      status=args.status)
    if command == "equipment-status":
        return service.set_equipment_status(args.id, args.status)
    if command == "availability":
        return service.search_availability(
            args.start_at, args.end_at, equip_type=args.equip_type,
            size_label=args.size)
    if command == "rental-create":
        items = []
        for spec in args.item:
            if ":" in spec:
                eid, plan = spec.rsplit(":", 1)
                items.append({"equipment_id": int(eid),
                              "rate_plan": plan})
            else:
                items.append({"equipment_id": int(spec)})
        return service.create_rental(
            args.customer_id, items, args.start_at, args.end_at,
            discount_cents=args.discount_cents,
            discount_bps=args.discount_bps,
            discount_reason=args.discount_reason)
    if command == "rental-list":
        return service.list_rentals(status=args.status)
    if command == "rental-show":
        return service.get_rental(args.id)
    if command == "rental-checkout":
        return service.checkout_rental(args.id)
    if command == "rental-cancel":
        return service.cancel_rental(args.id)
    if command == "rental-release-deposit":
        return service.release_deposit(args.id)
    if command == "rental-extend":
        return service.extend_rental(args.id, args.new_end_at)
    if command == "rental-return":
        if args.equipment_id:
            returns = [{"equipment_id": eid,
                        "condition": args.condition,
                        "damage_cents": args.damage_cents
                        if idx == 0 else 0,
                        "damage_notes": args.damage_notes
                        if idx == 0 else ""}
                       for idx, eid in enumerate(args.equipment_id)]
            return service.return_items(args.id, returns)
        return service.return_rental(
            args.id, condition=args.condition,
            damage_cents=args.damage_cents,
            damage_notes=args.damage_notes)
    if command == "service-seed":
        return service.seed_service_catalog()
    if command == "service-add":
        return service.add_service(args.code, args.name,
                                   args.price_cents,
                                   estimated_minutes=args.minutes)
    if command == "service-list":
        return service.list_services()
    if command == "job-create":
        return service.create_job(
            customer_id=args.customer_id,
            equipment_id=args.equipment_id,
            customer_equipment=args.customer_equipment,
            services=_parse_items(args.service, "code"),
            parts=_parse_items(args.part, "sku"),
            technician_id=args.technician_id,
            promised_on=args.promised_on,
            rush_fee_cents=args.rush_fee_cents)
    if command == "job-list":
        return service.list_jobs(status=args.status,
                                 overdue_only=args.overdue)
    if command == "job-show":
        return service.get_job(args.id)
    if command == "job-advance":
        return service.advance_job(args.id, args.status)
    if command == "job-assign":
        return service.assign_technician(args.id, args.technician_id)
    if command == "job-labor":
        return service.log_labor(args.id, args.minutes)
    if command == "job-cancel":
        return service.cancel_job(args.id)
    if command == "product-add":
        return service.add_product(
            args.sku, args.name, category=args.category,
            stock=args.stock, reorder_point=args.reorder_point,
            cost_cents=args.cost_cents, price_cents=args.price_cents)
    if command == "product-list":
        return service.list_products()
    if command == "product-adjust":
        return service.adjust_stock(args.id, args.delta)
    if command == "sale-create":
        return service.create_sale(
            _parse_items(args.item, "sku"),
            customer_id=args.customer_id,
            discount_cents=args.discount_cents,
            discount_reason=args.discount_reason)
    if command == "sale-list":
        return service.list_sales()
    if command == "sale-return":
        return service.return_sale_items(
            args.id, _parse_items(args.item, "sku"))
    if command == "pay":
        return service.record_payment(
            args.ref_type, args.ref_id, args.amount_cents,
            method=args.method, kind=args.kind)
    if command == "refund":
        return service.refund_payment(
            args.ref_type, args.ref_id, args.amount_cents,
            method=args.method, kind=args.kind)
    if command == "gift-issue":
        return service.issue_gift_card(args.amount_cents,
                                       code=args.code)
    if command == "gift-show":
        return service.get_gift_card(args.code)
    if command == "gift-redeem":
        return service.redeem_gift_card(args.code, args.ref_type,
                                        args.ref_id,
                                        args.amount_cents)
    if command == "gift-void":
        return service.void_gift_card(args.code, args.reason)
    if command == "gift-list":
        return service.list_gift_cards()
    if command == "invoice-create":
        return service.create_invoice(args.ref_type, args.ref_id)
    if command == "invoice-show":
        return service.invoice_text(args.id)
    if command == "invoice-void":
        return service.void_invoice(args.id, args.reason)
    if command == "invoice-list":
        return service.list_invoices()
    if command == "report":
        mapping = {
            "summary": reports.summary,
            "daily-revenue": lambda: reports.daily_revenue(
                days=args.days),
            "revenue": reports.revenue_by_category,
            "utilization": lambda: reports.fleet_utilization(
                days=args.days),
            "overdue": reports.overdue_rentals,
            "maintenance": reports.maintenance_due,
            "workload": reports.technician_workload,
            "top-customers": reports.top_customers,
            "low-stock": reports.low_stock,
            "balances": reports.outstanding_balances,
            "deposits": reports.deposits_held,
            "gift-liability": reports.gift_card_liability,
            "profitability": reports.equipment_profitability,
        }
        return mapping[args.name]()
    if command.startswith("export-"):
        kind = command.split("-", 1)[1]
        return {"customers": io_csv.export_customers_csv,
                "equipment": io_csv.export_equipment_csv,
                "products": io_csv.export_products_csv}[kind](service)
    if command.startswith("import-"):
        kind = command.split("-", 1)[1]
        with open(args.path, encoding="utf-8-sig") as handle:
            text = handle.read()
        importer = {"customers": io_csv.import_customers_csv,
                    "equipment": io_csv.import_equipment_csv,
                    "products": io_csv.import_products_csv}[kind]
        created = importer(service, text)
        return {"imported": len(created)}
    if command == "backup":
        with open(args.path, "w", encoding="utf-8") as handle:
            handle.write(io_csv.backup_to_json(service))
        return {"backup": args.path}
    if command == "restore":
        with open(args.path, encoding="utf-8") as handle:
            return io_csv.restore_backup(service, handle.read())
    raise SkiDeskError(f"unknown command {command}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        # Construction inside the try: a foreign/corrupt --db file
        # is a clean error, not a traceback.
        service = SkiService(args.db)
        result = run(service, args)
    except SkiDeskError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    if result is None:
        return 0
    if isinstance(result, str):
        print(result, end="" if result.endswith("\n") else "\n")
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False,
                         default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
