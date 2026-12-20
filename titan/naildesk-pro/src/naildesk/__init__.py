"""NailDesk Pro - local nail salon management."""
from .errors import ConflictError, NailError, NotFoundError, ValidationError
from .reports import Reports
from .services import NailService

__version__ = "1.0.0"
__all__ = ["NailService", "Reports", "NailError", "ValidationError",
           "ConflictError", "NotFoundError", "__version__"]
