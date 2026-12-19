"""שגיאות TutorDesk Pro."""

__all__ = [
    "TutorDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
]


class TutorDeskError(Exception):
    """שגיאת בסיס של המערכת."""


class ValidationError(TutorDeskError):
    """קלט לא תקין."""


class NotFoundError(TutorDeskError):
    """רשומה לא נמצאה."""


class ConflictError(TutorDeskError):
    """קונפליקט עם מצב קיים."""
