"""Shared fixtures for PetDesk Pro tests (fictional data only)."""
import os
import sys
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from petdesk.services import PetService  # noqa: E402
from petdesk.store import Store  # noqa: E402

_counter = [0]


def make_service():
    return PetService(Store(":memory:"))


def unique_phone():
    _counter[0] += 1
    return f"050-{_counter[0]:07d}"


def future(days=10, hour=10, minute=0):
    return datetime.combine(date.today() + timedelta(days=days),
                            time(hour=hour, minute=minute))


def future_date(days=10):
    return date.today() + timedelta(days=days)


def make_customer(service, name=None, **kwargs):
    _counter[0] += 1
    kwargs.setdefault("phone", unique_phone())
    return service.add_customer(name or f"Owner {_counter[0]}", **kwargs)


def make_pet(service, customer=None, name=None, vaccinated=True,
             rabies_days=300, **kwargs):
    _counter[0] += 1
    customer = customer or make_customer(service)
    kwargs.setdefault("weight_grams", 8000)  # size S
    pet = service.add_pet(customer["id"], name or f"Pet {_counter[0]}",
                          **kwargs)
    if vaccinated:
        service.add_vaccination(
            pet["id"], "rabies",
            expires_on=future_date(rabies_days).isoformat())
    return service.get_pet(pet["id"])


def make_groomer(service, skills=("bathing", "clipping", "nails",
                                  "deshedding", "cats", "large_dogs",
                                  "puppies", "senior_pets", "medicated",
                                  "teeth", "scissoring", "creative"),
                 **kwargs):
    _counter[0] += 1
    return service.add_staff(f"Groomer {_counter[0]}", skills=list(skills),
                             **kwargs)


def make_station(service, **kwargs):
    _counter[0] += 1
    return service.add_station(f"Table {_counter[0]}", **kwargs)


def make_groom_service(service, name=None, price=15000, minutes=60,
                       extra=15, **kwargs):
    _counter[0] += 1
    kwargs.setdefault("price_m_cents", price + 3000)
    kwargs.setdefault("price_l_cents", price + 6000)
    kwargs.setdefault("price_xl_cents", price + 10000)
    return service.add_service(
        name or f"Groom {_counter[0]}", base_minutes=minutes,
        extra_minutes_per_size=extra, price_s_cents=price, **kwargs)


def make_product(service, name=None, stock=20, price=10000, cost=6000,
                 **kwargs):
    _counter[0] += 1
    product = service.add_product(
        name or f"Product {_counter[0]}", cost_cents=cost,
        price_cents=price, **kwargs)
    if stock:
        service.receive_batch(product["id"], stock)
    return service.get_product(product["id"])


def make_appointment(service, pet=None, groom=None, days=10, hour=10,
                     **kwargs):
    pet = pet or make_pet(service)
    groom = groom or make_groomer(service)
    svc = kwargs.pop("groom_service", None) or make_groom_service(service)
    return service.book_appointment(
        pet["id"], [svc["id"]], future(days, hour),
        groomer_id=groom["id"], **kwargs)


def completed_appointment(service, **kwargs):
    appt = make_appointment(service, **kwargs)
    if appt["status"] == "pending_deposit":
        appt = service.pay_deposit(appt["id"],
                                   appt["deposit_required_cents"])
    for status in ("checked_in", "in_progress", "done"):
        appt = service.transition_appointment(appt["id"], status)
    return appt
