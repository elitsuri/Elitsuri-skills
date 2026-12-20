"""Command-line interface for SpaDesk Pro.

Every command prints JSON (except ``serve``). Global options:
``--db PATH`` (default spadesk.db) and ``--now ISO`` to override the
clock, which makes scripts and tests deterministic.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime

from . import io_csv
from .domain import parse_datetime
from .errors import SpaError
from .reports import Reports
from .services import SpaService
from .web import serve


def _csv_list(value):
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


def _int_list(value):
    if not value:
        return None
    return [int(v) for v in value.split(",") if v.strip()]


def _json_arg(value, field):
    if not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        raise SpaError(f"{field} must be valid JSON.")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="spadesk", description="SpaDesk Pro — spa management")
    parser.add_argument("--db", default="spadesk.db",
                        help="SQLite database path")
    parser.add_argument("--now", default=None,
                        help="override clock, ISO datetime")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, **kwargs):
        return sub.add_parser(name, **kwargs)

    cmd("init", help="create/open the database and show settings")
    p = cmd("settings")
    p.add_argument("--set", action="append", default=[],
                   metavar="KEY=VALUE")
    cmd("integrity")

    p = cmd("add-client"); p.add_argument("name")
    p.add_argument("--email", default=""); p.add_argument("--phone", default="")
    p.add_argument("--status", default="active")
    p.add_argument("--health-flags", default="")
    p.add_argument("--allergies", default="")
    p.add_argument("--pregnant", action="store_true")
    p.add_argument("--consent-signed-on", default="")
    p.add_argument("--consent-expires-on", default="")
    p.add_argument("--emergency-name", default="")
    p.add_argument("--emergency-phone", default="")
    p = cmd("clients"); p.add_argument("--status")
    p = cmd("client"); p.add_argument("id", type=int)
    p = cmd("update-client"); p.add_argument("id", type=int)
    p.add_argument("--name"); p.add_argument("--notes")
    p.add_argument("--emergency-name"); p.add_argument("--emergency-phone")
    p.add_argument("--status"); p.add_argument("--pregnant", choices=["true", "false"])
    p.add_argument("--health-flags"); p.add_argument("--allergies")
    p.add_argument("--consent-signed-on"); p.add_argument("--consent-expires-on")
    p.add_argument("--email"); p.add_argument("--phone")

    p = cmd("add-therapist"); p.add_argument("name")
    p.add_argument("--specialties", default="")
    p.add_argument("--email", default=""); p.add_argument("--phone", default="")
    p.add_argument("--availability", default="",
                   help='JSON, e.g. {"monday":[["09:00","17:00"]]}')
    p.add_argument("--per-treatment-fee-cents", type=int, default=0)
    p.add_argument("--revenue-share-bps", type=int, default=0)
    p = cmd("therapists"); p.add_argument("--status")
    p = cmd("therapist"); p.add_argument("id", type=int)
    p = cmd("update-therapist"); p.add_argument("id", type=int)
    p.add_argument("--name"); p.add_argument("--email")
    p.add_argument("--phone"); p.add_argument("--notes")
    p.add_argument("--status"); p.add_argument("--availability")
    p.add_argument("--specialties")
    p.add_argument("--per-treatment-fee-cents", type=int)
    p.add_argument("--revenue-share-bps", type=int)
    p = cmd("add-certification"); p.add_argument("therapist_id", type=int)
    p.add_argument("name"); p.add_argument("--issued-on", default="")
    p.add_argument("--expires-on", default="")
    p.add_argument("--cert-type", default="")

    p = cmd("add-room"); p.add_argument("name"); p.add_argument("room_type")
    p.add_argument("--capacity", type=int, default=1)
    cmd("rooms")
    p = cmd("room-active"); p.add_argument("id", type=int)
    p.add_argument("active", choices=["true", "false"])

    p = cmd("add-service"); p.add_argument("name")
    p.add_argument("--duration-minutes", type=int, required=True)
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--buffer-minutes", type=int, default=0)
    p.add_argument("--credit-cost", type=int, default=1)
    p.add_argument("--required-specialty", default="")
    p.add_argument("--required-certification", default="")
    p.add_argument("--room-type", default="")
    p.add_argument("--contraindicated-flags", default="")
    p.add_argument("--couples", action="store_true")
    p.add_argument("--prenatal", action="store_true")
    p.add_argument("--heat", action="store_true")
    p.add_argument("--deep-pressure", action="store_true")
    cmd("services")
    p = cmd("service-active"); p.add_argument("id", type=int)
    p.add_argument("active", choices=["true", "false"])

    p = cmd("add-addon"); p.add_argument("name")
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--duration-minutes", type=int, default=0)
    p.add_argument("--allergen-tags", default="")
    cmd("addons")
    p = cmd("addon-active"); p.add_argument("id", type=int)
    p.add_argument("active", choices=["true", "false"])

    p = cmd("add-package-plan"); p.add_argument("name")
    p.add_argument("--credits", type=int, required=True)
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--valid-days", type=int, default=365)
    p.add_argument("--freeze-allowance-days", type=int, default=0)
    p.add_argument("--intro-only", action="store_true")
    cmd("package-plans")
    p = cmd("package-plan-active"); p.add_argument("id", type=int)
    p.add_argument("active", choices=["true", "false"])
    p = cmd("purchase-package")
    p.add_argument("client_id", type=int); p.add_argument("plan_id", type=int)
    p.add_argument("--starts-on"); p.add_argument("--pay-method")
    p.add_argument("--gift-card-code")
    p = cmd("packages"); p.add_argument("--client-id", type=int)
    p.add_argument("--status")
    p = cmd("package"); p.add_argument("id", type=int)
    p = cmd("credit-balance"); p.add_argument("client_id", type=int)
    p.add_argument("--on-date")
    p = cmd("adjust-credits"); p.add_argument("package_id", type=int)
    p.add_argument("delta", type=int); p.add_argument("--note", default="")
    p = cmd("freeze-package"); p.add_argument("package_id", type=int)
    p = cmd("unfreeze-package"); p.add_argument("package_id", type=int)
    p = cmd("cancel-package"); p.add_argument("package_id", type=int)

    p = cmd("book")
    p.add_argument("client_id", type=int); p.add_argument("service_id", type=int)
    p.add_argument("room_id", type=int); p.add_argument("therapist_id", type=int)
    p.add_argument("starts_at")
    p.add_argument("--therapist2-id", type=int)
    p.add_argument("--partner-client-id", type=int)
    p.add_argument("--addon-ids", default="")
    p.add_argument("--use-credit", action="store_true")
    p.add_argument("--notes", default="")
    p = cmd("appointments")
    p.add_argument("--client-id", type=int)
    p.add_argument("--therapist-id", type=int)
    p.add_argument("--room-id", type=int); p.add_argument("--status")
    p.add_argument("--from-dt"); p.add_argument("--to-dt")
    p = cmd("appointment"); p.add_argument("id", type=int)
    p = cmd("check-in"); p.add_argument("id", type=int)
    p = cmd("complete"); p.add_argument("id", type=int)
    p = cmd("cancel"); p.add_argument("id", type=int)
    p.add_argument("--reason", default="client")
    p.add_argument("--no-promote", action="store_true")
    p = cmd("no-show"); p.add_argument("id", type=int)

    p = cmd("waitlist-add")
    p.add_argument("client_id", type=int); p.add_argument("service_id", type=int)
    p.add_argument("earliest_at"); p.add_argument("latest_at")
    p.add_argument("--preferred-therapist-id", type=int)
    p.add_argument("--partner-client-id", type=int)
    p.add_argument("--use-credit", action="store_true")
    p = cmd("waitlist"); p.add_argument("--status", default="waiting")
    p = cmd("waitlist-cancel"); p.add_argument("id", type=int)
    p = cmd("waitlist-promote"); p.add_argument("starts_at")
    p.add_argument("therapist_id", type=int); p.add_argument("room_id", type=int)

    p = cmd("add-product"); p.add_argument("sku"); p.add_argument("name")
    p.add_argument("--price-cents", type=int, required=True)
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--low-stock-threshold", type=int, default=0)
    p = cmd("products"); p.add_argument("--low-stock", action="store_true")
    p = cmd("update-product"); p.add_argument("id", type=int)
    p.add_argument("--price-cents", type=int)
    p.add_argument("--low-stock-threshold", type=int)
    p.add_argument("--active", choices=["true", "false"])
    p = cmd("adjust-stock"); p.add_argument("product_id", type=int)
    p.add_argument("delta", type=int)
    p = cmd("sell-retail"); p.add_argument("items",
                                           help="product_id:qty,...")
    p.add_argument("--client-id", type=int); p.add_argument("--pay-method")
    p.add_argument("--gift-card-code")

    p = cmd("issue-gift-card"); p.add_argument("amount_cents", type=int)
    p.add_argument("--code"); p.add_argument("--expires-on", default="")
    p.add_argument("--purchaser-client-id", type=int)
    p.add_argument("--recipient-name", default="")
    cmd("gift-cards")
    p = cmd("gift-card"); p.add_argument("code")
    p = cmd("cancel-gift-card"); p.add_argument("code")

    p = cmd("create-invoice"); p.add_argument("--client-id", type=int)
    p.add_argument("--kind", default="other")
    p.add_argument("--lines", required=True,
                   help='JSON [{"description":"x","qty":1,'
                        '"unit_net_cents":1000}]')
    p.add_argument("--due-on", default=""); p.add_argument("--note", default="")
    p = cmd("invoices"); p.add_argument("--client-id", type=int)
    p.add_argument("--status"); p.add_argument("--kind")
    p = cmd("invoice"); p.add_argument("id", type=int)
    p = cmd("pay"); p.add_argument("invoice_id", type=int)
    p.add_argument("--amount-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--gift-card-code"); p.add_argument("--note", default="")
    p = cmd("refund"); p.add_argument("invoice_id", type=int)
    p.add_argument("--amount-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--gift-card-code"); p.add_argument("--note", default="")
    p = cmd("void-invoice"); p.add_argument("id", type=int)
    p = cmd("write-off-invoice"); p.add_argument("id", type=int)
    p = cmd("payments"); p.add_argument("--invoice-id", type=int)

    cmd("sweep")
    p = cmd("seed-demo"); p.add_argument("--file", default=None)

    p = cmd("report"); p.add_argument("name", choices=[
        "summary", "revenue", "arrears", "room-utilization",
        "therapist-utilization", "outcomes", "package-liability",
        "gift-card-liability", "expiring", "retail", "payroll"])
    p.add_argument("--from-dt"); p.add_argument("--to-dt")
    p.add_argument("--within-days", type=int, default=30)
    p = cmd("statement"); p.add_argument("client_id", type=int)

    p = cmd("export-csv"); p.add_argument("directory")
    p = cmd("import-csv"); p.add_argument("directory")
    p = cmd("backup"); p.add_argument("path")
    p = cmd("restore"); p.add_argument("path")

    p = cmd("serve"); p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    return parser


def _demo_path(explicit):
    if explicit:
        return explicit
    candidates = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(os.path.join(bundle, "examples",
                                       "demo-data.json"))
    candidates += [
        os.path.join(os.getcwd(), "examples", "demo-data.json"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "..", "examples", "demo-data.json"),
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        clock = None
        if args.now:
            fixed = parse_datetime(args.now, "--now")
            clock = lambda: fixed  # noqa: E731
        service = SpaService(args.db, clock=clock)
        reports = Reports(service)
        now = service._now()
        result = _dispatch(args, service, reports, now)
    except SpaError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(json.dumps({"error": f"database error: {exc}"}),
              file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"error": str(exc) or
                          exc.__class__.__name__}),
              file=sys.stderr)
        return 2
    finally:
        if service is not None and args.command != "serve":
            service.close()
    if result is not None:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _dispatch(args, svc, reports, now):
    command = args.command
    if command == "init":
        return {"db": svc.store.path, "settings": svc.get_settings(),
                "integrity": svc.store.integrity_check()}
    if command == "settings":
        if args.set:
            updates = {}
            for item in args.set:
                if "=" not in item:
                    raise SpaError(f"--set expects KEY=VALUE, got {item!r}")
                key, value = item.split("=", 1)
                updates[key.strip()] = value.strip()
            return svc.set_settings(updates)
        return svc.get_settings()
    if command == "integrity":
        return svc.store.integrity_check()
    if command == "add-client":
        return svc.add_client(
            args.name, email=args.email, phone=args.phone,
            status=args.status,
            health_flags=_csv_list(args.health_flags),
            allergies=_csv_list(args.allergies),
            pregnant=args.pregnant,
            consent_signed_on=args.consent_signed_on,
            consent_expires_on=args.consent_expires_on,
            emergency_name=args.emergency_name,
            emergency_phone=args.emergency_phone, now=now)
    if command == "clients":
        return svc.list_clients(status=args.status)
    if command == "client":
        return svc.get_client(args.id)
    if command == "update-client":
        fields = {}
        for attr in ("name", "notes", "emergency_name",
                     "emergency_phone", "status", "email", "phone",
                     "consent_signed_on", "consent_expires_on"):
            value = getattr(args, attr)
            if value is not None:
                fields[attr] = value
        if args.pregnant is not None:
            fields["pregnant"] = args.pregnant == "true"
        if args.health_flags is not None:
            fields["health_flags"] = _csv_list(args.health_flags) or []
        if args.allergies is not None:
            fields["allergies"] = _csv_list(args.allergies) or []
        return svc.update_client(args.id, now=now, **fields)
    if command == "add-therapist":
        return svc.add_therapist(
            args.name, _csv_list(args.specialties), email=args.email,
            phone=args.phone,
            availability=_json_arg(args.availability, "availability"),
            per_treatment_fee_cents=args.per_treatment_fee_cents,
            revenue_share_bps=args.revenue_share_bps, now=now)
    if command == "therapists":
        return svc.list_therapists(status=args.status)
    if command == "therapist":
        return svc.get_therapist(args.id)
    if command == "update-therapist":
        fields = {}
        for attr in ("name", "email", "phone", "notes", "status"):
            value = getattr(args, attr)
            if value is not None:
                fields[attr] = value
        if args.availability is not None:
            fields["availability"] = _json_arg(args.availability,
                                               "availability")
        if args.specialties is not None:
            fields["specialties"] = _csv_list(args.specialties) or []
        if args.per_treatment_fee_cents is not None:
            fields["per_treatment_fee_cents"] = \
                args.per_treatment_fee_cents
        if args.revenue_share_bps is not None:
            fields["revenue_share_bps"] = args.revenue_share_bps
        return svc.update_therapist(args.id, now=now, **fields)
    if command == "add-certification":
        return svc.add_certification(args.therapist_id, args.name,
                                     issued_on=args.issued_on,
                                     expires_on=args.expires_on,
                                     cert_type=args.cert_type, now=now)
    if command == "add-room":
        return svc.add_room(args.name, args.room_type,
                            capacity=args.capacity, now=now)
    if command == "rooms":
        return svc.list_rooms()
    if command == "room-active":
        return svc.set_room_active(args.id, args.active == "true")
    if command == "add-service":
        return svc.add_service(
            args.name, args.duration_minutes, args.price_cents,
            buffer_minutes=args.buffer_minutes,
            credit_cost=args.credit_cost,
            required_specialty=args.required_specialty,
            required_certification=args.required_certification,
            room_type=args.room_type,
            contraindicated_flags=_csv_list(args.contraindicated_flags),
            is_couples=args.couples, is_prenatal=args.prenatal,
            is_heat=args.heat, is_deep_pressure=args.deep_pressure,
            now=now)
    if command == "services":
        return svc.list_services()
    if command == "service-active":
        return svc.set_service_active(args.id, args.active == "true")
    if command == "add-addon":
        return svc.add_addon(
            args.name, args.price_cents,
            duration_minutes=args.duration_minutes,
            allergen_tags=_csv_list(args.allergen_tags), now=now)
    if command == "addons":
        return svc.list_addons()
    if command == "addon-active":
        return svc.set_addon_active(args.id, args.active == "true")
    if command == "add-package-plan":
        return svc.add_package_plan(
            args.name, args.credits, args.price_cents,
            valid_days=args.valid_days,
            freeze_allowance_days=args.freeze_allowance_days,
            intro_only=args.intro_only, now=now)
    if command == "package-plan-active":
        return svc.set_package_plan_active(args.id,
                                           args.active == "true")
    if command == "package-plans":
        return svc.list_package_plans()
    if command == "purchase-package":
        return svc.purchase_package(
            args.client_id, args.plan_id, starts_on=args.starts_on,
            pay_method=args.pay_method,
            gift_card_code=args.gift_card_code, now=now)
    if command == "packages":
        return svc.list_packages(client_id=args.client_id,
                                 status=args.status)
    if command == "package":
        return svc.get_package(args.id)
    if command == "credit-balance":
        return svc.client_credit_balance(args.client_id,
                                         on_date=args.on_date, now=now)
    if command == "adjust-credits":
        return svc.adjust_credits(args.package_id, args.delta,
                                  note=args.note, now=now)
    if command == "freeze-package":
        return svc.freeze_package(args.package_id, now=now)
    if command == "unfreeze-package":
        return svc.unfreeze_package(args.package_id, now=now)
    if command == "cancel-package":
        return svc.cancel_package(args.package_id, now=now)
    if command == "book":
        return svc.book_appointment(
            args.client_id, args.service_id, args.room_id,
            args.therapist_id, args.starts_at,
            therapist2_id=args.therapist2_id,
            partner_client_id=args.partner_client_id,
            addon_ids=_int_list(args.addon_ids),
            use_credit=args.use_credit, notes=args.notes, now=now)
    if command == "appointments":
        return svc.list_appointments(
            client_id=args.client_id, therapist_id=args.therapist_id,
            room_id=args.room_id, status=args.status,
            from_dt=args.from_dt, to_dt=args.to_dt)
    if command == "appointment":
        return svc.get_appointment(args.id)
    if command == "check-in":
        return svc.check_in(args.id, now=now)
    if command == "complete":
        return svc.complete_appointment(args.id, now=now)
    if command == "cancel":
        return svc.cancel_appointment(
            args.id, reason=args.reason, now=now,
            promote_waitlist=not args.no_promote)
    if command == "no-show":
        return svc.mark_no_show(args.id, now=now)
    if command == "waitlist-add":
        return svc.add_to_waitlist(
            args.client_id, args.service_id, args.earliest_at,
            args.latest_at,
            preferred_therapist_id=args.preferred_therapist_id,
            partner_client_id=args.partner_client_id,
            use_credit=args.use_credit, now=now)
    if command == "waitlist":
        return svc.list_waitlist(
            status=None if args.status == "all" else args.status)
    if command == "waitlist-cancel":
        return svc.cancel_waitlist_entry(args.id, now=now)
    if command == "waitlist-promote":
        return svc.promote_waitlist(args.starts_at, args.therapist_id,
                                    args.room_id, now=now)
    if command == "add-product":
        return svc.add_product(
            args.sku, args.name, args.price_cents, stock=args.stock,
            low_stock_threshold=args.low_stock_threshold, now=now)
    if command == "products":
        return svc.list_products(low_stock_only=args.low_stock)
    if command == "update-product":
        return svc.update_product(
            args.id, price_cents=args.price_cents,
            low_stock_threshold=args.low_stock_threshold,
            active=None if args.active is None
            else args.active == "true")
    if command == "adjust-stock":
        return svc.adjust_stock(args.product_id, args.delta, now=now)
    if command == "sell-retail":
        items = []
        for part in args.items.split(","):
            product_id, _, qty = part.partition(":")
            items.append((int(product_id), int(qty or "1")))
        return svc.sell_retail(items, client_id=args.client_id,
                               pay_method=args.pay_method,
                               gift_card_code=args.gift_card_code,
                               now=now)
    if command == "issue-gift-card":
        return svc.issue_gift_card(
            args.amount_cents, code=args.code,
            expires_on=args.expires_on,
            purchaser_client_id=args.purchaser_client_id,
            recipient_name=args.recipient_name, now=now)
    if command == "gift-cards":
        return svc.list_gift_cards()
    if command == "gift-card":
        return svc.get_gift_card(code=args.code)
    if command == "cancel-gift-card":
        return svc.cancel_gift_card(code=args.code, now=now)
    if command == "create-invoice":
        return svc.create_invoice(
            args.client_id, _json_arg(args.lines, "lines"),
            kind=args.kind, due_on=args.due_on, note=args.note, now=now)
    if command == "invoices":
        return svc.list_invoices(client_id=args.client_id,
                                 status=args.status, kind=args.kind)
    if command == "invoice":
        return svc.get_invoice(args.id)
    if command == "pay":
        return svc.pay_invoice(args.invoice_id,
                               amount_cents=args.amount_cents,
                               method=args.method,
                               gift_card_code=args.gift_card_code,
                               note=args.note, now=now)
    if command == "refund":
        return svc.refund_invoice(args.invoice_id,
                                  amount_cents=args.amount_cents,
                                  method=args.method,
                                  gift_card_code=args.gift_card_code,
                                  note=args.note, now=now)
    if command == "void-invoice":
        return svc.void_invoice(args.id, now=now)
    if command == "write-off-invoice":
        return svc.write_off_invoice(args.id, now=now)
    if command == "payments":
        return svc.list_payments(invoice_id=args.invoice_id)
    if command == "sweep":
        return svc.sweep_expired(now=now)
    if command == "seed-demo":
        path = _demo_path(args.file)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return svc.seed_demo(data, now=now)
    if command == "report":
        name = args.name.replace("-", "_")
        if name == "summary":
            return reports.summary(now=now)
        if name == "arrears":
            return reports.arrears(now=now)
        if name == "package_liability":
            return reports.package_liability(now=now)
        if name == "gift_card_liability":
            return reports.gift_card_liability(now=now)
        if name == "expiring":
            return reports.expiring(within_days=args.within_days,
                                    now=now)
        if name == "outcomes":
            return reports.appointment_outcomes(
                from_dt=args.from_dt, to_dt=args.to_dt, now=now)
        method = getattr(reports, name)
        return method(from_dt=args.from_dt, to_dt=args.to_dt, now=now)
    if command == "statement":
        return reports.client_statement(args.client_id, now=now)
    if command == "export-csv":
        return io_csv.export_csv(svc, args.directory)
    if command == "import-csv":
        return io_csv.import_csv(svc, args.directory)
    if command == "backup":
        data = io_csv.backup_json(svc, now=now)
        with open(args.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        return {"path": args.path,
                "rows": {k: len(v) for k, v in data["tables"].items()}}
    if command == "restore":
        with open(args.path, encoding="utf-8") as fh:
            data = json.load(fh)
        return io_csv.restore_json(svc, data)
    if command == "serve":
        return serve(svc, host=args.host, port=args.port)
    raise SpaError(f"Unknown command {command!r}")  # pragma: no cover
