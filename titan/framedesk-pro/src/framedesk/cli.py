"""FrameDesk Pro command-line interface (100+ commands).

Every command prints JSON (except CSV export / backup, which print
the document, and ``serve``, which starts the localhost dashboard).
Money arguments are integer cents; dimensions are integer
millimetres. Exit code 0 on success, 2 on a domain/validation
error, 1 on unexpected failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from . import __version__
from .errors import FrameDeskError
from .io_csv import backup_json, export_csv, import_csv, restore
from .reports import Reports
from .services import FrameService


def _arg(name, kind="str", default=None, required=False, help=""):
    return (name, kind, default, required, help)


def _json_arg(value, field):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise FrameDeskError(f"{field} must be valid JSON")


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
    raise FrameDeskError("examples/demo-data.json not found")


def _pairs(pairs, int_fields=()):
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise FrameDeskError(f"expected key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        if key in int_fields:
            try:
                value = int(value)
            except ValueError:
                raise FrameDeskError(f"{key} must be an integer")
        out[key] = value
    return out


_ID = lambda name="id": _arg(name, "int", required=True)  # noqa: E731
_KEY = _arg("--idempotency-key", default="")

# (name, help, [args], handler(service, reports, args) -> JSON-able)
COMMANDS = [
    ("version", "print version", [],
     lambda s, r, a: {"app": "framedesk-pro",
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
     [_arg("--search", default=""), _arg("--all", "bool", False)],
     lambda s, r, a: s.list_customers(
         active_only=not a["all"], search=a["search"])),
    ("customer-show", "show a customer", [_ID("customer_id")],
     lambda s, r, a: s.get_customer(a["customer_id"])),
    ("customer-update", "update customer fields (key=value)",
     [_ID("customer_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_customer(
         a["customer_id"],
         **_pairs(a["pairs"], {"credit_limit_cents"}))),
    ("customer-deactivate", "deactivate a customer",
     [_ID("customer_id")],
     lambda s, r, a: s.deactivate_customer(a["customer_id"])),
    ("customer-reactivate", "reactivate a customer",
     [_ID("customer_id")],
     lambda s, r, a: s.reactivate_customer(a["customer_id"])),
    ("customer-statement", "customer statement",
     [_ID("customer_id")],
     lambda s, r, a: s.customer_statement(a["customer_id"])),
    ("customer-settle", "settle an on-account balance (cents)",
     [_ID("customer_id"), _arg("amount_cents", "int",
                               required=True),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--reference", default=""), _KEY],
     lambda s, r, a: s.settle_account(
         a["customer_id"], a["amount_cents"], method=a["method"],
         staff_id=a["staff_id"], reference=a["reference"],
         idempotency_key=a["idempotency_key"])),
    # staff
    ("staff-add", "add a staff member",
     [_arg("name", required=True),
      _arg("--role", default="framer"),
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
    ("staff-show", "show a staff member", [_ID("staff_id")],
     lambda s, r, a: s.get_staff(a["staff_id"])),
    ("staff-update", "update staff fields (key=value)",
     [_ID("staff_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_staff(
         a["staff_id"],
         **_pairs(a["pairs"], {"hourly_rate_cents",
                               "piece_rate_bps",
                               "commission_bps"}))),
    ("staff-deactivate", "deactivate a staff member",
     [_ID("staff_id")],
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
     [_ID("service_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_service(
         a["service_id"],
         **_pairs(a["pairs"], {"price_cents",
                               "turnaround_days"}))),
    ("service-deactivate", "deactivate a catalog service",
     [_ID("service_id")],
     lambda s, r, a: s.deactivate_service(a["service_id"])),
    # materials inventory
    ("inventory-add", "add a materials inventory item",
     [_arg("sku", required=True), _arg("name", required=True),
      _arg("--category", default="other"),
      _arg("--unit", default="piece"),
      _arg("--price-basis", default="per_piece"),
      _arg("--quantity", "int", 0),
      _arg("--reorder-level", "int", 0),
      _arg("--cost-cents", "int", 0),
      _arg("--retail-price-cents", "int", 0),
      _arg("--profile-width-mm", "int", 0),
      _arg("--sheet-width-mm", "int", 0),
      _arg("--sheet-height-mm", "int", 0),
      _arg("--supplier", default=""), _arg("--notes", default="")],
     lambda s, r, a: s.add_inventory_item(
         a["sku"], a["name"], category=a["category"],
         unit=a["unit"], price_basis=a["price_basis"],
         quantity=a["quantity"],
         reorder_level=a["reorder_level"],
         cost_cents=a["cost_cents"],
         retail_price_cents=a["retail_price_cents"],
         profile_width_mm=a["profile_width_mm"],
         sheet_width_mm=a["sheet_width_mm"],
         sheet_height_mm=a["sheet_height_mm"],
         supplier=a["supplier"], notes=a["notes"])),
    ("inventory-list", "list inventory",
     [_arg("--all", "bool", False),
      _arg("--low", "bool", False),
      _arg("--category", default="")],
     lambda s, r, a: s.list_inventory(
         active_only=not a["all"], low_only=a["low"],
         category=a["category"])),
    ("inventory-show", "show an inventory item", [_ID("item_id")],
     lambda s, r, a: s.get_inventory_item(a["item_id"])),
    ("inventory-by-sku", "show an inventory item by SKU",
     [_arg("sku", required=True)],
     lambda s, r, a: s.get_inventory_by_sku(a["sku"])),
    ("inventory-update", "update inventory fields (key=value)",
     [_ID("item_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_inventory_item(
         a["item_id"],
         **_pairs(a["pairs"], {"reorder_level", "cost_cents",
                               "retail_price_cents",
                               "profile_width_mm",
                               "sheet_width_mm",
                               "sheet_height_mm"}))),
    ("inventory-deactivate", "deactivate an inventory item",
     [_ID("item_id")],
     lambda s, r, a: s.deactivate_inventory_item(a["item_id"])),
    ("stock-adjust", "adjust stock by a signed delta",
     [_ID("item_id"), _arg("delta", "int", required=True),
      _arg("--reason", default="adjust"),
      _arg("--job-id", "int", 0), _arg("--notes", default=""),
      _KEY],
     lambda s, r, a: s.adjust_stock(
         a["item_id"], a["delta"], reason=a["reason"],
         job_id=a["job_id"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("stock-receive", "receive stock",
     [_ID("item_id"), _arg("quantity", "int", required=True),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.receive_stock(
         a["item_id"], a["quantity"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("stock-consume", "consume stock for a job",
     [_ID("item_id"), _arg("quantity", "int", required=True),
      _arg("job_id", "int", required=True),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.consume_stock(
         a["item_id"], a["quantity"], a["job_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("stock-return", "return stock from a job to the shelf",
     [_ID("item_id"), _arg("quantity", "int", required=True),
      _arg("job_id", "int", required=True),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.return_stock_to_shelf(
         a["item_id"], a["quantity"], a["job_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("stock-moves", "list stock moves",
     [_arg("--item-id", "int", 0), _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_stock_moves(
         item_id=a["item_id"], job_id=a["job_id"])),
    ("stock-low", "low-stock materials", [],
     lambda s, r, a: s.low_stock()),
    ("stock-count", "record a physical stock count",
     [_ID("item_id"),
      _arg("counted_quantity", "int", required=True),
      _arg("--notes", default="")],
     lambda s, r, a: s.stock_count(
         a["item_id"], a["counted_quantity"], notes=a["notes"])),
    # artwork registry
    ("artwork-add", "register an artwork (dimensions in mm)",
     [_arg("--customer-id", "int", 0),
      _arg("--title", required=True),
      _arg("--artist", default=""),
      _arg("--medium", default="print"),
      _arg("--year-created", "int", 0),
      _arg("--width-mm", "int", required=True),
      _arg("--height-mm", "int", required=True),
      _arg("--depth-mm", "int", 0),
      _arg("--declared-value-cents", "int", 0),
      _arg("--currency", default=""),
      _arg("--condition-grade", default="unknown"),
      _arg("--condition-report", default=""),
      _arg("--provenance-notes", default=""),
      _arg("--photos", default=""),
      _arg("--status", default="in_studio"),
      _arg("--insurance-expires-on", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_artwork(
         customer_id=a["customer_id"], title=a["title"],
         artist=a["artist"], medium=a["medium"],
         year_created=a["year_created"], width_mm=a["width_mm"],
         height_mm=a["height_mm"], depth_mm=a["depth_mm"],
         declared_value_cents=a["declared_value_cents"],
         currency=a["currency"],
         condition_grade=a["condition_grade"],
         condition_report=a["condition_report"],
         provenance_notes=a["provenance_notes"],
         photo_refs=a["photos"], status=a["status"],
         insurance_expires_on=a["insurance_expires_on"],
         notes=a["notes"])),
    ("artwork-list", "list artworks",
     [_arg("--customer-id", "int", 0),
      _arg("--status", default=""), _arg("--medium", default=""),
      _arg("--all", "bool", False)],
     lambda s, r, a: s.list_artworks(
         customer_id=a["customer_id"], status=a["status"],
         medium=a["medium"], active_only=not a["all"])),
    ("artwork-show", "show an artwork", [_ID("artwork_id")],
     lambda s, r, a: s.get_artwork(a["artwork_id"])),
    ("artwork-by-tag", "show an artwork by tag",
     [_arg("tag_code", required=True)],
     lambda s, r, a: s.get_artwork_by_tag(a["tag_code"])),
    ("artwork-update", "update artwork fields (key=value)",
     [_ID("artwork_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_artwork(
         a["artwork_id"],
         **_pairs(a["pairs"], {"year_created", "width_mm",
                               "height_mm", "depth_mm",
                               "declared_value_cents"}))),
    ("artwork-deactivate", "deactivate an artwork",
     [_ID("artwork_id")],
     lambda s, r, a: s.deactivate_artwork(a["artwork_id"])),
    ("artwork-history", "artwork job/claim history",
     [_ID("artwork_id")],
     lambda s, r, a: s.artwork_history(a["artwork_id"])),
    ("artwork-insurance-warnings", "insurance expiry warnings",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.artwork_insurance_warnings(
         a["as_of"] or None)),
    # geometry / quoting
    ("geometry", "frame geometry for artwork size (mm)",
     [_arg("width_mm", "int", required=True),
      _arg("height_mm", "int", required=True),
      _arg("--mat-border-mm", "int", 0),
      _arg("--moulding-width-mm", "int", 30),
      _arg("--mat-overlap-mm", "int", None),
      _arg("--glass-clearance-mm", "int", None),
      _arg("--kerf-mm", "int", None),
      _arg("--waste-bps", "int", None)],
     lambda s, r, a: s.geometry(
         a["width_mm"], a["height_mm"],
         mat_border_mm=a["mat_border_mm"],
         moulding_width_mm=a["moulding_width_mm"],
         mat_overlap_mm=a["mat_overlap_mm"],
         glass_clearance_mm=a["glass_clearance_mm"],
         kerf_mm=a["kerf_mm"], waste_bps=a["waste_bps"])),
    ("cut-list", "cut list for artwork size (mm)",
     [_arg("width_mm", "int", required=True),
      _arg("height_mm", "int", required=True),
      _arg("--mat-border-mm", "int", 0),
      _arg("--moulding-width-mm", "int", 30)],
     lambda s, r, a: s.cut_list(
         a["width_mm"], a["height_mm"],
         mat_border_mm=a["mat_border_mm"],
         moulding_width_mm=a["moulding_width_mm"])),
    ("price-quote", "materials+labor price quote (cents)",
     [_arg("width_mm", "int", required=True),
      _arg("height_mm", "int", required=True),
      _arg("--mat-border-mm", "int", 0),
      _arg("--moulding-width-mm", "int", 30),
      _arg("--moulding-price-per-meter-cents", "int", 0),
      _arg("--mat-price-per-sqm-cents", "int", 0),
      _arg("--glass-price-per-sqm-cents", "int", 0),
      _arg("--backing-price-per-sqm-cents", "int", 0),
      _arg("--labor-minutes", "int", 0),
      _arg("--labor-rate-cents-per-hour", "int", 0),
      _arg("--hardware-cents", "int", 0),
      _arg("--markup-bps", "int", 0),
      _arg("--discount-bps", "int", 0)],
     lambda s, r, a: s.price_quote(
         a["width_mm"], a["height_mm"],
         mat_border_mm=a["mat_border_mm"],
         moulding_width_mm=a["moulding_width_mm"],
         moulding_price_per_meter_cents=
         a["moulding_price_per_meter_cents"],
         mat_price_per_sqm_cents=a["mat_price_per_sqm_cents"],
         glass_price_per_sqm_cents=
         a["glass_price_per_sqm_cents"],
         backing_price_per_sqm_cents=
         a["backing_price_per_sqm_cents"],
         labor_minutes=a["labor_minutes"],
         labor_rate_cents_per_hour=
         a["labor_rate_cents_per_hour"],
         hardware_cents=a["hardware_cents"],
         markup_bps=a["markup_bps"],
         discount_bps=a["discount_bps"])),
    ("mat-suggest", "suggest a mat border",
     [_arg("width_mm", "int", required=True),
      _arg("height_mm", "int", required=True),
      _arg("--style", default="standard")],
     lambda s, r, a: s.mat_suggestion(
         a["width_mm"], a["height_mm"], style=a["style"])),
    ("standard-fit", "smallest standard frame size that fits",
     [_arg("width_mm", "int", required=True),
      _arg("height_mm", "int", required=True)],
     lambda s, r, a: s.standard_fit(a["width_mm"],
                                    a["height_mm"])),
    ("sheets-plan", "sheets needed for a piece from sheet stock",
     [_arg("piece_width_mm", "int", required=True),
      _arg("piece_height_mm", "int", required=True),
      _arg("sheet_width_mm", "int", required=True),
      _arg("sheet_height_mm", "int", required=True)],
     lambda s, r, a: s.sheets_plan(
         a["piece_width_mm"], a["piece_height_mm"],
         a["sheet_width_mm"], a["sheet_height_mm"])),
    # framing jobs
    ("job-create", "create a framing job (lines as JSON)",
     [_arg("customer_id", "int", required=True),
      _arg("artwork_id", "int", required=True),
      _arg("kind", required=True),
      _arg("lines_json", required=True),
      _arg("--currency", default=""),
      _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0),
      _arg("--promised-on", default=""),
      _arg("--site-address", default=""),
      _arg("--assigned-staff-id", "int", 0),
      _arg("--mat-border-mm", "int", 0),
      _arg("--moulding-width-mm", "int", 30),
      _arg("--mat-overlap-mm", "int", None),
      _arg("--glass-clearance-mm", "int", None),
      _arg("--glass-type", default="clear"),
      _arg("--mat-type", default="standard"),
      _arg("--mount-type", default="hinge"),
      _arg("--moulding-item-id", "int", 0),
      _arg("--mat-item-id", "int", 0),
      _arg("--glass-item-id", "int", 0),
      _arg("--backing-item-id", "int", 0),
      _arg("--notes", default="")],
     lambda s, r, a: s.create_job(
         a["customer_id"], a["artwork_id"], a["kind"],
         _json_arg(a["lines_json"], "lines"),
         currency=a["currency"],
         discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"],
         promised_on=a["promised_on"],
         site_address=a["site_address"],
         assigned_staff_id=a["assigned_staff_id"],
         mat_border_mm=a["mat_border_mm"],
         moulding_width_mm=a["moulding_width_mm"],
         mat_overlap_mm=a["mat_overlap_mm"],
         glass_clearance_mm=a["glass_clearance_mm"],
         glass_type=a["glass_type"], mat_type=a["mat_type"],
         mount_type=a["mount_type"],
         moulding_item_id=a["moulding_item_id"],
         mat_item_id=a["mat_item_id"],
         glass_item_id=a["glass_item_id"],
         backing_item_id=a["backing_item_id"],
         notes=a["notes"])),
    ("job-list", "list framing jobs",
     [_arg("--status", default=""), _arg("--kind", default=""),
      _arg("--customer-id", "int", 0),
      _arg("--artwork-id", "int", 0),
      _arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_jobs(
         status=a["status"], kind=a["kind"],
         customer_id=a["customer_id"],
         artwork_id=a["artwork_id"], staff_id=a["staff_id"])),
    ("job-show", "show a job", [_ID("job_id")],
     lambda s, r, a: s.get_job(a["job_id"])),
    ("job-by-ticket", "show a job by ticket number",
     [_arg("ticket_number", required=True)],
     lambda s, r, a: s.get_job_by_ticket(a["ticket_number"])),
    ("job-detail", "job with lines, balance, geometry, QC",
     [_ID("job_id")],
     lambda s, r, a: s.job_detail(a["job_id"])),
    ("job-add-line", "add a job line (JSON)",
     [_ID("job_id"), _arg("line_json", required=True)],
     lambda s, r, a: s.add_job_line(
         a["job_id"], _json_arg(a["line_json"], "line"))),
    ("job-remove-line", "remove a job line",
     [_ID("job_id"), _arg("line_id", "int", required=True)],
     lambda s, r, a: s.remove_job_line(a["job_id"],
                                       a["line_id"])),
    ("job-discount", "set the job discount",
     [_ID("job_id"), _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0)],
     lambda s, r, a: s.set_job_discount(
         a["job_id"], discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"])),
    ("job-update", "update job fields (key=value)",
     [_ID("job_id"), _arg("pairs", "list", required=True)],
     lambda s, r, a: s.update_job(
         a["job_id"],
         **_pairs(a["pairs"], {
             "assigned_staff_id", "deposit_percent",
             "mat_border_mm", "moulding_width_mm",
             "mat_overlap_mm", "glass_clearance_mm",
             "moulding_item_id", "mat_item_id", "glass_item_id",
             "backing_item_id"}))),
    ("job-approve-estimate", "approve the estimate",
     [_ID("job_id"), _arg("--approved-cents", "int", None),
      _arg("--approved-by", default="")],
     lambda s, r, a: s.approve_estimate(
         a["job_id"], approved_cents=a["approved_cents"],
         approved_by=a["approved_by"])),
    ("job-reject-estimate", "reject the estimate (cancels)",
     [_ID("job_id"), _arg("--reason", default="")],
     lambda s, r, a: s.reject_estimate(a["job_id"],
                                       reason=a["reason"])),
    ("job-advance", "advance the job pipeline",
     [_ID("job_id"), _arg("target", required=True)],
     lambda s, r, a: s.advance_job(a["job_id"], a["target"])),
    ("job-hold", "put a job on hold",
     [_ID("job_id"), _arg("--reason", default="")],
     lambda s, r, a: s.hold_job(a["job_id"], reason=a["reason"])),
    ("job-resume", "resume a held job", [_ID("job_id")],
     lambda s, r, a: s.resume_job(a["job_id"])),
    ("job-cancel", "cancel a job before cutting",
     [_ID("job_id"), _arg("--reason", default="")],
     lambda s, r, a: s.cancel_job(a["job_id"],
                                  reason=a["reason"])),
    ("job-deliver", "deliver a ready job",
     [_ID("job_id"), _arg("--put-on-account", "bool", False)],
     lambda s, r, a: s.deliver_job(
         a["job_id"], put_on_account=a["put_on_account"])),
    ("job-complete", "complete (deliver) a job",
     [_ID("job_id"), _arg("--put-on-account", "bool", False)],
     lambda s, r, a: s.complete_job(
         a["job_id"], put_on_account=a["put_on_account"])),
    ("job-cut-materials", "cut the job's materials from stock",
     [_ID("job_id"), _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.cut_materials(
         a["job_id"], notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("job-cut-records", "cut records for a job", [_ID("job_id")],
     lambda s, r, a: s.list_cut_records(job_id=a["job_id"])),
    ("job-add-material", "fit hardware/consumables to a job",
     [_ID("job_id"), _arg("item_id", "int", required=True),
      _arg("quantity", "int", required=True),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.add_material_to_job(
         a["job_id"], a["item_id"], a["quantity"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("qc-log", "log a quality check (diagonal difference mm)",
     [_ID("job_id"),
      _arg("diagonal_diff_mm", "int", required=True),
      _arg("--failed-checks", default="",
           help="comma list: corners,glass,mat,backing,hardware"),
      _arg("--staff-id", "int", 0), _arg("--notes", default="")],
     lambda s, r, a: _qc_log(s, a)),
    ("qc-list", "list quality checks", [_ID("job_id")],
     lambda s, r, a: s.list_qc_logs(job_id=a["job_id"])),
    ("qc-status", "quality-check gate status", [_ID("job_id")],
     lambda s, r, a: s.qc_status(a["job_id"])),
    # bench assignments / shifts / payroll
    ("job-assign", "assign a bench stage to staff",
     [_ID("job_id"), _arg("staff_id", "int", required=True),
      _arg("--stage", default="other"),
      _arg("--rework", "bool", False),
      _arg("--notes", default="")],
     lambda s, r, a: s.assign_job(
         a["job_id"], a["staff_id"], stage=a["stage"],
         rework=a["rework"], notes=a["notes"])),
    ("assignment-start", "start a bench assignment",
     [_ID("assignment_id"), _arg("--at", default="")],
     lambda s, r, a: s.start_assignment(a["assignment_id"],
                                        at=a["at"])),
    ("assignment-finish", "finish a bench assignment",
     [_ID("assignment_id"), _arg("--at", default="")],
     lambda s, r, a: s.finish_assignment(a["assignment_id"],
                                         at=a["at"])),
    ("assignment-cancel", "cancel a bench assignment",
     [_ID("assignment_id")],
     lambda s, r, a: s.cancel_assignment(a["assignment_id"])),
    ("assignment-list", "list bench assignments",
     [_arg("--job-id", "int", 0), _arg("--staff-id", "int", 0),
      _arg("--status", default="")],
     lambda s, r, a: s.list_assignments(
         job_id=a["job_id"], staff_id=a["staff_id"],
         status=a["status"])),
    ("bench-board", "open bench work by staff member", [],
     lambda s, r, a: s.bench_board()),
    ("shift-add", "add a staff shift (ISO timestamps)",
     [_arg("staff_id", "int", required=True),
      _arg("starts_at", required=True),
      _arg("ends_at", required=True),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_shift(
         a["staff_id"], a["starts_at"], a["ends_at"],
         notes=a["notes"])),
    ("shift-list", "list shifts",
     [_arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_shifts(staff_id=a["staff_id"])),
    ("shift-delete", "delete a shift", [_ID("shift_id")],
     lambda s, r, a: s.delete_shift(a["shift_id"])),
    ("payroll", "payroll for a staff member",
     [_arg("staff_id", "int", required=True),
      _arg("--date-from", default=""),
      _arg("--date-to", default="")],
     lambda s, r, a: s.payroll(
         a["staff_id"], date_from=a["date_from"],
         date_to=a["date_to"])),
    # unclaimed / storage
    ("storage-accrue", "accrue storage fees on a ready job",
     [_ID("job_id"), _arg("--as-of", default="")],
     lambda s, r, a: s.accrue_storage(
         a["job_id"], as_of=a["as_of"] or None)),
    ("job-mark-unclaimed", "mark a ready job unclaimed",
     [_ID("job_id"), _arg("--as-of", default="")],
     lambda s, r, a: s.mark_unclaimed(
         a["job_id"], as_of=a["as_of"] or None)),
    ("warning-record", "record a collection warning",
     [_ID("job_id"), _arg("--channel", default="phone"),
      _arg("--notes", default="")],
     lambda s, r, a: s.record_warning(
         a["job_id"], channel=a["channel"], notes=a["notes"])),
    ("warning-list", "list collection warnings",
     [_arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_warnings(job_id=a["job_id"])),
    ("job-dispose", "dispose of an unclaimed job",
     [_ID("job_id")],
     lambda s, r, a: s.dispose_job(a["job_id"])),
    ("unclaimed-list", "ready/unclaimed jobs awaiting collection",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.unclaimed_jobs(as_of=a["as_of"] or None)),
    # payments / refunds
    ("payment-add", "record a job payment (cents)",
     [_arg("amount_cents", "int", required=True),
      _arg("--job-id", "int", required=True),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--gift-card-id", "int", 0),
      _arg("--reference", default=""), _KEY],
     lambda s, r, a: s.add_payment(
         a["amount_cents"], job_id=a["job_id"],
         method=a["method"], staff_id=a["staff_id"],
         gift_card_id=a["gift_card_id"],
         reference=a["reference"],
         idempotency_key=a["idempotency_key"])),
    ("deposit-collect", "collect the job deposit",
     [_ID("job_id"), _arg("--amount-cents", "int", None),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--gift-card-id", "int", 0),
      _arg("--reference", default=""), _KEY],
     lambda s, r, a: s.collect_deposit(
         a["job_id"], amount_cents=a["amount_cents"],
         method=a["method"], staff_id=a["staff_id"],
         gift_card_id=a["gift_card_id"],
         reference=a["reference"],
         idempotency_key=a["idempotency_key"])),
    ("payment-list", "list payments",
     [_arg("--job-id", "int", 0),
      _arg("--customer-id", "int", 0),
      _arg("--staff-id", "int", 0)],
     lambda s, r, a: s.list_payments(
         job_id=a["job_id"], customer_id=a["customer_id"],
         staff_id=a["staff_id"])),
    ("payment-refund", "refund a payment",
     [_ID("payment_id"), _arg("--amount-cents", "int", None),
      _arg("--gift-card-id", "int", 0),
      _arg("--reason", default="")],
     lambda s, r, a: s.refund_payment(
         a["payment_id"], amount_cents=a["amount_cents"],
         gift_card_id=a["gift_card_id"], reason=a["reason"])),
    ("refund-list", "list refunds",
     [_arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_refunds(job_id=a["job_id"])),
    # gift cards
    ("gift-issue", "issue a gift card (cents)",
     [_arg("amount_cents", "int", required=True),
      _arg("--currency", default=""), _arg("--code", default=""),
      _arg("--method", default="cash"),
      _arg("--staff-id", "int", 0),
      _arg("--expires-on", default=""),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.issue_gift_card(
         a["amount_cents"], currency=a["currency"],
         code=a["code"], method=a["method"],
         staff_id=a["staff_id"], expires_on=a["expires_on"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("gift-show", "show a gift card", [_ID("card_id")],
     lambda s, r, a: s.get_gift_card(a["card_id"])),
    ("gift-by-code", "show a gift card by code",
     [_arg("code", required=True)],
     lambda s, r, a: s.get_gift_card_by_code(a["code"])),
    ("gift-list", "list gift cards",
     [_arg("--status", default="")],
     lambda s, r, a: s.list_gift_cards(status=a["status"])),
    ("gift-ledger", "gift card ledger", [_ID("card_id")],
     lambda s, r, a: s.gift_card_ledger(a["card_id"])),
    ("gift-adjust", "adjust a gift card balance",
     [_ID("card_id"), _arg("delta_cents", "int", required=True),
      _arg("--reason", required=True)],
     lambda s, r, a: s.adjust_gift_card(
         a["card_id"], a["delta_cents"], reason=a["reason"])),
    ("gift-cancel", "cancel a gift card (pays out balance)",
     [_ID("card_id"), _arg("--method", default="cash")],
     lambda s, r, a: s.cancel_gift_card(a["card_id"],
                                        method=a["method"])),
    ("gift-expire", "expire gift cards past their date",
     [_arg("--as-of", default="")],
     lambda s, r, a: s.expire_gift_cards(as_of=a["as_of"] or None)),
    # retail
    ("retail-create", "create a retail sale (lines as JSON)",
     [_arg("lines_json", required=True),
      _arg("--customer-id", "int", 0),
      _arg("--currency", default=""),
      _arg("--discount-cents", "int", 0),
      _arg("--discount-bps", "int", 0),
      _arg("--staff-id", "int", 0),
      _arg("--method", default="cash"),
      _arg("--gift-card-id", "int", 0),
      _arg("--notes", default=""), _KEY],
     lambda s, r, a: s.create_retail_sale(
         _json_arg(a["lines_json"], "lines"),
         customer_id=a["customer_id"], currency=a["currency"],
         discount_cents=a["discount_cents"],
         discount_bps=a["discount_bps"], staff_id=a["staff_id"],
         method=a["method"], gift_card_id=a["gift_card_id"],
         notes=a["notes"],
         idempotency_key=a["idempotency_key"])),
    ("retail-show", "show a retail sale", [_ID("sale_id")],
     lambda s, r, a: s.retail_sale_detail(a["sale_id"])),
    ("retail-list", "list retail sales",
     [_arg("--customer-id", "int", 0),
      _arg("--status", default="")],
     lambda s, r, a: s.list_retail_sales(
         customer_id=a["customer_id"], status=a["status"])),
    ("retail-return", "return retail items (JSON list)",
     [_ID("sale_id"), _arg("returns_json", required=True),
      _arg("--no-restock", "bool", False),
      _arg("--gift-card-id", "int", 0),
      _arg("--refund-method", default="")],
     lambda s, r, a: s.return_retail_items(
         a["sale_id"], _json_arg(a["returns_json"], "returns"),
         restock=not a["no_restock"],
         gift_card_id=a["gift_card_id"],
         refund_method=a["refund_method"])),
    # invoices
    ("invoice-issue", "issue a VAT invoice for a job or sale",
     [_arg("--job-id", "int", 0),
      _arg("--retail-sale-id", "int", 0),
      _arg("--notes", default="")],
     lambda s, r, a: s.issue_invoice(
         job_id=a["job_id"], retail_sale_id=a["retail_sale_id"],
         notes=a["notes"])),
    ("invoice-supplementary", "supplementary invoice",
     [_ID("invoice_id"),
      _arg("amount_cents", "int", required=True),
      _arg("--description", default="Supplementary charge"),
      _arg("--notes", default="")],
     lambda s, r, a: s.supplementary_invoice(
         a["invoice_id"], a["amount_cents"],
         description=a["description"], notes=a["notes"])),
    ("invoice-credit", "credit invoice",
     [_ID("invoice_id"),
      _arg("amount_cents", "int", required=True),
      _arg("--description", default="Credit"),
      _arg("--notes", default="")],
     lambda s, r, a: s.credit_invoice(
         a["invoice_id"], a["amount_cents"],
         description=a["description"], notes=a["notes"])),
    ("invoice-void", "void an invoice",
     [_ID("invoice_id"), _arg("--reason", default="")],
     lambda s, r, a: s.void_invoice(a["invoice_id"],
                                    reason=a["reason"])),
    ("invoice-show", "show an invoice", [_ID("invoice_id")],
     lambda s, r, a: s.invoice_detail(a["invoice_id"])),
    ("invoice-by-number", "show an invoice by number",
     [_arg("number", required=True)],
     lambda s, r, a: s.get_invoice_by_number(a["number"])),
    ("invoice-list", "list invoices",
     [_arg("--status", default=""),
      _arg("--customer-id", "int", 0),
      _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_invoices(
         status=a["status"], customer_id=a["customer_id"],
         job_id=a["job_id"])),
    # claims
    ("claim-add", "open a damage/loss claim (cents)",
     [_ID("job_id"), _arg("claimed_cents", "int", required=True),
      _arg("--kind", default="damage"),
      _arg("--description", default="")],
     lambda s, r, a: s.add_claim(
         a["job_id"], a["claimed_cents"], kind=a["kind"],
         description=a["description"])),
    ("claim-list", "list claims",
     [_arg("--status", default=""), _arg("--job-id", "int", 0)],
     lambda s, r, a: s.list_claims(status=a["status"],
                                   job_id=a["job_id"])),
    ("claim-show", "show a claim", [_ID("claim_id")],
     lambda s, r, a: s.get_claim(a["claim_id"])),
    ("claim-investigate", "mark a claim investigating",
     [_ID("claim_id")],
     lambda s, r, a: s.investigate_claim(a["claim_id"])),
    ("claim-approve", "approve a claim",
     [_ID("claim_id"), _arg("--approved-cents", "int", None)],
     lambda s, r, a: s.approve_claim(
         a["claim_id"], approved_cents=a["approved_cents"])),
    ("claim-reject", "reject a claim", [_ID("claim_id")],
     lambda s, r, a: s.reject_claim(a["claim_id"])),
    ("claim-pay", "pay an approved claim",
     [_ID("claim_id"), _arg("--amount-cents", "int", None),
      _arg("--method", default="cash"),
      _arg("--reference", default="")],
     lambda s, r, a: s.pay_claim(
         a["claim_id"], amount_cents=a["amount_cents"],
         method=a["method"], reference=a["reference"])),
    ("payout-list", "list payouts", [],
     lambda s, r, a: s.list_payouts()),
    # expenses
    ("expense-add", "record an expense (cents)",
     [_arg("category", required=True),
      _arg("description", required=True),
      _arg("amount_cents", "int", required=True),
      _arg("--currency", default=""),
      _arg("--spent-on", default=""),
      _arg("--notes", default="")],
     lambda s, r, a: s.add_expense(
         a["category"], a["description"], a["amount_cents"],
         currency=a["currency"], spent_on=a["spent_on"],
         notes=a["notes"])),
    ("expense-list", "list expenses",
     [_arg("--category", default="")],
     lambda s, r, a: s.list_expenses(category=a["category"])),
    ("expense-delete", "delete an expense", [_ID("expense_id")],
     lambda s, r, a: s.delete_expense(a["expense_id"])),
    # reports
    ("report-revenue", "revenue report by currency",
     [_arg("--date-from", default=""),
      _arg("--date-to", default="")],
     lambda s, r, a: r.revenue(a["date_from"], a["date_to"])),
    ("report-jobs", "jobs report", [],
     lambda s, r, a: r.jobs_report()),
    ("report-wip", "work in progress / overdue promises", [],
     lambda s, r, a: r.wip_report()),
    ("report-service-mix", "service mix report", [],
     lambda s, r, a: r.service_mix()),
    ("report-artworks", "artwork registry report", [],
     lambda s, r, a: r.artwork_report()),
    ("report-inventory", "inventory report", [],
     lambda s, r, a: r.inventory_report()),
    ("report-materials", "cutting yield / waste report", [],
     lambda s, r, a: r.materials_report()),
    ("report-staff", "staff productivity report", [],
     lambda s, r, a: r.staff_report()),
    ("report-payroll", "payroll report",
     [_arg("--date-from", default=""),
      _arg("--date-to", default="")],
     lambda s, r, a: r.payroll_report(a["date_from"],
                                      a["date_to"])),
    ("report-gift-cards", "gift card report", [],
     lambda s, r, a: r.gift_cards_report()),
    ("report-claims", "claims report", [],
     lambda s, r, a: r.claims_report()),
    ("report-unclaimed", "unclaimed report",
     [_arg("--as-of", default="")],
     lambda s, r, a: r.unclaimed_report(a["as_of"] or None)),
    ("report-invoices", "invoices report", [],
     lambda s, r, a: r.invoices_report()),
    ("report-balances", "customer balances report", [],
     lambda s, r, a: r.customer_balances()),
    ("report-expenses", "expenses report", [],
     lambda s, r, a: r.expenses_report()),
    ("report-qc", "quality check report", [],
     lambda s, r, a: r.qc_report()),
    ("report-retail", "retail report", [],
     lambda s, r, a: r.retail_report()),
    ("report-end-of-day", "end-of-day reconciliation",
     [_arg("--day", default="")],
     lambda s, r, a: r.end_of_day(a["day"] or None)),
    # data exchange
    ("export", "export CSV",
     [_arg("kind", required=True), _arg("--out", default="")],
     lambda s, r, a: _export(s, a)),
    ("import", "import CSV (all-or-nothing)",
     [_arg("kind", required=True),
      _arg("--file", default=""), _arg("--text", default="")],
     lambda s, r, a: import_csv(
         s, a["kind"],
         _read_file(a["file"]) if a["file"] else a["text"])),
    ("backup", "write a JSON backup",
     [_arg("--out", default="")],
     lambda s, r, a: _backup(s, a)),
    ("restore", "restore a validated JSON backup",
     [_arg("file", required=True)],
     lambda s, r, a: restore(
         s, _json_arg(_read_file(a["file"]), "backup"))),
    ("demo-seed", "load fictional demo data",
     [_arg("--path", default="")],
     lambda s, r, a: s.seed_demo(json.loads(
         _read_file(a["path"] or _demo_path())))),
    ("serve", "start the localhost dashboard",
     [_arg("--host", default="127.0.0.1"),
      _arg("--port", "int", 8765), _arg("--open", "bool", False)],
     lambda s, r, a: _serve(s, a)),
]


def _qc_log(service, args):
    failed = {part.strip() for part in
              args["failed_checks"].split(",") if part.strip()}
    mapping = {"corners": "corners_ok", "glass": "glass_clean",
               "mat": "mat_aligned", "backing": "backing_sealed",
               "hardware": "hardware_fitted"}
    unknown = failed - set(mapping)
    if unknown:
        raise FrameDeskError(
            f"unknown failed checks: {', '.join(sorted(unknown))}")
    checks = {field: name not in failed
              for name, field in mapping.items()}
    return service.log_qc(
        args["job_id"], args["diagonal_diff_mm"],
        staff_id=args["staff_id"], notes=args["notes"], **checks)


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
    print(f"FrameDesk Pro dashboard at {url} (Ctrl+C to stop)",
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
        prog="framedesk",
        description="FrameDesk Pro — picture framing studio "
                    "management (local-first, integer cents, "
                    "millimetre geometry)")
    parser.add_argument("--db", default=os.environ.get(
        "FRAMEDESK_DB", "framedesk.db"),
        help="SQLite database path (default framedesk.db)")
    parser.add_argument("--version", action="version",
                        version=f"framedesk-pro {__version__}")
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
        service = FrameService(args.db)
    except FrameDeskError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}),
              file=sys.stderr)
        return 2
    try:
        result = args.handler(service, Reports(service), values)
    except FrameDeskError as exc:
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
