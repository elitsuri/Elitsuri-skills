"""PetDesk Pro: local-first pet shop and grooming salon management.

Single-file SQLite storage, integer-cents money (prices gross of VAT;
every invoice splits net + exact 18% VAT), FEFO batch inventory with
expiry tracking, grooming appointments with size-based pricing and
duration, rabies vaccination gate, boarding kennels, loyalty points.
Python 3.11+ standard library only; no network except the localhost
dashboard you start yourself.
"""
from .domain import (VAT_PERCENT, cancellation_fee, format_cents,
                     loyalty_max_redeem_points, loyalty_points_earned,
                     margin_percent_x100, parse_date, parse_datetime,
                     pet_age, size_class_for_weight,
                     suggested_gross_price_cents, vat_add, vat_split)
from .errors import ConflictError, NotFoundError, PetError, ValidationError
from .reports import Reports
from .services import PetService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "NotFoundError", "PetError", "PetService", "Reports",
    "Store", "VAT_PERCENT", "ValidationError", "__version__",
    "cancellation_fee", "format_cents", "loyalty_max_redeem_points",
    "loyalty_points_earned", "margin_percent_x100", "parse_date",
    "parse_datetime", "pet_age", "size_class_for_weight",
    "suggested_gross_price_cents", "vat_add", "vat_split",
]
