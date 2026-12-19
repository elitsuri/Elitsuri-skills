"""TimeDesk: a local billable-hours time clock for freelancers and offices.

Standard library only. Data lives in a single local SQLite file; nothing
leaves the machine. See README.md and docs/SPEC.md for the rounding and
VAT rules that govern every number this package produces.
"""

from .errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    StateError,
    TimeDeskError,
    ValidationError,
)

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "AuthError",
    "ConflictError",
    "NotFoundError",
    "StateError",
    "TimeDeskError",
    "ValidationError",
]
