"""Shared fixtures for the ClockDesk Pro test suite."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "..", "src"))

from clockdesk import ClockService  # noqa: E402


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
    service = ClockService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_service("OVERHAUL", "Full overhaul", "overhaul",
                        "job", 85000, 42)
    service.add_service("SERVICE", "Movement service", "movement",
                        "job", 32000, 21)
    service.add_service("CASE", "Case restoration", "case", "job",
                        45000, 35)
    service.add_service("DIAL", "Dial restoration", "dial", "job",
                        28000, 28)
    service.add_service("STRIKE", "Strike train repair", "strike",
                        "job", 24000, 21)
    service.add_service("APPRAISAL", "Written appraisal",
                        "appraisal", "job", 12000, 7)
    service.add_service("HOUSE", "House call", "house_call",
                        "visit", 15000, 3)
    service.add_service("PENDULUM", "Pendulum/weight work",
                        "pendulum", "job", 18000, 14)
    return service


def seed_customer(service, name="Eleanor Hart", phone="555-0141",
                  email="eleanor@example.com", **kwargs):
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    master = service.add_staff(
        "Ada Whitmore", role="master_horologist",
        hourly_rate_cents=4500, piece_rate_bps=2000,
        commission_bps=500, certification="BHI Fellow",
        certification_expires_on="2027-06-30",
        insurance_expires_on="2027-03-31")
    tech = service.add_staff(
        "Tom Ellery", role="horologist", hourly_rate_cents=3200,
        piece_rate_bps=2500, commission_bps=400,
        insurance_expires_on="2026-03-20")
    counter = service.add_staff("June Park", role="counter",
                                hourly_rate_cents=2000)
    return master, tech, counter


def seed_inventory(service):
    spring = service.add_inventory_item(
        "MS-18", "Mainspring 18mm", "mainspring", "piece",
        quantity=24, reorder_level=6, cost_cents=1400,
        retail_price_cents=3200)
    bushings = service.add_inventory_item(
        "BUSH-SET", "Brass bushing set", "bushing", "set",
        quantity=40, reorder_level=10, cost_cents=900,
        retail_price_cents=2100)
    glass = service.add_inventory_item(
        "GLASS-30", "Convex glass 30cm", "glass", "piece",
        quantity=3, reorder_level=5, cost_cents=2600,
        retail_price_cents=5900)
    hands = service.add_inventory_item(
        "HAND-PAIR", "Spade hands pair", "hand", "pair",
        quantity=12, reorder_level=4, cost_cents=1800,
        retail_price_cents=4200)
    return spring, bushings, glass, hands


def seed_clock(service, customer_id, **kwargs):
    kwargs.setdefault("clock_type", "longcase")
    kwargs.setdefault("maker", "Thomas Grignion")
    kwargs.setdefault("circa_year", 1765)
    kwargs.setdefault("declared_value_cents", 1200000)
    kwargs.setdefault("condition_grade", "non_running")
    return service.add_clock(customer_id=customer_id, **kwargs)


def make_job(service, customer_id, clock_id, code="OVERHAUL",
             kind="full_overhaul", quantity=1, **kwargs):
    return service.create_job(
        customer_id, clock_id, kind,
        [{"service_code": code, "quantity": quantity}], **kwargs)


def advance_to_workshop(service, job_id):
    service.advance_job(job_id, "assessment")
    service.approve_estimate(job_id)
    service.collect_deposit(job_id)
    service.advance_job(job_id, "in_workshop")
    return service.job_detail(job_id)


def log_good_regulation(service, job_id, days=3):
    """Log `days` consecutive in-tolerance readings.

    Readings cannot predate intake or the start of testing,
    so this advances the service clock one day at a time
    and logs each reading on its own day.
    """
    for index in range(days):
        if index:
            service.clock.advance_days(1)
        service.log_regulation(job_id, 10, 270, 5)


def advance_to_ready(service, job_id):
    job = service.get_job(job_id)
    if job["status"] == "intake":
        advance_to_workshop(service, job_id)
    elif job["status"] in ("assessment", "estimate_approved"):
        if job["status"] == "assessment":
            service.approve_estimate(job_id)
        try:
            service.collect_deposit(job_id)
        except Exception:
            pass
        service.advance_job(job_id, "in_workshop")
    service.advance_job(job_id, "testing")
    log_good_regulation(service, job_id)
    service.advance_job(job_id, "ready")
    return service.job_detail(job_id)


def pay_in_full(service, job_id, method="cash"):
    balance = service.job_detail(job_id)["balance_cents"]
    if balance > 0:
        service.add_payment(balance, job_id=job_id, method=method)
    return service.job_detail(job_id)
