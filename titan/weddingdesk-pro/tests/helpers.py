"""Shared fixtures for WeddingDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 UTC unless a test moves it. The
default wedding is 2026-09-12 (222 days out), package USD 6,000.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from weddingdesk import Reports, WeddingService  # noqa: E402
from weddingdesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, ValidationError, WeddingError)

NOW = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)


class WeddingTestCase(unittest.TestCase):
    def setUp(self):
        self._now = NOW
        self.svc = WeddingService(":memory:", clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.wedding = self.make_wedding()
        self.vendor = self.make_vendor("Rosewood Manor", "venue")
        self.caterer = self.make_vendor("Golden Fork", "catering")
        self.staff = self.svc.add_staff(
            "Ruth Callahan", role="lead-planner",
            hourly_rate_cents=6000, commission_bps=500)

    def tearDown(self):
        self.svc.close()

    def make_wedding(self, **overrides):
        n = next(self._counter)
        values = dict(
            partner1_name=f"Partner {n}A", partner2_name=f"Partner {n}B",
            email=f"couple{n}@example.com", phone="555-0100",
            wedding_date="2026-09-12", venue_name="Rosewood Manor",
            venue_capacity=180, guest_estimate=120,
            package_tier="full", package_price_cents=600000,
            status="booked", source="referral")
        values.update(overrides)
        return self.svc.add_wedding(**values)

    def make_vendor(self, name=None, category="photo", **overrides):
        n = next(self._counter)
        values = dict(category=category, email=f"vendor{n}@example.com",
                      phone="555-0200", rating=5,
                      insurance_expires_on="2027-06-01")
        values.update(overrides)
        return self.svc.add_vendor(name or f"Vendor {n}", **values)

    def book(self, wedding=None, vendor=None, **kwargs):
        values = dict(contract_status="contracted", total_cents=200000,
                      deposit_cents=60000, deposit_due_on="2026-02-10",
                      balance_due_on="2026-08-29")
        values.update(kwargs)
        return self.svc.book_vendor(
            (wedding or self.wedding)["id"],
            (vendor or self.vendor)["id"], **values)

    def make_guest(self, wedding=None, name=None, **overrides):
        n = next(self._counter)
        values = dict(email=f"guest{n}@example.com")
        values.update(overrides)
        return self.svc.add_guest(
            (wedding or self.wedding)["id"], name or f"Guest {n}",
            **values)

    def make_table(self, wedding=None, name=None, capacity=10):
        n = next(self._counter)
        return self.svc.add_table((wedding or self.wedding)["id"],
                                  name or f"Table {n}", capacity)
