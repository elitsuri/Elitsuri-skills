"""GymDesk Pro: gym and fitness-studio management for small operators.

A standard-library-only Python package: members, membership plans,
trainers, subscriptions with freeze/cancel/expire handling, class
sessions with bookings and waitlist promotion, daily check-ins with
optional plan caps, payments with per-subscription balances and
arrears tracking, retention and utilization reporting, CSV
interchange, a command-line interface, and a local
token-authenticated web UI, all backed by a single SQLite database
file.

Money is always integer cents; dates are ISO ``YYYY-MM-DD`` strings;
periods are ``YYYY-MM`` strings; times are 24-hour ``HH:MM`` strings.
"""

from .domain import (
    Booking,
    CheckIn,
    ClassSession,
    Member,
    Payment,
    Plan,
    Subscription,
    Trainer,
    add_days,
    add_months,
    days_between,
    format_cents,
    iter_periods,
    period_of,
    validate_date,
    validate_period,
    validate_time,
)
from .errors import (
    ConflictError,
    GymDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)
from .services import GymService

__version__ = "1.0.0"

__all__ = [
    "__version__",
    # errors
    "GymDeskError",
    "ValidationError",
    "NotFoundError",
    "StateError",
    "ConflictError",
    # domain objects
    "Member",
    "Plan",
    "Trainer",
    "Subscription",
    "ClassSession",
    "Booking",
    "CheckIn",
    "Payment",
    # helpers
    "validate_date",
    "validate_period",
    "validate_time",
    "format_cents",
    "add_days",
    "add_months",
    "iter_periods",
    "period_of",
    "days_between",
    # service layer
    "GymService",
]
