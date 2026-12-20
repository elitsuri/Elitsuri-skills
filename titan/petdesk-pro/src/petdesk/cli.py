"""Command-line interface for PetDesk Pro.

All commands print JSON (money in integer cents) so output is easy to
pipe into other tools. Run with --help for the full command list.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from . import io_csv
from .errors import PetError
from .reports import Reports
from .services import PetService
from .store import Store


def _lines_spec(spec, what="lines"):
    """Parse 'id:qty,id:qty' into [{product_id/service_id, qty}]."""
    result = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        pieces = part.split(":")
        try:
            item_id = int(pieces[0])
            qty = int(pieces[1]) if len(pieces) > 1 else 1
            cost = int(pieces[2]) if len(pieces) > 2 else None
        except ValueError:
            raise PetError(f"Bad {what} spec {part!r}; expected id:qty.")
        result.append((item_id, qty, cost))
    if not result:
        raise PetError(f"No {what} given; expected id:qty,id:qty.")
    return result


def build_parser():
    parser = argparse.ArgumentParser(
        prog="petdesk",
        description="PetDesk Pro - pet shop and grooming salon management "
                    "(fully local). Money amounts are integer cents.")
    parser.add_argument("--db", default="petdesk.db",
                        help="SQLite database file (default petdesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, **kwargs):
        return sub.add_parser(name, **kwargs)

    p = cmd("serve", help="start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p = cmd("demo", help="load demo data JSON into the database")
    p.add_argument("path")
    cmd("settings", help="show settings")
    p = cmd("set-setting")
    p.add_argument("key")
    p.add_argument("value")

    p = cmd("supplier-add")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--lead-time-days", type=int, default=2)
    cmd("supplier-list")

    p = cmd("product-add")
    p.add_argument("name")
    p.add_argument("--sku", default="")
    p.add_argument("--category", default="other")
    p.add_argument("--brand", default="")
    p.add_argument("--species", default="other")
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--shelf-life-days", type=int, default=365)
    p.add_argument("--low-stock-qty", type=int, default=0)
    p.add_argument("--supplier-id", type=int)
    cmd("product-list")
    p = cmd("receive", help="receive a stock batch")
    p.add_argument("product_id", type=int)
    p.add_argument("qty", type=int)
    p.add_argument("--expires-on")
    p.add_argument("--unit-cost-cents", type=int)
    p.add_argument("--lot-code", default="")
    p = cmd("waste")
    p.add_argument("product_id", type=int)
    p.add_argument("qty", type=int)
    p.add_argument("--reason", default="damaged")
    p.add_argument("--batch-id", type=int)
    p = cmd("adjust-stock")
    p.add_argument("product_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="")
    cmd("low-stock")
    p = cmd("expiring-batches")
    p.add_argument("--within-days", type=int, default=30)
    cmd("write-off-expired")
    p = cmd("movements")
    p.add_argument("--product-id", type=int)

    p = cmd("po-create", help="lines: product_id:qty[:unit_cost_cents],...")
    p.add_argument("supplier_id", type=int)
    p.add_argument("lines")
    p = cmd("po-order")
    p.add_argument("po_id", type=int)
    p = cmd("po-receive", help="receipts: product_id:qty,...")
    p.add_argument("po_id", type=int)
    p.add_argument("receipts")
    p = cmd("po-cancel")
    p.add_argument("po_id", type=int)
    cmd("po-list")

    p = cmd("customer-add")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--discount-percent", type=int, default=0)
    p.add_argument("--credit-limit-cents", type=int, default=0)
    p.add_argument("--payment-terms-days", type=int, default=0)
    cmd("customer-list")
    p = cmd("customer-show")
    p.add_argument("customer_id", type=int)

    p = cmd("pet-add")
    p.add_argument("customer_id", type=int)
    p.add_argument("name")
    p.add_argument("--species", default="dog")
    p.add_argument("--breed", default="")
    p.add_argument("--sex", default="")
    p.add_argument("--birthdate")
    p.add_argument("--weight-grams", type=int, default=5000)
    p.add_argument("--temperament", default="unknown")
    p.add_argument("--allergies", default="")
    p.add_argument("--handling-flags", default="")
    p = cmd("pet-list")
    p.add_argument("--customer-id", type=int)
    p = cmd("pet-show")
    p.add_argument("pet_id", type=int)
    p = cmd("vacc-add")
    p.add_argument("pet_id", type=int)
    p.add_argument("--kind", default="rabies")
    p.add_argument("--expires-on", required=True)
    p.add_argument("--given-on")
    p.add_argument("--vet-name", default="")
    p = cmd("vacc-expiring")
    p.add_argument("--within-days", type=int, default=30)

    p = cmd("staff-add")
    p.add_argument("name")
    p.add_argument("--role", default="groomer")
    p.add_argument("--phone", default="")
    p.add_argument("--skills", default="",
                   help="comma-separated skill names")
    cmd("staff-list")
    p = cmd("shift-add")
    p.add_argument("staff_id", type=int)
    p.add_argument("work_date")
    p.add_argument("start_time")
    p.add_argument("end_time")
    p = cmd("shift-list")
    p.add_argument("--staff-id", type=int)

    p = cmd("station-add")
    p.add_argument("name")
    p.add_argument("--max-size-class", default="XL")
    cmd("station-list")
    p = cmd("kennel-add")
    p.add_argument("name")
    p.add_argument("--size-class", default="M")
    p.add_argument("--nightly-rate-cents", type=int, default=0)
    cmd("kennel-list")
    cmd("kennel-occupancy")

    p = cmd("service-add")
    p.add_argument("name")
    p.add_argument("--category", default="other")
    p.add_argument("--addon", action="store_true")
    p.add_argument("--base-minutes", type=int, default=60)
    p.add_argument("--extra-minutes-per-size", type=int, default=15)
    p.add_argument("--price-s-cents", type=int, default=0)
    p.add_argument("--price-m-cents", type=int)
    p.add_argument("--price-l-cents", type=int)
    p.add_argument("--price-xl-cents", type=int)
    p.add_argument("--required-skill", default="")
    p.add_argument("--species", default="")
    cmd("service-list")
    p = cmd("service-quote")
    p.add_argument("service_id", type=int)
    p.add_argument("pet_id", type=int)

    p = cmd("book", help="services: service_id[:qty],...")
    p.add_argument("pet_id", type=int)
    p.add_argument("services")
    p.add_argument("starts_at", help="YYYY-MM-DD HH:MM")
    p.add_argument("--groomer-id", type=int)
    p.add_argument("--station-id", type=int)
    p.add_argument("--notes", default="")
    p = cmd("appointment-list")
    p.add_argument("--status")
    p.add_argument("--on-date")
    p.add_argument("--groomer-id", type=int)
    p = cmd("appointment-show")
    p.add_argument("appointment_id", type=int)
    p = cmd("appointment-deposit")
    p.add_argument("appointment_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p = cmd("appointment-transition",
            help="checked_in / in_progress / done")
    p.add_argument("appointment_id", type=int)
    p.add_argument("status")
    p = cmd("appointment-cancel")
    p.add_argument("appointment_id", type=int)
    p = cmd("appointment-no-show")
    p.add_argument("appointment_id", type=int)
    p = cmd("appointment-checkout")
    p.add_argument("appointment_id", type=int)
    p.add_argument("--payment-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--loyalty-points", type=int, default=0)
    p.add_argument("--extra-products", default="",
                   help="product_id:qty,... added to the bill")
    p = cmd("reminders")
    p.add_argument("--within-days", type=int)

    p = cmd("boarding-book")
    p.add_argument("pet_id", type=int)
    p.add_argument("kennel_id", type=int)
    p.add_argument("checkin_date")
    p.add_argument("checkout_date")
    p.add_argument("--feeding-notes", default="")
    p = cmd("boarding-list")
    p.add_argument("--status")
    p = cmd("boarding-transition",
            help="checked_in / cancelled / no_show")
    p.add_argument("stay_id", type=int)
    p.add_argument("status")
    p.add_argument("--on", help="check-in date YYYY-MM-DD (default today)")
    p = cmd("boarding-checkout")
    p.add_argument("stay_id", type=int)
    p.add_argument("--payment-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--loyalty-points", type=int, default=0)
    p.add_argument("--checkout-on",
                   help="actual pickup date YYYY-MM-DD (default today); "
                        "invoiced nights are the actual nights stayed, "
                        "minimum 1")

    p = cmd("sale", help="lines: product_id:qty,...")
    p.add_argument("lines")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--payment-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--loyalty-points", type=int, default=0)
    p.add_argument("--discount-percent", type=int)
    p = cmd("invoice-list")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--status")
    p = cmd("invoice-show")
    p.add_argument("invoice_id", type=int)
    p = cmd("invoice-pay")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p = cmd("invoice-void")
    p.add_argument("invoice_id", type=int)
    p = cmd("loyalty-adjust")
    p.add_argument("customer_id", type=int)
    p.add_argument("delta_points", type=int)
    p.add_argument("--reason", default="adjustment")

    p = cmd("report")
    p.add_argument("kind", choices=[
        "summary", "revenue", "revenue-by-service", "revenue-by-product",
        "utilization", "arrears", "top-customers", "top-pets", "inventory",
        "vaccinations", "outcomes", "boarding"])
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.add_argument("--limit", type=int, default=10,
                   help="row limit for top-customers / top-pets")

    p = cmd("export-csv")
    p.add_argument("kind")
    p.add_argument("--out")
    p = cmd("import-csv")
    p.add_argument("kind")
    p.add_argument("path")
    p = cmd("backup")
    p.add_argument("path")
    p = cmd("restore")
    p.add_argument("path")
    return parser


def _dispatch(service, args):
    reports = Reports(service)
    c = args.command
    if c == "settings":
        return service.settings()
    if c == "set-setting":
        return service.set_setting(args.key, args.value)
    if c == "demo":
        with open(args.path, encoding="utf-8-sig") as fh:
            return service.load_demo_data(json.load(fh))
    if c == "supplier-add":
        return service.add_supplier(
            args.name, phone=args.phone, email=args.email,
            lead_time_days=args.lead_time_days)
    if c == "supplier-list":
        return service.list_suppliers()
    if c == "product-add":
        return service.add_product(
            args.name, sku=args.sku, category=args.category, brand=args.brand,
            species=args.species, cost_cents=args.cost_cents,
            price_cents=args.price_cents,
            default_shelf_life_days=args.shelf_life_days,
            low_stock_qty=args.low_stock_qty, supplier_id=args.supplier_id)
    if c == "product-list":
        return service.list_products()
    if c == "receive":
        return service.receive_batch(
            args.product_id, args.qty, expires_on=args.expires_on,
            unit_cost_cents=args.unit_cost_cents, lot_code=args.lot_code)
    if c == "waste":
        return service.record_waste(args.product_id, args.qty,
                                    reason=args.reason,
                                    batch_id=args.batch_id)
    if c == "adjust-stock":
        return service.adjust_stock(args.product_id, args.delta,
                                    reason=args.reason)
    if c == "low-stock":
        return service.low_stock()
    if c == "expiring-batches":
        return service.expiring_batches(args.within_days)
    if c == "write-off-expired":
        return service.write_off_expired()
    if c == "movements":
        return service.list_movements(args.product_id)
    if c == "po-create":
        lines = [{"product_id": pid, "qty": qty,
                  **({"unit_cost_cents": cost} if cost is not None else {})}
                 for pid, qty, cost in _lines_spec(args.lines)]
        return service.create_purchase_order(args.supplier_id, lines)
    if c == "po-order":
        return service.order_purchase_order(args.po_id)
    if c == "po-receive":
        receipts = [{"product_id": pid, "qty": qty}
                    for pid, qty, _ in _lines_spec(args.receipts, "receipts")]
        return service.receive_purchase_order(args.po_id, receipts)
    if c == "po-cancel":
        return service.cancel_purchase_order(args.po_id)
    if c == "po-list":
        return service.list_purchase_orders()
    if c == "customer-add":
        return service.add_customer(
            args.name, phone=args.phone, email=args.email,
            discount_percent=args.discount_percent,
            credit_limit_cents=args.credit_limit_cents,
            payment_terms_days=args.payment_terms_days)
    if c == "customer-list":
        return service.list_customers()
    if c == "customer-show":
        return service.get_customer(args.customer_id)
    if c == "pet-add":
        return service.add_pet(
            args.customer_id, args.name, species=args.species,
            breed=args.breed, sex=args.sex, birthdate=args.birthdate,
            weight_grams=args.weight_grams, temperament=args.temperament,
            allergies=args.allergies, handling_flags=args.handling_flags)
    if c == "pet-list":
        return service.list_pets(customer_id=args.customer_id)
    if c == "pet-show":
        return service.get_pet(args.pet_id)
    if c == "vacc-add":
        return service.add_vaccination(
            args.pet_id, kind=args.kind, expires_on=args.expires_on,
            given_on=args.given_on, vet_name=args.vet_name)
    if c == "vacc-expiring":
        return service.expiring_vaccinations(args.within_days)
    if c == "staff-add":
        return service.add_staff(args.name, role=args.role, phone=args.phone,
                                 skills=args.skills)
    if c == "staff-list":
        return service.list_staff()
    if c == "shift-add":
        return service.add_shift(args.staff_id, args.work_date,
                                 args.start_time, args.end_time)
    if c == "shift-list":
        return service.list_shifts(staff_id=args.staff_id)
    if c == "station-add":
        return service.add_station(args.name,
                                   max_size_class=args.max_size_class)
    if c == "station-list":
        return service.list_stations()
    if c == "kennel-add":
        return service.add_kennel(
            args.name, size_class=args.size_class,
            nightly_rate_cents=args.nightly_rate_cents)
    if c == "kennel-list":
        return service.list_kennels()
    if c == "kennel-occupancy":
        return service.kennel_occupancy()
    if c == "service-add":
        return service.add_service(
            args.name, category=args.category, is_addon=args.addon,
            base_minutes=args.base_minutes,
            extra_minutes_per_size=args.extra_minutes_per_size,
            price_s_cents=args.price_s_cents,
            price_m_cents=args.price_m_cents,
            price_l_cents=args.price_l_cents,
            price_xl_cents=args.price_xl_cents,
            required_skill=args.required_skill, species=args.species)
    if c == "service-list":
        return service.list_services()
    if c == "service-quote":
        return service.quote_service(args.service_id, args.pet_id)
    if c == "book":
        services = [{"service_id": sid, "qty": qty}
                    for sid, qty, _ in _lines_spec(args.services, "services")]
        return service.book_appointment(
            args.pet_id, services, args.starts_at,
            groomer_id=args.groomer_id, station_id=args.station_id,
            notes=args.notes)
    if c == "appointment-list":
        return service.list_appointments(status=args.status,
                                         on_date=args.on_date,
                                         groomer_id=args.groomer_id)
    if c == "appointment-show":
        return service.get_appointment(args.appointment_id)
    if c == "appointment-deposit":
        return service.pay_deposit(args.appointment_id, args.amount_cents,
                                   method=args.method)
    if c == "appointment-transition":
        return service.transition_appointment(args.appointment_id,
                                              args.status)
    if c == "appointment-cancel":
        return service.cancel_appointment(args.appointment_id)
    if c == "appointment-no-show":
        return service.mark_no_show(args.appointment_id)
    if c == "appointment-checkout":
        extras = [{"product_id": pid, "qty": qty} for pid, qty, _ in
                  _lines_spec(args.extra_products, "extra products")] \
            if args.extra_products else None
        return service.checkout_appointment(
            args.appointment_id, payment_cents=args.payment_cents,
            payment_method=args.method,
            loyalty_points_redeem=args.loyalty_points, extra_lines=extras)
    if c == "reminders":
        return service.appointment_reminders(args.within_days)
    if c == "boarding-book":
        return service.book_boarding(
            args.pet_id, args.kennel_id, args.checkin_date,
            args.checkout_date, feeding_notes=args.feeding_notes)
    if c == "boarding-list":
        return service.list_boarding(status=args.status)
    if c == "boarding-transition":
        return service.transition_boarding(args.stay_id, args.status,
                                           on=args.on)
    if c == "boarding-checkout":
        return service.checkout_boarding(
            args.stay_id, payment_cents=args.payment_cents,
            payment_method=args.method,
            loyalty_points_redeem=args.loyalty_points,
            checkout_on=args.checkout_on)
    if c == "sale":
        lines = [{"product_id": pid, "qty": qty}
                 for pid, qty, _ in _lines_spec(args.lines)]
        return service.pos_sale(
            lines, customer_id=args.customer_id,
            payment_cents=args.payment_cents, payment_method=args.method,
            loyalty_points_redeem=args.loyalty_points,
            discount_percent=args.discount_percent)
    if c == "invoice-list":
        return service.list_invoices(customer_id=args.customer_id,
                                     status=args.status)
    if c == "invoice-show":
        return service.get_invoice(args.invoice_id)
    if c == "invoice-pay":
        return service.record_payment(args.invoice_id, args.amount_cents,
                                      method=args.method)
    if c == "invoice-void":
        return service.void_invoice(args.invoice_id)
    if c == "loyalty-adjust":
        return service.adjust_loyalty(args.customer_id, args.delta_points,
                                      reason=args.reason)
    if c == "report":
        kind = args.kind
        if kind == "summary":
            return reports.summary()
        if kind == "arrears":
            return reports.arrears()
        if kind == "inventory":
            return reports.inventory_health()
        if kind == "vaccinations":
            return reports.vaccination_report()
        if kind == "top-pets":
            return reports.top_pets(limit=args.limit)
        if kind == "top-customers":
            return reports.top_customers(limit=args.limit,
                                         date_from=args.date_from,
                                         date_to=args.date_to)
        fn = {"revenue": reports.revenue,
              "revenue-by-service": reports.revenue_by_service,
              "revenue-by-product": reports.revenue_by_product,
              "utilization": reports.groomer_utilization,
              "outcomes": reports.appointment_outcomes,
              "boarding": reports.boarding_report}[kind]
        return fn(args.date_from, args.date_to)
    if c == "export-csv":
        text = io_csv.export_csv(service, args.kind)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return {"kind": args.kind, "written_to": args.out,
                    "bytes": len(text.encode("utf-8"))}
        sys.stdout.write(text)
        return None
    if c == "import-csv":
        with open(args.path, encoding="utf-8-sig") as fh:
            return io_csv.import_csv(service, args.kind, fh.read())
    if c == "backup":
        snapshot = service.snapshot()
        with open(args.path, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False, indent=1)
        return {"written_to": args.path,
                "tables": {t: len(r) for t, r in snapshot["tables"].items()}}
    if c == "restore":
        with open(args.path, encoding="utf-8-sig") as fh:
            return service.restore_snapshot(json.load(fh))
    raise PetError(f"Unknown command: {c}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = PetService(Store(args.db))
        if args.command == "serve":
            from .web import serve
            return serve(service, host=args.host, port=args.port)
        result = _dispatch(service, args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=1,
                             default=str))
        return 0
    except PetError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"Error: file not found: {exc.filename}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON: {exc}", file=sys.stderr)
        return 1
    except UnicodeDecodeError as exc:
        print(f"Error: file is not valid UTF-8 text: {exc}",
              file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"Error: database error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.store.close()


if __name__ == "__main__":
    raise SystemExit(main())
