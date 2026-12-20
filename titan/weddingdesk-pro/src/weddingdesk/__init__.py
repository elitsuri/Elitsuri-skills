"""WeddingDesk Pro - local-first wedding & event planning studio."""
from .errors import ConflictError, NotFoundError, ValidationError, WeddingError
from .reports import Reports
from .services import WeddingService

__version__ = "1.0.0"
__all__ = ["WeddingService", "Reports", "WeddingError", "ValidationError",
           "ConflictError", "NotFoundError", "__version__"]
