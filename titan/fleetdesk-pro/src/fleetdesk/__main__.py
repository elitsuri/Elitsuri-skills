"""Allow ``python -m fleetdesk`` as an alias for the ``fleetdesk`` CLI."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
