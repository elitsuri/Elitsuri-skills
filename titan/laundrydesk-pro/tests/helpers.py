"""Shared fixtures for LaundryDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 UTC unless a test moves it.
Default customer has a USD 500 credit limit; default order is
2 dry-clean shirts at USD 6.50 = USD 13.00 total.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from laundrydesk import LaundryService, Reports  # noqa: E402
from laundrydesk.errors import (  # noqa: E402,F401
    ConflictError, LaundryError, NotFoundError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)


class LaundryTestCase(unittest.TestCase):
    def setUp(self):
        self._now = NOW
        self.svc = LaundryService(":memory:", clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.seed_prices()
        self.customer = self.make_customer()
        self.presser = self.svc.add_staff(
            "Devon Price", role="presser", hourly_rate_cents=1900,
            piece_rate_cents=45)
        self.counter_staff = self.svc.add_staff(
            "Aisha Khan", role="counter", hourly_rate_cents=1800,
            commission_bps=100)
        self.driver = self.svc.add_staff(
            "Leo Fischer", role="driver", hourly_rate_cents=2000)
        self.washer = self.svc.add_machine("Washer 1", "washer", 18000)
        self.drycleaner = self.svc.add_machine(
            "DryClean 1", "dry-clean", 15000)
        self.press = self.svc.add_machine("Press 1", "press", 8000)

    def tearDown(self):
        self.svc.close()

    def advance_clock(self, **kwargs):
        self._now = self._now + timedelta(**kwargs)
        return self._now

    def seed_prices(self):
        add = self.svc.add_price_item
        add("WF-KG", "Wash & fold per kg", "wash-fold", 350, unit="kg",
            min_charge_cents=1200)
        add("DC-SHIRT", "Dry clean shirt", "dry-clean", 650,
            garment_type="shirt")
        add("DC-DRESS", "Dry clean dress", "dry-clean", 1400,
            garment_type="dress", turnaround_hours=72)
        add("PR-SHIRT", "Press shirt", "pressing", 300,
            garment_type="shirt", turnaround_hours=24)
        add("WASH", "Wash per item", "wash", 400)
        add("ALT", "Alterations", "alterations", 1500,
            turnaround_hours=120)
        add("LEATHER", "Leather special care", "leather-special", 4500,
            turnaround_hours=168)

    def make_customer(self, **overrides):
        n = next(self._counter)
        values = dict(phone=f"555-01{n:02d}",
                      email=f"customer{n}@example.com",
                      address=f"{n} Elm Avenue", zone="north",
                      credit_limit_cents=50000)
        values.update(overrides)
        return self.svc.add_customer(
            values.pop("name", f"Customer {n}"), **values)

    def make_order(self, customer=None, garments=None, **kwargs):
        if garments is None:
            garments = [{"garment_type": "shirt",
                         "service_type": "dry-clean", "quantity": 2,
                         "color_group": "whites", "fabric": "cotton"}]
        return self.svc.create_order(
            (customer or self.customer)["id"], garments, **kwargs)

    def advance_to(self, order_id, stage):
        stages = ["intake", "sorting", "cleaning", "pressing",
                  "quality-check", "ready"]
        while self.svc.get_order(order_id)["status"] != stage:
            current = self.svc.get_order(order_id)["status"]
            if current == "quality-check":
                self.svc.record_qc(order_id, "pass")
            elif stages.index(current) < stages.index(stage):
                self.svc.advance_order(order_id)
            else:
                raise AssertionError(
                    f"cannot advance from {current} to {stage}")
        return self.svc.get_order(order_id)

    def make_ready_order(self, customer=None, garments=None, **kwargs):
        order = self.make_order(customer, garments, **kwargs)
        return self.advance_to(order["id"], "ready")

    def pay_full(self, order_id, method="cash"):
        due = self.svc.get_order(order_id)["balance_due_cents"]
        if due > 0:
            self.svc.add_payment(due, order_id=order_id, method=method)
        return self.svc.get_order(order_id)
