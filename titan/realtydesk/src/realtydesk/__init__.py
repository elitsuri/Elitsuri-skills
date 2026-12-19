"""RealtyDesk — client & property tracking for Israeli real-estate agents.

Local-first, Python standard library only. Automatic two-way matching,
follow-up call-back lists, and ready-to-send WhatsApp message text
(generated only; nothing is ever sent automatically).
"""
from .domain import (
    CLIENT_KINDS, CLIENT_STATUSES, FEATURES, LISTING_TYPES,
    PROPERTY_STATUSES, Client, Match, Property, all_matches, due_clients,
    follow_up_state, matches_for_client, matches_for_property, score_match,
    whatsapp_message,
)
from .errors import (
    AuthError, ConflictError, NotFoundError, RealtyDeskError, StateError,
    ValidationError,
)
from .store import Store, demo_data, seed_demo

__version__ = "1.0.0"
__all__ = [
    "CLIENT_KINDS", "CLIENT_STATUSES", "FEATURES", "LISTING_TYPES",
    "PROPERTY_STATUSES", "Client", "Match", "Property", "Store",
    "all_matches", "demo_data", "due_clients", "follow_up_state",
    "matches_for_client", "matches_for_property", "score_match",
    "seed_demo", "whatsapp_message",
    "AuthError", "ConflictError", "NotFoundError", "RealtyDeskError",
    "StateError", "ValidationError", "__version__",
]
