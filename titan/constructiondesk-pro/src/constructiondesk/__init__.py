"""ConstructionDesk Pro - project management for small contractors.

Core library: domain validation, SQLite storage and the service
layer. Money is integer cents everywhere, quantities are integer
milli-units, and dates are ISO ``YYYY-MM-DD`` strings.
"""

from .errors import (
    ConflictError,
    ConstructionDeskError,
    NotFoundError,
    ValidationError,
)
from .services import ConstructionService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError",
    "ConstructionDeskError",
    "ConstructionService",
    "NotFoundError",
    "Store",
    "ValidationError",
    "__version__",
]
