"""Command line interface for ShoeDesk Pro.

Every command prints JSON (machine-readable, scriptable). Money
arguments are decimal amounts in the relevant currency (``12.34``),
converted to integer cents by the domain parser — never floats.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

from . import domain as d
from . import io_csv
from .errors import ShoeError, ValidationError
from .reports import Reports
from .services import ShoeService

PIPELINE_ORDER = ("received", "assessed", "in_progress",
                  "quality_check", "ready", "unclaimed",
                  "picked_up")


def _print(value):
    print(json.dumps(value, indent=2, default=str))


def _money(text, currency=None):
    if text is None:
        return None
    return d.parse_money(text, currency=currency)


def _shop_currency(service):
    return service.settings()["currency"]


def _job_currency(service, job_id):
    job = service.store.get("jobs", job_id) if job_id else None
    return job["currency"] if job else _shop_currency(service)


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
                for table in ("customers", "staff",
                              "service_catalog",
                              "inventory_items")}
    if any(existing.values()) and not force:
        raise ShoeError(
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
        for item in data.get("services", []):
            service.add_service(**item)
        for item in data.get("inventory", []):
            service.add_inventory_item(**item)
        counts["staff"] = len(staff_ids)
        counts["services"] = len(data.get("services", []))
        counts["inventory"] = len(data.get("inventory", []))
        customer_count = job_count = 0
        for spec in data.get("customers", []):
            spec = dict(spec)
            jobs = spec.pop("jobs", [])
            customer = service.add_customer(**spec)
            customer_count += 1
            for job_spec in jobs:
                job_spec = dict(job_spec)
                items = job_spec.pop("items")
                advance_to = job_spec.pop("advance_to", "received")
                ready_days_ago = job_spec.pop("ready_days_ago", None)
                deposit = job_spec.pop("deposit", False)
                pay_full = job_spec.pop("pay_in_full", False)
                assign = job_spec.pop("assign", None)
                promised = rel(job_spec.pop("promised_in_days", None))
                intake = rel(-7)
                if ready_days_ago is not None:
                    intake = min(intake, rel(-ready_days_ago - 7))
                job = service.create_job(
                    customer["id"], items,
                    promised_on=promised or None, intake_on=intake,
                    **job_spec)
                job_count += 1
                job_id = job["id"]
                if deposit:
                    service.collect_deposit(job_id, method="card")
                if assign:
                    service.assign_staff(
                        job_id, staff_ids[assign["staff"]],
                        stage=assign.get("stage", "other"))
                # Walk the guarded pipeline to the demo stage.
                stage_index = PIPELINE_ORDER.index(advance_to) \
                    if advance_to in PIPELINE_ORDER else 0
                current = "received"
                for target in PIPELINE_ORDER[1:stage_index + 1]:
                    if target == "unclaimed" \
                            and advance_to != "unclaimed":
                        continue
                    if target == "ready":
                        service.record_qc(job_id, "pass")
                        if ready_days_ago is not None:
                            service.store.update("jobs", job_id, {
                                "ready_on":
                                    rel(-ready_days_ago)})
                    elif target == "unclaimed":
                        service.mark_unclaimed(job_id)
                    elif target == "picked_up":
                        if pay_full:
                            balance = service.job_detail(
                                job_id)["balance_cents"]
                            if balance > 0:
                                service.add_payment(
                                    balance, job_id=job_id,
                                    method="card")
                        service.pickup_job(job_id)
                    else:
                        service.advance_job(job_id, target)
                    current = target
                if pay_full and current != "picked_up":
                    balance = service.job_detail(
                        job_id)["balance_cents"]
                    if balance > 0:
                        service.add_payment(balance, job_id=job_id,
                                            method="card")
        counts["customers"] = customer_count
        counts["jobs"] = job_count
        for expense in data.get("expenses", []):
            expense = dict(expense)
            spent = rel(-expense.pop("spent_days_ago", 0))
            service.add_expense(spent_on=spent, **expense)
        counts["expenses"] = len(data.get("expenses", []))
        service.store.set_setting("demo_seeded", "1")
    return {"seeded": True, "counts": counts}


def _write_file(service, path, text):
    db_path = os.path.abspath(service.store.path) \
        if service.store.path != ":memory:" else None
    if db_path and os.path.abspath(path) == db_path:
        raise ValidationError(
            "refusing to overwrite the live database file", "FILE")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return {"written": path, "bytes": len(text.encode("utf-8"))}


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _parse_json_arg(text, field):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be valid JSON",
                              "JSON") from None


def _job_items_from_args(args):
    if args.item:
        items = []
        for text in args.item:
            parsed = _parse_json_arg(text, "--item")
            if isinstance(parsed, list):
                items.extend(parsed)
            else:
                items.append(parsed)
        return items
    if not args.service:
        raise ValidationError(
            "give --service CODE (repeatable) or --item JSON",
            "REQUIRED")
    lines = [{"service_code": code, "quantity": args.quantity}
             for code in args.service]
    return [{
        "kind": args.kind, "shoe_type": args.shoe_type,
        "brand": args.brand, "size_label": args.size,
        "color": args.color, "material": args.material,
        "condition": args.condition,
        "condition_notes": args.condition_notes,
        "photo_note": args.photo_note,
        "declared_value_cents": args.declared_value_cents,
        "acknowledged": args.acknowledged,
        "tag_code": args.tag or "", "lines": lines,
    }]


def _retail_lines_from_args(args):
    if args.lines_json:
        return _parse_json_arg(args.lines_json, "--lines-json")
    if not args.line:
        raise ValidationError(
            "give --line SKU:QTY (repeatable) or --lines-json",
            "REQUIRED")
    lines = []
    for text in args.line:
        sku, _, qty = text.partition(":")
        lines.append({"sku": sku.strip(),
                      "quantity": int(qty) if qty else 1})
    return lines


def _returns_from_args(args):
    if args.returns_json:
        return _parse_json_arg(args.returns_json, "--returns-json")
    if not args.line:
        raise ValidationError(
            "give --line SKU:QTY (repeatable) or --returns-json",
            "REQUIRED")
    returns = []
    for text in args.line:
        sku, _, qty = text.partition(":")
        returns.append({"sku": sku.strip(),
                        "quantity": int(qty) if qty else 1})
    return returns


def _id_arg(name="id", help_text="record id"):
    return ((name,), {"type": int, "help": help_text})


def _opt(flag, **kwargs):
    return ((flag,), kwargs)


def _flag(flag, help_text=""):
    return ((flag,), {"action": "store_true", "help": help_text})


def _commands():
    """(name, help, [arg specs], handler(service, args)) rows."""
    C = []

    def add(name, help_text, args, handler):
        C.append((name, help_text, args, handler))

    # --- shop setup ---------------------------------------------------
    add("init", "create/open the database and show settings", [],
        lambda s, a: {"database": s.store.path,
                      "settings": s.settings()})
    add("demo", "seed the demo shop (idempotent)",
        [_flag("--force", "seed even into a non-empty database")],
        lambda s, a: seed_demo(s, force=a.force))
    add("version", "show version", [],
        lambda s, a: {"version": __import__(
            "shoedesk").__version__})
    add("settings", "show shop settings", [],
        lambda s, a: s.settings())
    add("settings-set", "update settings (key=value ...)",
        [(("pairs",), {"nargs": "+", "help": "key=value"})],
        lambda s, a: s.update_settings(**dict(
            pair.split("=", 1) if "=" in pair else
            (_ for _ in ()).throw(ValidationError(
                f"expected key=value, got {pair!r}", "SETTING"))
            for pair in a.pairs)))
    add("serve", "start the local dashboard",
        [_opt("--host", default="127.0.0.1"),
         _opt("--port", type=int, default=8773),
         _flag("--open", "open in browser")],
        lambda s, a: _serve(s, a))

    # --- customers ------------------------------------------------------
    add("customer-add", "add a customer",
        [_opt("--name", required=True), _opt("--phone", default=""),
         _opt("--email", default=""), _opt("--address", default=""),
         _opt("--source", default="walk_in",
              choices=d.CUSTOMER_SOURCES),
         _opt("--credit-limit", default=None,
              help="amount, e.g. 200.00"),
         _opt("--notes", default="")],
        lambda s, a: s.add_customer(
            a.name, phone=a.phone, email=a.email,
            address=a.address, source=a.source,
            credit_limit_cents=_money(a.credit_limit,
                                      _shop_currency(s)) or 0,
            notes=a.notes))
    add("customer-list", "list customers",
        [_flag("--include-inactive"), _opt("--search", default="")],
        lambda s, a: s.list_customers(a.include_inactive, a.search))
    add("customer-show", "show one customer", [_id_arg()],
        lambda s, a: s.get_customer(a.id))
    add("customer-update", "update a customer",
        [_id_arg(), _opt("--name"), _opt("--phone"),
         _opt("--email"), _opt("--address"), _opt("--source"),
         _opt("--credit-limit"), _opt("--notes"),
         _flag("--reactivate", "reactivate an inactive customer")],
        lambda s, a: s.update_customer(a.id, **_given(
            a, name="name", phone="phone", email="email",
            address="address", source="source", notes="notes",
            credit_limit_cents=_money(a.credit_limit,
                                      _shop_currency(s)),
            active=True if a.reactivate else None)))
    add("customer-deactivate", "deactivate a customer", [_id_arg()],
        lambda s, a: s.deactivate_customer(a.id))
    add("customer-statement", "full customer statement", [_id_arg()],
        lambda s, a: s.customer_statement(a.id))

    # --- service catalog --------------------------------------------------
    add("service-add", "add a repair service / price code",
        [_opt("--code", required=True), _opt("--name", required=True),
         _opt("--category", default="other",
              choices=d.SERVICE_CATEGORIES),
         _opt("--unit", default="pair", choices=d.PRICE_UNITS),
         _opt("--price", required=True, help="amount, e.g. 45.00"),
         _opt("--turnaround-days", type=int, default=5),
         _opt("--notes", default="")],
        lambda s, a: s.add_service(
            a.code, a.name, category=a.category, unit=a.unit,
            price_cents=_money(a.price, _shop_currency(s)),
            turnaround_days=a.turnaround_days, notes=a.notes))
    add("service-list", "list services",
        [_opt("--category", choices=d.SERVICE_CATEGORIES),
         _flag("--include-inactive")],
        lambda s, a: s.list_services(a.category,
                                     a.include_inactive))
    add("service-show", "show one service", [_id_arg()],
        lambda s, a: s.get_service(a.id))
    add("service-find", "find a service by code",
        [(("code",), {})], lambda s, a: s.find_service(a.code))
    add("service-update", "update a service",
        [_id_arg(), _opt("--name"), _opt("--category"),
         _opt("--unit"), _opt("--price"),
         _opt("--turnaround-days", type=int), _opt("--notes")],
        lambda s, a: s.update_service(a.id, **_given(
            a, name="name", category="category", unit="unit",
            notes="notes", turnaround_days="turnaround_days",
            price_cents=_money(a.price, _shop_currency(s)))))
    add("service-deactivate", "deactivate a service", [_id_arg()],
        lambda s, a: s.deactivate_service(a.id))

    # --- staff / shifts -----------------------------------------------------
    add("staff-add", "add a staff member",
        [_opt("--name", required=True),
         _opt("--role", default="cobbler", choices=d.STAFF_ROLES),
         _opt("--email", default=""), _opt("--phone", default=""),
         _opt("--hourly-rate", default=None),
         _opt("--piece-rate-bps", type=int, default=0),
         _opt("--commission-bps", type=int, default=0),
         _opt("--notes", default="")],
        lambda s, a: s.add_staff(
            a.name, role=a.role, email=a.email, phone=a.phone,
            hourly_rate_cents=_money(a.hourly_rate,
                                     _shop_currency(s)) or 0,
            piece_rate_bps=a.piece_rate_bps,
            commission_bps=a.commission_bps, notes=a.notes))
    add("staff-list", "list staff",
        [_flag("--include-inactive"),
         _opt("--role", choices=d.STAFF_ROLES)],
        lambda s, a: s.list_staff(a.include_inactive, a.role))
    add("staff-show", "show one staff member", [_id_arg()],
        lambda s, a: s.get_staff(a.id))
    add("staff-update", "update a staff member",
        [_id_arg(), _opt("--name"), _opt("--role"),
         _opt("--email"), _opt("--phone"), _opt("--hourly-rate"),
         _opt("--piece-rate-bps", type=int),
         _opt("--commission-bps", type=int), _opt("--notes")],
        lambda s, a: s.update_staff(a.id, **_given(
            a, name="name", role="role", email="email",
            phone="phone", notes="notes",
            piece_rate_bps="piece_rate_bps",
            commission_bps="commission_bps",
            hourly_rate_cents=_money(a.hourly_rate,
                                     _shop_currency(s)))))
    add("staff-deactivate", "deactivate a staff member", [_id_arg()],
        lambda s, a: s.deactivate_staff(a.id))
    add("shift-add", "record a shift",
        [_opt("--staff", type=int, required=True),
         _opt("--starts", required=True), _opt("--ends", required=True),
         _opt("--notes", default="")],
        lambda s, a: s.add_shift(a.staff, a.starts, a.ends, a.notes))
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

    # --- jobs -----------------------------------------------------------------
    add("job-create", "intake a repair job",
        [_opt("--customer", type=int, required=True),
         _opt("--item", action="append", default=[],
              help="item as JSON (repeatable)"),
         _opt("--service", action="append", default=[],
              help="service code (repeatable, single-item form)"),
         _opt("--quantity", type=int, default=1),
         _opt("--kind", default="pair", choices=d.ITEM_KINDS),
         _opt("--shoe-type", default="other",
              choices=d.SHOE_TYPES),
         _opt("--brand", default=""), _opt("--size", default=""),
         _opt("--color", default=""),
         _opt("--material", default="other", choices=d.MATERIALS),
         _opt("--condition", default="good",
              choices=d.ITEM_CONDITIONS),
         _opt("--condition-notes", default=""),
         _opt("--photo-note", default=""),
         _opt("--declared-value-cents", type=int, default=0),
         _flag("--acknowledged",
               "customer acknowledged fragile/damaged state"),
         _opt("--tag", default=""),
         _opt("--rush", default="standard", choices=d.RUSH_LEVELS),
         _opt("--promised"), _opt("--intake"),
         _opt("--currency"),
         _opt("--discount", default=None),
         _opt("--discount-bps", type=int, default=0),
         _opt("--deposit-percent", type=int),
         _opt("--notes", default="")],
        lambda s, a: s.create_job(
            a.customer, _job_items_from_args(a), rush_level=a.rush,
            promised_on=a.promised, intake_on=a.intake,
            currency=a.currency,
            discount_cents=_money(a.discount,
                                  a.currency
                                  or _shop_currency(s)) or 0,
            discount_bps=a.discount_bps,
            deposit_percent=a.deposit_percent, notes=a.notes))
    add("job-list", "list jobs",
        [_opt("--status", choices=d.JOB_STATUSES),
         _opt("--customer", type=int), _flag("--overdue"),
         _flag("--ready"), _opt("--search", default="")],
        lambda s, a: s.list_jobs(a.status, a.customer, a.overdue,
                                 a.ready, a.search))
    add("job-show", "show a job in full", [_id_arg()],
        lambda s, a: s.job_detail(a.id))
    add("job-advance", "advance a job in the pipeline",
        [_id_arg(), _opt("--to", choices=d.JOB_STATUSES)],
        lambda s, a: s.advance_job(a.id, a.to))
    add("job-qc", "record quality check (pass/fail)",
        [_id_arg(), _opt("--result", required=True,
                         choices=d.QC_RESULTS),
         _opt("--staff", type=int), _opt("--notes", default="")],
        lambda s, a: s.record_qc(a.id, a.result, a.staff, a.notes))
    add("job-qc-list", "list QC records",
        [_opt("--job", type=int)],
        lambda s, a: s.list_qc_records(a.job))
    add("job-pickup", "hand a ready job to the customer",
        [_id_arg(), _opt("--items", default="",
                         help="comma-separated item ids"),
         _flag("--allow-account",
               "put the balance on the customer's account")],
        lambda s, a: s.pickup_job(
            a.id,
            [int(x) for x in a.items.split(",") if x.strip()]
            if a.items else None,
            allow_account=a.allow_account))
    add("job-cancel", "cancel a job before bench work", [_id_arg()],
        lambda s, a: s.cancel_job(a.id))
    add("job-line-add", "add a service line before bench work",
        [_id_arg(), _opt("--item", type=int, required=True),
         _opt("--service"), _opt("--description", default=""),
         _opt("--category", default="other"),
         _opt("--quantity", type=int, default=1),
         _opt("--price", default=None)],
        lambda s, a: s.add_job_line(a.id, a.item, {
            "service_code": a.service,
            "description": a.description, "category": a.category,
            "quantity": a.quantity,
            **({"unit_cents": _money(a.price,
                                     _job_currency(s, a.id))}
               if a.price is not None else {})}))
    add("job-line-remove", "remove a service line",
        [_id_arg(), _opt("--line", type=int, required=True)],
        lambda s, a: s.remove_job_line(a.id, a.line))
    add("job-discount", "set a job discount",
        [_id_arg(), _opt("--amount"), _opt("--bps", type=int)],
        lambda s, a: s.set_job_discount(
            a.id, _money(a.amount, _job_currency(s, a.id)), a.bps))
    add("job-rush", "set rush level before bench work",
        [_id_arg(), _opt("--level", required=True,
                         choices=d.RUSH_LEVELS)],
        lambda s, a: s.set_job_rush(a.id, a.level))
    add("job-promised", "change the promised date",
        [_id_arg(), _opt("--date", required=True)],
        lambda s, a: s.set_job_promised(a.id, a.date))
    add("job-notes", "replace job notes",
        [_id_arg(), _opt("--notes", required=True)],
        lambda s, a: s.update_job_notes(a.id, a.notes))
    add("job-find-tag", "find a job by item tag",
        [(("tag",), {})], lambda s, a: s.find_by_tag(a.tag))
    add("job-find-ticket", "find a job by ticket number",
        [(("ticket",), {})],
        lambda s, a: s.find_by_ticket(a.ticket))
    add("job-unclaimed-list", "ready jobs past free storage",
        [_opt("--as-of")], lambda s, a: s.unclaimed_jobs(a.as_of))
    add("job-mark-unclaimed", "mark a ready job unclaimed",
        [_id_arg()], lambda s, a: s.mark_unclaimed(a.id))
    add("job-warning", "record an unclaimed-items warning",
        [_id_arg(), _opt("--method", default="phone",
                         choices=d.WARNING_METHODS),
         _opt("--notes", default=""), _opt("--date")],
        lambda s, a: s.record_warning(a.id, a.method, a.notes,
                                      a.date))
    add("job-warnings", "list warnings",
        [_opt("--job", type=int)],
        lambda s, a: s.list_warnings(a.job))
    add("job-dispose", "dispose of an unclaimed job", [_id_arg()],
        lambda s, a: s.dispose_unclaimed(a.id))
    add("job-storage-accrue", "accrue storage fees",
        [_opt("--as-of")],
        lambda s, a: s.accrue_storage_fees(a.as_of))
    add("item-lost", "mark an item lost",
        [_id_arg("item_id"), _opt("--notes", default="")],
        lambda s, a: s.mark_item_lost(a.item_id, a.notes))
    add("item-damaged", "mark an item damaged",
        [_id_arg("item_id"), _opt("--notes", default="")],
        lambda s, a: s.mark_item_damaged(a.item_id, a.notes))

    # --- bench assignments -------------------------------------------------------
    add("assign", "assign a staff member to a job stage",
        [_opt("--job", type=int, required=True),
         _opt("--staff", type=int, required=True),
         _opt("--stage", default="other",
              choices=d.ASSIGNMENT_STAGES),
         _opt("--notes", default="")],
        lambda s, a: s.assign_staff(a.job, a.staff, a.stage,
                                    a.notes))
    add("assignment-start", "start a bench assignment",
        [_id_arg(), _opt("--at")],
        lambda s, a: s.start_assignment(a.id, a.at))
    add("assignment-finish", "finish a bench assignment",
        [_id_arg(), _opt("--at"),
         _opt("--minutes", type=int)],
        lambda s, a: s.finish_assignment(a.id, a.at, a.minutes))
    add("assignment-cancel", "cancel a bench assignment", [_id_arg()],
        lambda s, a: s.cancel_assignment(a.id))
    add("assignment-list", "list bench assignments",
        [_opt("--job", type=int), _opt("--staff", type=int),
         _opt("--status", choices=d.ASSIGNMENT_STATUSES)],
        lambda s, a: s.list_assignments(a.job, a.staff, a.status))

    # --- inventory ------------------------------------------------------------------
    add("inventory-add", "add a materials/retail item",
        [_opt("--sku", required=True), _opt("--name", required=True),
         _opt("--category", default="other",
              choices=d.INVENTORY_CATEGORIES),
         _opt("--unit", default="piece", choices=d.INVENTORY_UNITS),
         _opt("--quantity", type=int, default=0),
         _opt("--reorder-level", type=int, default=0),
         _opt("--cost", default=None),
         _opt("--retail-price", default=None),
         _opt("--supplier", default=""),
         _opt("--notes", default="")],
        lambda s, a: s.add_inventory_item(
            a.sku, a.name, category=a.category, unit=a.unit,
            quantity=a.quantity, reorder_level=a.reorder_level,
            cost_cents=_money(a.cost, _shop_currency(s)) or 0,
            retail_price_cents=_money(a.retail_price,
                                      _shop_currency(s)) or 0,
            supplier=a.supplier, notes=a.notes))
    add("inventory-list", "list inventory",
        [_flag("--low-stock"),
         _opt("--category", choices=d.INVENTORY_CATEGORIES),
         _flag("--include-inactive")],
        lambda s, a: s.list_inventory(a.low_stock, a.category,
                                      a.include_inactive))
    add("inventory-show", "show one item", [_id_arg()],
        lambda s, a: s.get_item(a.id))
    add("inventory-update", "update an item",
        [_id_arg(), _opt("--name"), _opt("--category"),
         _opt("--unit"), _opt("--reorder-level", type=int),
         _opt("--cost"), _opt("--retail-price"),
         _opt("--supplier"), _opt("--notes")],
        lambda s, a: s.update_inventory_item(a.id, **_given(
            a, name="name", category="category", unit="unit",
            reorder_level="reorder_level", supplier="supplier",
            notes="notes",
            cost_cents=_money(a.cost, _shop_currency(s)),
            retail_price_cents=_money(a.retail_price,
                                      _shop_currency(s)))))
    add("inventory-adjust", "adjust stock by a delta",
        [_id_arg(), _opt("--delta", type=int, required=True),
         _opt("--reason", default="adjust"),
         _opt("--notes", default="")],
        lambda s, a: s.adjust_stock(a.id, a.delta, a.reason,
                                    a.notes))
    add("inventory-receive", "receive stock",
        [_id_arg(), _opt("--quantity", type=int, required=True),
         _opt("--notes", default="")],
        lambda s, a: s.receive_stock(a.id, a.quantity, a.notes))
    add("inventory-consume", "consume material on a job",
        [_opt("--job", type=int, required=True),
         _opt("--item", type=int, required=True),
         _opt("--quantity", type=int, required=True),
         _opt("--notes", default="")],
        lambda s, a: s.consume_material(a.job, a.item, a.quantity,
                                        a.notes))
    add("inventory-low-stock", "items at/below reorder level", [],
        lambda s, a: s.low_stock_items())
    add("inventory-moves", "stock move history",
        [_opt("--item", type=int), _opt("--job", type=int)],
        lambda s, a: s.list_stock_moves(a.item, a.job))

    # --- money ------------------------------------------------------------------------
    add("payment-add", "record a job payment",
        [_opt("--job", type=int, required=True),
         _opt("--amount", required=True),
         _opt("--kind", default="payment",
              choices=("deposit", "payment")),
         _opt("--method", default="cash",
              choices=d.PAYMENT_METHODS),
         _opt("--date"), _opt("--staff", type=int),
         _opt("--idempotency-key"),
         _opt("--gift-card"), _opt("--notes", default="")],
        lambda s, a: s.add_payment(
            _money(a.amount, _job_currency(s, a.job)), job_id=a.job,
            kind=a.kind, method=a.method, paid_on=a.date,
            staff_id=a.staff, idempotency_key=a.idempotency_key,
            gift_card_code=a.gift_card, notes=a.notes))
    add("deposit-collect", "collect the deposit due on a job",
        [_opt("--job", type=int, required=True),
         _opt("--amount"),
         _opt("--method", default="cash",
              choices=d.PAYMENT_METHODS),
         _opt("--staff", type=int), _opt("--idempotency-key"),
         _opt("--gift-card")],
        lambda s, a: s.collect_deposit(
            a.job, _money(a.amount, _job_currency(s, a.job)),
            method=a.method, staff_id=a.staff,
            idempotency_key=a.idempotency_key,
            gift_card_code=a.gift_card))
    add("payment-list", "list payments",
        [_opt("--job", type=int), _opt("--customer", type=int),
         _opt("--kind", choices=d.PAYMENT_KINDS)],
        lambda s, a: s.list_payments(a.job, a.customer, a.kind))
    add("account-settle", "settle a customer's account balance",
        [_opt("--customer", type=int, required=True),
         _opt("--amount", required=True),
         _opt("--method", default="cash"),
         _opt("--staff", type=int)],
        lambda s, a: s.add_payment(
            _money(a.amount, _shop_currency(s)),
            customer_id=a.customer, kind="account_settlement",
            method=a.method, staff_id=a.staff))
    add("refund-add", "refund a job payment (same route back)",
        [_opt("--job", type=int, required=True),
         _opt("--amount", required=True),
         _opt("--method", default="cash",
              choices=d.REFUND_METHODS),
         _opt("--reason", default=""), _opt("--staff", type=int),
         _opt("--date"), _opt("--gift-card")],
        lambda s, a: s.add_refund(
            a.job, _money(a.amount, _job_currency(s, a.job)),
            method=a.method, reason=a.reason, staff_id=a.staff,
            refunded_on=a.date, gift_card_code=a.gift_card))
    add("refund-list", "list refunds", [_opt("--job", type=int)],
        lambda s, a: s.list_refunds(a.job))
    add("payout-list", "list cash payouts (claims, gift refunds)",
        [_opt("--kind", choices=d.PAYOUT_KINDS)],
        lambda s, a: s.list_payouts(a.kind))

    # --- invoices ----------------------------------------------------------------------
    add("invoice-create", "invoice a job or retail sale",
        [_opt("--job", type=int), _opt("--sale", type=int),
         _opt("--date")],
        lambda s, a: s.create_invoice(a.job, a.sale, a.date))
    add("invoice-list", "list invoices",
        [_opt("--job", type=int),
         _opt("--status", choices=d.INVOICE_STATUSES),
         _opt("--customer", type=int)],
        lambda s, a: s.list_invoices(a.job, a.status, a.customer))
    add("invoice-show", "show an invoice with lines", [_id_arg()],
        lambda s, a: s.invoice_detail(a.id))
    add("invoice-void", "void an invoice (number retired)",
        [_id_arg()], lambda s, a: s.void_invoice(a.id))
    add("invoice-pay", "mark an invoice paid", [_id_arg()],
        lambda s, a: s.set_invoice_status(a.id, "paid"))

    # --- retail ---------------------------------------------------------------------------
    add("retail-sell", "sell shoe-care / retail products",
        [_opt("--line", action="append", default=[],
              help="SKU:QTY (repeatable)"),
         _opt("--lines-json"),
         _opt("--customer", type=int), _opt("--staff", type=int),
         _opt("--discount", default=None),
         _opt("--method", default="cash",
              choices=d.PAYMENT_METHODS),
         _opt("--gift-card"), _opt("--currency"),
         _opt("--date"), _opt("--notes", default="")],
        lambda s, a: s.create_retail_sale(
            _retail_lines_from_args(a), customer_id=a.customer,
            staff_id=a.staff,
            discount_cents=_money(a.discount,
                                  a.currency
                                  or _shop_currency(s)) or 0,
            method=a.method, gift_card_code=a.gift_card,
            currency=a.currency, sold_on=a.date, notes=a.notes))
    add("retail-list", "list retail sales",
        [_opt("--customer", type=int),
         _opt("--status", choices=d.RETAIL_SALE_STATUSES)],
        lambda s, a: s.list_retail_sales(a.customer, a.status))
    add("retail-show", "show a retail sale", [_id_arg()],
        lambda s, a: s.sale_detail(a.id))
    add("retail-return", "return items from a retail sale",
        [_id_arg(), _opt("--line", action="append", default=[]),
         _opt("--returns-json"),
         _opt("--method", default="cash",
              choices=d.REFUND_METHODS),
         _opt("--reason", default=""), _flag("--no-restock")],
        lambda s, a: s.return_retail_items(
            a.id, _returns_from_args(a), method=a.method,
            reason=a.reason, restock=not a.no_restock))

    # --- gift cards -------------------------------------------------------------------------
    add("giftcard-issue", "sell/issue a gift card",
        [_opt("--amount", required=True),
         _opt("--customer", type=int), _opt("--currency"),
         _opt("--code"), _opt("--method", default="cash"),
         _opt("--staff", type=int), _opt("--notes", default=""),
         _opt("--expires")],
        lambda s, a: s.issue_gift_card(
            _money(a.amount, a.currency or _shop_currency(s)),
            customer_id=a.customer, currency=a.currency,
            code=a.code, method=a.method, staff_id=a.staff,
            notes=a.notes, expires_on=a.expires))
    add("giftcard-list", "list gift cards",
        [_opt("--status", choices=d.GIFT_CARD_STATUSES),
         _opt("--customer", type=int)],
        lambda s, a: s.list_gift_cards(a.status, a.customer))
    add("giftcard-show", "show a gift card", [_id_arg()],
        lambda s, a: s.get_gift_card(a.id))
    add("giftcard-balance", "gift card balance by code",
        [(("code",), {})], lambda s, a: s.gift_card_balance(a.code))
    add("giftcard-ledger", "gift card ledger",
        [_opt("--card", type=int), _opt("--code")],
        lambda s, a: s.gift_card_ledger(a.card, a.code))
    add("giftcard-cancel", "cancel a gift card",
        [_id_arg(), _flag("--refund-unused"),
         _opt("--method", default="cash")],
        lambda s, a: s.cancel_gift_card(a.id, a.refund_unused,
                                        a.method))
    add("giftcard-expire", "expire gift cards past their date",
        [_opt("--as-of")], lambda s, a: s.expire_gift_cards(a.as_of))

    # --- claims --------------------------------------------------------------------------------
    add("claim-add", "open a damage/loss claim",
        [_opt("--job", type=int, required=True),
         _opt("--kind", default="other", choices=d.CLAIM_KINDS),
         _opt("--description", required=True),
         _opt("--amount", required=True),
         _opt("--item", type=int), _opt("--notes", default="")],
        lambda s, a: s.add_claim(
            a.job, a.kind, a.description,
            _money(a.amount, _job_currency(s, a.job)),
            item_id=a.item, notes=a.notes))
    add("claim-list", "list claims",
        [_opt("--status", choices=d.CLAIM_STATUSES),
         _opt("--job", type=int)],
        lambda s, a: s.list_claims(a.status, a.job))
    add("claim-show", "show a claim", [_id_arg()],
        lambda s, a: s.get_claim(a.id))
    add("claim-status", "move a claim through its workflow",
        [_id_arg(), _opt("--status", required=True,
                         choices=d.CLAIM_STATUSES),
         _opt("--approved")],
        lambda s, a: s.set_claim_status(
            a.id, a.status,
            _money(a.approved,
                   s.get_claim(a.id)["currency"])))
    add("claim-pay", "pay an approved claim",
        [_id_arg(), _opt("--amount"),
         _opt("--method", default="cash")],
        lambda s, a: s.pay_claim(
            a.id, _money(a.amount, s.get_claim(a.id)["currency"]),
            a.method))

    # --- expenses ---------------------------------------------------------------------------------
    add("expense-add", "record an expense",
        [_opt("--category", default="other",
              choices=d.EXPENSE_CATEGORIES),
         _opt("--amount", required=True),
         _opt("--description", default=""),
         _opt("--vendor", default=""), _opt("--currency"),
         _opt("--method", default="cash"), _opt("--date"),
         _opt("--notes", default="")],
        lambda s, a: s.add_expense(
            a.category,
            _money(a.amount, a.currency or _shop_currency(s)),
            description=a.description, vendor=a.vendor,
            currency=a.currency, method=a.method, spent_on=a.date,
            notes=a.notes))
    add("expense-list", "list expenses",
        [_opt("--category", choices=d.EXPENSE_CATEGORIES),
         _opt("--since"), _opt("--until")],
        lambda s, a: s.list_expenses(a.category, a.since, a.until))
    add("expense-delete", "delete an expense", [_id_arg()],
        lambda s, a: s.delete_expense(a.id))

    # --- reports -------------------------------------------------------------------------------------
    add("report-summary", "shop summary", [_opt("--date")],
        lambda s, a: Reports(s).summary(a.date))
    add("report-pipeline", "jobs by pipeline stage", [],
        lambda s, a: Reports(s).pipeline())
    add("report-overdue", "overdue and unclaimed jobs",
        [_opt("--date")], lambda s, a: Reports(s).overdue(a.date))
    add("report-revenue-by-service", "revenue by service category",
        [_opt("--since"), _opt("--until")],
        lambda s, a: Reports(s).revenue_by_service(a.since,
                                                   a.until))
    add("report-revenue-by-month", "net collected by month", [],
        lambda s, a: Reports(s).revenue_by_month())
    add("report-customer-balances", "balances by customer/currency",
        [], lambda s, a: Reports(s).customer_balances())
    add("report-profit", "cash-basis profit summary",
        [_opt("--month")],
        lambda s, a: Reports(s).profit_summary(a.month))
    add("report-turnaround", "intake-to-ready turnaround", [],
        lambda s, a: Reports(s).turnaround())
    add("report-on-time", "on-time completion rate",
        [_opt("--date")],
        lambda s, a: Reports(s).on_time_rate(a.date))
    add("report-staff-workload", "bench workload by staff", [],
        lambda s, a: Reports(s).staff_workload())
    add("report-expenses", "expenses by category",
        [_opt("--month")],
        lambda s, a: Reports(s).expenses_by_category(a.month))
    add("report-end-of-day", "expected till totals for a day",
        [_opt("--date")],
        lambda s, a: Reports(s).end_of_day(a.date))
    add("report-low-stock", "low-stock report", [],
        lambda s, a: Reports(s).low_stock())
    add("report-retail", "retail sales summary",
        [_opt("--month")],
        lambda s, a: Reports(s).retail_summary(a.month))

    # --- import / export / backup ----------------------------------------------------------------------
    for name, exporter in (
            ("export-customers", io_csv.export_customers),
            ("export-services", io_csv.export_services),
            ("export-inventory", io_csv.export_items),
            ("export-expenses", io_csv.export_expenses),
            ("export-jobs", io_csv.export_jobs)):
        add(name, f"{name.replace('-', ' ')} as CSV",
            [_opt("--out", help="write to file instead of stdout")],
            lambda s, a, exporter=exporter: _export(s, a, exporter))
    for name, importer in (
            ("import-customers", io_csv.import_customers),
            ("import-services", io_csv.import_services),
            ("import-inventory", io_csv.import_items),
            ("import-expenses", io_csv.import_expenses)):
        add(name, f"{name.replace('-', ' ')} from CSV",
            [(("path",), {}), _flag("--skip-duplicates")],
            lambda s, a, importer=importer: importer(
                s, _read_file(a.path), a.skip_duplicates))
    add("backup", "write a validated JSON backup",
        [_opt("--out", help="write to file instead of stdout")],
        lambda s, a: _export(s, a, io_csv.backup))
    add("restore", "restore a JSON backup",
        [(("path",), {}),
         _flag("--confirm-wipe",
               "replace existing records")],
        lambda s, a: io_csv.restore(s, _read_file(a.path),
                                    a.confirm_wipe))
    return C


def _given(args, **mapping):
    """Collect update fields the user actually supplied."""
    changes = {}
    for field, source in mapping.items():
        value = getattr(args, source) if isinstance(source, str) \
            else source
        if value is not None:
            changes[field] = value
    return changes


def _export(service, args, exporter):
    text = exporter(service)
    if getattr(args, "out", None):
        return _write_file(service, args.out, text)
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return None


def _serve(service, args):
    from .web import serve
    return {"exit": serve(service, args.host, args.port, args.open)}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="shoedesk",
        description="ShoeDesk Pro - shoe repair shop management")
    parser.add_argument(
        "--db", default=os.environ.get("SHOEDESK_DB",
                                       "shoedesk.db"),
        help="database file (default shoedesk.db or $SHOEDESK_DB)")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    handlers = {}
    for name, help_text, arg_specs, handler in _commands():
        child = sub.add_parser(name, help=help_text)
        for flags, kwargs in arg_specs:
            child.add_argument(*flags, **kwargs)
        handlers[name] = handler
    parser._handlers = handlers
    return parser


def command_names():
    return [name for name, _, _, _ in _commands()]


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    service = None
    try:
        service = ShoeService(args.db)
        result = parser._handlers[args.command](service, args)
        if result is not None:
            _print(result)
        return 0
    except ShoeError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
