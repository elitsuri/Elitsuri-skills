"""SystemDesk Ops -- local business-operations system (stdlib only).

The package root intentionally exports only the core layer
(:mod:`systemdesk.errors`, :mod:`systemdesk.domain`,
:mod:`systemdesk.store`) so it stays importable on its own.  Engine,
report and interface modules are imported explicitly, e.g.
``from systemdesk import pipeline``.
"""

from .domain import TABLES, parse_dt, validate
from .errors import NotFoundError, ValidationError
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "TABLES",
    "NotFoundError",
    "Store",
    "ValidationError",
    "__version__",
    "parse_dt",
    "validate",
]
