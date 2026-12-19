"""Typed errors for SystemDesk Ops.

Only two error types are part of the public contract (see docs/SPEC.md):

* :class:`ValidationError` -- any invalid input (unknown table/field,
  wrong type, out-of-range value, bad status, broken foreign key, ...).
  It subclasses :class:`ValueError` so callers may catch either.
* :class:`NotFoundError` -- a requested record does not exist.
  It subclasses :class:`KeyError` so callers may catch either.
"""

from __future__ import annotations


class ValidationError(ValueError):
    """Raised when caller-supplied data fails validation.

    ``field`` optionally names the offending field (or table) so interfaces
    can point at the exact problem without parsing the message.
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field

    def __str__(self) -> str:  # keep the plain message, no extra quoting
        return self.message


class NotFoundError(KeyError):
    """Raised when a requested record does not exist."""

    def __init__(
        self,
        message: str,
        table: str | None = None,
        record_id: object = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.table = table
        self.record_id = record_id

    def __str__(self) -> str:  # KeyError.__str__ would add repr quotes
        return self.message
