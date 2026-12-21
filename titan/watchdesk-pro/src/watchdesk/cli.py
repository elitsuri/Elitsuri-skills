"""Command-line interface for WatchDesk Pro.

Every command prints JSON (money arguments are decimal amounts like
``180.00`` converted to integer cents, never floats), so the shop is
fully scriptable. ``serve`` starts the read-only dashboard.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

from . import __version__
from . import domain as d
from .demo import seed_demo
from .errors import ValidationError, WatchError
from .io_csv import export_backup, export_csv, import_csv, \
    restore_backup
from .reports import Reports
from .services import WatchService
from .web import serve as serve_dashboard


def _money(value, currency=None):
    return d.parse_money(value, currency)


# Money options stay raw strings at parse time and are converted
# after the service (and therefore the shop currency) is known, so
# a zero-decimal shop currency (JPY) parses whole units, not
# hundredths. Commands with an explicit --currency, or money tied
# to a job/claim/gift card, parse in that currency instead.
_MONEY_DESTS = {"credit_limit", "price", "hourly_rate",
                "insurance", "unit_price", "discount_fixed",
                "cost", "retail_price", "amount", "delta",
                "approved"}


def _convert_money_args(service, args):
    currency = getattr(args, "currency", None) \
        or service.settings()["currency"]
    try:
        if args.command in ("payment-add", "deposit-collect",
                            "refund-add", "claim-add") \
                and getattr(args, "job", None):
            currency = service.get_job(args.job)["currency"]
        elif args.command == "claim-pay" \
                and getattr(args, "id", None):
            currency = service.get_claim(args.id)["currency"]
        elif args.command == "giftcard-adjust" \
                and getattr(args, "id", None):
            currency = service.get_gift_card(
                args.id)["currency"]
    except WatchError:
        pass  # the handler reports the missing record
    for dest in _MONEY_DESTS:
        value = getattr(args, dest, None)
        if isinstance(value, str):
            setattr(args, dest, _money(value, currency))


def _json_arg(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            "expected a JSON value") from None


# Argument spec: (flag, kwargs for argparse)
def _opt(flag, **kwargs):
    return (flag, kwargs)


def _id_arg(name="id"):
    return (name, {"type": int, "help": f"{name} id"})


def _money_opt(flag, required=False):
    return _opt(flag, required=required, metavar="AMOUNT")


COMMANDS = []


def add(name, help_text, args, handler):
    COMMANDS.append((name, help_text, args, handler))


def _reports(service):
    return Reports(service)


def _job_create(service, a):
    items = list(a.item or [])
    if a.service:
        item = {"kind": a.kind, "brand": a.brand, "model": a.model,
                "caliber": a.caliber,
                "movement_type": a.movement_type,
                "serial": a.serial, "condition": a.condition,
                "condition_notes": a.condition_notes,
                "photo_notes": a.photo_notes,
                "insurance_value_cents": a.insurance or 0,
                "fragile": a.fragile,
                "acknowledged": a.acknowledged,
                "lines": [{"service_code": code}
                          for code in a.service]}
        items.append(item)
    if not items:
        raise ValidationError(
            "give --service CODE (with watch details) or --item "
            "JSON", "REQUIRED")
    # Atomic: a failed deposit collection must not leave an
    # orphan ticket behind.
    with service.store.transaction():
        job = service.create_job(
            a.customer, items, rush_level=a.rush,
            discount_bps=a.discount_bps or 0,
            deposit_percent=a.deposit_percent,
            currency=a.currency, promised_on=a.promised,
            notes=a.notes or "")
        if a.deposit:
            service.collect_deposit(job["id"], method="card")
            job = service.job_detail(job["id"])
        return job


def _parse_sku_lines(values):
    lines = []
    for value in values or []:
        if ":" in value:
            sku, qty = value.rsplit(":", 1)
            lines.append({"sku": sku, "quantity": int(qty)})
        else:
            lines.append({"sku": value, "quantity": 1})
    return lines


def _settings_set(service, a):
    values = {}
    for pair in a.pairs:
        if "=" not in pair:
            raise ValidationError(
                f"expected key=value, got {pair!r}", "FORMAT")
        key, value = pair.split("=", 1)
        values[key.strip()] = value.strip()
    return service.update_settings(**values)


def _backup(service, a):
    payload = export_backup(service)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        return {"written": a.out,
                "records": {k: len(v) for k, v in
                            payload["tables"].items()}}
    return payload


def _restore(service, a):
    with open(a.file, encoding="utf-8") as handle:
        payload = json.load(handle)
    return restore_backup(service, payload, confirm=a.confirm)


def _export_csv(service, a):
    text = export_csv(service, a.entity)
    if a.out:
        with open(a.out, "w", encoding="utf-8",
                  newline="") as handle:
            handle.write(text)
        return {"written": a.out, "entity": a.entity,
                "lines": text.count("\n")}
    sys.stdout.write(text)
    return None


def _import_csv(service, a):
    with open(a.file, encoding="utf-8-sig", newline="") as handle:
        text = handle.read()
    return import_csv(service, a.entity, text,
                      skip_duplicates=a.skip_duplicates)


def _build_commands():
    if COMMANDS:
        return COMMANDS
    add("init", "create/open the database and show settings", [],
        lambda s, a: s.settings())
    add("demo", "seed the demo shop (idempotent)", [],
        lambda s, a: seed_demo(s))
    add("version", "show version", [],
        lambda s, a: {"version": __version__})
    add("settings", "show shop settings", [],
        lambda s, a: s.settings())
    add("settings-set", "update settings (key=value ...)",
        [("pairs", {"nargs": "+"})], _settings_set)
    add("serve", "start the local dashboard",
        [_opt("--port", type=int, default=8774),
         _opt("--open", action="store_true")],
        lambda s, a: serve_dashboard(s, port=a.port,
                                     open_browser=a.open))
    # Customers
    add("customer-add", "add a customer",
        [_opt("--name", required=True), _opt("--phone"),
         _opt("--email"), _opt("--address"), _opt("--source"),
         _money_opt("--credit-limit"), _opt("--notes")],
        lambda s, a: s.add_customer(
            a.name, phone=a.phone or "", email=a.email or "",
            address=a.address or "",
            source=a.source or "walk_in",
            credit_limit_cents=a.credit_limit or 0,
            notes=a.notes or ""))
    add("customer-list", "list customers",
        [_opt("--include-inactive", action="store_true"),
         _opt("--search")],
        lambda s, a: s.list_customers(a.include_inactive,
                                      a.search or ""))
    add("customer-show", "show one customer", [_id_arg()],
        lambda s, a: s.get_customer(a.id))
    add("customer-update", "update a customer",
        [_id_arg(), _opt("--name"), _opt("--phone"),
         _opt("--email"), _opt("--address"), _opt("--source"),
         _money_opt("--credit-limit"), _opt("--notes"),
         _opt("--reactivate", action="store_true")],
        lambda s, a: s.update_customer(a.id, **{
            k: v for k, v in {
                "name": a.name, "phone": a.phone, "email": a.email,
                "address": a.address, "source": a.source,
                "credit_limit_cents": a.credit_limit,
                "notes": a.notes,
                "reactivate": a.reactivate or None}.items()
            if v is not None}))
    add("customer-deactivate", "deactivate a customer",
        [_id_arg()], lambda s, a: s.deactivate_customer(a.id))
    add("customer-statement", "full customer statement",
        [_id_arg()], lambda s, a: s.customer_statement(a.id))
    # Services
    add("service-add", "add a repair service / price code",
        [_opt("--code", required=True),
         _opt("--name", required=True), _opt("--category"),
         _opt("--unit"), _money_opt("--price"),
         _opt("--turnaround-days", type=int),
         _opt("--warranty-days", type=int), _opt("--notes")],
        lambda s, a: s.add_service(
            a.code, a.name, category=a.category or "other",
            unit=a.unit or "watch", price_cents=a.price or 0,
            turnaround_days=a.turnaround_days
            if a.turnaround_days is not None else 14,
            warranty_days=a.warranty_days, notes=a.notes or ""))
    add("service-list", "list services",
        [_opt("--category"),
         _opt("--include-inactive", action="store_true")],
        lambda s, a: s.list_services(a.category,
                                     a.include_inactive))
    add("service-show", "show one service", [_id_arg()],
        lambda s, a: s.get_service(a.id))
    add("service-find", "find a service by code",
        [_opt("--code", required=True)],
        lambda s, a: s.find_service(a.code))
    add("service-update", "update a service",
        [_id_arg(), _opt("--name"), _opt("--category"),
         _opt("--unit"), _money_opt("--price"),
         _opt("--turnaround-days", type=int),
         _opt("--warranty-days", type=int), _opt("--notes"),
         _opt("--reactivate", action="store_true")],
        lambda s, a: s.update_service(a.id, **{
            k: v for k, v in {
                "name": a.name, "category": a.category,
                "unit": a.unit, "price_cents": a.price,
                "turnaround_days": a.turnaround_days,
                "warranty_days": a.warranty_days,
                "notes": a.notes,
                "reactivate": a.reactivate or None}.items()
            if v is not None}))
    add("service-deactivate", "deactivate a service", [_id_arg()],
        lambda s, a: s.deactivate_service(a.id))
    # Staff / shifts / payroll
    add("staff-add", "add a staff member",
        [_opt("--name", required=True), _opt("--role"),
         _opt("--email"), _opt("--phone"),
         _money_opt("--hourly-rate"),
         _opt("--piece-rate-bps", type=int),
         _opt("--commission-bps", type=int), _opt("--notes")],
        lambda s, a: s.add_staff(
            a.name, role=a.role or "watchmaker",
            email=a.email or "", phone=a.phone or "",
            hourly_rate_cents=a.hourly_rate or 0,
            piece_rate_bps=a.piece_rate_bps or 0,
            commission_bps=a.commission_bps or 0,
            notes=a.notes or ""))
    add("staff-list", "list staff",
        [_opt("--include-inactive", action="store_true"),
         _opt("--role")],
        lambda s, a: s.list_staff(a.include_inactive, a.role))
    add("staff-show", "show one staff member", [_id_arg()],
        lambda s, a: s.get_staff(a.id))
    add("staff-update", "update a staff member",
        [_id_arg(), _opt("--name"), _opt("--role"),
         _opt("--email"), _opt("--phone"),
         _money_opt("--hourly-rate"),
         _opt("--piece-rate-bps", type=int),
         _opt("--commission-bps", type=int), _opt("--notes"),
         _opt("--reactivate", action="store_true")],
        lambda s, a: s.update_staff(a.id, **{
            k: v for k, v in {
                "name": a.name, "role": a.role, "email": a.email,
                "phone": a.phone,
                "hourly_rate_cents": a.hourly_rate,
                "piece_rate_bps": a.piece_rate_bps,
                "commission_bps": a.commission_bps,
                "notes": a.notes,
                "reactivate": a.reactivate or None}.items()
            if v is not None}))
    add("staff-deactivate", "deactivate a staff member",
        [_id_arg()], lambda s, a: s.deactivate_staff(a.id))
    add("shift-add", "record a shift",
        [_opt("--staff", type=int, required=True),
         _opt("--starts-at", required=True),
         _opt("--ends-at", required=True), _opt("--notes")],
        lambda s, a: s.add_shift(a.staff, a.starts_at, a.ends_at,
                                 a.notes or ""))
    add("shift-list", "list shifts",
        [_opt("--staff", type=int), _opt("--since"),
         _opt("--until")],
        lambda s, a: s.list_shifts(a.staff, a.since, a.until))
    add("shift-delete", "delete a shift", [_id_arg()],
        lambda s, a: s.delete_shift(a.id))
    add("payroll", "payroll report",
        [_opt("--staff", type=int), _opt("--since"),
         _opt("--until")],
        lambda s, a: s.payroll(a.staff, a.since, a.until))
    # Watch registry
    add("watch-add", "register a watch/clock",
        [_opt("--customer", type=int), _opt("--tag"),
         _opt("--kind"), _opt("--brand"), _opt("--model"),
         _opt("--caliber"), _opt("--movement-type"),
         _opt("--serial"), _opt("--case-material"),
         _opt("--strap-type"), _opt("--condition"),
         _opt("--condition-notes"), _opt("--photo-notes"),
         _money_opt("--insurance"), _opt("--fragile",
                                         action="store_true"),
         _opt("--acknowledged", action="store_true"),
         _opt("--notes")],
        lambda s, a: s.add_watch(
            customer_id=a.customer, tag_code=a.tag,
            kind=a.kind or "wristwatch", brand=a.brand or "",
            model=a.model or "", caliber=a.caliber or "",
            movement_type=a.movement_type or "automatic",
            serial=a.serial or "",
            case_material=a.case_material or "stainless_steel",
            strap_type=a.strap_type or "",
            condition=a.condition or "good",
            condition_notes=a.condition_notes or "",
            photo_notes=a.photo_notes or "",
            insurance_value_cents=a.insurance or 0,
            fragile=a.fragile, acknowledged=a.acknowledged,
            notes=a.notes or ""))
    add("watch-list", "list registered watches/clocks",
        [_opt("--customer", type=int), _opt("--status"),
         _opt("--search")],
        lambda s, a: s.list_watches(a.customer, a.status,
                                    a.search or ""))
    add("watch-show", "show one watch/clock", [_id_arg()],
        lambda s, a: s.get_watch(a.id))
    add("watch-update", "update a watch/clock record",
        [_id_arg(), _opt("--brand"), _opt("--model"),
         _opt("--caliber"), _opt("--movement-type"),
         _opt("--serial"), _opt("--case-material"),
         _opt("--strap-type"), _opt("--condition"),
         _opt("--condition-notes"), _opt("--photo-notes"),
         _money_opt("--insurance"),
         _opt("--acknowledged", action="store_true"),
         _opt("--notes")],
        lambda s, a: s.update_watch(a.id, **{
            k: v for k, v in {
                "brand": a.brand, "model": a.model,
                "caliber": a.caliber,
                "movement_type": a.movement_type,
                "serial": a.serial,
                "case_material": a.case_material,
                "strap_type": a.strap_type,
                "condition": a.condition,
                "condition_notes": a.condition_notes,
                "photo_notes": a.photo_notes,
                "insurance_value_cents": a.insurance,
                "acknowledged": a.acknowledged or None,
                "notes": a.notes}.items() if v is not None}))
    add("watch-find-serial", "find a watch by serial number",
        [_opt("--serial", required=True)],
        lambda s, a: s.find_watch_by_serial(a.serial))
    add("watch-find-tag", "find a watch by tag",
        [_opt("--tag", required=True)],
        lambda s, a: s.find_watch_by_tag(a.tag))
    add("watch-history", "service history by watch id or serial",
        [_opt("--id", type=int), _opt("--serial")],
        lambda s, a: s.watch_service_history(
            watch_id=a.id, serial=a.serial))
    # Jobs
    add("job-create", "intake a repair job",
        [_opt("--customer", type=int, required=True),
         _opt("--item", type=_json_arg, action="append"),
         _opt("--service", action="append"),
         _opt("--kind", default="wristwatch"),
         _opt("--brand", default=""), _opt("--model", default=""),
         _opt("--caliber", default=""),
         _opt("--movement-type", default="automatic"),
         _opt("--serial", default=""),
         _opt("--condition", default="good"),
         _opt("--condition-notes", default=""),
         _opt("--photo-notes", default=""),
         _money_opt("--insurance"),
         _opt("--fragile", action="store_true"),
         _opt("--acknowledged", action="store_true"),
         _opt("--rush", default="standard"),
         _opt("--discount-bps", type=int),
         _opt("--deposit-percent", type=int),
         _opt("--currency"), _opt("--promised"),
         _opt("--notes"),
         _opt("--deposit", action="store_true")],
        _job_create)
    add("job-list", "list jobs",
        [_opt("--status"), _opt("--customer", type=int),
         _opt("--overdue", action="store_true"), _opt("--search")],
        lambda s, a: s.list_jobs(a.status, a.customer, a.overdue,
                                 a.search or ""))
    add("job-show", "show a job in full", [_id_arg()],
        lambda s, a: s.job_detail(a.id))
    add("job-advance", "advance a job in the pipeline",
        [_id_arg(), _opt("--to")],
        lambda s, a: s.advance_job(a.id, a.to))
    add("job-approve-estimate",
        "record customer estimate approval",
        [_id_arg(), _opt("--approved-by", default="customer"),
         _opt("--on")],
        lambda s, a: s.approve_estimate(a.id, a.approved_by, a.on))
    add("job-qc", "record timing/water QC (pass/fail)",
        [_id_arg(), _opt("--result", required=True,
                         choices=("pass", "fail")),
         _opt("--staff", type=int), _opt("--notes"),
         _opt("--rate", type=int, default=0),
         _opt("--amplitude", type=int, default=0),
         _opt("--beat-error-x10", type=int, default=0),
         _opt("--water-test", default="not_tested")],
        lambda s, a: s.record_qc(
            a.id, a.result, staff_id=a.staff, notes=a.notes or "",
            rate_seconds_per_day=a.rate,
            amplitude_deg=a.amplitude,
            beat_error_x10_ms=a.beat_error_x10,
            water_test=a.water_test))
    add("job-qc-list", "list QC records",
        [_opt("--job", type=int)],
        lambda s, a: s.list_qc_records(a.job))
    add("job-pickup", "hand a ready job to the customer",
        [_id_arg(), _opt("--item", type=int, action="append"),
         _opt("--allow-account", action="store_true")],
        lambda s, a: s.pickup_job(a.id, a.item, a.allow_account))
    add("job-cancel", "cancel a job before bench work",
        [_id_arg()], lambda s, a: s.cancel_job(a.id))
    add("job-line-add", "add a service line before bench work",
        [_opt("--job", type=int, required=True),
         _opt("--item", type=int, required=True),
         _opt("--service"), _opt("--description"),
         _money_opt("--unit-price"),
         _opt("--quantity", type=int, default=1),
         _opt("--category")],
        lambda s, a: s.add_job_line(a.job, a.item, {
            k: v for k, v in {
                "service_code": a.service,
                "description": a.description,
                "unit_cents": a.unit_price,
                "quantity": a.quantity,
                "category": a.category}.items()
            if v is not None}))
    add("job-line-remove", "remove a service line",
        [_opt("--job", type=int, required=True),
         _opt("--line", type=int, required=True)],
        lambda s, a: s.remove_job_line(a.job, a.line))
    add("job-discount", "set a job discount",
        [_id_arg(), _opt("--discount-bps", type=int),
         _money_opt("--discount-fixed")],
        lambda s, a: s.set_job_discount(
            a.id, a.discount_bps, a.discount_fixed))
    add("job-rush", "set rush level before bench work",
        [_id_arg(), _opt("--rush", required=True)],
        lambda s, a: s.set_job_rush(a.id, a.rush))
    add("job-promised", "change the promised date",
        [_id_arg(), _opt("--promised", required=True)],
        lambda s, a: s.set_job_promised(a.id, a.promised))
    add("job-notes", "replace job notes",
        [_id_arg(), _opt("--notes", required=True)],
        lambda s, a: s.update_job_notes(a.id, a.notes))
    add("job-find-claim", "find a job by claim number",
        [_opt("--claim", required=True)],
        lambda s, a: s.find_by_claim(a.claim))
    add("job-find-tag", "find a job by item tag",
        [_opt("--tag", required=True)],
        lambda s, a: s.find_by_tag(a.tag))
    add("job-warranty", "warranty status of a job", [_id_arg()],
        lambda s, a: s.warranty_status(a.id))
    add("job-warranty-rework",
        "open a free warranty rework ticket", [_id_arg(),
                                               _opt("--notes")],
        lambda s, a: s.create_warranty_rework(a.id,
                                              a.notes or ""))
    add("job-unclaimed-list", "ready jobs past free storage",
        [_opt("--as-of")],
        lambda s, a: s.unclaimed_jobs(a.as_of))
    add("job-mark-unclaimed", "mark a ready job unclaimed",
        [_id_arg()], lambda s, a: s.mark_unclaimed(a.id))
    add("job-warning", "record an unclaimed-items warning",
        [_id_arg(), _opt("--method", default="phone"),
         _opt("--notes"), _opt("--warned-on")],
        lambda s, a: s.record_warning(a.id, a.method,
                                      a.notes or "", a.warned_on))
    add("job-warnings", "list warnings",
        [_opt("--job", type=int)],
        lambda s, a: s.list_warnings(a.job))
    add("job-dispose", "dispose of an unclaimed job", [_id_arg()],
        lambda s, a: s.dispose_unclaimed(a.id))
    add("job-storage-accrue", "accrue storage fees",
        [_opt("--as-of")],
        lambda s, a: s.accrue_storage_fees(a.as_of))
    add("item-lost", "mark an item lost",
        [_id_arg(), _opt("--notes")],
        lambda s, a: s.mark_item_lost(a.id, a.notes or ""))
    add("item-damaged", "mark an item damaged",
        [_id_arg(), _opt("--notes")],
        lambda s, a: s.mark_item_damaged(a.id, a.notes or ""))
    # Assignments
    add("assign", "assign a staff member to a job stage",
        [_opt("--job", type=int, required=True),
         _opt("--staff", type=int, required=True),
         _opt("--stage", default="other"), _opt("--notes")],
        lambda s, a: s.assign_staff(a.job, a.staff, a.stage,
                                    a.notes or ""))
    add("assignment-start", "start a bench assignment",
        [_id_arg(), _opt("--at")],
        lambda s, a: s.start_assignment(a.id, a.at))
    add("assignment-finish", "finish a bench assignment",
        [_id_arg(), _opt("--at"),
         _opt("--minutes", type=int)],
        lambda s, a: s.finish_assignment(a.id, a.at, a.minutes))
    add("assignment-cancel", "cancel a bench assignment",
        [_id_arg()], lambda s, a: s.cancel_assignment(a.id))
    add("assignment-list", "list bench assignments",
        [_opt("--job", type=int), _opt("--staff", type=int),
         _opt("--status")],
        lambda s, a: s.list_assignments(a.job, a.staff, a.status))
    # Inventory
    add("inventory-add", "add a parts/retail item",
        [_opt("--sku", required=True),
         _opt("--name", required=True), _opt("--category"),
         _opt("--unit"), _opt("--quantity", type=int),
         _opt("--reorder-level", type=int),
         _money_opt("--cost"), _money_opt("--retail-price"),
         _opt("--supplier"), _opt("--notes")],
        lambda s, a: s.add_inventory_item(
            a.sku, a.name, category=a.category or "other",
            unit=a.unit or "piece", quantity=a.quantity or 0,
            reorder_level=a.reorder_level or 0,
            cost_cents=a.cost or 0,
            retail_price_cents=a.retail_price or 0,
            supplier=a.supplier or "", notes=a.notes or ""))
    add("inventory-list", "list inventory",
        [_opt("--low-stock", action="store_true"),
         _opt("--category"),
         _opt("--include-inactive", action="store_true")],
        lambda s, a: s.list_inventory(
            a.low_stock, a.category, a.include_inactive))
    add("inventory-show", "show one item", [_id_arg()],
        lambda s, a: s.get_inventory_item(a.id))
    add("inventory-find", "find an item by SKU",
        [_opt("--sku", required=True)],
        lambda s, a: s.find_inventory_by_sku(a.sku))
    add("inventory-update", "update an item",
        [_id_arg(), _opt("--name"), _opt("--category"),
         _opt("--unit"), _opt("--reorder-level", type=int),
         _money_opt("--cost"), _money_opt("--retail-price"),
         _opt("--supplier"), _opt("--notes"),
         _opt("--reactivate", action="store_true")],
        lambda s, a: s.update_inventory_item(a.id, **{
            k: v for k, v in {
                "name": a.name, "category": a.category,
                "unit": a.unit,
                "reorder_level": a.reorder_level,
                "cost_cents": a.cost,
                "retail_price_cents": a.retail_price,
                "supplier": a.supplier, "notes": a.notes,
                "reactivate": a.reactivate or None}.items()
            if v is not None}))
    add("inventory-deactivate", "deactivate an item", [_id_arg()],
        lambda s, a: s.deactivate_inventory_item(a.id))
    add("inventory-adjust", "adjust stock by a delta",
        [_id_arg(), _opt("--delta", type=int, required=True),
         _opt("--reason", default="adjust"), _opt("--notes")],
        lambda s, a: s.adjust_stock(a.id, a.delta, a.reason,
                                    a.notes or ""))
    add("inventory-receive", "receive stock",
        [_id_arg(), _opt("--quantity", type=int, required=True),
         _opt("--notes")],
        lambda s, a: s.receive_stock(a.id, a.quantity,
                                     a.notes or ""))
    add("inventory-consume", "consume a part on a job",
        [_opt("--job", type=int, required=True),
         _opt("--item", type=int, required=True),
         _opt("--quantity", type=int, default=1),
         _opt("--notes")],
        lambda s, a: s.consume_material(
            a.job, a.item, a.quantity, a.notes or ""))
    add("inventory-low-stock", "items at/below reorder level", [],
        lambda s, a: s.low_stock_items())
    add("inventory-moves", "stock move history",
        [_opt("--item", type=int), _opt("--job", type=int)],
        lambda s, a: s.list_stock_moves(a.item, a.job))
    # Money
    add("payment-add", "record a job payment",
        [_opt("--job", type=int, required=True),
         _money_opt("--amount", required=True),
         _opt("--kind", default="payment",
              choices=("deposit", "payment")),
         _opt("--method", default="cash"),
         _opt("--gift-card"), _opt("--staff", type=int),
         _opt("--paid-on"), _opt("--idempotency-key"),
         _opt("--notes")],
        lambda s, a: s.add_payment(
            a.amount, job_id=a.job, kind=a.kind, method=a.method,
            gift_card_code=a.gift_card, staff_id=a.staff,
            paid_on=a.paid_on,
            idempotency_key=a.idempotency_key,
            notes=a.notes or ""))
    add("deposit-collect", "collect the deposit due on a job",
        [_opt("--job", type=int, required=True),
         _money_opt("--amount"),
         _opt("--method", default="cash"),
         _opt("--gift-card"), _opt("--staff", type=int),
         _opt("--idempotency-key")],
        lambda s, a: s.collect_deposit(
            a.job, a.amount, method=a.method,
            gift_card_code=a.gift_card, staff_id=a.staff,
            idempotency_key=a.idempotency_key))
    add("payment-list", "list payments",
        [_opt("--job", type=int), _opt("--customer", type=int),
         _opt("--kind")],
        lambda s, a: s.list_payments(a.job, a.customer, a.kind))
    add("account-settle", "settle a customer's account balance",
        [_opt("--customer", type=int, required=True),
         _money_opt("--amount"),
         _opt("--method", default="cash"),
         _opt("--staff", type=int), _opt("--idempotency-key")],
        lambda s, a: s.settle_account(
            a.customer, a.amount, method=a.method,
            staff_id=a.staff,
            idempotency_key=a.idempotency_key))
    add("refund-add", "refund a job payment (same route back)",
        [_opt("--job", type=int, required=True),
         _money_opt("--amount", required=True),
         _opt("--method", default="cash"), _opt("--reason"),
         _opt("--gift-card"), _opt("--staff", type=int),
         _opt("--refunded-on"), _opt("--idempotency-key")],
        lambda s, a: s.add_refund(
            a.job, a.amount, method=a.method,
            reason=a.reason or "", gift_card_code=a.gift_card,
            staff_id=a.staff, refunded_on=a.refunded_on,
            idempotency_key=a.idempotency_key))
    add("refund-list", "list refunds",
        [_opt("--job", type=int), _opt("--sale", type=int)],
        lambda s, a: s.list_refunds(a.job, a.sale))
    add("payout-list", "list cash payouts (claims, gift refunds)",
        [_opt("--kind")],
        lambda s, a: s.list_payouts(a.kind))
    # Invoices
    add("invoice-create", "invoice a job or retail sale",
        [_opt("--job", type=int), _opt("--sale", type=int),
         _opt("--notes")],
        lambda s, a: s.create_invoice(a.job, a.sale,
                                      a.notes or ""))
    add("invoice-list", "list invoices",
        [_opt("--job", type=int), _opt("--status"),
         _opt("--customer", type=int)],
        lambda s, a: s.list_invoices(a.job, a.status,
                                     a.customer))
    add("invoice-show", "show an invoice with lines", [_id_arg()],
        lambda s, a: s.invoice_detail(a.id))
    add("invoice-void", "void an invoice (number retired)",
        [_id_arg()], lambda s, a: s.void_invoice(a.id))
    add("invoice-pay", "mark an invoice paid", [_id_arg()],
        lambda s, a: s.pay_invoice(a.id))
    # Retail
    add("retail-sell", "sell straps / retail products",
        [_opt("--line", action="append",
              help="SKU or SKU:QTY, repeatable"),
         _opt("--lines", type=_json_arg),
         _opt("--customer", type=int),
         _opt("--discount-bps", type=int),
         _opt("--method", default="cash"),
         _opt("--gift-card"), _opt("--staff", type=int),
         _opt("--currency"), _opt("--notes")],
        lambda s, a: s.create_retail_sale(
            a.lines or _parse_sku_lines(a.line),
            customer_id=a.customer,
            discount_bps=a.discount_bps or 0, method=a.method,
            gift_card_code=a.gift_card, staff_id=a.staff,
            currency=a.currency, notes=a.notes or ""))
    add("retail-list", "list retail sales",
        [_opt("--customer", type=int), _opt("--status")],
        lambda s, a: s.list_retail_sales(a.customer, a.status))
    add("retail-show", "show a retail sale", [_id_arg()],
        lambda s, a: s.sale_detail(a.id))
    add("retail-return", "return items from a retail sale",
        [_id_arg(), _opt("--line", action="append",
                         help="SKU or SKU:QTY, repeatable"),
         _opt("--lines", type=_json_arg),
         _opt("--method"),
         _opt("--no-restock", action="store_true"),
         _opt("--gift-card"), _opt("--staff", type=int)],
        lambda s, a: s.return_retail_items(
            a.id, a.lines or _parse_sku_lines(a.line),
            method=a.method, restock=not a.no_restock,
            gift_card_code=a.gift_card, staff_id=a.staff))
    # Gift cards
    add("giftcard-issue", "sell/issue a gift card",
        [_money_opt("--amount", required=True),
         _opt("--customer", type=int), _opt("--code"),
         _opt("--currency"), _opt("--method", default="cash"),
         _opt("--staff", type=int), _opt("--expires-on"),
         _opt("--notes"), _opt("--idempotency-key")],
        lambda s, a: s.issue_gift_card(
            a.amount, customer_id=a.customer, code=a.code,
            currency=a.currency, method=a.method,
            staff_id=a.staff, expires_on=a.expires_on,
            notes=a.notes or "",
            idempotency_key=a.idempotency_key))
    add("giftcard-list", "list gift cards",
        [_opt("--status"), _opt("--customer", type=int)],
        lambda s, a: s.list_gift_cards(a.status, a.customer))
    add("giftcard-show", "show a gift card", [_id_arg()],
        lambda s, a: s.get_gift_card(a.id))
    add("giftcard-balance", "gift card balance by code",
        [_opt("--code", required=True)],
        lambda s, a: s.gift_card_balance(a.code))
    add("giftcard-ledger", "gift card ledger",
        [_opt("--id", type=int), _opt("--code")],
        lambda s, a: s.gift_card_ledger(a.id, a.code))
    add("giftcard-adjust", "adjust a gift card balance",
        [_id_arg(), _money_opt("--delta", required=True),
         _opt("--notes")],
        lambda s, a: s.adjust_gift_card(a.id, a.delta,
                                        a.notes or ""))
    add("giftcard-cancel", "cancel a gift card",
        [_id_arg(),
         _opt("--refund-unused", action="store_true"),
         _opt("--method", default="cash")],
        lambda s, a: s.cancel_gift_card(a.id, a.refund_unused,
                                        a.method))
    add("giftcard-expire", "expire gift cards past their date",
        [_opt("--as-of")],
        lambda s, a: s.expire_gift_cards(a.as_of))
    # Claims
    add("claim-add", "open a damage/loss claim",
        [_opt("--job", type=int, required=True),
         _opt("--kind", required=True),
         _opt("--description", required=True),
         _money_opt("--amount", required=True),
         _opt("--item", type=int), _opt("--notes")],
        lambda s, a: s.add_claim(
            a.job, a.kind, a.description, a.amount,
            item_id=a.item, notes=a.notes or ""))
    add("claim-list", "list claims",
        [_opt("--status"), _opt("--job", type=int)],
        lambda s, a: s.list_claims(a.status, a.job))
    add("claim-show", "show a claim", [_id_arg()],
        lambda s, a: s.get_claim(a.id))
    add("claim-status", "move a claim through its workflow",
        [_id_arg(), _opt("--status", required=True),
         _money_opt("--approved")],
        lambda s, a: s.set_claim_status(a.id, a.status,
                                        a.approved))
    add("claim-pay", "pay an approved claim",
        [_id_arg(), _money_opt("--amount"),
         _opt("--method", default="cash")],
        lambda s, a: s.pay_claim(a.id, a.amount, a.method))
    # Expenses
    add("expense-add", "record an expense",
        [_opt("--category", required=True),
         _money_opt("--amount", required=True),
         _opt("--description"), _opt("--spent-on"),
         _opt("--currency")],
        lambda s, a: s.add_expense(
            a.category, a.amount,
            description=a.description or "",
            spent_on=a.spent_on, currency=a.currency))
    add("expense-list", "list expenses",
        [_opt("--category"), _opt("--since"), _opt("--until")],
        lambda s, a: s.list_expenses(a.category, a.since,
                                     a.until))
    add("expense-delete", "delete an expense", [_id_arg()],
        lambda s, a: s.delete_expense(a.id))
    # Reports (18)
    add("report-summary", "shop summary", [_opt("--date")],
        lambda s, a: _reports(s).summary(a.date))
    add("report-pipeline", "jobs by pipeline stage", [],
        lambda s, a: _reports(s).pipeline())
    add("report-overdue", "overdue and unclaimed jobs",
        [_opt("--date")],
        lambda s, a: _reports(s).overdue(a.date))
    add("report-revenue-by-service", "revenue by service category",
        [_opt("--since"), _opt("--until")],
        lambda s, a: _reports(s).revenue_by_service(
            a.since, a.until))
    add("report-revenue-by-month", "net collected by month", [],
        lambda s, a: _reports(s).revenue_by_month())
    add("report-customer-balances", "balances by customer/currency",
        [], lambda s, a: _reports(s).customer_balances())
    add("report-profit", "cash-basis profit summary",
        [_opt("--month")],
        lambda s, a: _reports(s).profit_summary(a.month))
    add("report-turnaround", "intake-to-ready turnaround", [],
        lambda s, a: _reports(s).turnaround())
    add("report-on-time", "on-time completion rate", [],
        lambda s, a: _reports(s).on_time_rate())
    add("report-staff-workload", "bench workload by staff", [],
        lambda s, a: _reports(s).staff_workload())
    add("report-expenses", "expenses by category",
        [_opt("--month")],
        lambda s, a: _reports(s).expenses_by_category(a.month))
    add("report-end-of-day", "expected till totals for a day",
        [_opt("--date")],
        lambda s, a: _reports(s).end_of_day(a.date))
    add("report-low-stock", "low-stock report", [],
        lambda s, a: _reports(s).low_stock())
    add("report-retail", "retail sales summary",
        [_opt("--month")],
        lambda s, a: _reports(s).retail_summary(a.month))
    add("report-gift-liability", "gift card liability", [],
        lambda s, a: _reports(s).gift_card_liability())
    add("report-warranty-expiring", "warranties expiring soon",
        [_opt("--within-days", type=int, default=30)],
        lambda s, a: _reports(s).warranty_expiring(
            a.within_days))
    add("report-claims", "claims summary", [],
        lambda s, a: _reports(s).claims_summary())
    add("report-inventory-value", "inventory value by category",
        [], lambda s, a: _reports(s).inventory_value())
    # CSV / backup
    add("export-csv", "export an entity as CSV",
        [_opt("--entity", required=True), _opt("--out")],
        _export_csv)
    add("import-csv", "import an entity from CSV",
        [_opt("--entity", required=True),
         _opt("--file", required=True),
         _opt("--skip-duplicates", action="store_true")],
        _import_csv)
    add("backup", "write a validated JSON backup",
        [_opt("--out")], _backup)
    add("restore", "restore a JSON backup",
        [_opt("--file", required=True),
         _opt("--confirm", action="store_true")], _restore)
    return COMMANDS


def build_parser():
    parser = argparse.ArgumentParser(
        prog="watchdesk",
        description="WatchDesk Pro - watch/clock repair shop "
                    "management (local, SQLite).")
    parser.add_argument(
        "--db", default=os.environ.get("WATCHDESK_DB",
                                      "watchdesk.db"),
        help="database file (default watchdesk.db or "
             "$WATCHDESK_DB)")
    parser.add_argument("--version", action="version",
                        version=f"WatchDesk Pro {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    for name, help_text, args, _handler in _build_commands():
        sub = subparsers.add_parser(name, help=help_text)
        for flag, kwargs in args:
            sub.add_argument(flag, **kwargs)
    return parser


def command_count():
    return len(_build_commands())


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    handler = {name: handler for name, _h, _a, handler
               in _build_commands()}[args.command]
    service = None
    try:
        service = WatchService(args.db)
        _convert_money_args(service, args)
        result = handler(service, args)
    except WatchError as exc:
        print(json.dumps(
            {"error": str(exc), "code": exc.code}, indent=2),
            file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError,
            sqlite3.Error) as exc:
        print(json.dumps(
            {"error": str(exc), "code": "IO"}, indent=2),
            file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    if result is not None:
        print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
