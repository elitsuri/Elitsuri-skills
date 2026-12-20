"""Shared fixtures for DojoDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 unless a test passes its own now.
Instructors are available every day 08:00-21:00 unless overridden.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dojodesk import DojoService, Reports  # noqa: E402
from dojodesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, DojoError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0)
ALL_DAYS = {day: [["08:00", "21:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}


class DojoTestCase(unittest.TestCase):
    def setUp(self):
        self.svc = DojoService(":memory:", clock=lambda: NOW)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.tatami = self.svc.add_area("Main Tatami", "tatami",
                                        capacity=30)
        self.mats = self.svc.add_area("Mat Room", "mats", capacity=20)
        self.padded = self.svc.add_area("Padded Studio", "padded",
                                        capacity=16)
        self.wood = self.svc.add_area("Wood Hall", "wood", capacity=24)
        self.concrete = self.svc.add_area("Yard", "concrete",
                                          capacity=40)
        self.ring = self.svc.add_area("Boxing Ring", "ring", capacity=8)
        self.akira = self.svc.add_instructor(
            "Akira Tanaka", ["karate", "judo"], rank="black-4dan",
            availability=ALL_DAYS, per_class_fee_cents=6000,
            revenue_share_bps=1000)
        self.svc.add_certification(
            self.akira["id"], "First Aid", cert_type="first-aid",
            issued_on="2025-01-10", expires_on="2028-01-10")
        self.svc.add_certification(
            self.akira["id"], "Weapons Instructor", cert_type="weapons",
            issued_on="2024-06-01", expires_on="2028-06-01")
        self.maria = self.svc.add_instructor(
            "Maria Silva", ["bjj", "mma"], rank="black-2dan",
            availability=ALL_DAYS, per_class_fee_cents=5500,
            revenue_share_bps=1200)
        self.somchai = self.svc.add_instructor(
            "Somchai Prasert", ["muay-thai", "boxing"],
            rank="black-3dan", availability=ALL_DAYS,
            per_class_fee_cents=5000, revenue_share_bps=1000)
        self.karate = self.svc.add_class_type(
            "Karate Fundamentals", "karate", 60, price_cents=2000)
        self.sparring = self.svc.add_class_type(
            "Karate Sparring", "karate", 60, price_cents=2500,
            min_rank="green", min_age=14, is_sparring=True)
        self.judo = self.svc.add_class_type(
            "Judo Throws", "judo", 75, price_cents=2200,
            is_throws=True, is_grappling=True)
        self.bjj = self.svc.add_class_type(
            "BJJ Grappling", "bjj", 75, price_cents=2400,
            is_grappling=True)
        self.weapons = self.svc.add_class_type(
            "Bo Staff Weapons", "karate", 60, price_cents=2800,
            min_rank="blue", is_weapons=True)
        self.kids = self.svc.add_class_type(
            "Kids Karate", "karate", 45, price_cents=1500,
            min_age=6, max_age=12)
        self.pack10 = self.svc.add_plan(
            "10-Class Pack", kind="pack", credits=10,
            price_cents=18000, valid_days=180, freeze_allowance_days=30)
        self.pack20 = self.svc.add_plan(
            "20-Class Pack", kind="pack", credits=20,
            price_cents=32000, valid_days=365, freeze_allowance_days=60)
        self.monthly = self.svc.add_plan(
            "Monthly Unlimited", kind="membership", credits=0,
            price_cents=9900, valid_days=30, freeze_allowance_days=7)

    def tearDown(self):
        self.svc.close()

    def student(self, name=None, plan=None, **kwargs):
        n = next(self._counter)
        kwargs.setdefault("email", f"student{n}@example.com")
        kwargs.setdefault("date_of_birth", "1995-04-12")
        kwargs.setdefault("waiver_signed_on", "2026-01-05")
        kwargs.setdefault("waiver_expires_on", "2028-12-31")
        kwargs.setdefault("medical_expires_on", "2028-12-31")
        kwargs.setdefault("protective_gear", True)
        kwargs.setdefault("joined_on", "2025-09-01")
        kwargs.setdefault("last_grading_on", "2025-09-01")
        created = self.svc.add_student(name or f"Student {n}", **kwargs)
        if plan is not False:
            self.svc.sell_membership(
                created["id"], (plan or self.pack20)["id"],
                starts_on="2026-01-05")
        return created

    def session(self, class_type=None, instructor=None, area=None,
                starts_at="2026-02-03T18:00:00", **kwargs):
        return self.svc.create_session(
            (class_type or self.karate)["id"],
            (instructor or self.akira)["id"],
            (area or self.tatami)["id"], starts_at, **kwargs)

    def book(self, student=None, session=None, **kwargs):
        return self.svc.book((session or self.session())["id"],
                             (student or self.student())["id"], **kwargs)

    def attend(self, student, count, start_day=3):
        """Book+check-in *count* sessions of the student's own
        discipline on distinct days."""
        by_discipline = {
            "karate": (self.karate, self.akira, self.tatami),
            "judo": (self.judo, self.akira, self.tatami),
            "bjj": (self.bjj, self.maria, self.mats),
        }
        class_type, instructor, area = by_discipline.get(
            student["discipline"],
            (self.karate, self.akira, self.tatami))
        for i in range(count):
            day = datetime(2026, 2, start_day) + timedelta(days=i)
            sess = self.session(
                class_type=class_type, instructor=instructor,
                area=area,
                starts_at=day.replace(hour=18).isoformat())
            booking = self.svc.book(sess["id"], student["id"],
                                    use_credits=False)
            # Check in at session time (early check-in is blocked).
            self.svc.check_in(booking["id"],
                              now=day.replace(hour=18).isoformat())
