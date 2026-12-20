"""Command-line interface for TattooDesk Pro.

All money arguments are integer cents. Output is JSON (except CSV
export and serve) so it can be piped into other tools.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import webbrowser
from datetime import timedelta

from .errors import TattooError, ValidationError
from .io_csv import (export_csv, import_clients_csv, import_products_csv,
                     read_backup_file, restore_backup, write_backup)
from .reports import Reports
from .services import TattooService
from .web import serve as serve_web

REPORTS = ("summary", "revenue", "utilization", "no-show", "forfeitures",
           "service-mix", "payroll", "compliance", "followups",
           "inventory", "balances")


def _demo_path(explicit=None):
    if explicit:
        return explicit
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "examples", "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    candidates.append(os.path.join(os.getcwd(), "examples", "demo-data.json"))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    raise ValidationError("demo-data.json not found; pass its path")


def seed_demo(service, path=None):
    """Seed fictional demo data dated relative to today. Idempotent.

    Seeding is keyed on an explicit demo_seeded marker (not on "any
    client exists", so a studio with real clients can still load the
    demo) and runs in one transaction: a mid-seed failure leaves no
    partial data behind.
    """
    if service.store.get_setting("demo_seeded", "0") == "1":
        return {"already_seeded": True}
    with open(_demo_path(path), encoding="utf-8") as handle:
        data = json.load(handle)
    demo_emails = {item.get("email") for item in data.get("clients", [])}
    existing_emails = {c["email"] for c in service.store.all("clients")}
    if demo_emails and demo_emails <= existing_emails:
        # Seeded by an older version without the marker.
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
        products[item["sku"]] = service.add_product(**item)["id"]
    stations = {}
    for item in data.get("stations", []):
        station = service.add_station(**item)
        stations[item["name"]] = station["id"]
        if item.get("sterilization_required", True):
            service.log_sterilization(station["id"], method="spore_test",
                                      performed_on=today.isoformat(),
                                      operator="Demo")
            service.log_sterilization(station["id"], method="autoclave",
                                      performed_on=today.isoformat(),
                                      operator="Demo")
    artists = {}
    for item in data.get("artists", []):
        item = dict(item)
        for field in ("license_expires_on", "bloodborne_expires_on",
                      "first_aid_expires_on"):
            days = item.pop(field + "_days", None)
            if days is not None:
                item[field] = (today + timedelta(days=days)).isoformat()
        artists[item["name"]] = service.add_artist(**item)["id"]
    services = {}
    for item in data.get("services", []):
        item = dict(item)
        sku = item.pop("jewelry_sku", None)
        if sku:
            item["jewelry_product_id"] = products[sku]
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
            clients[item["client"]], artists[item["artist"]],
            services[item["service"]], starts.strftime("%Y-%m-%d %H:%M"),
            station_id=stations.get(item.get("station")))
        if item.get("pay_deposit") and appt["deposit_required_cents"]:
            appt = service.pay_deposit(appt["id"],
                                       appt["deposit_required_cents"])
        if item.get("design_approved") and appt["design_status"] != "not_required":
            appt = service.set_design_status(appt["id"], "approved")
        appointments.append(appt["id"])
    service.store.set_setting("demo_seeded", "1")
    return {"already_seeded": False, "clients": len(clients),
            "artists": len(artists), "stations": len(stations),
            "services": len(services), "products": len(products),
            "appointments": appointments}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="tattoodesk",
        description="TattooDesk Pro - local tattoo & piercing studio "
                    "management (money in integer cents)")
    parser.add_argument("--db", default="tattoodesk.db",
                        help="SQLite database file (default tattoodesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database")
    p = sub.add_parser("seed-demo", help="load fictional demo data")
    p.add_argument("path", nargs="?", default=None)
    p = sub.add_parser("serve", help="start the local dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--open", action="store_true", dest="open_browser")
    p = sub.add_parser("set-setting")
    p.add_argument("key"); p.add_argument("value")
    sub.add_parser("settings")

    p = sub.add_parser("add-client")
    p.add_argument("name"); p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--date-of-birth", default="")
    p.add_argument("--allergies", default="")
    p.add_argument("--medical-flags", default="")
    p.add_argument("--id-verified", action="store_true")
    p.add_argument("--guardian-name", default="")
    p.add_argument("--guardian-consent", action="store_true")
    p.add_argument("--consent-signed-on", default="")
    p = sub.add_parser("sign-consent"); p.add_argument("client_id", type=int)
    p = sub.add_parser("add-patch-test")
    p.add_argument("client_id", type=int); p.add_argument("substance")
    p.add_argument("--result", default="pending")

    p = sub.add_parser("add-artist")
    p.add_argument("name"); p.add_argument("--role", default="artist")
    p.add_argument("--email", default=""); p.add_argument("--phone", default="")
    p.add_argument("--specialties", default="")
    p.add_argument("--piercing-types", default="")
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--commission-bps", type=int, default=0)
    p.add_argument("--license-expires-on", default="")
    p.add_argument("--bloodborne-expires-on", default="")
    p.add_argument("--first-aid-expires-on", default="")
    p.add_argument("--availability-json", default="")

    p = sub.add_parser("add-station")
    p.add_argument("name"); p.add_argument("--type", default="tattoo",
                                           dest="station_type")
    p.add_argument("--no-sterilization", action="store_true")
    p = sub.add_parser("log-sterilization")
    p.add_argument("station_id", type=int)
    p.add_argument("--method", default="autoclave")
    p.add_argument("--result", default="pass")
    p.add_argument("--performed-on", default=None)
    p.add_argument("--operator", default="")

    p = sub.add_parser("add-service")
    p.add_argument("name"); p.add_argument("kind")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--min-charge-cents", type=int, default=0)
    p.add_argument("--deposit-percent", type=int, default=None)
    p.add_argument("--no-deposit", action="store_true")
    p.add_argument("--style", default="")
    p.add_argument("--piercing-type", default="")
    p.add_argument("--jewelry-product-id", type=int, default=None)

    p = sub.add_parser("add-product")
    p.add_argument("sku"); p.add_argument("name")
    p.add_argument("--category", default="other")
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--stock-qty", type=int, default=0)
    p.add_argument("--low-stock-threshold", type=int, default=0)
    p.add_argument("--material", default=""); p.add_argument("--gauge", default="")
    p.add_argument("--sterilized", action="store_true")
    p = sub.add_parser("adjust-stock")
    p.add_argument("product_id", type=int); p.add_argument("delta", type=int)
    p.add_argument("--reason", default="adjustment")

    # Update commands: only flags actually passed are changed.
    p = sub.add_parser("update-client")
    p.add_argument("client_id", type=int)
    p.add_argument("--name", default=None); p.add_argument("--email", default=None)
    p.add_argument("--phone", default=None)
    p.add_argument("--date-of-birth", default=None)
    p.add_argument("--allergies", default=None)
    p.add_argument("--medical-flags", default=None)
    p.add_argument("--id-verified", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--guardian-name", default=None)
    p.add_argument("--guardian-consent", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p = sub.add_parser("update-artist")
    p.add_argument("artist_id", type=int)
    p.add_argument("--name", default=None); p.add_argument("--role", default=None)
    p.add_argument("--email", default=None); p.add_argument("--phone", default=None)
    p.add_argument("--specialties", default=None)
    p.add_argument("--piercing-types", default=None)
    p.add_argument("--hourly-rate-cents", type=int, default=None)
    p.add_argument("--commission-bps", type=int, default=None)
    p.add_argument("--license-expires-on", default=None)
    p.add_argument("--bloodborne-expires-on", default=None)
    p.add_argument("--first-aid-expires-on", default=None)
    p.add_argument("--availability-json", default=None)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p = sub.add_parser("update-station")
    p.add_argument("station_id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--type", default=None, dest="station_type")
    p.add_argument("--sterilization-required",
                   action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--autoclave-id", default=None)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p = sub.add_parser("update-service")
    p.add_argument("service_id", type=int)
    p.add_argument("--name", default=None); p.add_argument("--kind", default=None)
    p.add_argument("--duration-minutes", type=int, default=None)
    p.add_argument("--price-cents", type=int, default=None)
    p.add_argument("--hourly-rate-cents", type=int, default=None)
    p.add_argument("--min-charge-cents", type=int, default=None)
    p.add_argument("--deposit-percent", type=int, default=None)
    p.add_argument("--deposit-required",
                   action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--style", default=None)
    p.add_argument("--piercing-type", default=None)
    p.add_argument("--jewelry-product-id", type=int, default=None)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p = sub.add_parser("update-product")
    p.add_argument("product_id", type=int)
    p.add_argument("--sku", default=None); p.add_argument("--name", default=None)
    p.add_argument("--category", default=None)
    p.add_argument("--price-cents", type=int, default=None)
    p.add_argument("--cost-cents", type=int, default=None)
    p.add_argument("--low-stock-threshold", type=int, default=None)
    p.add_argument("--material", default=None)
    p.add_argument("--gauge", default=None)
    p.add_argument("--sterilized", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)

    p = sub.add_parser("create-series")
    p.add_argument("client_id", type=int); p.add_argument("artist_id", type=int)
    p.add_argument("title"); p.add_argument("total_sessions", type=int)
    p.add_argument("--service-id", type=int, default=None)

    p = sub.add_parser("book")
    p.add_argument("client_id", type=int); p.add_argument("artist_id", type=int)
    p.add_argument("service_id", type=int); p.add_argument("starts_at")
    p.add_argument("--station-id", type=int, default=None)
    p.add_argument("--duration-minutes", type=int, default=None)
    p.add_argument("--series-id", type=int, default=None)
    p = sub.add_parser("design")
    p.add_argument("appointment_id", type=int); p.add_argument("status")
    p = sub.add_parser("pay-deposit")
    p.add_argument("appointment_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="card")
    p.add_argument("--gift-card-code", default="")
    p = sub.add_parser("cancel"); p.add_argument("appointment_id", type=int)
    p = sub.add_parser("no-show"); p.add_argument("appointment_id", type=int)
    p = sub.add_parser("reschedule")
    p.add_argument("appointment_id", type=int); p.add_argument("starts_at")
    p.add_argument("--duration-minutes", type=int, default=None)
    p = sub.add_parser("complete")
    p.add_argument("appointment_id", type=int)
    p.add_argument("--needle-lot", default="")
    p.add_argument("--ink-lots", default="")
    p.add_argument("--substances", default="")
    p.add_argument("--jewelry-product-id", type=int, default=None)
    p.add_argument("--no-aftercare", action="store_true")
    p.add_argument("--progress-percent", type=int, default=None)

    p = sub.add_parser("quote")
    p.add_argument("client_id", type=int)
    p.add_argument("estimated_minutes", type=int)
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--artist-id", type=int, default=None)
    p.add_argument("--service-id", type=int, default=None)
    p.add_argument("--size-cm2", type=int, default=0)

    p = sub.add_parser("invoice")
    p.add_argument("client_id", type=int)
    p.add_argument("--appointment-id", type=int, default=None)
    p.add_argument("--apply-deposit", action="store_true")
    p.add_argument("--line", action="append", required=True,
                   help="'description|qty|unit_price_cents' repeatable; "
                        "optional |product_id|artist_id")
    p = sub.add_parser("pay")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--gift-card-code", default="")
    p = sub.add_parser("void-invoice"); p.add_argument("invoice_id", type=int)
    p.add_argument("--refund", action="store_true",
                   help="reverse all payments (gift cards/deposit restored)")
    p.add_argument("--reason", default="")
    p = sub.add_parser("refund-payment")
    p.add_argument("payment_id", type=int)
    p.add_argument("--amount-cents", type=int, default=None)
    p.add_argument("--reason", default="")
    p = sub.add_parser("gift-card")
    p.add_argument("code"); p.add_argument("amount_cents", type=int)
    p.add_argument("--expires-on", default="")
    p = sub.add_parser("sell")
    p.add_argument("client_id", type=int); p.add_argument("product_id", type=int)
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--method", default="cash")
    p.add_argument("--gift-card-code", default="")

    p = sub.add_parser("complete-followup")
    p.add_argument("followup_id", type=int)
    p = sub.add_parser("log-incident")
    p.add_argument("client_id", type=int); p.add_argument("description")
    p.add_argument("--severity", default="minor")
    p.add_argument("--appointment-id", type=int, default=None)

    for name in ("list-clients", "list-artists", "list-stations",
                 "list-services", "list-products", "list-appointments"):
        sub.add_parser(name)
    p = sub.add_parser("report"); p.add_argument("name", choices=REPORTS)
    p.add_argument("--from", dest="date_from", default=None)
    p.add_argument("--to", dest="date_to", default=None)
    p = sub.add_parser("export"); p.add_argument("table")
    p.add_argument("--out", default=None)
    p = sub.add_parser("import-clients"); p.add_argument("path")
    p = sub.add_parser("import-products"); p.add_argument("path")
    p = sub.add_parser("backup"); p.add_argument("path")
    p = sub.add_parser("restore"); p.add_argument("path")
    return parser


def _parse_line(spec):
    parts = [part.strip() for part in spec.split("|")]
    if len(parts) < 3:
        raise ValidationError("line must be 'description|qty|unit_price_cents'")
    line = {"description": parts[0], "qty": int(parts[1]),
            "unit_price_cents": int(parts[2])}
    if len(parts) > 3 and parts[3]:
        line["product_id"] = int(parts[3])
    if len(parts) > 4 and parts[4]:
        line["artist_id"] = int(parts[4])
    return line


def _run_report(reports, args):
    mapping = {
        "summary": lambda: reports.summary(),
        "revenue": lambda: reports.revenue(args.date_from, args.date_to),
        "utilization": lambda: reports.artist_utilization(
            args.date_from, args.date_to),
        "no-show": lambda: reports.no_show_rate(args.date_from, args.date_to),
        "forfeitures": lambda: reports.deposit_forfeitures(
            args.date_from, args.date_to),
        "service-mix": lambda: reports.service_mix(args.date_from, args.date_to),
        "payroll": lambda: reports.commission_payroll(
            args.date_from, args.date_to),
        "compliance": lambda: reports.compliance(),
        "followups": lambda: reports.followups_due(),
        "inventory": lambda: reports.inventory(),
        "balances": lambda: reports.client_balances(),
    }
    return mapping[args.name]()


def _provided(args, *names):
    """Collect CLI options that were actually passed (not None)."""
    return {name: getattr(args, name) for name in names
            if getattr(args, name) is not None}


def main(argv=None):
    args = build_parser().parse_args(argv)
    service = None
    try:
        service = TattooService(args.db)
        cmd = args.command
        if cmd == "init":
            result = {"db": args.db, "status": "ready"}
        elif cmd == "seed-demo":
            result = seed_demo(service, args.path)
        elif cmd == "serve":
            if args.open_browser:
                webbrowser.open(f"http://{args.host}:{args.port}/")
            return serve_web(service, args.host, args.port)
        elif cmd == "set-setting":
            result = service.set_setting(args.key, args.value)
        elif cmd == "settings":
            result = service.get_settings()
        elif cmd == "add-client":
            result = service.add_client(
                args.name, email=args.email, phone=args.phone,
                date_of_birth=args.date_of_birth, allergies=args.allergies,
                medical_flags=args.medical_flags,
                id_verified=args.id_verified, guardian_name=args.guardian_name,
                guardian_consent=args.guardian_consent,
                consent_signed_on=args.consent_signed_on)
        elif cmd == "sign-consent":
            result = service.sign_consent(args.client_id)
        elif cmd == "add-patch-test":
            result = service.add_patch_test(args.client_id, args.substance,
                                            result=args.result)
        elif cmd == "add-artist":
            availability = json.loads(args.availability_json) \
                if args.availability_json else None
            result = service.add_artist(
                args.name, role=args.role, email=args.email, phone=args.phone,
                specialties=args.specialties,
                piercing_types=args.piercing_types,
                hourly_rate_cents=args.hourly_rate_cents,
                commission_bps=args.commission_bps,
                license_expires_on=args.license_expires_on,
                bloodborne_expires_on=args.bloodborne_expires_on,
                first_aid_expires_on=args.first_aid_expires_on,
                availability=availability)
        elif cmd == "add-station":
            result = service.add_station(
                args.name, station_type=args.station_type,
                sterilization_required=not args.no_sterilization)
        elif cmd == "log-sterilization":
            result = service.log_sterilization(
                args.station_id, method=args.method, result=args.result,
                performed_on=args.performed_on, operator=args.operator)
        elif cmd == "add-service":
            result = service.add_service(
                args.name, args.kind, duration_minutes=args.duration_minutes,
                price_cents=args.price_cents,
                hourly_rate_cents=args.hourly_rate_cents,
                min_charge_cents=args.min_charge_cents,
                deposit_percent=args.deposit_percent,
                deposit_required=not args.no_deposit, style=args.style,
                piercing_type=args.piercing_type,
                jewelry_product_id=args.jewelry_product_id)
        elif cmd == "add-product":
            result = service.add_product(
                args.sku, args.name, category=args.category,
                price_cents=args.price_cents, cost_cents=args.cost_cents,
                stock_qty=args.stock_qty,
                low_stock_threshold=args.low_stock_threshold,
                material=args.material, gauge=args.gauge,
                sterilized=args.sterilized)
        elif cmd == "adjust-stock":
            result = service.adjust_stock(args.product_id, args.delta,
                                          args.reason)
        elif cmd == "update-client":
            result = service.update_client(args.client_id, **_provided(
                args, "name", "email", "phone", "date_of_birth", "allergies",
                "medical_flags", "id_verified", "guardian_name",
                "guardian_consent", "active"))
        elif cmd == "update-artist":
            fields = _provided(
                args, "name", "role", "email", "phone", "specialties",
                "piercing_types", "hourly_rate_cents", "commission_bps",
                "license_expires_on", "bloodborne_expires_on",
                "first_aid_expires_on", "active")
            if args.availability_json is not None:
                fields["availability"] = json.loads(args.availability_json)
            result = service.update_artist(args.artist_id, **fields)
        elif cmd == "update-station":
            result = service.update_station(args.station_id, **_provided(
                args, "name", "station_type", "sterilization_required",
                "autoclave_id", "active"))
        elif cmd == "update-service":
            result = service.update_service(args.service_id, **_provided(
                args, "name", "kind", "duration_minutes", "price_cents",
                "hourly_rate_cents", "min_charge_cents", "deposit_percent",
                "deposit_required", "style", "piercing_type",
                "jewelry_product_id", "active"))
        elif cmd == "update-product":
            result = service.update_product(args.product_id, **_provided(
                args, "sku", "name", "category", "price_cents", "cost_cents",
                "low_stock_threshold", "material", "gauge", "sterilized",
                "active"))
        elif cmd == "create-series":
            result = service.create_series(
                args.client_id, args.artist_id, args.title,
                args.total_sessions, service_id=args.service_id)
        elif cmd == "book":
            result = service.book_appointment(
                args.client_id, args.artist_id, args.service_id, args.starts_at,
                station_id=args.station_id,
                duration_minutes=args.duration_minutes,
                series_id=args.series_id)
        elif cmd == "design":
            result = service.set_design_status(args.appointment_id, args.status)
        elif cmd == "pay-deposit":
            result = service.pay_deposit(
                args.appointment_id, args.amount_cents, args.method,
                gift_card_code=args.gift_card_code)
        elif cmd == "cancel":
            result = service.cancel_appointment(args.appointment_id)
        elif cmd == "no-show":
            result = service.mark_no_show(args.appointment_id)
        elif cmd == "reschedule":
            result = service.reschedule_appointment(
                args.appointment_id, args.starts_at,
                duration_minutes=args.duration_minutes)
        elif cmd == "complete":
            result = service.complete_appointment(
                args.appointment_id, needle_lot=args.needle_lot,
                ink_lots=args.ink_lots, substances=args.substances,
                jewelry_product_id=args.jewelry_product_id,
                aftercare_issued=not args.no_aftercare,
                progress_percent=args.progress_percent)
        elif cmd == "quote":
            result = service.create_quote(
                args.client_id, args.estimated_minutes,
                hourly_rate_cents=args.hourly_rate_cents,
                artist_id=args.artist_id, service_id=args.service_id,
                size_cm2=args.size_cm2)
        elif cmd == "invoice":
            result = service.create_invoice(
                args.client_id, [_parse_line(s) for s in args.line],
                appointment_id=args.appointment_id,
                apply_deposit=args.apply_deposit)
        elif cmd == "pay":
            result = service.record_payment(
                args.invoice_id, args.amount_cents, method=args.method,
                gift_card_code=args.gift_card_code)
        elif cmd == "void-invoice":
            result = service.void_invoice(
                args.invoice_id, refund_payments=args.refund,
                reason=args.reason)
        elif cmd == "refund-payment":
            result = service.refund_payment(
                args.payment_id, amount_cents=args.amount_cents,
                reason=args.reason)
        elif cmd == "gift-card":
            result = service.create_gift_card(args.code, args.amount_cents,
                                              expires_on=args.expires_on)
        elif cmd == "sell":
            result = service.sell_product(
                args.client_id, args.product_id, qty=args.qty,
                method=args.method, gift_card_code=args.gift_card_code)
        elif cmd == "complete-followup":
            result = service.complete_followup(args.followup_id)
        elif cmd == "log-incident":
            result = service.log_incident(
                args.client_id, args.description, severity=args.severity,
                appointment_id=args.appointment_id)
        elif cmd.startswith("list-"):
            result = getattr(service, "list_" + cmd[5:].replace("-", "_"))()
        elif cmd == "report":
            result = _run_report(Reports(service), args)
        elif cmd == "export":
            text = export_csv(service, args.table)
            if args.out:
                with open(args.out, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                result = {"table": args.table, "path": args.out,
                          "bytes": len(text.encode("utf-8"))}
            else:
                sys.stdout.write(text)
                return 0
        elif cmd in ("import-clients", "import-products"):
            with open(args.path, encoding="utf-8") as fh:
                text = fh.read()
            result = (import_clients_csv if cmd == "import-clients"
                      else import_products_csv)(service, text)
        elif cmd == "backup":
            result = write_backup(service, args.path)
        elif cmd == "restore":
            result = restore_backup(service, read_backup_file(args.path))
        else:  # pragma: no cover - argparse restricts commands
            raise ValidationError(f"unknown command {cmd}")
        print(json.dumps(result, indent=1, ensure_ascii=False, default=str))
        return 0
    except (TattooError, ValueError, OSError, sqlite3.Error) as exc:
        # Includes a corrupt/non-database --db file: clean error,
        # never a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
