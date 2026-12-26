"""Command-line interface for DiveDesk Pro.

Money arguments are integer cents; output is JSON (except
invoice-print, CSV export and backup which print their payload).
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .errors import DiveDeskError
from .io_csv import (backup_to_json, export_customers_csv,
                     export_equipment_csv, export_products_csv,
                     import_customers_csv, import_equipment_csv,
                     import_products_csv, restore_backup)
from .reports import Reports
from .services import DiveService


def _demo_data():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "examples",
                                       "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    for path in candidates:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
    raise DiveDeskError("demo-data.json not found")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="divedesk",
        description="DiveDesk Pro - local-first scuba diving shop "
                    "management")
    parser.add_argument("--db", default=os.environ.get(
        "DIVEDESK_DB", "divedesk.db"),
        help="SQLite database file (default divedesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, **kwargs):
        return sub.add_parser(name, **kwargs)

    p = cmd("serve", help="start the localhost dashboard")
    p.add_argument("--port", type=int, default=8767)
    p.add_argument("--open", action="store_true",
                   help="open the dashboard in a browser")
    cmd("demo-seed", help="load fictional demo data (empty db)")
    cmd("settings", help="show settings")
    p = cmd("set-setting")
    p.add_argument("key")
    p.add_argument("value")

    p = cmd("customer-add")
    p.add_argument("name")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--date-of-birth")
    p.add_argument("--cert-level", default="none")
    p.add_argument("--cert-agency", default="")
    p.add_argument("--cert-number", default="")
    p.add_argument("--nitrox", action="store_true")
    p.add_argument("--logged-dives", type=int, default=0)
    p.add_argument("--suit-size", default="")
    p.add_argument("--medical-form-on")
    p.add_argument("--waiver", action="store_true")
    cmd("customer-list")
    p = cmd("customer-show")
    p.add_argument("customer_id", type=int)
    p = cmd("customer-waiver")
    p.add_argument("customer_id", type=int)
    p = cmd("customer-medical")
    p.add_argument("customer_id", type=int)
    p.add_argument("--on")

    p = cmd("staff-add")
    p.add_argument("name")
    p.add_argument("--role", default="technician")
    p.add_argument("--cert-level", default="none")
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    cmd("staff-list")

    p = cmd("equipment-add")
    p.add_argument("asset_code")
    p.add_argument("equip_type")
    p.add_argument("--brand", default="")
    p.add_argument("--model", default="")
    p.add_argument("--size", default="")
    p.add_argument("--serial", default="")
    p.add_argument("--purchase-cost-cents", type=int, default=0)
    p.add_argument("--rate-half-day-cents", type=int, default=0)
    p.add_argument("--rate-day-cents", type=int, default=0)
    p.add_argument("--rate-weekend-cents", type=int, default=0)
    p.add_argument("--rate-week-cents", type=int, default=0)
    p.add_argument("--deposit-cents", type=int, default=0)
    p.add_argument("--service-due-on")
    p.add_argument("--vip-expires-on")
    p.add_argument("--hydro-expires-on")
    p.add_argument("--tank-volume-l-x10", type=int, default=0)
    p = cmd("equipment-list")
    p.add_argument("--type", dest="equip_type")
    p.add_argument("--status")
    p.add_argument("--size")
    p = cmd("equipment-status")
    p.add_argument("equipment_id", type=int)
    p.add_argument("status")
    p = cmd("availability")
    p.add_argument("start_at")
    p.add_argument("end_at")
    p.add_argument("--type", dest="equip_type")
    p.add_argument("--size")

    cmd("service-seed")
    cmd("service-list")
    p = cmd("service-add")
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("price_cents", type=int)
    p.add_argument("--minutes", type=int, default=30)
    p.add_argument("--resets-service", action="store_true")
    p.add_argument("--extends-vip", action="store_true")
    p.add_argument("--extends-hydro", action="store_true")

    p = cmd("product-add")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("--category", default="other")
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--reorder-point", type=int, default=0)
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--price-cents", type=int, default=0)
    p = cmd("product-list")
    p.add_argument("--low-stock", action="store_true")
    p = cmd("stock-adjust")
    p.add_argument("product_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="adjust")

    p = cmd("rental-create",
            help="items: TAG:plan,TAG:plan (plan optional)")
    p.add_argument("customer_id", type=int)
    p.add_argument("items")
    p.add_argument("start_at")
    p.add_argument("end_at")
    p.add_argument("--planned-max-depth-m", type=int, default=0,
                   help="explicit planned depth; required (>0, "
                        "within MOD/cert limit) for nitrox/trimix "
                        "tanks -- 0 means unspecified")
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    p = cmd("rental-list")
    p.add_argument("--status")
    p = cmd("rental-show")
    p.add_argument("rental_id", type=int)
    for name in ("rental-checkout", "rental-cancel",
                 "rental-return", "deposit-release"):
        p = cmd(name)
        p.add_argument("rental_id", type=int)
    p = cmd("rental-extend")
    p.add_argument("rental_id", type=int)
    p.add_argument("new_end_at")
    p = cmd("rental-return-items",
            help="equipment ids, comma separated")
    p.add_argument("rental_id", type=int)
    p.add_argument("equipment_ids")
    p.add_argument("--condition", default="good")
    p.add_argument("--damage-cents", type=int, default=0)
    p.add_argument("--damage-notes", default="")
    p = cmd("rental-lost")
    p.add_argument("rental_id", type=int)
    p.add_argument("equipment_id", type=int)
    p.add_argument("--charge-cents", type=int)

    p = cmd("job-create", help="services: CODE,CODE parts: SKU:qty")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--equipment-id", type=int)
    p.add_argument("--customer-equipment", default="")
    p.add_argument("--services", default="")
    p.add_argument("--parts", default="")
    p.add_argument("--technician-id", type=int)
    p.add_argument("--promised-on")
    p.add_argument("--rush-fee-cents", type=int, default=0)
    p = cmd("job-list")
    p.add_argument("--status")
    p = cmd("job-show")
    p.add_argument("job_id", type=int)
    p = cmd("job-advance")
    p.add_argument("job_id", type=int)
    p.add_argument("to_status")
    p = cmd("job-qc")
    p.add_argument("job_id", type=int)
    p.add_argument("--passed", action="store_true")
    p.add_argument("--failed", action="store_true")
    p.add_argument("--pressure-bar", type=int, default=0)
    p.add_argument("--notes", default="")
    p = cmd("job-assign")
    p.add_argument("job_id", type=int)
    p.add_argument("technician_id", type=int)
    p = cmd("job-labor")
    p.add_argument("job_id", type=int)
    p.add_argument("minutes", type=int)
    p = cmd("job-part-add")
    p.add_argument("job_id", type=int)
    p.add_argument("sku")
    p.add_argument("--quantity", type=int, default=1)
    p = cmd("job-cancel")
    p.add_argument("job_id", type=int)

    p = cmd("sale-create", help="items: SKU:qty,SKU:qty")
    p.add_argument("items")
    p.add_argument("--customer-id", type=int)
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    cmd("sale-list")
    p = cmd("sale-show")
    p.add_argument("sale_id", type=int)
    p = cmd("sale-return", help="items: SKU:qty,SKU:qty")
    p.add_argument("sale_id", type=int)
    p.add_argument("items")

    p = cmd("fill-create")
    p.add_argument("equipment_id", type=int)
    p.add_argument("--gas", default="air")
    p.add_argument("--o2-x10", type=int)
    p.add_argument("--helium-x10", type=int)
    p.add_argument("--measured-o2-x10", type=int)
    p.add_argument("--customer-id", type=int)
    p.add_argument("--filled-by-id", type=int)
    p.add_argument("--start-pressure-bar", type=int, default=0)
    p.add_argument("--end-pressure-bar", type=int, default=0)
    p.add_argument("--price-cents", type=int)
    p = cmd("fill-list")
    p.add_argument("--gas")
    p.add_argument("--equipment-id", type=int)
    p = cmd("fill-cancel")
    p.add_argument("fill_id", type=int)

    p = cmd("course-create")
    p.add_argument("code")
    p.add_argument("level")
    p.add_argument("instructor_id", type=int)
    p.add_argument("--capacity", type=int, default=8)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--title")
    p.add_argument("--starts-on")
    p.add_argument("--ends-on")
    cmd("course-list")
    p = cmd("course-session-add")
    p.add_argument("course_id", type=int)
    p.add_argument("starts_at")
    p.add_argument("ends_at")
    p.add_argument("--kind", default="classroom")
    p.add_argument("--location", default="")
    p = cmd("course-cancel")
    p.add_argument("course_id", type=int)
    p = cmd("enroll")
    p.add_argument("course_id", type=int)
    p.add_argument("customer_id", type=int)
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    p = cmd("enrollment-list")
    p.add_argument("--course-id", type=int)
    p.add_argument("--customer-id", type=int)
    for name in ("enrollment-cancel", "enrollment-complete"):
        p = cmd(name)
        p.add_argument("enrollment_id", type=int)

    p = cmd("trip-create")
    p.add_argument("title")
    p.add_argument("guide_id", type=int)
    p.add_argument("departs_at")
    p.add_argument("returns_at")
    p.add_argument("--capacity", type=int, default=12)
    p.add_argument("--price-per-seat-cents", type=int, default=0)
    p.add_argument("--max-depth-m", type=int, default=18)
    p.add_argument("--min-cert-level", default="open_water")
    p.add_argument("--site", default="")
    p = cmd("trip-list")
    p.add_argument("--status")
    p = cmd("trip-book")
    p.add_argument("trip_id", type=int)
    p.add_argument("customer_id", type=int)
    p.add_argument("--seats", type=int, default=1)
    p.add_argument("--passenger-ids", default="",
                   help="comma-separated customer ids, one per "
                        "seat beyond the booker")
    p.add_argument("--discount-cents", type=int, default=0)
    p.add_argument("--discount-reason", default="")
    p = cmd("trip-manifest")
    p.add_argument("trip_id", type=int)
    p = cmd("booking-cancel")
    p.add_argument("booking_id", type=int)
    p = cmd("booking-check-in")
    p.add_argument("booking_id", type=int)
    p = cmd("trip-cancel")
    p.add_argument("trip_id", type=int)
    p.add_argument("--weather", action="store_true")
    p.add_argument("--reason", default="")
    p = cmd("trip-complete")
    p.add_argument("trip_id", type=int)

    p = cmd("pay")
    p.add_argument("ref_type")
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--kind", default="charge")
    p = cmd("refund")
    p.add_argument("ref_type")
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--kind", default="charge")
    p = cmd("payments")
    p.add_argument("--ref-type")
    p.add_argument("--ref-id", type=int)

    p = cmd("gift-issue")
    p.add_argument("amount_cents", type=int)
    p.add_argument("--code")
    p.add_argument("--expires-on")
    p = cmd("gift-show")
    p.add_argument("code")
    cmd("gift-list")
    p = cmd("gift-void")
    p.add_argument("code")
    p.add_argument("reason")
    p = cmd("gift-redeem")
    p.add_argument("code")
    p.add_argument("ref_type")
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--kind", default="charge")
    p = cmd("gift-refund")
    p.add_argument("code")
    p.add_argument("ref_type")
    p.add_argument("ref_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--kind", default="charge")

    p = cmd("invoice-create")
    p.add_argument("ref_type")
    p.add_argument("ref_id", type=int)
    p = cmd("invoice-list")
    p.add_argument("--status")
    p = cmd("invoice-void")
    p.add_argument("invoice_id", type=int)
    p.add_argument("reason")
    p = cmd("invoice-print")
    p.add_argument("invoice_id", type=int)

    p = cmd("report")
    p.add_argument("name", choices=(
        "summary", "daily-revenue", "revenue", "utilization",
        "overdue", "service-due", "tank-tests", "fill-log",
        "workload", "payroll", "top-customers", "low-stock",
        "outstanding", "deposits", "gift-liability",
        "profitability", "course-fill", "trip-occupancy"))
    p.add_argument("--days", type=int, default=30)

    p = cmd("export-csv")
    p.add_argument("kind", choices=("customers", "equipment",
                                    "products"))
    p = cmd("import-csv")
    p.add_argument("kind", choices=("customers", "equipment",
                                    "products"))
    p.add_argument("path", help="CSV file, or - for stdin")
    p = cmd("backup")
    p.add_argument("--out", help="write to file instead of stdout")
    p = cmd("restore")
    p.add_argument("path", help="backup JSON file, or - for stdin")
    return parser


def _parse_tag_items(spec):
    items = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            code, plan = part.split(":", 1)
            items.append({"asset_code": code.strip(),
                          "rate_plan": plan.strip()})
        else:
            items.append({"asset_code": part, "rate_plan": "day"})
    return items


def _parse_sku_items(spec):
    items = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            sku, qty = part.split(":", 1)
            items.append({"sku": sku.strip(),
                          "quantity": int(qty)})
        else:
            items.append({"sku": part, "quantity": 1})
    return items


def run(service, args):
    command = args.command
    reports = Reports(service)
    if command == "serve":
        from .web import serve
        return serve(service, port=args.port,
                     open_browser=args.open)
    if command == "demo-seed":
        return service.seed_demo(_demo_data())
    if command == "settings":
        return service.settings()
    if command == "set-setting":
        return service.set_setting(args.key, args.value)
    if command == "customer-add":
        return service.add_customer(
            args.name, phone=args.phone, email=args.email,
            date_of_birth=args.date_of_birth,
            cert_level=args.cert_level, cert_agency=args.cert_agency,
            cert_number=args.cert_number,
            nitrox_certified=args.nitrox,
            logged_dives=args.logged_dives,
            suit_size=args.suit_size,
            medical_form_on=args.medical_form_on,
            waiver_signed=args.waiver)
    if command == "customer-list":
        return service.list_customers()
    if command == "customer-show":
        return service.get_customer(args.customer_id)
    if command == "customer-waiver":
        return service.sign_waiver(args.customer_id)
    if command == "customer-medical":
        return service.record_medical(args.customer_id,
                                      form_on=args.on)
    if command == "staff-add":
        return service.add_staff(
            args.name, role=args.role, cert_level=args.cert_level,
            hourly_rate_cents=args.hourly_rate_cents,
            email=args.email, phone=args.phone)
    if command == "staff-list":
        return service.list_staff()
    if command == "equipment-add":
        return service.add_equipment(
            args.asset_code, args.equip_type, brand=args.brand,
            model=args.model, size_label=args.size,
            serial_number=args.serial,
            purchase_cost_cents=args.purchase_cost_cents,
            rate_half_day_cents=args.rate_half_day_cents,
            rate_day_cents=args.rate_day_cents,
            rate_weekend_cents=args.rate_weekend_cents,
            rate_week_cents=args.rate_week_cents,
            deposit_cents=args.deposit_cents,
            service_due_on=args.service_due_on,
            vip_expires_on=args.vip_expires_on,
            hydro_expires_on=args.hydro_expires_on,
            tank_volume_l_x10=args.tank_volume_l_x10)
    if command == "equipment-list":
        return service.list_equipment(equip_type=args.equip_type,
                                      status=args.status,
                                      size_label=args.size)
    if command == "equipment-status":
        return service.set_equipment_status(args.equipment_id,
                                            args.status)
    if command == "availability":
        return service.search_availability(
            args.start_at, args.end_at, equip_type=args.equip_type,
            size_label=args.size)
    if command == "service-seed":
        return service.seed_service_catalog()
    if command == "service-list":
        return service.list_services()
    if command == "service-add":
        return service.add_service(
            args.code, args.name, args.price_cents,
            estimated_minutes=args.minutes,
            resets_service=args.resets_service,
            extends_vip=args.extends_vip,
            extends_hydro=args.extends_hydro)
    if command == "product-add":
        return service.add_product(
            args.sku, args.name, category=args.category,
            stock=args.stock, reorder_point=args.reorder_point,
            cost_cents=args.cost_cents, price_cents=args.price_cents)
    if command == "product-list":
        return service.list_products(low_stock_only=args.low_stock)
    if command == "stock-adjust":
        return service.adjust_stock(args.product_id, args.delta,
                                    reason=args.reason)
    if command == "rental-create":
        return service.create_rental(
            args.customer_id, _parse_tag_items(args.items),
            args.start_at, args.end_at,
            planned_max_depth_m=args.planned_max_depth_m,
            discount_cents=args.discount_cents,
            discount_reason=args.discount_reason)
    if command == "rental-list":
        return service.list_rentals(status=args.status)
    if command == "rental-show":
        return service.get_rental(args.rental_id)
    if command == "rental-checkout":
        return service.checkout_rental(args.rental_id)
    if command == "rental-cancel":
        return service.cancel_rental(args.rental_id)
    if command == "rental-return":
        return service.return_rental(args.rental_id)
    if command == "deposit-release":
        return service.release_deposit(args.rental_id)
    if command == "rental-extend":
        return service.extend_rental(args.rental_id, args.new_end_at)
    if command == "rental-return-items":
        ids = [int(part) for part in args.equipment_ids.split(",")
               if part.strip()]
        return service.return_items(args.rental_id, [
            {"equipment_id": eid, "condition": args.condition,
             "damage_cents": args.damage_cents if idx == 0 else 0,
             "damage_notes": args.damage_notes if idx == 0 else ""}
            for idx, eid in enumerate(ids)])
    if command == "rental-lost":
        return service.mark_equipment_lost(
            args.rental_id, args.equipment_id,
            charge_cents=args.charge_cents)
    if command == "job-create":
        services = [part.strip() for part in args.services.split(",")
                    if part.strip()]
        return service.create_job(
            customer_id=args.customer_id,
            equipment_id=args.equipment_id,
            customer_equipment=args.customer_equipment,
            services=services, parts=_parse_sku_items(args.parts),
            technician_id=args.technician_id,
            promised_on=args.promised_on,
            rush_fee_cents=args.rush_fee_cents)
    if command == "job-list":
        return service.list_jobs(status=args.status)
    if command == "job-show":
        return service.get_job(args.job_id)
    if command == "job-advance":
        return service.advance_job(args.job_id, args.to_status)
    if command == "job-qc":
        if args.passed == args.failed:
            raise DiveDeskError("give exactly one of --passed/--failed")
        return service.record_qc(args.job_id, passed=args.passed,
                                 pressure_bar=args.pressure_bar,
                                 notes=args.notes)
    if command == "job-assign":
        return service.assign_technician(args.job_id,
                                         args.technician_id)
    if command == "job-labor":
        return service.log_labor(args.job_id, args.minutes)
    if command == "job-part-add":
        return service.add_job_part(args.job_id, sku=args.sku,
                                    quantity=args.quantity)
    if command == "job-cancel":
        return service.cancel_job(args.job_id)
    if command == "sale-create":
        return service.create_sale(
            _parse_sku_items(args.items),
            customer_id=args.customer_id,
            discount_cents=args.discount_cents,
            discount_reason=args.discount_reason)
    if command == "sale-list":
        return service.list_sales()
    if command == "sale-show":
        return service.get_sale(args.sale_id)
    if command == "sale-return":
        return service.return_sale_items(
            args.sale_id, _parse_sku_items(args.items))
    if command == "fill-create":
        return service.create_fill(
            args.equipment_id, gas_type=args.gas,
            o2_percent_x10=args.o2_x10,
            helium_percent_x10=args.helium_x10,
            measured_o2_x10=args.measured_o2_x10,
            customer_id=args.customer_id,
            filled_by_id=args.filled_by_id,
            start_pressure_bar=args.start_pressure_bar,
            end_pressure_bar=args.end_pressure_bar,
            price_cents=args.price_cents)
    if command == "fill-list":
        return service.list_fills(equipment_id=args.equipment_id,
                                  gas_type=args.gas)
    if command == "fill-cancel":
        return service.cancel_fill(args.fill_id)
    if command == "course-create":
        return service.create_course(
            args.code, args.level, args.instructor_id,
            capacity=args.capacity, price_cents=args.price_cents,
            title=args.title, starts_on=args.starts_on,
            ends_on=args.ends_on)
    if command == "course-list":
        return service.list_courses()
    if command == "course-session-add":
        return service.add_session(
            args.course_id, args.starts_at, args.ends_at,
            kind=args.kind, location=args.location)
    if command == "course-cancel":
        return service.cancel_course(args.course_id)
    if command == "enroll":
        return service.enroll(
            args.course_id, args.customer_id,
            discount_cents=args.discount_cents,
            discount_reason=args.discount_reason)
    if command == "enrollment-list":
        return service.list_enrollments(course_id=args.course_id,
                                        customer_id=args.customer_id)
    if command == "enrollment-cancel":
        return service.cancel_enrollment(args.enrollment_id)
    if command == "enrollment-complete":
        return service.complete_enrollment(args.enrollment_id)
    if command == "trip-create":
        return service.create_trip(
            args.title, args.guide_id, args.departs_at,
            args.returns_at, capacity=args.capacity,
            price_per_seat_cents=args.price_per_seat_cents,
            max_depth_m=args.max_depth_m,
            min_cert_level=args.min_cert_level, site_name=args.site)
    if command == "trip-list":
        return service.list_trips(status=args.status)
    if command == "trip-book":
        passengers = [int(part) for part in
                      args.passenger_ids.split(",") if part.strip()]
        return service.book_trip(
            args.trip_id, args.customer_id, seats=args.seats,
            passenger_customer_ids=passengers,
            discount_cents=args.discount_cents,
            discount_reason=args.discount_reason)
    if command == "trip-manifest":
        return service.trip_manifest(args.trip_id)
    if command == "booking-cancel":
        return service.cancel_booking(args.booking_id)
    if command == "booking-check-in":
        return service.check_in_booking(args.booking_id)
    if command == "trip-cancel":
        return service.cancel_trip(args.trip_id,
                                   weather=args.weather,
                                   reason=args.reason)
    if command == "trip-complete":
        return service.complete_trip(args.trip_id)
    if command == "pay":
        return service.record_payment(
            args.ref_type, args.ref_id, args.amount_cents,
            method=args.method, kind=args.kind)
    if command == "refund":
        return service.refund_payment(
            args.ref_type, args.ref_id, args.amount_cents,
            method=args.method, kind=args.kind)
    if command == "payments":
        return service.list_payments(ref_type=args.ref_type,
                                     ref_id=args.ref_id)
    if command == "gift-issue":
        return service.issue_gift_card(
            args.amount_cents, code=args.code,
            expires_on=args.expires_on)
    if command == "gift-show":
        return service.get_gift_card(args.code)
    if command == "gift-list":
        return service.list_gift_cards()
    if command == "gift-void":
        return service.void_gift_card(args.code, args.reason)
    if command == "gift-redeem":
        return service.redeem_gift_card(
            args.code, args.ref_type, args.ref_id, args.amount_cents,
            kind=args.kind)
    if command == "gift-refund":
        return service.refund_to_gift_card(
            args.code, args.ref_type, args.ref_id, args.amount_cents,
            kind=args.kind)
    if command == "invoice-create":
        return service.create_invoice(args.ref_type, args.ref_id)
    if command == "invoice-list":
        return service.list_invoices(status=args.status)
    if command == "invoice-void":
        return service.void_invoice(args.invoice_id, args.reason)
    if command == "invoice-print":
        return ("__text__", service.invoice_text(args.invoice_id))
    if command == "report":
        mapping = {
            "summary": reports.summary,
            "daily-revenue": lambda: reports.daily_revenue(
                days=args.days),
            "revenue": reports.revenue_by_category,
            "utilization": lambda: reports.fleet_utilization(
                days=args.days),
            "overdue": reports.overdue_rentals,
            "service-due": reports.service_due,
            "tank-tests": reports.tank_tests_due,
            "fill-log": lambda: reports.fill_station_log(
                days=args.days),
            "workload": reports.technician_workload,
            "payroll": reports.payroll,
            "top-customers": reports.top_customers,
            "low-stock": reports.low_stock,
            "outstanding": reports.outstanding_balances,
            "deposits": reports.deposits_held,
            "gift-liability": reports.gift_card_liability,
            "profitability": reports.equipment_profitability,
            "course-fill": reports.course_fill_rates,
            "trip-occupancy": reports.trip_occupancy,
        }
        return mapping[args.name]()
    if command == "export-csv":
        exporters = {"customers": export_customers_csv,
                     "equipment": export_equipment_csv,
                     "products": export_products_csv}
        return ("__text__", exporters[args.kind](service))
    if command == "import-csv":
        if args.path == "-":
            text = sys.stdin.read()
        else:
            with open(args.path, encoding="utf-8-sig") as handle:
                text = handle.read()
        importers = {"customers": import_customers_csv,
                     "equipment": import_equipment_csv,
                     "products": import_products_csv}
        result = importers[args.kind](service, text)
        return {"imported": result["imported"]}
    if command == "backup":
        payload = backup_to_json(service)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(payload)
            return {"backup_written": args.out}
        return ("__text__", payload + "\n")
    if command == "restore":
        if args.path == "-":
            text = sys.stdin.read()
        else:
            with open(args.path, encoding="utf-8") as handle:
                text = handle.read()
        return restore_backup(service, text)
    raise DiveDeskError(f"unknown command {command}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = DiveService(args.db)
        result = run(service, args)
    except DiveDeskError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}),
              file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        # Bad item specs (MASK:abc), missing restore/import
        # files, malformed JSON: clean error, no traceback.
        print(json.dumps({"error": str(exc),
                          "code": "VALIDATION"}), file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    if isinstance(result, tuple) and result and result[0] == "__text__":
        sys.stdout.write(result[1])
    elif isinstance(result, int):
        return result
    else:
        print(json.dumps(result, indent=2, default=str))
    return 0
