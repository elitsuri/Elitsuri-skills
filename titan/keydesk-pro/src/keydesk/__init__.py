"""KeyDesk Pro - local-first locksmith / key-cutting shop."""
from .errors import ConflictError, KeyDeskError, NotFoundError, \
    ValidationError
from .reports import Reports
from .services import KeyService

__version__ = "1.0.0"
__all__ = ["KeyService", "Reports", "KeyDeskError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
