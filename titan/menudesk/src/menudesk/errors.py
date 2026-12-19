"""Typed errors for MenuDesk."""


class MenuDeskError(Exception):
    """Base class for all expected MenuDesk failures."""


class ValidationError(MenuDeskError):
    """Input failed validation (bad money, waste, quantity, name...)."""


class NotFoundError(MenuDeskError):
    """A referenced ingredient or dish does not exist."""


class ConflictError(MenuDeskError):
    """A uniqueness or referential-integrity rule would be violated."""


class CsvError(MenuDeskError):
    """A CSV import file is malformed."""
