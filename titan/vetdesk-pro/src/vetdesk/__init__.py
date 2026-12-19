"""VetDesk Pro — local veterinary-clinic management software.

Standard-library-only package backed by a single SQLite database file.
This module intentionally does not import the CLI, so importing the package
never pulls in argument parsing or other entry-point machinery.
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
