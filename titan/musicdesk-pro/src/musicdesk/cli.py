"""Command-line interface for MusicDesk Pro.

All output is JSON (money in integer cents) so it scripts cleanly.
Run ``musicdesk --help`` or ``python3 launcher.py --help``.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from . import io_csv
from .errors import MusicError
from .reports import Reports
from .services import MusicService
from .store import Store


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2,
                     default=str))


def _ids(text):
    if not text:
        return []
    return [int(part) for part in str(text).replace(";", ",").split(",")
            if part.strip()]


def _pairs(student_ids, enrollment_ids):
    enrollments = _ids(enrollment_ids)
    if not enrollments:
        return {}
    if len(enrollments) != len(student_ids):
        raise MusicError(
            "--enrollment-ids must line up with --student-ids.")
    return dict(zip(student_ids, enrollments))


def build_parser():
    parser = argparse.ArgumentParser(
        prog="musicdesk",
        description="MusicDesk Pro - local music school management. "
                    "All money is integer cents; output is JSON.")
    parser.add_argument(
        "--db", default=os.environ.get("MUSICDESK_DB", "musicdesk.db"),
        help="SQLite database file (default musicdesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        return sub.add_parser(name, help=help_text)

    p = cmd("serve", "start the localhost dashboard")
    p.add_argument("--port", type=int, default=8766)
    p = cmd("demo", "load fictional demo data")
    p.add_argument("path", nargs="?", help="optional demo-data.json")
    cmd("settings", "show settings")
    p = cmd("set-setting", "change one setting")
    p.add_argument("key")
    p.add_argument("value")

    p = cmd("student-add", "add a student")
    p.add_argument("name")
    p.add_argument("--instrument", default="piano")
    p.add_argument("--level", default="beginner")
    p.add_argument("--status", default="active")
    p.add_argument("--guardian-name", default="")
    p.add_argument("--guardian-phone", default="")
    p.add_argument("--guardian-email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--birthdate")
    p.add_argument("--notes", default="")
    p = cmd("student-list", "list students")
    p.add_argument("--status")
    p.add_argument("--instrument")
    p.add_argument("--search", default="")
    p = cmd("student-show", "show one student with balance/progress")
    p.add_argument("student_id", type=int)
    p = cmd("student-status", "set student status")
    p.add_argument("student_id", type=int)
    p.add_argument("status")
    p = cmd("student-update", "update student fields")
    p.add_argument("student_id", type=int)
    for opt in ("--name", "--instrument", "--level", "--status",
                "--guardian-name", "--guardian-phone",
                "--guardian-email", "--phone", "--email",
                "--birthdate", "--started-on", "--notes"):
        p.add_argument(opt)

    p = cmd("teacher-add", "add a teacher")
    p.add_argument("name")
    p.add_argument("--instruments", default="",
                   help="comma list, e.g. piano,theory")
    p.add_argument("--hourly-rate-cents", type=int, default=0)
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p = cmd("teacher-list", "list teachers")
    p.add_argument("--instrument")
    p.add_argument("--active-only", action="store_true")
    p = cmd("teacher-active", "activate/deactivate a teacher")
    p.add_argument("teacher_id", type=int)
    p.add_argument("active", choices=["on", "off"])
    p = cmd("teacher-update", "update teacher fields (incl. rate)")
    p.add_argument("teacher_id", type=int)
    p.add_argument("--name")
    p.add_argument("--instruments",
                   help="comma list, e.g. piano,theory")
    p.add_argument("--hourly-rate-cents", type=int)
    p.add_argument("--phone")
    p.add_argument("--email")
    p.add_argument("--bio")
    p.add_argument("--notes")
    p.add_argument("--active", choices=["on", "off"])

    p = cmd("room-add", "add a room")
    p.add_argument("name")
    p.add_argument("--capacity", type=int, default=1)
    p.add_argument("--has-piano", action="store_true")
    p.add_argument("--has-drums", action="store_true")
    p.add_argument("--features", default="")
    cmd("room-list", "list rooms")
    p = cmd("room-update", "update room fields")
    p.add_argument("room_id", type=int)
    p.add_argument("--name")
    p.add_argument("--capacity", type=int)
    p.add_argument("--has-piano", choices=["on", "off"])
    p.add_argument("--has-drums", choices=["on", "off"])
    p.add_argument("--features")
    p.add_argument("--notes")
    p.add_argument("--active", choices=["on", "off"])

    p = cmd("plan-add", "add a tuition plan / lesson package")
    p.add_argument("name")
    p.add_argument("--kind", default="pack")
    p.add_argument("--lessons", type=int, default=4)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--validity-days", type=int, default=90)
    p.add_argument("--instrument", default="")
    p.add_argument("--lesson-minutes", type=int, default=45)
    cmd("plan-list", "list plans")
    p = cmd("plan-update", "update plan fields")
    p.add_argument("plan_id", type=int)
    p.add_argument("--name")
    p.add_argument("--kind")
    p.add_argument("--lessons", type=int)
    p.add_argument("--price-cents", type=int)
    p.add_argument("--validity-days", type=int)
    p.add_argument("--instrument")
    p.add_argument("--lesson-minutes", type=int)
    p.add_argument("--description")
    p.add_argument("--active", choices=["on", "off"])

    p = cmd("enroll", "enroll a student in a plan")
    p.add_argument("student_id", type=int)
    p.add_argument("plan_id", type=int)
    p.add_argument("--starts-on")
    p.add_argument("--due-on")
    p.add_argument("--price-cents", type=int)
    p.add_argument("--credits", type=int)
    p = cmd("enrollment-list", "list enrollments")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p = cmd("enrollment-cancel", "cancel an enrollment")
    p.add_argument("enrollment_id", type=int)
    p.add_argument("--reason", default="")
    p = cmd("enrollment-show", "show one enrollment")
    p.add_argument("enrollment_id", type=int)
    p = cmd("enrollments-expire",
            "expire enrollments past their expiry date")
    p.add_argument("--as-of")
    p = cmd("enrollment-status", "pause/resume an enrollment")
    p.add_argument("enrollment_id", type=int)
    p.add_argument("status")
    p = cmd("credits-adjust", "adjust enrollment credits with a reason")
    p.add_argument("enrollment_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("reason")
    p = cmd("credit-ledger", "view the credit ledger")
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--student-id", type=int)

    p = cmd("lesson-add", "book a one-off lesson")
    p.add_argument("teacher_id", type=int)
    p.add_argument("starts_at", help="YYYY-MM-DDTHH:MM")
    p.add_argument("--ends-at")
    p.add_argument("--duration-minutes", type=int)
    p.add_argument("--student-ids", default="",
                   help="comma list, e.g. 1,2 for a group")
    p.add_argument("--enrollment-ids", default="",
                   help="comma list lining up with --student-ids")
    p.add_argument("--makeup-credit-ids", default="")
    p.add_argument("--room-id", type=int)
    p.add_argument("--instrument")
    p.add_argument("--kind", default="private")
    p.add_argument("--capacity", type=int)
    p.add_argument("--title", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--practice-assignment", default="")
    p.add_argument("--allow-outside-hours", action="store_true")
    p = cmd("lesson-list", "list lessons")
    p.add_argument("--date", help="single day YYYY-MM-DD")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--teacher-id", type=int)
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p = cmd("lesson-show", "show one lesson")
    p.add_argument("lesson_id", type=int)
    p = cmd("lesson-join", "add a student to a group lesson")
    p.add_argument("lesson_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--makeup-credit-id", type=int)
    p = cmd("lesson-cancel", "cancel a lesson (policy applies)")
    p.add_argument("lesson_id", type=int)
    p.add_argument("--by", default="student",
                   choices=["student", "teacher", "school"])
    p.add_argument("--at", help="cancellation time YYYY-MM-DDTHH:MM")
    p.add_argument("--reason", default="")
    p = cmd("lesson-leave", "one student leaves a group lesson")
    p.add_argument("lesson_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--by", default="student",
                   choices=["student", "teacher", "school"])
    p.add_argument("--at")
    p.add_argument("--reason", default="")
    p = cmd("lesson-reschedule", "move a lesson")
    p.add_argument("lesson_id", type=int)
    p.add_argument("new_starts_at")
    p.add_argument("--ends-at")
    p.add_argument("--duration-minutes", type=int)
    p.add_argument("--allow-outside-hours", action="store_true")
    p = cmd("lesson-complete", "complete a lesson")
    p.add_argument("lesson_id", type=int)
    p.add_argument("--notes")
    p.add_argument("--practice-assignment")
    p.add_argument("--default-attendance", default="present")
    p = cmd("attendance", "mark attendance for one student")
    p.add_argument("lesson_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("attendance",
                   choices=["present", "absent", "late", "excused"])
    p.add_argument("--notes")
    p.add_argument("--practice-assignment")
    p = cmd("lesson-notes", "set lesson notes / practice assignment")
    p.add_argument("lesson_id", type=int)
    p.add_argument("--notes")
    p.add_argument("--practice-assignment")
    p.add_argument("--title")

    p = cmd("slot-add", "add a recurring weekly slot")
    p.add_argument("teacher_id", type=int)
    p.add_argument("weekday", help="0=Monday..6=Sunday or a name")
    p.add_argument("start_time", help="HH:MM")
    p.add_argument("end_time", help="HH:MM")
    p.add_argument("--student-ids", default="")
    p.add_argument("--enrollment-ids", default="")
    p.add_argument("--room-id", type=int)
    p.add_argument("--instrument")
    p.add_argument("--kind", default="private")
    p.add_argument("--capacity", type=int)
    p.add_argument("--title", default="")
    p = cmd("slot-list", "list recurring slots")
    p.add_argument("--teacher-id", type=int)
    p.add_argument("--all", action="store_true",
                   help="include inactive slots")
    p = cmd("slot-generate", "generate dated lessons from a slot")
    p.add_argument("slot_id", type=int)
    p.add_argument("start_date")
    p.add_argument("end_date")
    p = cmd("slot-deactivate", "deactivate a recurring slot")
    p.add_argument("slot_id", type=int)

    p = cmd("makeup-list", "list make-up credits")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p = cmd("makeup-grant", "grant a make-up credit manually")
    p.add_argument("student_id", type=int)
    p.add_argument("reason")
    p.add_argument("--expires-on")
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--granted-on")
    p = cmd("makeup-expire", "expire make-up credits past expiry")
    p.add_argument("--as-of")

    p = cmd("pay", "record a payment")
    p.add_argument("amount_cents", type=int)
    p.add_argument("--invoice-id", type=int)
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--paid-on")
    p.add_argument("--notes", default="")
    p = cmd("refund", "record a refund against an invoice")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--paid-on")
    p.add_argument("--notes", default="")
    p = cmd("invoice-add", "create a manual invoice")
    p.add_argument("student_id", type=int)
    p.add_argument("total_cents", type=int)
    p.add_argument("--kind", default="other")
    p.add_argument("--issued-on")
    p.add_argument("--due-on")
    p.add_argument("--description", default="")
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p.add_argument("--kind")
    p.add_argument("--overdue", action="store_true")
    p = cmd("invoice-show", "show one invoice")
    p.add_argument("invoice_id", type=int)
    p = cmd("invoice-void", "void an unpaid invoice")
    p.add_argument("invoice_id", type=int)
    p.add_argument("--reason", default="")
    p = cmd("balance", "student balance or all outstanding balances")
    p.add_argument("student_id", type=int, nargs="?")
    p = cmd("payment-list", "list payments")
    p.add_argument("--student-id", type=int)
    p.add_argument("--invoice-id", type=int)
    p.add_argument("--enrollment-id", type=int)
    p.add_argument("--start")
    p.add_argument("--end")

    p = cmd("practice-add", "log practice minutes")
    p.add_argument("student_id", type=int)
    p.add_argument("minutes", type=int)
    p.add_argument("--date")
    p.add_argument("--instrument")
    p.add_argument("--notes", default="")
    p = cmd("practice-list", "list practice logs")
    p.add_argument("--student-id", type=int)
    p.add_argument("--start")
    p.add_argument("--end")
    p = cmd("practice-update", "edit a practice log entry")
    p.add_argument("log_id", type=int)
    p.add_argument("--minutes", type=int)
    p.add_argument("--notes")
    p = cmd("practice-delete", "delete a practice log entry")
    p.add_argument("log_id", type=int)

    p = cmd("instrument-add", "add a rental instrument")
    p.add_argument("name")
    p.add_argument("--instrument", default="violin")
    p.add_argument("--serial", default="")
    p.add_argument("--deposit-cents", type=int, default=0)
    p.add_argument("--rent-cents", type=int, default=0)
    p.add_argument("--condition", default="good")
    p = cmd("instrument-list", "list rental instruments")
    p.add_argument("--status")
    p = cmd("instrument-status",
            "set rental instrument status (available/maintenance/"
            "retired)")
    p.add_argument("instrument_id", type=int)
    p.add_argument("status")
    p = cmd("rent", "rent an instrument to a student")
    p.add_argument("instrument_id", type=int)
    p.add_argument("student_id", type=int)
    p.add_argument("--rented-on")
    p.add_argument("--due-on")
    p.add_argument("--paid-cents", type=int, default=0)
    p.add_argument("--rent-cents", type=int)
    p.add_argument("--deposit-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--notes", default="")
    p = cmd("rental-return", "return a rented instrument")
    p.add_argument("rental_id", type=int)
    p.add_argument("--returned-on")
    p.add_argument("--condition-in", default="")
    p.add_argument("--damage-fee-cents", type=int, default=0)
    p.add_argument("--late-fee-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--notes", default="")
    p = cmd("rental-cancel",
            "cancel an active rental with full refund")
    p.add_argument("rental_id", type=int)
    p.add_argument("--cancelled-on")
    p.add_argument("--method", default="cash")
    p = cmd("rental-list", "list rentals")
    p.add_argument("--student-id", type=int)
    p.add_argument("--status")
    p.add_argument("--overdue", action="store_true")

    p = cmd("product-add", "add an accessory product")
    p.add_argument("name")
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--sku", default="")
    p.add_argument("--category", default="accessory")
    p.add_argument("--cost-cents", type=int, default=0)
    p.add_argument("--stock-qty", type=int, default=0)
    p.add_argument("--low-stock-qty", type=int, default=0)
    p = cmd("product-list", "list products")
    p.add_argument("--low-stock", action="store_true")
    p.add_argument("--active-only", action="store_true")
    p = cmd("product-update", "update product fields")
    p.add_argument("product_id", type=int)
    p.add_argument("--name")
    p.add_argument("--sku")
    p.add_argument("--category")
    p.add_argument("--price-cents", type=int)
    p.add_argument("--cost-cents", type=int)
    p.add_argument("--low-stock-qty", type=int)
    p.add_argument("--notes")
    p.add_argument("--active", choices=["on", "off"])
    p = cmd("stock-adjust", "adjust stock by a delta")
    p.add_argument("product_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="")
    p = cmd("sell", "sell accessories, e.g. sell 1:2 3:1")
    p.add_argument("items", nargs="+", help="product_id:qty pairs")
    p.add_argument("--student-id", type=int)
    p.add_argument("--sold-on")
    p.add_argument("--paid-cents", type=int)
    p.add_argument("--method", default="cash")
    p.add_argument("--notes", default="")
    p = cmd("sale-list", "list accessory sales")
    p.add_argument("--student-id", type=int)
    p.add_argument("--start")
    p.add_argument("--end")
    p = cmd("sale-show", "show one accessory sale")
    p.add_argument("sale_id", type=int)

    p = cmd("report", "run a report")
    p.add_argument("name", choices=[
        "summary", "payroll", "revenue-month", "revenue-instrument",
        "revenue-teacher", "utilization", "attendance", "arrears",
        "inventory", "progress", "practice-leaderboard"])
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--teacher-id", type=int)
    p.add_argument("--student-id", type=int)
    p.add_argument("--exclude-late-cancellations",
                   action="store_true")

    p = cmd("export-csv", "export CSV to stdout or a file")
    p.add_argument("kind", choices=list(io_csv.EXPORT_KINDS))
    p.add_argument("--out")
    p = cmd("import-csv", "import CSV from a file")
    p.add_argument("kind", choices=list(io_csv.IMPORT_KINDS))
    p.add_argument("path")
    p = cmd("backup", "write a JSON snapshot")
    p.add_argument("path")
    p = cmd("restore", "restore a JSON snapshot")
    p.add_argument("path")
    return parser


def _provided(args, mapping):
    """Collect update fields that were actually given on the
    command line. mapping: dest -> field name; 'on'/'off' become
    booleans."""
    fields = {}
    for dest, field in mapping.items():
        value = getattr(args, dest, None)
        if value is None:
            continue
        if value in ("on", "off") and field in (
                "active", "has_piano", "has_drums"):
            value = value == "on"
        fields[field] = value
    return fields


def _dispatch(args, service):
    reports = Reports(service)
    command = args.command
    if command == "serve":
        from .web import serve
        return serve(service, port=args.port)
    if command == "demo":
        data = None
        if args.path:
            with open(args.path, encoding="utf-8") as handle:
                data = json.load(handle)
        _print(service.seed_demo(data))
    elif command == "settings":
        _print(service.get_settings())
    elif command == "set-setting":
        _print(service.set_setting(args.key, args.value))
    elif command == "student-add":
        _print(service.add_student(
            args.name, instrument=args.instrument, level=args.level,
            status=args.status, guardian_name=args.guardian_name,
            guardian_phone=args.guardian_phone,
            guardian_email=args.guardian_email, phone=args.phone,
            email=args.email, birthdate=args.birthdate,
            notes=args.notes))
    elif command == "student-list":
        _print(service.list_students(status=args.status,
                                     instrument=args.instrument,
                                     search=args.search))
    elif command == "student-show":
        _print(reports.student_progress(args.student_id))
    elif command == "student-status":
        _print(service.set_student_status(args.student_id, args.status))
    elif command == "student-update":
        _print(service.update_student(args.student_id, **_provided(
            args, {"name": "name", "instrument": "instrument",
                   "level": "level", "status": "status",
                   "guardian_name": "guardian_name",
                   "guardian_phone": "guardian_phone",
                   "guardian_email": "guardian_email",
                   "phone": "phone", "email": "email",
                   "birthdate": "birthdate",
                   "started_on": "started_on", "notes": "notes"})))
    elif command == "teacher-add":
        _print(service.add_teacher(
            args.name, instruments=args.instruments,
            hourly_rate_cents=args.hourly_rate_cents, phone=args.phone,
            email=args.email))
    elif command == "teacher-list":
        _print(service.list_teachers(active_only=args.active_only,
                                     instrument=args.instrument))
    elif command == "teacher-active":
        _print(service.update_teacher(
            args.teacher_id, active=args.active == "on"))
    elif command == "teacher-update":
        _print(service.update_teacher(args.teacher_id, **_provided(
            args, {"name": "name", "instruments": "instruments",
                   "hourly_rate_cents": "hourly_rate_cents",
                   "phone": "phone", "email": "email", "bio": "bio",
                   "notes": "notes", "active": "active"})))
    elif command == "room-add":
        _print(service.add_room(
            args.name, capacity=args.capacity,
            has_piano=args.has_piano, has_drums=args.has_drums,
            features=args.features))
    elif command == "room-list":
        _print(service.list_rooms())
    elif command == "room-update":
        _print(service.update_room(args.room_id, **_provided(
            args, {"name": "name", "capacity": "capacity",
                   "has_piano": "has_piano",
                   "has_drums": "has_drums",
                   "features": "features", "notes": "notes",
                   "active": "active"})))
    elif command == "plan-add":
        _print(service.add_plan(
            args.name, kind=args.kind, lessons_included=args.lessons,
            price_cents=args.price_cents,
            validity_days=args.validity_days,
            instrument=args.instrument,
            lesson_minutes=args.lesson_minutes))
    elif command == "plan-list":
        _print(service.list_plans())
    elif command == "plan-update":
        _print(service.update_plan(args.plan_id, **_provided(
            args, {"name": "name", "kind": "kind",
                   "lessons": "lessons_included",
                   "price_cents": "price_cents",
                   "validity_days": "validity_days",
                   "instrument": "instrument",
                   "lesson_minutes": "lesson_minutes",
                   "description": "description",
                   "active": "active"})))
    elif command == "enroll":
        _print(service.enroll(
            args.student_id, args.plan_id, starts_on=args.starts_on,
            due_on=args.due_on, price_cents=args.price_cents,
            credits=args.credits))
    elif command == "enrollment-list":
        _print(service.list_enrollments(student_id=args.student_id,
                                        status=args.status))
    elif command == "enrollment-cancel":
        _print(service.cancel_enrollment(args.enrollment_id,
                                         reason=args.reason))
    elif command == "enrollment-show":
        _print(service.get_enrollment(args.enrollment_id))
    elif command == "enrollments-expire":
        _print({"expired_enrollment_ids":
                service.expire_enrollments(as_of=args.as_of)})
    elif command == "enrollment-status":
        _print(service.set_enrollment_status(args.enrollment_id,
                                             args.status))
    elif command == "credits-adjust":
        _print(service.adjust_credits(args.enrollment_id, args.delta,
                                      args.reason))
    elif command == "credit-ledger":
        _print(service.credit_ledger(
            enrollment_id=args.enrollment_id,
            student_id=args.student_id))
    elif command == "lesson-add":
        student_ids = _ids(args.student_ids)
        # No silent kind conversion: several students need an
        # explicit --kind group/workshop.
        _print(service.create_lesson(
            args.teacher_id, args.starts_at, ends_at=args.ends_at,
            duration_minutes=args.duration_minutes,
            student_ids=student_ids,
            enrollments=_pairs(student_ids, args.enrollment_ids),
            makeup_credit_ids=_pairs(student_ids,
                                     args.makeup_credit_ids),
            room_id=args.room_id, instrument=args.instrument,
            kind=args.kind, capacity=args.capacity, title=args.title,
            notes=args.notes,
            practice_assignment=args.practice_assignment,
            allow_outside_hours=args.allow_outside_hours))
    elif command == "lesson-list":
        _print(service.list_lessons(
            start=args.start, end=args.end, teacher_id=args.teacher_id,
            student_id=args.student_id, status=args.status,
            on_date=args.date))
    elif command == "lesson-show":
        _print(service.get_lesson(args.lesson_id))
    elif command == "lesson-join":
        _print(service.add_student_to_lesson(
            args.lesson_id, args.student_id,
            enrollment_id=args.enrollment_id,
            makeup_credit_id=args.makeup_credit_id))
    elif command == "lesson-cancel":
        _print(service.cancel_lesson(
            args.lesson_id, cancelled_by=args.by,
            cancelled_at=args.at, reason=args.reason))
    elif command == "lesson-leave":
        _print(service.cancel_student_from_lesson(
            args.lesson_id, args.student_id, cancelled_by=args.by,
            cancelled_at=args.at, reason=args.reason))
    elif command == "lesson-reschedule":
        _print(service.reschedule_lesson(
            args.lesson_id, args.new_starts_at,
            new_ends_at=args.ends_at,
            duration_minutes=args.duration_minutes,
            allow_outside_hours=args.allow_outside_hours))
    elif command == "lesson-complete":
        _print(service.complete_lesson(
            args.lesson_id, notes=args.notes,
            practice_assignment=args.practice_assignment,
            default_attendance=args.default_attendance))
    elif command == "attendance":
        _print(service.mark_attendance(
            args.lesson_id, args.student_id, args.attendance,
            notes=args.notes,
            practice_assignment=args.practice_assignment))
    elif command == "lesson-notes":
        _print(service.update_lesson_notes(
            args.lesson_id, notes=args.notes,
            practice_assignment=args.practice_assignment,
            title=args.title))
    elif command == "slot-add":
        student_ids = _ids(args.student_ids)
        weekday = args.weekday
        if weekday.isdigit():
            weekday = int(weekday)
        _print(service.add_recurring_slot(
            args.teacher_id, weekday, args.start_time, args.end_time,
            student_ids=student_ids,
            enrollments=_pairs(student_ids, args.enrollment_ids),
            room_id=args.room_id, instrument=args.instrument,
            kind=args.kind, capacity=args.capacity, title=args.title))
    elif command == "slot-list":
        _print(service.list_recurring_slots(
            teacher_id=args.teacher_id,
            active_only=not args.all))
    elif command == "slot-generate":
        _print(service.generate_lessons(args.slot_id, args.start_date,
                                        args.end_date))
    elif command == "slot-deactivate":
        _print(service.deactivate_recurring_slot(args.slot_id))
    elif command == "makeup-list":
        _print(service.list_makeup_credits(
            student_id=args.student_id, status=args.status))
    elif command == "makeup-grant":
        _print(service.grant_makeup_credit(
            args.student_id, args.reason, expires_on=args.expires_on,
            enrollment_id=args.enrollment_id,
            granted_on=args.granted_on))
    elif command == "makeup-expire":
        _print({"expired_makeup_credit_ids":
                service.expire_makeup_credits(as_of=args.as_of)})
    elif command == "pay":
        _print(service.record_payment(
            args.amount_cents, invoice_id=args.invoice_id,
            enrollment_id=args.enrollment_id, method=args.method,
            paid_on=args.paid_on, notes=args.notes))
    elif command == "refund":
        _print(service.record_refund(
            args.invoice_id, args.amount_cents, method=args.method,
            paid_on=args.paid_on, notes=args.notes))
    elif command == "invoice-add":
        _print(service.create_invoice(
            args.student_id, args.total_cents, kind=args.kind,
            issued_on=args.issued_on, due_on=args.due_on,
            description=args.description))
    elif command == "invoice-list":
        _print(service.list_invoices(
            student_id=args.student_id, status=args.status,
            kind=args.kind, overdue_only=args.overdue))
    elif command == "invoice-show":
        _print(service.get_invoice(args.invoice_id))
    elif command == "invoice-void":
        _print(service.void_invoice(args.invoice_id,
                                    reason=args.reason))
    elif command == "balance":
        if args.student_id:
            _print(service.student_balance(args.student_id))
        else:
            _print(service.outstanding_balances())
    elif command == "payment-list":
        _print(service.list_payments(
            student_id=args.student_id, invoice_id=args.invoice_id,
            enrollment_id=args.enrollment_id,
            start=args.start, end=args.end))
    elif command == "practice-add":
        _print(service.log_practice(
            args.student_id, args.minutes, practiced_on=args.date,
            instrument=args.instrument, notes=args.notes))
    elif command == "practice-list":
        _print(service.list_practice(student_id=args.student_id,
                                     start=args.start, end=args.end))
    elif command == "practice-update":
        _print(service.update_practice(args.log_id,
                                       minutes=args.minutes,
                                       notes=args.notes))
    elif command == "practice-delete":
        _print(service.delete_practice(args.log_id))
    elif command == "instrument-add":
        _print(service.add_rental_instrument(
            args.name, instrument=args.instrument, serial=args.serial,
            deposit_cents=args.deposit_cents,
            rent_cents=args.rent_cents, condition=args.condition))
    elif command == "instrument-list":
        _print(service.list_rental_instruments(status=args.status))
    elif command == "instrument-status":
        _print(service.set_rental_instrument_status(
            args.instrument_id, args.status))
    elif command == "rent":
        _print(service.rent_instrument(
            args.instrument_id, args.student_id,
            rented_on=args.rented_on, due_on=args.due_on,
            rent_cents=args.rent_cents,
            deposit_cents=args.deposit_cents,
            paid_cents=args.paid_cents, method=args.method,
            notes=args.notes))
    elif command == "rental-return":
        _print(service.return_instrument(
            args.rental_id, returned_on=args.returned_on,
            condition_in=args.condition_in,
            damage_fee_cents=args.damage_fee_cents,
            late_fee_cents=args.late_fee_cents, method=args.method,
            notes=args.notes))
    elif command == "rental-cancel":
        _print(service.cancel_rental(
            args.rental_id, cancelled_on=args.cancelled_on,
            method=args.method))
    elif command == "rental-list":
        _print(service.list_rentals(student_id=args.student_id,
                                    status=args.status,
                                    overdue_only=args.overdue))
    elif command == "product-add":
        _print(service.add_product(
            args.name, price_cents=args.price_cents, sku=args.sku,
            category=args.category, cost_cents=args.cost_cents,
            stock_qty=args.stock_qty,
            low_stock_qty=args.low_stock_qty))
    elif command == "product-list":
        _print(service.list_products(
            active_only=args.active_only,
            low_stock_only=args.low_stock))
    elif command == "product-update":
        _print(service.update_product(args.product_id, **_provided(
            args, {"name": "name", "sku": "sku",
                   "category": "category",
                   "price_cents": "price_cents",
                   "cost_cents": "cost_cents",
                   "low_stock_qty": "low_stock_qty",
                   "notes": "notes", "active": "active"})))
    elif command == "stock-adjust":
        _print(service.adjust_stock(args.product_id, args.delta,
                                    reason=args.reason))
    elif command == "sell":
        items = []
        for spec in args.items:
            if ":" in spec:
                product_id, qty = spec.split(":", 1)
            else:
                product_id, qty = spec, "1"
            items.append((int(product_id), int(qty)))
        _print(service.sell_accessories(
            items, student_id=args.student_id, sold_on=args.sold_on,
            paid_cents=args.paid_cents, method=args.method,
            notes=args.notes))
    elif command == "sale-list":
        _print(service.list_sales(student_id=args.student_id,
                                  start=args.start, end=args.end))
    elif command == "sale-show":
        _print(service.get_sale(args.sale_id))
    elif command == "report":
        name = args.name
        if name == "summary":
            _print(reports.summary())
        elif name == "payroll":
            _print(reports.teacher_payroll(
                start=args.start, end=args.end,
                teacher_id=args.teacher_id,
                include_late_cancellations=(
                    not args.exclude_late_cancellations)))
        elif name == "revenue-month":
            _print(reports.revenue_by_month(args.start, args.end))
        elif name == "revenue-instrument":
            _print(reports.revenue_by_instrument(args.start, args.end))
        elif name == "revenue-teacher":
            _print(reports.revenue_by_teacher(args.start, args.end))
        elif name == "utilization":
            _print(reports.utilization(args.start, args.end))
        elif name == "attendance":
            _print(reports.attendance_report(
                args.start, args.end, teacher_id=args.teacher_id))
        elif name == "arrears":
            _print(reports.arrears_aging())
        elif name == "inventory":
            _print(reports.inventory_report())
        elif name == "progress":
            if not args.student_id:
                raise MusicError(
                    "report progress needs --student-id.")
            _print(reports.student_progress(
                args.student_id, start=args.start, end=args.end))
        elif name == "practice-leaderboard":
            _print(reports.practice_leaderboard(args.start, args.end))
    elif command == "export-csv":
        text = io_csv.export_csv(service, args.kind)
        if args.out:
            with open(args.out, "w", encoding="utf-8",
                      newline="") as handle:
                handle.write(text)
            _print({"exported": args.kind, "path": args.out})
        else:
            sys.stdout.write(text)
    elif command == "import-csv":
        with open(args.path, encoding="utf-8-sig") as handle:
            _print(io_csv.import_csv(service, args.kind, handle.read()))
    elif command == "backup":
        with open(args.path, "w", encoding="utf-8") as handle:
            json.dump(service.backup(), handle, ensure_ascii=False)
        _print({"backup": args.path})
    elif command == "restore":
        with open(args.path, encoding="utf-8") as handle:
            _print(service.restore(json.load(handle)))
    else:  # pragma: no cover - argparse prevents this
        raise MusicError(f"Unknown command {command}")
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    store = None
    try:
        store = Store(args.db)
        service = MusicService(store)
        return _dispatch(args, service)
    except MusicError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError,
            sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
