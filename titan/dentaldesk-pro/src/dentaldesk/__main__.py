"""Entry point for ``python -m dentaldesk``.

Delegates to :mod:`dentaldesk.cli` when that module is present (the
command-line interface ships alongside this core package). Without it,
prints a short notice instead of failing with an import traceback.
"""

from __future__ import annotations

import importlib.util
import sys


def main(argv: list[str] | None = None) -> int:
    if importlib.util.find_spec("dentaldesk.cli") is None:
        print(
            "DentalDesk Pro core library is installed, but the "
            "command-line interface (dentaldesk.cli) is not available "
            "in this build.",
            file=sys.stderr,
        )
        return 2
    from dentaldesk.cli import main as cli_main

    return int(cli_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
