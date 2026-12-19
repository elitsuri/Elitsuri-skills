"""DentalDesk Pro - practice management for dental clinics.

Core library: domain validation, SQLite storage and the service layer.
Money is integer cents everywhere; dates are ISO strings.
"""

from .errors import (
    ConflictError,
    DentalDeskError,
    NotFoundError,
    ValidationError,
)
from .services import DentalService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "DentalDeskError",
    "DentalService",
    "NotFoundError",
    "Store",
    "ValidationError",
    "__version__",
]
