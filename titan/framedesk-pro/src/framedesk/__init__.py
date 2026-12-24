"""FrameDesk Pro - local-first picture framing studio."""
from .errors import ConflictError, FrameDeskError, NotFoundError, \
    ValidationError
from .reports import Reports
from .services import FrameService

__version__ = "1.0.0"
__all__ = ["FrameService", "Reports", "FrameDeskError",
           "ValidationError", "ConflictError", "NotFoundError",
           "__version__"]
