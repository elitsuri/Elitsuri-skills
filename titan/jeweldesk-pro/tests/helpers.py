"""Shared fixtures for the JewelDesk Pro test suite."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "..", "src"))

from jeweldesk import JewelService  # noqa: E402


class Clock:
    """Mutable fixed clock so tests control 'today' exactly."""

    def __init__(self, moment=None):
        self.moment = moment or datetime(2026, 3, 2, 10, 0,
                                         tzinfo=timezone.utc)

    def __call__(self):
        return self.moment

    def advance_days(self, days):
        self.moment += timedelta(days=days)

    def advance_hours(self, hours):
        self.moment += timedelta(hours=hours)


def make_service(clock=None):
    clock = clock or Clock()
    service = JewelService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_service("COMMISSION", "Custom commission", "resize",
                        "job", 85000, 42)
    service.add_service("RESIZE", "Ring resize", "resize",
                        "job", 32000, 21)
    service.add_service("POLISH", "Polish and rhodium plate",
                        "finishing", "job", 45000, 35)
    service.add_service("ENGRAVE", "Hand engraving", "engraving",
                        "job", 28000, 28)
    service.add_service("CHAIN", "Chain repair and soldering",
                        "chain", "job", 24000, 21)
    service.add_service("VALUATION", "Written valuation",
                        "valuation", "job", 12000, 7)
    service.add_service("RESTRING", "Pearl restringing",
                        "restringing", "job", 15000, 3)
    service.add_service("PRONG", "Prong retipping", "prong",
                        "job", 18000, 14)
    service.add_service("RESET", "Stone resetting", "stone_work",
                        "job", 26000, 14)
    service.add_service("CLASP", "Clasp replacement", "chain",
                        "job", 9000, 7)
    return service


def seed_customer(service, name="Eleanor Hart", phone="555-0141",
                  email="eleanor@example.com", **kwargs):
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    master = service.add_staff(
        "Ada Whitmore", role="master_jeweller",
        hourly_rate_cents=4500, piece_rate_bps=2000,
        commission_bps=500, certification="FGA Gemmology Diploma",
        certification_expires_on="2027-06-30",
        insurance_expires_on="2027-03-31")
    tech = service.add_staff(
        "Tom Ellery", role="jeweller", hourly_rate_cents=3200,
        piece_rate_bps=2500, commission_bps=400,
        insurance_expires_on="2026-03-20")
    counter = service.add_staff("June Park", role="counter",
                                hourly_rate_cents=2000)
    return master, tech, counter


def seed_inventory(service):
    wire = service.add_inventory_item(
        "AU18-WIRE", "18k gold wire coil", "metal_wire", "piece",
        quantity=24, reorder_level=6, cost_cents=1400,
        retail_price_cents=3200, metal_type="gold", purity="18k")
    sheet = service.add_inventory_item(
        "AG925-SHEET", "925 silver sheet pack", "metal_sheet",
        "set", quantity=40, reorder_level=10, cost_cents=900,
        retail_price_cents=2100, metal_type="silver", purity="925")
    solder = service.add_inventory_item(
        "AU-SOLDER", "Gold solder pack", "solder", "piece",
        quantity=3, reorder_level=5, cost_cents=2600,
        retail_price_cents=5900, metal_type="gold", purity="14k")
    clasps = service.add_inventory_item(
        "CLASP-LOB", "Lobster clasp 12mm", "clasp", "piece",
        quantity=12, reorder_level=4, cost_cents=1800,
        retail_price_cents=4200)
    return wire, sheet, solder, clasps


def seed_piece(service, customer_id, **kwargs):
    kwargs.setdefault("piece_type", "ring")
    kwargs.setdefault("brand", "Hartley & Co")
    kwargs.setdefault("metal_type", "gold")
    kwargs.setdefault("purity", "18k")
    kwargs.setdefault("weight_mg", 4200)
    kwargs.setdefault("declared_value_cents", 1200000)
    kwargs.setdefault("condition_grade", "damaged")
    return service.add_piece(customer_id=customer_id, **kwargs)


def make_job(service, customer_id, piece_id, code="COMMISSION",
             kind="custom_commission", quantity=1, **kwargs):
    return service.create_job(
        customer_id, piece_id, kind,
        [{"service_code": code, "quantity": quantity}], **kwargs)


def advance_to_bench(service, job_id):
    service.advance_job(job_id, "assessment")
    service.approve_estimate(job_id)
    service.collect_deposit(job_id)
    service.advance_job(job_id, "bench_work")
    return service.job_detail(job_id)


# Backwards-compatible alias used across the suite.
advance_to_studio = advance_to_bench


def log_good_qc(service, job_id, checks=1):
    """Log `checks` passing QC checks (weight/finish/stones/sizing)."""
    for _ in range(checks):
        service.log_qc(job_id, 10, 95, 0, sizing_ok=True)


def advance_to_ready(service, job_id):
    job = service.get_job(job_id)
    if job["status"] == "intake":
        advance_to_bench(service, job_id)
    elif job["status"] in ("assessment", "estimate_approved"):
        if job["status"] == "assessment":
            service.approve_estimate(job_id)
        try:
            service.collect_deposit(job_id)
        except Exception:
            pass
        service.advance_job(job_id, "bench_work")
    service.advance_job(job_id, "quality_check")
    log_good_qc(service, job_id)
    service.advance_job(job_id, "ready")
    return service.job_detail(job_id)


def pay_in_full(service, job_id, method="cash"):
    balance = service.job_detail(job_id)["balance_cents"]
    if balance > 0:
        service.add_payment(balance, job_id=job_id, method=method)
    return service.job_detail(job_id)
