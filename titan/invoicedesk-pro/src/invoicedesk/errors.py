"""Exception hierarchy for InvoiceDesk Pro.

Every error raised deliberately by the domain, store, and service
layers derives from :class:`InvoiceDeskError` and carries a
human-readable English message that is safe to show to CLI and web
users.  Callers should catch these types instead of leaking tracebacks
or raw database errors to end users.
"""

from __future__ import annotations

__all__ = [
    "InvoiceDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "InvalidTransitionError",
    "StoreError",
]


class InvoiceDeskError(Exception):
    """Base class for all expected InvoiceDesk Pro errors."""


class ValidationError(InvoiceDeskError):
    """Raised when user-supplied data fails domain validation."""


class NotFoundError(InvoiceDeskError):
    """Raised when a requested record does not exist."""


class ConflictError(InvoiceDeskError):
    """Raised when an operation conflicts with existing data.

    Examples include a duplicate SKU, a duplicate document number, a
    duplicate recurring period, or deleting a client that is still
    referenced by documents or recurring templates.
    """


class InvalidTransitionError(InvoiceDeskError):
    """Raised when a document lifecycle transition is not allowed."""


class StoreError(InvoiceDeskError):
    """Raised when the underlying storage layer fails.

    This wraps unexpected SQLite errors so that SQL text, file paths,
    and other internals never leak to end users.
    """
