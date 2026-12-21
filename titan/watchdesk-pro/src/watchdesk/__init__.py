"""WatchDesk Pro - local-first watch/clock repair shop."""
from .errors import ConflictError, NotFoundError, ValidationError, \
    WatchError
from .reports import Reports
from .services import WatchService

__version__ = "1.0.0"
__all__ = ["WatchService", "Reports", "WatchError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
