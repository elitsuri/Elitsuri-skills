"""Shared fixtures for the SkiDesk Pro test suite."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "..", "src"))

from skidesk import SkiService  # noqa: E402


class Clock:
    """Mutable fixed clock so tests control 'now' exactly."""

    def __init__(self, moment=None):
        self.moment = moment or datetime(2026, 12, 20, 9, 0,
                                         tzinfo=timezone.utc)

    def __call__(self):
        return self.moment

    def advance(self, **kwargs):
        self.moment += timedelta(**kwargs)


def make_service(clock=None):
    clock = clock or Clock()
    service = SkiService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_customer(service, name="Maya Chen", waiver=True, **kwargs):
    kwargs.setdefault("phone", "555-0111")
    kwargs.setdefault("email", "maya@example.com")
    kwargs.setdefault("height_cm", 168)
    kwargs.setdefault("weight_kg", 62)
    kwargs.setdefault("boot_size", "25.5")
    kwargs.setdefault("ability_level", "intermediate")
    return service.add_customer(name, waiver_signed=waiver, **kwargs)


def seed_equipment(service, code="SKI-001", equip_type="skis",
                   **kwargs):
    kwargs.setdefault("brand", "AlpineWorks")
    kwargs.setdefault("model", "Carve 170")
    kwargs.setdefault("size_label", "170")
    kwargs.setdefault("length_cm", 170)
    kwargs.setdefault("purchase_cost_cents", 45000)
    kwargs.setdefault("rate_half_day_cents", 2500)
    kwargs.setdefault("rate_day_cents", 4000)
    kwargs.setdefault("rate_weekend_cents", 7000)
    kwargs.setdefault("rate_week_cents", 18000)
    kwargs.setdefault("deposit_cents", 20000)
    if equip_type == "skis":
        kwargs.setdefault("din_min_x10", 30)
        kwargs.setdefault("din_max_x10", 100)
    return service.add_equipment(code, equip_type, **kwargs)


def seed_fleet(service):
    return {
        "skis": seed_equipment(service, "SKI-001", "skis"),
        "board": seed_equipment(
            service, "BRD-001", "snowboard", size_label="155",
            length_cm=155, rate_day_cents=4500),
        "boots": seed_equipment(
            service, "BOT-001", "boots", size_label="27.5",
            length_cm=0, rate_day_cents=1500, deposit_cents=8000),
        "poles": seed_equipment(
            service, "POL-001", "poles", size_label="120",
            length_cm=120, rate_day_cents=800, deposit_cents=3000),
        "helmet": seed_equipment(
            service, "HEL-001", "helmet", size_label="M",
            length_cm=0, rate_day_cents=1000, deposit_cents=5000),
    }


def seed_staff(service):
    tech = service.add_staff("Sam Ortiz", role="technician",
                             hourly_rate_cents=3000)
    senior = service.add_staff("Lee Park", role="senior_technician",
                               hourly_rate_cents=4000)
    return tech, senior


def seed_products(service):
    wax = service.add_product("WAX-ALL", "All-temp wax",
                              category="wax", stock=30,
                              reorder_point=5, cost_cents=600,
                              price_cents=1500)
    gloves = service.add_product("GLV-M", "Gloves, medium",
                                 category="apparel", stock=12,
                                 reorder_point=3, cost_cents=2000,
                                 price_cents=4999)
    goggles = service.add_product("GOG-1", "Goggles",
                                  category="eyewear", stock=4,
                                  reorder_point=4, cost_cents=3500,
                                  price_cents=8999)
    return wax, gloves, goggles


def make_rental(service, customer_id, equipment_id, hours=24,
                plan="day", start=None, **kwargs):
    start = start or service.now()
    return service.create_rental(
        customer_id,
        [{"equipment_id": equipment_id, "rate_plan": plan}],
        start, start + timedelta(hours=hours), **kwargs)


def checked_out_rental(service, customer_id, equipment_id, **kwargs):
    rental = make_rental(service, customer_id, equipment_id, **kwargs)
    if rental["deposit_required_cents"]:
        service.record_payment(
            "rental", rental["id"], rental["deposit_required_cents"],
            kind="deposit", method="card")
    return service.checkout_rental(rental["id"])
