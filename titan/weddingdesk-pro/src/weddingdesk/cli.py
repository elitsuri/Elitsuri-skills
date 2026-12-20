"""Command line interface for WeddingDesk Pro."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

from . import domain as d
from . import io_csv
from .errors import WeddingError
from .reports import Reports
from .services import WeddingService


def _print(value, as_json=False):
    if as_json or isinstance(value, (dict, list)):
        print(json.dumps(value, indent=2, default=str))
    else:
        print(value)


def _money_arg(text, currency=None):
    return d.parse_money(text, currency=currency)


def _currency_for(service, wedding_id=None):
    if wedding_id is not None:
        wedding = service.store.get("weddings", wedding_id)
        if wedding:
            return wedding["currency"]
    return service.settings()["currency"]


def _demo_path():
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
    return candidates[0]


def seed_demo(service, path=None, force=False):
    """Idempotent demo seed: second run is a no-op.

    Refuses to merge demo data into a database that already holds
    real records (or overwrite its settings) unless ``force``.
    """
    if service.settings().get("demo_seeded") == "1":
        return {"seeded": False, "reason": "demo already seeded"}
    existing = {table: len(service.store.all(table))
                for table in ("weddings", "vendors", "staff",
                              "inventory_items")}
    if any(existing.values()) and not force:
        raise WeddingError(
            "demo data would merge into a database that already "
            f"has records {existing}; use a fresh --db file or "
            "pass --force", "DEMO")
    with open(path or _demo_path(), encoding="utf-8") as handle:
        data = json.load(handle)
    today = service.today()
    counts = {}

    def rel(days):
        return (today + timedelta(days=days)).isoformat() \
            if days is not None else ""

    with service.store.transaction():
        if data.get("settings"):
            service.update_settings(**data["settings"])
        staff_ids = {}
        for member in data.get("staff", []):
            row = service.add_staff(**member)
            staff_ids[row["name"]] = row["id"]
        vendor_ids = {}
        for vendor in data.get("vendors", []):
            vendor = dict(vendor)
            for field in ("insurance_expires_on", "license_expires_on"):
                days = vendor.pop(field + "_in_days", None)
                if days is not None:
                    vendor[field] = rel(days)
            row = service.add_vendor(**vendor)
            vendor_ids[row["name"]] = row["id"]
        item_ids = {}
        for item in data.get("inventory", []):
            row = service.add_item(**item)
            item_ids[row["sku"]] = row["id"]
        counts["staff"] = len(staff_ids)
        counts["vendors"] = len(vendor_ids)
        counts["inventory"] = len(item_ids)
        wedding_count = guest_count = 0
        for spec in data.get("weddings", []):
            spec = dict(spec)
            bookings = spec.pop("vendor_bookings", [])
            budget = spec.pop("budget", [])
            tables = spec.pop("tables", [])
            guests = spec.pop("guests", [])
            timeline = spec.pop("timeline", [])
            assignments = spec.pop("assignments", [])
            reservations = spec.pop("reservations", [])
            checklist = spec.pop("checklist", False)
            schedule = spec.pop("payment_schedule", False)
            pay_deposit = spec.pop("pay_client_deposit", False)
            pay_vendor_deposits = spec.pop("pay_vendor_deposits", False)
            complete_past = spec.pop("complete_past_tasks", False)
            days = spec.pop("wedding_in_days", None)
            if days is not None:
                spec["wedding_date"] = rel(days)
            wedding = service.add_wedding(**spec)
            wedding_count += 1
            wid = wedding["id"]
            booking_ids = {}
            for booking in bookings:
                booking = dict(booking)
                vendor_name = booking.pop("vendor")
                for field in ("deposit_due_on", "balance_due_on"):
                    offset = booking.pop(field + "_in_days", None)
                    if offset is not None:
                        booking[field] = rel(offset)
                row = service.book_vendor(
                    wid, vendor_ids[vendor_name], **booking)
                booking_ids[vendor_name] = row["id"]
            for line in budget:
                service.add_budget_line(wid, **line)
            table_ids = {}
            for table in tables:
                row = service.add_table(wid, **table)
                table_ids[row["name"]] = row["id"]
            for guest in guests:
                guest = dict(guest)
                table_name = guest.pop("table", None)
                service.add_guest(
                    wid, table_id=table_ids.get(table_name), **guest)
                guest_count += 1
            if checklist:
                service.apply_checklist(wid)
                if complete_past:
                    for task in service.list_tasks(wid):
                        if task["due_on"] and task["due_on"] < \
                                today.isoformat():
                            service.update_task(task["id"],
                                                status="done")
            wedding_day = d.parse_date(wedding["wedding_date"],
                                       required=False)
            for event in timeline:
                event = dict(event)
                vendor_name = event.pop("vendor", None)
                start_time = event.pop("start_time", "12:00")
                duration = event.pop("duration_minutes", 30)
                if wedding_day:
                    start = (f"{wedding_day.isoformat()}T{start_time}:00"
                             "+00:00")
                    end_dt = d.parse_timestamp(start) + timedelta(
                        minutes=duration)
                    service.add_timeline_event(
                        wid, starts_at=start,
                        ends_at=end_dt.isoformat(),
                        vendor_booking_id=booking_ids.get(vendor_name),
                        **event)
            for assignment in assignments:
                assignment = dict(assignment)
                name = assignment.pop("staff")
                service.assign_staff(wid, staff_ids[name], **assignment)
            for reservation in reservations:
                reservation = dict(reservation)
                sku = reservation.pop("sku")
                service.reserve_item(wid, item_ids[sku], **reservation)
            if pay_vendor_deposits:
                for payment in service.list_payments(wid, "vendor"):
                    if payment["label"] == "deposit":
                        # Paid on its due date, not before it.
                        service.record_payment(
                            payment["id"],
                            paid_on=payment["due_on"] or None)
            if schedule:
                created = service.client_payment_schedule(wid)
                if pay_deposit:
                    for payment in created:
                        if payment["label"] == "deposit":
                            service.record_payment(payment["id"])
        counts["weddings"] = wedding_count
        counts["guests"] = guest_count
        # Internal flag: not a user-settable setting.
        service.store.set_setting("demo_seeded", "1")
    return {"seeded": True, "counts": counts}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="weddingdesk",
        description="WeddingDesk Pro - local-first wedding planning "
                    "studio management. Money arguments are decimal "
                    "amounts like 1250.00.")
    parser.add_argument("--db", default=os.environ.get(
        "WEDDINGDESK_DB", "weddingdesk.db"),
        help="SQLite database file (default weddingdesk.db)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON output")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        parser = sub.add_parser(name, help=help_text)
        parser.add_argument("--json", action="store_true",
                            default=argparse.SUPPRESS,
                            help="print JSON output (the default)")
        return parser

    p = cmd("demo", "seed realistic demo data (idempotent; "
            "refuses a non-empty database without --force)")
    p.add_argument("--file", default=None)
    p.add_argument("--force", action="store_true")
    p = cmd("serve", "start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8768)
    p.add_argument("--open", action="store_true", dest="open_browser")
    cmd("settings", "show settings")
    p = cmd("set", "update a setting, e.g. set currency=EUR")
    p.add_argument("pairs", nargs="+")

    p = cmd("wedding-add", "add a couple / wedding")
    p.add_argument("partner1")
    p.add_argument("--partner2", default="")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--date", default="", dest="wedding_date")
    p.add_argument("--venue", default="", dest="venue_name")
    p.add_argument("--venue-capacity", type=int, default=None)
    p.add_argument("--guests", type=int, default=0, dest="guest_estimate")
    p.add_argument("--package", default="full", dest="package_tier",
                   choices=d.PACKAGE_TIERS)
    p.add_argument("--price", default="0")
    p.add_argument("--currency", default=None)
    p.add_argument("--status", default="lead", choices=d.WEDDING_STATUSES)
    p.add_argument("--source", default="other", choices=d.LEAD_SOURCES)
    p.add_argument("--contingency", type=int, default=None,
                   dest="contingency_percent")
    p.add_argument("--notes", default="")
    p = cmd("wedding-list", "list weddings")
    p.add_argument("--status", default=None, choices=d.WEDDING_STATUSES)
    p.add_argument("--include-inactive", action="store_true")
    p = cmd("wedding-show", "show one wedding with summaries")
    p.add_argument("wedding_id", type=int)
    p = cmd("wedding-status", "move a wedding through the pipeline")
    p.add_argument("wedding_id", type=int)
    p.add_argument("status", choices=d.WEDDING_STATUSES)
    p = cmd("wedding-cancel", "cancel with policy refund")
    p.add_argument("wedding_id", type=int)
    p.add_argument("--on", default=None, dest="cancelled_on")

    p = cmd("vendor-add", "add a vendor")
    p.add_argument("name")
    p.add_argument("--category", default="other",
                   choices=d.VENDOR_CATEGORIES)
    p.add_argument("--contact", default="", dest="contact_name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--rating", type=int, default=0)
    p.add_argument("--insurance-expires", default="",
                   dest="insurance_expires_on")
    p.add_argument("--license-expires", default="",
                   dest="license_expires_on")
    p.add_argument("--notes", default="")
    p = cmd("vendor-list", "list vendors")
    p.add_argument("--category", default=None,
                   choices=d.VENDOR_CATEGORIES)
    p.add_argument("--include-inactive", action="store_true")
    cmd("vendor-warnings", "insurance/license expiry warnings")
    p = cmd("vendor-book", "book a vendor for a wedding")
    p.add_argument("wedding_id", type=int)
    p.add_argument("vendor_id", type=int)
    p.add_argument("--status", default="inquiry",
                   dest="contract_status", choices=d.CONTRACT_STATUSES)
    p.add_argument("--total", default="0")
    p.add_argument("--deposit", default="0")
    p.add_argument("--deposit-due", default="", dest="deposit_due_on")
    p.add_argument("--balance-due", default="", dest="balance_due_on")
    p.add_argument("--arrival", default="", dest="arrival_time")
    p.add_argument("--notes", default="")
    p.add_argument("--allow-double-book", action="store_true",
                   help="contract even if the vendor is already "
                        "contracted that date")
    p = cmd("vendor-bookings", "list vendor bookings")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")

    p = cmd("budget-add", "add a budget line")
    p.add_argument("wedding_id", type=int)
    p.add_argument("--category", default="misc",
                   choices=d.BUDGET_CATEGORIES)
    p.add_argument("--description", default="")
    p.add_argument("--planned", default="0")
    p.add_argument("--actual", default="0")
    p.add_argument("--vat-bps", type=int, default=None)
    p.add_argument("--notes", default="")
    p = cmd("budget-list", "list budget lines")
    p.add_argument("wedding_id", type=int)
    p = cmd("budget-summary", "planned vs actual, per-guest, alerts")
    p.add_argument("wedding_id", type=int)

    p = cmd("table-add", "add a seating table")
    p.add_argument("wedding_id", type=int)
    p.add_argument("name")
    p.add_argument("--capacity", type=int, default=10)
    p = cmd("table-list", "list tables with seats left")
    p.add_argument("wedding_id", type=int)
    p = cmd("guest-add", "add a guest / household party")
    p.add_argument("wedding_id", type=int)
    p.add_argument("name")
    p.add_argument("--household", default="")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--side", default="both", choices=d.GUEST_SIDES)
    p.add_argument("--rsvp", default="invited", dest="rsvp_status",
                   choices=d.RSVP_STATUSES)
    p.add_argument("--plus-one", action="store_true")
    p.add_argument("--plus-one-name", default="")
    p.add_argument("--meal", default="",
                   choices=[m for m in d.MEAL_CHOICES if m] + [""])
    p.add_argument("--dietary", default="")
    p.add_argument("--allergies", default="")
    p.add_argument("--table", type=int, default=None, dest="table_id")
    p.add_argument("--notes", default="")
    p = cmd("guest-list", "list guests")
    p.add_argument("wedding_id", type=int)
    p.add_argument("--rsvp", default=None, dest="rsvp_status",
                   choices=d.RSVP_STATUSES)
    p = cmd("guest-rsvp", "set RSVP status / meal / plus-one")
    p.add_argument("guest_id", type=int)
    p.add_argument("status", choices=d.RSVP_STATUSES)
    p.add_argument("--meal", default=None)
    plus = p.add_mutually_exclusive_group()
    plus.add_argument("--plus-one", action="store_true",
                      default=None)
    plus.add_argument("--no-plus-one", action="store_false",
                      dest="plus_one")
    p.add_argument("--plus-one-name", default=None)
    p = cmd("guest-seat", "seat a guest (capacity enforced)")
    p.add_argument("guest_id", type=int)
    p.add_argument("table_id", type=int, nargs="?", default=None)
    p = cmd("guest-checkin", "check a guest in on the day")
    p.add_argument("guest_id", type=int)
    p.add_argument("--undo", action="store_true")
    p = cmd("rsvp-summary", "RSVP counts, meals, response rate")
    p.add_argument("wedding_id", type=int)
    p = cmd("seating", "seating chart")
    p.add_argument("wedding_id", type=int)

    p = cmd("task-add", "add a planning task")
    p.add_argument("wedding_id", type=int)
    p.add_argument("title")
    p.add_argument("--owner", default="")
    p.add_argument("--due", default="", dest="due_on")
    p.add_argument("--status", default="open", choices=d.TASK_STATUSES)
    p.add_argument("--notes", default="")
    p = cmd("checklist", "apply the months-before checklist template")
    p.add_argument("wedding_id", type=int)
    p = cmd("task-list", "list tasks")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")
    p.add_argument("--status", default=None, choices=d.TASK_STATUSES)
    p = cmd("task-done", "mark a task done")
    p.add_argument("task_id", type=int)
    cmd("tasks-overdue", "overdue tasks across weddings")
    p = cmd("timeline-add", "add a day-of timeline event")
    p.add_argument("wedding_id", type=int)
    p.add_argument("title")
    p.add_argument("starts_at", help="ISO timestamp, e.g. "
                   "2027-06-12T16:00:00+00:00")
    p.add_argument("--ends", default="", dest="ends_at")
    p.add_argument("--kind", default="other", choices=d.TIMELINE_KINDS)
    p.add_argument("--vendor-booking", type=int, default=None,
                   dest="vendor_booking_id")
    p.add_argument("--location", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--allow-off-date", action="store_true",
                   help="allow an event far from the wedding date")
    p = cmd("run-sheet", "day-of run sheet with overlap warnings")
    p.add_argument("wedding_id", type=int)

    p = cmd("payment-schedule", "client deposit/installments/final")
    p.add_argument("wedding_id", type=int)
    p.add_argument("--deposit-percent", type=int, default=None)
    p.add_argument("--installments", type=int, default=2)
    p.add_argument("--deposit-due", default="", dest="deposit_due_on")
    p.add_argument("--final-days-before", type=int, default=14,
                   dest="final_due_days_before")
    p.add_argument("--replace-unpaid", action="store_true",
                   help="discard existing unpaid client payments "
                        "and schedule afresh")
    p = cmd("payment-add", "add a client or vendor payment")
    p.add_argument("wedding_id", type=int)
    p.add_argument("amount")
    p.add_argument("--kind", default="client", choices=d.PAYMENT_KINDS)
    p.add_argument("--label", default="installment",
                   choices=d.PAYMENT_LABELS)
    p.add_argument("--due", default="", dest="due_on")
    p.add_argument("--vendor-booking", type=int, default=None,
                   dest="vendor_booking_id")
    p.add_argument("--method", default="bank-transfer",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--notes", default="")
    p = cmd("payment-record", "mark a payment paid (receipt)")
    p.add_argument("payment_id", type=int)
    p.add_argument("--on", default=None, dest="paid_on")
    p.add_argument("--method", default=None, choices=d.PAYMENT_METHODS)
    p = cmd("payment-list", "list payments")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")
    p.add_argument("--kind", default=None, choices=d.PAYMENT_KINDS)
    p.add_argument("--unpaid", action="store_true")
    cmd("payments-overdue", "overdue payments")
    p = cmd("refund-add", "record a manual refund")
    p.add_argument("wedding_id", type=int)
    p.add_argument("amount")
    p.add_argument("--reason", default="")
    p.add_argument("--method", default="bank-transfer",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--on", default=None, dest="paid_on")
    p.add_argument("--override", action="store_true",
                   help="allow a refund on a cancelled/completed "
                        "wedding")
    p = cmd("invoice-create", "create a VAT invoice with sequential "
            "number; lines as 'Description|qty|unit' separated by ';'")
    p.add_argument("wedding_id", type=int)
    p.add_argument("lines")
    p.add_argument("--vat-bps", type=int, default=None)
    p.add_argument("--issued", default=None, dest="issued_on")
    p.add_argument("--due", default=None, dest="due_on")
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")
    p.add_argument("--status", default=None, choices=d.INVOICE_STATUSES)
    p = cmd("invoice-show", "show an invoice with lines")
    p.add_argument("invoice_id", type=int)
    p = cmd("invoice-status", "set invoice status")
    p.add_argument("invoice_id", type=int)
    p.add_argument("status", choices=d.INVOICE_STATUSES)
    p.add_argument("--no-record-payment", action="store_true",
                   help="marking paid does not record a linked "
                        "client payment")
    p.add_argument("--paid-on", default=None)

    p = cmd("staff-add", "add a planner/coordinator")
    p.add_argument("name")
    p.add_argument("--role", default="coordinator", choices=d.STAFF_ROLES)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--hourly", default="0")
    p.add_argument("--commission-bps", type=int, default=0)
    p = cmd("staff-list", "list staff")
    p.add_argument("--include-inactive", action="store_true")
    p = cmd("staff-assign", "assign staff to a wedding / day-of shift")
    p.add_argument("wedding_id", type=int)
    p.add_argument("staff_id", type=int)
    p.add_argument("--role", default=None, choices=d.STAFF_ROLES)
    p.add_argument("--shift-start", default="", dest="shift_starts_at")
    p.add_argument("--shift-end", default="", dest="shift_ends_at")
    p.add_argument("--hours", default="0",
                   help="hours as decimal, e.g. 8.5")
    p = cmd("assignments", "list assignments with pay")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")
    cmd("payroll", "hours, hourly pay and commission per staff member")

    p = cmd("item-add", "add a decor/rental inventory item")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("--category", default="decor",
                   choices=d.INVENTORY_CATEGORIES)
    p.add_argument("--quantity", type=int, default=0)
    p.add_argument("--replacement", default="0")
    p = cmd("item-list", "list inventory")
    p.add_argument("--include-inactive", action="store_true")
    p = cmd("item-reserve", "reserve items for a wedding date")
    p.add_argument("wedding_id", type=int)
    p.add_argument("item_id", type=int)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--on", default="", dest="reserved_on")
    p = cmd("item-return", "return items; damage/loss fees apply")
    p.add_argument("reservation_id", type=int)
    p.add_argument("--returned", type=int, default=None,
                   dest="returned_qty")
    p.add_argument("--damaged", type=int, default=0, dest="damaged_qty")
    p.add_argument("--lost", type=int, default=0, dest="lost_qty")
    p = cmd("reservations", "list reservations")
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")

    p = cmd("report", "reports: summary, upcoming, budget, "
            "vendor-due, revenue-month, revenue-package, conversion, "
            "overdue")
    p.add_argument("name", choices=("summary", "upcoming", "budget",
                                    "vendor-due", "revenue-month",
                                    "revenue-package", "conversion",
                                    "overdue"))
    p.add_argument("--wedding", type=int, default=None, dest="wedding_id")
    p.add_argument("--days", type=int, default=90)

    for name, help_text in (
            ("export-guests", "export guests CSV"),
            ("export-budget", "export budget CSV"),
            ("export-payments", "export payments CSV")):
        p = cmd(name, help_text)
        p.add_argument("wedding_id", type=int)
        p.add_argument("--out", default=None)
    p = cmd("export-vendors", "export vendors CSV")
    p.add_argument("--out", default=None)
    for name, help_text in (
            ("import-guests", "import guests CSV"),
            ("import-budget", "import budget CSV"),
            ("import-payments", "import payments CSV")):
        p = cmd(name, help_text)
        p.add_argument("wedding_id", type=int)
        p.add_argument("file")
        p.add_argument("--skip-duplicates", action="store_true")
    p = cmd("import-vendors", "import vendors CSV")
    p.add_argument("file")
    p.add_argument("--skip-duplicates", action="store_true")
    p = cmd("backup", "write a JSON backup")
    p.add_argument("--out", default=None)
    p = cmd("restore", "restore a JSON backup (validated, atomic; "
            "replaces all data)")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true",
                   help="confirm restoring an empty backup over "
                        "live data")

    # -- edit / delete / deactivate (M8): fix typos without SQL --
    p = cmd("wedding-edit", "edit a wedding")
    p.add_argument("wedding_id", type=int)
    p.add_argument("--partner1", default=None, dest="partner1_name")
    p.add_argument("--partner2", default=None, dest="partner2_name")
    p.add_argument("--email", default=None)
    p.add_argument("--phone", default=None)
    p.add_argument("--date", default=None, dest="wedding_date")
    p.add_argument("--venue", default=None, dest="venue_name")
    p.add_argument("--venue-capacity", type=int, default=None)
    p.add_argument("--guests", type=int, default=None,
                   dest="guest_estimate")
    p.add_argument("--package", default=None, dest="package_tier",
                   choices=d.PACKAGE_TIERS)
    p.add_argument("--price", default=None)
    p.add_argument("--currency", default=None)
    p.add_argument("--source", default=None, choices=d.LEAD_SOURCES)
    p.add_argument("--contingency", type=int, default=None,
                   dest="contingency_percent")
    p.add_argument("--notes", default=None)
    p = cmd("wedding-delete", "delete a wedding and all its data")
    p.add_argument("wedding_id", type=int)

    p = cmd("vendor-edit", "edit a vendor")
    p.add_argument("vendor_id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--category", default=None,
                   choices=d.VENDOR_CATEGORIES)
    p.add_argument("--contact", default=None, dest="contact_name")
    p.add_argument("--email", default=None)
    p.add_argument("--phone", default=None)
    p.add_argument("--rating", type=int, default=None)
    p.add_argument("--insurance-expires", default=None,
                   dest="insurance_expires_on")
    p.add_argument("--license-expires", default=None,
                   dest="license_expires_on")
    p.add_argument("--notes", default=None)
    act = p.add_mutually_exclusive_group()
    act.add_argument("--activate", action="store_const", const=True,
                     dest="active", default=None)
    act.add_argument("--deactivate", action="store_const",
                     const=False, dest="active")
    p = cmd("vendor-deactivate", "deactivate a vendor")
    p.add_argument("vendor_id", type=int)
    p = cmd("vendor-delete", "delete a vendor with no bookings")
    p.add_argument("vendor_id", type=int)

    p = cmd("booking-edit", "edit a vendor booking (syncs unpaid "
            "vendor payments)")
    p.add_argument("booking_id", type=int)
    p.add_argument("--status", default=None, dest="contract_status",
                   choices=d.CONTRACT_STATUSES)
    p.add_argument("--total", default=None)
    p.add_argument("--deposit", default=None)
    p.add_argument("--deposit-due", default=None,
                   dest="deposit_due_on")
    p.add_argument("--balance-due", default=None,
                   dest="balance_due_on")
    p.add_argument("--arrival", default=None, dest="arrival_time")
    p.add_argument("--notes", default=None)
    p = cmd("booking-delete", "delete a vendor booking with no "
            "paid payments")
    p.add_argument("booking_id", type=int)

    p = cmd("budget-edit", "edit a budget line")
    p.add_argument("line_id", type=int)
    p.add_argument("--category", default=None,
                   choices=d.BUDGET_CATEGORIES)
    p.add_argument("--description", default=None)
    p.add_argument("--planned", default=None)
    p.add_argument("--actual", default=None)
    p.add_argument("--vat-bps", type=int, default=None)
    p.add_argument("--notes", default=None)
    p = cmd("budget-delete", "delete a budget line")
    p.add_argument("line_id", type=int)

    p = cmd("table-edit", "edit a seating table")
    p.add_argument("table_id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--capacity", type=int, default=None)
    p.add_argument("--notes", default=None)
    p = cmd("table-delete", "delete a table (guests are unseated)")
    p.add_argument("table_id", type=int)

    p = cmd("guest-edit", "edit a guest")
    p.add_argument("guest_id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--household", default=None)
    p.add_argument("--email", default=None)
    p.add_argument("--phone", default=None)
    p.add_argument("--side", default=None, choices=d.GUEST_SIDES)
    p.add_argument("--rsvp", default=None, dest="rsvp_status",
                   choices=d.RSVP_STATUSES)
    plus = p.add_mutually_exclusive_group()
    plus.add_argument("--plus-one", action="store_true", default=None)
    plus.add_argument("--no-plus-one", action="store_false",
                      dest="plus_one")
    p.add_argument("--plus-one-name", default=None)
    p.add_argument("--meal", default=None)
    p.add_argument("--dietary", default=None)
    p.add_argument("--allergies", default=None)
    p.add_argument("--notes", default=None)
    p = cmd("guest-delete", "delete a guest")
    p.add_argument("guest_id", type=int)

    p = cmd("task-edit", "edit a task")
    p.add_argument("task_id", type=int)
    p.add_argument("--title", default=None)
    p.add_argument("--owner", default=None)
    p.add_argument("--due", default=None, dest="due_on")
    p.add_argument("--status", default=None, choices=d.TASK_STATUSES)
    p.add_argument("--notes", default=None)
    p = cmd("task-delete", "delete a task")
    p.add_argument("task_id", type=int)

    p = cmd("timeline-delete", "delete a timeline event")
    p.add_argument("event_id", type=int)

    p = cmd("payment-edit", "edit an unpaid payment")
    p.add_argument("payment_id", type=int)
    p.add_argument("--amount", default=None)
    p.add_argument("--due", default=None, dest="due_on")
    p.add_argument("--method", default=None,
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--label", default=None, choices=d.PAYMENT_LABELS)
    p.add_argument("--notes", default=None)
    p = cmd("payment-delete", "delete an unpaid payment")
    p.add_argument("payment_id", type=int)

    p = cmd("staff-edit", "edit a staff member")
    p.add_argument("staff_id", type=int)
    p.add_argument("--name", default=None)
    p.add_argument("--role", default=None, choices=d.STAFF_ROLES)
    p.add_argument("--email", default=None)
    p.add_argument("--phone", default=None)
    p.add_argument("--hourly", default=None)
    p.add_argument("--commission-bps", type=int, default=None)
    p.add_argument("--notes", default=None)
    act = p.add_mutually_exclusive_group()
    act.add_argument("--activate", action="store_const", const=True,
                     dest="active", default=None)
    act.add_argument("--deactivate", action="store_const",
                     const=False, dest="active")
    p = cmd("staff-deactivate", "deactivate a staff member")
    p.add_argument("staff_id", type=int)
    p = cmd("staff-delete", "delete a staff member with no "
            "assignments")
    p.add_argument("staff_id", type=int)
    p = cmd("assignment-delete", "delete a staff assignment")
    p.add_argument("assignment_id", type=int)

    p = cmd("item-edit", "edit an inventory item")
    p.add_argument("item_id", type=int)
    p.add_argument("--sku", default=None)
    p.add_argument("--name", default=None)
    p.add_argument("--category", default=None,
                   choices=d.INVENTORY_CATEGORIES)
    p.add_argument("--quantity", type=int, default=None)
    p.add_argument("--replacement", default=None)
    p.add_argument("--notes", default=None)
    act = p.add_mutually_exclusive_group()
    act.add_argument("--activate", action="store_const", const=True,
                     dest="active", default=None)
    act.add_argument("--deactivate", action="store_const",
                     const=False, dest="active")
    p = cmd("item-deactivate", "deactivate an inventory item")
    p.add_argument("item_id", type=int)
    p = cmd("item-delete", "delete an item with no reservations")
    p.add_argument("item_id", type=int)
    p = cmd("reservation-cancel", "cancel a reservation")
    p.add_argument("reservation_id", type=int)
    p = cmd("reservation-delete", "delete a reservation")
    p.add_argument("reservation_id", type=int)
    return parser


def _write_out(text, out):
    if out:
        with open(out, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        return {"written": out, "bytes": len(text.encode("utf-8"))}
    sys.stdout.write(text)
    return None


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def run(args, service):
    reports = Reports(service)
    command = args.command
    if command == "demo":
        return seed_demo(service, args.file, force=args.force)
    if command == "serve":
        from .web import serve
        serve(service, args.host, args.port, args.open_browser)
        return None
    if command == "settings":
        return service.settings()
    if command == "set":
        pairs = {}
        for pair in args.pairs:
            if "=" not in pair:
                raise WeddingError(f"expected key=value: {pair}",
                                   "SETTING")
            key, value = pair.split("=", 1)
            pairs[key.strip()] = value.strip()
        return service.update_settings(**pairs)
    if command == "wedding-add":
        return service.add_wedding(
            args.partner1, partner2_name=args.partner2, email=args.email,
            phone=args.phone, wedding_date=args.wedding_date,
            venue_name=args.venue_name,
            venue_capacity=args.venue_capacity,
            guest_estimate=args.guest_estimate,
            package_tier=args.package_tier,
            package_price_cents=_money_arg(
                args.price,
                args.currency or service.settings()["currency"]),
            currency=args.currency, status=args.status,
            source=args.source,
            contingency_percent=args.contingency_percent,
            notes=args.notes)
    if command == "wedding-list":
        return service.list_weddings(
            status=args.status,
            include_inactive=args.include_inactive)
    if command == "wedding-show":
        wedding = service.get_wedding(args.wedding_id)
        return {"wedding": wedding,
                "budget": service.budget_summary(args.wedding_id),
                "rsvp": service.rsvp_summary(args.wedding_id),
                "payments": service.payment_totals(args.wedding_id),
                "vendor_bookings": service.list_vendor_bookings(
                    args.wedding_id)}
    if command == "wedding-status":
        return service.set_wedding_status(args.wedding_id, args.status)
    if command == "wedding-cancel":
        return service.cancel_wedding(args.wedding_id, args.cancelled_on)
    if command == "vendor-add":
        return service.add_vendor(
            args.name, category=args.category,
            contact_name=args.contact_name, email=args.email,
            phone=args.phone, rating=args.rating,
            insurance_expires_on=args.insurance_expires_on,
            license_expires_on=args.license_expires_on, notes=args.notes)
    if command == "vendor-list":
        return service.list_vendors(
            category=args.category,
            include_inactive=args.include_inactive)
    if command == "vendor-warnings":
        return service.vendor_warnings()
    if command == "vendor-book":
        currency = _currency_for(service, args.wedding_id)
        return service.book_vendor(
            args.wedding_id, args.vendor_id,
            contract_status=args.contract_status,
            total_cents=_money_arg(args.total, currency),
            deposit_cents=_money_arg(args.deposit, currency),
            deposit_due_on=args.deposit_due_on,
            balance_due_on=args.balance_due_on,
            arrival_time=args.arrival_time, notes=args.notes,
            allow_double_book=args.allow_double_book)
    if command == "vendor-bookings":
        return service.list_vendor_bookings(args.wedding_id)
    if command == "budget-add":
        currency = _currency_for(service, args.wedding_id)
        return service.add_budget_line(
            args.wedding_id, category=args.category,
            description=args.description,
            planned_cents=_money_arg(args.planned, currency),
            actual_cents=_money_arg(args.actual, currency),
            vat_bps=args.vat_bps, notes=args.notes)
    if command == "budget-list":
        return service.list_budget_lines(args.wedding_id)
    if command == "budget-summary":
        return service.budget_summary(args.wedding_id)
    if command == "table-add":
        return service.add_table(args.wedding_id, args.name,
                                 args.capacity)
    if command == "table-list":
        return service.list_tables(args.wedding_id)
    if command == "guest-add":
        return service.add_guest(
            args.wedding_id, args.name, household=args.household,
            email=args.email, phone=args.phone, side=args.side,
            rsvp_status=args.rsvp_status, plus_one=args.plus_one,
            plus_one_name=args.plus_one_name, meal=args.meal,
            dietary=args.dietary, allergies=args.allergies,
            table_id=args.table_id, notes=args.notes)
    if command == "guest-list":
        return service.list_guests(args.wedding_id, args.rsvp_status)
    if command == "guest-rsvp":
        changes = {"rsvp_status": args.status}
        if args.meal is not None:
            changes["meal"] = args.meal
        if args.plus_one is not None:
            changes["plus_one"] = args.plus_one
        if args.plus_one_name is not None:
            changes["plus_one_name"] = args.plus_one_name
        return service.update_guest(args.guest_id, **changes)
    if command == "guest-seat":
        return service.seat_guest(args.guest_id, args.table_id)
    if command == "guest-checkin":
        return service.check_in_guest(args.guest_id,
                                      checked=not args.undo)
    if command == "rsvp-summary":
        return service.rsvp_summary(args.wedding_id)
    if command == "seating":
        return service.seating_chart(args.wedding_id)
    if command == "task-add":
        return service.add_task(args.wedding_id, args.title,
                                owner=args.owner, due_on=args.due_on,
                                status=args.status, notes=args.notes)
    if command == "checklist":
        return service.apply_checklist(args.wedding_id)
    if command == "task-list":
        return service.list_tasks(args.wedding_id, args.status)
    if command == "task-done":
        return service.update_task(args.task_id, status="done")
    if command == "tasks-overdue":
        return service.overdue_tasks()
    if command == "timeline-add":
        return service.add_timeline_event(
            args.wedding_id, args.title, args.starts_at,
            ends_at=args.ends_at, kind=args.kind,
            vendor_booking_id=args.vendor_booking_id,
            location=args.location, notes=args.notes,
            allow_off_date=args.allow_off_date)
    if command == "run-sheet":
        return service.run_sheet(args.wedding_id)
    if command == "payment-schedule":
        return service.client_payment_schedule(
            args.wedding_id, deposit_percent=args.deposit_percent,
            installments=args.installments,
            deposit_due_on=args.deposit_due_on,
            final_due_days_before=args.final_due_days_before,
            replace_unpaid=args.replace_unpaid)
    if command == "payment-add":
        return service.add_payment(
            args.wedding_id, kind=args.kind, label=args.label,
            amount_cents=_money_arg(
                args.amount, _currency_for(service, args.wedding_id)),
            due_on=args.due_on,
            vendor_booking_id=args.vendor_booking_id,
            method=args.method, notes=args.notes)
    if command == "payment-record":
        return service.record_payment(args.payment_id, args.paid_on,
                                      args.method)
    if command == "payment-list":
        return service.list_payments(args.wedding_id, args.kind,
                                     unpaid_only=args.unpaid)
    if command == "payments-overdue":
        return service.overdue_payments()
    if command == "refund-add":
        return service.add_refund(
            args.wedding_id,
            _money_arg(args.amount,
                       _currency_for(service, args.wedding_id)),
            reason=args.reason, method=args.method,
            paid_on=args.paid_on,
            allow_after_cancellation=args.override)
    if command == "invoice-create":
        lines = []
        for chunk in args.lines.split(";"):
            parts = [p.strip() for p in chunk.split("|")]
            if len(parts) != 3:
                raise WeddingError(
                    "invoice lines look like 'Description|qty|unit'",
                    "INVOICE")
            try:
                quantity = int(parts[1])
            except ValueError:
                raise WeddingError(
                    f"invoice line quantity must be an integer: "
                    f"{parts[1]!r}", "INVOICE") from None
            line = {"description": parts[0],
                    "quantity": quantity,
                    "unit_cents": _money_arg(
                        parts[2],
                        _currency_for(service, args.wedding_id))}
            if args.vat_bps is not None:
                line["vat_bps"] = args.vat_bps
            lines.append(line)
        return service.create_invoice(args.wedding_id, lines,
                                      issued_on=args.issued_on,
                                      due_on=args.due_on)
    if command == "invoice-list":
        return service.list_invoices(args.wedding_id, args.status)
    if command == "invoice-show":
        return service.get_invoice(args.invoice_id)
    if command == "invoice-status":
        return service.set_invoice_status(
            args.invoice_id, args.status,
            record_payment=not args.no_record_payment,
            paid_on=args.paid_on)
    if command == "staff-add":
        return service.add_staff(
            args.name, role=args.role, email=args.email,
            phone=args.phone,
            hourly_rate_cents=_money_arg(
                args.hourly, service.settings()["currency"]),
            commission_bps=args.commission_bps)
    if command == "staff-list":
        return service.list_staff(
            include_inactive=args.include_inactive)
    if command == "staff-assign":
        return service.assign_staff(
            args.wedding_id, args.staff_id, role=args.role,
            shift_starts_at=args.shift_starts_at,
            shift_ends_at=args.shift_ends_at,
            hours_x100=d.parse_money(args.hours, "hours"))
    if command == "assignments":
        return service.list_assignments(args.wedding_id)
    if command == "payroll":
        return service.payroll()
    if command == "item-add":
        return service.add_item(
            args.sku, args.name, category=args.category,
            quantity=args.quantity,
            replacement_cents=_money_arg(
                args.replacement, service.settings()["currency"]))
    if command == "item-list":
        return service.list_items(
            include_inactive=args.include_inactive)
    if command == "item-reserve":
        return service.reserve_item(args.wedding_id, args.item_id,
                                    quantity=args.quantity,
                                    reserved_on=args.reserved_on)
    if command == "item-return":
        return service.return_item(
            args.reservation_id, returned_qty=args.returned_qty,
            damaged_qty=args.damaged_qty, lost_qty=args.lost_qty)
    if command == "reservations":
        return service.list_reservations(args.wedding_id)
    if command == "report":
        if args.name == "summary":
            return reports.summary()
        if args.name == "upcoming":
            return reports.upcoming(args.days)
        if args.name == "budget":
            return reports.budget_vs_actual(args.wedding_id)
        if args.name == "vendor-due":
            return reports.vendor_payments_due(args.days)
        if args.name == "revenue-month":
            return reports.revenue_by_month()
        if args.name == "revenue-package":
            return reports.revenue_by_package()
        if args.name == "conversion":
            return reports.lead_conversion()
        return reports.overdue()
    if command == "export-guests":
        return _write_out(io_csv.export_guests(service, args.wedding_id),
                          args.out)
    if command == "export-vendors":
        return _write_out(io_csv.export_vendors(service), args.out)
    if command == "export-budget":
        return _write_out(io_csv.export_budget(service, args.wedding_id),
                          args.out)
    if command == "export-payments":
        return _write_out(
            io_csv.export_payments(service, args.wedding_id), args.out)
    if command == "import-guests":
        return io_csv.import_guests(
            service, args.wedding_id, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if command == "import-vendors":
        return io_csv.import_vendors(
            service, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if command == "import-budget":
        return io_csv.import_budget(
            service, args.wedding_id, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if command == "import-payments":
        return io_csv.import_payments(
            service, args.wedding_id, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if command == "backup":
        return _write_out(io_csv.backup(service), args.out)
    if command == "restore":
        return io_csv.restore(service, _read_file(args.file),
                              confirm_wipe=args.yes)
    return _run_edit(service, args)


def _changes(args, fields):
    return {field: getattr(args, field) for field in fields
            if getattr(args, field) is not None}


def _run_edit(service, args):
    """Dispatch for the edit/delete/deactivate commands (M8)."""
    command = args.command
    if command == "wedding-edit":
        changes = _changes(args, (
            "partner1_name", "partner2_name", "email", "phone",
            "wedding_date", "venue_name", "venue_capacity",
            "guest_estimate", "package_tier", "currency", "source",
            "contingency_percent", "notes"))
        if args.price is not None:
            changes["package_price_cents"] = _money_arg(
                args.price,
                args.currency
                or _currency_for(service, args.wedding_id))
        return service.update_wedding(args.wedding_id, **changes)
    if command == "wedding-delete":
        return service.delete_wedding(args.wedding_id)
    if command == "vendor-edit":
        return service.update_vendor(args.vendor_id, **_changes(
            args, ("name", "category", "contact_name", "email",
                   "phone", "rating", "insurance_expires_on",
                   "license_expires_on", "notes", "active")))
    if command == "vendor-deactivate":
        return service.update_vendor(args.vendor_id, active=False)
    if command == "vendor-delete":
        return service.delete_vendor(args.vendor_id)
    if command == "booking-edit":
        changes = _changes(args, (
            "contract_status", "deposit_due_on", "balance_due_on",
            "arrival_time", "notes"))
        booking = service.store.get("vendor_bookings",
                                    args.booking_id)
        currency = _currency_for(
            service, booking["wedding_id"] if booking else None)
        if args.total is not None:
            changes["total_cents"] = _money_arg(args.total, currency)
        if args.deposit is not None:
            changes["deposit_cents"] = _money_arg(args.deposit,
                                                  currency)
        return service.update_vendor_booking(args.booking_id,
                                             **changes)
    if command == "booking-delete":
        return service.delete_vendor_booking(args.booking_id)
    if command == "budget-edit":
        changes = _changes(args, ("category", "description",
                                  "vat_bps", "notes"))
        line = service.store.get("budget_lines", args.line_id)
        currency = _currency_for(
            service, line["wedding_id"] if line else None)
        if args.planned is not None:
            changes["planned_cents"] = _money_arg(args.planned,
                                                  currency)
        if args.actual is not None:
            changes["actual_cents"] = _money_arg(args.actual,
                                                 currency)
        return service.update_budget_line(args.line_id, **changes)
    if command == "budget-delete":
        return service.delete_budget_line(args.line_id)
    if command == "table-edit":
        return service.update_table(args.table_id, **_changes(
            args, ("name", "capacity", "notes")))
    if command == "table-delete":
        return service.delete_table(args.table_id)
    if command == "guest-edit":
        return service.update_guest(args.guest_id, **_changes(
            args, ("name", "household", "email", "phone", "side",
                   "rsvp_status", "plus_one", "plus_one_name",
                   "meal", "dietary", "allergies", "notes")))
    if command == "guest-delete":
        return service.delete_guest(args.guest_id)
    if command == "task-edit":
        return service.update_task(args.task_id, **_changes(
            args, ("title", "owner", "due_on", "status", "notes")))
    if command == "task-delete":
        return service.delete_task(args.task_id)
    if command == "timeline-delete":
        return service.delete_timeline_event(args.event_id)
    if command == "payment-edit":
        changes = _changes(args, ("due_on", "method", "label",
                                  "notes"))
        if args.amount is not None:
            payment = service.store.get("payments", args.payment_id)
            changes["amount_cents"] = _money_arg(
                args.amount, _currency_for(
                    service,
                    payment["wedding_id"] if payment else None))
        return service.update_payment(args.payment_id, **changes)
    if command == "payment-delete":
        return service.delete_payment(args.payment_id)
    if command == "staff-edit":
        changes = _changes(args, (
            "name", "role", "email", "phone", "commission_bps",
            "notes", "active"))
        if args.hourly is not None:
            changes["hourly_rate_cents"] = _money_arg(
                args.hourly, service.settings()["currency"])
        return service.update_staff(args.staff_id, **changes)
    if command == "staff-deactivate":
        return service.update_staff(args.staff_id, active=False)
    if command == "staff-delete":
        return service.delete_staff(args.staff_id)
    if command == "assignment-delete":
        return service.delete_assignment(args.assignment_id)
    if command == "item-edit":
        changes = _changes(args, (
            "sku", "name", "category", "quantity", "notes",
            "active"))
        if args.replacement is not None:
            changes["replacement_cents"] = _money_arg(
                args.replacement, service.settings()["currency"])
        return service.update_item(args.item_id, **changes)
    if command == "item-deactivate":
        return service.update_item(args.item_id, active=False)
    if command == "item-delete":
        return service.delete_item(args.item_id)
    if command == "reservation-cancel":
        return service.cancel_reservation(args.reservation_id)
    if command == "reservation-delete":
        return service.delete_reservation(args.reservation_id)
    raise WeddingError(f"unknown command: {command}", "CLI")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = WeddingService(args.db)
        result = run(args, service)
    except WeddingError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error [IO]: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OverflowError) as exc:
        print(f"error [VALUE]: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    if result is not None:
        _print(result, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
