"""CateringDesk Pro: local-first catering / events company management.

Single-file SQLite storage, integer-cents money (catalog prices net
of VAT; quotes add exact 18% VAT so net + VAT always equals gross),
recipe quantities in integer milli-units. Python 3.11+ standard
library only, no network calls.
"""

from .domain import (
    VAT_PERCENT,
    billable_guests,
    cancellation_fee,
    format_milli,
    parse_date,
    parse_datetime,
    parse_milli,
    quote_totals,
    vat_add,
    vat_split,
)
from .errors import CateringError, ConflictError, NotFoundError, ValidationError
from .services import CateringService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "CateringError",
    "CateringService",
    "ConflictError",
    "NotFoundError",
    "Store",
    "VAT_PERCENT",
    "ValidationError",
    "__version__",
    "billable_guests",
    "cancellation_fee",
    "format_milli",
    "parse_date",
    "parse_datetime",
    "parse_milli",
    "quote_totals",
    "vat_add",
    "vat_split",
]
