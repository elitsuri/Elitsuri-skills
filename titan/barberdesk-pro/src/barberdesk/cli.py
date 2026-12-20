"""Command-line interface for BarberDesk Pro.

Examples:
  barberdesk --db shop.db seed-demo
  barberdesk --db shop.db client add "Jordan Ellis" --email j@example.com
  barberdesk --db shop.db appointment book 1 1 1 2026-02-03T10:00 --chair 1
  barberdesk --db shop.db --json report summary
  barberdesk --db shop.db serve --open
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

from . import io_csv
from .domain import money_str
from .errors import BarberError
from .reports import Reports
from .services import BarberService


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
    raise BarberError("demo-data.json not found; pass --file")


def seed_demo(service, path=None):
    if service.setting_int("demo_seeded"):
        return {"seeded": False, "reason": "demo data already seeded"}
    with open(_demo_path(path), encoding="utf-8") as handle:
        data = json.load(handle)
    # Atomic: a mid-seed failure leaves no partial demo data behind,
    # so retrying seed-demo cannot hit unique-name errors.
    with service.store.transaction():
        return _seed_demo_inner(service, data)


def _seed_demo_inner(service, data):
    today = service.today()
    for key, value in data.get("settings", {}).items():
        service.set_setting(key, value)
    barbers = {}
    for entry in data.get("barbers", []):
        entry = dict(entry)
        days = entry.pop("license_expires_in_days", None)
        if days is not None:
            entry["license_expires_on"] = (
                today + timedelta(days=days)).isoformat()
        barbers[entry["name"]] = service.add_barber(**entry)
    chairs = {}
    for entry in data.get("chairs", []):
        chair = service.add_chair(**entry)
        service.log_sanitation(chair["id"], performed_by="demo")
        chairs[entry["name"]] = chair
    services = {}
    for entry in data.get("services", []):
        services[entry["name"]] = service.add_service(**entry)
    clients = {}
    for entry in data.get("clients", []):
        entry = dict(entry)
        preferred = entry.pop("preferred_barber", None)
        if preferred:
            entry["preferred_barber_id"] = barbers[preferred]["id"]
        consent_days = entry.pop("consent_signed_days_ago", None)
        if consent_days is not None:
            entry["consent_signed_on"] = (
                today - timedelta(days=consent_days)).isoformat()
        patch = entry.pop("patch_test", None)
        client = service.add_client(**entry)
        if patch:
            service.add_patch_test(
                client["id"], patch["substance"],
                tested_on=(today - timedelta(
                    days=patch["tested_days_ago"])).isoformat(),
                result=patch["result"])
        clients[entry["name"]] = client
    for entry in data.get("products", []):
        service.add_product(**entry)
    for entry in data.get("membership_plans", []):
        service.add_membership_plan(**entry)
    appointments = []
    for entry in data.get("appointments", []):
        starts = service.now() + timedelta(hours=entry["starts_in_hours"])
        # Keep demo bookings inside working hours whenever seeded.
        if starts.hour < 10:
            starts = starts.replace(hour=10, minute=0)
        elif starts.hour >= 14:
            starts = (starts + timedelta(days=1)).replace(hour=10,
                                                          minute=0)
        appointments.append(service.book_appointment(
            clients[entry["client"]]["id"], barbers[entry["barber"]]["id"],
            services[entry["service"]]["id"], starts.isoformat(),
            chair_id=chairs[entry["chair"]]["id"]))
    for entry in data.get("gift_cards", []):
        entry = dict(entry)
        days = entry.pop("expires_in_days", None)
        if days is not None:
            entry["expires_on"] = (today + timedelta(days=days)).isoformat()
        service.create_gift_card(**entry)
    service.set_setting("demo_seeded", 1)
    return {"seeded": True, "barbers": len(barbers), "chairs": len(chairs),
            "services": len(services), "clients": len(clients),
            "appointments": [a["id"] for a in appointments]}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="barberdesk",
        description="BarberDesk Pro - local-first barbershop management")
    parser.add_argument("--db", default="barberdesk.db",
                        help="SQLite database file (default barberdesk.db)")
    parser.add_argument("--json", action="store_true",
                        help="print machine-readable JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    seed = sub.add_parser("seed-demo", help="load realistic demo data")
    seed.add_argument("--file")

    serve = sub.add_parser("serve", help="start the localhost dashboard")
    serve.add_argument("--port", type=int, default=8767)
    serve.add_argument("--open", action="store_true")

    setting = sub.add_parser("setting", help="shop settings")
    setting_sub = setting.add_subparsers(dest="action", required=True)
    setting_sub.add_parser("list")
    set_cmd = setting_sub.add_parser("set")
    set_cmd.add_argument("key")
    set_cmd.add_argument("value")

    client = sub.add_parser("client")
    client_sub = client.add_subparsers(dest="action", required=True)
    add = client_sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--email", default="")
    add.add_argument("--phone", default="")
    add.add_argument("--dob", default="")
    add.add_argument("--style-notes", default="")
    add.add_argument("--allergies", default="")
    add.add_argument("--minor", action="store_true")
    add.add_argument("--guardian-name", default="")
    add.add_argument("--guardian-phone", default="")
    add.add_argument("--preferred-barber", type=int)
    client_sub.add_parser("list")
    upd = client_sub.add_parser("update", help="update/deactivate a client")
    upd.add_argument("client_id", type=int)
    upd.add_argument("--name")
    upd.add_argument("--email")
    upd.add_argument("--phone")
    upd.add_argument("--dob")
    upd.add_argument("--style-notes")
    upd.add_argument("--allergies")
    upd.add_argument("--guardian-name")
    upd.add_argument("--guardian-phone")
    upd.add_argument("--activate", action="store_true")
    upd.add_argument("--deactivate", action="store_true")
    consent = client_sub.add_parser("sign-consent")
    consent.add_argument("client_id", type=int)
    patch = client_sub.add_parser("patch-test")
    patch.add_argument("client_id", type=int)
    patch.add_argument("substance")
    patch.add_argument("--result", default="pass",
                       choices=["pass", "fail", "pending"])
    credit = client_sub.add_parser("add-credit")
    credit.add_argument("client_id", type=int)
    credit.add_argument("amount_cents", type=int)
    balance = client_sub.add_parser("balance")
    balance.add_argument("client_id", type=int)

    barber = sub.add_parser("barber")
    barber_sub = barber.add_subparsers(dest="action", required=True)
    add = barber_sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--email", default="")
    add.add_argument("--phone", default="")
    add.add_argument("--specialties", default="")
    add.add_argument("--license-expires", default="")
    add.add_argument("--commission-bps", type=int, default=0)
    add.add_argument("--hourly-base-cents", type=int, default=0)
    add.add_argument("--working-hours", default="",
                     help='JSON, e.g. {"monday":[["09:00","19:00"]]}')
    barber_sub.add_parser("list")
    upd = barber_sub.add_parser("update", help="update/deactivate a barber")
    upd.add_argument("barber_id", type=int)
    upd.add_argument("--name")
    upd.add_argument("--email")
    upd.add_argument("--phone")
    upd.add_argument("--specialties")
    upd.add_argument("--license-expires")
    upd.add_argument("--commission-bps", type=int)
    upd.add_argument("--hourly-base-cents", type=int)
    upd.add_argument("--working-hours")
    upd.add_argument("--activate", action="store_true")
    upd.add_argument("--deactivate", action="store_true")
    off = barber_sub.add_parser("time-off")
    off.add_argument("barber_id", type=int)
    off.add_argument("starts_on")
    off.add_argument("ends_on")
    off.add_argument("--reason", default="")

    chair = sub.add_parser("chair")
    chair_sub = chair.add_subparsers(dest="action", required=True)
    add = chair_sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--type", default="standard",
                     choices=["standard", "shave", "wash"])
    chair_sub.add_parser("list")
    sanitation = chair_sub.add_parser("sanitation")
    sanitation.add_argument("chair_id", type=int)
    sanitation.add_argument("--method", default="disinfectant")
    sanitation.add_argument("--by", default="")
    oos = chair_sub.add_parser("out-of-service")
    oos.add_argument("chair_id", type=int)
    oos.add_argument("--off", action="store_true",
                     help="return the chair to service")

    svc = sub.add_parser("service")
    svc_sub = svc.add_subparsers(dest="action", required=True)
    add = svc_sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--category", default="cut")
    add.add_argument("--duration", type=int, default=30)
    add.add_argument("--buffer", type=int, default=5)
    add.add_argument("--price-cents", type=int, default=0)
    add.add_argument("--chair-type", default="")
    add.add_argument("--chemical", action="store_true")
    add.add_argument("--chemical-type", default="")
    add.add_argument("--specialty", default="")
    add.add_argument("--deposit-percent", type=int)
    svc_sub.add_parser("list")
    upd = svc_sub.add_parser("update", help="update/deactivate a service")
    upd.add_argument("service_id", type=int)
    upd.add_argument("--name")
    upd.add_argument("--category")
    upd.add_argument("--duration", type=int)
    upd.add_argument("--buffer", type=int)
    upd.add_argument("--price-cents", type=int)
    upd.add_argument("--chair-type")
    upd.add_argument("--chemical", action="store_true", default=None)
    upd.add_argument("--no-chemical", dest="chemical",
                     action="store_false")
    upd.add_argument("--chemical-type")
    upd.add_argument("--specialty")
    upd.add_argument("--deposit-percent", type=int)
    upd.add_argument("--activate", action="store_true")
    upd.add_argument("--deactivate", action="store_true")

    appt = sub.add_parser("appointment")
    appt_sub = appt.add_subparsers(dest="action", required=True)
    book = appt_sub.add_parser("book")
    book.add_argument("client_id", type=int)
    book.add_argument("barber_id", type=int)
    book.add_argument("service_id", type=int)
    book.add_argument("starts_at")
    book.add_argument("--chair", type=int)
    book.add_argument("--notes", default="")
    recurring = appt_sub.add_parser("recurring")
    recurring.add_argument("client_id", type=int)
    recurring.add_argument("barber_id", type=int)
    recurring.add_argument("service_id", type=int)
    recurring.add_argument("starts_at")
    recurring.add_argument("--frequency", default="weekly",
                           choices=["weekly", "biweekly"])
    recurring.add_argument("--occurrences", type=int, default=4)
    recurring.add_argument("--chair", type=int)
    listing = appt_sub.add_parser("list")
    listing.add_argument("--status", default="")
    for action in ("check-in", "start", "cancel", "no-show"):
        cmd = appt_sub.add_parser(action)
        cmd.add_argument("appointment_id", type=int)
    complete = appt_sub.add_parser("complete")
    complete.add_argument("appointment_id", type=int)
    complete.add_argument("--discount-percent", type=int, default=0)
    complete.add_argument("--membership", type=int)
    deposit = appt_sub.add_parser("pay-deposit")
    deposit.add_argument("appointment_id", type=int)
    deposit.add_argument("amount_cents", type=int)
    deposit.add_argument("--method", default="card")
    addon = appt_sub.add_parser("add-addon")
    addon.add_argument("appointment_id", type=int)
    addon.add_argument("service_id", type=int)
    reschedule = appt_sub.add_parser("reschedule")
    reschedule.add_argument("appointment_id", type=int)
    reschedule.add_argument("new_starts_at")
    reschedule.add_argument("--chair", type=int)

    walkin = sub.add_parser("walkin")
    walkin_sub = walkin.add_subparsers(dest="action", required=True)
    add = walkin_sub.add_parser("add")
    add.add_argument("service_id", type=int)
    add.add_argument("--name", default="")
    add.add_argument("--client", type=int)
    add.add_argument("--barber", type=int)
    walkin_sub.add_parser("queue")
    for action in ("call", "leave", "finish"):
        cmd = walkin_sub.add_parser(action)
        cmd.add_argument("walkin_id", type=int)
    seat = walkin_sub.add_parser("seat")
    seat.add_argument("walkin_id", type=int)
    seat.add_argument("barber_id", type=int)
    seat.add_argument("--chair", type=int)

    member = sub.add_parser("membership")
    member_sub = member.add_subparsers(dest="action", required=True)
    plan = member_sub.add_parser("add-plan")
    plan.add_argument("name")
    plan.add_argument("--type", default="pack",
                      choices=["monthly", "pack", "family"])
    plan.add_argument("--price-cents", type=int, default=0)
    plan.add_argument("--credits", type=int, default=0)
    plan.add_argument("--fair-use-cap", type=int, default=0)
    plan.add_argument("--valid-days", type=int, default=365)
    plan.add_argument("--category", default="")
    sell = member_sub.add_parser("sell")
    sell.add_argument("client_id", type=int)
    sell.add_argument("plan_id", type=int)
    sell.add_argument("--family", default="",
                      help="comma-separated extra client IDs")
    sell.add_argument("--method", default="card")
    member_sub.add_parser("list")
    for action in ("freeze", "unfreeze", "cancel"):
        cmd = member_sub.add_parser(action)
        cmd.add_argument("membership_id", type=int)
    topup = member_sub.add_parser("add-credits")
    topup.add_argument("membership_id", type=int)
    topup.add_argument("credits", type=int)
    redeem = member_sub.add_parser("redeem")
    redeem.add_argument("membership_id", type=int)
    redeem.add_argument("appointment_id", type=int)

    product = sub.add_parser("product")
    product_sub = product.add_subparsers(dest="action", required=True)
    add = product_sub.add_parser("add")
    add.add_argument("sku")
    add.add_argument("name")
    add.add_argument("--category", default="other")
    add.add_argument("--price-cents", type=int, default=0)
    add.add_argument("--cost-cents", type=int, default=0)
    add.add_argument("--stock", type=int, default=0)
    add.add_argument("--reorder-point", type=int, default=0)
    product_sub.add_parser("list")
    upd = product_sub.add_parser("update",
                                 help="update/deactivate a product")
    upd.add_argument("product_id", type=int)
    upd.add_argument("--name")
    upd.add_argument("--category")
    upd.add_argument("--price-cents", type=int)
    upd.add_argument("--cost-cents", type=int)
    upd.add_argument("--reorder-point", type=int)
    upd.add_argument("--activate", action="store_true")
    upd.add_argument("--deactivate", action="store_true")
    product_sub.add_parser("low-stock")
    adjust = product_sub.add_parser("adjust-stock")
    adjust.add_argument("product_id", type=int)
    adjust.add_argument("delta", type=int)
    adjust.add_argument("--reason", default="adjustment")
    sell = product_sub.add_parser("sell")
    sell.add_argument("product_id", type=int)
    sell.add_argument("--qty", type=int, default=1)
    sell.add_argument("--client", type=int)
    sell.add_argument("--appointment", type=int)
    sell.add_argument("--barber", type=int)
    sell.add_argument("--method", default="cash")

    invoice = sub.add_parser("invoice")
    invoice_sub = invoice.add_subparsers(dest="action", required=True)
    invoice_sub.add_parser("list")
    show = invoice_sub.add_parser("show")
    show.add_argument("invoice_id", type=int)
    pay = invoice_sub.add_parser("pay")
    pay.add_argument("invoice_id", type=int)
    pay.add_argument("amount_cents", type=int)
    pay.add_argument("--method", default="cash")
    pay.add_argument("--tip-cents", type=int, default=0)
    pay.add_argument("--barber", type=int)
    pay.add_argument("--gift-card", default="")
    refund = invoice_sub.add_parser("refund")
    refund.add_argument("payment_id", type=int)
    refund.add_argument("--amount-cents", type=int)
    refund.add_argument("--tip-cents", type=int, default=0)
    refund.add_argument("--reason", default="")
    void = invoice_sub.add_parser("void")
    void.add_argument("invoice_id", type=int)
    void.add_argument("--refund-payments", action="store_true")

    gift = sub.add_parser("gift-card")
    gift_sub = gift.add_subparsers(dest="action", required=True)
    create = gift_sub.add_parser("create")
    create.add_argument("code")
    create.add_argument("amount_cents", type=int)
    create.add_argument("--expires", default="")
    check = gift_sub.add_parser("check")
    check.add_argument("code")

    payroll = sub.add_parser("payroll")
    payroll.add_argument("start_on")
    payroll.add_argument("end_on")
    payroll.add_argument("--barber", type=int)
    payroll.add_argument("--hours", type=float)

    report = sub.add_parser("report")
    report.add_argument("name", choices=[
        "summary", "daily", "revenue", "by-barber", "by-service",
        "by-category", "chairs", "no-show", "retention", "top-clients",
        "low-stock", "expiring", "walkins", "tips"])
    report.add_argument("--start", default="")
    report.add_argument("--end", default="")
    report.add_argument("--days", type=int, default=30)

    export = sub.add_parser("export-csv")
    export.add_argument("table")
    export.add_argument("--out", default="")
    import_cmd = sub.add_parser("import-csv")
    import_cmd.add_argument("table")
    import_cmd.add_argument("file")
    backup = sub.add_parser("backup")
    backup.add_argument("file")
    restore = sub.add_parser("restore")
    restore.add_argument("file")
    return parser


def _print(result, as_json, currency="USD"):
    if as_json or not isinstance(result, (list, dict)):
        print(json.dumps(result, indent=2, ensure_ascii=False,
                         default=str))
        return
    rows = result if isinstance(result, list) else [result]
    if not rows:
        print("(none)")
        return
    def scalars(mapping):
        parts = []
        for key, value in mapping.items():
            if isinstance(value, (dict, list)):
                continue
            if key.endswith("_cents") and isinstance(value, int):
                value = money_str(value, currency)
            parts.append(f"{key}={value}")
        return "  ".join(parts)

    for row in rows:
        if isinstance(row, dict):
            print(scalars(row))
            # Nested data (invoice lines/payments, recurring
            # appointments, fee invoices) is shown, not hidden.
            for key, value in row.items():
                if isinstance(value, dict):
                    print(f"  {key}: {scalars(value)}")
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            print(f"  {key}: {scalars(item)}")
                        else:
                            print(f"  {key}: {item}")
        else:
            print(row)


def _dispatch(service, args):
    reports = Reports(service)
    command, action = args.command, getattr(args, "action", "")
    if command == "seed-demo":
        return seed_demo(service, args.file)
    if command == "serve":
        from .web import serve
        serve(service, port=args.port, open_browser=args.open)
        return {"served": True}
    if command == "setting":
        return (service.get_settings() if action == "list"
                else service.set_setting(args.key, args.value))
    if command == "client":
        if action == "add":
            return service.add_client(
                args.name, email=args.email, phone=args.phone,
                date_of_birth=args.dob, style_notes=args.style_notes,
                allergies=args.allergies, is_minor=args.minor,
                guardian_name=args.guardian_name,
                guardian_phone=args.guardian_phone,
                preferred_barber_id=args.preferred_barber)
        if action == "list":
            return service.list_clients()
        if action == "update":
            fields = {}
            for arg, field in (("name", "name"), ("email", "email"),
                               ("phone", "phone"), ("dob", "date_of_birth"),
                               ("style_notes", "style_notes"),
                               ("allergies", "allergies"),
                               ("guardian_name", "guardian_name"),
                               ("guardian_phone", "guardian_phone")):
                if getattr(args, arg) is not None:
                    fields[field] = getattr(args, arg)
            if args.deactivate:
                fields["active"] = False
            elif args.activate:
                fields["active"] = True
            if not fields:
                raise BarberError("nothing to update")
            return service.update_client(args.client_id, **fields)
        if action == "sign-consent":
            return service.sign_consent(args.client_id)
        if action == "patch-test":
            return service.add_patch_test(args.client_id, args.substance,
                                          result=args.result)
        if action == "add-credit":
            return service.add_client_credit(args.client_id,
                                             args.amount_cents)
        if action == "balance":
            return {"client_id": args.client_id,
                    "balance_cents":
                        service.client_balance_cents(args.client_id)}
    if command == "barber":
        if action == "add":
            hours = json.loads(args.working_hours) if args.working_hours \
                else None
            return service.add_barber(
                args.name, email=args.email, phone=args.phone,
                specialties=args.specialties,
                license_expires_on=args.license_expires,
                commission_bps=args.commission_bps,
                hourly_base_cents=args.hourly_base_cents,
                working_hours=hours)
        if action == "list":
            return service.list_barbers()
        if action == "update":
            fields = {}
            for arg, field in (("name", "name"), ("email", "email"),
                               ("phone", "phone"),
                               ("specialties", "specialties"),
                               ("license_expires", "license_expires_on"),
                               ("commission_bps", "commission_bps"),
                               ("hourly_base_cents", "hourly_base_cents")):
                if getattr(args, arg) is not None:
                    fields[field] = getattr(args, arg)
            if args.working_hours is not None:
                fields["working_hours"] = json.loads(args.working_hours)
            if args.deactivate:
                fields["active"] = False
            elif args.activate:
                fields["active"] = True
            if not fields:
                raise BarberError("nothing to update")
            return service.update_barber(args.barber_id, **fields)
        if action == "time-off":
            return service.add_time_off(args.barber_id, args.starts_on,
                                        args.ends_on, args.reason)
    if command == "chair":
        if action == "add":
            return service.add_chair(args.name, args.type)
        if action == "list":
            return service.list_chairs()
        if action == "sanitation":
            return service.log_sanitation(args.chair_id, method=args.method,
                                          performed_by=args.by)
        if action == "out-of-service":
            return service.update_chair(args.chair_id,
                                        out_of_service=not args.off)
    if command == "service":
        if action == "add":
            return service.add_service(
                args.name, category=args.category,
                duration_minutes=args.duration, buffer_minutes=args.buffer,
                price_cents=args.price_cents,
                requires_chair_type=args.chair_type,
                chemical=args.chemical, chemical_type=args.chemical_type,
                required_specialty=args.specialty,
                deposit_percent=args.deposit_percent)
        if action == "list":
            return service.list_services()
        if action == "update":
            fields = {}
            for arg, field in (("name", "name"),
                               ("category", "category"),
                               ("duration", "duration_minutes"),
                               ("buffer", "buffer_minutes"),
                               ("price_cents", "price_cents"),
                               ("chair_type", "requires_chair_type"),
                               ("chemical", "chemical"),
                               ("chemical_type", "chemical_type"),
                               ("specialty", "required_specialty"),
                               ("deposit_percent", "deposit_percent")):
                if getattr(args, arg) is not None:
                    fields[field] = getattr(args, arg)
            if args.deactivate:
                fields["active"] = False
            elif args.activate:
                fields["active"] = True
            if not fields:
                raise BarberError("nothing to update")
            return service.update_service(args.service_id, **fields)
    if command == "appointment":
        if action == "book":
            return service.book_appointment(
                args.client_id, args.barber_id, args.service_id,
                args.starts_at, chair_id=args.chair, notes=args.notes)
        if action == "recurring":
            return service.create_recurring(
                args.client_id, args.barber_id, args.service_id,
                args.starts_at, frequency=args.frequency,
                occurrences=args.occurrences, chair_id=args.chair)
        if action == "list":
            return service.list_appointments(args.status)
        if action == "check-in":
            return service.check_in(args.appointment_id)
        if action == "start":
            return service.start_service(args.appointment_id)
        if action == "cancel":
            return service.cancel_appointment(args.appointment_id)
        if action == "no-show":
            return service.mark_no_show(args.appointment_id)
        if action == "complete":
            return service.complete_appointment(
                args.appointment_id, discount_percent=args.discount_percent,
                membership_id=args.membership)
        if action == "pay-deposit":
            return service.pay_deposit(args.appointment_id,
                                       args.amount_cents, args.method)
        if action == "add-addon":
            return service.add_addon(args.appointment_id, args.service_id)
        if action == "reschedule":
            return service.reschedule_appointment(
                args.appointment_id, args.new_starts_at, chair_id=args.chair)
    if command == "walkin":
        if action == "add":
            return service.add_walkin(args.service_id, client_id=args.client,
                                      client_name=args.name,
                                      barber_id=args.barber)
        if action == "queue":
            return service.walkin_queue()
        if action == "call":
            return service.call_walkin(args.walkin_id)
        if action == "leave":
            return service.leave_walkin(args.walkin_id)
        if action == "finish":
            return service.finish_walkin(args.walkin_id)
        if action == "seat":
            return service.seat_walkin(args.walkin_id, args.barber_id,
                                       chair_id=args.chair)
    if command == "membership":
        if action == "add-plan":
            return service.add_membership_plan(
                args.name, plan_type=args.type,
                price_cents=args.price_cents, credits=args.credits,
                fair_use_cap=args.fair_use_cap, valid_days=args.valid_days,
                category=args.category)
        if action == "sell":
            family = [int(i) for i in args.family.split(",") if i.strip()] \
                if args.family else []
            return service.sell_membership(args.client_id, args.plan_id,
                                           family_client_ids=family,
                                           method=args.method)
        if action == "list":
            return service.list_memberships()
        if action == "freeze":
            return service.freeze_membership(args.membership_id)
        if action == "unfreeze":
            return service.unfreeze_membership(args.membership_id)
        if action == "cancel":
            return service.cancel_membership(args.membership_id)
        if action == "add-credits":
            return service.add_membership_credits(args.membership_id,
                                                  args.credits)
        if action == "redeem":
            return service.redeem_membership(args.membership_id,
                                             args.appointment_id)
    if command == "product":
        if action == "add":
            return service.add_product(
                args.sku, args.name, category=args.category,
                price_cents=args.price_cents, cost_cents=args.cost_cents,
                stock_qty=args.stock, reorder_point=args.reorder_point)
        if action == "list":
            return service.list_products()
        if action == "update":
            fields = {}
            for arg, field in (("name", "name"),
                               ("category", "category"),
                               ("price_cents", "price_cents"),
                               ("cost_cents", "cost_cents"),
                               ("reorder_point", "reorder_point")):
                if getattr(args, arg) is not None:
                    fields[field] = getattr(args, arg)
            if args.deactivate:
                fields["active"] = False
            elif args.activate:
                fields["active"] = True
            if not fields:
                raise BarberError("nothing to update")
            return service.update_product(args.product_id, **fields)
        if action == "low-stock":
            return service.low_stock()
        if action == "adjust-stock":
            return service.adjust_stock(args.product_id, args.delta,
                                        args.reason)
        if action == "sell":
            return service.sell_product(
                args.product_id, qty=args.qty, client_id=args.client,
                appointment_id=args.appointment, barber_id=args.barber,
                method=args.method)
    if command == "invoice":
        if action == "list":
            return service.list_invoices()
        if action == "show":
            return service.invoice_with_balance(args.invoice_id)
        if action == "pay":
            return service.record_payment(
                args.invoice_id, args.amount_cents, method=args.method,
                tip_cents=args.tip_cents, barber_id=args.barber,
                gift_card_code=args.gift_card)
        if action == "refund":
            return service.refund_payment(
                args.payment_id, args.amount_cents,
                tip_cents=args.tip_cents, reason=args.reason)
        if action == "void":
            return service.void_invoice(
                args.invoice_id, refund_payments=args.refund_payments)
    if command == "gift-card":
        if action == "create":
            return service.create_gift_card(args.code, args.amount_cents,
                                            expires_on=args.expires)
        if action == "check":
            return service.gift_card_by_code(args.code)
    if command == "payroll":
        if args.hours is not None and not args.barber:
            raise BarberError("--hours requires --barber")
        if args.barber:
            return service.payroll(args.barber, args.start_on, args.end_on,
                                   hours=args.hours)
        return service.payroll_all(args.start_on, args.end_on)
    if command == "report":
        start = args.start or None
        end = args.end or None
        handlers = {
            "summary": lambda: reports.summary(),
            "daily": lambda: reports.daily_revenue(start),
            "revenue": lambda: reports.revenue_summary(start, end),
            "by-barber": lambda: reports.revenue_by_barber(start, end),
            "by-service": lambda: reports.revenue_by_service(start, end),
            "by-category": lambda: reports.revenue_by_category(start, end),
            "chairs": lambda: reports.chair_utilization(start, end),
            "no-show": lambda: reports.no_show_rate(start, end),
            "retention": lambda: reports.retention(start, end),
            "top-clients": lambda: reports.top_clients(start, end),
            "low-stock": lambda: reports.low_stock(),
            "expiring": lambda: reports.expiring(args.days),
            "walkins": lambda: reports.walkin_stats(start, end),
            "tips": lambda: reports.tips_by_barber(start, end),
        }
        return handlers[args.name]()
    if command == "export-csv":
        text = io_csv.export_csv(service, args.table)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            return {"written": args.out, "bytes": len(text)}
        print(text, end="")
        return None
    if command == "import-csv":
        with open(args.file, encoding="utf-8-sig") as handle:
            return io_csv.import_csv(service, args.table, handle.read())
    if command == "backup":
        return io_csv.write_backup(service, args.file)
    if command == "restore":
        return io_csv.restore_backup(
            service, io_csv.read_backup_file(args.file))
    raise BarberError(f"unknown command {command!r}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = BarberService(args.db)
        result = _dispatch(service, args)
        if result is not None:
            _print(result, args.json,
                   service.get_settings().get("currency", "USD"))
        return 0
    except BarberError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
