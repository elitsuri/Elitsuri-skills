"""OptiDesk Pro: local-first optical store / optician management.

Single-file SQLite storage, integer-agorot money (gross, VAT included,
exact 18% split; net-priced orders add VAT exactly), optical powers in
integer quarter-diopter units. Python 3.11+ standard library only,
no network calls.
"""

from .domain import (
    VAT_PERCENT,
    format_power,
    parse_date,
    parse_datetime,
    vat_add,
    vat_split,
)
from .errors import ConflictError, NotFoundError, OptiError, ValidationError
from .services import OptiService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "NotFoundError",
    "OptiError",
    "OptiService",
    "Store",
    "VAT_PERCENT",
    "ValidationError",
    "__version__",
    "format_power",
    "parse_date",
    "parse_datetime",
    "vat_add",
    "vat_split",
]
