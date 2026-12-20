"""Command-line interface for OptiDesk Pro.

Money arguments are integer agorot, gross (VAT included) unless an
order is created with ``--vat-exclusive``: ``--price-agorot 54900``
means 549.00 NIS including 18% VAT. Optical powers are diopters in
0.25 steps, e.g. ``--r-sph -2.50 --r-cyl -0.75 --r-axis 180``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, timedelta

from . import reports
from .errors import OptiError
from .io_csv import export_csv, export_snapshot, import_csv, import_snapshot
from .services import (
    APPOINTMENT_STATUSES,
    CLAIM_STATUSES,
    LAB_ORDER_STATUSES,
    LENS_TYPES,
    ORDER_STATUSES,
    PAYMENT_METHODS,
    STOCK_REASONS,
    SUPPLIER_KINDS,
    WAITLIST_STATUSES,
    WARRANTY_COMPONENTS,
    OptiService,
)
from .store import TABLES, Store


def fmt_agorot(agorot) -> str:
    """Format integer agorot as e.g. ``1,234.56 NIS``."""
    if agorot is None:
        return "-"
    sign = "-" if agorot < 0 else ""
    whole, fraction = divmod(abs(agorot), 100)
    return f"{sign}{whole:,}.{fraction:02d} NIS"


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_agorot") and isinstance(value, int):
        return f"{fmt_agorot(value)} ({value})"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def print_rows(rows, empty="No records found.") -> None:
    if not rows:
        print(empty)
        return
    for row in rows:
        print(" | ".join(f"{key}={_fmt_value(key, value)}"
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="optidesk",
        description="OptiDesk Pro - local optical shop management. "
                    "Money is integer agorot, gross (VAT included).")
    parser.add_argument("--db", default="optidesk.db",
                        help="SQLite database file (default optidesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Seed fictional demo data into an empty database")
    sub.add_parser("dashboard", help="Show headline numbers for today")

    serve = sub.add_parser("serve", help="Start the local web dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8767)
    serve.add_argument("--token", default=None,
                       help="Access token (generated and printed if omitted)")

    customer = sub.add_parser("add-customer")
    customer.add_argument("--name", required=True)
    customer.add_argument("--phone", default="")
    customer.add_argument("--email", default="")
    customer.add_argument("--birth-year", type=int)
    customer.add_argument("--address", default="")
    customer.add_argument("--notes", default="")
    customers = sub.add_parser("list-customers")
    customers.add_argument("--search", default="")
    customers.add_argument("--active-only", action="store_true")

    optometrist = sub.add_parser("add-optometrist")
    optometrist.add_argument("--name", required=True)
    optometrist.add_argument("--license-no", default="")
    optometrist.add_argument("--specialties", default="")
    optometrist.add_argument(
        "--working-hours", default=None,
        help='JSON, e.g. {"6":"09:00-19:00","0":"09:00-19:00"}'
             " (0=Monday ... 6=Sunday)")
    sub.add_parser("list-optometrists")

    room = sub.add_parser("add-room")
    room.add_argument("--name", required=True)
    room.add_argument("--equipment", default="")
    sub.add_parser("list-rooms")

    exam = sub.add_parser("add-exam-type")
    exam.add_argument("--name", required=True)
    exam.add_argument("--duration-min", type=int, required=True)
    exam.add_argument("--price-agorot", type=int, required=True)
    exam.add_argument("--no-room", action="store_true")
    sub.add_parser("list-exam-types")

    supplier = sub.add_parser("add-supplier")
    supplier.add_argument("--name", required=True)
    supplier.add_argument("--contact-name", default="")
    supplier.add_argument("--phone", default="")
    supplier.add_argument("--email", default="")
    supplier.add_argument("--kind", default="lab", choices=SUPPLIER_KINDS)
    supplier.add_argument("--notes", default="")
    suppliers = sub.add_parser("list-suppliers")
    suppliers.add_argument("--kind", choices=SUPPLIER_KINDS)

    rx = sub.add_parser("add-prescription")
    rx.add_argument("--customer-id", type=int, required=True)
    rx.add_argument("--r-sph", required=True)
    rx.add_argument("--r-cyl", default="0")
    rx.add_argument("--r-axis", type=int)
    rx.add_argument("--r-add")
    rx.add_argument("--l-sph", required=True)
    rx.add_argument("--l-cyl", default="0")
    rx.add_argument("--l-axis", type=int)
    rx.add_argument("--l-add")
    rx.add_argument("--pd-mm")
    rx.add_argument("--prescriber", default="")
    rx.add_argument("--issued-on")
    rx.add_argument("--expires-on")
    rx.add_argument("--valid-months", type=int, default=24)
    rx.add_argument("--notes", default="")
    rxs = sub.add_parser("list-prescriptions")
    rxs.add_argument("--customer-id", type=int)
    latest = sub.add_parser("latest-prescription")
    latest.add_argument("--customer-id", type=int, required=True)
    recalls = sub.add_parser("recalls")
    recalls.add_argument("--within-days", type=int, default=30)

    frame = sub.add_parser("add-frame")
    frame.add_argument("--brand", required=True)
    frame.add_argument("--model", required=True)
    frame.add_argument("--price-agorot", type=int, required=True)
    frame.add_argument("--color", default="")
    frame.add_argument("--size", default="")
    frame.add_argument("--sku", default="")
    frame.add_argument("--supplier-id", type=int)
    frame.add_argument("--cost-agorot", type=int, default=0)
    frame.add_argument("--stock-qty", type=int, default=0)
    frame.add_argument("--reorder-level", type=int, default=1)
    frames = sub.add_parser("list-frames")
    frames.add_argument("--search", default="")
    frames.add_argument("--active-only", action="store_true")
    stock = sub.add_parser("adjust-stock")
    stock.add_argument("--frame-id", type=int, required=True)
    stock.add_argument("--delta", type=int, required=True)
    stock.add_argument("--reason", default="adjustment",
                       choices=STOCK_REASONS)
    stock.add_argument("--note", default="")
    movements = sub.add_parser("list-stock-movements")
    movements.add_argument("--frame-id", type=int)
    sub.add_parser("low-stock")

    lens = sub.add_parser("add-lens")
    lens.add_argument("--name", required=True)
    lens.add_argument("--price-agorot", type=int, required=True)
    lens.add_argument("--lens-type", default="single", choices=LENS_TYPES)
    lens.add_argument("--refractive-index", default="1.50")
    lens.add_argument("--coatings", default="")
    lens.add_argument("--supplier-id", type=int)
    lens.add_argument("--cost-agorot", type=int, default=0)
    lenses = sub.add_parser("list-lenses")
    lenses.add_argument("--lens-type", choices=LENS_TYPES)

    order = sub.add_parser("create-order")
    order.add_argument("--customer-id", type=int, required=True)
    order.add_argument("--prescription-id", type=int)
    order.add_argument("--frame-id", type=int)
    order.add_argument("--lens-id", type=int)
    order.add_argument("--lens-qty", type=int, default=2)
    order.add_argument(
        "--extras", default=None,
        help='JSON list, e.g. [{"description":"Case","qty":1,'
             '"unit_price_agorot":4900}]')
    order.add_argument("--discount-agorot", type=int, default=0)
    order.add_argument("--vat-exclusive", action="store_true",
                       help="Prices are net; VAT is added on top")
    order.add_argument("--deposit-agorot", type=int, default=0)
    order.add_argument("--deposit-method", default="cash",
                       choices=PAYMENT_METHODS)
    order.add_argument("--promised-on")
    order.add_argument("--due-on")
    order.add_argument("--notes", default="")
    orders = sub.add_parser("list-orders")
    orders.add_argument("--customer-id", type=int)
    orders.add_argument("--status", choices=ORDER_STATUSES)
    show_order = sub.add_parser("show-order")
    show_order.add_argument("--order-id", type=int, required=True)
    order_status = sub.add_parser("order-status")
    order_status.add_argument("--order-id", type=int, required=True)
    order_status.add_argument("--status", required=True,
                              choices=ORDER_STATUSES)
    order_status.add_argument("--frame-warranty-months", type=int,
                              default=12)
    order_status.add_argument("--lens-warranty-months", type=int,
                              default=24)
    order_status.add_argument("--delivered-on")

    lab = sub.add_parser("create-lab-order")
    lab.add_argument("--order-id", type=int, required=True)
    lab.add_argument("--supplier-id", type=int, required=True)
    lab.add_argument("--reference", default="")
    lab.add_argument("--expected-on")
    lab.add_argument("--cost-agorot", type=int, default=0)
    lab.add_argument("--notes", default="")
    lab_status = sub.add_parser("lab-order-status")
    lab_status.add_argument("--lab-order-id", type=int, required=True)
    lab_status.add_argument("--status", required=True,
                            choices=LAB_ORDER_STATUSES)
    lab_status.add_argument("--on-date")
    labs = sub.add_parser("list-lab-orders")
    labs.add_argument("--status", choices=LAB_ORDER_STATUSES)
    labs.add_argument("--supplier-id", type=int)
    labs.add_argument("--order-id", type=int)

    for name in ("pay", "deposit", "refund"):
        pay = sub.add_parser(name)
        pay.add_argument("--order-id", type=int, required=True)
        pay.add_argument("--amount-agorot", type=int, required=True)
        pay.add_argument("--method", default="cash",
                         choices=PAYMENT_METHODS)
        pay.add_argument("--note", default="")
    payments = sub.add_parser("list-payments")
    payments.add_argument("--order-id", type=int)

    warranty = sub.add_parser("show-warranty")
    warranty.add_argument("--order-id", type=int, required=True)
    claim = sub.add_parser("open-claim")
    claim.add_argument("--order-id", type=int, required=True)
    claim.add_argument("--component", required=True,
                       choices=WARRANTY_COMPONENTS)
    claim.add_argument("--description", required=True)
    claim.add_argument("--opened-on")
    claim.add_argument("--notes", default="")
    claim_status = sub.add_parser("claim-status")
    claim_status.add_argument("--claim-id", type=int, required=True)
    claim_status.add_argument("--status", required=True,
                              choices=CLAIM_STATUSES)
    claims = sub.add_parser("list-claims")
    claims.add_argument("--status", choices=CLAIM_STATUSES)
    claims.add_argument("--order-id", type=int)

    book = sub.add_parser("book")
    book.add_argument("--customer-id", type=int, required=True)
    book.add_argument("--optometrist-id", type=int, required=True)
    book.add_argument("--exam-type-id", type=int, required=True)
    book.add_argument("--room-id", type=int)
    book.add_argument("--start", required=True,
                      help='"YYYY-MM-DD HH:MM"')
    book.add_argument("--notes", default="")
    book.add_argument("--ignore-working-hours", action="store_true")
    appointments = sub.add_parser("list-appointments")
    appointments.add_argument("--date-from")
    appointments.add_argument("--date-to")
    appointments.add_argument("--status", choices=APPOINTMENT_STATUSES)
    appointments.add_argument("--customer-id", type=int)
    appointments.add_argument("--optometrist-id", type=int)
    for name in ("complete-appointment", "cancel-appointment",
                 "no-show"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--appointment-id", type=int, required=True)
    reschedule = sub.add_parser("reschedule")
    reschedule.add_argument("--appointment-id", type=int, required=True)
    reschedule.add_argument("--start", required=True)
    reschedule.add_argument("--ignore-working-hours", action="store_true")

    waitlist = sub.add_parser("waitlist-add")
    waitlist.add_argument("--customer-id", type=int, required=True)
    waitlist.add_argument("--exam-type-id", type=int, required=True)
    waitlist.add_argument("--preferred-date", required=True)
    waitlist.add_argument("--optometrist-id", type=int)
    waitlist.add_argument("--notes", default="")
    waitlists = sub.add_parser("list-waitlist")
    waitlists.add_argument("--status", default="waiting",
                           choices=WAITLIST_STATUSES)
    promote = sub.add_parser("waitlist-promote")
    promote.add_argument("--waitlist-id", type=int, required=True)
    promote.add_argument("--start", required=True)
    promote.add_argument("--optometrist-id", type=int, required=True)
    promote.add_argument("--room-id", type=int)
    promote.add_argument("--ignore-working-hours", action="store_true")

    report = sub.add_parser("report")
    report.add_argument("name", choices=(
        "dashboard", "sales", "sales-by-month", "best-frames",
        "pipeline", "arrears", "recall", "low-stock", "inventory",
        "lab-overdue", "appointments", "warranties", "statement"))
    report.add_argument("--date-from")
    report.add_argument("--date-to")
    report.add_argument("--days", type=int, default=30)
    report.add_argument("--limit", type=int, default=10)
    report.add_argument("--customer-id", type=int)

    export_cmd = sub.add_parser("export-csv")
    export_cmd.add_argument("--table", required=True, choices=TABLES)
    export_cmd.add_argument("--out")
    import_cmd = sub.add_parser("import-csv")
    import_cmd.add_argument("--table", required=True, choices=TABLES)
    import_cmd.add_argument("--file", required=True)
    snapshot_out = sub.add_parser("export-snapshot")
    snapshot_out.add_argument("--out")
    snapshot_in = sub.add_parser("import-snapshot")
    snapshot_in.add_argument("--file", required=True)
    return parser


def _read_file(path) -> str:
    try:
        # utf-8-sig accepts files with or without a UTF-8 BOM
        # (spreadsheets commonly write one).
        with open(path, encoding="utf-8-sig") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise OptiError(f"Cannot read {path}: {exc}") from exc


def _write_output(text, out) -> None:
    if out:
        try:
            with open(out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise OptiError(f"Cannot write {out}: {exc}") from exc
        print(f"Wrote {out}")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _run_report(store, args) -> None:
    if args.name == "dashboard":
        print_value(reports.dashboard(store))
    elif args.name == "sales":
        print_value(reports.sales(store, args.date_from, args.date_to))
    elif args.name == "sales-by-month":
        print_rows(reports.sales_by_month(store))
    elif args.name == "best-frames":
        print_rows(reports.best_selling_frames(
            store, limit=args.limit, date_from=args.date_from,
            date_to=args.date_to))
    elif args.name == "pipeline":
        print_value(reports.order_pipeline(store))
    elif args.name == "arrears":
        print_value(reports.arrears(store))
    elif args.name == "recall":
        print_rows(reports.recall_list(store, within_days=args.days),
                   empty="No prescriptions due for recall.")
    elif args.name == "low-stock":
        print_rows(reports.low_stock(store), empty="No low-stock frames.")
    elif args.name == "inventory":
        print_value(reports.inventory_value(store))
    elif args.name == "lab-overdue":
        print_rows(reports.lab_overdue(store),
                   empty="No overdue lab orders.")
    elif args.name == "appointments":
        print_value(reports.appointment_outcomes(
            store, args.date_from, args.date_to))
    elif args.name == "warranties":
        print_value(reports.warranty_summary(store))
    elif args.name == "statement":
        if args.customer_id is None:
            raise OptiError("report statement requires --customer-id.")
        print_value(reports.customer_statement(store, args.customer_id))


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        with Store(args.db) as store:
            service = OptiService(store)
            command = args.command
            if command == "demo":
                counts = service.seed_demo()
                print(f"Demo data seeded into {args.db}:")
                print_value(counts)
            elif command == "dashboard":
                print_value(reports.dashboard(store))
            elif command == "serve":
                from .web import serve
                serve(store, host=args.host, port=args.port,
                      token=args.token)
            elif command == "add-customer":
                print(f"customer_id={service.add_customer(
                    args.name, phone=args.phone, email=args.email,
                    birth_year=args.birth_year, address=args.address,
                    notes=args.notes)}")
            elif command == "list-customers":
                print_rows(service.list_customers(
                    active_only=args.active_only, search=args.search))
            elif command == "add-optometrist":
                print(f"optometrist_id={service.add_optometrist(
                    args.name, license_no=args.license_no,
                    specialties=args.specialties,
                    working_hours=args.working_hours)}")
            elif command == "list-optometrists":
                print_rows(service.list_optometrists())
            elif command == "add-room":
                print(f"room_id={service.add_room(args.name, args.equipment)}")
            elif command == "list-rooms":
                print_rows(service.list_rooms())
            elif command == "add-exam-type":
                print(f"exam_type_id={service.add_exam_type(
                    args.name, args.duration_min, args.price_agorot,
                    requires_room=not args.no_room)}")
            elif command == "list-exam-types":
                print_rows(service.list_exam_types())
            elif command == "add-supplier":
                print(f"supplier_id={service.add_supplier(
                    args.name, contact_name=args.contact_name,
                    phone=args.phone, email=args.email, kind=args.kind,
                    notes=args.notes)}")
            elif command == "list-suppliers":
                print_rows(service.list_suppliers(kind=args.kind))
            elif command == "add-prescription":
                print(f"prescription_id={service.add_prescription(
                    args.customer_id, args.r_sph, args.l_sph,
                    r_cyl=args.r_cyl, r_axis=args.r_axis, r_add=args.r_add,
                    l_cyl=args.l_cyl, l_axis=args.l_axis, l_add=args.l_add,
                    pd_mm=args.pd_mm, prescriber=args.prescriber,
                    issued_on=args.issued_on, expires_on=args.expires_on,
                    valid_months=args.valid_months, notes=args.notes)}")
            elif command == "list-prescriptions":
                print_rows(service.list_prescriptions(args.customer_id))
            elif command == "latest-prescription":
                latest = service.latest_prescription(args.customer_id)
                if latest is None:
                    print("No prescription on file.")
                else:
                    print_value(latest)
            elif command == "recalls":
                print_rows(
                    service.expiring_prescriptions(
                        within_days=args.within_days),
                    empty="No prescriptions due for recall.")
            elif command == "add-frame":
                print(f"frame_id={service.add_frame(
                    args.brand, args.model, args.price_agorot,
                    color=args.color, size=args.size, sku=args.sku,
                    supplier_id=args.supplier_id,
                    cost_agorot=args.cost_agorot,
                    stock_qty=args.stock_qty,
                    reorder_level=args.reorder_level)}")
            elif command == "list-frames":
                print_rows(service.list_frames(
                    active_only=args.active_only, search=args.search))
            elif command == "adjust-stock":
                print_value(service.adjust_stock(
                    args.frame_id, args.delta, reason=args.reason,
                    note=args.note))
            elif command == "list-stock-movements":
                print_rows(service.list_stock_movements(args.frame_id))
            elif command == "low-stock":
                print_rows(service.low_stock_frames(),
                           empty="No low-stock frames.")
            elif command == "add-lens":
                print(f"lens_id={service.add_lens(
                    args.name, args.price_agorot, lens_type=args.lens_type,
                    refractive_index=args.refractive_index,
                    coatings=args.coatings, supplier_id=args.supplier_id,
                    cost_agorot=args.cost_agorot)}")
            elif command == "list-lenses":
                print_rows(service.list_lenses(lens_type=args.lens_type))
            elif command == "create-order":
                extras = None
                if args.extras:
                    try:
                        extras = json.loads(args.extras)
                    except ValueError:
                        raise OptiError(
                            "--extras must be a JSON list.") from None
                print_value(service.create_order(
                    args.customer_id,
                    prescription_id=args.prescription_id,
                    frame_id=args.frame_id, lens_id=args.lens_id,
                    lens_qty=args.lens_qty, extras=extras,
                    discount_agorot=args.discount_agorot,
                    vat_inclusive=not args.vat_exclusive,
                    deposit_agorot=args.deposit_agorot,
                    deposit_method=args.deposit_method,
                    promised_on=args.promised_on, due_on=args.due_on,
                    notes=args.notes))
            elif command == "list-orders":
                print_rows(service.list_orders(
                    customer_id=args.customer_id, status=args.status))
            elif command == "show-order":
                print_value(service.get_order(args.order_id))
            elif command == "order-status":
                print_value(service.set_order_status(
                    args.order_id, args.status,
                    frame_warranty_months=args.frame_warranty_months,
                    lens_warranty_months=args.lens_warranty_months,
                    delivered_on=args.delivered_on))
            elif command == "create-lab-order":
                print(f"lab_order_id={service.create_lab_order(
                    args.order_id, args.supplier_id,
                    reference=args.reference, expected_on=args.expected_on,
                    cost_agorot=args.cost_agorot, notes=args.notes)}")
            elif command == "lab-order-status":
                print_value(service.set_lab_order_status(
                    args.lab_order_id, args.status, on_date=args.on_date))
            elif command == "list-lab-orders":
                print_rows(service.list_lab_orders(
                    status=args.status, supplier_id=args.supplier_id,
                    order_id=args.order_id))
            elif command == "pay":
                print(f"payment_id={service.record_payment(
                    args.order_id, args.amount_agorot, method=args.method,
                    note=args.note)}")
            elif command == "deposit":
                print(f"payment_id={service.record_deposit(
                    args.order_id, args.amount_agorot, method=args.method,
                    note=args.note or 'Deposit')}")
            elif command == "refund":
                print(f"payment_id={service.record_refund(
                    args.order_id, args.amount_agorot, method=args.method,
                    note=args.note)}")
            elif command == "list-payments":
                print_rows(service.list_payments(args.order_id))
            elif command == "show-warranty":
                warranty = service.get_warranty(args.order_id)
                if warranty is None:
                    print("No warranty (order not delivered).")
                else:
                    print_value(warranty)
            elif command == "open-claim":
                print(f"warranty_claim_id={service.open_warranty_claim(
                    args.order_id, args.component, args.description,
                    opened_on=args.opened_on, notes=args.notes)}")
            elif command == "claim-status":
                print_value(service.set_claim_status(
                    args.claim_id, args.status))
            elif command == "list-claims":
                print_rows(service.list_warranty_claims(
                    status=args.status, order_id=args.order_id))
            elif command == "book":
                print(f"appointment_id={service.book_appointment(
                    args.customer_id, args.optometrist_id,
                    args.exam_type_id, args.start, room_id=args.room_id,
                    notes=args.notes,
                    enforce_working_hours=not args.ignore_working_hours)}")
            elif command == "list-appointments":
                print_rows(service.list_appointments(
                    date_from=args.date_from, date_to=args.date_to,
                    status=args.status, customer_id=args.customer_id,
                    optometrist_id=args.optometrist_id))
            elif command == "complete-appointment":
                print_value(service.complete_appointment(
                    args.appointment_id))
            elif command == "cancel-appointment":
                print_value(service.cancel_appointment(
                    args.appointment_id))
            elif command == "no-show":
                print_value(service.mark_no_show(args.appointment_id))
            elif command == "reschedule":
                print_value(service.reschedule_appointment(
                    args.appointment_id, args.start,
                    enforce_working_hours=not args.ignore_working_hours))
            elif command == "waitlist-add":
                print(f"waitlist_id={service.add_waitlist(
                    args.customer_id, args.exam_type_id,
                    args.preferred_date,
                    optometrist_id=args.optometrist_id, notes=args.notes)}")
            elif command == "list-waitlist":
                print_rows(service.list_waitlist(status=args.status))
            elif command == "waitlist-promote":
                print(f"appointment_id={service.promote_waitlist(
                    args.waitlist_id, args.start, args.optometrist_id,
                    room_id=args.room_id,
                    enforce_working_hours=not args.ignore_working_hours)}")
            elif command == "report":
                _run_report(store, args)
            elif command == "export-csv":
                _write_output(export_csv(store, args.table), args.out)
            elif command == "import-csv":
                count = import_csv(store, args.table, _read_file(args.file))
                print(f"Imported {count} row(s) into {args.table}.")
            elif command == "export-snapshot":
                _write_output(export_snapshot(store), args.out)
            elif command == "import-snapshot":
                counts = import_snapshot(store, _read_file(args.file))
                print("Snapshot imported:")
                print_value(counts)
            else:  # pragma: no cover - argparse restricts choices
                parser.error(f"Unknown command {command}")
    except OptiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OverflowError as exc:
        # Out-of-range numeric input that reached SQLite/Python int
        # conversion: report cleanly instead of a traceback.
        print(f"Error: value out of range: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError) as exc:
        # e.g. database locked by another process, or the dashboard
        # port is already in use.
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
