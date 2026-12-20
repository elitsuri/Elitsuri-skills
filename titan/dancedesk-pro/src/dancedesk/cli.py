"""Command-line interface for DanceDesk Pro.

Every command prints JSON (except export/backup/serve, which print
CSV/JSON text or start the dashboard), so the CLI composes with
scripts. Errors print ``{"error": ...}`` to stderr and exit 1.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from .errors import DanceError
from .io_csv import CsvIO, backup_json, restore_json
from .reports import Reports
from .services import DanceService


def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True, default=str))


def _add(parser, name, **kwargs):
    parser.add_argument(name, **kwargs)
    return parser


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dancedesk",
        description="DanceDesk Pro - local-first dance studio "
                    "management (SQLite, integer cents).")
    parser.add_argument("--db", default=os.environ.get(
        "DANCEDESK_DB", "dancedesk.db"),
        help="SQLite database file (default: dancedesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="start the read-only dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    sub.add_parser("summary", help="studio summary report")
    sub.add_parser("settings", help="show settings")
    p = sub.add_parser("set-setting", help="update one setting")
    p.add_argument("key")
    p.add_argument("value")

    p = sub.add_parser("add-student")
    p.add_argument("name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--birthdate", default="")
    p.add_argument("--level", default="beginner")
    p.add_argument("--styles", default="")
    p.add_argument("--status", default="active")
    p.add_argument("--guardian-name", default="")
    p.add_argument("--guardian-email", default="")
    p.add_argument("--guardian-phone", default="")
    p.add_argument("--medical-notes", default="")
    p.add_argument("--waiver-signed", action="store_true")
    p.add_argument("--waiver-expires", default="")
    p.add_argument("--notes", default="")
    p = sub.add_parser("list-students")
    p.add_argument("--status")
    p.add_argument("--style")
    p.add_argument("--level")
    p.add_argument("--search", default="")
    p = sub.add_parser("show-student")
    p.add_argument("student_id", type=int)
    p = sub.add_parser("update-student")
    p.add_argument("student_id", type=int)
    p.add_argument("--name")
    p.add_argument("--email")
    p.add_argument("--phone")
    p.add_argument("--birthdate")
    p.add_argument("--level")
    p.add_argument("--status")
    p.add_argument("--styles")
    p.add_argument("--guardian-name")
    p.add_argument("--guardian-email")
    p.add_argument("--guardian-phone")
    p.add_argument("--medical-notes")
    p.add_argument("--waiver-signed", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="--waiver-signed / --no-waiver-signed")
    p.add_argument("--waiver-expires")
    p.add_argument("--notes")

    p = sub.add_parser("add-instructor")
    p.add_argument("name")
    p.add_argument("--styles", required=True,
                   help="comma-separated styles taught")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p = sub.add_parser("update-instructor")
    p.add_argument("instructor_id", type=int)
    p.add_argument("--name")
    p.add_argument("--styles")
    p.add_argument("--email")
    p.add_argument("--phone")
    p.add_argument("--hourly-rate-cents", type=int)
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--notes")
    p = sub.add_parser("list-instructors")
    p.add_argument("--style")
    p.add_argument("--active-only", action="store_true")

    p = sub.add_parser("add-studio")
    p.add_argument("name")
    p.add_argument("capacity", type=int)
    p.add_argument("--floor-type", default="marley")
    p.add_argument("--mirrors", action="store_true")
    p.add_argument("--barre", action="store_true")
    p.add_argument("--features", default="")
    p = sub.add_parser("update-studio")
    p.add_argument("studio_id", type=int)
    p.add_argument("--name")
    p.add_argument("--capacity", type=int)
    p.add_argument("--floor-type")
    p.add_argument("--mirrors", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--barre", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--features")
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    sub.add_parser("list-studios")

    p = sub.add_parser("add-plan")
    p.add_argument("name")
    p.add_argument("kind", help="monthly_unlimited|pack|trial|term")
    p.add_argument("price_cents", type=int)
    p.add_argument("--credits", type=int, default=0)
    p.add_argument("--validity-days", type=int, default=30)
    p.add_argument("--style-restriction", default="")
    p.add_argument("--level-restriction", default="")
    p = sub.add_parser("update-plan")
    p.add_argument("plan_id", type=int)
    p.add_argument("--name")
    p.add_argument("--kind")
    p.add_argument("--price-cents", type=int)
    p.add_argument("--credits", type=int)
    p.add_argument("--validity-days", type=int)
    p.add_argument("--style-restriction")
    p.add_argument("--level-restriction")
    p.add_argument("--active", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--description")
    sub.add_parser("list-plans")

    p = sub.add_parser("enroll")
    p.add_argument("student_id", type=int)
    p.add_argument("plan_id", type=int)
    p.add_argument("--starts-on")
    p = sub.add_parser("list-enrollments")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("cancel-enrollment")
    p.add_argument("enrollment_id", type=int)
    p = sub.add_parser("enrollment-status")
    p.add_argument("enrollment_id", type=int)
    p.add_argument("status")
    p = sub.add_parser("adjust-credits")
    p.add_argument("enrollment_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="")
    p = sub.add_parser("list-makeups")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    sub.add_parser("expire-makeups")

    p = sub.add_parser("add-slot", help="add a weekly timetable slot")
    p.add_argument("weekday", type=int, help="0=Monday .. 6=Sunday")
    p.add_argument("start_time", help="HH:MM")
    p.add_argument("instructor_id", type=int)
    p.add_argument("studio_id", type=int)
    p.add_argument("style")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--title", default="")
    p.add_argument("--level", default="")
    p.add_argument("--capacity", type=int)
    p.add_argument("--pointe", action="store_true")
    p.add_argument("--age-min", type=int)
    p.add_argument("--age-max", type=int)
    sub.add_parser("list-slots")
    p = sub.add_parser("generate-sessions")
    p.add_argument("date_from")
    p.add_argument("date_to")

    p = sub.add_parser("add-session")
    p.add_argument("instructor_id", type=int)
    p.add_argument("studio_id", type=int)
    p.add_argument("style")
    p.add_argument("starts_at", help="YYYY-MM-DDTHH:MM")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--title", default="")
    p.add_argument("--kind", default="regular")
    p.add_argument("--level", default="")
    p.add_argument("--capacity", type=int)
    p.add_argument("--pointe", action="store_true")
    p.add_argument("--age-min", type=int)
    p.add_argument("--age-max", type=int)
    p = sub.add_parser("list-sessions")
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p.add_argument("--style")
    p.add_argument("--instructor-id", type=int)
    p.add_argument("--studio-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("complete-session")
    p.add_argument("session_id", type=int)
    p = sub.add_parser("cancel-session")
    p.add_argument("session_id", type=int)
    p.add_argument("--by", default="studio",
                   choices=("studio", "instructor"))
    p.add_argument("--reason", default="")
    p = sub.add_parser("roster")
    p.add_argument("session_id", type=int)
    p = sub.add_parser("add-note")
    p.add_argument("session_id", type=int)
    p.add_argument("text")
    p.add_argument("--student-id", type=int)
    p.add_argument("--note-type", default="class")

    p = sub.add_parser("book")
    p.add_argument("session_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--makeup-id", type=int)
    p = sub.add_parser("cancel-booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("--reason", default="student")
    p = sub.add_parser("list-bookings")
    p.add_argument("--session-id", type=int)
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("attendance")
    p.add_argument("booking_id", type=int)
    p.add_argument("attendance",
                   help="present|absent|late|excused")

    p = sub.add_parser("join-waitlist")
    p.add_argument("session_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--makeup-id", type=int)
    p = sub.add_parser("list-waitlist")
    p.add_argument("--session-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("cancel-waitlist")
    p.add_argument("waitlist_id", type=int)
    p = sub.add_parser("promote-waitlist")
    p.add_argument("session_id", type=int)

    p = sub.add_parser("create-invoice")
    p.add_argument("student_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--kind", default="other")
    p.add_argument("--description", default="")
    p.add_argument("--due-on", default="")
    p = sub.add_parser("list-invoices")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p.add_argument("--kind")
    p = sub.add_parser("pay")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--paid-on")
    p = sub.add_parser("refund")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p = sub.add_parser("void-invoice")
    p.add_argument("invoice_id", type=int)
    p = sub.add_parser("balance")
    p.add_argument("student_id", type=int)

    p = sub.add_parser("add-performance")
    p.add_argument("title")
    p.add_argument("starts_at")
    p.add_argument("--venue", default="")
    p.add_argument("--ticket-price-cents", type=int, default=0)
    p.add_argument("--ticket-capacity", type=int, default=0)
    sub.add_parser("list-performances")
    p = sub.add_parser("performance-status")
    p.add_argument("performance_id", type=int)
    p.add_argument("status", choices=("scheduled", "completed",
                                      "cancelled"))
    p = sub.add_parser("assign-cast")
    p.add_argument("performance_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--role", default="")
    p.add_argument("--piece", default="")
    p = sub.add_parser("remove-cast")
    p.add_argument("cast_assignment_id", type=int)
    p = sub.add_parser("list-cast")
    p.add_argument("performance_id", type=int)
    p = sub.add_parser("sell-tickets")
    p.add_argument("performance_id", type=int)
    p.add_argument("quantity", type=int)
    p.add_argument("--buyer-name", default="")
    p.add_argument("--student-id", type=int)
    p = sub.add_parser("list-ticket-sales")
    p.add_argument("--performance-id", type=int)
    p = sub.add_parser("cancel-ticket-sale")
    p.add_argument("ticket_sale_id", type=int)
    p.add_argument("--refund", action="store_true")

    p = sub.add_parser("add-costume")
    p.add_argument("name")
    p.add_argument("--size", default="")
    p.add_argument("--color", default="")
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--deposit-cents", type=int, default=0)
    p.add_argument("--rental-cents", type=int, default=0)
    sub.add_parser("list-costumes")
    p = sub.add_parser("assign-costume")
    p.add_argument("cast_assignment_id", type=int)
    p.add_argument("costume_id", type=int)
    p.add_argument("--size", default="")
    p = sub.add_parser("loan-costume")
    p.add_argument("costume_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("due_on")
    p.add_argument("--quantity", type=int, default=1)
    p = sub.add_parser("return-costume")
    p.add_argument("loan_id", type=int)
    p.add_argument("--returned-on")
    p.add_argument("--damage-fee-cents", type=int, default=0)
    p.add_argument("--damage-notes", default="")
    p = sub.add_parser("list-loans")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p.add_argument("--overdue-only", action="store_true")

    p = sub.add_parser("add-product")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("price_cents", type=int)
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--low-stock", type=int, default=0)
    p.add_argument("--category", default="dancewear")
    p = sub.add_parser("list-products")
    p.add_argument("--low-stock-only", action="store_true")
    p = sub.add_parser("adjust-stock")
    p.add_argument("product_id", type=int)
    p.add_argument("delta", type=int)
    p = sub.add_parser("sell", help="sell product_id:quantity pairs")
    p.add_argument("items", nargs="+", help="e.g. 1:2 3:1")
    p.add_argument("--student-id", type=int)
    p.add_argument("--buyer-name", default="")

    sub.add_parser("list-sales")
    p = sub.add_parser("report", help="run a named report")
    p.add_argument("name", choices=(
        "summary", "outstanding", "arrears", "payroll",
        "revenue-month", "revenue-kind", "earned-style",
        "earned-instructor", "utilization", "attendance",
        "inventory"))
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p = sub.add_parser("student-progress")
    p.add_argument("student_id", type=int)
    p = sub.add_parser("performance-report")
    p.add_argument("performance_id", type=int)

    p = sub.add_parser("export", help="export an entity as CSV")
    p.add_argument("entity")
    p.add_argument("--out", help="write to this file instead of stdout")
    p = sub.add_parser("import", help="import an entity from CSV file")
    p.add_argument("entity")
    p.add_argument("path")
    p = sub.add_parser("backup", help="write a JSON backup")
    p.add_argument("--out", help="write to this file instead of stdout")
    p = sub.add_parser("restore", help="restore a JSON backup file")
    p.add_argument("path")
    p = sub.add_parser("seed", help="seed fictional demo data")
    p.add_argument("--file", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..",
        "examples", "demo-data.json"))
    return parser


def _run(args, svc):
    reports = Reports(svc)
    cmd = args.command
    if cmd == "summary":
        return reports.summary()
    if cmd == "settings":
        return svc.get_settings()
    if cmd == "set-setting":
        return svc.update_settings({args.key: args.value})
    if cmd == "add-student":
        return svc.add_student(
            args.name, email=args.email, phone=args.phone,
            birthdate=args.birthdate, level=args.level,
            styles=args.styles, status=args.status,
            guardian_name=args.guardian_name,
            guardian_email=args.guardian_email,
            guardian_phone=args.guardian_phone,
            medical_notes=args.medical_notes,
            waiver_signed=args.waiver_signed,
            waiver_expires=args.waiver_expires, notes=args.notes)
    if cmd == "list-students":
        return svc.list_students(status=args.status, style=args.style,
                                 level=args.level, search=args.search)
    if cmd == "show-student":
        return svc.get_student(args.student_id)
    if cmd == "update-student":
        fields = {k: v for k, v in {
            "name": args.name, "email": args.email,
            "phone": args.phone, "birthdate": args.birthdate,
            "level": args.level, "status": args.status,
            "styles": args.styles,
            "guardian_name": args.guardian_name,
            "guardian_email": args.guardian_email,
            "guardian_phone": args.guardian_phone,
            "medical_notes": args.medical_notes,
            "waiver_signed": args.waiver_signed,
            "waiver_expires": args.waiver_expires,
            "notes": args.notes}.items() if v is not None}
        return svc.update_student(args.student_id, **fields)
    if cmd == "add-instructor":
        return svc.add_instructor(
            args.name, args.styles, email=args.email, phone=args.phone,
            hourly_rate_cents=args.hourly_rate_cents)
    if cmd == "update-instructor":
        fields = {k: v for k, v in {
            "name": args.name, "styles": args.styles,
            "email": args.email, "phone": args.phone,
            "hourly_rate_cents": args.hourly_rate_cents,
            "active": args.active, "notes": args.notes}.items()
            if v is not None}
        return svc.update_instructor(args.instructor_id, **fields)
    if cmd == "list-instructors":
        return svc.list_instructors(active_only=args.active_only,
                                    style=args.style)
    if cmd == "add-studio":
        return svc.add_studio(args.name, args.capacity,
                              floor_type=args.floor_type,
                              has_mirrors=args.mirrors,
                              has_barre=args.barre,
                              features=args.features)
    if cmd == "update-studio":
        fields = {k: v for k, v in {
            "name": args.name, "capacity": args.capacity,
            "floor_type": args.floor_type,
            "has_mirrors": args.mirrors, "has_barre": args.barre,
            "features": args.features, "active": args.active}.items()
            if v is not None}
        return svc.update_studio(args.studio_id, **fields)
    if cmd == "list-studios":
        return svc.list_studios()
    if cmd == "add-plan":
        return svc.add_plan(args.name, args.kind, args.price_cents,
                            credits_included=args.credits,
                            validity_days=args.validity_days,
                            style_restriction=args.style_restriction,
                            level_restriction=args.level_restriction)
    if cmd == "update-plan":
        fields = {k: v for k, v in {
            "name": args.name, "kind": args.kind,
            "price_cents": args.price_cents,
            "credits_included": args.credits,
            "validity_days": args.validity_days,
            "style_restriction": args.style_restriction,
            "level_restriction": args.level_restriction,
            "active": args.active,
            "description": args.description}.items() if v is not None}
        return svc.update_plan(args.plan_id, **fields)
    if cmd == "list-plans":
        return svc.list_plans()
    if cmd == "enroll":
        return svc.enroll(args.student_id, args.plan_id,
                          starts_on=args.starts_on)
    if cmd == "list-enrollments":
        return svc.list_enrollments(student_id=args.student_id,
                                    status=args.status)
    if cmd == "cancel-enrollment":
        return svc.cancel_enrollment(args.enrollment_id)
    if cmd == "enrollment-status":
        return svc.set_enrollment_status(args.enrollment_id,
                                         args.status)
    if cmd == "adjust-credits":
        return svc.adjust_credits(args.enrollment_id, args.delta,
                                  reason=args.reason)
    if cmd == "list-makeups":
        return svc.list_makeups(student_id=args.student_id,
                                status=args.status)
    if cmd == "expire-makeups":
        return svc.expire_makeups()
    if cmd == "add-slot":
        return svc.add_timetable_slot(
            args.weekday, args.start_time, args.instructor_id,
            args.studio_id, args.style,
            duration_minutes=args.duration_minutes, title=args.title,
            level=args.level, capacity=args.capacity,
            is_pointe=args.pointe, age_min=args.age_min,
            age_max=args.age_max)
    if cmd == "list-slots":
        return svc.list_timetable_slots()
    if cmd == "generate-sessions":
        return svc.generate_sessions(args.date_from, args.date_to)
    if cmd == "add-session":
        return svc.create_session(
            args.instructor_id, args.studio_id, args.style,
            args.starts_at, duration_minutes=args.duration_minutes,
            title=args.title, kind=args.kind, level=args.level,
            capacity=args.capacity, is_pointe=args.pointe,
            age_min=args.age_min, age_max=args.age_max)
    if cmd == "list-sessions":
        return svc.list_sessions(date_from=args.date_from,
                                 date_to=args.date_to, style=args.style,
                                 instructor_id=args.instructor_id,
                                 studio_id=args.studio_id,
                                 status=args.status)
    if cmd == "complete-session":
        return svc.complete_session(args.session_id)
    if cmd == "cancel-session":
        return svc.cancel_session(args.session_id, by=args.by,
                                  reason=args.reason)
    if cmd == "roster":
        return svc.class_roster(args.session_id)
    if cmd == "add-note":
        return svc.add_class_note(args.session_id, args.text,
                                  student_id=args.student_id,
                                  note_type=args.note_type)
    if cmd == "book":
        return svc.book(args.session_id, args.student_id,
                        enrollment_id=args.enrollment_id,
                        makeup_id=args.makeup_id)
    if cmd == "cancel-booking":
        return svc.cancel_booking(args.booking_id, reason=args.reason)
    if cmd == "list-bookings":
        return svc.list_bookings(session_id=args.session_id,
                                 student_id=args.student_id,
                                 status=args.status)
    if cmd == "attendance":
        return svc.mark_attendance(args.booking_id, args.attendance)
    if cmd == "join-waitlist":
        return svc.join_waitlist(args.session_id, args.student_id,
                                 enrollment_id=args.enrollment_id,
                                 makeup_id=args.makeup_id)
    if cmd == "list-waitlist":
        return svc.list_waitlist(session_id=args.session_id,
                                 status=args.status)
    if cmd == "cancel-waitlist":
        return svc.cancel_waitlist(args.waitlist_id)
    if cmd == "promote-waitlist":
        return svc.promote_waitlist(args.session_id)
    if cmd == "create-invoice":
        return svc.create_invoice(args.student_id, args.amount_cents,
                                  kind=args.kind,
                                  description=args.description,
                                  due_on=args.due_on)
    if cmd == "list-invoices":
        return svc.list_invoices(student_id=args.student_id,
                                 status=args.status, kind=args.kind)
    if cmd == "pay":
        return svc.record_payment(args.invoice_id, args.amount_cents,
                                  method=args.method,
                                  paid_on=args.paid_on)
    if cmd == "refund":
        return svc.refund_payment(args.invoice_id, args.amount_cents,
                                  method=args.method)
    if cmd == "void-invoice":
        return svc.void_invoice(args.invoice_id)
    if cmd == "balance":
        return svc.student_balance(args.student_id)
    if cmd == "add-performance":
        return svc.add_performance(
            args.title, args.starts_at, venue=args.venue,
            ticket_price_cents=args.ticket_price_cents,
            ticket_capacity=args.ticket_capacity)
    if cmd == "list-performances":
        return svc.list_performances()
    if cmd == "performance-status":
        return svc.set_performance_status(args.performance_id,
                                          args.status)
    if cmd == "assign-cast":
        return svc.assign_cast(args.performance_id, args.student_id,
                               role=args.role, piece=args.piece)
    if cmd == "remove-cast":
        return svc.remove_cast(args.cast_assignment_id)
    if cmd == "list-cast":
        return svc.list_cast(args.performance_id)
    if cmd == "sell-tickets":
        return svc.sell_tickets(args.performance_id, args.quantity,
                                buyer_name=args.buyer_name,
                                student_id=args.student_id)
    if cmd == "list-ticket-sales":
        return svc.list_ticket_sales(
            performance_id=args.performance_id)
    if cmd == "cancel-ticket-sale":
        return svc.cancel_ticket_sale(args.ticket_sale_id,
                                      refund=args.refund)
    if cmd == "add-costume":
        return svc.add_costume(args.name, size=args.size,
                               color=args.color, quantity=args.quantity,
                               deposit_cents=args.deposit_cents,
                               rental_cents=args.rental_cents)
    if cmd == "list-costumes":
        return svc.list_costumes()
    if cmd == "assign-costume":
        return svc.assign_costume(args.cast_assignment_id,
                                  args.costume_id, size=args.size)
    if cmd == "loan-costume":
        return svc.loan_costume(args.costume_id, args.student_id,
                                args.due_on, quantity=args.quantity)
    if cmd == "return-costume":
        return svc.return_costume(
            args.loan_id, returned_on=args.returned_on,
            damage_fee_cents=args.damage_fee_cents,
            damage_notes=args.damage_notes)
    if cmd == "list-loans":
        return svc.list_costume_loans(student_id=args.student_id,
                                      status=args.status,
                                      overdue_only=args.overdue_only)
    if cmd == "add-product":
        return svc.add_product(args.sku, args.name, args.price_cents,
                               stock_qty=args.stock,
                               low_stock_qty=args.low_stock,
                               category=args.category)
    if cmd == "list-products":
        return svc.list_products(low_stock_only=args.low_stock_only)
    if cmd == "adjust-stock":
        return svc.adjust_stock(args.product_id, args.delta)
    if cmd == "sell":
        items = []
        for pair in args.items:
            if ":" not in pair:
                raise DanceError(
                    f"Item {pair!r} must look like product_id:quantity.")
            product_id, quantity = pair.split(":", 1)
            items.append({"product_id": int(product_id),
                          "quantity": int(quantity)})
        return svc.sell(items, student_id=args.student_id,
                        buyer_name=args.buyer_name)
    if cmd == "list-sales":
        return svc.list_sales()
    if cmd == "report":
        name = args.name
        if name == "summary":
            return reports.summary()
        if name == "outstanding":
            return reports.outstanding()
        if name == "arrears":
            return reports.arrears_aging()
        if name == "payroll":
            if not args.date_from or not args.date_to:
                raise DanceError(
                    "payroll needs --date-from and --date-to.")
            return reports.instructor_payroll(args.date_from,
                                              args.date_to)
        if name == "revenue-month":
            return reports.revenue_by_month(args.date_from,
                                            args.date_to)
        if name == "revenue-kind":
            return reports.revenue_by_kind()
        if name == "earned-style":
            return reports.earned_by_style(args.date_from,
                                           args.date_to)
        if name == "earned-instructor":
            return reports.earned_by_instructor(args.date_from,
                                                args.date_to)
        if name == "utilization":
            if not args.date_from or not args.date_to:
                raise DanceError(
                    "utilization needs --date-from and --date-to.")
            return reports.utilization(args.date_from, args.date_to)
        if name == "attendance":
            return reports.attendance_report(args.date_from,
                                             args.date_to)
        return reports.inventory_report()
    if cmd == "student-progress":
        return reports.student_progress(args.student_id)
    if cmd == "performance-report":
        return reports.performance_report(args.performance_id)
    if cmd == "export":
        text = CsvIO(svc).export_csv(args.entity)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return {"written": args.out, "bytes": len(text)}
        print(text, end="")
        return None
    if cmd == "import":
        with open(args.path, encoding="utf-8") as fh:
            return CsvIO(svc).import_csv(args.entity, fh.read())
    if cmd == "backup":
        text = backup_json(svc)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            return {"written": args.out, "bytes": len(text)}
        print(text)
        return None
    if cmd == "restore":
        with open(args.path, encoding="utf-8") as fh:
            return restore_json(svc, fh.read())
    if cmd == "seed":
        with open(args.file, encoding="utf-8") as fh:
            return svc.seed_demo(json.load(fh))
    raise DanceError(f"Unknown command {cmd!r}.")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        from .web import serve
        return serve(args.db, host=args.host, port=args.port)
    svc = DanceService(args.db)
    try:
        result = _run(args, svc)
    except DanceError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    finally:
        svc.close()
    if result is not None:
        _print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
