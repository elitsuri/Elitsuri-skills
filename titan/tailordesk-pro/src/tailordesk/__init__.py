"""TailorDesk Pro - local-first tailoring & alterations studio."""
from .errors import ConflictError, NotFoundError, TailorError, ValidationError
from .reports import Reports
from .services import TailorService

__version__ = "1.0.0"
__all__ = ["TailorService", "Reports", "TailorError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
