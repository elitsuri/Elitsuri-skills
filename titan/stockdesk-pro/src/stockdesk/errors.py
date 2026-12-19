"""StockDesk Pro errors — a single exception hierarchy, messages in Hebrew.

Every expected error in the system (validation, missing record, conflict, insufficient stock)
inherits from ``StockDeskError`` so that the CLI and web can catch it in one
place and display a friendly message without a traceback.
"""


class StockDeskError(Exception):
    """Base error for all expected StockDesk Pro errors."""


class ValidationError(StockDeskError):
    """Invalid input: missing field, wrong type, out-of-range value, and the like."""


class NotFoundError(StockDeskError):
    """The requested record (product, supplier, purchase order) does not exist."""


class ConflictError(StockDeskError):
    """Conflict with existing state: unique constraint violation or disallowed status transition."""


class InsufficientStockError(StockDeskError):
    """The operation would have dropped stock below zero and was therefore rejected without writing."""
