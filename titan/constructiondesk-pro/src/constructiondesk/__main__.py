"""Entry point for ``python -m constructiondesk``.

Delegates to :mod:`constructiondesk.cli` when that module is present
(the command-line interface ships alongside this core package).
Without it, prints a short notice instead of failing with an import
traceback.
"""

from __future__ import annotations

import importlib.util
import sys


def main(argv: list[str] | None = None) -> int:
    if importlib.util.find_spec("constructiondesk.cli") is None:
        print(
            "ConstructionDesk Pro core library is installed, but the "
            "command-line interface (constructiondesk.cli) is not "
            "available in this build.",
            file=sys.stderr,
        )
        return 2
    from constructiondesk.cli import main as cli_main

    return int(cli_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
