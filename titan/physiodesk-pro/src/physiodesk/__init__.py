"""PhysioDesk Pro: local-first physiotherapy / rehab clinic management.

Single-file SQLite storage, integer-agorot money (gross, VAT included,
exact 18% split). Python 3.11+ standard library only, no network calls.
"""

from .domain import VAT_PERCENT, parse_date, parse_datetime, vat_split
from .errors import ConflictError, NotFoundError, PhysioError, ValidationError
from .services import PhysioService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "NotFoundError",
    "PhysioError",
    "PhysioService",
    "Store",
    "VAT_PERCENT",
    "ValidationError",
    "__version__",
    "parse_date",
    "parse_datetime",
    "vat_split",
]
