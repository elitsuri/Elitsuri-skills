"""PhotoDesk Pro - local-first photography studio management."""
from .errors import ConflictError, NotFoundError, PhotoError, ValidationError
from .reports import Reports
from .services import PhotoService

__version__ = "1.0.0"
__all__ = ["PhotoService", "Reports", "PhotoError", "ValidationError",
           "ConflictError", "NotFoundError", "__version__"]
