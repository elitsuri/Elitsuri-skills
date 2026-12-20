"""Shared fixtures: fixed clock (Mon 2026-12-21 12:00 UTC)."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from photodesk.services import PhotoService  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
MONDAY = "2027-01-04"  # a Monday


def make_service():
    service = PhotoService(":memory:", clock=lambda: NOW)
    service.update_settings(timezone="UTC")
    return service


def add_client(service, name="Emma Wilson", **kwargs):
    kwargs.setdefault("email", "emma@example.com")
    return service.add_client(name, **kwargs)


def add_photographer(service, name="Maya Chen", **kwargs):
    kwargs.setdefault("work_days", "0,1,2,3,4,5,6")
    kwargs.setdefault("work_start", "08:00")
    kwargs.setdefault("work_end", "20:00")
    return service.add_photographer(name, **kwargs)


def add_package(service, name="Family Session", **kwargs):
    kwargs.setdefault("price_cents", 35000)
    kwargs.setdefault("duration_min", 60)
    kwargs.setdefault("included_digitals", 15)
    return service.add_package(name, **kwargs)


def add_booking(service, client=None, photographer=None, package=None,
                **kwargs):
    client = client or add_client(service)
    photographer = photographer or add_photographer(service)
    kwargs.setdefault("shoot_date", MONDAY)
    kwargs.setdefault("start", "10:00")
    kwargs.setdefault("status", "booked")
    if package is not None:
        kwargs["package_id"] = package["id"]
    return service.add_booking(client["id"],
                               photographer_id=photographer["id"],
                               **kwargs)


def shoot_booking(service, booking):
    """Sign the contract and walk a booked shoot to 'shot'."""
    service.sign_booking_flags(booking["id"], contract=True)
    return service.set_booking_status(booking["id"], "shot")
