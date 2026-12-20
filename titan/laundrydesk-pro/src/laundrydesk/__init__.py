"""LaundryDesk Pro - local-first laundry & dry-cleaning shop."""
from .errors import ConflictError, LaundryError, NotFoundError, ValidationError
from .reports import Reports
from .services import LaundryService

__version__ = "1.0.0"
__all__ = ["LaundryService", "Reports", "LaundryError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
