"""Application services: the two-way matching workflow and dashboard."""
from __future__ import annotations

from datetime import date

from .domain import (
    all_matches, due_clients, follow_up_state, matches_for_client,
    matches_for_property, pipeline_counts,
)


def add_client_with_matches(store, client):
    """Save a client and immediately return matching properties."""
    store.add_client(client)
    return client, matches_for_client(client, store.list_properties())


def add_property_with_matches(store, prop):
    """Save a property and immediately return matching clients."""
    store.add_property(prop)
    return prop, matches_for_property(prop, store.list_clients())


def client_matches(store, client_id):
    client = store.get_client(client_id)
    return matches_for_client(client, store.list_properties())


def property_matches(store, property_id):
    prop = store.get_property(property_id)
    return matches_for_property(prop, store.list_clients())


def every_match(store):
    return all_matches(store.list_clients(), store.list_properties())


def call_back_list(store, today=None, include_upcoming=False):
    today = today or date.today()
    return due_clients(store.list_clients(), today, include_upcoming)


def dashboard(store, today=None):
    today = today or date.today()
    clients = store.list_clients()
    properties = store.list_properties()
    matches = all_matches(clients, properties)
    due = due_clients(clients, today)
    overdue = [c for c in due if follow_up_state(c, today) == "overdue"]
    due_today = [c for c in due if follow_up_state(c, today) == "today"]
    upcoming = [c for c in clients
                if follow_up_state(c, today) == "upcoming"]
    active_props = [p for p in properties if p.is_active]
    matched_client_ids = {m.client.id for m in matches}
    matched_property_ids = {m.property.id for m in matches}
    open_clients = [c for c in clients if c.is_open]
    return {
        "date": today.isoformat(),
        "clients_total": len(clients),
        "clients_open": len(open_clients),
        "pipeline": pipeline_counts(clients),
        "properties_total": len(properties),
        "properties_active": len(active_props),
        "properties_for_sale": sum(
            1 for p in active_props if p.listing_type == "sale"),
        "properties_for_rent": sum(
            1 for p in active_props if p.listing_type == "rent"),
        "matches_total": len(matches),
        "clients_with_matches": len(matched_client_ids),
        "properties_with_matches": len(matched_property_ids),
        "clients_without_matches": sum(
            1 for c in open_clients if c.id not in matched_client_ids),
        "overdue_follow_ups": len(overdue),
        "due_today": len(due_today),
        "upcoming_follow_ups": len(upcoming),
        "top_matches": [m.to_dict() for m in matches[:10]],
        "call_back": [
            {"client_id": c.id, "name": c.name, "phone": c.phone,
             "status": c.status,
             "follow_up_date": c.follow_up_date.isoformat()
                 if c.follow_up_date else "",
             "state": follow_up_state(c, today)}
            for c in due
        ],
    }
