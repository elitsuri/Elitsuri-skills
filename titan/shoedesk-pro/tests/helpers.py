"""Shared fixtures for the ShoeDesk Pro test suite."""
from datetime import datetime, timedelta, timezone

from shoedesk import ShoeService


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
    service = ShoeService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_service("RESOLE", "Full resole", "resole", "pair",
                        8000, 7)
    service.add_service("HALF-SOLE", "Half sole", "half_sole",
                        "pair", 5000, 5)
    service.add_service("HEEL", "Heel replacement", "heel", "pair",
                        3000, 3)
    service.add_service("HEEL-1", "Heel tip single", "heel",
                        "single", 1800, 2)
    service.add_service("STITCH", "Stitching", "stitching", "item",
                        2400, 4)
    service.add_service("ZIP", "Zipper", "zipper", "single", 4200, 6)
    service.add_service("CLEAN", "Clean and polish", "cleaning",
                        "pair", 2500, 2)
    service.add_service("KEY", "Key cutting", "key_cutting", "key",
                        900, 0)
    service.add_service("STRETCH", "Stretching", "stretching",
                        "pair", 2000, 2)
    return service


def seed_customer(service, name="Emma Wilson", phone="555-0201",
                  email="emma@example.com", **kwargs):
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    cobbler = service.add_staff(
        "Marta Vidal", role="master_cobbler",
        hourly_rate_cents=3000, piece_rate_bps=2500,
        commission_bps=500)
    counter = service.add_staff(
        "Priya Nair", role="counter", hourly_rate_cents=2000)
    return cobbler, counter


def seed_inventory(service):
    soles = service.add_inventory_item(
        "SOLE-42", "Leather soles 42", "sole", "pair", quantity=10,
        reorder_level=3, cost_cents=1400)
    polish = service.add_inventory_item(
        "POLISH-BLK", "Polish black", "polish", "piece",
        quantity=20, reorder_level=5, cost_cents=300,
        retail_price_cents=950)
    laces = service.add_inventory_item(
        "LACE-BRN", "Laces brown", "lace", "pair", quantity=2,
        reorder_level=5, cost_cents=180, retail_price_cents=700)
    return soles, polish, laces


def make_job(service, customer_id, code="RESOLE", **kwargs):
    item = {"kind": "pair", "shoe_type": "boots", "brand": "Generic",
            "size_label": "42", "color": "brown",
            "material": "leather", "condition": "worn",
            "lines": [{"service_code": code}]}
    item.update(kwargs.pop("item", {}))
    return service.create_job(customer_id, [item], **kwargs)


def advance_to(service, job_id, target):
    order = ("received", "assessed", "in_progress",
             "quality_check", "ready")
    job = service.get_job(job_id)
    start = order.index(job["status"]) \
        if job["status"] in order else 0
    for stage in order[start + 1:order.index(target) + 1]:
        if stage == "ready":
            service.record_qc(job_id, "pass")
        else:
            service.advance_job(job_id, stage)
    return service.job_detail(job_id)


def pay_in_full(service, job_id, method="cash"):
    balance = service.job_detail(job_id)["balance_cents"]
    if balance > 0:
        service.add_payment(balance, job_id=job_id, method=method)
    return service.job_detail(job_id)
