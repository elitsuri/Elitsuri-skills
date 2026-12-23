"""JewelDesk Pro command-line interface (100+ commands).

Every command prints JSON (except CSV export / backup, which print
the document, and ``serve``, which starts the localhost dashboard).
Money arguments are integer cents. Exit code 0 on success, 2 on a
domain/validation error, 1 on unexpected failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from . import __version__
from .errors import JewelDeskError
from .io_csv import backup_json, export_csv, import_csv, restore
from .reports import Reports
from .services import JewelService


def _arg(name, kind="str", default=None, required=False, help=""):
    return (name, kind, default, required, help)


def _json_arg(value, field):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise JewelDeskError(f"{field} must be valid JSON")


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
    raise JewelDeskError("examples/demo-data.json not found")


# (name, help, [args], handler(service, reports, args) -> JSON-able)
COMMANDS = [
    ("version", "print version", [],
     lambda s, r, a: {"app": "jeweldesk-pro",
                      "version": __version__}),
    ("settings", "show settings", [], lambda s, r, a: s.settings()),
    ("settings-set", "update settings (key=value pairs)",
     [_arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_settings(
         **dict(p.split("=", 1) for p in a["pairs"]))),
    ("summary", "studio summary", [], lambda s, r, a: r.summary()),
    # customers
    ("customer-add", "add a customer",
     [_arg("name", required=True), _arg("--phone", default=""),
      _arg("--email", default=""), _arg("--address", default=""),
      _arg("--source", default="walk_in"),
      _arg("--credit-limit-cents", "int", 0),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_customer(
         a["name"], phone=a["phone"], email=a["email"],
         address=a["address"], source=a["source"],
         credit_limit_cents=a["credit_limit_cents"],
         notes=a["notes"])),
    ("customer-list", "list customers",
     [_arg("--search", default=""),
      _arg("--all", "bool", False)],
     lambda s, r, a: s.list_customers(
         active_only=not a["all"], search=a["search"])),
    ("customer-show", "show a customer",
     [_arg("customer_id", "int", required=True)],
     lambda s, r, a: s.get_customer(a["customer_id"])),
    ("customer-update", "update customer fields (key=value)",
     [_arg("customer_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_customer(
         a["customer_id"],
         **_coerce_pairs(a["pairs"],
                         {"credit_limit_cents"}))),
    ("customer-deactivate", "deactivate a customer",
     [_arg("customer_id", "int", required=True)],
     lambda s, r, a: s.deactivate_customer(a["customer_id"])),
    ("customer-reactivate", "reactivate a customer",
     [_arg("customer_id", "int", required=True)],
     lambda s, r, a: s.reactivate_customer(a["customer_id"])),
    ("customer-statement", "customer statement",
     [_arg("customer_id", "int", required=True)],
     lambda s, r, a: s.customer_statement(a["customer_id"])),
    ("customer-settle", "settle an on-account balance (cents)",
     [_arg("customer_id", "int", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--reference", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.settle_account(
         a["customer_id"], a["amount_cents"], method=a["method"],
         staff_id=a["staff_id"], reference=a["reference"],
         idempotency_key=a["idempotency_key"])),
    # staff
    ("staff-add", "add a staff member",
     [_arg("name", required=True),
      _arg("--role", default="jeweller"),
      _arg("--email", default=""), _arg("--phone", default=""),
      _arg("--hourly-rate-cents", "int", 0),
      _arg("--piece-rate-bps", "int", 0),
      _arg("--commission-bps", "int", 0),
      _arg("--certification", default=""),
      _arg("--certification-expires-on", default=""),
      _arg("--insurance-expires-on", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_staff(
         a["name"], role=a["role"], email=a["email"],
         phone=a["phone"],
         hourly_rate_cents=a["hourly_rate_cents"],
         piece_rate_bps=a["piece_rate_bps"],
         commission_bps=a["commission_bps"],
         certification=a["certification"],
         certification_expires_on=a["certification_expires_on"],
         insurance_expires_on=a["insurance_expires_on"],
         notes=a["notes"])),
    ("staff-list", "list staff", [_arg("--all", "bool", False)],
     lambda s, r, a: s.list_staff(active_only=not a["all"])),
    ("staff-show", "show a staff member",
     [_arg("staff_id", "int", required=True)],
     lambda s, r, a: s.get_staff(a["staff_id"])),
    ("staff-update", "update staff fields (key=value)",
     [_arg("staff_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_staff(
         a["staff_id"],
         **_coerce_pairs(a["pairs"], {"hourly_rate_cents",
                                      "piece_rate_bps",
                                      "commission_bps"}))),
    ("staff-deactivate", "deactivate a staff member",
     [_arg("staff_id", "int", required=True)],
     lambda s, r, a: s.deactivate_staff(a["staff_id"])),
    ("staff-warnings", "certification/insurance expiry warnings",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.staff_expiry_warnings(a["as_of"] or None)),
    # service catalog
    ("service-add", "add a catalog service",
     [_arg("code", required=True), _arg("name", required=True),
      _arg("--category", default="other"),
      _arg("--unit", default="job"),
      _arg("--price-cents", "int", 0),
      _arg("--turnaround-days", "int", 0),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_service(
         a["code"], a["name"], category=a["category"],
         unit=a["unit"], price_cents=a["price_cents"],
         turnaround_days=a["turnaround_days"], notes=a["notes"])),
    ("service-list", "list catalog services",
     [_arg("--all", "bool", False)],
     lambda s, r, a: s.list_services(active_only=not a["all"])),
    ("service-show", "show a catalog service by code",
     [_arg("code", required=True)],
     lambda s, r, a: s.get_service_by_code(a["code"])),
    ("service-update", "update service fields (key=value)",
     [_arg("service_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_service(
         a["service_id"],
         **_coerce_pairs(a["pairs"], {"price_cents",
                                      "turnaround_days"}))),
    ("service-deactivate", "deactivate a catalog service",
     [_arg("service_id", "int", required=True)],
     lambda s, r, a: s.deactivate_service(a["service_id"])),
    # inventory
    ("inventory-add", "add a materials inventory item",
     [_arg("sku", required=True), _arg("name", required=True),
      _arg("--category", default="other"),
      _arg("--unit", default="piece"),
      _arg("--quantity", "int", 0),
      _arg("--reorder-level", "int", 0),
      _arg("--cost-cents", "int", 0),
      _arg("--retail-price-cents", "int", 0),
      _arg("--supplier", default=""), _arg("--notes", default=""),
      _arg("--metal", default=""), _arg("--purity", default=""),
      _arg("--stone-type", default=""),
      _arg("--carat-hundredths", "int", 0)],
     lambda s, r, a: s.add_inventory_item(
         a["sku"], a["name"], category=a["category"],
         unit=a["unit"], quantity=a["quantity"],
         reorder_level=a["reorder_level"],
         cost_cents=a["cost_cents"],
         retail_price_cents=a["retail_price_cents"],
         supplier=a["supplier"], notes=a["notes"],
         metal_type=a["metal"], purity=a["purity"],
         stone_type=a["stone_type"],
         carat_hundredths=a["carat_hundredths"])),
    ("inventory-list", "list inventory",
     [_arg("--all", "bool", False), _arg("--low", "bool", False),
      _arg("--category", default="")],
     lambda s, r, a: s.list_inventory(
         active_only=not a["all"], low_only=a["low"],
         category=a["category"])),
    ("inventory-show", "show an inventory item by SKU",
     [_arg("sku", required=True)],
     lambda s, r, a: s.get_inventory_by_sku(a["sku"])),
    ("inventory-update", "update inventory fields (key=value)",
     [_arg("item_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_inventory_item(
         a["item_id"],
         **_coerce_pairs(a["pairs"], {"reorder_level", "cost_cents",
                                      "retail_price_cents",
                                      "carat_hundredths"}))),
    ("inventory-deactivate", "deactivate an inventory item",
     [_arg("item_id", "int", required=True)],
     lambda s, r, a: s.deactivate_inventory_item(a["item_id"])),
    ("inventory-adjust", "adjust stock by a signed delta",
     [_arg("item_id", "int", required=True),
      _arg("delta", "int", required=True),
      _arg("--reason", default="adjust"),
      _arg("--job-id", "int", 0), _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.adjust_stock(
         a["item_id"], a["delta"], reason=a["reason"],
         job_id=a["job_id"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("inventory-receive", "receive stock",
     [_arg("item_id", "int", required=True),
      _arg("quantity", "int", required=True),
      _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.receive_stock(
         a["item_id"], a["quantity"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("inventory-consume", "consume material on a job",
     [_arg("item_id", "int", required=True),
      _arg("quantity", "int", required=True),
      _arg("job_id", "int", required=True),
      _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.consume_stock(
         a["item_id"], a["quantity"], a["job_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("inventory-return", "return consumed material to stock",
     [_arg("item_id", "int", required=True),
      _arg("quantity", "int", required=True),
      _arg("job_id", "int", required=True),
      _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.return_stock_to_shelf(
         a["item_id"], a["quantity"], a["job_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("inventory-moves", "list stock moves",
     [_arg("--item-id", "int", 0), _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_stock_moves(a["item_id"], a["job_id"])),
    ("inventory-low", "low-stock materials", [],
     lambda s, r, a: s.low_stock()),
    ("inventory-count", "record a physical stock count",
     [_arg("item_id", "int", required=True),
      _arg("counted_quantity", "int", required=True),
      _arg("--notes", default="")],
     lambda s, r, a: s.stock_count(a["item_id"],
                                   a["counted_quantity"],
                                   notes=a["notes"])),
    # pieces
    ("piece-add", "register a piece",
     [_arg("--customer-id", "int", 0),
      _arg("--type", default="ring", help="piece type"),
      _arg("--brand", default=""),
      _arg("--hallmark-year", "int", 0),
      _arg("--metal", default="gold"),
      _arg("--purity", default=""),
      _arg("--weight-mg", "int", 0),
      _arg("--ring-size-us-x2", "int", 0),
      _arg("--hallmark", default=""),
      _arg("--marks", default=""), _arg("--provenance", default=""),
      _arg("--declared-value-cents", "int", 0),
      _arg("--currency", default=""),
      _arg("--condition", default="unknown"),
      _arg("--condition-report", default=""),
      _arg("--photos", default=""),
      _arg("--status", default="in_studio"),
      _arg("--insurance-expires-on", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_piece(
         customer_id=a["customer_id"], piece_type=a["type"],
         brand=a["brand"], hallmark_year=a["hallmark_year"],
         metal_type=a["metal"],
         purity=a["purity"] or None, weight_mg=a["weight_mg"],
         ring_size_us_x2=a["ring_size_us_x2"],
         hallmark=a["hallmark"],
         identifying_marks=a["marks"],
         provenance_notes=a["provenance"],
         declared_value_cents=a["declared_value_cents"],
         currency=a["currency"], condition_grade=a["condition"],
         condition_report=a["condition_report"],
         photo_refs=a["photos"], status=a["status"],
         insurance_expires_on=a["insurance_expires_on"],
         notes=a["notes"])),
    ("piece-list", "list pieces",
     [_arg("--customer-id", "int", 0), _arg("--status", default=""),
      _arg("--type", default=""), _arg("--search", default=""),
      _arg("--all", "bool", False)],
     lambda s, r, a: s.list_pieces(
         customer_id=a["customer_id"], status=a["status"],
         piece_type=a["type"], active_only=not a["all"],
         search=a["search"])),
    ("piece-show", "show a piece by id",
     [_arg("piece_id", "int", required=True)],
     lambda s, r, a: s.get_piece(a["piece_id"])),
    ("piece-by-tag", "show a piece by tag code",
     [_arg("tag_code", required=True)],
     lambda s, r, a: s.get_piece_by_tag(a["tag_code"])),
    ("piece-update", "update piece fields (key=value)",
     [_arg("piece_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_piece(
         a["piece_id"],
         **_coerce_pairs(a["pairs"], {"hallmark_year",
                                      "declared_value_cents",
                                      "customer_id", "weight_mg",
                                      "ring_size_us_x2"}))),
    ("piece-deactivate", "deactivate a piece record",
     [_arg("piece_id", "int", required=True)],
     lambda s, r, a: s.deactivate_piece(a["piece_id"])),
    ("piece-history", "piece service history",
     [_arg("piece_id", "int", required=True)],
     lambda s, r, a: s.piece_history(a["piece_id"])),
    ("piece-insurance-warnings", "insurance expiry warnings",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.piece_insurance_warnings(
         a["as_of"] or None)),
    # appraisals
    ("appraisal-add", "record an appraisal/valuation",
     [_arg("piece_id", "int", required=True),
      _arg("value_cents", "int", required=True),
      _arg("--purpose", default="insurance"),
      _arg("--currency", default=""),
      _arg("--appraiser", default=""),
      _arg("--appraised-on", default=""),
      _arg("--expires-on", default=""),
      _arg("--basis", default=""), _arg("--job-id", "int", 0),
      _arg("--update-declared", "bool", False)],
     lambda s, r, a: s.add_appraisal(
         a["piece_id"], a["value_cents"], purpose=a["purpose"],
         currency=a["currency"], appraiser=a["appraiser"],
         appraised_on=a["appraised_on"],
         expires_on=a["expires_on"], basis_notes=a["basis"],
         job_id=a["job_id"],
         update_declared=a["update_declared"])),
    ("appraisal-list", "list appraisals",
     [_arg("--piece-id", "int", 0), _arg("--customer-id", "int", 0)],
     lambda s, r, a: s.list_appraisals(a["piece_id"],
                                       a["customer_id"])),
    ("appraisal-latest", "latest appraisal for a piece",
     [_arg("piece_id", "int", required=True)],
     lambda s, r, a: s.latest_appraisal(a["piece_id"])),
    ("appraisal-history", "valuation history for a piece",
     [_arg("piece_id", "int", required=True)],
     lambda s, r, a: s.valuation_history(a["piece_id"])),
    ("appraisal-warnings", "appraisal expiry warnings",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.appraisal_expiry_warnings(
         a["as_of"] or None)),
    # jobs
    ("job-create", "open a repair job (lines as JSON)",
     [_arg("customer_id", "int", required=True),
      _arg("piece_id", "int", required=True),
      _arg("kind", required=True),
      _arg("lines_json", required=True,
           help='e.g. [{"service_code":"OVERHAUL","quantity":1}]'),
      _arg("--currency", default=""),
      _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0),
      _arg("--promised-on", default=""),
      _arg("--site-address", default=""),
      _arg("--staff-id", "int", 0), _arg("--notes", default="")],
     lambda s, r, a: s.create_job(
         a["customer_id"], a["piece_id"], a["kind"],
         _json_arg(a["lines_json"], "lines_json"),
         currency=a["currency"],
         discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"],
         promised_on=a["promised_on"],
         site_address=a["site_address"],
         assigned_staff_id=a["staff_id"], notes=a["notes"])),
    ("job-list", "list jobs",
     [_arg("--status", default=""), _arg("--kind", default=""),
      _arg("--customer-id", "int", 0), _arg("--piece-id", "int", 0),
      _arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_jobs(status=a["status"],
                                 kind=a["kind"],
                                 customer_id=a["customer_id"],
                                 piece_id=a["piece_id"],
                                 staff_id=a["staff_id"])),
    ("job-show", "job detail",
     [_arg("job_id", "int", required=True)],
     lambda s, r, a: s.job_detail(a["job_id"])),
    ("job-by-ticket", "job detail by ticket number",
     [_arg("ticket_number", required=True)],
     lambda s, r, a: s.job_detail(
         s.get_job_by_ticket(a["ticket_number"])["id"])),
    ("job-update", "update job fields (key=value)",
     [_arg("job_id", "int", required=True),
      _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_job(
         a["job_id"],
         **_coerce_pairs(a["pairs"], {"assigned_staff_id",
                                      "estimate_cents"}))),
    ("job-line-add", "add a line (JSON object)",
     [_arg("job_id", "int", required=True),
      _arg("line_json", required=True)],
     lambda s, r, a: s.add_job_line(
         a["job_id"], _json_arg(a["line_json"], "line_json"))),
    ("job-line-remove", "remove a job line",
     [_arg("job_id", "int", required=True),
      _arg("line_id", "int", required=True)],
     lambda s, r, a: s.remove_job_line(a["job_id"], a["line_id"])),
    ("job-discount", "set job discount",
     [_arg("job_id", "int", required=True),
      _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0)],
     lambda s, r, a: s.set_job_discount(
         a["job_id"], discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"])),
    ("job-approve-estimate", "approve the estimate",
     [_arg("job_id", "int", required=True),
      _arg("--approved-cents", "int", None),
      _arg("--approved-by", default="")],
     lambda s, r, a: s.approve_estimate(
         a["job_id"], approved_cents=a["approved_cents"],
         approved_by=a["approved_by"])),
    ("job-reject-estimate", "reject estimate and cancel",
     [_arg("job_id", "int", required=True),
      _arg("--reason", default="")],
     lambda s, r, a: s.reject_estimate(a["job_id"], a["reason"])),
    ("job-advance", "advance job to a pipeline stage",
     [_arg("job_id", "int", required=True),
      _arg("target", required=True)],
     lambda s, r, a: s.advance_job(a["job_id"], a["target"])),
    ("job-hold", "put a job on hold",
     [_arg("job_id", "int", required=True),
      _arg("--reason", default="")],
     lambda s, r, a: s.hold_job(a["job_id"], a["reason"])),
    ("job-resume", "resume a held job",
     [_arg("job_id", "int", required=True)],
     lambda s, r, a: s.resume_job(a["job_id"])),
    ("job-cancel", "cancel a job",
     [_arg("job_id", "int", required=True),
      _arg("--reason", default="")],
     lambda s, r, a: s.cancel_job(a["job_id"], a["reason"])),
    ("job-collect", "collect a ready job",
     [_arg("job_id", "int", required=True),
      _arg("--on-account", "bool", False)],
     lambda s, r, a: s.collect_job(a["job_id"],
                                   put_on_account=a["on_account"])),
    ("job-material-add", "use and bill materials on a job",
     [_arg("job_id", "int", required=True),
      _arg("item_id", "int", required=True),
      _arg("quantity", "int", required=True),
      _arg("--unit-price-cents", "int", None),
      _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.add_material_to_job(
         a["job_id"], a["item_id"], a["quantity"],
         unit_price_cents=a["unit_price_cents"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    # qc
    ("qc-log", "log a QC check (weight/finish/stones/sizing)",
     [_arg("job_id", "int", required=True),
      _arg("weight_variance_mg", "int", required=True),
      _arg("finish_score", "int", required=True),
      _arg("stone_variance", "int", required=True),
      _arg("--sizing-failed", "bool", False),
      _arg("--staff-id", "int", 0), _arg("--logged-on", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.log_qc(
         a["job_id"], a["weight_variance_mg"], a["finish_score"],
         a["stone_variance"],
         sizing_ok=not a["sizing_failed"],
         staff_id=a["staff_id"],
         logged_on=a["logged_on"], notes=a["notes"])),
    ("qc-list", "list QC checks",
     [_arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_qc_logs(a["job_id"])),
    ("qc-status", "QC gate status",
     [_arg("job_id", "int", required=True)],
     lambda s, r, a: s.qc_status(a["job_id"])),
    # unclaimed / storage
    ("stone-add", "record a stone set in a piece",
     [_arg("piece_id", "int", required=True),
      _arg("stone_type", required=True),
      _arg("--carat-hundredths", "int", 0),
      _arg("--count", "int", 1),
      _arg("--setting", default="prong"),
      _arg("--colour", default=""), _arg("--clarity", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_stone(
         a["piece_id"], a["stone_type"],
         carat_hundredths=a["carat_hundredths"], count=a["count"],
         setting=a["setting"], colour=a["colour"],
         clarity=a["clarity"], notes=a["notes"])),
    ("stone-list", "list stones set in pieces",
     [_arg("--piece-id", "int", 0), _arg("--all", "bool", False)],
     lambda s, r, a: s.list_stones(
         a["piece_id"], active_only=not a["all"])),
    ("stone-remove", "remove a stone record from a piece",
     [_arg("stone_id", "int", required=True)],
     lambda s, r, a: s.remove_stone(a["stone_id"])),
    ("metal-quote", "value metal by weight/purity/spot price",
     [_arg("weight_mg", "int", required=True),
      _arg("metal", required=True), _arg("purity", required=True),
      _arg("spot_cents_per_gram", "int", required=True)],
     lambda s, r, a: s.metal_quote(
         a["weight_mg"], a["metal"], a["purity"],
         a["spot_cents_per_gram"])),
    ("piece-metal-value", "metal value of a registered piece",
     [_arg("piece_id", "int", required=True),
      _arg("spot_cents_per_gram", "int", required=True)],
     lambda s, r, a: s.piece_metal_value(
         a["piece_id"], a["spot_cents_per_gram"])),
    ("stone-quote", "price stones by carat and per-carat price",
     [_arg("carat_hundredths", "int", required=True),
      _arg("count", "int", required=True),
      _arg("price_cents_per_carat", "int", required=True)],
     lambda s, r, a: s.stone_quote(
         a["carat_hundredths"], a["count"],
         a["price_cents_per_carat"])),
    ("ring-size", "convert ring sizes US/UK/EU/circumference",
     [_arg("--us-x2", "int", 0), _arg("--uk", default=""),
      _arg("--eu", "int", 0),
      _arg("--circumference-tenths-mm", "int", 0)],
     lambda s, r, a: s.ring_size_convert(
         us_x2=a["us_x2"], uk=a["uk"], eu=a["eu"],
         circumference_tenths_mm=a["circumference_tenths_mm"])),
    ("materials-consume", "consume materials on a job (JSON lines)",
     [_arg("job_id", "int", required=True),
      _arg("lines_json", required=True),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.consume_materials(
         a["job_id"], _json_arg(a["lines_json"], "lines_json"),
         idempotency_key=a["idempotency_key"])),
    ("storage-accrue", "accrue storage fees on a ready job",
     [_arg("job_id", "int", required=True),
      _arg("--as-of", default="")],
     lambda s, r, a: s.accrue_storage(a["job_id"],
                                      a["as_of"] or None)),
    ("job-mark-unclaimed", "mark a ready job unclaimed",
     [_arg("job_id", "int", required=True),
      _arg("--as-of", default="")],
     lambda s, r, a: s.mark_unclaimed(a["job_id"],
                                      a["as_of"] or None)),
    ("warning-add", "record a collection warning",
     [_arg("job_id", "int", required=True),
      _arg("--channel", default="phone"),
      _arg("--notes", default="")],
     lambda s, r, a: s.record_warning(a["job_id"], a["channel"],
                                      a["notes"])),
    ("warning-list", "list collection warnings",
     [_arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_warnings(a["job_id"])),
    ("job-dispose", "dispose of an unclaimed piece",
     [_arg("job_id", "int", required=True),
      _arg("--write-off-balance", "bool", False),
      _arg("--write-off-reason", default="")],
     lambda s, r, a: s.dispose_job(
         a["job_id"],
         write_off_balance=a["write_off_balance"],
         write_off_reason=a["write_off_reason"])),
    ("unclaimed-list", "unclaimed pieces awaiting collection",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.unclaimed_jobs(a["as_of"] or None)),
    # money
    ("payment-add", "take a payment on a job (cents)",
     [_arg("job_id", "int", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0), _arg("--reference", default=""),
      _arg("--gift-card-id", "int", 0),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.add_payment(
         a["amount_cents"], job_id=a["job_id"], method=a["method"],
         staff_id=a["staff_id"], reference=a["reference"],
         gift_card_id=a["gift_card_id"],
         idempotency_key=a["idempotency_key"])),
    ("deposit-collect", "collect the required deposit",
     [_arg("job_id", "int", required=True),
      _arg("--amount-cents", "int", None),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0), _arg("--reference", default=""),
      _arg("--gift-card-id", "int", 0),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.collect_deposit(
         a["job_id"], amount_cents=a["amount_cents"],
         method=a["method"], staff_id=a["staff_id"],
         reference=a["reference"],
         gift_card_id=a["gift_card_id"],
         idempotency_key=a["idempotency_key"])),
    ("payment-list", "list payments",
     [_arg("--job-id", "int", 0), _arg("--customer-id", "int", 0),
      _arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_payments(a["job_id"],
                                     a["customer_id"],
                                     a["staff_id"])),
    ("refund-add", "refund a payment",
     [_arg("payment_id", "int", required=True),
      _arg("--amount-cents", "int", None),
      _arg("--reason", default=""),
      _arg("--gift-card-id", "int", 0)],
     lambda s, r, a: s.refund_payment(
         a["payment_id"], amount_cents=a["amount_cents"],
         reason=a["reason"], gift_card_id=a["gift_card_id"])),
    ("refund-list", "list refunds", [_arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_refunds(a["job_id"])),
    # gift cards
    ("gift-issue", "issue a gift card / store credit",
     [_arg("amount_cents", "int", required=True),
      _arg("--currency", default=""), _arg("--code", default=""),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--expires-on", default=""), _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.issue_gift_card(
         a["amount_cents"], currency=a["currency"], code=a["code"],
         method=a["method"], staff_id=a["staff_id"],
         expires_on=a["expires_on"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("gift-show", "show a gift card",
     [_arg("card_id", "int", required=True)],
     lambda s, r, a: s.get_gift_card(a["card_id"])),
    ("gift-by-code", "show a gift card by code",
     [_arg("code", required=True)],
     lambda s, r, a: s.get_gift_card_by_code(a["code"])),
    ("gift-list", "list gift cards", [_arg("--status", default="")],
     lambda s, r, a: s.list_gift_cards(a["status"])),
    ("gift-ledger", "gift card ledger",
     [_arg("card_id", "int", required=True)],
     lambda s, r, a: s.gift_card_ledger(a["card_id"])),
    ("gift-adjust", "adjust a gift card balance",
     [_arg("card_id", "int", required=True),
      _arg("delta_cents", "int", required=True),
      _arg("reason", required=True)],
     lambda s, r, a: s.adjust_gift_card(a["card_id"],
                                        a["delta_cents"],
                                        a["reason"])),
    ("gift-cancel", "cancel a gift card and pay out the balance",
     [_arg("card_id", "int", required=True),
      _arg("--method", default="cash")],
     lambda s, r, a: s.cancel_gift_card(a["card_id"], a["method"])),
    ("gift-expire", "expire gift cards past their expiry",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.expire_gift_cards(a["as_of"] or None)),
    # retail
    ("retail-create", "retail sale of pieces/materials (lines JSON)",
     [_arg("lines_json", required=True),
      _arg("--customer-id", "int", 0), _arg("--currency", default=""),
      _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0),
      _arg("--staff-id", "int", 0), _arg("--method", default="cash"),
      _arg("--gift-card-id", "int", 0), _arg("--notes", default=""),
      _arg("--idempotency-key", default="")],
     lambda s, r, a: s.create_retail_sale(
         _json_arg(a["lines_json"], "lines_json"),
         customer_id=a["customer_id"], currency=a["currency"],
         discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"], staff_id=a["staff_id"],
         method=a["method"], gift_card_id=a["gift_card_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("retail-show", "retail sale detail",
     [_arg("sale_id", "int", required=True)],
     lambda s, r, a: s.retail_sale_detail(a["sale_id"])),
    ("retail-list", "list retail sales",
     [_arg("--customer-id", "int", 0),
      _arg("--status", default="")],
     lambda s, r, a: s.list_retail_sales(a["customer_id"],
                                         a["status"])),
    ("retail-return", "return retail items (returns JSON)",
     [_arg("sale_id", "int", required=True),
      _arg("returns_json", required=True),
      _arg("--no-restock", "bool", False),
      _arg("--gift-card-id", "int", 0),
      _arg("--refund-method", default="")],
     lambda s, r, a: s.return_retail_items(
         a["sale_id"],
         _json_arg(a["returns_json"], "returns_json"),
         restock=not a["no_restock"],
         gift_card_id=a["gift_card_id"],
         refund_method=a["refund_method"])),
    # invoices
    ("invoice-issue", "issue a VAT invoice for a job or sale",
     [_arg("--job-id", "int", 0), _arg("--sale-id", "int", 0),
      _arg("--notes", default="")],
     lambda s, r, a: s.issue_invoice(job_id=a["job_id"],
                                     retail_sale_id=a["sale_id"],
                                     notes=a["notes"])),
    ("invoice-supplementary", "supplementary invoice",
     [_arg("parent_invoice_id", "int", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--description", default="Supplementary charge"),
      _arg("--notes", default="")],
     lambda s, r, a: s.supplementary_invoice(
         a["parent_invoice_id"], a["amount_cents"],
         description=a["description"], notes=a["notes"])),
    ("invoice-credit", "credit invoice",
     [_arg("parent_invoice_id", "int", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--description", default="Credit"),
      _arg("--notes", default="")],
     lambda s, r, a: s.credit_invoice(
         a["parent_invoice_id"], a["amount_cents"],
         description=a["description"], notes=a["notes"])),
    ("invoice-void", "void an invoice (number never reused)",
     [_arg("invoice_id", "int", required=True),
      _arg("--reason", default="")],
     lambda s, r, a: s.void_invoice(a["invoice_id"], a["reason"])),
    ("invoice-show", "invoice detail",
     [_arg("invoice_id", "int", required=True)],
     lambda s, r, a: s.invoice_detail(a["invoice_id"])),
    ("invoice-by-number", "invoice detail by number",
     [_arg("number", required=True)],
     lambda s, r, a: s.get_invoice_by_number(a["number"])),
    ("invoice-list", "list invoices",
     [_arg("--status", default=""),
      _arg("--customer-id", "int", 0), _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_invoices(a["status"],
                                     a["customer_id"],
                                     a["job_id"])),
    # claims
    ("claim-add", "open a damage/loss claim",
     [_arg("job_id", "int", required=True),
      _arg("claimed_cents", "int", required=True),
      _arg("--kind", default="damage"),
      _arg("--description", default="")],
     lambda s, r, a: s.add_claim(a["job_id"], a["claimed_cents"],
                                 kind=a["kind"],
                                 description=a["description"])),
    ("claim-show", "show a claim",
     [_arg("claim_id", "int", required=True)],
     lambda s, r, a: s.get_claim(a["claim_id"])),
    ("claim-list", "list claims",
     [_arg("--status", default=""), _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_claims(a["status"], a["job_id"])),
    ("claim-investigate", "mark a claim investigating",
     [_arg("claim_id", "int", required=True)],
     lambda s, r, a: s.investigate_claim(a["claim_id"])),
    ("claim-approve", "approve a claim",
     [_arg("claim_id", "int", required=True),
      _arg("--approved-cents", "int", None)],
     lambda s, r, a: s.approve_claim(a["claim_id"],
                                     a["approved_cents"])),
    ("claim-reject", "reject a claim",
     [_arg("claim_id", "int", required=True)],
     lambda s, r, a: s.reject_claim(a["claim_id"])),
    ("claim-pay", "pay an approved claim",
     [_arg("claim_id", "int", required=True),
      _arg("--amount-cents", "int", None),
      _arg("--method", default="cash"),
      _arg("--reference", default="")],
     lambda s, r, a: s.pay_claim(a["claim_id"],
                                 amount_cents=a["amount_cents"],
                                 method=a["method"],
                                 reference=a["reference"])),
    ("payout-list", "list payouts", [],
     lambda s, r, a: s.list_payouts()),
    # expenses
    ("expense-add", "record an expense",
     [_arg("category", required=True),
      _arg("description", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--currency", default=""),
      _arg("--spent-on", default=""), _arg("--notes", default="")],
     lambda s, r, a: s.add_expense(
         a["category"], a["description"], a["amount_cents"],
         currency=a["currency"], spent_on=a["spent_on"],
         notes=a["notes"])),
    ("expense-list", "list expenses",
     [_arg("--category", default="")],
     lambda s, r, a: s.list_expenses(a["category"])),
    ("expense-delete", "delete an expense",
     [_arg("expense_id", "int", required=True)],
     lambda s, r, a: s.delete_expense(a["expense_id"])),
    # assignments / shifts / payroll
    ("assign", "assign a bench stage to staff",
     [_arg("job_id", "int", required=True),
      _arg("staff_id", "int", required=True),
      _arg("--stage", default="other"), _arg("--notes", default=""),
      _arg("--rework", "bool", False)],
     lambda s, r, a: s.assign_job(a["job_id"], a["staff_id"],
                                  stage=a["stage"],
                                  notes=a["notes"],
                                  rework=a["rework"])),
    ("assignment-start", "start an assignment",
     [_arg("assignment_id", "int", required=True),
      _arg("--at", default="")],
     lambda s, r, a: s.start_assignment(a["assignment_id"],
                                        a["at"])),
    ("assignment-finish", "finish an assignment",
     [_arg("assignment_id", "int", required=True),
      _arg("--at", default="")],
     lambda s, r, a: s.finish_assignment(a["assignment_id"],
                                         a["at"])),
    ("assignment-cancel", "cancel an assignment",
     [_arg("assignment_id", "int", required=True)],
     lambda s, r, a: s.cancel_assignment(a["assignment_id"])),
    ("assignment-list", "list assignments",
     [_arg("--job-id", "int", 0), _arg("--staff-id", "int", 0),
      _arg("--status", default="")],
     lambda s, r, a: s.list_assignments(a["job_id"],
                                        a["staff_id"],
                                        a["status"])),
    ("bench-board", "open assignments by staff member", [],
     lambda s, r, a: s.bench_board()),
    ("shift-add", "record a shift",
     [_arg("staff_id", "int", required=True),
      _arg("starts_at", required=True),
      _arg("ends_at", required=True), _arg("--notes", default="")],
     lambda s, r, a: s.add_shift(a["staff_id"], a["starts_at"],
                                 a["ends_at"], notes=a["notes"])),
    ("shift-list", "list shifts", [_arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_shifts(a["staff_id"])),
    ("shift-delete", "delete a shift",
     [_arg("shift_id", "int", required=True)],
     lambda s, r, a: s.delete_shift(a["shift_id"])),
    ("payroll", "payroll for a staff member",
     [_arg("staff_id", "int", required=True),
      _arg("--from", default=""), _arg("--to", default="")],
     lambda s, r, a: s.payroll(a["staff_id"], a["from"], a["to"])),
    # reports
    ("report", "run a named report",
     [_arg("name", required=True), _arg("--from", default=""),
      _arg("--to", default=""), _arg("--as-of", default=""),
      _arg("--day", default="")],
     lambda s, r, a: r.report(
         a["name"],
         **{k: v for k, v in
            (("date_from", a["from"]), ("date_to", a["to"]),
             ("as_of", a["as_of"] or None),
             ("day", a["day"] or None)) if v})),
    ("report-revenue", "revenue report",
     [_arg("--from", default=""), _arg("--to", default="")],
     lambda s, r, a: r.revenue(a["from"], a["to"])),
    ("report-jobs", "jobs / WIP / aging report", [],
     lambda s, r, a: r.jobs_report()),
    ("report-pieces", "piece registry report", [],
     lambda s, r, a: r.piece_report()),
    ("report-inventory", "inventory value report", [],
     lambda s, r, a: r.inventory_report()),
    ("report-jewellers", "jeweller productivity report", [],
     lambda s, r, a: r.technician_report()),
    ("report-metal-usage", "metal usage and waste report", [],
     lambda s, r, a: r.metal_usage_report()),
    ("report-stones", "stones report", [],
     lambda s, r, a: r.stones_report()),
    ("report-payroll", "payroll report",
     [_arg("--from", default=""), _arg("--to", default="")],
     lambda s, r, a: r.payroll_report(a["from"], a["to"])),
    ("report-gift-cards", "gift card report", [],
     lambda s, r, a: r.gift_cards_report()),
    ("report-claims", "claims report", [],
     lambda s, r, a: r.claims_report()),
    ("report-unclaimed", "unclaimed pieces report",
     [_arg("--as-of", default="")],
     lambda s, r, a: r.unclaimed_report(a["as_of"] or None)),
    ("report-invoices", "invoices report", [],
     lambda s, r, a: r.invoices_report()),
    ("report-balances", "customer balances report", [],
     lambda s, r, a: r.customer_balances()),
    ("report-expenses", "expenses report", [],
     lambda s, r, a: r.expenses_report()),
    ("report-qc", "QC report", [],
     lambda s, r, a: r.qc_report()),
    ("report-retail", "retail sales report", [],
     lambda s, r, a: r.retail_report()),
    ("report-service-mix", "service mix report", [],
     lambda s, r, a: r.service_mix()),
    ("report-end-of-day", "end-of-day reconciliation",
     [_arg("--day", default="")],
     lambda s, r, a: r.end_of_day(a["day"] or None)),
    # data exchange
    ("export", "export a table as CSV",
     [_arg("kind", required=True), _arg("--out", default="")],
     lambda s, r, a: _export(s, a)),
    ("import", "import CSV from a file",
     [_arg("kind", required=True), _arg("path", required=True)],
     lambda s, r, a: import_csv(s, a["kind"], _read_file(a["path"]))),
    ("backup", "write a validated JSON backup",
     [_arg("--out", default="")],
     lambda s, r, a: _backup(s, a)),
    ("restore", "restore from a JSON backup file",
     [_arg("path", required=True)],
     lambda s, r, a: restore(s, _read_file(a["path"]))),
    ("demo-seed", "seed the bundled demo data",
     [_arg("--path", default="")],
     lambda s, r, a: s.seed_demo(json.loads(
         _read_file(a["path"] or _demo_path())))),
    ("serve", "start the localhost dashboard",
     [_arg("--host", default="127.0.0.1"),
      _arg("--port", "int", 8765), _arg("--open", "bool", False)],
     lambda s, r, a: _serve(s, a)),
]


def _coerce_pairs(pairs, int_fields):
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise JewelDeskError(f"expected key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        out[key] = int(value) if key in int_fields else value
    return out


def _export(service, args):
    text = export_csv(service, args["kind"])
    if args["out"]:
        with open(args["out"], "w", encoding="utf-8",
                  newline="") as handle:
            handle.write(text)
        return {"exported": args["kind"], "path": args["out"]}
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
    print(f"JewelDesk Pro dashboard at {url} (Ctrl+C to stop)",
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
        prog="jeweldesk",
        description="JewelDesk Pro — jewellery repair "
                    "studio management (local-first, integer cents)")
    parser.add_argument("--db", default=os.environ.get(
        "JEWELDESK_DB", "jeweldesk.db"),
        help="SQLite database path (default jeweldesk.db)")
    parser.add_argument("--version", action="version",
                        version=f"jeweldesk-pro {__version__}")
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
    service = JewelService(args.db)
    try:
        result = args.handler(service, Reports(service), values)
    except JewelDeskError as exc:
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
