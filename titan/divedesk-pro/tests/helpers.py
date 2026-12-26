"""Shared fixtures for the DiveDesk Pro test suite."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "..", "src"))

from divedesk import DiveService  # noqa: E402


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
    service = DiveService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_customer(service, name="Maya Chen", waiver=True, **kwargs):
    kwargs.setdefault("phone", "555-0111")
    kwargs.setdefault("email", "maya@example.com")
    kwargs.setdefault("date_of_birth", "1994-03-12")
    kwargs.setdefault("cert_level", "advanced_open_water")
    kwargs.setdefault("cert_agency", "Demo Agency")
    kwargs.setdefault("cert_number", "DEMO-1001")
    kwargs.setdefault("nitrox_certified", True)
    kwargs.setdefault("logged_dives", 64)
    kwargs.setdefault("suit_size", "M")
    kwargs.setdefault("medical_form_on", "2026-06-01")
    return service.add_customer(name, waiver_signed=waiver, **kwargs)


def seed_equipment(service, code="BCD-001", equip_type="bcd",
                   **kwargs):
    kwargs.setdefault("brand", "ReefLine")
    kwargs.setdefault("model", "Voyager")
    kwargs.setdefault("size_label", "M")
    kwargs.setdefault("purchase_cost_cents", 42000)
    kwargs.setdefault("rate_half_day_cents", 1500)
    kwargs.setdefault("rate_day_cents", 2500)
    kwargs.setdefault("rate_weekend_cents", 4500)
    kwargs.setdefault("rate_week_cents", 12000)
    kwargs.setdefault("deposit_cents", 20000)
    if equip_type in ("bcd", "regulator", "dive_computer"):
        kwargs.setdefault("last_service_on", "2026-01-15")
        kwargs.setdefault("service_due_on", "2027-12-01")
    if equip_type == "tank":
        kwargs.setdefault("vip_expires_on", "2027-03-01")
        kwargs.setdefault("hydro_expires_on", "2030-03-01")
        kwargs.setdefault("tank_volume_l_x10", 120)
    return service.add_equipment(code, equip_type, **kwargs)


def seed_fleet(service):
    return {
        "bcd": seed_equipment(service, "BCD-001", "bcd"),
        "regulator": seed_equipment(
            service, "REG-001", "regulator", size_label="DIN",
            rate_day_cents=3000, deposit_cents=25000),
        "tank": seed_equipment(
            service, "TNK-001", "tank", size_label="12L",
            rate_day_cents=1200, deposit_cents=10000,
            purchase_cost_cents=22000),
        "wetsuit": seed_equipment(
            service, "WS-001", "wetsuit", rate_day_cents=1600,
            deposit_cents=10000),
        "fins": seed_equipment(
            service, "FIN-001", "fins", size_label="42-43",
            rate_day_cents=800, deposit_cents=4000),
        "mask": seed_equipment(
            service, "MSK-001", "mask", rate_day_cents=700,
            deposit_cents=3000),
        "computer": seed_equipment(
            service, "CPU-001", "dive_computer",
            size_label="wrist", rate_day_cents=2000,
            deposit_cents=20000),
        "weights": seed_equipment(
            service, "WGT-001", "weights", size_label="8kg",
            rate_day_cents=500, deposit_cents=3000),
    }


def seed_staff(service):
    instructor = service.add_staff(
        "Nora Fields", role="instructor", cert_level="instructor",
        hourly_rate_cents=4500)
    guide = service.add_staff(
        "Tom Reyes", role="divemaster", cert_level="divemaster",
        hourly_rate_cents=3000)
    tech = service.add_staff(
        "Sam Ortiz", role="technician", cert_level="rescue",
        hourly_rate_cents=3200)
    return instructor, guide, tech


def seed_products(service):
    oring = service.add_product(
        "ORING-KIT", "O-ring kit", category="parts", stock=40,
        reorder_point=10, cost_cents=400, price_cents=1200)
    mask = service.add_product(
        "MASK-CLR", "ClearView mask", category="masks", stock=12,
        reorder_point=3, cost_cents=4500, price_cents=8999)
    defog = service.add_product(
        "DEFOG-30", "Anti-fog gel", category="accessories",
        stock=30, reorder_point=5, cost_cents=300, price_cents=999)
    return oring, mask, defog


def make_rental(service, customer_id, equipment_id, hours=24,
                plan="day", start=None, **kwargs):
    start = start or service.now()
    kwargs.setdefault("planned_max_depth_m", 18)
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
