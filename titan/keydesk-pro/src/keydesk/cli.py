"""Command-line interface for KeyDesk Pro.

Every command prints JSON (except CSV export / backup, which print
the file content, and serve, which runs the dashboard), so the shop
is fully scriptable. Money arguments are integer cents. The
database defaults to ``keydesk.db`` in the current folder, or
``--db`` / the ``KEYDESK_DB`` environment variable.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import io_csv
from .errors import KeyDeskError, ValidationError
from .reports import Reports
from .services import KeyService
from .web import serve as serve_dashboard


def _json_arg(value, field):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise ValidationError(f"{field} must be valid JSON")


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _demo_data():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(os.path.join(meipass, "examples",
                                       "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    candidates.append(os.path.join(os.getcwd(), "examples",
                                   "demo-data.json"))
    for path in candidates:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
    raise ValidationError("examples/demo-data.json not found")


# Argument shorthands: (flag, argparse kwargs)
def _req(name, **kw):
    kw.setdefault("required", True)
    return (name, kw)


def _opt(name, default="", **kw):
    kw.setdefault("default", default)
    return (name, kw)


def _int(name, default=0):
    return (name, {"type": int, "default": default})


def _req_int(name):
    return (name, {"type": int, "required": True})


def _flag(name):
    return (name, {"action": "store_true"})


COMMANDS = []


def command(name, help_text, args, func):
    COMMANDS.append((name, help_text, args, func))


# -- shop / data ------------------------------------------------------------
command("init", "create/open the database and show settings", [],
        lambda s, a: {"settings": s.settings()})
command("settings", "show shop settings", [],
        lambda s, a: s.settings())
command("settings-update", "update settings (JSON object)",
        [_req("--values")],
        lambda s, a: s.update_settings(
            **_json_arg(a.values, "values")))
command("demo", "seed the demo shop (idempotent)", [],
        lambda s, a: s.seed_demo(_demo_data()))
command("backup", "print a full JSON backup", [],
        lambda s, a: ("raw", io_csv.backup_json(s)))
command("restore", "restore from a JSON backup file",
        [_req("--file")],
        lambda s, a: io_csv.restore(
            s, json.loads(_read_file(a.file))))
command("export", "export a table as CSV",
        [_req("--kind")],
        lambda s, a: ("raw", io_csv.export_csv(s, a.kind)))
command("import", "import customers/staff/services/inventory CSV",
        [_req("--kind"), _req("--file")],
        lambda s, a: io_csv.import_csv(
            s, a.kind, _read_file(a.file)))
command("serve", "run the localhost read-only dashboard",
        [_int("--port", 8774), _flag("--open")],
        lambda s, a: ("serve", a))

# -- customers ----------------------------------------------------------------
command("customer-add", "add a customer",
        [_req("--name"), _opt("--phone"), _opt("--email"),
         _opt("--address"), _opt("--source", "walk_in"),
         _int("--credit-limit-cents"), _opt("--notes")],
        lambda s, a: s.add_customer(
            a.name, phone=a.phone, email=a.email,
            address=a.address, source=a.source,
            credit_limit_cents=a.credit_limit_cents, notes=a.notes))
command("customer-list", "list customers",
        [_flag("--all"), _opt("--search")],
        lambda s, a: s.list_customers(active_only=not a.all,
                                      search=a.search))
command("customer-show", "show one customer", [_req_int("--id")],
        lambda s, a: s.get_customer(a.id))
command("customer-update", "update a customer (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_customer(
            a.id, **_json_arg(a.fields, "fields")))
command("customer-deactivate", "deactivate a customer",
        [_req_int("--id")],
        lambda s, a: s.deactivate_customer(a.id))
command("customer-statement", "customer jobs/payments/balance",
        [_req_int("--id")],
        lambda s, a: s.customer_statement(a.id))
command("account-settle", "settle money owed on account",
        [_req_int("--customer-id"), _req_int("--amount-cents"),
         _opt("--method", "cash"), _int("--staff-id"),
         _opt("--idempotency-key"), _opt("--reference")],
        lambda s, a: s.settle_account(
            a.customer_id, a.amount_cents, method=a.method,
            staff_id=a.staff_id,
            idempotency_key=a.idempotency_key,
            reference=a.reference))

# -- staff ----------------------------------------------------------------------
command("staff-add", "add a staff member",
        [_req("--name"), _opt("--role", "locksmith"),
         _opt("--email"), _opt("--phone"),
         _int("--hourly-rate-cents"), _int("--piece-rate-bps"),
         _int("--commission-bps"), _opt("--licence-number"),
         _opt("--licence-expires-on"),
         _opt("--insurance-expires-on"), _opt("--notes")],
        lambda s, a: s.add_staff(
            a.name, role=a.role, email=a.email, phone=a.phone,
            hourly_rate_cents=a.hourly_rate_cents,
            piece_rate_bps=a.piece_rate_bps,
            commission_bps=a.commission_bps,
            licence_number=a.licence_number,
            licence_expires_on=a.licence_expires_on,
            insurance_expires_on=a.insurance_expires_on,
            notes=a.notes))
command("staff-list", "list staff", [_flag("--all")],
        lambda s, a: s.list_staff(active_only=not a.all))
command("staff-show", "show one staff member", [_req_int("--id")],
        lambda s, a: s.get_staff(a.id))
command("staff-update", "update staff (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_staff(
            a.id, **_json_arg(a.fields, "fields")))
command("staff-deactivate", "deactivate a staff member",
        [_req_int("--id")], lambda s, a: s.deactivate_staff(a.id))
command("staff-expiry-warnings",
        "licence/insurance expiry warnings", [_opt("--as-of")],
        lambda s, a: s.staff_expiry_warnings(a.as_of or None))

# -- service catalog --------------------------------------------------------------
command("service-add", "add a catalog service",
        [_req("--code"), _req("--name"),
         _opt("--category", "other"), _opt("--unit", "item"),
         _int("--price-cents"), _int("--turnaround-days", 1),
         _opt("--notes")],
        lambda s, a: s.add_service(
            a.code, a.name, category=a.category, unit=a.unit,
            price_cents=a.price_cents,
            turnaround_days=a.turnaround_days, notes=a.notes))
command("service-list", "list catalog services", [_flag("--all")],
        lambda s, a: s.list_services(active_only=not a.all))
command("service-show", "show one service by id or code",
        [_int("--id"), _opt("--code")],
        lambda s, a: s.get_service(a.id) if a.id
        else s.get_service_by_code(a.code))
command("service-update", "update a service (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_service(
            a.id, **_json_arg(a.fields, "fields")))
command("service-deactivate", "deactivate a service",
        [_req_int("--id")], lambda s, a: s.deactivate_service(a.id))

# -- inventory ----------------------------------------------------------------------
command("inventory-add", "add an inventory item / key blank",
        [_req("--sku"), _req("--name"),
         _opt("--category", "other"), _opt("--unit", "piece"),
         _int("--quantity"), _int("--reorder-level"),
         _int("--cost-cents"), _int("--retail-price-cents"),
         _opt("--supplier"), _opt("--keyway-profile"),
         _flag("--restricted"), _opt("--notes")],
        lambda s, a: s.add_inventory_item(
            a.sku, a.name, category=a.category, unit=a.unit,
            quantity=a.quantity, reorder_level=a.reorder_level,
            cost_cents=a.cost_cents,
            retail_price_cents=a.retail_price_cents,
            supplier=a.supplier, keyway_profile=a.keyway_profile,
            restricted=a.restricted, notes=a.notes))
command("inventory-list", "list inventory",
        [_flag("--all"), _flag("--low"), _opt("--category")],
        lambda s, a: s.list_inventory(active_only=not a.all,
                                      low_only=a.low,
                                      category=a.category))
command("inventory-show", "show one item by id or SKU",
        [_int("--id"), _opt("--sku")],
        lambda s, a: s.get_inventory_item(a.id) if a.id
        else s.get_inventory_by_sku(a.sku))
command("inventory-update", "update an item (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_inventory_item(
            a.id, **_json_arg(a.fields, "fields")))
command("inventory-deactivate", "deactivate an item",
        [_req_int("--id")],
        lambda s, a: s.deactivate_inventory_item(a.id))
command("inventory-low-stock", "items at/below reorder level", [],
        lambda s, a: s.low_stock())
command("stock-receive", "receive stock",
        [_req_int("--item-id"), _req_int("--quantity"),
         _opt("--notes")],
        lambda s, a: s.receive_stock(a.item_id, a.quantity,
                                     notes=a.notes))
command("stock-adjust", "adjust stock by a signed delta",
        [_req_int("--item-id"), _req_int("--delta"),
         _opt("--reason", "adjust"), _int("--job-id"),
         _opt("--notes"), _opt("--authorization-note")],
        lambda s, a: s.adjust_stock(
            a.item_id, a.delta, reason=a.reason, job_id=a.job_id,
            notes=a.notes, authorization_note=a.authorization_note))
command("stock-consume", "consume stock on a job",
        [_req_int("--item-id"), _req_int("--quantity"),
         _req_int("--job-id"), _opt("--authorization-note"),
         _opt("--notes")],
        lambda s, a: s.consume_stock(
            a.item_id, a.quantity, a.job_id,
            authorization_note=a.authorization_note, notes=a.notes))
command("stock-moves", "list stock moves",
        [_int("--item-id"), _int("--job-id")],
        lambda s, a: s.list_stock_moves(item_id=a.item_id,
                                        job_id=a.job_id))

# -- master-key systems / registry ---------------------------------------------------
command("master-add", "add a master-key system",
        [_req("--code"), _req("--name"), _int("--customer-id"),
         _opt("--site-address"), _int("--levels", 3),
         _flag("--restricted-blanks"), _opt("--notes")],
        lambda s, a: s.add_master_system(
            a.code, a.name, customer_id=a.customer_id,
            site_address=a.site_address, levels=a.levels,
            restricted_blanks=a.restricted_blanks, notes=a.notes))
command("master-list", "list master-key systems",
        [_flag("--all"), _int("--customer-id")],
        lambda s, a: s.list_master_systems(
            active_only=not a.all, customer_id=a.customer_id))
command("master-show", "show one master-key system",
        [_req_int("--id")], lambda s, a: s.get_master_system(a.id))
command("master-update", "update a system (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_master_system(
            a.id, **_json_arg(a.fields, "fields")))
command("master-deactivate", "deactivate a system",
        [_req_int("--id")],
        lambda s, a: s.deactivate_master_system(a.id))
command("key-issue", "issue a registered key to a holder",
        [_req_int("--system-id"), _req("--level"),
         _req("--holder-name"), _opt("--holder-ref"),
         _opt("--key-code-ref"), _opt("--notes")],
        lambda s, a: s.issue_key(
            a.system_id, a.level, a.holder_name,
            holder_ref=a.holder_ref, key_code_ref=a.key_code_ref,
            notes=a.notes))
command("key-return", "record a key returned", [_req_int("--id")],
        lambda s, a: s.return_key(a.id))
command("key-lost", "record a key lost", [_req_int("--id")],
        lambda s, a: s.report_key_lost(a.id))
command("key-destroy", "record a key destroyed", [_req_int("--id")],
        lambda s, a: s.destroy_key(a.id))
command("key-list", "list the key registry",
        [_int("--system-id"), _opt("--status"), _opt("--holder")],
        lambda s, a: s.list_key_registry(
            system_id=a.system_id, status=a.status,
            holder=a.holder))
command("key-outstanding", "keys currently issued out",
        [_int("--system-id")],
        lambda s, a: s.outstanding_keys(system_id=a.system_id))

# -- jobs ------------------------------------------------------------------------------
command("job-create", "create a job (lines as JSON list)",
        [_req_int("--customer-id"), _req("--kind"),
         _req("--lines"), _opt("--rush-level", "standard"),
         _opt("--currency"), _int("--discount-cents"),
         _int("--discount-bps"), _int("--deposit-percent", -1),
         _opt("--promised-on"), _opt("--site-address"),
         _opt("--key-type"), _opt("--key-origin"),
         _opt("--blank-sku"), _opt("--lock-type"),
         _int("--cylinders-count"), _int("--master-system-id"),
         _opt("--vin"), _opt("--vehicle"),
         _opt("--immobilizer-notes"), _opt("--safe-type"),
         _opt("--safe-opening-method"), _opt("--callout-reason"),
         _int("--travel-fee-cents", -1), _flag("--after-hours"),
         _flag("--id-verified"), _opt("--id-type"),
         _opt("--id-last4"), _opt("--authorization-note"),
         _int("--assigned-staff-id"),
         _int("--declared-value-cents"), _opt("--notes")],
        lambda s, a: s.create_job(
            a.customer_id, a.kind, _json_arg(a.lines, "lines"),
            rush_level=a.rush_level, currency=a.currency,
            discount_cents=a.discount_cents,
            discount_bps=a.discount_bps,
            deposit_percent=None if a.deposit_percent < 0
            else a.deposit_percent,
            promised_on=a.promised_on, site_address=a.site_address,
            key_type=a.key_type, key_origin=a.key_origin,
            blank_sku=a.blank_sku, lock_type=a.lock_type,
            cylinders_count=a.cylinders_count,
            master_system_id=a.master_system_id, vin=a.vin,
            vehicle=a.vehicle,
            immobilizer_notes=a.immobilizer_notes,
            safe_type=a.safe_type,
            safe_opening_method=a.safe_opening_method,
            callout_reason=a.callout_reason,
            travel_fee_cents=None if a.travel_fee_cents < 0
            else a.travel_fee_cents,
            after_hours=a.after_hours, id_verified=a.id_verified,
            id_type=a.id_type, id_last4=a.id_last4,
            authorization_note=a.authorization_note,
            assigned_staff_id=a.assigned_staff_id,
            declared_value_cents=a.declared_value_cents,
            notes=a.notes))
command("job-list", "list jobs",
        [_opt("--status"), _opt("--kind"), _int("--customer-id"),
         _flag("--overdue"), _int("--assigned-staff-id")],
        lambda s, a: s.list_jobs(
            status=a.status, kind=a.kind,
            customer_id=a.customer_id, overdue_only=a.overdue,
            assigned_staff_id=a.assigned_staff_id))
command("job-show", "show one job with lines and money",
        [_req_int("--id")], lambda s, a: s.job_detail(a.id))
command("job-update", "update a job (JSON fields)",
        [_req_int("--id"), _req("--fields")],
        lambda s, a: s.update_job(
            a.id, **_json_arg(a.fields, "fields")))
command("job-line-add", "add a line (JSON object)",
        [_req_int("--job-id"), _req("--line")],
        lambda s, a: s.add_job_line(
            a.job_id, _json_arg(a.line, "line")))
command("job-line-remove", "remove a job line",
        [_req_int("--job-id"), _req_int("--line-id")],
        lambda s, a: s.remove_job_line(a.job_id, a.line_id))
command("job-discount", "set job discount",
        [_req_int("--job-id"), _int("--discount-cents"),
         _int("--discount-bps")],
        lambda s, a: s.set_job_discount(
            a.job_id, discount_cents=a.discount_cents,
            discount_bps=a.discount_bps))
command("job-advance", "advance a job to the next stage",
        [_req_int("--job-id"), _req("--status")],
        lambda s, a: s.advance_job(a.job_id, a.status))
command("job-qc", "record quality check pass/fail",
        [_req_int("--job-id"), _req("--result"),
         _int("--staff-id"), _opt("--notes")],
        lambda s, a: s.record_qc(a.job_id, a.result,
                                 staff_id=a.staff_id, notes=a.notes))
command("job-qc-list", "list QC records", [_int("--job-id")],
        lambda s, a: s.list_qc_records(job_id=a.job_id))
command("job-cancel", "cancel a job (refund money held first)",
        [_req_int("--job-id"), _opt("--reason")],
        lambda s, a: s.cancel_job(a.job_id, reason=a.reason))
command("job-complete", "complete / hand over a ready job",
        [_req_int("--job-id"), _flag("--put-on-account")],
        lambda s, a: s.complete_job(
            a.job_id, put_on_account=a.put_on_account))
command("job-storage-accrue", "accrue unclaimed storage fees",
        [_req_int("--job-id"), _opt("--as-of")],
        lambda s, a: s.accrue_storage(a.job_id,
                                      as_of=a.as_of or None))
command("job-warning-add", "record an unclaimed-item warning",
        [_req_int("--job-id"), _opt("--channel", "phone"),
         _opt("--notes")],
        lambda s, a: s.record_warning(a.job_id, channel=a.channel,
                                      notes=a.notes))
command("job-warnings", "list warnings", [_int("--job-id")],
        lambda s, a: s.list_warnings(job_id=a.job_id))
command("job-dispose", "dispose of an unclaimed job",
        [_req_int("--job-id")], lambda s, a: s.dispose_job(a.job_id))
command("callout-verify-id", "record ID verification on a callout",
        [_req_int("--job-id"), _req("--id-type"),
         _opt("--id-last4"), _opt("--notes")],
        lambda s, a: s.verify_callout_id(
            a.job_id, a.id_type, id_last4=a.id_last4, notes=a.notes))
command("callout-dispatch", "dispatch a callout",
        [_req_int("--job-id"), _int("--staff-id")],
        lambda s, a: s.dispatch_callout(a.job_id,
                                        staff_id=a.staff_id))
command("callout-arrive", "mark callout on site",
        [_req_int("--job-id")],
        lambda s, a: s.arrive_callout(a.job_id))

# -- restricted code records -------------------------------------------------------------
command("code-add", "record a key code / bitting (restricted)",
        [_req_int("--job-id"), _req("--code-ref"),
         _req("--code-value"), _opt("--key-type"),
         _flag("--unrestricted"), _opt("--notes")],
        lambda s, a: s.add_code_record(
            a.job_id, a.code_ref, a.code_value,
            key_type=a.key_type, restricted=not a.unrestricted,
            notes=a.notes))
command("code-list", "list code records (values masked)",
        [_int("--job-id")],
        lambda s, a: s.list_code_records(job_id=a.job_id))
command("code-reveal", "reveal a code (master/manager, logged)",
        [_req_int("--id"), _req_int("--staff-id")],
        lambda s, a: s.reveal_code_record(a.id, a.staff_id))
command("code-access-log", "list code access log",
        [_int("--code-record-id")],
        lambda s, a: s.list_code_access_log(
            code_record_id=a.code_record_id))

# -- money ----------------------------------------------------------------------------------
command("payment-add", "take a payment on a job",
        [_req_int("--job-id"), _req_int("--amount-cents"),
         _opt("--method", "cash"), _opt("--kind", "payment"),
         _int("--staff-id"), _int("--gift-card-id"),
         _opt("--reference"), _opt("--idempotency-key")],
        lambda s, a: s.add_payment(
            a.amount_cents, job_id=a.job_id, method=a.method,
            kind=a.kind, staff_id=a.staff_id,
            gift_card_id=a.gift_card_id, reference=a.reference,
            idempotency_key=a.idempotency_key))
command("deposit-collect", "collect the deposit still due",
        [_req_int("--job-id"), _int("--amount-cents", -1),
         _opt("--method", "cash"), _int("--staff-id"),
         _int("--gift-card-id"), _opt("--reference"),
         _opt("--idempotency-key")],
        lambda s, a: s.collect_deposit(
            a.job_id,
            amount_cents=None if a.amount_cents < 0
            else a.amount_cents,
            method=a.method, staff_id=a.staff_id,
            gift_card_id=a.gift_card_id, reference=a.reference,
            idempotency_key=a.idempotency_key))
command("payment-list", "list payments",
        [_int("--job-id"), _int("--customer-id"),
         _int("--staff-id")],
        lambda s, a: s.list_payments(
            job_id=a.job_id, customer_id=a.customer_id,
            staff_id=a.staff_id))
command("refund", "refund a payment by its original route",
        [_req_int("--payment-id"), _int("--amount-cents", -1),
         _opt("--reason")],
        lambda s, a: s.refund_payment(
            a.payment_id,
            amount_cents=None if a.amount_cents < 0
            else a.amount_cents, reason=a.reason))
command("refund-list", "list refunds", [_int("--job-id")],
        lambda s, a: s.list_refunds(job_id=a.job_id))
command("gift-issue", "sell a gift card / store credit",
        [_req_int("--amount-cents"), _opt("--currency"),
         _opt("--code"), _opt("--method", "cash"),
         _int("--staff-id"), _int("--customer-id"),
         _opt("--idempotency-key"), _opt("--notes")],
        lambda s, a: s.issue_gift_card(
            a.amount_cents, currency=a.currency, code=a.code,
            method=a.method, staff_id=a.staff_id,
            customer_id=a.customer_id,
            idempotency_key=a.idempotency_key, notes=a.notes))
command("gift-list", "list gift cards", [_opt("--status")],
        lambda s, a: s.list_gift_cards(status=a.status))
command("gift-show", "show one gift card by id or code",
        [_int("--id"), _opt("--code")],
        lambda s, a: s.get_gift_card(a.id) if a.id
        else s.get_gift_card_by_code(a.code))
command("gift-cancel", "cancel a card, pay out unused balance",
        [_req_int("--id"), _opt("--method", "cash")],
        lambda s, a: s.cancel_gift_card(a.id, method=a.method))
command("gift-expire", "expire cards past their expiry date",
        [_opt("--as-of")],
        lambda s, a: s.expire_gift_cards(as_of=a.as_of or None))
command("gift-ledger", "gift-card ledger (exactly-once)",
        [_req_int("--id")], lambda s, a: s.gift_card_ledger(a.id))

# -- retail -------------------------------------------------------------------------------------
command("retail-create", "retail sale (lines/payments as JSON)",
        [_req("--lines"), _int("--customer-id"), _opt("--currency"),
         _int("--discount-cents"), _int("--discount-bps"),
         _int("--staff-id"), _opt("--payments", "[]"),
         _opt("--notes"), _opt("--idempotency-key")],
        lambda s, a: s.create_retail_sale(
            _json_arg(a.lines, "lines"),
            customer_id=a.customer_id, currency=a.currency,
            discount_cents=a.discount_cents,
            discount_bps=a.discount_bps, staff_id=a.staff_id,
            payments=_json_arg(a.payments, "payments"),
            notes=a.notes, idempotency_key=a.idempotency_key))
command("retail-list", "list retail sales",
        [_int("--customer-id"), _opt("--status")],
        lambda s, a: s.list_retail_sales(
            customer_id=a.customer_id, status=a.status))
command("retail-show", "show one retail sale", [_req_int("--id")],
        lambda s, a: s.retail_sale_detail(a.id))
command("retail-return", "return items (JSON list)",
        [_req_int("--sale-id"), _req("--returns"),
         _flag("--no-restock")],
        lambda s, a: s.return_retail_items(
            a.sale_id, _json_arg(a.returns, "returns"),
            restock=not a.no_restock))

# -- invoices --------------------------------------------------------------------------------------
command("invoice-issue", "issue a sequential VAT invoice",
        [_int("--job-id"), _int("--retail-sale-id"),
         _opt("--notes")],
        lambda s, a: s.issue_invoice(
            job_id=a.job_id, retail_sale_id=a.retail_sale_id,
            notes=a.notes))
command("invoice-supplementary", "supplementary invoice",
        [_req_int("--parent-id"), _req_int("--amount-cents"),
         _req("--description")],
        lambda s, a: s.supplementary_invoice(
            a.parent_id, a.amount_cents, a.description))
command("invoice-credit", "credit invoice",
        [_req_int("--parent-id"), _req_int("--amount-cents"),
         _req("--description")],
        lambda s, a: s.supplementary_invoice(
            a.parent_id, a.amount_cents, a.description,
            kind="credit"))
command("invoice-void", "void an open invoice (number retired)",
        [_req_int("--id"), _opt("--reason")],
        lambda s, a: s.void_invoice(a.id, reason=a.reason))
command("invoice-list", "list invoices",
        [_opt("--status"), _int("--customer-id"), _int("--job-id")],
        lambda s, a: s.list_invoices(
            status=a.status, customer_id=a.customer_id,
            job_id=a.job_id))
command("invoice-show", "show one invoice", [_req_int("--id")],
        lambda s, a: s.invoice_detail(a.id))

# -- claims / expenses --------------------------------------------------------------------------------
command("claim-add", "open a damage/loss claim",
        [_req_int("--job-id"), _req_int("--claimed-cents"),
         _opt("--kind", "damage"), _opt("--description")],
        lambda s, a: s.add_claim(
            a.job_id, a.claimed_cents, kind=a.kind,
            description=a.description))
command("claim-list", "list claims",
        [_opt("--status"), _int("--job-id")],
        lambda s, a: s.list_claims(status=a.status,
                                   job_id=a.job_id))
command("claim-show", "show one claim", [_req_int("--id")],
        lambda s, a: s.get_claim(a.id))
command("claim-status", "move a claim (approve/reject/...)",
        [_req_int("--id"), _req("--status"),
         _int("--approved-cents", -1)],
        lambda s, a: s.set_claim_status(
            a.id, a.status,
            approved_cents=None if a.approved_cents < 0
            else a.approved_cents))
command("claim-pay", "pay an approved claim",
        [_req_int("--id"), _int("--amount-cents", -1),
         _opt("--method", "cash"), _opt("--reference")],
        lambda s, a: s.pay_claim(
            a.id,
            amount_cents=None if a.amount_cents < 0
            else a.amount_cents, method=a.method,
            reference=a.reference))
command("payout-list", "list payouts (claims, gift refunds)", [],
        lambda s, a: s.list_payouts())
command("expense-add", "record an expense",
        [_req("--category"), _req("--description"),
         _req_int("--amount-cents"), _opt("--currency"),
         _opt("--spent-on"), _opt("--notes")],
        lambda s, a: s.add_expense(
            a.category, a.description, a.amount_cents,
            currency=a.currency, spent_on=a.spent_on, notes=a.notes))
command("expense-list", "list expenses", [_opt("--category")],
        lambda s, a: s.list_expenses(category=a.category))
command("expense-delete", "delete an expense", [_req_int("--id")],
        lambda s, a: s.delete_expense(a.id))

# -- assignments / shifts / payroll ----------------------------------------------------------------------
command("assignment-add", "assign a job stage to staff",
        [_req_int("--job-id"), _req_int("--staff-id"),
         _opt("--stage", "other"), _opt("--notes")],
        lambda s, a: s.assign_job(a.job_id, a.staff_id,
                                  stage=a.stage, notes=a.notes))
command("assignment-start", "start an assignment",
        [_req_int("--id"), _opt("--at")],
        lambda s, a: s.start_assignment(a.id, at=a.at))
command("assignment-finish", "finish an assignment",
        [_req_int("--id"), _opt("--at")],
        lambda s, a: s.finish_assignment(a.id, at=a.at))
command("assignment-cancel", "cancel an assignment",
        [_req_int("--id")],
        lambda s, a: s.cancel_assignment(a.id))
command("assignment-list", "list assignments",
        [_int("--job-id"), _int("--staff-id"), _opt("--status")],
        lambda s, a: s.list_assignments(
            job_id=a.job_id, staff_id=a.staff_id, status=a.status))
command("shift-add", "record a shift (rate snapshotted)",
        [_req_int("--staff-id"), _req("--starts-at"),
         _req("--ends-at"), _opt("--notes")],
        lambda s, a: s.add_shift(a.staff_id, a.starts_at,
                                 a.ends_at, notes=a.notes))
command("shift-list", "list shifts", [_int("--staff-id")],
        lambda s, a: s.list_shifts(staff_id=a.staff_id))
command("shift-delete", "delete a shift", [_req_int("--id")],
        lambda s, a: s.delete_shift(a.id))
command("payroll", "payroll for one staff member",
        [_req_int("--staff-id"), _opt("--from", dest="date_from"),
         _opt("--to", dest="date_to")],
        lambda s, a: s.payroll(a.staff_id, a.date_from, a.date_to))

# -- reports (16) ------------------------------------------------------------------------------------------------
for _name in Reports.REPORT_NAMES:
    _args = []
    if _name in ("revenue", "payroll"):
        _args = [_opt("--from", dest="date_from"),
                 _opt("--to", dest="date_to")]
    elif _name == "end-of-day":
        _args = [_opt("--date")]
    elif _name == "unclaimed":
        _args = [_opt("--as-of")]
    command(f"report-{_name}", f"{_name} report", _args,
            (lambda report_name: lambda s, a: Reports(s).report(
                report_name,
                **({"date_from": a.date_from, "date_to": a.date_to}
                   if report_name in ("revenue", "payroll")
                   else {"day": a.date or None}
                   if report_name == "end-of-day"
                   else {"as_of": a.as_of or None}
                   if report_name == "unclaimed" else {})))(_name))


def build_parser():
    parser = argparse.ArgumentParser(
        prog="keydesk",
        description="KeyDesk Pro — locksmith / key-cutting shop "
                    "management (local-first, SQLite).")
    parser.add_argument(
        "--db", default=os.environ.get("KEYDESK_DB", "keydesk.db"),
        help="database file (default: keydesk.db or $KEYDESK_DB)")
    subparsers = parser.add_subparsers(dest="command",
                                       metavar="command")
    for name, help_text, args, _func in COMMANDS:
        sub = subparsers.add_parser(name, help=help_text)
        for flag, kwargs in args:
            sub.add_argument(flag, **kwargs)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    func = {name: f for name, _h, _a, f in COMMANDS}[args.command]
    service = None
    try:
        service = KeyService(args.db)
        result = func(service, args)
        if isinstance(result, tuple) and result \
                and result[0] == "raw":
            sys.stdout.write(result[1])
            if not result[1].endswith("\n"):
                sys.stdout.write("\n")
        elif isinstance(result, tuple) and result \
                and result[0] == "serve":
            return serve_dashboard(service, port=result[1].port,
                                   open_browser=result[1].open)
        else:
            print(json.dumps(result, indent=1, sort_keys=True,
                             default=str))
        return 0
    except KeyDeskError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}),
              file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc), "code": "IO"}),
              file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())
