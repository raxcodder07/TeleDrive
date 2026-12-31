"""Allow running via `python3 -m teledrive`."""

import sys

from .cli.main import main

if __name__ == "__main__":
    sys.exit(main())
