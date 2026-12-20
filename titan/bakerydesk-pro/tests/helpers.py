"""Shared fixtures for BakeryDesk Pro tests (fictional data only)."""

import os
import sys
from datetime import date, datetime, time, timedelta

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from bakerydesk.services import BakeryService  # noqa: E402
from bakerydesk.store import Store  # noqa: E402

_counter = [0]


def make_service():
    return BakeryService(Store(":memory:"))


def unique_phone():
    _counter[0] += 1
    return f"050-{_counter[0]:07d}"


def future(days=30, hour=8):
    return datetime.combine(date.today() + timedelta(days=days),
                            time(hour=hour))


def make_ingredient(service, name=None, stock=100, cost=500, **kwargs):
    _counter[0] += 1
    return service.add_ingredient(
        name or f"Flour {_counter[0]}", unit="kg", supplier="Supplier A",
        cost_per_unit_cents=cost, stock=stock, **kwargs)


def make_product(service, name=None, price=2000, yield_qty=10,
                 with_recipe=True, stock=100, qty_per_batch=2, **kwargs):
    """Product (+ one ingredient recipe line). Returns product dict with
    ``ingredient_id`` attached when a recipe was created."""
    _counter[0] += 1
    kwargs.setdefault("category", "bread")
    product = service.add_product(
        name or f"Loaf {_counter[0]}",
        yield_qty=yield_qty, sale_price_cents=price, **kwargs)
    if with_recipe:
        ingredient = make_ingredient(service, stock=stock)
        service.set_recipe_line(product["id"], ingredient["id"],
                                qty_per_batch)
        product = service.get_product(product["id"])
        product["ingredient_id"] = ingredient["id"]
    return product


def produce(service, product, batches=1, days=1, produced_qty=None,
            station_id=None, hour=4):
    """Plan -> start -> complete one production order."""
    start = future(days, hour=hour)
    order = service.create_production_order(
        product["id"], batches, start, start + timedelta(hours=2),
        station_id=station_id)
    service.start_production(order["id"])
    return service.complete_production(
        order["id"], produced_qty=produced_qty,
        completed_at=start + timedelta(hours=2))


def make_customer(service, name="Customer A", **kwargs):
    kwargs.setdefault("phone", unique_phone())
    return service.add_customer(name, **kwargs)


def make_cake_order(service, customer=None, days=10, price=20000, **kwargs):
    customer = customer or make_customer(service)
    return service.create_cake_order(
        customer["id"], future(days, hour=10),
        unit_price_cents=price, title="Celebration cake", **kwargs)


def confirmed_cake_order(service, days=10, price=20000, **kwargs):
    order = make_cake_order(service, days=days, price=price, **kwargs)
    return service.transition_cake_order(
        order["id"], "confirmed",
        deposit_cents=order["deposit_required_cents"] or None)
