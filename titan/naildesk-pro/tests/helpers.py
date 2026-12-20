"""Shared fixtures for NailDesk Pro tests (all fictional).

Clock is Monday 2026-02-02 09:00 unless a test passes its own now.
Technicians are available every day 08:00-21:00, certifications
valid, stations have a fresh autoclave log for today.
"""
import itertools
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from naildesk import NailService, Reports  # noqa: E402
from naildesk.errors import (  # noqa: E402,F401
    ConflictError, NailError, NotFoundError, ValidationError)

NOW = datetime(2026, 2, 2, 9, 0)
ALL_DAYS = {day: [["08:00", "21:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}
CERT = dict(license_expires_on="2027-06-01",
            hygiene_cert_expires_on="2027-06-01")


class NailTestCase(unittest.TestCase):
    def setUp(self):
        # Mutable clock: complete() advances it to the appointment
        # start, because future appointments cannot be completed early.
        self._now = NOW
        self.svc = NailService(":memory:", clock=lambda: self._now)
        self.reports = Reports(self.svc)
        self._counter = itertools.count(1)
        self.gel_polish = self.svc.add_product(
            "GEL-RED-15", "Gel Polish Crimson", category="gel-polish",
            brand="DemoGel", color="Crimson", lot="LOT-G100",
            expires_on="2027-01-01", price_cents=1400, cost_cents=600,
            stock_qty=24, low_stock_threshold=6)
        self.files = self.svc.add_product(
            "FILE-180-50", "Single-Use Files (50)", category="single-use",
            price_cents=900, cost_cents=400, stock_qty=40,
            low_stock_threshold=10)
        self.oil = self.svc.add_product(
            "CUT-OIL", "Cuticle Oil", category="retail",
            brand="DemoCare", lot="LOT-R300", expires_on="2027-01-01",
            price_cents=1200, cost_cents=500, stock_qty=20,
            low_stock_threshold=5)
        self.table = self._station("Table 1", "manicure-table")
        self.table2 = self._station("Table 2", "manicure-table")
        self.chair = self._station("Pedicure Chair 1", "pedicure-chair")
        self.consult_room = self.svc.add_station(
            "Consult Corner", "consultation", sterilization_required=False)
        self.mia = self.svc.add_technician(
            "Mia Polish",
            skills="manicure,pedicure,gel,acrylic,nail-art,removal",
            hourly_rate_cents=1800, commission_bps=2000,
            availability=ALL_DAYS, **CERT)
        self.lena = self.svc.add_technician(
            "Lena Lacquer", skills="manicure,pedicure,gel,nail-art",
            hourly_rate_cents=1600, commission_bps=1800,
            availability=ALL_DAYS, **CERT)
        self.manicure = self.svc.add_service(
            "Classic Manicure", "manicure", duration_minutes=45,
            buffer_minutes=10, price_cents=3500)
        self.pedicure = self.svc.add_service(
            "Spa Pedicure", "pedicure", duration_minutes=60,
            buffer_minutes=15, price_cents=5500)
        self.gel = self.svc.add_service(
            "Gel Polish", "gel-polish", duration_minutes=60,
            buffer_minutes=10, price_cents=4500)
        self.acrylic = self.svc.add_service(
            "Acrylic Full Set", "acrylic-full-set", duration_minutes=120,
            buffer_minutes=15, price_cents=8000)
        self.fill = self.svc.add_service(
            "Acrylic Fill-In", "fill-in", duration_minutes=75,
            buffer_minutes=10, price_cents=5500, fill_cycle_weeks=2)
        self.art = self.svc.add_service(
            "Nail Art Add-On", "nail-art", duration_minutes=30,
            buffer_minutes=5, price_cents=2000)
        self.removal = self.svc.add_service(
            "Soak-Off Removal", "removal", duration_minutes=30,
            buffer_minutes=5, price_cents=1500)
        self.consult = self.svc.add_service(
            "Consultation", "consultation", duration_minutes=15,
            price_cents=0, deposit_required=False, requires_consent=False)
        self.client = self.make_client("Alex Adult")

    def _station(self, name, station_type):
        station = self.svc.add_station(name, station_type)
        self.svc.log_sterilization(station["id"], method="autoclave",
                                   performed_on="2026-02-02",
                                   cycle_id="CYC-1")
        return station

    def make_client(self, name=None, **overrides):
        n = next(self._counter)
        values = dict(email=f"client{n}@example.com",
                      date_of_birth="1996-05-10",
                      consent_signed_on="2026-01-15")
        values.update(overrides)
        return self.svc.add_client(name or f"Client {n}", **values)

    def station_for(self, service):
        if service["kind"] == "pedicure":
            return self.chair
        if service["kind"] == "consultation":
            return self.consult_room
        return self.table

    def book(self, client=None, technician=None, service=None,
             station=None, starts="2026-02-03 10:00", **kwargs):
        service = service or self.gel
        if station is None:
            station = self.station_for(service)
        return self.svc.book_appointment(
            (client or self.client)["id"],
            (technician or self.mia)["id"], service["id"], starts,
            station_id=station["id"] if station else None, **kwargs)

    def ready_appointment(self, **kwargs):
        """Booked with deposit paid."""
        appt = self.book(**kwargs)
        if appt["deposit_required_cents"]:
            appt = self.svc.pay_deposit(appt["id"],
                                        appt["deposit_required_cents"])
        return appt

    def complete(self, appt=None, **kwargs):
        appt = appt or self.ready_appointment()
        starts = datetime.strptime(appt["starts_at"], "%Y-%m-%d %H:%M")
        if starts > self._now:
            self._now = starts
            # Fresh daily sterilization for the completion day.
            for station in self.svc.list_stations():
                if station["sterilization_required"]:
                    self.svc.log_sterilization(
                        station["id"], method="autoclave",
                        performed_on=self._now.date().isoformat(),
                        cycle_id="CYC-DAY")
        kwargs.setdefault("single_use_confirmed", True)
        return self.svc.complete_appointment(appt["id"], **kwargs)

    def tearDown(self):
        self.svc.close()
