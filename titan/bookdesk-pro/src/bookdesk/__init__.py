"""BookDesk Pro: appointment booking for service businesses.

A standard-library-only Python package: services, bookable resources,
weekly working hours, date blocks, conflict-safe bookings with buffer
times, a waitlist with automatic backfill, a deposit/payment/no-show
ledger in integer cents, utilization and revenue reporting, CSV
interchange, a command-line interface, and a local token-authenticated
web UI, all backed by a single SQLite database file.
"""

from .domain import (
    BOOKING_STATUSES,
    LEDGER_KINDS,
    RESOURCE_KINDS,
    WAITLIST_STATUSES,
    Block,
    Booking,
    Customer,
    LedgerEntry,
    Resource,
    Service,
    Slot,
    WaitlistEntry,
    WorkingHours,
    format_minutes,
    overlaps,
    parse_time,
    validate_date,
    validate_minutes,
    weekday_of,
)
from .errors import (
    AuthError,
    BookDeskError,
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__version__ = "1.0.0"

__all__ = [
    "__version__",
    # errors
    "BookDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
    "AuthError",
    # domain objects
    "Customer",
    "Service",
    "Resource",
    "WorkingHours",
    "Block",
    "Booking",
    "WaitlistEntry",
    "LedgerEntry",
    "Slot",
    # enums
    "RESOURCE_KINDS",
    "BOOKING_STATUSES",
    "WAITLIST_STATUSES",
    "LEDGER_KINDS",
    # helpers
    "validate_date",
    "validate_minutes",
    "format_minutes",
    "parse_time",
    "weekday_of",
    "overlaps",
]
