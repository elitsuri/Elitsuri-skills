"""Shared fixtures for TattooDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 unless a test passes its own now.
Artists are available every day 08:00-21:00, certifications valid,
stations have fresh autoclave + spore-test logs.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from tattoodesk import Reports, TattooService  # noqa: E402
from tattoodesk.errors import (  # noqa: E402,F401
    ConflictError, NotFoundError, TattooError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0)
ALL_DAYS = {day: [["08:00", "21:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}
CERT = dict(license_expires_on="2027-06-01",
            bloodborne_expires_on="2027-06-01",
            first_aid_expires_on="2027-06-01")


class TattooTestCase(unittest.TestCase):
    def setUp(self):
        # Mutable clock: complete() advances it to the appointment
        # start, because future appointments can no longer be
        # completed early (review finding M3).
        self._now = NOW
        self.svc = TattooService(":memory:", clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.jewelry = self.svc.add_product(
            "JWL-TI-16G", "Titanium Labret 16G", category="jewelry",
            material="titanium", gauge="16G", sterilized=True,
            price_cents=4500, cost_cents=1800, stock_qty=10,
            low_stock_threshold=2)
        self.balm = self.svc.add_product(
            "AFT-BALM", "Aftercare Balm", category="aftercare",
            price_cents=1500, cost_cents=600, stock_qty=20,
            low_stock_threshold=5)
        self.station = self._station("Station 1", "tattoo")
        self.station2 = self._station("Station 2", "tattoo")
        self.pierce_room = self._station("Piercing Room", "piercing")
        self.consult_room = self.svc.add_station(
            "Consult Corner", "consultation", sterilization_required=False)
        self.maya = self.svc.add_artist(
            "Maya Ink", role="both",
            specialties="traditional,blackwork,fine-line",
            piercing_types="ear-lobe,helix,nostril,septum",
            hourly_rate_cents=12000, commission_bps=5000,
            availability=ALL_DAYS, **CERT)
        self.leo = self.svc.add_artist(
            "Leo Shade", role="artist", specialties="realism,geometric",
            hourly_rate_cents=15000, commission_bps=5500,
            availability=ALL_DAYS, **CERT)
        self.nora = self.svc.add_artist(
            "Nora Pierce", role="piercer",
            piercing_types="ear-lobe,helix,tragus,navel",
            hourly_rate_cents=8000, commission_bps=4000,
            availability=ALL_DAYS, **CERT)
        self.hourly = self.svc.add_service(
            "Custom Tattoo", "tattoo_hourly", duration_minutes=120,
            hourly_rate_cents=12000, min_charge_cents=8000)
        self.flash = self.svc.add_service(
            "Flash Tattoo", "tattoo_flat", duration_minutes=60,
            price_cents=10000)
        self.piercing = self.svc.add_service(
            "Ear Lobe Piercing", "piercing", piercing_type="ear-lobe",
            duration_minutes=30, price_cents=5000,
            jewelry_product_id=self.jewelry["id"])
        self.consult = self.svc.add_service(
            "Consultation", "consultation", duration_minutes=30,
            price_cents=0, deposit_required=False, requires_consent=False)
        self.touchup = self.svc.add_service(
            "Touch-Up", "touchup", duration_minutes=45, price_cents=6000)
        self.coverup = self.svc.add_service(
            "Cover-Up", "coverup", duration_minutes=180,
            hourly_rate_cents=14000, min_charge_cents=15000)
        self.client = self.make_client("Alex Adult")

    def _station(self, name, station_type):
        station = self.svc.add_station(name, station_type)
        self.svc.log_sterilization(station["id"], method="spore_test",
                                   performed_on="2026-02-02")
        self.svc.log_sterilization(station["id"], method="autoclave",
                                   performed_on="2026-02-02")
        return station

    def make_client(self, name=None, **overrides):
        n = next(self._counter)
        values = dict(email=f"client{n}@example.com",
                      date_of_birth="1996-05-10", id_verified=True,
                      consent_signed_on="2026-01-15")
        values.update(overrides)
        return self.svc.add_client(name or f"Client {n}", **values)

    def book(self, client=None, artist=None, service=None, station=None,
             starts="2026-02-03 10:00", **kwargs):
        service = service or self.flash
        if station is None and service["kind"] != "consultation":
            station = self.pierce_room if service["kind"] == "piercing" \
                else self.station
        return self.svc.book_appointment(
            (client or self.client)["id"], (artist or self.maya)["id"],
            service["id"], starts,
            station_id=station["id"] if station else None, **kwargs)

    def ready_appointment(self, **kwargs):
        """Booked, deposit paid, design approved (if needed)."""
        appt = self.book(**kwargs)
        if appt["deposit_required_cents"]:
            appt = self.svc.pay_deposit(appt["id"],
                                        appt["deposit_required_cents"])
        if appt["design_status"] not in ("not_required", "approved"):
            appt = self.svc.set_design_status(appt["id"], "approved")
        return appt

    def complete(self, appt=None, **kwargs):
        appt = appt or self.ready_appointment()
        starts = datetime.strptime(appt["starts_at"], "%Y-%m-%d %H:%M")
        if starts > self._now:
            self._now = starts
        kwargs.setdefault("needle_lot", "NDL-LOT-001")
        return self.svc.complete_appointment(appt["id"], **kwargs)

    def tearDown(self):
        self.svc.close()
