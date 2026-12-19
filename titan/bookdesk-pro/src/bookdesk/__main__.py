"""Allow ``python -m bookdesk`` as an alias for the ``bookdesk`` CLI."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
