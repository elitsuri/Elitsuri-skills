"""Allow ``python -m shiftdesk`` as an alias for the ``shiftdesk`` CLI."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
