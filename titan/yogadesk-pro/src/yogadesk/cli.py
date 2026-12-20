"""Command-line interface for YogaDesk Pro.

Every command prints JSON (except export/backup, which print CSV/JSON
text, and serve, which starts the dashboard), so the CLI composes
with scripts. Errors print ``{"error": ...}`` to stderr and exit 1.
Money arguments are integer cents.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime

from . import domain, io_csv
from .errors import YogaError
from .reports import Reports
from .services import YogaService


def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True, default=str))


def _opts(args, *names):
    return {n: getattr(args, n) for n in names
            if getattr(args, n) is not None}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="yogadesk",
        description="YogaDesk Pro - local-first yoga/pilates studio "
                    "management (SQLite, integer cents).")
    parser.add_argument("--db", default=os.environ.get(
        "YOGADESK_DB", "yogadesk.db"),
        help="SQLite database file (default: yogadesk.db)")
    parser.add_argument("--now", default=None,
                        help="override current time YYYY-MM-DDTHH:MM "
                             "(testing/automation)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="start the read-only dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    sub.add_parser("summary", help="studio summary report")
    sub.add_parser("settings", help="show settings")
    sub.add_parser("integrity", help="database integrity check")
    p = sub.add_parser("set-setting", help="update one setting")
    p.add_argument("key")
    p.add_argument("value")

    # members
    p = sub.add_parser("add-member")
    p.add_argument("name")
    for opt in ("email", "phone", "birthdate", "health-notes",
                "waiver-expires", "guardian-name", "guardian-email",
                "guardian-phone", "emergency-name", "emergency-phone",
                "joined-on", "notes"):
        p.add_argument(f"--{opt}", default="")
    p.add_argument("--level", default="beginner")
    p.add_argument("--status", default="active")
    p.add_argument("--health-flag", action="store_true")
    p.add_argument("--waiver-signed", action="store_true")
    p = sub.add_parser("list-members")
    p.add_argument("--status")
    p.add_argument("--level")
    p.add_argument("--search")
    p = sub.add_parser("show-member")
    p.add_argument("member_id", type=int)
    p = sub.add_parser("update-member")
    p.add_argument("member_id", type=int)
    for opt in ("name", "email", "phone", "birthdate", "level",
                "status", "health-notes", "waiver-expires",
                "guardian-name", "guardian-email", "guardian-phone",
                "emergency-name", "emergency-phone", "notes"):
        p.add_argument(f"--{opt}")
    p.add_argument("--health-flag", type=int, choices=(0, 1))
    p.add_argument("--waiver-signed", type=int, choices=(0, 1))
    p = sub.add_parser("member-balance")
    p.add_argument("member_id", type=int)

    # instructors
    p = sub.add_parser("add-instructor")
    p.add_argument("name")
    p.add_argument("--specialties", required=True,
                   help="comma-separated, e.g. vinyasa,yin")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--pay-per-class-cents", type=int, default=0)
    p.add_argument("--pay-percent-bps", type=int, default=0)
    p.add_argument("--notes", default="")
    p = sub.add_parser("list-instructors")
    p.add_argument("--active-only", action="store_true")
    p.add_argument("--specialty")
    p = sub.add_parser("show-instructor")
    p.add_argument("instructor_id", type=int)
    p = sub.add_parser("update-instructor")
    p.add_argument("instructor_id", type=int)
    p.add_argument("--specialties")
    p.add_argument("--pay-per-class-cents", type=int)
    p.add_argument("--pay-percent-bps", type=int)
    p.add_argument("--active", type=int, choices=(0, 1))
    p = sub.add_parser("add-certification")
    p.add_argument("instructor_id", type=int)
    p.add_argument("name")
    p.add_argument("--issued-on", default="")
    p.add_argument("--expires-on", default="")
    p = sub.add_parser("remove-certification")
    p.add_argument("cert_id", type=int)
    p = sub.add_parser("set-availability",
                       help="e.g. monday=06:00-12:00,wednesday=17:00-21:00"
                            " (empty clears)")
    p.add_argument("instructor_id", type=int)
    p.add_argument("windows", nargs="?", default="")

    # rooms
    p = sub.add_parser("add-room")
    p.add_argument("name")
    p.add_argument("capacity", type=int)
    p.add_argument("--mats", type=int, default=0)
    p.add_argument("--reformers", type=int, default=0)
    p.add_argument("--aerial-rigs", type=int, default=0)
    p.add_argument("--heated", action="store_true")
    p.add_argument("--notes", default="")
    sub.add_parser("list-rooms")
    p = sub.add_parser("update-room")
    p.add_argument("room_id", type=int)
    p.add_argument("--capacity", type=int)
    p.add_argument("--mats", type=int)
    p.add_argument("--reformers", type=int)
    p.add_argument("--aerial-rigs", type=int)
    p.add_argument("--heated", type=int, choices=(0, 1))
    p.add_argument("--active", type=int, choices=(0, 1))

    # plans & memberships
    p = sub.add_parser("add-plan")
    p.add_argument("name")
    p.add_argument("kind", help="unlimited|pack|intro|drop_in")
    p.add_argument("price_cents", type=int)
    p.add_argument("--credits", type=int, default=0)
    p.add_argument("--validity-days", type=int, default=30)
    p.add_argument("--specialty-restriction", default="")
    p.add_argument("--level-restriction", default="")
    p.add_argument("--max-freeze-days", type=int, default=0)
    p.add_argument("--description", default="")
    p = sub.add_parser("list-plans")
    p.add_argument("--active-only", action="store_true")
    p.add_argument("--kind")
    p = sub.add_parser("enroll")
    p.add_argument("member_id", type=int)
    p.add_argument("plan_id", type=int)
    p.add_argument("--starts-on")
    p = sub.add_parser("list-memberships")
    p.add_argument("--member-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("show-membership")
    p.add_argument("membership_id", type=int)
    p = sub.add_parser("freeze")
    p.add_argument("membership_id", type=int)
    p.add_argument("days", type=int)
    p = sub.add_parser("unfreeze")
    p.add_argument("membership_id", type=int)
    p = sub.add_parser("cancel-membership")
    p.add_argument("membership_id", type=int)
    p = sub.add_parser("adjust-credits")
    p.add_argument("membership_id", type=int)
    p.add_argument("delta", type=int)
    p.add_argument("--reason", default="")
    sub.add_parser("expire-memberships")
    p = sub.add_parser("credit-ledger")
    p.add_argument("--membership-id", type=int)
    p.add_argument("--member-id", type=int)

    # scheduling
    p = sub.add_parser("add-slot")
    p.add_argument("weekday", help="monday..sunday or 0..6")
    p.add_argument("start_time")
    p.add_argument("instructor_id", type=int)
    p.add_argument("room_id", type=int)
    p.add_argument("class_type")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--title", default="")
    p.add_argument("--level", default="all_levels")
    p.add_argument("--capacity", type=int)
    p.add_argument("--effective-from", default="")
    p.add_argument("--effective-to", default="")
    p = sub.add_parser("list-slots")
    p.add_argument("--active-only", action="store_true")
    p = sub.add_parser("set-slot-active")
    p.add_argument("slot_id", type=int)
    p.add_argument("active", type=int, choices=(0, 1))
    p = sub.add_parser("generate-sessions")
    p.add_argument("date_from")
    p.add_argument("date_to")
    p = sub.add_parser("add-session")
    p.add_argument("instructor_id", type=int)
    p.add_argument("room_id", type=int)
    p.add_argument("class_type")
    p.add_argument("starts_at")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--title", default="")
    p.add_argument("--level", default="all_levels")
    p.add_argument("--capacity", type=int)
    p.add_argument("--backfill", action="store_true",
                   help="historical record; excluded from payroll")
    p = sub.add_parser("list-sessions")
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p.add_argument("--class-type")
    p.add_argument("--instructor-id", type=int)
    p.add_argument("--room-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("show-session")
    p.add_argument("session_id", type=int)
    p = sub.add_parser("roster")
    p.add_argument("session_id", type=int)
    p = sub.add_parser("complete-session")
    p.add_argument("session_id", type=int)
    p = sub.add_parser("cancel-session")
    p.add_argument("session_id", type=int)
    p.add_argument("--reason", default="studio")
    p = sub.add_parser("session-capacity")
    p.add_argument("session_id", type=int)
    p.add_argument("capacity", type=int)

    # bookings
    p = sub.add_parser("book")
    p.add_argument("session_id", type=int)
    p.add_argument("member_id", type=int)
    p.add_argument("--membership-id", type=int)
    p = sub.add_parser("list-bookings")
    p.add_argument("--session-id", type=int)
    p.add_argument("--member-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("cancel-booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("--reason", default="member")
    p = sub.add_parser("attendance")
    p.add_argument("booking_id", type=int)
    p.add_argument("attendance",
                   help="present|late|absent|no_show|excused")
    p = sub.add_parser("waitlist-join")
    p.add_argument("session_id", type=int)
    p.add_argument("member_id", type=int)
    p.add_argument("--membership-id", type=int)
    p = sub.add_parser("waitlist-list")
    p.add_argument("--session-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("waitlist-cancel")
    p.add_argument("waitlist_id", type=int)
    p = sub.add_parser("waitlist-promote")
    p.add_argument("session_id", type=int)

    # private & workshops
    p = sub.add_parser("book-private")
    p.add_argument("member_id", type=int)
    p.add_argument("instructor_id", type=int)
    p.add_argument("room_id", type=int)
    p.add_argument("starts_at")
    p.add_argument("--duration-minutes", type=int, default=60)
    p.add_argument("--focus", default="")
    p.add_argument("--participants", type=int, default=1)
    p.add_argument("--price-cents", type=int, default=0)
    p = sub.add_parser("list-private")
    p.add_argument("--member-id", type=int)
    p.add_argument("--instructor-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("complete-private")
    p.add_argument("private_id", type=int)
    p = sub.add_parser("cancel-private")
    p.add_argument("private_id", type=int)
    p = sub.add_parser("add-workshop")
    p.add_argument("title")
    p.add_argument("instructor_id", type=int)
    p.add_argument("room_id", type=int)
    p.add_argument("starts_at")
    p.add_argument("--duration-minutes", type=int, default=120)
    p.add_argument("--class-type", default="hatha")
    p.add_argument("--level", default="all_levels")
    p.add_argument("--capacity", type=int)
    p.add_argument("--price-cents", type=int, default=0)
    p.add_argument("--description", default="")
    p = sub.add_parser("list-workshops")
    p.add_argument("--status")
    p = sub.add_parser("sell-tickets")
    p.add_argument("workshop_id", type=int)
    p.add_argument("quantity", type=int)
    p.add_argument("--member-id", type=int)
    p.add_argument("--buyer-name", default="")
    p = sub.add_parser("list-tickets")
    p.add_argument("workshop_id", type=int)
    p = sub.add_parser("cancel-ticket")
    p.add_argument("ticket_id", type=int)
    p.add_argument("--refund", action="store_true")
    p = sub.add_parser("workshop-status")
    p.add_argument("workshop_id", type=int)
    p.add_argument("status", help="completed|cancelled")

    # retail & rentals
    p = sub.add_parser("add-product")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("price_cents", type=int)
    p.add_argument("--category", default="other")
    p.add_argument("--stock", type=int, default=0)
    p.add_argument("--low-stock", type=int, default=0)
    p = sub.add_parser("list-products")
    p.add_argument("--active-only", action="store_true")
    p.add_argument("--low-stock-only", action="store_true")
    p = sub.add_parser("update-product")
    p.add_argument("product_id", type=int)
    p.add_argument("--price-cents", type=int)
    p.add_argument("--stock", type=int)
    p.add_argument("--low-stock", type=int)
    p.add_argument("--active", type=int, choices=(0, 1))
    p = sub.add_parser("sell", help="items like 1:2,3:1 (product:qty)")
    p.add_argument("items")
    p.add_argument("--member-id", type=int)
    p.add_argument("--buyer-name", default="")
    p = sub.add_parser("list-sales")
    p.add_argument("--member-id", type=int)
    sub.add_parser("list-props")
    p = sub.add_parser("update-prop")
    p.add_argument("kind")
    p.add_argument("--total-qty", type=int)
    p.add_argument("--deposit-cents", type=int)
    p.add_argument("--rental-cents", type=int)
    p = sub.add_parser("rent-prop")
    p.add_argument("member_id", type=int)
    p.add_argument("prop_kind")
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--due-on")
    p = sub.add_parser("list-rentals")
    p.add_argument("--member-id", type=int)
    p.add_argument("--status")
    p = sub.add_parser("return-prop")
    p.add_argument("rental_id", type=int)
    p.add_argument("--damage-fee-cents", type=int, default=0)
    p.add_argument("--damage-notes", default="")
    p.add_argument("--lost", action="store_true")

    # money
    p = sub.add_parser("add-invoice")
    p.add_argument("member_id", type=int)
    p.add_argument("subtotal_cents", type=int)
    p.add_argument("--kind", default="other")
    p.add_argument("--description", default="")
    p.add_argument("--due-on", default="")
    p.add_argument("--tax-rate-bps", type=int)
    p = sub.add_parser("list-invoices")
    p.add_argument("--member-id", type=int)
    p.add_argument("--status")
    p.add_argument("--kind")
    p = sub.add_parser("show-invoice")
    p.add_argument("invoice_id", type=int)
    p = sub.add_parser("pay")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p = sub.add_parser("refund")
    p.add_argument("invoice_id", type=int)
    p.add_argument("amount_cents", type=int)
    p.add_argument("--method", default="cash")
    p = sub.add_parser("void-invoice")
    p.add_argument("invoice_id", type=int)
    p = sub.add_parser("write-off-invoice")
    p.add_argument("invoice_id", type=int)

    # reports / data
    p = sub.add_parser("report")
    p.add_argument("name", help="summary|revenue|arrears|utilization|"
                                "attendance|payroll|instructor-load|"
                                "membership-health|retail|expiries")
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p = sub.add_parser("export")
    p.add_argument("entity")
    p.add_argument("--out")
    p = sub.add_parser("import")
    p.add_argument("entity")
    p.add_argument("path")
    p = sub.add_parser("backup")
    p.add_argument("--out")
    p = sub.add_parser("restore")
    p.add_argument("path")
    p = sub.add_parser("seed", help="load fictional demo data")
    p.add_argument("--file", default=None)
    return parser


def _parse_availability(text):
    windows = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        day, _, span = part.partition("=")
        start, _, end = span.partition("-")
        if not day or not start or not end:
            raise YogaError(
                f"Bad availability window {part!r}; use "
                "monday=06:00-12:00.")
        windows.append({"weekday": day.strip(),
                        "start_time": start.strip(),
                        "end_time": end.strip()})
    return windows


def _dispatch(svc, reports, args, now):
    cmd = args.command
    today = now.date().isoformat() if now else None
    if cmd == "summary":
        return reports.summary(today=today)
    if cmd == "settings":
        return svc.get_settings()
    if cmd == "integrity":
        return svc.store.integrity()
    if cmd == "set-setting":
        return svc.update_settings({args.key: args.value})
    if cmd == "add-member":
        fields = {k.replace("-", "_"): getattr(args, k.replace("-", "_"))
                  for k in ("email", "phone", "birthdate", "level",
                            "status", "health-notes", "waiver-expires",
                            "guardian-name", "guardian-email",
                            "guardian-phone", "emergency-name",
                            "emergency-phone", "joined-on", "notes")}
        return svc.add_member(args.name, today=today,
                              health_flag=args.health_flag,
                              waiver_signed=args.waiver_signed, **fields)
    if cmd == "list-members":
        return svc.list_members(status=args.status, level=args.level,
                                search=args.search)
    if cmd == "show-member":
        return svc.get_member(args.member_id)
    if cmd == "update-member":
        fields = _opts(args, "name", "email", "phone", "birthdate",
                       "level", "status", "health_notes",
                       "waiver_expires", "guardian_name",
                       "guardian_email", "guardian_phone",
                       "emergency_name", "emergency_phone", "notes",
                       "health_flag", "waiver_signed")
        return svc.update_member(args.member_id, today=today, **fields)
    if cmd == "member-balance":
        return svc.member_balance(args.member_id)
    if cmd == "add-instructor":
        return svc.add_instructor(
            args.name, args.specialties, email=args.email,
            phone=args.phone,
            pay_per_class_cents=args.pay_per_class_cents,
            pay_percent_bps=args.pay_percent_bps, notes=args.notes)
    if cmd == "list-instructors":
        return svc.list_instructors(active_only=args.active_only,
                                    specialty=args.specialty)
    if cmd == "show-instructor":
        return svc.get_instructor(args.instructor_id)
    if cmd == "update-instructor":
        return svc.update_instructor(
            args.instructor_id, specialties=args.specialties,
            **_opts(args, "pay_per_class_cents", "pay_percent_bps",
                    "active"))
    if cmd == "add-certification":
        return svc.add_certification(args.instructor_id, args.name,
                                     issued_on=args.issued_on,
                                     expires_on=args.expires_on)
    if cmd == "remove-certification":
        return svc.remove_certification(args.cert_id)
    if cmd == "set-availability":
        return svc.set_availability(
            args.instructor_id, _parse_availability(args.windows))
    if cmd == "add-room":
        return svc.add_room(args.name, args.capacity, mats=args.mats,
                            reformers=args.reformers,
                            aerial_rigs=args.aerial_rigs,
                            heated=args.heated, notes=args.notes)
    if cmd == "list-rooms":
        return svc.list_rooms()
    if cmd == "update-room":
        return svc.update_room(
            args.room_id, **_opts(args, "capacity", "mats", "reformers",
                                  "aerial_rigs", "heated", "active"))
    if cmd == "add-plan":
        return svc.add_plan(
            args.name, args.kind, args.price_cents,
            credits_included=args.credits,
            validity_days=args.validity_days,
            specialty_restriction=args.specialty_restriction,
            level_restriction=args.level_restriction,
            max_freeze_days=args.max_freeze_days,
            description=args.description)
    if cmd == "list-plans":
        return svc.list_plans(active_only=args.active_only, kind=args.kind)
    if cmd == "enroll":
        return svc.enroll(args.member_id, args.plan_id,
                          starts_on=args.starts_on or today)
    if cmd == "list-memberships":
        return svc.list_memberships(member_id=args.member_id,
                                    status=args.status)
    if cmd == "show-membership":
        return svc.get_membership(args.membership_id)
    if cmd == "freeze":
        return svc.freeze_membership(args.membership_id, args.days,
                                     today=today)
    if cmd == "unfreeze":
        return svc.unfreeze_membership(args.membership_id, today=today)
    if cmd == "cancel-membership":
        return svc.cancel_membership(args.membership_id, now=now)
    if cmd == "adjust-credits":
        return svc.adjust_credits(args.membership_id, args.delta,
                                  reason=args.reason)
    if cmd == "expire-memberships":
        return svc.expire_memberships(today=today)
    if cmd == "credit-ledger":
        return svc.credit_ledger(membership_id=args.membership_id,
                                 member_id=args.member_id)
    if cmd == "add-slot":
        weekday = int(args.weekday) if args.weekday.isdigit() \
            else args.weekday
        return svc.add_timetable_slot(
            weekday, args.start_time, args.instructor_id, args.room_id,
            args.class_type, duration_minutes=args.duration_minutes,
            title=args.title, level=args.level, capacity=args.capacity,
            effective_from=args.effective_from,
            effective_to=args.effective_to)
    if cmd == "list-slots":
        return svc.list_timetable_slots(active_only=args.active_only)
    if cmd == "set-slot-active":
        return svc.set_slot_active(args.slot_id, bool(args.active))
    if cmd == "generate-sessions":
        return svc.generate_sessions(args.date_from, args.date_to,
                                     now=now)
    if cmd == "add-session":
        return svc.create_session(
            args.instructor_id, args.room_id, args.class_type,
            args.starts_at, duration_minutes=args.duration_minutes,
            title=args.title, level=args.level, capacity=args.capacity,
            now=now, backfill=args.backfill)
    if cmd == "list-sessions":
        return svc.list_sessions(date_from=args.date_from,
                                 date_to=args.date_to,
                                 class_type=args.class_type,
                                 instructor_id=args.instructor_id,
                                 room_id=args.room_id, status=args.status)
    if cmd == "show-session":
        return svc.get_session(args.session_id)
    if cmd == "roster":
        return svc.class_roster(args.session_id)
    if cmd == "complete-session":
        return svc.complete_session(args.session_id, now=now)
    if cmd == "cancel-session":
        return svc.cancel_session(args.session_id, now=now,
                                  reason=args.reason)
    if cmd == "session-capacity":
        return svc.update_session_capacity(args.session_id, args.capacity,
                                           now=now)
    if cmd == "book":
        return svc.book(args.session_id, args.member_id,
                        membership_id=args.membership_id, now=now)
    if cmd == "list-bookings":
        return svc.list_bookings(session_id=args.session_id,
                                 member_id=args.member_id,
                                 status=args.status)
    if cmd == "cancel-booking":
        return svc.cancel_booking(args.booking_id, now=now,
                                  reason=args.reason)
    if cmd == "attendance":
        return svc.mark_attendance(args.booking_id, args.attendance,
                                   now=now)
    if cmd == "waitlist-join":
        return svc.join_waitlist(args.session_id, args.member_id,
                                 membership_id=args.membership_id, now=now)
    if cmd == "waitlist-list":
        return svc.list_waitlist(session_id=args.session_id,
                                 status=args.status)
    if cmd == "waitlist-cancel":
        return svc.cancel_waitlist(args.waitlist_id)
    if cmd == "waitlist-promote":
        return svc.promote_waitlist(args.session_id, now=now)
    if cmd == "book-private":
        return svc.book_private_session(
            args.member_id, args.instructor_id, args.room_id,
            args.starts_at, duration_minutes=args.duration_minutes,
            focus=args.focus, participants=args.participants,
            price_cents=args.price_cents, now=now)
    if cmd == "list-private":
        return svc.list_private_sessions(member_id=args.member_id,
                                         instructor_id=args.instructor_id,
                                         status=args.status)
    if cmd == "complete-private":
        return svc.complete_private_session(args.private_id, now=now)
    if cmd == "cancel-private":
        return svc.cancel_private_session(args.private_id, now=now)
    if cmd == "add-workshop":
        return svc.add_workshop(
            args.title, args.instructor_id, args.room_id, args.starts_at,
            duration_minutes=args.duration_minutes,
            class_type=args.class_type, level=args.level,
            capacity=args.capacity, price_cents=args.price_cents,
            description=args.description, now=now)
    if cmd == "list-workshops":
        return svc.list_workshops(status=args.status)
    if cmd == "sell-tickets":
        return svc.sell_workshop_tickets(
            args.workshop_id, args.quantity, member_id=args.member_id,
            buyer_name=args.buyer_name, sold_on=today, now=now)
    if cmd == "list-tickets":
        return svc.list_workshop_tickets(args.workshop_id)
    if cmd == "cancel-ticket":
        return svc.cancel_workshop_ticket(args.ticket_id,
                                          refund=args.refund)
    if cmd == "workshop-status":
        return svc.set_workshop_status(args.workshop_id, args.status,
                                       now=now)
    if cmd == "add-product":
        return svc.add_product(args.sku, args.name, args.price_cents,
                               category=args.category,
                               stock_qty=args.stock,
                               low_stock_qty=args.low_stock)
    if cmd == "list-products":
        return svc.list_products(active_only=args.active_only,
                                 low_stock_only=args.low_stock_only)
    if cmd == "update-product":
        fields = {}
        if args.price_cents is not None:
            fields["price_cents"] = args.price_cents
        if args.stock is not None:
            fields["stock_qty"] = args.stock
        if args.low_stock is not None:
            fields["low_stock_qty"] = args.low_stock
        if args.active is not None:
            fields["active"] = args.active
        return svc.update_product(args.product_id, **fields)
    if cmd == "sell":
        items = []
        for part in args.items.split(","):
            product_id, _, quantity = part.partition(":")
            try:
                items.append((int(product_id), int(quantity or "1")))
            except ValueError:
                raise YogaError(
                    f"Bad sale item {part!r}; use product:qty.")
        return svc.sell_products(items, member_id=args.member_id,
                                 buyer_name=args.buyer_name, sold_on=today)
    if cmd == "list-sales":
        return svc.list_sales(member_id=args.member_id)
    if cmd == "list-props":
        return svc.list_prop_types()
    if cmd == "update-prop":
        return svc.update_prop_type(args.kind, total_qty=args.total_qty,
                                    deposit_cents=args.deposit_cents,
                                    rental_cents=args.rental_cents)
    if cmd == "rent-prop":
        return svc.rent_prop(args.member_id, args.prop_kind,
                             quantity=args.quantity, rented_on=today,
                             due_on=args.due_on)
    if cmd == "list-rentals":
        return svc.list_rentals(member_id=args.member_id,
                                status=args.status)
    if cmd == "return-prop":
        return svc.return_prop(args.rental_id, returned_on=today,
                               damage_fee_cents=args.damage_fee_cents,
                               damage_notes=args.damage_notes,
                               lost=args.lost)
    if cmd == "add-invoice":
        return svc.create_invoice(
            args.member_id, args.subtotal_cents, kind=args.kind,
            description=args.description, issued_on=today,
            due_on=args.due_on, tax_rate_bps=args.tax_rate_bps)
    if cmd == "list-invoices":
        return svc.list_invoices(member_id=args.member_id,
                                 status=args.status, kind=args.kind)
    if cmd == "show-invoice":
        return svc.get_invoice(args.invoice_id)
    if cmd == "pay":
        return svc.record_payment(args.invoice_id, args.amount_cents,
                                  method=args.method, paid_on=today)
    if cmd == "refund":
        return svc.refund_payment(args.invoice_id, args.amount_cents,
                                  method=args.method, paid_on=today)
    if cmd == "void-invoice":
        return svc.void_invoice(args.invoice_id)
    if cmd == "write-off-invoice":
        return svc.write_off_invoice(args.invoice_id)
    if cmd == "report":
        name = args.name.replace("-", "_")
        ranged = {"revenue": reports.revenue,
                  "utilization": reports.utilization,
                  "attendance": reports.attendance,
                  "payroll": reports.instructor_payroll,
                  "instructor_load": reports.instructor_load,
                  "retail": reports.retail}
        if name in ranged:
            return ranged[name](date_from=args.date_from,
                                date_to=args.date_to)
        if name == "summary":
            return reports.summary(today=today)
        if name == "arrears":
            return reports.arrears(today=today)
        if name == "membership_health":
            return reports.membership_health(today=today)
        if name == "expiries":
            return reports.expiries(today=today)
        raise YogaError(f"Unknown report {args.name!r}.")
    if cmd == "export":
        text = io_csv.export_csv(svc, args.entity)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return {"exported": args.entity, "path": args.out}
        sys.stdout.write(text)
        return None
    if cmd == "import":
        with open(args.path, encoding="utf-8-sig") as fh:
            return io_csv.import_csv(svc, args.entity, fh.read())
    if cmd == "backup":
        text = io_csv.backup_json(svc)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            return {"backup": args.out}
        print(text)
        return None
    if cmd == "restore":
        with open(args.path, encoding="utf-8") as fh:
            return io_csv.restore_backup(svc, fh.read())
    if cmd == "seed":
        path = args.file or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..",
            "examples", "demo-data.json")
        with open(path, encoding="utf-8") as fh:
            return svc.seed_demo(json.load(fh))
    raise YogaError(f"Unknown command {cmd!r}.")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    now = None
    if args.now:
        try:
            # Same strict naive-local parsing as every other
            # datetime: offsets and date-only values are rejected.
            now = domain.parse_datetime(args.now, "--now")
        except YogaError as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 1
    if args.command == "serve":
        if not 0 <= args.port <= 65535:
            print(json.dumps(
                {"error": "--port must be between 0 and 65535"}),
                file=sys.stderr)
            return 1
        from .web import serve
        try:
            return serve(args.db, host=args.host, port=args.port)
        except (YogaError, sqlite3.Error, OSError) as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 1
    clock = (lambda: now) if now else None
    svc = None
    try:
        # Construction (corrupt DB, future schema) is inside the
        # same JSON error handling as dispatch: no tracebacks.
        svc = YogaService(args.db, clock=clock)
        result = _dispatch(svc, Reports(svc), args, now)
        if result is not None:
            _print(result)
        return 0
    except (YogaError, sqlite3.Error, OSError,
            json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    finally:
        if svc is not None:
            svc.close()


if __name__ == "__main__":
    raise SystemExit(main())
