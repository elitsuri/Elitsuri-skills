import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
from cateringdesk.cli import main
if __name__ == "__main__":
    args = sys.argv[1:] or ["serve"]
    raise SystemExit(main(args))
