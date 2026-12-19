"""Command line interface.

Examples:
  quotedesk --db quotes.db init
  quotedesk --db quotes.db seed-demo
  quotedesk --db quotes.db catalog add "Site visit" 350 --unit visit
  quotedesk --db quotes.db quote create --client "Dana Levi" \
      --catalog-item 1:2 --item "Extra cable|3.5|90|meter" --discount-percent 5
  quotedesk --db quotes.db quote print QD-2026-0001 --out quote.html
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date

from .domain import format_ils, format_qty
from .errors import QuoteDeskError, ValidationError
from .io_csv import (export_catalog_csv, export_quotes_csv,
                     import_catalog_csv, import_quotes_csv)
from .pdf import quote_pdf_bytes
from .render import render_quote_html, status_he
from .services import QuoteService
from .store import Store


def _parse_item_spec(text: str) -> dict:
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3 or len(parts) > 4:
        raise ValidationError(
            '--item must be "description|quantity|unit_price[|unit]"')
    return {"description": parts[0], "quantity": parts[1],
            "unit_price": parts[2], "unit": parts[3] if len(parts) == 4 else ""}


def _parse_catalog_spec(text: str) -> dict:
    if ":" in text:
        item_id, qty = text.split(":", 1)
    else:
        item_id, qty = text, "1"
    if not item_id.strip().isdigit():
        raise ValidationError('--catalog-item must be "ID" or "ID:QUANTITY"')
    return {"catalog_id": int(item_id), "quantity": qty.strip() or "1"}


def _quote_line(q: dict) -> str:
    return (f"{q['number']}  {q['issue_date'].isoformat()}  "
            f"{status_he(q['status']):<6}  {q['client_name']}  "
            f"{format_ils(q['grand_total'])}")


def _print_quote(q: dict) -> None:
    print(f"הצעת מחיר {q['number']} ({status_he(q['status'])})")
    print("מסמך זה הוא הצעת מחיר בלבד ואינו חשבונית מס.")
    print(f"לקוח: {q['client_name']}  {q['client_phone']}")
    print(f"תאריך: {q['issue_date'].isoformat()}  "
          f"בתוקף עד: {q['valid_until'].isoformat() if q['valid_until'] else '-'}")
    for i, item in enumerate(q["items"], 1):
        print(f"  {i}. {item['description']} x{format_qty(item['quantity'])}"
              f" {item['unit']} @ {format_ils(item['unit_price'])}"
              f" = {format_ils(item['line_total'])}")
    print(f"סכום ביניים: {format_ils(q['subtotal'])}")
    if q["discount_total"] > 0:
        print(f"הנחה: -{format_ils(q['discount_total'])}")
    print(f"לפני מע\"מ: {format_ils(q['net_total'])}")
    print(f"מע\"מ {format_qty(q['vat_rate'])}%: {format_ils(q['vat_total'])}")
    print(f"סה\"כ כולל מע\"מ: {format_ils(q['grand_total'])}")
    if q["payment_terms"]:
        print(f"תנאי תשלום: {q['payment_terms']}")
    if q["notes"]:
        print(f"הערות: {q['notes']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quotedesk",
        description="QuoteDesk - local quote generator (a quote is NOT "
                    "a tax invoice).")
    parser.add_argument("--db", default=os.environ.get(
        "QUOTEDESK_DB", "quotedesk.db"), help="SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database")
    sub.add_parser("seed-demo", help="load fictional demo data")

    profile = sub.add_parser("profile", help="business profile")
    profile_sub = profile.add_subparsers(dest="profile_command", required=True)
    profile_sub.add_parser("show")
    pset = profile_sub.add_parser("set")
    pset.add_argument("--business-name")
    pset.add_argument("--dealer-number")
    pset.add_argument("--phone")
    pset.add_argument("--email")
    pset.add_argument("--address")
    pset.add_argument("--logo-path")
    pset.add_argument("--number-prefix")
    pset.add_argument("--payment-terms")
    pset.add_argument("--validity-days", type=int)
    pset.add_argument("--vat-rate")

    catalog = sub.add_parser("catalog", help="price catalog")
    cat_sub = catalog.add_subparsers(dest="catalog_command", required=True)
    cadd = cat_sub.add_parser("add")
    cadd.add_argument("name")
    cadd.add_argument("unit_price")
    cadd.add_argument("--description", default="")
    cadd.add_argument("--category", default="")
    cadd.add_argument("--unit", default="")
    clist = cat_sub.add_parser("list")
    clist.add_argument("--search", default="")
    clist.add_argument("--all", action="store_true")
    cupd = cat_sub.add_parser("update")
    cupd.add_argument("id", type=int)
    cupd.add_argument("--name")
    cupd.add_argument("--unit-price")
    cupd.add_argument("--description")
    cupd.add_argument("--category")
    cupd.add_argument("--unit")
    cupd.add_argument("--active", choices=["yes", "no"])
    cdel = cat_sub.add_parser("delete")
    cdel.add_argument("id", type=int)

    quote = sub.add_parser("quote", help="quotes")
    q_sub = quote.add_subparsers(dest="quote_command", required=True)
    qcreate = q_sub.add_parser("create")
    qcreate.add_argument("--client", required=True)
    qcreate.add_argument("--client-phone", default="")
    qcreate.add_argument("--client-email", default="")
    qcreate.add_argument("--client-address", default="")
    qcreate.add_argument("--item", action="append", default=[],
                         help='"description|quantity|unit_price[|unit]"')
    qcreate.add_argument("--catalog-item", action="append", default=[],
                         help='"ID[:QUANTITY]"')
    qcreate.add_argument("--discount-percent", default="0")
    qcreate.add_argument("--discount-amount", default="0")
    qcreate.add_argument("--vat-rate")
    qcreate.add_argument("--vat-included", action="store_true",
                         help="line prices already include VAT")
    qcreate.add_argument("--issue-date")
    qcreate.add_argument("--validity-days", type=int)
    qcreate.add_argument("--valid-until")
    qcreate.add_argument("--payment-terms")
    qcreate.add_argument("--notes", default="")
    qcreate.add_argument("--sent", action="store_true",
                         help="create directly in 'sent' status")
    qlist = q_sub.add_parser("list")
    qlist.add_argument("--status", default="")
    qlist.add_argument("--search", default="")
    qshow = q_sub.add_parser("show")
    qshow.add_argument("id")
    qstatus = q_sub.add_parser("status")
    qstatus.add_argument("id")
    qstatus.add_argument("status",
                         choices=["draft", "sent", "approved", "rejected"])
    qdup = q_sub.add_parser("duplicate")
    qdup.add_argument("id")
    qdel = q_sub.add_parser("delete")
    qdel.add_argument("id")
    qprint = q_sub.add_parser("print", help="write printable Hebrew HTML")
    qprint.add_argument("id")
    qprint.add_argument("--out", required=True)
    qpdf = q_sub.add_parser("pdf", help="write an ASCII summary PDF")
    qpdf.add_argument("id")
    qpdf.add_argument("--out", required=True)

    reminders = sub.add_parser("due-reminders",
                               help="sent quotes awaiting a decision")
    reminders.add_argument("--days", type=int, default=7)
    sub.add_parser("dashboard")
    sub.add_parser("report")

    export = sub.add_parser("export", help="export CSV")
    export.add_argument("kind", choices=["catalog", "quotes"])
    export.add_argument("--out")
    imp = sub.add_parser("import", help="import CSV")
    imp.add_argument("kind", choices=["catalog", "quotes"])
    imp.add_argument("file")

    serve = sub.add_parser("serve", help="local Hebrew web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--allowed-host", action="append", default=[])
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    service = QuoteService(store)
    try:
        return _run(args, store, service)
    except QuoteDeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


def _run(args, store, service) -> int:
    cmd = args.command
    if cmd == "init":
        print(f"initialized {args.db}")
    elif cmd == "seed-demo":
        result = service.seed_demo()
        print(f"demo seeded: {result['catalog_items']} catalog items, "
              f"quotes {', '.join(result['quotes'])}")
    elif cmd == "profile":
        if args.profile_command == "show":
            profile = service.profile()
            for key in ("business_name", "dealer_number", "phone", "email",
                        "address", "logo_path", "number_prefix",
                        "default_payment_terms", "default_validity_days",
                        "default_vat_rate"):
                print(f"{key}: {profile[key]}")
        else:
            fields = {}
            mapping = {"business_name": args.business_name,
                       "dealer_number": args.dealer_number,
                       "phone": args.phone, "email": args.email,
                       "address": args.address, "logo_path": args.logo_path,
                       "number_prefix": args.number_prefix,
                       "default_payment_terms": args.payment_terms,
                       "default_validity_days": args.validity_days,
                       "default_vat_rate": args.vat_rate}
            fields = {k: v for k, v in mapping.items() if v is not None}
            if not fields:
                raise ValidationError("nothing to update")
            service.set_profile(**fields)
            print("profile updated")
    elif cmd == "catalog":
        if args.catalog_command == "add":
            item = service.add_catalog_item(
                args.name, args.unit_price, description=args.description,
                category=args.category, unit=args.unit)
            print(f"catalog item {item['id']}: {item['name']} "
                  f"{format_ils(item['unit_price'])}")
        elif args.catalog_command == "list":
            for item in store.list_catalog(include_inactive=args.all,
                                           search=args.search):
                state = "" if item["active"] else " (inactive)"
                print(f"{item['id']:>4}  [{item['category']}] {item['name']}"
                      f"  {format_ils(item['unit_price'])} / {item['unit']}"
                      f"{state}")
        elif args.catalog_command == "update":
            fields = {k: v for k, v in
                      {"name": args.name, "unit_price": args.unit_price,
                       "description": args.description,
                       "category": args.category, "unit": args.unit}.items()
                      if v is not None}
            if args.active:
                fields["active"] = args.active == "yes"
            item = service.update_catalog_item(args.id, **fields)
            print(f"catalog item {item['id']} updated")
        elif args.catalog_command == "delete":
            store.delete_catalog_item(args.id)
            print(f"catalog item {args.id} deleted")
    elif cmd == "quote":
        if args.quote_command == "create":
            items = [_parse_catalog_spec(s) for s in args.catalog_item]
            items += [_parse_item_spec(s) for s in args.item]
            if not items:
                raise ValidationError(
                    "add at least one --item or --catalog-item")
            quote = service.create_quote(
                client_name=args.client, items=items,
                client_phone=args.client_phone,
                client_email=args.client_email,
                client_address=args.client_address,
                issue_date=args.issue_date, validity_days=args.validity_days,
                valid_until=args.valid_until,
                payment_terms=args.payment_terms, notes=args.notes,
                discount_percent=args.discount_percent,
                discount_amount=args.discount_amount, vat_rate=args.vat_rate,
                vat_included=args.vat_included,
                status="sent" if args.sent else "draft")
            _print_quote(quote)
        elif args.quote_command == "list":
            for quote in store.list_quotes(status=args.status,
                                           search=args.search):
                print(_quote_line(quote))
        elif args.quote_command == "show":
            _print_quote(store.get_quote(args.id))
        elif args.quote_command == "status":
            quote = service.set_status(args.id, args.status)
            print(_quote_line(quote))
        elif args.quote_command == "duplicate":
            quote = service.duplicate_quote(args.id)
            print(_quote_line(quote))
        elif args.quote_command == "delete":
            quote = store.get_quote(args.id)
            store.delete_quote(quote["id"])
            print(f"deleted {quote['number']}")
        elif args.quote_command == "print":
            quote = store.get_quote(args.id)
            html = render_quote_html(service.profile(), quote)
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(html)
            print(f"wrote {args.out}")
        elif args.quote_command == "pdf":
            quote = store.get_quote(args.id)
            with open(args.out, "wb") as handle:
                handle.write(quote_pdf_bytes(service.profile(), quote))
            print(f"wrote {args.out}")
    elif cmd == "due-reminders":
        due = service.reminders(args.days)
        if not due:
            print("אין הצעות שממתינות לתזכורת")
        for quote in due:
            extra = " (פג תוקף)" if quote["expired"] else ""
            print(f"{_quote_line(quote)}  ממתינה {quote['days_waiting']} ימים"
                  f"  טלפון: {quote['client_phone']}{extra}")
    elif cmd == "dashboard":
        data = service.dashboard()
        print(f"הצעות מחיר: {data['total_quotes']}  "
              f"טיוטות {data['by_status']['draft']}  "
              f"נשלחו {data['by_status']['sent']}  "
              f"אושרו {data['by_status']['approved']}  "
              f"נדחו {data['by_status']['rejected']}")
        print(f"סך מאושר: {format_ils(data['approved_total'])}  "
              f"ממתין לאישור: {format_ils(data['pending_total'])}")
        conversion = data["conversion_percent"]
        print("אחוז אישור: " + (f"{conversion}%" if conversion is not None
                                else "-"))
        print(f"ממוצע להצעה: {format_ils(data['average_quote'])}  "
              f"תזכורות: {data['reminders_due']}  "
              f"פגות תוקף בקרוב: {data['expiring_within_7_days']}  "
              f"פג תוקף פתוחות: {data['expired_open']}")
    elif cmd == "report":
        report = service.report()
        for month, bucket in report["by_month"].items():
            print(f"{month}: {bucket['quotes']} הצעות, "
                  f"אושרו {bucket['approved']} "
                  f"({format_ils(bucket['approved_total'])}), "
                  f"סך מוצע {format_ils(bucket['quoted_total'])}")
        if not report["by_month"]:
            print("אין נתונים")
    elif cmd == "export":
        text = (export_catalog_csv(store.list_catalog(include_inactive=True))
                if args.kind == "catalog"
                else export_quotes_csv(store.list_quotes(limit=5000)))
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            print(f"wrote {args.out}")
        else:
            sys.stdout.write(text)
    elif cmd == "import":
        with open(args.file, "r", encoding="utf-8-sig", newline="") as handle:
            text = handle.read()
        result = (import_catalog_csv(service, text) if args.kind == "catalog"
                  else import_quotes_csv(service, text))
        print(f"created {len(result['created'])}: "
              f"{', '.join(str(c) for c in result['created'])}")
        for error in result["errors"]:
            print(f"error: {error}", file=sys.stderr)
        if result["errors"]:
            return 1
    elif cmd == "serve":
        from .web import serve
        token = os.environ.get("QUOTEDESK_TOKEN", "")
        serve(store, service, host=args.host, port=args.port, token=token,
              allowed_hosts=args.allowed_host)
    else:  # pragma: no cover - argparse enforces choices
        raise ValidationError(f"unknown command {cmd}")
    return 0
