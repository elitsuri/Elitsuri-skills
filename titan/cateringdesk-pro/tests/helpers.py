"""Shared fixtures for CateringDesk Pro tests (fictional data only)."""

from datetime import date, datetime, time, timedelta

from cateringdesk.services import CateringService
from cateringdesk.store import Store

_counter = [0]


def make_service():
    return CateringService(Store(":memory:"))


def unique_phone():
    _counter[0] += 1
    return f"050-{_counter[0]:07d}"


def future(days=30, hour=18):
    return datetime.combine(date.today() + timedelta(days=days),
                            time(hour=hour))


def make_client(service, name="Client A", **kwargs):
    kwargs.setdefault("phone", unique_phone())
    return service.add_client(name, **kwargs)


def make_event(service, client=None, venue=None, days=30, hours=5,
               expected=100, guaranteed=80, **kwargs):
    client = client or make_client(service)
    start = future(days)
    return service.create_event(
        client["id"], start, start + timedelta(hours=hours),
        venue_id=venue["id"] if venue else None,
        expected_guests=expected, guaranteed_guests=guaranteed, **kwargs)


def make_package(service, price=12000, min_guests=10, with_recipe=False):
    _counter[0] += 1
    item = service.add_menu_item("Main dish", category="main",
                                 price_per_guest_cents=price)
    package = service.add_menu_package("Package", min_guests=min_guests,
                                       item_ids=[item["id"]])
    if with_recipe:
        ingredient = service.add_ingredient(
            f"Chicken {_counter[0]}", unit="kg", supplier="Supplier A",
            unit_cost_cents=4000)
        service.add_recipe_line(item["id"], ingredient["id"], 0.25)
        package["ingredient_id"] = ingredient["id"]
        package["item_id"] = item["id"]
    return package


def confirmed_event(service, days=30, expected=100, guaranteed=80,
                    venue=None, price=12000, extras=None):
    """Event + accepted quote with deposit paid. Returns (event, quote)."""
    event = make_event(service, venue=venue, days=days,
                       expected=expected, guaranteed=guaranteed)
    package = make_package(service, price=price)
    quote = service.create_quote(event["id"], package_id=package["id"],
                                 extras=extras)
    accepted = service.accept_quote(
        quote["id"], deposit_cents=quote["deposit_required_cents"] or None)
    return service.get_event(event["id"]), accepted
