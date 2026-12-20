"""Command-line interface for NailDesk Pro.

All money arguments are integer cents. Output is JSON (except CSV
export and serve) so it can be piped into other tools.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import timedelta

from .errors import NailError, ValidationError
from .io_csv import (IMPORTERS, export_csv, read_backup_file,
                     restore_backup, write_backup)
from .reports import Reports
from .services import NailService
from .web import serve as serve_web

REPORTS = ("summary", "revenue", "utilization", "no-show",
           "membership-liability", "retail", "rebooking", "service-mix",
           "payroll", "compliance", "inventory", "balances")


def _demo_path(explicit=None):
    if explicit:
        return explicit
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
    raise ValidationError("demo-data.json not found; pass its path")


def seed_demo(service, path=None):
    """Seed fictional demo data dated relative to today. Idempotent."""
    if service.store.get_setting("demo_seeded", "0") == "1":
        return {"already_seeded": True}
    with open(_demo_path(path), encoding="utf-8") as handle:
        data = json.load(handle)
    demo_emails = {item.get("email") for item in data.get("clients", [])}
    existing_emails = {c["email"] for c in service.store.all("clients")}
    if demo_emails and demo_emails <= existing_emails:
        with service.store.transaction():
            service.store.set_setting("demo_seeded", "1")
        return {"already_seeded": True}
    with service.store.transaction():
        return _seed_demo_inner(service, data)


def _seed_demo_inner(service, data):
    today = service.today()
    for key, value in data.get("settings", {}).items():
        service.set_setting(key, value)
    products = {}
    for item in data.get("products", []):
        item = dict(item)
        days = item.pop("expires_in_days", None)
        if days is not None:
            item["expires_on"] = (today + timedelta(days=days)).isoformat()
        products[item["sku"]] = service.add_product(**item)["id"]
    stations = {}
    for item in data.get("stations", []):
        station = service.add_station(**item)
        stations[item["name"]] = station["id"]
        if item.get("sterilization_required", True):
            service.log_sterilization(station["id"], method="autoclave",
                                      performed_on=today.isoformat(),
                                      cycle_id="DEMO-1", operator="Demo")
    technicians = {}
    for item in data.get("technicians", []):
        item = dict(item)
        for field in ("license_expires_on", "hygiene_cert_expires_on"):
            days = item.pop(field + "_days", None)
            if days is not None:
                item[field] = (today + timedelta(days=days)).isoformat()
        technicians[item["name"]] = service.add_technician(**item)["id"]
    services = {}
    for item in data.get("services", []):
        services[item["name"]] = service.add_service(**item)["id"]
    clients = {}
    for item in data.get("clients", []):
        item = dict(item)
        years = item.pop("age_years", None)
        if years is not None:
            try:
                dob = today.replace(year=today.year - years)
            except ValueError:  # Feb 29
                dob = today.replace(year=today.year - years, day=28)
            item["date_of_birth"] = dob.isoformat()
        if item.pop("consent_signed_days_ago", None) is not None:
            item["consent_signed_on"] = today.isoformat()
        clients[item["name"]] = service.add_client(**item)["id"]
    appointments = []
    for item in data.get("appointments", []):
        starts = (service.now() + timedelta(
            days=item.get("days_ahead", 1))).replace(
                hour=item.get("hour", 10), minute=item.get("minute", 0))
        appt = service.book_appointment(
            clients[item["client"]], technicians[item["technician"]],
            services[item["service"]],
            starts.strftime("%Y-%m-%d %H:%M"),
            station_id=stations.get(item.get("station")))
        if item.get("pay_deposit") and appt["deposit_required_cents"]:
            appt = service.pay_deposit(appt["id"],
                                       appt["deposit_required_cents"])
        appointments.append(appt["id"])
    service.store.set_setting("demo_seeded", "1")
    return {"already_seeded": False, "clients": len(clients),
            "technicians": len(technicians), "stations": len(stations),
            "services": len(services), "products": len(products),
            "appointments": appointments}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="naildesk",
        description="NailDesk Pro - local nail salon management. "
                    "Money arguments are integer cents.")
    parser.add_argument("--db", default="naildesk.db",
                        help="SQLite database file (default naildesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create/open the database")
    seed = sub.add_parser("seed-demo", help="load fictional demo data")
    seed.add_argument("--path", default=None)
    serve = sub.add_parser("serve", help="start the localhost dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8767)
    serve.add_argument("--open", action="store_true", dest="open_browser")
    serve.add_argument(
        "--allow-remote", action="store_true",
        help="acknowledge exposing the unauthenticated dashboard "
             "beyond this computer (required for non-loopback --host)")

    settings = sub.add_parser("settings", help="show or change settings")
    settings.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"))

    client = sub.add_parser("client", help="client operations")
    csub = client.add_subparsers(dest="action", required=True)
    add = csub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--email", default="")
    add.add_argument("--phone", default="")
    add.add_argument("--dob", default="")
    add.add_argument("--allergies", default="")
    add.add_argument("--medical-flags", default="")
    add.add_argument("--medical-clearance", action="store_true")
    add.add_argument("--guardian-name", default="")
    add.add_argument("--guardian-consent", action="store_true")
    add.add_argument("--consent-signed-on", default="")
    add.add_argument("--preferred-shape", default="")
    add.add_argument("--preferred-colors", default="")
    add.add_argument("--notes", default="")
    csub.add_parser("list")
    consent = csub.add_parser("consent")
    consent.add_argument("client_id", type=int)
    consent.add_argument("--signed-on", default=None)

    tech = sub.add_parser("technician", help="technician operations")
    tsub = tech.add_subparsers(dest="action", required=True)
    add = tsub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--email", default="")
    add.add_argument("--phone", default="")
    add.add_argument("--skills", default="")
    add.add_argument("--hourly-rate-cents", type=int, default=0)
    add.add_argument("--commission-bps", type=int, default=0)
    add.add_argument("--license-expires-on", default="")
    add.add_argument("--hygiene-cert-expires-on", default="")
    add.add_argument("--days-off", default="")
    add.add_argument(
        "--availability-json", default="",
        help="weekly windows as JSON; omitted/empty means the "
             "technician is bookable at any hour")
    tsub.add_parser("list")

    station = sub.add_parser("station", help="station operations")
    ssub = station.add_subparsers(dest="action", required=True)
    add = ssub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--type", default="manicure-table", dest="station_type")
    add.add_argument("--no-sterilization", action="store_true")
    add.add_argument("--lamp-bulb-hours", type=int, default=0)
    add.add_argument("--lamp-bulb-max-hours", type=int, default=None)
    add.add_argument("--maintenance-due-on", default="")
    add.add_argument("--filter-due-on", default="")
    ssub.add_parser("list")
    ster = ssub.add_parser("sterilize")
    ster.add_argument("station_id", type=int)
    ster.add_argument("--method", default="autoclave")
    ster.add_argument("--result", default="pass")
    ster.add_argument("--performed-on", default=None)
    ster.add_argument("--cycle-id", default="")
    ster.add_argument("--operator", default="")
    maint = ssub.add_parser("maintain")
    maint.add_argument("station_id", type=int)
    maint.add_argument("--kind", default="general")
    maint.add_argument("--performed-on", default=None)
    maint.add_argument("--next-due-on", default="")
    lamp = ssub.add_parser("lamp-hours")
    lamp.add_argument("station_id", type=int)
    lamp.add_argument("hours", type=int)
    comp = ssub.add_parser("compliance")
    comp.add_argument("station_id", type=int)

    svc_cmd = sub.add_parser("service", help="service catalog")
    vsub = svc_cmd.add_subparsers(dest="action", required=True)
    add = vsub.add_parser("add")
    add.add_argument("name")
    add.add_argument("kind")
    add.add_argument("--duration-minutes", type=int, default=60)
    add.add_argument("--buffer-minutes", type=int, default=0)
    add.add_argument("--price-cents", type=int, default=0)
    add.add_argument("--deposit-percent", type=int, default=None)
    add.add_argument("--no-deposit", action="store_true")
    add.add_argument("--no-consent", action="store_true")
    add.add_argument("--chemicals", default=None)
    add.add_argument("--fill-cycle-weeks", type=int, default=0)
    vsub.add_parser("list")

    appt = sub.add_parser("appointment", help="appointment operations")
    asub = appt.add_subparsers(dest="action", required=True)
    book = asub.add_parser("book")
    book.add_argument("client_id", type=int)
    book.add_argument("technician_id", type=int)
    book.add_argument("service_id", type=int)
    book.add_argument("starts_at", help="'YYYY-MM-DD HH:MM'")
    book.add_argument("--station-id", type=int, default=None)
    book.add_argument("--membership-id", type=int, default=None)
    book.add_argument("--notes", default="")
    recur = asub.add_parser("book-recurring")
    recur.add_argument("client_id", type=int)
    recur.add_argument("technician_id", type=int)
    recur.add_argument("service_id", type=int)
    recur.add_argument("starts_at")
    recur.add_argument("--station-id", type=int, default=None)
    recur.add_argument("--occurrences", type=int, default=4)
    recur.add_argument("--interval-weeks", type=int, default=None)
    recur.add_argument("--membership-id", type=int, default=None)
    asub.add_parser("list").add_argument("--status", default="")
    dep = asub.add_parser("pay-deposit")
    dep.add_argument("appointment_id", type=int)
    dep.add_argument("amount_cents", type=int)
    dep.add_argument("--method", default="card")
    dep.add_argument("--gift-card-code", default="")
    cancel = asub.add_parser("cancel")
    cancel.add_argument("appointment_id", type=int)
    cancel.add_argument("--reason", default="")
    noshow = asub.add_parser("no-show")
    noshow.add_argument("appointment_id", type=int)
    resched = asub.add_parser("reschedule")
    resched.add_argument("appointment_id", type=int)
    resched.add_argument("new_starts_at")
    resched.add_argument("--station-id", type=int, default=None)
    complete = asub.add_parser("complete")
    complete.add_argument("appointment_id", type=int)
    complete.add_argument("--single-use-confirmed", action="store_true")
    complete.add_argument("--chemical-lots", default="")
    complete.add_argument("--consume-product-id", type=int, action="append",
                          default=[])
    invoice = asub.add_parser("invoice")
    invoice.add_argument("appointment_id", type=int)
    invoice.add_argument("--no-deposit", action="store_true")
    invoice.add_argument(
        "--extras-only", action="store_true",
        help="extras invoice (needs --extra-line) for a visit that "
             "already has its visit invoice")
    invoice.add_argument(
        "--extra-line", action="append", default=[],
        help="'description|qty|unit_price_cents' optionally "
             "'|product_id|technician_id'")

    wait = sub.add_parser("waitlist", help="waitlist operations")
    wsub = wait.add_subparsers(dest="action", required=True)
    add = wsub.add_parser("add")
    add.add_argument("client_id", type=int)
    add.add_argument("service_id", type=int)
    add.add_argument("desired_on")
    add.add_argument("--technician-id", type=int, default=None)
    add.add_argument("--window-start", default="")
    add.add_argument("--window-end", default="")
    wsub.add_parser("list").add_argument("--status", default="")
    status = wsub.add_parser("status")
    status.add_argument("waitlist_id", type=int)
    status.add_argument("status")
    wbook = wsub.add_parser("book")
    wbook.add_argument("waitlist_id", type=int)
    wbook.add_argument("technician_id", type=int)
    wbook.add_argument("starts_at")
    wbook.add_argument("--station-id", type=int, default=None)
    wbook.add_argument(
        "--override", action="store_true",
        help="book despite queue order / desired date / window / "
             "technician preference mismatch")

    member = sub.add_parser("membership", help="prepaid pack operations")
    msub = member.add_subparsers(dest="action", required=True)
    buy = msub.add_parser("buy")
    buy.add_argument("client_id", type=int)
    buy.add_argument("name")
    buy.add_argument("total_credits", type=int)
    buy.add_argument("price_cents", type=int)
    buy.add_argument("--method", default="card")
    buy.add_argument("--gift-card-code", default="")
    buy.add_argument("--service-kind", default="")
    buy.add_argument("--valid-days", type=int, default=None)
    msub.add_parser("list").add_argument("--client-id", type=int,
                                         default=None)
    freeze = msub.add_parser("freeze")
    freeze.add_argument("membership_id", type=int)
    freeze.add_argument("frozen_until")
    unfreeze = msub.add_parser("unfreeze")
    unfreeze.add_argument("membership_id", type=int)
    redeem = msub.add_parser("redeem")
    redeem.add_argument("membership_id", type=int)
    redeem.add_argument("appointment_id", type=int)
    ledger = msub.add_parser("ledger")
    ledger.add_argument("membership_id", type=int)
    msub.add_parser("expire")

    product = sub.add_parser("product", help="inventory operations")
    psub = product.add_subparsers(dest="action", required=True)
    add = psub.add_parser("add")
    add.add_argument("sku")
    add.add_argument("name")
    add.add_argument("--category", default="other")
    add.add_argument("--brand", default="")
    add.add_argument("--color", default="")
    add.add_argument("--lot", default="")
    add.add_argument("--expires-on", default="")
    add.add_argument("--single-use", action="store_true")
    add.add_argument("--price-cents", type=int, default=0)
    add.add_argument("--cost-cents", type=int, default=0)
    add.add_argument("--stock-qty", type=int, default=0)
    add.add_argument("--low-stock-threshold", type=int, default=0)
    psub.add_parser("list")
    psub.add_parser("low-stock")
    psub.add_parser("expired")
    adjust = psub.add_parser("adjust")
    adjust.add_argument("product_id", type=int)
    adjust.add_argument("delta", type=int)
    adjust.add_argument("--reason", default="adjustment")
    sell = psub.add_parser("sell")
    sell.add_argument("client_id", type=int)
    sell.add_argument("product_id", type=int)
    sell.add_argument("--qty", type=int, default=1)
    sell.add_argument("--method", default="cash")
    sell.add_argument("--gift-card-code", default="")

    gift = sub.add_parser("gift-card", help="gift card operations")
    gsub = gift.add_subparsers(dest="action", required=True)
    create = gsub.add_parser("create")
    create.add_argument("code")
    create.add_argument("amount_cents", type=int)
    create.add_argument("--expires-on", default="")
    create.add_argument("--method", default="cash")
    gsub.add_parser("list")

    inv = sub.add_parser("invoice", help="invoice operations")
    isub = inv.add_subparsers(dest="action", required=True)
    create = isub.add_parser("create")
    create.add_argument("client_id", type=int)
    create.add_argument("--line", action="append", required=True,
                        help="'description|qty|unit_price_cents' "
                             "optionally '|product_id|technician_id'")
    create.add_argument("--appointment-id", type=int, default=None)
    create.add_argument("--membership-id", type=int, default=None)
    create.add_argument("--apply-deposit", action="store_true")
    create.add_argument("--apply-membership", action="store_true")
    create.add_argument(
        "--extras-only", action="store_true",
        help="extras invoice for an appointment that already has "
             "its visit invoice (no deposit/membership application)")
    create.add_argument("--vat-bps", type=int, default=None)
    show = isub.add_parser("show")
    show.add_argument("invoice_id", type=int)
    isub.add_parser("list")
    pay = isub.add_parser("pay")
    pay.add_argument("invoice_id", type=int)
    pay.add_argument("amount_cents", type=int)
    pay.add_argument("--method", default="cash")
    pay.add_argument("--gift-card-code", default="")
    refund = isub.add_parser("refund")
    refund.add_argument("payment_id", type=int)
    refund.add_argument("--amount-cents", type=int, default=None)
    refund.add_argument("--reason", default="")
    void = isub.add_parser("void")
    void.add_argument("invoice_id", type=int)
    void.add_argument("--reason", default="")

    incident = sub.add_parser("incident", help="incident log")
    nsub = incident.add_subparsers(dest="action", required=True)
    add = nsub.add_parser("add")
    add.add_argument("client_id", type=int)
    add.add_argument("description")
    add.add_argument("--severity", default="minor")
    add.add_argument("--appointment-id", type=int, default=None)
    add.add_argument("--action-taken", default="")
    nsub.add_parser("list").add_argument("--unresolved", action="store_true")
    resolve = nsub.add_parser("resolve")
    resolve.add_argument("incident_id", type=int)

    report = sub.add_parser("report", help="reports")
    report.add_argument("name", choices=REPORTS)
    report.add_argument("--from", dest="date_from", default=None)
    report.add_argument("--to", dest="date_to", default=None)
    report.add_argument("--within-days", type=int, default=30)

    export = sub.add_parser("export-csv", help="export a table as CSV")
    export.add_argument("table")
    export.add_argument("--out", default=None)
    imp = sub.add_parser("import-csv", help="import clients/products/"
                                             "technicians/services CSV")
    imp.add_argument("kind", choices=sorted(IMPORTERS))
    imp.add_argument("path")
    backup = sub.add_parser("backup", help="write a JSON backup")
    backup.add_argument("path")
    restore = sub.add_parser("restore", help="restore a JSON backup")
    restore.add_argument("path")
    return parser


def _parse_line(spec):
    parts = [p.strip() for p in spec.split("|")]
    if len(parts) < 3:
        raise ValidationError(
            "line must be 'description|qty|unit_price_cents'")
    line = {"description": parts[0], "qty": int(parts[1]),
            "unit_price_cents": int(parts[2])}
    if len(parts) > 3 and parts[3]:
        line["product_id"] = int(parts[3])
    if len(parts) > 4 and parts[4]:
        line["technician_id"] = int(parts[4])
    return line


def _run_report(reports, args):
    name = args.name
    if name == "summary":
        return reports.summary()
    if name == "compliance":
        return reports.compliance(args.within_days)
    if name == "membership-liability":
        return reports.membership_liability()
    if name == "inventory":
        return reports.inventory()
    if name == "balances":
        return reports.client_balances()
    method = {"revenue": reports.revenue,
              "utilization": reports.technician_utilization,
              "no-show": reports.no_show_rate,
              "retail": reports.retail_sales,
              "rebooking": reports.rebooking_rate,
              "service-mix": reports.service_mix,
              "payroll": reports.commission_payroll}[name]
    return method(args.date_from, args.date_to)


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = NailService(args.db)
    try:
        result = _dispatch(service, args)
    except NailError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OverflowError, sqlite3.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        service.close()
    if result is not None:
        print(json.dumps(result, indent=1, ensure_ascii=False,
                         default=str))
    return 0


def _dispatch(service, args):
    command = args.command
    if command == "init":
        return {"db": args.db, "ready": True}
    if command == "seed-demo":
        return seed_demo(service, args.path)
    if command == "serve":
        serve_web(service, host=args.host, port=args.port,
                  open_browser=args.open_browser,
                  allow_remote=args.allow_remote)
        return None
    if command == "settings":
        if args.set:
            return service.set_setting(args.set[0], args.set[1])
        return service.get_settings()
    if command == "client":
        if args.action == "add":
            return service.add_client(
                args.name, email=args.email, phone=args.phone,
                date_of_birth=args.dob, allergies=args.allergies,
                medical_flags=args.medical_flags,
                medical_clearance=args.medical_clearance,
                guardian_name=args.guardian_name,
                guardian_consent=args.guardian_consent,
                consent_signed_on=args.consent_signed_on,
                preferred_shape=args.preferred_shape,
                preferred_colors=args.preferred_colors, notes=args.notes)
        if args.action == "list":
            return service.list_clients()
        if args.action == "consent":
            return service.sign_consent(args.client_id, args.signed_on)
    if command == "technician":
        if args.action == "add":
            availability = (json.loads(args.availability_json)
                            if args.availability_json else None)
            return service.add_technician(
                args.name, email=args.email, phone=args.phone,
                skills=args.skills,
                hourly_rate_cents=args.hourly_rate_cents,
                commission_bps=args.commission_bps,
                license_expires_on=args.license_expires_on,
                hygiene_cert_expires_on=args.hygiene_cert_expires_on,
                availability=availability, days_off=args.days_off)
        if args.action == "list":
            return service.list_technicians()
    if command == "station":
        if args.action == "add":
            return service.add_station(
                args.name, station_type=args.station_type,
                sterilization_required=not args.no_sterilization,
                lamp_bulb_hours=args.lamp_bulb_hours,
                lamp_bulb_max_hours=args.lamp_bulb_max_hours,
                maintenance_due_on=args.maintenance_due_on,
                filter_due_on=args.filter_due_on)
        if args.action == "list":
            return service.list_stations()
        if args.action == "sterilize":
            return service.log_sterilization(
                args.station_id, method=args.method, result=args.result,
                performed_on=args.performed_on, cycle_id=args.cycle_id,
                operator=args.operator)
        if args.action == "maintain":
            return service.log_maintenance(
                args.station_id, kind=args.kind,
                performed_on=args.performed_on,
                next_due_on=args.next_due_on)
        if args.action == "lamp-hours":
            return service.record_lamp_hours(args.station_id, args.hours)
        if args.action == "compliance":
            station = service._get_or_404("stations", args.station_id,
                                          "station")
            return service.station_compliance(station)
    if command == "service":
        if args.action == "add":
            return service.add_service(
                args.name, args.kind,
                duration_minutes=args.duration_minutes,
                buffer_minutes=args.buffer_minutes,
                price_cents=args.price_cents,
                deposit_percent=args.deposit_percent,
                deposit_required=not args.no_deposit,
                requires_consent=not args.no_consent,
                chemicals=args.chemicals,
                fill_cycle_weeks=args.fill_cycle_weeks)
        if args.action == "list":
            return service.list_services()
    if command == "appointment":
        if args.action == "book":
            return service.book_appointment(
                args.client_id, args.technician_id, args.service_id,
                args.starts_at, station_id=args.station_id,
                membership_id=args.membership_id, notes=args.notes)
        if args.action == "book-recurring":
            return service.book_recurring(
                args.client_id, args.technician_id, args.service_id,
                args.starts_at, station_id=args.station_id,
                occurrences=args.occurrences,
                interval_weeks=args.interval_weeks,
                membership_id=args.membership_id)
        if args.action == "list":
            return service.list_appointments(args.status)
        if args.action == "pay-deposit":
            return service.pay_deposit(
                args.appointment_id, args.amount_cents, method=args.method,
                gift_card_code=args.gift_card_code)
        if args.action == "cancel":
            return service.cancel_appointment(args.appointment_id,
                                              reason=args.reason)
        if args.action == "no-show":
            return service.mark_no_show(args.appointment_id)
        if args.action == "reschedule":
            return service.reschedule_appointment(
                args.appointment_id, args.new_starts_at,
                station_id=args.station_id)
        if args.action == "complete":
            return service.complete_appointment(
                args.appointment_id,
                single_use_confirmed=args.single_use_confirmed,
                chemical_lots=args.chemical_lots,
                consume_product_ids=args.consume_product_id)
        if args.action == "invoice":
            return service.invoice_for_appointment(
                args.appointment_id, apply_deposit=not args.no_deposit,
                extra_lines=[_parse_line(s) for s in args.extra_line],
                extras_only=args.extras_only)
    if command == "waitlist":
        if args.action == "add":
            return service.add_waitlist(
                args.client_id, args.service_id, args.desired_on,
                technician_id=args.technician_id,
                window_start=args.window_start, window_end=args.window_end)
        if args.action == "list":
            return service.list_waitlist(args.status)
        if args.action == "status":
            return service.set_waitlist_status(args.waitlist_id,
                                               args.status)
        if args.action == "book":
            return service.book_from_waitlist(
                args.waitlist_id, args.technician_id, args.starts_at,
                station_id=args.station_id, override=args.override)
    if command == "membership":
        if args.action == "buy":
            return service.purchase_membership(
                args.client_id, args.name, args.total_credits,
                args.price_cents, method=args.method,
                gift_card_code=args.gift_card_code,
                service_kind=args.service_kind,
                valid_days=args.valid_days)
        if args.action == "list":
            return service.list_memberships(args.client_id)
        if args.action == "freeze":
            return service.freeze_membership(args.membership_id,
                                             args.frozen_until)
        if args.action == "unfreeze":
            return service.unfreeze_membership(args.membership_id)
        if args.action == "redeem":
            return service.redeem_membership(args.membership_id,
                                             args.appointment_id)
        if args.action == "ledger":
            return service.membership_ledger(args.membership_id)
        if args.action == "expire":
            return service.expire_memberships()
    if command == "product":
        if args.action == "add":
            return service.add_product(
                args.sku, args.name, category=args.category,
                brand=args.brand, color=args.color, lot=args.lot,
                expires_on=args.expires_on, single_use=args.single_use,
                price_cents=args.price_cents, cost_cents=args.cost_cents,
                stock_qty=args.stock_qty,
                low_stock_threshold=args.low_stock_threshold)
        if args.action == "list":
            return service.list_products()
        if args.action == "low-stock":
            return service.low_stock()
        if args.action == "expired":
            return service.expired_products()
        if args.action == "adjust":
            return service.adjust_stock(args.product_id, args.delta,
                                        reason=args.reason)
        if args.action == "sell":
            return service.sell_product(
                args.client_id, args.product_id, qty=args.qty,
                method=args.method, gift_card_code=args.gift_card_code)
    if command == "gift-card":
        if args.action == "create":
            return service.create_gift_card(
                args.code, args.amount_cents, expires_on=args.expires_on,
                method=args.method)
        if args.action == "list":
            return service.list_gift_cards()
    if command == "invoice":
        if args.action == "create":
            return service.create_invoice(
                args.client_id, [_parse_line(s) for s in args.line],
                appointment_id=args.appointment_id,
                membership_id=args.membership_id,
                apply_deposit=args.apply_deposit,
                apply_membership=args.apply_membership,
                extras_only=args.extras_only,
                vat_bps=args.vat_bps)
        if args.action == "show":
            return service.invoice_with_balance(args.invoice_id)
        if args.action == "list":
            return service.list_invoices()
        if args.action == "pay":
            return service.record_payment(
                args.invoice_id, args.amount_cents, method=args.method,
                gift_card_code=args.gift_card_code)
        if args.action == "refund":
            return service.refund_payment(
                args.payment_id, amount_cents=args.amount_cents,
                reason=args.reason)
        if args.action == "void":
            return service.void_invoice(args.invoice_id,
                                        reason=args.reason)
    if command == "incident":
        if args.action == "add":
            return service.log_incident(
                args.client_id, args.description, severity=args.severity,
                appointment_id=args.appointment_id,
                action_taken=args.action_taken)
        if args.action == "list":
            return service.list_incidents(
                unresolved_only=args.unresolved)
        if args.action == "resolve":
            return service.resolve_incident(args.incident_id)
    if command == "report":
        return _run_report(Reports(service), args)
    if command == "export-csv":
        text = export_csv(service, args.table)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            return {"path": args.out, "bytes": len(text.encode())}
        sys.stdout.write(text)
        return None
    if command == "import-csv":
        with open(args.path, encoding="utf-8") as handle:
            return IMPORTERS[args.kind](service, handle.read())
    if command == "backup":
        return write_backup(service, args.path)
    if command == "restore":
        return restore_backup(service, read_backup_file(args.path))
    raise ValidationError(f"unknown command: {command}")
