"""JewelDesk Pro - local-first jewellery repair studio management."""
from .errors import JewelDeskError, ConflictError, NotFoundError, \
    ValidationError
from .reports import Reports
from .services import JewelService

__version__ = "1.0.0"
__all__ = ["JewelService", "Reports", "JewelDeskError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
