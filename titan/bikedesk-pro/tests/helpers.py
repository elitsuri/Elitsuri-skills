"""Shared fixtures for the BikeDesk Pro test suite."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "..", "src"))

from bikedesk import BikeService  # noqa: E402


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
    service = BikeService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_labor("TUNE", "Full tune-up", job_kind="tune_up",
                      flat_cents=8500, default_minutes=90)
    service.add_labor("BRAKE", "Brake service",
                      job_kind="brake_service", flat_cents=4500,
                      default_minutes=45)
    service.add_labor("DRIVE", "Drivetrain service",
                      job_kind="drivetrain", flat_cents=6500,
                      default_minutes=60)
    service.add_labor("TRUE", "Wheel true", job_kind="wheel_true",
                      flat_cents=3500, default_minutes=40)
    service.add_labor("SUSP", "Suspension service",
                      job_kind="suspension_service", flat_cents=12000,
                      default_minutes=120)
    service.add_labor("EBIKE-DIAG", "E-bike diagnostics",
                      job_kind="e_bike_diagnostics", pricing="hourly",
                      hourly_cents=9000, default_minutes=60)
    service.add_labor("SAFETY", "Safety check",
                      job_kind="safety_check", flat_cents=2500,
                      default_minutes=30)
    service.add_labor("BUILD", "Custom build", job_kind="custom_build",
                      pricing="hourly", hourly_cents=8000,
                      default_minutes=480)
    return service


def seed_customer(service, name="Maya Chen", phone="555-0111",
                  email="maya@example.com", **kwargs):
    kwargs.setdefault("credit_limit_cents", 100000)
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    senior = service.add_staff(
        "Sam Ortiz", role="senior_mechanic", email="sam@example.com",
        hourly_rate_cents=3200, piece_rate_cents=2500,
        commission_bps=500, certification="Cytech Level 3",
        certification_expires_on="2027-06-30")
    mechanic = service.add_staff(
        "Lee Park", role="mechanic", email="lee@example.com",
        hourly_rate_cents=2600, piece_rate_cents=2000,
        commission_bps=400, certification_expires_on="2026-03-20")
    sales = service.add_staff("Ana Ruiz", role="sales",
                              email="ana@example.com",
                              hourly_rate_cents=2000,
                              commission_bps=300)
    return senior, mechanic, sales


def seed_parts(service):
    chain = service.add_part("CHAIN-11S", "11-speed chain",
                             category="drivetrain", stock=24,
                             reorder_point=6, cost_cents=1800,
                             price_cents=3499)
    pads = service.add_part("PAD-DISC", "Disc brake pads",
                            category="brake", stock=40,
                            reorder_point=10, cost_cents=700,
                            price_cents=1899)
    tube = service.add_part("TUBE-700C", "700c inner tube",
                            category="tube", stock=60,
                            reorder_point=15, cost_cents=300,
                            price_cents=899)
    helmet = service.add_part("HELMET-M", "Helmet, medium",
                              category="accessory", stock=9,
                              reorder_point=3, cost_cents=3500,
                              price_cents=7999)
    return chain, pads, tube, helmet


def seed_bike(service, customer_id, serial="WTU123456A", **kwargs):
    kwargs.setdefault("brand", "Trek")
    kwargs.setdefault("model", "Domane AL 2")
    kwargs.setdefault("bike_type", "road")
    kwargs.setdefault("declared_value_cents", 120000)
    kwargs.setdefault("condition_grade", "good")
    return service.add_bike(customer_id=customer_id,
                            serial_number=serial, **kwargs)


def make_job(service, customer_id, bike_id, code="TUNE",
             kind="tune_up", quantity=1, **kwargs):
    return service.create_job(
        customer_id, bike_id, kind,
        [{"service_code": code, "quantity": quantity}], **kwargs)


def advance_to_repair(service, job_id, estimate_cents=None):
    job = service.get_job(job_id)
    service.advance_job(job_id, "diagnosed")
    service.set_estimate(
        job_id, estimate_cents or max(job["total_cents"], 1))
    service.approve_estimate(job_id, approved_by="Customer")
    if service.get_job(job_id)["deposit_due_cents"]:
        service.collect_deposit(job_id)
    service.advance_job(job_id, "in_repair")
    return service.get_job(job_id)


def advance_to_ready(service, job_id):
    advance_to_repair(service, job_id)
    service.advance_job(job_id, "quality_check")
    service.log_qc(job_id, True, True, True, True, True, 95)
    service.advance_job(job_id, "ready")
    return service.get_job(job_id)


def delivered_job(service, customer_id, bike_id, **kwargs):
    job = make_job(service, customer_id, bike_id, **kwargs)
    advance_to_ready(service, job["id"])
    balance = service.get_job(job["id"])["balance_cents"]
    if balance:
        service.record_payment("job", job["id"], balance)
    service.deliver_job(job["id"])
    return service.get_job(job["id"])
