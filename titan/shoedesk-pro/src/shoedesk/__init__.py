"""ShoeDesk Pro - local-first shoe repair / cobbler shop."""
from .errors import ConflictError, NotFoundError, ShoeError, \
    ValidationError
from .reports import Reports
from .services import ShoeService

__version__ = "1.0.0"
__all__ = ["ShoeService", "Reports", "ShoeError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
