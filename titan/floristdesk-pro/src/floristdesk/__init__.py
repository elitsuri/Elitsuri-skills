"""FloristDesk Pro: local-first flower shop / florist management.

Single-file SQLite storage, integer-cents money (shelf prices gross
of VAT; every document splits net + exact 18% VAT so net + VAT
always equals gross), flower batches consumed FEFO with expiry
tracking. Python 3.11+ standard library only, no network calls
except the localhost dashboard you start yourself.
"""

from .domain import (
    VAT_PERCENT,
    cancellation_fee,
    margin_percent_x100,
    parse_date,
    parse_datetime,
    suggested_gross_price_cents,
    vat_add,
    vat_split,
)
from .errors import ConflictError, FloristError, NotFoundError, ValidationError
from .services import FloristService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "FloristError",
    "FloristService",
    "NotFoundError",
    "Store",
    "VAT_PERCENT",
    "ValidationError",
    "__version__",
    "cancellation_fee",
    "margin_percent_x100",
    "parse_date",
    "parse_datetime",
    "suggested_gross_price_cents",
    "vat_add",
    "vat_split",
]
