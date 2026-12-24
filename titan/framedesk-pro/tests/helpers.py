"""Shared test scaffolding: in-memory service with a movable clock."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from framedesk.errors import FrameDeskError  # noqa: E402
from framedesk.reports import Reports  # noqa: E402
from framedesk.services import FrameService  # noqa: E402


class FakeClock:
    def __init__(self, start=None):
        self.moment = start or datetime(
            2026, 1, 5, 9, 0, tzinfo=timezone.utc)  # a Monday

    def __call__(self):
        return self.moment

    def advance(self, days=0, hours=0, minutes=0):
        self.moment += timedelta(days=days, hours=hours,
                                 minutes=minutes)
        return self.moment


class FrameTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = FrameService(":memory:", clock=self.clock)
        self.reports = Reports(self.service)
        self._seq = 0

    def tearDown(self):
        self.service.close()

    # -- builders -----------------------------------------------------
    def customer(self, **overrides):
        self._seq += 1
        data = {"name": f"Customer {self._seq}",
                "phone": f"555-{1000 + self._seq:04d}",
                "email": f"customer{self._seq}@example.com",
                "credit_limit_cents": 500000}
        data.update(overrides)
        return self.service.add_customer(**data)

    def staff(self, **overrides):
        self._seq += 1
        data = {"name": f"Framer {self._seq}", "role": "framer",
                "hourly_rate_cents": 3000, "piece_rate_bps": 500,
                "commission_bps": 200}
        data.update(overrides)
        return self.service.add_staff(**data)

    def catalog(self):
        self.service.add_service(
            "FRAME", "Custom frame labor", "joining", "job", 12000,
            7)
        self.service.add_service(
            "DESIGN", "Design consultation", "design", "hour",
            6000, 1)
        self.service.add_service(
            "MOUNT", "Conservation mounting", "mounting", "job",
            7000, 5)

    def materials(self):
        """Standard moulding/mat/glass/backing/hardware stock."""
        s = self.service
        return {
            "moulding": s.add_inventory_item(
                "MOULD-OAK-30", "Oak moulding 30mm", "moulding",
                "mm", "per_meter", quantity=60000,
                reorder_level=5000, cost_cents=900,
                retail_price_cents=1800, profile_width_mm=30),
            "mat": s.add_inventory_item(
                "MAT-WHITE", "White mat board", "mat_board",
                "sheet", "per_sqm", quantity=20, reorder_level=3,
                cost_cents=1200, retail_price_cents=3000,
                sheet_width_mm=815, sheet_height_mm=1200),
            "glass": s.add_inventory_item(
                "GLASS-CLEAR", "Clear glass", "glass", "sheet",
                "per_sqm", quantity=15, reorder_level=3,
                cost_cents=1500, retail_price_cents=4000,
                sheet_width_mm=1000, sheet_height_mm=1400),
            "backing": s.add_inventory_item(
                "BACK-FOAM", "Foam backing", "backing", "sheet",
                "per_sheet", quantity=20, reorder_level=3,
                cost_cents=400, retail_price_cents=900,
                sheet_width_mm=1000, sheet_height_mm=1400),
            "hardware": s.add_inventory_item(
                "HW-KIT", "Hanging kit", "hardware", "piece",
                "per_piece", quantity=50, reorder_level=5,
                cost_cents=180, retail_price_cents=650),
        }

    def artwork(self, customer_id=0, **overrides):
        self._seq += 1
        data = {"customer_id": customer_id,
                "title": f"Artwork {self._seq}",
                "artist": "J. Example", "medium": "watercolor",
                "width_mm": 400, "height_mm": 300,
                "declared_value_cents": 80000,
                "condition_grade": "good"}
        data.update(overrides)
        return self.service.add_artwork(**data)

    def job(self, customer=None, artwork=None, items=None,
            **overrides):
        """A custom-frame job with materials chosen (400x300 art,
        60mm mat, 30mm moulding) unless overridden."""
        customer = customer or self.customer()
        artwork = artwork or self.artwork(customer["id"])
        data = {"kind": "custom_frame",
                "lines": [{"service_code": "FRAME"}],
                "mat_border_mm": 60, "moulding_width_mm": 30}
        if items:
            data.update({
                "moulding_item_id": items["moulding"]["id"],
                "mat_item_id": items["mat"]["id"],
                "glass_item_id": items["glass"]["id"],
                "backing_item_id": items["backing"]["id"]})
        data.update(overrides)
        kind = data.pop("kind")
        lines = data.pop("lines")
        return self.service.create_job(
            customer["id"], artwork["id"], kind, lines, **data)

    def ready_job(self, items=None, pay=True, **overrides):
        """Drive a job to ready (deposit, cutting, QC)."""
        s = self.service
        job = self.job(items=items, **overrides)
        s.advance_job(job["id"], "design")
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        s.advance_job(job["id"], "cutting")
        if items:
            s.cut_materials(job["id"])
        s.advance_job(job["id"], "assembly")
        s.advance_job(job["id"], "quality_check")
        s.log_qc(job["id"], 1)
        s.advance_job(job["id"], "ready")
        if pay:
            balance = s.job_detail(job["id"])["balance_cents"]
            if balance:
                s.add_payment(balance, job_id=job["id"])
        return s.job_detail(job["id"])

    def assertFails(self, fn, *args, **kwargs):
        with self.assertRaises(FrameDeskError):
            fn(*args, **kwargs)
