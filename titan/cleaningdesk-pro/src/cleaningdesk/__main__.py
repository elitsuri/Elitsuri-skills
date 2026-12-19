"""Entry point for ``python -m cleaningdesk``.

The CLI import is lazy (inside the main guard) so importing this
module never fails, even in a partial checkout without ``cli.py``.
"""

if __name__ == "__main__":
    from .cli import main

    raise SystemExit(main())
