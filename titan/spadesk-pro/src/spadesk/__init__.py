"""SpaDesk Pro: local-first spa & wellness center management.

Clients with health flags, allergies, pregnancy flag and intake/
consent tracking; therapists with specialties, certifications and
weekly availability; treatment rooms (massage/facial/wet/hammam/
sauna/couples) with enforced safety and contraindication rules;
services and add-ons; packages with a credit ledger and freeze;
conflict-safe appointments including couples bookings; cancellation/
no-show policy; waitlists; retail stock; gift cards held as a
liability; VAT invoices, payments, refunds and arrears; therapist
payroll; reports; CSV import/export and JSON backup.

Python 3.11+ standard library only; no network except the localhost
dashboard you start yourself.
"""
from .domain import (cancellation_outcome, format_cents, parse_date,
                     parse_datetime, tax_cents)
from .errors import ConflictError, NotFoundError, SpaError, ValidationError
from .reports import Reports
from .services import SpaService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "NotFoundError", "Reports", "SpaError",
    "SpaService", "Store", "ValidationError", "__version__",
    "cancellation_outcome", "format_cents", "parse_date",
    "parse_datetime", "tax_cents",
]
