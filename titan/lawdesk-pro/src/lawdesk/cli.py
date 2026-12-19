"""Command-line interface. Hebrew output for the office, English --help."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import domain as d
from . import io_csv
from .demo import seed_demo
from .errors import LawDeskError
from .services import LawDesk
from .store import Store
from .web import serve


def default_db_path():
    env = os.environ.get("LAWDESK_DB")
    if env:
        return env
    return str(Path.home() / ".lawdesk" / "lawdesk.db")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="lawdesk",
        description="LawDesk Pro — local law-office management "
                    "(clients, matters, deadlines, billing, trust).")
    parser.add_argument("--db", default=default_db_path(),
                        help="SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="seed fictional demo data")
    sub.add_parser("dashboard", help="office summary")

    p = sub.add_parser("add-client", help="add a client")
    p.add_argument("name")
    p.add_argument("--id-number", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")

    p = sub.add_parser("clients", help="list/search clients")
    p.add_argument("search", nargs="?", default="")

    p = sub.add_parser("conflict-check", help="conflict-of-interest scan")
    p.add_argument("name")

    p = sub.add_parser("add-matter", help="open a matter")
    p.add_argument("client_id", type=int)
    p.add_argument("title")
    p.add_argument("--area", default="other", choices=d.MATTER_AREAS)
    p.add_argument("--court", default="")
    p.add_argument("--case-number", default="")
    p.add_argument("--opposing-party", default="")
    p.add_argument("--attorney", default="")
    p.add_argument("--hourly-rate", default="0",
                   help="hourly rate in shekels, e.g. 450")

    p = sub.add_parser("matters", help="list matters")
    p.add_argument("--status", choices=d.MATTER_STATUSES)

    p = sub.add_parser("matter-status", help="change matter status")
    p.add_argument("matter_id", type=int)
    p.add_argument("status", choices=d.MATTER_STATUSES)

    p = sub.add_parser("add-deadline", help="add a deadline/hearing")
    p.add_argument("matter_id", type=int)
    p.add_argument("title")
    p.add_argument("due_at", help="YYYY-MM-DDTHH:MM")
    p.add_argument("--kind", default="other", choices=d.DEADLINE_KINDS)
    p.add_argument("--duration", type=int, default=60)
    p.add_argument("--priority", default="normal", choices=d.PRIORITIES)

    p = sub.add_parser("deadlines", help="upcoming deadlines")
    p.add_argument("--days", type=int, default=14)

    sub.add_parser("overdue", help="overdue deadlines")

    p = sub.add_parser("deadline-done", help="mark deadline done/cancelled")
    p.add_argument("deadline_id", type=int)
    p.add_argument("--cancel", action="store_true")

    p = sub.add_parser("log-time", help="log billable minutes")
    p.add_argument("matter_id", type=int)
    p.add_argument("minutes", type=int)
    p.add_argument("description", nargs="?", default="")
    p.add_argument("--non-billable", action="store_true")

    p = sub.add_parser("bill-time", help="bill all unbilled time on a matter")
    p.add_argument("matter_id", type=int)
    p.add_argument("--vat-rate", type=int, default=d.VAT_RATE_PERCENT)
    p.add_argument("--due-days", type=int, default=30)

    p = sub.add_parser("add-charge", help="add a charge (net, VAT added)")
    p.add_argument("matter_id", type=int)
    p.add_argument("amount", help="net amount in shekels")
    p.add_argument("--kind", default="fee", choices=d.CHARGE_KINDS)
    p.add_argument("--description", default="")
    p.add_argument("--vat-rate", type=int, default=None,
                   help="default 18, court fees 0")
    p.add_argument("--due-days", type=int, default=30)

    p = sub.add_parser("void-charge", help="void a charge")
    p.add_argument("charge_id", type=int)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("add-payment", help="record a payment")
    p.add_argument("matter_id", type=int)
    p.add_argument("amount", help="amount in shekels")
    p.add_argument("--method", default="bank_transfer",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--reference", default="")

    p = sub.add_parser("balance", help="matter balance")
    p.add_argument("matter_id", type=int)

    sub.add_parser("arrears", help="matters with open debt")

    p = sub.add_parser("trust", help="trust account entry")
    p.add_argument("client_id", type=int)
    p.add_argument("kind", choices=d.TRUST_KINDS)
    p.add_argument("amount", help="amount in shekels")
    p.add_argument("--matter-id", type=int)
    p.add_argument("--reference", default="")

    p = sub.add_parser("trust-balance", help="client trust balance")
    p.add_argument("client_id", type=int)

    p = sub.add_parser("trust-statement", help="client trust statement")
    p.add_argument("client_id", type=int)

    p = sub.add_parser("export", help="export CSV to stdout")
    p.add_argument("what", choices=("clients", "matters"))

    p = sub.add_parser("import-clients", help="import clients CSV file")
    p.add_argument("path")

    p = sub.add_parser("serve", help="start the Hebrew web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8770)
    p.add_argument("--token", default=os.environ.get("LAWDESK_TOKEN"))
    return parser


def run(service, args, out=print):
    cmd = args.command
    if cmd == "demo":
        result = seed_demo(service)
        out("נתוני דוגמה נטענו" if result["seeded"]
            else "המסד אינו ריק — לא נטען דבר")
    elif cmd == "dashboard":
        dash = service.dashboard()
        out(f"לקוחות: {dash['clients']} | תיקים פתוחים: "
            f"{dash['open_matters']} | מועדים באיחור: "
            f"{dash['overdue_deadlines']} | מועדים ב־7 ימים: "
            f"{dash['deadlines_next_7_days']}")
        out(f"חוב פתוח: {d.format_shekels(dash['arrears_cents'])} "
            f"({dash['arrears_matters']} תיקים) | שעות לא מחויבות: "
            f"{dash['unbilled_minutes'] / 60:.1f} | נאמנות: "
            f"{d.format_shekels(dash['trust_total_cents'])}")
    elif cmd == "add-client":
        client_id = service.add_client(args.name, id_number=args.id_number,
                                       phone=args.phone, email=args.email)
        out(f"לקוח נוסף: #{client_id} {args.name}")
    elif cmd == "clients":
        for row in service.list_clients(args.search):
            out(f"#{row['id']} {row['name']} {row['phone']} {row['email']}")
    elif cmd == "conflict-check":
        hits = service.conflict_check(args.name)
        if not hits:
            out("לא נמצאה התנגשות עניינים")
        for hit in hits:
            out(f"אזהרה: {hit['type']} — {hit['name']}")
    elif cmd == "add-matter":
        try:
            rate = d.parse_shekels_to_cents(args.hourly_rate, "hourly rate")
        except LawDeskError:
            if args.hourly_rate.strip() in ("", "0", "0.0", "0.00"):
                rate = 0
            else:
                raise
        matter_id = service.add_matter(
            args.client_id, args.title, area=args.area, court=args.court,
            case_number=args.case_number,
            opposing_party=args.opposing_party, attorney=args.attorney,
            hourly_rate_cents=rate)
        out(f"תיק נפתח: #{matter_id} {args.title}")
    elif cmd == "matters":
        for row in service.list_matters(status=args.status):
            out(f"#{row['id']} [{row['status']}] {row['title']} — "
                f"{row['client_name']} {row['case_number']}")
    elif cmd == "matter-status":
        row = service.set_matter_status(args.matter_id, args.status)
        out(f"תיק #{row['id']} עבר לסטטוס {row['status']}")
    elif cmd == "add-deadline":
        deadline_id = service.add_deadline(
            args.matter_id, args.title, args.due_at, kind=args.kind,
            duration_minutes=args.duration, priority=args.priority)
        out(f"מועד נוסף: #{deadline_id} {args.title} {args.due_at}")
    elif cmd in ("deadlines", "overdue"):
        rows = service.upcoming_deadlines(args.days) \
            if cmd == "deadlines" else service.overdue_deadlines()
        if not rows:
            out("אין מועדים")
        for row in rows:
            out(f"#{row['id']} {row['due_at'].replace('T', ' ')} "
                f"[{row['kind']}/{row['priority']}] {row['title']} — "
                f"{row['matter_title']} ({row['client_name']})")
    elif cmd == "deadline-done":
        row = service.set_deadline_status(
            args.deadline_id, "cancelled" if args.cancel else "done")
        out(f"מועד #{row['id']} סומן {row['status']}")
    elif cmd == "log-time":
        entry_id = service.log_time(args.matter_id, args.minutes,
                                    args.description,
                                    billable=not args.non_billable)
        out(f"נרשמו {args.minutes} דקות (#{entry_id})")
    elif cmd == "bill-time":
        charge = service.bill_time(args.matter_id, due_days=args.due_days,
                                   vat_rate=args.vat_rate)
        out(f"חיוב #{charge['id']}: נטו "
            f"{d.format_shekels(charge['net_cents'])} + מע\"מ "
            f"{d.format_shekels(charge['vat_cents'])} = "
            f"{d.format_shekels(charge['total_cents'])}")
    elif cmd == "add-charge":
        charge = service.add_charge(
            args.matter_id, d.parse_shekels_to_cents(args.amount),
            kind=args.kind, description=args.description,
            due_days=args.due_days, vat_rate=args.vat_rate)
        out(f"חיוב #{charge['id']} בסך "
            f"{d.format_shekels(charge['total_cents'])} כולל מע\"מ")
    elif cmd == "void-charge":
        charge = service.void_charge(args.charge_id, force=args.force)
        out(f"חיוב #{charge['id']} בוטל")
    elif cmd == "add-payment":
        payment_id = service.add_payment(
            args.matter_id, d.parse_shekels_to_cents(args.amount),
            method=args.method, reference=args.reference)
        out(f"תשלום נרשם: #{payment_id}")
    elif cmd == "balance":
        balance = service.matter_balance(args.matter_id)
        out(f"חויב: {d.format_shekels(balance['charged_cents'])} | "
            f"שולם: {d.format_shekels(balance['paid_cents'])} | "
            f"יתרה: {d.format_shekels(balance['balance_cents'])}")
    elif cmd == "arrears":
        rows = service.arrears()
        if not rows:
            out("אין חובות פתוחים")
        for row in rows:
            out(f"#{row['id']} {row['title']} ({row['client_name']}): "
                f"{d.format_shekels(row['balance_cents'])}")
    elif cmd == "trust":
        entry_id = service.add_trust_entry(
            args.client_id, args.kind,
            d.parse_shekels_to_cents(args.amount),
            matter_id=args.matter_id, reference=args.reference)
        out(f"תנועת נאמנות #{entry_id} נרשמה; יתרה: "
            f"{d.format_shekels(service.trust_balance(args.client_id))}")
    elif cmd == "trust-balance":
        out(d.format_shekels(service.trust_balance(args.client_id)))
    elif cmd == "trust-statement":
        for row in service.trust_statement(args.client_id):
            out(f"{row['entry_on']} [{row['kind']}] "
                f"{d.format_shekels(row['amount_cents'])} | יתרה: "
                f"{d.format_shekels(row['running_balance_cents'])} "
                f"{row['reference']}")
    elif cmd == "export":
        if args.what == "clients":
            out(io_csv.export_csv(service.list_clients(),
                                  io_csv.CLIENT_FIELDS), end="")
        else:
            out(io_csv.export_csv(service.list_matters(),
                                  io_csv.MATTER_FIELDS), end="")
    elif cmd == "import-clients":
        text = Path(args.path).read_text(encoding="utf-8-sig")
        result = io_csv.import_clients(service, text)
        out(f"יובאו {len(result['created_ids'])} לקוחות; "
            f"{len(result['errors'])} שגיאות")
        for error in result["errors"]:
            out(f"  שורה {error['line']}: {error['error']}")
    elif cmd == "serve":
        serve(service, host=args.host, port=args.port, token=args.token)
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    store = Store(args.db)
    try:
        return run(LawDesk(store), args)
    except LawDeskError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


def main_entry():
    raise SystemExit(main())


if __name__ == "__main__":
    main_entry()
