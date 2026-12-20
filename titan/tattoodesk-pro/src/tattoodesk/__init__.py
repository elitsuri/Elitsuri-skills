"""TattooDesk Pro - local tattoo & piercing studio management."""
from .errors import ConflictError, NotFoundError, TattooError, ValidationError
from .reports import Reports
from .services import TattooService

__version__ = "1.0.0"
__all__ = ["TattooService", "Reports", "TattooError", "ValidationError",
           "ConflictError", "NotFoundError", "__version__"]
