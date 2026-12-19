"""PropertyDesk Pro: rental property management for small landlords.

A standard-library-only Python package: properties and units, tenants,
leases with overlap protection, rent payments with per-lease balances
and arrears tracking, maintenance requests, property expenses and
profit-and-loss, vacancy and expiry reporting, CSV interchange, a
command-line interface, and a local token-authenticated web UI, all
backed by a single SQLite database file.

Money is always integer cents; dates are ISO ``YYYY-MM-DD`` strings;
periods are ``YYYY-MM`` strings.
"""

from .domain import (
    Expense,
    Lease,
    MaintenanceRequest,
    Payment,
    Property,
    Tenant,
    Unit,
    add_months,
    days_between,
    format_cents,
    iter_periods,
    period_of,
    validate_date,
    validate_period,
)
from .errors import (
    ConflictError,
    NotFoundError,
    PropertyDeskError,
    StateError,
    ValidationError,
)
from .services import PropertyService

__version__ = "1.0.0"

__all__ = [
    "__version__",
    # errors
    "PropertyDeskError",
    "ValidationError",
    "NotFoundError",
    "StateError",
    "ConflictError",
    # domain objects
    "Property",
    "Unit",
    "Tenant",
    "Lease",
    "Payment",
    "MaintenanceRequest",
    "Expense",
    # helpers
    "validate_date",
    "validate_period",
    "format_cents",
    "add_months",
    "iter_periods",
    "period_of",
    "days_between",
    # service layer
    "PropertyService",
]
