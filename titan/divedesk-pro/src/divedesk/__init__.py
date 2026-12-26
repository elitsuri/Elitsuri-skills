"""DiveDesk Pro - local-first scuba diving shop management."""
from .errors import ConflictError, DiveDeskError, NotFoundError, ValidationError
from .reports import Reports
from .services import DiveService

__version__ = "1.0.0"
__all__ = ["DiveService", "Reports", "DiveDeskError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
