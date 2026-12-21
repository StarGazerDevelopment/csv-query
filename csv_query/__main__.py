"""Entry point for ``python -m csv_query``."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main() or 0)
