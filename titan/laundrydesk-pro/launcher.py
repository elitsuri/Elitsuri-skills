import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
from laundrydesk.cli import main
if __name__ == "__main__":
    # No arguments: same as run.bat - dashboard, opened in browser.
    args = sys.argv[1:] or ["serve", "--open"]
    raise SystemExit(main(args))
