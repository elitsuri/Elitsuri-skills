"""Exception types for ChildcareDesk Pro.

All domain, service, and storage errors that callers are expected to
handle derive from :class:`ChildcareDeskError`, so the CLI and web layers
can catch one base class and present the message to the operator.
"""


class ChildcareDeskError(Exception):
    """Base class for all expected ChildcareDesk Pro errors."""


class ValidationError(ChildcareDeskError):
    """Raised when caller-supplied input fails validation."""


class NotFoundError(ChildcareDeskError):
    """Raised when a referenced record does not exist."""


class ConflictError(ChildcareDeskError):
    """Raised when an operation conflicts with existing state or rules."""
