"""Entry point for ``python -m salondesk``.

Delegates to ``salondesk.cli.main`` when the CLI module is present.
Without it, seeds fictional demo data into a local database file and
prints a short summary, so the core package is runnable on its own.
"""

from __future__ import annotations

import importlib.util
import sys


def main(argv=None) -> int:
    if importlib.util.find_spec(".cli", __package__) is not None:
        from .cli import main as cli_main

        return cli_main(argv)

    from .services import SalonService
    from .store import Store

    path = (argv or sys.argv[1:2] or ["salondesk.db"])[0]
    with Store(path) as store:
        counts = SalonService(store).seed_demo()
    print(f"SalonDesk Pro database ready at {path}")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
