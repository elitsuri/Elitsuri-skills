"""Command line interface for TailorDesk Pro."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

from . import domain as d
from . import io_csv
from .errors import TailorError
from .reports import Reports
from .services import TailorService

PIPELINE_ORDER = ("intake", "measured", "cutting", "sewing",
                  "fitting", "adjustments", "qc", "ready")


def _print(value, as_json=False):
    if as_json or isinstance(value, (dict, list)):
        print(json.dumps(value, indent=2, default=str))
    else:
        print(value)


def _money_arg(text, currency=None):
    return d.parse_money(text, currency=currency)


def _currency(service):
    return service.settings()["currency"]


def _job_currency(service, job_id):
    job = service.store.get("jobs", job_id) if job_id else None
    return job["currency"] if job else _currency(service)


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
    """Idempotent demo seed; refuses a non-empty DB without force."""
    if service.store.settings().get("demo_seeded") == "1":
        return {"seeded": False, "reason": "demo already seeded"}
    existing = {table: len(service.store.all(table))
                for table in ("clients", "tailors", "price_list",
                              "inventory_items")}
    if any(existing.values()) and not force:
        raise TailorError(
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
        tailor_ids = {}
        for member in data.get("tailors", []):
            row = service.add_tailor(**member)
            tailor_ids[row["name"]] = row["id"]
        for item in data.get("price_list", []):
            service.add_price_item(**item)
        for item in data.get("inventory", []):
            service.add_item(**item)
        counts["tailors"] = len(tailor_ids)
        counts["price_items"] = len(data.get("price_list", []))
        counts["inventory"] = len(data.get("inventory", []))
        client_count = garment_count = job_count = 0
        for spec in data.get("clients", []):
            spec = dict(spec)
            measurements = spec.pop("measurements", [])
            garments = spec.pop("garments", [])
            client = service.add_client(**spec)
            client_count += 1
            profile_id = None
            for profile in measurements:
                row = service.add_measurement_profile(
                    client["id"], **profile)
                profile_id = row["id"]
            for garment_spec in garments:
                garment_spec = dict(garment_spec)
                job_spec = garment_spec.pop("job", None)
                garment = service.add_garment(
                    client["id"], **garment_spec)
                garment_count += 1
                if not job_spec:
                    continue
                job_spec = dict(job_spec)
                promised = rel(job_spec.pop("promised_in_days", None))
                advance = job_spec.pop("advance_to", "intake")
                ready_days_ago = job_spec.pop("ready_days_ago", None)
                deposit = job_spec.pop("deposit", False)
                pay_full = job_spec.pop("pay_in_full", False)
                assign = job_spec.pop("assign", None)
                fitting_days = job_spec.pop("fitting_in_days", None)
                fitting_tailor = job_spec.pop("fitting_tailor", None)
                lines = job_spec.pop("lines", [])
                intake = rel(-7)
                if promised and promised < intake:
                    intake = rel(-14)
                if ready_days_ago is not None:
                    # Intake must precede the ready date.
                    intake = min(intake, rel(-ready_days_ago - 7))
                job = service.create_job(
                    client["id"], garment["id"],
                    promised_on=promised, intake_on=intake,
                    measurement_profile_id=profile_id,
                    lines=lines, **job_spec)
                job_count += 1
                job_id = job["id"]
                if deposit:
                    service.add_payment(
                        job_id, job["deposit_due_cents"],
                        label="deposit", method="card")
                if assign:
                    service.assign_tailor(
                        job_id, tailor_ids[assign["tailor"]],
                        stage=assign["stage"])
                if fitting_days is not None:
                    start = (today + timedelta(days=fitting_days))
                    service.schedule_fitting(
                        job_id,
                        f"{start.isoformat()}T10:00:00",
                        f"{start.isoformat()}T10:30:00",
                        tailor_id=tailor_ids.get(fitting_tailor),
                        kind="first", room="Fitting room 1")
                # Walk the guarded pipeline to the demo stage.
                if advance in PIPELINE_ORDER:
                    target = PIPELINE_ORDER.index(advance)
                    for stage in PIPELINE_ORDER[1:target + 1]:
                        on = None
                        if stage == "ready" and \
                                ready_days_ago is not None:
                            on = rel(-ready_days_ago)
                        service.set_job_status(job_id, stage, on=on)
                if pay_full:
                    detail = service.job_detail(job_id)
                    if detail["balance_cents"] > 0:
                        service.add_payment(
                            job_id, detail["balance_cents"],
                            label="balance", method="card")
        for expense in data.get("expenses", []):
            expense = dict(expense)
            days_ago = expense.pop("spent_days_ago", 0)
            expense["spent_on"] = rel(-days_ago)
            service.add_expense(**expense)
        counts["clients"] = client_count
        counts["garments"] = garment_count
        counts["jobs"] = job_count
        service.store.set_setting("demo_seeded", "1")
    return {"seeded": True, "counts": counts}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="tailordesk",
        description="TailorDesk Pro - local-first tailoring and "
                    "alterations studio management. Money arguments "
                    "are decimal amounts like 45.00; measurements "
                    "are millimetres; quantities are decimals like "
                    "1.5.")
    parser.add_argument("--db", default=os.environ.get(
        "TAILORDESK_DB", "tailordesk.db"),
        help="SQLite database file (default tailordesk.db)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON output")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--json", action="store_true",
                       default=argparse.SUPPRESS,
                       help="print JSON output (the default)")
        return p

    def edit_cmd(name, help_text, id_name, fields):
        """fields: list of (flag, dest, type_or_choices)."""
        p = cmd(name, help_text)
        p.add_argument(id_name, type=int)
        for flag, dest, kind in fields:
            kwargs = {"default": None, "dest": dest}
            if kind == "int":
                kwargs["type"] = int
            elif isinstance(kind, (list, tuple)):
                kwargs["choices"] = kind
            p.add_argument(flag, **kwargs)
        return p

    p = cmd("demo", "seed realistic demo data (idempotent; refuses "
            "a non-empty database without --force)")
    p.add_argument("--file", default=None)
    p.add_argument("--force", action="store_true")
    p = cmd("serve", "start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8771)
    p.add_argument("--open", action="store_true", dest="open_browser")
    cmd("settings", "show settings")
    p = cmd("set", "update a setting, e.g. set currency=EUR")
    p.add_argument("pairs", nargs="+")

    # Clients & measurements
    p = cmd("client-add", "add a client")
    p.add_argument("name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--source", default="walk-in",
                   choices=d.CLIENT_SOURCES)
    p.add_argument("--notes", default="")
    p = cmd("client-list", "list clients")
    p.add_argument("--include-inactive", action="store_true")
    p.add_argument("--search", default="")
    p = cmd("client-show", "show a client with balance")
    p.add_argument("client_id", type=int)
    edit_cmd("client-edit", "edit a client", "client_id", [
        ("--name", "name", "text"), ("--email", "email", "text"),
        ("--phone", "phone", "text"),
        ("--source", "source", d.CLIENT_SOURCES),
        ("--notes", "notes", "text")])
    p = cmd("client-deactivate", "deactivate a client")
    p.add_argument("client_id", type=int)
    p = cmd("client-delete", "delete an unused client")
    p.add_argument("client_id", type=int)
    p = cmd("client-balance", "client totals across jobs")
    p.add_argument("client_id", type=int)

    p = cmd("measure-add", "add a new measurement profile version "
            "(millimetres)")
    p.add_argument("client_id", type=int)
    p.add_argument("--label", default="")
    p.add_argument("--notes", default="")
    for field in d.MEASUREMENT_FIELDS:
        p.add_argument("--" + field.replace("_mm", "").replace(
            "_", "-"), type=int, default=None, dest=field,
            help=f"{field} in mm")
    p = cmd("measure-list", "list measurement profile versions")
    p.add_argument("client_id", type=int)
    p = cmd("measure-latest", "latest measurement profile")
    p.add_argument("client_id", type=int)
    p = cmd("measure-delete", "delete an unreferenced profile")
    p.add_argument("profile_id", type=int)

    # Tailors
    p = cmd("tailor-add", "add a tailor / staff member")
    p.add_argument("name")
    p.add_argument("--role", default="tailor", choices=d.TAILOR_ROLES)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--hourly", default="0")
    p.add_argument("--piece-bps", type=int, default=0,
                   dest="piece_rate_bps",
                   help="piece rate as bps of job total (3000=30%)")
    p.add_argument("--notes", default="")
    p = cmd("tailor-list", "list tailors")
    p.add_argument("--include-inactive", action="store_true")
    edit_cmd("tailor-edit", "edit a tailor", "tailor_id", [
        ("--name", "name", "text"),
        ("--role", "role", d.TAILOR_ROLES),
        ("--email", "email", "text"), ("--phone", "phone", "text"),
        ("--hourly", "hourly", "text"),
        ("--piece-bps", "piece_rate_bps", "int"),
        ("--notes", "notes", "text")])
    p = cmd("tailor-deactivate", "deactivate a tailor")
    p.add_argument("tailor_id", type=int)
    p = cmd("tailor-delete", "delete an unused tailor")
    p.add_argument("tailor_id", type=int)

    # Price list
    p = cmd("price-add", "add a price-list item")
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("--alteration", default="other",
                   dest="alteration_type",
                   choices=d.ALTERATION_TYPES)
    p.add_argument("--garment", default="other",
                   dest="garment_type", choices=d.GARMENT_TYPES)
    p.add_argument("--base", default="0")
    p.add_argument("--turnaround-days", type=int, default=7)
    p.add_argument("--notes", default="")
    p = cmd("price-list", "list price-list items")
    p.add_argument("--include-inactive", action="store_true")
    p.add_argument("--alteration", default=None,
                   dest="alteration_type",
                   choices=d.ALTERATION_TYPES)
    edit_cmd("price-edit", "edit a price-list item", "price_id", [
        ("--name", "name", "text"),
        ("--alteration", "alteration_type", d.ALTERATION_TYPES),
        ("--garment", "garment_type", d.GARMENT_TYPES),
        ("--base", "base", "text"),
        ("--turnaround-days", "turnaround_days", "int"),
        ("--notes", "notes", "text")])
    p = cmd("price-deactivate", "deactivate a price-list item")
    p.add_argument("price_id", type=int)
    p = cmd("price-delete", "delete an unused price-list item")
    p.add_argument("price_id", type=int)

    # Garments
    p = cmd("garment-add", "intake a garment with a unique tag")
    p.add_argument("client_id", type=int)
    p.add_argument("tag")
    p.add_argument("--type", default="other", dest="garment_type",
                   choices=d.GARMENT_TYPES)
    p.add_argument("--description", default="")
    p.add_argument("--brand", default="")
    p.add_argument("--colour", default="")
    p.add_argument("--size", default="", dest="size_label")
    p.add_argument("--condition", default="good",
                   choices=d.GARMENT_CONDITIONS)
    p.add_argument("--declared-value", default="0")
    p.add_argument("--intake-on", default="")
    p.add_argument("--notes", default="")
    p = cmd("garment-list", "list garments")
    p.add_argument("--client", type=int, default=None,
                   dest="client_id")
    p = cmd("garment-show", "find a garment by tag")
    p.add_argument("tag")
    edit_cmd("garment-edit", "edit a garment (tag is permanent)",
             "garment_id", [
                 ("--type", "garment_type", d.GARMENT_TYPES),
                 ("--description", "description", "text"),
                 ("--brand", "brand", "text"),
                 ("--colour", "colour", "text"),
                 ("--size", "size_label", "text"),
                 ("--condition", "condition", d.GARMENT_CONDITIONS),
                 ("--declared-value", "declared_value", "text"),
                 ("--notes", "notes", "text")])
    p = cmd("garment-delete", "delete a garment with no jobs")
    p.add_argument("garment_id", type=int)

    # Jobs
    p = cmd("job-create", "create an alteration job")
    p.add_argument("client_id", type=int)
    p.add_argument("garment_id", type=int)
    p.add_argument("--promised", default="", dest="promised_on")
    p.add_argument("--intake-on", default="")
    p.add_argument("--rush", default="none", dest="rush_tier",
                   choices=d.RUSH_TIERS)
    p.add_argument("--discount", default="0")
    p.add_argument("--profile", type=int, default=None,
                   dest="measurement_profile_id")
    p.add_argument("--currency", default=None)
    p.add_argument("--notes", default="")
    p.add_argument("--line", action="append", default=[],
                   help="CODE or CODE:QTY from the price list; "
                        "repeatable")
    p = cmd("job-list", "list jobs")
    p.add_argument("--status", default=None, choices=d.JOB_STATUSES)
    p.add_argument("--client", type=int, default=None,
                   dest="client_id")
    p.add_argument("--open-only", action="store_true")
    p = cmd("job-show", "show a job with totals and lines")
    p.add_argument("job_id", type=int)
    p = cmd("job-status", "move a job through the pipeline")
    p.add_argument("job_id", type=int)
    p.add_argument("status", choices=d.JOB_STATUSES)
    p.add_argument("--allow-unpaid", action="store_true",
                   help="allow pickup with a balance (needs "
                        "--reason)")
    p.add_argument("--reason", default="",
                   dest="override_reason")
    p.add_argument("--on", default=None)
    p = cmd("job-cancel", "cancel a job")
    p.add_argument("job_id", type=int)
    p.add_argument("--on", default=None)
    edit_cmd("job-edit", "edit a job", "job_id", [
        ("--promised", "promised_on", "text"),
        ("--rush", "rush_tier", d.RUSH_TIERS),
        ("--discount", "discount", "text"),
        ("--profile", "measurement_profile_id", "int"),
        ("--notes", "notes", "text")])
    p = cmd("job-delete", "delete a job with no payments/invoices")
    p.add_argument("job_id", type=int)
    p = cmd("job-line-add", "add priced work to a job")
    p.add_argument("job_id", type=int)
    p.add_argument("--code", default=None, dest="price_code")
    p.add_argument("--description", default="")
    p.add_argument("--alteration", default=None,
                   dest="alteration_type",
                   choices=d.ALTERATION_TYPES)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--unit", default=None,
                   help="unit price (default: price-list base)")
    p.add_argument("--notes", default="")
    edit_cmd("job-line-edit", "edit a job line", "line_id", [
        ("--description", "description", "text"),
        ("--alteration", "alteration_type", d.ALTERATION_TYPES),
        ("--quantity", "quantity", "int"),
        ("--unit", "unit", "text"), ("--notes", "notes", "text")])
    p = cmd("job-line-delete", "delete a job line")
    p.add_argument("line_id", type=int)
    p = cmd("job-lines", "list a job's work lines")
    p.add_argument("job_id", type=int)
    cmd("jobs-overdue", "open jobs past their promised date")
    cmd("jobs-ready", "ready/unclaimed jobs with storage accrual")
    p = cmd("storage-assess", "bill accrued storage fees for a job")
    p.add_argument("job_id", type=int)
    p.add_argument("--as-of", default=None)

    # Fittings
    p = cmd("fitting-schedule", "schedule a fitting "
            "(tailor/room conflicts rejected)")
    p.add_argument("job_id", type=int)
    p.add_argument("starts_at", help="ISO timestamp")
    p.add_argument("ends_at", help="ISO timestamp")
    p.add_argument("--tailor", type=int, default=None,
                   dest="tailor_id")
    p.add_argument("--kind", default="first",
                   choices=d.FITTING_KINDS)
    p.add_argument("--room", default="")
    p.add_argument("--notes", default="")
    p = cmd("fitting-list", "list fittings")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--tailor", type=int, default=None,
                   dest="tailor_id")
    p.add_argument("--status", default=None,
                   choices=d.FITTING_STATUSES)
    p.add_argument("--upcoming", action="store_true")
    p = cmd("fitting-status", "complete / no-show / cancel a fitting")
    p.add_argument("fitting_id", type=int)
    p.add_argument("status", choices=d.FITTING_STATUSES)
    p.add_argument("--outcome", default="")
    edit_cmd("fitting-edit", "reschedule / edit a fitting",
             "fitting_id", [
                 ("--starts", "starts_at", "text"),
                 ("--ends", "ends_at", "text"),
                 ("--tailor", "tailor_id", "int"),
                 ("--kind", "kind", d.FITTING_KINDS),
                 ("--room", "room", "text"),
                 ("--outcome", "outcome", "text"),
                 ("--notes", "notes", "text")])
    p = cmd("fitting-delete", "delete a fitting")
    p.add_argument("fitting_id", type=int)

    # Payments & invoices
    p = cmd("payment-add", "record a payment (or schedule one "
            "with --unpaid)")
    p.add_argument("job_id", type=int)
    p.add_argument("amount")
    p.add_argument("--label", default="payment",
                   choices=d.PAYMENT_LABELS)
    p.add_argument("--due", default="", dest="due_on")
    p.add_argument("--paid-on", default=None)
    p.add_argument("--unpaid", action="store_true",
                   help="schedule as receivable instead of paid")
    p.add_argument("--method", default="card",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--notes", default="")
    p = cmd("payment-record", "mark a scheduled payment paid")
    p.add_argument("payment_id", type=int)
    p.add_argument("--on", default=None, dest="paid_on")
    p.add_argument("--method", default=None,
                   choices=d.PAYMENT_METHODS)
    p = cmd("payment-list", "list payments")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--client", type=int, default=None,
                   dest="client_id")
    p.add_argument("--unpaid", action="store_true")
    edit_cmd("payment-edit", "edit an unpaid payment", "payment_id", [
        ("--amount", "amount", "text"),
        ("--label", "label", d.PAYMENT_LABELS),
        ("--due", "due_on", "text"),
        ("--method", "method", d.PAYMENT_METHODS),
        ("--notes", "notes", "text")])
    p = cmd("payment-delete", "delete an unpaid payment")
    p.add_argument("payment_id", type=int)
    cmd("payments-overdue", "unpaid payments past due")

    p = cmd("invoice-create", "create a VAT invoice for a client")
    p.add_argument("client_id", type=int)
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--issued-on", default=None)
    p.add_argument("--due-on", default=None)
    p.add_argument("--line", action="append", required=True,
                   help="'Description:QTY:UNIT' e.g. "
                        "'Hem:1:18.00'; repeatable")
    p.add_argument("--notes", default="")
    p = cmd("invoice-from-job", "invoice a job's work lines")
    p.add_argument("job_id", type=int)
    p.add_argument("--issued-on", default=None)
    p.add_argument("--due-on", default=None)
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--client", type=int, default=None,
                   dest="client_id")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--status", default=None,
                   choices=d.INVOICE_STATUSES)
    p = cmd("invoice-show", "show an invoice with lines")
    p.add_argument("invoice_id", type=int)
    p = cmd("invoice-status", "mark an invoice paid or void")
    p.add_argument("invoice_id", type=int)
    p.add_argument("status", choices=d.INVOICE_STATUSES)
    p.add_argument("--no-record-payment", action="store_true")
    p.add_argument("--method", default="card",
                   choices=d.PAYMENT_METHODS)

    # Inventory
    p = cmd("item-add", "add a fabric/notions inventory item")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("--category", default="notions",
                   choices=d.INVENTORY_CATEGORIES)
    p.add_argument("--unit", default="piece",
                   choices=d.INVENTORY_UNITS)
    p.add_argument("--quantity", default="0")
    p.add_argument("--reorder", default="0")
    p.add_argument("--cost", default="0")
    p.add_argument("--supplier", default="")
    p.add_argument("--notes", default="")
    p = cmd("item-list", "list inventory")
    p.add_argument("--include-inactive", action="store_true")
    p.add_argument("--category", default=None,
                   choices=d.INVENTORY_CATEGORIES)
    p.add_argument("--low-stock", action="store_true")
    edit_cmd("item-edit", "edit an inventory item", "item_id", [
        ("--name", "name", "text"),
        ("--category", "category", d.INVENTORY_CATEGORIES),
        ("--unit", "unit", d.INVENTORY_UNITS),
        ("--reorder", "reorder", "text"),
        ("--cost", "cost", "text"),
        ("--supplier", "supplier", "text"),
        ("--notes", "notes", "text")])
    p = cmd("item-deactivate", "deactivate an inventory item")
    p.add_argument("item_id", type=int)
    p = cmd("item-delete", "delete an item with no moves")
    p.add_argument("item_id", type=int)
    p = cmd("item-move", "signed stock move")
    p.add_argument("item_id", type=int)
    p.add_argument("kind", choices=d.MOVE_KINDS)
    p.add_argument("quantity")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--notes", default="")
    p = cmd("item-consume", "consume stock (optionally for a job)")
    p.add_argument("item_id", type=int)
    p.add_argument("quantity")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--notes", default="")
    p = cmd("item-restock", "restock an item")
    p.add_argument("item_id", type=int)
    p.add_argument("quantity")
    p.add_argument("--notes", default="")
    p = cmd("item-moves", "stock move history")
    p.add_argument("--item", type=int, default=None, dest="item_id")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    cmd("items-low-stock", "items at or below reorder level")

    # Assignments & payroll
    p = cmd("assign", "assign a job stage to a tailor (piece rate)")
    p.add_argument("job_id", type=int)
    p.add_argument("tailor_id", type=int)
    p.add_argument("--stage", default="sewing",
                   choices=d.OPEN_JOB_STATUSES)
    p.add_argument("--piece", default=None,
                   help="piece pay (default: tailor bps of total)")
    p.add_argument("--notes", default="")
    p = cmd("assignments", "list assignments")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--tailor", type=int, default=None,
                   dest="tailor_id")
    p.add_argument("--status", default=None,
                   choices=d.ASSIGNMENT_STATUSES)
    p = cmd("assignment-complete", "mark an assignment done")
    p.add_argument("assignment_id", type=int)
    p.add_argument("--hours", default=None,
                   help="hours worked, e.g. 2.5")
    edit_cmd("assignment-edit", "edit an assignment",
             "assignment_id", [
                 ("--status", "status", d.ASSIGNMENT_STATUSES),
                 ("--piece", "piece", "text"),
                 ("--hours", "hours", "text"),
                 ("--notes", "notes", "text")])
    p = cmd("assignment-delete", "delete an unpaid assignment")
    p.add_argument("assignment_id", type=int)
    p = cmd("payroll", "piece + hourly payroll report")
    p.add_argument("--tailor", type=int, default=None,
                   dest="tailor_id")
    p.add_argument("--unpaid", action="store_true")
    p = cmd("payroll-paid", "mark a tailor's done work paid")
    p.add_argument("tailor_id", type=int)
    p.add_argument("--on", default=None, dest="paid_on")

    # Expenses
    p = cmd("expense-add", "record an expense")
    p.add_argument("category", choices=d.EXPENSE_CATEGORIES)
    p.add_argument("amount")
    p.add_argument("--description", default="")
    p.add_argument("--spent-on", default="")
    p.add_argument("--vendor", default="")
    p.add_argument("--notes", default="")
    p = cmd("expense-list", "list expenses")
    p.add_argument("--category", default=None,
                   choices=d.EXPENSE_CATEGORIES)
    p.add_argument("--month", default=None, help="YYYY-MM")
    edit_cmd("expense-edit", "edit an expense", "expense_id", [
        ("--category", "category", d.EXPENSE_CATEGORIES),
        ("--amount", "amount", "text"),
        ("--description", "description", "text"),
        ("--spent-on", "spent_on", "text"),
        ("--vendor", "vendor", "text"),
        ("--notes", "notes", "text")])
    p = cmd("expense-delete", "delete an expense")
    p.add_argument("expense_id", type=int)

    # Damage claims
    p = cmd("claim-open", "open a damage/loss claim")
    p.add_argument("garment_id", type=int)
    p.add_argument("claimed")
    p.add_argument("--job", type=int, default=None, dest="job_id")
    p.add_argument("--type", default="damage", dest="claim_type",
                   choices=d.CLAIM_TYPES)
    p.add_argument("--description", default="")
    p.add_argument("--opened-on", default="")
    p.add_argument("--notes", default="")
    p = cmd("claim-list", "list damage claims")
    p.add_argument("--status", default=None,
                   choices=d.CLAIM_STATUSES)
    p.add_argument("--client", type=int, default=None,
                   dest="client_id")
    edit_cmd("claim-update", "update a claim", "claim_id", [
        ("--status", "status", d.CLAIM_STATUSES),
        ("--settled", "settled", "text"),
        ("--type", "claim_type", d.CLAIM_TYPES),
        ("--description", "description", "text"),
        ("--notes", "notes", "text")])
    p = cmd("claim-settle", "settle a claim")
    p.add_argument("claim_id", type=int)
    p.add_argument("settled")
    p.add_argument("--record-payment", action="store_true")
    p.add_argument("--method", default="bank-transfer",
                   choices=d.PAYMENT_METHODS)
    p = cmd("claim-delete", "delete an open/rejected claim")
    p.add_argument("claim_id", type=int)

    # Reports / IO
    p = cmd("report", "run a report")
    p.add_argument("name", choices=(
        "summary", "pipeline", "overdue", "revenue-month",
        "revenue-alteration", "workload", "balances", "expenses",
        "profit", "turnaround", "on-time"))
    p.add_argument("--month", default=None, help="YYYY-MM")
    for name, help_text in (
            ("export-clients", "export clients as CSV"),
            ("export-price", "export price list as CSV"),
            ("export-items", "export inventory as CSV"),
            ("export-expenses", "export expenses as CSV")):
        p = cmd(name, help_text)
        p.add_argument("--out", default=None)
    for name, help_text in (
            ("import-clients", "import clients from CSV"),
            ("import-price", "import price list from CSV"),
            ("import-items", "import inventory from CSV"),
            ("import-expenses", "import expenses from CSV")):
        p = cmd(name, help_text)
        p.add_argument("file")
        p.add_argument("--skip-duplicates", action="store_true")
    p = cmd("backup", "write a validated JSON backup")
    p.add_argument("--out", default=None)
    p = cmd("restore", "restore a JSON backup (validated first)")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true",
                   help="confirm restoring an empty backup over "
                        "live data")
    return parser


def _read_file(path):
    with open(path, encoding="utf-8-sig") as handle:
        return handle.read()


def _write_out(text, out):
    if out:
        with open(out, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        return {"written": out, "bytes": len(text.encode("utf-8"))}
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return None


def _changes(args, fields):
    return {f: getattr(args, f) for f in fields
            if getattr(args, f) is not None}


def _parse_invoice_line(text, currency):
    parts = text.rsplit(":", 2)
    if len(parts) != 3:
        raise TailorError(
            f"invoice line must be 'Description:QTY:UNIT': {text!r}",
            "CLI")
    description, quantity, unit = parts
    try:
        quantity = int(quantity)
    except ValueError:
        raise TailorError(
            f"invoice line quantity must be an integer: {text!r}",
            "CLI") from None
    return {"description": description, "quantity": quantity,
            "unit_cents": _money_arg(unit, currency)}


def _parse_job_line(text):
    if ":" in text:
        code, quantity = text.rsplit(":", 1)
        try:
            return {"price_code": code, "quantity": int(quantity)}
        except ValueError:
            raise TailorError(
                f"job line must be CODE or CODE:QTY: {text!r}",
                "CLI") from None
    return {"price_code": text, "quantity": 1}


def run(args, service):
    command = args.command
    reports = Reports(service)
    cur = _currency(service)

    if command == "demo":
        return seed_demo(service, path=args.file, force=args.force)
    if command == "serve":
        from .web import serve
        serve(service, host=args.host, port=args.port,
              open_browser=args.open_browser)
        return None
    if command == "settings":
        return service.settings()
    if command == "set":
        values = {}
        for pair in args.pairs:
            if "=" not in pair:
                raise TailorError(
                    f"setting must be key=value: {pair!r}", "CLI")
            key, value = pair.split("=", 1)
            values[key.strip()] = value.strip()
        return service.update_settings(**values)

    if command == "client-add":
        return service.add_client(
            args.name, email=args.email, phone=args.phone,
            source=args.source, notes=args.notes)
    if command == "client-list":
        return service.list_clients(args.include_inactive,
                                    search=args.search)
    if command == "client-show":
        client = service.get_client(args.client_id)
        client["balance"] = service.client_balance(args.client_id)
        client["latest_measurements"] = \
            service.latest_measurement_profile(args.client_id)
        return client
    if command == "client-edit":
        return service.update_client(args.client_id, **_changes(
            args, ("name", "email", "phone", "source", "notes")))
    if command == "client-deactivate":
        return service.deactivate_client(args.client_id)
    if command == "client-delete":
        return service.delete_client(args.client_id)
    if command == "client-balance":
        return service.client_balance(args.client_id)

    if command == "measure-add":
        measurements = {f: getattr(args, f)
                        for f in d.MEASUREMENT_FIELDS
                        if getattr(args, f) is not None}
        return service.add_measurement_profile(
            args.client_id, label=args.label, notes=args.notes,
            **measurements)
    if command == "measure-list":
        return service.list_measurement_profiles(args.client_id)
    if command == "measure-latest":
        return service.latest_measurement_profile(args.client_id)
    if command == "measure-delete":
        return service.delete_measurement_profile(args.profile_id)

    if command == "tailor-add":
        return service.add_tailor(
            args.name, role=args.role, email=args.email,
            phone=args.phone,
            hourly_rate_cents=_money_arg(args.hourly, cur),
            piece_rate_bps=args.piece_rate_bps, notes=args.notes)
    if command == "tailor-list":
        return service.list_tailors(args.include_inactive)
    if command == "tailor-edit":
        changes = _changes(args, ("name", "role", "email", "phone",
                                  "piece_rate_bps", "notes"))
        if args.hourly is not None:
            changes["hourly_rate_cents"] = _money_arg(args.hourly,
                                                      cur)
        return service.update_tailor(args.tailor_id, **changes)
    if command == "tailor-deactivate":
        return service.deactivate_tailor(args.tailor_id)
    if command == "tailor-delete":
        return service.delete_tailor(args.tailor_id)

    if command == "price-add":
        return service.add_price_item(
            args.code, args.name,
            alteration_type=args.alteration_type,
            garment_type=args.garment_type,
            base_cents=_money_arg(args.base, cur),
            turnaround_days=args.turnaround_days, notes=args.notes)
    if command == "price-list":
        return service.list_price_items(
            args.include_inactive,
            alteration_type=args.alteration_type)
    if command == "price-edit":
        changes = _changes(args, ("name", "alteration_type",
                                  "garment_type",
                                  "turnaround_days", "notes"))
        if args.base is not None:
            changes["base_cents"] = _money_arg(args.base, cur)
        return service.update_price_item(args.price_id, **changes)
    if command == "price-deactivate":
        return service.deactivate_price_item(args.price_id)
    if command == "price-delete":
        return service.delete_price_item(args.price_id)

    if command == "garment-add":
        return service.add_garment(
            args.client_id, args.tag,
            garment_type=args.garment_type,
            description=args.description, brand=args.brand,
            colour=args.colour, size_label=args.size_label,
            condition=args.condition,
            declared_value_cents=_money_arg(args.declared_value,
                                            cur),
            intake_on=args.intake_on, notes=args.notes)
    if command == "garment-list":
        return service.list_garments(client_id=args.client_id)
    if command == "garment-show":
        return service.find_garment_by_tag(args.tag)
    if command == "garment-edit":
        changes = _changes(args, ("garment_type", "description",
                                  "brand", "colour", "size_label",
                                  "condition", "notes"))
        if args.declared_value is not None:
            changes["declared_value_cents"] = _money_arg(
                args.declared_value, cur)
        return service.update_garment(args.garment_id, **changes)
    if command == "garment-delete":
        return service.delete_garment(args.garment_id)

    if command == "job-create":
        return service.create_job(
            args.client_id, args.garment_id,
            promised_on=args.promised_on, rush_tier=args.rush_tier,
            discount_cents=_money_arg(
                args.discount, args.currency or cur),
            intake_on=args.intake_on,
            measurement_profile_id=args.measurement_profile_id,
            currency=args.currency, notes=args.notes,
            lines=[_parse_job_line(t) for t in args.line])
    if command == "job-list":
        return service.list_jobs(
            status=args.status, client_id=args.client_id,
            include_terminal=not args.open_only)
    if command == "job-show":
        return service.job_detail(args.job_id)
    if command == "job-status":
        return service.set_job_status(
            args.job_id, args.status,
            allow_unpaid=args.allow_unpaid,
            override_reason=args.override_reason, on=args.on)
    if command == "job-cancel":
        return service.cancel_job(args.job_id, on=args.on)
    if command == "job-edit":
        changes = _changes(args, ("promised_on", "rush_tier",
                                  "measurement_profile_id",
                                  "notes"))
        if args.discount is not None:
            changes["discount_cents"] = _money_arg(
                args.discount,
                _job_currency(service, args.job_id))
        return service.update_job(args.job_id, **changes)
    if command == "job-delete":
        return service.delete_job(args.job_id)
    if command == "job-line-add":
        return service.add_job_line(
            args.job_id, price_code=args.price_code,
            description=args.description,
            alteration_type=args.alteration_type,
            quantity=args.quantity,
            unit_cents=(_money_arg(
                args.unit, _job_currency(service, args.job_id))
                if args.unit is not None else None),
            notes=args.notes)
    if command == "job-line-edit":
        changes = _changes(args, ("description", "alteration_type",
                                  "quantity", "notes"))
        if args.unit is not None:
            line = service.store.get("job_lines", args.line_id)
            changes["unit_cents"] = _money_arg(
                args.unit, _job_currency(
                    service, line["job_id"] if line else None))
        return service.update_job_line(args.line_id, **changes)
    if command == "job-line-delete":
        return service.delete_job_line(args.line_id)
    if command == "job-lines":
        return service.list_job_lines(args.job_id)
    if command == "jobs-overdue":
        return service.overdue_jobs()
    if command == "jobs-ready":
        return service.ready_jobs()
    if command == "storage-assess":
        return service.assess_storage_fees(args.job_id,
                                           as_of=args.as_of)

    if command == "fitting-schedule":
        return service.schedule_fitting(
            args.job_id, args.starts_at, args.ends_at,
            tailor_id=args.tailor_id, kind=args.kind,
            room=args.room, notes=args.notes)
    if command == "fitting-list":
        return service.list_fittings(
            job_id=args.job_id, tailor_id=args.tailor_id,
            status=args.status, upcoming_only=args.upcoming)
    if command == "fitting-status":
        return service.set_fitting_status(
            args.fitting_id, args.status, outcome=args.outcome)
    if command == "fitting-edit":
        return service.update_fitting(args.fitting_id, **_changes(
            args, ("starts_at", "ends_at", "tailor_id", "kind",
                   "room", "outcome", "notes")))
    if command == "fitting-delete":
        return service.delete_fitting(args.fitting_id)

    if command == "payment-add":
        paid_on = "" if args.unpaid else args.paid_on
        return service.add_payment(
            args.job_id,
            _money_arg(args.amount,
                       _job_currency(service, args.job_id)),
            label=args.label, due_on=args.due_on, paid_on=paid_on,
            method=args.method, notes=args.notes)
    if command == "payment-record":
        return service.record_payment(
            args.payment_id, paid_on=args.paid_on,
            method=args.method)
    if command == "payment-list":
        return service.list_payments(
            job_id=args.job_id, client_id=args.client_id,
            unpaid_only=args.unpaid)
    if command == "payment-edit":
        changes = _changes(args, ("label", "due_on", "method",
                                  "notes"))
        if args.amount is not None:
            payment = service.store.get("payments",
                                        args.payment_id)
            changes["amount_cents"] = _money_arg(
                args.amount, _job_currency(
                    service,
                    payment["job_id"] if payment else None))
        return service.update_payment(args.payment_id, **changes)
    if command == "payment-delete":
        return service.delete_payment(args.payment_id)
    if command == "payments-overdue":
        return service.overdue_payments()

    if command == "invoice-create":
        currency = _job_currency(service, args.job_id)
        return service.create_invoice(
            args.client_id,
            [_parse_invoice_line(t, currency) for t in args.line],
            job_id=args.job_id, issued_on=args.issued_on,
            due_on=args.due_on, notes=args.notes)
    if command == "invoice-from-job":
        return service.invoice_for_job(
            args.job_id, issued_on=args.issued_on,
            due_on=args.due_on)
    if command == "invoice-list":
        return service.list_invoices(
            client_id=args.client_id, job_id=args.job_id,
            status=args.status)
    if command == "invoice-show":
        return service.get_invoice(args.invoice_id)
    if command == "invoice-status":
        return service.set_invoice_status(
            args.invoice_id, args.status,
            record_payment=not args.no_record_payment,
            method=args.method)

    if command == "item-add":
        return service.add_item(
            args.sku, args.name, category=args.category,
            unit=args.unit,
            quantity_milli=d.parse_quantity(args.quantity,
                                            "quantity"),
            reorder_milli=d.parse_quantity(args.reorder, "reorder"),
            cost_cents=_money_arg(args.cost, cur),
            supplier=args.supplier, notes=args.notes)
    if command == "item-list":
        return service.list_items(
            include_inactive=args.include_inactive,
            category=args.category, low_stock_only=args.low_stock)
    if command == "item-edit":
        changes = _changes(args, ("name", "category", "unit",
                                  "supplier", "notes"))
        if args.reorder is not None:
            changes["reorder_milli"] = d.parse_quantity(
                args.reorder, "reorder")
        if args.cost is not None:
            changes["cost_cents"] = _money_arg(args.cost, cur)
        return service.update_item(args.item_id, **changes)
    if command == "item-deactivate":
        return service.deactivate_item(args.item_id)
    if command == "item-delete":
        return service.delete_item(args.item_id)
    if command == "item-move":
        return service.move_stock(
            args.item_id, args.kind,
            d.parse_quantity(args.quantity, "quantity"),
            job_id=args.job_id, notes=args.notes)
    if command == "item-consume":
        return service.consume_stock(
            args.item_id,
            d.parse_quantity(args.quantity, "quantity"),
            job_id=args.job_id, notes=args.notes)
    if command == "item-restock":
        return service.restock_item(
            args.item_id,
            d.parse_quantity(args.quantity, "quantity"),
            notes=args.notes)
    if command == "item-moves":
        return service.list_moves(item_id=args.item_id,
                                  job_id=args.job_id)
    if command == "items-low-stock":
        return service.low_stock_items()

    if command == "assign":
        return service.assign_tailor(
            args.job_id, args.tailor_id, stage=args.stage,
            piece_cents=(_money_arg(
                args.piece, _job_currency(service, args.job_id))
                if args.piece is not None else None),
            notes=args.notes)
    if command == "assignments":
        return service.list_assignments(
            job_id=args.job_id, tailor_id=args.tailor_id,
            status=args.status)
    if command == "assignment-complete":
        hours = None
        if args.hours is not None:
            hours = d.parse_quantity(args.hours, "hours") // 10
        return service.complete_assignment(args.assignment_id,
                                           hours_x100=hours)
    if command == "assignment-edit":
        changes = _changes(args, ("status", "notes"))
        if args.piece is not None:
            changes["piece_cents"] = _money_arg(args.piece, cur)
        if args.hours is not None:
            changes["hours_x100"] = d.parse_quantity(
                args.hours, "hours") // 10
        return service.update_assignment(args.assignment_id,
                                         **changes)
    if command == "assignment-delete":
        return service.delete_assignment(args.assignment_id)
    if command == "payroll":
        return service.payroll(tailor_id=args.tailor_id,
                               unpaid_only=args.unpaid)
    if command == "payroll-paid":
        return service.mark_payroll_paid(args.tailor_id,
                                         paid_on=args.paid_on)

    if command == "expense-add":
        return service.add_expense(
            args.category, _money_arg(args.amount, cur),
            description=args.description, spent_on=args.spent_on,
            vendor=args.vendor, notes=args.notes)
    if command == "expense-list":
        return service.list_expenses(category=args.category,
                                     month=args.month)
    if command == "expense-edit":
        changes = _changes(args, ("category", "description",
                                  "spent_on", "vendor", "notes"))
        if args.amount is not None:
            changes["amount_cents"] = _money_arg(args.amount, cur)
        return service.update_expense(args.expense_id, **changes)
    if command == "expense-delete":
        return service.delete_expense(args.expense_id)

    if command == "claim-open":
        return service.open_claim(
            args.garment_id, _money_arg(args.claimed, cur),
            job_id=args.job_id, claim_type=args.claim_type,
            description=args.description,
            opened_on=args.opened_on, notes=args.notes)
    if command == "claim-list":
        return service.list_claims(status=args.status,
                                   client_id=args.client_id)
    if command == "claim-update":
        changes = _changes(args, ("status", "claim_type",
                                  "description", "notes"))
        if args.settled is not None:
            changes["settled_cents"] = _money_arg(args.settled, cur)
        return service.update_claim(args.claim_id, **changes)
    if command == "claim-settle":
        return service.settle_claim(
            args.claim_id, _money_arg(args.settled, cur),
            record_payment=args.record_payment, method=args.method)
    if command == "claim-delete":
        return service.delete_claim(args.claim_id)

    if command == "report":
        name = args.name
        if name == "summary":
            return reports.summary()
        if name == "pipeline":
            return reports.pipeline()
        if name == "overdue":
            return reports.overdue()
        if name == "revenue-month":
            return reports.revenue_by_month()
        if name == "revenue-alteration":
            return reports.revenue_by_alteration()
        if name == "workload":
            return reports.tailor_workload()
        if name == "balances":
            return reports.client_balances()
        if name == "expenses":
            return reports.expenses_by_category(month=args.month)
        if name == "profit":
            return reports.profit_summary(month=args.month)
        if name == "turnaround":
            return reports.turnaround()
        if name == "on-time":
            return reports.on_time_rate()

    exports = {
        "export-clients": io_csv.export_clients,
        "export-price": io_csv.export_price_list,
        "export-items": io_csv.export_items,
        "export-expenses": io_csv.export_expenses,
    }
    if command in exports:
        return _write_out(exports[command](service), args.out)
    imports = {
        "import-clients": io_csv.import_clients,
        "import-price": io_csv.import_price_list,
        "import-items": io_csv.import_items,
        "import-expenses": io_csv.import_expenses,
    }
    if command in imports:
        return imports[command](
            service, _read_file(args.file),
            skip_duplicates=args.skip_duplicates)
    if command == "backup":
        return _write_out(io_csv.backup(service), args.out)
    if command == "restore":
        return io_csv.restore(service, _read_file(args.file),
                              confirm_wipe=args.yes)
    raise TailorError(f"unknown command: {command}", "CLI")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    service = None
    try:
        service = TailorService(args.db)
        result = run(args, service)
    except TailorError as exc:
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
        _print(result, getattr(args, "json", False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
