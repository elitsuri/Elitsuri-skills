"""Shared fixtures for SpaDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 unless a test passes its own now.
Therapists are available every day 08:00-20:00 unless overridden.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from spadesk import Reports, SpaService  # noqa: E402
from spadesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, SpaError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0)
ALL_DAYS = {day: [["08:00", "20:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}


class SpaTestCase(unittest.TestCase):
    def setUp(self):
        self.svc = SpaService(":memory:", clock=lambda: NOW)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.massage_room = self.svc.add_room("Lotus Room", "massage")
        self.massage_room2 = self.svc.add_room("Orchid Room", "massage")
        self.facial_room = self.svc.add_room("Glow Room", "facial")
        self.wet_room = self.svc.add_room("Rain Room", "wet")
        self.hammam_room = self.svc.add_room("Hammam Suite", "hammam",
                                             capacity=4)
        self.sauna_room = self.svc.add_room("Sauna", "sauna",
                                            capacity=6)
        self.couples_room = self.svc.add_room("Couples Sanctuary",
                                              "couples", capacity=2)
        self.maya = self.svc.add_therapist(
            "Maya Levi", ["swedish", "deep_tissue", "hot_stone"],
            availability=ALL_DAYS, per_treatment_fee_cents=9000,
            revenue_share_bps=1000)
        self.noa = self.svc.add_therapist(
            "Noa Cohen", ["prenatal", "swedish", "facial"],
            availability=ALL_DAYS, per_treatment_fee_cents=9500,
            revenue_share_bps=1200)
        self.svc.add_certification(
            self.noa["id"], "Prenatal Massage Certification",
            issued_on="2022-03-01", expires_on="2028-03-01")
        self.adam = self.svc.add_therapist(
            "Adam Rosen", ["hammam", "scrub", "couples", "swedish"],
            availability=ALL_DAYS, per_treatment_fee_cents=8500,
            revenue_share_bps=800)
        self.sara = self.svc.add_therapist(
            "Sara Azulay", ["couples", "swedish", "reflexology"],
            availability=ALL_DAYS, per_treatment_fee_cents=8000,
            revenue_share_bps=1000)
        self.swedish = self.svc.add_service(
            "Swedish Massage 60", 60, 28000, buffer_minutes=15,
            required_specialty="swedish", room_type="massage")
        self.deep = self.svc.add_service(
            "Deep Tissue 75", 75, 34000, buffer_minutes=15,
            required_specialty="deep_tissue", room_type="massage",
            is_deep_pressure=True)
        self.prenatal = self.svc.add_service(
            "Prenatal Massage 60", 60, 30000, buffer_minutes=15,
            required_specialty="prenatal",
            required_certification="prenatal", room_type="massage",
            is_prenatal=True)
        self.hammam = self.svc.add_service(
            "Hammam Ritual 90", 90, 42000, buffer_minutes=30,
            required_specialty="hammam", room_type="hammam",
            is_heat=True, credit_cost=2)
        self.couples = self.svc.add_service(
            "Couples Retreat 60", 60, 52000, buffer_minutes=15,
            required_specialty="couples", room_type="couples",
            is_couples=True, credit_cost=2)
        self.facial = self.svc.add_service(
            "Signature Facial 50", 50, 26000, buffer_minutes=10,
            required_specialty="facial", room_type="facial")
        self.pack5 = self.svc.add_package_plan(
            "5-Treatment Pack", 5, 125000, valid_days=180,
            freeze_allowance_days=30)
        self.pack10 = self.svc.add_package_plan(
            "10-Treatment Pack", 10, 230000, valid_days=365,
            freeze_allowance_days=60)
        self.intro = self.svc.add_package_plan(
            "Intro 3-Pack", 3, 72000, valid_days=90,
            freeze_allowance_days=14)

    def tearDown(self):
        self.svc.close()

    def client(self, name=None, **kwargs):
        n = next(self._counter)
        kwargs.setdefault("email", f"client{n}@example.com")
        kwargs.setdefault("phone", f"050-3000{n:03d}")
        kwargs.setdefault("consent_signed_on", "2026-01-05")
        kwargs.setdefault("consent_expires_on", "2028-12-31")
        return self.svc.add_client(name or f"Client {n}", **kwargs)

    def book(self, client=None, service=None, room=None, therapist=None,
             starts_at="2026-02-03T10:00:00", **kwargs):
        return self.svc.book_appointment(
            (client or self.client())["id"],
            (service or self.swedish)["id"],
            (room or self.massage_room)["id"],
            (therapist or self.maya)["id"],
            starts_at, **kwargs)
