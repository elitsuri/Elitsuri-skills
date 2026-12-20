"""Shared fixtures for DanceDesk Pro tests (all fictional)."""
import itertools
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dancedesk import DanceService, Reports  # noqa: E402
from dancedesk.errors import ConflictError, ValidationError  # noqa: E402,F401


class DanceTestCase(unittest.TestCase):
    def setUp(self):
        self.svc = DanceService(
            ":memory:",
            clock=lambda: datetime(2026, 2, 2, 9, 0))
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.main = self.svc.add_studio(
            "Main Studio", 20, floor_type="sprung",
            has_mirrors=True, has_barre=True)
        self.annex = self.svc.add_studio(
            "Annex", 10, floor_type="marley", has_barre=True)
        self.hall = self.svc.add_studio(
            "Hall", 40, floor_type="wood")
        self.vera = self.svc.add_instructor(
            "Vera Lindqvist", ["ballet", "pointe", "contemporary"],
            hourly_rate_cents=12000)
        self.marcus = self.svc.add_instructor(
            "Marcus Bell", ["hip_hop", "jazz"],
            hourly_rate_cents=10000)
        self.pack = self.svc.add_plan(
            "10-Class Pack", "pack", 32000, credits_included=10,
            validity_days=365)
        self.unlimited = self.svc.add_plan(
            "Monthly Unlimited", "monthly_unlimited", 45000,
            validity_days=365)
        self.trial = self.svc.add_plan(
            "Trial Class", "trial", 4000, credits_included=1,
            validity_days=365)

    def tearDown(self):
        self.svc.close()

    def student(self, name=None, **kwargs):
        n = next(self._counter)
        kwargs.setdefault("email", f"student{n}@example.com")
        kwargs.setdefault("phone", f"050-2000{n:03d}")
        kwargs.setdefault("birthdate", "2000-01-15")
        kwargs.setdefault("waiver_signed", True)
        kwargs.setdefault("waiver_expires", "2027-12-31")
        return self.svc.add_student(name or f"Student {n}", **kwargs)

    def enrolled_student(self, plan=None, starts_on="2026-01-01",
                         **kwargs):
        student = self.student(**kwargs)
        enrollment = self.svc.enroll(
            student["id"], (plan or self.pack)["id"],
            starts_on=starts_on)
        return student, enrollment

    def session(self, starts_at="2026-02-02T17:00", instructor=None,
                studio=None, style="ballet", **kwargs):
        return self.svc.create_session(
            (instructor or self.vera)["id"],
            (studio or self.main)["id"], style, starts_at, **kwargs)
