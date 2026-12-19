"""CleaningDesk Pro - local-first management for cleaning companies.

The package is layered: ``errors`` and ``domain`` (pure validation),
``store`` (SQLite), ``services`` (business logic), ``reports``,
``io_csv``, ``cli`` and ``web``.  Importing the package itself stays
light: only the version and the exception hierarchy are re-exported.
"""

from .errors import (
    AuthError,
    CleaningDeskError,
    ConflictError,
    LockedError,
    NotFoundError,
    StateError,
    ValidationError,
)

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "CleaningDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "LockedError",
    "StateError",
    "AuthError",
]
