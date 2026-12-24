"""BikeDesk Pro command-line interface (130+ commands).

Every command prints JSON (except CSV export / backup, which print
the document, and ``serve``, which starts the localhost dashboard).
Money arguments are integer cents.  Exit code 0 on success, 2 on a
domain/validation error, 1 on unexpected failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from . import __version__
from .errors import BikeDeskError
from .io_csv import backup_json, export_csv, import_csv, restore
from .reports import Reports
from .services import BikeService


def _arg(name, kind="str", default=None, required=False, help=""):
    return (name, kind, default, required, help)


def _json_arg(value, field):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise BikeDeskError(f"{field} must be valid JSON")


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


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
    raise BikeDeskError("examples/demo-data.json not found")


def _coerce_pairs(pairs, int_fields):
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise BikeDeskError(f"expected key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        if key in int_fields:
            try:
                value = int(value)
            except ValueError:
                raise BikeDeskError(f"{key} must be an integer")
        out[key] = value
    return out


# (name, help, [args], handler(service, reports, args) -> JSON-able)
COMMANDS = [
    ('version', 'print version', [],
     lambda s, r, a: {"app": "bikedesk-pro", "version": __version__}),
    ('settings', 'show settings', [],
     lambda s, r, a: s.settings()),
    ('settings-set', 'update settings (key=value pairs)', [_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_settings(**dict(p.split('=',1) for p in a['pairs']))),
    ('summary', 'workshop summary', [],
     lambda s, r, a: r.summary()),
    ('customer-add', 'add a customer', [_arg('name', 'str', None, required=True),_arg('--phone', 'str', ''),_arg('--email', 'str', ''),_arg('--address', 'str', ''),_arg('--credit-limit-cents', 'int', 0),_arg('--currency', 'str', ''),_arg('--notes', 'str', '')],
     lambda s, r, a: s.add_customer(a['name'], phone=a['phone'], email=a['email'], address=a['address'], credit_limit_cents=a['credit_limit_cents'], currency=a['currency'] or None, notes=a['notes'])),
    ('customer-list', 'list customers', [_arg('--search', 'str', ''),_arg('--all', 'bool', False)],
     lambda s, r, a: s.list_customers(active_only=not a['all'], search=a['search'])),
    ('customer-show', 'show a customer', [_arg('customer_id', 'int', None, required=True)],
     lambda s, r, a: s.get_customer(a['customer_id'])),
    ('customer-update', 'update customer fields (key=value)', [_arg('customer_id', 'int', None, required=True),_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_customer(a['customer_id'], **_coerce_pairs(a['pairs'], {'credit_limit_cents'}))),
    ('customer-deactivate', 'deactivate a customer', [_arg('customer_id', 'int', None, required=True)],
     lambda s, r, a: s.deactivate_customer(a['customer_id'])),
    ('customer-reactivate', 'reactivate a customer', [_arg('customer_id', 'int', None, required=True)],
     lambda s, r, a: s.reactivate_customer(a['customer_id'])),
    ('customer-statement', 'customer statement', [_arg('customer_id', 'int', None, required=True)],
     lambda s, r, a: s.customer_statement(a['customer_id'])),
    ('customer-settle', 'settle an on-account balance (cents)', [_arg('customer_id', 'int', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--method', 'str', 'cash'),_arg('--staff-id', 'int', 0),_arg('--gift-card-id', 'int', 0),_arg('--reference', 'str', ''),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.settle_account(a['customer_id'], a['amount_cents'], method=a['method'], staff_id=a['staff_id'], reference=a['reference'], idempotency_key=a['idempotency_key'], gift_card_id=a['gift_card_id'])),
    ('staff-add', 'add a staff member', [_arg('name', 'str', None, required=True),_arg('--role', 'str', 'mechanic'),_arg('--email', 'str', ''),_arg('--phone', 'str', ''),_arg('--hourly-rate-cents', 'int', 0),_arg('--piece-rate-cents', 'int', 0),_arg('--commission-bps', 'int', 0),_arg('--currency', 'str', ''),_arg('--certification', 'str', ''),_arg('--certification-expires-on', 'str', '')],
     lambda s, r, a: s.add_staff(a['name'], role=a['role'], email=a['email'], phone=a['phone'], hourly_rate_cents=a['hourly_rate_cents'], piece_rate_cents=a['piece_rate_cents'], commission_bps=a['commission_bps'], currency=a['currency'] or None, certification=a['certification'], certification_expires_on=a['certification_expires_on'])),
    ('staff-list', 'list staff', [_arg('--all', 'bool', False)],
     lambda s, r, a: s.list_staff(active_only=not a['all'])),
    ('staff-show', 'show a staff member', [_arg('staff_id', 'int', None, required=True)],
     lambda s, r, a: s.get_staff(a['staff_id'])),
    ('staff-update', 'update staff fields (key=value)', [_arg('staff_id', 'int', None, required=True),_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_staff(a['staff_id'], **_coerce_pairs(a['pairs'], {'hourly_rate_cents','piece_rate_cents','commission_bps'}))),
    ('staff-deactivate', 'deactivate a staff member', [_arg('staff_id', 'int', None, required=True)],
     lambda s, r, a: s.deactivate_staff(a['staff_id'])),
    ('staff-reactivate', 'reactivate a staff member', [_arg('staff_id', 'int', None, required=True)],
     lambda s, r, a: s.reactivate_staff(a['staff_id'])),
    ('staff-expiry-warnings', 'certification expiry warnings', [_arg('--as-of', 'str', ''),_arg('--within-days', 'int', 30)],
     lambda s, r, a: s.staff_expiry_warnings(as_of=a['as_of'] or None, within_days=a['within_days'])),
    ('labor-add', 'add a labor catalog item', [_arg('code', 'str', None, required=True),_arg('name', 'str', None, required=True),_arg('--job-kind', 'str', 'general_repair'),_arg('--pricing', 'str', 'flat'),_arg('--flat-cents', 'int', 0),_arg('--hourly-cents', 'int', 0),_arg('--default-minutes', 'int', 60),_arg('--currency', 'str', '')],
     lambda s, r, a: s.add_labor(a['code'], a['name'], job_kind=a['job_kind'], pricing=a['pricing'], flat_cents=a['flat_cents'], hourly_cents=a['hourly_cents'], default_minutes=a['default_minutes'], currency=a['currency'] or None)),
    ('labor-list', 'list labor catalog', [_arg('--all', 'bool', False)],
     lambda s, r, a: s.list_labor(active_only=not a['all'])),
    ('labor-show', 'show a labor item', [_arg('labor_id', 'int', None, required=True)],
     lambda s, r, a: s.get_labor(a['labor_id'])),
    ('labor-update', 'update labor fields (key=value)', [_arg('labor_id', 'int', None, required=True),_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_labor(a['labor_id'], **_coerce_pairs(a['pairs'], {'flat_cents','hourly_cents','default_minutes'}))),
    ('labor-deactivate', 'deactivate a labor item', [_arg('labor_id', 'int', None, required=True)],
     lambda s, r, a: s.deactivate_labor(a['labor_id'])),
    ('part-add', 'add a part', [_arg('sku', 'str', None, required=True),_arg('name', 'str', None, required=True),_arg('--category', 'str', 'other'),_arg('--stock', 'int', 0),_arg('--reorder-point', 'int', 0),_arg('--cost-cents', 'int', 0),_arg('--price-cents', 'int', 0),_arg('--currency', 'str', ''),_arg('--supplier', 'str', '')],
     lambda s, r, a: s.add_part(a['sku'], a['name'], category=a['category'], stock=a['stock'], reorder_point=a['reorder_point'], cost_cents=a['cost_cents'], price_cents=a['price_cents'], currency=a['currency'] or None, supplier=a['supplier'])),
    ('part-list', 'list parts', [_arg('--all', 'bool', False),_arg('--category', 'str', '')],
     lambda s, r, a: s.list_parts(active_only=not a['all'], category=a['category'])),
    ('part-show', 'show a part', [_arg('part_id', 'int', None, required=True)],
     lambda s, r, a: s.get_part(a['part_id'])),
    ('part-by-sku', 'show a part by SKU', [_arg('sku', 'str', None, required=True)],
     lambda s, r, a: s.get_part_by_sku(a['sku'])),
    ('part-update', 'update part fields (key=value)', [_arg('part_id', 'int', None, required=True),_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_part(a['part_id'], **_coerce_pairs(a['pairs'], {'reorder_point','cost_cents','price_cents'}))),
    ('part-deactivate', 'deactivate a part', [_arg('part_id', 'int', None, required=True)],
     lambda s, r, a: s.deactivate_part(a['part_id'])),
    ('part-receive', 'receive stock', [_arg('part_id', 'int', None, required=True),_arg('quantity', 'int', None, required=True),_arg('--notes', 'str', ''),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.receive_stock(a['part_id'], a['quantity'], notes=a['notes'], idempotency_key=a['idempotency_key'])),
    ('part-adjust', 'adjust stock by a signed delta', [_arg('part_id', 'int', None, required=True),_arg('delta', 'int', None, required=True),_arg('--reason', 'str', 'adjust'),_arg('--notes', 'str', '')],
     lambda s, r, a: s.adjust_stock(a['part_id'], a['delta'], reason=a['reason'], notes=a['notes'])),
    ('part-moves', 'stock moves', [_arg('--part-id', 'int', 0)],
     lambda s, r, a: s.stock_moves(a['part_id'])),
    ('part-low-stock', 'parts at or below reorder point', [],
     lambda s, r, a: s.low_stock()),
    ('bike-add', 'register a bike', [_arg('--customer-id', 'int', 0),_arg('--serial', 'str', None, required=True),_arg('--brand', 'str', ''),_arg('--model', 'str', ''),_arg('--type', 'str', 'hybrid'),_arg('--frame-size-cm-x10', 'int', 0),_arg('--wheel-size', 'str', ''),_arg('--color', 'str', ''),_arg('--model-year', 'int', 0),_arg('--declared-value-cents', 'int', 0),_arg('--currency', 'str', ''),_arg('--condition', 'str', 'unknown'),_arg('--status', 'str', 'active'),_arg('--next-service-due', 'str', ''),_arg('--photos', 'str', '')],
     lambda s, r, a: s.add_bike(customer_id=a['customer_id'], serial_number=a['serial'], brand=a['brand'], model=a['model'], bike_type=a['type'], frame_size_cm_x10=a['frame_size_cm_x10'], wheel_size=a['wheel_size'], color=a['color'], model_year=a['model_year'], declared_value_cents=a['declared_value_cents'], currency=a['currency'] or None, condition_grade=a['condition'], status=a['status'], next_service_due=a['next_service_due'], photo_refs=a['photos'])),
    ('bike-list', 'list bikes', [_arg('--all', 'bool', False),_arg('--customer-id', 'int', 0),_arg('--status', 'str', '')],
     lambda s, r, a: s.list_bikes(active_only=not a['all'], customer_id=a['customer_id'], status=a['status'])),
    ('bike-show', 'show a bike', [_arg('bike_id', 'int', None, required=True)],
     lambda s, r, a: s.get_bike(a['bike_id'])),
    ('bike-by-serial', 'show a bike by serial number', [_arg('serial', 'str', None, required=True)],
     lambda s, r, a: s.get_bike_by_serial(a['serial'])),
    ('bike-update', 'update bike fields (key=value)', [_arg('bike_id', 'int', None, required=True),_arg('pairs', 'list', None, required=True)],
     lambda s, r, a: s.update_bike(a['bike_id'], **_coerce_pairs(a['pairs'], {'customer_id','frame_size_cm_x10','model_year','declared_value_cents'}))),
    ('bike-deactivate', 'deactivate a bike', [_arg('bike_id', 'int', None, required=True)],
     lambda s, r, a: s.deactivate_bike(a['bike_id'])),
    ('bike-history', 'bike history', [_arg('bike_id', 'int', None, required=True)],
     lambda s, r, a: s.bike_history(a['bike_id'])),
    ('job-create', 'create a repair job (lines as JSON)', [_arg('customer_id', 'int', None, required=True),_arg('bike_id', 'int', None, required=True),_arg('kind', 'str', None, required=True),_arg('lines', 'str', '[]'),_arg('--currency', 'str', ''),_arg('--promised-on', 'str', ''),_arg('--assigned-staff-id', 'int', 0),_arg('--notes', 'str', '')],
     lambda s, r, a: s.create_job(a['customer_id'], a['bike_id'], a['kind'], _json_arg(a['lines'], 'lines'), currency=a['currency'] or None, promised_on=a['promised_on'], assigned_staff_id=a['assigned_staff_id'], notes=a['notes'])),
    ('job-list', 'list jobs', [_arg('--status', 'str', ''),_arg('--customer-id', 'int', 0),_arg('--bike-id', 'int', 0)],
     lambda s, r, a: s.list_jobs(status=a['status'], customer_id=a['customer_id'], bike_id=a['bike_id'])),
    ('job-show', 'show a job', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.get_job(a['job_id'])),
    ('job-add-line', 'add a labor line (JSON object)', [_arg('job_id', 'int', None, required=True),_arg('line', 'str', None, required=True)],
     lambda s, r, a: s.add_job_line(a['job_id'], _json_arg(a['line'], 'line'))),
    ('job-remove-line', 'remove a labor line', [_arg('job_id', 'int', None, required=True),_arg('line_id', 'int', None, required=True)],
     lambda s, r, a: s.remove_job_line(a['job_id'], a['line_id'])),
    ('job-set-estimate', 'set the estimate (cents)', [_arg('job_id', 'int', None, required=True),_arg('estimate_cents', 'int', None, required=True)],
     lambda s, r, a: s.set_estimate(a['job_id'], a['estimate_cents'])),
    ('job-approve-estimate', 'approve the estimate', [_arg('job_id', 'int', None, required=True),_arg('--approved-by', 'str', ''),_arg('--approved-cents', 'int', 0)],
     lambda s, r, a: s.approve_estimate(a['job_id'], approved_by=a['approved_by'], approved_cents=a['approved_cents'] or None)),
    ('job-collect-deposit', 'collect the deposit', [_arg('job_id', 'int', None, required=True),_arg('--amount-cents', 'int', 0),_arg('--method', 'str', 'cash'),_arg('--staff-id', 'int', 0),_arg('--gift-card-id', 'int', 0),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.collect_deposit(a['job_id'], amount_cents=a['amount_cents'] or None, method=a['method'], staff_id=a['staff_id'], gift_card_id=a['gift_card_id'], idempotency_key=a['idempotency_key'])),
    ('job-advance', 'advance a job (diagnosed/in_repair/quality_check/ready)', [_arg('job_id', 'int', None, required=True),_arg('target', 'str', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.advance_job(a['job_id'], a['target'], as_of=a['as_of'] or None)),
    ('job-hold', 'put a job on hold', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.hold_job(a['job_id'])),
    ('job-resume', 'resume a held job', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.resume_job(a['job_id'])),
    ('job-cancel', 'cancel a job (pre-repair, fully refunded)', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.cancel_job(a['job_id'])),
    ('job-deliver', 'deliver a ready/unclaimed job', [_arg('job_id', 'int', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.deliver_job(a['job_id'], as_of=a['as_of'] or None)),
    ('job-qc-log', 'log a QC check (flags 0/1, safety score 0-100)', [_arg('job_id', 'int', None, required=True),_arg('safety_score', 'int', None, required=True),_arg('--brakes', 'int', 1),_arg('--gears', 'int', 1),_arg('--wheels', 'int', 1),_arg('--torque', 'int', 1),_arg('--test-ride', 'int', 1),_arg('--staff-id', 'int', 0),_arg('--notes', 'str', '')],
     lambda s, r, a: s.log_qc(a['job_id'], a['brakes'], a['gears'], a['wheels'], a['torque'], a['test_ride'], a['safety_score'], staff_id=a['staff_id'], notes=a['notes'])),
    ('job-qc-status', 'QC gate status', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.qc_status(a['job_id'])),
    ('job-consume-parts', 'consume parts on a job (JSON list, all-or-nothing)', [_arg('job_id', 'int', None, required=True),_arg('lines', 'str', None, required=True),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.consume_parts(a['job_id'], _json_arg(a['lines'], 'lines'), idempotency_key=a['idempotency_key'])),
    ('job-return-part', 'return a consumed part to stock', [_arg('job_id', 'int', None, required=True),_arg('job_part_id', 'int', None, required=True),_arg('quantity', 'int', None, required=True)],
     lambda s, r, a: s.return_job_part(a['job_id'], a['job_part_id'], a['quantity'])),
    ('payment-record', 'record a payment on a job/sale', [_arg('target_type', 'str', None, required=True),_arg('target_id', 'int', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--method', 'str', 'cash'),_arg('--staff-id', 'int', 0),_arg('--gift-card-id', 'int', 0),_arg('--reference', 'str', ''),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.record_payment(a['target_type'], a['target_id'], a['amount_cents'], method=a['method'], staff_id=a['staff_id'], reference=a['reference'], idempotency_key=a['idempotency_key'], gift_card_id=a['gift_card_id'])),
    ('payment-refund', 'refund a job/sale payment', [_arg('target_type', 'str', None, required=True),_arg('target_id', 'int', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--method', 'str', 'cash'),_arg('--staff-id', 'int', 0),_arg('--gift-card-id', 'int', 0),_arg('--reference', 'str', ''),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.refund(a['target_type'], a['target_id'], a['amount_cents'], method=a['method'], staff_id=a['staff_id'], reference=a['reference'], idempotency_key=a['idempotency_key'], gift_card_id=a['gift_card_id'])),
    ('payment-list', 'list payments', [_arg('--target-type', 'str', ''),_arg('--target-id', 'int', 0),_arg('--customer-id', 'int', 0)],
     lambda s, r, a: s.list_payments(target_type=a['target_type'], target_id=a['target_id'], customer_id=a['customer_id'])),
    ('gift-issue', 'issue a gift card (cents)', [_arg('amount_cents', 'int', None, required=True),_arg('--currency', 'str', ''),_arg('--code', 'str', ''),_arg('--notes', 'str', ''),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.issue_gift_card(a['amount_cents'], currency=a['currency'] or None, code=a['code'], notes=a['notes'], idempotency_key=a['idempotency_key'])),
    ('gift-list', 'list gift cards', [_arg('--status', 'str', '')],
     lambda s, r, a: s.list_gift_cards(status=a['status'])),
    ('gift-show', 'show a gift card', [_arg('card_id', 'int', None, required=True)],
     lambda s, r, a: s.get_gift_card(a['card_id'])),
    ('gift-by-code', 'show a gift card by code', [_arg('code', 'str', None, required=True)],
     lambda s, r, a: s.get_gift_card_by_code(a['code'])),
    ('gift-ledger', 'gift-card ledger', [_arg('--card-id', 'int', 0)],
     lambda s, r, a: s.gift_ledger(a['card_id'])),
    ('gift-cancel', 'cancel a gift card and pay out its balance', [_arg('card_id', 'int', None, required=True),_arg('--payout-method', 'str', 'cash')],
     lambda s, r, a: s.cancel_gift_card(a['card_id'], payout_method=a['payout_method'])),
    ('gift-expire', 'expire due gift cards', [_arg('--as-of', 'str', '')],
     lambda s, r, a: s.expire_gift_cards(as_of=a['as_of'] or None)),
    ('invoice-issue', 'issue a VAT invoice for a job/sale', [_arg('target_type', 'str', None, required=True),_arg('target_id', 'int', None, required=True),_arg('--amount-cents', 'int', 0),_arg('--notes', 'str', '')],
     lambda s, r, a: s.issue_invoice(a['target_type'], a['target_id'], amount_cents=a['amount_cents'] or None, notes=a['notes'])),
    ('invoice-credit', 'issue a credit note', [_arg('target_type', 'str', None, required=True),_arg('target_id', 'int', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--notes', 'str', '')],
     lambda s, r, a: s.credit_note(a['target_type'], a['target_id'], a['amount_cents'], notes=a['notes'])),
    ('invoice-void', 'void an invoice', [_arg('invoice_id', 'int', None, required=True)],
     lambda s, r, a: s.void_invoice(a['invoice_id'])),
    ('invoice-list', 'list invoices', [_arg('--target-type', 'str', ''),_arg('--target-id', 'int', 0)],
     lambda s, r, a: s.list_invoices(target_type=a['target_type'], target_id=a['target_id'])),
    ('invoice-show', 'show an invoice', [_arg('invoice_id', 'int', None, required=True)],
     lambda s, r, a: s.get_invoice(a['invoice_id'])),
    ('sale-create', 'create a retail sale (lines as JSON)', [_arg('lines', 'str', None, required=True),_arg('--customer-id', 'int', 0),_arg('--currency', 'str', ''),_arg('--discount-cents', 'int', 0),_arg('--discount-bps', 'int', 0),_arg('--staff-id', 'int', 0),_arg('--idempotency-key', 'str', '')],
     lambda s, r, a: s.create_sale(_json_arg(a['lines'], 'lines'), customer_id=a['customer_id'], currency=a['currency'] or None, discount_cents=a['discount_cents'], discount_bps=a['discount_bps'], staff_id=a['staff_id'], idempotency_key=a['idempotency_key'])),
    ('sale-list', 'list retail sales', [_arg('--customer-id', 'int', 0),_arg('--status', 'str', '')],
     lambda s, r, a: s.list_sales(customer_id=a['customer_id'], status=a['status'])),
    ('sale-show', 'show a retail sale', [_arg('sale_id', 'int', None, required=True)],
     lambda s, r, a: s.get_sale(a['sale_id'])),
    ('sale-return', 'return a sale line', [_arg('sale_id', 'int', None, required=True),_arg('sale_line_id', 'int', None, required=True),_arg('quantity', 'int', None, required=True),_arg('--no-restock', 'bool', False),_arg('--refund-method', 'str', 'cash'),_arg('--gift-card-id', 'int', 0)],
     lambda s, r, a: s.return_sale_line(a['sale_id'], a['sale_line_id'], a['quantity'], restock=not a['no_restock'], refund_method=a['refund_method'], gift_card_id=a['gift_card_id'])),
    ('claim-file', 'file a damage/loss claim', [_arg('job_id', 'int', None, required=True),_arg('kind', 'str', None, required=True),_arg('claimed_cents', 'int', None, required=True),_arg('--description', 'str', '')],
     lambda s, r, a: s.file_claim(a['job_id'], a['kind'], a['claimed_cents'], description=a['description'])),
    ('claim-list', 'list claims', [_arg('--job-id', 'int', 0),_arg('--status', 'str', '')],
     lambda s, r, a: s.list_claims(job_id=a['job_id'], status=a['status'])),
    ('claim-show', 'show a claim', [_arg('claim_id', 'int', None, required=True)],
     lambda s, r, a: s.get_claim(a['claim_id'])),
    ('claim-approve', 'approve a claim (cents)', [_arg('claim_id', 'int', None, required=True),_arg('approved_cents', 'int', None, required=True)],
     lambda s, r, a: s.approve_claim(a['claim_id'], a['approved_cents'])),
    ('claim-investigate', 'mark a claim investigating', [_arg('claim_id', 'int', None, required=True)],
     lambda s, r, a: s.investigate_claim(a['claim_id'])),
    ('claim-reject', 'reject a claim', [_arg('claim_id', 'int', None, required=True)],
     lambda s, r, a: s.reject_claim(a['claim_id'])),
    ('claim-pay', 'pay an approved claim', [_arg('claim_id', 'int', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--method', 'str', 'bank')],
     lambda s, r, a: s.pay_claim(a['claim_id'], a['amount_cents'], method=a['method'])),
    ('storage-accrue', 'accrue storage fees', [_arg('job_id', 'int', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.accrue_storage(a['job_id'], as_of=a['as_of'] or None)),
    ('job-mark-unclaimed', 'mark a ready job unclaimed', [_arg('job_id', 'int', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.mark_unclaimed(a['job_id'], as_of=a['as_of'] or None)),
    ('job-warn', 'log a collection warning', [_arg('job_id', 'int', None, required=True),_arg('--channel', 'str', 'email'),_arg('--notes', 'str', ''),_arg('--warned-on', 'str', '')],
     lambda s, r, a: s.warn_customer(a['job_id'], channel=a['channel'], notes=a['notes'], warned_on=a['warned_on'] or None)),
    ('job-warnings', 'list collection warnings', [_arg('job_id', 'int', None, required=True)],
     lambda s, r, a: s.list_warnings(a['job_id'])),
    ('storage-status', 'storage/disposal status', [_arg('job_id', 'int', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.storage_status(a['job_id'], as_of=a['as_of'] or None)),
    ('job-dispose', 'dispose of an unclaimed bike (write-off)', [_arg('job_id', 'int', None, required=True),_arg('--as-of', 'str', '')],
     lambda s, r, a: s.dispose_job(a['job_id'], as_of=a['as_of'] or None)),
    ('reminder-create', 'create a service reminder', [_arg('bike_id', 'int', None, required=True),_arg('due_date', 'str', None, required=True),_arg('--kind', 'str', 'service'),_arg('--notes', 'str', '')],
     lambda s, r, a: s.create_reminder(a['bike_id'], a['due_date'], kind=a['kind'], notes=a['notes'])),
    ('reminder-list', 'list reminders', [_arg('--status', 'str', ''),_arg('--bike-id', 'int', 0)],
     lambda s, r, a: s.list_reminders(status=a['status'], bike_id=a['bike_id'])),
    ('reminder-due', 'due/overdue reminders', [_arg('--as-of', 'str', ''),_arg('--within-days', 'int', -1)],
     lambda s, r, a: s.due_reminders(as_of=a['as_of'] or None, within_days=a['within_days'] if a['within_days'] >= 0 else None)),
    ('reminder-complete', 'complete a reminder', [_arg('reminder_id', 'int', None, required=True)],
     lambda s, r, a: s.complete_reminder(a['reminder_id'])),
    ('reminder-dismiss', 'dismiss a reminder', [_arg('reminder_id', 'int', None, required=True)],
     lambda s, r, a: s.complete_reminder(a['reminder_id'], dismiss=True)),
    ('assignment-assign', 'assign a mechanic stage', [_arg('job_id', 'int', None, required=True),_arg('staff_id', 'int', None, required=True),_arg('--stage', 'str', 'general'),_arg('--piece-rate-cents', 'int', -1),_arg('--rework', 'bool', False)],
     lambda s, r, a: s.assign_mechanic(a['job_id'], a['staff_id'], stage=a['stage'], piece_rate_cents=a['piece_rate_cents'] if a['piece_rate_cents'] >= 0 else None, is_rework=a['rework'])),
    ('assignment-start', 'start an assignment', [_arg('assignment_id', 'int', None, required=True)],
     lambda s, r, a: s.start_assignment(a['assignment_id'])),
    ('assignment-finish', 'finish an assignment', [_arg('assignment_id', 'int', None, required=True),_arg('--minutes', 'int', 0)],
     lambda s, r, a: s.finish_assignment(a['assignment_id'], minutes=a['minutes'])),
    ('assignment-cancel', 'cancel an assignment', [_arg('assignment_id', 'int', None, required=True)],
     lambda s, r, a: s.cancel_assignment(a['assignment_id'])),
    ('assignment-list', 'list assignments', [_arg('--job-id', 'int', 0),_arg('--staff-id', 'int', 0),_arg('--status', 'str', '')],
     lambda s, r, a: s.list_assignments(job_id=a['job_id'], staff_id=a['staff_id'], status=a['status'])),
    ('shift-add', 'add a shift (minutes from midnight)', [_arg('staff_id', 'int', None, required=True),_arg('work_date', 'str', None, required=True),_arg('start_minute', 'int', None, required=True),_arg('end_minute', 'int', None, required=True)],
     lambda s, r, a: s.add_shift(a['staff_id'], a['work_date'], a['start_minute'], a['end_minute'])),
    ('shift-list', 'list shifts', [_arg('--staff-id', 'int', 0),_arg('--date-from', 'str', ''),_arg('--date-to', 'str', '')],
     lambda s, r, a: s.list_shifts(staff_id=a['staff_id'], date_from=a['date_from'], date_to=a['date_to'])),
    ('shift-delete', 'delete a shift', [_arg('shift_id', 'int', None, required=True)],
     lambda s, r, a: s.delete_shift(a['shift_id'])),
    ('payroll', 'payroll for a period', [_arg('date_from', 'str', None, required=True),_arg('date_to', 'str', None, required=True)],
     lambda s, r, a: s.payroll(a['date_from'], a['date_to'])),
    ('expense-add', 'add an expense', [_arg('category', 'str', None, required=True),_arg('description', 'str', None, required=True),_arg('amount_cents', 'int', None, required=True),_arg('--currency', 'str', ''),_arg('--spent-on', 'str', ''),_arg('--vendor', 'str', '')],
     lambda s, r, a: s.add_expense(a['category'], a['description'], a['amount_cents'], currency=a['currency'] or None, spent_on=a['spent_on'] or None, vendor=a['vendor'])),
    ('expense-list', 'list expenses', [_arg('--category', 'str', '')],
     lambda s, r, a: s.list_expenses(category=a['category'])),
    ('expense-delete', 'delete an expense', [_arg('expense_id', 'int', None, required=True)],
     lambda s, r, a: s.delete_expense(a['expense_id'])),
    ('report', 'run a named report', [_arg('name', 'str', None, required=True)],
     lambda s, r, a: r.report(a['name'])),
    ('report-revenue', 'revenue report', [_arg('--date-from', 'str', ''),_arg('--date-to', 'str', '')],
     lambda s, r, a: r.revenue(date_from=a['date_from'], date_to=a['date_to'])),
    ('report-jobs', 'jobs report', [],
     lambda s, r, a: r.jobs_report()),
    ('report-wip', 'wip/aging report', [_arg('--as-of', 'str', '')],
     lambda s, r, a: r.wip_report(as_of=a['as_of'] or None)),
    ('report-service-mix', 'service mix report', [],
     lambda s, r, a: r.service_mix()),
    ('report-bikes', 'bike registry report', [],
     lambda s, r, a: r.bike_report()),
    ('report-inventory', 'inventory value report', [],
     lambda s, r, a: r.inventory_report()),
    ('report-technicians', 'technician productivity report', [],
     lambda s, r, a: r.technician_report()),
    ('report-payroll', 'payroll report', [_arg('--date-from', 'str', ''),_arg('--date-to', 'str', '')],
     lambda s, r, a: r.payroll_report(date_from=a['date_from'], date_to=a['date_to'])),
    ('report-gift-cards', 'gift cards report', [],
     lambda s, r, a: r.gift_cards_report()),
    ('report-claims', 'claims report', [],
     lambda s, r, a: r.claims_report()),
    ('report-unclaimed', 'unclaimed/storage report', [_arg('--as-of', 'str', '')],
     lambda s, r, a: r.unclaimed_report(as_of=a['as_of'] or None)),
    ('report-invoices', 'invoices report', [],
     lambda s, r, a: r.invoices_report()),
    ('report-customer-balances', 'customer balances report', [],
     lambda s, r, a: r.customer_balances()),
    ('report-expenses', 'expenses report', [],
     lambda s, r, a: r.expenses_report()),
    ('report-qc', 'QC report', [],
     lambda s, r, a: r.qc_report()),
    ('report-retail', 'retail report', [],
     lambda s, r, a: r.retail_report()),
    ('report-reminders', 'reminders report', [_arg('--as-of', 'str', '')],
     lambda s, r, a: r.reminders_report(as_of=a['as_of'] or None)),
    ('report-end-of-day', 'end of day report', [_arg('--day', 'str', '')],
     lambda s, r, a: r.end_of_day(day=a['day'] or None)),
    ('csv-export', 'export CSV (customers/staff/labor/parts/bikes/expenses)', [_arg('entity', 'str', None, required=True),_arg('--out', 'str', '')],
     lambda s, r, a: _export(s, a)),
    ('csv-import', 'import CSV (all-or-nothing)', [_arg('entity', 'str', None, required=True),_arg('path', 'str', None, required=True)],
     lambda s, r, a: import_csv(s, a['entity'], _read_file(a['path']))),
    ('backup', 'write a JSON backup', [_arg('--out', 'str', '')],
     lambda s, r, a: _backup(s, a)),
    ('restore', 'restore from a JSON backup file', [_arg('path', 'str', None, required=True)],
     lambda s, r, a: restore(s, _read_file(a['path']))),
    ('demo-seed', 'seed the bundled demo data', [_arg('--path', 'str', '')],
     lambda s, r, a: s.demo_seed(json.loads(_read_file(a['path'] or _demo_path())))),
    ('serve', 'start the localhost dashboard', [_arg('--host', 'str', '127.0.0.1'),_arg('--port', 'int', 8765),_arg('--open', 'bool', False)],
     lambda s, r, a: _serve(s, a)),
]


def _export(service, args):
    text = export_csv(service, args["entity"])
    if args["out"]:
        with open(args["out"], "w", encoding="utf-8",
                  newline="") as handle:
            handle.write(text)
        return {"exported": args["entity"], "path": args["out"]}
    sys.stdout.write(text)
    return None


def _backup(service, args):
    text = backup_json(service)
    if args["out"]:
        with open(args["out"], "w", encoding="utf-8") as handle:
            handle.write(text)
        return {"backup": args["out"]}
    sys.stdout.write(text + "\n")
    return None


def _serve(service, args):
    from .web import serve
    server = serve(service, host=args["host"], port=args["port"])
    url = f"http://{args['host']}:{args['port']}/"
    print(f"BikeDesk Pro dashboard at {url} (Ctrl+C to stop)",
          file=sys.stderr)
    if args["open"]:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return {"served": url}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="bikedesk",
        description="BikeDesk Pro - bicycle repair shop "
                    "management (local-first, integer cents)")
    parser.add_argument("--db", default=os.environ.get(
        "BIKEDESK_DB", "bikedesk.db"),
        help="SQLite database path (default bikedesk.db)")
    parser.add_argument("--version", action="version",
                        version=f"bikedesk-pro {__version__}")
    subparsers = parser.add_subparsers(dest="command",
                                       metavar="command")
    for name, help_text, args, handler in COMMANDS:
        sub = subparsers.add_parser(name, help=help_text)
        for arg_name, kind, default, required, arg_help in args:
            kwargs = {"help": arg_help}
            if kind == "int":
                kwargs["type"] = int
            elif kind == "bool":
                kwargs["action"] = "store_true"
            elif kind == "list":
                kwargs["nargs"] = "+"
            if arg_name.startswith("--"):
                kwargs["default"] = default
                if required:
                    kwargs["required"] = True
            sub.add_argument(arg_name, **kwargs)
        sub.set_defaults(handler=handler)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    values = {k: v for k, v in vars(args).items()
              if k not in ("command", "handler", "db")}
    try:
        service = BikeService(args.db)
    except BikeDeskError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}),
              file=sys.stderr)
        return 2
    try:
        result = args.handler(service, Reports(service), values)
    except BikeDeskError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}),
              file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(json.dumps({"error": f"file not found: {exc.filename}",
                          "code": "NOT_FOUND"}), file=sys.stderr)
        return 2
    finally:
        service.close()
    if result is not None:
        print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
