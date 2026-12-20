"""Shared fixtures for BarberDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 UTC unless a test moves it. Barbers
work every day 08:00-21:00 with valid licenses; chairs have fresh
sanitation logs.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from barberdesk import BarberService, Reports  # noqa: E402
from barberdesk.errors import (  # noqa: E402,F401
    BarberError, ConflictError, NotFoundError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)
ALL_DAYS = {day: [["08:00", "21:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}


class BarberTestCase(unittest.TestCase):
    def setUp(self):
        self._now = NOW
        self.svc = BarberService(":memory:", clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.chair = self._chair("Chair 1", "standard")
        self.chair2 = self._chair("Chair 2", "standard")
        self.shave_chair = self._chair("Shave Station", "shave")
        self.wash_chair = self._chair("Wash Station", "wash")
        self.marcus = self.svc.add_barber(
            "Marcus Reed", specialties="fades,beard,hot-towel-shave,"
            "classic-cuts", license_expires_on="2027-06-01",
            commission_bps=4500, hourly_base_cents=1500,
            working_hours=ALL_DAYS)
        self.diego = self.svc.add_barber(
            "Diego Alvarez", specialties="fades,kids-cuts,designs",
            license_expires_on="2027-06-01", commission_bps=4000,
            hourly_base_cents=1400, working_hours=ALL_DAYS)
        self.sam = self.svc.add_barber(
            "Sam Okafor", specialties="color,grey-blending,perms,beard",
            license_expires_on="2027-06-01", commission_bps=5000,
            hourly_base_cents=1600, working_hours=ALL_DAYS)
        self.fade = self.svc.add_service(
            "Skin Fade", "cut", duration_minutes=40, buffer_minutes=5,
            price_cents=3500, required_specialty="fades")
        self.cut = self.svc.add_service(
            "Classic Cut", "cut", duration_minutes=35, buffer_minutes=5,
            price_cents=3000)
        self.beard = self.svc.add_service(
            "Beard Trim", "beard", duration_minutes=20, buffer_minutes=5,
            price_cents=1800, required_specialty="beard")
        self.shave = self.svc.add_service(
            "Hot Towel Shave", "shave", duration_minutes=45,
            buffer_minutes=10, price_cents=4000,
            requires_chair_type="shave",
            required_specialty="hot-towel-shave")
        self.color = self.svc.add_service(
            "Hair Color", "color", duration_minutes=100,
            buffer_minutes=10, price_cents=9000,
            requires_chair_type="wash", chemical=True,
            chemical_type="ppd-dye", required_specialty="color")
        self.kids = self.svc.add_service(
            "Kids Cut", "kids", duration_minutes=30, buffer_minutes=5,
            price_cents=2200, required_specialty="kids-cuts")
        self.pomade = self.svc.add_product(
            "POM-MATTE", "Matte Clay Pomade", category="pomade",
            price_cents=1600, cost_cents=700, stock_qty=10,
            reorder_point=2)
        self.oil = self.svc.add_product(
            "OIL-BEARD", "Cedar Beard Oil", category="oil",
            price_cents=1400, cost_cents=550, stock_qty=3,
            reorder_point=3)
        self.client = self.make_client("Jordan Ellis")

    def _chair(self, name, chair_type):
        chair = self.svc.add_chair(name, chair_type)
        self.svc.log_sanitation(chair["id"], performed_by="fixture")
        return chair

    def make_client(self, name=None, **overrides):
        n = next(self._counter)
        values = dict(email=f"client{n}@example.com", phone="555-0100",
                      date_of_birth="1992-04-12",
                      consent_signed_on="2026-01-15")
        values.update(overrides)
        return self.svc.add_client(name or f"Client {n}", **values)

    def book(self, client=None, barber=None, service=None, chair=None,
             starts="2026-02-03T10:00:00+00:00", **kwargs):
        service = service or self.fade
        if chair is None:
            chair = {"shave": self.shave_chair,
                     "wash": self.wash_chair}.get(
                         service["requires_chair_type"], self.chair)
        return self.svc.book_appointment(
            (client or self.client)["id"],
            (barber or self.marcus)["id"], service["id"], starts,
            chair_id=chair["id"] if chair else None, **kwargs)

    def advance_to(self, appt):
        starts = datetime.fromisoformat(appt["starts_at"])
        if starts > self._now:
            self._now = starts
        if appt["chair_id"]:
            self.svc.log_sanitation(appt["chair_id"],
                                    performed_by="fixture")
        return appt

    def complete(self, appt=None, pay=True, tip_cents=0, **kwargs):
        appt = appt or self.book()
        appt = self.svc.store.get("appointments", appt["id"])
        if appt["deposit_required_cents"] > appt["deposit_paid_cents"]:
            appt = self.svc.pay_deposit(
                appt["id"],
                appt["deposit_required_cents"] - appt["deposit_paid_cents"])
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        self.svc.start_service(appt["id"])
        result = self.svc.complete_appointment(appt["id"], **kwargs)
        if pay and result["invoice"]["balance_cents"]:
            self.svc.record_payment(
                result["invoice"]["id"],
                result["invoice"]["balance_cents"], method="card",
                tip_cents=tip_cents)
            result["invoice"] = self.svc.invoice_with_balance(
                result["invoice"]["id"])
        return result

    def tearDown(self):
        self.svc.close()
