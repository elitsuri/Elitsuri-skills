"""FleetDesk Pro: fleet management for small businesses.

A standard-library-only Python package: vehicles, drivers with
licence-expiry tracking, vehicle/driver assignments with overlap
protection, recurring maintenance plans with due/overdue detection,
maintenance records, fuel logs with consumption calculation, generic
vehicle expenses, cost-per-kilometre reporting, CSV interchange, a
command-line interface, and a local token-authenticated web UI, all
backed by a single SQLite database file.
"""

from .domain import (
    Assignment,
    Driver,
    Expense,
    FuelLog,
    MaintenancePlan,
    MaintenanceRecord,
    Vehicle,
    add_days,
    days_between,
    format_cents,
    format_litres,
    normalize_plate,
    validate_date,
)
from .errors import (
    AuthError,
    ConflictError,
    FleetDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)
from .services import FleetDeskService

__version__ = "1.0.0"

__all__ = [
    "__version__",
    # errors
    "FleetDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
    "AuthError",
    # domain objects
    "Vehicle",
    "Driver",
    "Assignment",
    "MaintenancePlan",
    "MaintenanceRecord",
    "FuelLog",
    "Expense",
    # helpers
    "validate_date",
    "add_days",
    "days_between",
    "normalize_plate",
    "format_cents",
    "format_litres",
    # service layer
    "FleetDeskService",
]
