class LawDeskError(Exception):
    """Base error with a user-facing message."""


class ValidationError(LawDeskError):
    pass


class NotFoundError(LawDeskError):
    pass


class ConflictError(LawDeskError):
    pass


class StateError(LawDeskError):
    pass
