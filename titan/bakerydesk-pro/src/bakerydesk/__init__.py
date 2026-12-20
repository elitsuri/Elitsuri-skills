"""BakeryDesk Pro: local-first bakery / pastry-shop management.

Single-file SQLite storage, integer-cents money (shelf prices gross
of VAT; every document splits net + exact 18% VAT so net + VAT
always equals gross), ingredient quantities in integer milli-units,
finished goods sold FEFO. Python 3.11+ standard library only, no
network calls.
"""

from .domain import (
    VAT_PERCENT,
    cancellation_fee,
    food_cost_percent_x100,
    format_milli,
    parse_date,
    parse_datetime,
    parse_milli,
    suggested_gross_price_cents,
    vat_add,
    vat_split,
)
from .errors import BakeryError, ConflictError, NotFoundError, ValidationError
from .services import BakeryService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "BakeryError",
    "BakeryService",
    "ConflictError",
    "NotFoundError",
    "Store",
    "VAT_PERCENT",
    "ValidationError",
    "__version__",
    "cancellation_fee",
    "food_cost_percent_x100",
    "format_milli",
    "parse_date",
    "parse_datetime",
    "parse_milli",
    "suggested_gross_price_cents",
    "vat_add",
    "vat_split",
]
