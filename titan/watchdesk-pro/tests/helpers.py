"""Shared fixtures for the WatchDesk Pro test suite."""
from datetime import datetime, timedelta, timezone

from watchdesk import WatchService


class Clock:
    """Mutable fixed clock so tests control 'today' exactly."""

    def __init__(self, moment=None):
        self.moment = moment or datetime(2026, 3, 2, 10, 0,
                                         tzinfo=timezone.utc)

    def __call__(self):
        return self.moment

    def advance_days(self, days):
        self.moment += timedelta(days=days)


def make_service(clock=None):
    clock = clock or Clock()
    service = WatchService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_service("OVERHAUL", "Automatic overhaul",
                        "overhaul", "watch", 28000, 21,
                        warranty_days=730)
    service.add_service("BATTERY", "Battery replacement",
                        "battery", "watch", 2500, 1,
                        warranty_days=365)
    service.add_service("CRYSTAL", "Crystal replacement",
                        "crystal", "watch", 9000, 7,
                        warranty_days=365)
    service.add_service("CROWN", "Crown replacement", "crown",
                        "watch", 7500, 7, warranty_days=365)
    service.add_service("REGULATE", "Regulation", "regulation",
                        "movement", 6000, 3, warranty_days=180)
    service.add_service("WR-TEST", "Water-resistance test",
                        "water_resistance", "watch", 3500, 1,
                        warranty_days=0)
    service.add_service("CLOCK-OH", "Clock overhaul", "overhaul",
                        "clock", 32000, 28, warranty_days=730)
    service.add_service("POLISH", "Case polish", "polish", "item",
                        8000, 5, warranty_days=0)
    return service


def seed_customer(service, name="Emma Wilson", phone="555-0201",
                  email="emma@example.com", **kwargs):
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    master = service.add_staff(
        "Marta Vidal", role="master_watchmaker",
        hourly_rate_cents=4500, piece_rate_bps=2000,
        commission_bps=300)
    counter = service.add_staff(
        "Priya Nair", role="counter", hourly_rate_cents=2000)
    return master, counter


def seed_inventory(service):
    batteries = service.add_inventory_item(
        "BAT-377", "Battery 377", "battery", "piece", quantity=40,
        reorder_level=10, cost_cents=180)
    crystals = service.add_inventory_item(
        "CRY-30", "Crystal 30mm", "crystal", "piece", quantity=3,
        reorder_level=5, cost_cents=900)
    straps = service.add_inventory_item(
        "STRAP-20", "Leather strap 20mm", "strap", "piece",
        quantity=20, reorder_level=5, cost_cents=1200,
        retail_price_cents=4500)
    return batteries, crystals, straps


_serial = [0]


def make_job(service, customer_id, code="OVERHAUL", **kwargs):
    _serial[0] += 1
    item = {"kind": "wristwatch", "brand": "Generic",
            "model": "Diver", "caliber": "NH35",
            "movement_type": "automatic",
            "serial": f"SN-{_serial[0]:05d}",
            "condition": "worn",
            "lines": [{"service_code": code}]}
    item.update(kwargs.pop("item", {}))
    if "lines" in kwargs:
        item["lines"] = kwargs.pop("lines")
    return service.create_job(customer_id, [item], **kwargs)


def advance_to(service, job_id, target):
    order = ("received", "assessed", "in_progress",
             "quality_check", "ready")
    job = service.get_job(job_id)
    start = order.index(job["status"]) \
        if job["status"] in order else 0
    for stage in order[start + 1:order.index(target) + 1]:
        if stage == "in_progress" and not service.get_job(
                job_id)["estimate_approved_on"]:
            service.approve_estimate(job_id)
        if stage == "ready":
            service.record_qc(job_id, "pass",
                              rate_seconds_per_day=2,
                              amplitude_deg=285,
                              water_test="pass")
        else:
            service.advance_job(job_id, stage)
    return service.job_detail(job_id)


def pay_in_full(service, job_id, method="cash", **kwargs):
    balance = service.job_detail(job_id)["balance_cents"]
    if balance > 0:
        service.add_payment(balance, job_id=job_id, method=method,
                            **kwargs)
    return service.job_detail(job_id)


def ready_paid_job(service, customer_id, **kwargs):
    job = make_job(service, customer_id, **kwargs)
    advance_to(service, job["id"], "ready")
    pay_in_full(service, job["id"])
    return service.job_detail(job["id"])
