"""ProfitDesk: online-store profit calculator for Israeli small businesses.

Standard library only, fully local, no network calls, no personal data.
The product user interface is Hebrew (RTL); code and documentation are
English. Money math uses :class:`decimal.Decimal` throughout.
"""

from .domain import (
    Analysis,
    BusinessType,
    Product,
    Settings,
    TrafficLight,
    analyze,
)
from .errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    ProfitDeskError,
    ValidationError,
)

__version__ = "1.0.0"

__all__ = [
    "Analysis",
    "AuthError",
    "BusinessType",
    "ConflictError",
    "NotFoundError",
    "Product",
    "ProfitDeskError",
    "Settings",
    "TrafficLight",
    "ValidationError",
    "analyze",
    "__version__",
]
