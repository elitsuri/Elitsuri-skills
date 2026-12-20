"""Shared fixtures for YogaDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 unless a test passes its own now.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from yogadesk import Reports, YogaService  # noqa: E402
from yogadesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, ValidationError, YogaError)

NOW = datetime(2026, 2, 2, 9, 0)


class YogaTestCase(unittest.TestCase):
    def setUp(self):
        self.svc = YogaService(":memory:", clock=lambda: NOW)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.sun = self.svc.add_room("Sun Room", 20, mats=20, heated=True)
        self.reformer_room = self.svc.add_room(
            "Reformer Room", 10, reformers=6)
        self.loft = self.svc.add_room("Aerial Loft", 8, aerial_rigs=4)
        self.plain = self.svc.add_room("Plain Room", 12, mats=12)
        self.maya = self.svc.add_instructor(
            "Maya Levi", ["vinyasa", "hot", "yin", "hatha"],
            pay_per_class_cents=15000, pay_percent_bps=1000)
        self.noa = self.svc.add_instructor(
            "Noa Cohen", ["pilates_reformer", "pilates_mat", "prenatal"],
            pay_per_class_cents=18000)
        self.svc.add_certification(
            self.noa["id"], "Prenatal Yoga Teacher Training",
            issued_on="2022-03-01", expires_on="2028-03-01")
        self.adam = self.svc.add_instructor(
            "Adam Rosen", ["aerial", "hatha", "meditation"],
            pay_per_class_cents=14000, pay_percent_bps=2000)
        self.pack = self.svc.add_plan(
            "10-Class Pack", "pack", 45000, credits_included=10,
            validity_days=365, max_freeze_days=30)
        self.unlimited = self.svc.add_plan(
            "Monthly Unlimited", "unlimited", 34900, validity_days=365,
            max_freeze_days=14)
        self.intro = self.svc.add_plan(
            "Intro Offer", "intro", 9900, credits_included=5,
            validity_days=60)

    def tearDown(self):
        self.svc.close()

    def member(self, name=None, **kwargs):
        n = next(self._counter)
        kwargs.setdefault("email", f"member{n}@example.com")
        kwargs.setdefault("phone", f"050-3000{n:03d}")
        kwargs.setdefault("birthdate", "1995-04-12")
        kwargs.setdefault("level", "intermediate")
        kwargs.setdefault("waiver_signed", True)
        kwargs.setdefault("waiver_expires", "2028-12-31")
        return self.svc.add_member(name or f"Member {n}", **kwargs)

    def enrolled(self, plan=None, starts_on="2026-01-01", **kwargs):
        member = self.member(**kwargs)
        membership = self.svc.enroll(
            member["id"], (plan or self.pack)["id"],
            starts_on=starts_on)
        return member, membership

    def session(self, starts_at="2026-02-03T18:00", instructor=None,
                room=None, class_type="vinyasa", **kwargs):
        return self.svc.create_session(
            (instructor or self.maya)["id"],
            (room or self.sun)["id"], class_type, starts_at, **kwargs)
