"""Shared fixtures for TailorDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 UTC unless a test moves it.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from tailordesk import Reports, TailorService  # noqa: E402
from tailordesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, TailorError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)


class TailorTestCase(unittest.TestCase):
    def setUp(self):
        self._now = NOW
        self.svc = TailorService(":memory:",
                                 clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.client = self.make_client()
        self.tailor = self.svc.add_tailor(
            "Marta Vidal", role="master-tailor",
            hourly_rate_cents=4500, piece_rate_bps=3000)
        self.price = self.svc.add_price_item(
            "HEM-TROUSER", "Trouser hem", alteration_type="hem",
            garment_type="trousers", base_cents=1800,
            turnaround_days=3)

    def tearDown(self):
        self.svc.close()

    def make_client(self, **overrides):
        n = next(self._counter)
        values = dict(name=f"Client {n}",
                      email=f"client{n}@example.com",
                      phone="555-0200", source="walk-in")
        values.update(overrides)
        return self.svc.add_client(**values)

    def make_garment(self, client=None, **overrides):
        n = next(self._counter)
        values = dict(tag=f"TD-{1000 + n}",
                      garment_type="trousers",
                      description="Wool trousers", colour="grey",
                      condition="good")
        values.update(overrides)
        return self.svc.add_garment(
            (client or self.client)["id"], **values)

    def make_job(self, client=None, garment=None, **overrides):
        client = client or self.client
        garment = garment or self.make_garment(client)
        values = dict(promised_on="2026-02-10",
                      lines=[{"price_code": "HEM-TROUSER",
                              "quantity": 1}])
        values.update(overrides)
        return self.svc.create_job(client["id"], garment["id"],
                                   **values)

    def advance(self, job_id, *stages):
        result = None
        for stage in stages:
            result = self.svc.set_job_status(job_id, stage)
        return result

    def ready_job(self, pay=False, **overrides):
        job = self.make_job(**overrides)
        if pay:
            self.svc.add_payment(job["id"], job["total_cents"],
                                 label="balance")
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready")
        return self.svc.job_detail(job["id"])
