"""Allow running PharmacyDesk Pro as ``python -m pharmacydesk``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
