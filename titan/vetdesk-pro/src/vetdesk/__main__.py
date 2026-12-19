"""Entry point for ``python -m vetdesk``.

Delegates to :func:`vetdesk.cli.main_entry`, which is the single supported
command-line entry point for VetDesk Pro.
"""

from vetdesk.cli import main_entry

if __name__ == "__main__":
    main_entry()
