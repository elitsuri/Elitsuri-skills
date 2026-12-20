"""Shared fixtures for FloristDesk Pro tests (fictional data only)."""

import os
import sys
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from floristdesk.services import FloristService  # noqa: E402
from floristdesk.store import Store  # noqa: E402

_counter = [0]


def make_service():
    return FloristService(Store(":memory:"))


def unique_phone():
    _counter[0] += 1
    return f"050-{_counter[0]:07d}"


def future(days=10, hour=10):
    return datetime.combine(date.today() + timedelta(days=days),
                            time(hour=hour))


def make_variety(service, name=None, stock=200, cost=300, **kwargs):
    _counter[0] += 1
    variety = service.add_variety(
        name or f"Rose {_counter[0]}", color="red", stem_cost_cents=cost,
        **kwargs)
    if stock:
        service.receive_batch(variety["id"], stock)
    return service.get_variety(variety["id"])


def make_arrangement(service, name=None, price=20000, stems=10, stock=200,
                     with_recipe=True, **kwargs):
    _counter[0] += 1
    arrangement = service.add_arrangement(
        name or f"Bouquet {_counter[0]}", price_cents=price, **kwargs)
    if with_recipe:
        variety = make_variety(service, stock=stock)
        service.set_recipe_line(arrangement["id"], variety["id"], stems)
        arrangement = service.get_arrangement(arrangement["id"])
        arrangement["variety_id"] = variety["id"]
    return arrangement


def make_customer(service, name="Customer A", **kwargs):
    kwargs.setdefault("phone", unique_phone())
    return service.add_customer(name, **kwargs)


def make_corporate(service, name="Hotel A", credit=1000000, **kwargs):
    return make_customer(service, name, kind="corporate",
                         credit_limit_cents=credit, **kwargs)


def make_zone(service, fee=3000, minimum=0):
    _counter[0] += 1
    return service.add_delivery_zone(f"Zone {_counter[0]}", fee_cents=fee,
                                     min_order_cents=minimum)


def make_slot(service, days=10, capacity=10, start="09:00", end="12:00"):
    return service.add_delivery_slot(date.today() + timedelta(days=days),
                                     start, end, capacity=capacity)


def make_staff(service, role="florist", **kwargs):
    _counter[0] += 1
    return service.add_staff(f"Staff {_counter[0]}", role=role, **kwargs)


def make_order(service, customer=None, arrangement=None, days=10, qty=1,
               **kwargs):
    customer = customer or make_customer(service)
    arrangement = arrangement or make_arrangement(service)
    kwargs.setdefault("scheduled_at", future(days))
    return service.create_order(
        customer["id"], [{"arrangement_id": arrangement["id"], "qty": qty}],
        **kwargs)


def confirmed_order(service, **kwargs):
    order = make_order(service, **kwargs)
    return service.transition_order(
        order["id"], "confirmed",
        deposit_cents=order["deposit_required_cents"] or None)
