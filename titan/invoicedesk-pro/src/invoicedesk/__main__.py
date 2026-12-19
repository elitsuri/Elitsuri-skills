"""Allow ``python -m invoicedesk`` as an alias for the console script."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
