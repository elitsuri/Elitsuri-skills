"""SalonDesk Pro: local-first beauty salon / barbershop management.

Single-file SQLite storage, integer-cent money, VAT in basis points
(default 1800 bp = 18%). Python 3.11+ standard library only.
"""

from .domain import DEFAULT_VAT_BP, parse_date, parse_datetime, vat_amount
from .errors import ConflictError, NotFoundError, SalonError, ValidationError
from .services import SalonService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "DEFAULT_VAT_BP",
    "NotFoundError",
    "SalonError",
    "SalonService",
    "Store",
    "ValidationError",
    "__version__",
    "parse_date",
    "parse_datetime",
    "vat_amount",
]
