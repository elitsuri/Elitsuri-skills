"""Command-line interface for DojoDesk Pro (argparse).

Every core entity can be created, updated and deactivated from the
CLI -- no Python required to run a dojo. Money arguments are integer
cents. Destructive file operations (restore, overwriting a backup or
export) require an explicit flag.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import webbrowser
from datetime import datetime

from .errors import DojoError, ValidationError
from .io_csv import (export_table_csv, import_products_csv,
                     import_students_csv, restore_backup, seed_demo,
                     write_backup)
from .reports import Reports
from .services import DojoService
from .web import serve

SUPPRESS = argparse.SUPPRESS


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def _port(value):
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"port must be an integer: {value!r}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            "port must be between 1 and 65535")
    return port


def _default_demo_path():
    candidates = [os.path.join("examples", "demo-data.json")]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:  # PyInstaller one-file bundle
        candidates.append(os.path.join(meipass, "examples",
                                       "demo-data.json"))
    candidates.append(os.path.join(
        os.path.dirname(os.path.abspath(sys.argv[0])), "examples",
        "demo-data.json"))
    candidates.append(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..",
        "examples", "demo-data.json"))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def _csv_list(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _fields(args, mapping):
    """Collect update fields that were actually passed on the CLI."""
    out = {}
    for dest, field in mapping.items():
        if hasattr(args, dest):
            out[field] = getattr(args, dest)
    return out


def _add_update_args(parser, specs):
    for flag, dest, kind in specs:
        if kind == "int":
            parser.add_argument(flag, dest=dest, type=int,
                                default=SUPPRESS)
        elif kind == "bool":
            parser.add_argument(flag, dest=dest,
                                action=argparse.BooleanOptionalAction,
                                default=SUPPRESS)
        else:
            parser.add_argument(flag, dest=dest, default=SUPPRESS)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dojodesk",
        description="DojoDesk Pro — local martial arts dojo management")
    parser.add_argument("--db", default="dojodesk.db",
                        help="SQLite database path (default dojodesk.db)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="create the database and print settings")
    seed = sub.add_parser("seed-demo", help="seed from demo JSON")
    seed.add_argument("path", nargs="?", default=None)
    serve_cmd = sub.add_parser("serve", help="start localhost dashboard")
    serve_cmd.add_argument("--port", type=_port, default=8765)
    serve_cmd.add_argument("--open", action="store_true",
                           help="open the dashboard in your browser")

    # -- students ---------------------------------------------------
    add_student = sub.add_parser("add-student")
    add_student.add_argument("name")
    add_student.add_argument("--email", default="")
    add_student.add_argument("--phone", default="")
    add_student.add_argument("--discipline", default="karate")
    add_student.add_argument("--rank", default="white")
    add_student.add_argument("--date-of-birth", default="")
    add_student.add_argument("--guardian-name", default="")
    add_student.add_argument("--guardian-phone", default="")
    add_student.add_argument("--guardian-email", default="")
    add_student.add_argument("--waiver-signed-on", default="")
    add_student.add_argument("--waiver-expires-on", default="")
    add_student.add_argument("--medical-expires-on", default="")
    add_student.add_argument("--joined-on", default="")
    add_student.add_argument("--health-flags", default="",
                             help="comma-separated, e.g. no-sparring")
    add_student.add_argument("--protective-gear", action="store_true")
    sub.add_parser("list-students")
    get_student = sub.add_parser("get-student")
    get_student.add_argument("student_id", type=int)
    upd_student = sub.add_parser("update-student")
    upd_student.add_argument("student_id", type=int)
    _add_update_args(upd_student, [
        ("--name", "name", "str"), ("--email", "email", "str"),
        ("--phone", "phone", "str"),
        ("--date-of-birth", "date_of_birth", "str"),
        ("--discipline", "discipline", "str"),
        ("--rank", "rank", "str"), ("--status", "status", "str"),
        ("--guardian-name", "guardian_name", "str"),
        ("--guardian-phone", "guardian_phone", "str"),
        ("--guardian-email", "guardian_email", "str"),
        ("--waiver-signed-on", "waiver_signed_on", "str"),
        ("--waiver-expires-on", "waiver_expires_on", "str"),
        ("--medical-expires-on", "medical_expires_on", "str"),
        ("--joined-on", "joined_on", "str"),
        ("--last-grading-on", "last_grading_on", "str"),
        ("--notes", "notes", "str"),
        ("--protective-gear", "protective_gear", "bool"),
    ])
    deact = sub.add_parser("deactivate-student")
    deact.add_argument("student_id", type=int)

    # -- instructors ------------------------------------------------
    add_ins = sub.add_parser("add-instructor")
    add_ins.add_argument("name")
    add_ins.add_argument("--disciplines", required=True,
                         help="comma-separated, e.g. karate,judo")
    add_ins.add_argument("--email", default="")
    add_ins.add_argument("--phone", default="")
    add_ins.add_argument("--rank", default="black-1dan")
    add_ins.add_argument("--per-class-fee-cents", type=int, default=0)
    add_ins.add_argument("--revenue-share-bps", type=int, default=0)
    add_ins.add_argument("--availability", default="",
                         help='JSON, e.g. {"monday":[["08:00","21:00"]]}')
    sub.add_parser("list-instructors")
    upd_ins = sub.add_parser("update-instructor")
    upd_ins.add_argument("instructor_id", type=int)
    _add_update_args(upd_ins, [
        ("--name", "name", "str"), ("--email", "email", "str"),
        ("--phone", "phone", "str"), ("--rank", "rank", "str"),
        ("--status", "status", "str"), ("--notes", "notes", "str"),
        ("--disciplines", "disciplines", "str"),
        ("--availability", "availability", "str"),
        ("--per-class-fee-cents", "per_class_fee_cents", "int"),
        ("--revenue-share-bps", "revenue_share_bps", "int"),
    ])
    deact = sub.add_parser("deactivate-instructor")
    deact.add_argument("instructor_id", type=int)
    add_cert = sub.add_parser("add-certification")
    add_cert.add_argument("instructor_id", type=int)
    add_cert.add_argument("name")
    add_cert.add_argument("--cert-type", default="other")
    add_cert.add_argument("--issued-on", default="")
    add_cert.add_argument("--expires-on", default="")
    list_certs = sub.add_parser("list-certifications")
    list_certs.add_argument("instructor_id", type=int)

    # -- areas / class types / plans --------------------------------
    add_area = sub.add_parser("add-area")
    add_area.add_argument("name")
    add_area.add_argument("--surface", required=True)
    add_area.add_argument("--capacity", type=int, default=20)
    sub.add_parser("list-areas")
    upd_area = sub.add_parser("update-area")
    upd_area.add_argument("area_id", type=int)
    _add_update_args(upd_area, [
        ("--name", "name", "str"), ("--surface", "surface", "str"),
        ("--capacity", "capacity", "int"),
        ("--active", "active", "bool")])
    deact = sub.add_parser("deactivate-area")
    deact.add_argument("area_id", type=int)

    add_ct = sub.add_parser("add-class-type")
    add_ct.add_argument("name")
    add_ct.add_argument("--discipline", required=True)
    add_ct.add_argument("--duration-minutes", type=int, required=True)
    add_ct.add_argument("--buffer-minutes", type=int, default=0)
    add_ct.add_argument("--price-cents", type=int, default=0)
    add_ct.add_argument("--credit-cost", type=int, default=1)
    add_ct.add_argument("--min-rank", default="")
    add_ct.add_argument("--min-age", type=int, default=0)
    add_ct.add_argument("--max-age", type=int, default=0)
    add_ct.add_argument("--required-certification", default="")
    add_ct.add_argument("--sparring", action="store_true")
    add_ct.add_argument("--weapons", action="store_true")
    add_ct.add_argument("--throws", action="store_true")
    add_ct.add_argument("--grappling", action="store_true")
    sub.add_parser("list-class-types")
    upd_ct = sub.add_parser("update-class-type")
    upd_ct.add_argument("class_type_id", type=int)
    _add_update_args(upd_ct, [
        ("--name", "name", "str"),
        ("--discipline", "discipline", "str"),
        ("--duration-minutes", "duration_minutes", "int"),
        ("--buffer-minutes", "buffer_minutes", "int"),
        ("--price-cents", "price_cents", "int"),
        ("--credit-cost", "credit_cost", "int"),
        ("--min-rank", "min_rank", "str"),
        ("--min-age", "min_age", "int"),
        ("--max-age", "max_age", "int"),
        ("--required-certification", "required_certification", "str"),
        ("--sparring", "is_sparring", "bool"),
        ("--weapons", "is_weapons", "bool"),
        ("--throws", "is_throws", "bool"),
        ("--grappling", "is_grappling", "bool"),
        ("--active", "active", "bool")])
    deact = sub.add_parser("deactivate-class-type")
    deact.add_argument("class_type_id", type=int)

    add_plan = sub.add_parser("add-plan")
    add_plan.add_argument("name")
    add_plan.add_argument("--kind", default="pack",
                          choices=("pack", "membership"))
    add_plan.add_argument("--credits", type=int, default=0)
    add_plan.add_argument("--price-cents", type=int, default=0)
    add_plan.add_argument("--valid-days", type=int, default=365)
    add_plan.add_argument("--freeze-allowance-days", type=int,
                          default=0)
    sub.add_parser("list-plans")
    upd_plan = sub.add_parser("update-plan")
    upd_plan.add_argument("plan_id", type=int)
    _add_update_args(upd_plan, [
        ("--name", "name", "str"), ("--kind", "kind", "str"),
        ("--credits", "credits", "int"),
        ("--price-cents", "price_cents", "int"),
        ("--valid-days", "valid_days", "int"),
        ("--freeze-allowance-days", "freeze_allowance_days", "int"),
        ("--active", "active", "bool")])
    deact = sub.add_parser("deactivate-plan")
    deact.add_argument("plan_id", type=int)

    # -- sessions / bookings ----------------------------------------
    create_sess = sub.add_parser("create-session")
    create_sess.add_argument("class_type_id", type=int)
    create_sess.add_argument("instructor_id", type=int)
    create_sess.add_argument("area_id", type=int)
    create_sess.add_argument("starts_at",
                             help="ISO datetime, e.g. 2026-02-03T18:00")
    create_sess.add_argument("--capacity", type=int, default=None)
    timetable = sub.add_parser("generate-timetable")
    timetable.add_argument("class_type_id", type=int)
    timetable.add_argument("instructor_id", type=int)
    timetable.add_argument("area_id", type=int)
    timetable.add_argument("--weekdays", required=True,
                           help="comma-separated, e.g. monday,wednesday")
    timetable.add_argument("--start-time", required=True,
                           help="HH:MM")
    timetable.add_argument("--from", dest="from_date", required=True)
    timetable.add_argument("--to", dest="to_date", required=True)
    timetable.add_argument("--capacity", type=int, default=None)
    sub.add_parser("list-sessions")
    upd_sess = sub.add_parser("update-session")
    upd_sess.add_argument("session_id", type=int)
    _add_update_args(upd_sess, [
        ("--title", "title", "str"),
        ("--capacity", "capacity", "int"),
        ("--price-cents", "price_cents", "int"),
        ("--credit-cost", "credit_cost", "int"),
        ("--min-rank", "min_rank", "str"),
        ("--min-age", "min_age", "int"),
        ("--max-age", "max_age", "int"),
        ("--starts-at", "starts_at", "str"),
        ("--instructor-id", "instructor_id", "int"),
        ("--area-id", "area_id", "int")])
    cancel_sess = sub.add_parser("cancel-session")
    cancel_sess.add_argument("session_id", type=int)

    book = sub.add_parser("book")
    book.add_argument("session_id", type=int)
    book.add_argument("student_id", type=int)
    book.add_argument("--pay-per-class", action="store_true",
                      help="invoice instead of spending credits")
    checkin = sub.add_parser("check-in")
    checkin.add_argument("booking_id", type=int)
    cancel = sub.add_parser("cancel-booking")
    cancel.add_argument("booking_id", type=int)
    noshow = sub.add_parser("mark-no-show")
    noshow.add_argument("booking_id", type=int)
    sub.add_parser("list-bookings")
    join_wl = sub.add_parser("join-waitlist")
    join_wl.add_argument("session_id", type=int)
    join_wl.add_argument("student_id", type=int)
    list_wl = sub.add_parser("list-waitlist")
    list_wl.add_argument("session_id", type=int)
    promote = sub.add_parser("promote-waitlist")
    promote.add_argument("session_id", type=int)

    private = sub.add_parser("book-private-lesson")
    private.add_argument("student_id", type=int)
    private.add_argument("instructor_id", type=int)
    private.add_argument("area_id", type=int)
    private.add_argument("starts_at")
    private.add_argument("--duration-minutes", type=int, default=60)
    private.add_argument("--price-cents", type=int, default=0)
    private.add_argument("--discipline", default="")
    private.add_argument("--use-credits", action="store_true")
    private.add_argument("--min-rank", default="")
    private.add_argument("--sparring", action="store_true")
    private.add_argument("--weapons", action="store_true")
    private.add_argument("--throws", action="store_true")
    private.add_argument("--grappling", action="store_true")

    seminar = sub.add_parser("create-seminar")
    seminar.add_argument("title")
    seminar.add_argument("instructor_id", type=int)
    seminar.add_argument("area_id", type=int)
    seminar.add_argument("starts_at")
    seminar.add_argument("--duration-minutes", type=int, default=180)
    seminar.add_argument("--capacity", type=int, default=None)
    seminar.add_argument("--ticket-price-cents", type=int, default=0)
    seminar.add_argument("--discipline", default="")
    seminar.add_argument("--min-rank", default="")
    seminar.add_argument("--min-age", type=int, default=0)
    seminar.add_argument("--max-age", type=int, default=0)
    seminar.add_argument("--sparring", action="store_true")
    seminar.add_argument("--weapons", action="store_true")
    seminar.add_argument("--throws", action="store_true")
    seminar.add_argument("--grappling", action="store_true")
    ticket = sub.add_parser("sell-seminar-ticket")
    ticket.add_argument("session_id", type=int)
    ticket.add_argument("student_id", type=int)

    # -- memberships / money ----------------------------------------
    sell = sub.add_parser("sell-membership")
    sell.add_argument("student_id", type=int)
    sell.add_argument("plan_id", type=int)
    sell.add_argument("--starts-on", default="")
    sub.add_parser("list-memberships")
    freeze = sub.add_parser("freeze-membership")
    freeze.add_argument("membership_id", type=int)
    freeze.add_argument("--on-date", default="")
    unfreeze = sub.add_parser("unfreeze-membership")
    unfreeze.add_argument("membership_id", type=int)
    unfreeze.add_argument("--on-date", default="")
    expire = sub.add_parser("expire-memberships")
    expire.add_argument("--on-date", default="")
    adjust = sub.add_parser("adjust-credits")
    adjust.add_argument("membership_id", type=int)
    adjust.add_argument("delta", type=int)
    adjust.add_argument("--note", default="")
    credits = sub.add_parser("credit-balance")
    credits.add_argument("student_id", type=int)

    create_inv = sub.add_parser("create-invoice")
    create_inv.add_argument("student_id", type=int)
    create_inv.add_argument("--line", action="append", required=True,
                            help="description:qty:unit_price_cents")
    create_inv.add_argument("--notes", default="")
    sub.add_parser("list-invoices")
    get_inv = sub.add_parser("get-invoice")
    get_inv.add_argument("invoice_id", type=int)
    void_inv = sub.add_parser("void-invoice")
    void_inv.add_argument("invoice_id", type=int)
    refund_inv = sub.add_parser("refund-invoice")
    refund_inv.add_argument("invoice_id", type=int)
    pay = sub.add_parser("pay")
    pay.add_argument("invoice_id", type=int)
    pay.add_argument("amount_cents", type=int)
    pay.add_argument("--method", default="card")
    balance = sub.add_parser("balance")
    balance.add_argument("student_id", type=int)

    # -- grading ------------------------------------------------------
    exam = sub.add_parser("create-exam")
    exam.add_argument("title")
    exam.add_argument("--discipline", required=True)
    exam.add_argument("--instructor-id", type=int, required=True)
    exam.add_argument("--area-id", type=int, default=None)
    exam.add_argument("--starts-at", required=True)
    exam.add_argument("--duration-minutes", type=int, default=120)
    exam.add_argument("--fee-cents", type=int, default=0)
    exam.add_argument("--target-rank", default="")
    exam.add_argument("--capacity", type=int, default=None)
    exam.add_argument("--min-classes", type=int, default=None)
    exam.add_argument("--min-days-in-grade", type=int, default=None)
    sub.add_parser("list-exams")
    upd_exam = sub.add_parser("update-exam")
    upd_exam.add_argument("exam_id", type=int)
    _add_update_args(upd_exam, [
        ("--title", "title", "str"),
        ("--fee-cents", "fee_cents", "int"),
        ("--target-rank", "target_rank", "str"),
        ("--capacity", "capacity", "int"),
        ("--min-classes", "min_classes", "int"),
        ("--min-days-in-grade", "min_days_in_grade", "int"),
        ("--starts-at", "starts_at", "str"),
        ("--duration-minutes", "duration_minutes", "int"),
        ("--instructor-id", "instructor_id", "int"),
        ("--area-id", "area_id", "int")])
    cancel_exam = sub.add_parser("cancel-exam")
    cancel_exam.add_argument("exam_id", type=int)
    register = sub.add_parser("register-grading")
    register.add_argument("exam_id", type=int)
    register.add_argument("student_id", type=int)
    result = sub.add_parser("record-grading-result")
    result.add_argument("entry_id", type=int)
    result.add_argument("outcome", choices=("pass", "fail"))
    result.add_argument("--on-date", default="")
    sub.add_parser("list-grading-entries")
    elig = sub.add_parser("grading-eligibility")
    elig.add_argument("student_id", type=int)

    # -- retail / equipment / incidents -------------------------------
    add_prod = sub.add_parser("add-product")
    add_prod.add_argument("sku")
    add_prod.add_argument("name")
    add_prod.add_argument("price_cents", type=int)
    add_prod.add_argument("--stock", type=int, default=0)
    add_prod.add_argument("--category", default="gear")
    sub.add_parser("list-products")
    upd_prod = sub.add_parser("update-product")
    upd_prod.add_argument("product_id", type=int)
    _add_update_args(upd_prod, [
        ("--sku", "sku", "str"), ("--name", "name", "str"),
        ("--category", "category", "str"),
        ("--price-cents", "price_cents", "int"),
        ("--stock", "stock", "int"), ("--active", "active", "bool")])
    deact = sub.add_parser("deactivate-product")
    deact.add_argument("product_id", type=int)
    restock = sub.add_parser("restock")
    restock.add_argument("product_id", type=int)
    restock.add_argument("qty", type=int)
    sell_prod = sub.add_parser("sell-product")
    sell_prod.add_argument("product_id", type=int)
    sell_prod.add_argument("--qty", type=int, default=1)
    sell_prod.add_argument("--student-id", type=int, default=None)

    add_equip = sub.add_parser("add-equipment")
    add_equip.add_argument("name")
    add_equip.add_argument("--category", default="gear")
    add_equip.add_argument("--deposit-cents", type=int, default=0)
    sub.add_parser("list-equipment")
    upd_equip = sub.add_parser("update-equipment")
    upd_equip.add_argument("equipment_id", type=int)
    _add_update_args(upd_equip, [
        ("--name", "name", "str"), ("--category", "category", "str"),
        ("--deposit-cents", "deposit_cents", "int"),
        ("--status", "status", "str")])
    deact = sub.add_parser("deactivate-equipment")
    deact.add_argument("equipment_id", type=int)
    loan = sub.add_parser("loan-equipment")
    loan.add_argument("equipment_id", type=int)
    loan.add_argument("student_id", type=int)
    loan.add_argument("--due-on", default="")
    ret = sub.add_parser("return-equipment")
    ret.add_argument("loan_id", type=int)
    ret.add_argument("--deposit-returned-cents", type=int, default=None)
    ret.add_argument("--damage-cents", type=int, default=None)
    ret.add_argument("--condition-notes", default="")
    sub.add_parser("list-loans")

    incident = sub.add_parser("log-incident")
    incident.add_argument("description")
    incident.add_argument("--student-id", type=int, default=None)
    incident.add_argument("--session-id", type=int, default=None)
    incident.add_argument("--severity", default="minor")
    sub.add_parser("list-incidents")

    # -- reports / data ---------------------------------------------
    report = sub.add_parser("report")
    report.add_argument("kind", choices=(
        "summary", "revenue", "utilization", "attendance",
        "retention", "ranks", "expiring", "grading"))
    report.add_argument("--from", dest="from_date", default="")
    report.add_argument("--to", dest="to_date", default="")
    payroll = sub.add_parser("payroll")
    payroll.add_argument("instructor_id", type=int)
    payroll.add_argument("from_date")
    payroll.add_argument("to_date")
    payroll.add_argument("--as-of", default="")

    backup = sub.add_parser("backup")
    backup.add_argument("path")
    backup.add_argument("--force", action="store_true",
                        help="overwrite an existing backup file")
    restore = sub.add_parser("restore")
    restore.add_argument("path")
    restore.add_argument("--yes", action="store_true",
                         help="confirm replacing ALL current data")
    export = sub.add_parser("export")
    export.add_argument("table")
    export.add_argument("--out", default="")
    export.add_argument("--force", action="store_true",
                        help="overwrite an existing export file")
    imp = sub.add_parser("import")
    imp.add_argument("kind", choices=("students", "products"))
    imp.add_argument("path")
    setting = sub.add_parser("set-setting")
    setting.add_argument("key")
    setting.add_argument("value")
    return parser


def _availability(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        raise ValidationError(
            "availability must be a JSON object") from None


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    service = None
    try:
        service = DojoService(args.db)
        reports = Reports(service)
        cmd = args.command
        if cmd == "init":
            _print(service.get_settings())
        elif cmd == "seed-demo":
            path = args.path or _default_demo_path()
            with open(path, encoding="utf-8-sig") as fh:
                _print(seed_demo(service, json.load(fh)))
        elif cmd == "serve":
            print(f"DojoDesk Pro dashboard: "
                  f"http://127.0.0.1:{args.port}/ (Ctrl+C to stop)")
            if args.open:
                threading.Timer(
                    0.5, webbrowser.open,
                    args=(f"http://127.0.0.1:{args.port}/",)).start()
            return serve(service, port=args.port)
        elif cmd == "add-student":
            _print(service.add_student(
                args.name, email=args.email, phone=args.phone,
                discipline=args.discipline, rank=args.rank,
                date_of_birth=args.date_of_birth,
                guardian_name=args.guardian_name,
                guardian_phone=args.guardian_phone,
                guardian_email=args.guardian_email,
                waiver_signed_on=args.waiver_signed_on,
                waiver_expires_on=args.waiver_expires_on,
                medical_expires_on=args.medical_expires_on,
                joined_on=args.joined_on,
                health_flags=_csv_list(args.health_flags),
                protective_gear=args.protective_gear))
        elif cmd == "list-students":
            _print(service.list_students())
        elif cmd == "get-student":
            _print(service.get_student(args.student_id))
        elif cmd == "update-student":
            _print(service.update_student(args.student_id, **_fields(
                args, {k: k for k in (
                    "name", "email", "phone", "date_of_birth",
                    "discipline", "rank", "status", "guardian_name",
                    "guardian_phone", "guardian_email",
                    "waiver_signed_on", "waiver_expires_on",
                    "medical_expires_on", "joined_on",
                    "last_grading_on", "notes", "protective_gear")})))
        elif cmd == "deactivate-student":
            _print(service.deactivate_student(args.student_id))
        elif cmd == "add-instructor":
            _print(service.add_instructor(
                args.name, _csv_list(args.disciplines),
                email=args.email, phone=args.phone, rank=args.rank,
                availability=_availability(args.availability),
                per_class_fee_cents=args.per_class_fee_cents,
                revenue_share_bps=args.revenue_share_bps))
        elif cmd == "list-instructors":
            _print(service.list_instructors())
        elif cmd == "update-instructor":
            fields = _fields(args, {k: k for k in (
                "name", "email", "phone", "rank", "status", "notes",
                "disciplines", "availability", "per_class_fee_cents",
                "revenue_share_bps")})
            if "disciplines" in fields:
                fields["disciplines"] = _csv_list(fields["disciplines"])
            if "availability" in fields:
                fields["availability"] = _availability(
                    fields["availability"])
            _print(service.update_instructor(args.instructor_id,
                                             **fields))
        elif cmd == "deactivate-instructor":
            _print(service.deactivate_instructor(args.instructor_id))
        elif cmd == "add-certification":
            _print(service.add_certification(
                args.instructor_id, args.name,
                cert_type=args.cert_type, issued_on=args.issued_on,
                expires_on=args.expires_on))
        elif cmd == "list-certifications":
            _print(service.list_certifications(args.instructor_id))
        elif cmd == "add-area":
            _print(service.add_area(args.name, args.surface,
                                    capacity=args.capacity))
        elif cmd == "list-areas":
            _print(service.list_areas())
        elif cmd == "update-area":
            _print(service.update_area(args.area_id, **_fields(
                args, {k: k for k in ("name", "surface", "capacity",
                                      "active")})))
        elif cmd == "deactivate-area":
            _print(service.deactivate_area(args.area_id))
        elif cmd == "add-class-type":
            _print(service.add_class_type(
                args.name, args.discipline, args.duration_minutes,
                price_cents=args.price_cents,
                buffer_minutes=args.buffer_minutes,
                credit_cost=args.credit_cost, min_rank=args.min_rank,
                min_age=args.min_age, max_age=args.max_age,
                required_certification=args.required_certification,
                is_sparring=args.sparring, is_weapons=args.weapons,
                is_throws=args.throws, is_grappling=args.grappling))
        elif cmd == "list-class-types":
            _print(service.list_class_types())
        elif cmd == "update-class-type":
            _print(service.update_class_type(
                args.class_type_id, **_fields(args, {k: k for k in (
                    "name", "discipline", "duration_minutes",
                    "buffer_minutes", "price_cents", "credit_cost",
                    "min_rank", "min_age", "max_age",
                    "required_certification", "is_sparring",
                    "is_weapons", "is_throws", "is_grappling",
                    "active")})))
        elif cmd == "deactivate-class-type":
            _print(service.deactivate_class_type(args.class_type_id))
        elif cmd == "add-plan":
            _print(service.add_plan(
                args.name, kind=args.kind, credits=args.credits,
                price_cents=args.price_cents,
                valid_days=args.valid_days,
                freeze_allowance_days=args.freeze_allowance_days))
        elif cmd == "list-plans":
            _print(service.list_plans())
        elif cmd == "update-plan":
            _print(service.update_plan(args.plan_id, **_fields(
                args, {k: k for k in (
                    "name", "kind", "credits", "price_cents",
                    "valid_days", "freeze_allowance_days", "active")})))
        elif cmd == "deactivate-plan":
            _print(service.deactivate_plan(args.plan_id))
        elif cmd == "create-session":
            _print(service.create_session(
                args.class_type_id, args.instructor_id, args.area_id,
                args.starts_at, capacity=args.capacity))
        elif cmd == "generate-timetable":
            _print(service.generate_timetable(
                args.class_type_id, args.instructor_id, args.area_id,
                _csv_list(args.weekdays), args.start_time,
                args.from_date, args.to_date, capacity=args.capacity))
        elif cmd == "list-sessions":
            _print(service.list_sessions())
        elif cmd == "update-session":
            _print(service.update_session(args.session_id, **_fields(
                args, {k: k for k in (
                    "title", "capacity", "price_cents", "credit_cost",
                    "min_rank", "min_age", "max_age", "starts_at",
                    "instructor_id", "area_id")})))
        elif cmd == "cancel-session":
            _print(service.cancel_session(args.session_id))
        elif cmd == "book":
            _print(service.book(args.session_id, args.student_id,
                                use_credits=not args.pay_per_class))
        elif cmd == "check-in":
            _print(service.check_in(args.booking_id))
        elif cmd == "cancel-booking":
            _print(service.cancel_booking(args.booking_id))
        elif cmd == "mark-no-show":
            _print(service.mark_no_show(args.booking_id))
        elif cmd == "list-bookings":
            _print(service.list_bookings())
        elif cmd == "join-waitlist":
            _print(service.join_waitlist(args.session_id,
                                         args.student_id))
        elif cmd == "list-waitlist":
            _print(service.list_waitlist(args.session_id))
        elif cmd == "promote-waitlist":
            _print(service.promote_waitlist(args.session_id))
        elif cmd == "book-private-lesson":
            _print(service.book_private_lesson(
                args.student_id, args.instructor_id, args.area_id,
                args.starts_at, duration_minutes=args.duration_minutes,
                price_cents=args.price_cents,
                discipline=args.discipline,
                use_credits=args.use_credits, min_rank=args.min_rank,
                is_sparring=args.sparring, is_weapons=args.weapons,
                is_throws=args.throws, is_grappling=args.grappling))
        elif cmd == "create-seminar":
            _print(service.create_seminar(
                args.title, args.instructor_id, args.area_id,
                args.starts_at, duration_minutes=args.duration_minutes,
                capacity=args.capacity,
                ticket_price_cents=args.ticket_price_cents,
                discipline=args.discipline, min_rank=args.min_rank,
                min_age=args.min_age, max_age=args.max_age,
                is_sparring=args.sparring, is_weapons=args.weapons,
                is_throws=args.throws, is_grappling=args.grappling))
        elif cmd == "sell-seminar-ticket":
            _print(service.sell_seminar_ticket(args.session_id,
                                               args.student_id))
        elif cmd == "sell-membership":
            _print(service.sell_membership(
                args.student_id, args.plan_id,
                starts_on=args.starts_on))
        elif cmd == "list-memberships":
            _print(service.list_memberships())
        elif cmd == "freeze-membership":
            _print(service.freeze_membership(args.membership_id,
                                             on_date=args.on_date))
        elif cmd == "unfreeze-membership":
            _print(service.unfreeze_membership(args.membership_id,
                                               on_date=args.on_date))
        elif cmd == "expire-memberships":
            _print({"expired_membership_ids":
                    service.expire_memberships(on_date=args.on_date)})
        elif cmd == "adjust-credits":
            _print(service.adjust_credits(args.membership_id,
                                          args.delta, note=args.note))
        elif cmd == "credit-balance":
            _print({"student_id": args.student_id,
                    "credits_balance":
                        service.credit_balance(args.student_id)})
        elif cmd == "create-invoice":
            lines = []
            for spec in args.line:
                parts = spec.rsplit(":", 2)
                if len(parts) != 3:
                    raise ValidationError(
                        "--line must be description:qty:"
                        "unit_price_cents")
                try:
                    lines.append((parts[0], int(parts[1]),
                                  int(parts[2])))
                except ValueError:
                    raise ValidationError(
                        "--line qty and unit price must be integers"
                    ) from None
            _print(service.create_invoice(args.student_id, lines,
                                          notes=args.notes))
        elif cmd == "list-invoices":
            _print(service.list_invoices())
        elif cmd == "get-invoice":
            _print(service.get_invoice(args.invoice_id))
        elif cmd == "void-invoice":
            _print(service.void_invoice(args.invoice_id))
        elif cmd == "refund-invoice":
            _print(service.refund_invoice(args.invoice_id))
        elif cmd == "pay":
            _print(service.record_payment(args.invoice_id,
                                          args.amount_cents,
                                          method=args.method))
        elif cmd == "balance":
            _print({"student_id": args.student_id,
                    "balance_cents":
                        service.student_balance(args.student_id)})
        elif cmd == "create-exam":
            _print(service.create_grading_exam(
                args.title, args.discipline, args.instructor_id,
                args.starts_at, area_id=args.area_id,
                fee_cents=args.fee_cents, target_rank=args.target_rank,
                min_classes=args.min_classes,
                min_days_in_grade=args.min_days_in_grade,
                capacity=args.capacity,
                duration_minutes=args.duration_minutes))
        elif cmd == "list-exams":
            _print(service.list_grading_exams())
        elif cmd == "update-exam":
            _print(service.update_grading_exam(args.exam_id, **_fields(
                args, {k: k for k in (
                    "title", "fee_cents", "target_rank", "capacity",
                    "min_classes", "min_days_in_grade", "starts_at",
                    "duration_minutes", "instructor_id", "area_id")})))
        elif cmd == "cancel-exam":
            _print(service.cancel_grading_exam(args.exam_id))
        elif cmd == "register-grading":
            _print(service.register_for_grading(args.exam_id,
                                                args.student_id))
        elif cmd == "record-grading-result":
            _print(service.record_grading_result(
                args.entry_id, args.outcome == "pass",
                on_date=args.on_date))
        elif cmd == "list-grading-entries":
            _print(service.list_grading_entries())
        elif cmd == "grading-eligibility":
            _print(service.grading_eligibility(args.student_id))
        elif cmd == "add-product":
            _print(service.add_product(
                args.sku, args.name, args.price_cents,
                stock=args.stock, category=args.category))
        elif cmd == "list-products":
            _print(service.list_products())
        elif cmd == "update-product":
            _print(service.update_product(args.product_id, **_fields(
                args, {k: k for k in ("sku", "name", "category",
                                      "price_cents", "stock",
                                      "active")})))
        elif cmd == "deactivate-product":
            _print(service.deactivate_product(args.product_id))
        elif cmd == "restock":
            _print(service.restock(args.product_id, args.qty))
        elif cmd == "sell-product":
            _print(service.sell_product(
                args.product_id, qty=args.qty,
                student_id=args.student_id))
        elif cmd == "add-equipment":
            _print(service.add_equipment(
                args.name, category=args.category,
                deposit_cents=args.deposit_cents))
        elif cmd == "list-equipment":
            _print(service.list_equipment())
        elif cmd == "update-equipment":
            _print(service.update_equipment(
                args.equipment_id, **_fields(args, {k: k for k in (
                    "name", "category", "deposit_cents", "status")})))
        elif cmd == "deactivate-equipment":
            _print(service.deactivate_equipment(args.equipment_id))
        elif cmd == "loan-equipment":
            _print(service.loan_equipment(
                args.equipment_id, args.student_id,
                due_on=args.due_on))
        elif cmd == "return-equipment":
            _print(service.return_equipment(
                args.loan_id,
                deposit_returned_cents=args.deposit_returned_cents,
                damage_cents=args.damage_cents,
                condition_notes=args.condition_notes))
        elif cmd == "list-loans":
            _print(service.list_loans())
        elif cmd == "log-incident":
            _print(service.log_incident(
                args.description, student_id=args.student_id,
                session_id=args.session_id, severity=args.severity))
        elif cmd == "list-incidents":
            _print(service.list_incidents())
        elif cmd == "report":
            today = service.today().isoformat()
            start = args.from_date or today[:8] + "01"
            end = args.to_date or today
            _print({
                "summary": lambda: reports.summary(),
                "revenue": lambda: reports.revenue(start, end),
                "utilization": lambda: reports.utilization(start, end),
                "attendance": lambda: reports.attendance(start, end),
                "retention": lambda: reports.retention(),
                "ranks": lambda: reports.rank_distribution(),
                "expiring": lambda: reports.expiring(),
                "grading": lambda: reports.grading(),
            }[args.kind]())
        elif cmd == "payroll":
            _print(service.instructor_payroll(
                args.instructor_id, args.from_date, args.to_date,
                as_of=args.as_of or None))
        elif cmd == "backup":
            if os.path.exists(args.path) and not args.force:
                raise ValidationError(
                    f"{args.path} already exists; pass --force to "
                    "overwrite it")
            _print({"backup": write_backup(service, args.path)})
        elif cmd == "restore":
            if not args.yes:
                raise ValidationError(
                    "restore replaces ALL current data; re-run with "
                    "--yes to confirm")
            with open(args.path, encoding="utf-8-sig") as fh:
                payload = fh.read()
            pre_backup = None
            if args.db != ":memory:" and os.path.exists(args.db):
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                pre_backup = write_backup(
                    service, f"{args.db}.pre-restore-{stamp}.json")
            result = restore_backup(service, payload)
            result["pre_restore_backup"] = pre_backup
            _print(result)
        elif cmd == "export":
            text = export_table_csv(service, args.table)
            if args.out:
                if os.path.exists(args.out) and not args.force:
                    raise ValidationError(
                        f"{args.out} already exists; pass --force to "
                        "overwrite it")
                with open(args.out, "w", encoding="utf-8",
                          newline="") as fh:
                    fh.write(text)
                _print({"exported": args.table, "path": args.out})
            else:
                sys.stdout.write(text)
        elif cmd == "import":
            with open(args.path, encoding="utf-8-sig") as fh:
                text = fh.read()
            fn = import_students_csv if args.kind == "students" \
                else import_products_csv
            result = fn(service, text)
            _print({"created": len(result["created"]),
                    "errors": result["errors"]})
        elif cmd == "set-setting":
            _print(service.set_setting(args.key, args.value))
        return 0
    except DojoError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"error: file not found: {exc.filename}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, OverflowError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())
